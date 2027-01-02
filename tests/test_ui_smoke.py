"""Click through the Agents screens in a real browser, against made-up sample data.

Skipped unless Playwright is installed and a Chrome is found (or TG_CHROME points to one).
Screenshots of each step are saved in pytest's temporary folder for review.
"""
from __future__ import annotations

import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from test_core import _install_all, _sample_sources, home  # noqa: F401  (home is a fixture)
from test_gmail import google  # noqa: F401  (a fixture)

CHROME = os.environ.get("TG_CHROME") or next((p for p in (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome") if Path(p).exists()), None)


@pytest.fixture
def page(home, tmp_path, monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    if not CHROME:
        pytest.skip("no Chrome found (set TG_CHROME)")
    from tgagent.ui import server
    monkeypatch.setattr(server, "setup_done", lambda cfg: True)     # no model needed for these screens
    _install_all()
    _sample_sources("finance-india")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    errors = []
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME)
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"http://127.0.0.1:{httpd.server_port}/?t={server.TOKEN}")
        pg.wait_for_selector("#side button", state="visible")
        pg.shots = tmp_path
        yield pg
        browser.close()
    httpd.shutdown()
    assert not errors, errors


def test_agents_data_choose_and_settings(page):
    pg = page
    base = pg.url.split("#")[0]
    pg.goto(base + "#agents")
    pg.wait_for_selector(".acard")
    assert pg.locator(".acard").count() == 5
    pg.screenshot(path=str(pg.shots / "1-agents.png"), full_page=True)

    pg.click(".acard:has-text('Portfolio')")
    pg.click(".tabs >> text=Data")
    pg.wait_for_selector(".slot .src")
    hold = pg.locator(".slot").filter(has_text="Holdings").first
    assert hold.locator(".src").count() == 2
    pg.screenshot(path=str(pg.shots / "2-portfolio-data.png"), full_page=True)

    hold.locator("text=Choose").click()                       # Portfolio: holdings from the broker export only
    pg.click("#bind-some")
    pg.locator("#drawer label.switch").filter(has_text="cas-pdf").locator("input").uncheck()
    pg.click("#drawer >> text=Save")
    pg.wait_for_selector("#drawer", state="hidden")
    pg.wait_for_timeout(500)
    hold = pg.locator(".slot").filter(has_text="Holdings").first
    assert hold.locator(".src").count() == 1 and "Only the sources you chose" in hold.inner_text()

    pg.goto(base + "#agent/tax/data")                         # Tax is unaffected
    pg.wait_for_selector("#agent-body h1:has-text('Tax')")
    pg.wait_for_selector(".slot .src")
    assert pg.locator(".slot").filter(has_text="Holdings").first.locator(".src").count() == 2

    pg.goto(base + "#agent/insurance/settings")
    pg.wait_for_selector("#set-life_multiple")
    pg.fill("#set-life_multiple", "15")
    pg.click(".form >> text=Save")
    pg.wait_for_selector(".toast")
    pg.reload()
    pg.wait_for_selector("#set-life_multiple")
    assert pg.input_value("#set-life_multiple") == "15"
    pg.screenshot(path=str(pg.shots / "3-insurance-settings.png"), full_page=True)

    pg.goto(base + "#sources")
    pg.wait_for_selector("table.sources")
    assert pg.locator("table.sources tr").count() == 1 + 8      # the sample sources, tax documents included


def test_gmail_setup_and_a_gmail_source(page, google, monkeypatch, tmp_path):
    """Setup → choose the client file → Connect Gmail (fake Google) → add the CAS as a Gmail source → read it."""
    import json
    import webbrowser
    from urllib.parse import parse_qs, urlparse

    import httpx
    from test_gmail import CAS_PASSWORD, CLIENT, _email_block

    def browser(url):                          # the person signs in on (fake) Google's page
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        httpx.get(q["redirect_uri"], params={"code": "good-code", "state": q["state"]})
    monkeypatch.setattr(webbrowser, "open", browser)
    _email_block(monkeypatch)
    client = tmp_path / "client_secret.json"
    client.write_text(json.dumps(CLIENT), encoding="utf-8")

    pg = page
    base = pg.url.split("#")[0]
    pg.goto(base + "#setup")
    pg.reload()
    pg.wait_for_selector("#gmail-card")
    pg.screenshot(path=str(pg.shots / "g1-setup-gmail.png"), full_page=True)
    pg.set_input_files("#gmail-client", str(client))
    pg.wait_for_selector("#gmail-card button:has-text('Connect Gmail'):not([disabled])")
    pg.click("#gmail-card button:has-text('Connect Gmail')")
    pg.wait_for_selector("#gmail-card:has-text('test.user@example.com')")
    pg.screenshot(path=str(pg.shots / "g2-gmail-connected.png"), full_page=True)

    pg.goto(base + "#sources")
    pg.click("text=+ Add a source")
    pg.click("#drawer .opt:has-text('CAS PDF')")
    pg.click("#how-gmail")
    assert "camsonline.com" in pg.input_value("#new-senders")
    pg.fill("#new-newest", "2")
    pg.dispatch_event("#new-newest", "change")
    pg.wait_for_selector("#drawer dd:has-text('gmail.readonly')")
    pg.screenshot(path=str(pg.shots / "g3-add-gmail-source.png"), full_page=True)
    pg.click("#drawer >> text=Give consent and add")
    pg.wait_for_selector("#drawer button:has-text('Read from Gmail')")
    pg.fill("#drawer input[type=password]", CAS_PASSWORD)
    pg.click("#drawer button:has-text('Read from Gmail')")
    pg.wait_for_selector("#drawer .badge.pass")
    pg.screenshot(path=str(pg.shots / "g4-gmail-source-read.png"), full_page=True)
    skipped = pg.locator("#drawer details").filter(has_text="Emails and attachments that weren't read")
    assert "isn't one you approved" in skipped.text_content()           # the look-alike sender was never opened


def test_kite_api_source_with_keys(page, monkeypatch):
    """Add the Kite Connect API source with (made-up) keys, then connect and read against a fake Kite."""
    import functools
    import socket

    from tgagent import api_link, packages
    if "zerodha-kite-api" not in packages.connectors():
        pytest.skip("this copy of the agents repo predates the Kite Connect API connector")
    from fake_kite_api import KEY, SECRET, FakeKiteAPI
    from test_kite_api import _opts
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        monkeypatch.setattr(api_link, "KITE_PORT", s.getsockname()[1])
    fake = FakeKiteAPI()
    monkeypatch.setattr(api_link, "fetch", functools.partial(api_link.fetch, **_opts(fake)))   # never the real Kite
    try:
        pg = page
        base = pg.url.split("#")[0]
        pg.goto(base + "#sources")
        pg.click("text=+ Add a source")
        pg.click("#drawer .opt:has-text('Kite Connect API')")
        pg.wait_for_selector("#key-api_key")
        pg.fill("#key-api_key", KEY)
        pg.fill("#key-api_secret", SECRET)
        pg.wait_for_selector("#drawer dd:has-text('GET /portfolio/holdings')")
        pg.screenshot(path=str(pg.shots / "k1-add-kite-api.png"), full_page=True)
        pg.click("#drawer >> text=Give consent and add")
        pg.click("#drawer button:has-text('Connect and read')")
        pg.wait_for_selector("#drawer .badge.pass")
        pg.screenshot(path=str(pg.shots / "k2-kite-api-read.png"), full_page=True)
        assert "records fetched" in pg.inner_text("#drawer") and KEY not in pg.content()
        assert not any(p.startswith("/orders") for _, p in fake.log)
    finally:
        fake.stop()


def test_a_fund_to_check_shows_on_the_check_screen(page, tmp_path, monkeypatch):
    """A CAS fund that casparser says doesn't add up: kept, marked, and the source warns."""
    casparser = pytest.importorskip("casparser")
    import sys
    from pypdf import PdfWriter
    from tgagent import connections
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "teckgrow-agents" / "tests"))
    from test_cas_real import _mf_statement                 # made-up data in casparser's own models
    w = ["'Example Nifty 50 Index Fund - Direct Growth' [EX001]: closing unit balance mismatch"]
    monkeypatch.setattr(casparser, "read_cas_pdf", lambda path, password, **k: _mf_statement(w))
    d = tmp_path / "real-cas"
    d.mkdir()
    pdf = PdfWriter()
    pdf.add_blank_page(200, 200)
    pdf.encrypt("x")
    with (d / "statement.pdf").open("wb") as f:
        pdf.write(f)
    c = connections.add("cas-pdf", {"path": str(d), "pattern": "*.pdf"}, expires_days=30)
    r = connections.refresh(c["id"], {"password": "x"})
    assert r["result"] == "warning" and "marked to check" in r["message"]
    pg = page
    base = pg.url.split("#")[0]
    pg.goto(base + "#agent/portfolio/check")
    row = pg.locator("#drawer tr").filter(has_text="Example Nifty 50 Index Fund")
    row.wait_for()
    assert "check against the statement" in row.text_content()
    assert "1 holding(s) don't add up" in pg.locator("#drawer").text_content()
    row.scroll_into_view_if_needed()
    pg.screenshot(path=str(pg.shots / "check-flagged.png"), full_page=False)


def test_remember_the_statement_password(page):
    """Type the CAS password once, tick Remember, read; next time the box can stay empty; Forget."""
    pg = page
    base = pg.url.split("#")[0]
    pg.goto(base + "#sources")
    pg.wait_for_selector("table.sources")
    pg.locator("table.sources tr").filter(has_text="Investment statement (CAS PDF)").first.locator("button:has-text('Manage')").click()
    pg.wait_for_selector("#drawer input[type=password]")
    assert "PAN in capitals" in pg.locator("#drawer").text_content()
    pg.fill("#drawer input[type=password]", "WRONG1234X")
    pg.check("#drawer input[data-rem]")
    pg.click("#drawer button:has-text('Read now')")
    pg.wait_for_selector("#drawer .badge.fail")
    assert "saved on this PC" not in pg.locator("#drawer").text_content()      # a wrong password isn't kept
    pg.fill("#drawer input[type=password]", "ABCPN1234K")
    pg.check("#drawer input[data-rem]")
    pg.click("#drawer button:has-text('Read now')")
    pg.wait_for_selector("#drawer p.msg:has-text('1 saved on this PC')")
    assert pg.get_attribute("#drawer input[type=password]", "placeholder") == "Leave empty to use the saved one"
    pg.screenshot(path=str(pg.shots / "remember-password.png"), full_page=False)
    pg.click("#drawer button:has-text('Read now')")                             # nothing typed: the saved one
    pg.wait_for_selector("#drawer p.msg:has-text('1 file(s) read')")
    pg.click("#drawer button:has-text('Forget it')")
    pg.wait_for_selector("#drawer p.msg:has-text('1 saved on this PC')", state="detached")
    assert pg.get_attribute("#drawer input[type=password]", "placeholder") is None


def test_data_tab_checks_loading_and_switches_to_sample_data(page, monkeypatch):
    """Each kind of data says whether it loaded correctly; Sample data can be switched on per kind;
    the agent card's Check data verifies before showing the data."""
    from tgagent import connections
    monkeypatch.setattr(connections, "prepare_agents", lambda types, report=None: {})     # no model needed
    pg = page
    base = pg.url.split("#")[0]
    pg.goto(base + "#agent/portfolio/data")
    pg.wait_for_selector(".slot .verdict")
    assert pg.locator(".slot").filter(has_text="Holdings").locator(".verdict").text_content().strip().endswith("Loaded correctly")
    pg.check("#sample-portfolio-holdings")
    pg.wait_for_selector(".slot:has-text('Holdings') .verdict:has-text('Sample loaded correctly')")
    assert pg.is_checked("#sample-portfolio-holdings")
    pg.screenshot(path=str(pg.shots / "data-tab-sample.png"), full_page=True)
    pg.goto(base + "#agents")
    pg.locator(".agent-card, .card").filter(has_text="Portfolio").first.locator("button:has-text('Check data')").click()
    pg.wait_for_selector("#drawer .verify")
    text = pg.locator("#drawer .verify").text_content()
    assert "sample loaded correctly (5 holdings, as expected)" in text and "sample loaded correctly (6 holdings" in text
    pg.screenshot(path=str(pg.shots / "check-verify.png"), full_page=False)
    pg.click("#drawer button[aria-label='Close'], #drawer .close")
    pg.goto(base + "#agent/portfolio/data")
    pg.uncheck("#sample-portfolio-holdings")
    pg.wait_for_selector(".slot:has-text('Holdings') .verdict:has-text('Loaded correctly')")
