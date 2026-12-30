#!/usr/bin/env python3
"""登录换票：设备档案 autoLogin → app_token → 换 QWHD / HLWHD 活动会话。

由面板账号任务调用，环境变量由 runner 注入：
  ACCOUNT_ID / ACCOUNT_PHONE / ACCOUNT_APP_TOKEN / ACCOUNT_SESSION_TOKEN / ACCOUNT_EXTRA
账号 extra.cmcc.params 需先通过 tools/import_har.py 从 App 登录 HAR 导入（含 xk）。

写入：
  panel.db  accounts.app_token / session_token / extra.cmcc.{login_region,wed_session_token,auth_updated_at}
  data/cmcc/config.json  cookie(QWHD_SESSION_TOKEN + HLWHD_SESSION_TOKEN + 保留旧键) / cookie_updated_at
"""

import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "server"))

from cmcc import protocol  # noqa: E402

WED_ACT_URL = ("https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/1024101716"
               "?pageId=1849008675699650560&channelId=P00000093619")
QWHD_ACT_URL = protocol.DEFAULT_ACT_URL


def now_cst():
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.gmtime(time.time() + 8 * 3600))


def data_dir():
    return os.environ.get("PANEL_DATA_DIR") or os.path.join(ROOT, "data")


def parse_cookie(text):
    out = {}
    for part in str(text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def save_legacy_cookie(tokens):
    """把换到的两张活动票合并进旧脚本用的 data/cmcc/config.json。"""
    path = os.path.join(data_dir(), "cmcc", "config.json")
    if not os.path.isfile(path):
        return "未找到 " + path
    with open(path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cookie = parse_cookie(cfg.get("cookie"))
    cookie.update(tokens)
    cfg["cookie"] = "; ".join(k + "=" + v for k, v in cookie.items())
    cfg["cookie_updated_at"] = now_cst()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return "config.json cookie 键：" + ", ".join(sorted(cookie))


def save_db(account_id, phone, app_token, session_token, extra):
    db = os.path.join(data_dir(), "panel.db")
    con = sqlite3.connect(db, timeout=15)
    try:
        con.execute("PRAGMA busy_timeout=15000")
        fields = ["extra=?"]
        args = [json.dumps(extra, ensure_ascii=False)]
        if app_token:
            fields.append("app_token=?")
            args.append(app_token)
        if session_token:
            fields.append("session_token=?")
            args.append(session_token)
        if phone:
            fields.append("phone=?")
            args.append(phone)
        args.append(account_id)
        con.execute("UPDATE accounts SET " + ",".join(fields) + " WHERE id=?", args)
        con.commit()
    finally:
        con.close()


def mint_one(label, app_token, phone, province, city, act_url, jwt=None):
    res = protocol.mint_session(app_token, phone, province, city, act_url, jwt=jwt)
    token = res["token"]
    print("[%s] 活动会话已换到：%d 字节，Max-Age=%s" % (label, len(token), res.get("max_age") or "?"))
    return token, res.get("jwt")


def main():
    phone = os.environ.get("ACCOUNT_PHONE", "").strip()
    account_id = os.environ.get("ACCOUNT_ID") or os.environ.get("PANEL_ACCOUNT_ID") or ""
    try:
        extra = json.loads(os.environ.get("ACCOUNT_EXTRA") or "{}")
    except ValueError:
        extra = {}
    cmcc_extra = extra.get("cmcc") if isinstance(extra.get("cmcc"), dict) else {}
    params = cmcc_extra.get("params")
    env_app_token = os.environ.get("ACCOUNT_APP_TOKEN", "").strip()
    has_profile = isinstance(params, dict) and bool(params.get("xk"))
    if not has_profile and not env_app_token:
        print("[[SUMMARY]] 换票失败：账号既没有设备档案也没有 app_token，先用 tools/import_har.py 导入 App 登录 HAR")
        return 2
    if not phone:
        print("[[SUMMARY]] 换票失败：账号缺少手机号")
        return 2
    from cmcc import keepalive
    try:
        res = keepalive.refresh_account(account_id=account_id or None, phone=phone)
        if res.get("ok"):
            print("[长效续期] " + " | ".join(res.get("steps") or []))
            print("[[SUMMARY]] 换票成功（长效 JWT）：app_token %d B，QWHD %d B，HLWHD %d B" % (
                len(res.get("app_token") or ""), len(res.get("session_token") or ""),
                len(res.get("wed_session_token") or "")))
            return 0
        print("[长效续期] 未完成：" + str(res.get("error") or "") + "，尝试回退 autoLogin")
    except Exception as exc:
        print("[长效续期] 异常：" + str(exc)[:120] + "，尝试回退 autoLogin")
    try:
        region = {}
        if has_profile:
            print("[步骤] autoLogin（设备 %s，手机 %s）" % (str(params.get("imei") or "?")[:8], phone[-4:].rjust(11, "*")))
            try:
                login = protocol.autologin_details(params, phone)
                app_token = login["app_token"]
                region = login.get("login_region") or {}
                print("[autoLogin] 成功：app_token %d 字节" % len(app_token))
            except Exception as exc:
                if not env_app_token:
                    raise
                app_token = env_app_token
                region = {}
                print("[autoLogin] 未通过（%s），回退使用已有 app_token（%d 字节）" % (str(exc)[:120], len(app_token)))
        else:
            app_token = env_app_token
            print("[步骤] 使用已有 app_token（%d 字节），跳过 autoLogin" % len(app_token))
        stored_region = cmcc_extra.get("login_region") if isinstance(cmcc_extra.get("login_region"), dict) else {}
        province = str(region.get("province") or stored_region.get("province") or "")
        city = str(region.get("city") or stored_region.get("city") or "")
        if not province or not city:
            print("[[SUMMARY]] 换票失败：缺少归属省市（extra.cmcc.login_region）")
            return 2
        jwt = cmcc_extra.get("jwt") or ""
        wed_token, wed_jwt = mint_one("HLWHD", app_token, phone, province, city, WED_ACT_URL, jwt=jwt)
        jwt = wed_jwt or jwt
        qwhd_token, qwhd_jwt = mint_one("QWHD", app_token, phone, province, city, QWHD_ACT_URL, jwt=jwt)
        jwt = qwhd_jwt or jwt
        if jwt:
            cmcc_extra["jwt"] = jwt
        cmcc_extra["login_region"] = {"province": province, "city": city}
        if params:
            cmcc_extra["params"] = params
        cmcc_extra["wed_session_token"] = wed_token
        cmcc_extra["auth_updated_at"] = now_cst()
        extra["cmcc"] = cmcc_extra
        if account_id:
            save_db(account_id, phone, app_token, qwhd_token, extra)
            print("[写入] panel.db：app_token / session_token 已更新")
        else:
            print("[跳过] 无 ACCOUNT_ID，未写 panel.db")
        msg = save_legacy_cookie({"QWHD_SESSION_TOKEN": qwhd_token, "HLWHD_SESSION_TOKEN": wed_token})
        print("[写入] " + msg)
        print("[[SUMMARY]] 换票成功：app_token %d B，QWHD %d B，HLWHD %d B，归属 %s/%s" % (
            len(app_token), len(qwhd_token), len(wed_token), province, city))
        return 0
    except protocol.ProtocolError as exc:
        print("[失败] " + str(exc) + ("（code=%s）" % exc.code if getattr(exc, "code", None) else ""))
        print("[[SUMMARY]] 换票失败：" + str(exc))
        return 1
    except Exception as exc:
        print("[失败] %s: %s" % (type(exc).__name__, exc))
        print("[[SUMMARY]] 换票失败：" + str(exc)[:200])
        return 1


if __name__ == "__main__":
    sys.exit(main())
