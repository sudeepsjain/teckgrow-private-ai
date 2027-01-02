"""v0.5: what a connector can tell the person about a file it read."""
from __future__ import annotations

from test_core import _zip, home  # noqa: F401  (home is a fixture)
from test_v04 import DEMO_AGENT, _demo_manifest

WARNING_CONNECTOR = '''
def detect(path):
    return path.suffix == ".txt"

def parse(path, options):
    return {"holdings": [{"name": "Good fund", "value": 10.0, "as_of": "2026-12-01", "check": "doesn't add up"}],
            "_warnings": ["1 fund(s) don't add up to the statement's unit balance; they're marked to check."]}
'''


def test_connector_warnings_reach_the_source_status(home, tmp_path):
    from tgagent import connections, packages, records
    files = {"package.json": _demo_manifest(), "__init__.py": "", "conn.py": WARNING_CONNECTOR, "agent.py": DEMO_AGENT}
    packages.install_from(_zip(tmp_path / "demo.zip", files), skip_requirements=True)
    d = tmp_path / "in"
    d.mkdir()
    (d / "statement.txt").write_text("x")
    c = connections.add("demo-files", {"path": str(d)}, expires_days=30)
    r = connections.refresh(c["id"])
    assert r["result"] == "warning" and "marked to check" in r["message"]
    assert r["files"][0]["status"] == "ok" and r["files"][0]["warnings"]
    assert "_warnings" not in str(r["counts"])                      # not stored as a kind of data
    assert records.load(["holdings"], connections.live())["holdings"][0]["check"] == "doesn't add up"


def test_a_read_where_every_file_fails_keeps_the_last_good_records(home, tmp_path):
    """A mistyped statement password used to save an empty read over the good one."""
    from tgagent import connections, packages, records
    conn = WARNING_CONNECTOR.replace("def parse(path, options):",
                                     "def parse(path, options):\n    if options.get('password') != 'right':\n"
                                     "        raise ValueError('Wrong password for statement.txt')")
    files = {"package.json": _demo_manifest(), "__init__.py": "", "conn.py": conn, "agent.py": DEMO_AGENT}
    packages.install_from(_zip(tmp_path / "demo.zip", files), skip_requirements=True)
    d = tmp_path / "in"
    d.mkdir()
    (d / "statement.txt").write_text("x")
    c = connections.add("demo-files", {"path": str(d)}, expires_days=30)
    assert connections.refresh(c["id"], {"password": "right"})["result"] == "warning"
    r = connections.refresh(c["id"], {"password": "wrong"})
    assert r["result"] == "broken" and "Wrong password" in r["message"] and "last good read are kept" in r["message"]
    assert len(records.load(["holdings"], connections.live())["holdings"]) == 1


# ---- passwords remembered on this PC ------------------------------------------------------------
LOCKED_CONNECTOR = '''
def detect(path):
    return path.suffix == ".txt"

def parse(path, options):
    want = path.read_text().strip()                  # each file says which password opens it
    tries = (options.get("_tries") or {}).get("password") or [options.get("password") or ""]
    for i, p in enumerate(tries):
        if p == want:
            return {"holdings": [{"name": path.stem, "value": 1.0, "as_of": "2026-12-01"}], "_worked": {"password": [i]}}
    raise ValueError(f"Wrong password for {path.name}")
'''


def _locked_source(tmp_path, several=True, **files_text):
    from tgagent import connections, packages
    m = _demo_manifest()
    m["connectors"][0]["refresh_options"] = [{"id": "password", "label": "Password", "secret": True,
                                             "remember": True, "several": several}]
    files = {"package.json": m, "__init__.py": "", "conn.py": LOCKED_CONNECTOR, "agent.py": DEMO_AGENT}
    packages.install_from(_zip(tmp_path / "demo.zip", files), skip_requirements=True)
    d = tmp_path / "in"
    d.mkdir()
    for name, pw in files_text.items():
        (d / f"{name}.txt").write_text(pw)
    return connections.add("demo-files", {"path": str(d)}, expires_days=30)


def test_a_password_is_remembered_only_once_it_opens_a_file(home, tmp_path):
    from tgagent import audit, connections, paths, records
    c = _locked_source(tmp_path, nsdl="PANAB1234C")
    r = connections.refresh(c["id"], {"password": "TYPO"}, remember=["password"])
    assert r["result"] == "broken" and connections.saved_counts(c["id"]) == {}          # a wrong one isn't kept
    r = connections.refresh(c["id"], {"password": "PANAB1234C"}, remember=["password"])
    assert r["result"] == "ok" and "remembered on this PC" in r["message"]
    assert connections.saved_counts(c["id"]) == {"password": 1}
    r = connections.refresh(c["id"])                                                  # nothing typed: the saved one
    assert r["result"] == "ok" and len(records.load(["holdings"], connections.live())["holdings"]) == 1
    # stored encrypted, and nowhere in plain text: not the file, the sources list, the audit log or the records
    secret_file = paths.OAUTH / f"src-{c['id']}.enc"
    assert b"PANAB1234C" not in secret_file.read_bytes()
    for f in paths.HOME.rglob("*"):
        if f.is_file() and f.suffix in (".json", ".jsonl", ".log", ".txt") and f.parent.name != "in":
            assert "PANAB1234C" not in f.read_text(encoding="utf-8", errors="ignore"), f
    assert any(e.get("event") == "password_remembered" for e in audit.tail(200))


def test_several_passwords_open_a_mixed_folder_and_removing_the_source_forgets_them(home, tmp_path):
    from tgagent import connections, paths
    c = _locked_source(tmp_path, nsdl="PANAB1234C", cams="chosen-on-form")
    connections.refresh(c["id"], {"password": "PANAB1234C"}, remember=["password"])     # opens one file: kept
    r = connections.refresh(c["id"], {"password": "chosen-on-form"}, remember=["password"])
    assert r["result"] == "ok" and r["files"][0]["status"] == r["files"][1]["status"] == "ok"
    assert connections.saved_counts(c["id"]) == {"password": 2}
    assert connections.refresh(c["id"])["result"] == "ok"                              # both files, nothing typed
    connections.revoke(c["id"])
    assert not (paths.OAUTH / f"src-{c['id']}.enc").exists()


def test_one_remembered_value_is_replaced_not_added_when_several_is_off(home, tmp_path):
    from tgagent import connections
    c = _locked_source(tmp_path, several=False, a="one")
    connections.refresh(c["id"], {"password": "one"}, remember=["password"])
    (tmp_path / "in" / "a.txt").write_text("two")
    connections.refresh(c["id"], {"password": "two"}, remember=["password"])
    assert connections.saved_counts(c["id"]) == {"password": 1}
    assert connections.forget_options(c["id"]) and connections.saved_counts(c["id"]) == {}
    assert connections.refresh(c["id"])["result"] == "broken"


def test_only_secret_options_can_be_remembered():
    from tgagent import packages
    m = _demo_manifest()
    m["connectors"][0]["refresh_options"] = [{"id": "year", "label": "Year", "remember": True},
                                             {"id": "pw", "label": "Password", "secret": True, "several": True}]
    errs = packages.validate(m)
    assert any("only a secret refresh option can be remembered" in e for e in errs)
    assert any('"several" needs "remember"' in e for e in errs)


# ---- did the data load correctly? Sample data per kind of data ---------------------------------------
import pytest  # noqa: E402


@pytest.fixture
def finance(home, monkeypatch):
    from test_core import _install_all
    from tgagent import connections
    monkeypatch.setattr(connections, "prepare_agents", lambda types, report=None: {})   # no model in these tests
    return _install_all()


def _by_type(v):
    return {t["type"]: t for t in v["types"]}


def test_sample_data_is_checked_against_the_packages_known_answers(finance):
    from tgagent import connections, records, verify
    connections.add_samples("finance-india")
    v = verify.agent("portfolio")
    assert v["state"] == "ok" and "made-up sample data" in v["summary"]
    h = _by_type(v)["holdings"]
    assert h["sample"] and h["count"] == 11
    assert any("sample loaded correctly (5 holdings, as expected)" in c["text"] for c in h["checks"])
    cas = next(c for c in connections.all_connections() if c["connector"] == "cas-pdf")
    records.save(cas, {"holdings": records.load(["holdings"], [cas])["holdings"][:3]})      # a load that lost records
    h = _by_type(verify.agent("portfolio"))["holdings"]
    assert h["state"] == "problem" and any("should give 5 holdings, but 3" in c["text"] for c in h["checks"])


def test_turning_sample_data_on_for_one_kind_changes_only_that(finance):
    from tgagent import agent_config, verify
    v = verify.agent("portfolio")
    assert _by_type(v)["holdings"]["state"] == "problem" and "Nothing brings in holdings" in \
        _by_type(v)["holdings"]["checks"][0]["text"]
    v = verify.set_sample("portfolio", "holdings", True)
    h = _by_type(v)["holdings"]
    assert h["sample"] and h["state"] == "ok" and h["count"] == 11
    assert _by_type(v)["accounts"]["state"] == "empty"                     # bank balances weren't touched
    assert agent_config.binding("tax", "holdings") == []                   # other agents keep what they had
    v = verify.set_sample("portfolio", "holdings", False)
    assert _by_type(v)["holdings"]["count"] == 0 and not _by_type(v)["holdings"]["sample"]


def test_own_data_mixed_with_sample_data_is_pointed_out(finance, tmp_path):
    import shutil
    from tgagent import connections, packages, verify
    connections.add_samples("finance-india")
    mine = tmp_path / "my-broker"
    shutil.copytree(packages.sample_folders("finance-india")["broker-holdings-csv"], mine)
    c = connections.add("broker-holdings-csv", {"path": str(mine)}, label="My broker", expires_days=30)
    connections.refresh(c["id"])
    h = _by_type(verify.agent("portfolio"))["holdings"]
    assert h["state"] == "warning" and any("mixed with your own" in x["text"] for x in h["checks"])
    h = _by_type(verify.set_sample("portfolio", "holdings", False))["holdings"]
    assert h["state"] == "ok" and h["count"] == 6 and any("My broker: 6 holdings loaded" in x["text"] for x in h["checks"])


def test_a_failed_read_and_an_unread_source_are_problems(finance, tmp_path):
    from tgagent import connections, verify
    d = tmp_path / "cas"
    d.mkdir()
    c = connections.add("cas-pdf", {"path": str(d)}, label="My CAS", expires_days=30)
    h = _by_type(verify.agent("portfolio"))["holdings"]
    assert h["state"] == "problem" and any("My CAS: not read yet" in x["text"] for x in h["checks"])
    import shutil
    from tgagent import packages
    shutil.copy(next(packages.sample_folders("finance-india")["cas-pdf"].glob("*.pdf")), d)
    connections.refresh(c["id"], {"password": "ABCPN1234K"})
    connections.refresh(c["id"], {"password": "WRONG1234X"})
    h = _by_type(verify.agent("portfolio"))["holdings"]
    assert h["state"] == "problem" and any("last read failed" in x["text"] and "5 holdings from its last good read" in x["text"]
                                           for x in h["checks"])


def test_sample_expect_is_validated():
    from tgagent import packages
    m = _demo_manifest(sample={"folders": {"demo-files": "sample"}, "expect": {"other": {"holdings": 1},
                                                                             "demo-files": {"holdings": "two"}}})
    errs = packages.validate(m)
    assert any("'other' has no sample folder" in e for e in errs)
    assert any("sample.expect.demo-files" in e for e in errs)


# ---- one address that keeps working: fixed port, lasting sign-in, one copy per port ---------------------
def test_the_browser_sign_in_survives_a_restart_and_each_copy_has_its_own(home, tmp_path, monkeypatch):
    from tgagent.ui import server
    server._COOKIE.clear()
    first = server.cookie_secret()
    server._COOKIE.clear()                                   # the app restarted (or the computer did)
    assert server.cookie_secret() == first
    assert first not in (home.KEYS / "ui-cookie.enc").read_bytes().decode("latin-1")   # stored encrypted
    import importlib
    monkeypatch.setenv("TGAGENT_HOME", str(tmp_path / "other-copy"))
    importlib.reload(home)
    home.ensure()
    server._COOKIE.clear()
    assert server.cookie_secret() != first                   # another copy signs in separately
    server._COOKIE.clear()


def test_a_second_start_finds_the_running_copy_and_the_port_cant_be_shared(home):
    import threading
    from tgagent.ui import server
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_port
    assert server._running_copy(port)                        # same copy: the start just opens it
    try:
        import pytest as _pt
        with _pt.raises(OSError):
            server.Server(("127.0.0.1", port), server.Handler)   # another program can't take the same port
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert not server._running_copy(port)


def test_start_with_windows_adds_and_removes_one_shortcut(home, tmp_path, monkeypatch):
    import sys
    if sys.platform != "win32":
        import pytest as _pt
        _pt.skip("Windows only")
    from tgagent import autostart
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))          # never the real Startup folder
    assert autostart.status() == {"supported": True, "on": False}
    assert autostart.enable()["on"]
    made = list(autostart.startup_dir().iterdir())
    assert [f.name for f in made] == [autostart.shortcut().name] and made[0].suffix == ".lnk"
    assert autostart.disable() == {"supported": True, "on": False}
    assert not list(autostart.startup_dir().iterdir())
    events = (home.HOME / "audit.jsonl").read_text(encoding="utf-8") if (home.HOME / "audit.jsonl").exists() else ""
    assert "autostart_on" in events and "autostart_off" in events


def test_your_own_browser_gets_in_without_the_link_but_a_redirect_from_a_site_does_not(home):
    import http.client
    import threading
    from tgagent.ui import server
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_port)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        r.read()
        return r.status, r.getheader("Set-Cookie") or ""
    try:
        st, cookie = get("/app", {"Sec-Fetch-Site": "none"})             # typed or a bookmark, this account
        assert st == 200 and cookie.startswith(server.COOKIE_NAME + "=")
        st, cookie = get("/", {"Sec-Fetch-Site": "same-origin"})          # the logo or Open the app
        assert st == 303 and cookie
        assert get("/app", {"Sec-Fetch-Site": "cross-site"})[0] == 403    # another site sent the browser here
        assert get("/api/state")[0] == 403                                # the data still needs the cookie
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_every_file_the_app_needs_is_packaged():
    """The published 0.4.0 left out tgagent/datatypes/*.json: installed copies showed raw type keys
    and didn't check records. Every non-Python file in the package must match package-data."""
    import fnmatch
    import subprocess
    import tomllib
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    rules = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]
    files = subprocess.run(["git", "ls-files", "tgagent"], cwd=root, capture_output=True, text=True).stdout.split()
    missing = []
    for f in files:
        if f.endswith(".py"):
            continue
        ok = False
        for pkg, globs in rules.items():
            base = pkg.replace(".", "/") + "/"
            if f.startswith(base) and any(fnmatch.fnmatch(f[len(base):], g) for g in globs):
                ok = True
        if not ok:
            missing.append(f)
    assert not missing, f"not packaged: {missing}"
