#!/usr/bin/env python3
"""灵犀福利官独立脚本入口。"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.execution import business_write_started
from cmcc.protocol import ProtocolError
from cmcc.lingxi_welfare import run_lingxi_welfare
from cmcc.lingxi_welfare_lock import WelfareSessionBusy
from cmcc.token_helper import (ensure_app_token, auto_refresh_app_token, is_authentication_error,
                               parse_context)


def skip_busy(error):
    print("[[SKIPPED]] " + str(error), flush=True)
    emit_summary("已跳过：" + str(error), successful=False)
    return 0


def main():
    parser = argparse.ArgumentParser(description="灵犀福利官")
    parser.add_argument("--dry-run", action="store_true", help="查询福利官真实周打卡、阶梯奖品与已领卡券")
    guide = parser.add_mutually_exclusive_group()
    guide.add_argument("--try-guide", action="store_true", default=True,
                       help="发送参加指令获取活动入口并复查有效打卡（默认）")
    guide.add_argument("--no-guide", action="store_false", dest="try_guide",
                       help="查询已有打卡并领取已达标卡券，不发送参加指令")
    args = parser.parse_args()

    app_token = ensure_app_token() or os.environ.get("ACCOUNT_APP_TOKEN")
    phone = os.environ.get("ACCOUNT_PHONE")
    if not app_token or not phone:
        emit_summary('运行失败：缺少 ACCOUNT_APP_TOKEN 或 ACCOUNT_PHONE 凭证', successful=False)
        return 1

    profile = parse_context()["profile"]
    if not isinstance(profile, dict) or not profile.get("params"):
        emit_summary('运行失败：缺少设备档案中的 params 参数，请先导入当前账号的设备档案', successful=False)
        return 1

    try:
        summary = run_lingxi_welfare(app_token, phone, profile["params"], dry_run=args.dry_run,
                                    region=profile.get("login_region") or profile,
                                    sdk_device_id=profile.get("lingxi_device_id"), try_guide=args.try_guide)
        emit_summary(summary)
        return 1 if getattr(summary, "failed_count", 0) else 0
    except WelfareSessionBusy as error:
        return skip_busy(error)
    except (ActivityError, ProtocolError) as error:
        err_msg = str(error)
        if not business_write_started() and is_authentication_error(error):
            new_app_token = auto_refresh_app_token()
            if new_app_token and new_app_token != app_token:
                try:
                    profile = parse_context()["profile"]
                    summary = run_lingxi_welfare(new_app_token, phone, profile["params"], dry_run=args.dry_run,
                                                region=profile.get("login_region") or profile,
                                                sdk_device_id=profile.get("lingxi_device_id"), try_guide=args.try_guide)
                    emit_summary(summary)
                    return 1 if getattr(summary, "failed_count", 0) else 0
                except WelfareSessionBusy as retry_err:
                    return skip_busy(retry_err)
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
