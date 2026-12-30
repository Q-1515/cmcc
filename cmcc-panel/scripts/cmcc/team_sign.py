#!/usr/bin/env python3
"""Have the first enabled account invite the remaining accounts into its team."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from core import DB_FILE
from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol import ProtocolError
from cmcc.team_sign import run_system_group_sign


def main():
    parser = argparse.ArgumentParser(description="第一个账号邀请其余账号接受入团并查询组队进度")
    parser.add_argument("--dry-run", action="store_true", help="只查询团队进度")
    parser.add_argument("--account-id", action="append", help="参与组队的已启用账号，可重复指定；第一个账号发起邀请")
    args = parser.parse_args()
    try:
        summary = run_system_group_sign(DB_FILE, dry_run=args.dry_run, account_ids=args.account_id)
        emit_summary(summary)
        return 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：组队响应异常，请查看详细日志', successful=False)
        return 1


if __name__ == "__main__":
    sys.exit(main())
