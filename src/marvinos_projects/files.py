"""Project files, asset records, imports, and previews."""

from __future__ import annotations

import base64
import binascii
import io
import os
import re
import stat
import zipfile
import zlib
from xml.etree import ElementTree

from . import fs, manifest as mf
from .errors import ProjectsError, forbidden, invalid, not_found
from .util import dumps, get_str, loads_strict, new_id, now, slug, iso

ASSETS = [fs.META, "assets.jsonl"]
MAX_LOG = 64 << 20
ORIGINS = ("chat", "workflow", "import", "app", "user")

KINDS = {
    "image": "png jpg jpeg gif webp bmp tif tiff svg heic avif",
    "audio": "wav mp3 ogg oga flac m4a aac opus",
    "video": "mp4 webm mkv mov avi m4v",
    "document": "odt ods odp odg doc docx xls xlsx ppt pptx pdf rtf epub",
    "text": "txt md markdown csv tsv rst org log",
    "code": "py js mjs ts tsx jsx sh bash c h cc cpp hpp rs go java kt rb php pl lua r sql html htm css scss "
            "json yaml yml toml ini cfg xml swift cs dart vue svelte",
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts.split()}
KIND_CATEGORY = {"image": "images", "audio": "audio", "video": "video", "document": "documents",
                 "text": "notes", "code": "code", "other": "documents"}

# Only these are ever shown inline. Everything else downloads as opaque bytes.
INLINE = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
          "webp": "image/webp", "bmp": "image/bmp", "wav": "audio/wav", "mp3": "audio/mpeg",
          "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "flac": "audio/flac",
          "m4a": "audio/mp4", "mp4": "video/mp4", "webm": "video/webm"}


def ext_of(name):
    return os.path.splitext(name)[1].lstrip(".").lower()


def kind_of(name):
    return EXT_KIND.get(ext_of(name), "other")


def content_type(name):
    """(mime, inline)."""
    e = ext_of(name)
    if e in INLINE:
        return INLINE[e], True
    if EXT_KIND.get(e) in ("text", "code"):
        return "text/plain; charset=utf-8", True
    return "application/octet-stream", False


def clean_web_sources(items):
    if items is None:
        return []
    if not isinstance(items, list):
        raise invalid("web_sources must be a list")
    out = []
    for it in items[:50]:
        if not isinstance(it, dict):
            raise invalid("Each web source must be an object")
        url = str(it.get("url") or "")[:2000]
        if not re.match(r"^https?://[^\s<>\x00-\x1f]+$", url, re.I):
            continue
        row = {"url": url}
        for k in ("title", "source_name", "source_tier", "source_kind"):
            row[k] = str(it.get(k) or "")[:500]
        row["retrieved_at"] = str(it.get("retrieved_at") or now())[:40]
        out.append(row)
    return out


def sources_markdown(sources):
    if not sources:
        return ""
    lines = ["", "", "## Sources", ""]
    for s in sources:
        title = " ".join((s.get("title") or s["url"]).split())
        extra = ", ".join(x for x in (s.get("source_name"), s.get("source_tier")) if x)
        lines.append(f"- {title} <{s['url']}>" + (f" ({extra})" if extra else "") + f", retrieved {s['retrieved_at']}")
    return "\n".join(lines) + "\n"


def extract_text(fh, name, limit):
    """Plain text from a text or office file, or None."""
    e = ext_of(name)
    kind = kind_of(name)
    if kind in ("text", "code"):
        return fh.read(limit * 4).decode("utf-8", "replace")[:limit]
    member = {"odt": "content.xml", "ods": "content.xml", "odp": "content.xml", "docx": "word/document.xml",
              "pptx": None, "xlsx": "xl/sharedStrings.xml"}
    if e not in member:
        return None
    try:
        with zipfile.ZipFile(fh) as z:
            names = [member[e]] if member[e] else sorted(
                (n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.sub(r"\D", "", n)))
            out, total, budget = [], 0, 20 << 20
            for n in names[:200]:
                info = z.getinfo(n)
                budget -= info.file_size
                if budget < 0:
                    break
                with z.open(info) as member_fh:
                    xml = member_fh.read(info.file_size + 1)
                if len(xml) > info.file_size or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml or b"\x00" in xml[:64]:
                    return None
                for el in ElementTree.fromstring(xml).iter():
                    tag = el.tag.rsplit("}", 1)[-1]
                    if tag in ("p", "h", "si"):
                        t = "".join(el.itertext()).strip()
                        if t:
                            out.append(t)
                            total += len(t) + 1
                            if total > limit:
                                break
            return "\n".join(out)[:limit]
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, RuntimeError, NotImplementedError,
            ValueError, EOFError, zlib.error, RecursionError, MemoryError):
        return None


TEXT_FIELDS = ("sha256", "kind", "created_at", "origin", "action", "prompt", "model", "run_id", "step_id",
               "workflow_id", "idempotency_key")


def clean_record(r):
    """Normalize a record read from disk, which may have been edited by hand."""
    if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not isinstance(r.get("path"), str):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", r["id"]):
        return None
    try:
        r["path"] = "/".join(fs.split_rel(r["path"]))
    except ProjectsError:
        return None
    for k in TEXT_FIELDS:
        if not isinstance(r.get(k), str):
            r[k] = ""
    r["kind"] = r["kind"] or kind_of(r["path"])
    for k in ("size", "seed"):
        if isinstance(r.get(k), bool) or not isinstance(r.get(k), int):
            r[k] = None
    if not isinstance(r.get("params"), dict):
        r["params"] = {}
    src = r.get("sources")
    r["sources"] = [s for s in src if isinstance(s, str)] if isinstance(src, list) else []
    web = r.get("web_sources")
    r["web_sources"] = clean_web_sources([w for w in web if isinstance(w, dict)]) if isinstance(web, list) else []
    r.pop("status", None)
    return r


class Files:
    def __init__(self, store):
        self.store = store
        self.cfg = store.cfg
        self.db = store.db
        self.on_asset = []

    # ---------- asset log ----------
    def _load(self, root) -> dict:
        try:
            with fs.open_file(root, ASSETS) as fh:
                size = os.fstat(fh.fileno()).st_size
                if size > MAX_LOG:
                    fh.seek(size - MAX_LOG)  # the newest records matter most
                raw = fh.read(MAX_LOG)
        except ProjectsError as exc:
            if exc.status == 404:
                return {}
            raise
        recs = {}
        for line in raw.splitlines():
            try:
                r = loads_strict(line)
            except ValueError:
                continue
            r = clean_record(r)
            if r:
                recs[r["id"]] = r
        return recs

    def _append(self, root, rec):
        fs.append_line(root, ASSETS, dumps({k: v for k, v in rec.items() if k != "status"}))

    def by_key(self, p, key):
        if not key:
            return []
        return [r for r in self._load(p.root).values() if r.get("idempotency_key") == key]

    def record(self, p, path, *, sha=None, size=None, **meta) -> dict:
        parts = fs.split_rel(path)
        path = "/".join(parts)
        if sha is None:
            sha, size = fs.hash_file(p.root, parts)
        origin = meta.get("origin") or "user"
        if origin not in ORIGINS:
            raise invalid(f"origin must be one of: {', '.join(ORIGINS)}")
        params = meta.get("params") or {}
        if len(dumps(params)) > 50000:
            params = {"truncated": True}
        seed = meta.get("seed")
        rec = {"id": new_id("a", 6), "path": path, "sha256": sha, "size": size,
               "kind": meta.get("kind") or kind_of(path), "created_at": now(), "origin": origin,
               "action": str(meta.get("action") or "")[:100], "prompt": str(meta.get("prompt") or "")[:8000],
               "params": params, "model": str(meta.get("model") or "")[:300],
               "seed": seed if isinstance(seed, int) and not isinstance(seed, bool) else None,
               "sources": [str(s)[:1000] for s in (meta.get("sources") or [])][:50],
               "run_id": meta.get("run_id") or "", "step_id": meta.get("step_id") or "",
               "workflow_id": meta.get("workflow_id") or "",
               "web_sources": clean_web_sources(meta.get("web_sources")),
               "idempotency_key": str(meta.get("idempotency_key") or "")[:200]}
        with self.store.lock:
            if rec["idempotency_key"]:
                for r in self.by_key(p, rec["idempotency_key"]):
                    if r["path"] == path:
                        return dict(r, status="present")
            self._append(p.root, rec)
        self.db.emit("asset.added", project_id=p.id, asset_id=rec["id"], path=path)
        for hook in self.on_asset:
            hook(p, rec)
        return dict(rec, status="present")

    def _own_files(self, p, limit=20000):
        return fs.walk(p.root, skip=lambda parts: parts[0] == mf.SUBPROJECTS, limit=limit)

    def _reconcile(self, p, recs):
        """Attach status and follow files the user moved inside the project."""
        latest = {}
        for r in recs.values():
            latest[r["path"]] = r["id"]
        missing, out = [], []
        for r in recs.values():
            r = dict(r)
            out.append(r)
            if latest[r["path"]] != r["id"]:
                r["status"] = "replaced"
                continue
            try:
                st = fs.lstat(p.root, r["path"].split("/"))
                r["status"] = "present" if st.st_size == r.get("size") else "modified"
            except ProjectsError:
                r["status"] = "missing"
                missing.append(r)
        if missing:
            claimed = {r["path"] for r in out if r["status"] in ("present", "modified")}
            wanted = {}
            for r in missing:
                wanted.setdefault(r.get("size"), []).append(r)
            budget = 512 << 20
            for parts, st in self._own_files(p):
                rel = "/".join(parts)
                if st.st_size in wanted and rel not in claimed and st.st_size <= budget:
                    budget -= st.st_size
                    try:
                        sha, _ = fs.hash_file(p.root, parts)
                    except ProjectsError:
                        continue
                    for r in wanted[st.st_size]:
                        if r["status"] == "missing" and r.get("sha256") == sha:
                            r.update(path=rel, status="present", moved_from=r["path"])
                            with self.store.lock:
                                self._append(p.root, r)
                            break
        return out

    def assets(self, pid, q="", limit=100):
        p = self.store.get(pid)
        recs = self._reconcile(p, self._load(p.root))
        recs.reverse()
        if q:
            recs = [r for r in recs if matches(r, q)]
        return {"assets": recs[:limit], "total": len(recs)}

    def asset(self, pid, aid):
        p = self.store.get(pid)
        recs = self._reconcile(p, self._load(p.root))
        rec = next((r for r in recs if r["id"] == aid), None)
        if rec is None:
            raise not_found("That file record was not found")
        rec = dict(rec)
        if rec["status"] == "present":
            try:
                if fs.hash_file(p.root, rec["path"].split("/"))[0] != rec.get("sha256"):
                    rec["status"] = "modified"
            except ProjectsError:
                rec["status"] = "missing"
        by_path = {r["path"]: r for r in recs}
        history, seen, cur = [], {rec["id"]}, rec
        while len(history) < 20:
            src = next((by_path[s] for s in cur.get("sources") or [] if s in by_path and by_path[s]["id"] not in seen), None)
            if not src:
                break
            seen.add(src["id"])
            history.append(src)
            cur = src
        rec["history"] = history
        rec["derived"] = [r for r in recs if rec["path"] in (r.get("sources") or []) and r["id"] != rec["id"]][:20]
        return rec

    def asset_for(self, p, path):
        found = None
        for r in self._load(p.root).values():
            if r["path"] == path:
                found = r
        return found

    def again(self, pid, aid):
        rec = self.asset(pid, aid)
        if not rec.get("action") or rec.get("origin") == "import" or (rec.get("params") or {}).get("truncated"):
            raise invalid("This file was not generated, so there is nothing to repeat")
        params = {k: v for k, v in (rec.get("params") or {}).items() if k != "seed"}
        return {"action": rec["action"], "params": params}

    def register(self, pid, body):
        """Record a file another app wrote into the project."""
        p = self.store.get(pid, writable=True)
        path = get_str(body, "path", required=True, maxlen=4096)
        if path.startswith("/"):
            path = self.store.ref_for(p, path)
            if not path or path.startswith("@shared/"):
                raise forbidden("That file is not inside this project")
        owner, parts = self.store.resolve(p, path)
        if owner.id != p.id:
            raise forbidden("That file belongs to another project")
        if parts[0] in (mf.SUBPROJECTS, mf.WORKFLOWS) or parts == [mf.BRIEF]:
            raise forbidden(f"'{parts[0]}' cannot be recorded as a generated file")
        for k in ("sources",):
            if not isinstance(body.get(k, []), list):
                raise invalid(f"{k} must be a list")
        if not isinstance(body.get("params", {}), dict):
            raise invalid("params must be an object")
        meta = {k: get_str(body, k, "", maxlen=n) for k, n in
                (("action", 100), ("prompt", 8000), ("model", 300), ("idempotency_key", 200), ("kind", 30))}
        origin = get_str(body, "origin", "app")
        if origin not in ("chat", "app", "user"):
            raise invalid("origin must be chat, app, or user")
        return self.record(p, "/".join(parts), origin=origin, params=body.get("params"), seed=body.get("seed"),
                           sources=body.get("sources"), web_sources=body.get("web_sources"), **meta)

    # ---------- writing ----------
    def check_space(self, p, need=0):
        try:
            st = os.statvfs(p.root)
        except OSError as exc:
            raise fs.os_error(exc, p.name) from None
        if st.f_bavail * st.f_frsize - need < self.cfg.limits.min_free_bytes:
            raise ProjectsError(507, "There is not enough free disk space")

    def folder_for(self, folder, name):
        if not folder:
            return [mf.CATEGORIES[KIND_CATEGORY[kind_of(name)]]]
        parts = fs.split_rel(folder)
        if parts[0] in (mf.SUBPROJECTS, mf.WORKFLOWS):
            raise forbidden(f"Files cannot be added to {parts[0]} this way")
        if len(parts) > 8:
            raise invalid("That folder is nested too deeply")
        return parts

    def write(self, p, folder, name, source, *, limit=None, **meta) -> dict:
        """Create a new file in the project and record it."""
        folder = [folder] if isinstance(folder, str) else list(folder)
        folder = self.folder_for("/".join(folder), name)
        key = meta.get("idempotency_key")
        with self.store.lock:
            prior = self.by_key(p, key)
            if prior:
                return dict(prior[0], status="present")
        self.check_space(p, len(source) if isinstance(source, (bytes, str)) else 0)
        final, sha, size = fs.publish(p.root, folder, fs.safe_filename(name), source, limit=limit)
        return self.record(p, "/".join([*folder, final]), sha=sha, size=size, **meta)

    def import_file(self, pid, source, folder=None):
        p = self.store.get(pid, writable=True)
        src = self.store.home_path(source)
        parts = os.path.relpath(src, self.cfg.home).split("/")
        st = fs.lstat(self.cfg.home, parts)
        if not stat.S_ISREG(st.st_mode):
            raise invalid("Only single files can be imported")
        if st.st_size > self.cfg.limits.max_import:
            raise ProjectsError(413, "That file is too large to import")
        dest = self.folder_for(folder, parts[-1])
        self.check_space(p, st.st_size)
        with fs.open_file(self.cfg.home, parts) as fh:
            return self.write(p, dest, parts[-1], fh, limit=self.cfg.limits.max_import, origin="import",
                              action="import", sources=["~/" + "/".join(parts)])

    def upload(self, pid, name, b64, folder=None):
        p = self.store.get(pid, writable=True)
        try:
            data = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError, TypeError):
            raise invalid("content_base64 is not valid base64") from None
        name = fs.safe_filename(name)
        return self.write(p, self.folder_for(folder, name), name, io.BytesIO(data), origin="import", action="import")

    def save_text(self, pid, kind, title, text, origin="user", web_sources=None):
        p = self.store.get(pid, writable=True)
        if kind not in ("answer", "research", "note"):
            raise invalid("kind must be answer, research, or note")
        if origin not in ("chat", "app", "user"):
            raise invalid("origin must be chat, app, or user")
        sources = clean_web_sources(web_sources)
        folder = mf.CATEGORIES["research" if kind == "research" else "notes"]
        body = f"# {' '.join(title.split())}\n\n{text.strip()}" + (sources_markdown(sources) or "\n")
        return self.write(p, folder, slug(title, "note") + ".md", body, origin=origin, action=f"save.{kind}",
                          kind="research" if kind == "research" else "text", prompt=title, web_sources=sources)

    # ---------- reading ----------
    def _entry(self, p, owner, parts, st, recs):
        ab = os.path.join(owner.root, *parts)
        rel = "/".join(parts)
        isdir = stat.S_ISDIR(st.st_mode)
        rec = recs.get(rel)
        return {"name": parts[-1], "path": self.store.ref_for(p, ab), "type": "folder" if isdir else "file",
                "size": 0 if isdir else st.st_size, "modified": iso(st.st_mtime),
                "kind": "folder" if isdir else kind_of(parts[-1]), "asset_id": rec["id"] if rec else None,
                "project_id": owner.id}

    def listing(self, pid, path=""):
        p = self.store.get(pid)
        owner, parts = (self.store.resolve(p, path) if path else (p, []))
        recs = {r["path"]: r for r in self._load(owner.root).values()}
        entries = [self._entry(p, owner, [*parts, n], st, recs) for n, st in fs.listdir(owner.root, parts)]
        entries = [e for e in entries if e["path"]]
        entries.sort(key=lambda e: (e["type"] != "folder", e["name"].lower()))
        out = {"path": path, "entries": entries[:5000], "truncated": len(entries) > 5000, "shared": []}
        if not path:
            for a in reversed(p.chain()[:-1]):
                if os.path.isdir(os.path.join(a.root, mf.SHARED)):
                    out["shared"].append({"name": f"{a.name} / Shared", "path": f"@shared/{a.id}/{mf.SHARED}"})
        return out

    def recent(self, pid, limit=10):
        p = self.store.get(pid)
        recs = {r["path"]: r for r in self._load(p.root).values()}
        files = [(parts, st) for parts, st in self._own_files(p) if parts[0] not in (mf.WORKFLOWS, mf.BRIEF)]
        files.sort(key=lambda x: x[1].st_mtime, reverse=True)
        out = [self._entry(p, p, parts, st, recs) for parts, st in files[:limit]]
        return {"files": [e for e in out if e["path"]]}

    def open(self, pid, ref):
        p = self.store.get(pid)
        owner, parts = self.store.resolve(p, ref)
        if not parts:
            raise invalid("That is a folder")
        return owner, parts, fs.open_file(owner.root, parts)

    def preview(self, pid, ref):
        owner, parts, fh = self.open(pid, ref)
        with fh:
            st = os.fstat(fh.fileno())
            kind = kind_of(parts[-1])
            mime, inline = content_type(parts[-1])
            out = {"name": parts[-1], "path": ref, "kind": kind, "size": st.st_size, "modified": iso(st.st_mtime),
                   "inline": inline and kind in ("image", "audio", "video"), "mime": mime, "text": None,
                   "project_id": owner.id, "asset": None}
            text = extract_text(fh, parts[-1], 20001)
            if text is not None:
                out["text"], out["truncated"] = text[:20000], len(text) > 20000
        rec = self.asset_for(owner, "/".join(parts))
        if rec is None:
            rec = next((r for r in self._reconcile(owner, self._load(owner.root))
                        if r["path"] == "/".join(parts) and r["status"] == "present"), None)
        if rec:
            out["asset"] = self.asset(owner.id, rec["id"])
        return out

    def local_search(self, p, query, limit=20, include_generated=True):
        """Find files by name, asset metadata, and text, without the index."""
        roots, excl = self.store.scope(p)
        hits = []
        budget = 8 << 20
        query = " ".join(terms(query)[:20])
        for root in roots:
            owner = next((a for a in p.chain() if fs.within(root, a.root) and (root == a.root or
                          root == os.path.join(a.root, mf.SHARED))), None)
            if owner is None:
                continue
            start = [] if root == owner.root else [mf.SHARED]
            cache = {}
            for parts, st in fs.walk(owner.root, start, limit=5000):
                ab = os.path.join(owner.root, *parts)
                if any(fs.within(ab, e) for e in excl):
                    continue
                try:
                    o, oparts = self.store.resolve(owner, "/".join(parts))
                except ProjectsError:
                    continue
                if oparts[0] == mf.WORKFLOWS or oparts == [mf.BRIEF]:
                    continue
                if o.id not in cache:
                    cache[o.id] = {r["path"]: r for r in self._load(o.root).values()}
                rec = cache[o.id].get("/".join(oparts))
                if rec and not include_generated and is_generated(rec):
                    continue
                hay = _haystack(rec) if rec else "/".join(oparts).lower()
                score = _score(hay, query)
                snippet = (rec or {}).get("prompt", "")[:200]
                if kind_of(ab) in ("text", "code") and budget > 0:
                    try:
                        with fs.open_file(o.root, oparts) as fh:
                            text = fh.read(65536).decode("utf-8", "replace")
                    except ProjectsError:
                        text = ""
                    budget -= len(text)
                    s2 = _score(text.lower(), query)
                    if s2:
                        score += s2
                        snippet = _snippet(text, query)
                if score:
                    hits.append((score, st.st_mtime, {"path": ab, "title": parts[-1], "snippet": snippet}))
        hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
        return [h[2] for h in hits[:limit]]


STOP = {"the", "a", "an", "of", "in", "on", "and", "or", "to", "for", "is", "are", "what", "which", "how",
        "my", "me", "about", "with", "do", "does", "find", "show", "files", "file", "that", "this", "was"}


def terms(q):
    words = re.findall(r"\w+", q.lower())
    return [w for w in words if w not in STOP and len(w) > 1] or words


def _score(hay, q):
    return sum(1 for t in terms(q) if t in hay)


def _snippet(text, q):
    low = text.lower()
    i = min((low.find(t) for t in terms(q) if t in low), default=0)
    return " ".join(text[max(0, i - 60): i + 140].split())


def _haystack(r):
    params = r.get("params") or {}
    extra = " ".join(str(v) for v in params.values() if isinstance(v, str)) if isinstance(params, dict) else ""
    return " ".join(str(r.get(k) or "") for k in ("path", "prompt", "action", "kind", "model", "workflow_id")).lower() \
        + " " + extra.lower()


def matches(r, q):
    hay = _haystack(r)
    return all(t in hay for t in terms(q))


def is_generated(r):
    return r.get("origin") in ("chat", "workflow", "app") and not str(r.get("action", "")).startswith("save.")
