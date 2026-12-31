"""CMCC login protocol; only transient autoLogin 214102 retries once."""

import base64
import copy
import hashlib
import json
import os
import random
import re
import threading
import time
import urllib.parse
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .login_region import native_login_region

BASE = "https://wx.10086.cn"
AUTOLOGIN_URL = "https://client.app.coc.10086.cn/biz-orange/LN/uamrandcodelogin/autoLogin"
SSO_LOGIN = BASE + "/qwhdsso/login"
DEFAULT_ACT_URL = BASE + "/qwhdhub/qwhdmark/1021122301?channelId=P00000150517&yx=1569511002"
SMS_BASE = "https://client.app.coc.10086.cn/biz-orange/LN"
UA_NATIVE = "ChinaMobile/12.5.7 (iPhone; iOS 14.2.1; Scale/3.00)"
# 与真实 App 登录请求逐字节一致（2026-12-27 两份 HAR 验签通过）
UA_SMS = "okhttp/3.14.9 ChinaMobile/12.5.9 (Linux; Android 17; PGEM10)"
UA_WEB = ("Mozilla/5.0 (Linux; Android 12; M2011K2C Build/SKQ1.211006.001; wv) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/121.0.6167.71 "
          "MQQBrowser/6.2 TBS/048437 Mobile Safari/537.36 leadeon/12.5.6/CMCCIT")
CRYPT = {
    "REQUEST_CRYPT_2": "bAIgvwAuA4tbDr9d",
    "X_TOKEN_IV": "9791027341711819",
    "KEY_14": "tVkdaRWRY0ZkV1Vr",
    "CRYPT_14_IV": "VjFSQ1ZtVkQxRTlQ",
    "RESPONSE_KEY_14": "RYV0hCV1lV25KYVJ",
    "SIGN_SALT": "_Leadeon/SecurityOrganization",
    "RSA_N_HEX": "968E9ACF9E59B4E2E1BB24266EE39043788A45F788ECDC5C971F4964C3267CF20AFD3B7F029B68A9A9B65D77D0306B8319DF0C174F3DD82EF3894A6C38E23634F6095A81901AD7E6650911C0910F12C7DE50A6FCEE3AE3563CC5985C46A965DB2AF49E94F69B62F67FF3D5C0F79782572375E5F8B44AA43C0CA6D48E8A969BEB",
}
_AUX = {"phone", "province_code", "city_code", "ticketID", "jsessionid", "uid", "host"}

# 客户端内置设备信封：两份跨时间 HAR 的 xk/ak/cid/imei 完全一致，
# 证明 xk 是 App 版本级固定密钥而非随机设备密钥，因此短信登录可零抓包完成。
DEFAULT_DEVICE_PARAMS = {
    "ak": "F4AA34B89513F0D087CA0EF11A3277469DC74905",
    "appKey": "00000159",
    "baseFrameVersion": "0.0.1",
    "cid": "Ac3elAP8ZcjTQUlgJ5CVFx4nVxiPX4zYyItQB2yxQR1LlogTL1yT9dBS8K5AdfFlCz3nt3QyVwEuMhL8vLEemg==",
    "componentID": "BI2021SA000055",
    "componentVersion": "2.0.0",
    "ctid": "Ac3elAP8ZcjTQUlgJ5CVFx4nVxiPX4zYyItQB2yxQR1LlogTL1yT9dBS8K5AdfFlCz3nt3QyVwEuMhL8vLEemg==",
    "cv": "12.5.9",
    "en": "0",
    "imei": "oaid:6C8D1D149B7F47FBABF9EEF0D0B6C2D0aaa52b779349725a0720279abedcb94d",
    "nt": "2",
    "packageName": "com.greenpoint.android.mc10086.activity",
    "sb": "OPPO",
    "sn": "PGEM10",
    "sp": "1440x3008",
    "st": "1",
    "sv": "17",
    "t": "",
    "tel": "99999999999",
    "xc": "A2160",
    "xk": "1a730dcd652935fe890e05b84bf5a20d4b5d07e7a10c2c7fd0734c8ee321361108834bb1",
}
DEFAULT_DEV_TOKEN = "6b313333yAm7k6WG654A40btQedjPYHdDKsgGV03"
DEFAULT_PROVINCE = "931"
DEFAULT_CITY = "0943"

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR") or (ROOT / "data"))
DEVICE_PROFILE_FILE = DATA_DIR / "cmcc" / "device_profile.json"
_DEVICE_PROFILE_LOCK = threading.Lock()


def load_device_profile():
    """读取首次抓包保存的真实手机 App 设备档案（全站复用，后续无需再抓包）。"""
    try:
        if not DEVICE_PROFILE_FILE.is_file():
            return None
        data = json.loads(DEVICE_PROFILE_FILE.read_text(encoding="utf-8"))
        params = data.get("params") if isinstance(data, dict) else None
        if not isinstance(params, dict) or not params.get("xk"):
            return None
        return copy.deepcopy(params)
    except Exception:
        return None


def save_device_profile(params, *, dev_token="", device_t="", login_cookie="", source="har"):
    """保存首次抓包得到的真实设备档案，供后续短信登录、自动重登与新增账号复用。"""
    if not isinstance(params, dict) or not params.get("xk"):
        raise ProtocolError("设备档案缺少 xk 密钥，无法保存")
    clean = copy.deepcopy(_params(params))
    clean["t"] = ""
    if dev_token:
        clean["dev_token"] = str(dev_token)
    if device_t:
        clean["device_t"] = str(device_t)
    if login_cookie:
        clean["login_cookie"] = str(login_cookie)
    payload = {
        "params": clean,
        "source": source,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600)),
    }
    with _DEVICE_PROFILE_LOCK:
        DEVICE_PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DEVICE_PROFILE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, DEVICE_PROFILE_FILE)
        try:
            os.chmod(DEVICE_PROFILE_FILE, 0o600)
        except OSError:
            pass
    return copy.deepcopy(clean)


def isolated_device_params():
    """生成一台「独立虚拟设备」的登录档案。

    代挂平台不顶手机 App 的关键：短信登录时使用与用户手机完全不同的设备标识，
    服务端视为另一台设备在线，允许两端会话并存；此后永不再做 autoLogin 重登。
    App 版本级固定密钥（xk/ak/cid）保持不变以通过验签，仅替换设备唯一标识。
    """
    import uuid

    params = copy.deepcopy(DEFAULT_DEVICE_PARAMS)
    seed = uuid.uuid4().hex + uuid.uuid4().hex
    digest = hashlib.sha256(seed.encode()).hexdigest()
    # 严格对齐真实 App 的字段长度与字符集，否则服务端设备档案校验直接拒绝（retCode=220210）
    params["imei"] = "oaid:" + seed[:32].upper() + "aaa" + digest[:29]
    alphabet = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz0123456789")
    token = "".join(alphabet[b % len(alphabet)]
                    for b in hashlib.sha256(seed.encode()).digest() * 2)[:32]
    params["dev_token"] = "6b313333" + token
    params["prov"] = DEFAULT_PROVINCE
    params["city"] = DEFAULT_CITY
    return params


def derive_device(phone, salt=""):
    """按手机号派生一台稳定且互不重复的虚拟设备档案。

    移动侧对同一设备（imei / devToken）可短信登录的号码数量有上限，
    所有新账号共用内置固定设备会触发 retCode=223027。
    这里为每个手机号生成固定的独立设备标识：同一手机号发码与登录一致，
    不同手机号互不干扰；xk/ak/cid 等 App 版本级验签密钥保持不变。
    """
    phone = _phone(phone)
    seed = hashlib.sha256(("cmcc-device-v2|" + phone + "|" + str(salt)).encode()).hexdigest()
    params = copy.deepcopy(DEFAULT_DEVICE_PARAMS)
    # 严格对齐真实 App 的字段长度与字符集，否则服务端设备档案校验直接拒绝
    params["imei"] = "oaid:" + seed[:32].upper() + "aaa" + seed[32:61]
    alphabet = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz0123456789")
    token = "".join(alphabet[b % len(alphabet)]
                    for b in hashlib.sha256(("dev-token|" + seed).encode()).digest() * 2)[:32]
    dev_token = "6b313333" + token
    params["dev_token"] = dev_token
    params["prov"] = DEFAULT_PROVINCE
    params["city"] = DEFAULT_CITY
    return params, dev_token


def device_params(params=None, *, province=None, city=None,
                  dev_token=None, device_t=None, login_cookie=None):
    """构造完整的短信登录信封，无需 HAR 抓包；兼容已有设备档案覆盖。"""
    body = copy.deepcopy(DEFAULT_DEVICE_PARAMS)
    if isinstance(params, dict):
        for key, value in params.items():
            if key in ("reqBody", "dev_token", "device_t", "login_cookie"):
                continue
            if value not in (None, ""):
                body[key] = copy.deepcopy(value)
        req = params.get("reqBody")
        if isinstance(req, dict):
            body["reqBody"] = copy.deepcopy(req)
    else:
        body["reqBody"] = {}
    body["prov"] = str((body.get("prov") if province in (None, DEFAULT_PROVINCE) and body.get("prov") else province) or DEFAULT_PROVINCE)
    body["city"] = str((body.get("city") if city in (None, DEFAULT_CITY) and body.get("city") else city) or DEFAULT_CITY)
    body["tel"] = "99999999999"
    body["t"] = device_t or (params or {}).get("device_t") or (params or {}).get("t") or ""
    if dev_token or (params or {}).get("dev_token"):
        body["dev_token"] = dev_token or (params or {}).get("dev_token")
    if login_cookie or (params or {}).get("login_cookie"):
        body["login_cookie"] = login_cookie or (params or {}).get("login_cookie")
    if not isinstance(body.get("reqBody"), dict):
        body["reqBody"] = {}
    return body


def _sms_envelope(params=None, *, province=None, city=None,
                  dev_token=None, device_t=None, login_cookie=None):
    """生成可直接加密的短信接口请求体（剔除内部辅助字段）。"""
    body = device_params(params, province=province, city=city,
                         dev_token=dev_token, device_t=device_t, login_cookie=login_cookie)
    return {k: copy.deepcopy(v) for k, v in body.items()
            if k not in ("dev_token", "device_t", "login_cookie") and v is not None}


class ProtocolError(RuntimeError):
    """A safe error suitable for returning to the panel."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _phone(phone):
    phone = str(phone or "").strip()
    if not re.fullmatch(r"1\d{10}", phone):
        raise ProtocolError("手机号格式不正确")
    return phone


def _params(params):
    if not isinstance(params, dict) or not isinstance(params.get("xk"), str) or not params["xk"]:
        raise ProtocolError("缺少设备登录凭据，请先导入当前设备的 HAR 或加密请求体")
    if params.get("reqBody") is not None and not isinstance(params["reqBody"], dict):
        raise ProtocolError("设备请求参数格式不正确")
    return {k: copy.deepcopy(v) for k, v in params.items() if k not in _AUX and v is not None}


def _encrypt(text, key, iv):
    return base64.b64encode(AES.new(key.encode(), AES.MODE_CBC, iv.encode()).encrypt(
        pad(text.encode("utf-8"), 16))).decode()


def _decrypt_object(body_b64, key, label):
    try:
        raw = base64.b64decode(body_b64, validate=True)
        text = unpad(AES.new(key.encode(), AES.MODE_CBC, CRYPT["CRYPT_14_IV"].encode()).decrypt(raw), 16)
        value = json.loads(text.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except Exception:
        raise ProtocolError(label + "不是有效的加密 JSON 对象") from None


def decrypt_request_body(body_b64):
    return _decrypt_object(body_b64, CRYPT["KEY_14"], "请求体")


def decrypt_response_body(body_b64):
    # Home layout APIs return the same x-qen=14 ciphertext in a JSON body
    # wrapper.  Preserve the raw-base64 format used by native login and fee
    # APIs; a plaintext success object is never treated as encrypted data.
    if isinstance(body_b64, (str, bytes)) and body_b64.lstrip().startswith(
            "{" if isinstance(body_b64, str) else b"{"):
        try:
            wrapper = json.loads(body_b64)
            if not isinstance(wrapper, dict) or not isinstance(wrapper.get("body"), str):
                raise ValueError()
            body_b64 = wrapper["body"]
        except (ValueError, TypeError, UnicodeError):
            raise ProtocolError("响应体不是有效的加密 JSON 对象") from None
    return _decrypt_object(body_b64, CRYPT["RESPONSE_KEY_14"], "响应体")


def _rsa(text):
    n = int(CRYPT["RSA_N_HEX"], 16)
    size = (n.bit_length() + 7) // 8
    data = text.encode("utf-8")
    if len(data) > size - 11:
        raise ProtocolError("加密字段长度不正确")
    padding = bytes(random.randrange(1, 256) for _ in range(size - len(data) - 3))
    value = int.from_bytes(b"\x00\x02" + padding + b"\x00" + data, "big")
    return base64.b64encode(pow(value, 0x10001, n).to_bytes(size, "big")).decode()


def _cookie_headers(headers):
    if hasattr(headers, "get_list"):
        return headers.get_list("set-cookie")
    for key, value in headers.items():
        if key.lower() == "set-cookie":
            return list(value) if isinstance(value, (list, tuple)) else [str(value)]
    return []


def app_token_from_cookies(headers):
    text = "; ".join(_cookie_headers(headers))
    jsid = re.search(r"JSESSIONID=([^;,]+)", text)
    uid = re.search(r"(?:^|[;,]\s*)UID=([^;,]+)", text)
    ticket = re.search(r"ticketID=([^;,]+)", text)
    if not (jsid and uid):
        return ""
    return ("JSESSIONID=%s; UID=%s; Comment=SessionServer-unity; "
            "Path=/;HTTPOnly; ticketID=%s; Secure" %
            (jsid.group(1), uid.group(1), ticket.group(1) if ticket else "POD9"))


def _request(method, url, headers, body=None, *, sms=False, stage="请求"):
    if sms:
        headers = {k: v for k, v in headers.items()
                   if k.lower() not in ("host", "connection", "content-length", "accept-encoding")}
    code = None
    response = None
    # 移动网关偶发连接重置（curl 56）或空响应（52），重试两次可显著降低抖动失败率。
    for attempt in range(3):
        try:
            options = {"impersonate": "chrome124"} if sms else {"impersonate": "chrome120", "trust_env": False}
            with requests.Session(**options) as session:
                response = session.request(method, url, headers=headers, data=body, timeout=25)
            break
        except Exception as error:
            code = getattr(error, "code", None)
            if attempt < 2:
                time.sleep(0.8 + attempt)
                continue
            suffix = "（连接中断）" if code in (52, 56) else ""
            raise ProtocolError(stage + "网络请求失败" + suffix) from None
    if not 200 <= response.status_code < 400:
        raise ProtocolError("%s HTTP %s" % (stage, response.status_code))
    return response


def _require_success(result, stage):
    code = str(result.get("retCode", ""))
    if code == "000000":
        return
    safe_code = code if re.fullmatch(r"\d{6}", code) else "未知"
    hints = {
        "213213": "服务端报告手机号状态异常，请稍后在中国移动 App 查询确认",
        "223104": "服务端报告账号状态异常，请稍后在中国移动 App 查询确认",
        "410000": "原生会话暂不可用，请先运行登录换票任务",
        "420000": "登录凭据已失效，请重新导入当前设备凭据",
        "213010": "验证码不正确",
        "213007": "验证码错误次数过多，请重新发送",
        "214257": "短信发送过于频繁，请稍后再试",
        "223027": "该 App 设备近期登录号码数已达上限，将自动改用网页短信通道",
        "223028": "验证码无效或已过期，请重新发送获取新验证码",
        "214100": "移动风控拦截（疑似风险需人工验证），请间隔 30 分钟以上再试",
        "220210": "当前用户非停机用户（uamstatelogin 状态探测的正常返回，并非设备被拒），请检查验证码或改用「纯网页」通道",
        "214102": "设备指纹校验未通过或触发风险登录验证（imei 与 devToken 不匹配时常见），请重新导入当前设备抓包，或改用「纯网页」通道",
        "214103": "账号近期登录过于频繁，已被服务端风控拦截，请暂停操作 30 分钟以上再试（或按手机 App 提示完成人脸识别）",
        "219999": "设备密钥（xk）无效或已过期，请重新导入当前版本 App 的抓包档案",
        "950102": "请求签名校验失败（x-sign 不匹配），请重新导入当前设备抓包档案",
    }
    hint = hints.get(code, "服务端未接受请求")
    raise ProtocolError("%s失败（retCode=%s）：%s" % (stage, safe_code, hint), safe_code)


def _ua_sms(params=None):
    p = params or {}
    cv = p.get("cv") or "12.5.9"
    sv = p.get("sv") or "17"
    sn = p.get("sn") or "PGEM10"
    platform = " ".join(str(p.get(k) or "") for k in ("sb", "sn", "os", "platform")).lower()
    if "iphone" in platform or "ipad" in platform or "ios" in platform:
        model = "iPad" if "ipad" in platform else "iPhone"
        return "okhttp/3.14.9 ChinaMobile/%s (%s; iOS %s; Scale/3.00)" % (cv, model, sv)
    return "okhttp/3.14.9 ChinaMobile/%s (Linux; Android %s; %s)" % (cv, sv, sn)


def _signed(url, body, *, sms=False, x_time=None, x_nonce=None, session_id="null", params=None):
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    x_time = x_time or str(int(time.time() * 1000))
    x_nonce = x_nonce or str(random.randrange(10000000, 99999999) if sms else random.randint(10000000, 99999999))
    path = re.sub(r"^https?://[^/]+", "", url) if sms else urllib.parse.urlsplit(url).path
    token = _encrypt(body["xk"] + "_" + path + "_" + x_time + "_" + x_nonce,
                     CRYPT["REQUEST_CRYPT_2"], CRYPT["X_TOKEN_IV"])
    headers = {
        "Content-Type": "application/json; charset=utf-8" if sms else "application/Json",
        "x-qen": "14",
        "x-time": x_time,
        "x-nonce": x_nonce,
        "xs": hashlib.md5((url + "_" + text + CRYPT["SIGN_SALT"]).encode()).hexdigest(),
        "x-token": token,
        "x-sign": hashlib.md5((token + "_" + x_time + "_" + x_nonce + "_" + session_id).encode()).hexdigest(),
        "User-Agent": _ua_sms(params) if sms else UA_NATIVE,
    }
    if sms:
        headers.update({"Accept-Encoding": "gzip", "Connection": "Keep-Alive"})
    else:
        headers.update({"Accept": "*/*", "accept-encoding": "deflate",
                        "accept-language": "zh-Hans-US;q=1, en-US;q=0.9"})
    encrypted = _encrypt(text, CRYPT["KEY_14"], CRYPT["CRYPT_14_IV"]).encode()
    return headers, encrypted


def autologin(params, phone):
    return autologin_details(params, phone)["app_token"]


def autologin_details(params, phone, *, login_cookie=None, dev_token=None, device_t=None):
    """Return the cookie and native login region, keeping the string API compatible.

    原生模式：autoLogin 允许自动调用（会顶掉手机 App 端会话）。
    如需临时禁用，置 CMCC_ALLOW_AUTOLOGIN=0 即可。
    """
    if os.environ.get("CMCC_ALLOW_AUTOLOGIN", "1") == "0":
        raise ProtocolError("已通过 CMCC_ALLOW_AUTOLOGIN=0 禁用后台自动重登手机 App")
    try:
        return _autologin_once(params, phone, login_cookie=login_cookie,
                               dev_token=dev_token, device_t=device_t)
    except ProtocolError as error:
        if error.code != "214102":
            raise
        time.sleep(1)
        return _autologin_once(params, phone, login_cookie=login_cookie,
                               dev_token=dev_token, device_t=device_t)


def _autologin_once(params, phone, *, login_cookie=None, dev_token=None, device_t=None):
    phone = _phone(phone)
    body = _sms_envelope(params, dev_token=dev_token, device_t=device_t, login_cookie=login_cookie)
    x_time = str(int(time.time() * 1000))
    x_nonce = str(random.randint(10000000, 99999999))
    sys_time = str(int(x_time) - 4)
    timestamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(int(sys_time) / 1000 + 8 * 3600))
    req_body = dict(body.get("reqBody") or {})
    for key in ("cellNum", "verifyCode"):
        req_body.pop(key, None)
    req_body["sysTime"] = sys_time
    req_body["cellNum"] = _rsa("leadeon" + phone + timestamp)
    req_body.update({"pageUrl": "ZF10000", "reqSource": "init",
                     "channelId": "1", "sendSmsFlag": "0"})
    dev = dev_token or (params or {}).get("dev_token") or DEFAULT_DEV_TOKEN
    req_body["devToken"] = dev
    req_body["imei"] = body.get("imei", "")
    body["reqBody"] = req_body
    body["tel"] = phone
    jsid = re.search(r"JSESSIONID=([^;,]+)", login_cookie or (params or {}).get("login_cookie") or "")
    session_id = jsid.group(1) if jsid else "null"
    headers, encrypted = _signed(AUTOLOGIN_URL, body, x_time=x_time, x_nonce=x_nonce,
                                 session_id=session_id)
    headers.update({"Content-Type": "application/json; charset=utf-8",
                    "User-Agent": UA_SMS, "Accept-Encoding": "gzip",
                    "Connection": "Keep-Alive"})
    cookie = login_cookie or (params or {}).get("login_cookie")
    if cookie:
        headers["Cookie"] = cookie
    response = _request("POST", AUTOLOGIN_URL, headers, encrypted, stage="autoLogin")
    result = decrypt_response_body(response.content)
    _require_success(result, "autoLogin")
    token = app_token_from_cookies(response.headers)
    if not token:
        raise ProtocolError("autoLogin 未返回完整的登录会话")
    try:
        region = native_login_region(result.get("rspBody"))
    except ValueError:
        raise ProtocolError("autoLogin 登录地区响应格式不正确") from None
    return {"app_token": token, "login_region": region,
            "dev_token": dev, "device_t": device_t or (params or {}).get("device_t") or ""}


def mint_session(app_token, phone, province, city, act_url, jwt=None):
    """用 app_token（可叠加长效 jwt）换取活动会话并回写新签发的 jwt。"""
    phone = _phone(phone)
    if not app_token:
        raise ProtocolError("缺少原生登录会话，请先换票")
    act_url = act_url or DEFAULT_ACT_URL
    cookie_name = ("HLWHD_SESSION_TOKEN" if urllib.parse.urlsplit(act_url).path.startswith("/hlwyxhdhub/")
                   else "QWHD_SESSION_TOKEN")
    source = SSO_LOGIN + "?dlwmh=true&actUrl=" + urllib.parse.quote(act_url, safe="")
    first = _request("GET", source, {"User-Agent": UA_WEB,
                     "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}, stage="SSO")
    match = re.search(r"loginPath\s*=\s*'([^']+)'", first.text)
    if not match:
        raise ProtocolError("SSO 未返回登录入口")
    url = BASE + "/qwhdsso" + match.group(1)
    # jwtToken 与 token 必须同时携带：服务端凭 token 定位 APP 会话再校验 jwt，
    # 每次成功都会重签 jwt 并重置 app_token 会话计时，实现长期免验证码续期。
    body = {"jwtToken": jwt or None, "token": app_token, "provinceCode": province, "cityCode": city,
            "userCheckId": format(int(phone), "x"), "carrierOperator": "002",
            "appVersionCode": "12.5.9", "took": random.randint(120, 900)}
    response = _request("POST", url, {
        "Content-Type": "application/json;charset=UTF-8", "User-Agent": UA_WEB,
        "Origin": BASE, "Referer": source, "Accept": "*/*",
        "X-Requested-With": "com.greenpoint.android.mc10086.activity",
    }, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(), stage="appTokenLogin")
    try:
        result = response.json()
    except Exception:
        raise ProtocolError("appTokenLogin 未返回有效 JSON") from None
    if not isinstance(result, dict) or result.get("code") != "SUCCESS":
        reason = str(result.get("msg") or "") if isinstance(result, dict) else ""
        raise ProtocolError("appTokenLogin 未接受原生登录会话" + (f"（{reason}）" if reason else ""))
    data = result.get("data")
    if not isinstance(data, dict):
        raise ProtocolError("appTokenLogin 响应缺少数据对象")
    jump = data.get("url")
    if not jump:
        raise ProtocolError("appTokenLogin 未返回活动入口")
    new_jwt = data.get("jwt") if isinstance(data.get("jwt"), str) and data.get("jwt") else None
    activity = _request("GET", jump, {"User-Agent": UA_WEB, "Accept": "text/html,*/*;q=0.8"}, stage="活动会话")
    for cookie in _cookie_headers(activity.headers):
        token = re.search(cookie_name + r"=([^;]+)", cookie)
        if token:
            age = re.search(r"Max-Age\s*=\s*(\d+)", cookie, re.I)
            return {"token": token.group(1), "jump": jump,
                    "max_age": age.group(1) if age else "", "jwt": new_jwt}
    final_path = urllib.parse.urlsplit(getattr(activity, "url", "")).path
    if final_path == "/qwhdhub/notice/offline":
        raise ProtocolError("活动已下线，无法换取该活动会话")
    if final_path == "/qwhdhub/notice/limited":
        raise ProtocolError("当前账号或渠道不具备该活动资格，无法换取活动会话")
    if final_path == "/qwhdhub/notice/provNonsupport":
        raise ProtocolError("当前号码所在省份不支持该活动，无法换取活动会话")
    raise ProtocolError("活动入口未返回会话票据")


def _sms_body(params=None, *, province=None, city=None,
              dev_token=None, device_t=None, login_cookie=None):
    """零抓包短信接口信封；若账号已有 HAR 档案则自动继承。"""
    return _sms_envelope(params, province=province, city=city,
                         dev_token=dev_token, device_t=device_t, login_cookie=login_cookie)


def send_code(phone, params=None, *, province=None, city=None, dev_token=None):
    """发送登录短信；优先复用首次抓包保存的真实设备档案，其次按手机号派生独立设备。

    返回本次实际使用的 params / dev_token，供后续 login 保持一致。
    """
    phone = _phone(phone)
    used = (params if isinstance(params, dict) and params.get("xk")
            else (load_device_profile() or derive_device(phone)[0]))
    url = SMS_BASE + "/uamrandcode/sendMsgLoginNew"
    result = None
    for attempt in range(2):
        body = _sms_body(used, province=province, city=city)
        for key in ("appKey", "baseFrameVersion", "componentID", "componentVersion"):
            body.pop(key, None)
        body["reqBody"] = {"cellNum": phone, "channelId": "1", "pageUrl": "CF00400"}
        body["t"] = ""  # 真实抓包 sendMsgLoginNew 的 t 恒为空串
        headers, encrypted = _signed(url, body, sms=True, params=used)
        response = _request("POST", url, headers, encrypted, sms=True, stage="短信发送")
        result = decrypt_response_body(response.content)
        if str(result.get("retCode")) != "223027" or attempt == 1:
            break
        # 设备短信登录号码数已达上限：换一台全新设备再试一次
        used, _ = derive_device(phone, salt=str(int(time.time() * 1000)) + str(random.randint(1000, 9999)))
    _require_success(result, "短信发送")
    # dev_token 必须沿用本次发码设备自己的，不能回落到内置默认值，否则后续
    # 登录会出现「imei 属于真实设备、devToken 属于内置设备」的错配（retCode=214102）
    dev = dev_token or used.get("dev_token") or DEFAULT_DEV_TOKEN
    out_params = _sms_body(used, province=province, city=city, dev_token=dev)
    out_params["dev_token"] = dev
    return {"ok": True, "retCode": "000000", "status": response.status_code,
            "params": out_params,
            "dev_token": dev}


def login(phone, code, params=None, dev_token=None, *, province=None, city=None):
    """仅凭手机号 + 短信验证码换取全新 app_token（无需抓包）。"""
    phone = _phone(phone)
    code = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ProtocolError("短信验证码应为 6 位数字")
    timestamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(time.time() + 8 * 3600))
    cell = _rsa("leadeon" + phone + timestamp)
    if params is None:
        params = load_device_profile()
        if params:
            dev_token = dev_token or params.get("dev_token") or DEFAULT_DEV_TOKEN
        else:
            params, derived_dev = derive_device(phone)
            dev_token = dev_token or derived_dev
    dev = dev_token or (params or {}).get("dev_token") or DEFAULT_DEV_TOKEN
    imei = (params or {}).get("imei") or DEFAULT_DEVICE_PARAMS["imei"]
    # 只调用真正的短信登录接口 uamthreenetworklogin；uamstatelogin 只是状态探测
    # （正常用户固定返回 220210「非停机用户」），把它当兜底只会多发一次请求并
    # 用 220210 覆盖真实的登录错误。
    url = SMS_BASE + "/uamthreenetworklogin/login"
    body = _sms_body(params, province=province, city=city)
    body["reqBody"] = {"cellNum": cell, "channelId": "1", "devToken": dev, "imei": imei,
                       "pageUrl": "CF00400", "sendSmsFlag": "0", "verifyCode": code}
    body["t"] = ""
    headers, encrypted = _signed(url, body, sms=True, params=params)
    response = _request("POST", url, headers, encrypted, sms=True, stage="短信登录")
    result = decrypt_response_body(response.content)
    _require_success(result, "短信登录")
    token = app_token_from_cookies(response.headers)
    if not token:
        raise ProtocolError("短信登录未返回完整的登录会话")
    try:
        region = native_login_region(result.get("rspBody"))
    except ValueError:
        region = {"province": str(province or body.get("prov") or DEFAULT_PROVINCE),
                  "city": str(city or body.get("city") or DEFAULT_CITY)}
    clean = _sms_body(params, province=province, city=city,
                      dev_token=dev, login_cookie=token)
    clean["dev_token"] = dev
    clean["reqBody"] = {"channelId": "1", "imei": imei,
                        "pageUrl": "CF00400", "sendSmsFlag": "0"}
    return {"ok": True, "app_token": token, "params": clean,
            "login_region": region, "dev_token": dev}
