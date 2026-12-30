"""中国移动权益超市 / 爱购 H5 网页会话登录与免密续期（不建立 App 原生登录会话，不顶号）。

官方 H5 前端同源协议：
  1) 发短信：POST /coc3/gr/login/ssoRights/sendInternetSmsWithSignByRSA
     body  {p1: RSA(revB64(phone)), p2: md5(revB64(phone)+SALT1+RSA? 实际 md5(t+SALT1+p1)), businessType}
     headers {timestamp, randomStr, signature: md5(str(timestamp)+SALT2+randomStr)}
  2) 短信登录：POST /coc3/gr/login/ssoRights/userLoginV2  ticketType=7
     返回 data.token（即 H5 biz_token，请求头 phone/token）、data.refreshToken、过期时间等。
     该会话只属于网页/H5 通道，与手机中国移动 App 的原生登录会话互不挤占。
  3) 无感续期：POST /coc3/gr/login/ssoRights/renewLogin
     body {token: AES_Zero(token), refreshToken: AES_Zero(refreshToken)}，延长同一 token 有效期。
  4) 兜底换票：POST /coc3/gr/login/ssoRights/userLoginV2  ticketType=11（用已有 app_token 换 biz_token，纯 SSO 不顶号）。
"""

import base64
import datetime
import hashlib
import http.cookiejar
import json
import logging
import random
import time
import urllib.request
import uuid
from pathlib import Path

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA

logger = logging.getLogger(__name__)

BASE = "https://dev.coc.10086.cn"
SEND_SMS_URL = BASE + "/coc3/gr/login/ssoRights/sendInternetSmsWithSignByRSA"
LOGIN_URL = BASE + "/coc3/gr/login/ssoRights/userLoginV2"
RENEW_URL = BASE + "/coc3/gr/login/ssoRights/renewLogin"
REFERER = (BASE + "/coc3/canvas/rightsmarket-h5-canvas/online/zzcj3"
           "?channelId=P00000050508")
PAGE_URL = REFERER
LOG_PATH = Path("/opt/cmcc-panel/data/logs/sms.log")

# 官方 H5 前端内置公钥与盐值（来自公开页面 JS）
SMS_RSA_PUB = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCmkt6XMYlmYIHn8aH5Dny3rlPV4oC3+GcvKYK7rBVGPKc"
    "HLJ7obH94qIhV0RWzGEdYkI0C5z9nc2jFNKudYYcTF2RHCybkXCstg+Jd7MfdWBTyVoMI7s5JKIVqBXXfq"
    "cu0/TjwPRYx5UTy2MmVzbN1dmK1Zp5WEIYtUPfse7tr4wIDAQAB"
)
SALT_1 = "AizkkwOAWRVihbCs"
SALT_2 = "74yrUGGCWjvggMjtgSzQN0qVOJtwJUFt"
AES_ZERO_KEY = b"1de23e756aaf3cc2"

UA_WEB = ("Mozilla/5.0 (Linux; Android 13; PGEM10) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36")


class H5AuthError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def now_cst_iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")


def _md5_hex(text):
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


def _b64_rev(text):
    """官方 JS：Base64.encode(str).split('').reverse().join('')"""
    b64 = base64.b64encode(str(text).encode("utf-8")).decode("ascii")
    return b64[::-1]


def _rsa_b64(text):
    key = RSA.import_key(base64.b64decode(SMS_RSA_PUB))
    cipher = PKCS1_v1_5.new(key)
    return base64.b64encode(cipher.encrypt(str(text).encode("utf-8"))).decode("ascii")


def _aes_zero_encrypt(text):
    raw = str(text).encode("utf-8")
    raw += b"\x00" * ((-len(raw)) % 16)
    ct = AES.new(AES_ZERO_KEY, AES.MODE_CBC, iv=AES_ZERO_KEY).encrypt(raw)
    return base64.b64encode(ct).decode("ascii")


def _post_json(url, body, extra_headers=None, cookie="", timeout=25):
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "User-Agent": UA_WEB,
        "Origin": BASE,
        "Referer": REFERER,
        "Accept": "application/json, text/plain, */*",
    }
    if cookie:
        headers["Cookie"] = cookie
    if extra_headers:
        for k, v in extra_headers.items():
            headers[k] = str(v)
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            set_cookies = resp.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "ignore") if exc.fp else ""
        try:
            data = json.loads(raw)
        except Exception:
            raise H5AuthError(f"H5 接口 HTTP {exc.code}") from None
        return data, []
    try:
        data = json.loads(raw)
    except Exception:
        raise H5AuthError("H5 接口返回非 JSON：" + raw[:120])
    return data, set_cookies


def _resp_msg(data):
    return str(data.get("message") or data.get("msg") or "")


def _log(tag, payload):
    """把 10086 原始响应落盘，便于事后定位失败原因。"""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s %s\n" % (now_cst_iso(), tag,
                     json.dumps(payload, ensure_ascii=False)[:1500]))
    except Exception:
        pass


def prime_session():
    """先 GET 官方 H5 页面，取回 gdp_session_id 等 Cookie。

    官方网页端登录是在浏览器里完成的，发码与校验登录共用同一套匿名会话 Cookie；
    服务端直连时先访问一次页面拿到同样的 Cookie，可避免验证码校验失败。
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    req = urllib.request.Request(PAGE_URL, headers={
        "User-Agent": UA_WEB,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    try:
        with opener.open(req, timeout=25) as resp:
            resp.read(4096)
    except Exception as exc:
        _log("prime_session_error", {"error": str(exc)})
        return ""
    cookie = "; ".join("%s=%s" % (c.name, c.value) for c in jar)
    _log("prime_session", {"count": len(jar), "cookie": cookie[:400]})
    return cookie


def send_h5_sms(phone, cookie="", business_type="NEW_RIGHTS_PORTAL"):
    """向手机号发送 H5 网页登录验证码（不触发 App 原生登录）。成功返回 True。"""
    phone = str(phone or "").strip()
    if not (phone.isdigit() and len(phone) == 11):
        raise H5AuthError("手机号格式不正确")
    p1 = _rsa_b64(phone)
    body = {
        "p1": p1,
        "p2": _md5_hex(phone + SALT_1 + p1),
        "businessType": business_type,
    }
    ts = int(time.time() * 1000)
    rand = uuid.uuid4().hex[:10]
    sig = _md5_hex(f"{ts}{SALT_2}{rand}")
    data, _ = _post_json(SEND_SMS_URL, body, {"timestamp": ts, "randomStr": rand, "signature": sig}, cookie=cookie)
    code = data.get("code")
    _log("send_sms", {"phone_tail": str(phone)[-4:], "biz": business_type,
                     "cookie_len": len(cookie or ""), "resp": data})
    if code in (0, "0", "200", 200) or data.get("resultCode") in (0, "0"):
        return True
    raise H5AuthError(_resp_msg(data) or "H5 验证码发送失败", code=code)


def login_h5_sms(phone, code, cookie=""):
    """H5 网页短信登录（ticketType=7）。返回 {token, refreshToken, provinceCode, cityCode, ...}。"""
    phone = str(phone or "").strip()
    code = str(code or "").strip()
    if not code.isdigit():
        raise H5AuthError("短信验证码格式不正确")
    rev_m = _b64_rev(phone)
    rev_c = _b64_rev(code)
    body = {
        "ticket": "MOBILE",
        "ticketType": 7,
        "businessType": "RIGHTS_MARKET",
        "wxoaType": "",
        "m1": _rsa_b64(rev_m),
        "m2": _md5_hex(phone + SALT_1 + rev_m),
        "s1": _rsa_b64(rev_c),
        "s2": _md5_hex(code + SALT_1 + rev_c),
        "from": "",
    }
    data, set_cookies = _post_json(LOGIN_URL, body, cookie=cookie)
    _log("login_sms", {"phone_tail": str(phone)[-4:], "code_len": len(code),
                       "cookie_len": len(cookie or ""), "resp": data})
    if data.get("code") not in (0, "0"):
        raise H5AuthError(_resp_msg(data) or "H5 短信登录失败", code=data.get("code"))
    payload = data.get("data") or {}
    if not payload.get("token"):
        raise H5AuthError("H5 登录成功但未返回网页票据")
    payload["_cookies"] = set_cookies
    return payload


def renew_h5_token(biz_token, refresh_token, cookie=""):
    """用 refreshToken 无感延长 H5 网页票据有效期。返回 {expire, times, biz_token}。"""
    body = {"token": _aes_zero_encrypt(biz_token), "refreshToken": _aes_zero_encrypt(refresh_token)}
    data, _ = _post_json(RENEW_URL, body, cookie=cookie)
    if data.get("code") not in (0, "0"):
        raise H5AuthError(_resp_msg(data) or "H5 票据续期失败", code=data.get("code"))
    payload = data.get("data") or {}
    return {"biz_token": biz_token, "expire": payload.get("expire"), "times": payload.get("times")}


def exchange_biz_by_app_token(app_token, cookie=""):
    """用已有原生票据纯 SSO 换 H5 网页票（ticketType=11，只换票不重登 App）。"""
    if not app_token:
        return None
    body = {
        "ticket": app_token, "ticketType": 11, "businessType": "RIGHTS_MARKET",
        "wxoaType": "", "m1": "", "m2": "", "s1": "", "s2": "", "from": "", "jsid": app_token,
    }
    data, set_cookies = _post_json(LOGIN_URL, body, cookie=cookie)
    if data.get("code") not in (0, "0") or not (data.get("data") or {}).get("token"):
        return None
    payload = data["data"]
    payload["_cookies"] = set_cookies
    return payload


def extract_cookie_kv(set_cookies, key):
    for line in set_cookies or []:
        first = line.split(";", 1)[0]
        if "=" in first:
            k, v = first.split("=", 1)
            if k.strip() == key and v.strip():
                return v.strip()
    return ""
