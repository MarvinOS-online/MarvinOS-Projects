import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest

from helpers import ROOT, Base
from marvinos_projects import cli, httpunix


class ApiTest(Base):
    serve = True

    def test_flow(self):
        self.assertTrue(self.c.get("/health")["ok"])
        self.assertEqual(os.stat(self.cfg.socket_path).st_mode & 0o777, 0o600)
        p = self.c.post("/items", {"name": "Alpha", "activate": True, "brief": "Hi"})
        self.assertEqual(self.c.get("/active")["project_id"], p["id"])
        self.assertEqual(self.c.get(f"/items/{p['id']}/context")["brief"], "Hi")
        self.err(400, self.c.post, "/items", {"name": "B", "uid": 0})
        self.err(404, self.c.get, "/items/p_0000000000000000")
        r = self.c.post(f"/items/{p['id']}/actions/image.generate", {"params": {"prompt": "mug"}})
        self.assertEqual(self.wait(r["id"])["state"], "succeeded")
        self.assertEqual(self.c.get(f"/items/{p['id']}/assets")["total"], 1)

    def test_header_and_content_type(self):
        r = httpunix.request(self.cfg.socket_path, "POST", "/projects/items", {"name": "A"})
        self.assertEqual(r.status, 403)
        r = httpunix.request(self.cfg.socket_path, "POST", "/projects/items", raw=b"{}", content_type="text/plain",
                            headers={"X-Projects-Request": "1"})
        self.assertEqual(r.status, 415)
        r = httpunix.request(self.cfg.socket_path, "GET", "/projects/items/..%2f..")
        self.assertEqual(r.status, 400)

    def test_content_safety(self):
        p = self.c.post("/items", {"name": "Alpha"})
        base = f"/items/{p['id']}"
        for name, mime in (("x.svg", "application/octet-stream"), ("x.html", "text/plain; charset=utf-8")):
            rec = self.c.post(base + "/files/upload", {"name": name, "content_base64": base64.b64encode(b"<script>").decode()})
            r = self.c.raw("GET", f"/projects{base}/files/content", query={"path": rec["path"]})
            self.assertEqual(r.headers["content-type"], mime)
            self.assertIn("sandbox", r.headers["content-security-policy"])
            r = self.c.raw("GET", f"/projects{base}/files/content", query={"path": rec["path"]},
                           headers={"Range": "bytes=1-3"})
            self.assertEqual((r.status, r.body), (206, b"scr"))

    def test_events_long_poll(self):
        seq = self.c.get("/events")["next"]
        self.c.post("/items", {"name": "Alpha"})
        self.assertEqual(self.c.get("/events", after=seq, wait=2)["events"][0]["type"], "project.created")

    def run_cli(self, *args):
        buf = io.StringIO()
        os.environ["MARVINOS_PROJECTS_SOCKET"] = self.cfg.socket_path
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = cli.main(list(args))
        finally:
            del os.environ["MARVINOS_PROJECTS_SOCKET"]
        return code, buf.getvalue()

    def test_cli(self):
        self.assertEqual(self.run_cli("create", "Alpha", "--use")[0], 0)
        code, text = self.run_cli("--json", "active")
        self.assertEqual(json.loads(text)["project"]["name"], "Alpha")
        code, text = self.run_cli("do", "image.generate", "prompt=a mug")
        self.assertEqual(code, 0, text)
        self.assertIn("Images/", text)
        self.assertEqual(self.run_cli("set", "web_policy=never")[0], 0)
        self.assertEqual(self.run_cli("show", "-p", "missing")[0], 1)
        for c in ("list", "show", "files", "assets", "actions", "runs", "status", "templates", "brief"):
            self.assertEqual(self.run_cli(c)[0], 0, c)


class ServiceTest(Base):
    def test_autostart_and_idle_exit(self):
        env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"), MARVINOS_PROJECTS_HOME=self.home,
                   MARVINOS_PROJECTS_SOCKET=self.cfg.socket_path, MARVINOS_PROJECTS_IDLE="1",
                   MARVINOS_FILE_API_SOCK=self.cfg.file_api_socket, MARVINOS_LOCAL_API_TOKEN_FILE=self.cfg.token_file)
        self.stop()
        r = subprocess.run([sys.executable, "-m", "marvinos_projects", "--json", "create", "Auto"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.until(lambda: not os.path.exists(self.cfg.socket_path))


if __name__ == "__main__":
    unittest.main()
