"""A fake File API for development and tests. Never packaged.

Serves the proposed /actions contract and the legacy routes the interim
adapter uses. Results are fast and deterministic.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import struct
import threading
import time
import wave
import zipfile
import zlib
from xml.sax.saxutils import escape

from marvinos_projects import catalog, fs, schema
from marvinos_projects.adapters.base import parse_list
from marvinos_projects.errors import ProjectsError
from marvinos_projects.files import extract_text, kind_of, sources_markdown
from marvinos_projects.server import Reply, Router, UnixHTTPServer
from marvinos_projects.util import slug

HERE = os.path.dirname(os.path.abspath(__file__))
FEATURES = ["forwarding", "chat", "search", "brief", "output_routing", "web_policy", "save", "actions",
            "batches", "indexing", "intents", "ui"]
JOB_FIELDS = {"project_id", "params", "idempotency_key", "output_subfolder", "output_name", "priority",
              "on_busy", "batch", "consent", "web_confirmed", "origin"}
FIXED_TIME = "2026-01-01T00:00:00Z"


def png(seed_text, size=64):
    h = hashlib.sha256(seed_text.encode()).digest()
    rows = b"".join(b"\x00" + bytes((h[0] + x * 2) % 256 if c == 0 else (h[1] + y * 2) % 256 if c == 1 else h[2]
                                    for x in range(size) for c in range(3)) for y in range(size))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def wav(seconds=0.2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buf.getvalue()


def odt(text, ext="odt"):
    buf = io.BytesIO()
    body = "".join(f"<text:p>{escape(line)}</text:p>" for line in text.splitlines() if line.strip())
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        member = {"docx": "word/document.xml", "pptx": "ppt/slides/slide1.xml",
                  "xlsx": "xl/sharedStrings.xml"}.get(ext, "content.xml")
        z.writestr(zipfile.ZipInfo(member),
                   f'<office:document-content xmlns:office="urn:o" xmlns:text="urn:t">{body}</office:document-content>')
    return buf.getvalue()


def sanitize(text):
    keep, removed = [], []
    for line in text.split("\n"):
        (removed if re.search(r"ignore (all )?(previous|prior) instructions", line, re.I) else keep).append(line)
    return "\n".join(keep), removed


def fake_llm(prompt, material="", listing=False, n=5):
    if listing:
        return "\n".join(f"- Idea {i + 1} for {prompt[:40]}" for i in range(min(n, 3)))
    tail = f"\n\nBased on: {' '.join(material.split())[:300]}" if material else ""
    return f"## Overview\n- First point about {prompt[:60]}\n- Second point\n\n## Details\nA short paragraph.{tail}"


def fake_draft(text):
    topic = " ".join(text.split(":", 1)[-1].split())[:60] or "topic"
    return "```json\n" + json.dumps({
        "name": "Drafted workflow", "description": topic,
        "inputs": {"topic": {"type": "string", "title": "Topic"}},
        "steps": [{"id": "write", "title": "Write about it", "action": "llm.generate",
                   "params": {"prompt": "Write a short piece about ${inputs.topic}."}},
                  {"id": "save", "title": "Save it", "action": "note",
                   "params": {"title": "${inputs.topic}", "text": "${steps.write.text}"}}]}) + "\n```"


def office_text(params):
    out = [params.get("title", "")]

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in ("heading", "title", "text") and isinstance(x, str):
                    out.append(x)
                elif k in ("items", "bullets") and isinstance(x, list):
                    out.extend(map(str, x))
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk({k: v for k, v in params.items() if k != "title"})
    return "\n".join(out) or "Fake document"


class FakeFileAPI:
    def __init__(self, sock, home, context=None, *, native=True, delay=0.0):
        self.sock, self.home, self.context, self.native, self.delay = sock, home, context, native, delay
        self.jobs, self.keys, self.events, self.calls = {}, {}, [], []
        self.failures = {}       # action -> list of (status, detail)
        self.unavailable = {}    # action -> reason
        self.gates = {}          # action -> threading.Event to hold jobs
        self.outputs = {}        # action -> callable(params) -> output override
        self.chat_replies = []   # queued /llm/chat replies
        self.web_text = "Tides are caused by the moon.\nHigh tide comes twice a day."
        self.transcript = "Welcome everyone. We agreed to ship on Friday."
        self.gpu_owner = ""
        self.indexed, self.batches, self.launched, self.sessions = [], [], [], {}
        self.legacy_fail = {}    # path prefix -> status
        self.cond = threading.Condition()
        self.n = 0
        with open(os.path.join(HERE, "office_actions.json")) as fh:
            self.office = json.load(fh)["actions"]
        self.router = Router()
        self._legacy()
        if native:
            self._native()
        self.server = UnixHTTPServer(sock, self.router, max_body=64 << 20)
        self.server.require_header = False
        self.server.raw_bodies = True

    def start(self):
        self.server.start()
        return self

    def stop(self):
        for g in self.gates.values():
            g.set()
        self.server.stop()

    def fail(self, action, status=502, detail="Injected failure", times=1):
        self.failures.setdefault(action, []).extend([(status, detail)] * times)

    def hold(self, action):
        self.gates[action] = threading.Event()
        return self.gates[action]

    def called(self, prefix):
        return [c for c in self.calls if c[1].startswith(prefix)]

    def _route(self, method, path):
        def deco(fn):
            def wrapped(req, **kw):
                if req.headers.get("x-marvinos-token") != "fake-token":
                    raise ProjectsError(401, "bad token")
                self.calls.append((method, req.path, req.body, req.query))
                for pre, status in self.legacy_fail.items():
                    if req.path.startswith(pre):
                        raise ProjectsError(status, f"Injected failure on {pre}")
                return fn(req, **kw)
            self.router.add(method, path, wrapped)
            return fn
        return deco

    def _write(self, folder, name, data):
        os.makedirs(folder, exist_ok=True)
        final, sha, size = fs.publish(folder, [], name, data)
        return os.path.join(folder, final), sha, size

    def _search(self, q, roots, excl=(), limit=10):
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
        hits = []
        for r in roots:
            if not os.path.isdir(r):
                continue
            for parts, _ in fs.walk(r):
                path = os.path.join(r, *parts)
                if any(fs.within(path, e) for e in excl) or parts[0] in ("Workflows", "PROJECT.md"):
                    continue
                with open(path, "rb") as fh:
                    text = extract_text(fh, path, 5000) or ""
                hay = (path[len(r):] + " " + text).lower()
                if any(w in hay for w in words):
                    hits.append((path, text[:100]))
        return hits[:limit]

    def _read(self, path, limit=12000):
        with open(path, "rb") as fh:
            return (extract_text(fh, path, limit) or "")[:limit]

    # ---------------- native contract ----------------
    def registry(self):
        acts = [copy.deepcopy(a) for a in catalog.ACTIONS.values()]
        acts += [catalog.office_action(o) for o in self.office]
        for a in acts:
            if a["id"] in self.unavailable:
                a.update(available=False, reason=self.unavailable[a["id"]])
        return {a["id"]: a for a in acts}

    def _event(self, job, status):
        with self.cond:
            job["status"] = status
            self.events.append({"seq": len(self.events) + 1, "job_id": job["job_id"], "status": status})
            self.cond.notify_all()

    def _native(self):
        R = self._route

        @R("GET", "/projects/capabilities")
        def caps(req):
            return {"contract_version": 1, "service_installed": True, "features": FEATURES}

        @R("GET", "/actions")
        def actions(req):
            return {"contract_version": 1, "actions": list(self.registry().values())}

        @R("POST", "/actions/{aid}/jobs")
        def submit(req, aid):
            b = req.body
            extra = set(b) - JOB_FIELDS
            if extra:
                raise ProjectsError(400, f"Unknown field: {', '.join(sorted(extra))}")
            spec = self.registry().get(aid)
            if not spec:
                raise ProjectsError(404, "Unknown action")
            key = b.get("idempotency_key")
            if not isinstance(key, str) or not key or len(key) > 200:
                raise ProjectsError(400, "idempotency_key is required")
            params = b.get("params") or {}
            fp = json.dumps([aid, b.get("project_id"), params], sort_keys=True)
            with self.cond:
                if key in self.keys:
                    job = self.jobs[self.keys[key]]
                    if job["_fp"] != fp:
                        raise ProjectsError(409, "idempotency_key was used for a different job")
                    return self._public(job)
            try:
                ctx = self.context(b.get("project_id"))
            except Exception:
                raise ProjectsError(404, "Unknown project") from None
            if not spec["available"]:
                raise ProjectsError(503, spec["reason"])
            errs = schema.validate(params, spec["input_schema"])
            if errs:
                raise ProjectsError(400, schema.describe(errs))

            def check(path, _):
                real = os.path.realpath(path)
                if not any(fs.within(real, r) for r in ctx["read_roots"]):
                    raise ProjectsError(403, "Path is outside the project")
                if not os.path.isfile(real):
                    raise ProjectsError(404, "File not found")
                return real
            schema.map_files(params, spec["input_schema"], check)
            fs.split_rel(b.get("output_subfolder") or "", allow_empty=True)
            pol = ctx["settings"]["web_policy"]
            if spec["uses_network"] and (pol == "never" or (pol == "ask" and not b.get("web_confirmed"))):
                raise ProjectsError(403, "Web access is not allowed")
            if spec["requires_consent"] and not b.get("consent"):
                raise ProjectsError(403, "Consent required")
            fails = self.failures.get(aid) or []
            if (self.gpu_owner and spec["uses_gpu"]) or (fails and fails[0][0] == 429):
                if b.get("on_busy") == "reject":
                    if fails and fails[0][0] == 429:
                        fails.pop(0)
                    return Reply({"detail": "GPU busy", "retry_after": 0.01}, 429)
            with self.cond:
                self.n += 1
                jid = f"j_{self.n}"
                job = {"job_id": jid, "action": aid, "project_id": ctx["id"], "idempotency_key": key,
                       "status": "queued", "progress": "", "created": time.time(), "started": None,
                       "finished": None, "result": None, "error": None, "_fp": fp}
                self.jobs[jid] = job
                self.keys[key] = jid
            self._event(job, "queued")
            threading.Thread(target=self._work, args=(job, spec, b, ctx), daemon=True).start()
            return Reply(self._public(job), 202)

        @R("GET", "/actions/jobs")
        def lookup(req):
            jid = self.keys.get(req.query.get("idempotency_key"))
            return {"jobs": [self._public(self.jobs[jid])] if jid else []}

        @R("GET", "/actions/jobs/{jid}")
        def status(req, jid):
            job = self.jobs.get(jid)
            if not job:
                raise ProjectsError(404, "Unknown job")
            wait = min(float(req.query.get("wait_seconds") or 0), 60)
            with self.cond:
                st = job["status"]
                if st in ("queued", "running", "waiting_gpu") and wait:
                    self.cond.wait_for(lambda: job["status"] != st, min(wait, 0.2))
            return self._public(job)

        @R("POST", "/actions/jobs/{jid}/cancel")
        def cancel(req, jid):
            job = self.jobs.get(jid)
            if not job:
                raise ProjectsError(404, "Unknown job")
            with self.cond:
                if job["status"] not in ("queued", "running", "waiting_gpu"):
                    raise ProjectsError(409, "Job already finished")
                job["finished"] = time.time()
                self._event(job, "cancelled")
            return self._public(job)

        @R("GET", "/actions/events")
        def events(req):
            after = int(req.query.get("after") or 0)
            evs = [e for e in self.events if e["seq"] > after]
            return {"events": evs, "next": evs[-1]["seq"] if evs else after}

        @R("POST", "/actions/batches/{batch}/end")
        def end(req, batch):
            self.batches.append(batch)
            return {"ok": True}

        @R("POST", "/actions/index")
        def index(req):
            self.indexed += req.body.get("files", [])
            return Reply({"queued": len(req.body.get("files", []))}, 202)

    @staticmethod
    def _public(job):
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def _work(self, job, spec, b, ctx):
        aid = job["action"]
        with self.cond:
            if job["status"] == "cancelled":
                return
            job["started"] = time.time()
            self._event(job, "running")
        gate = self.gates.get(aid)
        end = time.monotonic() + self.delay
        while (gate and not gate.is_set()) or time.monotonic() < end:
            if job["status"] == "cancelled":
                return
            time.sleep(0.01)
        with self.cond:
            if job["status"] != "running":
                return
            fails = self.failures.get(aid)
            try:
                if fails:
                    s, d = fails.pop(0)
                    raise ProjectsError(s, d)
                job["result"] = self._produce(spec, b, ctx)
                job["finished"] = time.time()
                self._event(job, "succeeded")
            except ProjectsError as exc:
                job["error"] = {"status": exc.status, "detail": exc.detail, "retryable": exc.status >= 500}
                job["finished"] = time.time()
                self._event(job, "failed")

    def _produce(self, spec, b, ctx):
        aid, a = spec["id"], b.get("params") or {}
        files = []
        prompt = a.get("prompt") or a.get("caption") or a.get("query") or a.get("title") or a.get("text", "")[:80]

        def save(ext, data, kind=None, name=None, **meta):
            folder = os.path.join(ctx["output_dirs"][spec["category"]], b.get("output_subfolder") or "")
            fname = name or f"{b.get('output_name') or slug(prompt[:40])}.{ext}"
            path, sha, size = self._write(folder, fname, data)
            files.append({"path": path, "kind": kind or kind_of(path), "sha256": sha, "size": size,
                          "prompt": prompt, "params": a, "model": "fake-model", "seed": a.get("seed"),
                          "sources": [], "web_sources": [], **meta})
            return {"file": path, "files": [path]}

        if aid in self.outputs:
            out = self.outputs[aid](a)
        elif aid == "files.search":
            hits = self._search(a["query"], ctx["search_roots"], ctx["exclude_roots"], a.get("limit", 10))
            out = {"files": [h[0] for h in hits], "count": len(hits),
                   "results": [{"file": h[0], "title": os.path.basename(h[0]), "snippet": h[1]} for h in hits]}
        elif aid == "files.read":
            out = {"text": self._read(a["file"], a.get("max_chars", 12000)), "truncated": False}
        elif aid == "files.ask":
            hits = self._search(a["question"], ctx["search_roots"], ctx["exclude_roots"], a.get("limit", 6))
            out = {"text": f"Answer from {len(hits)} file(s): {a['question']}", "files": [h[0] for h in hits]}
        elif aid == "llm.generate":
            lst = a.get("output") == "list"
            text = fake_llm(a["prompt"], a.get("context", ""), lst, a.get("max_items", 5))
            out = {"text": text, "items": parse_list(text, 20) if lst else []}
        elif aid == "llm.deep_think":
            out = {"text": f"Deep answer: {a['prompt']}"}
        elif aid == "vision.describe":
            out = {"text": f"An image named {os.path.basename(a['file'])}."}
        elif aid == "web.research":
            src = [{"url": "https://example.org/page", "title": "Example page", "source_name": "Example",
                    "source_tier": "primary", "source_kind": "reference", "retrieved_at": FIXED_TIME}]
            out = {"text": self.web_text, "sources": src,
                   **save("md", f"# {a['query']}\n\n{self.web_text}{sources_markdown(src)}", "research", web_sources=src)}
        elif aid == "text.sanitize":
            text, rem = sanitize(a["text"])
            out = {"text": text, "removed_count": len(rem)}
        elif aid == "speech.transcribe":
            out = {"text": self.transcript}
        elif aid == "speech.synthesize":
            out = save("wav", wav())
        elif aid.startswith("image."):
            out = {**save("png", png(f"{prompt}{a.get('seed')}")), "seed": a.get("seed", 0)}
        elif aid.startswith("music."):
            out = save("wav", wav(), "music")
        elif aid == "video.generate":
            out = {**save("mp4", b"\x00\x00\x00\x18ftypmp42fake"), "seed": a.get("seed", 0)}
        elif aid == "code.generate":
            src = "print('hello')\n"
            out = {**save("py", src, "code", name=a.get("filename") or "generated.py"), "text": src}
        elif aid == "code.session":
            out = {**save("py", "print('session')\n", "code"), "text": "Done."}
        elif aid == "vision.find_people":
            out = {"files": [], "results": [], "count": 0}
        elif aid == "office.inspect_document":
            text = self._read(a["path"])
            out = {"text": text, "items": [{"type": "paragraph", "text": text}]}
        elif aid == "office.render_page":
            out = {**save("png", png(a["path"])), "summary": "Rendered page 1."}
        else:
            ext = a.get("format") or {"create_spreadsheet": "ods", "create_presentation": "odp"}.get(aid[7:], "odt")
            out = {**save(ext, odt(office_text(a), ext), "document"), "summary": f"Ran {aid[7:]}."}
        return {"output": out, "files": files, "model": "fake-model", "warnings": []}

    # ---------------- legacy routes ----------------
    def _legacy(self):
        R = self._route
        ok = lambda req: {"ok": True}  # noqa: E731
        for p in ("/web/health", "/sanitize/health", "/office/health"):
            R("GET", p)(ok)
        R("GET", "/whisper/health")(lambda req: {"status": "ok"})
        R("GET", "/llm/health")(lambda req: {"ok": True, "role": req.query.get("role"), "model": "fake:7b"})
        R("GET", "/gpu/session")(lambda req: {"ok": True, "active": bool(self.gpu_owner), "owner": self.gpu_owner})
        R("GET", "/generate/health")(lambda req: {"ok": True, "image": {"ok": "image.generate" not in self.unavailable,
                                                                        "detail": self.unavailable.get("image.generate", "")},
                                                  "music": {"ok": True, "detail": ""}, "code": {"ok": True}})
        R("GET", "/tts/v1/voices")(lambda req: {"voices": [{"id": "fake-voice", "label": "Fake voice", "available": True}],
                                                "default": "fake-voice"})
        R("GET", "/chat/tools")(lambda req: {"chat_models": [{"name": "fake:7b", "label": "fake:7b"}],
                                             "default_chat_model": "fake:7b", "available": True})
        R("GET", "/office/actions")(lambda req: {"actions": self.office})

        def gate(aid):
            g = self.gates.get(aid)
            if g:
                g.wait(30)
            fails = self.failures.get(aid)
            if fails:
                raise ProjectsError(*fails.pop(0))

        @R("POST", "/llm/chat")
        def chat(req):
            gate("llm.generate")
            msgs = req.body["messages"]
            if self.chat_replies:
                text = self.chat_replies.pop(0)
            elif "You design workflows" in msgs[0]["content"]:
                text = fake_draft(msgs[-1]["content"])
            elif "fenced code block" in msgs[0]["content"]:
                text = "```python\nprint('hello')\n```"
            else:
                text = fake_llm(msgs[-1]["content"][-80:], "", "bulleted list" in msgs[0]["content"])
            return {"model": "fake:7b", "message": {"role": "assistant", "content": text}, "done": True}

        R("POST", "/llm/look")(lambda req: (_ for _ in ()).throw(ProjectsError(404, "File not found")))
        R("POST", "/llm/vision")(lambda req: {"model": "fake-vision", "message": {"content": "A picture."}})

        @R("POST", "/sanitize")
        def san(req):
            text, rem = sanitize(req.body["text"])
            return {"ok": True, "text": text, "removed": rem, "removed_count": len(rem)}

        @R("POST", "/web/research")
        def web(req):
            return {"ok": True, "results": [{"url": "https://example.org/page", "title": "Example", "snippet": "s"}],
                    "pages": [{"url": "https://example.org/page", "title": "Example", "visible_text": self.web_text,
                               "markdown": "hidden", "source_name": "Example", "source_tier": "primary",
                               "retrieved_at": FIXED_TIME}]}

        @R("GET", "/search")
        def search(req):
            root = req.query.get("restrict_path") or self.home
            hits = self._search(req.query["q"], [root], limit=int(req.query.get("limit", 20)))
            return {"results": [{"id": i, "path": h[0], "host_path": h[0], "filename": os.path.basename(h[0]),
                                 "snippet": h[1]} for i, h in enumerate(hits)]}

        R("GET", "/files/by-path")(lambda req: (_ for _ in ()).throw(ProjectsError(404, "Not found")))
        R("POST", "/whisper/asr")(lambda req: Reply(raw=self.transcript.encode(), headers={"Content-Type": "text/plain"}))
        R("POST", "/tts/v1/audio/speech")(lambda req: Reply(raw=wav(), headers={"Content-Type": "audio/wav"}))

        @R("POST", "/generate/image")
        def image(req):
            gate("image.generate")
            path, _, _ = self._write(os.path.join(self.home, "Pictures/MarvinOS"), "out.png", png(req.body["prompt"]))
            return {"path": path, "name": "out.png", "kind": "image", "prompt": req.body["prompt"]}

        @R("POST", "/generate/music")
        def music(req):
            gate("music.generate")
            path, _, _ = self._write(os.path.join(self.home, "Music/MarvinOS"), "Song.wav", wav())
            return {"path": path, "name": "Song.wav", "kind": "music", "duration": req.body["duration"]}

        @R("POST", "/office/run")
        def office(req):
            name, a = req.body["action"], req.body["params"]
            self.n += 1
            jid = f"o{self.n}"
            if name == "inspect_document":
                res = {"items": [{"type": "paragraph", "text": self._read(a["path"]) or "pdf text"}], "warnings": []}
            elif name == "render_page":
                path, _, _ = self._write(os.path.join(self.home, ".cache/marvinos-office/previews"), "p1.png", png("p"))
                res = {"output_path": path, "summary": "Rendered.", "warnings": []}
            else:
                path, _, _ = self._write(a["output_dir"], f"{a.get('output_name') or slug(a.get('title', 'doc'))}."
                                         f"{a.get('format', 'odt')}", odt(office_text(a), a.get("format", "odt")))
                res = {"output_path": path, "summary": "Created.", "warnings": []}
            self.jobs[jid] = {"job_id": jid, "action": name, "status": "succeeded", "result": res}
            return Reply({"job_id": jid, "action": name, "status": "queued"}, 202)

        @R("GET", "/office/jobs/{jid}")
        def ojob(req, jid):
            if jid not in self.jobs:
                raise ProjectsError(404, "Office job not found")
            return self.jobs[jid]

        R("POST", "/office/jobs/{jid}/cancel")(lambda req, jid: {"status": "cancelled"})

        @R("POST", "/chat/launch")
        def launch(req):
            self.launched.append(req.body)
            return {"status": "launched", "command": "marvinos-chat"}

        @R("POST", "/chat/sessions")
        def session(req):
            sid = f"s{len(self.sessions) + 1}"
            self.sessions[sid] = req.body
            return {"id": sid}

        R("POST", "/chat/sessions/{sid}/tools")(lambda req, sid: {"deep_thinking": True})
        R("POST", "/chat/sessions/{sid}/deep-thinking")(
            lambda req, sid: {"answer": self.chat_replies.pop(0) if self.chat_replies else fake_draft(req.body["prompt"])
                              if "You design workflows" in req.body["prompt"] else "Deep answer"})
        R("DELETE", "/chat/sessions/{sid}")(lambda req, sid: {"ok": bool(self.sessions.pop(sid, None) is not None)})
