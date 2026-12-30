"""北京移动签到：记录执行步骤，按服务端状态核验签到与翻牌结果。"""

import json
import time
from typing import Callable, Optional
from urllib.parse import urlencode

from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, request
from .module_result import boolean, integer
from .native_data import _query, CLOUD_TICKET_URL
from .pacing import paced, pause

BJ_ENTRY = "https://h5.bj.10086.cn/cmcc_app/checkin/index.html?channelId=P00000132551&yx=1391563108"
BJ_BASE = "https://h5.bj.10086.cn"
UA_IOS = "Mozilla/5.0 (iPhone; CPU iPhone OS 14_2_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview leadeon/12.5.7/CMCCIT"


class BJCheckinError(ActivityError):
    """A diagnostic that contains neither upstream bodies nor login tickets."""


def _sink(emit):
    return emit if emit is not None else lambda line: print(line, flush=True)


def _token(value, label):
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "\r\n"):
        raise BJCheckinError(label + "未返回有效票据")
    return value


def _call(session, method, url, *, stage, emit, read_only, **options):
    try:
        response = request(session, method, url, stage=stage, emit=emit, read_only=read_only,
                           timeout=20, allow_redirects=False, **options)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    if response.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise BJCheckinError(stage + "：北京签到会话已失效，请换票")
    if response.status_code != 200:
        raise BJCheckinError("%s：HTTP %s" % (stage, response.status_code))
    try:
        data = response.json()
    except Exception:
        raise BJCheckinError(stage + "：返回非 JSON，活动协议可能已变化") from None
    if not isinstance(data, dict):
        raise BJCheckinError(stage + "：响应必须为对象")
    result = data.get("result")
    if isinstance(result, bool) or str(result) != "0":
        raise BJCheckinError(stage + "：接口未确认成功")
    return data


def get_bj_user_token(app_token: str, phone: str, params: dict, emit=None, *,
                      entry=BJ_ENTRY, label="北京签到") -> str:
    """通过原生 20086 换票和北京统一认证获取本次会话。"""
    sink = _sink(emit)
    if not app_token or not phone or not params:
        raise BJCheckinError("缺少账号设备凭证或原生登录会话")
    sink("[步骤] " + label + "统一认证换票")
    ticket_data = _query(CLOUD_TICKET_URL, label + "统一认证换票", app_token, phone, params,
                         {"sourceid": "026033", "url": entry, "appId": ""})
    if not isinstance(ticket_data, dict):
        raise BJCheckinError("北京统一认证换票响应格式不正确")
    ticket = _token(ticket_data.get("token"), "北京统一认证")
    url = BJ_BASE + "/ActivityUnifyLogin/uniTokenValidateH5?" + urlencode({"token": ticket})
    with requests.Session(impersonate="chrome120", trust_env=False) as session:
        data = _call(session, "GET", url, stage="验证" + label + "会话", emit=sink, read_only=True,
                     headers={"User-Agent": UA_IOS, "Referer": entry,
                              "Accept": "application/json, text/plain, */*"})
        return _token(data.get("token"), "北京签到鉴权")


def _url(path, token):
    return BJ_BASE + path + "?" + urlencode({"transactionid": str(int(time.time() * 1000)), "token": token})


def _sign_state(session, token, emit):
    data = _call(session, "POST", _url("/ActSignIn2023/getSignIn/JT/ActSignIn2023JT", token),
                 stage="查询北京今日签到状态", emit=emit, read_only=True, json={"token": token})
    signed = boolean(data.get("isSignIn"), "北京今日签到")
    rows = data.get("signInList")
    if not isinstance(rows, list) or any(not isinstance(row, (dict, str)) for row in rows):
        raise BJCheckinError("北京签到日期列表格式不正确")
    return signed, len(rows)


def _flip_state(session, token, emit):
    data = _call(session, "POST", _url("/ActSignintoflip/queryStatus/JT/ActSignintoflipJT", token),
                 stage="查询北京翻牌机会", emit=emit, read_only=True, json={"token": token})
    return integer(data.get("count"), "北京翻牌机会")


def _prizes(data, stage):
    rows = data.get("prizelist")
    if rows is None:
        return []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise BJCheckinError(stage + "：奖品列表格式不正确")
    names = []
    for row in rows:
        name = row.get("prizeDesc") or row.get("prizeName")
        if not name:
            continue
        if not isinstance(name, str) or any(char in name for char in "\r\n"):
            raise BJCheckinError(stage + "：奖品名称格式不正确")
        names.append(name)
    return names


def _record(names, emit, stage):
    for name in names:
        emit("[奖励] %s：%s" % (stage, name))
        emit("[[PRIZE]] " + json.dumps({"title": name, "amount": 0}, ensure_ascii=False))


def _summary(signed, days, new_sign, flips, flip_total, rewards, reward_unknown=False):
    summary = "今日%s签到；本月累计签到 %s 天；任务 %s/%s；本次签到 +%s；翻牌 %s/%s；本次确认奖励 %s 项" % (
        "已" if signed else "未", days, int(signed) + flips, 1 + flip_total,
        new_sign, flips, flip_total, rewards)
    return summary + ("；部分奖品待核验" if reward_unknown else "")


@paced('北京签到赢好礼', kind='task')
def run_bj_checkin(
    phone: str,
    app_token: str,
    params: dict,
    dry_run: bool = False,
    emit: Optional[Callable[[str], None]] = None,
) -> str:
    """签到与翻牌各只提交一次，成功后复核状态才计本次新增。"""
    sink = _sink(emit)
    user_token = get_bj_user_token(app_token, phone, params, emit=sink)
    signed = False
    days = new_sign = flips = flip_total = rewards = 0
    reward_unknown = False
    with requests.Session(impersonate="chrome120", trust_env=False) as session:
        session.headers.update({"User-Agent": UA_IOS, "Referer": BJ_ENTRY,
                                "Accept": "application/json, text/plain, */*",
                                "Content-Type": "application/json; charset=utf-8"})
        try:
            signed, days = _sign_state(session, user_token, sink)
            if dry_run:
                sink("[详情] 北京签到只读检查完成，未提交签到或翻牌")
                return "只读检查；" + _summary(signed, days, 0, 0, 0, 0)
            if not signed:
                before_days = days
                reply = None
                try:
                    reply = _call(session, "POST", _url("/ActSignIn2023/doPrize/JT/ActSignIn2023JT", user_token),
                                  stage="执行北京每日签到", emit=sink, read_only=False,
                                  json={"type": "sign", "token": user_token})
                except ActivityNetworkError as error:
                    sink("[步骤] 北京签到写请求异常，先复查今日状态，未重复提交")
                    try:
                        signed, days = _sign_state(session, user_token, sink)
                    except ActivityError:
                        raise error
                    if not signed or days <= before_days:
                        raise error
                    reward_unknown = True
                    sink("[详情] 今日签到和累计日期已确认，签到奖品未返回，未计新增奖品")
                else:
                    signed, days = _sign_state(session, user_token, sink)
                    if not signed or days <= before_days:
                        raise BJCheckinError("北京签到请求已返回，但今日签到及累计日期未确认")
                new_sign = 1
                if reply is not None:
                    names = _prizes(reply, "北京签到")
                    _record(names, sink, "签到")
                    rewards += len(names)
            else:
                sink("[详情] 今日已签到，已有签到和历史奖励未计本次新增")
            flip_total = _flip_state(session, user_token, sink)
            remaining = flip_total
            for index in range(flip_total):
                pause("进行下一次北京签到翻牌", emit=sink)
                sink("[进度] 北京翻牌 %s/%s" % (index + 1, flip_total))
                try:
                    reply = _call(session, "POST", _url("/ActSignintoflip/doPrize/JT/ActSignintoflipJT", user_token),
                                  stage="执行北京单次翻牌", emit=sink, read_only=False, json={"token": user_token})
                except ActivityNetworkError as error:
                    sink("[步骤] 北京翻牌请求异常，复查剩余机会，未重复翻牌")
                    try:
                        after = _flip_state(session, user_token, sink)
                    except ActivityError:
                        raise error
                    sink("[详情] 翻牌机会 %s→%s，奖品结果待核验" % (remaining, after))
                    reward_unknown = after < remaining
                    raise error
                after = _flip_state(session, user_token, sink)
                if after != remaining - 1:
                    raise BJCheckinError("北京翻牌已返回，但单次机会扣减未确认")
                names = _prizes(reply, "北京翻牌")
                _record(names, sink, "翻牌")
                rewards += len(names)
                flips += 1
                remaining = after
            sink("[详情] 北京签到执行结束，剩余翻牌机会 %s 次" % remaining)
            return _summary(signed, days, new_sign, flips, flip_total, rewards, reward_unknown)
        except ActivityError as error:
            sink("[失败] " + str(error))
            raise BJCheckinError(_summary(signed, days, new_sign, flips, flip_total, rewards, reward_unknown) + "；" + str(error)) from None
