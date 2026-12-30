"""Read the App's current ClientAI home recommendations from official servers.

The native SDK initializes with getSwitchAndInitList, then reads the exact
hotProduct version returned by that request. The result contains advertised
products and launch URLs; it does not establish completion of an activity.
"""

import base64
import copy
import gzip
import io
import json
import re
import zlib
from dataclasses import dataclass
from typing import Any, Dict, List

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from . import protocol
from .activities import ActivityError
from .execution import NetworkFailure, request


INIT_URL = "https://h.app.coc.10086.cn/ngpsie/psieappaiddsdkserver/merger/getSwitchAndInitList"
HOT_PRODUCT_BASE = "https://qwhdcdn.cmcc-cs.cn/ngpsie/psieappaiddsdkserver/hot-product/"
SDK_VERSION = "1.3.4.26091801"
# CMCAISecretKey release getters, independently decoded from the supplied App.
_REQUEST_KEY = b"foorettD7vcBawt3"
_RESPONSE_KEY = b"UVic06tpXgMNiApm"
_IV = b"9791027341711819"
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_PRODUCTS = 10000


@dataclass
class ClientAIDiscoveryResult:
    products: List[Dict[str, Any]]
    hot_product_version: str
    source_url: str
    province: str
    city: str
    app_version: str


def _text(value, label, maximum=160):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(character) < 32 or ord(character) == 127 for character in value)):
        raise ActivityError("原生首页推荐缺少有效的" + label)
    return value


def _region(value, label):
    if isinstance(value, bool) or not re.fullmatch(r"\d{1,8}", str(value or "")):
        raise ActivityError("原生首页推荐缺少当前账号的真实" + label)
    return str(value)


def _version(value, label):
    value = _text(value, label, 32)
    if not re.fullmatch(r"\d+(?:\.\d+){0,5}", value):
        raise ActivityError("原生首页推荐的" + label + "格式不正确")
    return value


def _encrypt(value):
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    return base64.b64encode(AES.new(_REQUEST_KEY, AES.MODE_CBC, _IV).encrypt(pad(raw, 16))).decode()


def _decode(value):
    """The native response decrypts AES, then optionally decompresses gzip."""
    try:
        if not isinstance(value, str) or not value or len(value) > MAX_RESPONSE_BYTES:
            raise ValueError()
        encrypted = base64.b64decode(value, validate=True)
        if not encrypted or len(encrypted) % 16:
            raise ValueError()
        raw = unpad(AES.new(_RESPONSE_KEY, AES.MODE_CBC, _IV).decrypt(encrypted), 16)
        if raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(MAX_JSON_BYTES + 1)
        if not raw or len(raw) > MAX_JSON_BYTES:
            raise ValueError()
        return json.loads(raw)
    except (ValueError, TypeError, UnicodeError, OSError, EOFError, zlib.error):
        raise ActivityError("原生首页推荐响应未通过官方加密和清单格式核验") from None


class ClientAIDiscoveryClient:
    def __init__(self, app_token, phone, params, *, profile=None, emit=print, session=None):
        try:
            self.phone = protocol._phone(phone)
            params = protocol._params(params)
        except protocol.ProtocolError as error:
            raise ActivityError(str(error)) from None
        if (not isinstance(app_token, str) or any(ord(char) < 32 or ord(char) == 127 for char in app_token)
                or not re.search(r"(?:^|;\s*)JSESSIONID=[^;\s]+", app_token)):
            raise ActivityError("原生首页推荐尚未取得当前账号的原生登录会话")
        if params.get("tel") != self.phone:
            raise ActivityError("原生首页推荐设备档案与当前选定账号不一致")
        if isinstance(params.get("st"), bool) or str(params.get("st")) != "2":
            raise ActivityError("原生首页推荐尚未核验此设备平台的 ClientAI 协议")
        self.province = _region(params.get("prov"), "省份")
        self.city = _region(params.get("city"), "城市")
        self.app_version = _version(params.get("cv"), "App 版本")
        os_version = _version(params.get("sv"), "系统版本")
        model = _text(params.get("sn"), "设备型号")
        xk = _text(params.get("xk"), "设备登录凭据", 512)
        profile = {} if profile is None else profile
        if not isinstance(profile, dict):
            raise ActivityError("原生首页推荐账号档案格式不正确")
        for field in ("phone", "tel", "mobile"):
            if profile.get(field) not in (None, "", self.phone):
                raise ActivityError("原生首页推荐账号档案与当前选定账号不一致")
        stored = profile.get("params", {})
        region = profile.get("login_region", {})
        if not isinstance(stored, dict) or not isinstance(region, dict):
            raise ActivityError("原生首页推荐设备或登录地区档案格式不正确")
        for field in ("tel", "xk", "st", "sn", "sv", "cv", "prov", "city", "equipmentName"):
            if field in stored and str(stored[field]) != str(params.get(field)):
                raise ActivityError("原生首页推荐设备参数与当前账号保存的档案不一致")
        for current, values in ((self.province, (region.get("province_code"), profile.get("province"))),
                                (self.city, (region.get("city_code"), profile.get("city")))):
            if any(value not in (None, "") and str(value) != current for value in values):
                raise ActivityError("原生首页推荐登录地区与当前设备档案不一致")
        self.equipment = {"equipmentModel": model, "appVersion": self.app_version,
                          "osVersion": os_version, "sdkVersion": SDK_VERSION, "osType": "2",
                          "mobile": self.phone, "xkCode": xk, "provinceCode": self.province}
        # UIDevice.name is unavailable in ordinary HAR profiles. Preserve that
        # absence instead of inventing a device name. The verified API accepts it.
        if params.get("equipmentName") is not None:
            self.equipment["equipmentName"] = _text(params["equipmentName"], "设备名称")
        self.emit, self.session = emit, session
        self.owns_session = session is None

    def __enter__(self):
        if self.session is None:
            self.session = requests.Session(trust_env=False)
        return self

    def __exit__(self, *_):
        if self.owns_session and self.session is not None:
            self.session.close()

    def _isolate_session(self):
        if self.session is None:
            raise ActivityError("原生首页推荐尚未打开独立网络会话")
        headers = getattr(self.session, "headers", {}) or {}
        if (not callable(getattr(headers, "items", None)) or getattr(self.session, "auth", None)
                or any(value and re.search(r"(?i)cookie|authorization|token|^trace$|^x-sign$", str(key))
                       for key, value in headers.items())):
            raise ActivityError("原生首页推荐需要独立的无登录头网络会话")
        cookies = getattr(self.session, "cookies", None)
        if cookies:
            if not self.owns_session:
                raise ActivityError("原生首页推荐需要独立的无 Cookie 网络会话")
            cookies.clear()

    def _read(self, method, url, payload, stage):
        catalog = re.escape(HOT_PRODUCT_BASE + "%s_%s/%s/1/" % (
            self.province, self.city, self.app_version)) + r"\d{1,30}gzip/list\.json"
        if not ((method == "POST" and url == INIT_URL)
                or (method == "GET" and isinstance(url, str) and re.fullmatch(catalog, url))):
            raise ActivityError("原生首页推荐请求地址尚未核验")
        self._isolate_session()
        headers = {"body-type": "1", "content-type": "application/json", "v": "2",
                   "equipmentInformation": _encrypt(self.equipment),
                   "User-Agent": "ChinaMobile/%s (iPhone; iOS %s; Scale/3.00)" %
                                 (self.app_version, self.equipment["osVersion"])}
        options = {"headers": headers, "timeout": 25, "allow_redirects": False}
        if method == "POST":
            options["data"] = _encrypt(payload)
        try:
            response = request(self.session, method, url, stage=stage, emit=self.emit,
                               read_only=True, business_write=False, **options)
        except NetworkFailure as error:
            raise ActivityError(str(error)) from None
        try:
            if getattr(response, "status_code", 0) != 200:
                raise ActivityError("%s HTTP %s" % (stage, getattr(response, "status_code", 0)))
            if len(getattr(response, "content", b"")) > MAX_RESPONSE_BYTES:
                raise ActivityError("原生首页推荐响应超过清单大小限制")
            try:
                outer = response.json()
            except (ValueError, TypeError):
                raise ActivityError("原生首页推荐未返回有效的官方响应") from None
            if not isinstance(outer, dict) or outer.get("code") != "000000":
                code = outer.get("code") if isinstance(outer, dict) else None
                code = str(code) if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(code or "")) else "未知"
                raise ActivityError("%s未成功（代码 %s）" % (stage, code))
            return _decode(outer.get("data"))
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    def _products(self, rows):
        if not isinstance(rows, list) or not rows or len(rows) > MAX_PRODUCTS:
            raise ActivityError("原生首页推荐清单缺失或为空，活动入口尚未核验")
        for row in rows:
            if not isinstance(row, dict):
                raise ActivityError("原生首页推荐产品清单格式不正确")
            _text(row.get("productName"), "产品名称", 400)
            if not re.fullmatch(r"P\d{6,24}", str(row.get("pcode", ""))):
                raise ActivityError("原生首页推荐产品缺少真实渠道标识")
            product_id = row.get("productId")
            if (isinstance(product_id, bool) or not isinstance(product_id, (str, int))
                    or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", str(product_id))):
                raise ActivityError("原生首页推荐产品缺少真实产品标识")
            if (str(row.get("province", "")) != self.province
                    or row.get("city") not in ("", self.city)):
                raise ActivityError("原生首页推荐产品清单与当前账号地区不一致")
            for field in ("phone", "mobile", "tel", "cellNum", "phoneNumber"):
                if field in row and row[field] not in (None, "", self.phone):
                    raise ActivityError("原生首页推荐响应与当前选定账号不一致")
        return copy.deepcopy(rows)

    def discover(self):
        initial = self._read("POST", INIT_URL, {"provinceId": self.province, "type": "ios",
                                               "version": self.app_version}, "查询原生首页推荐最新配置")
        info = initial.get("initInfo") if isinstance(initial, dict) else None
        switch = initial.get("switchInfo") if isinstance(initial, dict) else None
        if (not isinstance(info, dict) or not isinstance(switch, dict)
                or switch.get("switchFlag") is not True):
            raise ActivityError("原生首页推荐未下发有效的启用配置和最新清单版本")
        version = info.get("hotProduct")
        if not isinstance(version, str) or not re.fullmatch(r"\d{1,30}", version):
            raise ActivityError("原生首页推荐未下发有效的 hotProduct 最新版本")
        source = HOT_PRODUCT_BASE + "%s_%s/%s/1/%sgzip/list.json" % (
            self.province, self.city, self.app_version, version)
        rows = self._products(self._read("GET", source, None, "读取原生首页推荐当前版本清单"))
        self.emit("[发现] 原生首页当前版本推荐产品 %s 项" % len(rows))
        return ClientAIDiscoveryResult(rows, version, source, self.province, self.city, self.app_version)


def discover_client_ai_products(app_token, phone, params, *, profile=None, emit=print, session=None):
    with ClientAIDiscoveryClient(app_token, phone, params, profile=profile, emit=emit, session=session) as client:
        return client.discover()
