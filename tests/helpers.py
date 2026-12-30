import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (os.path.join(ROOT, "src"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from devfake.fake import FakeFileAPI  # noqa: E402
from marvinos_projects.adapters import detect  # noqa: E402
from marvinos_projects.app import App  # noqa: E402
from marvinos_projects.client import Client  # noqa: E402
from marvinos_projects.config import Config, Limits  # noqa: E402
from marvinos_projects.errors import ProjectsError  # noqa: E402
from marvinos_projects.server import UnixHTTPServer  # noqa: E402


def fast_limits(**kw):
    base = dict(gpu_backoff=0.01, gpu_backoff_max=0.05, max_gpu_wait=2, retry_scale=0.001, min_free_bytes=0)
    base.update(kw)
    return Limits(**base)


class Base(unittest.TestCase):
    native = True
    serve = False
    limits = {}

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="mp-"))
        self.home = os.path.join(self.tmp, "home")
        os.mkdir(self.home)
        tok = os.path.join(self.tmp, "token")
        with open(tok, "w") as fh:
            fh.write("fake-token\n")
        self.cfg = Config(home=self.home, state_dir=os.path.join(self.home, ".local/share/marvinos-projects"),
                          socket_path=os.path.join(self.tmp, "run", "p.sock"),
                          file_api_socket=os.path.join(self.tmp, "fa.sock"), token_file=tok, notify=False,
                          trigger_tick=0, limits=fast_limits(**self.limits))
        self.fake = FakeFileAPI(self.cfg.file_api_socket, self.home, lambda pid: self.app.store.context(pid),
                                native=self.native).start()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.fake.stop)
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.app = App(self.cfg)
        self.store, self.files = self.app.store, self.app.files
        ad = detect(self.cfg, self.store, self.files)
        for a in (ad, getattr(ad, "fallback", None)):
            if a is not None and hasattr(a, "poll"):
                a.poll = 0.01
        self.app.selector.fixed = self.ad = ad
        self.srv = None
        if self.serve:
            self.srv = UnixHTTPServer(self.cfg.socket_path, self.app.router)
            self.srv.start()
            self.c = Client(self.cfg, autostart=False)

    def stop(self):
        if self.app is None:
            return
        if self.srv:
            self.app.db.wake()
            self.srv.stop()
        self.app.close()
        self.app = None

    def restart(self):
        self.stop()
        self.start()

    def project(self, name="Alpha", **kw):
        return self.store.create(name, **kw)

    def put(self, p, rel, data="hello"):
        path = os.path.join(p.root if hasattr(p, "root") else p, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if isinstance(data, bytes) else "w") as fh:
            fh.write(data)
        return path

    def read(self, p, rel):
        with open(os.path.join(p.root, rel)) as fh:
            return fh.read()

    def err(self, status, fn, *a, **kw):
        with self.assertRaises(ProjectsError) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        return cm.exception

    def wait(self, rid, states=("succeeded", "failed", "cancelled", "interrupted"), timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            r = self.app.runner.get(rid)
            if r["state"] in states:
                return r
            time.sleep(0.01)
        self.fail(f"run stuck: {self.app.runner.get(rid)}")

    def until(self, fn, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if fn():
                return
            time.sleep(0.01)
        self.fail("condition not met")

    def act(self, p, aid, **params):
        kw = {k: params.pop(k) for k in ("web_confirmed", "consent", "subfolder", "name") if k in params}
        r = self.wait(self.app.runner.start_action(p.id, aid, params, **kw)["id"])
        return r

    def ok(self, p, aid, **params):
        r = self.act(p, aid, **params)
        self.assertEqual(r["state"], "succeeded", r.get("error"))
        return r["steps"][0]["outputs"]
