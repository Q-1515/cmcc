#!/usr/bin/env python3
"""Run the weekend turntable using only the selected panel account."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.protocol import ProtocolError
from cmcc.token_helper import ensure_app_token, parse_context, run_with_token_retry
from cmcc.weekend_wheel import run_weekend_wheel


def main(argv=None):
    parser = argparse.ArgumentParser(description="周末转转乐")
    parser.add_argument("--dry-run", action="store_true", help="只查询活动、任务、免费机会和奖品记录")
    args = parser.parse_args(argv)
    def execute():
        app_token = ensure_app_token()
        context = parse_context()
        profile = context["profile"]
        return run_weekend_wheel(app_token, context["phone"], profile.get("params"),
                                 profile=profile, dry_run=args.dry_run)

    try:
        summary = run_with_token_retry(execute, is_coc=True)
        emit_summary(summary)
        return 1 if getattr(summary, "failed_count", 0) else 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：周末转转乐响应格式异常或网络失败', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
