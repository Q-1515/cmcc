#!/usr/bin/env python3
"""E 豆小店独立脚本入口。"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol import ProtocolError
from cmcc.ebean_shop import run_ebean_shop
from cmcc.execution import business_write_started
from cmcc.token_helper import ensure_app_token, auto_refresh_app_token


def main():
    parser = argparse.ArgumentParser(description="E 豆小店")
    parser.add_argument("--dry-run", action="store_true", help="查询全国/北京AI豆、卡券和官方商品目录，不触发免费发券或兑换")
    parser.add_argument("--try-free-coupon", action="store_true", help="显式检查一次官方免费发券；默认只查询，业务写不重试")
    args = parser.parse_args()

    app_token = ensure_app_token() or os.environ.get("ACCOUNT_APP_TOKEN")
    phone = os.environ.get("ACCOUNT_PHONE")
    if not app_token or not phone:
        emit_summary('运行失败：缺少 ACCOUNT_APP_TOKEN 或 ACCOUNT_PHONE 凭证', successful=False)
        return 1

    extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
    profile = extra.get("cmcc") if isinstance(extra, dict) else {}
    if not isinstance(profile, dict) or not profile.get("params"):
        emit_summary('运行失败：缺少设备档案中的 params 参数，请先导入当前账号的设备档案', successful=False)
        return 1

    try:
        summary = run_ebean_shop(app_token, phone, profile["params"], dry_run=args.dry_run, try_free_coupon=args.try_free_coupon)
        emit_summary(summary)
        return 0
    except (ActivityError, ProtocolError) as error:
        err_msg = str(error)
        if not business_write_started() and any(w in err_msg for w in ("过期", "失效", "票据", "重新登录", "401")):
            new_app_token = auto_refresh_app_token()
            if new_app_token and new_app_token != app_token:
                try:
                    summary = run_ebean_shop(new_app_token, phone, profile["params"], dry_run=args.dry_run, try_free_coupon=args.try_free_coupon)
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
