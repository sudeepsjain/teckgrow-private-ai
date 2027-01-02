"""Talking to a company's API, read-only, through an allow-list.

An "api" connector declares the API's address, its hosts, how you sign in, and the exact paths
(and query values) it may read. Its code gets one function, `get(path, params)`, which refuses
anything not on that list before a request is sent, and only ever sends GET. The list is shown
on the consent screen, so what you approve is what the code can do.

Keys (an API key and secret) are typed into this app's own screens, stored encrypted with the
DPAPI-protected store key, and never handed to the package's code: the core adds them to each
request itself.

Sign-in types:
    header-key     a fixed key sent in one header, such as "Authorization: Bearer {key}"
    kite-connect   Zerodha's Kite Connect login: you sign in on Kite's own page; Kite sends a
                   one-time request token back to this PC, and the core swaps it (with a checksum
                   of your key and secret) for the day's access token. Kite ends it every morning.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import audit, paths, store

AUTH_TYPES = ("header-key", "kite-connect")
KITE_LOGIN = "https://kite.zerodha.com/connect/login"
KITE_PORT = 51988                           # the redirect URL you register: http://127.0.0.1:51988/
LOGIN_WAIT = 300
IST = timezone(timedelta(hours=5, minutes=30))


class APIError(Exception):
    pass


class NotAllowed(APIError):
    """A request outside the connector's allow-list. Its message is the plain refusal."""
    def __init__(self, detail: str):
        from .authority import refuse_call
        super().__init__(refuse_call(detail))


class SignInNeeded(APIError):
    pass


# ---- what a connector may ask for ------------------------------------------------------------------
def check_get(allow: dict, path: str, params: dict | None) -> None:
    if path not in allow:
        raise NotAllowed(f"This source may only read {', '.join(sorted(allow))}, not {path}.")
    rules = allow[path] or {}
    for k, v in (params or {}).items():
        if k not in rules:
            raise NotAllowed(f"This source may not pass {k} to {path}.")
        if rules[k] != "*" and v not in rules[k]:
            raise NotAllowed(f"This source may read {path} only with {k} {' or '.join(map(str, rules[k]))}, not {v!r}.")


def secret_fields(api: dict) -> list[dict]:
    """What the person types in when adding the source."""
    t = (api.get("auth") or {}).get("type")
    if t == "kite-connect":
        return [{"id": "api_key", "label": "API key (from your Kite Connect app)", "secret": False},
                {"id": "api_secret", "label": "API secret", "secret": True}]
    if t == "header-key":
        return [{"id": "key", "label": (api.get("auth") or {}).get("label") or "API key", "secret": True}]
    return []


def _file(conn_id: str):
    return paths.OAUTH / f"api-{conn_id}.enc"


def save_keys(conn_id: str, api: dict, typed: dict) -> None:
    fields = secret_fields(api)
    keys = {f["id"]: str(typed.get(f["id"]) or "").strip() for f in fields}
    missing = [f["label"] for f in fields if not keys[f["id"]]]
    if missing:
        raise APIError("Fill in: " + ", ".join(missing) + ".")
    if any(len(v) > 400 or any(c.isspace() for c in v) for v in keys.values()):
        raise APIError("A key can't contain spaces. Copy it again from the provider's page.")
    store.write(_file(conn_id), {"keys": keys})


def _load(conn_id: str) -> dict:
    f = _file(conn_id)
    return store.read(f) if f.exists() else {}


def _save(conn_id: str, d: dict) -> None:
    store.write(_file(conn_id), d)


# ---- sending --------------------------------------------------------------------------------------
class Link:
    """One source's connection to its API: builds and checks every request."""

    def __init__(self, api: dict, conn_id: str, base: str | None = None):
        self.api, self.conn_id = api, conn_id
        self.base = (base or api["base"]).rstrip("/")
        if base is None:
            u = urlparse(self.base)
            if u.scheme != "https" or u.hostname not in api.get("hosts", []):
                raise NotAllowed("This source may connect only to the address its package declares.")
        self.calls: list[str] = []

    def _url(self, path: str) -> str:
        return self.base + path

    def _headers(self) -> dict:
        d, t = _load(self.conn_id), self.api["auth"]["type"]
        keys = d.get("keys") or {}
        if t == "header-key":
            a = self.api["auth"]
            return {a.get("header", "Authorization"): a.get("format", "Bearer {key}").replace("{key}", keys.get("key", ""))}
        s = d.get("session") or {}
        if not s.get("access_token") or s.get("until", 0) <= time.time():
            raise SignInNeeded("Sign in to Kite: choose Connect and read.")
        return {"X-Kite-Version": "3", "Authorization": f"token {keys['api_key']}:{s['access_token']}"}

    def get(self, path: str, params: dict | None = None):
        check_get(self.api["allow"], path, params)
        self.calls.append(path + (("?" + urlencode(params)) if params else ""))
        audit.log("api_call", connection=self.conn_id, path=path, params=params or {})
        r = httpx.get(self._url(path), params=params, headers=self._headers(), timeout=30, follow_redirects=False)
        if r.status_code in (401, 403):
            if self.api["auth"]["type"] == "kite-connect":
                d = _load(self.conn_id)
                d.pop("session", None)
                _save(self.conn_id, d)
                raise SignInNeeded("Kite has ended the sign-in (it does every morning). Choose Connect and read to sign in again.")
            raise APIError("The API refused the key. Check it, or revoke this source and add it again with a new key.")
        if r.status_code != 200:
            raise APIError(f"The API returned an error (HTTP {r.status_code}).")
        try:
            return r.json()
        except ValueError:
            raise APIError("The API's reply wasn't JSON.") from None

    # ---- Kite Connect sign-in -----------------------------------------------------------------
    def kite_login(self, report, open_browser=None, port: int = KITE_PORT, login_url: str | None = None) -> dict:
        keys = _load(self.conn_id).get("keys") or {}
        state = secrets.token_urlsafe(18)
        got, done = {}, threading.Event()

        class Back(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                if q.get("state") != state:
                    body, code = "This sign-in link is out of date. Go back to TeckGrow Private AI and try again.", 400
                elif q.get("status") == "success" and q.get("request_token"):
                    got["token"] = q["request_token"]
                    body, code = "Signed in to Kite. You can close this tab and go back to TeckGrow Private AI.", 200
                    done.set()
                else:
                    got["error"] = q.get("status") or "cancelled"
                    body, code = "Kite sign-in didn't finish. You can close this tab.", 200
                    done.set()
                b = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        try:
            srv = HTTPServer(("127.0.0.1", port), Back)
        except OSError:
            raise APIError(f"Port {port} on this PC is in use, so Kite can't send the sign-in back. "
                           "Close the program using it and try again.") from None
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = (login_url or KITE_LOGIN) + "?" + urlencode({"v": "3", "api_key": keys.get("api_key", ""),
                                                               "redirect_params": urlencode({"state": state})})
            report("Sign in on Kite's page that just opened in your browser. This continues when you're done. "
                   "If no page opened, open this link: " + url, None)
            (open_browser or webbrowser.open)(url)
            if not done.wait(LOGIN_WAIT):
                raise APIError("Kite sign-in wasn't finished within 5 minutes. Try again.")
        finally:
            srv.shutdown()
            srv.server_close()
        if "error" in got:
            raise APIError("Kite sign-in didn't finish. Try again.")
        checksum = hashlib.sha256((keys["api_key"] + got["token"] + keys["api_secret"]).encode()).hexdigest()
        r = httpx.post(self._url("/session/token"), headers={"X-Kite-Version": "3"}, timeout=30,
                       data={"api_key": keys["api_key"], "request_token": got["token"], "checksum": checksum})
        if r.status_code != 200:
            raise APIError("Kite didn't accept the sign-in. Check the API key and secret, and that your Kite Connect "
                           f"app's redirect URL is http://127.0.0.1:{port}/ .")
        data = (r.json() or {}).get("data") or {}
        d = _load(self.conn_id)
        d["session"] = {"access_token": data.get("access_token", ""), "until": kite_expiry(), "user": data.get("user_id", ""),
                        "base": self.base}                  # log out where the sign-in was made
        _save(self.conn_id, d)
        audit.log("api_signed_in", connection=self.conn_id, provider="kite-connect")
        return d["session"]


def kite_expiry(now: datetime | None = None) -> float:
    """Kite access tokens end at 6 am India time the next morning."""
    now = (now or datetime.now(IST)).astimezone(IST)
    six = now.replace(hour=6, minute=0, second=0, microsecond=0)
    return (six if now < six else six + timedelta(days=1)).timestamp()


def signed_in(api: dict, conn_id: str) -> bool:
    if api["auth"]["type"] != "kite-connect":
        return bool(_load(conn_id).get("keys"))
    s = _load(conn_id).get("session") or {}
    return bool(s.get("access_token")) and s.get("until", 0) > time.time()


def fetch(manifest: dict, module, conn: dict, report=lambda m, f=None: None, base: str | None = None,
          open_browser=None, login_url: str | None = None) -> tuple[dict, list[str]]:
    """Run a connector's fetch(get, report). Signs in first if the provider needs it.
    `base` overrides the API address (tests use a local fake server)."""
    api = manifest["api"]
    link = Link(api, conn["id"], base)
    if api["auth"]["type"] == "kite-connect" and not signed_in(api, conn["id"]):
        link.kite_login(report, open_browser, port=int(conn["config"].get("port") or KITE_PORT), login_url=login_url)
    recs = module.fetch(link.get, report)
    return recs, link.calls


def forget(manifest: dict, conn: dict) -> None:
    """End the sign-in (best effort) at the address that issued it, and delete the keys."""
    d = _load(conn["id"])
    s, keys = d.get("session") or {}, d.get("keys") or {}
    if manifest and (manifest.get("api") or {}).get("auth", {}).get("type") == "kite-connect" and s.get("access_token"):
        try:
            b = (s.get("base") or manifest["api"]["base"]).rstrip("/")
            httpx.delete(b + "/session/token", params={"api_key": keys.get("api_key", ""), "access_token": s["access_token"]},
                         headers={"X-Kite-Version": "3"}, timeout=15)
        except Exception as e:
            audit.log("api_logout_failed", connection=conn["id"], error=type(e).__name__)
    _file(conn["id"]).unlink(missing_ok=True)
