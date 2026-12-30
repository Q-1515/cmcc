"""按页面串行执行所有 API 活动，每个模块及其内部任务仅统计一次。

签到页整合签到、任务、兑换和七日目标；云盘整合签到与云朵任务。
只执行已接入的免费业务与已有余额兑换，排除邀请、实际充值和外部依赖。
子模块失败隔离，任务以服务端复查为准，最终 x/x 位于摘要末尾。
"""

import logging
import re
from typing import Callable, Optional

from .pacing import dry_run_context
from .execution import summary_task_totals
from .guandan_lock import GameSessionBusy
from .lingxi_welfare_lock import WelfareSessionBusy
from .token_helper import (auto_refresh_app_token, is_authentication_error,
                           parse_context, save_activity_session)

logger = logging.getLogger(__name__)

BUSINESS_PAGES = (
    "签到有礼", "游戏中心", "视频日", "游戏日", "周三充值日", "AI豆苗", "AI尝鲜",
    "灵犀口令", "商城AI豆", "数据查询", "云盘签到与任务", "评价有礼", "全民掼蛋",
    "新人礼", "周末转转乐", "月月赢流量", "幸运摇色子", "好礼大转盘", "幸运三日签",
    "爱购日秒杀", "爱购请你喝", "灵犀福利官", "北京签到", "流量越用越多", "E豆小店",
)


class FullRunSummary(str):
    """Keep the text API while exposing explicit completion status to the CLI."""

    def __new__(cls, text, failed_count=0, success_count=0, skipped_count=0):
        result = super().__new__(cls, text)
        result.failed_count = failed_count
        result.success_count = success_count
        result.skipped_count = skipped_count
        return result


class ChildError(str):
    def __new__(cls, text, execution_error=False, unavailable=False, task_count=None):
        result = super().__new__(cls, text)
        result.execution_error = execution_error
        result.failed_count = 0 if unavailable else 1
        result.task_count = 0 if unavailable else task_count
        result.completed_count = 0
        result.unknown_inventory_count = 0 if unavailable else 1
        result.skip_metrics = unavailable
        return result


@dry_run_context
def run_full(
    phone: Optional[str],
    app_token: Optional[str],
    session_token: Optional[str],
    profile: Optional[dict],
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
    emit: Callable[[str], None] = print,
) -> str:
    """按顺序串行执行全部已接入活动，并返回汇聚的中文摘要报告。"""
    from .activities import ActivityClient, ActivityError
    from .sign_page import run_sign_page
    from .protocol import DEFAULT_ACT_URL, mint_session, ProtocolError

    def error_detail(error, known_task_count=None):
        if isinstance(error, (ActivityError, ProtocolError)):
            message = str(error)
            # A verified account/period restriction can be reported as skipped.
            # Missing protocols, expired credentials and failed requests remain
            # failures; they must not make the aggregate CLI succeed.
            unavailable = (isinstance(error, (GameSessionBusy, WelfareSessionBusy)) or bool(re.search(
                r"省份不支持|当前号码所在省份暂未开放|不在活动范围|当前活动已结束", message)))
            return ChildError(message, unavailable=unavailable, task_count=known_task_count)
        return ChildError("执行异常（%s）" % type(error).__name__, execution_error=True,
                          task_count=known_task_count)

    def native_error_detail(error):
        return error_detail(error)

    class Results(list):
        def append(self, item):
            name, ok, detail = item
            if getattr(detail, "failed_count", 0):
                ok = False
                item = (name, ok, detail)
            super().append(item)
            outcome = "完成" if ok else "失败" if (getattr(detail, "execution_error", False)
                                                    or getattr(detail, "failed_count", 0)) else "跳过"
            emit("[子活动%s] %s：%s" % (outcome, name, detail))

    results = Results()
    emit("[开始] 按顺序执行全量活动")
    has_profile = isinstance(profile, dict) and bool(profile.get("province")) and bool(profile.get("city"))

    active_session_token = session_token
    if app_token and phone and has_profile:
        native_auth_error = None
        if isinstance(profile.get("params"), dict) and profile["params"].get("xk"):
            # H5 sessions and the native business session can expire separately.
            # Check the native side before any page writes, without counting a
            # second balance query as another task or replaying a page later.
            from .native_data import query_fee
            try:
                query_fee(app_token, phone, profile["params"])
            except Exception as error:
                if is_authentication_error(error):
                    native_auth_error = error
                else:
                    emit("[凭据] 原生会话预检未完成：%s" % error_detail(error))
        try:
            try:
                minted = mint_session(app_token, phone, profile["province"], profile["city"], DEFAULT_ACT_URL)
                if minted.get("token"):
                    active_session_token = minted["token"]
            except Exception as h5_error:
                if native_auth_error is None:
                    raise
                emit("[凭据] 活动会话预检未完成：%s" % error_detail(h5_error))
            if native_auth_error is not None:
                raise native_auth_error
        except Exception as error:
            if is_authentication_error(error) and not dry_run:
                # Refresh before any business module runs. The environment
                # helper must belong to this exact account, never another
                # library caller or a different native device profile.
                try:
                    context = parse_context()
                    matching = (str(context.get("phone") or "").strip() == str(phone).strip()
                                and context.get("app_token") == app_token
                                and isinstance(context.get("params"), dict)
                                and context["params"] == profile.get("params"))
                except Exception:
                    matching = False
                if matching:
                    emit("[凭据] 全量活动登录已过期，执行任务前刷新当前账号一次")
                    fresh_token = auto_refresh_app_token()
                    if fresh_token:
                        app_token = fresh_token
                        active_session_token = None
                        fresh_profile = parse_context().get("profile")
                        if isinstance(fresh_profile, dict):
                            original_callbacks = profile.get("partner_callbacks")
                            profile = dict(profile, **fresh_profile)
                            if original_callbacks is not None:
                                profile["partner_callbacks"] = original_callbacks
                        try:
                            minted = mint_session(app_token, phone, profile["province"],
                                                  profile["city"], DEFAULT_ACT_URL)
                            active_session_token = save_activity_session(minted.get("token"), DEFAULT_ACT_URL)
                            emit("[凭据] 当前账号登录及活动会话已更新，继续各页面模块")
                        except Exception as fresh_error:
                            emit("[凭据] 原生登录已更新，签到页会话未取得：%s" % error_detail(fresh_error))
                    else:
                        emit("[凭据] 当前账号自动换票未成功，各模块保留实际失败结果")
                else:
                    emit("[凭据] 执行上下文与当前账号不匹配，未刷新其他账号")
            else:
                emit("[凭据] 活动会话预检未完成：%s" % error_detail(error))

    # The sign-in page owns its sign-in, tasks, exchange, weekly goals and draw.
    if active_session_token:
        try:
            with ActivityClient(active_session_token, emit=emit) as client:
                client.account_phone = phone
                res = run_sign_page(client, dry_run=dry_run, app_token=app_token,
                                    phone=phone, profile=profile)
                results.append(("签到有礼", True, res))
        except Exception as e:
            results.append(("签到有礼", False, error_detail(e, known_task_count=1)))
    else:
        results.append(("签到有礼", False, ChildError("缺少 session_token；本页未执行", task_count=1)))

    # 4. DIY 拓展活动使用当前账号的真实原生档案完成独立授权。
    has_profile = isinstance(profile, dict) and bool(profile.get("province")) and bool(profile.get("city"))
    if app_token and phone and has_profile:
        from .diy_activities import ENTRIES, run_diy
        for act_id, act_name in (
            ("game_center", "游戏中心"),
            ("video_day", "视频日"),
            ("game_day", "游戏日"),
        ):
            try:
                entry = ENTRIES[act_id]
                minted = mint_session(app_token, phone, profile["province"], profile["city"], entry)
                with ActivityClient(minted["token"], emit=emit, referer=entry) as client:
                    client.account_phone = phone
                    res = run_diy(client, act_id, dry_run=dry_run, auto_tasks=True,
                                  app_token=app_token, phone=phone, profile=profile)
                    results.append((act_name, True, res))
            except Exception as e:
                results.append((act_name, False, error_detail(e)))

    # 5. 周三充值日
    if app_token and phone and has_profile:
        from .wed_activity import ENTRY, run_wed
        try:
            minted = mint_session(app_token, phone, profile["province"], profile["city"], ENTRY)
            with ActivityClient(minted["token"], emit=emit, hub="hlwyxhdhub", referer=ENTRY) as client:
                res = run_wed(client, dry_run=dry_run, sign_token=active_session_token)
                results.append(("周三充值日", True, res))
        except Exception as e:
            results.append(("周三充值日", False, error_detail(e)))

    # 6. AI 豆苗
    if app_token:
        from .coc_activities import CocClient, run_seed
        try:
            with CocClient(app_token, emit=emit) as client:
                res = run_seed(client, dry_run=dry_run)
                results.append(("AI豆苗", True, res))
        except Exception as e:
            results.append(("AI豆苗", False, error_detail(e)))

    # 7. AI 尝鲜专区
    if app_token and phone and has_profile:
        from .ai_activity import ENTRY as AI_ENTRY, run_ai
        try:
            minted = mint_session(app_token, phone, profile["province"], profile["city"], AI_ENTRY)
            with ActivityClient(minted["token"], emit=emit, referer=AI_ENTRY) as client:
                client.account_phone = phone
                res = run_ai(client, dry_run=dry_run, auto_tasks=True,
                             app_token=app_token, phone=phone, profile=profile)
                results.append(("AI尝鲜", True, res))
        except Exception as e:
            results.append(("AI尝鲜", False, error_detail(e)))

    # 8. 灵犀口令红包
    if app_token and phone and has_profile:
        from .lingxi_activity import ENTRY as LX_ENTRY, run_lingxi
        from .lingxi_auth import authenticate
        try:
            minted = mint_session(app_token, phone, profile["province"], profile["city"], LX_ENTRY)
            with ActivityClient(minted["token"], emit=emit, referer=LX_ENTRY) as client:
                def _auth():
                    if not isinstance(profile.get("params"), dict) or not profile.get("login_region") \
                            or not profile.get("lingxi_device_id"):
                        raise ActivityError("缺少灵犀登录元数据")
                    return authenticate(
                        app_token, phone, profile["params"], profile["login_region"],
                        sdk_device_id=profile["lingxi_device_id"]
                    )
                res = run_lingxi(client, dry_run=dry_run, authenticate=_auth, profile=profile)
                results.append(("灵犀口令", True, res))
        except Exception as e:
            results.append(("灵犀口令", False, error_detail(e)))

    # 9. 商城 AI 豆查询
    if app_token and phone and isinstance(profile, dict) and isinstance(profile.get("params"), dict):
        from .mall_activity import run_mall
        try:
            res = run_mall(app_token, phone, profile["params"])
            results.append(("商城AI豆", True, res))
        except Exception as e:
            results.append(("商城AI豆", False, error_detail(e)))

    # 10. 数据查询 5 项
    if app_token and phone and active_session_token and isinstance(profile, dict) and isinstance(profile.get("params"), dict):
        from .data_activity import run_data
        try:
            res = run_data(app_token, phone, profile["params"], active_session_token)
            results.append(("数据查询", True, res))
        except Exception as e:
            results.append(("数据查询", False, error_detail(e)))

    # 11. 云盘签到与任务
    if app_token and phone and isinstance(profile, dict) and isinstance(profile.get("params"), dict):
        from .cloud_activity import CloudClient, run_cloud
        try:
            with CloudClient(app_token, phone, profile["params"], emit=emit, device=profile.get("cloud_device"),
                             task_options=profile.get("cloud_task_options")) as client:
                results.append(("云盘签到与任务", True, run_cloud(client, "all", dry_run=dry_run)))
        except Exception as e:
            results.append(("云盘签到与任务", False, error_detail(e, known_task_count=1)))

    if app_token and phone and has_profile:
        from .extra_activities import ASSESS_ENTRY, rate_gift
        try:
            minted = mint_session(app_token, phone, profile["province"], profile["city"], ASSESS_ENTRY)
            with ActivityClient(minted["token"], emit=emit, referer=ASSESS_ENTRY) as client:
                results.append(("评价有礼", True, rate_gift(client, dry_run=dry_run)))
        except Exception as error:
            results.append(("评价有礼", False, error_detail(error)))
    if app_token:
        from .guandan import APP_LAUNCH, GuandanClient, run_guandan_match
        native_context = (phone and isinstance(profile, dict)
                          and isinstance(profile.get("params"), dict))
        try:
            if not native_context:
                raise ActivityError("缺少当前账号的手机号或原生设备档案")
            with GuandanClient(app_token, phone, profile["params"],
                               profile=profile, launch=APP_LAUNCH, emit=emit) as client:
                game_result = run_guandan_match(client, match_type="general", dry_run=dry_run,
                                                 emit_prize=emit_prize)
            game_ok = True
        except Exception as error:
            game_result = native_error_detail(error)
            game_ok = False
        results.append(("全民掼蛋", game_ok, game_result))

        from .newbie_gift import run_newbie_gift
        from .weekend_wheel import run_weekend_wheel
        for name, action in (("新人礼", run_newbie_gift),
                             ("周末转转乐", run_weekend_wheel)):
            try:
                if not native_context:
                    raise ActivityError("缺少当前账号的手机号或原生设备档案")
                detail = action(app_token, phone, profile["params"], profile=profile,
                                dry_run=dry_run, emit=emit, emit_prize=emit_prize)
                results.append((name, True, detail))
            except Exception as error:
                results.append((name, False, native_error_detail(error)))

        from .monthly_traffic import MonthlyTrafficClient, run_monthly_traffic
        try:
            if not native_context:
                raise ActivityError("缺少当前账号的手机号或原生设备档案")
            with MonthlyTrafficClient(app_token, phone, profile["params"], emit=emit) as client:
                results.append(("月月赢流量", True,
                                run_monthly_traffic(client, dry_run=dry_run, emit_prize=emit_prize)))
        except Exception as error:
            results.append(("月月赢流量", False, native_error_detail(error)))

        from .lucky_dice import LuckyDiceClient, run_lucky_dice
        try:
            if not native_context:
                raise ActivityError("缺少当前账号的手机号或原生设备档案")
            with LuckyDiceClient(app_token, phone, profile["params"], profile=profile, emit=emit) as client:
                results.append(("幸运摇色子", True,
                                run_lucky_dice(client, dry_run=dry_run, emit_prize=emit_prize)))
        except Exception as error:
            results.append(("幸运摇色子", False, native_error_detail(error)))

        from .lucky_wheel import LuckyWheelClient, run_lucky_wheel
        try:
            if not native_context:
                raise ActivityError("缺少当前账号的手机号或原生设备档案")
            with LuckyWheelClient(app_token, phone, profile["params"], profile=profile, emit=emit) as client:
                results.append(("好礼大转盘", True,
                                run_lucky_wheel(client, dry_run=dry_run, emit_prize=emit_prize)))
        except Exception as error:
            results.append(("好礼大转盘", False, native_error_detail(error)))
        from .aigou_free import run_aigou_free
        from .aigou_seckill import run_aigou_seckill
        from .lucky_three import run_lucky_three
        from .coc_activities import CocClient
        try:
            with CocClient(app_token, emit=emit) as client:
                for name, action in (("幸运三日签", run_lucky_three),
                                     ("爱购日秒杀", run_aigou_seckill), ("爱购请你喝", run_aigou_free)):
                    try:
                        results.append((name, True, action(client, dry_run=dry_run)))
                    except Exception as error:
                        results.append((name, False, error_detail(error)))
        except Exception as error:
            reason = error_detail(error)
            for name in ("幸运三日签", "爱购日秒杀", "爱购请你喝"):
                results.append((name, False, reason))
    if app_token and phone and isinstance(profile, dict) and isinstance(profile.get("params"), dict):
        from .lingxi_welfare import run_lingxi_welfare
        try:
            results.append(("灵犀福利官", True, run_lingxi_welfare(app_token, phone, profile["params"], dry_run=dry_run,
                                                               region=profile.get("login_region") or profile,
                                                               sdk_device_id=profile.get("lingxi_device_id"),
                                                               try_guide=True)))
        except Exception as error:
            results.append(("灵犀福利官", False, error_detail(error)))
        if profile.get("province") == "100" or profile.get("city") == "010":
            from .bj_checkin import run_bj_checkin
            try:
                results.append(("北京签到", True, run_bj_checkin(phone, app_token, profile["params"], dry_run=dry_run, emit=emit)))
            except Exception as error:
                results.append(("北京签到", False, error_detail(error)))
        from .traffic_more import run_traffic_more
        from .ebean_shop import run_ebean_shop
        for name, action in (("流量越用越多", run_traffic_more), ("E豆小店", run_ebean_shop)):
            try:
                results.append((name, True, action(app_token, phone, profile["params"],
                                                  dry_run=dry_run, emit_prize=emit_prize)))
            except Exception as error:
                results.append((name, False, error_detail(error)))

    # Every registered business page must have an explicit outcome. Credential
    # guards above cannot silently turn a partial run into a successful full run.
    has_params = isinstance(profile, dict) and isinstance(profile.get("params"), dict)
    requirements = {"App凭据": bool(app_token), "手机号": bool(phone),
                    "地区档案": has_profile, "原生设备档案": has_params,
                    "活动会话": bool(active_session_token)}
    native_pages = {"商城AI豆", "云盘签到与任务", "全民掼蛋", "新人礼", "周末转转乐",
                    "月月赢流量", "幸运摇色子", "好礼大转盘", "灵犀福利官", "北京签到",
                    "流量越用越多", "E豆小店"}
    token_pages = {"AI豆苗", "幸运三日签", "爱购日秒杀", "爱购请你喝"}
    observed = {name for name, _, _ in results}
    for name in BUSINESS_PAGES:
        if name in observed:
            continue
        if name == "北京签到":
            province = profile.get("province") if isinstance(profile, dict) else None
            city = profile.get("city") if isinstance(profile, dict) else None
            if ((province and str(province) != "100" and str(city or "") != "010")
                    or (city and str(city) != "010" and str(province or "") != "100")):
                results.append((name, False, ChildError("当前账号地区不适用北京签到", unavailable=True)))
                continue
        needed = (("App凭据",) if name in token_pages else
                  ("App凭据", "手机号", "原生设备档案", "活动会话") if name == "数据查询" else
                  ("App凭据", "手机号", "原生设备档案") if name in native_pages else
                  ("App凭据", "手机号", "地区档案"))
        missing = [label for label in needed if not requirements[label]]
        if name == "北京签到" and not has_profile:
            missing.append("地区档案，无法确认活动适用范围")
        reason = "缺少 %s" % "、".join(missing) if missing else "本页没有执行结果"
        results.append((name, False, ChildError(reason + "；本页未执行",
                                                task_count=1 if name == "云盘签到与任务" else None)))
    total = len(results)
    success_count = sum(1 for _, ok, _ in results if ok)
    failed_count = sum(1 for _, ok, detail in results if not ok and (
        getattr(detail, "execution_error", False) or getattr(detail, "failed_count", 0)))
    skipped_count = total - success_count - failed_count
    completed, task_count = 0, 0
    beans, sunshine, vouchers = 0, 0, 0
    unknown_task_activities = 0
    for _, ok, detail in results:
        if getattr(detail, "skip_metrics", False):
            continue
        if ((hasattr(detail, "task_count") and detail.task_count is None)
                or getattr(detail, "unknown_inventory_count", 0)):
            unknown_task_activities += 1
        if not ok and not hasattr(detail, "failed_count"):
            continue
        done, all_tasks = summary_task_totals(detail)
        completed += done
        task_count += all_tasks
        beans += sum(float(value) for value in re.findall(r"AI ?豆 \+(\d+(?:\.\d+)?)", detail))
        sunshine += sum(float(value) for value in re.findall(r"阳光值 \+(\d+(?:\.\d+)?)", detail))
        vouchers += sum(int(value) for value in re.findall(r"话费券兑换 (\d+) 张", detail))
    metrics = ["全量活动执行结束；成功 %s/%s 项" % (success_count, total)]
    if skipped_count:
        metrics.append("已跳过 %s 项" % skipped_count)
    if failed_count:
        metrics.append("未完成 %s 项" % failed_count)
    if unknown_task_activities:
        metrics.append("另有 %s 个活动的内部任务总数待核实" % unknown_task_activities)
    if beans:
        metrics.append("AI 豆 +%g" % beans)
    if sunshine:
        metrics.append("阳光值 +%g" % sunshine)
    if vouchers:
        metrics.append("话费券 +%s 张" % vouchers)
    metrics.extend(("子活动详情见日志", "任务 %s/%s" % (completed, task_count)))
    summary = FullRunSummary("；".join(metrics), failed_count=failed_count,
                             success_count=success_count, skipped_count=skipped_count)
    summary.task_count, summary.completed_count = task_count, completed
    summary.unknown_inventory_count = unknown_task_activities
    return summary
