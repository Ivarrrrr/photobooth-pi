#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fotoboks (photobooth) - photo carousel for a SECOND Raspberry Pi.

Connects to the capture Pi (main.py) over a direct point-to-point Ethernet
cable (no Wi-Fi/router - see the README's "Two-Pi setup" section) and
receives each newly taken photo the moment it's captured (see
photo_link.py on the other end), then shows the same "hold the newest one
for a while, then rotate through everything taken so far" carousel that
used to live directly on the capture Pi, before the live mirror view moved
there instead.

This only ever receives one photo every several seconds at most - never a
continuous video stream - so it's essentially unaffected by network
hiccups: a brief disconnect just means it catches up once reconnected
(automatically, every couple of seconds), nothing is lost - the original
photo is always safely saved on the capture Pi's local disk regardless of
whether this Pi ever sees it.

The photo list only grows for as long as this process keeps running - it
resets (starts empty again) when carousel.py itself restarts/reboots, not
when the network connection merely drops and reconnects.

Run with --test on a Mac/Linux dev machine for a windowed version; point it
at wherever photo_link.py is actually running with --host/--port.
"""

import argparse
import io
import socket
import struct
import threading
import time

import pygame

RECONNECT_DELAY_SECONDS = 2.0
WINDOWED_SIZE = (960, 540)
BG_COLOR = (12, 12, 16)
TEXT_COLOR = (230, 230, 230)
FPS = 30

SLIDESHOW_SECONDS = 4.0             # how long each photo shows during normal rotation
NEW_PHOTO_HOLD_SECONDS = 15.0       # how long a just-received photo stays up before rotation resumes


class PhotoReceiver:
    """Background thread: keeps a connection to the capture Pi alive,
    reconnecting automatically if it drops, and appends every received
    photo (as raw JPEG bytes) to a shared list."""

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.photos = []            # list of raw JPEG bytes, in arrival order
        self._lock = threading.Lock()
        self._connected = False
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop:
            try:
                with socket.create_connection((self.host, self.port), timeout=5) as sock:
                    # The 5s timeout above is only meant for establishing the
                    # connection itself. socket.create_connection() leaves
                    # that same timeout set on the resulting socket, though -
                    # if left as-is, recv() in _read_photos would wrongly
                    # time out (and trigger an unnecessary reconnect) during
                    # any idle gap longer than 5s, which is the normal case
                    # between photos. Reset to blocking indefinitely now that
                    # we're past connecting.
                    sock.settimeout(None)
                    self._enable_keepalive(sock)
                    self._connected = True
                    print(f"[carousel] Connected to {self.host}:{self.port}")
                    self._read_photos(sock)
            except Exception as exc:
                # Broad on purpose, not just OSError - this background
                # thread is the only path from "Pi 1 sent a photo" to "it
                # shows up here", so an unexpected exception of any kind
                # (not just a connection-level one) must never be allowed
                # to silently kill it and stop updates forever. Same
                # philosophy as trigger.py's retry loop.
                print(f"[carousel] Connection to {self.host}:{self.port} failed: {exc}")
            self._connected = False
            time.sleep(RECONNECT_DELAY_SECONDS)

    @staticmethod
    def _enable_keepalive(sock):
        """Without this, a connection that dies silently - the capture Pi
        reboots or its service restarts, a NAT/DHCP hiccup on the shared
        Ethernet link, a brief cable unplug - can leave recv() in
        _read_photos() blocked forever with no error and no FIN/RST ever
        arriving, since sock.settimeout(None) above makes it wait
        indefinitely for the next photo on purpose. The carousel would then
        just sit frozen showing whichever photos it already had (reported as
        "showing an old series, the connection is broken") with no reconnect
        attempt ever triggered, because nothing ever told it the connection
        was actually dead. TCP keepalive makes the OS itself probe the
        connection periodically and raise an error here if the peer stops
        responding, so the normal reconnect loop in _run() can take over."""
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # Linux-specific tuning: start probing after 3s idle, every 2s, give
        # up after 3 missed probes - about 9s total to detect a dead peer,
        # instead of the OS default of ~2 hours. Not available on macOS
        # (--test mode there just falls back to the OS default timing).
        for opt_name, value in (("TCP_KEEPIDLE", 3), ("TCP_KEEPINTVL", 2), ("TCP_KEEPCNT", 3)):
            opt = getattr(socket, opt_name, None)
            if opt is not None:
                sock.setsockopt(socket.IPPROTO_TCP, opt, value)

    def _read_photos(self, sock):
        while not self._stop:
            header = self._recv_exact(sock, 4)
            if header is None:
                return
            (length,) = struct.unpack(">I", header)
            data = self._recv_exact(sock, length)
            if data is None:
                return
            with self._lock:
                self.photos.append(data)

    @staticmethod
    def _recv_exact(sock, n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def snapshot(self):
        """A copy of the photo list so far - safe to read/index without
        worrying about a background append changing it underneath you."""
        with self._lock:
            return list(self.photos)

    def is_connected(self):
        return self._connected

    def stop(self):
        self._stop = True


class Carousel:
    """The same rotation logic that used to live directly in main.py's
    Photobooth class, now driven by received photos instead of locally
    captured ones: show the newest photo for a while, then rotate through
    everything received so far."""

    def __init__(self):
        self.index = 0
        self.started_at = time.monotonic()
        self.hold_seconds = SLIDESHOW_SECONDS
        self._known_count = 0
        self._surface_cache = {}

    def update(self, photos):
        now = time.monotonic()

        if len(photos) > self._known_count:
            # One or more new photos arrived - jump straight to the
            # newest one and hold it longer than the normal rotation pace.
            self._known_count = len(photos)
            self.index = len(photos) - 1
            self.started_at = now
            self.hold_seconds = NEW_PHOTO_HOLD_SECONDS
            return

        if photos and now - self.started_at >= self.hold_seconds:
            self.index = (self.index + 1) % len(photos)
            self.started_at = now
            self.hold_seconds = SLIDESHOW_SECONDS

    def current_surface(self, photos, size):
        if not photos:
            return None
        # The photo list only ever grows (append-only), so a given index
        # always maps to the same bytes for the life of this process -
        # safe to cache by index alone.
        cached = self._surface_cache.get(self.index)
        if cached is not None:
            return cached
        try:
            img = pygame.image.load(io.BytesIO(photos[self.index]), "photo.jpg")
            img = pygame.transform.smoothscale(img, size)
        except Exception as exc:
            print(f"[carousel] Could not decode photo {self.index}: {exc}")
            return None
        self._surface_cache[self.index] = img
        return img


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--host", default="10.10.10.1",
        help="IP address of the capture Pi (default: 10.10.10.1, see README)",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--test", action="store_true",
        help="Windowed dev mode; Esc quits instantly.",
    )
    args = parser.parse_args()

    receiver = PhotoReceiver(args.host, args.port)
    carousel = Carousel()

    pygame.init()
    if args.test:
        screen = pygame.display.set_mode(WINDOWED_SIZE)
        pygame.display.set_caption("Fotoboks - karusell (test mode)")
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)

    # Must come AFTER set_mode() - SDL2 has no actual window/video surface
    # until a display mode is set, and pygame.mouse.set_visible() needs one
    # to exist (otherwise: "pygame.error: video system not initialized").
    pygame.mouse.set_visible(False)

    font = pygame.font.SysFont("dejavusans", 22)
    big_font = pygame.font.SysFont("dejavusans", 40, bold=True)
    clock = pygame.time.Clock()
    esc_held_since = None
    running = True

    while running:
        clock.tick(FPS)
        try:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    if args.test:
                        running = False
                    else:
                        esc_held_since = time.monotonic()
                if event.type == pygame.KEYUP and event.key == pygame.K_ESCAPE:
                    esc_held_since = None
            if esc_held_since and time.monotonic() - esc_held_since >= 3.0:
                running = False

            photos = receiver.snapshot()
            carousel.update(photos)

            screen.fill(BG_COLOR)
            w, h = screen.get_size()

            if photos:
                img = carousel.current_surface(photos, (w, h))
                if img is not None:
                    screen.blit(img, (0, 0))
            else:
                status = ("Kobler til fotoboks..." if not receiver.is_connected()
                           else "Venter på første bilde...")
                label = big_font.render(status, True, TEXT_COLOR)
                screen.blit(label, label.get_rect(center=(w // 2, h // 2)))

            count_label = font.render(f"{len(photos)} bilder denne økten", True, TEXT_COLOR)
            screen.blit(count_label, (10, h - 30))

            pygame.display.flip()
        except Exception as exc:
            # A transient display/driver hiccup (e.g. the HDMI cable
            # glitching for an instant) must not be allowed to kill the
            # whole process - if it did, systemd would restart carousel.py
            # fresh, wiping the in-memory photo list and visibly "resetting"
            # the gallery mid-session (reported: "the display lost
            # connection, and the loop display got reset, losing photos
            # from before the drop"), even though nothing about the photos
            # themselves was ever actually lost on Pi 1. receiver's own
            # reconnect loop (see PhotoReceiver._run) already handles real
            # TCP drops without touching the photo list at all - this is
            # purely about not letting anything else (rendering, events)
            # take the whole app down with it. Log it and just retry next
            # frame instead of crashing.
            print(f"[carousel] Unexpected error in main loop, continuing: {exc}")
            time.sleep(0.5)

    receiver.stop()
    pygame.quit()


if __name__ == "__main__":
    main()
