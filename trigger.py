"""
trigger.py - reads the "take a photo" trigger.

On the real Pi, the trigger is any Bluetooth mouse click, or a button press
on a dedicated Bluetooth "shutter remote" clicker (the cheap ones sold
everywhere for phone selfies) - any number of either, all doing the same
thing, can be paired and connected at once. We read them straight from the
Linux input layer (evdev), not through pygame/SDL, so it works no matter
which SDL video driver ends up driving the screen (fbcon or kmsdrm) - mouse
support inside SDL's framebuffer backends is flaky, reading evdev directly
is not.

On a dev machine (--test mode, or any machine without evdev / a real
trigger device attached), we fall back to reading clicks and the space bar
through pygame's own event queue, so the whole state machine can be
developed and tested without a Pi or any Bluetooth device at hand.
"""

import queue
import threading

try:
    import evdev
    from evdev import ecodes
    HAVE_EVDEV = True
except ImportError:
    HAVE_EVDEV = False

# Dedicated Bluetooth shutter-remote clickers almost always pair as a tiny
# Bluetooth *keyboard* and send one of these keys when pressed - most
# commonly KEY_VOLUMEUP. Any device reporting any of these counts as a
# trigger device too, alongside ordinary mouse buttons - add more names
# here if a specific remote you have uses a different key (unplug/replug it
# and check `evtest` or `dmesg` on the Pi to find out which).
REMOTE_KEY_NAMES = ["KEY_VOLUMEUP", "KEY_VOLUMEDOWN", "KEY_CAMERA", "KEY_PLAYPAUSE"]

# These REMOTE_KEY_NAMES keys are common enough that two kinds of device
# report them *without* being an actual shutter-remote clicker, and would
# otherwise be wrongly picked up as a trigger:
#
#  1. A real full-size keyboard (wired or Bluetooth) almost always declares
#     volume/media keys as capabilities even if you never press them - so a
#     device is only treated as a "remote clicker" if it does NOT also look
#     like a full alphanumeric keyboard (i.e. it doesn't have ordinary
#     letter/space/enter keys too). A dedicated clicker only ever exposes a
#     handful of keys; a real keyboard exposes hundreds.
#  2. The Raspberry Pi's own HDMI-CEC virtual input device (named
#     "vc4-hdmi-..." or similar) exposes a whole TV-remote keymap - volume,
#     play/pause, etc. - as capabilities, purely because the *hardware*
#     supports receiving CEC remote commands over the HDMI cable, not
#     because anything is actually pressing buttons. Excluded by name.
FULL_KEYBOARD_INDICATOR_NAMES = ["KEY_A", "KEY_SPACE", "KEY_ENTER", "KEY_ESC"]
EXCLUDED_NAME_SUBSTRINGS = ["hdmi"]


def _resolve_trigger_codes():
    codes = set()
    if HAVE_EVDEV:
        codes.update([ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE])
        for name in REMOTE_KEY_NAMES:
            code = getattr(ecodes, name, None)
            if code is not None:
                codes.add(code)
    return codes


def _resolve_full_keyboard_codes():
    codes = set()
    if HAVE_EVDEV:
        for name in FULL_KEYBOARD_INDICATOR_NAMES:
            code = getattr(ecodes, name, None)
            if code is not None:
                codes.add(code)
    return codes


TRIGGER_CODES = _resolve_trigger_codes()
FULL_KEYBOARD_CODES = _resolve_full_keyboard_codes()


class Trigger:
    """A non-blocking "did the trigger fire since I last checked?" source."""

    RETRY_SECONDS = 3.0

    def __init__(self, force_pygame=False):
        self._queue = queue.Queue()
        self._use_evdev = HAVE_EVDEV and not force_pygame

        if self._use_evdev:
            thread = threading.Thread(target=self._find_and_listen_loop, daemon=True)
            thread.start()

    def _find_and_listen_loop(self):
        """Keeps retrying to find a mouse-like evdev device instead of
        giving up after a single check - the Bluetooth mouse can easily
        take a few seconds longer to reconnect than this app takes to
        start, especially right after a reboot. Also re-searches if the
        mouse ever disconnects mid-run (see _evdev_loop).

        This is the only thing standing between "someone clicks the mouse"
        and "a photo gets taken" on the real Pi, so it must never silently
        die - any unexpected exception is caught, logged, and treated the
        same as "device not found yet, try again" rather than killing the
        background thread. pygame mouse/space bar keeps working as a
        fallback the whole time regardless (see feed_pygame_event)."""
        import time
        while True:
            try:
                devices = self._find_trigger_devices()
                if devices:
                    names = ", ".join(d.name for d in devices)
                    print(f"[trigger] Listening for clicks/presses on: {names}")
                    self._evdev_loop(devices)  # returns if all devices drop out
                    print("[trigger] Lost the trigger device(s) - "
                          "searching again...")
                else:
                    print(
                        "[trigger] No mouse- or remote-like evdev device "
                        "found yet (is it paired & connected?) - retrying "
                        f"every {self.RETRY_SECONDS:.0f}s (pygame mouse/space "
                        "bar still works as a fallback meanwhile)."
                    )
            except Exception as exc:
                print(f"[trigger] Unexpected error, will keep retrying: {exc}")
            time.sleep(self.RETRY_SECONDS)

    @staticmethod
    def _find_trigger_devices():
        """Any evdev device that reports a mouse button (left/right/middle
        click) counts as a trigger device outright. A device that reports
        one of REMOTE_KEY_NAMES *also* counts, UNLESS it looks like a full
        keyboard (has ordinary letter/space/enter keys too) or its name
        looks like the Pi's own HDMI-CEC virtual device - both of those
        would otherwise cause false positives (a real keyboard or an idle
        HDMI port, not an actual button press). Any number of genuine mice
        and/or shutter remotes can be connected at once; all of them do the
        same thing."""
        found = []
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            caps = dev.capabilities().get(ecodes.EV_KEY, [])
            cap_set = set(caps)

            has_mouse_button = bool(
                {ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE} & cap_set
            )
            has_remote_key = bool(
                (TRIGGER_CODES - {ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE})
                & cap_set
            )
            looks_like_full_keyboard = bool(FULL_KEYBOARD_CODES & cap_set)
            name_excluded = any(
                s in dev.name.lower() for s in EXCLUDED_NAME_SUBSTRINGS
            )

            if has_mouse_button or (
                has_remote_key and not looks_like_full_keyboard and not name_excluded
            ):
                found.append(dev)
        return found

    def _evdev_loop(self, devices):
        """Listens on `devices` until every one of them has disconnected,
        then returns (letting _find_and_listen_loop search again)."""
        import selectors
        sel = selectors.DefaultSelector()
        active = list(devices)
        for dev in active:
            sel.register(dev, selectors.EVENT_READ)

        while active:
            for key, _ in sel.select(timeout=1.0):
                dev = key.fileobj
                try:
                    for event in dev.read():
                        if (
                            event.type == ecodes.EV_KEY
                            and event.code in TRIGGER_CODES
                            and event.value == 1  # 1 = key/button down
                        ):
                            self._queue.put(True)
                except BlockingIOError:
                    continue
                except OSError:
                    # Device disconnected (e.g. Bluetooth dropped out) -
                    # stop watching it; if that was the last one, this
                    # method returns and the caller searches again.
                    try:
                        sel.unregister(dev)
                    except KeyError:
                        pass
                    if dev in active:
                        active.remove(dev)

    def feed_pygame_event(self, event):
        """Call once per pygame event from the main loop. Used as the sole
        trigger path in --test mode, and as a harmless extra input path
        on the real Pi too (e.g. a USB mouse plugged in for debugging)."""
        import pygame
        if event.type == pygame.MOUSEBUTTONDOWN:
            self._queue.put(True)
        elif event.type == pygame.KEYDOWN and event.key == pygame.K_SPACE:
            self._queue.put(True)

    def poll(self):
        """Returns True once if the trigger fired since the last poll()."""
        fired = False
        try:
            while True:
                self._queue.get_nowait()
                fired = True
        except queue.Empty:
            pass
        return fired
