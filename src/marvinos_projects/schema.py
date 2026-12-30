"""Validator for the JSON Schema subset used by workflows and actions."""

from __future__ import annotations

import re

TYPES = {"string": str, "object": dict, "array": list, "boolean": bool, "null": type(None)}


def is_type(v, t):
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    py = TYPES.get(t)
    return py is None or isinstance(v, py)


def err(path, message):
    return {"path": path, "message": message}


def join(path, key):
    return f"{path}.{key}" if path else str(key)


def validate(v, s, path="", *, partial=None, depth=0):
    """Return a list of errors. partial(v) -> True skips checking that value."""
    if not isinstance(s, dict) or depth > 40:
        return []
    if partial and partial(v):
        return []
    out = []
    for key in ("anyOf", "oneOf"):
        if key in s:
            branches = [validate(v, b, path, partial=partial, depth=depth + 1) for b in s[key]]
            if not any(not b for b in branches):
                # Report the branch that fits best, preferring a matching discriminator.
                best = _best(v, s[key], branches)
                return out + (best or [err(path, "has an invalid value")])
    t = s.get("type")
    if t:
        ts = t if isinstance(t, list) else [t]
        if not any(is_type(v, x) for x in ts):
            return [err(path, f"must be {' or '.join(_NAMES.get(x, x) for x in ts)}")]
    if "const" in s and v != s["const"]:
        return [err(path, f"must be {s['const']!r}")]
    if "enum" in s and not any(v == e and isinstance(v, bool) == isinstance(e, bool) for e in s["enum"]):
        return [err(path, "must be one of: " + ", ".join(map(str, s["enum"])))]
    if isinstance(v, str):
        if len(v) < s.get("minLength", 0):
            out.append(err(path, "cannot be empty" if s["minLength"] == 1 else f"needs at least {s['minLength']} characters"))
        if "maxLength" in s and len(v) > s["maxLength"]:
            out.append(err(path, f"is longer than {s['maxLength']} characters"))
        if "pattern" in s:
            try:
                pat = s["pattern"]
                if pat.endswith("$") and not pat.endswith("\\$"):
                    pat = pat[:-1] + r"\Z"
                if not re.search(pat, v):
                    out.append(err(path, "has an invalid format"))
            except re.error:
                pass
    elif is_type(v, "number"):
        if "minimum" in s and v < s["minimum"]:
            out.append(err(path, f"must be at least {s['minimum']}"))
        if "maximum" in s and v > s["maximum"]:
            out.append(err(path, f"must be at most {s['maximum']}"))
        if "exclusiveMinimum" in s and v <= s["exclusiveMinimum"]:
            out.append(err(path, f"must be more than {s['exclusiveMinimum']}"))
        if "exclusiveMaximum" in s and v >= s["exclusiveMaximum"]:
            out.append(err(path, f"must be less than {s['exclusiveMaximum']}"))
    elif isinstance(v, list):
        if len(v) < s.get("minItems", 0):
            out.append(err(path, f"needs at least {s['minItems']} item(s)"))
        if "maxItems" in s and len(v) > s["maxItems"]:
            return out + [err(path, f"can have at most {s['maxItems']} items")]
        if isinstance(s.get("items"), dict):
            for i, item in enumerate(v):
                out += validate(item, s["items"], f"{path}[{i}]", partial=partial, depth=depth + 1)
                if len(out) > 50:
                    break
    elif isinstance(v, dict):
        props = s.get("properties", {})
        for k in s.get("required", []):
            if k not in v:
                out.append(err(join(path, k), "is required"))
        if "maxProperties" in s and len(v) > s["maxProperties"]:
            return out + [err(path, f"can have at most {s['maxProperties']} entries")]
        names = s.get("propertyNames")
        extra = s.get("additionalProperties", True)
        for k, item in v.items():
            if names:
                out += validate(k, names, join(path, k), depth=depth + 1)
            if k in props:
                out += validate(item, props[k], join(path, k), partial=partial, depth=depth + 1)
            elif extra is False:
                out.append(err(join(path, k), "is not a known field"))
            elif isinstance(extra, dict):
                out += validate(item, extra, join(path, k), partial=partial, depth=depth + 1)
    return out


_NAMES = {"string": "text", "integer": "a whole number", "number": "a number", "boolean": "true or false",
          "array": "a list", "object": "an object", "null": "empty"}


def _best(v, schemas, branches):
    if isinstance(v, dict):
        for s, b in zip(schemas, branches):
            for k, ps in (s.get("properties") or {}).items():
                if isinstance(ps, dict) and "const" in ps and v.get(k) == ps["const"]:
                    return b
    cands = [b for s, b in zip(schemas, branches) if s.get("type") != "null"]
    return min(cands, key=len) if cands else None


def unwrap(s):
    """The main branch of an optional schema."""
    if isinstance(s, dict):
        for key in ("anyOf", "oneOf"):
            if key in s:
                opts = [b for b in s[key] if isinstance(b, dict) and b.get("type") != "null"]
                if len(opts) == 1:
                    return {**{k: v for k, v in s.items() if k != key}, **opts[0]}
    return s if isinstance(s, dict) else {}


def branches(s):
    if not isinstance(s, dict):
        return []
    for key in ("anyOf", "oneOf"):
        if key in s:
            return [x for b in s[key] for x in branches(b)]
    return [s]


def child(s, key):
    """Schema for a property, searching union branches."""
    found = [b["properties"][key] for b in branches(s) if key in (b.get("properties") or {})]
    if not found:
        return {}
    return found[0] if len(found) == 1 else {"anyOf": found}


def is_file(s):
    return any(b.get("format") == "project-file" for b in branches(s))


def map_files(v, s, fn, path=""):
    """Rebuild v, replacing every project-file string with fn(value, path)."""
    if isinstance(v, str):
        return fn(v, path) if is_file(s) else v
    if isinstance(v, list):
        items = [b["items"] for b in branches(s) if isinstance(b.get("items"), dict)]
        if not items:
            return v
        sub = items[0] if len(items) == 1 else {"anyOf": items}
        return [map_files(x, sub, fn, f"{path}[{i}]") for i, x in enumerate(v)]
    if isinstance(v, dict):
        return {k: map_files(x, child(s, k), fn, join(path, k)) for k, x in v.items()}
    return v


def describe(errors, n=5):
    return "; ".join(f"{e['path']}: {e['message']}" if e["path"] else e["message"] for e in errors[:n])
