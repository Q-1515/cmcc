"""Official cloud task H5 authentication over HTTP, without claiming task credit.

Sources: the cloud-library app's e7a6/b775/5755 modules and cloudphone app's
da71/2cf5/4ec3 modules. Cloud activity progress must be read independently.
"""

import re
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, request
from .protocol import UA_WEB


H5_HOSTS = {604: "h.139.com", 620: "qqt.cmicrwx.cn", 431: "cloud.139.com"}
CLOUDPHONE_ORGANIZATION = "b62YpFMesYwnWYqEKr9M"


def _checked_url(url, host):
    if not isinstance(url, str) or not url or any(c in url for c in "\r\n"):
        raise ActivityError("云盘H5 API 未取得有效官方入口")
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" and parsed.hostname == host
                 and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except ValueError:
        valid = False
    if not valid:
        raise ActivityError("云盘H5 API 入口或重定向主机不匹配")
    return parsed


def _entry_query(parsed):
    # The official JS reads URL values with a regex, preserving literal '+'.
    # SSO bridge replacements can contain base64 characters; form-style query
    # decoding would change '+' into a space and invalidate the credential.
    query = parse_qs(parsed.query.replace("+", "%2B"), keep_blank_values=True)
    if "?" in parsed.fragment:
        fragment = parse_qs(parsed.fragment.split("?", 1)[1].replace("+", "%2B"),
                            keep_blank_values=True)
        for key, values in fragment.items():
            query.setdefault(key, values)
    return query


def _token(parsed):
    query = _entry_query(parsed)
    tokens = query.get("token", [])
    if (len(tokens) != 1 or not isinstance(tokens[0], str) or not tokens[0].strip()
            or tokens[0] == "#ssoToken#" or any(c in tokens[0] for c in "\r\n")):
        raise ActivityError("云盘H5 API 缺少当前入口的统一认证票据")
    return tokens[0]


def _headers(client, parsed):
    user_agent = getattr(client, "headers", {}).get("User-Agent") or UA_WEB
    return {"User-Agent": user_agent, "Accept": "application/json, text/plain, */*",
            "Origin": "https://" + parsed.hostname,
            "Referer": "https://" + parsed.netloc + (parsed.path or "/")}


def _send(client, method, url, headers, **options):
    try:
        # SSO tickets can be one-use. Authentication is not retried or treated
        # as reward work; the caller registers and verifies the actual task.
        return request(client.session, method, url, headers=headers,
                       stage="执行官方云盘H5统一认证 API", emit=client.progress,
                       read_only=False, business_write=False,
                       timeout=20, allow_redirects=False, **options)
    except NetworkFailure as error:
        raise ActivityNetworkError(error) from None


def _library_login(client, parsed):
    token = _token(parsed)
    headers = {**_headers(client, parsed), "Content-Type": "application/json"}
    channel = _entry_query(parsed).get("channel", [])
    if len(channel) > 1 or channel and any(c in channel[0] for c in "\r\n"):
        raise ActivityError("云阅读入口渠道格式不正确")
    if channel:
        headers["Channel-Id"] = channel[0]
    destination = "https://h.139.com/ccopapi/auth/loginByToken/" + quote(token, safe="")
    response = _send(client, "POST", destination, headers)
    if response.status_code != 200:
        raise ActivityError("云阅读统一认证 API 未成功（HTTP %s）" % response.status_code)
    try:
        result = response.json()
    except Exception:
        raise ActivityError("云阅读统一认证 API 未返回 JSON") from None
    data = result.get("data") if isinstance(result, dict) else None
    if (not isinstance(result, dict) or isinstance(result.get("code"), bool)
            or str(result.get("code")) != "200" or not isinstance(data, dict)
            or not isinstance(data.get("authToken"), str) or not data["authToken"].strip()
            or any(c in data["authToken"] for c in "\r\n")):
        raise ActivityError("云阅读统一认证 API 未确认业务会话")
    client.progress("[确认] 云阅读官方 API 已确认统一认证；任务进度另行复查")
    return True


def _star_day_login(client, parsed, url):
    if parsed.path != "/sso.action":
        raise ActivityError("全球通星动日入口未匹配官方 SSO API")
    _token(parsed)
    headers, current, response = _headers(client, parsed), url, None
    for _ in range(5):
        _checked_url(current, parsed.hostname)
        response = _send(client, "GET", current, headers)
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("Location") or response.headers.get("location")
            if not isinstance(location, str) or not location:
                raise ActivityError("全球通星动日 SSO 重定向缺少目标")
            current = urljoin(current, location)
            _checked_url(current, parsed.hostname)
            continue
        break
    else:
        raise ActivityError("全球通星动日 SSO 重定向次数超出范围")
    if response.status_code != 200:
        raise ActivityError("全球通星动日 SSO 未成功（HTTP %s）" % response.status_code)
    text = getattr(response, "text", "")
    if (not isinstance(text, str) or not text.strip()
            or not re.search(r"<!doctype\s+html|<html\b|全球通|星动日", text, re.I)
            or re.search(r"认证失败|鉴权失败|登录失败|令牌(?:无效|过期)|token\s*(?:invalid|expired)", text, re.I)):
        raise ActivityError("全球通星动日 SSO 未返回有效官方页面")
    client.progress("[确认] 全球通星动日官方 SSO 已响应；任务进度另行复查")
    return True


def complete_h5_entry(client, task, url):
    """Return authentication response evidence; never infer task completion."""
    task_id = task.get("id") if isinstance(task, dict) else None
    if type(task_id) is not int or task_id not in H5_HOSTS:
        raise ActivityError("未核验的云盘H5 API 任务")
    parsed = _checked_url(url, H5_HOSTS[task_id])
    if task_id == 604:
        return _library_login(client, parsed)
    if task_id == 620:
        return _star_day_login(client, parsed, url)
    # The cloudphone SDK uses another organization from cloud sign-in. Its
    # fingerprint is not the sign-in deviceId and cannot be synthesized.
    raise ActivityError("云手机 API 需要该业务独立 SDK 真实设备档案，当前无法通过 API 完成")
