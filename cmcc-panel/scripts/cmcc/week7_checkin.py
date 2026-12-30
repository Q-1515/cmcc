#!/usr/bin/env python3
"""7 日打卡分百万独立脚本入口。"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityClient, ActivityError
from cmcc.execution import emit_summary
from cmcc.token_helper import ensure_session_token, auto_refresh_session_token
from cmcc.week7_checkin import run_week7_checkin
from cmcc.protocol import DEFAULT_ACT_URL as ENTRY


def main():
    parser = argparse.ArgumentParser(description="7 日打卡分百万")
    parser.add_argument("--dry-run", action="store_true", help="只查询打卡进度，不执行打卡")
    args = parser.parse_args()

    token = ensure_session_token(ENTRY) or os.environ.get("ACCOUNT_SESSION_TOKEN")
    if not token:
        emit_summary('运行失败：缺少 ACCOUNT_SESSION_TOKEN 凭证', successful=False)
        return 1

    action_started = False
    try:
        with ActivityClient(token, referer=ENTRY) as client:
            action_started = True
            summary = run_week7_checkin(client, dry_run=args.dry_run)
        emit_summary(summary)
        return 0
    except ActivityError as error:
        err_msg = str(error)
        if not action_started and any(w in err_msg for w in ("过期", "失效", "票据", "重新登录", "401")):
            new_token = auto_refresh_session_token(ENTRY)
            if new_token and new_token != token:
                try:
                    with ActivityClient(new_token, referer=ENTRY) as client:
                        summary = run_week7_checkin(client, dry_run=args.dry_run)
                    emit_summary(summary)
                    return 0
                except Exception as retry_err:
                    emit_summary('运行失败：' + str(retry_err), successful=False)
                    return 1
        emit_summary('运行失败：' + err_msg, successful=False)
        return 1
    except Exception as exc:
        emit_summary('运行失败：响应格式异常或网络超时', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
