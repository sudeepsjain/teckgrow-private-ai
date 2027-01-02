"""Find, install, load and remove packages.

A package is a folder with a `package.json` and Python code. It can hold:

  connectors  each brings one source's data in: a folder of statements, or an MCP server.
              A connector declares the record types it provides and what it may touch.
  agents      each answers questions from record types it declares it needs. An agent
              never reads a source itself, so a new connector (say, a broker's MCP server)
              feeds existing agents with no change to them.

Packages are published in their own repository (teckgrow-agents) as zips. A person downloads
one and adds it here: the tool unpacks it into a staging folder, checks the manifest, and shows
what each agent reads and each connector may reach before anything is installed or run.

What the core enforces: an agent gets only the record types it declared, from sources whose
consent is live; an MCP connector can call only the tools and argument values its manifest
allows, and only on the hosts it declares. What it can't yet enforce: a package's own Python
code runs with your permissions, so add packages only from a source you trust.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import re
import shutil
import subprocess
import secrets
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from . import __version__, audit, datatypes, paths
from .agent_api import BaseAgent, Context
from .download import extract_zip, sha256
from .store import Store

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")         # a short key ("holdings") or a catalogue id
SETTING_TYPES = ("choice", "number", "text", "toggle")
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
V2 = "0.4.0"                                              # the first core that reads manifest v2
REQUIRED = ("id", "name", "version", "description", "permissions")
KINDS = ("folder", "mcp", "api")


class PackageError(Exception):
    pass


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def validate(m: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in REQUIRED if k not in m]
    if "id" in m and not ID_RE.match(m["id"]):
        errs.append("id must be 3-40 lowercase letters, digits or hyphens")
    if m.get("min_core") and _ver(m["min_core"]) > _ver(__version__):
        errs.append(f"needs core {m['min_core']} or later (this is {__version__})")
    if "large_model" not in (m.get("permissions") or {}):
        errs.append("permissions.large_model must be declared")
    if not m.get("connectors") and not m.get("agents"):
        errs.append("a package needs at least one connector or agent")
    for c in m.get("connectors", []):
        where = f"connector {c.get('id', '?')}"
        for k in ("id", "name", "kind", "entry", "provides", "description"):
            if k not in c:
                errs.append(f"{where}: missing '{k}'")
        if c.get("id") and not ID_RE.match(c["id"]):
            errs.append(f"{where}: bad id")
        if c.get("kind") not in KINDS:
            errs.append(f"{where}: kind must be one of {KINDS}")
        errs += [f"{where}: bad record type {t!r}" for t in c.get("provides", []) if not _type_ok(t, m)]
        errs += _check_refresh_options(c.get("refresh_options", []), where)
        if "email" in c:
            errs += _check_email(c["email"], c.get("kind"), where)
        if c.get("kind") == "api":
            errs += _check_api(c.get("api"), where)
        if c.get("kind") == "mcp":
            mcp = c.get("mcp") or {}
            url = mcp.get("url", "")
            if urlparse(url).scheme != "https" or urlparse(url).hostname not in mcp.get("hosts", []):
                errs.append(f"{where}: mcp.url must be https and its host listed in mcp.hosts")
            allow = mcp.get("allow")
            if not isinstance(allow, dict) or not allow:
                errs.append(f"{where}: mcp.allow must list the tools it may call")
            else:
                for tool, args in allow.items():
                    if not isinstance(args, dict) or any(v != "*" and not isinstance(v, list) for v in args.values()):
                        errs.append(f"{where}: mcp.allow.{tool} must map each argument to a list of values or '*'")
    for a in m.get("agents", []):
        where = f"agent {a.get('id', '?')}"
        for k in ("id", "name", "entry", "needs", "description"):
            if k not in a:
                errs.append(f"{where}: missing '{k}'")
        if a.get("id") and not ID_RE.match(a["id"]):
            errs.append(f"{where}: bad id")
        errs += _check_needs(a.get("needs", []), where, m)
        errs += _check_settings(a.get("settings", {}), where)
        perms = a.get("permissions") or {}
        if not isinstance(perms, dict):
            errs.append(f"{where}: permissions must be an object")
        else:
            net = perms.get("network", "none")
            if net != "none" and not (isinstance(net, list) and net and all(isinstance(h, str) and HOST_RE.match(h) for h in net)):
                errs.append(f"{where}: permissions.network must be \"none\" or a list of host names")
            if perms.get("act", "never") != "never":
                errs.append(f"{where}: permissions.act must be \"never\": agents can't act on your behalf")
        if a.get("color") and not re.match(r"^#[0-9a-fA-F]{6}$", str(a["color"])):
            errs.append(f"{where}: color must look like #2457c5")
    if "types" in m:
        errs += datatypes.validate_package_types(m["types"])
    if _is_v2(m) and _ver(m.get("min_core") or "0") < _ver(V2):
        errs.append(f"uses manifest v2 (needs with purposes, settings or types), so min_core must be {V2} or later")
    smp = m.get("sample") or {}
    exp = smp.get("expect", {})
    if not isinstance(exp, dict):
        errs.append('sample.expect must map connector ids to {"type": count}')
    else:
        for cid, want in exp.items():
            if cid not in (smp.get("folders") or {}):
                errs.append(f"sample.expect: {cid!r} has no sample folder")
            elif not isinstance(want, dict) or not all(isinstance(n, int) and n >= 0 for n in want.values()):
                errs.append(f'sample.expect.{cid}: give {{"type": count}} with whole numbers')
    for r in m.get("requires", []):
        if not re.match(r"^[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,\-]+\])?([<>=!~]=?[\w.*]+)?(,[<>=!~]=?[\w.*]+)*$", r):
            errs.append(f"unusual requirement: {r!r}")
    return errs


def _check_refresh_options(opts, where: str) -> list[str]:
    """Values the person types each time they read a source. A secret one can offer to be
    remembered on this PC ("remember"), and keep several values to try in turn ("several")."""
    if not isinstance(opts, list):
        return [f"{where}: refresh_options must be a list"]
    errs, seen = [], set()
    for o in opts:
        if not isinstance(o, dict) or not o.get("id") or not o.get("label"):
            errs.append(f"{where}: each refresh option needs an id and a label")
            continue
        if not re.match(r"^[a-z][a-z0-9_]{0,31}$", str(o["id"])) or o["id"] in seen:
            errs.append(f"{where}: refresh option id {o['id']!r} must be short, lower case and unique")
        seen.add(o["id"])
        if o.get("remember") and not o.get("secret"):
            errs.append(f"{where}: only a secret refresh option can be remembered")
        if o.get("several") and not o.get("remember"):
            errs.append(f"{where}: \"several\" needs \"remember\"")
        if "help" in o and not isinstance(o["help"], str):
            errs.append(f"{where}: refresh option help must be text")
    return errs


def _check_email(e, kind, where: str) -> list[str]:
    """A file connector's "email" block: it can also arrive by Gmail, and these are the suggested
    senders, subject, attachment pattern and how many of the newest emails to read."""
    from . import gmail
    if kind != "folder":
        return [f"{where}: only a connector that reads files can arrive by email"]
    if not isinstance(e, dict):
        return [f"{where}: email must be an object"]
    errs = []
    senders = e.get("senders", [])
    if not isinstance(senders, list) or any(not isinstance(s, str) or not (gmail.ADDR_RE.match(s.lower()) or gmail.DOMAIN_RE.match(s.lower()))
                                            for s in senders):
        errs.append(f"{where}: email.senders must list email addresses or domains")
    for k in ("subject", "attachments", "help"):
        if k in e and not isinstance(e[k], str):
            errs.append(f"{where}: email.{k} must be text")
    if any(x in str(e.get("attachments", "")) for x in ("/", "\\", "..")):
        errs.append(f"{where}: email.attachments is a file pattern such as *.pdf, without folders")
    if "newest" in e and not (isinstance(e["newest"], int) and 1 <= e["newest"] <= gmail.MAX_MESSAGES):
        errs.append(f"{where}: email.newest must be 1 to {gmail.MAX_MESSAGES}")
    if "days" in e and not (isinstance(e["days"], int) and 1 <= e["days"] <= gmail.MAX_DAYS):
        errs.append(f"{where}: email.days must be 1 to {gmail.MAX_DAYS}")
    return errs


def _check_api(api, where: str) -> list[str]:
    """An API connector: https address on a declared host, a sign-in type the core knows, and the
    paths (and query values) it may read. Only GET is ever sent."""
    from . import api_link
    if not isinstance(api, dict):
        return [f"{where}: an api connector needs an \"api\" block"]
    errs = []
    hosts = api.get("hosts") or []
    if not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) and HOST_RE.match(h) for h in hosts):
        errs.append(f"{where}: api.hosts must list host names")
    u = urlparse(str(api.get("base", "")))
    if u.scheme != "https" or u.hostname not in hosts or u.query or u.fragment:
        errs.append(f"{where}: api.base must be an https address on one of api.hosts")
    auth = api.get("auth") or {}
    if auth.get("type") not in api_link.AUTH_TYPES:
        errs.append(f"{where}: api.auth.type must be one of {api_link.AUTH_TYPES}")
    if auth.get("type") == "header-key":
        if not re.match(r"^[A-Za-z][A-Za-z0-9-]{0,40}$", str(auth.get("header", "Authorization"))) or "{key}" not in str(auth.get("format", "{key}")):
            errs.append(f"{where}: api.auth needs a header name and a format containing {{key}}")
    allow = api.get("allow")
    if not isinstance(allow, dict) or not allow:
        errs.append(f"{where}: api.allow must list the paths it may read")
    else:
        for path, rules in allow.items():
            if not re.match(r"^/[A-Za-z0-9/_.-]*$", path) or ".." in path:
                errs.append(f"{where}: api.allow path {path!r} must be a plain path such as /portfolio/holdings")
            if not isinstance(rules, dict) or any(v != "*" and not isinstance(v, list) for v in rules.values()):
                errs.append(f"{where}: api.allow.{path} must map each query parameter to a list of values or '*'")
    return errs


def _type_ok(t, m: dict) -> bool:
    if not isinstance(t, str):
        return False
    if datatypes.ID_RE.match(t):
        ids = {d["id"] for d in datatypes.core().values()} | {d.get("id") for d in (m.get("types") or {}).values()
                                                              if isinstance(d, dict)}
        return t in ids
    return bool(TYPE_RE.match(t))


def _is_v2(m: dict) -> bool:
    return bool(m.get("types")) or any(isinstance(n, dict) for a in m.get("agents", []) for n in a.get("needs", [])) \
        or any(a.get("settings") for a in m.get("agents", []))


def _check_needs(needs, where: str, m: dict) -> list[str]:
    if not isinstance(needs, list) or not needs:
        return [f"{where}: needs must list at least one kind of data"]
    errs, seen = [], set()
    for n in needs:
        t = n.get("type") if isinstance(n, dict) else n
        if not _type_ok(t, m):
            errs.append(f"{where}: bad or unknown record type {t!r}")
            continue
        if t in seen:
            errs.append(f"{where}: {t} is listed twice")
        seen.add(t)
        if isinstance(n, dict):
            if "required" in n and not isinstance(n["required"], bool):
                errs.append(f"{where}: {t}.required must be true or false")
            if len(str(n.get("purpose", ""))) > 120:
                errs.append(f"{where}: {t}.purpose must be 120 characters or fewer")
    return errs


def _check_settings(settings, where: str) -> list[str]:
    if not isinstance(settings, dict):
        return [f"{where}: settings must map a name to a field"]
    errs = []
    for k, f in settings.items():
        w = f"{where}: setting {k}"
        if not re.match(r"^[a-z][a-z0-9_]{0,39}$", k) or not isinstance(f, dict):
            errs.append(f"{w}: bad name or definition")
            continue
        if f.get("type") not in SETTING_TYPES:
            errs.append(f"{w}: type must be one of {', '.join(SETTING_TYPES)}")
            continue
        if not f.get("label"):
            errs.append(f"{w}: missing label")
        if f["type"] == "choice" and not (isinstance(f.get("options"), list) and f["options"]):
            errs.append(f"{w}: a choice needs options")
        if "default" not in f:
            errs.append(f"{w}: missing default")
        elif setting_problem(f, f["default"]):
            errs.append(f"{w}: default {setting_problem(f, f['default'])}")
    return errs


def setting_problem(f: dict, v) -> str:
    """Why a value doesn't fit a setting's definition ("" if it does)."""
    t = f.get("type")
    if t == "toggle":
        return "" if isinstance(v, bool) else "must be on or off"
    if t == "choice":
        return "" if v in f.get("options", []) else "must be one of " + ", ".join(map(str, f.get("options", [])))
    if t == "number":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "must be a number"
        if "min" in f and v < f["min"] or "max" in f and v > f["max"]:
            return f"must be between {f.get('min', '…')} and {f.get('max', '…')}"
        return ""
    return "" if isinstance(v, str) and len(v) <= 200 else "must be text of 200 characters or fewer"


def slots(a: dict, cat: dict | None = None) -> list[dict]:
    """An agent's needs as one entry per kind of data: key, required, purpose.
    In a 0.3 manifest needs are plain strings, so required is None: not stated."""
    out = []
    for n in a.get("needs", []):
        if isinstance(n, dict):
            out.append({"type": datatypes.key(n["type"], cat), "required": n.get("required", True),
                        "purpose": n.get("purpose", "")})
        else:
            out.append({"type": datatypes.key(n, cat), "required": None, "purpose": ""})
    return out


# ---- adding a package from a zip or a folder ----------------------------------------------
STAGING_HOURS = 2
MAX_UPLOAD = 50 * 2**20          # the zip itself
MAX_UNPACKED = 200 * 2**20       # what it expands to: refuses zip bombs
MAX_FILES = 3000
TOKEN_RE = re.compile(r"^[0-9a-f]{16}$")


def installed() -> dict[str, dict]:
    out = {}
    if paths.PACKAGES.exists():
        for d in sorted(paths.PACKAGES.iterdir()):
            mf = d / "package.json"
            if mf.exists():
                out[d.name] = json.loads(mf.read_text(encoding="utf-8"))
    return out


def install_info(package_id: str) -> dict:
    """When and from what file a package was added."""
    f = paths.PACKAGES / package_id / ".install.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def connectors() -> dict[str, dict]:
    """Every installed connector: id -> its manifest entry, plus the package it belongs to.
    `provides` is given as short keys, however the manifest names the types."""
    cat = datatypes.catalogue()
    return {c["id"]: {**c, "package": pid, "provides": [datatypes.key(t, cat) for t in c.get("provides", [])]}
            for pid, m in installed().items() for c in m.get("connectors", [])}


def agents_meta() -> dict[str, dict]:
    """Every installed agent. `needs` is a list of short keys (what 0.3 code expects); `slots` has
    the same kinds of data with whether each is required and why the agent wants it."""
    cat = datatypes.catalogue()
    out = {}
    for pid, m in installed().items():
        for a in m.get("agents", []):
            sl = slots(a, cat)
            perms = a.get("permissions") or {}
            out[a["id"]] = {**a, "package": pid, "large_model": perms.get("large_model", m["permissions"]["large_model"]),
                            "needs": [s["type"] for s in sl], "slots": sl, "settings": a.get("settings") or {},
                            "network": perms.get("network", "none"), "author": m.get("author"),
                            "package_name": m.get("name"), "package_version": m.get("version")}
    return out


def _pip_install(reqs: list[str]) -> None:
    if not reqs:
        return
    uv = paths.BIN / "uv.exe"
    if uv.exists():
        cmd = [str(uv), "pip", "install", "--python", sys.executable, *reqs]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", *reqs]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise PackageError("Couldn't install the package's Python dependencies:\n" + (r.stdout + r.stderr)[-600:])


def _staging() -> Path:
    d = paths.HOME / "staging"
    d.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - STAGING_HOURS * 3600
    for old in d.iterdir():
        if old.stat().st_mtime < cutoff:
            shutil.rmtree(old, ignore_errors=True)
    return d


def _manifests(root: Path) -> list[Path]:
    """package.json files up to three folders deep: a package zip, a GitHub 'Download ZIP' of one
    package (one wrapping folder), or of the whole agents repository (folder/packages/<id>/)."""
    found: list[Path] = []
    for depth in range(4):
        for p in sorted(root.glob("/".join(["*"] * depth + ["package.json"]))):
            if p.is_file() and not any(f.parent in p.parents for f in found):    # not inside a package already found
                found.append(p)
    return found


def _check_zip(z: Path) -> None:
    if z.stat().st_size > MAX_UPLOAD:
        raise PackageError(f"That file is larger than {MAX_UPLOAD // 2**20} MB, which no agent package needs.")
    if not zipfile.is_zipfile(z):
        raise PackageError("That isn't a zip file. Agent packages are .zip files.")
    with zipfile.ZipFile(z) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise PackageError("That zip expands to far more than an agent package should, so it wasn't opened.")


def _summary(m: dict, mf: Path, have: dict) -> dict:
    errs = validate(m)
    root = mf.parent
    for part in m.get("connectors", []) + m.get("agents", []):
        entry = part.get("entry", "")
        target = (root / entry).resolve()
        if not entry or root.resolve() not in target.parents or not target.is_file():
            errs.append(f"{part.get('id', '?')}: its code file {entry!r} isn't in the package")
    others = {k: v for k, v in have.items() if k != m.get("id")}
    taken = {x["id"]: pid for pid, o in others.items() for x in o.get("connectors", []) + o.get("agents", [])}
    errs += [f"{x['id']!r} is already used by the installed package {taken[x['id']]!r}"
             for x in m.get("connectors", []) + m.get("agents", []) if x.get("id") in taken]
    old = have.get(m.get("id"), {}).get("version")
    cat = {**datatypes.catalogue(), **{k: {**d, "key": k} for k, d in (m.get("types") or {}).items() if isinstance(d, dict)}}
    if old and not errs and _ver(m["version"]) < _ver(old):
        errs.append(f"version {m['version']} is older than the installed {old}")
    return {"id": m.get("id"), "name": m.get("name"), "version": m.get("version"), "author": m.get("author"),
            "category": m.get("category"), "description": m.get("description"),
            "agents": [{**a, "needs": [sl["type"] for sl in slots(a, cat)], "slots": slots(a, cat)} for a in m.get("agents", [])],
            "connectors": [{**c, "provides": [datatypes.key(t, cat) for t in c.get("provides", [])]} for c in m.get("connectors", [])],
            "permissions": m.get("permissions", {}), "requires": m.get("requires", []),
            "sample_note": (m.get("sample") or {}).get("note", ""), "installed_version": old,
            "errors": errs, "folder": mf.parent.as_posix()}


def inspect(src: Path, name: str | None = None) -> dict:
    """Unpack a package zip (or copy a folder) into a staging area and say what it contains and may
    do. Nothing is installed or run: the person reads this first, then installs."""
    src = Path(src)
    token = secrets.token_hex(8)
    stage = _staging() / token
    unpacked = stage / "x"
    digest = None
    if src.is_dir():
        shutil.copytree(src, unpacked, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
    else:
        _check_zip(src)
        digest = sha256(src)
        try:
            extract_zip(src, unpacked)
        except ValueError as e:
            shutil.rmtree(stage, ignore_errors=True)
            raise PackageError(str(e)) from None
    found = _manifests(unpacked)
    if not found:
        shutil.rmtree(stage, ignore_errors=True)
        raise PackageError("There's no package.json in it, so it isn't a TeckGrow agent package.")
    have = installed()
    pkgs = []
    for mf in found:
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            pkgs.append({"id": None, "name": mf.parent.name, "errors": [f"package.json can't be read: {e}"],
                         "folder": mf.parent.as_posix()})
            continue
        pkgs.append(_summary(m, mf, have))
    preview = {"token": token, "file": name or src.name, "sha256": digest, "packages": pkgs}
    (stage / "preview.json").write_text(json.dumps(preview), encoding="utf-8")
    return preview


def discard(token: str) -> None:
    if TOKEN_RE.match(token or ""):
        shutil.rmtree(_staging() / token, ignore_errors=True)


def install_staged(token: str, ids: list[str], report=lambda m, f=None: None,
                   skip_requirements: bool = False) -> list[dict]:
    if not TOKEN_RE.match(token or ""):
        raise PackageError("Upload the package again.")
    stage = _staging() / token
    pf = stage / "preview.json"
    if not pf.exists():
        raise PackageError("That upload has expired. Upload the package again.")
    preview = json.loads(pf.read_text(encoding="utf-8"))
    done = []
    try:
        for pid in ids:
            p = next((x for x in preview["packages"] if x["id"] == pid), None)
            if not p:
                raise PackageError(f"{pid} isn't in that upload")
            folder = Path(p["folder"])
            m = json.loads((folder / "package.json").read_text(encoding="utf-8"))
            errs = _summary(m, folder / "package.json", installed())["errors"]      # again, at install time
            if errs:
                raise PackageError(f"{m.get('name', pid)} can't be installed: " + "; ".join(errs))
            if not skip_requirements and m.get("requires"):
                report(f"Installing what {m['name']} needs ({', '.join(m['requires'])})…", None)
                _pip_install(m["requires"])
            dest = paths.PACKAGES / pid
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(folder, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            (dest / ".install.json").write_text(json.dumps({
                "installed_at": datetime.now().isoformat(timespec="seconds"), "file": preview["file"],
                "sha256": preview["sha256"], "replaced": p.get("installed_version")}), encoding="utf-8")
            _unload(pid)
            audit.log("package_installed", package=pid, version=m["version"], file=preview["file"],
                      sha256=preview["sha256"], replaced=p.get("installed_version"))
            report(f"{m['name']} {m['version']} installed.", 1.0)
            done.append(m)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return done


def install_from(src: Path, report=lambda m, f=None: None, ids: list[str] | None = None,
                 skip_requirements: bool = False) -> list[dict]:
    """Inspect and install in one go (the command line, after its own prompt, and tests)."""
    preview = inspect(src)
    ids = ids or [p["id"] for p in preview["packages"]]
    return install_staged(preview["token"], ids, report, skip_requirements=skip_requirements)


def remove(package_id: str, delete_data: bool = False) -> None:
    from . import connections
    dest = paths.PACKAGES / package_id
    if not ID_RE.match(package_id) or not dest.exists():
        raise PackageError(f"{package_id} isn't installed")
    m = installed()[package_id]
    for conn in connections.all_connections():
        if conn["connector"] in {c["id"] for c in m.get("connectors", [])}:
            connections.revoke(conn["id"], reason="package removed")
    shutil.rmtree(dest)
    _unload(package_id)
    audit.log("package_removed", package=package_id, version=m.get("version"), deleted_data=delete_data)
    if delete_data:
        for a in m.get("agents", []):
            shutil.rmtree(paths.DATA / "agents" / a["id"], ignore_errors=True)
            from . import agent_config
            agent_config.forget_agent(a["id"])


# ---- loading -----------------------------------------------------------------------------
_modules: dict[str, object] = {}
_agents: dict[str, BaseAgent] = {}


def _pkg_name(package_id: str) -> str:
    return "tgp_" + package_id.replace("-", "_")


def _unload(package_id: str) -> None:
    pkg = _pkg_name(package_id)
    for k in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
        del sys.modules[k]
    for k in [k for k, v in _modules.items() if k.startswith(package_id + ":")]:
        del _modules[k]
    for k in [k for k, a in _agents.items() if a.ctx.package == package_id]:
        del _agents[k]


def _import(package_id: str, entry: str):
    key = f"{package_id}:{entry}"
    if key in _modules:
        return _modules[key]
    root = paths.PACKAGES / package_id
    pkg = _pkg_name(package_id)
    if pkg not in sys.modules:
        spec = importlib.util.spec_from_file_location(pkg, root / "__init__.py", submodule_search_locations=[str(root)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[pkg] = module
        spec.loader.exec_module(module)
    mod = importlib.import_module(f"{pkg}." + entry.removesuffix(".py").replace("/", "."))
    _modules[key] = mod
    return mod


def connector_module(connector_id: str):
    meta = connectors().get(connector_id)
    if not meta:
        raise PackageError(f"connector {connector_id} isn't installed")
    return meta, _import(meta["package"], meta["entry"])


def load_agent(agent_id: str) -> BaseAgent:
    if agent_id in _agents:
        return _agents[agent_id]
    meta = agents_meta().get(agent_id)
    if not meta:
        raise PackageError(f"agent {agent_id} isn't installed")
    mod = _import(meta["package"], meta["entry"])
    agent = mod.Agent(Context(agent_id=agent_id, package=meta["package"], root=paths.PACKAGES / meta["package"],
                              store=Store(agent_id)))
    agent.manifest = meta
    agent.needs = list(meta["needs"])
    agent.name = meta.get("name", agent.name)
    _agents[agent_id] = agent
    return agent


def sample_folders(package_id: str) -> dict[str, Path]:
    """connector id -> the package's made-up sample folder for it."""
    m = installed()[package_id]
    root = paths.PACKAGES / package_id
    return {cid: root / rel for cid, rel in (m.get("sample") or {}).get("folders", {}).items()}


def sample_options(package_id: str) -> dict[str, dict]:
    """connector id -> refresh options for the sample (e.g. the made-up CAS password)."""
    return (installed()[package_id].get("sample") or {}).get("options", {})
