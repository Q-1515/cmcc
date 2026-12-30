"""Read official AI bean catalogs and check Beijing's free login coupon once."""

import datetime
import hashlib
import json
import re
import secrets
from typing import Callable, Optional

from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, request
from .mall_activity import _beans, run_mall
from .protocol import UA_WEB
from .pacing import paced


ENTRY = "https://plus.bj.10086.cn/eisp-portal/?ver=pro#/smartMall?location=1"
BASE = "https://plus.bj.10086.cn"
ASSET_PATH = "/eisp/digital-member/v1/queryAsset"
GOODS_PATH = "/eisp/digital-member/v1/queryCmprGoodsList"
FREE_COUPON_PATH = "/eisp/digital-member/v1/ssoLogin"
# Public signing salt from the official portal's ot() request wrapper.
PUBLIC_SALT = "XqNulm801ZpPW8JJ2SOLhqJdJG6Qa79"


def _envelope(payload, user_id=""):
    timestamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(2)[:3]
    seq = "eisp" + timestamp + secrets.token_hex(3)[:5]
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    signature = hashlib.md5(("eisp" + seq + timestamp + user_id + body + PUBLIC_SALT).encode()).hexdigest().upper()
    return {"appId": "eisp", "seq": seq, "timestamp": timestamp, "userId": user_id,
            "sign": signature, "body": payload}


def _response(response, stage):
    if response.status_code != 200:
        raise ActivityError("%s HTTP %s，请核对登录状态" % (stage, response.status_code))
    try:
        data = response.json()
    except Exception:
        raise ActivityError(stage + "未返回有效 JSON") from None
    code = data.get("code") if isinstance(data, dict) else None
    if code != "0" and not (type(code) is int and code == 0):
        raise ActivityError(stage + "未成功，请核对北京活动资格或刷新 App 登录")
    return data.get("body")


def _cards(asset):
    rows = asset.get("pendingRightsList")
    if not isinstance(rows, list):
        raise ActivityError("北京爱购卡券数量列表格式不正确")
    total = 0
    for row in rows:
        if not isinstance(row, dict) or row.get("unit") != "张":
            raise ActivityError("北京爱购卡券数量单位未确认")
        total += _beans(row.get("mainTitle"), "北京爱购卡券")
    return total


def query_beijing_shop(app_token, phone, params, *, claim_coupon=False, emit=print):
    native = native_data._query(native_data.CLOUD_TICKET_URL, "北京E豆专区统一认证", app_token, phone, params,
                               {"sourceid": "026056", "url": ENTRY, "appId": ""})
    ticket = native.get("token") if isinstance(native, dict) else None
    if not isinstance(ticket, str) or not ticket or any(c in ticket for c in "\r\n;"):
        raise ActivityError("北京E豆专区未返回有效认证票据")
    session = requests.Session(impersonate="chrome120", trust_env=False)
    headers = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*", "Content-Type": "application/json",
               "Referer": BASE + "/eisp-portal/?ver=pro", "Origin": BASE}
    try:
        def post(stage, path, payload, user_id="", business_write=False):
            response = request(session, "POST", BASE + path, stage=stage, emit=emit,
                               read_only=not business_write, business_write=business_write,
                               headers=headers.copy(), json=_envelope(payload, user_id), timeout=20, allow_redirects=False)
            return _response(response, stage)

        identity = post("获取北京E豆专区登录凭据", "/eisp/user/v1/getUniMsisdn", {"jsToken": ticket, "idType": 2})
        token = identity.get("token") if isinstance(identity, dict) else None
        if not isinstance(token, str) or not token or any(c in token for c in "\r\n;"):
            raise ActivityError("北京E豆专区未返回有效用户凭据")
        login = post("登录北京爱购AI豆专区", "/eisp/user/v1/userLogin", {"loginType": 2, "token": token, "telecomCheckType": 1})
        if not isinstance(login, dict) or type(login.get("beijingMobile")) is not bool:
            raise ActivityError("北京E豆专区未返回真实地域资格")
        if not login["beijingMobile"]:
            return {"beijing_mobile": False, "available_points": None, "goods": None, "cards": None, "card_gain": 0}
        info = login.get("userInfo")
        user_id = info.get("userId") if isinstance(info, dict) else None
        if not isinstance(user_id, str) or not user_id or len(user_id) > 256 or any(c in user_id for c in "\r\n;"):
            raise ActivityError("北京E豆专区未建立有效用户会话")
        asset_body = {"queryType": 1, "provinceCode": "100", "requestFromSmartMall": 1}
        asset = post("查询北京爱购AI豆和卡券余额", ASSET_PATH, asset_body, user_id)
        if not isinstance(asset, dict):
            raise ActivityError("北京E豆专区资产响应格式不正确")
        points, before_cards = _beans(asset.get("availablePoints"), "北京爱购AI豆"), _cards(asset)
        goods = post("查询官方推荐商品目录", GOODS_PATH, {"page": 1, "rows": 40, "folderId": "topPick"}, user_id)
        if not isinstance(goods, list) or any(not isinstance(row, dict) or
                    not isinstance(row.get("skuId"), str) or not re.fullmatch(r"[0-9]{1,32}", row["skuId"]) or
                    not isinstance(row.get("skuName"), str) or not row["skuName"].strip() for row in goods):
            raise ActivityError("北京E豆专区商品目录格式不正确")
        if len({row["skuId"] for row in goods}) != len(goods):
            raise ActivityError("北京E豆专区商品标识重复")
        cards, gain = before_cards, 0
        if claim_coupon:
            uncertainty = None
            coupon_result = None
            try:
                coupon_result = post("检查北京爱购免费发券", FREE_COUPON_PATH, {}, user_id, business_write=True)
            except NetworkFailure as failure:
                uncertainty = failure
                emit("[复查] 免费发券响应中断，查询卡券数量，未重复提交")
            after = post("复查北京爱购AI豆和卡券数量", ASSET_PATH, asset_body, user_id)
            if not isinstance(after, dict):
                raise ActivityError("北京E豆专区发券后资产响应格式不正确")
            points, cards = _beans(after.get("availablePoints"), "北京爱购AI豆"), _cards(after)
            gain = cards - before_cards
            if gain < 0:
                raise ActivityError("北京爱购卡券数量下降，免费发券结果待核验")
            if uncertainty and gain == 0:
                raise uncertainty
            if uncertainty is None and (not isinstance(coupon_result, dict) or coupon_result.get("result") is not True):
                raise ActivityError("北京爱购免费发券处理状态未确认")
            emit("[确认] 北京爱购卡券 %s 张；本次已确认 +%s 张" % (cards, gain))
        return {"beijing_mobile": True, "available_points": points, "goods": goods, "cards": cards, "card_gain": gain}
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    finally:
        session.cookies.clear()
        session.close()


@paced('E豆小店', kind='task')
def run_ebean_shop(
    app_token: str,
    phone: str,
    params: dict,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
    try_free_coupon: bool = False,
) -> str:
    print("[步骤] 查询 E 豆小店余额", flush=True)
    summary = run_mall(app_token, phone, params)
    print("[步骤] 查询北京官方 E 豆专区", flush=True)
    shop = query_beijing_shop(app_token, phone, params, claim_coupon=try_free_coupon and not dry_run)
    if not shop["beijing_mobile"]:
        details = "北京专区资格：当前非北京移动用户"
    else:
        details = "北京爱购AI豆可用 %s；官方推荐商品 %s 项；卡券 %s 张；本次卡券 +%s" % (
            shop["available_points"], len(shop["goods"]), shop["cards"], shop["card_gain"])
        if shop["card_gain"]:
            prize = {"title": "北京爱购免费卡券 +%s 张" % shop["card_gain"], "amount": 0}
            if emit_prize:
                emit_prize(prize)
            else:
                print("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False), flush=True)
        details += "；实时库存未由目录接口返回"
    print("[详情] " + details, flush=True)
    return "E 豆小店：" + ("只读检测成功；" if dry_run else "") + summary + "；" + details
