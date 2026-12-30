#!/usr/bin/env python3
"""Report the audited protocol gap without refreshing or exporting credentials."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol_status import require_verified_protocol


def main():
    parser = argparse.ArgumentParser(description="活动协议核验")
    parser.add_argument("--dry-run", action="store_true", help="检查当前脚本的协议接入状态")
    parser.parse_args()
    try:
        require_verified_protocol("rank_lexiaoxiao")
    except ActivityError as error:
        emit_summary(str(error))
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
