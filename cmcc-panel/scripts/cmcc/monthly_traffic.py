#!/usr/bin/env python3
"""月月赢流量面板入口，仅使用当前账号的设备档案和登录凭证。"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.monthly_traffic import MonthlyTrafficClient, run_monthly_traffic
from cmcc.protocol import ProtocolError
from cmcc.token_helper import ensure_app_token, parse_context, run_with_token_retry


def main(argv=None):
    parser = argparse.ArgumentParser(description="北京月月赢流量")
    parser.add_argument("--dry-run", action="store_true", help="只查询小树和任务，不提交任务、浇水或领奖")
    args = parser.parse_args(argv)
    def execute():
        app_token = ensure_app_token()
        context = parse_context()
        if not context["phone"] or not isinstance(context["params"], dict) or not context["params"]:
            raise ActivityError("缺少月月赢流量当前账号设备档案，请在账号页换票")
        with MonthlyTrafficClient(app_token, context["phone"], context["params"]) as client:
            return run_monthly_traffic(client, dry_run=args.dry_run)

    try:
        summary = run_with_token_retry(execute, is_coc=True)
        emit_summary(summary)
        return 1 if getattr(summary, "failed_count", 0) else 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：月月赢流量响应异常，请查看协议测试', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
