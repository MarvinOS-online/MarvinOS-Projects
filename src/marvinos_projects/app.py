"""The service: wires components together and defines the API routes."""

from __future__ import annotations

import dataclasses
import os

from . import API_VERSION, CONTRACT_VERSION, __version__, manifest as mf
from .actions import Executor
from .adapters import Selector
from .db import DB
from .errors import invalid
from .files import Files, content_type
from .runner import Runner
from .server import Reply, Router, file_reply
from .store import Store
from .util import check_fields as F, get_bool, get_dict, get_int, get_str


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
        self.runner = Runner(self.store, self.executor)
        self.router = Router()
        self._routes()

    def busy(self):
        return self.runner.busy()

    def close(self):
        self.db.wake()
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
            return self.db.events(after, get_int(req.query, "wait", 0, 0, 60))

        # projects
        @R("GET", "/projects/items")
        def items(req):
            return st.list(flag(req.query, "archived"))

        @R("POST", "/projects/items")
        def create(req):
            b = F(req.body, ("name", "description", "brief", "parent_id", "template", "settings", "activate"), ("name",))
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
            return {"adapter": self.selector.get().name, "actions": list(reg.values())}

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
