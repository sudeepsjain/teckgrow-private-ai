"""The tool's copy of the data types must match the contract in the agents repository (types/).
Update the copy with `python scripts/sync_types.py`."""
from __future__ import annotations

import json

import pytest

from test_core import AGENTS, ROOT

TYPES = AGENTS.parent / "types"          # AGENTS is <agents repo>/packages
OURS = ROOT / "tgagent" / "datatypes"


def _load(folder):
    return {f.name: json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*.json"))}


def test_the_tool_ships_the_published_data_types():
    if not TYPES.is_dir():
        pytest.skip("the teckgrow-agents repository (with types/) isn't next to this one (or set TG_AGENTS_DIR)")
    theirs, ours = _load(TYPES), _load(OURS)
    assert sorted(ours) == sorted(theirs), "run python scripts/sync_types.py"
    for name in theirs:
        assert ours[name] == theirs[name], f"{name} differs from the agents repository: run python scripts/sync_types.py"
