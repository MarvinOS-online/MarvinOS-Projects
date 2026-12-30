"""HTTP over Unix sockets."""

from __future__ import annotations

import http.client
import json
import math
import socket
from urllib.parse import urlencode

from .errors import BackendError


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=60):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.unix_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def error_detail(raw: bytes) -> str:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return raw.decode("utf-8", "replace")[:400].strip() or "Request failed"
    if isinstance(data, dict):
        d = data.get("detail") or data.get("error") or data.get("message") or "Request failed"
        if isinstance(d, list):
            d = "; ".join(f"{'.'.join(map(str, e.get('loc', [])[1:]))}: {e.get('msg', '')}" if isinstance(e, dict)
                          else str(e) for e in d)
        elif isinstance(d, dict):
            d = d.get("message") or d.get("detail") or json.dumps(d)
        return str(d)[:600]
    return str(data)[:400]


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        if not self.body.strip():
            return {}
        try:
            return json.loads(self.body)
        except (ValueError, RecursionError):
            raise BackendError(502, "The service returned an unreadable reply") from None


def request(sock, method, path, body=None, *, query=None, headers=None, timeout=60, raw=None,
            content_type="application/json", limit=256 << 20, on_open=None) -> Response:
    if query:
        path += "?" + urlencode({k: v for k, v in query.items() if v is not None})
    hdrs = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
    if data is not None:
        hdrs["Content-Type"] = content_type
    conn = UnixConnection(sock, timeout)
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise BackendError(503, f"Cannot connect to the service ({exc.strerror or exc})") from None
        if on_open:
            on_open(conn)
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            payload = resp.read(limit + 1)
        except (TimeoutError, socket.timeout):
            raise BackendError(504, "The service did not answer in time", unknown=True) from None
        except (OSError, http.client.HTTPException, AttributeError, ValueError) as exc:
            raise BackendError(502, f"The connection to the service broke ({exc.__class__.__name__})",
                               unknown=True) from None
        if len(payload) > limit:
            raise BackendError(502, "The reply from the service was too large", retryable=False)
        return Response(resp.status, {k.lower(): v for k, v in resp.getheaders()}, payload)
    finally:
        conn.close()


class FileAPI:
    """Authenticated client for File API. The token is read at runtime and never stored."""

    def __init__(self, sock, token_file):
        self.sock, self.token_file = sock, token_file

    def _headers(self):
        try:
            with open(self.token_file, encoding="utf-8") as fh:
                token = "".join(fh.read(4096).split())
        except (OSError, ValueError):
            raise BackendError(503, "This account cannot reach MarvinOS File API. Log in to the desktop once, "
                                    "or ask an administrator for access") from None
        return {"x-marvinos-token": token}

    def call(self, method, path, body=None, **kw) -> Response:
        resp = request(self.sock, method, path, body, headers=self._headers(), **kw)
        if resp.status >= 400:
            retry = None
            try:
                retry = float(resp.headers.get("retry-after", ""))
            except ValueError:
                try:
                    retry = float(json.loads(resp.body).get("retry_after"))
                except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                    pass
            if retry is not None and not (math.isfinite(retry) and retry >= 0):
                retry = None
            raise BackendError(resp.status, error_detail(resp.body), retry_after=retry)
        return resp

    def json(self, method, path, body=None, **kw):
        data = self.call(method, path, body, **kw).json()
        if not isinstance(data, dict):
            raise BackendError(502, "File API returned an unexpected reply")
        return data

    def get(self, path, timeout=20, **query):
        return self.json("GET", path, query=query or None, timeout=timeout)

    def post(self, path, body=None, timeout=60, **kw):
        return self.json("POST", path, {} if body is None else body, timeout=timeout, **kw)
