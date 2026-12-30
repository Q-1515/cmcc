"""The official H5 channel login, distinct from the native x-qen=14 API."""

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .execution import mark_business_write_started
from .protocol import ProtocolError, UA_WEB, _params, _phone, _require_success


GAME_CHANNEL = "zgydlw7vyrm3"
GAME_REDIRECT = "https://mygames.gpcard.cn/game-center.html"
GAME_ENTRY = ("https://h.app.coc.10086.cn/cmcc-app/authorization/authorization.html"
              "?channelId=zgydlw7vyrm3&redirectUri=https%3A%2F%2Fmygames.gpcard.cn%2Fgame-center.html")
BASE = "https://h.app.coc.10086.cn/leadeon-abilityopen-biz/BN/jwt/"
_KEY = b"foorettD7vcBawt3"
_RESPONSE_KEY = b"UVic06tpXgMNiApm"
_IV = b"9791027341711819"
_ENVELOPE_FIELDS = ("cid", "en", "sn", "cv", "st", "sv", "sp", "xk", "ak", "xc", "imei", "nt", "sb")
_METHODS = frozenset(("getChannelInfo", "getAuthInfo", "authorize"))


def _encrypt(value):
    return base64.b64encode(AES.new(_KEY, AES.MODE_CBC, _IV).encrypt(pad(value.encode(), 16))).decode()


def _response(value):
    if not isinstance(value, dict):
        raise ProtocolError("渠道授权响应不是有效对象")
    if value.get("body"):
        try:
            value = json.loads(unpad(AES.new(_RESPONSE_KEY, AES.MODE_CBC, _IV).decrypt(
                base64.b64decode(value["body"], validate=True)), 16))
        except (ValueError, TypeError, UnicodeError):
            raise ProtocolError("渠道授权加密响应格式不正确") from None
    if not isinstance(value, dict):
        raise ProtocolError("渠道授权响应不是有效对象")
    _require_success(value, "H5渠道授权")
    data = value.get("rspBody")
    if not isinstance(data, dict):
        raise ProtocolError("渠道授权响应缺少业务对象")
    return data


class H5ChannelClient:
    """Use a real same-account Cookie for getChannelInfo/getAuthInfo/authorize.

    The official Xx/Vx/bx implementation uses raw t, x-qen=1, and its own AES
    keys.  A native signature, cloud JWT, or fabricated return value cannot
    replace this exchange.
    """

    def __init__(self, app_token, phone, profile, emit=print, session=None):
        self.phone = _phone(phone)
        if not isinstance(app_token, str) or not app_token or re.search(r"[\r\n]", app_token):
            raise ProtocolError("缺少有效的原生登录会话")
        match = re.search(r"(?:^|;\s*)JSESSIONID=([^;\s]+)", app_token)
        if not match:
            raise ProtocolError("原生登录会话缺少 JSESSIONID")
        if not isinstance(profile, dict) or not profile.get("province") or not profile.get("city"):
            raise ProtocolError("H5渠道授权需要当前账号省市设备档案")
        self.params = _params(profile.get("params"))
        self.profile = profile
        self.app_token = app_token
        self.session_id = match.group(1)
        self.emit = emit
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self._own_session = session is None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self._own_session:
            self.session.close()

    def _query(self, method, payload):
        if method not in _METHODS:
            raise ProtocolError("未核验的 H5 渠道接口")
        body = {key: self.params.get(key, "") for key in _ENVELOPE_FIELDS}
        body.update(t=self.app_token, prov=self.profile["province"], city=self.profile["city"],
                    tel=self.phone, reqBody=payload)
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        path = urlsplit(BASE + method).path
        timestamp = str(int(time.time() * 1000))
        nonce = str(secrets.randbelow(10**8)).zfill(8)
        x_token = _encrypt(body["xk"] + "_" + path + "_" + timestamp + "_" + nonce)
        headers = {"Accept": "application/json", "Content-Type": "application/json; charset=utf-8",
                   "x-qen": "1", "x-time": timestamp, "x-nonce": nonce, "x-token": x_token,
                   "x-sign": hashlib.md5((x_token + "_" + timestamp + "_" + nonce + "_" + self.session_id).encode()).hexdigest(),
                   "TRACE": body["xk"] + "_" + path + "_" + timestamp + "_" + secrets.token_hex(10),
                   "Cookie": self.app_token, "Origin": "https://h.app.coc.10086.cn",
                   "Referer": GAME_ENTRY, "User-Agent": UA_WEB}
        if method == "authorize":
            mark_business_write_started(self.emit)
        try:
            response = self.session.post(BASE + method + "?" + self.app_token, headers=headers,
                                         data=_encrypt(raw), timeout=25, allow_redirects=False)
            if response.status_code != 200:
                raise ProtocolError("H5渠道授权 HTTP %s" % response.status_code)
            value = response.json()
        except ProtocolError:
            raise
        except Exception:
            raise ProtocolError("H5渠道授权未取得有效响应") from None
        return _response(value)

    def channel_info(self):
        data = self._query("getChannelInfo", {"channelId": GAME_CHANNEL, "i18n": "zh-CN"})
        if data.get("channelId") != GAME_CHANNEL or str(data.get("redirectUri", "")).split("#", 1)[0] != GAME_REDIRECT:
            raise ProtocolError("小游戏精选渠道或回跳地址与官方入口不匹配")
        return data

    def authorization(self):
        data = self._query("getAuthInfo", {"cellNum": self.phone, "channelId": GAME_CHANNEL})
        if str(data.get("authFlag")) not in ("0", "1"):
            raise ProtocolError("小游戏精选授权状态缺失或未知")
        return data

    def session_jwt(self, allow_authorization=False):
        self.channel_info()
        current = self.authorization()
        if str(current["authFlag"]) == "0":
            if not allow_authorization:
                raise ProtocolError("小游戏精选尚未授权手机号绑定")
            # This performs the actual official grant.  No SDK consent or
            # task-completion callback is synthesized.
            self._query("authorize", {"cellNum": self.phone, "authFlag": "1", "channelId": GAME_CHANNEL})
            current = self.authorization()
            if str(current["authFlag"]) != "1":
                raise ProtocolError("小游戏精选授权未被服务端确认")
        token = current.get("jwt")
        if not isinstance(token, str) or not token or len(token) > 8192 or re.search(r"[\s\x00-\x1f\x7f]", token):
            raise ProtocolError("小游戏精选授权未返回有效 JWT")
        return token
