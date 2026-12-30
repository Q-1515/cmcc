#!/usr/bin/env python3
"""Use current native credentials to run the official Migu mini-app protocol."""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.guandan import APP_LAUNCH, GuandanClient
from cmcc.guandan_lock import GameSessionBusy
from cmcc.protocol import ProtocolError
from cmcc.token_helper import parse_context


def main():
    from cmcc.guandan import run_guandan_match

    parser = argparse.ArgumentParser(description="全民掼蛋挑战赛：完成基础任务后持续开局，直到无法开局")
    parser.add_argument("--dry-run", action="store_true", help="真实查询小程序登录、签到、赛事和商城，不执行对局或领奖")
    parser.add_argument("--max-rounds", type=int, help="可选的单次局数上限，默认持续开局直到无法开局")
    parser.add_argument("--max-seconds", type=int, help="可选的单次执行秒数上限，默认不限；同号会话占用时立即跳过")
    parser.add_argument("--play-one", action="store_true", help="完成基础任务后只执行一局，即使每日任务已完成；默认预算 3600 秒")
    args = parser.parse_args()
    if (args.max_rounds is not None and not 1 <= args.max_rounds <= 100
            or args.max_seconds is not None and not 30 <= args.max_seconds <= 86400):
        parser.error("max-rounds 需为 1–100，max-seconds 需为 30–86400")
    max_rounds = 1 if args.play_one else args.max_rounds
    max_seconds = args.max_seconds if args.max_seconds is not None else (3600 if args.play_one else None)
    started = time.monotonic()
    context = parse_context()
    if not context["app_token"] or not context["phone"] or not isinstance(context["params"], dict):
        emit_summary("运行失败：缺少当前账号原生会话、手机号或设备档案，请先运行登录换票", successful=False)
        return 1
    game_started = False
    try:
        with GuandanClient(context["app_token"], context["phone"], context["params"],
                           profile=context["profile"], launch=APP_LAUNCH,
                           lock_timeout=0) as client:
            game_started = True
            remaining_seconds = None if max_seconds is None else max_seconds - (time.monotonic() - started)
            if remaining_seconds is not None and remaining_seconds < 30:
                raise ActivityError("掼蛋达到本次执行时间上限，未开始新对局")
            result = run_guandan_match(client, dry_run=args.dry_run, max_rounds=max_rounds,
                min_rounds=1 if args.play_one else 0,
                max_seconds=None if remaining_seconds is None else int(remaining_seconds),
                repeat_until_blocked=not args.play_one,
                emit_prize=lambda prize: print(
                    "[[PRIZE]] " + json.dumps(prize, ensure_ascii=False), flush=True))
        emit_summary(result)
        return 1 if getattr(result, "failed_count", 0) else 0
    except GameSessionBusy as error:
        if game_started:
            emit_summary("运行失败：" + str(error), successful=False)
            return 1
        print("[[SKIPPED]] " + str(error), flush=True)
        emit_summary("已跳过：" + str(error), successful=False)
        return 0
    except (ActivityError, ProtocolError) as error:
        emit_summary("运行失败：" + str(error), successful=False)
        return 1
    except Exception:
        emit_summary("运行失败：掼蛋登录或响应格式异常", successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
