"""Read-only native queries confirmed against the supplied ChinaMobile app."""

import datetime
import hashlib
import re

from . import protocol


FEE_URL = "https://client.app.coc.10086.cn/biz-orange/BN/realFeeQuery/getRealFee"
FLOW_URL = "https://client.app.coc.10086.cn/biz-orange/BH/newPlanRemainQry/getNewPlanRemainQry"
BILL_URL = "https://client.app.coc.10086.cn/biz-orange/BH/newBillsQry/getNewBills"
BUSINESS_URL = "https://client.app.coc.10086.cn/biz-orange/BN/queryBuinessService/getNewQueryBusiness"
CLOUD_TICKET_URL = "https://client.app.coc.10086.cn/leadeon-abilityopen-biz/BN/obtainToken/getBigNetToken"
CLOUD_ENTRY = ("https://m.mcloud.139.com/portal/mobilecloud/index.html?path=newsignin"
               "&sourceid=1389&enableShare=1&targetSourceId=001005")
MALL_ENTRY = "https://app.jf.10086.cn/#/modules/pages/myIntegralMall/detail/index"


def query_cloud_ticket(app_token, phone, params):
    """Get the source 001005 ticket used by the official cloud H5 bridge (20086)."""
    return _query(CLOUD_TICKET_URL, "云盘统一认证换票", app_token, phone, params,
                  {"sourceid": "001005", "url": CLOUD_ENTRY, "appId": ""})


def query_mall_ticket(app_token, phone, params):
    """Get the source 007006 ticket used by the official AI bean mall (20086)."""
    return _query(CLOUD_TICKET_URL, "商城统一认证换票", app_token, phone, params,
                  {"sourceid": "007006", "url": MALL_ENTRY, "appId": ""})


def query_fee(app_token, phone, params):
    """Query current fee data with the app's Cookie-bound business signature."""
    return _query(FEE_URL, "话费余额查询", app_token, phone, params)


def query_flow(app_token, phone, params):
    """Query current allowance data using the verified native 20085 interface."""
    return _query(FLOW_URL, "流量余量查询", app_token, phone, params)


def _month(month):
    try:
        if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError()
        datetime.date.fromisoformat(month + "-01")
        return month
    except ValueError:
        raise protocol.ProtocolError("查询月份必须为有效的 YYYY-MM") from None


def query_bill(app_token, phone, params, month):
    month = _month(month)
    return _query(BILL_URL, "月账单查询", app_token, phone, params,
                  {"bgnMonth": month, "endMonth": month})


def query_business(app_token, phone, params, month):
    month = _month(month)
    return _query(BUSINESS_URL, "已订业务查询", app_token, phone, params,
                  {"bgnMonth": month, "endMonth": month, "planType": "0", "busiType": "01"})


def _query(url, stage, app_token, phone, params, payload=None):
    phone = protocol._phone(phone)
    if not isinstance(app_token, str) or not app_token or "\r" in app_token or "\n" in app_token:
        raise protocol.ProtocolError("缺少有效的原生登录会话，请先换票")
    match = re.search(r"(?:^|;\s*)JSESSIONID=([^;\s]+)", app_token)
    if not match:
        raise protocol.ProtocolError("原生登录会话缺少 JSESSIONID，请先换票")
    body = protocol._params(params)
    body["tel"] = phone
    body["t"] = hashlib.md5(app_token.encode()).hexdigest()
    body["reqBody"] = {"cellNum": phone, **(payload or {})}
    headers, encrypted = protocol._signed(url, body, session_id=match.group(1))
    headers["Cookie"] = app_token
    if url == FLOW_URL:
        # 只有流量余量查询的 WAF 会重置 App 原生 UA，换浏览器 UA 才能通过。
        headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
    response = protocol._request("POST", url, headers, encrypted, stage=stage)
    result = protocol.decrypt_response_body(response.content)
    protocol._require_success(result, stage)
    data = result.get("rspBody")
    if not isinstance(data, dict):
        raise protocol.ProtocolError(stage + "未返回有效数据")
    return data
