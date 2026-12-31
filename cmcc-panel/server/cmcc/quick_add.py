"""手机号 + 短信验证码一键添加账号：零抓包、零手工参数。

默认走原生 App 短信通道（可解锁全部活动）。移动侧对同一 App 设备档案
限制了「近期登录号码数」（retCode=223027，网页端提示最多 5 个号码），
所有新账号共用内置 cid/ctid 设备档案时必然撞上限。
触发该上限或设备档案被拒（220210）时，自动切换到官方 H5 网页短信通道
发码与登录，彻底绕开 App 设备档案绑定；发码与登录始终使用同一通道。
"""
import re
import time

from . import h5_web_auth, protocol

COOLDOWN = 60
DAILY_LIMIT = 30
PENDING_TTL = 30 * 60
FALLBACK_CODES = {"223027", "220210"}
_LAST_SEND = {}   # phone -> timestamp
_PENDING = {}     # phone -> {"channel":..., "params":..., "dev_token":..., "ts":...}
_DAY = {"day": "", "count": 0}


def _normalize_phone(phone):
    p = str(phone or "").strip().replace(" ", "").replace("-", "")
    if not re.fullmatch(r"1[3-9]\d{9}", p):
        raise protocol.ProtocolError("请输入正确的 11 位手机号")
    return p


def _check_limit(phone):
    now = time.time()
    last = float(_LAST_SEND.get(phone) or 0)
    if now - last < COOLDOWN:
        left = int(COOLDOWN - (now - last)) + 1
        raise protocol.ProtocolError("发送太频繁，请 %d 秒后再试" % left)
    day = time.strftime("%Y-%m-%d", time.gmtime(now + 8 * 3600))
    if _DAY["day"] != day:
        _DAY["day"] = day
        _DAY["count"] = 0
    if _DAY["count"] >= DAILY_LIMIT:
        raise protocol.ProtocolError("今日验证码发送次数已达上限（%d 条），请稍后再试" % DAILY_LIMIT)
    return day


def _mask(phone):
    return phone[:3] + "****" + phone[-4:]


def send_sms(phone):
    """发送验证码；优先复用首次抓包保存的真实设备，受限时自动切 H5 网页通道。"""
    phone = _normalize_phone(phone)
    _check_limit(phone)
    channel = "native"
    sent = None
    profile = protocol.load_device_profile()
    try:
        sent = protocol.send_code(phone, profile)
    except protocol.ProtocolError as exc:
        if exc.code not in FALLBACK_CODES:
            raise
        try:
            h5_web_auth.send_h5_sms(phone, cookie="")
        except h5_web_auth.H5AuthError as h5_exc:
            raise protocol.ProtocolError(
                "App 设备通道受限（%s），网页通道发送也失败：%s" % (exc.code, h5_exc)) from None
        channel = "h5"
    _LAST_SEND[phone] = time.time()
    _DAY["count"] += 1
    # 缓存本次发码实际使用的通道与设备档案，保证发码与登录两端一致
    _PENDING[phone] = {
        "channel": channel,
        "params": (sent or {}).get("params"),
        "dev_token": (sent or {}).get("dev_token") or "",
        "ts": time.time(),
    }
    return {"ok": True, "phone": phone, "channel": channel,
            "cooldown": COOLDOWN, "sent_today": _DAY["count"]}


def _pending_of(phone):
    """读取发码时缓存的通道与设备档案；不消费，登录成功后再清除。

    这样验证码输错（213010/213007/223028）后重试时仍沿用同一通道与设备，
    不会因为第一次失败丢掉 H5 通道标记而回落到原生默认设备。
    """
    pending = _PENDING.get(phone)
    if not isinstance(pending, dict):
        return None
    if time.time() - float(pending.get("ts") or 0) > PENDING_TTL:
        _PENDING.pop(phone, None)
        return None
    return pending


def _clear_pending(phone):
    _PENDING.pop(phone, None)


def _save_account(db, phone, name, extra, app_token=""):
    existing = None
    for acc in db.list_accounts():
        if str(acc.get("phone") or "") == phone:
            existing = acc
            break
    if existing:
        account_id = existing["id"]
        db.update_account(account_id, {
            "app_token": app_token,
            "session_token": "",
            "extra": extra,
            "enabled": True,
        })
        reused = True
    else:
        account_id = db.add_account({
            "name": str(name or "").strip() or _mask(phone),
            "phone": phone,
            "app_token": app_token,
            "session_token": "",
            "extra": extra,
        })
        reused = False
    return {
        "ok": True,
        "id": account_id,
        "phone": phone,
        "reused": reused,
        "name": (db.get_account(account_id) or {}).get("name") or _mask(phone),
    }


def _login_h5(db, phone, code, name=None):
    try:
        payload = h5_web_auth.login_h5_sms(phone, code, cookie="")
    except h5_web_auth.H5AuthError as exc:
        msg = str(exc)
        if "验证码" in msg and (time.time() - float(_LAST_SEND.get(phone) or 0)) > COOLDOWN:
            try:
                h5_web_auth.send_h5_sms(phone, cookie="")
            except Exception:
                pass
            else:
                _LAST_SEND[phone] = time.time()
                raise protocol.ProtocolError(
                    "验证码无效或已过期，已重新发送一条，请使用最新一条短信中的 6 位数字") from None
        raise protocol.ProtocolError("网页短信登录失败：" + msg) from None
    region = {
        "province": str(payload.get("provinceCode") or protocol.DEFAULT_PROVINCE),
        "city": str(payload.get("cityCode") or protocol.DEFAULT_CITY),
    }
    extra = {"cmcc": {
        "params": {},
        "dev_token": "",
        "login_region": region,
        "jwt": "",
        "need_sms": False,
        "last_error": "",
        "native_session_ok": False,
        "device_isolated": False,
        "sms_channel": "h5",
        "h5_biz_token": payload.get("token") or "",
        "h5_refresh_token": payload.get("refreshToken") or "",
        "h5_web_ok": True,
        "h5_login_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }}
    res = _save_account(db, phone, name, extra, app_token="")
    res["channel"] = "h5"
    return res


def _save_native(db, phone, code, name, params=None, dev_token=None):
    result = protocol.login(phone, code, params=params, dev_token=dev_token or None)
    app_token = result["app_token"]
    region = result.get("login_region") or {}
    extra = {"cmcc": {
        "params": result["params"],
        "dev_token": result.get("dev_token") or "",
        "login_region": {
            "province": str(region.get("province_code") or region.get("province") or protocol.DEFAULT_PROVINCE),
            "city": str(region.get("city_code") or region.get("city") or protocol.DEFAULT_CITY),
        },
        "jwt": "",
        "need_sms": False,
        "last_error": "",
        "native_session_ok": True,
        "device_isolated": False,
        "sms_channel": "native",
    }}
    res = _save_account(db, phone, name, extra, app_token=app_token)
    res["channel"] = "native"
    return res


def add_and_login(db, phone, code, name=None):
    """凭手机号 + 验证码换取会话并直接建号/激活，返回账号 id。

    发码与登录始终优先复用首次抓包保存的真实设备档案；H5 网页发码不受
    App 设备号码上限限制，登录时同样优先尝试原生会话（解锁全部活动）。
    """
    phone = _normalize_phone(phone)
    pending = _pending_of(phone) or {}
    params = pending.get("params") or protocol.load_device_profile()
    dev_token = pending.get("dev_token") or (params or {}).get("dev_token") or None
    if pending.get("channel") == "h5":
        try:
            res = _save_native(db, phone, code, name, params=params, dev_token=dev_token)
        except protocol.ProtocolError:
            # 原生登录未成功（设备受限 / 风控 / 验证码错误等）时改走 H5 登录：
            # 验证码错误会由 H5 流程给出明确提示并自动补发
            res = _login_h5(db, phone, code, name=name)
        _clear_pending(phone)
        return res
    res = _save_native(db, phone, code, name, params=params, dev_token=dev_token)
    _clear_pending(phone)
    return res
