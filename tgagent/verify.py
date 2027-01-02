"""Is an agent's data loaded correctly? Plain checks on the sources and records, no model, so it is
fast enough for a button. Sample data is checked against the known answers its package declares
(`sample.expect` in package.json: how many records of each type each sample source must give).

Also switches one kind of an agent's data between the package's sample and your own sources.
"""
from __future__ import annotations

from datetime import datetime

from . import agent_config, connections, datatypes, packages, records

ORDER = {"ok": 0, "empty": 0, "warning": 1, "problem": 2}


def _worst(states) -> str:
    return max(states, key=lambda s: ORDER[s], default="ok")


def _expected(cid: str, rtype: str) -> int | None:
    """How many `rtype` records the package's sample for connector `cid` must give, if it says."""
    meta = packages.connectors().get(cid) or {}
    m = packages.installed().get(meta.get("package", ""), {})
    want = ((m.get("sample") or {}).get("expect") or {}).get(cid, {})
    cat = datatypes.catalogue()
    for t, n in want.items():
        if datatypes.key(t, cat) == rtype:
            return int(n)
    return None


def _n(n: int, label: str) -> str:
    """"5 holdings", "1 loan" (labels are plural; "your profile and goals" stays as it is)."""
    if n == 1 and " and " in label:
        return label
    return f"{n} {label[:-1] if n == 1 and label.endswith('s') and ' and ' not in label else label}"


def _lower(label: str) -> str:
    """"Bank balances" -> "bank balances", but "SIP purchases" stays."""
    return label if label[1:2].isupper() else label[:1].lower() + label[1:]


def _days_since(at: str | None) -> int | None:
    try:
        return (datetime.now() - datetime.fromisoformat(at)).days if at else None
    except ValueError:
        return None


def sample_connectors(rtype: str) -> list[tuple[str, str]]:
    """(package id, connector id) of installed sample data that brings in this kind of data."""
    metas = packages.connectors()
    return [(pid, cid) for pid in packages.installed() for cid in packages.sample_folders(pid)
            if rtype in (metas.get(cid) or {}).get("provides", [])]


def _feeding(aid: str, rtype: str, conns: list[dict], metas: dict) -> list[dict]:
    pick = agent_config.binding(aid, rtype)
    return [c for c in conns if rtype in (metas.get(c["connector"]) or {}).get("provides", [])
            and (pick == agent_config.ALL or c["id"] in pick)]


def agent(aid: str) -> dict:
    """{"state": ok|warning|problem, "summary", "types": [{type, label, required, state, count,
    sample, sample_available, checks: [{state, text}]}]} for one agent."""
    m = packages.agents_meta()[aid]
    a = packages.load_agent(aid)
    conns, metas, cat = connections.all_connections(), packages.connectors(), datatypes.catalogue()
    stale = getattr(a, "stale_days", None) or 45
    types = []
    for s in m["slots"]:
        t = s["type"]
        if t == "identifiers":
            continue
        label = _lower(datatypes.label(t, cat))
        feeding = _feeding(aid, t, conns, metas)
        samples = [c for c in feeding if connections.is_sample(c)]
        checks, total, used = [], 0, []
        for c in feeding:
            st, name = c.get("status") or {}, c["label"]
            n = records.counts(c["id"]).get(t, 0)
            if not connections.consent_live(c):
                checks.append({"state": "problem", "text": f"{name}: your consent ended on {c['consent']['expires']}, "
                                                           "so its data isn't used. Renew it in Sources."})
                continue
            res = st.get("result")
            if res == "never":
                checks.append({"state": "problem", "text": f"{name}: not read yet. Open it in Sources and press Read now."})
                continue
            total += n
            used.append(c)
            if res == "broken":
                kept = f" The {_n(n, label)} from its last good read {'is' if n == 1 else 'are'} still used." if n else ""
                checks.append({"state": "problem", "text": f"{name}: the last read failed: {st.get('message', '')}{kept}"})
                continue
            exp = _expected(c["connector"], t) if connections.is_sample(c) else None
            if exp is not None:
                checks.append({"state": "ok", "text": f"{name}: the sample has no {_lower(label)}, as expected."}
                              if n == exp == 0 else
                              {"state": "ok", "text": f"{name}: sample loaded correctly ({_n(n, label)}, as expected)."}
                              if n == exp else
                              {"state": "problem", "text": f"{name}: the sample should give {_n(exp, label)}, but {n} "
                                                           "were loaded. Turn Sample data off and on to load it again."})
            elif n == 0:
                checks.append({"state": "warning", "text": f"{name}: read, but it held no {label}."})
            else:
                checks.append({"state": "ok", "text": f"{name}: {_n(n, label)} loaded."})
            if res == "warning":
                checks.append({"state": "warning", "text": f"{name}: {st.get('message', '')}"})
            if (st.get("skipped") or {}).get(t):
                checks.append({"state": "warning", "text": f"{name}: {st['skipped'][t]} {label} didn't fit the expected "
                                                           "format and were left out."})
            age = _days_since(st.get("at"))
            if age is not None and age > stale and not connections.is_sample(c):
                checks.append({"state": "warning", "text": f"{name}: last read {age} days ago. Read it again for "
                                                           "up-to-date answers."})
        if used:
            flagged = sum(1 for r in records.load([t], used).get(t, []) if isinstance(r, dict) and r.get("check"))
            if flagged:
                checks.append({"state": "warning", "text": f"{flagged} {label} are marked to check against their "
                                                           "statement. Look at them under Check the data."})
        if samples and len(samples) < len(feeding):
            checks.append({"state": "warning", "text": "Made-up sample data is mixed with your own here, so totals add "
                                                       "both. Turn Sample data off to use only yours."})
        if not total and not any(x["state"] == "problem" for x in checks):
            checks.append({"state": "problem" if s["required"] else "empty",
                           "text": f"Nothing brings in {label}. Add a source, or turn on Sample data to try it."
                           if s["required"] else f"No {label} (optional: answers work without them)."})
        types.append({"type": t, "label": datatypes.label(t, cat), "required": s["required"], "count": total,
                      "state": _worst(x["state"] for x in checks), "checks": checks,
                      "sample": bool(feeding) and len(samples) == len(feeding),
                      "sample_available": bool(sample_connectors(t))})
    state = _worst(x["state"] for x in types)
    n_src = len({c["id"] for x in types for c in _feeding(aid, x["type"], conns, metas)})
    summary = {"ok": f"Data loaded correctly from {n_src} source{'s' if n_src != 1 else ''}.",
               "warning": "Data is loaded, with things to look at.",
               "problem": "Some data isn't loaded correctly."}[state]
    if state != "problem" and types and all(x["sample"] or x["state"] == "empty" for x in types):
        summary += " All of it is made-up sample data."
    return {"agent": aid, "state": state, "summary": summary, "types": types}


def set_sample(aid: str, rtype: str, on: bool, report=lambda m, f=None: None) -> dict:
    """Use the package's sample data for this kind of the agent's data (on), or only your own
    sources (off). Other agents and this agent's other kinds of data keep the sources they had."""
    m = packages.agents_meta().get(aid)
    if not m or rtype not in m["needs"]:
        raise ValueError("That agent doesn't use that kind of data.")
    metas = packages.connectors()
    providers = [c for c in connections.all_connections() if rtype in (metas.get(c["connector"]) or {}).get("provides", [])]
    if on:
        samples = [c for c in providers if connections.is_sample(c) and connections.consent_live(c)]
        if not samples:
            made = sample_connectors(rtype)
            if not made:
                raise ValueError(f"No installed package has sample data for {datatypes.label(rtype).lower()}.")
            before = {t: agent_config.binding(aid, t) for t in m["needs"]}
            for pid, cid in made:
                c = connections.add_sample(pid, cid, agents=[aid], report=report)
                samples.append(c)
                for t in set(metas[cid]["provides"]) & set(m["needs"]) - {rtype}:   # only this kind changes
                    prev = before[t]
                    agent_config.set_binding(aid, t, prev if prev != agent_config.ALL else
                                             [x["id"] for x in providers_of(t) if x["id"] != c["id"]])
        agent_config.set_binding(aid, rtype, [c["id"] for c in samples])
    else:
        agent_config.set_binding(aid, rtype, [c["id"] for c in providers if not connections.is_sample(c)])
    return agent(aid)


def providers_of(rtype: str) -> list[dict]:
    metas = packages.connectors()
    return [c for c in connections.all_connections() if rtype in (metas.get(c["connector"]) or {}).get("provides", [])]
