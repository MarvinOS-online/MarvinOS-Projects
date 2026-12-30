"""Workflow definitions: schema, references, validation, storage, and library."""

from __future__ import annotations

import copy
import json
import os
import re
import time

from . import catalog, fs, manifest as mf, schema
from .actions import check_subfolder
from .catalog import A, E, FILES, I, O, OUT_F, OUT_FS, OUT_I, OUT_L, OUT_S, S, T
from .errors import ProjectsError, conflict, invalid, not_found
from .store import DATA
from .util import digest, dumps, loads_strict, slug

VERSION = 1
MAX_FILE = 512 * 1024
WID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
RESERVED = {"validate", "import", "new"}

with open(os.path.join(DATA, "workflow.schema.json"), encoding="utf-8") as _fh:
    SCHEMA = json.load(_fh)

BUILTINS = {a["id"]: dict(a, builtin=True) for a in [
    A("review", "Ask me to review", "Pause until you approve, reject, or pick one result.",
      {"message": T("Question", 1000, 1), "show": {"title": "Show this"},
       "choices": {"type": "array", "title": "Choices to pick from", "maxItems": 50}}, ["message"],
      {"approved": {"type": "boolean"}, "value": {}, "text": OUT_S, "file": OUT_F}, timeout=0),
    A("note", "Save a note", "Save text as a new note in the project.",
      {"title": S("Title", 200), "text": T("Text", 100000, 1),
       "folder": E("Folder", ["notes", "research"], "notes")}, ["title", "text"], dict(FILES), cat="notes", timeout=60),
    A("for_each", "Repeat for each item", "Run the steps inside once for every item in a list.",
      {"items": {"type": "array", "title": "List"}, "max_items": I("Most items", 1, 20, default=5)}, ["items"],
      {"results": OUT_L, "files": OUT_FS, "texts": {"type": "array", "items": OUT_S}, "count": OUT_I}, timeout=0),
]}

# ---------- references ----------
REF = re.compile(r"\$\$\{|\$\{([^{}]{0,200})\}")
BODY = re.compile(r"\s*((?:inputs|steps|item|index|project)(?:\.[A-Za-z0-9_-]{1,64}){0,6})\s*(?:\|\s*([a-z]+)\s*)?")
FILTERS = {"first", "last", "count", "join", "lines"}
PROJECT_FIELDS = {"name", "date"}


class RefError(Exception):
    pass


class Missing(RefError):
    def __init__(self, msg, step=None, empty=False):
        super().__init__(msg)
        self.step, self.empty = step, empty


def parse_ref(body):
    m = BODY.fullmatch(body)
    if not m or (m.group(2) and m.group(2) not in FILTERS):
        raise RefError(f"'${{{body}}}' is not a valid reference")
    return m.group(1).split("."), m.group(2)


def refs_in(v, depth=0):
    """All references in a value."""
    if depth > 30:
        raise RefError("Parameters are nested too deeply")
    if isinstance(v, str):
        return [parse_ref(m.group(1)) for m in REF.finditer(v) if m.group(1) is not None]
    if isinstance(v, list):
        return [r for x in v for r in refs_in(x, depth + 1)]
    if isinstance(v, dict):
        return [r for x in v.values() for r in refs_in(x, depth + 1)]
    return []


def whole_ref(v):
    if isinstance(v, str):
        m = REF.fullmatch(v)
        if m and m.group(1) is not None:
            return parse_ref(m.group(1))
    return None


def has_ref(v):
    return isinstance(v, str) and any(m.group(1) is not None for m in REF.finditer(v))


def as_text(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "\n".join(f"- {as_text(x)}" for x in v)
    if isinstance(v, dict):
        return "\n".join(f"{k}: {as_text(x)}" for k, x in v.items() if x not in (None, "", []))
    return str(v)


def apply_filter(v, f):
    if f is None:
        return v
    if f in ("first", "last"):
        if not isinstance(v, list):
            raise RefError(f"'{f}' needs a list")
        if not v:
            raise Missing("The list is empty", empty=True)
        return v[0] if f == "first" else v[-1]
    if f == "count":
        return len(v) if isinstance(v, (list, dict, str)) else 0
    if f == "join":
        return ", ".join(as_text(x) for x in v) if isinstance(v, list) else as_text(v)
    if f == "lines":
        return [ln.strip().lstrip("-*• ").strip() for ln in as_text(v).splitlines() if ln.strip()][:50]
    return v


MAX_EXPANDED = 4_000_000


def evaluate(v, lookup, budget=None):
    """Replace references. lookup(path) -> value."""
    budget = [MAX_EXPANDED] if budget is None else budget

    def spend(x):
        budget[0] -= len(x) if isinstance(x, str) else len(json.dumps(x, default=str))
        if budget[0] < 0:
            raise RefError("The filled-in values are too large")
        return x
    if isinstance(v, list):
        return [evaluate(x, lookup, budget) for x in v]
    if isinstance(v, dict):
        return {k: evaluate(x, lookup, budget) for k, x in v.items()}
    if not isinstance(v, str):
        return v
    w = whole_ref(v)
    if w:
        return copy.deepcopy(spend(apply_filter(lookup(w[0]), w[1])))

    def sub(m):
        if m.group(1) is None:
            return "${"
        path, f = parse_ref(m.group(1))
        return spend(as_text(apply_filter(lookup(path), f)))
    return REF.sub(sub, v)


def walk_path(v, parts, what, step=None):
    for k in parts:
        if isinstance(v, dict) and k in v:
            v = v[k]
        elif isinstance(v, list) and k.isdigit() and int(k) < len(v):
            v = v[int(k)]
        else:
            raise Missing(f"{what} has no '{k}'", step, empty=isinstance(v, list))
    return v


def truthy_empty(v):
    return v is None or v == "" or v == [] or v == {} or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0) or v is False


def condition(op, a, b=None):
    def num(x):
        if isinstance(x, bool):
            return None
        try:
            return float(x)
        except (TypeError, ValueError, OverflowError):
            return None
    if op == "empty":
        return truthy_empty(a)
    if op == "not_empty":
        return not truthy_empty(a)
    if op in ("contains", "not_contains"):
        hit = (b in a) if isinstance(a, list) else as_text(b).lower() in as_text(a).lower()
        return hit if op == "contains" else not hit
    x, y = num(a), num(b)
    if op in ("eq", "ne"):
        eq = x == y if x is not None and y is not None else as_text(a).strip().lower() == as_text(b).strip().lower()
        return eq if op == "eq" else not eq
    if x is None or y is None:
        return False
    return {"gt": x > y, "gte": x >= y, "lt": x < y, "lte": x <= y}[op]


# ---------- inputs ----------
def input_schema(d):
    t = d["type"]
    s = {"string": {"type": "string", "maxLength": 2000}, "text": {"type": "string", "maxLength": 24000, "x-multiline": True},
         "number": {"type": "number"}, "integer": {"type": "integer"}, "boolean": {"type": "boolean"},
         "file": dict(OUT_F), "list": {"type": "array", "items": {"type": "string", "maxLength": 2000}, "maxItems": 50}}[t]
    s = dict(s)
    if d.get("choices") and t not in ("list", "file", "boolean"):
        s["enum"] = d["choices"]
    for k in ("title", "description", "default"):
        if k in d:
            s[k] = d[k]
    return s


def inputs_schema(wf):
    ins = wf.get("inputs") or {}
    return O({k: input_schema(d) for k, d in ins.items()},
             [k for k, d in ins.items() if d.get("required", True) and "default" not in d])


EMPTY = {"string": "", "text": "", "number": 0, "integer": 0, "boolean": False, "list": []}


def bind_inputs(wf, given, store=None, p=None):
    ins = wf.get("inputs") or {}
    out, errs = {}, []
    for k in given:
        if k not in ins:
            errs.append(schema.err(f"inputs.{k}", "is not an input of this workflow"))
    for k, d in ins.items():
        v = given.get(k, d.get("default"))
        if v is None or v == "":
            if d.get("required", True):
                errs.append(schema.err(f"inputs.{k}", "is required"))
            elif d["type"] in EMPTY:
                out[k] = copy.deepcopy(EMPTY[d["type"]])
            continue
        e = schema.validate(v, input_schema(d), f"inputs.{k}")
        if not e and d["type"] == "file" and p is not None:
            try:
                if not os.path.isfile(store.abspath(p, v)):
                    e = [schema.err(f"inputs.{k}", "is not a file")]
            except ProjectsError as exc:
                e = [schema.err(f"inputs.{k}", exc.detail)]
        errs += e
        out[k] = v
    return out, errs


# ---------- structure ----------
# MIGRATIONS[n] upgrades a version n definition to n + 1.
MIGRATIONS = {0: lambda wf: {"version": 1, **{k: v for k, v in wf.items() if k != "version"}}}


def migrate(wf):
    """Upgrade older definitions. Version 0 drafts had no version field."""
    if not isinstance(wf, dict) or "steps" not in wf:
        return wf
    v = wf.get("version", 0)
    while isinstance(v, int) and not isinstance(v, bool) and v < VERSION and v in MIGRATIONS:
        wf = MIGRATIONS[v](wf)
        v = wf["version"]
    return wf


def check_shape(wf):
    if not isinstance(wf, dict):
        return [schema.err("", "A workflow must be a JSON object")]
    v = wf.get("version")
    if isinstance(v, int) and v > VERSION:
        return [schema.err("version", "This workflow was made by a newer version of MarvinOS Projects")]
    errs = schema.validate(wf, SCHEMA)
    if errs:
        return errs[:50]
    if wf["id"] in RESERVED:
        errs.append(schema.err("id", f"'{wf['id']}' is reserved"))
    for k, d in (wf.get("inputs") or {}).items():
        if "default" in d:
            errs += schema.validate(d["default"], input_schema(d), f"inputs.{k}.default")
    try:
        dumps(wf).encode("utf-8")
    except UnicodeEncodeError:
        errs.append(schema.err("", "contains invalid text"))
    return errs


def step_refs(st, nested=True):
    out = refs_in(st.get("params") or {}) + refs_in(st.get("if") or {})
    if nested:
        for s in st.get("steps") or []:
            out += step_refs(s)
    return out


def graph(steps):
    """Return ({id: [deps]}, errors)."""
    ids = [s["id"] for s in steps]
    deps, errs = {}, []
    for i, st in enumerate(steps):
        sid = st["id"]
        if sid in deps:
            errs.append(schema.err(f"steps[{i}].id", f"'{sid}' is used twice"))
        d = list(st["depends_on"]) if "depends_on" in st else ([ids[i - 1]] if i else [])
        for x in d:
            if x not in ids:
                errs.append(schema.err(f"steps[{i}].depends_on", f"there is no step '{x}' here"))
        try:
            for path, _ in step_refs(st):
                if path[0] == "steps" and len(path) > 1 and path[1] in ids and path[1] not in d:
                    d.append(path[1])
        except RefError:
            pass
        deps[sid] = [x for x in dict.fromkeys(d) if x in ids]
    if not errs and len(topo(steps, deps)) < len(steps):
        errs.append(schema.err("steps", "steps depend on each other in a circle"))
    return deps, errs


def topo(steps, deps):
    done, order = set(), []
    left = list(steps)
    while left:
        nxt = next((s for s in left if all(d in done for d in deps[s["id"]])), None)
        if nxt is None:
            break
        left.remove(nxt)
        done.add(nxt["id"])
        order.append(nxt)
    return order


def ancestors(sid, deps):
    seen, stack = set(), list(deps.get(sid, []))
    while stack:
        x = stack.pop()
        if x not in seen:
            seen.add(x)
            stack += deps.get(x, [])
    return seen


def _sub(s, parts):
    for k in parts:
        s = schema.unwrap(s)
        if s.get("type") == "array":
            s = s.get("items", {}) if k.isdigit() else {"type": "invalid"}
        elif s.get("type") == "object" and "properties" in s:
            s = s["properties"].get(k, {"type": "invalid"})
        else:
            return {}
    return schema.unwrap(s)


def _filtered(s, f):
    if f in ("first", "last"):
        return schema.unwrap(s.get("items", {})) if s.get("type") == "array" else {}
    if f == "count":
        return OUT_I
    if f == "join":
        return OUT_S
    if f == "lines":
        return {"type": "array", "items": OUT_S}
    return s


def _is_filelist(s):
    s = schema.unwrap(s)
    return s.get("type") == "array" and schema.is_file(s.get("items", {}))


def output_of(st, spec, typer):
    """Output schema, narrowed for review steps."""
    out = spec["output_schema"]
    if st["action"] != "review":
        return out
    a = st.get("params") or {}
    props = {"approved": {"type": "boolean"}, "value": {}, "text": OUT_S}
    src = a.get("choices") if "choices" in a else a.get("show")
    if "choices" in a:
        if isinstance(src, list):
            isf = False
        else:
            isf = _is_filelist(typer(src))
    else:
        isf = schema.is_file(typer(src))
    if isf:
        props["file"] = OUT_F
        props["value"] = OUT_F
    return {"type": "object", "properties": props}


def review_is_file(st, typer):
    return "file" in output_of(st, BUILTINS["review"], typer)["properties"]


FIXED_PARAMS = {"filename", "voice", "formula"}


def _structured(s, depth=0):
    """True when a composite value holds files or fixed choices that must be spelled out."""
    if not isinstance(s, dict) or depth > 20:
        return False
    for b in schema.branches(s):
        if depth and (b.get("format") == "project-file" or "enum" in b or "const" in b):
            return True
        props = b.get("properties") or {}
        if any(k in FIXED_PARAMS or _structured(x, depth + 1) for k, x in props.items()):
            return True
        if _structured(b.get("items"), depth + 1):
            return True
    return False


def all_actions(reg):
    return {**BUILTINS, **reg}


def spec_for(aid, reg):
    if aid in BUILTINS:
        return BUILTINS[aid]
    if aid in reg:
        return reg[aid]
    if aid in catalog.ACTIONS:
        return catalog.unavailable(aid, "Not available")
    return None


def validate(wf, reg, *, store=None, p=None, inputs=None, strict=True, limits=None):
    """Validate a whole workflow. strict=False turns availability and policy problems into warnings."""
    errors, warnings, plan, files_out = [], [], [], {}
    res = {"valid": False, "errors": errors, "warnings": warnings, "plan": plan, "file_reviews": files_out}
    errors += check_shape(wf)
    if errors:
        return res
    soft = errors if strict else warnings
    ins = wf.get("inputs") or {}
    policy = store.settings(p)["web_policy"] if p is not None else "ask"
    total = len(wf["steps"]) + sum(len(s.get("steps") or []) for s in wf["steps"])
    if limits and total > limits.max_steps:
        errors.append(schema.err("steps", f"a workflow can have at most {limits.max_steps} steps"))
    if inputs is not None:
        errors += bind_inputs(wf, inputs, store, p)[1]
    budget = [0]

    def block(steps, prefix, outer, item, mult):
        deps, errs = graph(steps)
        errs += [schema.err(f"steps[{i}].id", f"'{s['id']}' is already used outside this repeat step")
                 for i, s in enumerate(steps) if s["id"] in outer]
        for e in errs:
            errors.append(schema.err(prefix + e["path"], e["message"]))
        if errs:
            return
        known = dict(outer)
        for st in topo(steps, deps):
            i = steps.index(st)
            at = f"{prefix}steps[{i}]"
            aid = st["action"]

            def bad(where, msg, soft_=False):
                (soft if soft_ else errors).append(schema.err(f"{at}.{where}" if where else at, msg))

            def rtype(ref, where="params", report=True):
                path, f = ref

                def no(msg):
                    if report:
                        bad(where, msg)
                    return {}
                head = path[0]
                if head == "inputs":
                    if len(path) < 2 or path[1] not in ins:
                        return no(f"there is no input '{'.'.join(path[1:])}'")
                    s = _sub(input_schema(ins[path[1]]), path[2:])
                elif head == "steps":
                    if len(path) < 3:
                        return no("use ${steps.<step>.<output>}")
                    if path[1] not in known:
                        return no(f"there is no earlier step '{path[1]}'")
                    s = _sub(known[path[1]], path[2:])
                elif head == "item":
                    if item is None:
                        return no("${item} only works inside a repeat step")
                    s = _sub(item, path[1:])
                elif head == "index":
                    if item is None or len(path) > 1:
                        return no("${index} only works inside a repeat step")
                    s = OUT_I
                else:
                    if len(path) != 2 or path[1] not in PROJECT_FIELDS:
                        return no("use ${project.name} or ${project.date}")
                    s = OUT_S
                if s.get("type") == "invalid":
                    return no(f"'{'.'.join(path)}' does not exist")
                return _filtered(s, f)

            def typer(v):
                w = whole_ref(v)
                return rtype(w, report=False) if w else {}

            spec = spec_for(aid, reg)
            if spec is None:
                if aid in catalog.ALLOWED:
                    bad("action", "MarvinOS Office is not available", True)
                    known[st["id"]] = {}
                else:
                    bad("action", f"'{aid}' is not an allowed action")
                    known[st["id"]] = {}
                continue
            if not spec["available"]:
                bad("action", f"{spec['title']} is not available: {spec['reason']}", True)
            if aid == "for_each" and not st.get("steps"):
                bad("steps", "a repeat step needs steps inside it")
            if aid != "for_each" and "steps" in st:
                bad("steps", "only a repeat step can contain steps")
            if item is not None and aid == "review":
                bad("action", "review steps cannot go inside a repeat step. Review the results after it")
            try:
                check_subfolder(st.get("output_subfolder", ""))
                if "${" in st.get("output_subfolder", "") or "${" in st.get("output_name", ""):
                    bad("output_name", "output folders and names must be fixed text")
            except ProjectsError as exc:
                bad("output_subfolder", exc.detail)

            params = st.get("params") or {}
            try:
                for k, v in params.items():
                    for r in refs_in(v):
                        rtype(r, f"params.{k}")
                for r in refs_in(st.get("if") or {}):
                    rtype(r, "if")
            except RefError as exc:
                bad("params", str(exc))
                known[st["id"]] = spec["output_schema"]
                continue

            insch = spec["input_schema"]
            if not spec["available"] and aid in catalog.ACTIONS:
                insch = catalog.ACTIONS[aid]["input_schema"]
            elif aid in catalog.ACTIONS:
                # Optional inputs this host lacks are dropped at run time with a warning.
                extra = {k: v for k, v in catalog.ACTIONS[aid]["input_schema"]["properties"].items()
                         if k not in insch["properties"] and k in params}
                if extra:
                    for k in extra:
                        warnings.append(schema.err(f"{at}.params.{k}", "is not supported on this computer and will be ignored"))
                    insch = dict(insch, properties={**insch["properties"], **extra})
            errors.extend(schema.validate(params, insch, f"{at}.params", partial=has_ref))

            def check_value(v, s, where, key=""):
                s1 = schema.unwrap(s)
                if isinstance(v, str) and has_ref(v):
                    w = whole_ref(v)
                    src = typer(v) if w else OUT_S
                    if schema.is_file(s):
                        if not w:
                            errors.append(schema.err(where, "a file must be one reference on its own"))
                        elif not schema.is_file(src):
                            errors.append(schema.err(where, "must refer to a file, such as a file input or a step's file"))
                    elif _is_filelist(s):
                        if not (w and _is_filelist(src)):
                            errors.append(schema.err(where, "must refer to a list of files"))
                    elif _structured(s):
                        errors.append(schema.err(where, "write this out and use references for the fields inside it"))
                    elif s1.get("type") == "array" and not (w and src.get("type") in ("array", None)):
                        errors.append(schema.err(where, "must refer to a list"))
                    elif s1.get("type") in ("integer", "number", "boolean", "object") and not w:
                        errors.append(schema.err(where, "must be one reference on its own"))
                    elif ("enum" in s1 or key in FIXED_PARAMS) and any(r[0][0] != "inputs" for r in refs_in(v)):
                        errors.append(schema.err(where, "can only be fixed text or a workflow input"))
                elif isinstance(v, str):
                    if schema.is_file(s):
                        try:
                            if p is not None:
                                store.abspath(p, v, must_exist=strict)
                            elif not v.startswith("@shared/"):
                                fs.split_rel(v)
                        except ProjectsError as exc:
                            errors.append(schema.err(where, exc.detail))
                elif isinstance(v, list):
                    items = [b["items"] for b in schema.branches(s) if isinstance(b.get("items"), dict)]
                    sub = items[0] if len(items) == 1 else {"anyOf": items}
                    for j, x in enumerate(v):
                        check_value(x, sub, f"{where}[{j}]")
                elif isinstance(v, dict):
                    for k, x in v.items():
                        check_value(x, schema.child(s, k), f"{where}.{k}", k)

            for k, v in params.items():
                check_value(v, schema.child(insch, k), f"{at}.params.{k}", k)

            needs = ""
            if spec["uses_network"]:
                if policy == "never":
                    bad("action", "web access is turned off for this project", True)
                elif policy == "ask" or any(r[0][0] in ("steps", "item") for r in refs_in(params)):
                    needs = "web"
            if spec["requires_consent"]:
                needs = "consent"
            if aid == "review":
                needs = "review"
                files_out[st["id"]] = review_is_file(st, typer)
            cat = params.get("folder", "notes") if aid == "note" else spec["category"]
            dest = mf.CATEGORIES.get(cat, "") if isinstance(cat, str) else ""
            if dest and st.get("output_subfolder"):
                dest += "/" + st["output_subfolder"]
            plan.append({"step": st["id"], "action": aid, "title": st.get("title") or spec["title"],
                         "depends_on": deps[st["id"]], "gpu_group": spec["gpu_group"], "needs_approval": needs,
                         "destination": dest, "repeat": mult if item is not None else 1,
                         "conditional": "if" in st})
            known[st["id"]] = output_of(st, spec, typer)
            if aid == "for_each" and st.get("steps"):
                src = typer(params.get("items"))
                it = schema.unwrap(src.get("items", {})) if src.get("type") == "array" else OUT_S
                n = params.get("max_items", 5)
                n = n if isinstance(n, int) and not isinstance(n, bool) else 20
                block(st["steps"], f"{at}.", known, it, n)
            elif aid != "for_each":
                budget[0] += mult

    block(wf["steps"], "", {}, None, 1)
    if limits and budget[0] > limits.max_executed:
        errors.append(schema.err("steps", f"this could run {budget[0]} steps; the limit is {limits.max_executed}"))
    res["valid"] = not errors
    return res


def strip_triggers(wf):
    """Remove anything that looks like automation from an imported definition."""
    if isinstance(wf, dict):
        wf = {k: v for k, v in wf.items() if k not in ("triggers", "trigger", "schedule", "enabled", "approved")}
    return wf


def make_id(name):
    s = re.sub(r"[^a-z0-9_-]+", "-", slug(name, "workflow").lower()).strip("-_")[:60] or "workflow"
    return s + "-1" if s in RESERVED else s


# ---------- storage ----------
class Workflows:
    def __init__(self, store, executor):
        self.store, self.ex, self.db, self.cfg = store, executor, store.db, store.cfg
        self.lib = os.path.join(self.cfg.state_dir, "library")
        self.builtin = {}
        d = os.path.join(DATA, "workflows")
        for n in sorted(os.listdir(d)):
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                wf = json.load(fh)
            self.builtin[wf["id"]] = wf
        store.on_create.append(self._seed)

    def _seed(self, p, tpl):
        for wid in tpl.get("workflows", []):
            if wid in self.builtin:
                self._write(p, copy.deepcopy(self.builtin[wid]), True)

    def check(self, pid, wf, inputs=None, strict=True, reg=None):
        p = self.store.get(pid) if pid else None
        return validate(migrate(wf), reg if reg is not None else self.ex.registry(), store=self.store, p=p,
                        inputs=inputs, strict=strict, limits=self.cfg.limits)

    def _approved(self, scope, wid, h):
        row = self.db.one("SELECT hash FROM approvals WHERE scope=? AND workflow_id=?", scope, wid)
        return bool(row) and row[0] == h

    def _approve(self, scope, wid, h):
        if h:
            self.db.x("INSERT OR REPLACE INTO approvals VALUES(?,?,?)", scope, wid, h)
        else:
            self.db.x("DELETE FROM approvals WHERE scope=? AND workflow_id=?", scope, wid)

    @staticmethod
    def _load(root, parts, wid):
        raw = fs.read_bytes(root, parts, MAX_FILE)
        try:
            wf = migrate(loads_strict(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            raise ProjectsError(422, "This workflow file is not valid JSON") from None
        errs = check_shape(wf)
        if errs:
            raise ProjectsError(422, f"This workflow file is invalid: {schema.describe(errs)}", errors=errs)
        if wf["id"] != wid:
            raise ProjectsError(422, "The workflow id does not match its file name")
        return wf, digest(raw)

    def _entry(self, owner, wid, viewer):
        wf, h = self._load(owner.root, [mf.WORKFLOWS, wid + ".json"], wid)
        return {"id": wid, "workflow": wf, "hash": h, "approved": self._approved(owner.id, wid, h),
                "source": owner.id, "source_name": owner.name, "inherited": owner.id != viewer.id}

    @staticmethod
    def _names(root, parts):
        try:
            return [n[:-5] for n, _ in fs.listdir(root, parts) if n.endswith(".json") and WID.fullmatch(n[:-5])]
        except ProjectsError:
            return []

    @staticmethod
    def summary(e):
        wf = e["workflow"]
        return {**{k: v for k, v in e.items() if k != "workflow"}, "name": wf["name"],
                "description": wf.get("description", ""), "steps": len(wf["steps"]), "inputs": wf.get("inputs") or {},
                "input_schema": inputs_schema(wf)}

    def list(self, pid):
        p = self.store.get(pid)
        seen, out = set(), []
        for node in reversed(p.chain()):
            for wid in self._names(node.root, [mf.WORKFLOWS])[:500]:
                if wid in seen:
                    continue
                seen.add(wid)
                try:
                    out.append(self.summary(self._entry(node, wid, p)))
                except ProjectsError as exc:
                    out.append({"id": wid, "name": wid, "description": "", "steps": 0, "inputs": {},
                                "approved": False, "source": node.id, "source_name": node.name,
                                "inherited": node.id != p.id, "error": exc.detail})
        out.sort(key=lambda e: e["name"].lower())
        return {"workflows": out}

    def get(self, pid, wid):
        p = self.store.get(pid)
        if not isinstance(wid, str) or not WID.fullmatch(wid):
            raise not_found("That workflow was not found")
        for node in reversed(p.chain()):
            try:
                e = self._entry(node, wid, p)
            except ProjectsError as exc:
                if exc.status == 404:
                    continue
                raise
            e["input_schema"] = inputs_schema(e["workflow"])
            return e
        raise not_found("That workflow was not found")

    def _prepare(self, wf, pid, wid=None):
        wf = migrate(copy.deepcopy(wf))
        if isinstance(wf, dict):
            if wid:
                wf.setdefault("id", wid)
                if wf["id"] != wid:
                    raise invalid("The workflow id does not match")
            elif "id" not in wf and isinstance(wf.get("name"), str):
                wf["id"] = make_id(wf["name"])
        r = self.check(pid, wf, strict=False)
        if not r["valid"]:
            raise invalid(f"The workflow has problems: {schema.describe(r['errors'], 3)}", errors=r["errors"])
        return wf

    def _write(self, p, wf, approved, exact=False):
        data = dumps(wf, True)
        if len(data.encode()) > MAX_FILE:
            raise ProjectsError(413, "That workflow is too large")
        name = wf["id"] + ".json"
        if exact:
            if len(self._names(p.root, [mf.WORKFLOWS])) >= 500:
                raise conflict("This project has too many workflows")
            fs.publish(p.root, [mf.WORKFLOWS], name, data, exact=True)
        else:
            fs.replace(p.root, [mf.WORKFLOWS, name], data)
        self._approve(p.id, wf["id"], digest(data) if approved else None)
        self.db.emit("workflow.changed", project_id=p.id, workflow_id=wf["id"])

    def save(self, pid, wid, wf, expected=None):
        wf = self._prepare(wf, pid, wid)
        with self.store.lock:
            p = self.store.get(pid, writable=True)
            try:
                cur = digest(fs.read_bytes(p.root, [mf.WORKFLOWS, wid + ".json"], MAX_FILE))
            except ProjectsError as exc:
                if exc.status != 404:
                    raise
                cur = None
            if expected is not None and expected != (cur or ""):
                raise conflict("This workflow was changed elsewhere. Reload and try again")
            if cur is None and len(self._names(p.root, [mf.WORKFLOWS])) >= 500:
                raise conflict("This project has too many workflows")
            self._write(p, wf, True)
            return self.get(pid, wid)

    def _free_id(self, taken, wid):
        base, n = wid[:58], 2
        while wid in taken:
            wid, n = f"{base}-{n}", n + 1
        return wid

    def import_(self, pid, wf):
        wf = self._prepare(strip_triggers(wf), pid)
        with self.store.lock:
            p = self.store.get(pid, writable=True)
            taken = {w for n in p.chain() for w in self._names(n.root, [mf.WORKFLOWS])}
            wf["id"] = self._free_id(taken, wf["id"])
            self._write(p, wf, False, exact=True)
            return self.get(pid, wf["id"])

    def create(self, pid, wf):
        """Save a new approved workflow under a free id."""
        wf = self._prepare(wf, pid)
        with self.store.lock:
            p = self.store.get(pid, writable=True)
            taken = {w for n in p.chain() for w in self._names(n.root, [mf.WORKFLOWS])}
            wf["id"] = self._free_id(taken, wf["id"])
            self._write(p, wf, True, exact=True)
            return self.get(pid, wf["id"])

    def approve(self, pid, wid, h):
        e = self.get(pid, wid)
        if h != e["hash"]:
            raise conflict("This workflow changed since you looked at it. Review it again")
        self._approve(e["source"], wid, h)
        self.db.emit("workflow.changed", project_id=e["source"], workflow_id=wid)
        return self.get(pid, wid)

    def delete(self, pid, wid):
        with self.store.lock:
            p = self.store.get(pid, writable=True)
            e = self.get(pid, wid)
            if e["inherited"]:
                raise conflict(f"This workflow belongs to '{e['source_name']}'. Remove it there")
            parts = [mf.WORKFLOWS, wid + ".json"]
            raw = fs.read_bytes(p.root, parts, MAX_FILE)
            fs.publish(p.root, [fs.META, "removed-workflows"], f"{wid}-{int(time.time())}.json", raw)
            with fs.open_dir(p.root, [mf.WORKFLOWS]) as fd:
                os.unlink(parts[1], dir_fd=fd)
            self._approve(p.id, wid, None)
        self.db.emit("workflow.changed", project_id=pid, workflow_id=wid)
        return {"removed": wid}

    # ---------- library ----------
    def _libroot(self):
        os.makedirs(self.lib, mode=0o700, exist_ok=True)
        return os.path.realpath(self.lib)

    def lib_get(self, wid):
        if wid in self.builtin:
            wf = copy.deepcopy(self.builtin[wid])
            e = {"id": wid, "workflow": wf, "hash": digest(wf), "approved": True, "builtin": True}
        else:
            if not WID.fullmatch(wid or ""):
                raise not_found("That template was not found")
            try:
                wf, h = self._load(self._libroot(), [wid + ".json"], wid)
            except ProjectsError as exc:
                if exc.status == 404:
                    raise not_found("That template was not found") from None
                raise
            e = {"id": wid, "workflow": wf, "hash": h, "approved": self._approved("library", wid, h), "builtin": False}
        e["input_schema"] = inputs_schema(e["workflow"])
        return e

    def lib_list(self):
        out = []
        for wid in [*self.builtin, *self._names(self._libroot(), [])[:500]]:
            try:
                out.append(self.summary(self.lib_get(wid)))
            except ProjectsError:
                continue
        return {"templates": out}

    def lib_save(self, wid, wf, imported=False):
        if wid in self.builtin:
            raise conflict("Built-in templates cannot be changed. Save a copy under another id")
        wf = self._prepare(strip_triggers(wf) if imported else wf, None, wid)
        data = dumps(wf, True)
        if len(data.encode()) > MAX_FILE:
            raise ProjectsError(413, "That workflow is too large")
        with self.store.lock:
            names = self._names(self._libroot(), [])
            if wid not in names and len(names) >= 500:
                raise conflict("The library has too many templates")
            if imported:
                fs.publish(self._libroot(), [], wid + ".json", data, exact=True, mode=0o600)
            else:
                fs.replace(self._libroot(), [wid + ".json"], data, mode=0o600)
            self._approve("library", wid, None if imported else digest(data))
        return self.lib_get(wid)

    def lib_delete(self, wid):
        e = self.lib_get(wid)
        if e["builtin"]:
            raise conflict("Built-in templates cannot be removed")
        os.unlink(os.path.join(self._libroot(), wid + ".json"))
        self._approve("library", wid, None)
        return {"removed": wid}
