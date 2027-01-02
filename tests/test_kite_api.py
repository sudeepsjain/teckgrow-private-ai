"""v0.5 Phase 2: the API transport, with Kite Connect as the first example. Only a fake Kite
server is used: no real Zerodha account. Run with `pytest`."""
from __future__ import annotations

import socket
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from fake_kite_api import KEY, SECRET, FakeKiteAPI
from test_core import _install_all, home  # noqa: F401  (home is a fixture)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def kite(monkeypatch):
    from tgagent import api_link
    monkeypatch.setattr(api_link, "KITE_PORT", _free_port())
    fake = FakeKiteAPI()
    yield fake
    fake.stop()


def _opts(fake, state_override=None):
    def browser(url):                             # the person signs in on (fake) Kite's page
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["api_key"] == KEY and q["v"] == "3"
        state = parse_qs(q["redirect_params"])["state"][0]
        from tgagent import api_link
        httpx.get(f"http://127.0.0.1:{api_link.KITE_PORT}/", params={
            "action": "login", "status": "success", "request_token": "req-1", "state": state_override or state})
    return {"base": fake.base, "open_browser": browser, "login_url": fake.base + "/connect/login"}


def _add(connections, secret=SECRET):
    return connections.add("zerodha-kite-api", {"keys": {"api_key": KEY, "api_secret": secret}}, label="Kite API", expires_days=30)


def test_keys_stay_out_of_the_source_list_and_are_encrypted(home, kite):
    from tgagent import connections
    packages = _install_all()
    if "zerodha-kite-api" not in packages.connectors():
        pytest.skip("this copy of the agents repo predates the Kite Connect API connector")
    c = _add(connections)
    assert "keys" not in c["config"] and c["transport"] == "api" and c["config"]["url"] == "https://api.kite.trade"
    assert SECRET not in home.CONNECTIONS.read_text(encoding="utf-8")
    assert SECRET.encode() not in (home.OAUTH / f"api-{c['id']}.enc").read_bytes()
    t = c["consent"]
    assert t["network"] == "api.kite.trade" and "GET /portfolio/holdings" in t["tools"] and "Orders" in t["never"]
    assert "never sees your Kite password" in t["note"]
    with pytest.raises(connections.ConnectionError_, match="Fill in"):
        connections.add("zerodha-kite-api", {"keys": {"api_key": KEY}})


def test_kite_sign_in_and_read_through_the_allow_list(home, kite):
    from tgagent import connections, packages, pipeline, records
    _install_all()
    if "zerodha-kite-api" not in packages.connectors():
        pytest.skip("this copy of the agents repo predates the Kite Connect API connector")
    c = _add(connections)
    r = connections.refresh(c["id"], api_opts=_opts(kite))
    assert r["result"] == "ok", r
    assert r["counts"]["holdings"] == 3 and r["counts"]["accounts"] == 1       # 2 stocks/ETFs (one empty skipped) + 1 fund
    assert r["calls"] == ["/portfolio/holdings", "/mf/holdings", "/user/margins"]
    assert ("POST", "/session/token") in kite.log and not any(p.startswith("/orders") for _, p in kite.log)
    data, _ = pipeline.agent_data(packages.load_agent("portfolio"))
    infy = next(h for h in data["holdings"] if h["symbol"] == "INFY")
    assert infy["units"] == 1200 and infy["institution"] == "Zerodha (Kite Connect)"
    assert "91234567" in records.load(["identifiers"], connections.live())["identifiers"]

    # a second read the same day reuses the day's sign-in
    n = kite.tokens
    assert connections.refresh(c["id"], api_opts=_opts(kite))["result"] == "ok" and kite.tokens == n

    # Kite ends sessions every morning: the read says so, and the next one signs in again
    kite.expired = True
    r = connections.refresh(c["id"], api_opts=_opts(kite))
    assert r["result"] == "broken" and "every morning" in r["message"]
    assert connections.refresh(c["id"], api_opts=_opts(kite))["result"] == "ok" and kite.tokens == n + 1

    # revoking logs out at Kite and deletes the keys
    connections.revoke(c["id"])
    assert ("DELETE", "/session/token") in kite.log and not (home.OAUTH / f"api-{c['id']}.enc").exists()


def test_a_wrong_secret_or_stale_link_is_explained(home, kite, monkeypatch):
    from tgagent import api_link, connections, packages
    _install_all()
    if "zerodha-kite-api" not in packages.connectors():
        pytest.skip("this copy of the agents repo predates the Kite Connect API connector")
    c = _add(connections, secret="wrong")
    r = connections.refresh(c["id"], api_opts=_opts(kite))
    assert r["result"] == "broken" and "redirect URL" in r["message"]
    monkeypatch.setattr(api_link, "LOGIN_WAIT", 1)
    c2 = _add(connections)
    r = connections.refresh(c2["id"], api_opts=_opts(kite, state_override="not-ours"))
    assert r["result"] == "broken" and "within 5 minutes" in r["message"]


def test_requests_outside_the_allow_list_are_refused_before_sending(home, kite):
    from tgagent import api_link, connections, packages
    _install_all()
    if "zerodha-kite-api" not in packages.connectors():
        pytest.skip("this copy of the agents repo predates the Kite Connect API connector")
    c = _add(connections)
    connections.refresh(c["id"], api_opts=_opts(kite))
    meta, _ = packages.connector_module("zerodha-kite-api")
    link = api_link.Link(meta["api"], c["id"], base=kite.base)
    before = list(kite.log)
    for path, params in [("/orders/regular", None), ("/gtt/triggers", None), ("/user/profile", None),
                         ("/portfolio/holdings", {"exchange": "NSE"})]:
        with pytest.raises(api_link.NotAllowed, match="outside the authority you gave me"):
            link.get(path, params)
    assert kite.log == before
    with pytest.raises(api_link.NotAllowed):                    # the declared address can't be swapped
        api_link.Link({**meta["api"], "base": "https://evil.example"}, c["id"])


def test_kite_sign_in_ends_at_six_in_the_morning_india_time():
    from tgagent.api_link import IST, kite_expiry
    early = datetime(2027, 1, 4, 5, 0, tzinfo=IST)
    late = datetime(2027, 1, 4, 10, 0, tzinfo=IST)
    assert datetime.fromtimestamp(kite_expiry(early), IST) == datetime(2027, 1, 4, 6, 0, tzinfo=IST)
    assert datetime.fromtimestamp(kite_expiry(late), IST) == datetime(2027, 1, 5, 6, 0, tzinfo=IST)


def test_manifest_api_blocks_are_checked():
    from tgagent import packages
    base = {"id": "api-pack", "name": "API", "version": "1.0.0", "description": "d", "permissions": {"large_model": "never"}}

    def conn(api):
        return {**base, "connectors": [{"id": "api-conn", "name": "A", "kind": "api", "entry": "c.py",
                                        "provides": ["holdings"], "description": "d", "api": api}]}
    good = {"base": "https://api.example.com/v1", "hosts": ["api.example.com"],
            "auth": {"type": "header-key", "header": "Authorization", "format": "Bearer {key}"},
            "allow": {"/holdings": {}, "/transactions": {"from": "*", "type": ["debit", "credit"]}}}
    assert packages.validate(conn(good)) == []
    assert any("api.base" in e for e in packages.validate(conn({**good, "base": "http://api.example.com"})))
    assert any("api.base" in e for e in packages.validate(conn({**good, "base": "https://other.example"})))
    assert any("auth.type" in e for e in packages.validate(conn({**good, "auth": {"type": "password"}})))
    assert any("plain path" in e for e in packages.validate(conn({**good, "allow": {"/../admin": {}}})))
    assert any('needs an "api" block' in e for e in packages.validate(conn(None)))


def test_header_key_sends_the_key_only_in_its_header(home):
    from tgagent import api_link
    seen = {}

    class H(__import__("http.server").server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen["auth"], seen["path"] = self.headers.get("X-Api-Key"), self.path
            b = b'{"rows": []}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
    import threading
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    api = {"base": "https://api.example.com", "hosts": ["api.example.com"],
           "auth": {"type": "header-key", "header": "X-Api-Key", "format": "{key}"}, "allow": {"/rows": {"page": "*"}}}
    api_link.save_keys("c-test", api, {"key": "k-123"})
    try:
        link = api_link.Link(api, "c-test", base=f"http://127.0.0.1:{srv.server_port}")
        assert link.get("/rows", {"page": 2}) == {"rows": []}
        assert seen == {"auth": "k-123", "path": "/rows?page=2"}
    finally:
        srv.shutdown()
