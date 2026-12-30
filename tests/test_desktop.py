import json
import os
import re

from helpers import ROOT, Base
from marvinos_projects import desktop


class BridgeTests(Base):
    serve = True

    def setUp(self):
        super().setUp()
        self.opened = []
        self.b = desktop.Bridge(self.c, opener=self.opened.append)
        self.p = self.project()

    def op(self, op, **kw):
        return self.b.handle({"op": op, "project_id": self.p.id, **kw})

    def test_static_files(self):
        self.assertEqual(self.b.asset("/")[0], 200)
        self.assertEqual(self.b.asset("/app.js")[1], "text/javascript")
        for bad in ("/../README.md", "/..%2fx.js", "/.hidden.js", "/a/b.js", "/x.py", "/missing.js"):
            self.assertEqual(self.b.asset(bad)[0], 404, bad)

    def test_api(self):
        r = self.b.handle({"op": "api", "method": "GET", "path": "/projects/tree"})
        self.assertEqual(json.loads(r["body"])["tree"][0]["id"], self.p.id)
        r = self.b.handle({"op": "api", "method": "PUT", "path": "/projects/active",
                           "body": json.dumps({"project_id": self.p.id})})
        self.assertEqual(r["status"], 200)
        for path in ("/gpu/session", "/projects/../x", "http://example.com/projects/", "/projects/a b"):
            self.assertEqual(self.b.handle({"op": "api", "method": "GET", "path": path})["status"], 400)
        self.assertEqual(self.b.handle({"op": "api", "method": "TRACE", "path": "/projects/x"})["status"], 400)

    def test_content_only_media(self):
        f = self.ok(self.p, "image.generate", prompt="cat")["file"]
        self.put(self.p, "page.html", "<script>1</script>")
        base = f"marvinos-projects://app/files/projects/items/{self.p.id}/files/content?path="
        self.assertEqual(self.b.content(base + f)[:2], (200, "image/png"))
        self.assertEqual(self.b.content(base + "page.html")[0], 404)
        self.assertEqual(self.b.content("marvinos-projects://app/files/projects/tree")[0], 404)

    def test_open(self):
        doc = self.put(self.p, "Documents/a.pdf", b"%PDF")
        code = self.put(self.p, "Code/run.sh", "echo")
        exe = self.put(self.p, "Notes/x.txt")
        os.chmod(exe, 0o755)
        self.assertEqual(self.op("open-folder"), {})
        self.op("open-file", path="Documents/a.pdf")
        self.op("open-file", path="Code/run.sh")
        self.op("open-file", path="Notes/x.txt")
        self.assertEqual(self.opened, [self.p.root, doc, os.path.dirname(code), os.path.dirname(exe)])
        for bad in ("../x", "/etc/passwd", ".marvinos-project/project.json"):
            self.assertIn("error", self.op("open-file", path=bad))
        os.symlink("/etc/hostname", os.path.join(self.p.root, "link.txt"))
        self.assertIn("error", self.op("open-file", path="link.txt"))
        self.assertEqual(len(self.opened), 4)

    def test_open_shared(self):
        shared = self.put(self.p, "Shared/a.txt")
        self.put(self.p, "Notes/b.txt")
        kid = self.project("Kid", parent_id=self.p.id)
        call = lambda ref: self.b.handle({"op": "open-file", "project_id": kid.id, "path": ref})  # noqa: E731
        self.assertEqual(call(f"@shared/{self.p.id}/Shared/a.txt"), {})
        self.assertIn("error", call(f"@shared/{self.p.id}/Notes/b.txt"))
        self.assertIn("error", self.op("open-file", path=f"@shared/{kid.id}/Shared/a.txt"))
        self.assertEqual(self.opened, [shared])

    def test_export_never_overwrites(self):
        a = self.b.handle({"op": "export", "name": "../w", "workflow": {"a": 1}})["path"]
        b = self.b.handle({"op": "export", "name": "../w", "workflow": {"a": 1}})["path"]
        self.assertNotEqual(a, b)
        self.assertTrue(os.path.isfile(os.path.join(self.home, a[2:])))
        self.assertIn("error", self.b.handle({"op": "shell", "project_id": self.p.id}))

    def test_ui_is_self_contained(self):
        ui = os.path.join(ROOT, "ui")
        for n in os.listdir(ui):
            with open(os.path.join(ui, n)) as fh:
                s = fh.read()
            self.assertNotRegex(s, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function")
            self.assertNotRegex(s, r"(src|href)=[\"']https?:|url\(https?:|@import")
            self.assertNotIn("x-marvinos-token", s.lower())
            if n == "index.html":
                for ref in re.findall(r'(?:src|href)="([^"]+)"', s):
                    self.assertTrue(os.path.isfile(os.path.join(ui, ref)), ref)
