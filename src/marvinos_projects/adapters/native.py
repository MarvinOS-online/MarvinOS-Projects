"""Adapter for the /actions registry and job API."""

from __future__ import annotations

import contextlib
import time
from urllib.parse import quote

from .. import catalog
from ..errors import BackendError, Cancelled
from .base import Detached, Unknown, result
from .common import FileAPIAdapter

DONE = {"succeeded", "failed", "cancelled", "interrupted"}


class NativeAdapter(FileAPIAdapter):
    name = "native"

    def __init__(self, api, cfg, features=(), fallback=None):
        super().__init__(api, cfg, features)
        self.fallback = fallback
        self.native_ids: set[str] = set()
        self.wait = 5
        self.poll = 0.2

    def _load_actions(self):
        data = self.api.get("/actions", timeout=40)
        acts = {}
        for e in data.get("actions") or []:
            a = catalog.merge(e)
            if a:
                acts[a["id"]] = a
        self.native_ids = set(acts)
        missing = [k for k in catalog.ACTIONS if k not in acts]
        if self.fallback and (missing or not any(k.startswith("office.") for k in acts)):
            for a in self.fallback.actions():
                acts.setdefault(a["id"], a)
        for k in catalog.ACTIONS:
            acts.setdefault(k, catalog.unavailable(k, "This version of MarvinOS does not offer this action"))
        return list(acts.values())

    def _is_native(self, action):
        if not self.native_ids:
            self.actions()
        return action in self.native_ids or self.fallback is None

    def execute(self, job, ctl):
        if not self._is_native(job.action):
            return self.fallback.execute(job, ctl)
        body = {"project_id": job.project_id, "params": job.params, "idempotency_key": job.key,
                "priority": job.priority, "on_busy": "reject", "consent": job.consent,
                "web_confirmed": job.web_confirmed, "origin": job.origin}
        for k in ("output_subfolder", "output_name", "batch"):
            if getattr(job, k) and (k != "batch" or "batches" in self.features):
                body[k] = getattr(job, k)
        d = None
        for attempt in range(4):
            try:
                d = self.api.post(f"/actions/{quote(job.action, safe='.')}/jobs", body, timeout=60)
                break
            except BackendError as exc:
                # The idempotency key makes resubmitting safe.
                if not exc.unknown:
                    raise
                if attempt == 3:
                    raise Unknown() from None
                ctl.sleep(1 + attempt)
        return self._follow(d, ctl)

    def recover(self, job, ctl):
        if not self._is_native(job.action):
            return self.fallback.recover(job, ctl)
        try:
            jobs = self.api.get("/actions/jobs", idempotency_key=job.key).get("jobs") or []
        except BackendError as exc:
            raise BackendError(503, exc.detail) from None
        if not jobs:
            return None
        return self._follow(jobs[0], ctl)

    def _follow(self, d, ctl):
        jid = str(d.get("job_id") or "")
        if not jid:
            raise BackendError(502, "File API returned no job")
        ctl.started(jid)
        url = f"/actions/jobs/{quote(jid, safe='')}"
        waiting, misses = False, 0
        try:
            while d.get("status") not in DONE:
                if ctl.stopping:
                    raise Detached()
                ctl.check()
                now_waiting = d.get("status") == "waiting_gpu"
                if now_waiting != waiting:
                    waiting = now_waiting
                    ctl.waiting(waiting)
                t0 = time.monotonic()
                try:
                    d = self.api.get(url, timeout=self.wait + 20, wait_seconds=self.wait)
                    misses = 0
                except BackendError as exc:
                    if exc.status == 404:
                        raise Unknown() from None
                    misses += 1
                    if misses > 20:
                        raise Unknown() from None
                    ctl.sleep(min(30, misses * 2))
                    continue
                if d.get("status") not in DONE and time.monotonic() - t0 < 0.05:
                    ctl.sleep(self.poll)
        except (Cancelled, BackendError):
            with contextlib.suppress(BackendError):
                self.api.post(url + "/cancel", {}, timeout=15)
            raise
        finally:
            if waiting:
                ctl.waiting(False)
        st = d.get("status")
        if st == "succeeded":
            r = d.get("result") or {}
            out = r.get("output")
            if not isinstance(out, dict):
                raise BackendError(502, "File API returned no output", retryable=False)
            return result(out, [f for f in r.get("files") or [] if isinstance(f, dict)],
                          str(r.get("model") or ""), [str(w) for w in r.get("warnings") or []])
        if st == "interrupted":
            raise Unknown()
        if st == "cancelled":
            raise BackendError(409, "The job was cancelled outside this workflow", retryable=False)
        e = d.get("error") or {}
        status = e.get("status") if isinstance(e.get("status"), int) else 502
        raise BackendError(status, str(e.get("detail") or "The job failed"), retryable=e.get("retryable"))

    def events(self, after=0, wait=0):
        """Job events from File API after a sequence number."""
        d = self.api.get("/actions/events", timeout=wait + 20, after=after, wait_seconds=wait)
        return {"events": [e for e in d.get("events") or [] if isinstance(e, dict)],
                "next": d.get("next") if isinstance(d.get("next"), int) else after}

    def end_batch(self, batch):
        if batch and "batches" in self.features:
            with contextlib.suppress(BackendError):
                self.api.post(f"/actions/batches/{quote(batch, safe='')}/end", {}, timeout=30)

    def index(self, project_id, files):
        if "indexing" in self.features and files:
            with contextlib.suppress(BackendError):
                self.api.post("/actions/index", {"project_id": project_id, "files": files}, timeout=15)
