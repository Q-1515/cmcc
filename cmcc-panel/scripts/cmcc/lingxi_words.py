#!/usr/bin/env python3
"""灵犀口令·取词+领取独立脚本入口。

复用已通过真实鉴权与复查验证的灵犀口令红包流程：
1. 查询当前官方口令 (queryLxWord)
2. 校验当期是否已中奖 (WON 跳过)
3. 完成灵犀独立 SDK/H5 鉴权
4. 单次提交口令并复查中奖结果
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityClient, ActivityError
from cmcc.execution import emit_summary
from cmcc.lingxi_activity import ENTRY, run_lingxi
from cmcc.lingxi_auth import authenticate
from cmcc.protocol import mint_session, ProtocolError
from cmcc.token_helper import ensure_app_token, auto_refresh_app_token, parse_context, save_activity_session


def main():
    parser = argparse.ArgumentParser(description="灵犀口令·取词+领取")
    parser.add_argument("--dry-run", action="store_true", help="只查询口令与获奖状态，不提交领取")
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
