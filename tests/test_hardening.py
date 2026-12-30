import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

from helpers import ROOT, Base
from test_workflows import IMG, LLM, NOTE, WF, st, wf
from marvinos_projects import catalog, cli, db as dbmod, fs, httpunix, manifest as mf, util, workflow as W
from marvinos_projects.adapters.base import Control
from marvinos_projects.app import CHAT_MAY
from marvinos_projects.errors import BackendError
from marvinos_projects.files import extract_text
from marvinos_projects.server import Request

MANIFEST = ".marvinos-project/project.json"
ASSETS = ".marvinos-project/assets.jsonl"


class ParseTest(unittest.TestCase):
    def test_strict_json(self):
        for bad in ('{"a": NaN}', '{"a": 1e999}', '{"a": "\\ud800"}', '{"\\udc00": 1}', "[" * 100 + "]" * 100,
                    "[" * 100000, b"\xff"):
            with self.assertRaises(ValueError, msg=bad[:20]):
                util.loads_strict(bad)
        self.assertEqual(util.loads_strict('{"a": "\\ud83d\\ude00", "b": 1.5}'), {"a": "\U0001f600", "b": 1.5})
        util.dumps({"a": "\ud800"}).encode()

    def test_ids_and_numbers(self):
        self.assertFalse(mf.ID_RE.match("p_" + "a" * 16 + "\n"))
        with self.assertRaises(Exception):
            util.get_int({"a": "٣"}, "a")
        self.assertEqual(util.iso(1e20), "1970-01-01T00:00:00Z")

    def test_terminal_controls(self):
        self.assertEqual(cli.safe("a\x1b[2Jb\r\nc\u202e"), "a[2Jb\nc")

    def test_damaged_office_file(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("content.xml", "<a><p>" + "hello " * 500 + "</p></a>")
        raw = bytearray(buf.getvalue())
        raw[45:60] = b"\xff" * 15
        self.assertIsNone(extract_text(io.BytesIO(bytes(raw)), "x.odt", 100))

    def test_odd_registry_entries(self):
        self.assertIsNone(catalog.merge({"id": ["x"]}))
        self.assertTrue(catalog.merge({"id": "llm.generate", "available": True, "input_schema": "x"}))
        a = catalog.office_action({"name": "convert_document", "input_schema": {"properties": {
            "path": {"anyOf": [{"type": "string"}, {"type": "null"}]}, "output_path": {"type": "string"}}}})
        props = a["input_schema"]["properties"]
        self.assertNotIn("output_path", props)
        self.assertEqual(props["path"]["anyOf"][0]["format"], "project-file")

    def test_retry_after(self):
        api = httpunix.FileAPI("/nonexistent", "/nonexistent")
        api._headers = lambda: {}
        for val in ("nan", "inf", "-3"):
            with mock.patch.object(httpunix, "request", return_value=httpunix.Response(429, {"retry-after": val}, b"{}")):
                with self.assertRaises(BackendError) as cm:
                    api.get("/x")
            self.assertIsNone(cm.exception.retry_after)


class MigrationTest(Base):
    def test_chains_are_complete(self):
        self.assertEqual(sorted(mf.MIGRATIONS), list(range(1, mf.VERSION)))
        self.assertEqual(sorted(W.MIGRATIONS), list(range(W.VERSION)))

    def test_manifest_chain(self):
        p = self.project()
        chain = {**mf.MIGRATIONS, 2: lambda m: {**m, "schema_version": 3, "description": "upgraded"}}
        with mock.patch.object(mf, "VERSION", 3), mock.patch.object(mf, "MIGRATIONS", chain):
            self.assertEqual(mf.read(p.root)["description"], "upgraded")
        self.assertTrue(os.path.exists(os.path.join(p.root, ".marvinos-project/project.v2.json")))
        # The older code now refuses the newer manifest and leaves it alone.
        self.store.rescan()
        self.assertEqual(self.store.problems[0]["kind"], "unsupported")
        self.assertEqual(json.loads(self.read(p, MANIFEST))["schema_version"], 3)

    def test_workflow_chain(self):
        d = wf(NOTE)
        del d["version"]
        self.assertEqual(W.migrate(d)["version"], 1)
        self.assertIn("newer", W.check_shape({**d, "version": 9})[0]["message"])

    def test_database(self):
        path = os.path.join(self.tmp, "old", "state.db")
        with mock.patch.object(dbmod, "MIGRATIONS", dbmod.MIGRATIONS[:1]):
            old = dbmod.DB(path)
            old.put("k", 1)
            old.close()
        with mock.patch.object(dbmod, "MIGRATIONS", [*dbmod.MIGRATIONS[:1], "NOT SQL;"]):
            with self.assertRaises(SystemExit):
                dbmod.DB(path)
        new = dbmod.DB(path)
        self.assertEqual(new.get("k"), 1)
        self.assertEqual(new.one("PRAGMA user_version")[0], len(dbmod.MIGRATIONS))
        new.close()
        c = sqlite3.connect(path + ".v1")
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 1)
        c.close()
        with mock.patch.object(dbmod, "MIGRATIONS", dbmod.MIGRATIONS[:1]):
            with self.assertRaises(SystemExit):
                dbmod.DB(path)


class StorageTest(Base):
    def test_hostile_asset_records(self):
        p = self.project()
        self.put(p, "Notes/a.md")
        rows = [{"id": "a_1", "path": "Notes/a.md", "size": [1], "prompt": 5, "params": [], "sources": [{}],
                 "web_sources": [3, {"url": "javascript:x"}]},
                {"id": "a_2", "path": "Notes/gone.md", "size": {"x": 1}},
                {"id": "../x", "path": "Notes/a.md"}, {"id": "a_3", "path": "../out"}]
        self.put(p, ASSETS, "\n".join(map(json.dumps, rows)) + "\n")
        self.assertEqual(self.files.assets(p.id)["total"], 2)
        rec = self.files.asset(p.id, "a_1")
        self.assertEqual((rec["sources"], rec["web_sources"], rec["params"]), ([], [], {}))
        self.files.preview(p.id, "Notes/a.md")

    def test_hostile_manifest(self):
        p = self.project()
        m = json.loads(self.read(p, MANIFEST))
        m.update(revision=10**30, settings={"web_policy": "sometimes"}, template=7)
        self.put(p, MANIFEST, json.dumps(m))
        p = self.store.get(p.id)
        self.assertEqual((p.m["revision"], p.m["settings"]), (1, {"web_policy": "never"}))
        self.put(p, MANIFEST, json.dumps({**m, "description": "\ud800"}))
        self.store.rescan()
        self.assertEqual(self.store.problems[0]["kind"], "corrupt")

    def test_asset_log_links_and_pipes(self):
        p = self.project()
        outside = self.put(self.home, "outside.txt", "keep\n")
        log = os.path.join(p.root, ASSETS)
        os.link(outside, log)
        self.err(403, fs.append_line, p.root, ASSETS.split("/"), "{}")
        with open(outside) as fh:
            self.assertEqual(fh.read(), "keep\n")
        os.unlink(log)
        os.mkfifo(log)
        self.err(403, fs.append_line, p.root, ASSETS.split("/"), "{}")

    def test_swapped_parent_folder(self):
        os.makedirs(os.path.join(self.home, "Work/A"))
        p = self.store.adopt("~/Work/A")
        os.rename(os.path.join(self.home, "Work"), os.path.join(self.tmp, "Work"))
        os.symlink(os.path.join(self.tmp, "Work"), os.path.join(self.home, "Work"))
        self.err(403, fs.read_bytes, p.root, MANIFEST.split("/"), 10000)
        self.err(404, self.store.get, p.id)

    def test_odd_file_names(self):
        p = self.project()
        self.put(p, "Notes/back\\slash tides.md", "tides")
        self.put(p, "~tides.md", "tides")
        self.put(p, "Notes/tides.md", "tides")
        self.assertEqual(len(self.files.local_search(p, "tides")), 1)
        self.assertEqual([f["path"] for f in self.files.recent(p.id)["files"]], ["Notes/tides.md"])
        self.assertTrue(all(e["path"] for e in self.files.listing(p.id)["entries"]))

    def test_register_and_adopt_limits(self):
        p = self.project(brief="b")
        self.err(403, self.files.register, p.id, {"path": "PROJECT.md"})
        self.cfg.state_dir = os.path.join(self.home, "Data/state")
        os.makedirs(self.cfg.state_dir)
        self.err(403, self.store.adopt, "~/Data")

    def test_move_keeps_web_policy(self):
        top = self.project("Top", settings={"web_policy": "never"})
        kid = self.project("Kid", parent_id=top.id)
        kid = self.store.move(kid.id, None)
        self.assertEqual(self.store.settings(kid)["web_policy"], "never")

    def test_limits(self):
        p = self.project()
        self.cfg.limits.max_projects = 1
        self.err(409, self.project, "Two")
        self.cfg.limits.max_import = 3
        self.err(413, self.files.import_file, p.id, self.put(self.home, "big.txt", "12345"))
        self.cfg.limits.min_free_bytes = 2**62
        self.err(507, self.files.save_text, p.id, "note", "t", "x")

    def test_imports_are_indexed(self):
        p = self.project()
        self.files.save_text(p.id, "note", "Tides", "x")
        self.until(lambda: self.fake.indexed)
        self.assertFalse(self.fake.indexed[0]["generated"])


class ApiHardeningTest(Base):
    serve = True

    def raw(self, data):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(self.cfg.socket_path)
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            out = b""
            while chunk := s.recv(65536):
                out += chunk
        return int(out.split()[1])

    def post(self, body, length=None):
        head = (f"POST /projects/items HTTP/1.1\r\nX-Projects-Request: 1\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body) if length is None else length}\r\n\r\n").encode()
        return self.raw(head + body)

    def test_bad_requests(self):
        self.assertEqual(self.post(b"{}", "-1"), 400)
        self.assertEqual(self.post(b"{}", "+2"), 400)
        self.assertEqual(self.post(b"{}", "50"), 400)
        self.assertEqual(self.post(b"{}", str(10**9)), 413)
        self.assertEqual(self.post(b"[]"), 400)
        self.assertEqual(self.post(b'{"name": "A", "settings": {"x": 1e999}}'), 400)
        self.assertEqual(self.post(b'{"name": "A", "settings": ' + b"[" * 500 + b"]" * 500 + b"}"), 400)
        self.assertEqual(self.raw(b"GET /projects/items/%2e%2e/files HTTP/1.1\r\n\r\n"), 400)
        self.assertEqual(self.raw(b"GET /projects/items?" + b"a=1&" * 100 + b" HTTP/1.1\r\n\r\n"), 400)
        self.assertEqual(self.raw(b"DELETE /projects/health HTTP/1.1\r\n\r\n"), 405)

    def test_headers_and_ranges(self):
        self.assertEqual(self.c.raw("GET", "/projects/health").headers["x-content-type-options"], "nosniff")
        p = self.project()
        self.put(p, "a.txt")
        r = self.c.raw("GET", f"/projects/items/{p.id}/files/content", query={"path": "a.txt"},
                       headers={"Range": "bytes=" + "9" * 5000 + "-"})
        self.assertEqual(r.status, 200)

    def test_poll_limit(self):
        self.app.polls = threading.BoundedSemaphore(1)
        self.app.polls.acquire()
        self.err(429, self.c.get, "/events", after=0, wait=1)
        self.c.get("/events")

    def chat(self, method, path, body=None, uid=0):
        fn, args, _ = self.app.router.match(method, "/projects" + path)
        return fn(Request(method, path, {}, {"x-marvinos-projects-client": "chat"}, body or {}, uid), **args)

    def test_chat_allowlist(self):
        known = {(m, pat) for m, _, _, _, pat in self.app.router.routes}
        self.assertLessEqual(CHAT_MAY, known)
        p = self.project()
        base = f"/items/{p.id}"
        self.chat("PUT", "/active", {"project_id": p.id})
        self.chat("GET", base)
        self.err(403, self.chat, "POST", base + "/trash", {"confirm": "Alpha"})
        self.err(403, self.chat, "PATCH", base, {"settings": {"web_policy": "allow"}})
        self.err(403, self.chat, "PUT", base + "/brief", {"text": "x", "hash": "y"})
        self.err(403, self.chat, "POST", base + "/workflows/t/approve", {"hash": "y"})
        self.err(403, self.chat, "POST", base + "/triggers", {})
        self.err(403, self.chat, "POST", "/items", {"name": "B", "brief": "x"})
        self.app.workflows.save(p.id, "t", wf(NOTE))
        self.assertEqual(json.loads(self.chat("POST", base + "/runs", {"workflow_id": "t"}).raw)["origin"], "chat")
        # The header means nothing from an ordinary peer.
        self.chat("PATCH", base, {"description": "mine"}, uid=os.getuid() or 1000)


class WorkflowHardeningTest(WF):
    def test_structured_smuggling(self):
        src = st("s", "files.search", query="x")
        self.bad(wf(src, st("d", "office.create_document", title="T", sections="${steps.s.results}")), "write this out")
        self.bad(wf(LLM, st("d", "office.create_spreadsheet", sheets=[
            {"name": "S", "rows": [[{"formula": "${steps.b.text}"}]]}])), "fixed text")

    def test_expansion_limit(self):
        with self.assertRaises(W.RefError):
            W.evaluate("${inputs.a}" * 100, lambda _: "x" * 100000)

    def test_code_extension(self):
        self.err(400, self.rn.start_action, self.p.id, "code.generate", {"prompt": "x", "filename": "run.desktop"})

    def test_run_time_limit_caps_a_step(self):
        self.cfg.limits.max_run_seconds = 0.2
        self.fake.hold("image.generate")
        r = self.wait(self.go(wf(dict(IMG, on_failure="continue"), NOTE)))
        self.assertEqual(r["state"], "failed")
        self.assertIn("time limit", r["error"])

    def test_queue_and_history_limits(self):
        self.done(wf(NOTE))
        self.cfg.limits.max_history = 0
        self.done(wf(NOTE))
        self.assertEqual(len(self.rn.list()["runs"]), 1)
        self.cfg.limits.max_queued_runs = 0
        self.err(429, self.rn.start, self.p.id, "t")

    def test_step_limits(self):
        self.cfg.limits.max_steps = 2
        self.bad(wf(NOTE, LLM, IMG), "at most 2")

    def test_newer_run_record(self):
        rid = self.go(wf(st("r", "review", message="?")))
        self.parked(rid)
        self.crash(rid, lambda r: r.update(v=99))
        self.err(409, self.rn.review, rid, "r", "approve")
        self.assertEqual(self.rn.cancel(rid)["state"], "cancelled")


class InterimHardeningTest(Base):
    native = False

    def test_unexpected_generator_output(self):
        p = self.project()
        _, job = self.app.executor.build(p.id, "image.generate", {"prompt": "x"}, "k")
        secret = self.put(self.home, ".ssh/key", "secret")
        self.err(502, self.ad._copy_generated, job, "images", {"path": secret}, None)
        job.action = "journal"
        self.err(503, self.ad.execute, job, Control())


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is not installed")
class PackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="mp-pkg-"))
        env = dict(os.environ, MARVINOS_PROJECTS_OUT=cls.tmp, MARVINOS_PROJECTS_VERSION="2026.01.02.0304")
        subprocess.run([os.path.join(ROOT, "build.sh")], env=env, check=True, capture_output=True)
        cls.deb = os.path.join(cls.tmp, "marvinos-projects_2026.01.02.0304_all.deb")
        cls.root = os.path.join(cls.tmp, "root")
        subprocess.run(["dpkg-deb", "-R", cls.deb, cls.root], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def at(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def test_contents(self):
        for f in ("/usr/bin/marvinos-projects", "/usr/lib/marvinos-projects/marvinos_projects/cli.py",
                  "/usr/lib/marvinos-projects/marvinos_projects/data/workflow.schema.json",
                  "/usr/lib/marvinos-projects/ui/index.html",
                  "/usr/lib/systemd/user/sockets.target.wants/marvinos-projects.socket",
                  "/usr/lib/systemd/user/marvinos-projects.service",
                  "/usr/lib/systemd/user/default.target.wants/marvinos-projects-resume.service",
                  "/usr/share/applications/com.marvinos.Projects.desktop",
                  "/usr/share/icons/hicolor/scalable/apps/marvinos-projects.svg",
                  *(f"/usr/share/doc/marvinos-projects/{n}" for n in
                    ("LICENSE", "AS-IS.txt", "copyright", "THIRD-PARTY-LICENSES.md", "user-guide.md"))):
            self.assertTrue(os.path.isfile(self.at(f)), f)
        self.assertEqual(os.stat(self.at("/usr/bin/marvinos-projects")).st_mode & 0o777, 0o755)
        listing = subprocess.run(["dpkg-deb", "-c", self.deb], capture_output=True, text=True, check=True).stdout
        for bad in ("devfake", "__pycache__", "/tests/", "ui_check"):
            self.assertNotIn(bad, listing)
        self.assertTrue(all("root/root" in ln for ln in listing.splitlines()))

    def test_control(self):
        self.assertEqual(os.listdir(self.at("DEBIAN")), ["control"])  # no scripts that could touch user data
        with open(self.at("DEBIAN/control")) as fh:
            control = fh.read()
        self.assertIn("Package: marvinos-projects\n", control)
        self.assertIn("Depends: marvinos-desktop, python3", control)

    def test_installed_layout_runs(self):
        lib = self.at("/usr/lib/marvinos-projects")
        with open(self.at("/usr/bin/marvinos-projects")) as fh:
            code = fh.read().replace("/usr/lib/marvinos-projects", lib)
        exe = os.path.join(self.tmp, "exe")
        with open(exe, "w") as fh:
            fh.write(code)
        os.chmod(exe, 0o755)
        home = os.path.join(self.tmp, "home")
        os.makedirs(home, exist_ok=True)
        sock = os.path.join(self.tmp, "run", "s.sock")
        env = {"PATH": os.environ["PATH"], "HOME": home, "MARVINOS_PROJECTS_HOME": home,
               "MARVINOS_PROJECTS_SOCKET": sock, "MARVINOS_PROJECTS_IDLE": "1",
               "MARVINOS_FILE_API_SOCK": os.path.join(self.tmp, "none"),
               "MARVINOS_LOCAL_API_TOKEN_FILE": os.path.join(self.tmp, "none")}
        r = subprocess.run([exe, "--json", "create", "Packaged", "--template", "research"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.listdir(os.path.join(home, "Projects/Packaged/Workflows")))
        probe = f"import sys; sys.path.insert(0, {lib!r}); from marvinos_projects import desktop; print(desktop.ui_dir())"
        out = subprocess.run(["python3", "-I", "-c", probe], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), lib + "/ui")


if __name__ == "__main__":
    unittest.main()
