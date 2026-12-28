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
    assert pg.locator("table.sources tr").count() == 1 + 5
