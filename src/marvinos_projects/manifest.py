"""Project manifest format, migrations, and settings."""

from __future__ import annotations

import re

from . import fs
from .errors import ProjectsError, invalid
from .util import dumps, loads_strict, new_id, now

VERSION = 2
ID_RE = re.compile(r"^p_[0-9a-f]{16}\Z")
MANIFEST = [fs.META, "project.json"]

CATEGORIES = {"documents": "Documents", "images": "Images", "audio": "Audio", "video": "Video",
              "code": "Code", "research": "Research", "notes": "Notes"}
SHARED, WORKFLOWS, SUBPROJECTS, BRIEF = "Shared", "Workflows", "Subprojects", "PROJECT.md"

DEFAULTS = {
    "chat_model": "",
    "search_scope": "project",
    "web_policy": "ask",
    "generated_as_sources": True,
    "image_size": "1024x1024",
    "music_duration": 30,
    "office_format": "odf",
    "voice": "",
}
CHOICES = {"search_scope": ("project", "own", "everywhere"),
           "web_policy": ("allow", "ask", "never"),
           "office_format": ("odf", "ooxml")}
WEB_RANK = {"allow": 0, "ask": 1, "never": 2}


def check_setting(key, val):
    if key not in DEFAULTS:
        raise invalid(f"Unknown setting: {key}")
    if key in CHOICES:
        if val not in CHOICES[key]:
            raise invalid(f"{key} must be one of: {', '.join(CHOICES[key])}")
    elif key == "generated_as_sources":
        if not isinstance(val, bool):
            raise invalid("generated_as_sources must be true or false")
    elif key == "music_duration":
        if isinstance(val, bool) or not isinstance(val, int) or not 5 <= val <= 60:
            raise invalid("music_duration must be between 5 and 60 seconds")
    elif key == "image_size":
        m = re.fullmatch(r"([0-9]{3,4})x([0-9]{3,4})", val) if isinstance(val, str) else None
        if not m or not all(256 <= int(v) <= 2048 for v in m.groups()):
            raise invalid("image_size must look like 1024x1024, with sides from 256 to 2048")
    else:
        if not isinstance(val, str) or len(val) > 300 or any(not c.isprintable() for c in val):
            raise invalid(f"{key} must be short text")
    return val


def check_name(name) -> str:
    if not isinstance(name, str):
        raise invalid("A project name is required")
    name = " ".join(name.split())
    if not name:
        raise invalid("A project name is required")
    if len(name) > 80 or len(name.encode("utf-8", "replace")) > 200:
        raise invalid("Project names can be at most 80 characters")
    if name.startswith(".") or any(c in name for c in '/\\:*?"<>|') or not name.isprintable():
        raise invalid('Project names cannot start with a dot or contain / \\ : * ? " < > |')
    return name


def new(name, description="", parent_id=None, template="blank", settings=None) -> dict:
    t = now()
    return {"schema_version": VERSION, "id": new_id("p"), "name": name, "description": description,
            "created_at": t, "updated_at": t, "revision": 1, "archived": False, "removed": False,
            "parent_id": parent_id, "template": template, "settings": dict(settings or {})}


def _v1_to_v2(m):
    # Version 1 kept a flat "web" flag and a "status" string.
    m = dict(m)
    settings = dict(m["settings"]) if isinstance(m.get("settings"), dict) else {}
    web = m.pop("web", None)
    if isinstance(web, bool):
        settings.setdefault("web_policy", "allow" if web else "never")
    m["settings"] = settings
    m["archived"] = m.pop("status", "active") == "archived"
    m.setdefault("revision", 1)
    m["schema_version"] = 2
    return m


MIGRATIONS = {1: _v1_to_v2}


class Corrupt(ProjectsError):
    def __init__(self, detail, kind="corrupt"):
        super().__init__(422, detail, code=kind)
        self.kind = kind


def parse(raw: bytes) -> tuple[dict, bool]:
    """Return (manifest, migrated)."""
    try:
        m = loads_strict(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Corrupt("The project manifest is not valid JSON") from None
    if not isinstance(m, dict):
        raise Corrupt("The project manifest is not an object")
    v = m.get("schema_version")
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise Corrupt("The project manifest has no valid version")
    if v > VERSION:
        raise Corrupt("This project was made by a newer version of MarvinOS Projects", "unsupported")
    migrated = v < VERSION
    try:
        while v < VERSION:
            m = MIGRATIONS[v](m)
            v = m["schema_version"]
    except (TypeError, ValueError):
        raise Corrupt("The project manifest could not be upgraded") from None
    if not isinstance(m.get("id"), str) or not ID_RE.match(m["id"]):
        raise Corrupt("The project manifest has no valid id")
    try:
        m["name"] = check_name(m.get("name"))
    except ProjectsError:
        raise Corrupt("The project manifest has no valid name") from None
    for k in ("description", "created_at", "updated_at", "template"):
        if not isinstance(m.get(k), str):
            m[k] = ""
    m["description"] = m["description"][:2000]
    for k in ("archived", "removed"):
        m[k] = m.get(k) is True
    for k in ("created_at", "updated_at", "template"):
        m[k] = m[k][:64]
    if isinstance(m.get("revision"), bool) or not isinstance(m.get("revision"), int) \
            or not 0 <= m["revision"] < 2**53:
        m["revision"] = 1
    if not isinstance(m.get("parent_id"), str):
        m["parent_id"] = None
    settings = m.get("settings") if isinstance(m.get("settings"), dict) else {}
    clean = {}
    for k, val in settings.items():
        try:
            clean[k] = check_setting(k, val)
        except ProjectsError:
            if k == "web_policy":
                clean[k] = "never"  # fail closed on a damaged policy
    m["settings"] = clean
    return m, migrated


def exists(root) -> bool:
    try:
        fs.lstat(root, MANIFEST)
        return True
    except ProjectsError as exc:
        return exc.status != 404


def read(root) -> dict:
    try:
        raw = fs.read_bytes(root, MANIFEST, 256 * 1024)
    except ProjectsError as exc:
        if exc.status == 404:
            raise
        raise Corrupt(f"The project manifest cannot be read: {exc.detail}") from None
    m, migrated = parse(raw)
    if migrated:
        try:
            old = loads_strict(raw.decode("utf-8"))["schema_version"]
            fs.publish(root, [fs.META], f"project.v{old}.json", raw, exact=True)
        except ProjectsError:
            pass
        try:
            write(root, m)
        except ProjectsError:
            pass
    return m


def write(root, m):
    fs.replace(root, MANIFEST, dumps(m, pretty=True))
