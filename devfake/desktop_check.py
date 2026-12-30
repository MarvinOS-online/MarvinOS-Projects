"""Load the desktop window against a running dev server and check the bridge.

    MARVINOS_PROJECTS_SOCKET=... python3 devfake/desktop_check.py [--full]

--full also runs the end-to-end exercise in ui_check.js.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from marvinos_projects import desktop  # noqa: E402
from marvinos_projects.client import Client  # noqa: E402

c = Client(autostart=False)
p = c.post("/items", {"name": f"Desktop check {os.getpid()}", "template": "research", "activate": True})
r = c.post(f"/items/{p['id']}/actions/image.generate", {"params": {"prompt": "mug"}, "output_name": "mug"})
r2 = c.post(f"/items/{p['id']}/actions/speech.synthesize", {"params": {"text": "hello"}, "output_name": "hi"})
result = {}
full = "--full" in sys.argv

SCRIPT = """
(async () => {
  const w = (ms) => new Promise((r) => setTimeout(r, ms));
  for (let i = 0; i < 50 && !document.querySelector('h1'); i++) await w(100);
  const out = {desktop: MP.desktop, title: (document.querySelector('h1') || {}).textContent};
  go(S.route.pid, 'files', 'Images/mug.png');
  for (let i = 0; i < 50; i++) { await w(100); const im = document.querySelector('.preview img'); if (im && im.naturalWidth) { out.image = im.naturalWidth; break; } }
  const b = media(S.route.pid, 'Audio/hi.wav', 'audio'); document.body.append(b); b.click();
  for (let i = 0; i < 40; i++) { await w(100); const a = document.querySelector('audio'); if (a && a.duration) { out.audio = a.duration; break; } }
  await api('PATCH', item(S.route.pid), {description: 'from desktop'});
  out.saved = (await get(item(S.route.pid))).description;
  window.__check = JSON.stringify(out);
})().catch((e) => { window.__check = JSON.stringify({error: String(e)}); });
""
"""


if full:
    with open(os.path.join(ROOT, "devfake", "ui_check.js")) as fh:
        SCRIPT = fh.read()


def ready(app, view):
    from gi.repository import GLib

    def js(code, cb=None):
        def done(v, res, _):
            val = v.evaluate_javascript_finish(res)
            if cb:
                cb(val.to_string())
        view.evaluate_javascript(code, -1, None, None, None, done, None)

    def got(val):
        if val in ("undefined", ""):
            return
        result.update(json.loads(val))
        app.quit()

    GLib.timeout_add(1500, lambda: js(SCRIPT) or False)
    GLib.timeout_add(500, lambda: js("window.__check || window.__uiCheck || ''", got) or True)
    GLib.timeout_add(120000 if full else 20000, lambda: app.quit())


desktop.main(p["id"], on_ready=ready)
print(json.dumps(result))
sys.exit(0 if result.get("ok") or result.get("image") and result.get("audio") and result.get("saved") else 1)
