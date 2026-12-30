"""The actions Projects knows, with their schemas and safety properties.

Safety properties here are authoritative. A registry from File API may make
an action stricter but never looser.
"""

from __future__ import annotations

import copy


def S(title, maxlen=8000, minlen=1, **kw):
    return {"type": "string", "title": title, "minLength": minlen, "maxLength": maxlen, **kw}


def T(title, maxlen=24000, minlen=0, **kw):
    return S(title, maxlen, minlen, **{"x-multiline": True}, **kw)


def I(title, lo, hi, **kw):
    return {"type": "integer", "title": title, "minimum": lo, "maximum": hi, **kw}


def N(title, lo, hi, **kw):
    return {"type": "number", "title": title, "minimum": lo, "maximum": hi, **kw}


def E(title, values, default=None, **kw):
    d = {"type": "string", "title": title, "enum": list(values), **kw}
    if default is not None:
        d["default"] = default
    return d


def F(title, **kw):
    return {"type": "string", "title": title, "format": "project-file", "minLength": 1, "maxLength": 4096, **kw}


def L(title, items, maxitems=50, **kw):
    return {"type": "array", "title": title, "items": items, "maxItems": maxitems, **kw}


def O(props, required=()):
    return {"type": "object", "additionalProperties": False, "properties": props, "required": list(required)}


OUT_S, OUT_I = {"type": "string"}, {"type": "integer"}
OUT_F = {"type": "string", "format": "project-file"}
OUT_FS = {"type": "array", "items": OUT_F}
OUT_L = {"type": "array", "items": {}}
FILES = {"file": OUT_F, "files": OUT_FS}
SEED = I("Seed", 0, 2**31 - 1, description="Leave empty for a random seed")


def A(id, title, desc, inputs, required, outputs, *, cat="", gpu="", net=False, model=None, untrusted=False,
      consent=False, timeout=300, writes=None):
    return {"id": id, "title": title, "description": desc, "category": cat,
            "input_schema": O(inputs, required), "output_schema": {"type": "object", "properties": outputs},
            "available": True, "reason": "", "uses_gpu": bool(gpu), "gpu_group": gpu, "uses_network": net,
            "uses_model": bool(gpu) if model is None else model, "untrusted_output": untrusted,
            "requires_consent": consent, "writes": bool(cat) if writes is None else writes,
            "timeout_seconds": timeout}


MODE = E("Search mode", ["both", "filesystem", "rag"], "both")

ACTIONS = {a["id"]: a for a in [
    A("files.search", "Search project files", "Find files in this project.",
      {"query": S("Search for", 1000), "limit": I("Most results", 1, 50, default=10), "mode": MODE}, ["query"],
      {"files": OUT_FS, "results": OUT_L, "count": OUT_I}, gpu="text", model=False, untrusted=True, timeout=120),
    A("files.read", "Read a file", "Read the text of a project file.",
      {"file": F("File"), "max_chars": I("Most characters", 100, 24000, default=12000)}, ["file"],
      {"text": OUT_S, "truncated": {"type": "boolean"}}, untrusted=True, timeout=180),
    A("files.ask", "Ask about project files", "Answer a question from the files in this project.",
      {"question": T("Question", 4000, 1), "limit": I("Most files", 1, 12, default=6)}, ["question"],
      {"text": OUT_S, "files": OUT_FS}, gpu="text", timeout=600),
    A("llm.generate", "Write with AI", "Ask the language model to write text or a list.",
      {"prompt": T("Instructions", 8000, 1), "context": T("Material to use"),
       "instructions": T("Extra guidance", 4000), "output": E("Result", ["text", "list"], "text"),
       "max_items": I("Most list items", 1, 20, default=5)}, ["prompt"],
      {"text": OUT_S, "items": {"type": "array", "items": OUT_S}}, gpu="text", timeout=300),
    A("llm.deep_think", "Deep thinking", "Use the large reasoning model. This can take many minutes.",
      {"prompt": T("Instructions", 8000, 1), "context": T("Material to use"),
       "effort": E("Effort", ["low", "medium", "high"], "medium")}, ["prompt"],
      {"text": OUT_S}, gpu="deep", consent=True, timeout=2700),
    A("vision.describe", "Describe an image", "Describe what an image shows.",
      {"file": F("Image"), "question": S("Question", 2000, default="What is in this image?")}, ["file"],
      {"text": OUT_S}, gpu="vision", untrusted=True, timeout=300),
    A("web.research", "Research the web", "Search the web, read the top pages, and save them in Research.",
      {"query": S("Search for", 500), "max_pages": I("Pages", 1, 8, default=3)}, ["query"],
      {"text": OUT_S, "sources": OUT_L, **FILES}, cat="research", net=True, untrusted=True, timeout=900),
    A("text.sanitize", "Remove hidden instructions", "Strip instruction-like lines from text.",
      {"text": T("Text", 24000)}, ["text"], {"text": OUT_S, "removed_count": OUT_I},
      gpu="text", model=False, timeout=900),
    A("speech.transcribe", "Transcribe a recording", "Turn speech in an audio file into text.",
      {"file": F("Recording")}, ["file"], {"text": OUT_S}, untrusted=True, timeout=600),
    A("speech.synthesize", "Read text aloud", "Save spoken audio of some text.",
      {"text": T("Text", 12000, 1), "voice": S("Voice", 300, 0)}, ["text"], dict(FILES), cat="audio", timeout=600),
    A("image.generate", "Generate an image", "Draw one image from a description.",
      {"prompt": T("Description", 4000, 1), "seed": SEED, "width": I("Width", 256, 2048),
       "height": I("Height", 256, 2048)}, ["prompt"], {**FILES, "seed": OUT_I}, cat="images", gpu="image", timeout=660),
    A("image.edit", "Edit an image", "Change an existing image.",
      {"file": F("Image"), "prompt": T("What to change", 4000, 1), "references": L("Reference images", F("Image"), 4),
       "mask": F("Mask"), "strength": N("Strength", 0, 1), "seed": SEED}, ["file", "prompt"],
      {**FILES, "seed": OUT_I}, cat="images", gpu="image", timeout=660),
    A("music.generate", "Compose music", "Compose a short piece of music.",
      {"caption": T("Style", 4000, 1), "lyrics": T("Lyrics", 6000), "duration": I("Seconds", 5, 60)}, ["caption"],
      dict(FILES), cat="audio", gpu="music", timeout=660),
    A("music.cover", "Restyle music", "Make a cover of existing audio in a new style.",
      {"file": F("Audio"), "caption": T("Style", 4000, 1), "lyrics": T("Lyrics", 6000)}, ["file", "caption"],
      dict(FILES), cat="audio", gpu="music", timeout=660),
    A("music.repaint", "Repaint music", "Rework part of existing audio.",
      {"file": F("Audio"), "caption": T("Style", 4000, 1), "lyrics": T("Lyrics", 6000)}, ["file", "caption"],
      dict(FILES), cat="audio", gpu="music", timeout=660),
    A("video.generate", "Generate a video", "Make a short video clip. This takes about 8 minutes.",
      {"prompt": T("Description", 4000, 1), "seed": SEED, "speed": E("Speed", ["fast", "balanced", "full"], "balanced")},
      ["prompt"], {**FILES, "seed": OUT_I}, cat="video", gpu="video", timeout=1800),
    A("code.generate", "Write code", "Write one source file. The code is saved and never run.",
      {"prompt": T("What the code should do", 8000, 1), "filename": S("File name", 80, pattern=r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")},
      ["prompt"], {**FILES, "text": OUT_S}, cat="code", gpu="code", timeout=600),
    A("code.session", "Coding session", "Let the coding agent work on copies of files in a sandbox.",
      {"prompt": T("Task", 8000, 1), "files": L("Files to copy in", F("File"), 20)}, ["prompt"],
      {**FILES, "text": OUT_S}, cat="code", gpu="code", consent=True, timeout=2700),
    A("vision.find_people", "Find people or objects", "Find photos of known people or objects in this project.",
      {"name": S("Name", 200, 0), "kind": E("Kind", ["person", "object"], "person")}, [],
      {"files": OUT_FS, "results": OUT_L, "count": OUT_I}, untrusted=True, timeout=120),
]}

OFFICE = {
    "inspect_document": "Inspect a document", "create_document": "Create a document",
    "edit_document": "Edit a document", "create_spreadsheet": "Create a spreadsheet",
    "edit_spreadsheet": "Edit a spreadsheet", "add_chart": "Add a chart",
    "create_presentation": "Create a slide deck", "edit_presentation": "Edit a slide deck",
    "convert_document": "Convert a document", "render_page": "Render a page as an image",
}

# Provided by Projects on top of Office create actions.
HELPERS = {a["id"]: (a, base) for a, base in [
    (A("office.document_from_text", "Make a document from text",
       "Turn Markdown text into a document. Headings become sections.",
       {"title": S("Title", 300), "text": T("Text", 60000, 1), "image": F("Image")}, ["title", "text"],
       {**FILES, "summary": OUT_S}, cat="documents", timeout=180), "office.create_document"),
    (A("office.deck_from_text", "Make slides from text",
       "Turn Markdown text into slides. Each heading starts a slide.",
       {"title": S("Title", 300), "text": T("Text", 60000, 1), "images": L("Images", F("Image"), 20)},
       ["title", "text"], {**FILES, "summary": OUT_S}, cat="documents", timeout=180), "office.create_presentation"),
]}

ALLOWED = set(ACTIONS) | {f"office.{n}" for n in OFFICE}


def _mark_paths(s):
    if isinstance(s, dict):
        props = s.get("properties")
        if isinstance(props, dict) and isinstance(props.get("path"), dict):
            props["path"] = {**props["path"], "format": "project-file", "title": "File"}
            for key in ("anyOf", "oneOf"):
                for b in props["path"].get(key) or []:
                    if isinstance(b, dict) and b.get("type") != "null":
                        b["format"] = "project-file"
        for v in s.values():
            _mark_paths(v)
    elif isinstance(s, list):
        for v in s:
            _mark_paths(v)
    return s


def office_action(raw: dict) -> dict | None:
    """Convert one Office action description into a registry entry."""
    name = raw.get("name")
    if not isinstance(name, str) or name not in OFFICE or not isinstance(raw.get("input_schema"), dict) \
            or not isinstance(raw["input_schema"].get("properties"), dict):
        return None
    inp = _mark_paths(copy.deepcopy(raw["input_schema"]))
    for k in ("output_dir", "inline", "output_name", "output_path"):
        inp.get("properties", {}).pop(k, None)
    inp["additionalProperties"] = False
    inspect = name == "inspect_document"
    out = {"text": OUT_S, "items": OUT_L} if inspect else {**FILES, "summary": OUT_S}
    a = A(f"office.{name}", OFFICE[name], str(raw.get("description") or ""), {}, [], out,
          cat="" if inspect else ("images" if name == "render_page" else "documents"),
          untrusted=inspect, timeout=180)
    a["input_schema"] = inp
    return a


def merge(entry: dict) -> dict | None:
    """Accept a registry entry, keeping local safety properties."""
    aid = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(aid, str) or aid not in ALLOWED:
        return None
    if aid in ACTIONS:
        a = copy.deepcopy(ACTIONS[aid])
        given = entry.get("input_schema")
        offered = given.get("properties") if isinstance(given, dict) else None
        if isinstance(offered, dict):
            props = a["input_schema"]["properties"]
            for k in list(props):
                if k not in offered and k not in a["input_schema"]["required"]:
                    del props[k]
    else:
        name = aid.split(".", 1)[1]
        if not isinstance(entry.get("input_schema"), dict):
            return None
        a = office_action({"name": name, "description": entry.get("description"),
                           "input_schema": entry["input_schema"]})
    a["available"] = entry.get("available") is True
    a["reason"] = "" if a["available"] else str(entry.get("reason") or "Not available on this computer")
    for k in ("uses_gpu", "uses_network", "uses_model", "untrusted_output", "requires_consent"):
        a[k] = a[k] or entry.get(k) is True
    if isinstance(entry.get("gpu_group"), str) and entry["gpu_group"]:
        a["gpu_group"] = entry["gpu_group"][:40]
    t = entry.get("timeout_seconds")
    if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0:
        a["timeout_seconds"] = min(max(t, 10), 3600)
    return a


def unavailable(aid, reason):
    a = copy.deepcopy(ACTIONS[aid])
    a.update(available=False, reason=reason)
    return a
