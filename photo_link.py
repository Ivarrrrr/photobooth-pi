"""
photo_link.py - pushes each newly captured photo to a second Pi's carousel
display (see carousel.py) over a plain TCP socket, the moment it's taken.

This only sends data when there's an actual new photo - once every several
seconds at most, never a continuous stream - so bandwidth/CPU needs are
trivial regardless of network quality. The live "mirror" view (what used to
be streamed continuously to a second Pi) now runs locally on this Pi
instead (see main.py's own draw()), since that's the part that actually
needed to be low-latency; the carousel is the part that can tolerate
network delay or a brief reconnect just fine.

Wire format: each pushed photo is a 4-byte big-endian length prefix
followed by that many bytes of JPEG data - one message per captured photo,
sent to whichever carousel Pi is currently connected (if any; if nobody's
connected when a photo is taken, that carousel Pi just won't show it until
the next one - the photo itself is always safely saved to local disk on
this Pi regardless, independent of any of this).
"""

import socket
import struct
import threading

HOST = "0.0.0.0"
PORT = 8765


class PhotoPushServer:
    """Runs in the background for the lifetime of the booth app. Accepts
    connections from carousel Pi(s) and pushes each captured photo out to
    all of them as it happens."""

    def __init__(self, host=HOST, port=PORT):
        self.host = host
        self.port = port
        self._stop = False
        self._server_socket = None
        self._clients = []
        self._clients_lock = threading.Lock()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self):
        self._server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_socket.bind((self.host, self.port))
        self._server_socket.listen(1)
        self._thread.start()
        print(f"[photo_link] Listening for a carousel Pi on {self.host}:{self.port}")

    def _accept_loop(self):
        while not self._stop:
            try:
                self._server_socket.settimeout(1.0)
                try:
                    conn, addr = self._server_socket.accept()
                except socket.timeout:
                    continue
                print(f"[photo_link] Carousel connected from {addr}")
                with self._clients_lock:
                    self._clients.append(conn)
            except OSError:
                break  # socket was closed by stop()

    def push_photo(self, jpeg_bytes):
        """Send one newly captured photo's JPEG bytes to every currently
        connected carousel Pi. Safe to call even if none are connected -
        it just does nothing in that case."""
        message = struct.pack(">I", len(jpeg_bytes)) + jpeg_bytes
        with self._clients_lock:
            still_connected = []
            for conn in self._clients:
                try:
                    conn.sendall(message)
                    still_connected.append(conn)
                except OSError:
                    print("[photo_link] A carousel connection dropped")
                    try:
                        conn.close()
                    except OSError:
                        pass
            self._clients = still_connected

    def stop(self):
        self._stop = True
        if self._server_socket:
            try:
                self._server_socket.close()
            except OSError:
                pass
        with self._clients_lock:
            for conn in self._clients:
                try:
                    conn.close()
                except OSError:
                    pass
            self._clients = []
        self._thread.join(timeout=1.0)
