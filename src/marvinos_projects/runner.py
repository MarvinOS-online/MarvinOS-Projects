"""Runs single actions in the background."""

from __future__ import annotations

import json
import threading
import time

from .adapters.base import Control
from .errors import ProjectsError, not_found
from .util import dumps, iso, new_id


class Runner:
    def __init__(self, store, executor):
        self.store, self.ex, self.db = store, executor, store.db
        self.active = set()
        store.busy_check = lambda pid: any(self.get(r)["project_id"] == pid for r in list(self.active))
        for row in self.db.q("SELECT data FROM runs WHERE state IN ('queued','running')"):
            r = json.loads(row[0])
            r["state"] = "interrupted"
            self._save(r)

    def _save(self, r):
        self.db.x("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?)", r["id"], r["project_id"], r["workflow_id"],
                  r["state"], r["created"], time.time(), dumps(r))
        self.db.emit("run.changed", run_id=r["id"], project_id=r["project_id"], state=r["state"])

    def start_action(self, pid, aid, params, subfolder="", name="", web_confirmed=False, consent=False):
        reg = self.ex.registry()
        spec = self.ex.spec(aid, reg)
        ctx = self.store.context(pid)
        params = self.ex.defaults(spec, params, ctx)
        rid = new_id("r", 6)
        spec, job = self.ex.build(pid, aid, params, f"{rid}:action:1", reg=reg, subfolder=subfolder, name=name,
                                  consent=consent, web_confirmed=web_confirmed,
                                  origin={"kind": "workflow", "run_id": rid, "step_id": "action"})
        r = {"id": rid, "project_id": pid, "workflow_id": "", "name": spec["title"], "state": "running",
             "created": time.time(), "created_at": iso(time.time()), "error": "", "files": [],
             "steps": [{"id": "action", "action": aid, "state": "running", "inputs": params, "outputs": {}}]}
        self.active.add(rid)
        self._save(r)

        def work():
            try:
                res = self.ex.run(spec, job, params, Control(deadline=time.monotonic() + job.timeout))
                r["steps"][0].update(state="succeeded", outputs=res["output"])
                r.update(state="succeeded", files=res["files"])
            except ProjectsError as exc:
                r["steps"][0]["state"] = "failed"
                r.update(state="failed", error=exc.detail)
            finally:
                self._save(r)
                self.active.discard(rid)
        threading.Thread(target=work, daemon=True).start()
        return r

    def get(self, rid):
        row = self.db.one("SELECT data FROM runs WHERE id=?", rid)
        if not row:
            raise not_found("That run was not found")
        return json.loads(row[0])

    def list(self, pid=None, state=None, limit=50):
        rows = self.db.q("SELECT data FROM runs ORDER BY created DESC LIMIT ?", limit)
        return {"runs": [json.loads(r[0]) for r in rows if not pid or json.loads(r[0])["project_id"] == pid]}

    def busy(self):
        return bool(self.active)

    def shutdown(self):
        pass
