"""Service lifecycle: single instance, socket activation, idle exit."""

from __future__ import annotations

import fcntl
import logging
import os
import signal
import threading
import time

from .app import App
from .server import UnixHTTPServer, systemd_socket
from .util import refuse_root

LOCK_BUSY = 75


def take_lock(cfg):
    os.makedirs(cfg.state_dir, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(cfg.state_dir, "service.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, cfg.socket_path.encode())
    return fd


def serve(cfg, adapter=None):
    refuse_root()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sock = systemd_socket()
    lock = take_lock(cfg)
    if lock is None and sock is not None:
        # A headless instance may still be running; give it a moment.
        for _ in range(20):
            time.sleep(0.25)
            lock = take_lock(cfg)
            if lock is not None:
                break
    if lock is None:
        print("MarvinOS Projects is already running for this user.", flush=True)
        return LOCK_BUSY
    app = App(cfg, adapter)
    srv = UnixHTTPServer(cfg.socket_path, app.router, sock=sock, max_body=cfg.limits.max_body)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    srv.start()
    try:
        while not stop.wait(min(1.0, max(0.05, cfg.idle_seconds / 4)) if cfg.idle_seconds else 1.0):
            if cfg.idle_seconds and srv.idle_for() > cfg.idle_seconds and not app.busy():
                break
    finally:
        app.db.wake()
        srv.stop()
        app.close()
        os.close(lock)
    return 0
