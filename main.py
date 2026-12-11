#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fotoboks (photobooth) - main loop. Runs on the "capture" Pi.

Hardware (the real deployment):
  - Raspberry Pi 3, running this script fullscreen from boot (systemd, see
    photobooth.service) - no desktop, no browser, nothing else visible.
  - The HDMI screen is both the live "mirror" view of the camera AND the
    only countdown feedback - a big 3-2-1 number overlaid on the mirror,
    then a full white flash at the moment of capture. (There used to be a
    Sense HAT doing this via its LED matrix instead, on the theory that the
    screen wasn't visible to whoever was posing - but the screen faces them
    just as much as the LEDs ever did, and the Sense HAT was pulling enough
    extra current to trigger undervoltage warnings on a Pi 3, so it was
    removed outright rather than just disabled.)
  - A USB webcam as the camera.
  - A Bluetooth mouse (and/or a Bluetooth shutter remote) as the trigger -
    any click/press starts a countdown.
  - Optionally, a SECOND Raspberry Pi with its own screen, showing a
    carousel of the photos taken so far (see carousel.py) - this Pi pushes
    each newly captured photo to it the moment it's taken, over a direct
    Ethernet cable (no Wi-Fi/router; see the README's "Two-Pi setup").
    Everything is saved permanently to local disk under PHOTOS_DIR
    regardless of whether a second Pi is even connected - that's always the
    source of truth, the network push is purely a display convenience.

State machine (see Photobooth.update):

    IDLE      Screen: live mirror view of the camera, nothing else.
              A trigger here starts the countdown.

    COUNTDOWN Screen: mirror view keeps running, with a big 3/2/1 number
              overlaid (STEP_SECONDS each, color shifting warmer as it gets
              closer to the flash - see COUNTDOWN_STEPS). Triggers ignored.

    FLASH     Screen goes full white immediately - the "photo taken NOW"
              signal. The webcam frame itself is grabbed CAPTURE_DELAY_SECONDS
              later (compensating for the camera's own pipeline latency - see
              its definition below), then pushed to the carousel Pi (if any)
              right after. Triggers are ignored throughout.

    COOLDOWN  Screen keeps mirroring (no overlay), for a few seconds so the
              group has time to relax / step away before a click can re-arm
              the countdown. Triggers are ignored.

Run with --test on a Mac/Linux dev machine for a windowed version that uses
mouse clicks or the space bar as the trigger, and uses the regular webcam or
a clearly-labeled placeholder image if no camera is available. Everything
else behaves identically to the real Pi.
"""

import argparse
import os
import time

import pygame

try:
    import cv2
    import numpy as np
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False

from camera import Camera
from trigger import Trigger
from photo_link import PhotoPushServer

# ---------------------------------------------------------------------------
# Tuning knobs - all the "how it feels" constants live here.
# ---------------------------------------------------------------------------
WINDOWED_SIZE = (960, 540)          # window size in --test mode

COUNTDOWN_STEPS = [                 # (number, badge color), held STEP_SECONDS each
    (3, (230, 160, 0)),               # amber
    (2, (230, 90, 0)),                # orange
    (1, (220, 0, 0)),                 # red
]
STEP_SECONDS = 0.6                  # how long each countdown number is held
COUNTDOWN_FONT_SIZE = 260           # the on-screen countdown number - big and unmissable
FLASH_SECONDS = 0.35                # how long the white flash shows for
# How far into FLASH to wait before actually grabbing the frame to save.
# Some USB webcams have real end-to-end pipeline latency (sensor -> onboard
# processing -> USB -> driver buffer) between "something happens in front of
# the camera" and "a frame reflecting that shows up in latest_frame()" - if
# that latency is close to or bigger than a countdown step, the saved photo
# can end up showing what people were doing a step or two EARLIER instead of
# at the actual flash moment (reported as "the photo looks like it was taken
# during '2', not during the flash"). This doesn't delay the flash itself
# (still appears on schedule, see draw()) - only the moment the frame is
# actually read and saved. If this still happens, raise it further; if
# photos consistently look like they're capturing a moment slightly AFTER
# the flash instead, lower it. There's no way to know the right value
# without testing on the actual camera in use.
CAPTURE_DELAY_SECONDS = 0.4
COOLDOWN_SECONDS = 4.0              # lockout after a photo before re-arming

PHOTOS_DIR = os.environ.get("PHOTOBOOTH_PHOTOS_DIR", "photos")
CAMERA_INDEX = int(os.environ.get("PHOTOBOOTH_CAMERA_INDEX", "0"))
CAPTURE_SIZE = (1280, 720)

# The live mirror view is flipped horizontally (like looking in a real
# mirror) - but only for display. The actual saved/pushed photo always
# uses the camera's natural, unflipped frame.
FLIP_LIVE_VIEW = True

# Pushes each captured photo to a second "carousel" Pi (see carousel.py)
# over a plain TCP socket. Harmless to leave on even if no carousel Pi is
# connected (it just has nothing to send to); set to "0" to disable
# entirely.
PHOTO_LINK_ENABLED = os.environ.get("PHOTOBOOTH_PHOTO_LINK_ENABLED", "1") != "0"

BG_COLOR = (12, 12, 16)
TEXT_COLOR = (230, 230, 230)
MUTED_COLOR = (150, 150, 150)

FPS = 30

STATE_IDLE, STATE_COUNTDOWN, STATE_FLASH, STATE_COOLDOWN = range(4)


def frame_to_surface(frame, flip=False):
    """Convert an OpenCV BGR frame (a numpy array) into a pygame Surface.
    Only ever called when a frame actually exists, which in turn only
    happens when OpenCV produced it in the first place - so this doesn't
    need its own "what if cv2 is missing" guard."""
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    if flip:
        rgb = cv2.flip(rgb, 1)
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return pygame.image.frombuffer(rgb.tobytes(), (w, h), "RGB")


class Photobooth:
    def __init__(self, test_mode):
        self.test_mode = test_mode
        self.camera = Camera(index=CAMERA_INDEX, capture_size=CAPTURE_SIZE,
                              photos_dir=PHOTOS_DIR)
        self.trigger = Trigger(force_pygame=test_mode)

        self.photo_link = None
        if PHOTO_LINK_ENABLED:
            self.photo_link = PhotoPushServer()
            self.photo_link.start()

        self.state = STATE_IDLE
        self.state_started_at = time.monotonic()
        self._captured_this_flash = False
        self.photos_taken_count = 0
        # Which (number, color) from COUNTDOWN_STEPS is currently showing -
        # only meaningful while self.state == STATE_COUNTDOWN, set each
        # update() and read by draw().
        self.countdown_number = None
        self.countdown_color = (0, 0, 0)
        # Rendering a big (COUNTDOWN_FONT_SIZE) antialiased font from
        # scratch is expensive on a Pi 3 - cheap enough once, but doing it
        # again on EVERY single frame (on top of the camera smoothscale and
        # flip already happening 30x/sec) can make individual frames slow
        # enough to blow straight past a whole STEP_SECONDS window, which
        # looked like the countdown reading "3-2-1" with 3 at full length
        # but 2 and 1 cut short or skipped entirely. Each distinct digit
        # only ever needs rendering once, then it's reused for the rest of
        # the process's life - see draw().
        self._countdown_label_cache = {}

    # -- state machine -------------------------------------------------

    def _enter_state(self, state):
        self.state = state
        self.state_started_at = time.monotonic()
        if state == STATE_FLASH:
            self._captured_this_flash = False
        elif state == STATE_COUNTDOWN:
            # Set step 0 immediately, rather than waiting for the next
            # update() call to compute it - otherwise the very first frame
            # drawn after entering COUNTDOWN still shows whatever number was
            # left over from the END of the *previous* countdown (always the
            # last entry, e.g. "1"), producing a one-frame flash of a wrong,
            # stale number before it corrects itself (reported as the
            # countdown reading "1-3-2-1-flash" instead of "3-2-1-flash").
            self.countdown_number, self.countdown_color = COUNTDOWN_STEPS[0]

    def update(self, triggered):
        now = time.monotonic()
        elapsed = now - self.state_started_at

        if self.state == STATE_IDLE:
            if triggered:
                self._enter_state(STATE_COUNTDOWN)

        elif self.state == STATE_COUNTDOWN:
            step_index = int(elapsed // STEP_SECONDS)
            if step_index >= len(COUNTDOWN_STEPS):
                self._enter_state(STATE_FLASH)
            else:
                self.countdown_number, self.countdown_color = COUNTDOWN_STEPS[step_index]

        elif self.state == STATE_FLASH:
            # Wait CAPTURE_DELAY_SECONDS before actually grabbing the frame
            # (see its definition above) - the screen has already been
            # showing full white since the moment FLASH started regardless
            # (see draw()), so this doesn't delay the visible flash itself,
            # only when the frame is read and saved.
            if not self._captured_this_flash and elapsed >= CAPTURE_DELAY_SECONDS:
                path = self.camera.capture()
                self.photos_taken_count += 1
                self._captured_this_flash = True
                # Hand the new photo to the carousel Pi, if one's
                # connected. Reading it back off disk (rather than
                # re-encoding the frame) keeps this in lockstep with
                # whatever actually got saved.
                if self.photo_link:
                    try:
                        with open(path, "rb") as f:
                            self.photo_link.push_photo(f.read())
                    except OSError as exc:
                        print(f"[main] Could not read back {path} to push: {exc}")
            # Don't leave FLASH until the photo has actually been captured,
            # even if that takes a bit longer than FLASH_SECONDS (happens
            # whenever CAPTURE_DELAY_SECONDS > FLASH_SECONDS) - the screen
            # just stays white a little longer in that case, which is
            # harmless and still reads as "the flash", just slightly longer.
            if self._captured_this_flash and elapsed >= FLASH_SECONDS:
                self._enter_state(STATE_COOLDOWN)

        elif self.state == STATE_COOLDOWN:
            if elapsed >= COOLDOWN_SECONDS:
                self._enter_state(STATE_IDLE)

    # -- rendering -------------------------------------------------

    def draw(self, screen, font, big_font, countdown_font):
        w, h = screen.get_size()

        if self.state == STATE_FLASH:
            # The "photo taken NOW" signal - no cross-Pi syncing needed
            # since it's all local.
            screen.fill((255, 255, 255))
            return

        frame = self.camera.latest_frame() if HAVE_CV2 else None
        if frame is not None:
            img = frame_to_surface(frame, flip=FLIP_LIVE_VIEW)
            img = pygame.transform.smoothscale(img, (w, h))
            screen.blit(img, (0, 0))
        else:
            screen.fill(BG_COLOR)
            label = big_font.render("Fotoboks klar!", True, TEXT_COLOR)
            screen.blit(label, label.get_rect(center=(w // 2, h // 2 - 20)))
            sub = font.render("Trykk museknappen for å ta bilde", True, MUTED_COLOR)
            screen.blit(sub, sub.get_rect(center=(w // 2, h // 2 + 30)))

        count_label = font.render(
            f"{self.photos_taken_count} bilder denne økten", True, TEXT_COLOR
        )
        screen.blit(count_label, (10, h - 30))

        if self.state == STATE_COUNTDOWN:
            # A big colored badge with the number on top, overlaid on the
            # mirror view - this is now the ONLY countdown feedback (see the
            # module docstring for why the Sense HAT was removed).
            radius = min(w, h) // 4
            pygame.draw.circle(screen, self.countdown_color, (w // 2, h // 2), radius)
            label = self._countdown_label_cache.get(self.countdown_number)
            if label is None:
                label = countdown_font.render(str(self.countdown_number), True, (255, 255, 255))
                self._countdown_label_cache[self.countdown_number] = label
            screen.blit(label, label.get_rect(center=(w // 2, h // 2)))

    def close(self):
        if self.photo_link:
            self.photo_link.stop()
        self.camera.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--test", action="store_true",
        help="Windowed dev mode: mouse click / space bar as trigger, "
             "on-screen LED preview, Esc quits instantly.",
    )
    args = parser.parse_args()

    pygame.init()

    if args.test:
        screen = pygame.display.set_mode(WINDOWED_SIZE)
        pygame.display.set_caption("Fotoboks (test mode)")
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)

    # Must come AFTER set_mode() - SDL2 has no actual window/video surface
    # until a display mode is set, and pygame.mouse.set_visible() needs one
    # to exist (otherwise: "pygame.error: video system not initialized").
    pygame.mouse.set_visible(False)

    font = pygame.font.SysFont("dejavusans", 22)
    big_font = pygame.font.SysFont("dejavusans", 40, bold=True)
    countdown_font = pygame.font.SysFont("dejavusans", COUNTDOWN_FONT_SIZE, bold=True)

    booth = Photobooth(test_mode=args.test)
    clock = pygame.time.Clock()
    esc_held_since = None

    running = True
    while running:
        clock.tick(FPS)
        try:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                booth.trigger.feed_pygame_event(event)
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    if args.test:
                        running = False
                    else:
                        esc_held_since = time.monotonic()
                if event.type == pygame.KEYUP and event.key == pygame.K_ESCAPE:
                    esc_held_since = None

            if esc_held_since and time.monotonic() - esc_held_since >= 3.0:
                running = False

            triggered = booth.trigger.poll()
            booth.update(triggered)
            booth.draw(screen, font, big_font, countdown_font)
            pygame.display.flip()
        except Exception as exc:
            # A transient hiccup (display/driver glitch, a camera read
            # error that slips past camera.py's own handling, etc.) must
            # not be allowed to kill the whole process - if it did, systemd
            # would restart main.py fresh, which stops the photobooth from
            # working at all until the restart completes, mid-event. Log it
            # and just retry next frame instead of crashing outright.
            print(f"[main] Unexpected error in main loop, continuing: {exc}")
            time.sleep(0.5)

    booth.close()
    pygame.quit()


if __name__ == "__main__":
    main()
