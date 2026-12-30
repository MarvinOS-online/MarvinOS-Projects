"""marvinos-projects command line."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

from . import __version__
from .client import Client
from .config import Config
from .errors import ProjectsError
from .util import dumps, refuse_root

DONE = {"succeeded", "failed", "cancelled", "interrupted"}


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def safe(text):
    """Drop control characters so file and model text cannot drive the terminal."""
    return _CTRL.sub("", str(text).replace("\r\n", "\n"))


def out(text=""):
    print(safe(text))


def out_json(data, pretty=True):
    text = dumps(data, pretty).rstrip()
    print(_CTRL.sub(lambda m: f"\\u{ord(m.group()):04x}", text))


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


def kv(pairs, strings=()):
    d = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ProjectsError(400, f"Expected key=value, got '{pair}'")
        k, v = pair.split("=", 1)
        try:
            val = v if k in strings else json.loads(v)
        except ValueError:
            val = v
        d[k] = val
    return d


class CLI:
    def __init__(self, client, as_json):
        self.c, self.as_json = client, as_json

    def show(self, data, fn=None):
        if self.as_json:
            out_json(data)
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
    strings = set()
    if a.params:
        for x in cli.c.get("/actions")["actions"]:
            if x["id"] == a.action:
                strings = {k for k, v in x["input_schema"].get("properties", {}).items() if v.get("type") == "string"}
    params = {**load_json(a.params_json), **kv(a.params, strings)}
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


# ---------- workflows ----------
def text_inputs(wf):
    ins = wf.get("inputs") if isinstance(wf, dict) else None
    return {k for k, d in (ins or {}).items() if isinstance(d, dict) and d.get("type") in ("string", "text", "file")}


def show_plan(d):
    for i, s in enumerate(d["plan"], 1):
        bits = [f"after {', '.join(s['depends_on'])}" if s["depends_on"] else "",
                f"up to {s['repeat']}x" if s.get("repeat", 1) > 1 else "",
                "if condition holds" if s.get("conditional") else "",
                f"needs {s['needs_approval']}" if s["needs_approval"] else "",
                f"-> {s['destination']}/" if s["destination"] else ""]
        out(f"{i:2}. {s['step']}: {s['title']} ({s['action']})  " + "  ".join(b for b in bits if b))
    for w in d["warnings"]:
        out(f"warning: {w['path']}: {w['message']}")
    for e in d["errors"]:
        out(f"error: {e['path']}: {e['message']}")
    out("Ready to run." if d["valid"] else "This workflow cannot run yet.")


def show_wf(e):
    out(f"{e['id']}  {e['workflow']['name']}" + ("" if e["approved"] else "  [needs review]"))


@command("workflows", "List workflows", project=True)
def _(cli, a):
    def f(d):
        if not d["workflows"]:
            out("No workflows. See 'marvinos-projects library'.")
        for w in d["workflows"]:
            tags = (f"  (from {w['source_name']})" if w["inherited"] else "") + \
                   (f"  [invalid: {w['error']}]" if w.get("error") else "" if w["approved"] else "  [needs review]")
            out(f"{w['id']:24} {w['name']}{tags}")
    cli.show(cli.c.get(cli.P(a, "/workflows")), f)


@command("workflow", "Show a workflow", arg("id"), project=True)
def _(cli, a):
    cli.show(cli.c.get(cli.P(a, f"/workflows/{a.id}")), lambda e: out(dumps(e["workflow"], True).rstrip()))


@command("workflow-add", "Add a workflow from a template or a file", arg("source", help="template id or JSON file"),
         project=True)
def _(cli, a):
    body = {"workflow": load_json(a.source)} if os.path.isfile(a.source) or a.source == "-" else {"template": a.source}
    cli.show(cli.c.post(cli.P(a, "/workflows"), body), show_wf)


@command("workflow-save", "Replace a workflow with the contents of a file", arg("file"), project=True)
def _(cli, a):
    wf = load_json(a.file)
    if not isinstance(wf, dict) or not wf.get("id"):
        raise ProjectsError(400, "The workflow needs an id")
    cli.show(cli.c.call("PUT", cli.P(a, f"/workflows/{wf['id']}"), {"workflow": wf}), show_wf)


@command("workflow-import", "Import a workflow for review", arg("file"), project=True)
def _(cli, a):
    cli.show(cli.c.post(cli.P(a, "/workflows/import"), {"workflow": load_json(a.file)}), show_wf)


@command("workflow-approve", "Review and approve a workflow", arg("id"), arg("--yes", action="store_true"), project=True)
def _(cli, a):
    path = cli.P(a, f"/workflows/{a.id}")
    e = cli.c.get(path)
    if not a.yes:
        if cli.as_json or not sys.stdin.isatty():
            raise ProjectsError(428, "Look at the workflow, then approve it with --yes")
        out(dumps(e["workflow"], True))
        if input("Approve this workflow? [y/N] ").strip().lower() != "y":
            return 1
    cli.show(cli.c.post(path + "/approve", {"hash": e["hash"]}), show_wf)


@command("workflow-rm", "Remove a workflow", arg("id"), project=True)
def _(cli, a):
    cli.show(cli.c.call("DELETE", cli.P(a, f"/workflows/{a.id}")), lambda d: out(f"Removed {d['removed']}"))


@command("plan", "Check a workflow and show its plan without running it", arg("id"),
         arg("inputs", nargs="*", metavar="KEY=VALUE"), project=True)
def _(cli, a):
    base = cli.P(a)
    wf = load_json(a.id) if os.path.isfile(a.id) else cli.c.get(f"{base}/workflows/{a.id}")["workflow"]
    body = {"workflow": wf}
    if a.inputs:
        body["inputs"] = kv(a.inputs, text_inputs(wf))
    d = cli.show(cli.c.post(base + "/workflows/validate", body), show_plan)
    return 0 if d["valid"] else 1


@command("library", "List workflow templates, or save/remove one", arg("op", nargs="?", choices=["list", "show", "save", "rm"], default="list"),
         arg("arg", nargs="?"), arg("--imported", action="store_true"))
def _(cli, a):
    if a.op == "list":
        return cli.show(cli.c.get("/library"), lambda d: [out(f"{t['id']:24} {t['name']}: {t['description']}")
                                                          for t in d["templates"]]) and 0
    if not a.arg:
        raise ProjectsError(400, "Name a template or file")
    if a.op == "show":
        cli.show(cli.c.get(f"/library/{a.arg}"), lambda e: out(dumps(e["workflow"], True).rstrip()))
    elif a.op == "rm":
        cli.show(cli.c.call("DELETE", f"/library/{a.arg}"), lambda d: out("Removed"))
    else:
        wf = load_json(a.arg)
        cli.show(cli.c.call("PUT", f"/library/{wf.get('id', '')}", {"workflow": wf, "imported": a.imported}), show_wf)


@command("run", "Run a workflow", arg("id"), arg("inputs", nargs="*", metavar="KEY=VALUE"),
         arg("--allow-web", action="store_true"), arg("--consent", action="store_true"),
         arg("--no-wait", action="store_true"), project=True)
def _(cli, a):
    base = cli.P(a)
    wf = cli.c.get(f"{base}/workflows/{a.id}")["workflow"]
    r = cli.c.post(base + "/runs", {"workflow_id": a.id, "inputs": kv(a.inputs, text_inputs(wf)), "origin": "cli",
                                       "web_confirmed": a.allow_web, "consent": a.consent})
    return finish(cli, r, not a.no_wait)


def _waiting(cli, rid, state, step):
    if step:
        return step
    for s in cli.c.get(f"/runs/{rid}")["steps"]:
        if s["state"] == state:
            return s["id"]
    raise ProjectsError(409, "No step is waiting for that")


for _verb in ("approve", "reject"):
    def _mk(verb):
        def fn(cli, a):
            body = {"step": _waiting(cli, a.id, "waiting_review", a.step), "decision": verb}
            if getattr(a, "choice", None) is not None:
                body["choice"] = a.choice
            return finish(cli, cli.c.post(f"/runs/{a.id}/review", body), not a.no_wait)
        return fn
    command(_verb, f"{_verb.title()} a waiting step", arg("id"), arg("--step"),
            *([arg("--choice", type=int)] if _verb == "approve" else []), arg("--no-wait", action="store_true"))(_mk(_verb))


@command("cancel", "Cancel a run", arg("id"))
def _(cli, a):
    cli.show(cli.c.post(f"/runs/{a.id}/cancel"), show_run)


@command("retry", "Retry a run from the failed step", arg("id"), arg("--no-wait", action="store_true"))
def _(cli, a):
    return finish(cli, cli.c.post(f"/runs/{a.id}/retry"), not a.no_wait)


@command("resume", "Resume an interrupted run", arg("id"), arg("decision", nargs="?", choices=["retry", "skip"]),
         arg("--step"), arg("--no-wait", action="store_true"))
def _(cli, a):
    body = {k: v for k, v in (("decision", a.decision), ("step", a.step)) if v}
    return finish(cli, cli.c.post(f"/runs/{a.id}/resume", body), not a.no_wait)


# ---------- drafts and triggers ----------
def show_draft(d):
    out(f"{d['id']}  [{d['state']}]")
    if d["error"]:
        out(f"  {d['error']}")
    if d["workflow"]:
        out(dumps(d["workflow"], True).rstrip())
        for e in d["errors"]:
            out(f"error: {e['path']}: {e['message']}")
        out(f"Not saved. Review it, then run: marvinos-projects draft-approve {d['id']}")


@command("draft", "Draft a workflow from a description", arg("description"),
         arg("--deep", action="store_true", help="allow deep thinking for this draft"),
         arg("--no-wait", action="store_true"), project=True)
def _(cli, a):
    d = cli.c.post(cli.P(a, "/drafts"), {"description": a.description, "deep_thinking": a.deep})
    while not a.no_wait and d["state"] == "drafting":
        time.sleep(1)
        d = cli.c.get(f"/drafts/{d['id']}")
    cli.show(d, show_draft)
    return 1 if d["state"] == "failed" else 0


@command("drafts", "List drafts, or show one", arg("id", nargs="?"), project=True)
def _(cli, a):
    if a.id:
        cli.show(cli.c.get(f"/drafts/{a.id}"), show_draft)
    else:
        cli.show(cli.c.get("/drafts", project_id=cli.pid(a.project)),
                 lambda d: [out(f"{x['id']}  {x['state']:9} {x['description'][:70]}") for x in d["drafts"]])


@command("draft-approve", "Save a reviewed draft as a workflow", arg("id"), arg("--file", help="edited JSON"),
         arg("--yes", action="store_true"))
def _(cli, a):
    d = cli.c.get(f"/drafts/{a.id}")
    body = {"workflow": load_json(a.file)} if a.file else {}
    if not a.yes:
        if cli.as_json or not sys.stdin.isatty():
            raise ProjectsError(428, "Look at the draft, then approve it with --yes")
        out(dumps(body.get("workflow") or d["workflow"], True))
        if input("Save this workflow? [y/N] ").strip().lower() != "y":
            return 1
    cli.show(cli.c.post(f"/drafts/{a.id}/approve", body), show_wf)


@command("draft-rm", "Discard a draft", arg("id"))
def _(cli, a):
    cli.show(cli.c.call("DELETE", f"/drafts/{a.id}"), lambda d: out("Discarded"))


def show_trigger(t):
    out(f"{t['id']}  [{'on' if t['enabled'] else 'off'}]  {t['workflow_id']}: {t['summary']}"
        + (f"  next {t['next_run']}" if t["next_run"] else "") + (f"  ({t['status']})" if t["status"] else ""))


@command("triggers", "List triggers", arg("--all", action="store_true"), project=True)
def _(cli, a):
    q = {} if a.all else {"project_id": cli.pid(a.project)}
    cli.show(cli.c.get("/triggers", **q), lambda d: [show_trigger(t) for t in d["triggers"]]
             or out("No triggers. Add one with 'marvinos-projects trigger-add'."))


@command("trigger-add", "Add a trigger for a workflow", arg("workflow"), arg("inputs", nargs="*", metavar="KEY=VALUE"),
         arg("--every", type=int, metavar="MINUTES"), arg("--at", metavar="HH:MM"),
         arg("--days", help="weekdays for --at, 0 is Monday, such as 0,1,2,3,4"),
         arg("--folder", help="run when a file is added here"), arg("--pattern"), arg("--file-input"),
         arg("--catch-up", action="store_true", help="run once after a missed time"),
         arg("--max-per-day", type=int), arg("--min-interval", type=int, metavar="SECONDS"),
         arg("--enable", action="store_true"), project=True)
def _(cli, a):
    if sum(x is not None for x in (a.every, a.at, a.folder)) != 1:
        raise ProjectsError(400, "Give one of --every, --at, or --folder")
    base = cli.P(a)
    wf = cli.c.get(f"{base}/workflows/{a.workflow}")["workflow"]
    body = {"workflow_id": a.workflow, "inputs": kv(a.inputs, text_inputs(wf)), "enabled": a.enable,
            "missed": "once" if a.catch_up else "skip"}
    if a.folder:
        body.update(kind="folder", folder=a.folder)
        body.update({k: v for k, v in (("pattern", a.pattern), ("file_input", a.file_input)) if v})
    elif a.every is not None:
        body.update(kind="schedule", schedule={"every_minutes": a.every})
    else:
        body.update(kind="schedule", schedule={"daily_at": a.at})
        if a.days:
            try:
                body["schedule"]["days"] = [int(x) for x in a.days.split(",")]
            except ValueError:
                raise ProjectsError(400, "--days takes numbers such as 0,1,2") from None
    body.update({k: v for k, v in (("max_per_day", a.max_per_day), ("min_interval", a.min_interval)) if v})
    cli.show(cli.c.post(base + "/triggers", body), show_trigger)


@command("trigger", "Turn a trigger on or off, or remove it", arg("id"), arg("op", choices=["on", "off", "rm"]))
def _(cli, a):
    if a.op == "rm":
        cli.show(cli.c.call("DELETE", f"/triggers/{a.id}"), lambda d: out("Removed"))
    else:
        cli.show(cli.c.call("PATCH", f"/triggers/{a.id}", {"enabled": a.op == "on"}), show_trigger)


@command("watch", "Print change events")
def _(cli, a):
    nxt = cli.c.get("/events")["next"]
    try:
        while True:
            try:
                d = cli.c.get("/events", after=nxt, wait=30)
            except ProjectsError as exc:
                if exc.status != 429:
                    raise
                time.sleep(5)
                continue
            nxt = d["next"]
            for e in d["events"]:
                out_json(e, False)
                sys.stdout.flush()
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
    s = sub.add_parser("ui", help="open the desktop window")
    s.add_argument("--project", help="project id to show")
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
    if a.cmd == "ui":
        from .desktop import main as ui
        return ui(a.project)
    if not a.cmd:
        ap.print_help()
        return 0
    cli = CLI(Client(), a.json)
    try:
        return COMMANDS[a.cmd][3](cli, a) or 0
    except ProjectsError as exc:
        if a.json:
            out_json(exc.body(), False)
        else:
            print(safe(f"marvinos-projects: {exc.detail}"), file=sys.stderr)
            for e in exc.extra.get("errors", [])[:20]:
                print(safe(f"  {e['path']}: {e['message']}"), file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"marvinos-projects: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
