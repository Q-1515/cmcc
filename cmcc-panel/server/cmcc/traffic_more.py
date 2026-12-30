"""Read real traffic allowances and Beijing's authenticated tier task state."""

import base64
import json
import re
import uuid
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError, TaskSummary
from .data_activity import flow_values
from .execution import NetworkFailure, request
from .native_data import query_flow
from .protocol import UA_WEB
from .pacing import paced


ENTRY = "https://service.bj.10086.cn/nwt/portal/trafficStepUp?channelName=jtApp"
BASE = "https://service.bj.10086.cn"
KEYS_PATH = "/nwt/portal-bff/api/keys/v1.0/get"
TIER_PATH = "/nwt/portal-bff/api/mPersonBusi/v1.0/InitJJGProductDate"
# The only public verification key in the current official portal bundle.
PUBLIC_KEY_DER = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA2N7RVdbGQZqR/f74gz3m7SIR"
    "wJB3VsqWUT2VoGfCabPTAO7/D5YyYvxWr6OisJCoy3EM0xksFaTfMWyre0X/BURj7eC6"
    "DNJNRKmNyw2rx3O1N3HMcKYE3tPtEtZhpZLveigUPHmKpaRVvL51wAGmMGwP85Sh+h+"
    "NWl95+GgcslhoZ4wYIG+JVJ0DbGKtprXeRWmEQ+aLd8lT06zQ+R+6KstkTdn8MSotx3/"
    "zt827i5gUYUaZ4pUd9I8q/r6miLR1baNfEVA7F1nNAXoc+a/RpkFscT/+myCqDtk9dbc9"
    "6Xgxm+MDP9kClOuECCDt62NA7+9HHzWL0+NWIuCkZFHXCwIDAQAB"
)


def _json(response, stage):
    if response.status_code != 200:
        raise ActivityError("%s HTTP %s，请核对活动登录" % (stage, response.status_code))
    try:
        value = response.json()
    except Exception:
        raise ActivityError(stage + "未返回有效 JSON") from None
    if not isinstance(value, dict):
        raise ActivityError(stage + "响应格式不正确")
    return value


def _public_unwrap(value, public):
    """NodeRSA decryptPublic uses a type-1 padded block signed by the server."""
    try:
        if not isinstance(value, str) or len(value) > 12000:
            raise ValueError()
        ciphertext = base64.b64decode(value, validate=True)
        width = public.size_in_bytes()
        if not ciphertext or len(ciphertext) % width:
            raise ValueError()
        result = bytearray()
        for offset in range(0, len(ciphertext), width):
            encoded = int.from_bytes(ciphertext[offset:offset + width], "big")
            if encoded >= public.n:
                raise ValueError()
            block = pow(encoded, public.e, public.n).to_bytes(width, "big")
            separator = block.index(b"\x00", 2)
            if block[:2] != b"\x00\x01" or separator < 10 or block[2:separator] != b"\xff" * (separator - 2):
                raise ValueError()
            result.extend(block[separator + 1:])
        return result.decode("utf-8")
    except Exception:
        raise ActivityError("北京流量活动会话密钥校验失败") from None


def _session_crypto(keys):
    try:
        public = RSA.import_key(base64.b64decode(PUBLIC_KEY_DER, validate=True))
        pem = _public_unwrap(keys.get("publicKey"), public).strip('"')
        # JSEncrypt accepts unarmored base64 DER; the current portal returns it.
        session_key = RSA.import_key(base64.b64decode(pem, validate=True) if re.fullmatch(r"[A-Za-z0-9+/=]+", pem) else pem)
        if not 512 <= session_key.size_in_bits() <= 8192 or session_key.has_private():
            raise ValueError()
        symmetric = _public_unwrap(keys.get("keyCipher"), public).encode("utf-8")
        if len(symmetric) not in (16, 24, 32):
            raise ValueError()
        encrypted_key = base64.b64encode(PKCS1_v1_5.new(session_key).encrypt(symmetric)).decode()
        return symmetric, encrypted_key
    except ActivityError:
        raise
    except Exception:
        raise ActivityError("北京流量活动会话密钥格式不正确") from None


class _TierQuerySession:
    """Generate a new replay header for each actual attempt of a read query."""
    def __init__(self, session, symmetric, encrypted_key):
        self.session, self.symmetric, self.encrypted_key = session, symmetric, encrypted_key
        self.counter = 0

    def request(self, method, url, **options):
        headers = dict(options.pop("headers", {}))
        replay = AES.new(self.symmetric, AES.MODE_ECB).encrypt(pad(str(self.counter).encode(), 16))
        self.counter += 1
        headers.update({"X-DATA-TOKEN": self.encrypted_key,
                        "X-REPLAY-VERSION": base64.b64encode(replay).decode(), "traceId": uuid.uuid1().hex})
        return self.session.request(method, url, headers=headers, **options)


def query_traffic_tier(app_token, phone, params, emit=print):
    """Only mint a session and query eligibility; never send SMS or subscribe."""
    native = native_data._query(native_data.CLOUD_TICKET_URL, "北京流量阶梯统一认证", app_token, phone, params,
                                {"sourceid": "026049", "url": ENTRY, "appId": ""})
    ticket = native.get("token") if isinstance(native, dict) else None
    if not isinstance(ticket, str) or not ticket or any(c in ticket for c in "\r\n;"):
        raise ActivityError("北京流量活动未返回有效认证票据")
    session = requests.Session(impersonate="chrome120", trust_env=False)
    headers = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
               "Referer": ENTRY, "Origin": BASE, "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    try:
        response = request(session, "POST", BASE + "/nwt/sso/touchLogin", stage="登录北京流量阶梯活动",
                           emit=emit, read_only=True, business_write=False, headers=headers.copy(),
                           params={"BJJTNToken": ticket, "channelName": "", "authType": "", "backUrl": ENTRY},
                           timeout=20, allow_redirects=False)
        login = _json(response, "北京流量活动登录")
        access = login.get("access_token")
        if not isinstance(access, str) or not access or any(c in access for c in "\r\n;"):
            raise ActivityError("北京流量活动未建立有效会话，请刷新 App 登录")
        headers.update({"Authorization": "bearer " + access, "Content-Type": "application/json;charset=UTF-8"})
        response = request(session, "POST", BASE + KEYS_PATH, stage="获取北京流量活动会话密钥",
                           emit=emit, read_only=True, business_write=False, headers=headers.copy(), timeout=20, allow_redirects=False)
        symmetric, encrypted_key = _session_crypto(_json(response, "北京流量活动会话密钥"))
        query_session = _TierQuerySession(session, symmetric, encrypted_key)
        response = request(query_session, "POST", BASE + TIER_PATH, stage="查询阶梯资格、用量和奖励历史",
                           emit=emit, read_only=True, business_write=False, headers=headers.copy(), timeout=20, allow_redirects=False)
        if response.status_code != 200:
            raise ActivityError("北京流量资格查询 HTTP %s" % response.status_code)
        try:
            encrypted = response.text
            try:
                wrapped = response.json()
            except Exception:
                wrapped = None
            if isinstance(wrapped, str):
                encrypted = wrapped
            elif isinstance(wrapped, dict):
                raise ValueError()
            raw = base64.b64decode(encrypted, validate=True)
            if not raw or len(raw) % 16:
                raise ValueError()
            result = json.loads(unpad(AES.new(symmetric, AES.MODE_ECB).decrypt(raw), 16))
        except Exception:
            raise ActivityError("北京流量资格查询响应校验失败，请核对当前活动协议") from None
        if not isinstance(result, dict) or result.get("success") is not True or result.get("code") != "bizSuccess":
            raise ActivityError("北京流量资格查询未成功，请复查活动状态")
        if not isinstance(result.get("data"), dict):
            raise ActivityError("北京流量资格查询未返回有效状态")
        return result["data"]
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    finally:
        headers.pop("Authorization", None)
        session.cookies.clear()
        session.close()


def _gb(value):
    try:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(value)):
            raise ValueError()
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal("10000000"):
            raise ValueError()
        return format(result.normalize(), "f")
    except (ValueError, InvalidOperation):
        raise ActivityError("流量阶梯用量格式不正确") from None


def tier_status_summary(data):
    if not isinstance(data, dict):
        raise ActivityError("流量阶梯状态格式不正确")
    code = data.get("resultCode")
    if code in ("99", "88"):
        result = TaskSummary("流量阶梯资格查询成功")
        result.availability_reason = ("当前不满足北京流量阶梯活动资格" if code == "99"
                                      else "北京流量阶梯活动尚未开启")
        return result
    if code != "00":
        raise ActivityError("流量阶梯资格状态未识别")
    states = [data.get(key) for key in ("renwuState", "yiJieState", "erJieState")]
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}", value) for value in states):
        raise ActivityError("流量阶梯任务或奖励状态格式不正确")
    target, used = _gb(data.get("renwuLL")), _gb(data.get("dou"))
    rows = ["本月任务已领取"] if states[0] == "00" else []
    rows.append("本月活动用量 %s GB；任务用量 %s GB" % (used, target))
    rows.extend(label + "已解锁" for label, state in zip(("一阶", "二阶"), states[1:]) if state == "00")
    history = data.get("historyReward", {})
    if not isinstance(history, dict) or any(not isinstance(key, str) or not re.fullmatch(r"[0-9]{14}", key) or
                                           not isinstance(value, str) or not re.fullmatch(r"[一二]阶奖励[0-9]+(?:\.[0-9]+)?GB", value)
                                           for key, value in history.items()):
        raise ActivityError("流量阶梯历史奖励格式不正确")
    rows.append("历史奖励 %s 条" % len(history))
    result = TaskSummary("；".join(rows))
    result.raw_internal_tasks = [{"field": field, "status": state} for field, state in
                                 zip(("renwuState", "yiJieState", "erJieState"), states)]
    result.excluded_tasks = [{**row, "excluded_reason": "官方办理需短信确认" if row["field"] == "renwuState"
                              else "未达到当前阶梯奖励资格"}
                             for row in result.raw_internal_tasks if row["status"] != "00"]
    result.excluded_count = len(result.excluded_tasks)
    return result


@paced('流量越用越多', kind='task')
def run_traffic_more(
    app_token: str,
    phone: str,
    params: dict,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
) -> str:
    print("[步骤] 查询流量使用和余量", flush=True)
    data = query_flow(app_token, phone, params)
    if not isinstance(data, dict):
        raise ActivityError("流量余量响应格式不正确")
    values = flow_values(data)
    print("[步骤] 查询官方流量阶梯资格与进度", flush=True)
    tier = tier_status_summary(query_traffic_tier(app_token, phone, params))
    print("[详情] " + tier, flush=True)
    result = TaskSummary("流量越用越多：" + ("只读检测成功；" if dry_run else "") + "；".join(values or ["流量明细为空"]) + "；" + tier + "；本次领取 0 项")
    result.__dict__.update(getattr(tier, "__dict__", {}))
    return result
