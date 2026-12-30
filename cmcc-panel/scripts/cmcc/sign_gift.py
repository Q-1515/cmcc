#!/usr/bin/env python3
"""Compatibility entry for daily sign-in and cumulative rewards."""

import sys

from activity import main


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.argv.insert(1, "sign")
    sys.exit(run_accounts(main))
