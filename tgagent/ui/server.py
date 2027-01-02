"""TeckGrow Private AI in your browser, served on 127.0.0.1 only: setup, then the chat, your agents
and your routines. A scheduler thread runs routines while this server is up.

It listens on a fixed port (8781 unless config.json's ui_port says otherwise), so the address
stays the same. A browser running under your own Windows account gets in by opening the address (checked with
ui/peer.py); any other browser or account needs the private link the app prints (a one-time token
in the URL). Either way the server sets a same-site cookie. That cookie holds this
copy's own secret, kept encrypted in keys/, so refreshing, a bookmark and reopening after a restart
keep working in that browser. Every API call must carry the cookie and a Host header naming this
machine, so other websites open in your browser can't reach the tool. Starting the app while this
copy already runs just opens the running one.
"""
from __future__ import annotations

import functools
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import (__version__, agent_config, api_link, audit, autostart, chat, connections, corrections, datatypes, gmail, hardware, llm, mcp_link,
               packages, paths, pipeline, plan, providers, routines, runtime, selftest, slm, snapshot, store, verify)
from ..artifacts import MODELS, RUNTIMES

STATIC = Path(__file__).resolve().parent / "static"
for _ext, _type in ((".woff2", "font/woff2"), (".svg", "image/svg+xml"), (".js", "text/javascript")):
    mimetypes.add_type(_type, _ext)       # the Windows registry can map these wrongly
TOKEN = secrets.token_urlsafe(24)          # this run's private link
DEFAULT_PORT = 8781                         # the model server uses 8780
COOKIE_NAME = "tg"                          # serve() makes it tg<port>: browsers share cookies across ports
COOKIE_DAYS = 180
_COOKIE: list[str] = []
PORT: list[int] = []


def cookie_secret() -> str:
    """This copy's lasting browser sign-in, kept encrypted with the DPAPI-protected store key."""
    if not _COOKIE:
        f = paths.KEYS / "ui-cookie.enc"
        try:
            v = store.read(f)["cookie"] if f.exists() else ""
        except Exception:
            v = ""
        if not v:
            v = secrets.token_urlsafe(32)
            store.write(f, {"cookie": v})
        _COOKIE.append(v)
    return _COOKIE[0]


def home_id() -> str:
    """Which copy this is, without saying where its data lives."""
    import hashlib
    return hashlib.sha256(str(paths.HOME.resolve()).lower().encode()).hexdigest()[:12]
JOBS: dict[str, dict] = {}
AGENTS_PAGE = "https://github.com/sudeepsjain/teckgrow-agents"   # where packages are published
LOCK = threading.Lock()          # one model-heavy job at a time


def job(fn, *args, exclusive: bool = True) -> str:
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"status": "running", "message": "Starting…", "fraction": None}

    def report(msg, frac=None):
        JOBS[jid].update(message=msg, fraction=frac)

    def run():
        try:
            if exclusive:
                if not LOCK.acquire(timeout=0.1):
                    report("Waiting for the previous task to finish…")
                    LOCK.acquire()
            try:
                JOBS[jid].update(status="done", result=fn(*args, report=report))
            finally:
                if exclusive:
                    LOCK.release()
        except Exception as e:                       # shown to the user, logged in full locally
            (paths.HOME / "ui-errors.log").open("a", encoding="utf-8").write(traceback.format_exc() + "\n")
            JOBS[jid].update(status="error", error=f"{e}")

    threading.Thread(target=run, daemon=True).start()
    return jid


# ---- actions ---------------------------------------------------------------------------
def do_check(report):
    report("Looking at your processor, graphics, NPU and memory…")
    hw = hardware.detect()
    paths.update(hardware=hw)
    return hw


def do_install(report):
    p = paths.load()["plan"]
    return runtime.install(p, report)


def do_start(report):
    report("Starting the model server (the first start can take a minute)…")
    slm.reset_endpoint()
    return runtime.start()


def do_selftest(report):
    return selftest.run(report)


def do_package_install(token, ids, report):
    return packages.install_staged(token, ids, report)


def do_samples(pid, report):
    report("Adding the made-up sample sources and reading them…")
    return connections.add_samples(pid, report)


def do_sample(agent_id, rtype, on, report):
    report("Loading the sample data…" if on else "Switching to your own sources…")
    return verify.set_sample(agent_id, rtype, on, report)


def do_refresh(conn_id, options, report, remember=None):
    return connections.refresh(conn_id, options, report, remember=remember)


def do_ask(question, agent_id, report):
    report("Answering on this PC…")
    res = pipeline.answer(question, agent_id=agent_id or None)
    extra = {}
    lm = paths.load()["large_model"]
    if res.get("status") == "ready_to_send" and lm["enabled"]:
        # sending is turned on in Setup: masked, leak-checked and saved, so it goes straight on
        report(f"Sending to {providers.get(lm['provider']).name}…")
        extra["sent"] = pipeline.send(res["pending_id"], report)
    return chat.add("ask", question, res, agent_choice=agent_id, **extra)


def do_send(pending_id, report):
    report(f"Sending to {providers.get(paths.load()['large_model']['provider']).name}…")
    res = pipeline.send(pending_id, report)
    item = chat.find_pending(pending_id)
    if item and res.get("status") != "error":
        chat.update(item["id"], sent=res)
    return res


def do_provider_test(pid, model, report):
    return llm.test(pid, model, report)


def do_routine(rid, report):
    report("Running the routine…")
    return routines.run(rid)


def _ensure_model():
    cfg = paths.load()
    if not runtime.is_running(cfg):
        slm.reset_endpoint()
        runtime.start()


def setup_done(cfg: dict | None = None) -> bool:
    """Installed and self-tested on the setup in use. The chat opens after this."""
    cfg = cfg or paths.load()
    p, st = cfg.get("plan"), selftest.last()
    if not (p and runtime.find_exe(p["runtime"]) and (p["runtime"] == "flm" or runtime.model_path(p["model"]).exists())):
        return False
    return bool(st and st.get("plan") and st["plan"].get("processor") == p["processor"]
                and st["plan"].get("model") == p["model"] and st.get("verdict") != "fail")


SCHED = {"checked": None, "error": None}


def scheduler(stop: threading.Event, every: float = 30) -> None:
    """Runs due routines while the server is up. A missed run (the tool was closed) runs once, late."""
    while not stop.wait(every):
        try:
            SCHED["checked"] = datetime.now().isoformat(timespec="seconds")
            if not routines.due() or not setup_done():
                continue
            with LOCK:
                _ensure_model()
                routines.run_due()
            SCHED["error"] = None
        except Exception as e:
            SCHED["error"] = str(e)
            (paths.HOME / "ui-errors.log").open("a", encoding="utf-8").write(traceback.format_exc() + "\n")


def pick_folder() -> str:
    """The Windows folder picker, run in its own process so it can't block the server."""
    if sys.platform != "win32":
        return ""
    ps = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; "
          "$d.Description = 'Choose the folder this source reads'; $d.ShowNewFolderButton = $false; "
          "$f = New-Object System.Windows.Forms.Form -Property @{TopMost=$true}; "
          "if ($d.ShowDialog($f) -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }")
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True,
                       timeout=600, creationflags=0x08000000)
    return r.stdout.strip()


def do_gmail_connect(report):
    report("Opening Google's sign-in page…")
    return gmail.connect(report)


def do_gmail_disconnect() -> list[str]:
    """Revoke every Gmail source (deleting its records), then end the sign-in."""
    gone = [c["id"] for c in connections.all_connections() if connections.transport(c) == "gmail"]
    for cid in gone:
        connections.revoke(cid, reason="you disconnected Gmail")
    if gmail.status()["connected"]:
        gmail.disconnect()
    return gone


def _agent_state(aid: str, m: dict, conns: list[dict], live: list[dict], conn_meta: dict, st: dict) -> dict:
    """One agent as the screens show it: status, each kind of data it needs and where that comes from."""
    a = packages.load_agent(aid)
    have = pipeline.slot_sources(aid, m, live)
    ready = pipeline.is_ready(m, have)
    snap = snapshot.status(aid, pipeline.raw_records(a)) if ready else None
    status = "needs" if not ready else "ready" if snap and snap["state"] == "confirmed" else "check"
    slots = []
    for s in m["slots"]:
        t = s["type"]
        if t == "identifiers":
            continue
        pick = agent_config.binding(aid, t)
        providers = [cid for cid, cm in conn_meta.items() if t in cm["provides"]]
        offered = [c["id"] for c in conns if c["connector"] in providers]
        counts = {x["id"]: x["count"] for x in have.get(t, [])}
        slots.append({**s, "binding": pick, "connectors": providers, "offered": offered,
                      "sources": [c for c in offered if pick == agent_config.ALL or c in pick],
                      "counts": counts})
        fed = [c for c in conns if c["id"] in slots[-1]["sources"]]
        slots[-1]["sample"] = bool(fed) and all(connections.is_sample(c) for c in fed)
        slots[-1]["sample_available"] = bool(verify.sample_connectors(t))
    feeds = sorted({c for s in slots for c in s["sources"]})
    return {"id": aid, "name": m["name"], "package": m["package"], "needs": m["needs"],
            "description": m["description"], "examples": a.examples, "ready": ready, "status": status,
            "large_model": m["large_model"], "network": m["network"], "sources": feeds, "slots": slots,
            "connectors": sorted({cid for s in slots for cid in s["connectors"]}),
            "settings": {"fields": m["settings"], "values": a.settings},
            "author": m.get("author"), "package_name": m.get("package_name"), "package_version": m.get("package_version"),
            "color": m.get("color"), "selftested": aid in (st.get("agents") or {}), "snapshot": snap}


def state() -> dict:
    cfg = paths.load()
    p = cfg.get("plan")
    have = packages.installed()
    conns = connections.all_connections()
    for c in conns:
        c["live"] = connections.consent_live(c)
    live = [c for c in conns if c["live"]]
    conn_meta = packages.connectors()
    for cm in conn_meta.values():
        cm["transports"] = connections.transports(cm)
        if cm["kind"] == "api":
            cm["secrets"] = api_link.secret_fields(cm["api"])
            cm["redirect"] = f"http://127.0.0.1:{api_link.KITE_PORT}/" if cm["api"]["auth"]["type"] == "kite-connect" else ""
    st = selftest.last() or {}
    agents = [_agent_state(aid, m, conns, live, conn_meta, st) for aid, m in packages.agents_meta().items()]
    for c in conns:
        c["feeds"] = [a["id"] for a in agents if c["id"] in a["sources"]]
        c["provides"] = [t for t in (conn_meta.get(c["connector"]) or {}).get("provides", []) if t != "identifiers"]
        c["transport"] = connections.transport(c)
        c["saved"] = connections.saved_counts(c["id"])          # how many remembered, never the values
    pkgs = [{"id": pid, "name": m["name"], "version": m["version"], "author": m.get("author"),
             "description": m["description"], "agents": [a["id"] for a in m.get("agents", [])],
             "connectors": m.get("connectors", []), "permissions": m.get("permissions", {}),
             "has_sample": bool(m.get("sample")), "sample_note": (m.get("sample") or {}).get("note", ""),
             "installed": packages.install_info(pid)} for pid, m in have.items()]
    rts = routines.all_routines()
    for r in rts:
        r["schedule"] = routines.describe(r)
    out = {
        "version": __version__, "home": str(paths.HOME), "hardware": cfg.get("hardware"), "plan": p,
        "options": plan.options(cfg["hardware"]) if cfg.get("hardware") else [],
        "models": {k: {"name": v["name"], "min_ram_gb": v["min_ram_gb"], "tested": v.get("tested")}
                   for k, v in MODELS.items()},
        "runtime_installed": bool(p and runtime.find_exe(p["runtime"])),
        "model_installed": bool(p and (p["runtime"] == "flm" or runtime.model_path(p["model"]).exists())),
        "running": bool(p) and runtime.is_running(cfg),
        "autostart": autostart.status(), "ui_port": PORT[0] if PORT else None,
        "selftest": selftest.last(),
        "setup_done": setup_done(cfg),
        "packages": pkgs,
        "connectors": conn_meta,
        "sources": conns,
        "agents": agents,
        "types": datatypes.summary(),
        "routines": rts,
        "scheduler": SCHED,
        "expiry_days": list(connections.EXPIRY_DAYS),
        "gmail": gmail.status(),
        "large_model": {**cfg["large_model"], "provider_name": providers.get(cfg["large_model"]["provider"]).name},
        "agents_page": AGENTS_PAGE,
    }
    if p:
        out["runtime_name"] = RUNTIMES[p["runtime"]]["name"]
    return out


# ---- HTTP ------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "tgagent"

    def log_message(self, *a):
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _authed(self) -> bool:
        cookies = dict(c.strip().split("=", 1) for c in (self.headers.get("Cookie") or "").split(";") if "=" in c)
        return self._host_ok() and secrets.compare_digest(cookies.get(COOKIE_NAME, ""), cookie_secret())

    def _own_browser(self) -> bool:
        """Opened by you (typed, a bookmark, a click inside the app) in a program of your own Windows
        account. Another site sending the browser here doesn't count; another account never does."""
        from . import peer
        if (self.headers.get("Sec-Fetch-Site") or "none") not in ("none", "same-origin"):
            return False
        return peer.same_user(self.client_address[1], self.server.server_address[1])

    def _sign_in_cookie(self) -> dict:
        return {"Set-Cookie": f"{COOKIE_NAME}={cookie_secret()}; HttpOnly; SameSite=Strict; "
                              f"Path=/; Max-Age={COOKIE_DAYS * 86400}"}

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, default=str).encode("utf-8"), "application/json")

    def do_GET(self):
        u = urlparse(self.path)
        if not self._host_ok():
            return self._send(403, b"Forbidden", "text/plain")
        if u.path == "/":
            t = parse_qs(u.query).get("t", [""])[0]
            if t and secrets.compare_digest(t, TOKEN) or not self._authed() and self._own_browser():
                return self._send(303, b"", "text/plain", {"Location": "/app", **self._sign_in_cookie()})
            if self._authed():                      # opened before in this browser: refresh, bookmark, after a restart
                return self._send(303, b"", "text/plain", {"Location": "/app"})
            return self._send(403, (STATIC / "locked.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/app":
            if self._authed():
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if self._own_browser():
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8",
                                  self._sign_in_cookie())
            return self._send(403, (STATIC / "locked.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/hello":                   # lets a second start find this copy; no data
            return self._json({"app": "teckgrow-private-ai", "copy": home_id()})
        if u.path.startswith("/static/"):
            f = (STATIC / u.path[len("/static/"):]).resolve()
            if STATIC not in f.parents or not f.is_file():
                return self._send(404, b"Not found", "text/plain")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, f.read_bytes(), ctype)
        if not self._authed():
            return self._json({"error": "not authorised"}, 403)
        if u.path == "/api/state":
            return self._json(state())
        if u.path.startswith("/api/job/"):
            j = JOBS.get(u.path.rsplit("/", 1)[-1])
            return self._json(j or {"status": "error", "error": "unknown job"})
        return self._json({"error": "not found"}, 404)

    def _upload(self):
        """A package zip, sent as the raw request body. Unpacked into staging only; nothing runs."""
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= packages.MAX_UPLOAD:
            return self._json({"error": f"Choose a .zip file under {packages.MAX_UPLOAD // 2**20} MB."}, 413)
        name = Path(unquote(self.headers.get("X-Filename") or "package.zip")).name[:120]
        tmp = paths.HOME / "staging" / f"upload-{uuid.uuid4().hex}.zip"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        try:
            with tmp.open("wb") as f:
                left = n
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            return self._json(packages.inspect(tmp, name=name))
        except packages.PackageError as e:
            return self._json({"error": str(e)}, 400)
        finally:
            tmp.unlink(missing_ok=True)

    def do_POST(self):
        if not self._authed():
            return self._json({"error": "not authorised"}, 403)
        if urlparse(self.path).path == "/api/agents/upload":
            return self._upload()
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            return self._json({"error": "too large"}, 413)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "bad JSON"}, 400)
        p = urlparse(self.path).path
        aid = body.get("id", "")
        try:
            if p == "/api/check":
                return self._json({"job": job(do_check, exclusive=False)})
            if p == "/api/plan":
                cfg = paths.load()
                if not cfg.get("hardware"):
                    return self._json({"error": "Check the machine first."}, 400)
                pl = plan.recommend(cfg["hardware"], prefer=body.get("prefer", "speed"),
                                    processor=body.get("processor"), model=body.get("model")).to_dict()
                if body.get("save", True):
                    if cfg.get("plan") and cfg["plan"] != pl and runtime.is_running(cfg):
                        runtime.stop()
                    paths.update(plan=pl)
                    slm.reset_endpoint()
                return self._json(pl)
            if p == "/api/install":
                return self._json({"job": job(do_install)})
            if p == "/api/start":
                return self._json({"job": job(do_start)})
            if p == "/api/stop":
                return self._json({"stopped": runtime.stop()})
            if p == "/api/selftest":
                return self._json({"job": job(do_selftest)})
            if p == "/api/agents/install":
                ids = [str(x) for x in body.get("ids") or []]
                return self._json({"job": job(do_package_install, body.get("token", ""), ids, exclusive=False)})
            if p == "/api/agents/discard":
                packages.discard(body.get("token", ""))
                return self._json({"ok": True})
            if p == "/api/packages/remove":
                packages.remove(aid, delete_data=bool(body.get("delete_data")))
                return self._json({"removed": aid})
            if p == "/api/packages/sample":
                return self._json({"job": job(do_samples, aid)})
            if p == "/api/sources/consent":
                meta = packages.connectors().get(body.get("connector", ""))
                if not meta:
                    return self._json({"error": "Choose a connector."}, 400)
                cfg, how = body.get("config") or {}, body.get("how") or ""
                if how == "gmail":
                    return self._json(connections.consent_text(meta, connections.clean_config(meta, cfg, how), how))
                cfg.setdefault("pattern", meta.get("folder", {}).get("pattern", "*"))
                return self._json(connections.consent_text(meta, {**cfg, "path": cfg.get("path") or "(choose a folder)"}, how))
            if p == "/api/sources/add":
                feed = body.get("agents")
                c = connections.add(body.get("connector", ""), body.get("config") or {}, label=body.get("label", ""),
                                    expires_days=int(body.get("days") or 90), how=str(body.get("how") or ""),
                                    agents=[str(x) for x in feed] if isinstance(feed, list) else None)
                return self._json(c)
            if p == "/api/bindings":
                agent, rtype, srcs = body.get("agent", ""), body.get("type", ""), body.get("sources")
                m = packages.agents_meta().get(agent)
                if not m or rtype not in m["needs"]:
                    return self._json({"error": "That agent doesn't use that kind of data."}, 400)
                known = {c["id"] for c in connections.all_connections()}
                if srcs != agent_config.ALL and not (isinstance(srcs, list) and set(map(str, srcs)) <= known):
                    return self._json({"error": "Choose sources you have added."}, 400)
                agent_config.set_binding(agent, rtype, srcs if srcs == agent_config.ALL else [str(x) for x in srcs])
                return self._json({"ok": True})
            if p == "/api/agents/verify":
                if aid not in packages.agents_meta():
                    return self._json({"error": "No such agent."}, 404)
                return self._json(verify.agent(aid))
            if p == "/api/agents/sample":
                return self._json({"job": job(do_sample, aid, str(body.get("type", "")), bool(body.get("on")))})
            if p == "/api/agents/settings":
                m = packages.agents_meta().get(aid)
                if not m:
                    return self._json({"error": "That agent isn't installed."}, 400)
                try:
                    return self._json({"values": agent_config.set_settings(aid, m["settings"], body.get("values"))})
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if p == "/api/sources/refresh":
                opts = {k: str(v) for k, v in (body.get("options") or {}).items() if v and not str(k).startswith("_")}
                remember = [str(x) for x in (body.get("remember") or [])][:10]
                return self._json({"job": job(functools.partial(do_refresh, remember=remember), aid, opts)})
            if p == "/api/autostart":
                return self._json(autostart.enable() if body.get("on") else autostart.disable())
            if p == "/api/sources/forget-saved":
                return self._json({"forgotten": connections.forget_options(aid)})
            if p == "/api/sources/renew":
                return self._json(connections.renew(aid, int(body.get("days") or 90)))
            if p == "/api/sources/revoke":
                connections.revoke(aid)
                return self._json({"revoked": aid})
            if p == "/api/sources/open":
                c = connections.get(aid)
                if connections.transport(c) == "folder" and sys.platform == "win32" and Path(c["config"]["path"]).is_dir():
                    os.startfile(c["config"]["path"])          # opens File Explorer on that folder
                return self._json({"ok": True})
            if p == "/api/snapshot":
                return self._json(pipeline.snapshot_view(aid))
            if p == "/api/snapshot/confirm":
                return self._json(pipeline.confirm_snapshot(aid))
            if p == "/api/correct":
                agent = packages.load_agent(aid)
                rid, rtype = body.get("record", ""), body.get("type", "")
                if "exclude" in body:
                    corrections.exclude(agent, rtype, rid, bool(body["exclude"]))
                else:
                    corrections.set_field(agent, rtype, rid, body.get("field", ""), body.get("value"))
                return self._json({"ok": True})
            if p == "/api/correct/undo":
                corrections.undo(body.get("record", ""))
                return self._json({"ok": True})
            if p == "/api/gmail/client":
                return self._json(gmail.set_client(body.get("file")))
            if p == "/api/gmail/connect":
                return self._json({"job": job(do_gmail_connect, exclusive=False)})
            if p == "/api/gmail/disconnect":
                return self._json({"revoked": do_gmail_disconnect()})
            if p == "/api/pick-folder":
                return self._json({"path": pick_folder()})
            if p == "/api/audit":
                return self._json({"audit": audit.tail(int(body.get("n") or 40))})
            if p == "/api/ask":
                q = (body.get("question") or "").strip()[:1000]
                if not q:
                    return self._json({"error": "Type a question."}, 400)
                return self._json({"job": job(do_ask, q, body.get("agent") or "")})
            if p == "/api/send":
                return self._json({"job": job(do_send, body.get("pending_id", ""), exclusive=False)})
            if p == "/api/chat":
                return self._json({"items": chat.history()})
            if p == "/api/chat/clear":
                chat.clear()
                audit.log("chat_cleared")
                return self._json({"ok": True})
            if p == "/api/routines/add":
                return self._json(routines.add(body.get("name", ""), body.get("question", ""), body.get("agent", ""),
                                               body.get("every", "week"), body.get("at", "09:00"),
                                               body.get("weekday", 0), body.get("day", 1)))
            if p == "/api/routines/update":
                changes = {k: body[k] for k in ("enabled", "name", "question", "agent", "every", "at", "weekday", "day")
                           if k in body}
                return self._json(routines.update(aid, **changes))
            if p == "/api/routines/remove":
                routines.remove(aid)
                return self._json({"ok": True})
            if p == "/api/routines/run":
                return self._json({"job": job(do_routine, aid)})
            if p == "/api/settings":
                lm = paths.load()["large_model"]
                if "large_model_enabled" in body:
                    lm["enabled"] = bool(body["large_model_enabled"])
                if body.get("provider") in providers.REGISTRY:
                    lm["provider"] = body["provider"]
                if "model" in body:
                    lm["models"][lm["provider"]] = str(body["model"] or "").strip()[:80]
                paths.update(large_model=lm)
                audit.log("settings_changed", large_model=lm["enabled"], provider=lm["provider"])
                return self._json({"large_model": lm})
            if p == "/api/providers":
                return self._json({"providers": providers.listing(paths.load())})
            if p == "/api/providers/test":
                pid = body.get("id", "")
                if pid not in providers.REGISTRY:
                    return self._json({"error": "Choose a provider."}, 400)
                return self._json({"job": job(do_provider_test, pid, str(body.get("model") or ""), exclusive=False)})
        except (packages.PackageError, connections.ConnectionError_, mcp_link.NotAllowed, routines.RoutineError,
                gmail.GmailError, api_link.APIError, FileNotFoundError, RuntimeError, ValueError) as e:
            return self._json({"error": str(e)}, 400)
        return self._json({"error": "not found"}, 404)


class Server(ThreadingHTTPServer):
    """One program per port. Python's default lets Windows bind a port another program is already
    listening on, which would split requests between them."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        import socket
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _running_copy(port: int) -> bool:
    """Is this same copy already serving on that port?"""
    import httpx
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/api/hello", timeout=httpx.Timeout(2, connect=0.5))
        return r.status_code == 200 and r.json().get("copy") == home_id()
    except Exception:
        return False


def serve(port: int | None = None, open_browser: bool = True) -> None:
    global COOKIE_NAME
    paths.ensure()
    cfg = paths.load()
    want = int(port or cfg.get("ui_port") or DEFAULT_PORT)
    link_file = paths.HOME / "ui-link.txt"          # the running copy's private link, for a second start
    if _running_copy(want):
        url = link_file.read_text(encoding="utf-8").strip() if link_file.exists() else f"http://127.0.0.1:{want}/"
        print(f"TeckGrow Private AI is already running at http://127.0.0.1:{want}/ . Opening it.")
        if open_browser:
            webbrowser.open(url)
        return
    try:
        httpd = Server(("127.0.0.1", want), Handler)
    except OSError:
        httpd = Server(("127.0.0.1", 0), Handler)
        print(f"Port {want} is used by another program, so this run uses {httpd.server_port}. "
              "Set another ui_port in config.json to keep one address.")
    COOKIE_NAME = f"tg{httpd.server_port}"
    PORT[:] = [httpd.server_port]
    cookie_secret()
    url = f"http://127.0.0.1:{httpd.server_port}/?t={TOKEN}"
    link_file.write_text(url, encoding="utf-8")
    print(f"TeckGrow Private AI is running at:\n  {url}\n"
          f"In a browser where you've opened it once, http://127.0.0.1:{httpd.server_port}/ works too.\n"
          "Keep this window open. Press Ctrl+C to stop.")
    stop = threading.Event()
    threading.Thread(target=scheduler, args=(stop,), daemon=True).start()
    cfg = paths.load()
    if setup_done(cfg) and not runtime.is_running(cfg):
        print("Starting the model…")
        job(do_start)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        stop.set()
        link_file.unlink(missing_ok=True)
