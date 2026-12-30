"""Run the real welfare activity and confirm weekly check-ins and coupons."""

import datetime
import re
from typing import Callable, Optional
from urllib.parse import urlsplit

from .activities import ActivityClient, ActivityError, ActivityNetworkError, CN_TZ, TaskSummary, record_prize
from .coc_activities import CocClient
from .execution import NetworkFailure, progress, request, safe_network_reason
from .lingxi_activity import CHAT, chat_body, lingxi_profile_exclusion
from .lingxi_auth import authenticate
from .lingxi_entry import (WelfareEntryMismatch, read_chat_events, verify_welfare_entry,
                           welfare_entry_candidates, welfare_entry_contexts, _page_config)
from .lingxi_session import initialize_welfare_chat
from .lingxi_welfare_clockin import finish_coc_welfare_clockin, finish_welfare_clockin
from .lingxi_welfare_lock import WelfareAccountLock, WelfareSessionBusy
from .module_result import summarize
from .protocol import BASE, DEFAULT_ACT_URL, UA_WEB, ProtocolError, mint_session
from .pacing import paced, pause

# Weekly records use the shared QWHD session; daily entries come from Lingxi.
ENTRY = DEFAULT_ACT_URL
API = "/qwhdhub/api/diyLxWelfareOfficer/"
QUERY_RECORDS = API + "diyQueryClockInRecordList"
QUERY_PRIZES = API + "diyQueryAllPrize"
QUERY_MY_PRIZES = API + "diyQueryPrizeList"
CLAIM = API + "diyLotterySafely"
WEEKDAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
THRESHOLDS = {1: 3, 2: 5, 3: 7}
COUPON_STATES = {"UNUSED", "USED", "EXPIRED", "NO_STOCK"}
USER_ASK = "我要参加【灵犀福利官】活动"
CHAT_REFERER = BASE + "/website/zxkf/h5new/xunfei/index.html?sdkAppkey=zgydAppSDK"
_PROFILE_UNSET = object()


def today_weekday():
    return WEEKDAYS[datetime.datetime.now(CN_TZ).isoweekday() - 1]


def _rows(client, path, method="POST"):
    rows = client.call(path, method=method).get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("福利官状态列表格式不正确")
    return rows


def welfare_state(client):
    """Match the official component's three queries, without defaulting gaps to false."""
    records = _rows(client, QUERY_RECORDS)
    week = {}
    for row in records:
        day = row.get("weekData")
        if day not in WEEKDAYS or day in week or type(row.get("status")) is not bool:
            raise ActivityError("福利官本周打卡记录缺失或格式不正确")
        week[day] = row["status"]
    if set(week) != set(WEEKDAYS):
        raise ActivityError("福利官未返回完整的七天打卡记录")
    prizes = {}
    for row in _rows(client, QUERY_PRIZES, "GET"):
        level, name = row.get("level"), row.get("name")
        if (type(level) is not int or level not in THRESHOLDS or level in prizes
                or not isinstance(name, str) or not name.strip() or any(c in name for c in "\r\n")):
            raise ActivityError("福利官阶梯奖品配置格式不正确")
        prizes[level] = row
    if set(prizes) != set(THRESHOLDS):
        raise ActivityError("福利官未返回完整的三档阶梯奖品")
    owned = {}
    for row in _rows(client, QUERY_MY_PRIZES):
        level = row.get("level")
        if (type(level) is not int or level not in THRESHOLDS or level in owned
                or row.get("couponStatus") not in COUPON_STATES):
            raise ActivityError("福利官已领卡券状态格式不正确")
        owned[level] = row
    return {"week": week, "count": sum(week.values()), "prizes": prizes, "owned": owned}


def welfare_chat_body(identity):
    """Use the verified V1 chat envelope and this page's actual native scene."""
    body = chat_body(USER_ASK, identity)
    body["videoEnabled"] = False  # The official FullScreen H5 sends text without video.
    scene = body["extInfo"]["scene"]
    scene["actTag"] = "337"
    scene["latestPageUrl"] = ENTRY
    scene["pageTitle"] = "灵犀福利官"
    scene["ext"].update(screenState="0", entranceType="前置触点-灵犀福利官",
                        envClass="灵犀福利官首页-主流程", pCode="P00000154511",
                        userAsk=USER_ASK, messageType="recommend")
    return body


def welfare_chat_once(client, identity):
    """Send one official ask; SSE content is never accepted as a check-in receipt."""
    auth_code = identity.get("authCode") if isinstance(identity, dict) else None
    if not isinstance(auth_code, str) or not auth_code.strip() or any(c in auth_code for c in "\r\n"):
        raise ActivityError("福利官灵犀聊天鉴权缺失或格式不正确")
    response = None
    try:
        response = request(client.session, "POST", CHAT, stage="获取灵犀福利官活动入口",
                           emit=client.progress, read_only=False, business_write=True,
                           json=welfare_chat_body(identity), stream=True,
                           headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                                    "authToken": auth_code, "sdkAppkey": "zgydAppSDK",
                                    "User-Agent": UA_WEB, "Origin": BASE, "Referer": CHAT_REFERER},
                           timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise ActivityError("福利官灵犀入口请求 HTTP %s，未获得活动回复；未重复发送" % response.status_code)
        return read_chat_events(response)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    except ActivityError:
        raise
    except Exception as error:
        raise ActivityError("福利官灵犀响应中断：%s；未重复发送" % safe_network_reason(error)) from None
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def resolve_welfare_entry(client, events):
    """Select the welfare component from the links actually returned by Lingxi."""
    candidates = welfare_entry_candidates(events)
    if not candidates:
        raise ActivityError("灵犀回复未返回可核验的福利官活动入口")
    if len(candidates) > 8:
        raise ActivityError("灵犀回复的活动入口过多，无法确认福利官入口")
    verified = {}
    for entry in candidates:
        progress(client, "[入口] 灵犀返回活动链接：%s" % entry)
        try:
            target = verify_welfare_entry(client, entry)
        except WelfareEntryMismatch:
            continue
        # Different channels for the same official activity are one entry.
        verified.setdefault(target.split("?", 1)[0], target)
    if len(verified) != 1:
        raise ActivityError("灵犀回复没有唯一且可核验的福利官活动入口")
    return next(iter(verified.values()))


def verify_daily_welfare_entry(client, entry):
    """The signed welfare card can point to today's activity instead of its calendar."""
    target = urlsplit(entry)
    path = target.path
    if target.netloc == "dev.coc.10086.cn":
        match = re.fullmatch(r"/coc3/canvas/rightsmarket-h5-canvas/online/([A-Za-z0-9_-]{1,128})", path)
        if not match or target.scheme != "https":
            raise ActivityError("灵犀福利官当日活动入口未接通")
        page = match.group(1)
        layout = ("https://res.coc.10086.cn/res/cdn/coc1/fixedPath/"
                  "production.rightsmarket-h5-canvas.online.layout." + page + ".json")
        try:
            response = request(client.session, "GET", layout, stage="核验福利官当期官方页面配置",
                               emit=client.progress, read_only=True,
                               headers={"User-Agent": UA_WEB, "Accept": "application/json"},
                               timeout=20, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("福利官当期官方页面配置未成功读取")
        try:
            config = response.json()
        except ValueError:
            raise ActivityError("福利官当期官方页面配置格式不正确") from None
        rows = config.get("instanceList") if isinstance(config, dict) else None
        if (not isinstance(rows, list) or not rows or config.get("path") != page
                or any(not isinstance(row, list) for row in rows)
                or not any(isinstance(item, dict) and isinstance(item.get("instance"), dict)
                           and item["instance"].get("moduleId") for row in rows for item in row)):
            raise ActivityError("福利官当期官方页面配置未通过核验")
        return entry
    if target.scheme != "https" or target.netloc != "wx.10086.cn":
        raise ActivityError("灵犀福利官当日活动入口未接通")
    if re.fullmatch(r"/qwhdhub/qwhdmark/[0-9]+", path):
        client.visit(entry)
        return entry
    match = re.fullmatch(r"/qwhdhub/diy-client/([0-9]+)", path)
    if not match:
        raise ActivityError("灵犀福利官当日活动入口未接通")
    data = client.data("/qwhdhub/diyActivity/info/" + match.group(1), method="GET")
    config = _page_config(data.get("activityPageConfigJson"))
    if not isinstance(config, dict) or not isinstance(config.get("pages"), list):
        raise ActivityError("福利官当日活动页面配置格式不正确")
    pending, names, count = [], set(), 0
    for page in config["pages"]:
        if not isinstance(page, dict) or not isinstance(page.get("elements"), list):
            raise ActivityError("福利官当日活动页面元素格式不正确")
        pending.extend(page["elements"])
    while pending:
        count += 1
        if count + len(pending) > 8192:
            raise ActivityError("福利官当日活动页面规模超限")
        element = pending.pop()
        if not isinstance(element, dict) or not isinstance(element.get("children", []), list):
            raise ActivityError("福利官当日活动页面元素格式不正确")
        name = element.get("componentName")
        if isinstance(name, str) and name:
            names.add(name)
        pending.extend(element.get("children", []))
    if not names:
        raise ActivityError("福利官当日活动页面未通过组件核验")
    return entry


@paced('灵犀福利官任务', kind='task')
def run_welfare_activity(client, *, dry_run=False, authenticate_user=None, try_guide=False,
                         profile=_PROFILE_UNSET, activate_entry=None, complete_clockin=None):
    progress(client, "[步骤] 查询福利官本周打卡和三档卡券")
    before = state = welfare_state(client)
    today = today_weekday()
    attempted = False
    entry_url = ""
    guide_exclusion = ""
    if try_guide and not state["week"][today]:
        if not callable(authenticate_user):
            guide_exclusion = "当前账号没有福利官灵犀原生鉴权入口"
        elif profile is not _PROFILE_UNSET:
            guide_exclusion = lingxi_profile_exclusion(profile)
    guide_available = try_guide and callable(authenticate_user) and not guide_exclusion
    if guide_available and not dry_run and not state["week"][today]:
        pause("发起福利官当日灵犀引导", emit=client.progress)
        identity = authenticate_user()
        state = welfare_state(client)
        if not state["week"][today]:
            attempted = True
            progress(client, "[步骤] 向灵犀发送一次参加指令并获取活动入口")
            try:
                events = welfare_chat_once(client, identity)
                if callable(activate_entry):
                    entry_url = activate_entry(events)
                if entry_url and callable(complete_clockin):
                    complete_clockin()
            except (ActivityError, ProtocolError) as error:
                progress(client, "[复查] %s；查询福利官记录，未重发" % error)
            state = welfare_state(client)
            if not state["week"][today]:
                pause("复查福利官当日有效打卡", emit=client.progress)
                state = welfare_state(client)
            if state["week"][today]:
                progress(client, "[确认] 福利官今日有效打卡已由周记录确认")
            else:
                progress(client, "[待完成] 已发起当日灵犀引导，福利官记录尚未确认有效打卡")
    claimed = 0
    sold_out = set()
    if not dry_run:
        for level, threshold in THRESHOLDS.items():
            if state["count"] < threshold or level in state["owned"]:
                continue
            pause("领取福利官第%s档卡券" % level, emit=client.progress)
            state = welfare_state(client)
            if state["count"] < threshold or level in state["owned"]:
                continue
            result = None
            try:
                result = client.call(CLAIM, {"level": level, "batchFlag": False})
            except ActivityNetworkError:
                progress(client, "[复查] 福利官卡券领取响应中断，查询卡券状态，未重复领取")
            latest = welfare_state(client)
            owned = latest["owned"].get(level)
            state = latest
            if owned is not None and owned["couponStatus"] in {"UNUSED", "USED"}:
                record_prize({"prizeName": state["prizes"][level]["name"]}, client.emit)
                claimed += 1
            elif owned is not None and owned["couponStatus"] == "NO_STOCK":
                sold_out.add(level)
                progress(client, "[详情] 福利官第 %s 档卡券库存已空" % level)
            elif (isinstance(result, dict) and isinstance(result.get("data"), list)
                  and any(isinstance(row, dict) and row.get("claimStatus") == "NO_STOCK"
                          for row in result["data"])):
                sold_out.add(level)
                progress(client, "[详情] 福利官第 %s 档领取返回库存已空" % level)
            else:
                raise ActivityError("福利官第 %s 档领取后未确认卡券记录，未重复提交" % level)
    available = sum(state["count"] >= threshold and level not in state["owned"] and level not in sold_out
                    for level, threshold in THRESHOLDS.items())
    done = state["week"][today]
    added = int(done and not before["week"][today]) + claimed
    raw_tasks, tasks, excluded = [], [], []
    for day, checked in state["week"].items():
        row = {"weekData": day, "status": checked}
        raw_tasks.append(row)
        if checked or day == today and guide_available:
            tasks.append(row)
        else:
            excluded.append({**row, "excluded_reason": guide_exclusion if day == today and guide_exclusion
                             else "需其他签到日期或当次未启用原生引导"})
    for level, threshold in THRESHOLDS.items():
        owned = state["owned"].get(level)
        completed = owned is not None and owned["couponStatus"] in {"UNUSED", "USED", "EXPIRED"}
        row = {"level": level, "threshold": threshold, "status": completed}
        raw_tasks.append(row)
        if completed or state["count"] >= threshold and owned is None and level not in sold_out:
            tasks.append(row)
        else:
            excluded.append({**row, "excluded_reason": "需后续签到天数或卡券库存已空"})
    text = summarize("灵犀福利官", "只读检测成功" if dry_run else "已查询真实活动",
                     "本周已打卡 %s 天" % state["count"],
                     "已获取灵犀活动入口" if entry_url else
                     "活动入口未确认" if attempted and callable(activate_entry) else "",
                     "今日%s完成" % ("已" if done else "未") if done or attempted or guide_available else "",
                     "任务 %s/%s" % (sum(row["status"] for row in tasks), len(tasks)),
                     "待领阶梯卡券 %s 档" % available, "本次有效打卡 +%s" % int(done and not before["week"][today]),
                     "本次卡券 +%s" % claimed, "本次完成 +%s" % added)
    result = TaskSummary(text, failed_count=int(attempted and (
        not done or callable(activate_entry) and not entry_url)))
    result.task_count, result.completed_count = len(tasks), sum(row["status"] for row in tasks)
    result.added_count = added
    result.reported_prize_count = claimed
    result.internal_tasks, result.raw_internal_tasks = tasks, raw_tasks
    result.excluded_tasks, result.excluded_count = excluded, len(excluded)
    result.entry_url, result.entry_discovered = entry_url, bool(entry_url)
    return result


def _region_payload(params, region):
    """Use the current native login region for activity and Lingxi sessions."""
    source = region if region is not None else params
    if not isinstance(source, dict):
        raise ActivityError("福利官组件缺少当前登录省市代码")
    payload = {}
    for native_key, keys, pattern in (("provinceCode", ("province_code", "provinceCode", "province"), r"[0-9]{3}"),
                                      ("cityCode", ("city_code", "cityCode", "city"), r"[0-9]{3,4}")):
        values = [source[key] for key in keys if source.get(key) is not None]
        if (not values or any(not isinstance(value, str) or not re.fullmatch(pattern, value)
                              for value in values) or len(set(values)) != 1):
            raise ActivityError("福利官组件缺少有效的当前登录省市代码")
        payload[native_key] = values[0]
    return payload


def run_lingxi_welfare(
    app_token: str,
    phone: str,
    params: dict,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
    region: Optional[dict] = None,
    sdk_device_id: Optional[str] = None,
    try_guide: bool = True,
) -> str:
    # Every standalone and aggregate entry shares this account's full flow,
    # including the final state read and prize emission. Busy entries never wait.
    with WelfareAccountLock(phone):
        try:
            return _run_lingxi_welfare_locked(app_token, phone, params, dry_run=dry_run,
                emit_prize=emit_prize, region=region, sdk_device_id=sdk_device_id, try_guide=try_guide)
        except WelfareSessionBusy:
            # Only failing to acquire the outer guard is a legitimate skip.
            raise ActivityError("福利官运行期间出现会话互斥异常，活动未完成") from None


@paced('灵犀福利官', kind='task')
def _run_lingxi_welfare_locked(app_token, phone, params, dry_run=False, emit_prize=None,
                               region=None, sdk_device_id=None, try_guide=True):
    payload = _region_payload(params, region)
    print("[步骤] 获取福利官活动独立会话", flush=True)
    token = mint_session(app_token, phone, payload["provinceCode"], payload["cityCode"], ENTRY).get("token")
    native_region = {"province_code": payload["provinceCode"], "city_code": payload["cityCode"]}
    with ActivityClient(token, emit=emit_prize or print, referer=ENTRY) as client:
        def auth():
            identity = authenticate(app_token, phone, params, native_region,
                                    sdk_device_id=sdk_device_id, session=client.session)
            return initialize_welfare_chat(client, identity, native_region)
        profile = {"params": params, "login_region": native_region, "lingxi_device_id": sdk_device_id}
        selected = {}
        def activate_entry(events):
            contexts = welfare_entry_contexts(events)
            if contexts:
                if len(contexts) != 1:
                    raise ActivityError("灵犀回复的福利官打卡入口不唯一")
                context = contexts[0]
                entry = verify_daily_welfare_entry(client, context.entry)
                selected["context"] = context
            else:
                entry = resolve_welfare_entry(client, events)
            if urlsplit(entry).netloc != "dev.coc.10086.cn":
                progress(client, "[步骤] 为灵犀返回的福利官入口换取独立活动会话")
                current_token = mint_session(app_token, phone, payload["provinceCode"], payload["cityCode"],
                                             entry).get("token")
                current = ActivityClient(current_token, emit=client.emit, progress=client.progress,
                                         session=client.session, referer=entry)
                client.headers = current.headers
            progress(client, "[入口] 已核验灵犀福利官活动：%s" % entry)
            return entry
        def complete_clockin():
            context = selected.get("context")
            if context is None or welfare_state(client)["week"][today_weekday()]:
                return
            progress(client, "[步骤] 按灵犀返回入口完成今日 5 秒有效浏览打卡")
            if urlsplit(context.entry).netloc == "dev.coc.10086.cn":
                with CocClient(app_token, emit=client.emit, progress=client.progress) as coc:
                    coc.headers["Referer"] = context.entry
                    finish_coc_welfare_clockin(coc, context.sign_token)
            else:
                finish_welfare_clockin(client, context.sign_token, today_weekday() + "_ACTIVITY")
        summary = run_welfare_activity(client, dry_run=dry_run, authenticate_user=auth,
                                       try_guide=try_guide, profile=profile, activate_entry=activate_entry,
                                       complete_clockin=complete_clockin)
    return summary
