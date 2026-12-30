"""Small helpers."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import unicodedata

from .errors import invalid


def now() -> str:
    return iso(dt.datetime.now(dt.timezone.utc).timestamp())


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str, nbytes: int = 8) -> str:
    return f"{prefix}_{secrets.token_hex(nbytes)}"


def dumps(obj, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def digest(obj) -> str:
    data = obj if isinstance(obj, (bytes, str)) else json.dumps(obj, sort_keys=True, ensure_ascii=False)
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()


def loads_strict(raw):
    """Parse JSON, refusing NaN and absurd nesting."""
    def bad(c):
        raise ValueError(f"{c} is not allowed")
    try:
        return json.loads(raw, parse_constant=bad)
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None


def slug(text: str, fallback: str = "file", limit: int = 60) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = re.sub(r"[^\w\- ]+", " ", text)
    text = re.sub(r"[\s_]+", "-", text.strip()).strip("-")
    text = re.sub(r"-{2,}", "-", text)[:limit].strip("-")
    return text or fallback


def check_fields(body, allowed, required=()) -> dict:
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise invalid("The request body must be a JSON object")
    extra = sorted(set(body) - set(allowed))
    if extra:
        raise invalid(f"Unknown field: {', '.join(extra)}")
    for key in required:
        if key not in body:
            raise invalid(f"Missing field: {key}")
    return body


def get_str(body, key, default=None, *, maxlen=1000, required=False, strip=True):
    val = body.get(key, default)
    if val is None:
        if required:
            raise invalid(f"{key} is required")
        return default
    if not isinstance(val, str):
        raise invalid(f"{key} must be text")
    if "\x00" in val:
        raise invalid(f"{key} contains an invalid character")
    try:
        val.encode("utf-8")
    except UnicodeEncodeError:
        raise invalid(f"{key} contains invalid text") from None
    if strip:
        val = val.strip()
    if required and not val.strip():
        raise invalid(f"{key} is required")
    if len(val) > maxlen:
        raise invalid(f"{key} is longer than {maxlen} characters")
    return val


def get_bool(body, key, default=False) -> bool:
    val = body.get(key, default)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise invalid(f"{key} must be true or false")
    return val


def get_int(body, key, default=None, lo=None, hi=None):
    val = body.get(key, default)
    if val is None:
        return default
    if isinstance(val, str) and re.fullmatch(r"-?\d{1,12}", val):
        val = int(val)
    if isinstance(val, bool) or not isinstance(val, int):
        raise invalid(f"{key} must be a whole number")
    if (lo is not None and val < lo) or (hi is not None and val > hi):
        raise invalid(f"{key} must be between {lo} and {hi}")
    return val


def get_dict(body, key, default=None):
    val = body.get(key)
    if val is None:
        return {} if default is None else default
    if not isinstance(val, dict):
        raise invalid(f"{key} must be an object")
    return val


def refuse_root():
    if os.geteuid() == 0:
        raise SystemExit("marvinos-projects must not run as root. Run it as your own user.")
