"""Discover official newcomer cards, claim once, and verify the coupon wallet.

Native selector 30647 supplies the current home version; 30666 supplies pages.
Selectors 30563 and 50528 use applyCard and getCardVolume. applyCard's rspBody
lists failed batches, not prizes. Names never become activity IDs.
"""

import datetime
import hashlib
import json
import os
import re
import tempfile
from contextlib import nullcontext
from pathlib import Path

from curl_cffi import requests

from . import protocol
from .activities import ActivityError, TaskSummary
from .execution import NetworkFailure, request
from .file_lock import lock_exclusive
from .pacing import paced


BASE = "https://client.app.coc.10086.cn/biz-orange/"
NATIVE_UA = "okhttp/3.14.9 ChinaMobile/12.5.9 (Linux; Android 17; PGEM10)"
ROUTES = {
    "navigation": "DN/init/getNavigation",
    "home": "DN/homePage/getTopAreaList",
    "states": "DH/newHomeArea/getCardStateInfo",
    "claim": "DH/newHomeArea/applyCard",
    "wallet": "SHS/card/getCardVolume",
}
CHINA = datetime.timezone(datetime.timedelta(hours=8))
MAX_HOME_PAGES = 30


def _identifier(value, label):
    if (isinstance(value, bool) or not isinstance(value, (str, int))
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", str(value))):
        raise ActivityError("新人礼未返回有效的" + label)
    return str(value)


def _state(value):
    if isinstance(value, bool) or str(value) not in ("0", "1", "2", "3", "4", "5"):
        raise ActivityError("新人礼卡片缺少真实的领取状态")
    return str(value)


def _text(value, default="新人礼卡券"):
    if value is None or value == "":
        return default
    if (not isinstance(value, str) or len(value) > 200
            or any(ord(character) < 32 for character in value)):
        raise ActivityError("新人礼卡片名称格式不正确")
    return value.strip() or default


def native_version_from_navigation(data):
    """Select the actual home item, never another tab's version or a fallback."""
    navigation = data.get("bnavigationService") if isinstance(data, dict) else None
    rows = navigation.get("navigationList") if isinstance(navigation, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("新人礼官方首页配置未返回有效导航列表")
    homes = [row for row in rows if str(row.get("iconType")) == "1"
             or row.get("navigationName") == "首页" or row.get("navigationTitle") == "首页"]
    if len(homes) != 1:
        raise ActivityError("新人礼官方首页配置未返回唯一的当前首页")
    version = homes[0].get("nativeVersion")
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){0,3}", version):
        raise ActivityError("新人礼官方首页配置未返回当前原生版本，尚未核验真实礼包")
    return version


def _page_number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not re.fullmatch(r"[1-9]\d{0,5}", str(value)):
        raise ActivityError("新人礼原生首页未返回有效的实际页码")
    return int(value)


def _page_string(value, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > 2048
            or value.strip() in ("null", "(null)", "<null>")
            or any(ord(character) < 32 for character in value)):
        raise ActivityError("新人礼原生首页未返回有效的" + label)
    return value


def cards_from_home(data):
    """Select module 17/location 1; map IDs within that actual advert only."""
    cards = {}

    def visit(value):
        if isinstance(value, list):
            for row in value:
                visit(row)
            return
        if not isinstance(value, dict):
            return
        if str(value.get("moduleId")) == "17" and "adverList" in value:
            adverts = value["adverList"]
            if not isinstance(adverts, list) or any(not isinstance(row, dict) for row in adverts):
                raise ActivityError("新人礼真实广告列表格式不正确")
            for advert in adverts:
                if str(advert.get("adverLocation")).lstrip("0") != "1":
                    continue
                mapping = {}
                for key, batch in advert.items():
                    match = re.fullmatch(r"batchId([1-9]\d*)", key)
                    if not match or batch in (None, ""):
                        continue
                    activity = advert.get("activityId" + match.group(1))
                    if activity in (None, ""):
                        continue
                    batch, activity = _identifier(batch, "批次"), _identifier(activity, "活动标识")
                    if batch in mapping and mapping[batch] != activity:
                        raise ActivityError("新人礼同一批次的活动对应关系冲突")
                    mapping[batch] = activity
                for field in ("cardInfoList", "newUserGiftItemList"):
                    rows = advert.get(field)
                    if rows is None:
                        continue
                    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                        raise ActivityError("新人礼真实卡片列表格式不正确")
                    for row in rows:
                        batch = _identifier(row.get("cardBatchId"), "卡券批次")
                        activity = _identifier(row.get("cardActivityId") or mapping.get(batch), "活动标识")
                        if batch in mapping and mapping[batch] != activity:
                            raise ActivityError("新人礼卡片与广告的活动对应关系冲突")
                        card = {"cardBatchId": batch, "cardActivityId": activity,
                                "cardButtonState": _state(row.get("cardButtonState")),
                                "cardName": _text(row.get("cardName"))}
                        if batch in cards and cards[batch] != card:
                            raise ActivityError("新人礼重复批次的真实卡片数据冲突")
                        cards[batch] = card
        for child in value.values():
            if isinstance(child, (dict, list)):
                visit(child)

    visit(data)
    return list(cards.values())


class NewbieGiftClient:
    def __init__(self, app_token, phone, params, *, profile=None, emit=print, session=None):
        if not isinstance(app_token, str) or not app_token or not isinstance(params, dict):
            raise ActivityError("新人礼尚未取得当前账号的原生会话和设备档案")
        self.phone = protocol._phone(phone)
        if any(character in app_token for character in "\r\n"):
            raise ActivityError("新人礼原生会话格式不正确")
        match = re.search(r"(?:^|;\s*)JSESSIONID=([^;\s]+)", app_token)
        if not match:
            raise ActivityError("新人礼尚未取得有效的原生登录会话")
        # 原始登录信封里的 tel 固定为占位值 99999999999，不能据此判为账号不一致。
        if params.get("tel") not in (None, "", "99999999999", self.phone):
            raise ActivityError("新人礼设备档案与当前选定账号不一致")
        self.params = protocol._params(params)
        profile = profile or {}
        if not isinstance(profile, dict):
            raise ActivityError("新人礼账号档案格式不正确")
        region = profile.get("login_region") or {}
        if not isinstance(region, dict):
            raise ActivityError("新人礼登录地区格式不正确")
        self.province = str(region.get("province_code") or self.params.get("prov") or profile.get("province") or "")
        self.city = str(region.get("city_code") or self.params.get("city") or profile.get("city") or "")
        if not all(re.fullmatch(r"\d{1,8}", value) for value in (self.province, self.city)):
            raise ActivityError("新人礼尚未取得当前账号的真实登录省市")
        self.birthday = _text(profile.get("birthday"), "")
        self.app_token, self.session_id, self.emit = app_token, match.group(1), emit
        self.session = session
        self.owns_session = session is None

    def __enter__(self):
        if self.session is None:
            self.session = requests.Session(impersonate="chrome120", trust_env=False)
        return self

    def __exit__(self, *_):
        if self.owns_session and self.session is not None:
            self.session.close()

    def _call(self, route, payload, stage):
        if route not in ROUTES or not isinstance(payload, dict):
            raise ActivityError("新人礼请求范围尚未核验")
        if payload.get("cellNum") != self.phone:
            raise ActivityError("新人礼业务请求与当前选定账号不一致")
        url = BASE + ROUTES[route]
        body = protocol._params(self.params)
        body.update(tel=self.phone, t=hashlib.md5(self.app_token.encode()).hexdigest(), reqBody=payload)
        headers, encrypted = protocol._signed(url, body, session_id=self.session_id)
        headers["Cookie"] = self.app_token
        # 该活动接口的 WAF 会重置移动 App 原生 UA，使用浏览器 UA 可稳定通过。
        headers["User-Agent"] = NATIVE_UA
        headers["Content-Type"] = "application/json; charset=utf-8"
        headers["Connection"] = "Keep-Alive"
        headers["Accept-Encoding"] = "gzip"
        try:
            response = request(self.session, "POST", url, stage=stage, emit=self.emit,
                               read_only=route != "claim", headers=headers, data=encrypted, timeout=25,
                               allow_redirects=False)
        except NetworkFailure as error:
            raise ActivityError(str(error) + ("；领取结果待确认，未重复提交" if route == "claim" else "")) from None
        if getattr(response, "status_code", 0) != 200:
            raise ActivityError("%s HTTP %s" % (stage, getattr(response, "status_code", 0)))
        result = protocol.decrypt_response_body(response.content)
        protocol._require_success(result, stage)
        return result.get("rspBody")

    def navigation(self):
        # 字段与抓包一致：gsmFlag/ifGetPlusTab/os/osv 都是首页网关校验的必填项。
        sn = str(self.params.get("sn") or "")
        sv = str(self.params.get("sv") or "")
        osv = f"{sn}_{sv}.0.1.201(CN01)" if sn and re.fullmatch(r"\d+", sv) else ""
        return self._call("navigation", {"cellNum": self.phone, "provinceCode": self.province,
                                        "cityCode": self.city, "imageType": "300", "gsmFlag": "7",
                                        "ifGetPlusTab": "true", "os": "", "osv": osv},
                          "查询新人礼原生首页配置")

    def home(self, native_version, *, page_no=1, cursor="", native_session=None):
        payload = {"cellNum": self.phone, "provinceCode": self.province,
                   "cityCode": self.city, "nativeVersion": native_version,
                   "birthday": self.birthday, "pageNo": str(page_no), "lastContactCode": cursor,
                   "dragRefresh": "0", "gsmFlag": "7", "iopResult": {}, "precisionStatus": "1",
                   "sessionId": native_session or ""}
        return self._call("home", payload, "查询新人礼原生首页第%s页" % page_no)

    def states(self, cards):
        data = self._call("states", {"cellNum": self.phone, "cardBatchIds": "|".join(
            row["cardBatchId"] for row in cards)}, "复查新人礼可领取状态")
        rows = data.get("cardStateInfo") if isinstance(data, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ActivityError("新人礼实时卡片状态格式不正确")
        states = {}
        requested = {row["cardBatchId"] for row in cards}
        for row in rows:
            batch = _identifier(row.get("cardBatchId"), "状态批次")
            state = _state(row.get("cardButtonState"))
            if batch not in requested:
                continue
            if batch in states and states[batch] != state:
                raise ActivityError("新人礼实时批次状态冲突")
            states[batch] = state
        if requested - states.keys():
            raise ActivityError("新人礼实时资格未覆盖所有真实批次，本次未领取")
        return states

    def wallet(self, cards):
        rows = self._call("wallet", {"cellNum": self.phone, "batchID": "|".join(
            row["cardBatchId"] for row in cards)}, "独立复查新人礼券包")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ActivityError("新人礼券包未返回有效的卡券列表")
        owned = {}
        requested = {row["cardBatchId"] for row in cards}
        for row in rows:
            if row.get("cellNum") not in (None, "", self.phone):
                raise ActivityError("新人礼券包与当前选定账号不一致")
            batch = _identifier(row.get("batchId"), "券包批次")
            if batch in requested:
                state = coupon_state(row)
                if state not in ("1", "2", "3", "4"):
                    raise ActivityError("新人礼券包卡券状态未能独立核验")
                if batch in owned and owned[batch] != state:
                    raise ActivityError("新人礼券包同批次卡券状态冲突")
                owned[batch] = state
        return owned

    @paced('领取新人礼包', kind='action')
    def claim(self, cards):
        result = self._call("claim", {"cellNum": self.phone, "provinceCode": self.province,
                                     "cardList": [{"cardActivityId": row["cardActivityId"],
                                                   "cardBatchId": row["cardBatchId"]} for row in cards]},
                            "领取真实新人礼包")
        if result is not None and not isinstance(result, str):
            raise ActivityError("新人礼领取响应的失败批次格式不正确")
        requested = {row["cardBatchId"] for row in cards}
        return set((result or "").split("|")) & requested


def discover_cards(client, max_pages=MAX_HOME_PAGES):
    """Read every native page before any qualification or claim is attempted."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= MAX_HOME_PAGES:
        raise ActivityError("新人礼原生首页分页上限格式不正确")
    version = native_version_from_navigation(client.navigation())
    client.emit("[发现] 官方原生首页当前版本 %s" % version)
    found, seen = {}, set()
    page_no, cursor, native_session = 1, "", None
    for page_count in range(1, max_pages + 1):
        position = (page_no, cursor, native_session)
        if position in seen:
            raise ActivityError("新人礼原生首页分页页码或游标停滞，尚未取得完整真实卡片")
        seen.add(position)
        page = client.home(version, page_no=page_no, cursor=cursor, native_session=native_session)
        if not isinstance(page, dict) or not isinstance(page.get("areaList"), list):
            raise ActivityError("新人礼原生首页楼层数据格式不正确")
        returned_page_no = _page_number(page.get("lastPageNo"))
        if returned_page_no != page_no:
            raise ActivityError("新人礼原生首页分页页码或游标停滞，尚未取得完整真实卡片")
        last_page = page.get("lastPage")
        if not isinstance(last_page, bool):
            raise ActivityError("新人礼原生首页未返回有效的最后一页标识")
        for card in cards_from_home(page):
            batch = card["cardBatchId"]
            if batch in found and found[batch] != card:
                raise ActivityError("新人礼跨页卡券批次数据冲突")
            found[batch] = card
        if last_page:
            client.emit("[发现] 官方原生首页查询 %s 页；服务端返回最后一页；真实新人礼批次 %s 项" %
                        (page_count, len(found)))
            return list(found.values())
        next_cursor = _page_string(page.get("lastContactCode"), "后续楼层游标")
        returned_session = page.get("sessionId")
        if returned_session is not None:
            native_session = _page_string(returned_session, "实际分页会话")
        if native_session is None:
            raise ActivityError("新人礼原生首页未返回实际分页会话，尚未取得完整真实卡片")
        # 服务端在内容已取完时不会把 lastPage 置真，而是反复返回同一游标与同一页；
        # 游标不再前进即视为已到末页，避免无意义翻页到上限。
        if next_cursor == cursor:
            client.emit("[发现] 官方原生首页查询 %s 页；后续游标不再变化，视为末页；真实新人礼批次 %s 项" %
                        (page_count, len(found)))
            return list(found.values())
        cursor = next_cursor
        page_no = returned_page_no + 1
    raise ActivityError("新人礼原生首页仍有后续楼层，尚未取得完整真实卡片")


def _date(value):
    if not isinstance(value, str):
        raise ValueError()
    if re.fullmatch(r"\d{14}", value):
        result = datetime.datetime.strptime(value, "%Y%m%d%H%M%S")
    else:
        result = datetime.datetime.fromisoformat(value.replace("/", "-").replace("Z", "+00:00"))
    return result.replace(tzinfo=CHINA) if result.tzinfo is None else result


def coupon_state(row, now=None):
    """Map used, expired, future-effective and usable coupons as the App does."""
    now = now or datetime.datetime.now(CHINA)
    if row.get("useTime"):
        return "4"
    try:
        if row.get("expireTime") and _date(row["expireTime"]) < now:
            return "3"
        if row.get("effectiveTime") and _date(row["effectiveTime"]) > now:
            return "1"
    except (ValueError, TypeError, OverflowError):
        return None
    return "2"


def _sync(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class ClaimJournal:
    """One account lock and durable per-batch dispatch records, without tokens."""
    def __init__(self, phone):
        base = Path(os.environ.get("PANEL_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
        self.directory = base / "newbie-gift-claims"
        self.path = self.directory / (hashlib.sha256(phone.encode()).hexdigest() + ".json")
        self.records = {}
        self.lock = None

    def _load(self):
        if self.path.exists():
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(value, dict) or value.get("version") != 1
                    or not isinstance(value.get("records"), dict)
                    or any(not isinstance(row, dict) or row.get("state") not in
                           ("dispatch_started", "confirmed") for row in value["records"].values())):
                raise ValueError()
            self.records = value["records"]

    def read_only(self):
        try:
            self._load()
        except (OSError, ValueError):
            raise ActivityError("新人礼防重记录不可用，本次仅保留待核验状态") from None
        return self

    def __enter__(self):
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.lock = open(self.path.with_suffix(".lock"), "a+")
            lock_exclusive(self.lock.fileno())
            self._load()
            return self
        except (OSError, ValueError):
            if self.lock is not None:
                self.lock.close()
            raise ActivityError("新人礼防重记录不可用或其他进程正在执行，本次未领取") from None

    def __exit__(self, *_):
        if self.lock is not None:
            self.lock.close()

    @staticmethod
    def key(card):
        return hashlib.sha256(card["cardBatchId"].encode()).hexdigest()

    def get(self, card):
        return self.records.get(self.key(card))

    def save(self):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory,
                                             prefix=".claim-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"version": 1, "records": self.records}, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            for directory in (self.directory, *self.directory.parents):
                _sync(directory)
        except OSError:
            raise ActivityError("新人礼防重记录未完整保存；保留待核验状态，不再提交") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def reserve(self, cards):
        timestamp = datetime.datetime.now(CHINA).isoformat()
        for card in cards:
            if self.get(card) is not None:
                raise ActivityError("新人礼此批次已有领取记录，未重复提交")
            self.records[self.key(card)] = {"state": "dispatch_started", "started_at": timestamp,
                                            "activity_hash": hashlib.sha256(card["cardActivityId"].encode()).hexdigest()}
        self.save()

    def confirm(self, card, state, *, emit_prize, emit):
        record = self.get(card)
        if record is None or record.get("prize_recorded"):
            return False
        record.update(state="confirmed", wallet_state=state,
                      confirmed_at=datetime.datetime.now(CHINA).isoformat())
        can_record = (state in ("1", "2") and not record.get("server_rejected") and
                      record.get("activity_hash") == hashlib.sha256(card["cardActivityId"].encode()).hexdigest())
        if can_record:
            record["prize_recorded"] = True
        self.save()
        if can_record:
            prize = {"title": card["cardName"], "amount": 0,
                     "batch_id": card["cardBatchId"], "source": "newbie_gift_wallet"}
            if emit_prize is not None:
                emit_prize(prize)
            else:
                emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False))
        return can_record

    def note_failures(self, cards, failures):
        for card in cards:
            if card["cardBatchId"] in failures:
                self.get(card)["server_rejected"] = True
        if failures:
            self.save()


@paced('新人礼', kind='task')
def run_newbie_gift(app_token, phone, params=None, *, profile=None, dry_run=False, emit=print, emit_prize=None):
    """Never replay an uncertain claim; a current wallet query confirms awards."""
    with NewbieGiftClient(app_token, phone, params, profile=profile, emit=emit) as client:
        cards = discover_cards(client)
        if not cards:
            # 老用户首页没有新人礼楼层（不是故障），按“不适用”正常结束。
            return TaskSummary("新人礼：当前官方原生首页未下发新人礼卡片（无新人礼资格，已跳过）")
        context = nullcontext(ClaimJournal(client.phone).read_only()) if dry_run else ClaimJournal(client.phone)
        with context as journal:
            states = client.states(cards)
            cards = [{**card, "cardButtonState": states[card["cardBatchId"]]} for card in cards]
            owned = client.wallet(cards)
            eligible, blocked, unavailable, completed, confirmed = [], [], [], set(), 0
            for card in cards:
                batch = card["cardBatchId"]
                state = states[batch]
                record = journal.get(card) if journal is not None else None
                if batch in owned:
                    completed.add(batch)
                    if record is not None and not dry_run:
                        confirmed += journal.confirm(card, owned[batch], emit_prize=emit_prize, emit=emit)
                    continue
                if record is not None:
                    blocked.append(card)
                elif state in ("0", "5"):
                    eligible.append(card)
                elif state in ("1", "2", "4"):
                    # The official button states mean waiting for use, ready
                    # for use, and already used. No new claim is issued.
                    completed.add(batch)
                else:
                    unavailable.append(card)
            if dry_run:
                result = TaskSummary("新人礼：只读查询成功；任务 %s/%s；券包已有 %s 项；可领取 %s 项" %
                                     (len(completed), len(cards) - len(unavailable), len(owned), len(eligible)),
                                     failed_count=len(blocked))
                result.task_count, result.completed_count = len(cards) - len(unavailable), len(completed)
                result.reported_prize_count = 0
                result.internal_tasks = [row for row in cards if row not in unavailable]
                result.raw_internal_tasks = cards
                result.excluded_tasks = [{**row, "exclusion_reason": "礼包已过期，当前不可领取"} for row in unavailable]
                result.excluded_count = len(unavailable)
                return result
            failures, write_error = set(), None
            after = owned
            if eligible:
                journal.reserve(eligible)
                try:
                    failures = client.claim(eligible)
                    journal.note_failures(eligible, failures)
                except (ActivityError, protocol.ProtocolError) as error:
                    write_error = error
                    emit("[复查] 新人礼领取响应未确认，保留防重记录并查询券包")
                try:
                    after = client.wallet(cards)
                except (ActivityError, protocol.ProtocolError):
                    after = owned
                    emit("[待核验] 新人礼券包复查失败，保留领取记录并停止提交")
                for card in eligible:
                    batch = card["cardBatchId"]
                    if batch in after and batch not in failures:
                        confirmed += journal.confirm(card, after[batch], emit_prize=emit_prize, emit=emit)
                        if after[batch] in ("1", "2"):
                            completed.add(batch)
            waiting = sum(card["cardBatchId"] not in after or card["cardBatchId"] in failures or
                          after.get(card["cardBatchId"]) not in ("1", "2") for card in eligible)
            failure_count = waiting + len(blocked)
            detail = "新人礼：任务 %s/%s；券包已有 %s 项；本次提交 %s 项；本次确认到账 %s 项；待核验 %s 项" % (
                len(completed), len(cards) - len(unavailable), len(owned), len(eligible), confirmed, waiting + len(blocked))
            if waiting or blocked:
                detail += "；已有领取记录的批次未重复提交"
            if write_error is not None and waiting:
                detail += "；领取响应未确认"
            result = TaskSummary(detail, failed_count=failure_count)
            result.task_count, result.completed_count = len(cards) - len(unavailable), len(completed)
            result.reported_prize_count = confirmed
            result.internal_tasks = [row for row in cards if row not in unavailable]
            result.raw_internal_tasks = cards
            result.excluded_tasks = [{**row, "exclusion_reason": "礼包已过期，当前不可领取"} for row in unavailable]
            result.excluded_count = len(unavailable)
            return result
