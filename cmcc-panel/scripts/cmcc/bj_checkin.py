#!/usr/bin/env python3
"""Entry for the existing Beijing mobile check-in implementation."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol import ProtocolError
from cmcc.bj_checkin import BJCheckinError, run_bj_checkin
from cmcc.token_helper import ensure_app_token, parse_context, run_with_token_retry


def main(argv=None):
    parser = argparse.ArgumentParser(description="北京移动签到赢好礼")
    parser.add_argument("--dry-run", action="store_true", help="只查询签到状态")
    args = parser.parse_args(argv)

    context = parse_context()
    profile = context.get("profile") or {}
    region = profile.get("login_region") or {}
    province = str(region.get("province_code") or profile.get("province") or "")
    if province and province != "911":
        emit_summary("已跳过：北京签到仅限北京移动号码（当前省份 %s）" % province)
        return 0

    def execute():
        token = ensure_app_token()
        context = parse_context()
        phone, params = context["phone"], context["params"]
        if not phone or not token or not isinstance(params, dict) or not params:
            raise ActivityError("缺少北京签到设备档案或登录凭证，请在账号页换票")
        print("[步骤] 查询北京移动签到状态", flush=True)
        return run_bj_checkin(phone=phone, app_token=token, params=params,
                              dry_run=args.dry_run, emit=lambda line: print(line, flush=True))

    try:
        summary = run_with_token_retry(execute, is_coc=True)
        emit_summary(summary)
        return 0
    except (ActivityError, ProtocolError, BJCheckinError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：北京签到响应异常，请查看详细日志', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
