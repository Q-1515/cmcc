"""Read-only general and mall-specific AI bean balances from the official mall."""

import re

from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, progress_sink, request
from .protocol import ProtocolError, UA_WEB
from .pacing import paced

BASE = "https://app.jf.10086.cn"
API = BASE + "/cmcc-h5-shop"
CLIENT_VERSION = "202611021700"


def _response(response):
    if response.status_code != 200:
        raise ActivityError("商城AI豆接口 HTTP %s，请核对登录状态" % response.status_code)
    try:
        result = response.json()
    except Exception:
        raise ActivityError("商城AI豆返回非 JSON，登录或页面协议可能已变化") from None
    if not isinstance(result, dict):
        raise ActivityError("商城AI豆响应必须为 JSON 对象")
    code = result.get("resultCode")
    if type(code) is not int or code != 200:
        safe = str(code) if type(code) is int and re.fullmatch(r"-?[0-9]{1,8}", str(code)) else "未知"
        raise ActivityError("商城AI豆请求未成功（resultCode=%s），请刷新登录或核对资格" % safe)
    if not isinstance(result.get("resultJson"), dict):
        raise ActivityError("商城AI豆未返回有效数据对象")
    return result["resultJson"]


def _session_header(response, headers, required=False):
    value = response.headers.get("sessionid") or response.headers.get("sessionId")
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip() or any(c in value for c in "\r\n;"):
        raise ActivityError("商城登录未下发有效会话，请刷新 App 登录")
    headers["sessionId"] = value


def _beans(value, label):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    raise ActivityError(label + "余额格式不正确")


@paced('商城AI豆查询', kind='task')
def run_mall(app_token, phone, params, emit=print):
    progress = progress_sink(emit)
    try:
        progress("[步骤] 获取商城统一认证票据")
        native = native_data.query_mall_ticket(app_token, phone, params)
    except ProtocolError:
        raise
    except Exception:
        raise ActivityError("商城原生换票失败，请刷新 App 登录") from None
    ticket = native.get("token") if isinstance(native, dict) else None
    if not isinstance(ticket, str) or not ticket.strip() or any(c in ticket for c in "\r\n;"):
        raise ActivityError("商城换票未返回有效票据，请刷新 App 登录")
    session = requests.Session(impersonate="chrome120", trust_env=False)
    headers = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
               "Origin": BASE, "Referer": BASE + "/", "sessionId": ""}
    try:
        session.cookies.clear()
        response = request(session, "POST", API + "/user/uasTokenLogin", stage="登录商城 AI 豆活动",
                           emit=progress, read_only=True, business_write=False, headers={**headers,
                                "Content-Type": "application/x-www-form-urlencoded"},
                                data={"token": ticket, "realLoginChannel": "CMCCJF", "id": "007006",
                                      "operDfp": "", "clientVer": CLIENT_VERSION},
                                timeout=20, allow_redirects=False)
        _response(response)
        _session_header(response, headers, required=True)
        headers["Content-Type"] = "application/json"
        balances = []
        for label, path in (("通用AI豆", "/account/balanceQuery"),
                            ("商城专属AI豆", "/account/special/balanceQuery")):
            response = request(session, "POST", API + path, stage="查询%s余额" % label,
                                    emit=progress, read_only=True, headers=headers.copy(),
                                    json={"clientVer": CLIENT_VERSION}, timeout=20, allow_redirects=False)
            result = _response(response)
            _session_header(response, headers)
            available = _beans(result.get("availPoint"), label)
            unusable = _beans(result.get("unusablePoint"), label)
            progress("[详情] %s：可用 %s，不可用 %s" % (label, available, unusable))
            balances.append("%s可用 %s" % (label, available))
        return "商城AI豆：%s" % "；".join(balances)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    except ActivityError:
        raise
    except Exception:
        raise ActivityError("商城AI豆网络或响应格式异常，请稍后查询状态") from None
    finally:
        headers.pop("sessionId", None)
        session.cookies.clear()
        session.close()
