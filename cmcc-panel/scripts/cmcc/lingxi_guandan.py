#!/usr/bin/env python3
"""Compatibility entry for the unified official Guandan API game runner."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.cmcc.guandan import main


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
