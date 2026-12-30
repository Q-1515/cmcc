#!/usr/bin/env python3
"""Run the official mini-app login and checked App participation protocol."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.lucky_wheel import LuckyWheelClient, run_lucky_wheel
from cmcc.protocol import ProtocolError
from cmcc.token_helper import parse_context


def main():
    parser = argparse.ArgumentParser(description="好礼大转盘")
    parser.add_argument("--dry-run", action="store_true", help="真实查询独立登录和任务库存，不执行任务或抽奖")
    args = parser.parse_args()
    context = parse_context()
    if not context["app_token"] or not context["phone"] or not isinstance(context["params"], dict):
        emit_summary('运行失败：缺少当前账号原生会话、手机号或设备档案，请先运行登录换票', successful=False)
        return 1
    try:
        with LuckyWheelClient(context["app_token"], context["phone"], context["params"], profile=context["profile"]) as client:
            result = run_lucky_wheel(client, dry_run=args.dry_run)
        emit_summary(result, successful=not bool(getattr(result, "failed_count", 0)))
        return 1 if getattr(result, "failed_count", 0) else 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：大转盘登录或响应格式异常', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
