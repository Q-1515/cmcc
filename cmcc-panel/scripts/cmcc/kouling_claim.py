#!/usr/bin/env python3
"""口令领取（识别 → 自动领）独立脚本入口。

基于 ChinaMobile.app JSSDKProtocolList.json 中的创建口令码与灵犀口令红包系统：
1. 复用完整的灵犀口令闭环（含两遍获奖复查与防重发）
2. 自动识别当期口令，已中奖自动跳过
3. 成功或已有奖励如实上报
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityClient, ActivityError
from cmcc.execution import ModuleSummary, emit_summary
from cmcc.lingxi_activity import ENTRY, run_lingxi
from cmcc.lingxi_auth import authenticate
from cmcc.protocol import mint_session, ProtocolError
from cmcc.token_helper import ensure_app_token, auto_refresh_app_token, parse_context, save_activity_session


def main():
    parser = argparse.ArgumentParser(description="口令领取（识别 → 自动领）")
    parser.add_argument("--code", type=str, default="", help="指定领取的口令码（可选，默认自动识别）")
    parser.add_argument("--dry-run", action="store_true", help="只识别口令与核查资格，不提交领取")
    args = parser.parse_args()

    app_token = ensure_app_token() or os.environ.get("ACCOUNT_APP_TOKEN")
    phone = os.environ.get("ACCOUNT_PHONE")
    if not app_token or not phone:
        emit_summary('运行失败：缺少 ACCOUNT_APP_TOKEN 或 ACCOUNT_PHONE 凭证', successful=False)
        return 1

    extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
    profile = extra.get("cmcc") if isinstance(extra, dict) else {}
    if not isinstance(profile, dict) or not profile.get("province") or not profile.get("city"):
        emit_summary('运行失败：缺少设备档案中的省市参数，请先导入当前账号的设备档案', successful=False)
        return 1

    try:
        try:
            minted = mint_session(app_token, phone, profile["province"], profile["city"], ENTRY)
        except ProtocolError as pe:
            if any(w in str(pe) for w in ("过期", "未接受", "失效")):
                fresh_tok = auto_refresh_app_token()
                if fresh_tok:
                    app_token = fresh_tok
                    minted = mint_session(app_token, phone, profile["province"], profile["city"], ENTRY)
                else:
                    raise
            else:
                raise
        token = save_activity_session(minted.get("token"), ENTRY)
        profile = parse_context()["profile"]
        with ActivityClient(token, referer=ENTRY) as client:
            def _auth():
                if not isinstance(profile.get("params"), dict) or not profile.get("login_region") \
                        or not profile.get("lingxi_device_id"):
                    raise ActivityError("缺少灵犀登录元数据，请先运行登录换票任务")
                return authenticate(
                    app_token, phone, profile["params"], profile["login_region"],
                    sdk_device_id=profile["lingxi_device_id"]
                )

            summary = run_lingxi(client, dry_run=args.dry_run, authenticate=_auth, profile=profile)
        if hasattr(summary, "task_count"):
            prefixed = ModuleSummary('口令领取：' + str(summary), task_count=summary.task_count,
                                     completed_count=summary.completed_count)
            prefixed.__dict__.update(summary.__dict__)
            summary = prefixed
        else:
            summary = '口令领取：' + summary
        emit_summary(summary)
        return 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception as exc:
        emit_summary('运行失败：响应格式异常或网络超时', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
