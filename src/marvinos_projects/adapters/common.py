"""File API calls shared by the native and interim adapters."""

from __future__ import annotations

import contextlib
import threading
import time
from urllib.parse import quote

from ..errors import BackendError
from .base import Adapter, strip_thinking


class FileAPIAdapter(Adapter):
    def __init__(self, api, cfg, features=()):
        self.api, self.cfg = api, cfg
        self.features = frozenset(features)
        self._cache = None
        self._lock = threading.Lock()

    def actions(self):
        with self._lock:
            if self._cache and time.monotonic() - self._cache[0] < 30:
                return self._cache[1]
            acts = self._load_actions()
            self._cache = (time.monotonic(), acts)
            return acts

    def invalidate(self):
        self._cache = None

    def _chat(self, messages, *, model="", max_tokens=2048, temperature=0.4, priority="interactive", timeout=250):
        body = {"role": "text", "priority": priority, "model": model or "", "messages": messages,
                "stream": False, "options": {"temperature": temperature, "num_predict": max_tokens}}
        data = self.api.post("/llm/chat", body, timeout=timeout)
        text = strip_thinking(str((data.get("message") or {}).get("content") or data.get("response") or ""))
        if not text:
            raise BackendError(502, "The language model returned an empty reply")
        return text, str(data.get("model") or model or "")

    def chat(self, messages, *, model="", max_tokens=2048, temperature=0.2):
        return self._chat(messages, model=model, max_tokens=max_tokens, temperature=temperature)[0]

    def gpu_busy(self):
        try:
            s = self.api.get("/gpu/session", timeout=10)
        except BackendError:
            return ""
        return str(s.get("owner") or "another app") if s.get("active") else ""

    def deep_available(self):
        try:
            t = self.api.get("/chat/tools")
        except BackendError as exc:
            return False, exc.detail
        if t.get("available"):
            return True, ""
        return False, str((t.get("deep_setup") or {}).get("reason") or "No deep thinking model is installed")

    def deep_think(self, prompt, context=None):
        # The dedicated deep-thinking route answers one prompt and runs no tools.
        body = {"mode": "both"}
        if context and "chat" in self.features:
            body["project_id"] = context["id"]
        sid = quote(str(self.api.post("/chat/sessions", body, timeout=20).get("id") or ""), safe="")
        if not sid:
            raise BackendError(502, "Could not start a deep thinking session")
        try:
            self.api.post(f"/chat/sessions/{sid}/tools", {"deep_thinking": True}, timeout=30)
            data = self.api.post(f"/chat/sessions/{sid}/deep-thinking",
                                 {"prompt": prompt[:48000], "reasoning_effort": "medium", "confirm": True},
                                 timeout=2800)
            return strip_thinking(str(data.get("answer") or ""))
        finally:
            with contextlib.suppress(BackendError):
                self.api.call("DELETE", f"/chat/sessions/{sid}", timeout=20)

    def options(self):
        out = {"chat_models": [], "voices": []}
        with contextlib.suppress(BackendError):
            t = self.api.get("/chat/tools", timeout=10)
            out["chat_models"] = [{"id": m.get("name"), "label": m.get("label") or m.get("name")}
                                  for m in t.get("chat_models") or [] if isinstance(m, dict)]
        with contextlib.suppress(BackendError):
            v = self.api.get("/tts/v1/voices", timeout=10)
            out["voices"] = [{"id": m.get("id"), "label": m.get("label") or m.get("id")}
                             for m in v.get("voices") or [] if isinstance(m, dict) and m.get("available", True)][:300]
        return out

    def index(self, project_id, files):
        if "indexing" in self.features and files:
            with contextlib.suppress(BackendError):
                self.api.post("/actions/index", {"project_id": project_id, "files": files}, timeout=15)

    def open_chat(self, context):
        if "chat" in self.features:
            return self.api.post("/chat/launch", {"project_id": context["id"]}, timeout=20)
        return self.api.post("/chat/launch", {"ask_path": context["root"]}, timeout=20)
