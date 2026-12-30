#!/usr/bin/env python3
"""全量活动独立脚本入口（兼容原有 cmcc_sign.py 命令行调用方式）。"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.full_run import run_full
from cmcc.execution import emit_summary
from cmcc.token_helper import ensure_app_token, ensure_session_token


def main():
    parser = argparse.ArgumentParser(description="全量活动一键全跑脚本")
    parser.add_argument("--tasks", action="store_true", help="包含浏览任务")
    parser.add_argument("--games", action="store_true", help="包含拓展游戏活动")
    parser.add_argument("--seed", action="store_true", help="包含AI豆苗")
    parser.add_argument("--wed", action="store_true", help="包含周三充值日")
    parser.add_argument("--gold", action="store_true", help="包含其他活动")
    parser.add_argument("--dry-run", action="store_true", help="只查询，不执行写入")
    args = parser.parse_args()

    phone = os.environ.get("ACCOUNT_PHONE")
    app_token = ensure_app_token() or os.environ.get("ACCOUNT_APP_TOKEN")
    session_token = ensure_session_token() or os.environ.get("ACCOUNT_SESSION_TOKEN") or os.environ.get("QWHD_SESSION_TOKEN")
    app_token = os.environ.get("ACCOUNT_APP_TOKEN") or app_token
    extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
    profile = extra.get("cmcc") if isinstance(extra, dict) else None

    summary = run_full(
        phone=phone,
        app_token=app_token,
        session_token=session_token,
        profile=profile,
        dry_run=args.dry_run,
    )
    emit_summary(summary)
    return 1 if getattr(summary, "failed_count", 0) else 0


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
