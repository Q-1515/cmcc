"""Initialize the official Lingxi H5 session before a welfare chat request."""

import base64
import copy
import json
import re
import unicodedata

from Crypto.Cipher import AES

from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, request
from .lingxi_auth import SDK_KEY
from .protocol import BASE, UA_WEB


REFERER = BASE + "/website/zxkf/h5new/xunfei/index.html?sdkAppkey=" + SDK_KEY
CONFIG_URL = "https://cmkf.cmcc-cs.cn/xiaohe/xjhrobotapi/getConvertUrl"
WHITE_USER_URL = "https://cmkf.cmcc-cs.cn/xiaohe/internet/getWhiteUser"
UPDATE_URL = "https://cmkf.cmcc-cs.cn/xiaohe/internet/outSideApiUpdate"
APP_KEY_URL = BASE + "/api/nguac/wmhInter/getAppKey"
APP_KEY_ENT = "8nA4w2int4ASeuuKHF8fXxvwCqMCbEFN"
APP_KEY_AES_KEY = b"9876543210654321"
APP_KEY_AES_IV = b"1234567890123456"
MAX_RESPONSE_BYTES = 256 * 1024
MAX_CONFIG_BYTES = 64 * 1024
MAX_ENCRYPTED_BYTES = 64 * 1024


def _field(value, label, maximum=4096):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or value != value.strip()
            or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value)):
        raise ActivityError("福利官灵犀初始化缺少有效的" + label)
    return value


def _object_json(text, label):
    def invalid_constant(_):
        raise ValueError()

    try:
        value = json.loads(text, parse_constant=invalid_constant)
    except Exception:
        raise ActivityError("福利官灵犀" + label + "格式不正确") from None
    if not isinstance(value, dict):
        raise ActivityError("福利官灵犀" + label + "格式不正确")
    return value


def _post(client, url, payload, stage, *, code=None, read_only=True, session_id=None):
    headers = {"User-Agent": UA_WEB, "Origin": BASE, "Referer": REFERER,
               "Content-Type": "application/json", "Accept": "application/json, text/plain, */*",
               # curl_cffi turns None into `Cookie:`, disabling both inherited
               # headers and its automatic cookie jar for this H5 request.
               "Cookie": None}
    if url.startswith("https://cmkf.cmcc-cs.cn/xiaohe/"):
        headers["X-App-Code"] = "lingxi_front"
    if session_id is not None:
        headers["sessionId"] = session_id
    try:
        response = request(client.session, "POST", url, stage=stage, emit=client.progress,
                           read_only=read_only, business_write=False, json=payload,
                           headers=headers, timeout=20, allow_redirects=False)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    try:
        status = getattr(response, "status_code", None)
        if status != 200:
            safe_status = str(status) if type(status) is int and 100 <= status <= 599 else "未知"
            raise ActivityError(stage + " HTTP " + safe_status)
        content = getattr(response, "content", None)
        if isinstance(content, (bytes, str)) and len(content) > MAX_RESPONSE_BYTES:
            raise ActivityError(stage + "响应超过大小限制")
        try:
            result = response.json()
        except Exception:
            raise ActivityError(stage + "响应格式不正确") from None
        if not isinstance(result, dict):
            raise ActivityError(stage + "响应格式不正确")
        if code is not None and result.get("rtnCode") != code:
            raise ActivityError(stage + "未返回已核验的成功状态")
        return result
    finally:
        try:
            response.close()
        except Exception:
            pass


def _configuration(result):
    raw = result.get("convertUrl")
    try:
        valid = isinstance(raw, str) and bool(raw) and len(raw.encode("utf-8")) <= MAX_CONFIG_BYTES
    except UnicodeError:
        valid = False
    if not valid:
        raise ActivityError("福利官灵犀初始化配置缺失或超过大小限制")
    # The H5 also accepts the legacy literal "1", whose default configuration
    # has no apiUpdate field and therefore initializes the outside API.
    return {} if raw == "1" else _object_json(raw, "初始化配置")


def _app_key(result):
    cipher = result.get("data")
    try:
        if not isinstance(cipher, str) or not cipher or len(cipher) > MAX_ENCRYPTED_BYTES:
            raise ValueError()
        # The official bt(data.replace(/\n/g, '')) removes LF wrapping before
        # parsing the AES ciphertext. Other invalid characters remain errors.
        raw = base64.b64decode(cipher.replace("\n", ""), validate=True)
        if not raw or len(raw) % AES.block_size:
            raise ValueError()
        plain = AES.new(APP_KEY_AES_KEY, AES.MODE_CBC, APP_KEY_AES_IV).decrypt(raw).rstrip(b"\0")
        decoded = _object_json(plain.decode("utf-8"), "应用标识解密响应")
    except ActivityError:
        raise
    except Exception:
        raise ActivityError("福利官灵犀应用标识未通过官方加密格式核验") from None
    if decoded.get("rtnCode") != "0" or not isinstance(decoded.get("object"), dict):
        raise ActivityError("福利官灵犀应用标识未返回已核验的成功状态")
    return _field(decoded["object"].get("appKey"), "应用标识", 1024)


def initialize_welfare_chat(client, identity, login_region):
    """Return a copied identity with its verified appKey; never send a chat.

    The outside API initialization is attempted once, without being counted as
    a welfare action. The other POST endpoints are verified read operations.
    All H5 credentials remain in memory and are excluded from diagnostics.
    """
    if not isinstance(identity, dict) or not isinstance(login_region, dict):
        raise ActivityError("福利官灵犀初始化身份或登录地区格式不正确")
    auth_code = _field(identity.get("authCode"), "鉴权身份")
    session_id = _field(identity.get("sessionId"), "鉴权会话")
    for name, pattern in (("province_code", r"[0-9]{3}"), ("city_code", r"[0-9]{3,4}")):
        value = login_region.get(name)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ActivityError("福利官灵犀初始化缺少有效的当前登录地区")
    try:
        result = copy.deepcopy(identity)
    except Exception:
        raise ActivityError("福利官灵犀初始化身份元数据格式不正确") from None

    config = _configuration(_post(client, CONFIG_URL, {}, "查询福利官灵犀初始化配置"))
    white = _post(client, WHITE_USER_URL, {"authCode": auth_code, "sdkAppkey": SDK_KEY},
                  "查询福利官灵犀账号配置", code="0")
    white_object = white.get("object")
    if not isinstance(white_object, dict) or type(white_object.get("isWhiteUser")) is not bool:
        raise ActivityError("福利官灵犀账号配置格式不正确")
    # JavaScript uses `0 !== apiUpdate`: false, null, "0", and missing values
    # all request initialization. Only the numeric zero disables it.
    api_update = config.get("apiUpdate")
    if not (type(api_update) in (int, float) and api_update == 0):
        _post(client, UPDATE_URL, {"authCode": auth_code, "sdkAppKey": SDK_KEY},
              "初始化福利官灵犀外部会话", code="0000", read_only=False)
    app_key = _post(client, APP_KEY_URL,
                    {"ent": APP_KEY_ENT, "provinceCode": login_region["province_code"]},
                    "查询福利官灵犀应用标识", code="0", session_id=session_id)
    result["appKey"] = _app_key(app_key)
    return result
