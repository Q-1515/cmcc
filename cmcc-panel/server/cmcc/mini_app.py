"""Native P03001 resources and independent mini-app YDRZ tickets."""

import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from curl_cffi import requests

from . import protocol
from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, progress_sink, request
from .native_data import CLOUD_TICKET_URL, _query

RESOURCE_URL = ("https://10086.online-cmcc.cn:20010/"
                "cmcc-applet/inside/app/applet/queryAppletInfo")
RESPONSE_KEY_0 = "GS7VelkJl5IT1uwQ"
GUANDAN_APP_ID = "8405952527514361"
LUCKY_WHEEL_APP_ID = "3998516324156551"
AUTH_SOURCES = {
    GUANDAN_APP_ID: ("012031", "1892557759139992"),
    LUCKY_WHEEL_APP_ID: ("028002", ""),
}


def resource_body(value):
    """CMClient.shareInstanceOnline uses the native key-type 0 receive key."""
    try:
        if not isinstance(value, (str, bytes)):
            raise ValueError()
        raw = base64.b64decode(value.strip(), validate=True)
        decrypted = unpad(AES.new(RESPONSE_KEY_0.encode(), AES.MODE_CBC,
                                  protocol.CRYPT["X_TOKEN_IV"].encode()).decrypt(raw), 16)
        result = json.loads(decrypted.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, TypeError, UnicodeError):
        raise ActivityError("小程序资源响应不是有效的原生加密 JSON 对象") from None


def _app_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{16}", value):
        raise ActivityError("小程序 AppId 格式不正确")
    return value


def _entry(app_id, vhost, main_url):
    if vhost != "https://%s.h5app.10086.cn" % app_id:
        raise ActivityError("小程序资源与当前 AppId 不匹配")
    if not isinstance(main_url, str) or not main_url.startswith("/") or main_url.startswith("//"):
        raise ActivityError("小程序主页面地址格式不正确")
    entry = vhost + main_url
    target = urlsplit(entry)
    if (target.scheme != "https" or target.hostname != app_id + ".h5app.10086.cn"
            or target.username or target.password or target.port):
        raise ActivityError("小程序主页面主机不匹配")
    return entry


class MiniAppBridge:
    def __init__(self, app_token, phone, params, *, emit=print, progress=None, session=None):
        self.phone = protocol._phone(phone)
        self.params = protocol._params(params)
        if (not isinstance(app_token, str) or not app_token
                or any(c in app_token for c in "\r\n")):
            raise ActivityError("缺少有效的原生登录会话，请先运行登录换票")
        match = re.search(r"(?:^|;\s*)JSESSIONID=([^;\s]+)", app_token)
        if not match:
            raise ActivityError("原生登录会话缺少 JSESSIONID，请先运行登录换票")
        self.app_token = app_token
        self.session_id = match.group(1)
        self.emit = emit
        self.progress = progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.resources = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.app_token = ""
        self.session_id = ""
        self.phone = ""
        self.params.clear()
        self.resources.clear()
        self.session.close()

    def resource(self, app_id):
        app_id = _app_id(app_id)
        body = protocol._params(self.params)
        body["tel"] = self.phone
        body["t"] = hashlib.md5(self.app_token.encode()).hexdigest()
        version = self.params.get("cv") or re.search(r"ChinaMobile/([\d.]+)", protocol.UA_NATIVE).group(1)
        if not isinstance(version, str) or not re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
            raise ActivityError("当前 App 产品版本格式不正确")
        # Empty resVersion declares that this script has no installed package.
        body["reqBody"] = {"platform": "iOS", "productVersion": version,
                           "resourceParams": [{"resId": app_id, "resVersion": ""}]}
        headers, _ = protocol._signed(RESOURCE_URL, body, session_id=self.session_id)
        encrypted = protocol._encrypt(json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                                      protocol.CRYPT["REQUEST_CRYPT_2"],
                                      protocol.CRYPT["X_TOKEN_IV"]).encode()
        headers.update({"x-qen": "0", "Cookie": self.app_token})
        try:
            response = request(self.session, "POST", RESOURCE_URL, stage="读取官方小程序资源",
                               emit=self.progress, read_only=True, business_write=False,
                               headers=headers, data=encrypted, timeout=25, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("小程序资源查询 HTTP %s" % response.status_code)
        result = resource_body(response.content)
        protocol._require_success(result, "小程序资源查询")
        data = result.get("rspBody")
        rows = data.get("beans") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ActivityError("小程序资源未返回唯一的当前应用")
        row = rows[0]
        if row.get("app_id") != app_id:
            raise ActivityError("小程序资源 AppId 与请求不匹配")
        entry = _entry(app_id, row.get("vhost"), row.get("main_url"))
        version, digest = row.get("version"), row.get("md5")
        if (not isinstance(version, str) or not re.fullmatch(r"\d+(?:\.\d+){1,4}", version)
                or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", digest)):
            raise ActivityError("小程序资源版本或校验值格式不正确")
        result = {"app_id": app_id, "version": version, "md5": digest.lower(), "entry": entry,
                  "name": row.get("name"), "vhost": row["vhost"]}
        self.resources[app_id] = result
        return dict(result)

    def ticket(self, app_id):
        app_id = _app_id(app_id)
        if app_id not in AUTH_SOURCES:
            raise ActivityError("该小程序的官方统一认证参数尚未核实")
        info = self.resources.get(app_id) or self.resource(app_id)
        source, auth_app_id = AUTH_SOURCES[app_id]
        self.progress("[步骤] 换取当前小程序的独立统一认证票据")
        result = _query(CLOUD_TICKET_URL, "小程序统一认证换票", self.app_token,
                        self.phone, self.params,
                        {"sourceid": source, "appId": auth_app_id, "url": info["entry"]})
        token = result.get("token")
        if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
            raise ActivityError("小程序统一认证未返回有效独立票据")
        return token
