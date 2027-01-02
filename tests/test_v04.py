"""v0.4: the data type catalogue, manifest v2 (the agent signature), bindings and settings.
No model needed: run with `pytest`."""
from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from test_core import AGENTS, _install_all, _pkg_files, _sample_sources, _zip, home  # noqa: F401  (home is a fixture)

DEMO_CONNECTOR = '''
def detect(path):
    return path.suffix == ".txt"

def parse(path, options):
    return {"holdings": [{"name": "Good fund", "value": 10.0, "as_of": "2026-12-01"},
                         {"name": "Bad fund", "value": "lots"},
                         {"value": 5.0}]}
'''
DEMO_AGENT = '''
from tgagent.agent_api import BaseAgent

class Agent(BaseAgent):
    data_description = "holdings"
    intents = {"total": "the total value of holdings"}

    def facts(self, intent, question, data):
        rows = data.get("holdings", [])
        return {"total": sum(r["value"] for r in rows), "style": self.settings["style"]}

    def masked_context(self, data, vault, question):
        return ""
'''


def _demo_manifest(**over):
    m = {"id": "demo-pack", "name": "Demo", "version": "1.0.0", "description": "A v2 test package.", "author": "Tests",
         "min_core": "0.4.0", "permissions": {"large_model": "never"},
         "connectors": [{"id": "demo-files", "name": "Demo files", "kind": "folder", "entry": "conn.py",
                         "provides": ["finance.holding/1"], "description": "Reads .txt files."}],
         "agents": [{"id": "demo", "name": "Demo", "entry": "agent.py", "description": "Totals holdings.",
                     "needs": [{"type": "finance.holding/1", "required": True, "purpose": "To add them up"},
                               {"type": "research.note/1", "required": False, "purpose": "Context"}],
                     "settings": {"style": {"type": "choice", "label": "Style", "options": ["short", "long"], "default": "short"}},
                     "permissions": {"network": "none", "act": "never"}, "color": "#2457c5"}]}
    m.update(over)
    return m


def _install_demo(tmp_path, **over):
    from tgagent import packages
    files = {"package.json": _demo_manifest(**over), "__init__.py": "", "conn.py": DEMO_CONNECTOR, "agent.py": DEMO_AGENT}
    packages.install_from(_zip(tmp_path / "demo.zip", files), skip_requirements=True)
    return packages


# ---- the type catalogue -----------------------------------------------------------------------------
def test_catalogue_names_and_checks_types():
    from tgagent import datatypes
    assert datatypes.key("finance.holding/1", datatypes.core()) == "holdings"
    assert datatypes.key("holdings", datatypes.core()) == "holdings"
    assert datatypes.label("transactions", datatypes.core()) == "Transactions"
    kept, skipped = datatypes.check({"holdings": [{"name": "A", "value": 1.0}, {"name": "B", "value": True},
                                                  {"name": "C", "value": 2, "as_of": "Nov 2026"}],
                                     "made_up_type": [{"anything": 1}]}, datatypes.core())
    assert [r["name"] for r in kept["holdings"]] == ["A"]
    assert skipped["holdings"]["count"] == 2 and kept["made_up_type"]      # unknown types pass unchecked
    assert "value should be number" in datatypes.describe_skipped(skipped, datatypes.core())


def test_every_sample_record_fits_its_type(home):
    from tgagent import connections, datatypes
    _install_all()
    raw = {}
    from tgagent import packages
    for cid, folder in packages.sample_folders("finance-india").items():
        meta, mod = packages.connector_module(cid)
        recs, _ = connections.read_folder(mod, folder, meta.get("folder", {}).get("pattern", "*"),
                                          packages.sample_options("finance-india").get(cid, {}))
        for k, v in recs.items():
            raw.setdefault(k, []).extend(v)
    assert datatypes.check(raw)[1] == {}


def test_records_that_dont_fit_are_kept_out_and_explained(home, tmp_path):
    from tgagent import connections, records
    _install_demo(tmp_path)
    folder = tmp_path / "files"
    folder.mkdir()
    (folder / "a.txt").write_text("x")
    c = connections.add("demo-files", {"path": str(folder)}, expires_days=30)
    st = connections.refresh(c["id"])
    assert st["result"] == "warning" and "Kept out" in st["message"] and st["skipped"] == {"holdings": 2}
    assert [r["name"] for r in records.load(["holdings"], [c])["holdings"]] == ["Good fund"]


# ---- manifest v2 ----------------------------------------------------------------------------------
def test_manifest_v2_is_checked():
    from tgagent import packages
    assert packages.validate(_demo_manifest()) == []
    errs = packages.validate(_demo_manifest(min_core="0.3.0"))
    assert any("min_core must be 0.4.0" in e for e in errs)
    bad = _demo_manifest()
    a = bad["agents"][0]
    a["needs"][0]["type"] = "finance.nothing/1"
    a["settings"]["style"]["default"] = "medium"
    a["permissions"] = {"network": ["not a host!"], "act": "sometimes"}
    errs = " | ".join(packages.validate(bad))
    for part in ("unknown record type 'finance.nothing/1'", "default must be one of", "permissions.network", "permissions.act"):
        assert part in errs
    own = _demo_manifest(types={"film_notes": {"id": "media.film_note/1", "label": "Film notes", "schema": {"type": "object"}}})
    own["agents"][0]["needs"].append({"type": "media.film_note/1", "required": False})
    assert packages.validate(own) == []
    clash = _demo_manifest(types={"holdings": {"id": "x.y/1", "label": "x", "schema": {}}})
    assert any("core already defines" in e for e in packages.validate(clash))


def test_v2_agent_gets_slots_settings_and_ready_only_with_required_data(home, tmp_path):
    from tgagent import agent_config, connections, pipeline
    packages = _install_demo(tmp_path)
    meta = packages.agents_meta()["demo"]
    assert meta["needs"] == ["holdings", "research_notes"]
    assert [(s["type"], s["required"]) for s in meta["slots"]] == [("holdings", True), ("research_notes", False)]
    agent = packages.load_agent("demo")
    assert agent.settings == {"style": "short"}
    assert "demo" not in {a.ctx.agent_id for a in pipeline.ready_agents()}       # required holdings missing
    folder = tmp_path / "files"
    folder.mkdir()
    (folder / "a.txt").write_text("x")
    c = connections.add("demo-files", {"path": str(folder)}, expires_days=30)
    connections.refresh(c["id"])
    assert "demo" in {a.ctx.agent_id for a in pipeline.ready_agents()}          # optional notes not needed
    agent_config.set_settings("demo", meta["settings"], {"style": "long"})
    data, _ = pipeline.agent_data(agent)
    assert agent.facts("total", "", data) == {"total": 10.0, "style": "long"}
    with pytest.raises(ValueError):
        agent_config.set_settings("demo", meta["settings"], {"style": "huge"})
    agent_config.set_settings("demo", meta["settings"], {"style": "short"})       # the default isn't stored
    assert "demo" not in agent_config._read(home.AGENT_SETTINGS)


def test_a_0_3_manifest_still_installs_and_works(home, tmp_path):
    from tgagent import packages, pipeline
    packages.install_from(_zip(tmp_path / "hello.zip", _pkg_files()), skip_requirements=True)
    meta = packages.agents_meta()["hello"]
    assert meta["needs"] == ["notes"] and meta["slots"][0]["required"] is None
    assert pipeline.is_ready(meta, {"notes": [{"id": "c", "count": 1}]})          # the 0.3 rule: any data
    assert not pipeline.is_ready(meta, {"notes": []})


# ---- bindings -------------------------------------------------------------------------------------
def test_unbinding_a_source_hides_it_from_that_agent_only(home):
    from tgagent import agent_config, connections, pipeline
    packages = _install_all()
    _sample_sources("finance-india")
    port, tax = packages.load_agent("portfolio"), packages.load_agent("tax")
    before = pipeline.agent_data(tax)[0]["holdings"]
    cas = next(c for c in connections.all_connections() if c["connector"] == "cas-pdf")
    others = [c["id"] for c in connections.all_connections() if c["connector"] == "broker-holdings-csv"]
    agent_config.set_binding("tax", "holdings", others)
    after = pipeline.agent_data(tax)[0]["holdings"]
    assert after and len(after) < len(before) and all(r["_conn"] != cas["id"] for r in after)
    assert any(r["_conn"] == cas["id"] for r in pipeline.agent_data(port)[0]["holdings"])   # Portfolio still has it
    agent_config.set_binding("portfolio", "holdings", [])                       # holdings are required for Portfolio
    assert "portfolio" not in {a.ctx.agent_id for a in pipeline.ready_agents()}
    agent_config.set_binding("portfolio", "holdings", "all")
    assert "portfolio" in {a.ctx.agent_id for a in pipeline.ready_agents()}
    connections.revoke(others[0])                                               # a revoked source leaves the lists
    assert agent_config.binding("tax", "holdings") == []
    from tgagent import audit
    assert any(e["event"] == "binding_changed" for e in audit.tail(20))


def test_a_new_source_feeds_only_the_agents_you_tick(home, tmp_path):
    from tgagent import agent_config, connections
    _install_all()
    srcs = _sample_sources("finance-india")
    bank = next(c for c in srcs if c["connector"] == "bank-statements")
    folder = tmp_path / "more-bank"
    folder.mkdir()
    new = connections.add("bank-statements", {"path": str(folder)}, expires_days=30, agents=["bills"])
    assert agent_config.binding("bills", "transactions") == "all"               # ticked: still every source
    assert agent_config.binding("tax", "transactions") == [bank["id"]]          # not ticked: keeps what it had
    assert new["id"] not in agent_config.binding("cashflow", "transactions")


# ---- the screens' data and endpoints ----------------------------------------------------------------
def test_state_describes_each_agent_and_source(home):
    from tgagent.ui import server
    _install_all()
    _sample_sources("finance-india")
    s = server.state()
    port = next(a for a in s["agents"] if a["id"] == "portfolio")
    assert port["status"] == "check" and port["ready"]                          # sample data, not confirmed yet
    hold = next(x for x in port["slots"] if x["type"] == "holdings")
    assert hold["required"] is True and hold["purpose"] and len(hold["sources"]) == 2 and hold["binding"] == "all"
    assert not any(x["type"] == "identifiers" for x in port["slots"])
    ins = next(a for a in s["agents"] if a["id"] == "insurance")
    assert ins["settings"]["values"] == {"life_multiple": 10, "health_floor": 1000000}
    bank = next(c for c in s["sources"] if c["connector"] == "bank-statements")
    assert set(bank["feeds"]) == {"portfolio", "cashflow", "bills", "insurance", "tax"} and "identifiers" not in bank["provides"]
    assert s["types"]["holdings"]["label"] == "Holdings"


def test_binding_and_settings_endpoints(home):
    from tgagent import agent_config
    from tgagent.ui import server
    _install_all()
    _sample_sources("finance-india")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, body):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_port)
        c.request("POST", path, body=json.dumps(body), headers={"Cookie": f"{server.COOKIE_NAME}={server.cookie_secret()}", "Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    assert post("/api/bindings", {"agent": "tax", "type": "holdings", "sources": ["c-nope"]})[0] == 400
    assert post("/api/bindings", {"agent": "bills", "type": "holdings", "sources": "all"})[0] == 400   # not one of its needs
    st, _ = post("/api/bindings", {"agent": "tax", "type": "holdings", "sources": []})
    assert st == 200 and agent_config.binding("tax", "holdings") == []
    st, r = post("/api/agents/settings", {"id": "insurance", "values": {"life_multiple": 15}})
    assert st == 200 and r["values"]["life_multiple"] == 15
    st, r = post("/api/agents/settings", {"id": "insurance", "values": {"life_multiple": 99}})
    assert st == 400 and "between 5 and 25" in r["error"]
    httpd.shutdown()


def test_insurance_uses_its_settings(home):
    from tgagent import agent_config, pipeline
    packages = _install_all()
    _sample_sources("finance-india")
    ins = packages.load_agent("insurance")
    data, _ = pipeline.agent_data(ins)
    base = ins.cover(data)
    agent_config.set_settings("insurance", packages.agents_meta()["insurance"]["settings"], {"life_multiple": 15, "health_floor": 2000000})
    more = ins.cover(data)
    assert more["life_cover_needed"] > base["life_cover_needed"] and more["rule_life"].startswith("15 years")
    assert more["health_floor"] == 2000000 and "20 lakh" in more["rule_health"]
