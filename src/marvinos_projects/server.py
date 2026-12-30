"""Threaded HTTP server on a Unix socket."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import socket
import socketserver
import stat
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .errors import ProjectsError, invalid
from .util import dumps, loads_strict

log = logging.getLogger("marvinos_projects")


class Request:
    def __init__(self, method, path, query, headers, body, peer_uid):
        self.method, self.path, self.query, self.headers = method, path, query, headers
        self.body, self.peer_uid = body, peer_uid

    @property
    def via(self):
        return self.headers.get("x-marvinos-projects-via", "local") if self.peer_uid == 0 else "local"


class Reply:
    def __init__(self, data=None, status=200, headers=None, raw=None, file=None, length=0):
        self.status, self.headers = status, dict(headers or {})
        self.file, self.length = file, length
        if file is None:
            if raw is None:
                raw = dumps(data if data is not None else {}).encode("utf-8", "replace")
                self.headers.setdefault("Content-Type", "application/json")
            self.raw = raw
            self.length = len(raw)
        else:
            self.raw = None


def file_reply(fh, name, mime, inline, range_header=None, limit=None):
    size = os.fstat(fh.fileno()).st_size
    if limit and size > limit:
        fh.close()
        raise ProjectsError(413, "That file is too large to serve")
    headers = {"Content-Type": mime, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "no-store",
               "Cross-Origin-Resource-Policy": "same-origin",
               "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}"}
    start, end, status = 0, size - 1, 200
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (range_header or "").strip())
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        else:
            start = max(0, size - int(m.group(2)))
        if start > end or start >= size:
            fh.close()
            return Reply({"detail": "Range not satisfiable"}, 416, {"Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    fh.seek(start)
    return Reply(status=status, headers=headers, file=fh, length=max(0, end - start + 1))


class Router:
    def __init__(self):
        self.routes = []

    def add(self, method, pattern, fn, *, limit=None):
        rx = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")
        self.routes.append((method, rx, fn, limit))

    def route(self, method, pattern, **kw):
        def deco(fn):
            self.add(method, pattern, fn, **kw)
            return fn
        return deco

    def match(self, method, path):
        found = False
        for m, rx, fn, limit in self.routes:
            hit = rx.match(path)
            if hit:
                found = True
                if m == method:
                    return fn, {k: unquote(v) for k, v in hit.groupdict().items()}, limit
        if found:
            raise ProjectsError(405, "That method is not allowed here")
        raise ProjectsError(404, "Not found")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "marvinos-projects"
    sys_version = ""
    timeout = 120

    def log_message(self, fmt, *args):
        pass

    def address_string(self):
        return "local"

    def _send(self, reply: Reply):
        self.send_response(reply.status)
        for k, v in reply.headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(reply.length))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if reply.file is not None:
            with reply.file:
                left = reply.length
                while left > 0:
                    chunk = reply.file.read(min(left, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        elif self.command != "HEAD":
            self.wfile.write(reply.raw)

    def _handle(self):
        srv = self.server
        srv.enter()
        try:
            try:
                reply = srv.dispatch(self)
            except ProjectsError as exc:
                reply = Reply(exc.body(), exc.status)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                log.exception("request failed: %s %s", self.command, urlsplit(self.path).path)
                reply = Reply({"detail": "Something went wrong inside MarvinOS Projects", "code": "internal"}, 500)
            self._send(reply)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            srv.leave()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle


class UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64
    max_body = 2 << 20
    require_header = True
    raw_bodies = False

    def __init__(self, path, router, *, sock=None, max_body=None, allowed_uids=None):
        self.router = router
        self.path = path
        self.owned = sock is None
        self.allowed = allowed_uids if allowed_uids is not None else {os.getuid(), 0}
        if max_body:
            self.max_body = max_body
        self._n = 0
        self._mu = threading.Lock()
        self.last = time.monotonic()
        self.slots = threading.BoundedSemaphore(64)
        if sock is None:
            d = os.path.dirname(path)
            os.makedirs(d, mode=0o700, exist_ok=True)
            with contextlib.suppress(FileNotFoundError):
                if not stat.S_ISSOCK(os.lstat(path).st_mode):
                    raise SystemExit(f"{path} exists and is not a socket")
                os.unlink(path)
            old = os.umask(0o177)
            try:
                super().__init__(path, Handler)
            finally:
                os.umask(old)
            os.chmod(path, 0o600)
        else:
            super().__init__(path, Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = sock

    def enter(self):
        with self._mu:
            self._n += 1
            self.last = time.monotonic()

    def leave(self):
        with self._mu:
            self._n -= 1
            self.last = time.monotonic()

    def idle_for(self):
        with self._mu:
            return 0 if self._n else time.monotonic() - self.last

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass

    def dispatch(self, h):
        creds = h.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", creds)
        if uid not in self.allowed:
            raise ProjectsError(403, "This service belongs to another user")
        url = urlsplit(h.path)
        if "%2f" in url.path.lower() or "/../" in url.path + "/":
            raise invalid("Invalid path")
        fn, args, limit = self.router.match(h.command, url.path)
        headers = {k.lower(): v for k, v in h.headers.items()}
        if "transfer-encoding" in headers:
            raise invalid("Chunked request bodies are not supported")
        try:
            n = int(headers.get("content-length") or 0)
        except ValueError:
            raise invalid("Invalid Content-Length") from None
        if n < 0:
            raise invalid("Invalid Content-Length")
        if h.command != "GET" and self.require_header and headers.get("x-projects-request") != "1":
            raise ProjectsError(403, "Missing X-Projects-Request header")
        if n > (limit or self.max_body):
            raise ProjectsError(413, "The request is too large")
        raw = h.rfile.read(n) if n else b""
        ctype = headers.get("content-type", "").split(";")[0].strip().lower()
        body = {}
        if raw:
            if self.raw_bodies and ctype != "application/json":
                body = raw
            else:
                if ctype != "application/json":
                    raise ProjectsError(415, "Send the request as application/json")
                try:
                    body = loads_strict(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise invalid("The request body is not valid JSON") from None
                if not isinstance(body, dict):
                    raise invalid("The request body must be a JSON object")
        query = {k: v[-1] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        out = fn(Request(h.command, url.path, query, headers, body, uid), **args)
        return out if isinstance(out, Reply) else Reply(out)

    def start(self):
        t = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        return t

    def stop(self):
        self.shutdown()
        self.server_close()
        if self.owned:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.path)


def systemd_socket():
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1":
        for k in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(k, None)
        s = socket.socket(fileno=3)
        s.set_inheritable(False)
        return s
    return None
