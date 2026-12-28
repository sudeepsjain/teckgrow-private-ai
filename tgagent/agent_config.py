"""What you configure per agent: which sources feed it, and its settings.

Bindings. For each agent and each kind of data it needs, either "all" (every live source that
brings that kind of data in: the default, and how 0.3 behaved) or a list of the sources you
picked. An agent never sees records from a source it isn't bound to.

    {"tax": {"holdings": ["c-1a2b3c4d"]}}      Tax gets holdings only from that one source

Settings. The values you chose for the fields an agent declares in its manifest; anything you
haven't set uses the manifest's default. Every change goes into the audit log.
"""
from __future__ import annotations

import json

from . import audit, paths

ALL = "all"


def _read(f) -> dict:
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def _write(f, data: dict) -> None:
    paths.ensure()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(f)


# ---- bindings ----------------------------------------------------------------------------
def bindings() -> dict:
    return _read(paths.BINDINGS)


def binding(agent_id: str, rtype: str) -> str | list[str]:
    return bindings().get(agent_id, {}).get(rtype, ALL)


def set_binding(agent_id: str, rtype: str, sources) -> None:
    if sources != ALL and not (isinstance(sources, list) and all(isinstance(s, str) for s in sources)):
        raise ValueError("sources must be \"all\" or a list of source ids")
    b = bindings()
    if sources == ALL:
        b.get(agent_id, {}).pop(rtype, None)
        if agent_id in b and not b[agent_id]:
            del b[agent_id]
    else:
        b.setdefault(agent_id, {})[rtype] = sorted(set(sources))
    _write(paths.BINDINGS, b)
    audit.log("binding_changed", agent=agent_id, type=rtype,
              sources="all" if sources == ALL else f"{len(set(sources))} chosen")


def allowed(agent_id: str, types: list[str], conns: list[dict]) -> dict[str, list[dict]]:
    """For each type, the connections (from those given) the agent may read it from."""
    b = bindings().get(agent_id, {})
    out = {}
    for t in types:
        pick = b.get(t, ALL)
        out[t] = list(conns) if pick == ALL else [c for c in conns if c["id"] in pick]
    return out


def on_new_source(conn_id: str, provides: list[str], needs_by_agent: dict[str, list[str]],
                  feed: list[str] | None, existing: dict[str, list[str]]) -> None:
    """Bind a new source. `feed` lists the agents you ticked (None: every agent that needs its data).
    An agent you didn't tick keeps exactly the sources it had: if it used "all", that becomes the
    list of sources it had before this one (`existing`: type -> ids of the other sources)."""
    b = bindings()
    changed = False
    for aid, needs in needs_by_agent.items():
        for t in set(needs) & set(provides):
            pick = b.get(aid, {}).get(t, ALL)
            if feed is None or aid in feed:
                if pick != ALL and conn_id not in pick:
                    b[aid][t] = sorted(pick + [conn_id])
                    changed = True
            elif pick == ALL:
                b.setdefault(aid, {})[t] = sorted(existing.get(t, []))
                changed = True
    if changed:
        _write(paths.BINDINGS, b)
        audit.log("binding_changed", connection=conn_id, agents="as chosen when the source was added")


def on_revoke(conn_id: str) -> None:
    b = bindings()
    hit = False
    for aid, types in b.items():
        for t, pick in types.items():
            if isinstance(pick, list) and conn_id in pick:
                pick.remove(conn_id)
                hit = True
    if hit:
        _write(paths.BINDINGS, b)


def forget_agent(agent_id: str) -> None:
    for f in (paths.BINDINGS, paths.AGENT_SETTINGS):
        d = _read(f)
        if d.pop(agent_id, None) is not None:
            _write(f, d)


# ---- settings ----------------------------------------------------------------------------
def settings(agent_id: str, schema: dict) -> dict:
    from .packages import setting_problem
    mine = _read(paths.AGENT_SETTINGS).get(agent_id, {})
    return {k: (mine[k] if k in mine and not setting_problem(f, mine[k]) else f.get("default"))
            for k, f in (schema or {}).items()}


def set_settings(agent_id: str, schema: dict, values: dict) -> dict:
    from .packages import setting_problem
    if not isinstance(values, dict):
        raise ValueError("values must be an object")
    errs = [f"{(schema.get(k) or {}).get('label', k)} {setting_problem(schema[k], v)}" if k in schema else f"unknown setting {k}"
            for k, v in values.items() if k not in schema or setting_problem(schema[k], v)]
    if errs:
        raise ValueError("; ".join(errs))
    d = _read(paths.AGENT_SETTINGS)
    mine = d.setdefault(agent_id, {})
    for k, v in values.items():
        if v == schema[k].get("default"):
            mine.pop(k, None)
        else:
            mine[k] = v
    if not mine:
        d.pop(agent_id)
    _write(paths.AGENT_SETTINGS, d)
    audit.log("settings_changed", agent=agent_id, changed=sorted(values))
    return settings(agent_id, schema)
