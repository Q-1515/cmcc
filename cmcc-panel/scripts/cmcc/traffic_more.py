#!/usr/bin/env python3
"""流量越用越多独立脚本入口。"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol import ProtocolError
from cmcc.token_helper import ensure_app_token, auto_refresh_app_token
from cmcc.traffic_more import run_traffic_more


def main():
    parser = argparse.ArgumentParser(description="流量越用越多")
    parser.add_argument("--dry-run", action="store_true", help="查询套餐余量、北京阶梯资格和进度，不发送办理短信或订购")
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

    region = profile.get("login_region") or {}
    province = str(region.get("province_code") or profile.get("province") or "")
    if province and province != "911":
        emit_summary("已跳过：流量越用越多仅限北京移动号码（当前省份 %s）" % province)
        return 0

    try:
        summary = run_traffic_more(app_token, phone, profile["params"], dry_run=args.dry_run)
        emit_summary(summary)
        return 0
    except (ActivityError, ProtocolError) as error:
        err_msg = str(error)
        if any(w in err_msg for w in ("过期", "失效", "票据", "重新登录", "401")):
            new_app_token = auto_refresh_app_token()
            if new_app_token and new_app_token != app_token:
                try:
                    summary = run_traffic_more(new_app_token, phone, profile["params"], dry_run=args.dry_run)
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
