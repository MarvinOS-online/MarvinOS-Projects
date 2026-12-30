"""Durable workflow runner."""

from __future__ import annotations

import contextlib
import copy
import html
import json
import logging
import os
import random
import shutil
import subprocess
import threading
import time

from . import catalog, fs, manifest as mf, schema, workflow as W
from .actions import check_subfolder
from .adapters.base import Control, Detached, Unknown
from .errors import BackendError, Cancelled, ProjectsError, conflict, forbidden, invalid, not_found
from .util import dumps, iso, new_id, now, slug

log = logging.getLogger("marvinos_projects.runner")

ACTIVE = ("queued", "running", "waiting_gpu")
OPEN = (*ACTIVE, "waiting_review", "interrupted")
FINAL = ("succeeded", "failed", "cancelled")
STEP_DONE = ("succeeded", "failed", "skipped")
ORIGINS = ("manual", "chat", "trigger", "cli")
PRIVATE = ("v", "definition", "created", "file_reviews", "active_seconds", "bytes", "untrusted_inputs", "date",
           "web_confirmed", "consent", "web_confirmed_fixed")
STEP_PRIVATE = ("def", "loop", "item", "item_tainted", "idem", "submitted", "tainted", "granted", "tries",
                "expanded", "clean", "recover", "prepared", "gen", "derived", "san")


RUN_VERSION = 1


class Park(Exception):
    """The run waits for the user."""


class Stop(Exception):
    def __init__(self, state, msg):
        super().__init__(msg)
        self.state, self.msg = state, msg


def notify(title, body):
    exe = shutil.which("notify-send")
    if not exe or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return

    def send():
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([exe, "--app-name=MarvinOS Projects", "--icon=marvinos-projects", "--",
                            title[:120], html.escape(body[:300])], timeout=10, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    threading.Thread(target=send, daemon=True).start()


def new_step(d, deps, sid=None, **kw):
    return {"id": sid or d["id"], "key": d["id"], "action": d["action"], "title": d.get("title", ""),
            "state": "pending", "deps": deps, "def": d, "attempt": 0, "gen": 0, "tries": 0, "idem": "",
            "job_id": "", "inputs": {}, "outputs": {}, "error": "", "started_at": None, "finished_at": None,
            "review": None, "warnings": [], "tainted": False, **kw}


class Runner:
    def __init__(self, store, executor, workflows):
        self.store, self.ex, self.wfs, self.db = store, executor, workflows, store.db
        self.cfg, self.lim = store.cfg, store.cfg.limits
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.live: dict[str, dict] = {}
        self.gpu = threading.Lock()
        self.closing = False
        self.on_change = []
        self.notifier = notify if self.cfg.notify else (lambda t, b: None)
        store.busy_check = self.project_busy
        self._recover()
        self.thread = threading.Thread(target=self._dispatch, daemon=True, name="dispatcher")
        self.thread.start()

    # ---------- persistence ----------
    def _save(self, r, emit=True):
        with self.lock:
            self.db.x("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?)", r["id"], r["project_id"],
                      r["workflow_id"], r["state"], r["created"], time.time(), dumps(r))
        if emit:
            self.db.emit("run.changed", run_id=r["id"], project_id=r["project_id"], state=r["state"])
            for fn in self.on_change:
                fn(r)

    def _load(self, rid):
        row = self.db.one("SELECT data FROM runs WHERE id=?", rid)
        if not row:
            raise not_found("That run was not found")
        r = json.loads(row[0])
        if "definition" not in r or r.get("v", 1) > RUN_VERSION:  # written by an early development build
            r.update(definition={"steps": []}, state="interrupted" if r["state"] in OPEN else r["state"],
                     inputs={}, origin="manual", partial=False, legacy=True)
            for s in r.get("steps", []):
                s.setdefault("error", "")
        return r

    def _log(self, r, msg, step="", level="info"):
        self.db.x("INSERT INTO logs(run_id,time,step,level,message) VALUES(?,?,?,?,?)",
                  r["id"], time.time(), step, level, str(msg)[:2000])

    def _rows(self, states):
        q = ",".join("?" * len(states))
        return [self._load(row[0]) for row in self.db.q(f"SELECT id FROM runs WHERE state IN ({q}) ORDER BY created", *states)]

    def _recover(self):
        for r in self._rows(ACTIVE):
            if r.get("legacy"):
                self._save(r)
                continue
            for s in r["steps"]:
                if s["state"] in ("running", "waiting_gpu") and not s.get("expanded"):
                    s["state"] = "pending"
                    s["recover"] = bool(s.get("submitted"))
            r["state"] = "queued"
            self._log(r, "Continuing after a restart")
            self._save(r)

    # ---------- queries ----------
    def _view(self, r, full=True):
        v = {k: val for k, val in r.items() if k not in PRIVATE}
        if full:
            v["steps"] = [{k: val for k, val in s.items() if k not in STEP_PRIVATE} for s in r["steps"]]
            v["logs"] = [{"time": iso(x["time"]), "step": x["step"], "level": x["level"], "message": x["message"]}
                         for x in self.db.q("SELECT * FROM logs WHERE run_id=? ORDER BY seq DESC LIMIT 500", r["id"])][::-1]
            v["definition"] = r["definition"]
        else:
            v["steps_done"] = sum(s["state"] in STEP_DONE for s in r["steps"])
            v["steps_total"] = len(r["steps"])
            v["steps"] = []
        return v

    def get(self, rid):
        return self._view(self._load(rid))

    def list(self, pid=None, state=None, limit=50):
        sql, args = "SELECT id FROM runs WHERE 1=1", []
        if pid:
            sql += " AND project_id=?"
            args.append(pid)
        if state:
            sql += " AND state=?"
            args.append(state)
        rows = self.db.q(sql + " ORDER BY created DESC LIMIT ?", *args, limit)
        return {"runs": [self._view(self._load(x[0]), False) for x in rows]}

    def busy(self):
        return bool(self.live) or bool(self.db.one("SELECT 1 FROM runs WHERE state IN ('queued','running','waiting_gpu') LIMIT 1"))

    def project_busy(self, pid):
        return bool(self.db.one("SELECT 1 FROM runs WHERE project_id=? AND state IN ('queued','running','waiting_gpu') LIMIT 1", pid))

    def has_open(self, pid, wid):
        q = ",".join("?" * len(OPEN))
        return bool(self.db.one(f"SELECT 1 FROM runs WHERE project_id=? AND workflow_id=? AND state IN ({q}) LIMIT 1",
                                pid, wid, *OPEN))

    # ---------- starting ----------
    def _new(self, p, wf, inputs, origin, **kw):
        if self.db.one("SELECT COUNT(*) FROM runs WHERE state='queued'")[0] >= self.lim.max_queued_runs:
            raise ProjectsError(429, "Too many runs are waiting. Try again later")
        deps, _ = W.graph(wf["steps"])
        t = time.time()
        return {"v": RUN_VERSION, "id": new_id("r", 6), "project_id": p.id, "project_name": p.name, "workflow_id": wf["id"],
                "name": wf["name"], "state": "queued", "origin": origin, "inputs": inputs,
                "definition": copy.deepcopy(wf), "created": t, "created_at": iso(t), "started_at": None,
                "finished_at": None, "error": "", "partial": False, "files": [],
                "steps": [new_step(copy.deepcopy(s), deps[s["id"]]) for s in wf["steps"]],
                "web_confirmed": False, "consent": False, "untrusted_inputs": False, "file_reviews": {},
                "active_seconds": 0.0, "bytes": 0, "date": time.strftime("%Y-%m-%d"), **kw}

    def _enqueue(self, r):
        with self.wake:
            self._save(r)
            self.wake.notify_all()
        return self._view(r)

    def start(self, pid, wid, inputs=None, origin="manual", web_confirmed=False, consent=False, trigger_id=""):
        if origin not in ORIGINS:
            raise invalid(f"origin must be one of: {', '.join(ORIGINS)}")
        if origin == "trigger":
            web_confirmed = consent = False
        p = self.store.get(pid, writable=True)
        e = self.wfs.get(pid, wid)
        if not e["approved"]:
            raise ProjectsError(428, "Review and approve this workflow before running it", code="needs_review")
        wf = e["workflow"]
        reg = self.ex.registry()
        res = self.wfs.check(pid, wf, inputs or {}, reg=reg)
        if not res["valid"]:
            raise invalid(f"This workflow cannot start: {schema.describe(res['errors'], 3)}", errors=res["errors"])
        bound, _ = W.bind_inputs(wf, inputs or {})
        r = self._new(p, wf, bound, origin, web_confirmed=web_confirmed, consent=consent,
                      file_reviews=res["file_reviews"], untrusted_inputs=origin in ("chat", "trigger"))
        if trigger_id:
            r["trigger_id"] = trigger_id
        self._log(r, f"Queued ({origin})")
        self._prune()
        return self._enqueue(r)

    def start_action(self, pid, aid, params, subfolder="", name="", web_confirmed=False, consent=False):
        reg = self.ex.registry()
        spec = self.ex.spec(aid, reg)
        p = self.store.get(pid, writable=True)
        params = self.ex.defaults(spec, params, self.store.context(pid))
        self.ex.build(pid, aid, params, "check", reg=reg, subfolder=subfolder, name=name, consent=consent,
                      web_confirmed=web_confirmed)
        d = {"id": "action", "action": aid, "params": params, "output_subfolder": subfolder, "output_name": name}
        wf = {"version": 1, "id": "", "name": spec["title"], "steps": [d]}
        r = self._new(p, wf, {}, "manual", web_confirmed=web_confirmed, consent=consent, single=True)
        self._prune()
        return self._enqueue(r)

    def _prune(self):
        old = self.db.q("SELECT id FROM runs WHERE state IN ('succeeded','failed','cancelled') "
                        "ORDER BY created DESC LIMIT -1 OFFSET ?", self.lim.max_history)
        for (rid,) in old:
            self.db.x("DELETE FROM runs WHERE id=?", rid)
            self.db.x("DELETE FROM logs WHERE run_id=?", rid)

    # ---------- user control ----------
    def _finish(self, r, state, error=""):
        r.update(state=state, error=error, finished_at=now())
        r["partial"] = bool(r["files"]) and (state != "succeeded" or any(s["state"] == "failed" for s in r["steps"]))
        for f in r["files"]:
            f["partial"] = r["partial"]
        self._log(r, f"Run {state}" + (f": {error}" if error else ""), level="info" if state == "succeeded" else "warning")
        self._save(r)
        if state != "cancelled" and not (r.get("single") and state == "succeeded"):
            word = {"succeeded": "finished", "failed": "failed", "interrupted": "needs attention"}[state]
            self.notifier(f"{r['name']} {word}", error or f"In {r['project_name']}")

    def _cancel_steps(self, r):
        for s in r["steps"]:
            if s["state"] in ("running", "waiting_gpu", "waiting_review"):
                s.update(state="cancelled", finished_at=now(), review=None, submitted=False)

    def cancel(self, rid):
        with self.wake:
            r = self._load(rid)
            if r["state"] in FINAL:
                raise conflict("That run has already finished")
            live = self.live.get(rid)
            if live:
                live["cancel"].set()
                live["user_cancel"] = True
            else:
                self._cancel_steps(r)
                self._finish(r, "cancelled")
        if live:
            live["done"].wait(20)
        return self.get(rid)

    def _reset(self, s):
        s.update(state="pending", error="", outputs={}, review=None, job_id="", submitted=False, recover=False,
                 tries=0, prepared=False, started_at=None, finished_at=None, warnings=[], clean={})
        s["gen"] = s.get("gen", 0) + 1

    def _requeue(self, r, msg):
        self.store.get(r["project_id"], writable=True)
        for s in r["steps"]:
            if s.get("expanded") and s["state"] in ("failed", "cancelled", "interrupted"):
                s.update(state="running", error="", finished_at=None)
        r.update(state="queued", error="", finished_at=None, partial=False)
        for f in r["files"]:
            f["partial"] = False
        self._log(r, msg)
        return self._enqueue(r)

    def _editable(self, rid):
        r = self._load(rid)
        if r.get("legacy"):
            raise conflict("This run is too old to continue")
        return r

    def retry(self, rid):
        with self.wake:
            r = self._editable(rid)
            if r["state"] not in ("failed", "cancelled") and not (
                    r["state"] == "succeeded" and any(s["state"] == "failed" for s in r["steps"])):
                raise conflict("Only a failed or cancelled run can be retried")
            again = set()
            for s in r["steps"]:
                if s.get("expanded"):
                    s.update(state="running", error="", finished_at=None)
                elif s["state"] in ("failed", "cancelled"):
                    self._reset(s)
                    again.add(s["id"])
            changed = True
            while changed:  # steps skipped because an input was missing get another chance
                changed = False
                for s in r["steps"]:
                    if s["state"] == "skipped" and s["id"] not in again and any(d in again for d in s["deps"]):
                        self._reset(s)
                        again.add(s["id"])
                        changed = True
            r["active_seconds"] = 0.0
            return self._requeue(r, "Retrying")

    def resume(self, rid, step=None, decision=None):
        if decision not in (None, "retry", "skip"):
            raise invalid("decision must be retry or skip")
        with self.wake:
            r = self._editable(rid)
            if r["state"] != "interrupted":
                raise conflict("That run is not interrupted")
            stuck = [s for s in r["steps"] if s["state"] == "interrupted" and not s.get("expanded")]
            if step:
                stuck = [s for s in stuck if s["id"] == step]
                if not stuck:
                    raise not_found("That step is not interrupted")
            if stuck and not decision:
                raise ProjectsError(428, "Choose whether to retry or skip the interrupted step", step=stuck[0]["id"])
            for s in stuck:
                if decision == "retry":
                    self._reset(s)
                else:
                    s.update(state="skipped", error="Skipped after an interruption", finished_at=now())
            return self._requeue(r, f"Resumed ({decision or 'continue'})")

    def review(self, rid, step, decision, choice=None):
        if decision not in ("approve", "reject"):
            raise invalid("decision must be approve or reject")
        with self.wake:
            r = self._editable(rid)
            s = next((x for x in r["steps"] if x["id"] == step), None)
            if r["state"] != "waiting_review" or not s or s["state"] != "waiting_review":
                raise conflict("That step is not waiting for review")
            rv = s["review"]
            if decision == "reject":
                s.update(state="failed", error="Rejected in review", finished_at=now(), review=None)
                self._log(r, "Rejected", s["id"], "warning")
                if s["def"].get("on_failure") == "continue":
                    return self._requeue(r, "Continuing after rejection")
                self._cancel_steps(r)
                self._finish(r, "cancelled", f"'{s['id']}' was rejected")
                return self._view(r)
            if rv["kind"] == "review":
                val = s["inputs"].get("show")
                if rv["choices"]:
                    if isinstance(choice, bool) or not isinstance(choice, int) or not 0 <= choice < len(rv["choices"]):
                        raise invalid("Pick one of the choices")
                    val = s["inputs"]["choices"][choice]
                out = {"approved": True, "value": val, "text": W.as_text(val)}
                if rv.get("files") and isinstance(val, str):
                    out["file"] = val
                s.update(state="succeeded", outputs=out, finished_at=now(), review=None)
            else:
                s.setdefault("granted", []).append(rv["kind"])
                if rv["kind"] == "web" and not s.get("derived"):
                    r["web_confirmed_fixed"] = True
                s.update(state="pending", review=None)
            return self._requeue(r, f"Approved '{s['id']}'")

    # ---------- dispatch ----------
    def _dispatch(self):
        while True:
            with self.wake:
                if self.closing or self.db.closed:
                    return
                if len(self.live) < self.lim.max_concurrent_runs:
                    row = next((x[0] for x in self.db.q("SELECT id FROM runs WHERE state='queued' ORDER BY created")
                                if x[0] not in self.live), None)
                    if row:
                        r = self._load(row)
                        r["state"] = "running"
                        r["started_at"] = r["started_at"] or now()
                        self._save(r)
                        live = {"cancel": threading.Event(), "done": threading.Event(), "ctl": None,
                                "user_cancel": False, "batch": "", "group": "", "run": r}
                        live["t"] = threading.Thread(target=self._work, args=(r, live), daemon=True)
                        self.live[row] = live
                        live["t"].start()
                        continue
                self.wake.wait(5)

    def shutdown(self, timeout=10):
        with self.wake:
            self.closing = True
            lives = list(self.live.values())
            for lv in lives:
                if lv["ctl"]:
                    lv["ctl"].stopping = True
                lv["cancel"].set()
            self.wake.notify_all()
        self.thread.join(timeout)
        end = time.monotonic() + timeout
        for lv in lives:
            lv["t"].join(max(0, end - time.monotonic()))

    def _work(self, r, lv):
        t0 = time.monotonic()
        lv["t0"] = t0
        try:
            try:
                self._loop(r, lv)
                self._end_batch(lv)
                with self.lock:
                    self._account(r, lv)
                    self._finish(r, "succeeded")
            except Park:
                self._end_batch(lv)
                with self.lock:
                    self._account(r, lv)
                    if lv["user_cancel"]:
                        raise Cancelled()
                    r["state"] = "waiting_review"
                    self._save(r)
                    self.live.pop(r["id"], None)
                self.notifier(f"{r['name']} needs your review", f"In {r['project_name']}")
            except Stop as st:
                self._end_batch(lv)
                self._account(r, lv)
                for s in r["steps"]:
                    if s.get("expanded") and s["state"] == "running":
                        s["state"] = st.state
                self._finish(r, st.state, st.msg)
        except Detached:
            self._account(r, lv)
            self._save(r, emit=False)
        except Cancelled:
            self._account(r, lv)
            if lv["user_cancel"]:
                self._end_batch(lv)
                self._cancel_steps(r)
                self._finish(r, "cancelled")
            else:
                self._save(r, emit=False)
        except Exception:
            log.exception("run %s crashed", r["id"])
            with contextlib.suppress(Exception):
                for s in r["steps"]:
                    if s["state"] in ("running", "waiting_gpu") and not s.get("expanded"):
                        s.update(state="interrupted", error="Stopped by an internal error")
                self._finish(r, "interrupted", "Something went wrong inside MarvinOS Projects")
        finally:
            with self.wake:
                if self.live.get(r["id"]) is lv:
                    del self.live[r["id"]]
                lv["done"].set()
                self.wake.notify_all()
            if not self.closing:
                for fn in self.on_change:
                    with contextlib.suppress(Exception):
                        fn(r)

    @staticmethod
    def _account(r, lv):
        t = time.monotonic()
        r["active_seconds"] += t - lv["t0"]
        lv["t0"] = t

    def _check(self, lv):
        if lv["cancel"].is_set():
            raise Cancelled() if lv["user_cancel"] else Detached()

    def _sleep(self, lv, secs):
        lv["cancel"].wait(max(0, secs))
        self._check(lv)

    def _end_batch(self, lv):
        if lv["batch"]:
            with contextlib.suppress(Exception):
                self.ex.adapter.end_batch(lv["batch"])
            lv["batch"] = ""

    # ---------- scheduling ----------
    def _pick(self, r, reg, lv):
        by = {s["id"]: s for s in r["steps"]}
        ready = []
        for s in r["steps"]:
            if s["state"] == "pending" and all(by[d]["state"] in STEP_DONE for d in s["deps"]):
                ready.append(s)
            elif s.get("expanded") and s["state"] == "running" and all(
                    c["state"] in STEP_DONE for c in r["steps"] if c.get("loop") == s["id"]):
                return s
        if not ready:
            return None

        def rank(s):
            if s.get("recover"):
                return -1
            if s["action"] == "review":
                return 4
            g = (reg.get(s["action"]) or {}).get("gpu_group", "")
            if g and g == lv["group"]:
                return 0
            if g == "text":
                return 1
            return 2 if not g else 3
        return min(ready, key=rank)

    def _registry(self, r, lv):
        # Right after boot File API may not be up yet.
        for i in range(12):
            if self.ex.adapter.name != "none" or all(s["action"] in W.BUILTINS for s in r["steps"]):
                break
            self._sleep(lv, 5 * self.lim.retry_scale)
        return self.ex.registry()

    def _loop(self, r, lv):
        reg = self._registry(r, lv)
        while True:
            self._check(lv)
            s = self._pick(r, reg, lv)
            if s is None:
                if any(x["state"] not in STEP_DONE for x in r["steps"]):
                    raise Stop("failed", "No remaining step can run")
                return
            self._account(r, lv)
            if r["active_seconds"] > self.lim.max_run_seconds:
                raise Stop("failed", "This run reached its time limit")
            try:
                if s.get("expanded"):
                    self._collect(r, s)
                else:
                    self._step(r, s, reg, lv)
            except Unknown:
                s.update(state="interrupted", finished_at=now(), recover=False,
                         error="It is not known whether this step finished before the interruption")
                self._log(r, s["error"], s["id"], "warning")
                raise Stop("interrupted", f"Check whether '{s['id']}' finished, then retry or skip it") from None
            except ProjectsError as exc:
                if s.get("recover") and exc.status == 503:
                    s.update(state="interrupted", finished_at=now(), recover=False, error=exc.detail)
                    raise Stop("interrupted", f"Could not check on '{s['id']}': {exc.detail}") from None
                s.update(state="failed", error=exc.detail, finished_at=now(), submitted=False, recover=False)
                r["state"] = "running"
                self._log(r, exc.detail, s["id"], "error")
                if s["def"].get("on_failure") != "continue" or exc.status == 507:
                    raise Stop("failed", f"{s['title'] or s['id']}: {exc.detail}") from None
            self._save(r)

    # ---------- evaluation ----------
    def _lookup(self, r, s, used):
        by = {x["id"]: x for x in r["steps"]}

        def look(path):
            head = path[0]
            if head == "inputs":
                v = W.walk_path(r["inputs"], path[1:], "The inputs")
                if r.get("untrusted_inputs"):
                    used["tainted"] = True
                return v
            if head == "project":
                return r["project_name"] if path[1] == "name" else r["date"]
            if head in ("item", "index"):
                if head == "index":
                    return s["index"]
                used["derived"] = True
                if s.get("item_tainted"):
                    used["tainted"] = True
                return W.walk_path(s["item"], path[1:], "The item")
            src = by.get(f"{s['loop']}.{s['index']}.{path[1]}") if s.get("loop") else None
            src = src or by.get(path[1])
            if src is None:
                raise W.Missing(f"There is no step '{path[1]}'")
            if src["state"] != "succeeded":
                raise W.Missing(f"'{path[1]}' did not produce a result", src["id"])
            used["derived"] = True
            if src.get("tainted"):
                used["tainted"] = True
            return W.walk_path(src["outputs"], path[2:], f"'{path[1]}'", src["id"])
        return look

    def _eval(self, r, s, v):
        used = {}
        return W.evaluate(v, self._lookup(r, s, used)), used

    def _eval_clean(self, r, s, v, reg, lv):
        """Evaluate, sanitizing every untrusted value before it is inserted."""
        used = {}

        def look(path):
            one = {}
            val = self._lookup(r, s, one)(path)
            used.update(one)
            if not one.get("tainted"):
                return val
            key = ".".join(path)
            cache = s.setdefault("clean", {})
            if key not in cache:
                cache[key] = self._clean(r, s, val, reg, lv)
                self._save(r, emit=False)
            return cache[key]
        return W.evaluate(v, look), used

    def _clean(self, r, s, v, reg, lv):
        if isinstance(v, str):
            return self._sanitize(r, s, v, reg, lv) if v.strip() else v
        if isinstance(v, list):
            if not v:
                return v
            if all(isinstance(x, str) for x in v):
                # One call for the whole list keeps this affordable.
                flat = [" ".join(x.split()) for x in v]
                out = self._sanitize(r, s, "\n".join(flat), reg, lv)
                return [ln for ln in out.split("\n") if ln.strip()]
            return [self._clean(r, s, x, reg, lv) for x in v[:50]]
        if isinstance(v, dict):
            return {k: self._clean(r, s, x, reg, lv) for k, x in list(v.items())[:30]}
        return v

    def _sanitize(self, r, s, text, reg, lv):
        spec = reg.get("text.sanitize")
        if not spec or not spec["available"]:
            why = (spec or {}).get("reason", "")
            raise BackendError(503, "Text from files or the web must be checked for hidden instructions before "
                                    f"a model reads it, and the sanitizer is not available. {why}".strip())
        if len(text) > self.lim.max_sanitize:
            text = text[:self.lim.max_sanitize]
            s["warnings"].append(f"Input text was shortened to {self.lim.max_sanitize} characters")
        n = s["san"] = s.get("san", 0) + 1
        key = f"{r['id']}:{s['id']}:san{s['gen']}.{n}"
        spec, job = self.ex.build(r["project_id"], "text.sanitize", {"text": text}, key, reg=reg,
                                  origin=self._origin(r, s))
        try:
            res = self._exec(r, s, spec, job, {"text": text}, lv, spec["timeout_seconds"])
        except (ProjectsError, Unknown) as exc:
            if isinstance(exc, BackendError) and exc.status == 429:
                raise
            raise BackendError(503, f"The sanitizer failed, so the text was not passed on: "
                                    f"{getattr(exc, 'detail', 'unknown outcome')}") from None
        out = res["output"].get("text")
        if not isinstance(out, str):
            raise BackendError(503, "The sanitizer returned nothing, so the text was not passed on")
        removed = res["output"].get("removed_count") or 0
        self._log(r, f"Checked input text; removed {removed} line(s)", s["id"])
        return out

    @staticmethod
    def _origin(r, s):
        return {"kind": "workflow", "run_id": r["id"], "step_id": s["id"], "workflow_id": r["workflow_id"]}

    def _coerce(self, v, sch, s):
        sch1 = schema.unwrap(sch)
        t = sch1.get("type")
        if t == "string":
            if not isinstance(v, str):
                v = W.as_text(v)
            mx = sch1.get("maxLength")
            if mx and len(v) > mx and not schema.is_file(sch):
                v = v[:mx]
                s["warnings"].append(f"Text was shortened to {mx} characters")
            return v
        if t in ("integer", "number") and isinstance(v, str):
            try:
                f = float(v)
                return int(f) if t == "integer" and f == int(f) else f
            except (ValueError, OverflowError):
                return v
        if t == "array" and isinstance(v, list):
            mx = sch1.get("maxItems")
            if mx and len(v) > mx:
                v = v[:mx]
                s["warnings"].append(f"Only the first {mx} items were used")
            if isinstance(sch1.get("items"), dict):
                v = [self._coerce(x, sch1["items"], s) for x in v]
            return v
        if isinstance(v, dict):
            return {k: self._coerce(x, schema.child(sch, k), s) for k, x in v.items()}
        return v

    # ---------- one step ----------
    def _step(self, r, s, reg, lv):
        d, aid = s["def"], s["action"]
        spec = W.spec_for(aid, reg)
        if spec is None:
            raise ProjectsError(503 if aid in catalog.ALLOWED else 400, f"'{aid}' is not available")
        s["title"] = s["title"] or spec["title"]
        if not s.get("prepared"):
            s.update(started_at=now(), warnings=[], clean={})
            if "if" in d:
                c = d["if"]
                try:
                    left = self._eval(r, s, c["left"])[0]
                    right = self._eval(r, s, c.get("right"))[0]
                except W.Missing:
                    left, right = None, c.get("right")
                except W.RefError as exc:
                    raise invalid(f"if: {exc}") from None
                if not W.condition(c["op"], left, right):
                    return self._skip(r, s, "Condition not met")
            if r.get("single"):
                s["inputs"] = copy.deepcopy(d["params"])
            else:
                if not self._prepare(r, s, spec, reg, lv):
                    return
            s["prepared"] = True

        if aid == "review":
            return self._ask_review(r, s)
        if aid == "for_each":
            return self._expand(r, s)
        if aid == "note":
            return self._note(r, s)

        ctx = self.store.context(r["project_id"])
        granted = s.get("granted", [])
        web_ok = r["web_confirmed"] or "web" in granted or (r.get("web_confirmed_fixed") and not s.get("derived"))
        consent = r["consent"] or "consent" in granted
        if spec["uses_network"]:
            pol = ctx["settings"]["web_policy"]
            if pol == "never":
                raise forbidden("Web access is turned off for this project")
            if not web_ok and (pol == "ask" or (s.get("derived") and not r.get("single"))):
                self._park(r, s, "web", "Allow this step to search the web?", W.as_text(s["inputs"].get("query", s["inputs"])))
        if spec["requires_consent"] and not consent:
            self._park(r, s, "consent", f"{spec['title']}: {spec['description']} Allow it?",
                       W.as_text(s["inputs"].get("prompt", "")))
        if spec["writes"] and r["bytes"] >= self.lim.max_run_bytes:
            raise ProjectsError(507, "This run reached its disk limit")

        g = spec["gpu_group"]
        if g and g != lv["group"]:
            self._end_batch(lv)
            lv["group"] = g
        batch = ""
        if g and g != "text" and not r.get("single"):
            batch = lv["batch"] = f"{r['id']}-{g}"
        timeout = min(d.get("timeout") or spec["timeout_seconds"], self.lim.max_step_seconds)
        # One long step cannot carry the run far past its overall limit.
        timeout = min(timeout, max(1.0, self.lim.max_run_seconds - r["active_seconds"]))
        policy = d.get("retry") or {}
        attempts, delay = policy.get("attempts", 1), policy.get("delay", 5)
        while True:
            if not s.get("recover"):
                s["attempt"] += 1
                s["tries"] = s.get("tries", 0) + 1
                s["idem"] = f"{r['id']}:{s['id']}:{s['attempt']}"
            spec2, job = self.ex.build(r["project_id"], aid, s["inputs"], s["idem"], reg=reg,
                                       subfolder=d.get("output_subfolder", ""), name=d.get("output_name", ""),
                                       timeout=timeout, consent=consent, web_confirmed=bool(web_ok), batch=batch,
                                       origin=self._origin(r, s),
                                       priority="interactive" if r.get("single") else "background")
            s["state"] = "running"
            try:
                res = None
                if s.get("recover"):
                    self._log(r, "Looking for the earlier result", s["id"])
                    res = self._exec(r, s, spec2, job, s["inputs"], lv, timeout, recover=True, track=True)
                    s["recover"] = False
                if res is None:
                    self._log(r, f"Started (attempt {s['attempt']})", s["id"])
                    res = self._exec(r, s, spec2, job, s["inputs"], lv, timeout, track=True)
                break
            except BackendError as exc:
                s.update(submitted=False, recover=False, job_id="")
                self._account(r, lv)
                if r["active_seconds"] >= self.lim.max_run_seconds:
                    s.update(state="failed", error=exc.detail, finished_at=now())
                    raise Stop("failed", "This run reached its time limit") from None
                if exc.retryable and exc.status != 429 and s.get("tries", 1) < attempts:
                    self._log(r, f"{exc.detail}. Trying again", s["id"], "warning")
                    self._save(r)
                    self._sleep(lv, delay * self.lim.retry_scale)
                    continue
                raise
        # Text that passed through an unguarded step stays untrusted.
        s["tainted"] = bool(spec["untrusted_output"]) or (bool(s.get("tainted")) and aid != "text.sanitize")
        s["warnings"] += [str(w) for w in res.get("warnings") or []]
        self._done(r, s, res["output"], res["files"])

    def _prepare(self, r, s, spec, reg, lv):
        d = s["def"]
        insch = spec["input_schema"]
        props, req = insch.get("properties", {}), insch.get("required", [])
        guard = spec["uses_model"] or spec["uses_network"]
        out, tainted, derived = {}, False, False
        for k, v in (d.get("params") or {}).items():
            if k not in props:
                s["warnings"].append(f"'{k}' is not supported on this computer and was ignored")
                continue
            sch = props[k]
            isfile = schema.is_file(sch) or W._is_filelist(sch)
            try:
                if guard and not isfile and W.refs_in(v):
                    val, used = self._eval_clean(r, s, v, reg, lv)
                else:
                    val, used = self._eval(r, s, v)
            except W.Missing as exc:
                if k in req:
                    src = next((x for x in r["steps"] if x["id"] == exc.step), None)
                    if src is not None and src["state"] == "succeeded" and not exc.empty:
                        raise invalid(f"{k}: {exc}") from None
                    self._skip(r, s, str(exc))
                    return False
                continue
            except W.RefError as exc:
                raise invalid(f"{k}: {exc}") from None
            if used.get("tainted") and not isfile:
                tainted = True
            derived = derived or bool(used.get("derived"))
            if W.refs_in(v):
                val = self._coerce(val, sch, s)
            out[k] = val
        if s["action"] in W.BUILTINS:
            errs = schema.validate(out, insch)
            if errs:
                raise invalid(schema.describe(errs))
        else:
            out = self.ex.defaults(spec, out, self.store.context(r["project_id"]))
        s.update(inputs=out, tainted=tainted and not guard, derived=derived, clean={})
        return True

    def _skip(self, r, s, why):
        s.update(state="skipped", error=why, finished_at=now())
        self._log(r, f"Skipped: {why}", s["id"])

    def _done(self, r, s, out, files=()):
        s.update(state="succeeded", outputs=out, finished_at=now(), submitted=False, error="", recover=False)
        for f in files:
            if not any(x["path"] == f["path"] for x in r["files"]):
                r["files"].append({"path": f["path"], "step": s["id"], "asset_id": f.get("asset_id"), "partial": False})
                r["bytes"] += f.get("size") or 0
        self._log(r, "Finished", s["id"])

    def _park(self, r, s, kind, message, show="", choices=(), files=False):
        s.update(state="waiting_review", review={"kind": kind, "message": message, "show": show,
                                                 "choices": list(choices), "files": files})
        self._log(r, "Waiting for review", s["id"])
        raise Park()

    def _ask_review(self, r, s):
        a = s["inputs"]
        isf = bool(r["file_reviews"].get(s["key"]))
        choices = a.get("choices") or []
        if "choices" in a and not choices:
            return self._skip(r, s, "There is nothing to choose from")
        self._park(r, s, "review", a["message"], W.as_text(a.get("show"))[:20000],
                   [W.as_text(c)[:2000] for c in choices], isf)

    def _note(self, r, s):
        a, d = s["inputs"], s["def"]
        if r["bytes"] >= self.lim.max_run_bytes:
            raise ProjectsError(507, "This run reached its disk limit")
        p = self.store.get(r["project_id"], writable=True)
        folder = [mf.CATEGORIES[a.get("folder", "notes")], *fs.split_rel(check_subfolder(d.get("output_subfolder", "")), allow_empty=True)]
        stem = os.path.splitext(d["output_name"])[0] if d.get("output_name") else slug(a["title"], "note")
        body = f"# {' '.join(a['title'].split())}\n\n{a['text'].strip()}\n"
        s["attempt"] += 1
        # A fixed key per step: writing a note again after a crash returns the same file.
        rec = self.ex.files.write(p, folder, stem + ".md", body, origin="workflow", action="note",
                                  prompt=a["title"], run_id=r["id"], step_id=s["id"], workflow_id=r["workflow_id"],
                                  idempotency_key=f"{r['id']}:{s['id']}:note",
                                  kind="research" if a.get("folder") == "research" else "text")
        self._done(r, s, {"file": rec["path"], "files": [rec["path"]]},
                   [{"path": rec["path"], "asset_id": rec["id"], "size": rec["size"]}])

    def _expand(self, r, s):
        a = s["inputs"]
        n = min(a.get("max_items", 5), self.lim.max_loop)
        items = a["items"][:n]
        if len(a["items"]) > n:
            s["warnings"].append(f"Only the first {n} of {len(a['items'])} items were used")
        inner = s["def"]["steps"]
        if len(r["steps"]) + len(items) * len(inner) > self.lim.max_executed + self.lim.max_steps:
            raise invalid("This run would execute too many steps")
        deps, _ = W.graph(inner)
        kids = []
        for i, it in enumerate(items):
            pre = f"{s['id']}.{i}."
            for d in inner:
                kids.append(new_step(copy.deepcopy(d), [pre + x for x in deps[d["id"]]], pre + d["id"],
                                     loop=s["id"], item=it, index=i, item_tainted=s["tainted"]))
        at = r["steps"].index(s) + 1
        r["steps"][at:at] = kids
        s.update(state="running", expanded=True, attempt=s["attempt"] + 1)
        self._log(r, f"Repeating for {len(items)} item(s)", s["id"])

    def _collect(self, r, s):
        groups = {}
        for c in r["steps"]:
            if c.get("loop") == s["id"]:
                groups.setdefault(c["index"], {})[c["key"]] = c["outputs"]
        files, texts = [], []
        for g in groups.values():
            for o in g.values():
                if o.get("file"):
                    files.append(o["file"])
                if o.get("text"):
                    texts.append(o["text"])
        s["tainted"] = any(c.get("tainted") for c in r["steps"] if c.get("loop") == s["id"])
        self._done(r, s, {"results": list(groups.values()), "files": files, "texts": texts, "count": len(groups)})

    # ---------- execution with GPU handling ----------
    def _state(self, r, s, waiting):
        st = "waiting_gpu" if waiting else "running"
        if r["state"] != st or s["state"] != st:
            r["state"] = s["state"] = st
            self._save(r)

    def _exec(self, r, s, spec, job, params, lv, timeout, recover=False, track=False):
        waited, delay = 0.0, self.lim.gpu_backoff
        while True:
            self._check(lv)
            held = False
            if spec["uses_gpu"]:
                if not self.gpu.acquire(blocking=False):
                    self._state(r, s, True)
                    t = time.monotonic()
                    while not self.gpu.acquire(timeout=0.2):
                        self._check(lv)
                        if time.monotonic() - t > self.lim.max_gpu_wait:
                            raise BackendError(429, "Gave up waiting for the GPU")
                held = True
            ctl = Control(lv["cancel"], time.monotonic() + timeout)
            ctl._on_wait = lambda on: self._state(r, s, on)

            def started(jid):
                if track and s["job_id"] != jid:
                    s["job_id"] = jid
                    self._save(r, emit=False)
            ctl._on_job = started
            try:
                with self.lock:
                    lv["ctl"] = ctl
                    ctl.stopping = self.closing
                if track:
                    s["submitted"] = True
                    s["state"] = r["state"] = "running"
                    self._save(r)
                else:
                    self._state(r, s, False)
                try:
                    return self.ex.run(spec, job, params, ctl, recover=recover)
                except Cancelled:
                    self._check(lv)
                    raise
                except BackendError as exc:
                    if exc.status != 429:
                        raise
                    if track:
                        s["submitted"] = False
                        if s.get("job_id"):  # accepted and then refused: that key is spent
                            s["attempt"] += 1
                            s["idem"] = job.key = f"{r['id']}:{s['id']}:{s['attempt']}"
                            s["job_id"] = ""
                        recover = False
                    elif s.get("san"):
                        job.key += "x"
                    wait = max(delay, min(exc.retry_after or 0, self.lim.gpu_backoff_max))
                    wait *= random.uniform(0.9, 1.1)
                    if waited + wait > self.lim.max_gpu_wait:
                        raise BackendError(429, f"Gave up waiting for the GPU. {exc.detail}", retryable=False) from None
                    if not waited:
                        self._log(r, f"Waiting for the GPU: {exc.detail}", s["id"])
                    self._state(r, s, True)
            finally:
                lv["ctl"] = None
                if held:
                    self.gpu.release()
            self._sleep(lv, wait)
            waited += wait
            delay = min(delay * 2, self.lim.gpu_backoff_max)
