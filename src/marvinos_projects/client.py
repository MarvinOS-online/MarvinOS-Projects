"""Client for the per-user service, starting it when needed."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from . import httpunix
from .config import Config
from .errors import BackendError, ProjectsError


class Client:
    def __init__(self, cfg: Config | None = None, autostart=True):
        self.cfg = cfg or Config.from_env()
        self.sock = self.cfg.socket_path
        self.autostart = autostart

    def _other(self):
        try:
            with open(os.path.join(self.cfg.state_dir, "service.lock"), encoding="utf-8") as fh:
                path = fh.read(4096).strip()
        except OSError:
            return None
        try:
            if path and path != self.sock and os.stat(path).st_uid == os.getuid():
                return path
        except OSError:
            pass
        return None

    def _alive(self, sock):
        try:
            return httpunix.request(sock, "GET", "/projects/health", timeout=10).status == 200
        except BackendError:
            return False

    def ensure(self):
        if self._alive(self.sock):
            return
        other = self._other()
        if other and self._alive(other):
            self.sock = other
            return
        if not self.autostart:
            raise ProjectsError(503, "The MarvinOS Projects service is not running")
        env = dict(os.environ)
        pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["MARVINOS_PROJECTS_SOCKET"] = self.sock
        env["MARVINOS_PROJECTS_STATE"] = self.cfg.state_dir
        os.makedirs(self.cfg.state_dir, mode=0o700, exist_ok=True)
        name = os.path.join(self.cfg.state_dir, "service.log")
        if os.path.isfile(name) and os.path.getsize(name) > 5 << 20:
            os.replace(name, name + ".1")
        logf = os.fdopen(os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "ab")
        proc = subprocess.Popen([sys.executable, "-m", "marvinos_projects", "serve"], env=env, cwd="/",
                                stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, start_new_session=True)
        logf.close()
        for _ in range(100):
            if self._alive(self.sock):
                return
            if proc.poll() is not None:
                other = self._other()
                if other and self._alive(other):
                    self.sock = other
                    return
                break
            time.sleep(0.1)
        raise ProjectsError(503, f"Could not start the MarvinOS Projects service. See {logf.name}")

    def raw(self, method, path, body=None, query=None, timeout=120, headers=None):
        h = {"X-Projects-Request": "1", **(headers or {})}
        if method != "GET" and body is None:
            body = {}
        try:
            return httpunix.request(self.sock, method, path, body, query=query, headers=h, timeout=timeout)
        except BackendError as exc:
            if exc.status != 503 or exc.unknown:
                raise
            self.ensure()
            return httpunix.request(self.sock, method, path, body, query=query, headers=h, timeout=timeout)

    def call(self, method, path, body=None, /, **query):
        r = self.raw(method, "/projects" + path, body, query or None)
        data = r.json()
        if not isinstance(data, dict):
            raise ProjectsError(502, "The service sent an unexpected reply")
        if r.status >= 400:
            extra = {k: v for k, v in data.items() if k not in ("detail", "code", "status", "self")}
            raise ProjectsError(r.status, data.get("detail", "Request failed"), code=data.get("code", ""), **extra)
        return data

    def get(self, path, /, **q):
        return self.call("GET", path, None, **q)

    def post(self, path, body=None):
        return self.call("POST", path, body or {})
