#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""续期 wx.10086.cn 的 HLWHD_SESSION_TOKEN：带现有 cookie GET 周三充值日活动页，
响应 200 时会重新下发 HLWHD_SESSION_TOKEN（Max-Age=1800，同值滑窗），把它并回 config.json。

用法：
    python3 scripts/cmcc/refresh_wx_cookie.py [--cfg PATH] [--dry]
退出码：0 续期成功；2 需要重新在 App 内拿 cookie（302 → qwhdsso/login）；1 网络/其它错误。
"""
import argparse
import http.client
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "signin"))
import cmcc

WED_PAGE = ("/hlwyxhdhub/act-wedrecharge/1024101716"
            "?pageId=1849008675699650560&channelId=P00000003839")
REF = "https://wx.10086.cn" + WED_PAGE
DEFAULT_CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "..", "data", "cmcc", "config.json")
KEEP = ("HLWHD_SESSION_TOKEN", "QWHD_SESSION_TOKEN", "qwhd_center_router", "yx", "JSESSIONID")


def _parse(ck):
    d = {}
    for p in (ck or "").split(";"):
        if "=" in p:
            k, v = p.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def _join(d):
    return "; ".join("%s=%s" % kv for kv in d.items())


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def fetch_page(cookie, timeout=20):
    conn = http.client.HTTPSConnection(cmcc.HOST, 443, context=cmcc._SSL_CTX, timeout=timeout)
    try:
        conn.request("GET", WED_PAGE, headers={
            "User-Agent": cmcc.UA, "Accept": "text/html,application/xhtml+xml",
            "Referer": "https://wx.10086.cn/", "Cookie": cookie,
            "X-Requested-With": "com.cqmc.client",
        })
        r = conn.getresponse()
        body = r.read()
        sc = {}
        maxage = None
        loc = ""
        for k, v in r.getheaders():
            lk = k.lower()
            if lk == "location":
                loc = v
            if lk == "set-cookie":
                nv = v.split(";", 1)[0]
                if "=" in nv:
                    n, val = nv.split("=", 1)
                    sc[n.strip()] = val.strip()
                    for attr in v.split(";")[1:]:
                        if attr.strip().lower().startswith("max-age="):
                            maxage = attr.strip().split("=", 1)[1]
        return r.status, sc, maxage, loc, len(body)
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", default=os.environ.get("CMMC_CFG") or DEFAULT_CFG)
    ap.add_argument("--dry", action="store_true", help="只探测不写回")
    a = ap.parse_args()
    path = os.path.abspath(a.cfg)
    cfg = json.load(open(path, encoding="utf-8"))
    old = _parse(cfg["cookie"]) or ""
    if "HLWHD_SESSION_TOKEN" not in old:
        print("config 里没有 HLWHD_SESSION_TOKEN，需先在 App/浏览器里打开周三充值日拿到 cookie")
        return 2
    try:
        st, sc, maxage, loc, blen = fetch_page(cfg["cookie"])
    except Exception as e:
        print("请求失败: %s %s" % (type(e).__name__, e))
        return 1
    if st != 200:
        print("活动页返回 %s（Location: %s）→ HLWHD 会话已失效，需要在 App 打开周三充值日重新抓 cookie" % (st, loc[:160]))
        return 2
    got = "HLWHD_SESSION_TOKEN" in sc
    merged = dict(old)
    merged.update(sc)
    changed = merged != old
    print("活动页 200（%d B）；Set-Cookie 键: %s；Max-Age=%s；值%s" % (
        blen, ", ".join(sc.keys()) or "无", maxage,
        "同上" if got and sc["HLWHD_SESSION_TOKEN"] == old.get("HLWHD_SESSION_TOKEN") else ("已更新" if got else "未下发")))
    if not a.dry and changed:
        cfg["cookie"] = _join(merged)
        cfg["cookie_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        cfg["cookie_wed_refreshed_at"] = cfg["cookie_updated_at"]
        _atomic_write(path, cfg)
        print("已写回 %s：%d 键 / %d B" % (path, len(merged), len(cfg["cookie"])))
    elif not changed:
        print("cookie 无变化（%d 键 / %d B）" % (len(merged), len(_join(merged))))
    # 顺手确认业务接口还能读（不写）
    try:
        cli = cmcc.QwhdClient(cfg["cookie"] if not a.dry else _join(merged), REF)
        r = cli.post("/querySignActInfo", {}, base=cmcc.BASE_HLWY, referer=REF, xrw="com.cqmc.client")
        d = r.get("data") or {}
        print("querySignActInfo: code=%s msg=%s 今日打卡=%s 连续=%s rdStatus=%s" % (
            r.get("code"), r.get("msg"), d.get("isTodaySign"), d.get("signTimes"), d.get("rdStatus")))
    except Exception as e:
        print("querySignActInfo 异常: %s %s" % (type(e).__name__, e))
    return 0


if __name__ == "__main__":
    sys.exit(main())
