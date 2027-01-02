"""Copy the data type contract from the agents repository into the tool.

The source of truth for the core data types is `types/` in the teckgrow-agents repository (the
agents page, where developers read the contract). The tool ships a copy in tgagent/datatypes/.
Run this after a type is added or changed there; tests/test_contract.py checks the two match.

    python scripts/sync_types.py                 # uses ..\\teckgrow-agents, or TG_AGENTS_DIR
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "tgagent" / "datatypes"


def agents_types() -> Path:
    base = Path(os.environ.get("TG_AGENTS_DIR") or ROOT.parent / "teckgrow-agents")
    return base / "types"


def main() -> int:
    src = agents_types()
    files = sorted(src.glob("*.json")) if src.is_dir() else []
    if not files:
        print(f"No type files in {src}. Clone teckgrow-agents next to this repository, or set TG_AGENTS_DIR.")
        return 1
    for f in files:
        json.loads(f.read_text(encoding="utf-8"))          # refuse to copy a file that isn't JSON
    gone = sorted({p.name for p in DEST.glob("*.json")} - {f.name for f in files})
    if gone:
        print("These types are in the tool but not in the agents repository. A type is never removed "
              "(a breaking change makes a new version), so nothing was copied: " + ", ".join(gone))
        return 1
    for f in files:
        (DEST / f.name).write_bytes(f.read_bytes())
    print(f"Copied {len(files)} types from {src}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
