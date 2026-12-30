"""Adapter for File API versions without the /actions registry."""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .. import catalog, fs, manifest as mf
from ..errors import BackendError, Cancelled, ProjectsError
from ..files import clean_web_sources, extract_text, ext_of, is_generated, kind_of, sources_markdown
from ..util import dumps, now, slug
from .base import Detached, Unknown, parse_list, result, strip_fences, strip_thinking, system_prompt, user_prompt
from .common import FileAPIAdapter

NEEDS_UPDATE = "Needs a newer version of MarvinOS that supports this action"
SIDE_EFFECTS = {"image.generate", "music.generate"}
TTS_CHUNK = 1500


def _probe(fn):
    try:
        return fn()
    except BackendError as exc:
        return {"ok": False, "detail": exc.detail, "_status": exc.status}


class InterimAdapter(FileAPIAdapter):
    name = "interim"

    def __init__(self, api, cfg, store, files, features=()):
        super().__init__(api, cfg, features)
        self.store, self.files, self.db = store, files, store.db
        self.poll = 1.0

    # ---------- discovery ----------
    def _load_actions(self):
        probes = {"llm": "/llm/health?role=text", "vision": "/llm/health?role=vision", "gen": "/generate/health",
                  "web": "/web/health", "san": "/sanitize/health", "asr": "/whisper/health",
                  "tts": "/tts/v1/voices", "office": "/office/actions"}
        with ThreadPoolExecutor(len(probes)) as ex:
            got = dict(zip(probes, ex.map(lambda p: _probe(lambda: self.api.get(p, timeout=35)), probes.values())))

        def ok(k):
            d = got[k]
            return "_status" not in d and d.get("ok", True) is not False

        def why(k, fallback):
            return str(got[k].get("detail") or got[k].get("error") or fallback)[:300]

        gen = got["gen"]
        need = {"files.search": None, "files.read": None, "files.ask": ("llm", "No language model is ready"),
                "llm.generate": ("llm", "No language model is ready"),
                "code.generate": ("llm", "No language model is ready"),
                "vision.describe": ("vision", "No vision model is ready"),
                "web.research": ("web", "Web research is not available"),
                "text.sanitize": ("san", "The sanitizer is not available"),
                "speech.transcribe": ("asr", "Speech recognition is not available"),
                "speech.synthesize": ("tts", "Speech output is not available")}
        acts = []
        for aid, base in catalog.ACTIONS.items():
            a = copy.deepcopy(base)
            if aid in ("image.generate", "music.generate"):
                g = gen.get(aid.split(".")[0]) or {}
                if not g.get("ok"):
                    a = catalog.unavailable(aid, str(g.get("detail") or why("gen", "This generator is not available")))
                elif aid == "image.generate":
                    a["input_schema"]["properties"].pop("width")
                    a["input_schema"]["properties"].pop("height")
            elif aid in need:
                if need[aid] and not ok(need[aid][0]):
                    a = catalog.unavailable(aid, why(*need[aid]))
            else:
                a = catalog.unavailable(aid, NEEDS_UPDATE)
            if aid == "code.generate":
                a["gpu_group"] = "text"
            acts.append(a)
        for raw in got["office"].get("actions") or []:
            a = catalog.office_action(raw) if isinstance(raw, dict) else None
            if a:
                acts.append(a)
        return acts

    # ---------- journal ----------
    def _journal(self, key, **data):
        self.db.x("INSERT OR REPLACE INTO jobs VALUES(?,?,?)", key, time.time(), dumps(data))

    def _lookup(self, key):
        row = self.db.one("SELECT data FROM jobs WHERE key=?", key)
        return json.loads(row[0]) if row else None

    def recover(self, job, ctl):
        j = self._lookup(job.key)
        if j is None:
            return None
        if j["state"] == "done":
            return j["result"]
        p = self.store.get(job.project_id)
        prior = self.files.by_key(p, job.key)
        if prior and not job.action.startswith("office."):
            path = os.path.join(p.root, prior[0]["path"])
            out = {"file": path, "files": [path]}
            if job.action in ("code.generate", "web.research"):
                with fs.open_file(p.root, prior[0]["path"].split("/")) as fh:
                    out["text"] = fh.read(self.cfg.limits.max_text).decode("utf-8", "replace")
                if job.action == "web.research":
                    out["sources"] = prior[0].get("web_sources", [])
            if prior[0].get("seed") is not None:
                out["seed"] = prior[0]["seed"]
            return result(out, [self._meta(path, prior[0])], prior[0].get("model", ""))
        if j.get("office_job"):
            try:
                return self._finish(job, self._office_wait(job, j["office_job"], ctl))
            except BackendError as exc:
                if exc.status == 404:
                    raise Unknown() from None
                raise
        if j.get("external"):
            raise Unknown()
        return None

    def _finish(self, job, res):
        self._journal(job.key, state="done", result=res)
        self.db.x("DELETE FROM jobs WHERE created < ?", time.time() - 14 * 86400)
        return res

    # ---------- execution ----------
    def execute(self, job, ctl):
        j = self._lookup(job.key)
        if j and j["state"] == "done":
            return j["result"]
        base = catalog.ACTIONS.get(job.action)
        if base and base["uses_gpu"]:
            holder = self.gpu_busy()
            if holder:
                raise BackendError(429, f"The GPU is in use by {holder}", retry_after=5)
        if job.action.startswith("office."):
            return self._finish(job, self._office(job, ctl))
        fn = getattr(self, "_" + job.action.replace(".", "_"), None) if job.action in catalog.ACTIONS else None
        if fn is None:
            raise BackendError(503, NEEDS_UPDATE, retryable=False)
        external = job.action in SIDE_EFFECTS
        self._journal(job.key, state="running", external=external)
        box = {}
        abandoned = threading.Event()

        def work():
            try:
                box["r"] = fn(job, ctl, abandoned)
            except BaseException as exc:  # handed to the caller
                box["e"] = exc

        t = threading.Thread(target=work, daemon=True)
        t.start()
        try:
            while t.is_alive():
                t.join(0.1)
                if t.is_alive():
                    if ctl.stopping:
                        raise Detached()
                    ctl.check()
        except (Cancelled, BackendError):
            abandoned.set()
            self.db.x("DELETE FROM jobs WHERE key=?", job.key)
            raise
        except Detached:
            abandoned.set()
            raise
        if "e" in box:
            exc = box["e"]
            self.db.x("DELETE FROM jobs WHERE key=?", job.key)
            if isinstance(exc, ProjectsError) and not isinstance(exc, BackendError):
                raise BackendError(exc.status, exc.detail, retryable=False) from None
            raise exc
        return self._finish(job, box["r"])

    # ---------- helpers ----------
    def _folder(self, job, cat):
        return [mf.CATEGORIES[cat], *fs.split_rel(job.output_subfolder, allow_empty=True)]

    @staticmethod
    def _meta(path, rec):
        return {"path": path, **{k: rec.get(k) for k in ("kind", "sha256", "size", "prompt", "params", "model",
                                                         "seed", "sources", "web_sources")}}

    def _save(self, job, cat, name, data, abandoned=None, **meta):
        if abandoned is not None and abandoned.is_set():
            raise Cancelled()
        p = self.store.get(job.project_id)
        o = job.origin
        rec = self.files.write(p, self._folder(job, cat), name, data, origin="workflow", action=job.action,
                               params=meta.pop("params", job.params), run_id=o.get("run_id"),
                               step_id=o.get("step_id"), workflow_id=o.get("workflow_id"),
                               idempotency_key=job.key, **meta)
        path = os.path.join(p.root, rec["path"])
        return path, self._meta(path, rec)

    def _name(self, job, text, ext):
        stem = os.path.splitext(fs.safe_filename(job.output_name))[0] if job.output_name else slug(text[:60])
        return f"{stem}.{ext}"

    def _open(self, path, limit):
        rel = self._home_rel(path)
        fh = fs.open_file(self.cfg.home, rel)
        if os.fstat(fh.fileno()).st_size > limit:
            fh.close()
            raise BackendError(413, f"{rel[-1]} is too large for this action", retryable=False)
        return fh

    def _home_rel(self, path):
        path = os.path.normpath(path)
        if not fs.within(path, self.cfg.home) or path == self.cfg.home:
            raise BackendError(403, "That file is outside your home folder", retryable=False)
        return os.path.relpath(path, self.cfg.home).split("/")

    def _llm(self, job, prompt, material="", extra="", max_tokens=2048, temperature=0.4):
        return self._chat([{"role": "system", "content": system_prompt(job.context, extra)},
                           {"role": "user", "content": user_prompt(prompt, material)}],
                          model=job.context["settings"].get("chat_model", ""), max_tokens=max_tokens,
                          temperature=temperature,
                          timeout=max(30, min(job.timeout, 600)))

    # ---------- files ----------
    def _search(self, job, query, limit, mode="both"):
        ctx = job.context
        p = self.store.get(job.project_id)
        gen_ok = ctx["settings"].get("generated_as_sources", True)
        hits, seen = [], set()

        def add(path, title, snippet):
            if path.startswith("/host/"):
                path = path[5:]
            path = os.path.normpath(path)
            if path in seen or not any(fs.within(path, r) for r in ctx["search_roots"]) \
                    or any(fs.within(path, r) for r in ctx["exclude_roots"]):
                return
            ref = self.store.ref_for(p, path)
            if not ref or not os.path.isfile(path) or os.path.islink(path):
                return
            owner, parts = self.store.resolve(p, ref)
            if parts[0] == mf.WORKFLOWS:
                return
            if not gen_ok:
                rec = self.files.asset_for(owner, "/".join(parts))
                if rec and is_generated(rec):
                    return
            seen.add(path)
            hits.append({"file": path, "title": title or parts[-1], "snippet": (snippet or "")[:300]})

        warnings = []
        for root in ctx["search_roots"]:
            if not os.path.isdir(root):
                continue
            try:
                data = self.api.get("/search", timeout=90, q=query, mode=mode, limit=limit, scope="local",
                                    rank="true" if mode != "filesystem" else "false", restrict_path=root)
            except BackendError as exc:
                if exc.status == 429:
                    raise
                warnings.append(f"Indexed search failed, so only file names and text were searched: {exc.detail}")
                break
            for h in data.get("results") or []:
                if not isinstance(h, dict):
                    continue
                add(str(h.get("host_path") or h.get("path") or ""), h.get("filename"),
                    str(h.get("snippet") or h.get("summary") or ""))
        for h in self.files.local_search(p, query, limit, gen_ok):
            add(h["path"], h["title"], h["snippet"])
        return hits[:limit], warnings

    def _files_search(self, job, ctl, ab):
        a = job.params
        hits, warn = self._search(job, a["query"], a.get("limit", 10), a.get("mode", "both"))
        return result({"files": [h["file"] for h in hits], "results": hits, "count": len(hits)}, warnings=warn)

    def _read(self, path, limit):
        with self._open(path, 200 << 20) as fh:
            text = extract_text(fh, path, limit + 1)
        if text:
            return text
        try:
            d = self.api.get("/files/by-path", path=path, include_text="true", max_chars=limit + 1)
            text = str(d.get("extracted_text") or d.get("image_description") or d.get("summary") or "")
            if text:
                return text
        except BackendError as exc:
            if exc.status not in (400, 403, 404):
                raise
        if kind_of(path) == "document":
            d = self._office_run("inspect_document", {"path": path, "max_chars": min(limit, 100000), "limit": 500})
            return inspect_text(d)[: limit + 1]
        return text or ""

    def _files_read(self, job, ctl, ab):
        limit = job.params.get("max_chars", 12000)
        text = self._read(job.params["file"], limit)
        if not text.strip():
            raise BackendError(415, f"No readable text was found in {os.path.basename(job.params['file'])}",
                               retryable=False)
        return result({"text": text[:limit], "truncated": len(text) > limit})

    def _sanitize(self, text):
        if not text.strip():
            return "", 0
        d = self.api.post("/sanitize", {"text": text}, timeout=900)
        if d.get("ok") is False or not isinstance(d.get("text"), str):
            raise BackendError(502, "The sanitizer returned no text")
        return d["text"], int(d.get("removed_count") or 0)

    def _files_ask(self, job, ctl, ab):
        q = job.params["question"]
        hits, warn = self._search(job, q, job.params.get("limit", 6))
        if not hits:
            return result({"text": "No files in this project matched that question.", "files": []}, warnings=warn)
        per = max(800, self.cfg.limits.max_sanitize // len(hits))
        chunks, used = [], []
        for h in hits:
            ctl.check()
            try:
                text = self._read(h["file"], per)[:per]
            except (BackendError, ProjectsError):
                text = ""
            text = text or h["snippet"]
            if text.strip():
                chunks.append(f"### {h['title']}\n{text}")
                used.append(h["file"])
        try:
            material, _ = self._sanitize("\n\n".join(chunks))
        except BackendError as exc:
            if exc.status == 429:
                raise
            raise BackendError(503, f"The sanitizer is needed before file text can reach the model: {exc.detail}") from None
        text, model = self._llm(job, q, material, "Answer only from the material. Name the files you used. "
                                                  "Say so when the material does not answer the question.")
        return result({"text": text, "files": used}, model=model, warnings=warn)

    # ---------- models ----------
    def _llm_generate(self, job, ctl, ab):
        a = job.params
        extra = a.get("instructions", "")
        n = a.get("max_items", 5)
        if a.get("output") == "list":
            extra += f"\nReply with a bulleted list of at most {n} items, one per line, and nothing else."
        text, model = self._llm(job, a["prompt"], a.get("context", ""), extra.strip())
        items = parse_list(text, n) if a.get("output") == "list" else []
        return result({"text": text, "items": items}, model=model)

    def _text_sanitize(self, job, ctl, ab):
        text, n = self._sanitize(job.params["text"])
        return result({"text": text, "removed_count": n})

    def _vision_describe(self, job, ctl, ab):
        path = job.params["file"]
        q = job.params.get("question") or "What is in this image?"
        try:
            d = self.api.post("/llm/look", {"path": path, "question": q}, timeout=250)
        except BackendError as exc:
            if exc.status != 404 or kind_of(path) != "image":
                raise
            with self._open(path, 20 << 20) as fh:
                img = base64.b64encode(fh.read()).decode()
            d = self.api.post("/llm/vision", {"question": q, "images": [img]}, timeout=250)
        text = vision_text(d)
        return result({"text": text}, model=str(d.get("model") or ""))

    def _code_generate(self, job, ctl, ab):
        a = job.params
        name = a.get("filename") or "generated.py"
        text, model = self._llm(job, f"Write the complete contents of the file {name}.\n\n{a['prompt']}",
                                extra="You write source code. Reply with one fenced code block and nothing else.",
                                max_tokens=4096, temperature=0.2)
        src = strip_fences(text)
        path, meta = self._save(job, "code", name, src, ab, kind="code", prompt=a["prompt"], model=model)
        return result({"file": path, "files": [path], "text": src}, [meta], model)

    # ---------- web ----------
    def _web_research(self, job, ctl, ab):
        a = job.params
        d = self.api.post("/web/research", {"query": a["query"], "max_pages": a.get("max_pages", 3)},
                          timeout=max(60, job.timeout))
        pages, results = d.get("pages") or [], d.get("results") or []
        sections, sources = [], []
        budget = max(1500, self.cfg.limits.max_sanitize // max(1, len(pages)))
        for i, pg in enumerate(pages[:8]):
            if not isinstance(pg, dict):
                continue
            r = results[i] if i < len(results) and isinstance(results[i], dict) else {}
            text = str(pg.get("visible_text") or "").strip() or str(pg.get("markdown") or "").strip() \
                or str(r.get("snippet") or "").strip()
            if not text:
                continue
            src = {k: pg.get(k) or r.get(k) or "" for k in ("url", "title", "source_name", "source_tier", "source_kind")}
            src["retrieved_at"] = pg.get("retrieved_at") or now()
            sources.append(src)
            sections.append(f"## {' '.join(str(src['title'] or src['url']).split())}\nSource: {src['url']}\n\n{text[:budget]}")
        if not sections:
            raise BackendError(502, "Web research found nothing for that search")
        sources = clean_web_sources(sources)
        text = "\n\n".join(sections)
        doc = f"# {a['query']}\n\n{text}{sources_markdown(sources)}"
        path, meta = self._save(job, "research", self._name(job, a["query"], "md"), doc, ab, kind="research",
                                prompt=a["query"], web_sources=sources)
        return result({"text": text, "sources": sources, "file": path, "files": [path]}, [meta])

    # ---------- speech ----------
    def _speech_transcribe(self, job, ctl, ab):
        path = job.params["file"]
        with self._open(path, 200 << 20) as fh:
            audio = fh.read()
        b = "marvinos" + uuid.uuid4().hex
        fname = "audio." + (re.sub(r"[^a-z0-9]", "", ext_of(path)) or "wav")
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"audio_file\"; filename=\"{fname}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + audio + f"\r\n--{b}--\r\n".encode()
        r = self.api.call("POST", "/whisper/asr", raw=body, content_type=f"multipart/form-data; boundary={b}",
                          query={"encode": "true", "task": "transcribe", "output": "txt"}, timeout=max(300, job.timeout))
        text = r.body.decode("utf-8", "replace").strip()
        if not text:
            raise BackendError(422, "No speech was found in that recording", retryable=False)
        return result({"text": text})

    def _voice_prefs(self):
        try:
            with open(os.path.join(self.cfg.home, ".config/marvinos/desktop.json"), encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _speech_synthesize(self, job, ctl, ab):
        prefs = self._voice_prefs()
        voice = job.params.get("voice") or job.context["settings"].get("voice") or str(prefs.get("voice_id") or "")
        body = {"model": "tts-1", "voice": voice}
        for k, pk in (("speed", "voice_speed"), ("pitch", "voice_pitch"), ("speaker", "voice_speaker")):
            if isinstance(prefs.get(pk), int) and (k != "speaker" or voice == prefs.get("voice_id")):
                body[k] = prefs[pk]
        clips = []
        for chunk in split_speech(job.params["text"]):
            ctl.check()
            clips.append(self.api.call("POST", "/tts/v1/audio/speech", {**body, "input": chunk}, timeout=150).body)
        audio, ext = join_audio(clips)
        path, meta = self._save(job, "audio", self._name(job, job.params["text"][:40], ext), audio, ab,
                                kind="audio", prompt=job.params["text"][:500], model=voice)
        return result({"file": path, "files": [path]}, [meta], voice)

    # ---------- generators ----------
    def _copy_generated(self, job, cat, d, ab, **meta):
        src = str(d.get("path") or "")
        if not src:
            raise BackendError(502, "The generator returned no file")
        ext = ext_of(src)
        if kind_of(src) != ("image" if cat == "images" else "audio"):
            raise BackendError(502, "The generator returned an unexpected kind of file", retryable=False)
        name = self._name(job, "", ext) if job.output_name else os.path.basename(src)
        with self._open(src, 512 << 20) as fh:
            return self._save(job, cat, name, fh, ab, **meta)

    def _image_generate(self, job, ctl, ab):
        a = job.params
        seed = a.get("seed", 0)
        d = self.api.post("/generate/image", {"prompt": a["prompt"], "seed": seed}, timeout=max(60, job.timeout))
        if not job.output_name:
            job.output_name = slug(a["prompt"][:50], "image")
        path, meta = self._copy_generated(job, "images", d, ab, kind="image", prompt=a["prompt"], seed=seed,
                                          model=str(d.get("model") or ""))
        return result({"file": path, "files": [path], "seed": seed}, [meta], meta["model"])

    def _music_generate(self, job, ctl, ab):
        a = job.params
        dur = a.get("duration") or job.context["settings"].get("music_duration", 30)
        d = self.api.post("/generate/music", {"caption": a["caption"], "lyrics": a.get("lyrics", ""), "duration": dur},
                          timeout=max(60, job.timeout))
        path, meta = self._copy_generated(job, "audio", d, ab, kind="music", prompt=a["caption"],
                                          model=str(d.get("model") or ""))
        return result({"file": path, "files": [path]}, [meta], meta["model"])

    # ---------- office ----------
    def _office_run(self, action, params):
        d = self.api.post("/office/run", {"action": action, "params": params, "wait_seconds": 60}, timeout=100)
        end = time.monotonic() + 180
        while d.get("status") in ("queued", "running") and time.monotonic() < end:
            time.sleep(self.poll)
            d = self.api.get(f"/office/jobs/{quote(str(d.get('job_id')), safe='')}")
        return _office_result(d)

    def _office(self, job, ctl):
        name = job.action.split(".", 1)[1]
        params = copy.deepcopy(job.params)
        p = self.store.get(job.project_id)
        if name not in ("inspect_document", "render_page"):
            folder = self._folder(job, "documents")
            self.files.check_space(p)
            with fs.open_dir(p.root, folder, create=True):
                pass
            params["output_dir"] = os.path.join(p.root, *folder)
            if job.output_name:
                params["output_name"] = fs.safe_filename(job.output_name)[:120]
        self._journal(job.key, state="running", external=name not in ("inspect_document", "render_page"))
        try:
            d = self.api.post("/office/run", {"action": name, "params": params, "wait_seconds": 0}, timeout=60)
        except BackendError:
            self.db.x("DELETE FROM jobs WHERE key=?", job.key)
            raise
        jid = str(d.get("job_id") or "")
        self._journal(job.key, state="running", external=True, office_job=jid)
        ctl.started(jid)
        return self._office_wait(job, jid, ctl, d)

    def _office_wait(self, job, jid, ctl, d=None):
        url = f"/office/jobs/{quote(jid, safe='')}"
        d = d or self.api.get(url)
        try:
            while d.get("status") in ("queued", "running"):
                if ctl.stopping:
                    raise Detached()
                ctl.sleep(self.poll)
                d = self.api.get(url)
        except (Cancelled, BackendError) as exc:
            if isinstance(exc, Cancelled) or exc.status == 504:
                try:
                    self.api.post(url + "/cancel", {}, timeout=15)
                except BackendError:
                    pass
                self.db.x("DELETE FROM jobs WHERE key=?", job.key)
            raise
        try:
            r = _office_result(d)
        except BackendError:
            self.db.x("DELETE FROM jobs WHERE key=?", job.key)
            raise
        name = job.action.split(".", 1)[1]
        warn = [str(w) for w in r.get("warnings") or []]
        if name == "inspect_document":
            return result({"text": inspect_text(r), "items": r.get("items") or []}, warnings=warn)
        src = str(r.get("output_path") or "")
        summary = str(r.get("summary") or "")
        if name == "render_page":
            path, meta = self._copy_generated(job, "images", {"path": src}, None, kind="image", prompt=summary)
        else:
            p = self.store.get(job.project_id)
            if not fs.within(os.path.normpath(src), p.root):
                raise BackendError(502, "Office saved the file outside the project", retryable=False)
            path, meta = src, {"path": src, "kind": "document", "prompt": summary, "params": job.params}
        return result({"file": path, "files": [path], "summary": summary}, [meta], warnings=warn)


def vision_text(d):
    text = strip_thinking(str((d.get("message") or {}).get("content") or ""))
    if not text:
        raise BackendError(502, "The vision model returned an empty reply")
    return text


def _office_result(d):
    if d.get("status") == "succeeded":
        return d.get("result") or {}
    if d.get("status") == "cancelled":
        raise BackendError(409, "The Office job was cancelled", retryable=False)
    if d.get("status") in ("queued", "running"):
        raise BackendError(504, "Office took too long")
    e = d.get("error") if isinstance(d.get("error"), dict) else {}
    raise BackendError(e["status"] if isinstance(e.get("status"), int) else 502,
                       str(e.get("detail") or "Office failed"))


def inspect_text(r):
    lines = []
    for it in r.get("items") or []:
        if not isinstance(it, dict):
            continue
        if it.get("title"):
            lines.append(f"## {it['title']}")
        for k in ("text", "notes"):
            v = it.get(k)
            if isinstance(v, list):
                v = "\n".join(map(str, v))
            if v:
                lines.append(str(v))
        if isinstance(it.get("values"), list):
            lines.append(" | ".join("" if v is None else str(v) for v in it["values"]))
        tables = [it.get("rows")] + [t.get("rows") if isinstance(t, dict) else t for t in it.get("tables") or []]
        for rows in tables:
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, list):
                    lines.append(" | ".join("" if v is None else str(v) for v in row))
    return "\n".join(lines)


def split_speech(text, size=TTS_CHUNK):
    text = re.sub(r"[#*_`>|]+", " ", text)
    out, cur = [], ""
    for piece in re.split(r"(?<=[.!?])\s+|\n+", text):
        piece = " ".join(piece.split())
        while len(piece) > size:
            cut = piece.rfind(" ", 0, size)
            cut = cut if cut > 0 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(piece[:cut])
            piece = piece[cut:].strip()
        if not piece:
            continue
        if cur and len(cur) + len(piece) + 1 > size:
            out.append(cur)
            cur = piece
        else:
            cur = f"{cur} {piece}".strip()
    if cur:
        out.append(cur)
    if not out:
        raise BackendError(400, "There is no text to read aloud", retryable=False)
    return out


def join_audio(clips):
    import io
    import wave
    if not clips or not clips[0]:
        raise BackendError(502, "Speech output returned no audio")
    if clips[0][:4] != b"RIFF":
        return b"".join(clips), "mp3"
    if len(clips) == 1:
        return clips[0], "wav"
    buf = io.BytesIO()
    try:
        with wave.open(buf, "wb") as out:
            for i, c in enumerate(clips):
                with wave.open(io.BytesIO(c)) as w:
                    if i == 0:
                        out.setparams(w.getparams())
                    out.writeframes(w.readframes(w.getnframes()))
    except (wave.Error, EOFError):
        raise BackendError(502, "Speech output returned unreadable audio") from None
    return buf.getvalue(), "wav"
