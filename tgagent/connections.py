"""Your sources, and the consent behind each one.

A connection is one source you've added: a connector (the parser) plus the way its data arrives
(its transport): a folder you chose, emails in your Gmail that match a search you approved, an
MCP server, or a company's API. Folder and Gmail sources hand files to the same parser. Like an Account Aggregator consent, each states:

    sees      the record types it brings in, from that one place
    can_do    "read" - nothing in this version can act on your behalf
    purpose   why it is being read
    expires   until when; after that, agents can't use its records and it won't refresh
    revoke    any time: the connection, its records and any stored sign-in are deleted

Every consent, refresh and revocation goes into the audit log.
"""
from __future__ import annotations

import json
import secrets
import shutil
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import agent_config, api_link, audit, datatypes, gmail, mcp_link, packages, paths, records, store

EXPIRY_DAYS = (30, 90, 365)
MAX_FILES = 500


class ConnectionError_(Exception):
    pass


# ---- the registry ------------------------------------------------------------------------
def all_connections() -> list[dict]:
    if not paths.CONNECTIONS.exists():
        return []
    return json.loads(paths.CONNECTIONS.read_text(encoding="utf-8")).get("connections", [])


def _save_all(conns: list[dict]) -> None:
    paths.ensure()
    tmp = paths.CONNECTIONS.with_suffix(".tmp")
    tmp.write_text(json.dumps({"connections": conns}, indent=2), encoding="utf-8")
    tmp.replace(paths.CONNECTIONS)


def get(conn_id: str) -> dict:
    c = next((c for c in all_connections() if c["id"] == conn_id), None)
    if not c:
        raise ConnectionError_(f"no source {conn_id}")
    return c


def _update(conn_id: str, **changes) -> dict:
    conns = all_connections()
    for c in conns:
        if c["id"] == conn_id:
            c.update(changes)
            _save_all(conns)
            return c
    raise ConnectionError_(f"no source {conn_id}")


def consent_live(c: dict, today: date | None = None) -> bool:
    return (today or date.today()).isoformat() <= c["consent"]["expires"]


def live() -> list[dict]:
    """Connections whose consent is still in force."""
    return [c for c in all_connections() if consent_live(c)]


def transport(c: dict) -> str:
    """How a source's data arrives: folder, gmail, mcp or api (0.4 sources have only a kind)."""
    return c.get("transport") or (c.get("kind") if c.get("kind") in ("mcp", "api") else "folder")


def transports(meta: dict) -> list[str]:
    """The ways a connector's data can arrive. A file parser reads a folder, and Gmail too if its
    manifest has an "email" block (which also suggests the senders to search for)."""
    if meta["kind"] in ("mcp", "api"):
        return [meta["kind"]]
    return ["folder", "gmail"] if isinstance(meta.get("email"), dict) else ["folder"]


def _attachments(meta: dict) -> str:
    return (meta.get("email") or {}).get("attachments") or meta.get("folder", {}).get("pattern") or "*"


def _default_how(meta: dict) -> str:
    return meta["kind"] if meta["kind"] in ("mcp", "api") else "folder"


def describe(meta: dict, config: dict, how: str = "") -> str:
    how = how or _default_how(meta)
    if how == "api":
        return f"the API at {meta['api']['base']}"
    if how == "gmail":
        return gmail.describe(config)
    if how == "folder":
        return f"files matching {config.get('pattern', '*')} in {config['path']} (not its subfolders)"
    return f"the MCP server at {meta['mcp']['url']}"


def consent_text(meta: dict, config: dict, how: str = "") -> dict:
    """What the consent screen shows, generated from the manifest, so it can't say less than the code does."""
    how = how or _default_how(meta)
    out = {"sees": meta["provides"], "where": describe(meta, config, how), "can_do": "Read only",
           "network": {"folder": "None", "gmail": ", ".join(gmail.HOSTS)}.get(how) or ", ".join(meta[how]["hosts"]),
           "purpose": meta.get("purpose", f"Let your agents answer questions using your {meta['name'].lower()}.")}
    if how == "gmail":
        out["never"] = "Send, delete, label or change mail; open emails outside this search or from other senders"
        out["note"] = ("Google's permission (gmail.readonly) would let this tool read any of your mail; Google has "
                       "none narrower that can read attachments. This tool itself runs only the search above and "
                       "checks each email's sender before downloading anything.")
    if how == "api":
        def q(rules):
            return "(" + ", ".join(f"{k}: any" if v == "*" else f"{k}: " + " | ".join(map(str, v))
                                   for k, v in rules.items()) + ")" if rules else ""
        out["tools"] = [f"GET {p}{q(r or {})}" for p, r in meta["api"]["allow"].items()]
        out["never"] = meta["api"].get("never", "Anything not listed above: only these reads are ever sent")
        if meta["api"]["auth"]["type"] == "kite-connect":
            out["note"] = ("You sign in on Kite's own page; this tool never sees your Kite password. Your API key and "
                           "secret are stored encrypted on this PC. Kite ends the sign-in every morning.")
    if meta["kind"] == "mcp":
        def arg(k, v):
            return f"{k}: any" if v == "*" else f"{k}: " + " | ".join(map(str, v))
        out["tools"] = [f"{t}(" + ", ".join(arg(k, v) for k, v in a.items()) + ")"
                        for t, a in meta["mcp"]["allow"].items()]
        out["never"] = meta["mcp"].get("never", "Anything not listed above, such as placing or changing orders")
    return out


def clean_config(meta: dict, config: dict, how: str) -> dict:
    """Check where a source reads from, as the person typed it."""
    if how not in transports(meta):
        raise ConnectionError_(f"{meta['name']} can't arrive by {how}.")
    config = dict(config or {})
    if how == "gmail":
        try:
            return gmail.clean_config(config, meta.get("email") or {}, _attachments(meta))
        except gmail.GmailError as e:
            raise ConnectionError_(str(e)) from None
    if how == "folder":
        folder = Path(config.get("path") or "").expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise ConnectionError_("Choose an existing folder (a full path, such as D:\\Statements).")
        config = {"path": str(folder.resolve()),
                  "pattern": (config.get("pattern") or meta.get("folder", {}).get("pattern") or "*").strip()}
        if any(x in config["pattern"] for x in ("/", "\\", "..")):
            raise ConnectionError_("The file pattern can't contain a folder, such as *.csv or statement*.pdf.")
    elif how == "api":
        config = {"url": meta["api"]["base"]}          # fixed by the manifest; the keys are stored apart
        if meta["api"]["auth"]["type"] == "kite-connect":
            config["port"] = api_link.KITE_PORT
    else:
        config = {"url": meta["mcp"]["url"]}           # fixed by the manifest; not editable
    return config


def add(connector_id: str, config: dict, label: str = "", expires_days: int = 90, purpose: str = "",
        agents: list[str] | None = None, how: str = "") -> dict:
    """Add a source. `how`: folder, gmail or mcp (default: the connector's own kind).
    `agents`: which agents it feeds (None: every agent that needs its data)."""
    meta = packages.connectors().get(connector_id)
    if not meta:
        raise ConnectionError_(f"connector {connector_id} isn't installed")
    if expires_days not in EXPIRY_DAYS:
        raise ConnectionError_(f"consent can last {', '.join(map(str, EXPIRY_DAYS))} days")
    how = how or transports(meta)[0]
    if how == "gmail" and not gmail.status()["connected"]:
        raise ConnectionError_("Connect Gmail in Setup first.")
    typed_keys = (config or {}).get("keys") or {}
    config = clean_config(meta, config, how)
    conn_id = "c-" + secrets.token_hex(4)
    if how == "api":
        try:
            api_link.save_keys(conn_id, meta["api"], typed_keys)       # encrypted, never in connections.json
        except api_link.APIError as e:
            raise ConnectionError_(str(e)) from None
    today = date.today()
    text = consent_text(meta, config, how)
    conn = {
        "id": conn_id, "connector": connector_id, "package": meta["package"],
        "label": (label or meta["name"]).strip()[:60], "kind": meta["kind"], "transport": how, "config": config,
        "consent": {**text, "purpose": purpose or text["purpose"], "granted": today.isoformat(),
                    "expires": (today + timedelta(days=expires_days)).isoformat()},
        "status": {"result": "never", "message": "Not read yet."},
    }
    others = all_connections()
    existing = {t: [x["id"] for x in others if t in (packages.connectors().get(x["connector"]) or {}).get("provides", [])]
                for t in meta["provides"]}
    _save_all(others + [conn])
    audit.log("consent_granted", connection=conn["id"], label=conn["label"], connector=connector_id,
              sees=meta["provides"], where=text["where"], expires=conn["consent"]["expires"])
    agent_config.on_new_source(conn["id"], meta["provides"],
                               {aid: m["needs"] for aid, m in packages.agents_meta().items()}, agents, existing)
    return conn


def renew(conn_id: str, expires_days: int = 90) -> dict:
    if expires_days not in EXPIRY_DAYS:
        raise ConnectionError_(f"consent can last {', '.join(map(str, EXPIRY_DAYS))} days")
    c = get(conn_id)
    consent = {**c["consent"], "granted": date.today().isoformat(),
               "expires": (date.today() + timedelta(days=expires_days)).isoformat()}
    audit.log("consent_renewed", connection=conn_id, expires=consent["expires"])
    return _update(conn_id, consent=consent)


def revoke(conn_id: str, reason: str = "you revoked it") -> None:
    c = get(conn_id)
    had = records.delete(conn_id)
    forget_options(conn_id, reason="the source was removed")
    meta = packages.connectors().get(c["connector"])
    if c["kind"] == "mcp" and meta and not any(x["connector"] == c["connector"] for x in all_connections()
                                               if x["id"] != conn_id):
        mcp_link.forget_login(meta)
    if transport(c) == "api":
        api_link.forget(meta, c)
    if transport(c) == "gmail" and not any(transport(x) == "gmail" for x in all_connections() if x["id"] != conn_id):
        gmail.disconnect(reason="your last Gmail source was revoked")      # nothing uses the sign-in now
    _save_all([x for x in all_connections() if x["id"] != conn_id])
    agent_config.on_revoke(conn_id)
    audit.log("consent_revoked", connection=conn_id, label=c["label"], records_deleted=had, reason=reason)


# ---- passwords remembered for a source ------------------------------------------------------
MAX_SAVED = 5


def _saved_file(conn_id: str) -> Path:
    return paths.OAUTH / f"src-{conn_id}.enc"


def saved_options(conn_id: str) -> dict[str, list[str]]:
    """Refresh options the person chose to remember for this source (for example a statement
    password), encrypted like the Gmail sign-in and API keys. Never sent anywhere."""
    f = _saved_file(conn_id)
    try:
        d = store.read(f) if f.exists() else {}
    except Exception:
        return {}
    return {k: [str(x) for x in v] for k, v in d.items() if isinstance(v, list)}


def saved_counts(conn_id: str) -> dict[str, int]:
    """How many values are remembered per option: what the screens may show (never the values)."""
    return {k: len(v) for k, v in saved_options(conn_id).items() if v}


def forget_options(conn_id: str, reason: str = "you asked") -> bool:
    f = _saved_file(conn_id)
    if not f.exists():
        return False
    f.unlink()
    audit.log("saved_passwords_forgotten", connection=conn_id, reason=reason)
    return True


def _with_saved(meta: dict, typed: dict, saved: dict) -> dict:
    """What the connector gets: each option's typed value, else its first saved one, and in
    options["_tries"][id] every value to try, typed first (a connector that tries them reports
    which opened each file as "_worked": {id: [index]})."""
    out, tries = dict(typed), {}
    for o in meta.get("refresh_options", []):
        i = o["id"]
        cand = ([typed[i]] if typed.get(i) else []) + [x for x in saved.get(i, []) if x != typed.get(i)]
        if cand:
            out[i], tries[i] = cand[0], cand
    if tries:
        out["_tries"] = tries
    return out


def _remember(conn_id: str, meta: dict, typed: dict, ids: list[str], worked: dict, files: list[dict]) -> list[str]:
    """Keep a typed value only once it has opened a file: a mistyped password is never saved."""
    opts = {o["id"]: o for o in meta.get("refresh_options", []) if o.get("remember") and o.get("secret")}
    saved, changed = saved_options(conn_id), []
    for i in ids:
        v = str(typed.get(i) or "")
        if i not in opts or not v:
            continue
        ok = 0 in worked.get(i, set()) if i in worked else (
            not saved.get(i) and any(f["status"] == "ok" for f in files))
        if not ok:
            continue
        cur = [x for x in saved.get(i, []) if x != v]
        saved[i] = ([v] + cur)[:MAX_SAVED] if opts[i].get("several") else [v]
        changed.append(i)
    if changed:
        store.write(_saved_file(conn_id), saved)
        audit.log("password_remembered", connection=conn_id, options=changed)     # never the value
    return changed


# ---- reading -----------------------------------------------------------------------------
def read_files(module, files: list[tuple[Path, str]], options: dict) -> tuple[dict, list[dict]]:
    """Run a connector's parser over files, whichever way they arrived. `files`: (path, what to
    call it in the report). Returns (records, per-file report)."""
    out: dict[str, list] = {}
    report = []
    for path, name in files:
        try:
            mine = module.detect(path)
        except Exception:
            mine = False
        if not mine:
            report.append({"file": name, "status": "ignored", "detail": "not this source's format"})
            continue
        try:
            got = module.parse(path, options)
        except Exception as e:
            report.append({"file": name, "status": "failed", "detail": str(e)[:300]})
            continue
        warn = [str(w)[:300] for w in (got.pop("_warnings", None) or [])][:5]   # things the person should check
        for oid, idx in (got.pop("_worked", None) or {}).items():             # which tried value opened it
            out.setdefault("_worked", {}).setdefault(oid, set()).update(idx if isinstance(idx, list) else [idx])
        for k, v in got.items():
            out.setdefault(k, []).extend(v if isinstance(v, list) else [v])
        row = {"file": name, "status": "ok",
               "detail": ", ".join(f"{len(v)} {k}" for k, v in got.items() if k != "identifiers")}
        if warn:
            row["warnings"] = warn
            row["detail"] += ". " + " ".join(warn)
        report.append(row)
    return out, report


def read_folder(module, folder: Path, pattern: str, options: dict) -> tuple[dict, list[dict]]:
    """Run a folder connector over the matching files. Returns (records, per-file report)."""
    files = sorted(p for p in folder.glob(pattern) if p.is_file())[:MAX_FILES]
    return read_files(module, [(p, p.name) for p in files], options)


def read_gmail(module, c: dict, options: dict, report) -> tuple[dict, list[dict]]:
    """Download the approved attachments to a private temporary folder, parse them, delete them."""
    (paths.HOME / "tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gmail-", dir=paths.HOME / "tmp") as tmp:
        files, rows = gmail.fetch_files(c["config"], Path(tmp), c["id"], report)
        recs, parsed = read_files(module, files, options)
    return recs, rows + parsed


def _health(report: list[dict], recs: dict) -> tuple[str, str]:
    ok = [r for r in report if r["status"] == "ok"]
    failed = [r for r in report if r["status"] == "failed"]
    n = sum(len(v) for k, v in recs.items() if k != "identifiers")
    if failed and not ok:
        return "broken", f"{len(failed)} file(s) look like this source but couldn't be read: {failed[0]['detail']}"
    if not ok:
        return "warning", "No files in this source's format were found."
    if failed:
        return "warning", f"{len(ok)} file(s) read; {len(failed)} couldn't be read."
    warned = [w for r in ok for w in r.get("warnings", [])]
    if warned:
        return "warning", f"{len(ok)} file(s) read. " + " ".join(dict.fromkeys(warned))
    if n == 0:
        return "warning", "The files were read but held no records."
    return "ok", f"{len(ok)} file(s) read."


def refresh(conn_id: str, options: dict | None = None, report=lambda m, f=None: None,
            mcp_server=None, api_opts: dict | None = None, remember: list[str] | None = None) -> dict:
    """Fetch a source again, replace its records, and let the agents that need them prepare.
    `remember`: ids of typed refresh options to keep, encrypted on this PC, once they've worked."""
    c = get(conn_id)
    if not consent_live(c):
        from .authority import expired_consent
        raise ConnectionError_(expired_consent(c["label"], c["consent"]["expires"]))
    meta, module = packages.connector_module(c["connector"])
    typed = {k: v for k, v in (options or {}).items() if not str(k).startswith("_")}
    options = _with_saved(meta, typed, saved_options(conn_id))
    t0 = time.perf_counter()
    files, calls = [], []
    try:
        if transport(c) == "folder":
            report(f"Reading {c['label']}…", None)
            folder = Path(c["config"]["path"])
            if not folder.is_dir():
                raise ConnectionError_(f"The folder {folder} no longer exists.")
            recs, files = read_folder(module, folder, c["config"]["pattern"], options or {})
            result, message = _health(files, recs)
        elif transport(c) == "gmail":
            report(f"Reading {c['label']} from Gmail…", None)
            recs, files = read_gmail(module, c, options or {}, report)
            result, message = _health(files, recs)
            message = message.replace("file(s)", "attachment(s)").replace("No files in this source's format were found.",
                                                                          "No attachments in this source's format were found.")
        elif transport(c) == "api":
            report(f"Connecting to {c['label']}…", None)
            recs, calls = api_link.fetch(meta, module, c, report, **(api_opts or {}))
            n = sum(len(v) for k, v in recs.items() if k != "identifiers")
            result, message = ("ok", f"{n} records fetched.") if n else ("warning", "The API returned no records.")
        else:
            report(f"Connecting to {c['label']}…", None)
            recs, calls = mcp_link.fetch(meta, module, c, report, server=mcp_server)
            n = sum(len(v) for k, v in recs.items() if k != "identifiers")
            result, message = ("ok", f"{n} records fetched.") if n else ("warning", "The server returned no records.")
    except (mcp_link.NotAllowed, mcp_link.MCPFailure, ConnectionError_, gmail.GmailError, api_link.APIError) as e:
        result, message, recs = "broken", str(e), None
    except Exception as e:                      # keep the old records; say what went wrong
        result, message, recs = "broken", f"{type(e).__name__}: {e}"[:300], None
    if result == "broken" and files and not any(f["status"] == "ok" for f in files):
        recs = None                             # every file failed (a mistyped password): keep the old records too
        message += " The records from the last good read are kept."
    worked = (recs or {}).pop("_worked", {}) if isinstance(recs, dict) else {}
    if remember and _remember(conn_id, meta, typed, remember, worked, files):
        message += " The password is remembered on this PC."
    keep = [t for t in meta["provides"]]
    skipped = {}
    if recs is not None:
        undeclared = sorted(set(recs) - set(keep))
        recs = {k: v for k, v in recs.items() if k in keep}     # a connector can't add types it didn't declare
        recs, skipped = datatypes.check(recs)                   # nor records that don't fit their type
        records.save(c, recs)
        if undeclared:
            message += f" Ignored undeclared record types: {', '.join(undeclared)}."
        if skipped:
            message += " " + datatypes.describe_skipped(skipped)
            if result == "ok":
                result = "warning"
    status = {"result": result, "message": message, "at": datetime.now().isoformat(timespec="seconds"),
              "counts": records.counts(conn_id), "files": files, "calls": calls,
              "skipped": {t: s["count"] for t, s in skipped.items()}}
    _update(conn_id, status=status)
    audit.log("refresh", connection=conn_id, label=c["label"], result=result, counts=status["counts"],
              seconds=round(time.perf_counter() - t0, 1))
    prepared = prepare_agents(set(meta["provides"]), report) if recs is not None else {}
    return {**status, "prepared": prepared}


def prepare_agents(types: set[str], report=lambda m, f=None: None) -> dict:
    """Let every agent that needs one of these record types derive what it needs (e.g. sort
    transactions with the small model). Agents that fail don't stop the others."""
    out = {}
    conns = live()
    for aid, meta in packages.agents_meta().items():
        if not types & set(meta["needs"]):
            continue
        try:
            agent = packages.load_agent(aid)
            data = records.for_agent(agent, conns)
            report(f"{agent.name} is preparing…", None)
            out[aid] = agent.prepare(data, report) or {}
        except Exception as e:
            out[aid] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return out


# ---- sample data -------------------------------------------------------------------------
def is_sample(c: dict) -> bool:
    """A source made from a package's made-up sample (its folder is under samples/)."""
    try:
        return Path(c.get("config", {}).get("path", "")).resolve().is_relative_to(paths.SAMPLES.resolve())
    except (OSError, ValueError):
        return False


def add_sample(package_id: str, cid: str, agents: list[str] | None = None, report=lambda m, f=None: None) -> dict:
    """Copy one connector's made-up sample to its own folder, add a source for it and read it.
    `agents`: which agents it feeds (None: every agent that needs its data)."""
    src = packages.sample_folders(package_id)[cid]
    dest = paths.SAMPLES / package_id / src.name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    for old in [c for c in all_connections() if c["connector"] == cid and c["config"].get("path") == str(dest)]:
        revoke(old["id"], reason="replaced by fresh sample data")
    conn = add(cid, {"path": str(dest)}, label=f"Sample: {packages.connectors()[cid]['name']}", expires_days=30,
               purpose="Try the tool with made-up data.", agents=agents)
    refresh(conn["id"], packages.sample_options(package_id).get(cid), report)
    return get(conn["id"])


def add_samples(package_id: str, report=lambda m, f=None: None) -> list[dict]:
    """Add a source for each of a package's made-up samples and read them."""
    return [add_sample(package_id, cid, report=report)["status"] for cid in packages.sample_folders(package_id)]


def sample_records(package_id: str, options: dict | None = None) -> dict:
    """A package's sample records, read straight from its sample folders without saving.
    Used by self-tests, which must never touch the person's own data."""
    data: dict[str, list] = {}
    fake = {"id": "selftest", "label": "Sample"}
    for cid, folder in packages.sample_folders(package_id).items():
        meta, module = packages.connector_module(cid)
        opts = (options or packages.sample_options(package_id)).get(cid, {})
        recs, _ = read_folder(module, folder, meta.get("folder", {}).get("pattern", "*"), opts)
        recs, _ = datatypes.check({k: v for k, v in recs.items() if k in meta["provides"]})
        for k, v in records.stamp(fake, recs).items():
            data.setdefault(k, []).extend(v)
    return data
