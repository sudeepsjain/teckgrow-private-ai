"""Gmail as a way for files to arrive: read-only, limited to a search you approve.

Some statements (a mutual fund CAS, for example) arrive by email. A Gmail source runs one search
you approved, checks each email's sender against the senders you approved, downloads only the
attachments whose file names match, and hands them to the same parser a folder source uses. The
emails' own text is never read or kept, and Claude Code and Codex never see your mail.

Signing in:
  - You bring your own Google OAuth client ("Desktop app"), made in your own Google Cloud project,
    so no third party sits between you and Google. You choose its downloaded JSON file in Setup.
  - Sign-in happens on Google's own page in your browser (OAuth with PKCE, redirected back to
    127.0.0.1 on this machine). This tool never sees your Google password.
  - The permission asked for is gmail.readonly: Google has no narrower permission that can read
    attachments, so Google would let this tool read any of your mail. The limit to your search
    and your senders is this tool's own code, and the screens say so.
  - The client and the sign-in are stored encrypted with the store key, which Windows DPAPI
    protects for your Windows account (the same protection as MCP sign-ins).

Every request goes through `_request`, which refuses any host, method or Gmail path outside a
short allow-list before anything is sent: no sending, deleting, labelling or settings.
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import re
import secrets
import threading
import time
import webbrowser
from datetime import datetime, timezone
from email.utils import parseaddr
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import audit, paths, store

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
HOSTS = ["gmail.googleapis.com", "oauth2.googleapis.com"]       # shown on the consent screen

MAX_MESSAGES = 50
MAX_ATTACHMENT = 20 * 2**20
MAX_DAYS = 3650
LOGIN_WAIT = 300                                                  # seconds to finish signing in
ADDR_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
# the only Gmail calls this tool makes: all GETs, all reads
API_PATHS = [re.compile(p) for p in (r"^/profile$", r"^/messages$", r"^/messages/[A-Za-z0-9_-]{1,64}$",
                                     r"^/messages/[A-Za-z0-9_-]{1,64}/attachments/[A-Za-z0-9_-]{1,1024}$")]


class GmailError(Exception):
    pass


class NotAllowed(GmailError):
    """A request outside the allow-list. Its message is the plain refusal."""
    def __init__(self, detail: str):
        from .authority import refuse_call
        super().__init__(refuse_call(detail))


class SignInEnded(GmailError):
    pass


def _file() -> Path:
    return paths.OAUTH / "google.enc"


def _load() -> dict:
    return store.read(_file()) if _file().exists() else {}


def _save(d: dict) -> None:
    store.write(_file(), d)


# ---- the allow-list ------------------------------------------------------------------------------
def check_request(method: str, url: str) -> None:
    """Refuse anything but the token calls and read-only Gmail GETs, before sending."""
    u = urlparse(url)
    tok, rev, api = urlparse(TOKEN_URL), urlparse(REVOKE_URL), urlparse(API)
    if (u.scheme, u.netloc, u.path) in {(tok.scheme, tok.netloc, tok.path), (rev.scheme, rev.netloc, rev.path)}:
        if method != "POST":
            raise NotAllowed("Google's sign-in address is used only to get or end a sign-in.")
        return
    if (u.scheme, u.netloc) != (api.scheme, api.netloc) or not u.path.startswith(api.path + "/"):
        raise NotAllowed(f"A Gmail source may connect only to Google's Gmail and sign-in addresses, not {u.netloc or url}.")
    if method != "GET":
        raise NotAllowed("A Gmail source can only read: it can't send, delete, label or change mail.")
    rest = u.path[len(api.path):]
    if not any(p.match(rest) for p in API_PATHS):
        raise NotAllowed("A Gmail source may only search your mail, read an email's headers and download its attachments.")


def _request(method: str, url: str, **kw) -> httpx.Response:
    check_request(method, url)
    return httpx.request(method, url, timeout=30, follow_redirects=False, **kw)


# ---- your OAuth client ---------------------------------------------------------------------------
def set_client(doc: dict) -> dict:
    """Keep the OAuth client from the JSON file Google lets you download for a Desktop app client."""
    if not isinstance(doc, dict):
        raise GmailError("Choose the JSON file Google gave you for your OAuth client.")
    if "web" in doc and "installed" not in doc:
        raise GmailError("That's a web application client. Create an OAuth client of type Desktop app and choose its file.")
    c = doc.get("installed") or {}
    cid, secret = str(c.get("client_id") or ""), str(c.get("client_secret") or "")
    if not cid.endswith(".apps.googleusercontent.com") or not secret:
        raise GmailError("That file doesn't look like a Google OAuth client (Desktop app). Download it again from Google Cloud.")
    d = _load()
    if d.get("client", {}).get("client_id") != cid:
        d.pop("token", None)                     # a sign-in belongs to the client that made it
    d["client"] = {"client_id": cid, "client_secret": secret}
    _save(d)
    audit.log("gmail_client_set", client=_short(cid))
    return status()


def _short(cid: str) -> str:
    return cid.split("-")[0][:12] + "…" if cid else ""


def status() -> dict:
    d = _load()
    t = d.get("token") or {}
    return {"client": bool(d.get("client")), "client_id": _short((d.get("client") or {}).get("client_id", "")),
            "connected": bool(t.get("refresh_token")), "email": t.get("email", ""), "since": t.get("since", ""),
            "hosts": HOSTS, "scope": "gmail.readonly"}


# ---- signing in --------------------------------------------------------------------------------
def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _wait_for_code(state: str, on_url, build_url) -> tuple[str, str]:
    """Listen on 127.0.0.1 for Google's redirect. Returns (code, redirect_uri)."""
    got: dict = {}
    done = threading.Event()

    class Back(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                body, code = "This sign-in link is out of date. Go back to TeckGrow Private AI and try again.", 400
            elif "error" in q:
                got["error"] = q["error"][0]
                body, code = "Sign-in was cancelled. You can close this tab.", 200
                done.set()
            elif "code" in q:
                got["code"] = q["code"][0]
                body, code = "Signed in. You can close this tab and go back to TeckGrow Private AI.", 200
                done.set()
            else:
                body, code = "Nothing to do here.", 404
            b = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = HTTPServer(("127.0.0.1", 0), Back)
    redirect = f"http://127.0.0.1:{srv.server_port}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = build_url(redirect)
        on_url(url)
        if not done.wait(LOGIN_WAIT):
            raise GmailError("Sign-in wasn't finished within 5 minutes. Try again.")
    finally:
        srv.shutdown()
        srv.server_close()
    if "error" in got:
        raise GmailError("Sign-in was cancelled on Google's page." if got["error"] == "access_denied"
                         else f"Google refused the sign-in ({got['error'][:60]}).")
    return got["code"], redirect


def connect(report=lambda m, f=None: None, open_browser=None) -> dict:
    """Sign in on Google's page and keep the sign-in, encrypted."""
    d = _load()
    client = d.get("client")
    if not client:
        raise GmailError("Choose your Google OAuth client file first.")
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)

    def build(redirect):
        return AUTH_URL + "?" + urlencode({
            "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
            "access_type": "offline", "prompt": "consent"})

    def on_url(url):
        report("Sign in on the Google page that just opened in your browser. This continues when you're done. "
               "If no page opened, open this link: " + url)
        (open_browser or webbrowser.open)(url)

    code, redirect = _wait_for_code(state, on_url, build)
    r = _request("POST", TOKEN_URL, data={"code": code, "client_id": client["client_id"],
                                          "client_secret": client["client_secret"], "redirect_uri": redirect,
                                          "grant_type": "authorization_code", "code_verifier": verifier})
    if r.status_code != 200:
        raise GmailError(f"Google didn't complete the sign-in ({_google_error(r)}).")
    tok = r.json()
    if SCOPE not in str(tok.get("scope", SCOPE)).split():
        raise GmailError("Google didn't grant read access to Gmail. Sign in again and allow it.")
    if not tok.get("refresh_token"):
        raise GmailError("Google didn't return a lasting sign-in. Remove this app's access in your Google Account, then connect again.")
    token = {"refresh_token": tok["refresh_token"], "access_token": tok.get("access_token", ""),
             "expires": time.time() + int(tok.get("expires_in") or 0) - 60,
             "since": datetime.now().isoformat(timespec="seconds")}
    d["token"] = token
    _save(d)
    prof = _api_get("/profile")
    d["token"]["email"] = str(prof.get("emailAddress", ""))[:120]
    _save(d)
    audit.log("gmail_connected", account=d["token"]["email"], scope="gmail.readonly")
    return status()


def _google_error(r: httpx.Response) -> str:
    try:
        j = r.json()
        return str(j.get("error_description") or j.get("error") or r.status_code)[:120]
    except Exception:
        return f"HTTP {r.status_code}"


def _access_token() -> str:
    d = _load()
    t, client = d.get("token") or {}, d.get("client") or {}
    if not t.get("refresh_token"):
        raise SignInEnded("Gmail isn't connected. Connect it in Setup, then read this source again.")
    if t.get("access_token") and t.get("expires", 0) > time.time():
        return t["access_token"]
    r = _request("POST", TOKEN_URL, data={"client_id": client.get("client_id", ""), "client_secret": client.get("client_secret", ""),
                                          "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
    if r.status_code != 200:
        if "invalid_grant" in r.text:
            d.pop("token", None)
            _save(d)
            audit.log("gmail_signin_ended")
            raise SignInEnded("Google has ended this tool's Gmail sign-in. That happens after 7 days while your "
                              "Google Cloud app is in Testing, if you change your Google password, or if you remove "
                              "the access in your Google Account. Connect Gmail again in Setup.")
        raise GmailError(f"Google didn't renew the sign-in ({_google_error(r)}).")
    j = r.json()
    t.update(access_token=j["access_token"], expires=time.time() + int(j.get("expires_in") or 0) - 60)
    d["token"] = t
    _save(d)
    return t["access_token"]


def _api_get(path: str, params: dict | None = None) -> dict:
    r = _request("GET", API + path, params=params, headers={"Authorization": "Bearer " + _access_token()})
    if r.status_code == 401:
        raise SignInEnded("Google refused the Gmail sign-in. Connect Gmail again in Setup.")
    if r.status_code != 200:
        raise GmailError(f"Gmail returned an error ({_google_error(r)}).")
    return r.json()


def disconnect(reason: str = "you disconnected Gmail") -> None:
    """Ask Google to end the sign-in, and delete it here. The OAuth client file stays."""
    d = _load()
    t = d.pop("token", None)
    _save(d)
    if t and t.get("refresh_token"):
        try:
            _request("POST", REVOKE_URL, data={"token": t["refresh_token"]})
        except Exception as e:               # best effort: the local copy is what we control
            audit.log("gmail_revoke_failed", error=type(e).__name__)
    audit.log("gmail_disconnected", reason=reason)


# ---- what a source may read ------------------------------------------------------------------------
def clean_config(cfg: dict, suggest: dict, pattern: str) -> dict:
    """Check the search a person approves: senders (addresses or domains), an optional subject,
    how many of the newest emails, within how many days."""
    raw = cfg.get("senders") if cfg.get("senders") is not None else suggest.get("senders", [])
    if isinstance(raw, str):
        raw = re.split(r"[,\s;]+", raw)
    senders = sorted({s.strip().lower().lstrip("@") for s in raw if s and s.strip()})
    if not senders:
        raise GmailError("Name at least one sender: an address such as statements@example.com, or a domain such as example.com.")
    bad = [s for s in senders if not (ADDR_RE.match(s) or DOMAIN_RE.match(s))]
    if bad:
        raise GmailError(f"These don't look like email addresses or domains: {', '.join(bad)}.")
    subject = re.sub(r"[\"\\()]", "", str(cfg.get("subject") if cfg.get("subject") is not None else suggest.get("subject", ""))).strip()[:80]
    try:
        newest = int(cfg.get("newest") or suggest.get("newest") or 1)
        days = int(cfg.get("days") or suggest.get("days") or 365)
    except (TypeError, ValueError):
        raise GmailError("How many emails and how many days must be whole numbers.") from None
    if not 1 <= newest <= MAX_MESSAGES:
        raise GmailError(f"Read between 1 and {MAX_MESSAGES} of the newest emails.")
    if not 1 <= days <= MAX_DAYS:
        raise GmailError(f"Look back between 1 and {MAX_DAYS} days.")
    pattern = (pattern or "*").strip()
    if any(x in pattern for x in ("/", "\\", "..")):
        raise GmailError("The attachment pattern can't contain a folder, such as *.pdf.")
    return {"senders": senders, "subject": subject, "newest": newest, "days": days, "pattern": pattern}


def query(cfg: dict) -> str:
    q = "from:(" + " OR ".join(cfg["senders"]) + f") has:attachment newer_than:{cfg['days']}d"
    if cfg.get("subject"):
        q += f' subject:"{cfg["subject"]}"'
    return q


def describe(cfg: dict) -> str:
    acct = status()["email"] or "your Gmail"
    what = f"the newest email" if cfg["newest"] == 1 else f"the newest {cfg['newest']} emails"
    subj = f' with "{cfg["subject"]}" in the subject' if cfg.get("subject") else ""
    return (f"{what} in {acct} from {', '.join(cfg['senders'])}{subj}, within {cfg['days']} days: only attachments "
            f"matching {cfg['pattern']}. The emails' own text isn't read or kept.")


def sender_ok(addr: str, senders: list[str]) -> bool:
    addr = addr.lower()
    dom = addr.rsplit("@", 1)[-1]
    return any(addr == s if "@" in s else (dom == s or dom.endswith("." + s)) for s in senders)


def _parts(payload: dict):
    yield payload
    for p in payload.get("parts") or []:
        yield from _parts(p)


def _safe_name(name: str) -> str:
    name = Path(name.replace("\\", "/")).name
    name = re.sub(r"[^\w.\- ]", "_", name).strip(" .")[:120]
    return name or "attachment"


def fetch_files(cfg: dict, dest: Path, conn_id: str, report=lambda m, f=None: None) -> tuple[list[tuple[Path, str]], list[dict]]:
    """Download the matching attachments into dest. Returns ([(file, label)], report rows).
    Each email's sender is checked against the approved senders before anything is downloaded."""
    q = query(cfg)
    report("Searching your Gmail…", None)
    audit.log("gmail_search", connection=conn_id, query=q)
    found = (_api_get("/messages", {"q": q, "maxResults": cfg["newest"]}).get("messages") or [])[:cfg["newest"]]
    files, rows = [], []
    for i, m in enumerate(found):
        msg = _api_get(f"/messages/{m['id']}", {"format": "full"})
        headers = {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers", [])}
        addr = parseaddr(headers.get("from", ""))[1]
        when = datetime.fromtimestamp(int(msg.get("internalDate") or 0) / 1000, tz=timezone.utc).date().isoformat()
        where = f"{when} email from {addr or 'unknown sender'}"
        if not sender_ok(addr, cfg["senders"]):
            rows.append({"file": where, "status": "ignored", "detail": "the sender isn't one you approved; nothing was downloaded"})
            continue
        if cfg.get("subject") and cfg["subject"].lower() not in headers.get("subject", "").lower():
            rows.append({"file": where, "status": "ignored", "detail": "the subject doesn't match; nothing was downloaded"})
            continue
        took = 0
        for p in _parts(msg.get("payload") or {}):
            name, body = p.get("filename") or "", p.get("body") or {}
            if not name or not body.get("attachmentId"):
                continue
            if not fnmatch.fnmatch(name.lower(), cfg["pattern"].lower()):
                continue
            if int(body.get("size") or 0) > MAX_ATTACHMENT:
                rows.append({"file": f"{where}: {_safe_name(name)}", "status": "ignored", "detail": "larger than 20 MB"})
                continue
            report(f"Downloading {_safe_name(name)} ({i + 1} of {len(found)})…", None)
            a = _api_get(f"/messages/{m['id']}/attachments/{body['attachmentId']}")
            data = base64.urlsafe_b64decode(a.get("data", "") + "===")
            if len(data) > MAX_ATTACHMENT:
                continue
            folder = dest / f"{i:02d}-{took:02d}"            # one folder each, so file names stay as sent
            folder.mkdir(parents=True)
            f = folder / _safe_name(name)
            f.write_bytes(data)
            files.append((f, f"{when}: {f.name}"))
            took += 1
        if not took:
            rows.append({"file": where, "status": "ignored", "detail": f"no attachment matching {cfg['pattern']}"})
    audit.log("gmail_read", connection=conn_id, emails=len(found), attachments=len(files))
    if not found:
        rows.append({"file": "Gmail search", "status": "ignored", "detail": "no emails matched your search"})
    return files, rows
