"""The service: wires components together and defines the API routes."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import threading

from . import API_VERSION, CONTRACT_VERSION, __version__, manifest as mf
from .actions import Executor
from .adapters import Selector
from .db import DB
from .drafts import Drafts
from . import workflow as W
from .errors import ProjectsError, forbidden, invalid
from .files import Files, content_type, is_generated
from .runner import Runner
from .server import Reply, Router, file_reply
from .store import Store
from .triggers import Triggers
from .util import check_fields as F, get_bool, get_dict, get_int, get_str


# The only changes File API may make on behalf of Chat.
CHAT_MAY = {
    ("PUT", "/projects/active"), ("POST", "/projects/items"),
    ("POST", "/projects/items/{pid}/runs"), ("POST", "/projects/runs/{rid}/cancel"),
    ("POST", "/projects/runs/{rid}/review"), ("POST", "/projects/items/{pid}/save"),
    ("POST", "/projects/items/{pid}/assets"), ("POST", "/projects/items/{pid}/brief/decisions"),
    ("POST", "/projects/items/{pid}/workflows/validate"),
}


def guard(req, pattern):
    if req.method != "GET" and req.from_chat and (req.method, pattern) not in CHAT_MAY:
        raise forbidden("Do this in MarvinOS Projects")


def flag(q, k):
    return q.get(k, "").lower() in ("1", "true", "yes")


class App:
    def __init__(self, cfg, adapter=None):
        self.cfg = cfg
        os.makedirs(cfg.state_dir, mode=0o700, exist_ok=True)
        self.db = DB(os.path.join(cfg.state_dir, "state.db"))
        self.store = Store(cfg, self.db)
        self.files = Files(self.store)
        self.selector = Selector(cfg, self.store, self.files, adapter)
        self.executor = Executor(self.store, self.files, self.selector)
        self.workflows = W.Workflows(self.store, self.executor)
        self.runner = Runner(self.store, self.executor, self.workflows)
        self.drafts = Drafts(self.store, self.executor, self.workflows, self.runner)
        self.triggers = Triggers(self.store, self.files, self.workflows, self.runner)
        self.runner.on_change.append(lambda r: self.mark_pending())
        self.triggers.on_change.append(self.mark_pending)
        self.files.on_asset.append(self._index_later)
        self.polls = threading.BoundedSemaphore(40)
        self.router = Router()
        self.router.guard = guard
        self._routes()
        self._workflow_routes()
        self._automation_routes()
        self.mark_pending()

    def mark_pending(self):
        """Leave a marker so the service starts at the next login while work remains."""
        path = os.path.join(self.cfg.state_dir, "pending")
        with self.runner.lock, contextlib.suppress(OSError):
            want = self.runner.busy() or self.triggers.armed()
            if want and not os.path.exists(path):
                os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
            elif not want and os.path.exists(path):
                os.unlink(path)

    def _index_later(self, p, rec):
        """Ask File API to index files that arrived outside a workflow. Workflows do this themselves."""
        if rec.get("origin") == "workflow":
            return
        params = rec.get("params") or {}
        text = "\n".join(x for x in (rec.get("prompt"), params.get("lyrics")) if isinstance(x, str) and x)
        item = {"path": os.path.join(p.root, rec["path"]), "text": text[:8000], "generated": is_generated(rec)}

        def send():
            with contextlib.suppress(Exception):
                ad = self.selector.get()
                if "indexing" in ad.features:
                    ad.index(p.id, [item])
        threading.Thread(target=send, daemon=True).start()

    def busy(self):
        return self.runner.busy() or self.drafts.busy() or self.triggers.armed()

    def close(self):
        self.db.wake()
        self.triggers.shutdown()
        self.drafts.shutdown()
        self.runner.shutdown()
        self.db.close()

    def _routes(self):
        R = self.router.route
        st, fl = self.store, self.files
        P = "/projects/items/{pid}"

        @R("GET", "/projects/health")
        def health(req):
            return {"ok": True, "service": "marvinos-projects", "version": __version__, "api_version": API_VERSION}

        @R("GET", "/projects/status")
        def status(req):
            ad = self.selector.get()
            return {"adapter": ad.name, "features": sorted(ad.features), "contract_version": CONTRACT_VERSION,
                    "detail": getattr(ad, "reason", ""), "projects_dir": self.cfg.projects_dir,
                    "limits": dataclasses.asdict(self.cfg.limits), "defaults": mf.DEFAULTS,
                    "choices": mf.CHOICES, "categories": mf.CATEGORIES}

        @R("GET", "/projects/options")
        def options(req):
            return self.selector.get().options()

        @R("GET", "/projects/events")
        def events(req):
            after = get_int(req.query, "after", None, 0, 2**62)
            wait = get_int(req.query, "wait", 0, 0, 60)
            if not wait:
                return self.db.events(after, 0)
            if not self.polls.acquire(blocking=False):
                raise ProjectsError(429, "Too many listeners are waiting for changes")
            try:
                return self.db.events(after, wait)
            finally:
                self.polls.release()

        # projects
        @R("GET", "/projects/items")
        def items(req):
            return st.list(flag(req.query, "archived"))

        @R("POST", "/projects/items")
        def create(req):
            b = F(req.body, ("name", "description", "brief", "parent_id", "template", "settings", "activate"), ("name",))
            if req.from_chat and (b.get("brief") or b.get("settings")):
                raise forbidden("Set the brief and settings in MarvinOS Projects")
            p = st.create(get_str(b, "name", required=True, maxlen=200), get_str(b, "description", "", maxlen=2000),
                          get_str(b, "brief", None, maxlen=self.cfg.limits.max_brief_file, strip=False),
                          get_str(b, "parent_id"), get_str(b, "template", "blank"), get_dict(b, "settings"),
                          get_bool(b, "activate"))
            return Reply(st.view(p), 201)

        @R("POST", "/projects/adopt")
        def adopt(req):
            b = F(req.body, ("path", "name"), ("path",))
            return st.view(st.adopt(get_str(b, "path", required=True, maxlen=4096), get_str(b, "name")))

        @R("POST", "/projects/rescan")
        def rescan(req):
            b = F(req.body, ("deep",))
            st.rescan(get_bool(b, "deep"))
            return st.list(True)

        @R("POST", "/projects/duplicates/resolve")
        def resolve(req):
            b = F(req.body, ("path",), ("path",))
            return st.view(st.resolve_duplicate(get_str(b, "path", required=True, maxlen=4096)))

        @R("GET", "/projects/tree")
        def tree(req):
            return st.tree(flag(req.query, "archived"))

        @R("GET", "/projects/templates")
        def templates(req):
            return {"templates": list(st.templates.values())}

        @R("GET", P)
        def item(req, pid):
            return st.view(st.get(pid))

        @R("PATCH", P)
        def patch(req, pid):
            b = F(req.body, ("description", "settings", "revision"))
            return st.view(st.update(pid, get_str(b, "description", maxlen=2000),
                                     get_dict(b, "settings") if "settings" in b else None,
                                     get_int(b, "revision", None, 0, 2**62)))

        @R("POST", P + "/rename")
        def rename(req, pid):
            b = F(req.body, ("name",), ("name",))
            return st.view(st.rename(pid, get_str(b, "name", required=True, maxlen=200)))

        @R("POST", P + "/move")
        def move(req, pid):
            b = F(req.body, ("parent_id", "location"), ("parent_id",))
            return st.view(st.move(pid, get_str(b, "parent_id"), get_str(b, "location", maxlen=4096)))

        @R("POST", P + "/archive")
        def archive(req, pid):
            F(req.body, ())
            return st.view(st.archive(pid))

        @R("POST", P + "/restore")
        def restore(req, pid):
            F(req.body, ())
            return st.view(st.restore(pid))

        @R("POST", P + "/remove")
        def remove(req, pid):
            F(req.body, ())
            st.remove(pid)
            return {"removed": pid}

        @R("POST", P + "/trash")
        def trash(req, pid):
            b = F(req.body, ("confirm",))
            st.trash(pid, get_str(b, "confirm", ""))
            return {"trashed": pid}

        @R("GET", "/projects/active")
        def active(req):
            return st.active()

        @R("PUT", "/projects/active")
        def set_active(req):
            b = F(req.body, ("project_id",), ("project_id",))
            return st.set_active(get_str(b, "project_id"))

        @R("GET", P + "/brief")
        def brief(req, pid):
            return st.brief(pid)

        @R("PUT", P + "/brief")
        def put_brief(req, pid):
            b = F(req.body, ("text", "hash"), ("text", "hash"))
            return st.write_brief(pid, get_str(b, "text", "", maxlen=self.cfg.limits.max_brief_file, strip=False),
                                  get_str(b, "hash", required=True))

        @R("POST", P + "/brief/decisions")
        def decision(req, pid):
            b = F(req.body, ("text", "approved"), ("text",))
            return st.add_decision(pid, get_str(b, "text", required=True, maxlen=1000), get_bool(b, "approved"))

        @R("GET", P + "/context")
        def context(req, pid):
            return st.context(pid)

        @R("POST", P + "/open-chat")
        def open_chat(req, pid):
            F(req.body, ())
            return self.selector.get().open_chat(st.context(pid))

        # files
        @R("GET", P + "/files")
        def files(req, pid):
            return fl.listing(pid, req.query.get("path", ""))

        @R("GET", P + "/files/recent")
        def recent(req, pid):
            return fl.recent(pid, get_int(req.query, "limit", 10, 1, 100))

        @R("GET", P + "/files/content")
        def content(req, pid):
            _, parts, fh = fl.open(pid, req.query.get("path", ""))
            mime, inline = content_type(parts[-1])
            if flag(req.query, "download"):
                inline = False
            return file_reply(fh, parts[-1], mime, inline, req.headers.get("range"), self.cfg.limits.max_serve)

        @R("GET", P + "/files/preview")
        def preview(req, pid):
            return fl.preview(pid, req.query.get("path", ""))

        @R("POST", P + "/files/import")
        def imp(req, pid):
            b = F(req.body, ("source", "folder"), ("source",))
            return Reply(fl.import_file(pid, get_str(b, "source", required=True, maxlen=4096),
                                        get_str(b, "folder")), 201)

        @R("POST", P + "/files/upload", limit=self.cfg.limits.max_upload_body)
        def upload(req, pid):
            b = F(req.body, ("name", "content_base64", "folder"), ("name", "content_base64"))
            if not isinstance(b["content_base64"], str):
                raise invalid("content_base64 must be text")
            return Reply(fl.upload(pid, get_str(b, "name", required=True, maxlen=255), b["content_base64"],
                                   get_str(b, "folder")), 201)

        @R("POST", P + "/save")
        def save(req, pid):
            b = F(req.body, ("kind", "title", "text", "origin", "web_sources"), ("title", "text"))
            return Reply(fl.save_text(pid, get_str(b, "kind", "note"), get_str(b, "title", required=True, maxlen=200),
                                      get_str(b, "text", required=True, maxlen=500000), get_str(b, "origin", "user"),
                                      b.get("web_sources")), 201)

        @R("GET", P + "/assets")
        def assets(req, pid):
            return fl.assets(pid, req.query.get("q", "")[:200], get_int(req.query, "limit", 100, 1, 1000))

        @R("POST", P + "/assets")
        def register(req, pid):
            b = F(req.body, ("path", "origin", "action", "prompt", "params", "model", "seed", "sources",
                             "web_sources", "idempotency_key", "kind"), ("path",))
            return Reply(fl.register(pid, b), 201)

        @R("GET", P + "/assets/{aid}")
        def asset(req, pid, aid):
            return fl.asset(pid, aid)

        @R("GET", P + "/assets/{aid}/again")
        def again(req, pid, aid):
            return fl.again(pid, aid)

        # actions and runs
        @R("GET", "/projects/actions")
        def actions(req):
            if flag(req.query, "refresh"):
                getattr(self.selector.get(), "invalidate", lambda: None)()
            reg = self.executor.registry()
            return {"adapter": self.selector.get().name, "actions": list(reg.values()) + list(W.BUILTINS.values())}

        @R("POST", P + "/actions/{action}")
        def act(req, pid, action):
            b = F(req.body, ("params", "output_subfolder", "output_name", "web_confirmed", "consent"))
            return Reply(self.runner.start_action(pid, action, get_dict(b, "params"),
                                                  get_str(b, "output_subfolder", ""), get_str(b, "output_name", "", maxlen=120),
                                                  get_bool(b, "web_confirmed"), get_bool(b, "consent")), 202)

        @R("GET", "/projects/runs")
        def runs(req):
            return self.runner.list(req.query.get("project_id"), req.query.get("state"),
                                    get_int(req.query, "limit", 50, 1, 500))

        @R("GET", "/projects/runs/{rid}")
        def run(req, rid):
            return self.runner.get(rid)

    def _workflow_routes(self):
        R = self.router.route
        wf, rn = self.workflows, self.runner
        P = "/projects/items/{pid}"

        @R("GET", "/projects/workflow-schema")
        def wschema(req):
            return W.SCHEMA

        @R("GET", P + "/workflows")
        def wlist(req, pid):
            return wf.list(pid)

        @R("POST", P + "/workflows")
        def wnew(req, pid):
            b = F(req.body, ("workflow", "template"))
            if ("workflow" in b) == ("template" in b):
                raise invalid("Give either workflow or template")
            if "template" in b:
                t = wf.lib_get(get_str(b, "template", required=True))
                return Reply(wf.create(pid, t["workflow"]) if t["approved"] else wf.import_(pid, t["workflow"]), 201)
            return Reply(wf.create(pid, get_dict(b, "workflow")), 201)

        @R("POST", P + "/workflows/validate")
        def wcheck(req, pid):
            b = F(req.body, ("workflow", "inputs"), ("workflow",))
            res = wf.check(pid, get_dict(b, "workflow"), get_dict(b, "inputs") if "inputs" in b else None)
            res.pop("file_reviews", None)
            return res

        @R("POST", P + "/workflows/import")
        def wimport(req, pid):
            b = F(req.body, ("workflow",), ("workflow",))
            return Reply(wf.import_(pid, get_dict(b, "workflow")), 201)

        @R("GET", P + "/workflows/{wid}")
        def wget(req, pid, wid):
            return wf.get(pid, wid)

        @R("PUT", P + "/workflows/{wid}")
        def wput(req, pid, wid):
            b = F(req.body, ("workflow", "hash"), ("workflow",))
            return wf.save(pid, wid, get_dict(b, "workflow"), get_str(b, "hash"))

        @R("DELETE", P + "/workflows/{wid}")
        def wdel(req, pid, wid):
            return wf.delete(pid, wid)

        @R("POST", P + "/workflows/{wid}/approve")
        def wok(req, pid, wid):
            b = F(req.body, ("hash",), ("hash",))
            return wf.approve(pid, wid, get_str(b, "hash", required=True))

        @R("GET", "/projects/library")
        def lib(req):
            return wf.lib_list()

        @R("GET", "/projects/library/{wid}")
        def lget(req, wid):
            return wf.lib_get(wid)

        @R("PUT", "/projects/library/{wid}")
        def lput(req, wid):
            b = F(req.body, ("workflow", "imported"), ("workflow",))
            return wf.lib_save(wid, get_dict(b, "workflow"), get_bool(b, "imported"))

        @R("DELETE", "/projects/library/{wid}")
        def ldel(req, wid):
            return wf.lib_delete(wid)

        @R("POST", P + "/runs")
        def start(req, pid):
            b = F(req.body, ("workflow_id", "inputs", "origin", "web_confirmed", "consent"), ("workflow_id",))
            origin = get_str(b, "origin", "manual")
            if req.from_chat:
                origin = "chat"
            if origin not in ("manual", "chat", "cli"):
                raise invalid("origin must be manual, chat, or cli")
            return Reply(rn.start(pid, get_str(b, "workflow_id", required=True), get_dict(b, "inputs"), origin,
                                  get_bool(b, "web_confirmed"), get_bool(b, "consent")), 202)

        @R("POST", "/projects/runs/{rid}/cancel")
        def cancel(req, rid):
            F(req.body, ())
            return rn.cancel(rid)

        @R("POST", "/projects/runs/{rid}/retry")
        def retry(req, rid):
            F(req.body, ())
            return rn.retry(rid)

        @R("POST", "/projects/runs/{rid}/resume")
        def resume(req, rid):
            b = F(req.body, ("step", "decision"))
            return rn.resume(rid, get_str(b, "step"), get_str(b, "decision"))

        @R("POST", "/projects/runs/{rid}/review")
        def review(req, rid):
            b = F(req.body, ("step", "decision", "choice"), ("step", "decision"))
            return rn.review(rid, get_str(b, "step", required=True), get_str(b, "decision", required=True),
                             get_int(b, "choice", None, 0, 1000))

    def _automation_routes(self):
        R = self.router.route
        dr, tr = self.drafts, self.triggers
        P = "/projects/items/{pid}"

        @R("GET", "/projects/drafts")
        def dlist(req):
            out = dr.list(req.query.get("project_id"))
            if flag(req.query, "options"):
                out["options"] = dr.options()
            return out

        @R("POST", P + "/drafts")
        def dnew(req, pid):
            b = F(req.body, ("description", "deep_thinking"), ("description",))
            return Reply(dr.start(pid, get_str(b, "description", required=True, maxlen=4000),
                                  get_bool(b, "deep_thinking")), 202)

        @R("GET", "/projects/drafts/{did}")
        def dget(req, did):
            return dr.get(did)

        @R("POST", "/projects/drafts/{did}/approve")
        def dok(req, did):
            b = F(req.body, ("workflow",))
            return Reply(dr.approve(did, get_dict(b, "workflow") or None), 201)

        @R("DELETE", "/projects/drafts/{did}")
        def ddel(req, did):
            return dr.discard(did)

        @R("GET", "/projects/triggers")
        def tlist(req):
            return tr.list(req.query.get("project_id"))

        @R("POST", P + "/triggers")
        def tnew(req, pid):
            return Reply(tr.create(pid, req.body), 201)

        @R("GET", "/projects/triggers/{tid}")
        def tget(req, tid):
            return tr.get(tid)

        @R("PATCH", "/projects/triggers/{tid}")
        def tset(req, tid):
            return tr.update(tid, req.body)

        @R("DELETE", "/projects/triggers/{tid}")
        def tdel(req, tid):
            return tr.delete(tid)
