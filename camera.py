"""
camera.py - grabs one photo from the USB webcam at the moment of the white
LED flash, and saves it straight to local disk. Nothing is ever uploaded or
sent anywhere - there is no networking code in this project at all.

A background thread continuously reads frames from the camera for as long
as the app runs (see _reader_loop), and capture() just grabs whatever the
most recently read frame is. This matters because the booth only actually
*uses* the camera once every several seconds (one photo per button press) -
many USB webcams/V4L2 drivers keep an internal frame queue that fills up
while nobody's reading it, so a capture() that only calls read() once (or
even discards a couple of frames first) can hand back a frame that's
several seconds stale - which looks exactly like "the previous photo", not
"right now". Continuously draining the camera in the background avoids any
backlog ever building up, so capture() always gets an up-to-the-moment
frame.

Falls back to a generated placeholder frame when no camera is available
(e.g. running --test on a laptop without camera permission granted, or
before the USB webcam is plugged into the Pi), so the rest of the
pipeline - saving files, building the on-screen slideshow - can still be
exercised end-to-end during development.
"""

import os
import sys
import threading
import time
from datetime import datetime

try:
    import cv2
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False


class Camera:
    def __init__(self, index=0, capture_size=(1280, 720), photos_dir="photos"):
        self.photos_dir = photos_dir
        os.makedirs(self.photos_dir, exist_ok=True)
        self._cap = None
        self._latest_frame = None
        self._frame_lock = threading.Lock()
        self._stop = False
        self._reader_thread = None

        if HAVE_CV2:
            # On Linux (the Pi), force the V4L2 backend explicitly rather
            # than letting OpenCV auto-pick one. Some Raspberry Pi OS
            # builds of python3-opencv default to a GStreamer-based backend
            # for USB webcams, and its auto-generated pipeline can fail to
            # negotiate a format/resolution ("GStreamer: pipeline have not
            # been created") even though the camera itself works fine over
            # plain V4L2. Elsewhere (e.g. testing on a Mac), there's no
            # V4L2 at all, so just use whatever default backend OpenCV
            # picks there (typically AVFoundation).
            if sys.platform.startswith("linux"):
                cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
                if not cap.isOpened():
                    cap = cv2.VideoCapture(index)  # fall back to the default backend
            else:
                cap = cv2.VideoCapture(index)
            if capture_size:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, capture_size[0])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, capture_size[1])
            # Ask the driver to keep as small an internal buffer as
            # possible - not every backend honors this, but it doesn't hurt
            # to ask, and it reduces how much backlog the reader thread
            # below ever has to catch up on.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if cap.isOpened():
                self._cap = cap
                self._reader_thread = threading.Thread(
                    target=self._reader_loop, daemon=True
                )
                self._reader_thread.start()
            else:
                print(f"[camera] Could not open camera index {index} - "
                      "will save placeholder frames instead.")
        else:
            print("[camera] OpenCV (cv2) not installed - "
                  "will save placeholder frames instead.")

    def _reader_loop(self):
        """Runs for the lifetime of the app: continuously reads frames as
        fast as the camera will give them, always overwriting
        _latest_frame. This is what keeps the camera's own buffer drained
        so capture() is never stuck handing back an old, stale frame."""
        while not self._stop:
            ok, frame = self._cap.read()
            if ok:
                with self._frame_lock:
                    self._latest_frame = frame
            else:
                time.sleep(0.05)

    def latest_frame(self):
        """A copy of the most recently read frame (a numpy array), or None
        if the camera isn't available / hasn't produced a frame yet. Used
        both by capture() below and by stream_server.py to serve the live
        view to a second Pi."""
        with self._frame_lock:
            return None if self._latest_frame is None else self._latest_frame.copy()

    def capture(self):
        """Save whatever the most recently read frame is right now to
        <photos_dir>/<YYYY-MM-DD>/<HH-MM-SS>.jpg, and return the path."""
        now = datetime.now()
        day_dir = os.path.join(self.photos_dir, now.strftime("%Y-%m-%d"))
        os.makedirs(day_dir, exist_ok=True)
        path = os.path.join(day_dir, now.strftime("%H-%M-%S") + ".jpg")

        frame = self.latest_frame()
        if frame is not None:
            cv2.imwrite(path, frame)
        else:
            self._save_placeholder(path)
        return path

    def _save_placeholder(self, path):
        """No real camera available - write a clearly-labeled placeholder
        image so the slideshow/test pipeline still has something to show."""
        if HAVE_CV2:
            import numpy as np
            img = np.full((480, 640, 3), 60, dtype="uint8")
            cv2.putText(img, "NO CAMERA", (150, 230), cv2.FONT_HERSHEY_SIMPLEX,
                        1.2, (255, 255, 255), 2)
            cv2.putText(img, datetime.now().strftime("%H:%M:%S"), (220, 280),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2)
            cv2.imwrite(path, img)
        else:
            # No OpenCV at all - fall back to pygame just so a valid image
            # file exists and nothing downstream crashes.
            import pygame
            surf = pygame.Surface((640, 480))
            surf.fill((60, 60, 60))
            pygame.image.save(surf, path)

    def close(self):
        self._stop = True
        if self._reader_thread:
            self._reader_thread.join(timeout=1.0)
        if self._cap:
            self._cap.release()
