"""Authenticate the official cloud app H5 using its evidenced source ticket."""

import base64
import copy
import datetime
import hashlib
import json
import re
import secrets
import string
import time
from urllib.parse import parse_qs, urlsplit

from Crypto.Cipher import DES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, number
from .execution import NetworkFailure, request
from .protocol import UA_WEB

ORIGIN = "https://capp.139.com"
BASE_PATH = "/cloud-trial"
APP_INFO = "/appInfo/appManage/query"
LOGIN = "/user/login/ssoHW"
TASK_INFO = "/cloudDisk/getOneTaskInfo"
TASK_FINISH = "/cloudDisk/openFinish"
# Public capp-app.7d8ed31a.js module 73cd derives the DES key this way.
_KEY_CODES = (232, 170, 156, 136, 164, 210, 108, 144, 96, 172, 236, 96,
              108, 154, 214, 170, 242, 158, 242, 224, 242, 236, 242, 214)
# The explicit mapping avoids relying on an obfuscator's rotating string array.
_KEY_MAP = {"0": "W", "1": "R", "2": "J", "3": "A", "4": "M", "5": "u", "6": "7",
            "7": "S", "8": "b", "9": "x", "Q": "P", "y": "0", "q": "G", "u": "F", "r": "t",
            "e": "f", "a": "Y", "p": "6", "N": "E", "m": "m", "k": "5", "A": "8", "z": "9",
            "h": "p", "V": "q", "I": "o", "F": "a", "X": "h", "d": "l", "l": "C", "G": "2",
            "n": "w", "U": "H", "W": "d", "H": "Q", "f": "L", "C": "O", "x": "4", "E": "i",
            "Z": "e", "w": "c", "v": "3", "L": "g", "i": "N", "P": "I", "O": "1", "T": "B",
            "J": "r", "K": "y", "g": "V", "c": "D", "b": "k", "t": "K", "s": "T", "D": "s",
            "j": "z", "o": "v", "M": "j", "Y": "X", "S": "Z", "R": "n", "B": "U"}
DES_KEY = "".join(_KEY_MAP[chr(code >> 1)] for code in _KEY_CODES).encode()[:8]
HEADER_APP_ID = "12345686"
HEADER_KEY = "QcIQtMartvQdW3ehPPHwH1xfXAoWP8Oq"


def _ticket(value):
    if (not isinstance(value, str) or not value or len(value) > 32768
            or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ActivityError("云应用未返回有效的官方一次性凭据")
    return value


def decrypt(value):
    try:
        raw = base64.b64decode(_ticket(value).replace(" ", "+"), validate=True)
        return unpad(DES.new(DES_KEY, DES.MODE_ECB).decrypt(raw), 8).decode("utf-8")
    except (ValueError, UnicodeError):
        raise ActivityError("云应用账号或应用信息无法按官方协议核验") from None


def app_id_from_url(url):
    target = urlsplit(str(url or ""))
    if (target.scheme != "https" or target.netloc != "capp.139.com" or target.path != "/"
            or target.username or target.password or target.fragment.partition("?")[0] != "/"):
        raise ActivityError("云应用任务入口与已核验的官方页面不一致")
    query = parse_qs(target.query, max_num_fields=80)
    fragment = parse_qs(target.fragment.partition("?")[2], max_num_fields=80)
    if set(query) & set(fragment):
        raise ActivityError("云应用任务入口含有重复参数，未选择替代应用")
    query.update(fragment)
    values = query.get("i", [])
    if len(values) != 1:
        raise ActivityError("云应用任务缺少当前官方应用标识")
    app_id = decrypt(values[0])
    if not re.fullmatch(r"\d{1,12}", app_id) or int(app_id) <= 0:
        raise ActivityError("云应用任务的官方应用标识未核实")
    return app_id


def _headers(token="", unique=False):
    timestamp = int(time.time() * 1000)
    now = datetime.datetime.now()
    random_string = lambda size: "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(size))
    request_id = now.strftime("%Y%m%d%H%M%S") + str(timestamp) + random_string(8)
    encoded = ""
    if token:
        raw = (token + "#" + str(timestamp) + "#" + random_string(6) + "#" + HEADER_APP_ID).encode()
        encoded = token if unique else base64.b64encode(DES.new(DES_KEY, DES.MODE_ECB).encrypt(pad(raw, 8))).decode()
    signature = hashlib.md5((request_id + HEADER_APP_ID + encoded + HEADER_KEY + str(timestamp)).encode()).hexdigest()
    return {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8", "Origin": ORIGIN, "Referer": ORIGIN + "/",
            "requestId": request_id, "appId": HEADER_APP_ID, "token": encoded,
            "timestamp": str(timestamp), "sign": signature, "test_field": token,
            "x-channelSrc": ""}


def _call(session, path, payload, progress, token="", unique=False):
    if path not in (APP_INFO, LOGIN, TASK_INFO, TASK_FINISH):
        raise ActivityError("云应用接口未由官方流程核验")
    stages = {APP_INFO: "查询云应用配置", LOGIN: "登录官方云应用",
              TASK_INFO: "查询云应用浏览任务", TASK_FINISH: "提交云应用真实浏览完成"}
    try:
        response = request(session, "POST", ORIGIN + BASE_PATH + path, json=payload,
                           headers=_headers(token, unique), timeout=20, allow_redirects=False,
                           stage=stages[path], emit=progress, read_only=path in (APP_INFO, TASK_INFO),
                           business_write=path == TASK_FINISH)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    if response.status_code != 200:
        raise ActivityError("云应用接口 HTTP %s" % response.status_code)
    try:
        value = response.json()
    except Exception:
        raise ActivityError("云应用官方响应无法核验") from None
    header = value.get("header", value.get("head")) if isinstance(value, dict) else None
    if not isinstance(header, dict) or str(header.get("status")) != "200":
        code = str(header.get("status")) if isinstance(header, dict) else "unknown"
        code = code if re.fullmatch(r"[A-Za-z0-9_-]{1,24}", code) else "unknown"
        raise ActivityError("云应用官方服务尚未确认成功，状态 " + code)
    if not isinstance(value.get("data"), dict):
        raise ActivityError("云应用官方响应缺少可核验数据")
    return value["data"]


class CappAuthentication:
    def __init__(self, session, user, config, app_id, progress):
        self._session = session
        self._user = copy.deepcopy(user)
        self.config = copy.deepcopy(config)
        self.app_id = app_id
        self._progress = progress
        self._bindings = []
        self.same_account_verified = True

    def __repr__(self):
        return "CappAuthentication(same_account_verified=%r)" % self.same_account_verified

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def signin_task(self, task_token):
        if self._session is None or not self.same_account_verified:
            raise ActivityError("云应用认证会话已释放")
        data = _call(self._session, TASK_INFO, {"taskToken": _ticket(task_token)}, self._progress,
                     token=self._user["token"])
        widget = data.get("data")
        if not isinstance(widget, dict) or str(widget.get("status")) not in ("0", "1", "2"):
            raise ActivityError("云应用浏览任务状态未由官方服务确认")
        if str(widget["status"]) == "0":
            _ticket(widget.get("ctoken"))
        return widget

    def finish_signin(self, completion_token):
        if self._session is None or not self.same_account_verified:
            raise ActivityError("云应用认证会话已释放")
        return _call(self._session, TASK_FINISH, {"token": _ticket(completion_token)},
                     self._progress, token=self._user["token"])

    def bind_browser(self, browser):
        if self._session is None or not self.same_account_verified:
            raise ActivityError("云应用认证会话已释放")
        if any(bound is browser for bound, _ in self._bindings):
            raise ActivityError("云应用浏览器已经绑定认证，未重复注入")
        account = {"token": self._user["token"], "hwToken": self._user.get("hwToken", ""),
                   "account": self._user["account"], "secretPhone": self._user["phone"],
                   "baseUserId": self._user.get("baseUserId", "")}
        base = int(self.config["basePlatform"])
        state = {"basePlatform": base, "tVerStorage" if base == 1 else "cloudVerStorage": account}
        source = ("(()=>{if(location.origin!==" + json.dumps(ORIGIN) + ")return;"
                  "localStorage.setItem('vuex-mcloudGame',JSON.stringify(" + json.dumps(state) + "));})()")
        result = browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": source})
        script_id = result.get("identifier") if isinstance(result, dict) else None
        if not isinstance(script_id, str) or not script_id:
            raise ActivityError("真实云应用认证未正确绑定浏览器")
        self._bindings.append((browser, script_id))
        return {"same_account_verified": True, "origin_scope": ORIGIN, "native_callback_fabricated": False}

    def browse_seconds(self):
        config = self.config.get("marketConfig")
        value = config.get("browseTaskDuration") if isinstance(config, dict) else None
        seconds = number(value or 5, "云应用官方浏览时长")
        if not seconds.is_integer() or not 0 < seconds <= 300:
            raise ActivityError("云应用浏览时长超出已核验范围")
        return int(seconds)

    def close(self):
        for browser, script_id in self._bindings:
            try:
                browser.call("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script_id})
                browser.evaluate("(()=>{if(location.origin===" + json.dumps(ORIGIN) + ")"
                                 "localStorage.removeItem('vuex-mcloudGame');})()")
            except Exception:
                pass
        self._bindings.clear()
        self._user.clear()
        self.config.clear()
        self.same_account_verified = False
        if self._session is not None:
            self._session.close()
            self._session = None


def authenticate_capp(client, url, expected_phone=None, session=None):
    """Use official 001304/001310 source selection; never substitute a cloud JWT."""
    phone = expected_phone or getattr(client, "account_phone", None)
    if not isinstance(phone, str) or not re.fullmatch(r"1[3-9]\d{9}", phone):
        raise ActivityError("云应用任务缺少参考手机号，无法核验当前账号")
    if client.prefix != "/qwhdhub/":
        raise ActivityError("云应用任务需要对应的签到活动会话")
    app_id = app_id_from_url(url)
    isolated = session or requests.Session(impersonate="chrome120", trust_env=False)
    try:
        config = _call(isolated, APP_INFO, {"appId": app_id}, client.progress)
        base = config.get("basePlatform")
        if isinstance(base, bool) or str(base) not in ("0", "1", "2", "3"):
            raise ActivityError("云应用官方配置未返回可核验的平台类型")
        source = "001310" if str(base) == "1" else "001304"
        value = client.call("/qwhdhub/user/getYDRZToken", {"targetSourceId": source}, method="GET")
        ticket = _ticket(value.get("data"))
        user = _call(isolated, LOGIN, {"version": "1.0", "pintype": 13, "token": ticket, "appId": app_id},
                     client.progress)
        _ticket(user.get("token"))
        if not isinstance(user.get("account"), str) or not user["account"] or decrypt(user.get("phone")) != phone:
            raise ActivityError("云应用登录账号与当前任务手机号不一致，停止执行任务")
        return CappAuthentication(isolated, user, config, app_id, client.progress)
    except Exception:
        isolated.close()
        raise
