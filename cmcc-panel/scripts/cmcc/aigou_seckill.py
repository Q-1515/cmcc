#!/usr/bin/env python3
"""移动AI你·爱购日秒杀独立脚本入口。"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.aigou_seckill import run_aigou_seckill
from cmcc.coc_activities import CocClient
from cmcc.token_helper import ensure_app_token, auto_refresh_app_token


def main():
    parser = argparse.ArgumentParser(description="移动AI你·爱购日秒杀")
    parser.add_argument("--dry-run", action="store_true", help="只查询，不执行秒杀抢购")
    args = parser.parse_args()

    app_token = ensure_app_token() or os.environ.get("ACCOUNT_APP_TOKEN")
    if not app_token:
        emit_summary('运行失败：缺少 ACCOUNT_APP_TOKEN 凭证', successful=False)
        return 1

    action_started = False
    try:
        with CocClient(app_token) as client:
            action_started = True
            summary = run_aigou_seckill(client, dry_run=args.dry_run)
        emit_summary(summary)
        return 1 if getattr(summary, "failed_count", 0) else 0
    except ActivityError as error:
        err_msg = str(error)
        if not action_started and any(w in err_msg for w in ("过期", "失效", "票据", "重新登录", "401")):
            new_app_token = auto_refresh_app_token()
            if new_app_token and new_app_token != app_token:
                try:
                    with CocClient(new_app_token) as client:
                        summary = run_aigou_seckill(client, dry_run=args.dry_run)
                    emit_summary(summary)
                    return 1 if getattr(summary, "failed_count", 0) else 0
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
