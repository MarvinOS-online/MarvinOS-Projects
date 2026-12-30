"""Development server: fake File API, the service, and a loopback web bridge.

    python3 devfake/devserver.py [--port 18765] [--legacy] [--dir .dev]

Development only. The shipped product opens no TCP port.
"""

import argparse
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), ROOT]

from devfake.fake import FakeFileAPI  # noqa: E402
from marvinos_projects import httpunix  # noqa: E402
from marvinos_projects.app import App  # noqa: E402
from marvinos_projects.config import Config  # noqa: E402
from marvinos_projects.server import UnixHTTPServer  # noqa: E402

UI = os.path.join(ROOT, "ui")
CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-ancestors 'self'; "
       "object-src 'none'; base-uri 'none'")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
         ".svg": "image/svg+xml", ".json": "application/json"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--dir", default=os.path.join(ROOT, ".dev"))
    ap.add_argument("--legacy", action="store_true")
    ap.add_argument("--delay", type=float, default=0.4)
    a = ap.parse_args()
    home = os.path.realpath(os.path.join(a.dir, "home"))
    os.makedirs(home, exist_ok=True)
    run = tempfile.mkdtemp(prefix="mp-dev-")
    tok = os.path.join(run, "token")
    with open(tok, "w") as fh:
        fh.write("fake-token")
    cfg = Config(home=home, state_dir=os.path.join(home, ".local/share/marvinos-projects"),
                 socket_path=os.path.join(run, "p.sock"), file_api_socket=os.path.join(run, "fa.sock"),
                 token_file=tok, notify=False, trigger_tick=3)
    cfg.limits.min_free_bytes = 0
    fake = FakeFileAPI(cfg.file_api_socket, home, lambda pid: app.store.context(pid),
                       native=not a.legacy, delay=a.delay).start()
    fake.unavailable["video.generate"] = "Video generation needs a GPU with compute capability 8.0"
    app = App(cfg)
    UnixHTTPServer(cfg.socket_path, app.router).start()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def reply(self, status, headers, body):
            self.send_response(status)
            for k, v in headers.items():
                if k.lower() not in ("content-length", "connection", "server", "date"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def handle_any(self):
            if self.headers.get("Host") not in (f"127.0.0.1:{a.port}", f"localhost:{a.port}"):
                return self.reply(403, {}, b"")
            path = self.path.split("?")[0]
            if path == "/":
                return self.reply(302, {"Location": "/projects/"}, b"")
            if path.startswith("/api/file-api/projects/"):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else None
                h = {k: self.headers[k] for k in ("X-Projects-Request", "Range") if self.headers.get(k)}
                r = httpunix.request(cfg.socket_path, self.command, self.path[len("/api/file-api"):], raw=raw,
                                     headers=h, content_type=self.headers.get("Content-Type", ""), timeout=120)
                return self.reply(r.status, r.headers, r.body)
            if path == "/projects/config.json":
                body = json.dumps({"api_base": "/api/file-api", "host": "web", "console_url": "/"}).encode()
                return self.reply(200, {"Content-Type": "application/json"}, body)
            name = path[len("/projects/"):] or "index.html"
            f = os.path.join(UI, os.path.basename(name))
            if path.startswith("/projects/") and os.path.isfile(f):
                with open(f, "rb") as fh:
                    return self.reply(200, {"Content-Type": TYPES.get(os.path.splitext(f)[1], "text/plain"),
                                            "Content-Security-Policy": CSP, "Cache-Control": "no-store"}, fh.read())
            self.reply(404, {}, b"not found")

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    print(f"http://127.0.0.1:{a.port}/projects/  socket={cfg.socket_path}", flush=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        app.close()


if __name__ == "__main__":
    main()
