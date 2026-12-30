"""统一自动换票与凭证自愈模块。

为所有 CMCC 活动脚本与 Runner 调度提供自动免密换票、会话保活、持久化同步与执行重试支持：
1. 提取当前账号环境凭据与设备档案（params）
2. 当 app_token 缺失或过期时，自动调用官方免密 autologin_details 换取全新原生票据
3. 当 session_token 缺失或过期时，自动调用 mint_session 换取当前活动的最新票据
4. 换票成功后自动回写环境变量与 SQLite 数据库持久化
5. 支持异常拦截并自动换票重试
"""

import datetime
import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from .login_region import remember_login_region

logger = logging.getLogger(__name__)

DB_PATH = Path(os.environ.get("PANEL_DATA_DIR") or (Path(__file__).resolve().parents[2] / "data")) / "panel.db"


def parse_context():
    """解析当前环境变量中的账号凭证与设备参数。"""
    phone = os.environ.get("ACCOUNT_PHONE")
    app_token = os.environ.get("ACCOUNT_APP_TOKEN")
    session_token = os.environ.get("ACCOUNT_SESSION_TOKEN") or os.environ.get("QWHD_SESSION_TOKEN")
    extra_str = os.environ.get("ACCOUNT_EXTRA") or "{}"
    try:
        extra = json.loads(extra_str) if isinstance(extra_str, str) else {}
    except Exception:
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    profile = extra.get("cmcc") if isinstance(extra, dict) else {}
    if not isinstance(profile, dict):
        profile = {}
    remember_login_region(profile)
    params = profile.get("params") if isinstance(profile, dict) else None
    return {
        "account_id": os.environ.get("ACCOUNT_ID") or os.environ.get("PANEL_ACCOUNT_ID"),
        "phone": phone,
        "app_token": app_token,
        "session_token": session_token,
        "extra": extra,
        "profile": profile,
        "params": params,
    }


def persist_tokens(phone, app_token=None, session_token=None, login_region=None, auth_updated_at=None,
                   jwt=None):
    """将最新票据写回本地数据库以供后续任务复用。"""
    path = Path(os.environ["PANEL_DATA_DIR"]) / "panel.db" if os.environ.get("PANEL_DATA_DIR") else DB_PATH
    if not phone or not path.exists():
        return
    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=10)
        conn.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
        account_id = parse_context()["account_id"]
        if account_id and "id" in columns:
            where, values = "id = ? AND phone = ?", (account_id, phone)
        else:
            # A phone can have several device profiles.  Never overwrite them
            # all when a standalone script has no explicit account identity.
            if conn.execute("SELECT count(*) FROM accounts WHERE phone = ?", (phone,)).fetchone()[0] != 1:
                return False
            where, values = "phone = ?", (phone,)
        if conn.execute("SELECT count(*) FROM accounts WHERE " + where, values).fetchone()[0] != 1:
            return False
        updates = {}
        if app_token:
            updates["app_token"] = app_token
            updates["session_token"] = session_token or ""
        elif session_token:
            updates["session_token"] = session_token
        if (isinstance(login_region, dict) or app_token and auth_updated_at or jwt) and "extra" in columns:
            raw = conn.execute("SELECT extra FROM accounts WHERE " + where, values).fetchone()[0]
            extra = json.loads(raw or "{}")
            if not isinstance(extra, dict):
                return False
            profile = extra.get("cmcc") or {}
            if not isinstance(profile, dict):
                return False
            if isinstance(login_region, dict):
                remember_login_region(profile, login_region)
            if jwt:
                profile["jwt"] = jwt
            if app_token and auth_updated_at:
                profile["updated_at"] = auth_updated_at
                profile["last_error"] = ""
            extra["cmcc"] = profile
            updates["extra"] = json.dumps(extra, ensure_ascii=False)
        if not updates:
            return False
        assignments = ", ".join(key + " = ?" for key in updates)
        conn.execute("UPDATE accounts SET " + assignments + " WHERE " + where,
                     tuple(updates.values()) + values)
        conn.commit()
        return True
    except (sqlite3.Error, ValueError, TypeError):
        logger.debug("保存当前账号票据失败，未修改其它账号")
        return False
    finally:
        if conn is not None:
            conn.close()


def is_authentication_error(error):
    """Refresh only an explicit expired/missing session, never account restrictions."""
    from .activities import ActivityNetworkError
    from .execution import NetworkFailure

    if isinstance(error, (ActivityNetworkError, NetworkFailure, OSError)):
        return False
    code = str(getattr(error, "code", ""))
    non_refreshable = ("213213", "223104", "420000")
    if code in non_refreshable:
        return False
    message = str(error)
    if any(blocked in message for blocked in non_refreshable):
        return False
    if code == "410000" or re.search(r"\bretCode\s*=\s*410000\b", message):
        return True
    return any(word in message for word in (
        "登录状态已过期", "会话已失效", "登录已失效", "登录失效", "登录状态失效",
        "原生会话暂不可用",
        "未接受原生登录会话", "未返回有效活动票据", "缺少活动会话", "未登录",
        "请在账号页换票", "请先在账号页刷新登录",
    )) or re.search(r"\bHTTP\s+401\b", message) is not None


def save_activity_session(token, entry_url):
    """Persist a minted session in its own activity hub for the current account."""
    from .activities import ActivityError

    if not isinstance(token, str) or not token.strip() or any(char in token for char in "\r\n;"):
        raise ActivityError("换票未返回有效活动票据")
    if urlsplit(entry_url).path.startswith("/hlwyxhdhub/"):
        os.environ["ACCOUNT_HLW_SESSION_TOKEN"] = token
    else:
        os.environ["ACCOUNT_SESSION_TOKEN"] = token
        os.environ["QWHD_SESSION_TOKEN"] = token
        persist_tokens(os.environ.get("ACCOUNT_PHONE"), session_token=token)
    return token


def auto_refresh_app_token():
    """优先走长效 JWT 保活自动续期；失败再尝试原生 autoLogin。"""
    ctx = parse_context()
    phone, params = ctx["phone"], ctx["params"]
    if not phone:
        return None
    if os.environ.get("PANEL_TASK_ID"):
        print("[步骤] 刷新 App 登录票据（长效续期）", flush=True)
        print("[[AUTH_REFRESH_STARTED]]", flush=True)
    from . import keepalive
    try:
        res = keepalive.refresh_account(account_id=ctx.get("account_id"), phone=phone)
        if res.get("ok") and res.get("app_token"):
            new_app_token = res["app_token"]
            os.environ["ACCOUNT_APP_TOKEN"] = new_app_token
            if res.get("session_token"):
                os.environ["ACCOUNT_SESSION_TOKEN"] = res["session_token"]
                os.environ["QWHD_SESSION_TOKEN"] = res["session_token"]
            os.environ.pop("ACCOUNT_HLW_SESSION_TOKEN", None)
            acc = res["account"]
            region = remember_login_region(ctx["profile"],
                                           {"province": acc.get("province"), "city": acc.get("city")})
            updated_at = datetime.datetime.now(
                datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")
            ctx["profile"].update(jwt=res.get("jwt") or "", wed_session_token=res.get("wed_session_token") or "",
                                  updated_at=updated_at, last_error="", need_sms=False)
            ctx["extra"]["cmcc"] = ctx["profile"]
            os.environ["ACCOUNT_EXTRA"] = json.dumps(ctx["extra"], ensure_ascii=False)
            if os.environ.get("PANEL_TASK_ID"):
                print("[确认] 长效 JWT 续期成功：" + " | ".join(res.get("steps") or []), flush=True)
            return new_app_token
        if os.environ.get("PANEL_TASK_ID"):
            print("[凭据] 长效续期失败，需短信验证码：" + str(res.get("error") or "")[:120], flush=True)
    except Exception as exc:
        logger.debug("长效续期失败（%s）", type(exc).__name__)

    if os.environ.get("PANEL_TASK_ID"):
        print("[凭据] 自动重登未成功，请检查账号状态或重新短信激活", flush=True)
    return None


def auto_refresh_session_token(entry_url=None):
    """先保证 app_token 最新，再调用 mint_session 换取当前活动的最新 session_token。"""
    ctx = parse_context()
    phone, profile = ctx["phone"], ctx["profile"]
    if not phone:
        return None
    app_token = ctx["app_token"] or auto_refresh_app_token()
    entry_url = entry_url or profile.get("act_url")
    if not entry_url:
        from cmcc.protocol import DEFAULT_ACT_URL
        entry_url = DEFAULT_ACT_URL

    from cmcc.protocol import mint_session
    for attempt in range(2):
        if not app_token:
            return None
        profile = parse_context()["profile"]
        province, city = profile.get("province"), profile.get("city")
        if not province or not city:
            return None
        try:
            if os.environ.get("PANEL_TASK_ID"):
                print("[步骤] 获取活动会话票据", flush=True)
            mint_res = mint_session(app_token, phone, province, city, entry_url,
                                    jwt=profile.get("jwt"))
            new_token = mint_res.get("token")
            if new_token:
                if mint_res.get("jwt"):
                    profile["jwt"] = mint_res["jwt"]
                    persist_tokens(phone, jwt=mint_res["jwt"])
                # HLW and QWHD are independent sessions.  A Wednesday task must
                # not replace the main sign-in token used by later scripts.
                return save_activity_session(new_token, entry_url)
            return None
        except Exception as exc:
            if attempt == 0 and is_authentication_error(exc):
                app_token = auto_refresh_app_token()
                continue
            logger.debug("获取活动会话失败（%s）", type(exc).__name__)
            return None
    return None


def ensure_app_token():
    """获取有效的 app_token；若环境变量中为空，自动执行官方免密换票。"""
    ctx = parse_context()
    token = ctx["app_token"]
    if token and token.strip():
        return token
    return auto_refresh_app_token()


def ensure_session_token(entry_url=None):
    """获取有效的 session_token；若环境变量中为空，自动执行官方换票。"""
    ctx = parse_context()
    if entry_url is not None:
        return auto_refresh_session_token(entry_url)
    token = ctx["session_token"]
    if token and token.strip():
        return token
    return auto_refresh_session_token(entry_url)


def run_with_token_retry(target_func, is_coc=False, entry_url=None):
    """
    运行活动函数并自动拦截会话失效异常，自动刷新票据后重试一次。
    """
    try:
        return target_func()
    except Exception as exc:
        from .activities import ActivityNetworkError
        from .execution import business_write_started
        if isinstance(exc, ActivityNetworkError) or business_write_started():
            raise
        if is_authentication_error(exc):
            if os.environ.get("PANEL_TASK_ID"):
                print("[凭据] 登录会话不可用，自动刷新当前账号凭据", flush=True)
            if is_coc:
                new_tok = auto_refresh_app_token()
            else:
                new_tok = auto_refresh_session_token(entry_url)
            if new_tok:
                if os.environ.get("PANEL_TASK_ID"):
                    print("[重试] 业务步骤尚未开始，使用新凭据重新执行", flush=True)
                return target_func()
            if os.environ.get("PANEL_TASK_ID"):
                print("[凭据] 自动刷新未成功，保留本次失败结果", flush=True)
        raise
