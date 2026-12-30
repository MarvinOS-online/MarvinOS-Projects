"""Adapter selection with capability detection."""

from __future__ import annotations

import threading
import time

from .. import CONTRACT_VERSION, catalog
from ..errors import BackendError
from ..httpunix import FileAPI
from .base import Adapter
from .interim import InterimAdapter
from .native import NativeAdapter


class Offline(Adapter):
    def __init__(self, reason):
        self.reason = reason

    def actions(self):
        return [catalog.unavailable(k, self.reason) for k in catalog.ACTIONS]

    def execute(self, job, ctl):
        raise BackendError(503, self.reason)

    def chat(self, messages, **kw):
        raise BackendError(503, self.reason)

    def open_chat(self, context):
        raise BackendError(503, self.reason)

    def deep_available(self):
        return False, self.reason


def detect(cfg, store, files) -> Adapter:
    api = FileAPI(cfg.file_api_socket, cfg.token_file)
    features = set()
    try:
        api.get("/gpu/session", timeout=10)
    except BackendError as exc:
        if exc.status in (401, 403, 503) or exc.unknown:
            return Offline(f"MarvinOS File API is not reachable. {exc.detail}")
    if cfg.adapter != "interim":
        try:
            caps = api.get("/projects/capabilities", timeout=10)
            if caps.get("contract_version") == CONTRACT_VERSION:
                offered = caps.get("features")
                features = {f for f in offered if isinstance(f, str)} if isinstance(offered, list) else set()
        except BackendError:
            pass
        if "actions" not in features and cfg.adapter == "native":
            features.add("actions")
    interim = InterimAdapter(api, cfg, store, files, features)
    if "actions" in features:
        return NativeAdapter(api, cfg, features, fallback=interim)
    return interim


class Selector:
    """Holds the current adapter and re-detects while File API is offline."""

    def __init__(self, cfg, store, files, fixed=None):
        self.args, self.fixed = (cfg, store, files), fixed
        self._a, self._t = fixed, 0.0
        self._lock = threading.Lock()

    def get(self) -> Adapter:
        if self.fixed:
            return self.fixed
        with self._lock:
            age = time.monotonic() - self._t
            if self._a is None or (self._a.name == "none" and age > 5) or (self._a.name == "interim" and age > 600):
                self._a, self._t = detect(*self.args), time.monotonic()
            return self._a
