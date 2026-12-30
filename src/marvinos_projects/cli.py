"""marvinos-projects command line."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import __version__
from .client import Client
from .config import Config
from .errors import ProjectsError
from .util import dumps, refuse_root

DONE = {"succeeded", "failed", "cancelled", "interrupted"}


def out(text=""):
    print(text)


def load_json(arg):
    if arg is None:
        return {}
    try:
        if arg == "-":
            return json.load(sys.stdin)
        if arg.startswith("@"):
            with open(arg[1:], encoding="utf-8") as fh:
                return json.load(fh)
        if not arg.lstrip().startswith(("{", "[")) and os.path.isfile(arg):
            with open(arg, encoding="utf-8") as fh:
                return json.load(fh)
        return json.loads(arg)
    except (OSError, ValueError) as exc:
        raise ProjectsError(400, f"Could not read JSON: {exc}") from None


def kv(pairs):
    d = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ProjectsError(400, f"Expected key=value, got '{pair}'")
        k, v = pair.split("=", 1)
        try:
            val = json.loads(v)
        except ValueError:
            val = v
        d[k] = val
    return d


class CLI:
    def __init__(self, client, as_json):
        self.c, self.as_json = client, as_json

    def show(self, data, fn=None):
        if self.as_json:
            out(dumps(data, True).rstrip())
        elif fn:
            fn(data)
        else:
            out(dumps(data, True).rstrip())
        return data

    def pid(self, ref=None):
        if not ref:
            a = self.c.get("/active")["project_id"]
            if not a:
                raise ProjectsError(400, "No active project. Name one with -p or run 'marvinos-projects use NAME'")
            return a
        if ref.startswith("p_") and len(ref) == 18:
            return ref
        items = self.c.get("/items", archived="true")["projects"]
        low = ref.lower()
        hits = [p for p in items if "/".join(b["name"] for b in p["breadcrumb"]).lower() == low] or \
               [p for p in items if p["name"].lower() == low]
        if not hits:
            raise ProjectsError(404, f"No project named '{ref}'")
        if len(hits) > 1:
            raise ProjectsError(409, f"Several projects are named '{ref}'. Use Parent/Child or the id")
        return hits[0]["id"]

    def P(self, a, suffix=""):
        return f"/items/{self.pid(getattr(a, 'project', None))}{suffix}"


def crumb(p):
    return " / ".join(b["name"] for b in p["breadcrumb"])


def show_project(p):
    out(f"{crumb(p)}  ({p['id']})" + ("  [archived]" if p["archived"] else ""))
    out(f"  {p['root']}")
    if p.get("description"):
        out(f"  {p['description']}")


def show_settings(p):
    for k, v in p["effective_settings"].items():
        src = "" if v["source"] == p["id"] else f"  (from {v['source_name']})"
        out(f"  {k:22} {json.dumps(v['value'])}{src}")


def show_run(r):
    out(f"{r['id']}  {r['name']}  [{r['state']}]")
    for s in r.get("steps", []):
        out(f"  {s['state']:15} {s['id']} ({s['action']})" + (f"  {s['error']}" if s.get("error") else ""))
        rv = s.get("review")
        if rv and s["state"] == "waiting_review":
            out(f"    Review: {rv.get('message', '')}")
            if rv.get("show"):
                out("    " + str(rv["show"])[:1500].replace("\n", "\n    "))
            for i, ch in enumerate(rv.get("choices") or []):
                out(f"    [{i}] {ch if isinstance(ch, str) else json.dumps(ch)}")
        text = (s.get("outputs") or {}).get("text")
        if text and len(r["steps"]) == 1:
            out(text)
    for f in r.get("files", []):
        out(f"  file: {f['path']}" + ("  (partial result)" if f.get("partial") else ""))
    if r.get("error"):
        out(f"  error: {r['error']}")


def wait_run(cli, rid):
    while True:
        r = cli.c.get(f"/runs/{rid}")
        if r["state"] in DONE or r["state"] == "waiting_review":
            return r
        time.sleep(0.5)


COMMANDS = {}


def command(name, help, *args, project=False):
    def deco(fn):
        COMMANDS[name] = (help, args, project, fn)
        return fn
    return deco


def arg(*names, **kw):
    return names, kw


@command("status", "Show service and File API status")
def _(cli, a):
    def f(d):
        out(f"MarvinOS Projects {__version__}")
        out(f"File API: {d['adapter']}" + (f" ({d['detail']})" if d["detail"] else ""))
        out(f"Projects folder: {d['projects_dir']}")
    cli.show(cli.c.get("/status"), f)


@command("list", "List projects", arg("--all", action="store_true", help="include archived"))
def _(cli, a):
    active = cli.c.get("/active")["project_id"]

    def f(d):
        if not d["projects"]:
            out("No projects yet. Create one with: marvinos-projects create NAME")
        for p in d["projects"]:
            out(f"{'*' if p['id'] == active else ' '} {'  ' * (p['depth'] - 1)}{p['name']}  ({p['id']})"
                + ("  [archived]" if p["archived"] else ""))
        for pr in d["problems"]:
            out(f"! {pr['path']}: {pr['detail']}")
    cli.show(cli.c.get("/items", archived="true" if a.all else "false"), f)


@command("create", "Create a project", arg("name"), arg("--parent"), arg("--description", default=""),
         arg("--brief"), arg("--template", default="blank"), arg("--set", action="append", metavar="KEY=VALUE"),
         arg("--use", action="store_true", help="make it active"))
def _(cli, a):
    body = {"name": a.name, "description": a.description, "template": a.template, "settings": kv(a.set),
            "activate": a.use}
    if a.parent:
        body["parent_id"] = cli.pid(a.parent)
    if a.brief is not None:
        body["brief"] = a.brief
    cli.show(cli.c.post("/items", body), show_project)


@command("adopt", "Make an existing folder a project", arg("path"), arg("--name"))
def _(cli, a):
    cli.show(cli.c.post("/adopt", {"path": os.path.abspath(os.path.expanduser(a.path)), "name": a.name}), show_project)


@command("rescan", "Rebuild the project list from disk", arg("--deep", action="store_true"))
def _(cli, a):
    cli.show(cli.c.post("/rescan", {"deep": a.deep}),
             lambda d: out(f"{len(d['projects'])} projects, {len(d['problems'])} problems"))


@command("fix-duplicate", "Give a copied project folder a new id", arg("path"))
def _(cli, a):
    cli.show(cli.c.post("/duplicates/resolve", {"path": os.path.abspath(a.path)}), show_project)


@command("templates", "List project templates")
def _(cli, a):
    cli.show(cli.c.get("/templates"), lambda d: [out(f"{t['id']:14} {t['name']}: {t['description']}")
                                                 for t in d["templates"]])


@command("show", "Show a project", project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a)), lambda p: (show_project(p), show_settings(p)))


@command("use", "Make a project active, or 'none'", arg("name"))
def _(cli, a):
    pid = None if a.name == "none" else cli.pid(a.name)
    cli.show(cli.c.call("PUT", "/active", {"project_id": pid}), show_active)


def show_active(d):
    out(f"Active project: {crumb(d['project'])}" if d["project"] else "No active project")


@command("active", "Show the active project")
def _(cli, a):
    cli.show(cli.c.get("/active"), show_active)


@command("context", "Show the resolved project context", project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a, "/context")))


@command("rename", "Rename a project", arg("name"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/rename"), {"name": a.name}), show_project)


@command("move", "Move a project under another, or to the top level", arg("--parent"), arg("--to"), project=True)
def _(cli, a):
    body = {"parent_id": cli.pid(a.parent) if a.parent else None}
    if a.to:
        body["location"] = os.path.abspath(a.to)
    cli.show(cli.c.post(cli.P(a, "/move"), body), show_project)


for _verb, _help in (("archive", "Archive a project"), ("restore", "Restore an archived project"),
                     ("remove", "Remove a project from the list, keeping its files")):
    def _make(verb):
        def fn(cli, a):
            cli.show(cli.c.post(cli.P(a, "/" + verb)), lambda d: out(f"Done: {verb}"))
        return fn
    command(_verb, _help, project=True)(_make(_verb))


@command("trash", "Move a project's folder to the Trash", arg("--confirm", required=True, metavar="NAME"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/trash"), {"confirm": a.confirm}), lambda d: out("Moved to the Trash"))


@command("set", "Change settings; KEY=null inherits again", arg("pairs", nargs="+", metavar="KEY=VALUE"), project=True)
def _(cli, a):
    cli.show(cli.c.call("PATCH", cli.P(a), {"settings": kv(a.pairs)}), show_settings)


@command("brief", "Show or replace the brief", arg("--file", help="read the new brief from a file, - for stdin"),
         project=True)
def _(cli, a):
    path = cli.P(a, "/brief")
    cur = cli.c.get(path)
    if a.file:
        text = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
        cur = cli.c.call("PUT", path, {"text": text, "hash": cur["hash"]})
    cli.show(cur, lambda d: out(d["text"] or "(The brief is empty)"))


@command("decide", "Add a decision to the brief", arg("text"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/brief/decisions"), {"text": a.text, "approved": True}), lambda d: out(d["text"]))


@command("files", "List project files", arg("path", nargs="?", default=""), project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a, "/files"), path=a.path),
             lambda d: [out(e["name"] + ("/" if e["type"] == "folder" else "")) for e in d["entries"]]
             + [out(f"{s['path']}/  ({s['name']})") for s in d["shared"]])


@command("import", "Copy a file into the project", arg("source"), arg("--folder"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/files/import"), {"source": os.path.abspath(a.source), "folder": a.folder}),
             lambda d: out(d["path"]))


@command("note", "Save a note", arg("title"), arg("text"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/save"), {"title": a.title, "text": a.text}), lambda d: out(d["path"]))


@command("assets", "List generated and imported files", arg("query", nargs="?", default=""), project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a, "/assets"), q=a.query),
             lambda d: [out(f"{x['id']}  {x['created_at']}  {x['path']}  [{x['status']}]  {x['prompt'][:60]}")
                        for x in d["assets"]])


@command("asset", "Show one file record", arg("id"), project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a, f"/assets/{a.id}")))


@command("chat", "Open Chat in this project", project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/open-chat")), lambda d: out("Chat opened"))


@command("actions", "List available actions")
def _(cli, a):
    cli.show(cli.c.get("/actions"), lambda d: [out(f"{x['id']:28} {x['title']}" + ("" if x["available"] else
                                                   f"  (unavailable: {x['reason']})")) for x in d["actions"]])


def finish(cli, r, wait):
    if wait:
        r = wait_run(cli, r["id"])
    cli.show(r, show_run)
    return 1 if r["state"] in ("failed", "interrupted") else 0


@command("do", "Run one action", arg("action"), arg("params", nargs="*", metavar="KEY=VALUE"),
         arg("--params-json"), arg("--name", default=""), arg("--subfolder", default=""),
         arg("--allow-web", action="store_true"), arg("--consent", action="store_true"),
         arg("--no-wait", action="store_true"), project=True)
def _(cli, a):
    params = {**load_json(a.params_json), **kv(a.params)}
    r = cli.c.post(cli.P(a, f"/actions/{a.action}"), {"params": params, "output_name": a.name,
                   "output_subfolder": a.subfolder, "web_confirmed": a.allow_web, "consent": a.consent})
    return finish(cli, r, not a.no_wait)


@command("again", "Make another file like an earlier one", arg("id"), project=True)
def _(cli, a):
    base = cli.P(a)
    d = cli.c.get(f"{base}/assets/{a.id}/again")
    return finish(cli, cli.c.post(f"{base}/actions/{d['action']}", {"params": d["params"]}), True)


@command("runs", "List runs", arg("--all", action="store_true"), project=True)
def _(cli, a):
    q = {} if a.all or (not a.project and not cli.c.get("/active")["project_id"]) else {"project_id": cli.pid(a.project)}
    cli.show(cli.c.get("/runs", **q), lambda d: [out(f"{r['id']}  {r['created_at']}  {r['state']:15} {r['name']}")
                                                 for r in d["runs"]])


@command("run-show", "Show a run", arg("id"), arg("--wait", action="store_true"))
def _(cli, a):
    cli.show(wait_run(cli, a.id) if a.wait else cli.c.get(f"/runs/{a.id}"), show_run)


@command("watch", "Print change events")
def _(cli, a):
    nxt = cli.c.get("/events")["next"]
    try:
        while True:
            d = cli.c.get("/events", after=nxt, wait=30)
            nxt = d["next"]
            for e in d["events"]:
                print(dumps(e), flush=True)
    except KeyboardInterrupt:
        return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="marvinos-projects", description="MarvinOS Projects")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")
    s = sub.add_parser("serve", help="run the service in the foreground")
    s.add_argument("--socket")
    s.add_argument("--idle", type=float, help="seconds before exiting when idle; 0 never exits")
    for name, (help, args, project, _) in COMMANDS.items():
        s = sub.add_parser(name, help=help, description=help)
        s.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON")
        if project:
            s.add_argument("-p", "--project", help="project name or id (default: the active project)")
        for names, kw in args:
            s.add_argument(*names, **kw)
    return ap


def main(argv=None):
    refuse_root()
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        from .service import serve
        return serve(Config.from_env(socket_path=a.socket, idle_seconds=a.idle))
    if not a.cmd:
        ap.print_help()
        return 0
    cli = CLI(Client(), a.json)
    try:
        return COMMANDS[a.cmd][3](cli, a) or 0
    except ProjectsError as exc:
        if a.json:
            out(dumps(exc.body()))
        else:
            print(f"marvinos-projects: {exc.detail}", file=sys.stderr)
            for e in exc.extra.get("errors", [])[:20]:
                print(f"  {e['path']}: {e['message']}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"marvinos-projects: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
