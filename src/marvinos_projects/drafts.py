"""Draft a workflow from a plain-language description.

A draft is only a proposal. It is never saved as a workflow or run until the
user reviews and approves it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time

from . import catalog, schema, workflow as W
from .adapters.base import strip_thinking
from .errors import BackendError, Cancelled, ProjectsError, conflict, not_found
from .util import dumps, iso, loads_strict, new_id

log = logging.getLogger("marvinos_projects.drafts")

REPAIRS = 2
MAX_STEPS = 12
KEEP = 7 * 86400
HIDDEN = {"seed", "width", "height", "voice", "max_chars", "mode", "instructions", "effort", "speed", "mask",
          "strength", "references", "folder"}
STEP_KEYS = ("id", "title", "action", "params", "if", "on_failure")
OPS = set(W.SCHEMA["properties"]["steps"]["items"]["properties"]["if"]["properties"]["op"]["enum"])
TYPES = {"string": "string", "str": "string", "text": "text", "number": "number", "float": "number",
         "integer": "integer", "int": "integer", "boolean": "boolean", "bool": "boolean", "file": "file",
         "path": "file", "list": "list", "array": "list"}
ALIASES = {"prompt": ("text", "instructions", "instruction", "description", "input", "query", "task"),
           "text": ("content", "body", "input", "prompt", "message"),
           "query": ("q", "search", "prompt", "text", "topic"),
           "question": ("query", "prompt", "text"),
           "file": ("path", "file_path", "image", "audio", "recording", "input", "source"),
           "caption": ("prompt", "style", "description", "text"),
           "message": ("prompt", "question", "text", "title"),
           "show": ("content", "value", "input", "text"),
           "items": ("list", "input", "over"),
           "context": ("input", "material", "source", "content"),
           "title": ("name", "heading")}

EXAMPLE = {"name": "Summarize a file", "description": "Read a file and save a short summary.",
           "inputs": {"source": {"type": "file", "title": "File to summarize"}},
           "steps": [{"id": "read", "title": "Read the file", "action": "files.read",
                      "params": {"file": "${inputs.source}"}},
                     {"id": "summary", "title": "Summarize", "action": "llm.generate",
                      "params": {"prompt": "Summarize this in five bullets.", "context": "${steps.read.text}"}},
                     {"id": "check", "title": "Check the summary", "action": "review",
                      "params": {"message": "Keep this summary?", "show": "${steps.summary.text}"}},
                     {"id": "save", "title": "Save", "action": "note",
                      "params": {"title": "Summary", "text": "${steps.check.text}"}}]}


def offered(reg, policy):
    """Actions a draft may use. Raw Office actions are too intricate for a small model."""
    out = {}
    for aid, a in W.all_actions(reg).items():
        if not a["available"] or aid == "text.sanitize" or (a["uses_network"] and policy == "never"):
            continue
        if aid.startswith("office.") and aid not in catalog.HELPERS and aid != "office.convert_document":
            continue
        out[aid] = a
    return out


def _kind(s):
    if schema.is_file(s):
        return "file"
    s = schema.unwrap(s)
    if "enum" in s:
        return "|".join(map(str, s["enum"]))
    if s.get("type") == "array":
        return "list of files" if schema.is_file(s.get("items", {})) else "list"
    return {"integer": "number", "string": "text", "boolean": "true|false"}.get(s.get("type"), s.get("type") or "any")


def describe_actions(acts):
    lines = []
    for aid, a in acts.items():
        ins = a["input_schema"]
        req = ins.get("required", [])
        ps = [f"{k}{'' if k in req else '?'}: {_kind(s)}" for k, s in ins.get("properties", {}).items()
              if k in req or k not in HIDDEN]
        outs = [f"{k} ({_kind(s)})" for k, s in a["output_schema"].get("properties", {}).items()
                if k not in ("truncated", "approved", "results", "sources", "summary", "seed")
                and not (k == "files" and "file" in a["output_schema"]["properties"])
                and not (aid == "review" and k != "text")]
        lines.append(f"- {aid}: {a['description']} Params {{{', '.join(ps)}}}. Outputs: {', '.join(outs)}")
    return "\n".join(lines)


def system_prompt(acts, ctx):
    text = f"""You design workflows for MarvinOS Projects. Reply with one JSON object and nothing else.

Format: {{"name": "...", "description": "...", "inputs": {{"key": {{"type": "string|text|integer|boolean|file|list", "title": "..."}}}}, "steps": [{{"id": "key", "title": "...", "action": "...", "params": {{...}}}}]}}

Rules:
- Steps run in order. Use 2 to {MAX_STEPS} steps. ids and input keys are short lowercase words.
- Pass values with references: "${{inputs.key}}" and "${{steps.id.output}}". A reference may sit inside text.
- Things that change each run, such as a topic or a file, are inputs. Never invent file paths.
- A file param takes exactly one reference to a file input or a file output.
- Text from earlier steps goes in "context" of llm.generate. llm.generate with "output": "list" fills "items".
- Text is filtered automatically. Do not add filtering steps.
- Results are saved automatically by actions that output a file. Use "note" to save plain text.
- Add a "review" step only when the user asks to check or approve something.
- "for_each" repeats its own "steps" list for each item; inside it use "${{item}}". Avoid it unless needed.
- Optional "if" on a step: {{"left": "${{steps.id.count}}", "op": "gt", "right": 0}}.

Actions (params marked ? are optional):
{describe_actions(acts)}

Example for "summarize a file, let me check it, then save it":
{json.dumps(EXAMPLE)}"""
    if ctx.get("brief"):
        text += "\n\nBackground on the user's project:\n" + ctx["brief"][:1500]
    return text


def extract(text):
    """The first JSON object in a model reply."""
    text = strip_thinking(text or "")[:100000]
    dec = json.JSONDecoder()
    for m in list(re.finditer(r"\{", text))[:20]:
        try:
            obj, end = dec.raw_decode(text, m.start())
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict):
            if isinstance(obj.get("workflow"), dict):
                return loads_strict(json.dumps(obj["workflow"]))
            if "steps" in obj:
                return loads_strict(text[m.start():end])
    raise ValueError("The reply contained no workflow JSON")


def key(s, fallback="step"):
    k = re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")[:28]
    if not k:
        return fallback
    return k if k[0].isalpha() else "s_" + k


def _s(v, n):
    return " ".join(str(v).split())[:n] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def normalize(raw, acts, fallback_name="Draft workflow"):
    """Fix the mechanical slips small models make. Meaning is left alone."""
    name = _s(raw.get("name"), 120) or fallback_name
    wf = {"version": 1, "id": W.make_id(name), "name": name}
    if _s(raw.get("description"), 1000):
        wf["description"] = _s(raw.get("description"), 1000)

    ins = raw.get("inputs") or {}
    if isinstance(ins, list):
        ins = {(d.get("id") or d.get("name") or d.get("key") or f"input{i}"): d
               for i, d in enumerate(ins) if isinstance(d, dict)}
    inputs, in_map = {}, {}
    for k, d in list(ins.items())[:10] if isinstance(ins, dict) else []:
        d = {"type": d} if isinstance(d, str) else d if isinstance(d, dict) else {}
        nk = key(k, "input")
        in_map[str(k)] = nk
        e = {"type": TYPES.get(str(d.get("type", "string")).lower(), "string"),
             "title": _s(d.get("title") or d.get("label"), 120) or nk.replace("_", " ").capitalize()}
        if _s(d.get("description"), 500):
            e["description"] = _s(d["description"], 500)
        if d.get("required") is False:
            e["required"] = False
        dv = d.get("default")
        if dv not in (None, "") and e["type"] != "file" and not schema.validate(dv, W.input_schema(e)):
            e["default"] = dv
        inputs[nk] = e
    wf["inputs"] = inputs

    steps = [s for s in (raw.get("steps") if isinstance(raw.get("steps"), list) else []) if isinstance(s, dict)]
    steps = steps[:MAX_STEPS + 1]
    id_map, taken = {}, set()

    def assign(lst):
        for s in lst:
            base = key(s.get("id") or str(s.get("action", "")).split(".")[-1])
            nk, n = base, 2
            while nk in taken:
                nk, n = f"{base}_{n}", n + 1
            taken.add(nk)
            if isinstance(s.get("id"), (str, int)):
                id_map.setdefault(str(s["id"]), nk)
            s["_id"] = nk
            if isinstance(s.get("steps"), list):
                s["steps"] = [x for x in s["steps"] if isinstance(x, dict)][:10]
                assign(s["steps"])
    assign(steps)

    def fix_ref(body):
        body = body.strip()
        m = re.fullmatch(r"(steps?|inputs?|input)\.([^.\s|]+)((?:\.[^|\s]+)?)(\s*\|.*)?", body)
        if not m:
            return "${" + body + "}"
        head = "steps" if m.group(1).startswith("step") else "inputs"
        k = (id_map if head == "steps" else in_map).get(m.group(2), m.group(2))
        tail = re.sub(r"^\.(outputs?|result|results)(?=\.)", "", m.group(3)) if head == "steps" else m.group(3)
        return "${" + f"{head}.{k}{tail}{m.group(4) or ''}" + "}"

    def fix(v, depth=0):
        if depth > 10:
            return None
        if isinstance(v, str):
            v = re.sub(r"\{\{\s*([^{}]{1,150}?)\s*\}\}", r"${\1}", v)
            return re.sub(r"(?<!\$)\$\{([^{}]{1,200})\}", lambda m: fix_ref(m.group(1)), v)
        if isinstance(v, list):
            return [fix(x, depth + 1) for x in v[:50]]
        if isinstance(v, dict):
            return {k: fix(x, depth + 1) for k, x in list(v.items())[:40]}
        return v

    def step(s, inner=False):
        aid = _s(s.get("action") or s.get("type"), 64)
        out = {"id": s["_id"], "action": aid}
        if _s(s.get("title") or s.get("name"), 120):
            out["title"] = _s(s.get("title") or s.get("name"), 120)
        params = s.get("params") if isinstance(s.get("params"), dict) else \
            s.get("parameters") if isinstance(s.get("parameters"), dict) else {}
        params = {k: v for k, v in fix(params).items() if v not in (None, "")}
        spec = acts.get(aid)
        if spec:
            props = spec["input_schema"].get("properties", {})
            for k in props:
                if k not in params:
                    alt = next((a for a in ALIASES.get(k, ()) if a in params and a not in props), None)
                    if alt:
                        params[k] = params.pop(alt)
            for k, v in list(params.items()):
                if k in props and not W.has_ref(v):
                    params[k] = _coerce(v, schema.unwrap(props[k]))
        out["params"] = params
        c = s.get("if")
        if isinstance(c, dict) and c.get("op") in OPS and "left" in c:
            out["if"] = {k: fix(c[k]) for k in ("left", "op", "right") if k in c}
        if s.get("on_failure") == "continue":
            out["on_failure"] = "continue"
        if aid == "for_each" and not inner:
            kids = s.get("steps") or params.pop("steps", None) or []
            if isinstance(kids, list) and kids:
                kids = [x for x in kids if isinstance(x, dict)][:10]
                if any("_id" not in x for x in kids):
                    assign(kids)
                out["steps"] = [step(x, True) for x in kids]
        return out

    wf["steps"] = [step(s) for s in steps]
    return wf


def _coerce(v, s):
    t = s.get("type")
    if t in ("integer", "number") and isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
        v = float(v)
    if t in ("integer", "number") and isinstance(v, (int, float)) and not isinstance(v, bool):
        v = int(v) if t == "integer" else v
        return min(max(v, s.get("minimum", v)), s.get("maximum", v))
    if t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if t == "array" and isinstance(v, str):
        return [v]
    return v


def editable(wf, acts):
    """Make sure the editor can open a draft that still has problems."""
    def one(s):
        aid = s["action"] if re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", s["action"]) else "unknown"
        out = {k: v for k, v in s.items() if k in STEP_KEYS}
        out["action"] = aid
        if "if" in out and schema.validate(out["if"], W.SCHEMA["properties"]["steps"]["items"]["properties"]["if"]):
            del out["if"]
        if "steps" in s:
            out["steps"] = [one(x) for x in s["steps"]]
        return out
    return {**wf, "steps": [one(s) for s in wf["steps"]]}


class Drafts:
    def __init__(self, store, executor, workflows, runner):
        self.store, self.ex, self.wfs, self.runner = store, executor, workflows, runner
        self.db, self.lim = store.db, store.cfg.limits
        self.lock = threading.Lock()
        self.live = {}
        self.on_change = []
        for row in self.db.q("SELECT data FROM drafts"):
            d = json.loads(row[0])
            if d["state"] == "drafting":
                d.update(state="failed", error="Drafting was interrupted. Try again")
                self._save(d)

    def busy(self):
        return bool(self.live)

    def _save(self, d):
        self.db.x("INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)", d["id"], d["project_id"], d["created"], dumps(d))
        self.db.emit("draft.changed", draft_id=d["id"], project_id=d["project_id"], state=d["state"])

    def _load(self, did):
        row = self.db.one("SELECT data FROM drafts WHERE id=?", did)
        if not row:
            raise not_found("That draft was not found")
        return json.loads(row[0])

    @staticmethod
    def _view(d):
        return {k: v for k, v in d.items() if k != "created"}

    def get(self, did):
        return self._view(self._load(did))

    def list(self, pid=None):
        rows = self.db.q("SELECT data FROM drafts WHERE (? IS NULL OR project_id=?) ORDER BY created DESC LIMIT 20",
                         pid, pid)
        return {"drafts": [self._view(json.loads(r[0])) for r in rows]}

    def options(self):
        ad = self.ex.adapter
        ok, why = ad.deep_available() if ad.name != "none" else (False, getattr(ad, "reason", ""))
        return {"available": ad.name != "none", "reason": getattr(ad, "reason", ""),
                "deep_thinking": {"available": ok, "reason": why}}

    def start(self, pid, description, deep=False):
        self.store.get(pid, writable=True)
        ad = self.ex.adapter
        if ad.name == "none":
            raise ProjectsError(503, f"Drafting needs the language model. {getattr(ad, 'reason', '')}".strip())
        if deep:
            ok, why = ad.deep_available()
            if not ok:
                raise ProjectsError(503, f"Deep thinking is not available. {why}".strip())
        with self.lock:
            if self.live:
                raise ProjectsError(429, "Another draft is being written. Wait for it to finish")
            self.db.x("DELETE FROM drafts WHERE created<?", time.time() - KEEP)
            self.db.x("DELETE FROM drafts WHERE id IN (SELECT id FROM drafts ORDER BY created DESC LIMIT -1 OFFSET 19)")
            t = time.time()
            d = {"id": new_id("d", 6), "project_id": pid, "state": "drafting", "description": description,
                 "deep_thinking": deep, "workflow": None, "errors": [], "warnings": [], "attempts": 0,
                 "error": "", "created": t, "created_at": iso(t)}
            self._save(d)
            stop = self.live[d["id"]] = threading.Event()
        threading.Thread(target=self._work, args=(dict(d), stop), daemon=True).start()
        self._changed()
        return self._view(d)

    def _changed(self):
        for fn in self.on_change:
            fn()

    def _call(self, fn, stop):
        delay = self.lim.gpu_backoff
        for i in range(5):
            while not self.runner.gpu.acquire(timeout=0.5):
                if stop.is_set():
                    raise Cancelled()
            try:
                if stop.is_set():
                    raise Cancelled()
                return fn()
            except BackendError as exc:
                if exc.status != 429 or i == 4:
                    raise
            finally:
                self.runner.gpu.release()
            if stop.wait(delay):
                raise Cancelled()
            delay = min(delay * 2, self.lim.gpu_backoff_max)

    def _check(self, pid, wf, reg, acts):
        res = self.wfs.check(pid, wf, reg=reg)
        errs = list(res["errors"])
        flat = [(f"steps[{i}]", s) for i, s in enumerate(wf["steps"])]
        flat += [(f"{at}.steps[{j}]", c) for at, s in list(flat) for j, c in enumerate(s.get("steps") or [])]
        if len(flat) > MAX_STEPS:
            errs.append(schema.err("steps", f"use at most {MAX_STEPS} steps"))
        for at, s in flat:
            if s["action"] in reg and s["action"] not in acts and not any(e["path"] == at + ".action" for e in errs):
                errs.append(schema.err(at + ".action", f"'{s['action']}' cannot be used in a draft"))
        return errs, res["warnings"]

    def _work(self, d, stop):
        try:
            ad = self.ex.adapter
            ctx = self.store.context(d["project_id"])
            reg = self.ex.registry()
            acts = offered(reg, ctx["settings"]["web_policy"])
            system = system_prompt(acts, ctx)
            ask = f"Design a workflow for this request:\n{d['description']}"
            model = ctx["settings"]["chat_model"]
            best, feedback = None, ""
            for attempt in range(REPAIRS + 1):
                user = ask + feedback
                if d["deep_thinking"] and attempt == 0:
                    reply = self._call(lambda: ad.deep_think(f"{system}\n\n{user}", ctx), stop)
                else:
                    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
                    reply = self._call(lambda: ad.chat(msgs, model=model, max_tokens=2500, temperature=0.2), stop)
                if stop.is_set():
                    raise Cancelled()
                d["attempts"] = attempt + 1
                try:
                    wf = normalize(extract(reply), acts)
                    errs, warns = self._check(d["project_id"], wf, reg, acts)
                except (ValueError, TypeError, RecursionError, OverflowError, AttributeError):
                    feedback = "\n\nYour last reply was not valid JSON. Reply with one JSON object only."
                    self._keep(d, stop)
                    continue
                if wf["steps"] and (best is None or len(errs) <= len(best[1])):
                    best = (wf, errs, warns)
                if not errs:
                    break
                feedback = (f"\n\nYour previous answer was:\n{json.dumps(wf)[:6000]}\n\nIt has these problems:\n"
                            + "\n".join(f"- {e['path']}: {e['message']}" for e in errs[:10])
                            + "\n\nReply with the corrected JSON object.")
                self._keep(d, stop)
            if best is None:
                d.update(state="failed", error="The model did not produce a usable workflow. "
                                               "Try describing the steps more simply")
            else:
                d.update(state="ready", workflow=editable(best[0], acts), errors=best[1][:20], warnings=best[2])
        except Cancelled:
            d.update(state="failed", error="Drafting was stopped")
        except ProjectsError as exc:
            d.update(state="failed", error=exc.detail)
        except Exception:
            log.exception("draft failed")
            d.update(state="failed", error="Something went wrong while drafting")
        finally:
            with self.lock:
                self.live.pop(d["id"], None)
                with contextlib.suppress(Exception):
                    if self.db.one("SELECT 1 FROM drafts WHERE id=?", d["id"]):
                        self._save(d)
                    self._changed()

    def _keep(self, d, stop):
        with self.lock:
            if stop.is_set():
                raise Cancelled()
            self._save(d)

    def approve(self, did, wf=None):
        with self.lock:
            d = self._load(did)
            if d["state"] != "ready":
                raise conflict("This draft is not ready")
            e = self.wfs.create(d["project_id"], W.strip_triggers(wf or d["workflow"]))
            self.db.x("DELETE FROM drafts WHERE id=?", did)
        self.db.emit("draft.changed", draft_id=did, project_id=d["project_id"], state="approved")
        return e

    def discard(self, did):
        with self.lock:
            d = self._load(did)
            if did in self.live:
                self.live[did].set()
            self.db.x("DELETE FROM drafts WHERE id=?", did)
        self.db.emit("draft.changed", draft_id=did, project_id=d["project_id"], state="discarded")
        return {"discarded": did}

    def shutdown(self):
        with self.lock:
            for ev in self.live.values():
                ev.set()
