"""The catalogue of data types: what a record of each kind looks like.

Connectors bring records in and agents ask for them by type, so a type is the contract between
two packages that never know about each other. Each type has:

    id           versioned and global, such as "finance.holding/1"
    key          the short name records are stored under, such as "holdings" (what 0.3 packages use)
    label        what the screens call it: "Holdings"
    description  one line for people
    schema       the shape of one record: a small subset of JSON Schema (type, required,
                 properties, items, format "date", enum, maxLength)

The core ships the types in this folder. A package can add its own in package.json under
"types"; it can't change a core type. Records are checked when a source is read: a record that
doesn't fit its type is kept out, counted and explained, so agents never see it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+/[1-9][0-9]*$")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
JSON_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "array": list,
              "object": dict, "null": type(None)}

_core: dict[str, dict] | None = None


def core() -> dict[str, dict]:
    """key -> type document, for the types the core ships."""
    global _core
    if _core is None:
        _core = {}
        for f in sorted(HERE.glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            _core[d["key"]] = {**d, "origin": "core"}
    return _core


def catalogue() -> dict[str, dict]:
    """Core types plus those installed packages add."""
    from .. import packages     # late: packages imports this module
    out = dict(core())
    for pid, m in packages.installed().items():
        for key, d in (m.get("types") or {}).items():
            if key not in out:
                out[key] = {**d, "key": key, "origin": pid}
    return out


def key(t: str, cat: dict | None = None) -> str:
    """The short key for a type named either way: "finance.holding/1" or "holdings"."""
    if not ID_RE.match(t):
        return t
    for k, d in (cat if cat is not None else catalogue()).items():
        if d["id"] == t:
            return k
    return t


def label(t: str, cat: dict | None = None) -> str:
    d = (cat if cat is not None else catalogue()).get(key(t, cat))
    return d["label"] if d else t.replace("_", " ").capitalize()


def summary(cat: dict | None = None) -> dict[str, dict]:
    """What the screens need: key -> id, label, description, hidden."""
    return {k: {"id": d["id"], "label": d["label"], "description": d.get("description", ""), "hidden": d.get("hidden", False)}
            for k, d in (cat if cat is not None else catalogue()).items()}


# ---- checking records ----------------------------------------------------------------------
def _is(v, t) -> bool:
    if isinstance(t, list):
        return any(_is(v, x) for x in t)
    if t in ("number", "integer") and isinstance(v, bool):
        return False
    return isinstance(v, JSON_TYPES.get(t, object))


def problems(value, schema: dict, where: str = "") -> list[str]:
    """Why a value doesn't fit the schema (empty: it fits). Extra fields are allowed."""
    out = []
    t = schema.get("type")
    if t and not _is(value, t):
        return [f"{where or 'record'} should be {t if isinstance(t, str) else ' or '.join(t)}"]
    if isinstance(value, str):
        if schema.get("format") == "date" and not DATE_RE.match(value):
            out.append(f"{where or 'value'} should be a date (YYYY-MM-DD)")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(f"{where or 'value'} is longer than {schema['maxLength']} characters")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{where or 'value'} should be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, dict):
        for f in schema.get("required", []):
            if f not in value or value[f] is None:
                out.append(f"missing {f}")
        for f, sub in (schema.get("properties") or {}).items():
            if value.get(f) is not None:         # an empty optional field counts as absent
                out += problems(value[f], sub, f)
    if isinstance(value, list) and "items" in schema:
        for i, x in enumerate(value[:1000]):
            out += problems(x, schema["items"], f"{where}[{i}]")
    return out


def check(recs: dict[str, list], cat: dict | None = None) -> tuple[dict[str, list], dict[str, dict]]:
    """Split a source's records into those that fit their type and those kept out.
    Returns (kept, skipped) where skipped is {type: {"count": n, "reasons": [up to 3]}}.
    Types not in the catalogue (a 0.3 package's own) pass unchecked."""
    cat = cat if cat is not None else catalogue()
    kept, skipped = {}, {}
    for t, rows in recs.items():
        d = cat.get(t)
        if not d or not isinstance(rows, list):
            kept[t] = rows
            continue
        good = []
        for r in rows:
            p = problems(r, d["schema"])
            if p:
                s = skipped.setdefault(t, {"count": 0, "reasons": []})
                s["count"] += 1
                if len(s["reasons"]) < 3 and p[0] not in s["reasons"]:
                    s["reasons"].append(p[0])
            else:
                good.append(r)
        kept[t] = good
    return kept, skipped


def describe_skipped(skipped: dict[str, dict], cat: dict | None = None) -> str:
    if not skipped:
        return ""
    parts = [f"{s['count']} {label(t, cat).lower()} ({'; '.join(s['reasons'])})" for t, s in skipped.items()]
    return "Kept out records that don't fit their type: " + ", ".join(parts) + "."


def validate_package_types(types: dict) -> list[str]:
    """Checks for a package's own "types" block."""
    errs = []
    if not isinstance(types, dict):
        return ["types must map a short key to a type"]
    ids = {d["id"] for d in core().values()}
    for k, d in types.items():
        where = f"type {k}"
        if not KEY_RE.match(k):
            errs.append(f"{where}: key must be 2-40 lowercase letters, digits or underscores")
        if not isinstance(d, dict):
            errs.append(f"{where}: must be an object")
            continue
        if k in core():
            errs.append(f"{where}: the core already defines it; a package can't change a core type")
        if not ID_RE.match(str(d.get("id", ""))):
            errs.append(f"{where}: id must look like 'area.name/1'")
        elif d["id"] in ids:
            errs.append(f"{where}: id {d['id']} is a core type")
        for f in ("label", "schema"):
            if f not in d:
                errs.append(f"{where}: missing '{f}'")
        if "schema" in d and not isinstance(d["schema"], dict):
            errs.append(f"{where}: schema must be an object")
    return errs
