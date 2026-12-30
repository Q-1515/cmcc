#!/usr/bin/env python3
"""Panel activity entry point; credentials come only from the current account."""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityClient, ActivityError, TaskSummary, browse, exchange, sign, task_rewards
from cmcc.protocol import ProtocolError
from cmcc.execution import emit_summary
from cmcc.token_helper import (auto_refresh_app_token, ensure_app_token, ensure_session_token,
                               is_authentication_error, parse_context, save_activity_session)


def finish(summary):
    emit_summary(summary)
    return 1 if getattr(summary, "failed_count", 0) else 0


def save_session(token, entry):
    return save_activity_session(token, entry)


def load_partner_callbacks(path):
    """Load only completion receipts explicitly bound to this panel account."""
    try:
        source = Path(path)
        if source.stat().st_size > 1024 * 1024:
            raise ActivityError("合作方回跳文件超过 1 MB")
        data = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        raise ActivityError("合作方回跳文件无法读取或不是有效 JSON") from None
    account_id = os.environ.get("ACCOUNT_ID") or os.environ.get("PANEL_ACCOUNT_ID")
    if not account_id or not isinstance(data, dict) or data.get("account_id") != account_id:
        raise ActivityError("合作方回跳文件必须属于当前明确选定的账号 ID")
    callbacks = data.get("callbacks")
    if not isinstance(callbacks, dict) or any(not isinstance(row, dict) for row in callbacks.values()):
        raise ActivityError("合作方回跳文件的 callbacks 必须按任务 ID 保存对象")
    return callbacks


def main():
    parser = argparse.ArgumentParser(description="中国移动已核验活动脚本")
    parser.add_argument("action", choices=("sign", "sign_page", "exchange", "browse", "rewards", "rate", "holiday",
                                          "game_center", "video_day", "game_day", "wed", "seed", "lingxi", "ai", "data",
                                          "cloud", "cloud_tasks", "cloud_all", "mall", "full_run", "lucky_three", "aigou_seckill"))
    parser.add_argument("--dry-run", action="store_true", help="只查询，不签到、领奖或兑换")
    parser.add_argument("--no-claim", action="store_true", help="签到后不领取累计奖励")
    parser.add_argument("--force", action="store_true", help="强制向服务端复核/重新发起签到写入，防止误判")
    parser.add_argument("--partner-callback-file", type=Path,
                        help="当前账号的合作 App 真实完成回跳 JSON，回传后复查任务状态")
    args = parser.parse_args()
    try:
        callbacks = None
        if args.partner_callback_file:
            if args.action not in ("sign", "sign_page", "browse", "full_run"):
                raise ActivityError("合作方回跳文件仅用于签到、任务中心或全量活动")
            callbacks = load_partner_callbacks(args.partner_callback_file)
        if args.action == "full_run":
            from cmcc.full_run import run_full
            app_token = ensure_app_token()
            extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
            profile = extra.get("cmcc") if isinstance(extra, dict) else None
            if callbacks is not None:
                profile = dict(profile or {})
                profile["partner_callbacks"] = callbacks
            summary = run_full(
                phone=os.environ.get("ACCOUNT_PHONE"),
                app_token=app_token,
                session_token=os.environ.get("ACCOUNT_SESSION_TOKEN") or os.environ.get("QWHD_SESSION_TOKEN"),
                profile=profile,
                dry_run=args.dry_run,
            )
            return finish(summary)
        if args.action in ("seed", "lucky_three", "aigou_seckill"):
            from cmcc.coc_activities import CocClient
            with CocClient(ensure_app_token()) as client:
                if args.action == "seed":
                    from cmcc.coc_activities import run_seed
                    summary = run_seed(client, args.dry_run)
                elif args.action == "lucky_three":
                    from cmcc.lucky_three import run_lucky_three
                    summary = run_lucky_three(client, args.dry_run)
                else:
                    from cmcc.aigou_seckill import run_aigou_seckill
                    summary = run_aigou_seckill(client, args.dry_run)
            return finish(summary)
        if args.action in ("data", "cloud", "cloud_tasks", "cloud_all", "mall"):
            extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
            profile = extra.get("cmcc") if isinstance(extra, dict) else None
            if not isinstance(profile, dict) or not isinstance(profile.get("params"), dict):
                label = "数据查询" if args.action == "data" else "商城查询" if args.action == "mall" else "云盘查询"
                raise ActivityError("缺少" + label + "设备档案，请先导入当前账号的设备档案")
            app_token = ensure_app_token()
            if args.action == "data":
                from cmcc.data_activity import run_data
                from cmcc.protocol import DEFAULT_ACT_URL
                # DIY pages use different tickets even inside the QWHD hub.
                # Mint for sign-in, then reread the App token in case this
                # exchange refreshed the native login credentials.
                sign_token = ensure_session_token(DEFAULT_ACT_URL)
                app_token = ensure_app_token()
                summary = run_data(app_token, os.environ.get("ACCOUNT_PHONE"),
                                   profile["params"], sign_token)
            elif args.action == "mall":
                from cmcc.mall_activity import run_mall
                summary = run_mall(app_token, os.environ.get("ACCOUNT_PHONE"),
                                   profile["params"])
            else:
                from cmcc.cloud_activity import CloudClient, run_cloud
                with CloudClient(app_token, os.environ.get("ACCOUNT_PHONE"),
                                 profile["params"], device=profile.get("cloud_device"),
                                 task_options=profile.get("cloud_task_options")) as client:
                    summary = run_cloud(client, "all" if args.action == "cloud_all"
                                        else "tasks" if args.action == "cloud_tasks" else "sign", args.dry_run)
            return finish(summary)
        token = (os.environ.get("ACCOUNT_HLW_SESSION_TOKEN") if args.action == "wed"
                 else os.environ.get("ACCOUNT_SESSION_TOKEN") or os.environ.get("QWHD_SESSION_TOKEN"))
        entry = None
        if args.action in ("game_center", "video_day", "game_day"):
            from cmcc.diy_activities import ENTRIES
            entry = ENTRIES[args.action]
        elif args.action == "rate":
            from cmcc.extra_activities import ASSESS_ENTRY
            entry = ASSESS_ENTRY
        elif args.action == "wed":
            from cmcc.wed_activity import ENTRY
            entry = ENTRY
        elif args.action == "lingxi":
            from cmcc.lingxi_activity import ENTRY
            entry = ENTRY
        elif args.action == "ai":
            from cmcc.ai_activity import ENTRY
            entry = ENTRY
        elif args.action in ("sign", "sign_page", "exchange", "rewards", "browse", "holiday"):
            from cmcc.protocol import DEFAULT_ACT_URL
            entry = DEFAULT_ACT_URL
        if entry:
            from cmcc.protocol import mint_session
            app_token = os.environ.get("ACCOUNT_APP_TOKEN") or ensure_app_token()
            profile = parse_context()["profile"]
            if app_token:
                try:
                    extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
                    if not isinstance(extra, dict):
                        raise ActivityError("账号扩展字段格式不正确")
                    profile = extra.get("cmcc") or {}
                    if not isinstance(profile, dict) or not profile.get("province") or not profile.get("city"):
                        if args.action not in ("sign", "sign_page", "exchange", "rewards", "browse", "holiday"):
                            raise ActivityError("缺少活动省市参数，请先导入当前账号的设备档案")
                    else:
                        mint_res = mint_session(app_token, os.environ.get("ACCOUNT_PHONE"),
                                                profile.get("province", ""), profile.get("city", ""), entry)
                        token = save_session(mint_res.get("token"), entry)
                except ProtocolError as error:
                    err_msg = str(error)
                    if is_authentication_error(error):
                        new_app_token = auto_refresh_app_token()
                        if not new_app_token:
                            raise ActivityError("APP登录状态已过期，请在「账号」页重新短信登录刷新凭据") from None
                        profile = parse_context()["profile"]
                        mint_res = mint_session(new_app_token, os.environ.get("ACCOUNT_PHONE"),
                                                profile.get("province", ""), profile.get("city", ""), entry)
                        token = save_session(mint_res.get("token"), entry)
                    elif "省份不支持" in err_msg or "暂未开放" in err_msg or "不在活动范围" in err_msg:
                        action_name = "评价有礼" if args.action == "rate" else "活动"
                        return finish(f"{action_name}：当前号码所在省份暂未开放该活动，已如实跳过")
                    else:
                        raise ActivityError(err_msg) from None
        if args.action == "wed" and not token:
            raise ActivityError("缺少周三活动会话，请先在账号页换票")
        with ActivityClient(token, hub="hlwyxhdhub" if args.action == "wed" else "qwhdhub") as client:
            client.account_phone = os.environ.get("ACCOUNT_PHONE")
            if entry:
                client.headers["Referer"] = entry
            if args.action == "sign_page":
                from cmcc.sign_page import run_sign_page
                summary = run_sign_page(client, args.dry_run,
                                        app_token=os.environ.get("ACCOUNT_APP_TOKEN"),
                                        phone=os.environ.get("ACCOUNT_PHONE"), profile=profile,
                                        claim=not args.no_claim, force=args.force,
                                        partner_callbacks=callbacks)
            elif args.action == "sign":
                sign_sum = sign(client, args.dry_run, not args.no_claim, force=args.force)
                extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
                profile_obj = extra.get("cmcc") if isinstance(extra, dict) else {}
                if not isinstance(profile_obj, dict):
                    profile_obj = {}
                
                # 北京移动账号同步完成 App 首页「签到赢好礼」
                bj_sum = ""
                child_failures = 0
                params = profile_obj.get("params")
                phone = os.environ.get("ACCOUNT_PHONE")
                app_tok = os.environ.get("ACCOUNT_APP_TOKEN")
                if (profile_obj.get("province") == "100" or profile_obj.get("city") == "010") \
                        and isinstance(params, dict) and params and app_tok and phone:
                    try:
                        from cmcc.bj_checkin import run_bj_checkin
                        print("[步骤] 查询北京移动签到赢好礼", flush=True)
                        bj_sum = run_bj_checkin(phone=phone, app_token=app_tok, params=params,
                                                dry_run=args.dry_run, emit=client.emit)
                        print("[北京签到] " + bj_sum, flush=True)
                    except (ActivityError, ProtocolError) as error:
                        print("[北京签到失败] " + str(error), flush=True)
                        bj_sum = "北京签到失败：" + str(error)
                        child_failures += 1
                    except Exception as error:
                        print("[北京签到失败] 响应格式异常（%s）" % type(error).__name__, flush=True)
                        bj_sum = "北京签到失败：响应格式异常（%s）" % type(error).__name__
                        child_failures += 1
                
                from cmcc.activities import complete_task_center
                task_sum = complete_task_center(
                    client,
                    app_token=os.environ.get("ACCOUNT_APP_TOKEN"),
                    phone=os.environ.get("ACCOUNT_PHONE"),
                    profile=profile_obj,
                    dry_run=args.dry_run,
                    partner_callbacks=callbacks,
                )
                summary = TaskSummary("；".join(part for part in (sign_sum, task_sum, bj_sum) if part),
                                      failed_count=child_failures + getattr(task_sum, "failed_count", 0),
                                      manual_count=getattr(task_sum, "manual_count", 0))
            elif args.action == "exchange":
                summary = exchange(client, args.dry_run)
            elif args.action == "rewards":
                summary = task_rewards(client, args.dry_run)
            elif args.action == "browse":
                extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
                profile_obj = extra.get("cmcc") if isinstance(extra, dict) else {}
                if not isinstance(profile_obj, dict):
                    profile_obj = {}
                from cmcc.activities import complete_task_center
                summary = complete_task_center(
                    client,
                    app_token=os.environ.get("ACCOUNT_APP_TOKEN"),
                    phone=os.environ.get("ACCOUNT_PHONE"),
                    profile=profile_obj,
                    dry_run=args.dry_run,
                    partner_callbacks=callbacks,
                )
            elif args.action in ("game_center", "video_day", "game_day"):
                from cmcc.diy_activities import run_diy
                summary = run_diy(client, args.action, args.dry_run, auto_tasks=True,
                                  app_token=os.environ.get("ACCOUNT_APP_TOKEN"),
                                  phone=os.environ.get("ACCOUNT_PHONE"), profile=profile)
            elif args.action == "wed":
                from cmcc.wed_activity import run_wed
                summary = run_wed(client, args.dry_run,
                                  sign_token=os.environ.get("ACCOUNT_SESSION_TOKEN")
                                  or os.environ.get("QWHD_SESSION_TOKEN"))
            elif args.action == "lingxi":
                from cmcc.lingxi_activity import run_lingxi

                def authenticate_lingxi():
                    from cmcc.lingxi_auth import authenticate
                    if not isinstance(profile.get("params"), dict) or not profile.get("login_region") \
                            or not profile.get("lingxi_device_id"):
                        raise ActivityError("缺少灵犀登录元数据，请先运行该账号的登录换票任务")
                    return authenticate(os.environ.get("ACCOUNT_APP_TOKEN"), os.environ.get("ACCOUNT_PHONE"),
                                        profile["params"], profile["login_region"],
                                        sdk_device_id=profile["lingxi_device_id"])

                summary = run_lingxi(client, args.dry_run, authenticate=authenticate_lingxi, profile=profile)
            elif args.action == "ai":
                from cmcc.ai_activity import run_ai
                summary = run_ai(client, args.dry_run, auto_tasks=True,
                                 app_token=os.environ.get("ACCOUNT_APP_TOKEN"),
                                 phone=os.environ.get("ACCOUNT_PHONE"), profile=profile)
            else:
                from cmcc.extra_activities import holiday_seckill, rate_gift
                action = rate_gift if args.action == "rate" else holiday_seckill
                summary = action(client, args.dry_run)
        return finish(summary)
    except (ActivityError, ProtocolError) as error:
        emit_summary("运行失败：" + str(error), successful=False)
        return 1
    except Exception:
        emit_summary("运行失败：响应格式异常或依赖不可用，请查看协议测试", successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
