"""Run task 5621 through the official Migu SSO and same-phone completion flow.

Protocol sources: provinceMiddlePage's PMT_MIDDLE_PAGE component, the official
migu_login_callback.htm, and GatewayCrypto in mgEd.js / gateway-crypto.wasm.
The public Gateway constants below are frontend protocol data, not credentials.
"""

import base64
import copy
import hashlib
import json
import re
import time
import uuid

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, _task_done
from .execution import NetworkFailure, request
from .pacing import pause
from .protocol import UA_WEB


MIGU_ORIGIN = "https://webapi.miguvideo.com"
MIGU_PAGE = ("https://m.miguvideo.com/mgs/promotion/subject/provinceMiddlePage/prd/index.html"
             "?pageId=467a4e3cc7fa46ac99f01dc20eaba6e4")
CALLBACK_PAGE = "https://m.miguvideo.com/mgs/login/migu_login_callback.htm"
SOURCE_ID = "203021"
SSO_SOURCE = "012012"
CLIENT_ID = "27fb3129-5a54-45bc-8af1-7dc8f1155501"
SSO_LOGIN = "/userCenterLogin/login/migutokenforencrypt"
USER_INFO = "/gateway/user/videox/v1/user-info/"
TOKEN_IDENTITY = "/userCenterLogin/login_sso/getUserInfoByToken"
MIGU_FINISH = "/gateway/ability/videox/task/openFinish"
GATEWAY_KEY = "ALsPDrsOB7C7DAe3ur8MCwsBsAEHugC6AwAAB78KAA8="
RESPONSE_KEY = "vwwLu7e6ug4HAQMAug8CsA8HD7oHDwuxAg4HAQG6DLA="
RESPONSE_KEY_FALLBACK = "CgcCBw4Lvw8AsAG7Cru3A7cHsbu3sQIHBwELAQ8KCws="
_NIBBLE_DECODE = (3, 5, 7, 0, 15, 10, 13, 1, 11, 14, 4, 6, 9, 12, 8, 2)


def migu_task_supported(task):
    return (isinstance(task, dict) and str(task.get("taskId")) == "5621"
            and str(task.get("taskCategory")) == "6" and task.get("jumpUrl") == "migu")


def _text(value, label, limit=32768):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ActivityError("咪咕官方响应缺少有效的" + label)
    return value


def _phone(value):
    if not isinstance(value, str) or not re.fullmatch(r"1[3-9]\d{9}", value):
        raise ActivityError("咪咕任务缺少可核验的当前账号手机号")
    return value


def decode_migu_field(value):
    """Use the PMT component's reversible mobile encoding, never masked digits."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ActivityError("咪咕账号信息无法按官方协议核验")
    value = str(value)
    if len(value) > 4096:
        raise ActivityError("咪咕账号信息无法按官方协议核验")
    reverse = value[::-1]
    if len(reverse) < 9 or reverse[1] + reverse[5] + reverse[8] != reverse[-3:]:
        return value
    try:
        decoded = base64.b64decode(reverse[:-3], validate=True).decode("utf-8")
        return re.sub(r"\++", "", decoded, count=1)
    except (ValueError, UnicodeError):
        raise ActivityError("咪咕账号信息无法按官方协议核验") from None


def _gateway_key(value):
    try:
        raw = base64.b64decode(value, validate=True)
        key = bytes((_NIBBLE_DECODE[b >> 4] << 4) | _NIBBLE_DECODE[b & 15] for b in raw)
        if len(key) not in (16, 24, 32):
            raise ValueError()
        return key
    except (ValueError, TypeError):
        raise ActivityError("咪咕 Gateway 加密参数无法核验") from None


def gateway_request(payload, timestamp=None):
    """Match official AES ECB / PKCS7 and MD5 ensign golden vectors exactly."""
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    timestamp = str(int(time.time() * 1000)) if timestamp is None else str(timestamp)
    if not re.fullmatch(r"\d{13}", timestamp):
        raise ActivityError("咪咕 Gateway 请求时间格式不正确")
    key = _gateway_key(GATEWAY_KEY)
    encrypted = AES.new(key, AES.MODE_ECB).encrypt(pad(plain.encode("utf-8"), 16))
    signature = hashlib.md5(plain.encode("utf-8") + key + timestamp.encode("ascii")).hexdigest().upper()
    return base64.b64encode(encrypted).decode("ascii"), {
        "ensign": signature, "codeVersion": "V1", "timestamp": timestamp,
        "Content-Type": "application/json",
    }


def _response_json(response):
    headers = {str(k).lower(): str(v) for k, v in (getattr(response, "headers", None) or {}).items()}
    encrypted = headers.get("x-amz-meta-re") == "1"
    encrypted_legacy = headers.get("responseencryption") == "true"
    try:
        value = response.json()
    except Exception:
        value = getattr(response, "text", "") if encrypted or encrypted_legacy else None
    if encrypted or encrypted_legacy:
        if not isinstance(value, str) or not value or len(value) > 1048576:
            raise ActivityError("咪咕 Gateway 加密响应无法核验")
        keys = [headers.get("x-amz-meta-rk") or RESPONSE_KEY] if encrypted else [GATEWAY_KEY, RESPONSE_KEY_FALLBACK]
        for encoded_key in keys:
            try:
                ciphertext = base64.b64decode(re.sub(r"\s", "", value), validate=True)
                plain = unpad(AES.new(_gateway_key(encoded_key), AES.MODE_ECB).decrypt(ciphertext), 16)
                value = json.loads(plain.decode("utf-8"))
                break
            except (ValueError, UnicodeError, ActivityError):
                continue
        else:
            raise ActivityError("咪咕 Gateway 加密响应无法核验") from None
    if not isinstance(value, dict):
        raise ActivityError("咪咕服务响应不是可核验的 JSON 对象")
    return value


def _call(session, headers, path, stage, progress, payload=None):
    methods = {SSO_LOGIN: "POST", USER_INFO: "GET", TOKEN_IDENTITY: "POST", MIGU_FINISH: "POST"}
    if path not in methods or "Cookie" in headers or "cookie" in headers:
        raise ActivityError("咪咕请求超出已核验的独立会话协议")
    options = {"headers": dict(headers), "timeout": 20, "allow_redirects": False}
    if path == SSO_LOGIN:
        options["params"] = {"sign": "abcde", "signType": "AES", "clientId": CLIENT_ID}
        options["json"] = payload
    elif path == MIGU_FINISH:
        options["data"], signed = gateway_request(payload)
        options["headers"].update(signed)
    elif path == TOKEN_IDENTITY:
        options["json"] = payload
    try:
        response = request(session, methods[path], MIGU_ORIGIN + path, stage=stage, emit=progress,
                           read_only=path in (USER_INFO, TOKEN_IDENTITY),
                           business_write=path == MIGU_FINISH, **options)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    if response.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise ActivityError("咪咕登录失效或无权限，停止执行任务")
    if response.status_code != 200:
        raise ActivityError("咪咕服务接口 HTTP %s" % response.status_code)
    return _response_json(response)


def _base_headers(referer):
    return {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json", "Origin": "https://m.miguvideo.com",
            "Referer": referer, "terminalId": "h5", "appId": "miguvideo",
            "channel": "H5", "Support-Pendant": "1", "appCode": "miguvideo_default_h5"}


def _ydrz_ticket(client):
    value = client.call("/qwhdhub/user/getYDRZToken", {"targetSourceId": SSO_SOURCE}, method="GET")
    if not isinstance(value, dict):
        raise ActivityError("咪咕官方响应缺少有效的独立统一认证票据")
    return "ANDT" + _text(value.get("data"), "独立统一认证票据")


class MiguAuthentication:
    def __init__(self, session, headers, progress):
        self._session, self._headers, self._progress = session, headers, progress
        self.same_account_verified = True

    def __repr__(self):
        return "MiguAuthentication(same_account_verified=%r)" % self.same_account_verified

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def finish(self, token):
        if not self.same_account_verified or self._session is None:
            raise ActivityError("咪咕独立认证会话已释放")
        token = _text(token, "当前任务启动票据")
        headers = {**self._headers, "Referer": MIGU_PAGE}
        value = _call(self._session, headers, MIGU_FINISH, "提交咪咕同号登录任务", self._progress,
                      {"cToken": token})
        body = value.get("body")
        data = body.get("data") if isinstance(body, dict) else None
        return str(value.get("code")) == "200" and (data is True or type(data) is int and data == 1)

    def close(self):
        self._headers.clear()
        self.same_account_verified = False
        if self._session is not None:
            cookies = getattr(self._session, "cookies", None)
            if cookies is not None:
                cookies.clear()
            self._session.close()
            self._session = None


def authenticate_migu(client, expected_phone=None, session=None):
    """Log in with ticket A; verify the task account with a fresh 012012 ticket B."""
    phone = _phone(expected_phone or getattr(client, "account_phone", None))
    if getattr(client, "prefix", None) != "/qwhdhub/":
        raise ActivityError("咪咕任务需要当前 QWHD 签到活动会话")
    login_token = _ydrz_ticket(client)
    isolated = session or requests.Session(impersonate="chrome120", trust_env=False)
    headers = _base_headers(CALLBACK_PAGE)
    try:
        login = _call(isolated, {**headers, "sourceId": SOURCE_ID, "appType": "2", "version": "2.0"},
                      SSO_LOGIN, "登录咪咕官方 SSO 服务", client.progress,
                      {"miguToken": login_token, "deviceId": str(uuid.uuid4()),
                       "timestamp": int(time.time() * 1000), "loginType": "SSO_AUTO"})
        raw = login.get("userInfo")
        if login.get("resultCode") != "LOGIN_SUCCESS" or not isinstance(raw, dict):
            raise ActivityError("咪咕统一认证未返回真实成功登录态")
        if isinstance(raw.get("userId"), bool) or not isinstance(raw.get("userId"), (str, int)):
            raise ActivityError("咪咕统一认证未返回真实用户")
        user_id = _text(str(raw["userId"]), "真实用户 ID", 256)
        headers.update(userId=user_id, userToken=_text(raw.get("userToken"), "真实用户会话"),
                       clientId=CLIENT_ID, SDKCEId=CLIENT_ID, sign=_text(login.get("sign"), "服务端签名"),
                       userInfo=json.dumps(copy.deepcopy(raw), ensure_ascii=False, separators=(",", ":")))
        for source, destination in (("carrierCode", "carrierCode"), ("areaId", "clientProvinceCode"),
                                    ("cityId", "clientCityId"), ("mobile", "mobile")):
            if raw.get(source) not in (None, ""):
                headers[destination] = _text(str(raw[source]), "官方用户字段", 4096)
        value = _call(isolated, headers, USER_INFO, "核验咪咕真实登录用户", client.progress)
        body = value.get("body")
        profile = body.get("data") if isinstance(body, dict) else None
        if str(value.get("code")) != "200" or not isinstance(profile, dict):
            raise ActivityError("咪咕登录用户未由官方服务确认")
        mobiles = [v for v in (raw.get("mobile"), profile.get("mobile")) if v not in (None, "")]
        if not mobiles or any(_phone(decode_migu_field(v)) != phone for v in mobiles):
            raise ActivityError("咪咕登录账号与当前任务手机号不一致，未提交完成")
        # The task page authorizes its current CMCC ticket against an existing
        # Migu login. A fresh ticket works here; reusing the login ticket does not.
        identity_token = _ydrz_ticket(client)
        if identity_token == login_token:
            raise ActivityError("咪咕任务授权未获得独立的新票据，未提交完成")
        identity_headers = {**headers, "sourceId": SOURCE_ID, "sign": "1",
                            "Content-Type": "application/json;charset=UTF-8", "Referer": MIGU_PAGE}
        identity = _call(isolated, identity_headers, TOKEN_IDENTITY, "核验咪咕任务授权手机号",
                         client.progress, {"timestamp": int(time.time() * 1000), "miguToken": identity_token})
        if identity.get("resultCode") != "SUCCESS":
            raise ActivityError("咪咕任务授权票据核验未成功，未提交完成")
        data = identity.get("data")
        if not isinstance(data, dict):
            raise ActivityError("咪咕任务授权未返回可核验的账号信息，未提交完成")
        try:
            authorized_phone = _phone(decode_migu_field(data.get("mobile")))
        except ActivityError:
            raise ActivityError("咪咕任务授权未返回可核验的手机号，未提交完成") from None
        if authorized_phone != phone:
            raise ActivityError("咪咕任务授权账号与真实登录手机号不一致，未提交完成")
        return MiguAuthentication(isolated, headers, client.progress)
    except Exception:
        headers.clear()
        isolated.close()
        raise


def complete_migu_task(client, task, info, expected_phone=None, audit=lambda _: None, receipt_dir=None):
    """Use the official current cToken once; taskList alone confirms success."""
    from .partner_tasks import ReceiptJournal, _current_task

    if not migu_task_supported(task) or getattr(client, "prefix", None) != "/qwhdhub/":
        raise ActivityError("咪咕任务与已核验的官方入口不一致")
    current = _current_task(client, task)
    if _task_done(current):
        audit({"flow": "official_migu_login", "already_done": True, "completion_writes": 0})
        return True
    if (not isinstance(info, dict) or str(info.get("taskId")) != "5621"
            or str(info.get("taskType")) != "6" or str(info.get("status")) != "0"
            or str(info.get("provinceTask")) != "0" or str(info.get("scanTime")) not in ("0", "0.0")):
        raise ActivityError("咪咕当前任务详情与官方登录任务不一致")
    phone = _phone(expected_phone or getattr(client, "account_phone", None))
    token = _text(info.get("cToken"), "当前任务启动票据")
    payload, endpoint = {"cToken": token}, MIGU_ORIGIN + MIGU_FINISH
    journal = ReceiptJournal(receipt_dir or getattr(client, "_partner_receipt_dir", None))
    journal.assert_new(endpoint, payload)
    with authenticate_migu(client, expected_phone=phone) as auth:
        if _task_done(_current_task(client, current)):
            audit({"flow": "official_migu_login", "server_confirmed": True, "completion_writes": 0})
            return True
        pause("咪咕任务完成上报", kind="action", emit=client.progress)
        path, record = journal.reserve(endpoint, payload, "5621", phone, hashlib.sha256(token.encode()).hexdigest())
        acknowledged, uncertainty = False, None
        try:
            acknowledged = auth.finish(token)
        except ActivityError as error:
            uncertainty = error
        try:
            completed = _task_done(_current_task(client, current))
        except Exception:
            journal.finish(path, record, False)
            raise
        journal.finish(path, record, completed)
        audit({"flow": "official_migu_login", "same_account_verified": True,
               "official_mobile_comparison": True, "completion_writes": 1,
               "migu_acknowledged": acknowledged, "server_confirmed": completed})
        if not completed:
            if uncertainty is not None:
                raise uncertainty
            raise ActivityError("咪咕真实登录已执行，任务中心尚未确认达标，未重复提交")
        return True
