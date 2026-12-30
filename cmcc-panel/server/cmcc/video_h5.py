"""Authenticate the official video H5 with genuine, account-checked credentials."""

import base64
import copy
import json
import re

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, number
from .execution import NetworkFailure, request
from .protocol import UA_WEB


VIDEO_ORIGIN = "https://v.cmcc-cs.cn"
VIDEO_AUTH = "/cmlive/api/user/auth/cmpassLoginByCmToken"
VIDEO_USER = "/cmlive/api/user/auth/getCurrentUserInfoNew"
AUTHOR_INFO = "/cmlive/api/user/author/queryAuthorInfo"
AUTHOR_TASK = "/cmlive/api/advert/lottery/getFollowAuthorTask"
AUTHOR_FOLLOW = "/cmlive/api/user/customer/following"
AUTHOR_FINISH = "/cmlive/api/advert/lottery/followAuthorTaskFinish"
AUTHOR_PAGE = "/cmlive/live/authorPage"
SIGNIN_INFO = "/cmlive/api/advert/signIn/getOneTaskInfo"
SIGNIN_FINISH = "/cmlive/api/advert/signIn/openFinish"

# The public index.f447e86a.js dda7 module uses these values for user.phone.
# They are frontend protocol constants, not account or login credentials.
PHONE_KEY = b"1234123412ABCDEF"
PHONE_IV = b"ABCDEF1234123412"


def decrypt_video_phone(value):
    """Decrypt only the phone needed for account matching, not other user fields."""
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ActivityError("视频服务未返回可核验的账号信息")
    try:
        encrypted = base64.b64decode(value, validate=True)
        plain = unpad(AES.new(PHONE_KEY, AES.MODE_CBC, PHONE_IV).decrypt(encrypted), 16).decode("utf-8")
    except (ValueError, UnicodeError):
        raise ActivityError("视频服务账号信息无法按官方协议核验") from None
    if not re.fullmatch(r"1[3-9]\d{9}", plain):
        raise ActivityError("视频服务账号信息无法按官方协议核验")
    return plain


class VideoAuthentication:
    """Hold a short-lived isolated video session; do not serialize its secrets."""

    def __init__(self, session, headers, user, progress):
        self._session = session
        self._headers = headers
        self._user_info = copy.deepcopy(user)
        self._progress = progress
        self._bindings = []
        self.same_account_verified = True

    def __repr__(self):
        return "VideoAuthentication(same_account_verified=%r)" % self.same_account_verified

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _check_active(self):
        if not self.same_account_verified or not self._headers.get("Authorization") or self._session is None:
            raise ActivityError("视频服务的独立认证会话已释放")

    def bind_browser(self, browser):
        """Use the official cache format, only on the video origin, before H5 init."""
        self._check_active()
        if any(bound is browser for bound, _ in self._bindings):
            raise ActivityError("视频浏览器已绑定真实认证，停止重复注入")
        version = browser.call("Browser.getVersion")
        user_agent = version.get("userAgent") if isinstance(version, dict) else None
        if (not isinstance(user_agent, str) or "Chrome/" not in user_agent
                or "leadeon" in user_agent.lower() or re.search(r"[\x00-\x1f\x7f]", user_agent)):
            raise ActivityError("无法核实视频浏览器的真实 Chrome 环境")
        # The browser has no native newSdkInterface. Its real Chrome UA lets
        # the official H5 choose its supported web route, using actual login.
        browser.call("Network.setUserAgentOverride", {"userAgent": user_agent})
        values = json.dumps({"cmlive-token": self._headers["Authorization"],
                             "cmlive-userinfo-new": self._user_info,
                             "cmlive-guest-status": False}, ensure_ascii=True, separators=(",", ":"))
        # Official cache.setStorage stores this JSON string directly in Uni H5.
        # A short TTL bounds the browser copy; the temporary profile is removed.
        source = ("(()=>{if(location.origin!==" + json.dumps(VIDEO_ORIGIN) + ")return;"
                  "const values=" + values + ";const expiry=Math.round(Date.now()/1000)+600;"
                  "for(const [key,value] of Object.entries(values))"
                  "localStorage.setItem(key,JSON.stringify({time:expiry,value}));})()")
        result = browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": source})
        script_id = result.get("identifier") if isinstance(result, dict) else None
        if not isinstance(script_id, str) or not script_id:
            raise ActivityError("视频浏览器的真实登录态未正确绑定")
        self._bindings.append((browser, script_id))
        return {"same_account_verified": True, "account_match": "exact_phone",
                "origin_scope": VIDEO_ORIGIN, "native_login_callback_fabricated": False,
                "browser_environment": "actual_chrome"}

    def query_author(self, author_id):
        self._check_active()
        if isinstance(author_id, bool) or not re.fullmatch(r"\d{1,12}", str(author_id or "")):
            raise ActivityError("官方作者页面尚未返回有效作者")
        data = _video_call(self._session, self._headers, "POST", AUTHOR_INFO,
                           "复查官方作者关注状态", self._progress, {"authorId": int(author_id)},
                           read_only=True)
        user = data.get("object")
        if (not isinstance(user, dict) or str(user.get("authorId")) != str(author_id)
                or str(user.get("isFollower")) not in ("0", "1")):
            raise ActivityError("官方作者关注状态未核实")
        return user

    def signin_task(self, task_token):
        """Read the official mark-task widget with this verified video account."""
        self._check_active()
        _task_ticket(task_token)
        value = _video_call(self._session, self._headers, "POST", SIGNIN_INFO,
                            "查询视频观看任务", self._progress, {"taskToken": task_token},
                            read_only=True)
        outer = value.get("object")
        data = outer.get("data") if isinstance(outer, dict) else None
        if not isinstance(data, dict) or str(data.get("status")) not in ("0", "1", "2"):
            raise ActivityError("视频观看任务状态未由官方服务确认")
        if str(data["status"]) == "0":
            seconds = number(data.get("scanTime"), "官方视频观看时长")
            if not seconds.is_integer() or seconds > 300:
                raise ActivityError("官方视频观看时长超出已核验范围")
            _task_ticket(data.get("cToken"))
        return data

    def finish_signin(self, completion_token):
        """Submit the server-issued token once, after the required API timer."""
        self._check_active()
        _task_ticket(completion_token)
        value = _video_call(self._session, self._headers, "POST", SIGNIN_FINISH,
                            "提交真实视频观看完成", self._progress, {"cToken": completion_token},
                            business_write=True)
        outer = value.get("object")
        if not isinstance(outer, dict) or not isinstance(outer.get("data"), dict):
            raise ActivityError("视频观看完成响应未由官方服务确认")
        return outer["data"]

    def author_task(self, task_token):
        self._check_active()
        value = _video_call(self._session, self._headers, "GET", AUTHOR_TASK,
                            "查询视频日作者关注任务", self._progress,
                            {"token": _task_ticket(task_token)}, read_only=True)
        outer = value.get("object")
        data = outer.get("data") if isinstance(outer, dict) else None
        if not isinstance(data, dict) or str(data.get("status")) not in ("0", "1", "3"):
            raise ActivityError("视频日作者任务未返回可核验状态")
        if str(data.get("status")) == "1":
            _task_ticket(data.get("cToken"))
        return data

    def follow_author(self, author_id):
        self._check_active()
        current = self.query_author(author_id)
        if str(current.get("isFollower")) == "1":
            return False
        value = _video_call(self._session, self._headers, "POST", AUTHOR_FOLLOW,
                            "执行官方作者关注API", self._progress,
                            {"authorId": int(author_id), "status": 1}, business_write=True)
        if value.get("object") is not True:
            raise ActivityError("作者关注API未返回成功回执")
        return True

    def finish_author_task(self, completion_token):
        self._check_active()
        value = _video_call(self._session, self._headers, "GET", AUTHOR_FINISH,
                            "提交视频日作者任务完成", self._progress,
                            {"token": _task_ticket(completion_token)}, business_write=True)
        if not value.get("object"):
            raise ActivityError("视频日作者任务API未返回成功回执")
        return True

    def close(self):
        for browser, script_id in self._bindings:
            try:
                browser.call("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script_id})
                browser.evaluate("(()=>{if(location.origin===" + json.dumps(VIDEO_ORIGIN) + ")"
                                 "['cmlive-token','cmlive-userinfo-new','cmlive-guest-status']"
                                 ".forEach(key=>localStorage.removeItem(key));})()")
            except Exception:
                # Its owner may already have closed the temporary browser.
                pass
        self._bindings.clear()
        self._headers.clear()
        self._user_info.clear()
        self.same_account_verified = False
        if self._session is not None:
            self._session.close()
            self._session = None


def _task_ticket(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 32768
            or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ActivityError("官方视频观看任务未返回可核验的一次性凭据")
    return value


def _video_call(session, headers, method, path, stage, progress, payload=None, read_only=False,
                business_write=False):
    if path not in (VIDEO_AUTH, VIDEO_USER, AUTHOR_INFO, AUTHOR_TASK, AUTHOR_FOLLOW,
                    AUTHOR_FINISH, SIGNIN_INFO, SIGNIN_FINISH):
        raise ActivityError("视频服务接口尚未由官方流程核验")
    if business_write != (path in (SIGNIN_FINISH, AUTHOR_FOLLOW, AUTHOR_FINISH)):
        raise ActivityError("视频服务接口写入范围与官方协议不一致")
    options = {"headers": headers, "timeout": 20, "allow_redirects": False}
    if method == "POST":
        options["json"] = {} if payload is None else payload
    elif method == "GET":
        if payload is not None:
            options["params"] = payload
    else:
        raise ActivityError("视频服务请求方法不支持")
    try:
        response = request(session, method, VIDEO_ORIGIN + path, stage=stage, emit=progress,
                           read_only=read_only, business_write=business_write, **options)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    if response.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise ActivityError("视频登录失效或无权限，停止执行任务")
    if response.status_code != 200:
        raise ActivityError("视频服务接口 HTTP %s" % response.status_code)
    try:
        value = response.json()
    except Exception:
        raise ActivityError("视频服务响应无法核验") from None
    if not isinstance(value, dict) or str(value.get("rtnCode")) != "0":
        raise ActivityError("视频登录或账号状态未由服务端确认")
    return value


def authenticate_video(client, expected_phone=None, session=None):
    """Exchange source 017027 once and verify the exact account before any task."""
    expected_phone = expected_phone or getattr(client, "account_phone", None)
    if not isinstance(expected_phone, str) or not re.fullmatch(r"1[3-9]\d{9}", expected_phone):
        raise ActivityError("视频任务缺少参考手机号，无法核验是否为同一账号")
    if client.prefix != "/qwhdhub/":
        raise ActivityError("视频任务需要对应的独立 QWHD 活动会话")
    value = client.call("/qwhdhub/user/getYDRZToken", {"targetSourceId": "017027"}, method="GET")
    token = value.get("data")
    if (not isinstance(token, str) or not token.strip() or len(token) > 32768
            or re.search(r"[\x00-\x1f\x7f]", token)):
        raise ActivityError("视频任务的官方一点登录授权未返回")
    isolated = session or requests.Session(impersonate="chrome120", trust_env=False)
    headers = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
               "Content-Type": "application/json", "Origin": VIDEO_ORIGIN,
               "Referer": VIDEO_ORIGIN + AUTHOR_PAGE + "?cmliveChannelId=1&channelId=1&activityCode=gzzz",
               "X-Requested-With": "XMLHttpRequest"}
    try:
        value = _video_call(isolated, headers, "POST", VIDEO_AUTH, "登录官方视频服务",
                            client.progress, {"cmpassToken": token})
        authorization = value.get("object")
        if (not isinstance(authorization, str) or not authorization.strip() or len(authorization) > 32768
                or re.search(r"[\x00-\x1f\x7f]", authorization)):
            raise ActivityError("视频服务未返回真实登录态")
        headers["Authorization"] = authorization
        value = _video_call(isolated, headers, "GET", VIDEO_USER, "核验视频登录账号",
                            client.progress, read_only=True)
        user = value.get("object")
        if not isinstance(user, dict) or decrypt_video_phone(user.get("phone")) != expected_phone:
            raise ActivityError("视频服务登录账号与当前任务账号不一致，停止执行任务")
        return VideoAuthentication(isolated, headers, user, client.progress)
    except Exception:
        headers.clear()
        isolated.close()
        raise
