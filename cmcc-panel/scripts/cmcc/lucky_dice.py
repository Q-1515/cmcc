#!/usr/bin/env python3
"""Use the current account's Beijing session for the official free dice draw."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.lucky_dice import LuckyDiceClient, run_lucky_dice
from cmcc.protocol import ProtocolError
from cmcc.token_helper import ensure_app_token, parse_context, run_with_token_retry


def main(argv=None):
    parser = argparse.ArgumentParser(description="幸运摇色子")
    parser.add_argument("--dry-run", action="store_true", help="只查询免费机会和实际中奖记录，不摇骰子")
    args = parser.parse_args(argv)

    def execute():
        context = parse_context()
        if not context["phone"] or not isinstance(context["params"], dict) or not context["params"]:
            raise ActivityError("缺少当前账号手机号或设备档案，请先运行登录换票")
        app_token = ensure_app_token()
        if not app_token:
            raise ActivityError("缺少当前账号原生登录会话，请先运行登录换票")
        with LuckyDiceClient(app_token, context["phone"], context["params"], profile=context["profile"]) as client:
            return run_lucky_dice(client, dry_run=args.dry_run)

    try:
        result = run_with_token_retry(execute, is_coc=True)
        emit_summary(result, successful=not bool(getattr(result, "failed_count", 0)))
        return 1 if getattr(result, "failed_count", 0) else 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：幸运摇色子登录或响应格式异常', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
