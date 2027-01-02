"""v0.5 Phase 2: Gmail as a way for files to arrive. Only a fake Google is used: no real mailbox.
Run with `pytest`."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from fake_gmail import FakeGoogle
from test_core import AGENTS, _install_all, home  # noqa: F401  (home is a fixture)

CAS_PASSWORD = "ABCPN1234K"                  # the made-up PAN of the sample household
CLIENT = {"installed": {"client_id": "123456789012-abc.apps.googleusercontent.com", "client_secret": "GOCSPX-test-only",
                        "redirect_uris": ["http://localhost"]}}


@pytest.fixture
def google(monkeypatch):
    if not AGENTS.is_dir():
        pytest.skip("the teckgrow-agents repository isn't next to this one (or set TG_AGENTS_DIR)")
    from tgagent import gmail
    fake = FakeGoogle((AGENTS / "finance-india" / "sample" / "cas" / "cas_2026-11.pdf").read_bytes())
    monkeypatch.setattr(gmail, "AUTH_URL", fake.base + "/auth")
    monkeypatch.setattr(gmail, "TOKEN_URL", fake.base + "/token")
    monkeypatch.setattr(gmail, "REVOKE_URL", fake.base + "/revoke")
    monkeypatch.setattr(gmail, "API", fake.base + "/gmail/v1/users/me")
    yield fake
    fake.stop()


def _email_block(monkeypatch):
    """Give the CAS connector an "email" block even if this copy of the agents repo predates it."""
    from tgagent import packages
    orig = packages.connectors

    def patched():
        out = orig()
        if "cas-pdf" in out:
            out["cas-pdf"].setdefault("email", {"senders": ["camsonline.com", "kfintech.com"], "attachments": "cas*.pdf",
                                                "newest": 1, "days": 365})
        return out
    monkeypatch.setattr(packages, "connectors", patched)


def _connect(gmail, state_override=None):
    seen = {}

    def browser(url):                         # stands in for the person signing in on Google's page
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.update(q)
        httpx.get(q["redirect_uri"], params={"code": "good-code", "state": state_override or q["state"]})
    gmail.set_client(CLIENT)
    return gmail.connect(open_browser=browser), seen


def test_client_file_is_checked_and_kept_encrypted(home, google):
    from tgagent import gmail
    with pytest.raises(gmail.GmailError, match="Desktop app"):
        gmail.set_client({"web": {"client_id": "x.apps.googleusercontent.com", "client_secret": "s"}})
    with pytest.raises(gmail.GmailError):
        gmail.set_client({"installed": {"client_id": "not-google", "client_secret": "s"}})
    st = gmail.set_client(CLIENT)
    assert st["client"] and not st["connected"] and st["client_id"].startswith("123456789012")
    raw = (home.OAUTH / "google.enc").read_bytes()
    assert b"GOCSPX" not in raw and b"apps.googleusercontent" not in raw


def test_sign_in_uses_pkce_on_this_machine_and_keeps_the_token_encrypted(home, google):
    from tgagent import audit, gmail
    st, seen = _connect(gmail)
    assert st["connected"] and st["email"] == "test.user@example.com"
    assert seen["code_challenge_method"] == "S256" and seen["scope"] == gmail.SCOPE and seen["access_type"] == "offline"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:")
    token_call = next(f for m, p, f in google.log if p == "/token")
    assert token_call["code_verifier"] and token_call["grant_type"] == "authorization_code"
    assert b"rt-1" not in (home.OAUTH / "google.enc").read_bytes()
    assert audit.tail(5, event="gmail_connected")


def test_a_stale_sign_in_link_is_refused(home, google, monkeypatch):
    from tgagent import gmail
    monkeypatch.setattr(gmail, "LOGIN_WAIT", 1)
    with pytest.raises(gmail.GmailError, match="within"):
        _connect(gmail, state_override="someone-elses-state")
    assert not gmail.status()["connected"] and not any(p == "/token" for _, p, _ in google.log)


def test_gmail_source_reads_the_statement_with_the_same_parser(home, google, monkeypatch):
    from tgagent import connections, packages, paths, records
    _install_all()
    _email_block(monkeypatch)
    _connect(__import__("tgagent.gmail", fromlist=["x"]))
    c = connections.add("cas-pdf", {"senders": "camsonline.com", "newest": 2}, label="CAS by email", how="gmail",
                        expires_days=30)
    assert c["transport"] == "gmail" and c["config"]["pattern"].endswith(".pdf")
    assert "test.user@example.com" in c["consent"]["where"] and "own text isn't read" in c["consent"]["where"]
    assert c["consent"]["network"] == "gmail.googleapis.com, oauth2.googleapis.com"
    assert "gmail.readonly" in c["consent"]["note"] and "Send, delete" in c["consent"]["never"]

    r = connections.refresh(c["id"], {"password": CAS_PASSWORD})
    assert r["result"] == "ok", r
    rows = {f["file"]: f for f in r["files"]}
    phish = next(f for k, f in rows.items() if "evil.example" in k)
    assert phish["status"] == "ignored" and "isn't one you approved" in phish["detail"]
    assert any(f["status"] == "ok" and "cas_2026-11.pdf" in k for k, f in rows.items())

    # the same records as reading the sample folder
    meta, mod = packages.connector_module("cas-pdf")
    folder, _ = connections.read_folder(mod, AGENTS / "finance-india" / "sample" / "cas", "*.pdf", {"password": CAS_PASSWORD})
    assert r["counts"]["holdings"] == len(folder["holdings"]) > 0
    assert len(records.load(["holdings"], connections.live())["holdings"]) == len(folder["holdings"])

    # only the approved sender's matching attachment was downloaded; nothing was sent or changed
    fetched = [p for m, p, _ in google.log if "/attachments/" in p]
    assert fetched == ["/gmail/v1/users/me/messages/m-cams/attachments/a-cas"]
    assert all(p in ("/token",) for m, p, _ in google.log if m == "POST")
    search = next(q for m, p, q in google.log if p.endswith("/messages"))
    assert re.fullmatch(r"from:\(camsonline\.com\) has:attachment newer_than:\d+d", search["q"])
    assert not any((paths.HOME / "tmp").rglob("*.pdf"))          # downloaded files are deleted after parsing


def test_requests_outside_the_allow_list_are_refused_before_sending(home, google):
    from tgagent import gmail
    for method, url in [("POST", gmail.API + "/messages/send"), ("POST", gmail.API + "/messages/m-cams/modify"),
                        ("DELETE", gmail.API + "/messages/m-cams"), ("GET", gmail.API + "/settings/filters"),
                        ("POST", gmail.API + "/drafts"), ("GET", gmail.TOKEN_URL), ("GET", "https://evil.example/x")]:
        with pytest.raises(gmail.NotAllowed, match="outside the authority you gave me"):
            gmail._request(method, url)
    assert google.log == []


def test_an_ended_sign_in_is_explained(home, google, monkeypatch):
    from tgagent import connections, gmail
    _install_all()
    _email_block(monkeypatch)
    _connect(gmail)
    c = connections.add("cas-pdf", {"senders": ["camsonline.com"]}, how="gmail", expires_days=30)
    d = gmail._load()
    d["token"]["expires"] = 0
    gmail._save(d)
    google.refresh_ok = False
    r = connections.refresh(c["id"], {"password": CAS_PASSWORD})
    assert r["result"] == "broken" and "7 days" in r["message"] and "Connect Gmail again" in r["message"]
    assert not gmail.status()["connected"]


def test_revoking_the_last_gmail_source_deletes_records_and_the_sign_in(home, google, monkeypatch):
    from tgagent import connections, gmail, records
    _install_all()
    _email_block(monkeypatch)
    _connect(gmail)
    c = connections.add("cas-pdf", {"senders": ["camsonline.com"], "newest": 2}, how="gmail", expires_days=30)
    connections.refresh(c["id"], {"password": CAS_PASSWORD})
    assert records.load(["holdings"], connections.live())["holdings"]
    connections.revoke(c["id"])
    assert not records.load(["holdings"], connections.live()).get("holdings")
    assert google.revoked == ["rt-1"] and not gmail.status()["connected"]
    assert gmail.status()["client"]                          # the client file stays; only the sign-in goes


def test_gmail_needs_a_sign_in_and_a_connector_that_accepts_email(home, google, monkeypatch):
    from tgagent import connections, gmail, packages
    _install_all()
    _email_block(monkeypatch)
    with pytest.raises(connections.ConnectionError_, match="Connect Gmail"):
        connections.add("cas-pdf", {"senders": ["camsonline.com"]}, how="gmail")
    _connect(gmail)
    with pytest.raises(connections.ConnectionError_, match="can't arrive by gmail"):
        connections.add("bank-statements", {"senders": ["bank.example"]}, how="gmail")
    for bad in ({"senders": []}, {"senders": ["not an address"]}, {"senders": ["a.example"], "newest": 500}):
        with pytest.raises(connections.ConnectionError_):
            connections.add("cas-pdf", bad, how="gmail")
    assert connections.transports(packages.connectors()["cas-pdf"]) == ["folder", "gmail"]
    assert connections.transports(packages.connectors()["bank-statements"]) == ["folder"]


def test_manifest_email_blocks_are_checked():
    from tgagent import packages
    base = {"id": "mail-pack", "name": "Mail", "version": "1.0.0", "description": "d", "permissions": {"large_model": "never"}}

    def conn(**c):
        return {**base, "connectors": [{"id": "mail-files", "name": "M", "kind": "folder", "entry": "c.py",
                                        "provides": ["holdings"], "description": "d", **c}]}
    assert packages.validate(conn(email={"senders": ["camsonline.com", "x@bank.example"], "attachments": "*.pdf", "newest": 3})) == []
    assert any("senders" in e for e in packages.validate(conn(email={"senders": ["not a domain"]})))
    assert any("without folders" in e for e in packages.validate(conn(email={"senders": [], "attachments": "../*.pdf"})))
    assert any("only a connector that reads files" in e
               for e in packages.validate(conn(kind="mcp", mcp={"url": "https://a.example/mcp", "hosts": ["a.example"],
                                                                "allow": {"t": {}}}, email={"senders": []})))


def test_screens_get_the_ways_each_source_can_arrive(home, google, monkeypatch):
    from tgagent.ui import server
    _install_all()
    _email_block(monkeypatch)
    st = server.state()
    assert st["gmail"]["connected"] is False and st["connectors"]["cas-pdf"]["transports"] == ["folder", "gmail"]
    assert st["connectors"]["zerodha-kite-mcp"]["transports"] == ["mcp"]
