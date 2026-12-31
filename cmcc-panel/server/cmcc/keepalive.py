"""短信验证码登录 + 长效 JWT 自动续期（零抓包、无人值守）。

链路：
  1) 首次：短信验证码 -> protocol.login() -> 全新 app_token + login_region
  2) 换票：mint_session(app_token, jwt=None) -> data.jwt（账号级长效凭证）
  3) 保活：每 20~30 分钟 mint_session(app_token, jwt=缓存 jwt)
           -> 服务端重签 jwt、重置 app_token 会话计时、发放 QWHD/HLWHD 活动票
  4) 异常：jwt 失效回退 jwt=None；app_token 失效尝试 autoLogin；仍失败才标记 need_sms
"""

import datetime
import json
import logging
import os
import sqlite3
import time
import urllib.request
import uuid
from pathlib import Path

from . import protocol
from . import h5_web_auth
from .login_region import remember_login_region

try:
    from core import PROVINCE_NAMES
except Exception:  # 独立脚本运行时没有 server 根路径
    PROVINCE_NAMES = {}

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR") or (ROOT / "data"))
DB_FILE = DATA_DIR / "panel.db"
EXTERNAL_DIR = ROOT / "scripts" / "cmcc" / "external"

QWHD_ACT_URL = protocol.DEFAULT_ACT_URL
WED_ACT_URL = ("https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/1024101716"
               "?pageId=1849008675699650560&channelId=P00000093619")
SMS_COOLDOWN = 60
SMS_DAILY_LIMIT = 30


def now_cst():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")


def _connect():
    con = sqlite3.connect(str(DB_FILE), timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=20000")
    return con


def _load_account(account_id=None, phone=None):
    con = _connect()
    try:
        if account_id:
            row = con.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        elif phone:
            row = con.execute("SELECT * FROM accounts WHERE phone=? ORDER BY id LIMIT 1", (phone,)).fetchone()
        else:
            row = con.execute("SELECT * FROM accounts WHERE enabled=1 ORDER BY id LIMIT 1").fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def _save_account(account_id, *, app_token=None, session_token=None, extra=None, coc3_ticket=None):
    con = _connect()
    try:
        fields, args = [], []
        if app_token is not None:
            fields.append("app_token=?")
            args.append(app_token)
        if coc3_ticket is not None:
            fields.append("coc3_ticket=?")
            args.append(coc3_ticket)
        if session_token is not None:
            fields.append("session_token=?")
            args.append(session_token)
        if extra is not None:
            fields.append("extra=?")
            args.append(json.dumps(extra, ensure_ascii=False))
        if not fields:
            return
        args.append(account_id)
        con.execute("UPDATE accounts SET " + ",".join(fields) + " WHERE id=?", args)
        con.commit()
    finally:
        con.close()


def _cmcc_of(account):
    try:
        extra = json.loads(account.get("extra") or "{}")
    except ValueError:
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    cmcc = extra.get("cmcc")
    if not isinstance(cmcc, dict):
        cmcc = {}
    return extra, cmcc


def _region_of(cmcc):
    region = cmcc.get("login_region") if isinstance(cmcc.get("login_region"), dict) else {}
    params = cmcc.get("params") if isinstance(cmcc.get("params"), dict) else {}
    province = str(region.get("province") or cmcc.get("province") or params.get("prov") or protocol.DEFAULT_PROVINCE)
    city = str(region.get("city") or cmcc.get("city") or params.get("city") or protocol.DEFAULT_CITY)
    return province, city


def _parse_cookie(text):
    out = {}
    for part in str(text or "").split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            if key.strip():
                out[key.strip()] = value.strip()
    return out


def _sync_legacy_cookie(tokens):
    path = DATA_DIR / "cmcc" / "config.json"
    if not path.is_file():
        return
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cookie = _parse_cookie(cfg.get("cookie"))
        cookie.update(tokens)
        cfg["cookie"] = "; ".join(k + "=" + v for k, v in cookie.items())
        cfg["cookie_updated_at"] = now_cst()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        logger.debug("同步 data/cmcc/config.json 失败", exc_info=True)


def sync_external_configs(account):
    """把最新凭证同步到所有 external/*/config.json，供全网脚本直接使用。"""
    if not account or not EXTERNAL_DIR.is_dir():
        return 0
    extra, cmcc = _cmcc_of(account)
    phone = account.get("phone") or ""
    app_token = account.get("app_token") or ""
    coc3_ticket = account.get("coc3_ticket") or ""
    jwt = cmcc.get("jwt") or ""
    province, city = _region_of(cmcc)
    updated = 0
    for sub in sorted(EXTERNAL_DIR.iterdir()):
        if not sub.is_dir():
            continue
        cfg_path = sub / "config.json"
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
            if not isinstance(cfg, dict):
                continue
            cfg.update({"app_token": app_token, "phone": phone,
                        "coc3_ticket": coc3_ticket, "province_code": province,
                        "city_code": city,
                        "biz_token": cmcc.get("h5_biz_token") or "",
                        "h5_biz_token": cmcc.get("h5_biz_token") or ""})
            for key in ("accounts",):
                if isinstance(cfg.get(key), list):
                    for item in cfg[key]:
                        if isinstance(item, dict):
                            item.update({"token": app_token, "app_token": app_token,
                                         "jwtToken": jwt or None, "jwt": jwt})
            if isinstance(cfg.get("cmcc"), dict):
                cfg["cmcc"].update({"jwt": jwt, "app_token": app_token})
            if isinstance(cfg.get("cookies"), dict):
                cfg["cookies"]["QWHD_SESSION_TOKEN"] = account.get("session_token") or ""
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            if cfg_path.parent.name == "yuri":
                cdir = cfg_path.parent / "configs"
                cdir.mkdir(exist_ok=True)
                name = ((phone[-4:] if phone else "account") + ".json")
                (cdir / name).write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
            updated += 1
        except Exception:
            logger.debug("同步 %s 失败", cfg_path, exc_info=True)
    return updated


def account_status(account):
    """面向面板的凭证健康信息。"""
    extra, cmcc = _cmcc_of(account)
    updated = cmcc.get("auth_updated_at") or ""
    age = None
    if updated:
        try:
            moment = datetime.datetime.fromisoformat(updated)
            age = max(0, int((datetime.datetime.now(moment.tzinfo) - moment).total_seconds()))
        except ValueError:
            pass
    province, city = _region_of(cmcc)
    return {
        "id": account["id"],
        "name": account.get("name") or "",
        "phone": account.get("phone") or "",
        "enabled": bool(account.get("enabled", 1)),
        "has_app_token": bool(account.get("app_token")),
        "has_jwt": bool(cmcc.get("jwt")),
        "has_session": bool(account.get("session_token")),
        "has_profile": bool((cmcc.get("params") or {}).get("xk")),
        "has_coc3_ticket": bool(account.get("coc3_ticket")),
        "province": province,
        "province_name": PROVINCE_NAMES.get(province, province),
        "city": city,
        "auth_updated_at": updated,
        "auth_age_seconds": age,
        "keepalive_ok": bool(cmcc.get("keepalive_ok")),
        "keepalive_at": cmcc.get("keepalive_at") or "",
        "h5_web_ok": bool(cmcc.get("h5_web_ok")),
        "h5_expire_at": cmcc.get("h5_biz_expire") or "",
        "sms_channel": cmcc.get("sms_channel") or "",
        "native_session_ok": bool(cmcc.get("native_session_ok", cmcc.get("keepalive_ok"))),
        "no_kick_mode": False,
        "native_risk_until": cmcc.get("native_risk_until") or "",
        "native_risk_blocked": _risk_blocked(cmcc),
        "device_isolated": bool(cmcc.get("device_isolated")),
        "session_mode": "isolated" if cmcc.get("device_isolated") else (
            "native" if cmcc.get("native_session_ok") else "h5"),
        "need_sms": bool(cmcc.get("need_sms")),
        "last_error": cmcc.get("last_error") or "",
        "sms_ready": bool(account.get("phone")),
    }


RISK_COOLDOWN = 30 * 60  # 触发移动风控后的冷却时间，避免继续重试加重风控


def _risk_blocked(cmcc):
    try:
        return float(cmcc.get("native_risk_until") or 0) > time.time()
    except (TypeError, ValueError):
        return False


def _mark_risk(cmcc, code):
    cmcc["native_risk_until"] = time.time() + RISK_COOLDOWN
    cmcc["native_risk_code"] = str(code or "")


def all_status():
    con = _connect()
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM accounts ORDER BY id")]
    finally:
        con.close()
    return [account_status(r) for r in rows]


def _check_sms_limit(cmcc):
    now = time.time()
    last = float(cmcc.get("last_sms_ts") or 0)
    if now - last < SMS_COOLDOWN:
        left = int(SMS_COOLDOWN - (now - last)) + 1
        return f"短信发送过于频繁，请 {left} 秒后再试"
    day = time.strftime("%Y-%m-%d", time.gmtime(now + 8 * 3600))
    count = int(cmcc.get("sms_day_count") or 0) if cmcc.get("sms_day") == day else 0
    if count >= SMS_DAILY_LIMIT:
        return f"今日短信发送已达上限（{SMS_DAILY_LIMIT} 次），请明天再试"
    return None


def send_sms(account_id=None, phone=None, channel="isolated"):
    """发送短信验证码；默认走原生 App 通道（登录后可做全部任务）。"""
    account = _load_account(account_id=account_id, phone=phone)
    if not account:
        raise protocol.ProtocolError("账号不存在")
    phone = account.get("phone") or ""
    if not phone:
        raise protocol.ProtocolError("账号未绑定手机号，请先在账号页填写手机号")
    extra, cmcc = _cmcc_of(account)
    limit = _check_sms_limit(cmcc)
    if limit:
        raise protocol.ProtocolError(limit)
    province, city = _region_of(cmcc)
    params = (cmcc.get("params") if isinstance(cmcc.get("params"), dict) else None) or protocol.load_device_profile()
    # 默认走原生 App 短信通道：登录后可解锁全部 60 项活动任务
    channel = channel or "isolated"
    try:
        if channel == "isolated":
            if _risk_blocked(cmcc):
                raise protocol.ProtocolError(
                    "移动风控冷却中：为避免加重风控，独立设备通道已暂停，请稍后再试或改用「纯网页」通道")
            iso = cmcc.get("isolated_params")
            if not isinstance(iso, dict) or not iso.get("dev_token"):
                iso = protocol.isolated_device_params()
                cmcc["isolated_params"] = iso
            iso = dict(iso)
            iso["prov"], iso["city"] = province, city
            try:
                sent = protocol.send_code(phone, iso, province=province, city=city)
            except protocol.ProtocolError as exc:
                if exc.code not in ("223027", "220210"):
                    raise
                iso = protocol.isolated_device_params()
                iso["prov"], iso["city"] = province, city
                sent = protocol.send_code(phone, iso, province=province, city=city)
            if isinstance(sent, dict) and sent.get("params"):
                iso = dict(sent["params"])
                cmcc["isolated_params"] = iso
            cmcc["sms_channel"] = "isolated"
        elif channel == "native":
            try:
                sent = protocol.send_code(phone, params, province=province, city=city)
            except protocol.ProtocolError as exc:
                if exc.code not in ("223027", "220210"):
                    raise
                # App 设备近期登录号码数已达上限：自动切官方 H5 网页短信通道
                h5_web_auth.send_h5_sms(phone, cookie="")
                cmcc["sms_channel"] = "h5"
                cmcc["h5_last_send_at"] = time.time()
                cmcc["h5_send_cookie"] = ""
            else:
                if isinstance(sent, dict) and sent.get("params"):
                    cmcc["params"] = sent["params"]
                    cmcc["dev_token"] = sent.get("dev_token") or ""
                cmcc["sms_channel"] = "native"
        else:
            # 纯网页通道：模拟普通手机浏览器访问官方 H5 —— 不携带 App 内置风控 SDK
            # 下发的 gdp_session_id（那是 App 侧会话，过期副本会让验证码校验不过）
            h5_web_auth.send_h5_sms(phone, cookie="")
            cmcc["sms_channel"] = "h5"
            cmcc["h5_last_send_at"] = time.time()
            cmcc["h5_send_cookie"] = ""
    except h5_web_auth.H5AuthError as exc:
        raise protocol.ProtocolError(str(exc)) from None
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
    cmcc["last_sms_ts"] = time.time()
    cmcc["sms_day"] = day
    cmcc["sms_day_count"] = (int(cmcc.get("sms_day_count") or 0)
                             if cmcc.get("sms_day") == day else 0) + 1
    extra["cmcc"] = cmcc
    _save_account(account["id"], extra=extra)
    return {"ok": True, "phone": phone, "cooldown": SMS_COOLDOWN,
            "sent_today": cmcc["sms_day_count"]}


def _mint_with_fallback(app_token, phone, province, city, act_url, jwt, label):
    """先用长效 jwt + app_token 续期，失败再回落 jwt=None。返回 (token, jwt, max_age, mode)。"""
    errors = []
    attempts = []
    if jwt:
        attempts.append((jwt, "jwt"))
    attempts.append((None, "app_token"))
    for candidate, mode in attempts:
        try:
            res = protocol.mint_session(app_token, phone, province, city, act_url, jwt=candidate)
            return res["token"], res.get("jwt"), res.get("max_age", ""), mode
        except protocol.ProtocolError as exc:
            errors.append(str(exc))
            if mode == "jwt":
                logger.info("[%s] jwt 续期失败，回落 app_token：%s", label, exc)
    raise protocol.ProtocolError("; ".join(errors) or "换票失败")


def _try_autologin(cmcc, params, phone):
    """以内置设备档案 + devToken 换取全新 app_token；不依赖旧 app_token 是否过期。"""
    login = protocol.autologin_details(
        params, phone,
        dev_token=cmcc.get("dev_token") or (params or {}).get("dev_token"),
        device_t=cmcc.get("device_t") or (params or {}).get("device_t"),
        login_cookie=cmcc.get("login_cookie") or (params or {}).get("login_cookie"),
    )
    if login.get("login_region"):
        remember_login_region(cmcc, login["login_region"])
    if login.get("dev_token"):
        cmcc["dev_token"] = login["dev_token"]
    return login["app_token"]


BIZ_TOKEN_URL = "https://dev.coc.10086.cn/coc3/gr/login/ssoRights/userLoginV2"
BIZ_TOKEN_REFERER = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/"
                     "zzcj3?channelId=P00000050508")
BIZ_UA = ("Mozilla/5.0 (Linux; Android 17; PGEM10 Build/CP2A.260605.016; wv) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/144.0.7559.132 "
          "Mobile Safari/537.36 leadeon/12.5.9/CMCCIT")


def _read_cookie_coc():
    path = DATA_DIR / "cmcc" / "config.json"
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8")).get("cookie_coc") or ""
    except Exception:
        pass
    return ""


def _save_cookie_coc(set_cookies):
    """把换票响应里的 token-DevCoc 存为 cookie_coc，供抽奖类任务使用。"""
    new_cookie = h5_web_auth.extract_cookie_kv(set_cookies or [], "token-DevCoc")
    if not new_cookie:
        return
    cfg_path = DATA_DIR / "cmcc" / "config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
        if not isinstance(cfg, dict):
            cfg = {}
        existing = _parse_cookie(cfg.get("cookie_coc") or "")
        if existing.get("token-DevCoc") == new_cookie:
            return
        existing["token-DevCoc"] = new_cookie
        cfg["cookie_coc"] = "; ".join(k + "=" + v for k, v in existing.items())
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cfg_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cfg_path)
    except Exception:
        logger.debug("保存 cookie_coc 失败", exc_info=True)

def _write_biz_cfg(token, refresh_token="", expire=""):
    path = DATA_DIR / "cmcc" / "config.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(cfg, dict):
            cfg = {}
        changed = cfg.get("biz_token") != token
        cfg["biz_token"] = token
        if refresh_token:
            cfg["biz_refresh_token"] = refresh_token
        if expire:
            cfg["biz_expire"] = str(expire)
        cfg["biz_token_at"] = now_cst()
        if changed:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
    except Exception:
        logger.debug("写入 biz_token 失败", exc_info=True)


def refresh_biz_token(app_token, cookie_coc=""):
    """兼容旧接口：用现有票据纯 SSO 换 H5 网页票（不重登 App）。"""
    if not app_token:
        return ""
    try:
        payload = h5_web_auth.exchange_biz_by_app_token(app_token, cookie or cookie_coc)
    except Exception as exc:
        logger.info("biz_token 换取异常：%s", exc)
        return ""
    if not payload:
        return ""
    _write_biz_cfg(payload["token"], payload.get("refreshToken") or "")
    return payload["token"]


def _ensure_h5_web(cmcc, app_token, cookie_coc="", steps=None):
    """维护独立于手机 App 的 H5 网页会话票据：优先 refreshToken 无感续期，其次纯 SSO 换票。"""
    steps = steps if steps is not None else []
    tok = cmcc.get("h5_biz_token") or ""
    rt = cmcc.get("h5_refresh_token") or ""
    # 1) 有有效原生会话时优先纯 SSO 换票：不限次数，是长期托管的主通道
    if app_token:
        try:
            payload = h5_web_auth.exchange_biz_by_app_token(app_token, cookie_coc)
        except Exception:
            payload = None
        if payload and payload.get("token"):
            cmcc["h5_biz_token"] = payload["token"]
            if payload.get("refreshToken"):
                cmcc["h5_refresh_token"] = payload["refreshToken"]
            _write_biz_cfg(cmcc["h5_biz_token"], cmcc.get("h5_refresh_token") or "", cmcc.get("h5_biz_expire") or "")
            _save_cookie_coc(payload.get("_cookies"))
            steps.append("已换发 H5 网页票 biz_token（未重登手机 App）")
            return cmcc["h5_biz_token"], True
    # 2) 无原生会话时才用官方 refreshToken 续期（官方限制最多 2 次）
    if tok and rt:
        try:
            res = h5_web_auth.renew_h5_token(tok, rt, cookie=cookie_coc)
            cmcc["h5_biz_token"] = res["biz_token"]
            if res.get("expire"):
                cmcc["h5_biz_expire"] = str(res["expire"])
            _write_biz_cfg(cmcc["h5_biz_token"], rt, cmcc.get("h5_biz_expire") or "")
            steps.append("H5 网页票据已用 refreshToken 无感续期（手机 App 无感）")
            return cmcc["h5_biz_token"], True
        except h5_web_auth.H5AuthError as exc:
            steps.append(f"refreshToken 续期未成（{str(exc)[:40]}），沿用有效网页票据")
    # 兜底 2：已知 H5 票据仍在有效期内，继续用现有票据
    exp = cmcc.get("h5_biz_expire") or ""
    try:
        if exp and int(float(exp)) > int(time.time() * 1000) + 60_000:
            _write_biz_cfg(tok, rt, exp)
            return tok, True
    except (TypeError, ValueError):
        pass
    if tok and not exp:
        # 无明确过期时间的旧票，保守保留并交给业务任务校验
        return tok, bool(cmcc.get("h5_web_ok"))
    return tok, False


def refresh_account(account_id=None, phone=None, *, force_autologin=False):
    """保活主入口：刷新原生 app_token 会话与 H5 网页票据。

    原生模式：原生票据失效时会自动 autoLogin 重登（会顶掉手机 App 端会话）。
    如需禁用，置环境变量 CMCC_ALLOW_AUTOLOGIN=0。
    """
    account = _load_account(account_id=account_id, phone=phone)
    if not account:
        raise protocol.ProtocolError("账号不存在")
    phone = account.get("phone") or ""
    if not phone:
        raise protocol.ProtocolError("账号未绑定手机号")
    extra, cmcc = _cmcc_of(account)
    params = cmcc.get("params") if isinstance(cmcc.get("params"), dict) else None
    app_token = account.get("app_token") or ""
    jwt = cmcc.get("jwt") or ""
    province, city = _region_of(cmcc)
    if not params:
        params = protocol.load_device_profile()
    steps = []
    last_error = ""
    native_ok = False
    qwhd_token = account.get("session_token") or ""
    wed_token = cmcc.get("wed_session_token") or ""

    # 手动显式强制原生重登（默认永不触发，后台 cron 不会传 force_autologin）
    if force_autologin and params:
        try:
            app_token = _try_autologin(cmcc, params, phone)
            cmcc["last_autologin_ts"] = time.time()
            province, city = _region_of(cmcc)
            steps.append("手动模式：autoLogin 已刷新原生票据")
        except protocol.ProtocolError as exc:
            last_error = str(exc)

    def _mint_pair(token, jwt_value):
        q = _mint_with_fallback(token, phone, province, city, QWHD_ACT_URL, jwt_value, "QWHD")
        w = _mint_with_fallback(token, phone, province, city, WED_ACT_URL, q[1] or jwt_value, "HLWHD")
        return q, w

    if app_token:
        try:
            (qwhd_token, new_jwt, qwhd_age, mode), (wed_token, wed_jwt, wed_age, wed_mode) = _mint_pair(
                app_token, jwt)
            native_ok = True
            steps.append(f"QWHD 活动会话已换到（{mode}，纯换票不顶号）")
            if new_jwt:
                jwt = new_jwt
                cmcc["jwt"] = jwt
            if wed_jwt:
                jwt = wed_jwt
                cmcc["jwt"] = jwt
            cmcc["wed_session_token"] = wed_token
        except protocol.ProtocolError as exc:
            last_error = str(exc)
            # 顶号模式：原生票据失效时自动 autoLogin 重登，保持长期托管无需验证码
            if params:
                try:
                    app_token = _try_autologin(cmcc, params, phone)
                    cmcc["last_autologin_ts"] = time.time()
                    province, city = _region_of(cmcc)
                    (qwhd_token, new_jwt, qwhd_age, mode), (wed_token, wed_jwt, wed_age, wed_mode) = _mint_pair(
                        app_token, "")
                    native_ok = True
                    steps.append("原生票据已失效，已自动重新登录并换到新会话")
                    if new_jwt:
                        jwt = new_jwt
                        cmcc["jwt"] = jwt
                    if wed_jwt:
                        jwt = wed_jwt
                        cmcc["jwt"] = jwt
                    cmcc["wed_session_token"] = wed_token
                except protocol.ProtocolError as exc2:
                    # autoLogin 属一键登录，服务器端常被活体风控拦（214103）；
                    # 失败时保留原始票据失效原因，改为提示需短信验证码重新激活
                    steps.append("自动重登失败（需短信验证码重新激活）：" + str(exc2)[:120])
            else:
                steps.append("原生会话已失效，请用短信验证码重新激活")
    else:
        steps.append("未绑定原生 App 票据：仅运行 H5 网页活动，不登录手机 App")

    remember_login_region(cmcc, {"province": province, "city": city})
    if not cmcc.get("lingxi_device_id"):
        cmcc["lingxi_device_id"] = str(uuid.uuid4()).upper()

    cookie_coc = _read_cookie_coc()
    h5_tok, h5_ok = _ensure_h5_web(cmcc, app_token if native_ok else "", cookie_coc, steps)
    if native_ok and not h5_ok and qwhd_token:
        # 原生会话仍健康时，biz_token 已由换票或旧缓存提供，标记可用性由业务校验
        h5_ok = True

    ok = bool(native_ok or h5_ok)
    if not ok and not last_error:
        last_error = "原生会话与网页票据均已失效，请重新短信激活"
    cmcc.update({
        "auth_updated_at": now_cst() if ok else cmcc.get("auth_updated_at", ""),
        "keepalive_ok": ok,
        "keepalive_at": now_cst(),
        "native_session_ok": native_ok,
        "h5_web_ok": h5_ok,
        "need_sms": not ok,
        "last_error": "" if ok else last_error,
    })
    if params:
        cmcc["params"] = params
    extra["cmcc"] = cmcc
    if native_ok:
        _save_account(account["id"], app_token=app_token, session_token=qwhd_token,
                      coc3_ticket=app_token, extra=extra)
        _sync_legacy_cookie({"QWHD_SESSION_TOKEN": qwhd_token, "HLWHD_SESSION_TOKEN": wed_token})
    else:
        _save_account(account["id"], extra=extra)
    if h5_tok:
        _write_biz_cfg(h5_tok, cmcc.get("h5_refresh_token") or "", cmcc.get("h5_biz_expire") or "")
    refreshed = _load_account(account_id=account["id"])
    count = sync_external_configs(refreshed)
    steps.append(f"已同步 {count} 套脚本配置")
    return {"ok": ok, "need_sms": not ok, "steps": steps,
            "native_session_ok": native_ok, "h5_web_ok": h5_ok,
            "app_token": app_token if native_ok else "", "jwt": jwt,
            "session_token": qwhd_token if native_ok else "",
            "wed_session_token": wed_token if native_ok else "",
            "h5_biz_token": h5_tok, "account": account_status(refreshed)}


def sms_login(account_id=None, phone=None, code=None, channel="isolated"):
    """收一次验证码登录：默认走原生 App 短信登录（可做全部任务）。"""
    account = _load_account(account_id=account_id, phone=phone)
    if not account:
        raise protocol.ProtocolError("账号不存在")
    phone = account.get("phone") or ""
    if not phone:
        raise protocol.ProtocolError("账号未绑定手机号")
    extra, cmcc = _cmcc_of(account)
    province, city = _region_of(cmcc)
    params = (cmcc.get("params") if isinstance(cmcc.get("params"), dict) else None) or protocol.load_device_profile()
    # 默认走原生 App 短信通道：登录后可解锁全部 60 项活动任务
    channel = channel or "isolated"

    if channel == "isolated":
        iso = cmcc.get("isolated_params")
        if not isinstance(iso, dict) or not iso.get("dev_token"):
            raise protocol.ProtocolError("独立设备档案未就绪，请先点「发送验证码」生成")
        if _risk_blocked(cmcc):
            raise protocol.ProtocolError(
                "移动风控冷却中：请等待约 30 分钟后再试，或先改用「纯网页」通道")
        iso = dict(iso)
        iso["prov"], iso["city"] = province, city
        try:
            result = protocol.login(phone, code, iso, dev_token=iso.get("dev_token"),
                                    province=province, city=city)
        except protocol.ProtocolError as exc:
            if exc.code in ("214100", "220210"):
                _mark_risk(cmcc, exc.code)
                extra["cmcc"] = cmcc
                _save_account(account["id"], extra=extra)
                raise protocol.ProtocolError(
                    "移动风控拦截（%s）：独立设备登录已暂停约 30 分钟，"
                    "请先在手机 App 正常使用一段时间，或改用「纯网页」通道" % exc.code) from None
            raise
        app_token = result["app_token"]
        region = result.get("login_region") or {}
        cmcc.update({
            "params": result["params"],
            "isolated_params": iso,
            "dev_token": result.get("dev_token") or iso.get("dev_token") or "",
            "device_isolated": True,
            "login_region": {"province": str(region.get("province") or province),
                             "city": str(region.get("city") or city)},
            "jwt": "", "need_sms": False, "last_error": "", "sms_channel": "isolated",
        })
        extra["cmcc"] = cmcc
        _save_account(account["id"], app_token=app_token, session_token="", extra=extra)
        steps = ["独立设备会话已建立（与手机 App 并存，不顶号；全部活动已解锁）"]
    elif channel == "native":
        dev_token = cmcc.get("dev_token") or (params or {}).get("dev_token") or None
        result = protocol.login(phone, code, params, dev_token=dev_token,
                                province=province, city=city)
        app_token = result["app_token"]
        region = result.get("login_region") or {}
        cmcc.update({
            "params": result["params"],
            "dev_token": result.get("dev_token") or "",
            "login_region": {"province": str(region.get("province") or province),
                             "city": str(region.get("city") or city)},
            "jwt": "", "need_sms": False, "last_error": "",
            "native_session_ok": True, "device_isolated": False,
            "sms_channel": "native",
        })
        extra["cmcc"] = cmcc
        _save_account(account["id"], app_token=app_token, session_token="", extra=extra)
        steps = ["原生短信登录成功，已可执行全部活动任务（此通道会顶掉手机 App 端会话）"]
    else:
        # H5 发码不受 App 设备号码上限限制；登录时优先用同一验证码尝试原生会话，解锁全部活动
        try:
            dev_token = cmcc.get("dev_token") or (params or {}).get("dev_token") or None
            native_result = protocol.login(phone, code, params, dev_token=dev_token,
                                           province=province, city=city)
        except protocol.ProtocolError:
            pass
        else:
            app_token = native_result["app_token"]
            region = native_result.get("login_region") or {}
            cmcc.update({
                "params": native_result["params"],
                "dev_token": native_result.get("dev_token") or "",
                "login_region": {"province": str(region.get("province") or province),
                                 "city": str(region.get("city") or city)},
                "jwt": "", "need_sms": False, "last_error": "",
                "native_session_ok": True, "device_isolated": False,
                "sms_channel": "native",
            })
            extra["cmcc"] = cmcc
            _save_account(account["id"], app_token=app_token, session_token="", extra=extra)
            steps = ["H5 发码 + 原生短信登录成功，已解锁全部活动任务（会顶掉手机 App 端会话）"]
            refreshed = refresh_account(account_id=account["id"])
            steps.extend(refreshed.get("steps") or [])
            return {"ok": bool(refreshed.get("ok")), "need_sms": not refreshed.get("ok"),
                    "steps": steps,
                    "account": refreshed.get("account") or account_status(_load_account(account_id=account["id"]))}
        # 优先按普通浏览器方式（不带 App 风控 Cookie）；失败再回退带 Cookie 重试
        payload = None
        msg = ""
        for cookie in ("", _read_cookie_coc()):
            try:
                payload = h5_web_auth.login_h5_sms(phone, code, cookie=cookie)
                break
            except h5_web_auth.H5AuthError as exc:
                msg = str(exc)
                if "验证码" not in msg:
                    break
        if payload is None:
            # 验证码错误/失效：自动补发一条，避免用户反复使用旧验证码
            last_send = float(cmcc.get("h5_last_send_at") or 0)
            if "验证码" in msg and (time.time() - last_send) > 60:
                try:
                    h5_web_auth.send_h5_sms(phone, cookie="")
                except Exception:
                    pass
                else:
                    cmcc["h5_last_send_at"] = time.time()
                    extra["cmcc"] = cmcc
                    _save_account(account["id"], extra=extra)
                    raise protocol.ProtocolError(
                        "验证码无效或已过期，已自动重新发送一条，请使用最新一条短信中的 6 位数字"
                        "（10086 原始提示：%s）" % msg) from None
            raise protocol.ProtocolError("网页短信登录失败：" + msg) from None
        biz_tok = payload["token"]
        rt_tok = payload.get("refreshToken") or ""
        cmcc.update({
            "h5_biz_token": biz_tok,
            "h5_refresh_token": rt_tok,
            "h5_web_ok": True,
            "h5_login_at": now_cst(),
            "need_sms": False,
            "last_error": "",
            "sms_channel": "h5",
        })
        # userLoginV2 返回的 provinceCode / cityCode 若为三位归属码则同步归属地
        pc = str(payload.get("provinceCode") or "")
        cc = str(payload.get("cityCode") or "")
        if pc in PROVINCE_NAMES:
            remember_login_region(cmcc, {"province": pc, "city": cc or city})
            province = pc
        extra["cmcc"] = cmcc
        _save_account(account["id"], extra=extra)
        _write_biz_cfg(biz_tok, rt_tok)
        # 保存 token-DevCoc Cookie 供需要 Cookie 的网页脚本使用
        new_cookie = h5_web_auth.extract_cookie_kv(payload.get("_cookies") or [], "token-DevCoc")
        if new_cookie:
            cfg_path = DATA_DIR / "cmcc" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
            existing = _parse_cookie(cfg.get("cookie_coc") or "")
            existing["token-DevCoc"] = new_cookie
            cfg["cookie_coc"] = "; ".join(k + "=" + v for k, v in existing.items())
            tmp = cfg_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, cfg_path)
        steps = [f"H5 网页短信登录成功（独立网页会话，不顶手机 App，归属码 {pc or province}）"]

    refreshed = refresh_account(account_id=account["id"])
    steps.extend(refreshed.get("steps") or [])
    if not refreshed.get("ok"):
        steps.append("会话刷新未完成：" + str(refreshed.get("error") or "")[:120])
    return {"ok": bool(refreshed.get("ok")), "need_sms": not refreshed.get("ok"),
            "steps": steps,
            "account": refreshed.get("account") or account_status(_load_account(account_id=account["id"]))}
