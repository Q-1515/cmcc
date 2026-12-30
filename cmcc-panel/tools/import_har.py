#!/usr/bin/env python3
"""把 ProxyPin 导出的 App 登录 HAR 解密并写入账号 extra.cmcc.params（含 xk）。

用法：
  python3 tools/import_har.py <HAR 文件> --phone 157****7734   # 按手机号匹配账号
  python3 tools/import_har.py <HAR 文件> --account-id 1        # 或按账号 ID
  python3 tools/import_har.py <HAR 文件> --show-only           # 只预览，不写库
环境变量 PANEL_DATA_DIR 可指定 data 目录（默认 <项目>/data）。
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from cmcc import protocol  # noqa: E402

PHONE_RE = re.compile(r"1\d{10}")
DROP_PARAM_KEYS = ("phone", "province_code", "city_code", "host", "ticketID",
                   "jsessionid", "uid")
DROP_REQ_KEYS = ("cellNum", "verifyCode", "devToken", "randCode", "t")


class HarError(Exception):
    pass


def device_params(raw):
    params = json.loads(json.dumps(raw))
    for key in DROP_PARAM_KEYS:
        params.pop(key, None)
    req = params.get("reqBody") or {}
    if not isinstance(req, dict):
        raise HarError("reqBody 不是对象")
    for key in DROP_REQ_KEYS:
        req.pop(key, None)
    params["reqBody"] = req
    if "t" in params:
        params["t"] = ""
    return params


def parse_har(text):
    try:
        har = json.loads(str(text).lstrip("\ufeff"))
    except ValueError:
        raise HarError("HAR 不是有效 JSON，请导出含请求体的完整 HAR")
    log = har.get("log") if isinstance(har, dict) else None
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        raise HarError("HAR 缺少 log.entries")
    for entry in sorted((r for r in entries if isinstance(r, dict)),
                        key=lambda r: r.get("startedDateTime", ""), reverse=True):
        request = entry.get("request") or {}
        url = urllib.parse.urlsplit(request.get("url") or "")
        body = (request.get("postData") or {}).get("text")
        if (url.hostname != "client.app.coc.10086.cn" or not body
                or not re.search(r"/uam\w*login/", url.path, re.I)):
            continue
        try:
            params = protocol.decrypt_request_body(body)
        except protocol.ProtocolError:
            continue
        if not params.get("xk"):
            continue
        phone = str(params.get("tel") or "")
        try:
            response = entry.get("response") or {}
            plain = protocol.decrypt_response_body(
                (response.get("content") or {}).get("text") or "")
            user_name = str((plain.get("rspBody") or {}).get("userName") or "")
            if PHONE_RE.fullmatch(user_name):
                phone = user_name
        except protocol.ProtocolError:
            pass
        return params, phone
    raise HarError("HAR 中没有可解密且包含 xk 的移动登录请求（需抓 client.app.coc.10086.cn 的 /uam*login/ POST）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("har")
    ap.add_argument("--account-id")
    ap.add_argument("--phone")
    ap.add_argument("--show-only", action="store_true")
    args = ap.parse_args()

    with open(args.har, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        params, phone = parse_har(text)
    except HarError as exc:
        print("失败：" + str(exc))
        return 1
    params = device_params(params)
    print("HAR 解密成功：xk %d 字节，reqBody 键 %d 个，手机号 %s" % (
        len(params["xk"]), len(params.get("reqBody") or {}),
        (phone[:3] + "****" + phone[-4:]) if len(phone) == 11 else "未识别"))

    if args.show_only:
        print("reqBody 键：" + ", ".join(sorted((params.get("reqBody") or {}).keys())))
        return 0

    db_path = os.path.join(os.environ.get("PANEL_DATA_DIR") or os.path.join(ROOT, "data"),
                           "panel.db")
    con = sqlite3.connect(db_path, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        if args.account_id:
            row = con.execute("SELECT * FROM accounts WHERE id=?", (args.account_id,)).fetchone()
        elif args.phone:
            row = con.execute("SELECT * FROM accounts WHERE phone=?", (args.phone,)).fetchone()
        else:
            row = con.execute("SELECT * FROM accounts WHERE phone=? OR phone='' ORDER BY id LIMIT 1",
                              (phone,)).fetchone() if phone else None
        if not row:
            print("失败：panel.db 里找不到匹配账号（--account-id/--phone 指定一个）")
            return 2
        try:
            extra = json.loads(row["extra"] or "{}")
        except ValueError:
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        cmcc = extra.get("cmcc") if isinstance(extra.get("cmcc"), dict) else {}
        cmcc["params"] = params
        if phone and not ((row["phone"] or "").strip()):
            con.execute("UPDATE accounts SET phone=? WHERE id=?", (phone, row["id"]))
        cmcc["profile_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00",
                                                   time.gmtime(time.time() + 8 * 3600))
        extra["cmcc"] = cmcc
        con.execute("UPDATE accounts SET extra=? WHERE id=?",
                    (json.dumps(extra, ensure_ascii=False), row["id"]))
        con.commit()
        print("已写入账号 #%s（%s %s）的 extra.cmcc.params：" % (
            row["id"], row["name"] or "", row["phone"] or phone))
        print("  reqBody 键：" + ", ".join(sorted((params.get("reqBody") or {}).keys())))
        if phone and row["phone"] and phone != row["phone"]:
            print("  注意：HAR 手机号与账号手机号不一致（账号 %s）" % row["phone"])
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
