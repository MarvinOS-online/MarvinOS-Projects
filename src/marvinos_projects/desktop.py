"""Desktop window: the shared web interface in GTK with WebKitGTK.

The page is served from a private URI scheme answered inside this process.
API calls travel over a script message handler to the user's Unix socket.
No TCP port is opened and the page never sees a token.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit

from . import fs, manifest as mf
from .client import Client
from .errors import ProjectsError, invalid
from .files import INLINE, ext_of, kind_of

SCHEME = "marvinos-projects"
ORIGIN = f"{SCHEME}://app"
APP_ID = "com.marvinos.Projects"
CSP = ("default-src 'self' marvinos-projects:; img-src 'self' marvinos-projects: blob: data:; "
       "media-src 'self' marvinos-projects: blob:; object-src 'none'; base-uri 'none'; form-action 'none'")
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
API_PATH = re.compile(r"/projects/[A-Za-z0-9_./%~-]*(\?[^\s#]*)?")
CONTENT = re.compile(r"/files(/projects/items/p_[0-9a-f]{16}/files/content)")
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# Files the host will hand to the desktop's default application.
OPENABLE = set(INLINE) | {"odt", "ods", "odp", "odg", "docx", "xlsx", "pptx", "pdf", "txt", "md", "csv", "mkv", "mov"}


def ui_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "..", "ui"), os.path.join(here, "..", "..", "ui")):
        if os.path.isfile(os.path.join(d, "index.html")):
            return os.path.realpath(d)
    raise SystemExit("The MarvinOS Projects interface files are missing.")


def launch(target):
    subprocess.Popen(["gio", "open", target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


class Bridge:
    """Everything the page may ask of the host."""

    def __init__(self, client, ui=None, opener=launch):
        self.c, self.ui, self.opener = client, ui or ui_dir(), opener

    def asset(self, path):
        """(status, mime, bytes) for a static interface file."""
        name = path.lstrip("/") or "index.html"
        ext = os.path.splitext(name)[1]
        if "/" in name or name.startswith(".") or ext not in TYPES:
            return 404, "text/plain", b"Not found"
        try:
            with open(os.path.join(self.ui, name), "rb") as fh:
                return 200, TYPES[ext], fh.read()
        except OSError:
            return 404, "text/plain", b"Not found"

    def content(self, uri):
        u = urlsplit(uri)
        m = CONTENT.fullmatch(u.path)
        if not m:
            return 404, "text/plain", b""
        q = parse_qs(u.query).get("path", [""])[0]
        try:
            r = self.c.raw("GET", m.group(1), query={"path": q})
        except ProjectsError:
            return 503, "text/plain", b""
        mime = r.headers.get("content-type", "")
        if r.status != 200 or mime not in INLINE.values():
            return 404, "text/plain", b""
        return 200, mime, r.body

    def handle(self, msg):
        try:
            op = msg.get("op")
            if op == "api":
                return self._api(msg)
            if op == "export":
                home = self.c.cfg.home
                data = json.dumps(msg.get("workflow"), indent=2, ensure_ascii=False) + "\n"
                if len(data) > 1 << 20:
                    raise invalid("That workflow is too large")
                folder = ["Downloads"] if os.path.isdir(os.path.join(home, "Downloads")) else []
                name, _, _ = fs.publish(home, folder, fs.safe_filename(str(msg.get("name") or "workflow")) + ".json", data)
                return {"path": "~/" + "/".join([*folder, name])}
            pid = msg.get("project_id")
            if not isinstance(pid, str) or not mf.ID_RE.fullmatch(pid):
                raise invalid("Unknown project")
            if op == "open-chat":
                self.c.post(f"/items/{pid}/open-chat")
                return {}
            if op in ("open-folder", "open-file"):
                self.opener(self._local(pid, msg.get("path") or "", op == "open-file"))
                return {}
            raise invalid("Unknown request")
        except ProjectsError as exc:
            if msg.get("op") == "api":
                return {"status": exc.status, "body": json.dumps(exc.body())}
            return {"error": exc.detail}
        except OSError as exc:
            return {"error": f"Could not open that: {exc.strerror or exc}"}

    def _api(self, msg):
        method, path, body = msg.get("method"), msg.get("path"), msg.get("body") or ""
        if method not in METHODS or not isinstance(path, str) or not API_PATH.fullmatch(path) \
                or ".." in path.split("?")[0] or not isinstance(body, str):
            raise invalid("Invalid request")
        data = None
        if method != "GET":
            try:
                data = json.loads(body or "{}")
            except ValueError:
                raise invalid("Invalid request") from None
        r = self.c.raw(method, path, data, timeout=120)
        return {"status": r.status, "body": r.body.decode("utf-8", "replace")}

    def _local(self, pid, ref, want_file):
        root = self.c.get(f"/items/{pid}")["root"]
        if isinstance(ref, str) and ref.startswith("@shared/"):
            bits = ref.split("/", 2)
            ctx = self.c.get(f"/items/{pid}/context")
            if len(bits) != 3 or bits[1] not in [b["id"] for b in ctx["breadcrumb"][:-1]]:
                raise invalid("That folder is not available")
            root, ref = self.c.get(f"/items/{bits[1]}")["root"], bits[2]
            if fs.split_rel(ref)[0] != mf.SHARED:
                raise invalid("That folder is not available")
        parts = fs.split_rel(ref, allow_empty=not want_file)
        if parts:
            fs.lstat(root, parts)
        path = os.path.join(root, *parts)
        if want_file and (ext_of(path) not in OPENABLE or kind_of(path) == "code" or os.access(path, os.X_OK)):
            return os.path.dirname(path)  # show it in its folder
        if not want_file and not os.path.isdir(path):
            return os.path.dirname(path)
        return path


def _load_gtk():
    try:
        import gi
    except ImportError:
        raise SystemExit("The desktop window needs python3-gi. Use 'marvinos-projects --help' meanwhile.") from None
    for gtk, wk, ver in (("4.0", "WebKit", "6.0"), ("3.0", "WebKit2", "4.1")):
        try:
            gi.require_version(wk, ver)
            gi.require_version("Gtk", gtk)
            gi.require_version("Soup", "3.0")
        except ValueError:
            continue
        import importlib
        return (importlib.import_module("gi.repository.Gtk"), importlib.import_module(f"gi.repository.{wk}"),
                gtk == "4.0")
    raise SystemExit("The desktop window needs WebKitGTK. Install gir1.2-webkit-6.0 or gir1.2-webkit2-4.1.")


def main(project=None, on_ready=None):
    Gtk, WK, gtk4 = _load_gtk()
    from gi.repository import Gio, GLib, Soup

    bridge = Bridge(Client())
    slots = threading.BoundedSemaphore(16)

    def background(fn):
        def run():
            with slots:
                fn()
        threading.Thread(target=run, daemon=True).start()
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("MarvinOS Projects")
    flags = Gio.ApplicationFlags.NON_UNIQUE if on_ready else Gio.ApplicationFlags.FLAGS_NONE
    app = Gtk.Application(application_id=APP_ID, flags=flags)
    state = {}

    def respond(req, status, mime, data, static):
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        resp = WK.URISchemeResponse.new(stream, len(data))
        resp.set_status(status, None)
        resp.set_content_type(mime)
        hdrs = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
        hdrs.append("Content-Type", mime + ("; charset=utf-8" if static else ""))
        hdrs.append("X-Content-Type-Options", "nosniff")
        hdrs.append("Content-Security-Policy", CSP if static else "sandbox; default-src 'none'")
        resp.set_http_headers(hdrs)
        req.finish_with_response(resp)
        return False

    def on_scheme(req):
        uri = req.get_uri()
        path = urlsplit(uri).path
        if path.startswith("/files/"):
            background(lambda: GLib.idle_add(respond, req, *bridge.content(uri), False))
        else:
            respond(req, *bridge.asset(path), True)

    def run_js(view, js):
        view.evaluate_javascript(js, -1, None, None, None, None, None)
        return False

    def on_message(_mgr, value):
        view = state["view"]
        if not (view.get_uri() or "").startswith(ORIGIN + "/"):
            return
        if not gtk4:
            value = value.get_js_value()
        try:
            msg = json.loads(value.to_string())
            mid = int(msg["id"])
        except (ValueError, KeyError, TypeError):
            return

        def work():
            try:
                reply = bridge.handle(msg)
            except Exception:
                reply = {"status": 500, "body": '{"detail": "Something went wrong"}', "error": "Something went wrong"}
            GLib.idle_add(run_js, view, f"window.__marvinosReply({mid}, {json.dumps(reply)})")
        background(work)

    def on_policy(view, decision, kind):
        if kind in (WK.PolicyDecisionType.NAVIGATION_ACTION, WK.PolicyDecisionType.NEW_WINDOW_ACTION):
            act = decision.get_navigation_action()
            uri = act.get_request().get_uri()
            if uri.startswith(ORIGIN + "/") and not urlsplit(uri).path.startswith("/files/") \
                    and kind == WK.PolicyDecisionType.NAVIGATION_ACTION:
                return False
            decision.ignore()
            if act.is_user_gesture() and re.match(r"https?://", uri):
                threading.Thread(target=launch, args=(uri,), daemon=True).start()
            return True
        return False

    def activate(a):
        if "win" in state:
            state["win"].present()
            return
        ctx = WK.WebContext.get_default()
        ctx.register_uri_scheme(SCHEME, on_scheme)
        sec = ctx.get_security_manager()
        sec.register_uri_scheme_as_secure(SCHEME)
        sec.register_uri_scheme_as_cors_enabled(SCHEME)
        mgr = WK.UserContentManager()
        if gtk4:
            mgr.register_script_message_handler("marvinos", None)
        else:
            mgr.register_script_message_handler("marvinos")
        mgr.connect("script-message-received::marvinos", on_message)
        view = WK.WebView(user_content_manager=mgr, web_context=ctx)
        s = view.get_settings()
        s.set_enable_developer_extras(bool(os.environ.get("MARVINOS_PROJECTS_DEBUG")))
        s.set_javascript_can_open_windows_automatically(False)
        s.set_allow_file_access_from_file_urls(False)
        view.connect("decide-policy", on_policy)
        view.connect("permission-request", lambda v, r: (r.deny(), True)[1])
        win = Gtk.ApplicationWindow(application=a, title="MarvinOS Projects")
        win.set_default_size(1180, 780)
        win.set_icon_name("marvinos-projects")
        if gtk4:
            win.set_child(view)
        else:
            win.add(view)
            win.show_all()
        state.update(win=win, view=view)
        frag = f"#/p/{project}/overview" if project and mf.ID_RE.fullmatch(project) else ""
        view.load_uri(f"{ORIGIN}/index.html{frag}")
        win.present()
        if on_ready:
            on_ready(a, view)

    app.connect("activate", activate)
    code = app.run([sys.argv[0]])
    return code
