"""Automatic runs: schedules and files added to a folder.

Triggers live only in per-user state, start disabled, and are tied to the
exact workflow content that was approved when they were turned on.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import logging
import re
import stat
import threading
import time

from . import fs, manifest as mf, schema, workflow as W
from .errors import ProjectsError, conflict, invalid, not_found
from .util import check_fields, dumps, get_bool, get_dict, get_int, get_str, iso, new_id

log = logging.getLogger("marvinos_projects.triggers")

FIELDS = ("workflow_id", "kind", "schedule", "folder", "pattern", "file_input", "inputs", "min_interval",
          "max_per_day", "missed", "enabled")
GRACE = 300            # seconds late that still counts as on time
CATCH_UP = 86400       # with missed="once", the oldest missed time that still runs
MAX_FAILURES = 3
MAX_WATCHED = 5000
PARTIAL = (".part", ".crdownload", ".tmp", ".partial", "~", ".download")
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def check_schedule(s):
    check_fields(s, ("every_minutes", "daily_at", "days"))
    if ("every_minutes" in s) == ("daily_at" in s):
        raise invalid("A schedule needs either every_minutes or daily_at")
    if "every_minutes" in s:
        if "days" in s:
            raise invalid("days only applies to daily_at")
        return {"every_minutes": get_int(s, "every_minutes", 60, 15, 43200)}
    at = s["daily_at"]
    if not isinstance(at, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise invalid("daily_at must be a time such as 08:30")
    days = s.get("days", list(range(7)))
    if not isinstance(days, list) or not days or any(isinstance(x, bool) or x not in range(7) or not isinstance(x, int)
                                                     for x in days):
        raise invalid("days must list weekdays from 0 (Monday) to 6 (Sunday)")
    return {"daily_at": at, "days": sorted(set(days))}


def next_time(s, after):
    """First scheduled time later than `after`, in local time."""
    if "every_minutes" in s:
        return after + s["every_minutes"] * 60
    hh, mm = map(int, s["daily_at"].split(":"))
    day = dt.datetime.fromtimestamp(after).date()
    for i in range(9):
        d = day + dt.timedelta(days=i)
        if d.weekday() in s["days"]:
            t = time.mktime((d.year, d.month, d.day, hh, mm, 0, 0, 0, -1))
            if t > after:
                return t
    return after + 86400


def describe(t):
    if t["kind"] == "folder":
        return f"When a file{' matching ' + t['pattern'] if t['pattern'] else ''} is added to {t['folder']}/"
    s = t["schedule"]
    if "every_minutes" in s:
        n = s["every_minutes"]
        if n % 1440 == 0:
            return "Every day" if n == 1440 else f"Every {n // 1440} days"
        if n % 60 == 0:
            return "Every hour" if n == 60 else f"Every {n // 60} hours"
        return f"Every {n} minutes"
    if len(s["days"]) == 7:
        return f"Daily at {s['daily_at']}"
    return f"{', '.join(DAYS[d] for d in s['days'])} at {s['daily_at']}"


class Triggers:
    def __init__(self, store, files, workflows, runner):
        self.store, self.files, self.wfs, self.runner = store, files, workflows, runner
        self.db, self.cfg, self.lim = store.db, store.cfg, store.cfg.limits
        self.lock = threading.RLock()
        self.clock = time.time
        self.settle = 2.0
        self.on_change = []
        self.seen_once = {}
        self.stop = threading.Event()
        self.thread = None
        if self.cfg.trigger_tick > 0:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="triggers")
            self.thread.start()

    # ---------- storage ----------
    def _all(self, pid=None):
        rows = self.db.q("SELECT data FROM triggers WHERE (? IS NULL OR project_id=?) ORDER BY rowid", pid, pid)
        return [json.loads(r[0]) for r in rows]

    def _load(self, tid):
        row = self.db.one("SELECT data FROM triggers WHERE id=?", tid)
        if not row:
            raise not_found("That trigger was not found")
        return json.loads(row[0])

    def _save(self, t, emit=True):
        self.db.x("INSERT INTO triggers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                  t["id"], t["project_id"], dumps(t))
        if emit:
            self.db.emit("trigger.changed", trigger_id=t["id"], project_id=t["project_id"])

    def _changed(self):
        for fn in self.on_change:
            fn()

    def armed(self):
        return any(t["enabled"] for t in self._all())

    def _view(self, t):
        v = {k: x for k, x in t.items() if k not in ("known", "fired", "next", "last", "hash", "failures")}
        v.update(summary=describe(t), next_run=iso(t["next"]) if t["enabled"] else None,
                 last_run=iso(t["last"]), runs_today=len([x for x in t["fired"] if x > self.clock() - 86400]))
        return v

    def list(self, pid=None):
        return {"triggers": [self._view(t) for t in self._all(pid)]}

    def get(self, tid):
        return self._view(self._load(tid))

    # ---------- editing ----------
    def _apply(self, t, b):
        p = self.store.get(t["project_id"], writable=True)
        t["workflow_id"] = get_str(b, "workflow_id", t.get("workflow_id"), required=True, maxlen=64)
        t["kind"] = get_str(b, "kind", t.get("kind"), required=True)
        if t["kind"] not in ("schedule", "folder"):
            raise invalid("kind must be schedule or folder")
        wf = self.wfs.get(p.id, t["workflow_id"])["workflow"]
        t["inputs"] = get_dict(b, "inputs") if "inputs" in b else t.get("inputs", {})
        t["min_interval"] = get_int(b, "min_interval", t.get("min_interval", 60), 30, 86400)
        t["max_per_day"] = get_int(b, "max_per_day", t.get("max_per_day", 10), 1, 100)
        t["missed"] = get_str(b, "missed", t.get("missed", "skip"))
        if t["missed"] not in ("skip", "once"):
            raise invalid("missed must be skip or once")
        if t["kind"] == "schedule":
            if any(b.get(k) for k in ("folder", "pattern", "file_input")):
                raise invalid("folder, pattern, and file_input apply only to folder triggers")
            t["schedule"] = check_schedule(get_dict(b, "schedule") if "schedule" in b else t.get("schedule") or {})
            t.update(folder="", pattern="", file_input="")
        else:
            if b.get("schedule"):
                raise invalid("schedule applies only to schedule triggers")
            parts = fs.split_rel(get_str(b, "folder", t.get("folder"), required=True, maxlen=500))
            if parts[0] in (mf.SUBPROJECTS, mf.WORKFLOWS):
                raise invalid(f"{parts[0]} cannot be watched")
            try:
                if not stat.S_ISDIR(fs.lstat(p.root, parts).st_mode):
                    raise invalid("That is not a folder")
            except ProjectsError as exc:
                if exc.status != 404:
                    raise
            t.update(schedule=None, folder="/".join(parts),
                     pattern=get_str(b, "pattern", t.get("pattern", ""), maxlen=100) or "")
            if "/" in t["pattern"]:
                raise invalid("pattern matches file names only, such as *.wav")
            files = [k for k, d in (wf.get("inputs") or {}).items() if d["type"] == "file"]
            fi = get_str(b, "file_input", t.get("file_input") or (files[0] if files else "")) or ""
            if fi and fi not in files:
                raise invalid(f"'{fi}' is not a file input of this workflow")
            t["file_input"] = fi
        self._check_inputs(p, t, wf)
        return p

    def _check_inputs(self, p, t, wf):
        given = dict(t["inputs"])
        if t["file_input"]:
            given[t["file_input"]] = t["folder"] + "/file"
            _, errs = W.bind_inputs(wf, given)
            others = {k: v for k, v in t["inputs"].items() if k != t["file_input"]}
            errs += [e for e in W.bind_inputs(wf, others, self.store, p)[1] if e["path"] != f"inputs.{t['file_input']}"
                     and e not in errs]
        else:
            _, errs = W.bind_inputs(wf, given, self.store, p)
        if errs:
            raise invalid(f"Fill in the workflow's inputs: {schema.describe(errs, 3)}", errors=errs)

    def _arm(self, t):
        p = self.store.get(t["project_id"], writable=True)
        e = self.wfs.get(p.id, t["workflow_id"])
        if not e["approved"]:
            raise ProjectsError(428, "Review and approve this workflow before automating it", code="needs_review")
        self._check_inputs(p, t, e["workflow"])
        res = self.wfs.check(p.id, e["workflow"], strict=False)
        if not res["valid"]:
            raise invalid(f"This workflow cannot run: {schema.describe(res['errors'], 3)}", errors=res["errors"])
        if sum(x["enabled"] and x["id"] != t["id"] for x in self._all()) >= self.lim.max_triggers:
            raise conflict(f"At most {self.lim.max_triggers} triggers can be on at once")
        t.update(enabled=True, hash=e["hash"], failures=0, status="", next=None, known=[])
        if t["kind"] == "schedule":
            t["next"] = next_time(t["schedule"], self.clock())
        else:
            t["known"] = sorted(self._scan(p, t))
        self.seen_once.pop(t["id"], None)

    def create(self, pid, b):
        check_fields(b, FIELDS, ("workflow_id", "kind"))
        with self.lock:
            if len(self._all()) >= 200:
                raise conflict("There are too many triggers. Remove some first")
            t = {"id": new_id("t", 6), "project_id": pid, "enabled": False, "created_at": iso(self.clock()),
                 "hash": "", "next": None, "last": None, "last_run_id": "", "fired": [], "known": [],
                 "failures": 0, "status": ""}
            self._apply(t, b)
            if get_bool(b, "enabled"):
                self._arm(t)
            self._save(t)
        self._changed()
        return self._view(t)

    def update(self, tid, b):
        check_fields(b, FIELDS)
        with self.lock:
            t = self._load(tid)
            on = get_bool(b, "enabled", t["enabled"])
            if set(b) - {"enabled"}:
                self._apply(t, b)
            if on:
                self._arm(t)
            else:
                t.update(enabled=False, next=None, known=[])
            self._save(t)
        self._changed()
        return self._view(t)

    def delete(self, tid):
        with self.lock:
            t = self._load(tid)
            self.db.x("DELETE FROM triggers WHERE id=?", tid)
            self.seen_once.pop(tid, None)
        self.db.emit("trigger.changed", trigger_id=tid, project_id=t["project_id"])
        self._changed()
        return {"removed": tid}

    # ---------- running ----------
    def _loop(self):
        while not self.stop.wait(self.cfg.trigger_tick):
            try:
                self.tick()
            except Exception:
                log.exception("trigger check failed")

    def shutdown(self):
        self.stop.set()
        if self.thread:
            self.thread.join(10)

    def tick(self):
        off = False
        for t in self._all():
            if not t["enabled"] or self.stop.is_set():
                continue
            with self.lock:
                try:
                    t = self._load(t["id"])
                except ProjectsError:
                    continue
                if not t["enabled"]:
                    continue
                before = dumps(t)
                try:
                    self._one(t)
                except Exception:
                    log.exception("trigger %s failed", t["id"])
                    self._off(t, "Turned off after an internal error")
                if dumps(t) != before:
                    self._save(t)
                off = off or not t["enabled"]
        if off:
            self._changed()

    def _off(self, t, why):
        t.update(enabled=False, status=why, next=None, known=[])
        self.runner.notifier("Automation turned off", f"{t['workflow_id']}: {why}")

    def _one(self, t):
        try:
            p = self.store.get(t["project_id"])
        except ProjectsError:
            return self._off(t, "Turned off because the project is gone")
        if p.archived:
            return self._off(t, "Turned off because the project was archived")
        try:
            e = self.wfs.get(p.id, t["workflow_id"])
        except ProjectsError:
            return self._off(t, "Turned off because the workflow is missing or invalid")
        if not e["approved"] or e["hash"] != t["hash"]:
            return self._off(t, "Turned off because the workflow changed. Check it and turn this on again")
        now = self.clock()
        t["fired"] = [x for x in t["fired"] if x > now - 86400]
        if t["kind"] == "schedule":
            self._schedule(t, now)
        else:
            self._folder(t, p, now)

    def _blocked(self, t, now):
        if self.runner.has_open(t["project_id"], t["workflow_id"]):
            return "the previous run has not finished"
        if t["last"] and now - t["last"] < t["min_interval"]:
            return "it ran too recently"
        if len(t["fired"]) >= t["max_per_day"]:
            return f"it reached its limit of {t['max_per_day']} runs a day"
        return ""

    def _fire(self, t, now, extra=None):
        """Start a run. Returns False when it should be tried again later."""
        # Record the attempt first so a crash cannot start the same run twice.
        prev = (t["last"], list(t["fired"]))
        t["last"] = now
        t["fired"].append(now)
        self._save(t, emit=False)
        try:
            r = self.runner.start(t["project_id"], t["workflow_id"], {**t["inputs"], **(extra or {})},
                                  origin="trigger", trigger_id=t["id"])
        except ProjectsError as exc:
            t["last"], t["fired"] = prev
            if exc.status in (429, 503) or self.runner.ex.adapter.name == "none":
                t["status"] = f"Waiting: {exc.detail}"
                return False
            t["failures"] += 1
            t["status"] = f"Could not start: {exc.detail}"
            if t["failures"] >= MAX_FAILURES:
                self._off(t, f"Turned off after {MAX_FAILURES} failed starts: {exc.detail}")
            return True
        t.update(last_run_id=r["id"], failures=0, status="")
        return True

    def _schedule(self, t, now):
        due = t["next"]
        if due is None:
            t["next"] = next_time(t["schedule"], now)
            return
        if now < due:
            return
        late = now - due
        t["next"] = next_time(t["schedule"], now)
        if late > GRACE and (t["missed"] == "skip" or late > CATCH_UP):
            t["status"] = f"Skipped a run missed at {time.strftime('%Y-%m-%d %H:%M', time.localtime(due))}"
            return
        why = self._blocked(t, now)
        if why:
            t["status"] = f"Skipped because {why}"
            return
        if not self._fire(t, now) and late <= GRACE:
            t["next"] = due

    def _scan(self, p, t):
        try:
            entries = fs.listdir(p.root, t["folder"].split("/"))
        except ProjectsError as exc:
            if exc.status == 404:
                return {}
            raise
        out = {}
        for name, st in entries:
            if not stat.S_ISREG(st.st_mode) or name.lower().endswith(PARTIAL):
                continue
            if t["pattern"] and not fnmatch.fnmatch(name.lower(), t["pattern"].lower()):
                continue
            out[name] = (st.st_size, st.st_mtime_ns)
            if len(out) >= MAX_WATCHED:
                break
        return out

    def _folder(self, t, p, now):
        try:
            cur = self._scan(p, t)
        except ProjectsError as exc:
            return self._off(t, f"Turned off: {exc.detail}")
        known = set(t["known"]) & set(cur)
        new = [n for n in cur if n not in known]
        if new:
            own = {r["path"] for r in self.files._load(p.root).values() if r.get("workflow_id") == t["workflow_id"]}
            mine = {n for n in new if f"{t['folder']}/{n}" in own}
            known |= mine
            new = [n for n in new if n not in mine]
        t["known"] = sorted(known)
        seen = self.seen_once.get(t["id"], {})
        self.seen_once[t["id"]] = {n: cur[n] for n in new}
        if not new:
            if t["status"].startswith("Waiting"):
                t["status"] = ""
            return
        why = self._blocked(t, now)
        if why:
            t["status"] = f"Waiting with {len(new)} file(s) because {why}"
            return
        # Wait until a file has stopped changing.
        ready = [n for n in new if seen.get(n) == cur[n] or (self.settle <= 0)]
        if not ready:
            return
        name = min(ready, key=lambda n: (cur[n][1], n))
        t["known"] = sorted(known | {name})
        extra = {t["file_input"]: f"{t['folder']}/{name}"} if t["file_input"] else {}
        if not self._fire(t, now, extra):
            t["known"] = sorted(known)
