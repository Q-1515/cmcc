"""灵犀口令单次参与；奖品只由活动记录确认，聊天请求不重发。"""

import base64
import json
import re
import secrets
import uuid
import zlib

from .activities import ActivityError, identifier, record_prize
from .execution import ModuleSummary, NetworkFailure, progress, request, safe_network_reason
from .pacing import paced

ENTRY = "https://wx.10086.cn/qwhdhub/diy-client/1126037461"
INFO = "/qwhdhub/diyActivity/info/1126037461"
API = "/qwhdhub/api/diyLxRedPacket/diyLottery/"
CHAT = "https://h.app.coc.10086.cn/lingxi/api/v1/chat"
RANDOM_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghigklmnopqrstuvwxyz0123456789"
STATES = {
    "SUCCESS": "当前口令已发布",
    "WON": "本期已有获奖记录",
    "HAVE_NEW": "下期口令预告中",
    "NOT_HAVE_NEW": "当前尚未发布口令",
    "NOT_WON": "当前红包已抢完",
    "NO_STOCK": "当前红包已抢完",
    "DAY_TIMES_LIMITED": "今日参与次数已达上限",
    "MONTH_TIMES_LIMITED": "本月机会已达上限",
    "HAVE_NEW_OUT_TIME": "今日口令活动已结束或暂无新口令",
}
_PROFILE_UNSET = object()


def component_id(client):
    raw = client.data(INFO, method="GET").get("activityPageConfigJson")
    if not isinstance(raw, str):
        raise ActivityError("灵犀活动页面配置格式不正确")
    try:
        try:
            config = json.loads(raw)
        except ValueError:
            config = json.loads(zlib.decompress(base64.b64decode(raw, validate=True)))
    except (ValueError, zlib.error):
        raise ActivityError("灵犀活动页面配置无法解析") from None
    if not isinstance(config, dict) or not isinstance(config.get("pages"), list):
        raise ActivityError("灵犀活动页面列表格式不正确")
    pending, found = [], []
    for page in config["pages"]:
        if not isinstance(page, dict) or not isinstance(page.get("elements"), list):
            raise ActivityError("灵犀活动页面元素格式不正确")
        pending.extend(page["elements"])
    while pending:
        element = pending.pop()
        if not isinstance(element, dict) or not isinstance(element.get("children", []), list):
            raise ActivityError("灵犀活动页面元素格式不正确")
        if element.get("componentName") == "diyLxRedPacket":
            found.append(identifier(element.get("elementId")))
        pending.extend(element.get("children", []))
    if len(found) != 1:
        raise ActivityError("当前页面没有唯一的灵犀口令红包组件，停止查询")
    return found[0]


def word_state(client, component):
    result = client.call(API + "queryLxWord", {"componentId": component},
                         allowed_codes=tuple(STATES))
    code = result.get("code")
    if code not in STATES:
        raise ActivityError("灵犀口令状态未知，活动协议可能已变化")
    data = result.get("data")
    if code in ("SUCCESS", "WON"):
        word = data.get("lxWord") if isinstance(data, dict) else None
        if not isinstance(word, str) or not word.strip() or "\n" in word or "\r" in word:
            raise ActivityError("灵犀当前口令缺失或格式不正确")
        if code == "WON":
            records = data.get("winRecords")
            if not isinstance(records, list) or not records or any(
                    not isinstance(record, dict) for record in records):
                raise ActivityError("灵犀已中奖状态缺少有效既有记录")
    return code, data


def history_records(client):
    history = client.call(API + "queryHisWinRecord").get("data")
    if not isinstance(history, list) or any(not isinstance(record, dict) for record in history):
        raise ActivityError("灵犀历史获奖记录格式不正确")
    return history


def record_ids(records):
    result = []
    seen = set()
    for record in records:
        keys = set()
        for field in ("id", "esId"):
            value = record.get(field)
            if value is None:
                continue
            if (isinstance(value, bool) or not isinstance(value, (str, int))
                    or not str(value).strip() or any(ch in str(value) for ch in "\r\n")):
                raise ActivityError("灵犀奖品记录 ID 格式不正确")
            keys.add((field, str(value)))
        if not keys or keys & seen:
            raise ActivityError("灵犀奖品缺少唯一记录 ID，停止参与或记奖")
        seen.update(keys)
        result.append(keys)
    return result


def chat_body(word, identity):
    # These objects are actual native bridge values, when available. Missing fields
    # use the official H5 defaults; authentication deviceModel is a different field.
    native = [identity.get(key, {}) for key in ("sceneInfo", "userInfo", "pageInfo")]
    if any(not isinstance(value, dict) for value in native):
        raise ActivityError("灵犀原生场景信息格式不正确")
    scene_info, user_info, page_info = native
    ext = identity.get("sceneExtendsInfo", {})
    if not isinstance(ext, dict):
        raise ActivityError("灵犀口令场景信息格式不正确")
    ext = dict(ext, screenState="0", entranceType="前置触点-灵犀口令红包",
               envClass="灵犀口令红包首页", pCode="P00000146120",
               userAsk=word, messageType="recommend")
    scene = {"brand": scene_info.get("brand", ""),
             "initPageUrl": scene_info.get("functionCode", ""),
             "latestPageUrl": page_info.get("pageUrl", ""),
             "pageTitle": page_info.get("pageTitle", ""),
             "pageType": page_info.get("pageType", ""), "ext": ext}
    if "sceneNum" in ext:
        scene["actTag"] = ext["sceneNum"]
    if identity.get("appKey"):
        scene["appKey"] = identity["appKey"]
    random_id = lambda count: "".join(secrets.choice(RANDOM_CHARS) for _ in range(count))
    return {"sessionId": ext.get("sessionId") or random_id(32), "msg": word,
            "type": 100, "requestId": str(uuid.uuid4()),
            "tokenId": identity.get("tokenId") or "",
            "extInfo": {"callId": "lingxi" + random_id(26),
                        "device": {"netType": scene_info.get("netType", ""),
                                   "osType": scene_info.get("osType", ""),
                                   "appVersion": scene_info.get("appVersion", ""),
                                   "phoneBrand": user_info.get("sb", "")},
                        "scene": scene, "productExplain": [], "orderExplain": [],
                        "location": identity.get("location") or {}, "uiState": "FullScreen"},
            "videoEnabled": True, "inputType": "Auto"}


def chat_once(client, word, identity):
    if (not isinstance(identity, dict) or not isinstance(identity.get("authCode"), str)
            or not identity["authCode"].strip() or any(ch in identity["authCode"] for ch in "\r\n")):
        raise ActivityError("灵犀聊天鉴权缺失或格式不正确")
    payload = chat_body(word, identity)
    response = None
    try:
        response = request(client.session, "POST", CHAT, stage="提交本次灵犀口令",
                                          emit=getattr(client, "progress", lambda message: None),
                                          read_only=False, json=payload, stream=True,
                                          headers={"Content-Type": "application/json",
                                                   "Accept": "text/event-stream",
                                                   "authToken": identity["authCode"],
                                                   "sdkAppkey": "zgydAppSDK"},
                                          timeout=30, allow_redirects=False)
        if response.status_code == 200:
            progress(client, "[步骤] 接收灵犀聊天响应，随后核对活动奖励记录")
            # SSE is display content, not an award receipt. Consume once, then use
            # the independent activity queries even if the stream fails midway.
            for _ in response.iter_content():
                pass
    except Exception as error:
        progress(client, "[复查] 聊天响应中断：%s；将查询奖励记录，未重发口令" % safe_network_reason(error))
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def lingxi_profile_exclusion(profile):
    """Check captured SDK prerequisites without authenticating or hiding bad data."""
    if profile is None:
        return "当前账号缺少灵犀 SDK 登录元数据"
    if not isinstance(profile, dict):
        raise ActivityError("灵犀设备档案格式不正确")
    missing = False
    values = {}
    for name, fields in (("params", ("sn", "sv", "cv", "imei", "packageName")),
                         ("login_region", ("province_code", "city_code"))):
        block = profile.get(name)
        if block is None:
            missing = True
            continue
        if not isinstance(block, dict):
            raise ActivityError("灵犀设备或登录地区信息格式不正确")
        for field in fields:
            value = block.get(field)
            if value is None or isinstance(value, str) and not value.strip():
                missing = True
            elif not isinstance(value, str) or any(ch in value for ch in "\r\n"):
                raise ActivityError("灵犀 SDK 登录元数据格式不正确")
            else:
                values[field] = value.strip()
    device_id = profile.get("lingxi_device_id")
    if device_id is None or isinstance(device_id, str) and not device_id.strip():
        missing = True
    elif not isinstance(device_id, str) or any(ch in device_id for ch in "\r\n"):
        raise ActivityError("灵犀 SDK 设备标识格式不正确")
    if "packageName" in values and (len(values["packageName"]) > 255 or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9][A-Za-z0-9-]*)+", values["packageName"])):
        raise ActivityError("灵犀实际应用标识格式不正确")
    for field in ("cv", "sv"):
        if field in values and re.fullmatch(r"[0-9]+", values[field]):
            values[field] += ".0"
    if any(not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", values[field])
           for field in ("cv", "sv") if field in values):
        raise ActivityError("灵犀应用或系统版本格式不正确")
    if isinstance(device_id, str) and device_id.strip():
        try:
            parsed_id = uuid.UUID(device_id.strip())
        except ValueError:
            raise ActivityError("灵犀 SDK 设备标识格式不正确") from None
        if parsed_id.version != 4 or str(parsed_id).upper() != device_id.strip():
            raise ActivityError("灵犀 SDK 设备标识格式不正确")
    if missing:
        return "当前账号缺少灵犀 SDK 登录元数据"
    from .lingxi_auth import DEVICE_MODELS
    if values["sn"] not in DEVICE_MODELS:
        return "当前设备型号没有已核验的灵犀 SDK 映射"
    return ""


def _lingxi_summary(text, component, code, *, added=0, prizes=0, excluded_reason=""):
    if code not in ("SUCCESS", "WON"):
        excluded_reason = excluded_reason or STATES[code]
    row = {"task_id": "lingxi_word", "name": "灵犀口令红包", "component_id": component,
           "status": code, "completed": code == "WON", "excluded_reason": excluded_reason}
    tasks = [] if excluded_reason else [row]
    excluded = [row] if excluded_reason else []
    result = ModuleSummary(text, task_count=len(tasks), completed_count=int(code == "WON"),
                           added_count=added, excluded_count=len(excluded))
    result.internal_tasks, result.raw_internal_tasks = tasks, [row]
    result.excluded_tasks, result.reported_prize_count = excluded, prizes
    return result


@paced('灵犀口令红包', kind='task')
def run_lingxi(client, dry_run=False, authenticate=None, profile=_PROFILE_UNSET):
    client.headers["login-check"] = "1"
    component = component_id(client)
    code, data = word_state(client, component)
    lines = ["灵犀口令红包：" + STATES[code]]
    if code in ("SUCCESS", "WON"):
        lines.append("当前口令：" + data["lxWord"])
    if code == "WON":
        lines.append("本期既有奖品 %s 项，未记录新奖励" % len(data["winRecords"]))
    history = history_records(client)
    lines.append("历史获奖记录 %s 条" % len(history))
    for line in lines:
        progress(client, "[详情] " + line)
    if code != "SUCCESS":
        task = "；任务 %s/1" % int(code == "WON") if code in ("SUCCESS", "WON") else ""
        return _lingxi_summary("%s灵犀口令红包：%s%s；本次完成 +0；新增奖品 0 项" % (
            "只读：" if dry_run else "", STATES[code], task), component, code)
    current = data.get("winRecords")
    if current is None:
        current = []
    if not isinstance(current, list) or any(not isinstance(record, dict) for record in current):
        raise ActivityError("灵犀当前奖品记录格式不正确")
    baseline = {key for keys in record_ids(history) + record_ids(current) for key in keys}
    exclusion = lingxi_profile_exclusion(profile) if profile is not _PROFILE_UNSET else ""
    if not callable(authenticate):
        exclusion = exclusion or "当前账号没有灵犀原生鉴权入口"
    if exclusion:
        return _lingxi_summary("%s灵犀口令红包：当前无可执行任务；本次完成 +0；新增奖品 0 项" % (
            "只读：" if dry_run else ""), component, code, excluded_reason=exclusion)
    if dry_run:
        return _lingxi_summary("只读：灵犀口令红包：%s；任务 0/1；本次完成 +0；新增奖品 0 项" %
                              STATES[code], component, code)
    word = data["lxWord"]
    identity = authenticate()
    # Authentication can take several requests; recheck before spending a chance.
    latest_code, latest = word_state(client, component)
    if latest_code == "WON" and latest["lxWord"] == word:
        progress(client, "[详情] 鉴权后已查到本期获奖，未重复参与，未记录新奖励")
        return _lingxi_summary("灵犀口令红包：任务 1/1；本次完成 +0；新增奖品 0 项", component, "WON")
    if latest_code != "SUCCESS" or latest["lxWord"] != word:
        raise ActivityError("灵犀口令或参与状态已变化，本次未提交")
    chat_once(client, word, identity)
    after_code, after = word_state(client, component)
    after_history = history_records(client)
    confirmed_code, confirmed = word_state(client, component)
    if (after_code != "WON" or confirmed_code != "WON"
            or after["lxWord"] != word or confirmed["lxWord"] != word):
        raise ActivityError("灵犀单次参与后未确认同一口令获奖；未重发，请在 App 核对")
    current_ids = record_ids(after["winRecords"])
    confirmed_ids = record_ids(confirmed["winRecords"])
    first_records = {frozenset(keys): record.get("prizeName")
                     for record, keys in zip(after["winRecords"], current_ids)}
    second_records = {frozenset(keys): record.get("prizeName")
                      for record, keys in zip(confirmed["winRecords"], confirmed_ids)}
    if first_records != second_records:
        raise ActivityError("灵犀两次获奖复查的记录 ID 或奖品名称不一致；未重发，未记录新奖励")
    new_records = [record for record, keys in zip(after["winRecords"], current_ids)
                   if keys.isdisjoint(baseline)]
    if not new_records:
        raise ActivityError("灵犀两次获奖复查未确认新的奖品 ID；未重发，未记录新奖励")
    pending = []
    for record in new_records:
        record_prize({"prizeName": record.get("prizeName")}, pending.append)
    for message in pending:
        client.emit(message)
    progress(client, "[确认] 同一口令新增奖品 %s 项已两次复查；历史记录 %s 条" %
             (len(pending), len(after_history)))
    return _lingxi_summary("灵犀口令红包：任务 1/1；本次完成 +1；新增奖品 %s 项" % len(pending),
                          component, "WON", added=1, prizes=len(pending))
