"""Validated, project-scoped execution of one action."""

from __future__ import annotations

import copy
import os
import re
import secrets
import threading

from . import catalog, fs, manifest as mf, schema
from .adapters.base import Control, Job
from .errors import BackendError, ProjectsError, forbidden, invalid
from .files import is_generated, kind_of

OOXML = {"office.create_document": "docx", "office.create_spreadsheet": "xlsx",
         "office.create_presentation": "pptx"}


def check_subfolder(sub):
    if not sub:
        return ""
    parts = fs.split_rel(sub)
    if len(parts) > 4 or any(len(p) > 80 or p != fs.safe_filename(p) for p in parts):
        raise invalid("The output subfolder must be a short, plain folder path")
    return "/".join(parts)


def parse_markdown(text):
    """Split Markdown into [(heading, level, [blocks])]."""
    sections, cur = [], None
    para, items, ordered = [], [], False

    def section():
        nonlocal cur
        if cur is None:
            cur = ("", 1, [])
            sections.append(cur)
        return cur[2]

    def flush():
        nonlocal para, items
        if para:
            section().append({"type": "paragraph", "text": " ".join(para)[:20000]})
            para = []
        for i in range(0, len(items), 200):
            section().append({"type": "list", "items": items[i:i + 200], "ordered": ordered})
        items = []

    def clean(s):
        s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), s)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", s)
        return s.replace("`", "").strip()

    for line in text.splitlines():
        s = line.strip()
        h = re.match(r"(#{1,6})\s+(.*)", s) or re.match(r"()(?:slide\s+\d+\s*[:.-]\s*)(.+)", s, re.I)
        b = re.match(r"([-*•]|\d{1,3}[.)])\s+(.*)", s)
        if h and clean(h.group(2)):
            flush()
            cur = (clean(h.group(2))[:500], min(3, len(h.group(1)) or 2), [])
            sections.append(cur)
        elif b and clean(b.group(2)):
            o = b.group(1)[0].isdigit()
            if para or (items and o != ordered):
                flush()
            ordered = o
            items.append(clean(b.group(2))[:5000])
        elif not s or re.fullmatch(r"[-*_]{3,}|```.*", s):
            flush()
        else:
            if items:
                flush()
            if clean(s):
                para.append(clean(s))
    flush()
    return sections


def to_document(a):
    secs = []
    for head, level, blocks in parse_markdown(a["text"]):
        if not blocks and head.lower() == a["title"].lower():
            continue
        secs.append({"heading": head or a["title"], "level": level, "blocks": blocks})
    if not secs:
        secs = [{"heading": a["title"], "level": 1, "blocks": [{"type": "paragraph", "text": a["text"][:20000]}]}]
    if a.get("image"):
        secs[0]["blocks"].insert(0, {"type": "image", "path": a["image"]})
    return {"title": a["title"], "sections": secs[:100]}


def to_deck(a):
    slides = []
    for head, _, blocks in parse_markdown(a["text"]):
        bullets = []
        for b in blocks:
            if b["type"] == "list":
                bullets += b["items"]
            else:
                bullets += [x for x in re.split(r"(?<=[.!?])\s+", b["text"]) if x.strip()]
        if not bullets and (not slides) and head.lower() == a["title"].lower():
            continue
        bullets = [x[:300] for x in bullets if x.strip()]
        for i in range(0, max(1, len(bullets)), 7):
            title = (head or a["title"]) + (" (continued)" if i else "")
            slides.append({"title": title[:500], "bullets": bullets[i:i + 7]})
    slides = slides[:60] or [{"title": a["title"], "bullets": [a["text"][:300]]}]
    for s, img in zip(slides, a.get("images") or []):
        s["image"] = {"path": img}
    return {"title": a["title"], "slides": slides}


class Executor:
    def __init__(self, store, files, selector):
        self.store, self.files, self.selector = store, files, selector
        self.cfg = store.cfg

    @property
    def adapter(self):
        return self.selector.get()

    def registry(self) -> dict:
        try:
            acts = {a["id"]: a for a in self.adapter.actions()}
        except BackendError as exc:
            acts = {k: catalog.unavailable(k, exc.detail) for k in catalog.ACTIONS}
        for hid, (a, base) in catalog.HELPERS.items():
            a = copy.deepcopy(a)
            b = acts.get(base)
            if not b or not b["available"]:
                a.update(available=False, reason=(b or {}).get("reason") or "MarvinOS Office is not available")
            acts[hid] = a
        return acts

    def spec(self, aid, reg=None):
        spec = (reg or self.registry()).get(aid)
        if spec is None:
            if aid in catalog.ALLOWED:
                raise ProjectsError(503, "MarvinOS Office is not available")
            raise invalid(f"Unknown action: {aid}")
        return spec

    def check_params(self, p, spec, params):
        errs = schema.validate(params, spec["input_schema"])
        if errs:
            raise invalid(schema.describe(errs), errors=errs)
        if spec["id"] == "code.generate" and params.get("filename"):
            e = os.path.splitext(params["filename"])[1].lstrip(".").lower()
            if e and kind_of(params["filename"]) not in ("code", "text"):
                raise invalid(f"'.{e}' is not a source code file type")
        self.to_abs(p, spec, params)

    def to_abs(self, p, spec, params):
        def one(ref, path):
            ab = self.store.abspath(p, ref)
            if not os.path.isfile(ab):
                raise invalid(f"{path}: {ref} is not a file")
            return ab
        return schema.map_files(params, spec["input_schema"], one)

    def defaults(self, spec, params, ctx):
        params = dict(params)
        props = spec["input_schema"].get("properties", {})
        st = ctx["settings"]
        aid = spec["id"]
        if "seed" in props and "seed" not in params:
            params["seed"] = secrets.randbelow(2**31 - 1)
        if aid == "image.generate" and "width" in props and "height" in props:
            w, h = map(int, st["image_size"].split("x"))
            params.setdefault("width", w)
            params.setdefault("height", h)
        if aid == "music.generate" and "duration" in props:
            params.setdefault("duration", st["music_duration"])
        if aid == "speech.synthesize" and "voice" in props and st["voice"]:
            params.setdefault("voice", st["voice"])
        return params

    def build(self, pid, aid, params, key, *, reg=None, subfolder="", name="", timeout=None, consent=False,
              web_confirmed=False, batch="", origin=None, priority="background"):
        reg = reg or self.registry()
        spec = self.spec(aid, reg)
        if not spec["available"]:
            raise ProjectsError(503, f"{spec['title']} is not available: {spec['reason']}")
        p = self.store.get(pid, writable=True)
        ctx = self.store.context(pid)
        self.check_params(p, spec, params)
        if spec["uses_network"]:
            pol = ctx["settings"]["web_policy"]
            if pol == "never":
                raise forbidden("Web access is turned off for this project")
            if pol == "ask" and not web_confirmed:
                raise ProjectsError(428, "This project asks before using the web")
        if spec["requires_consent"] and not consent:
            raise ProjectsError(428, f"{spec['title']} needs your approval")
        target, inner = aid, self.to_abs(p, spec, params)
        if aid in catalog.HELPERS:
            target = catalog.HELPERS[aid][1]
            inner = to_document(inner) if aid.endswith("document_from_text") else to_deck(inner)
        if target in OOXML and "format" not in inner and ctx["settings"]["office_format"] == "ooxml":
            inner = {**inner, "format": OOXML[target]}
        if aid in catalog.HELPERS:
            errs = schema.validate(inner, reg[target]["input_schema"])
            if errs:
                raise invalid(f"Could not build the document: {schema.describe(errs)}")
        job = Job(action=target, project_id=pid, params=inner, key=key, context=ctx,
                  output_subfolder=check_subfolder(subfolder), output_name=fs.safe_filename(name) if name else "",
                  timeout=timeout or spec["timeout_seconds"], consent=consent, web_confirmed=web_confirmed,
                  batch=batch, origin=origin or {}, priority=priority)
        return spec, job

    def run(self, spec, job, params, ctl: Control, recover=False):
        """Execute and return {output, files, model, warnings} with project-relative references."""
        ad = self.adapter
        if spec["writes"]:
            self.files.check_space(self.store.get(job.project_id))
        res = ad.recover(job, ctl) if recover else ad.execute(job, ctl)
        if res is None:
            return None
        return self.collect(spec, job, params, res)

    def collect(self, spec, job, params, res):
        p = self.store.get(job.project_id)
        sources = []
        schema.map_files(params, spec["input_schema"], lambda r, _: sources.append(r) or r)
        recorded = []
        index = []
        for f in res.get("files") or []:
            ref = self.store.ref_for(p, f.get("path"))
            if not ref or ref.startswith("@shared/"):
                raise BackendError(502, "A result was saved outside the project and was ignored", retryable=False)
            owner, parts = self.store.resolve(p, ref)
            if owner.id != p.id or parts[0] in (mf.SUBPROJECTS, mf.WORKFLOWS) or parts == [mf.BRIEF]:
                raise BackendError(502, "A result was saved in a place this action may not write", retryable=False)
            o = job.origin
            prior = [r for r in self.files.by_key(p, job.key) if r["path"] == ref]
            meta = {"origin": "workflow", "action": spec["id"], "params": params,
                    "prompt": f.get("prompt") or params.get("prompt") or params.get("caption")
                    or params.get("query") or params.get("title") or "",
                    "model": f.get("model") or res.get("model") or "", "seed": f.get("seed"),
                    "sources": sources,
                    "web_sources": [w for w in f["web_sources"] if isinstance(w, dict)]
                    if isinstance(f.get("web_sources"), list) else [],
                    "run_id": o.get("run_id", ""), "step_id": o.get("step_id", ""),
                    "workflow_id": o.get("workflow_id", ""), "idempotency_key": job.key,
                    "kind": f["kind"][:30] if isinstance(f.get("kind"), str) else kind_of(ref)}
            if prior:
                rec = dict(prior[0], params=params, sources=sources, action=spec["id"])
                with self.store.lock:
                    self.files._append(p.root, rec)
            else:
                rec = self.files.record(p, ref, **meta)
            recorded.append({"path": ref, "asset_id": rec["id"], "size": rec.get("size") or 0})
            text = "\n".join(x for x in (rec.get("prompt"), params.get("lyrics")) if isinstance(x, str) and x)
            index.append({"path": os.path.join(p.root, ref), "text": text[:8000], "generated": is_generated(rec)})
        if index and "indexing" in self.adapter.features:
            ad = self.adapter
            threading.Thread(target=ad.index, args=(p.id, index), daemon=True).start()

        def back(v, _):
            return self.store.ref_for(p, v) if isinstance(v, str) else None

        out = {}
        props = spec["output_schema"].get("properties", {})
        for k, v in (res.get("output") or {}).items():
            s = props.get(k)
            if s is None:
                continue
            if schema.is_file(s):
                v = back(v, k)
                if v is None:
                    continue
            elif s.get("type") == "array":
                v = v if isinstance(v, list) else []
                if schema.is_file(s.get("items", {})):
                    v = [r for r in (back(x, k) for x in v) if r]
                    v = v[:200]
                elif k == "results":
                    rows = []
                    for r in v[:200]:
                        if isinstance(r, dict) and "file" in r:
                            r = dict(r, file=back(r["file"], k))
                            if not r["file"]:
                                continue
                        rows.append(r)
                    v = rows
                else:
                    v = [x[:20000] if isinstance(x, str) else x for x in v[:500]]
            elif isinstance(v, str):
                v = v[:100000]
            out[k] = v
        return {"output": out, "files": recorded, "model": res.get("model", ""),
                "warnings": [str(w)[:500] for w in (res.get("warnings") or [])[:20]]}
