"""Beijing's official free dice draw, with independent chance and prize checks."""

import base64
import datetime
import json
import re
import secrets
import time
from collections import Counter

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, CN_TZ, TaskSummary
from .bj_checkin import UA_IOS, get_bj_user_token
from .execution import NetworkFailure, progress_sink, request
from .module_result import boolean, integer
from .pacing import paced

BASE = "https://h5.bj.10086.cn"
ENTRY = (BASE + "/cmcc_activity/2026/act18/index.html"
         "?channelId=P00000140400&yx=9000365186")
KEYWORD = "ActFlowDice2611"
CHANNEL = "P00000140400_9000365186"
# Published by index.DM67x7tz.js. Each request uses a fresh 16-character hex key.
PUBLIC_KEY = ("MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBAKogSB6OTVba4Ux3FB4pEH0nfGVoIbb2"
              "hmufjy6UjZi1Q2Uay/qJ41XUBqUs6JHc6d0tBL6Jo19aWOmJnYdJzakCAwEAAQ==")


class LuckyDiceError(ActivityError):
    def __init__(self, label, result):
        value = str(result.get("result", "")) if isinstance(result, dict) else ""
        self.code = value if re.fullmatch(r"-?\d{1,8}", value) else "未知"
        hint = {"-99999": "；会话已失效，请换票", "-103": "；当前活动已结束"}.get(self.code, "")
        super().__init__("%s未成功（result=%s）%s" % (label, self.code, hint))


def _prize_name(row):
    name = row.get("prizeDesc") or row.get("prizeName")
    if (not isinstance(name, str) or not name.strip() or len(name) > 200
            or any(char in name for char in "\r\n")):
        raise ActivityError("幸运摇色子奖品名称未核实")
    return name.strip()


def _prizes(data, label):
    # The live empty record response omits prizelist; the official view treats
    # this as an empty list. A present but malformed field is never accepted.
    rows = data.get("prizelist", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError(label + "奖品列表格式不正确")
    prizes = []
    for row in rows:
        prize_type = integer(row.get("prizeType"), "幸运摇色子奖品类型")
        if prize_type == 5:
            continue
        _prize_name(row)
        prizes.append(dict(row))
    return prizes


def _record_key(row):
    when = row.get("prizeTime")
    if (isinstance(when, bool) or not isinstance(when, (str, int)) or str(when) == ""
            or any(char in str(when) for char in "\r\n")):
        raise ActivityError("幸运摇色子中奖记录未返回实际发奖时间")
    return (str(row.get("prizeId", "")), str(when),
            integer(row.get("prizeType"), "幸运摇色子记录类型"), _prize_name(row))


def _new_records(before, after):
    remaining = Counter(_record_key(row) for row in before)
    added = []
    for row in after:
        key = _record_key(row)
        if remaining[key]:
            remaining[key] -= 1
        else:
            added.append(row)
    return added


def _matches(prize, record):
    if (integer(prize.get("prizeType"), "幸运摇色子奖品类型")
            != integer(record.get("prizeType"), "幸运摇色子记录类型")
            or _prize_name(prize) != _prize_name(record)):
        return False
    left, right = prize.get("prizeId"), record.get("prizeId")
    return left in (None, "") or right in (None, "") or str(left) == str(right)


def _confirmed(prizes, records):
    available, confirmed = list(records), []
    for prize in prizes:
        index = next((i for i, record in enumerate(available) if _matches(prize, record)), None)
        if index is not None:
            confirmed.append(available.pop(index))
    return confirmed


def parse_state(data):
    is_bj = integer(data.get("isBj"), "幸运摇色子省份资格")
    if is_bj != 1:
        raise ActivityError("幸运摇色子：当前号码所在省份暂未开放该活动")
    remain = integer(data.get("remainNum"), "幸运摇色子剩余免费机会")
    if remain > 100:
        raise ActivityError("幸运摇色子免费机会超出已核验范围")
    if "needApp" in data and boolean(data["needApp"], "幸运摇色子 App 参与条件"):
        raise ActivityError("幸运摇色子接口未确认当前 App 参与条件")
    timestamp = integer(data.get("timestamp"), "幸运摇色子服务端时间")
    try:
        day = datetime.datetime.fromtimestamp(timestamp / 1000, CN_TZ).strftime("%Y%m%d")
    except (ValueError, OSError, OverflowError):
        raise ActivityError("幸运摇色子服务端时间格式不正确") from None
    rows = data.get("taskList")
    if rows is not None and (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)):
        raise ActivityError("幸运摇色子任务列表格式不正确")
    return {"remain": remain, "day": day, "timestamp": timestamp, "tasks": rows}


class LuckyDiceClient:
    def __init__(self, app_token, phone, params, *, profile=None, emit=print, progress=None, session=None):
        self.emit, self.progress = emit, progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.auth_token = ""
        self.headers = {"User-Agent": UA_IOS, "Referer": ENTRY, "Origin": BASE,
                        "Accept": "application/json, text/plain, */*",
                        "Content-Type": "application/json; charset=utf-8"}
        try:
            self.auth_token = get_bj_user_token(app_token, phone, params, emit=self.progress,
                                              entry=ENTRY, label="幸运摇色子")
            if (not isinstance(self.auth_token, str) or not self.auth_token.strip()
                    or any(char in self.auth_token for char in "\r\n;")):
                raise ActivityError("幸运摇色子未返回有效独立会话")
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.auth_token = ""
        self.headers.clear()
        self.session.close()

    def _http(self, operation, *, business_write=False):
        labels = {"getActivityMain": "查询幸运摇色子免费机会",
                  "getPrizeList": "查询幸运摇色子实际中奖记录",
                  "customPrize": "使用幸运摇色子免费机会"}
        if operation not in labels or business_write != (operation == "customPrize"):
            raise ActivityError("幸运摇色子接口或写入标记尚未核实")
        if not self.auth_token:
            raise ActivityError("幸运摇色子缺少独立会话")
        payload = {"token": self.auth_token, "transactionid": int(time.time() * 1000), "isApp": 1}
        headers = dict(self.headers)
        aes_key = None
        if operation in ("getActivityMain", "customPrize"):
            aes_key = secrets.token_hex(8).encode("ascii")
            text = KEYWORD + "," + self.auth_token
            if operation == "customPrize":
                payload["type"] = "dice"
                text += ",dice"
            headers["leaf"] = base64.b64encode(PKCS1_v1_5.new(
                RSA.import_key(base64.b64decode(PUBLIC_KEY))).encrypt(aes_key)).decode("ascii")
            headers["sign"] = base64.b64encode(AES.new(aes_key, AES.MODE_ECB).encrypt(
                pad(text.encode("utf-8"), 16))).decode("ascii")
        path = "/%s/%s/%s/%s" % (KEYWORD, operation, CHANNEL, KEYWORD)
        try:
            response = request(self.session, "GET", BASE + path, stage=labels[operation],
                emit=self.progress, read_only=not business_write, business_write=business_write,
                params=payload, headers=headers, timeout=25, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code in (301, 302, 303, 307, 308, 401, 403):
            raise ActivityError("幸运摇色子会话已失效，请换票")
        if response.status_code != 200:
            raise ActivityError("幸运摇色子接口 HTTP %s" % response.status_code)
        try:
            raw = getattr(response, "content", None)
            result = json.loads(raw.decode("utf-8")) if isinstance(raw, bytes) else response.json()
            encrypted = result.get("data", {}).get("encrypted") if isinstance(result.get("data"), dict) else None
            if encrypted:
                if aes_key is None:
                    raise ValueError()
                plain = unpad(AES.new(aes_key, AES.MODE_ECB).decrypt(
                    base64.b64decode(encrypted, validate=True)), 16)
                result = json.loads(plain.decode("utf-8"))
            if not isinstance(result, dict) or isinstance(result.get("result"), bool):
                raise ValueError()
        except (ValueError, TypeError, AttributeError, UnicodeError):
            raise ActivityError("幸运摇色子响应不是已核验的 JSON 对象") from None
        if str(result.get("result")) != "0":
            raise LuckyDiceError(labels[operation], result)
        return result

    def state(self):
        return parse_state(self._http("getActivityMain"))

    def records(self):
        rows = _prizes(self._http("getPrizeList"), "幸运摇色子中奖记录")
        for row in rows:
            _record_key(row)
        return rows

    @paced("使用幸运摇色子免费机会", kind="action")
    def draw_once(self):
        return _prizes(self._http("customPrize", business_write=True), "幸运摇色子抽奖回执")


@paced("幸运摇色子", kind="task")
def run_lucky_dice(client, dry_run=False, emit_prize=None):
    before, old_records = client.state(), client.records()
    draws, confirmed, failed, notes = 0, [], 0, []
    after = before
    if not dry_run and before["remain"] > 0:
        response_error, expected = None, []
        try:
            expected = client.draw_once()
        except (ActivityError, ActivityNetworkError) as error:
            response_error = error
        # A write is never re-issued, including a failed or malformed response.
        try:
            after, current_records = client.state(), client.records()
            new_records = _new_records(old_records, current_records)
            if expected and len(_confirmed(expected, new_records)) < len(expected):
                new_records = _new_records(old_records, client.records())
        except ActivityError:
            raise ActivityError("幸运摇色子写入已发出，状态或中奖记录未能核验；未重复摇骰子") from None
        if before["day"] != after["day"] or after["remain"] != before["remain"] - 1:
            failed = 1
            notes.append("免费机会消耗未确认，未重复摇骰子")
        else:
            draws = 1
            if response_error is None:
                confirmed = _confirmed(expected, new_records)
                if len(confirmed) != len(expected):
                    failed = 1
                    notes.append("部分抽奖奖品尚未在独立中奖记录中确认")
            elif new_records:
                confirmed = new_records
                notes.append("抽奖回执异常，已通过免费机会和新增中奖记录复查确认")
            else:
                failed = 1
                notes.append("免费机会已消耗，抽奖回执待核验，未重复摇骰子")
    elif dry_run:
        notes.append("只读检测通过")
    else:
        notes.append("当前无免费机会")
    sink = emit_prize or (lambda prize: client.emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False)))
    for row in confirmed:
        sink({"title": _prize_name(row), "amount": 0})
    text = "幸运摇色子：剩余免费机会 %s；本次摇骰子 %s 次；本次确认奖励 %s 项" % (
        after["remain"], draws, len(confirmed))
    if notes:
        text += "；" + "；".join(notes)
    result = TaskSummary(text, failed_count=failed)
    # The current server supplies chances but omits its internal task list.
    result.task_count = None
    result.completed_count = draws
    result.reported_prize_count = len(confirmed)
    result.internal_tasks = after["tasks"]
    return result
