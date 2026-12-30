"""周三充值日（act-wedrecharge）：连续打卡 7 天换 8 折充值券 + 每周三 8 点秒杀 88 元话费券。

接口基址 /hlwyxhdhub/api/wedrecharge，POST JSON，
必须带 X-Requested-With: com.cqmc.client 与 Cookie 里的 HLWHD_SESSION_TOKEN。
打卡任务编号 taskId=llym（「浏览签到活动页面」类，服务端只认这个 id）。

秒杀（页面组件 drawPrizeV10，标题「领88元话费 · 每周三 X 点起准时抢」）：
  queryDrawPrizeNewInfo  -> data{currentTime, rdStatus, prizeList|actPrizeMap, getPrize}
  drawPrizeNew           -> 无参数；code "0" 中奖，code 160002 = 库存不足（可继续重试）
  receivePrizeNew {groupId} -> 「秒杀成功 · 福利二选一」确认领取；仅可选一项，限周三当日
  rdStatus：0 已领取 / 1 立即开抢 / 2 参与未中奖 / 3 已抢到·发放中（待二选一）/
            4 去使用 / 5 已使用 / 6 非周三 / 7 周三倒计时 / 10 已锁定
  开抢时间：周三 08:00（新疆/西藏 891、991 省码为 10:00）；页面在 07:50~08:20 里还会跳过
  浮窗接口直接静默刷新，可见 08:00 是本场抢购的唯一开关。
"""
import http.client
import json
import time

import cmcc

ID = "wedrecharge"
TITLE = "周三充值日（7 日连续打卡 · 8 折券）"
ORDER = 2

REF = ("https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/1024101716"
       "?pageId=1849008675699650560&channelId=P00000026605")
XRW = "com.cqmc.client"

RD_STATUS = {2: "可领取", 3: "去使用", 4: "未解锁", 5: "已抢完", 6: "已使用", 7: "已过期", 9: "已锁定"}


def _post(client, path, payload=None):
    return client.post(path, payload, base=cmcc.BASE_HLWY, referer=REF, xrw=XRW)


def _act(client):
    r = _post(client, "/querySignActInfo")
    if r.get("code") != "0":
        raise cmcc.ApiError("querySignActInfo 失败: %s %s" % (r.get("code"), r.get("msg")))
    return r.get("data") or {}


def _metrics(d):
    pi = d.get("prizeInfo") or {}
    rd = d.get("rdStatus")
    return [
        {"k": "今日打卡", "v": "已打卡" if str(d.get("isTodaySign")) == "1" else "未打卡",
         "cls": "ok" if str(d.get("isTodaySign")) == "1" else "warn"},
        {"k": "连续天数", "v": "%s / 7" % (d.get("signTimes") or "0")},
        {"k": "8 折券", "v": "%s%s（%s）" % (pi.get("shortName") or "", "·" + RD_STATUS.get(rd, str(rd)),
                                          pi.get("subTitle") or "")},
    ]


SE_STATUS = {0: "已领取", 1: "可开抢", 2: "未中奖", 3: "已抢到·待二选一", 4: "去使用",
             5: "已使用", 6: "非周三", 7: "周三倒计时", 10: "已锁定"}


def seckill_status(client):
    """查 88 元秒杀状态：rdStatus + 当前可抢券组。"""
    r = _post(client, "/queryDrawPrizeNewInfo")
    if r.get("code") != "0":
        raise cmcc.ApiError("queryDrawPrizeNewInfo 失败: %s %s" % (r.get("code"), r.get("msg")))
    d = r.get("data") or {}
    return {"rdStatus": d.get("rdStatus"), "currentTime": d.get("currentTime"),
            "groups": _groups(d), "raw": d}


def _groups(d):
    """把 actPrizeMap / prizeList 归一成 [(groupId, [coupon, ...])]。"""
    m = (d or {}).get("actPrizeMap") or (d or {}).get("prizeList") or {}
    out = []
    if isinstance(m, dict):
        for k, v in m.items():
            try:
                gid = int(k)
            except Exception:
                continue
            if v:
                out.append((gid, v if isinstance(v, list) else [v]))
    out.sort(key=lambda x: x[0])
    return out


def _coupon_text(coupons):
    parts = []
    for c in coupons or []:
        if not isinstance(c, dict):
            continue
        parts.append("%s%s" % (c.get("name") or c.get("prizeName") or "",
                               ("(%s元)" % c["amount"]) if c.get("amount") is not None else ""))
    return "、".join(parts) or "待发券"


class _Fast(object):
    """复用单条 TLS 连接的请求器：秒杀就在那一个瞬间，重复握手要赔进去 200ms+。"""

    def __init__(self, client, timeout=8):
        self.cookie = client.cookie
        self.timeout = timeout
        self.conn = None

    def _open(self):
        self.conn = http.client.HTTPSConnection(cmcc.HOST, 443, context=cmcc._SSL_CTX,
                                                timeout=self.timeout)
        self.conn.connect()

    def post(self, path, payload=None, tries=2):
        body = json.dumps(payload if payload is not None else {},
                          separators=(",", ":")).encode()
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "x-requested-with": XRW,
            "login-check": "1",
            "User-Agent": cmcc.UA,
            "Origin": "https://wx.10086.cn",
            "Referer": REF,
            "Accept": "*/*",
            "Connection": "keep-alive",
            "Cookie": self.cookie,
        }
        last = None
        for _ in range(tries):
            try:
                if self.conn is None:
                    self._open()
                self.conn.request("POST", cmcc.BASE_HLWY + path, body=body, headers=headers)
                resp = self.conn.getresponse()
                raw = resp.read()
                return json.loads(raw.decode("utf-8", "replace"))
            except Exception as exc:      # 连接断了就重连一次
                last = exc
                try:
                    self.conn.close()
                except Exception:
                    pass
                self.conn = None
        raise cmcc.ApiError("网络请求失败: %s" % last)


def _short(d):
    if not isinstance(d, dict):
        return ""
    g = _groups(d)
    if g:
        return "; ".join("组%d: %s" % (gid, _coupon_text(cs)) for gid, cs in g)
    return json.dumps(d, ensure_ascii=False)[:150]


def _claim(fast, data, prefer_group, say):
    """「秒杀成功·福利二选一」：选一组确认领取。"""
    g = _groups(data)
    if not g:
        return {"ok": False, "msg": "无待领券组: %s" % _short(data), "prize": ""}
    want = prefer_group or 1
    gid = want if any(x[0] == want for x in g) else g[0][0]
    pick = dict(g)[gid]
    say("福利二选一: 选第 %d 组 %s" % (gid, _coupon_text(pick)))
    r = fast.post("/receivePrizeNew", {"groupId": gid})
    if str(r.get("code")) == "0":
        dd = r.get("data") or {}
        got = _groups(dd) or [(gid, pick)]
        return {"ok": True, "msg": "领取成功: %s" % _coupon_text(got[0][1]),
                "prize": _coupon_text(got[0][1])}
    return {"ok": False, "msg": "确认领取失败: %s %s" % (r.get("code"), r.get("msg")),
            "prize": ""}


def seckill_claim(client, prefer_group=None, budget=8.0, log=None):
    """开抢：查状态 → drawPrizeNew 轮询（库存不足就继续刷）→ receivePrizeNew 确认领取。

    budget 是最多刷多少秒（含未到点时的小睡）。返回 {"ok":bool,"msg":str,"prize":str}。
    """
    say = log or (lambda s: None)
    fast = _Fast(client)
    t0 = time.time()
    n = 0

    while time.time() - t0 < budget:
        info = fast.post("/queryDrawPrizeNewInfo")
        if str(info.get("code")) != "0":
            return {"ok": False, "prize": "",
                    "msg": "状态查询失败: %s %s" % (info.get("code"), info.get("msg"))}
        d = info.get("data") or {}
        rd = str(d.get("rdStatus"))

        if rd == "3":                     # 已抢到，只欠二选一确认
            say("rdStatus=3 已抢到，直接确认领取")
            return _claim(fast, d, prefer_group, say)
        if rd in ("0", "2", "4", "5", "6", "10"):
            if _groups(d):
                return _claim(fast, d, prefer_group, say)
            return {"ok": False, "prize": "",
                    "msg": "不可抢（rdStatus=%s %s）" % (rd, SE_STATUS.get(int(rd), "?"))}
        if rd != "1":                    # 7=倒计时，继续小等
            time.sleep(0.04)
            continue

        n += 1
        try:
            r = fast.post("/drawPrizeNew")
        except cmcc.ApiError as exc:
            say("第 %d 次开抢网络异常: %s" % (n, exc))
            time.sleep(0.05)
            continue
        code = str(r.get("code"))
        if code == "0":
            dd = r.get("data") or {}
            say("第 %d 次开抢命中: %s" % (n, _short(dd)))
            return _claim(fast, dd, prefer_group, say)
        if code == "160002":
            say("第 %d 次: 库存不足，继续" % n)
            time.sleep(0.03)
            continue
        say("第 %d 次开抢返回: %s %s" % (n, code, r.get("msg")))
        if code not in ("500", "501", "502", "503", "504"):
            return {"ok": False, "prize": "",
                    "msg": "开抢失败: %s %s" % (code, r.get("msg"))}
        time.sleep(0.05)
    return {"ok": False, "prize": "", "msg": "%.1f 秒内未抢到（共试 %d 次）" % (budget, n)}


def _seckill_record():
    """读 data/seckill.json（上一次秒杀结果，供面板展示）。"""
    import os
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "seckill.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _sec_metric(client):
    try:
        s = seckill_status(client)
        rd = s["rdStatus"]
        txt = SE_STATUS.get(rd, str(rd))
        cls = "ok" if str(rd) == "0" else "warn"
        if _groups(s["raw"]):
            txt += "（" + " / ".join(_coupon_text(c) for _, c in s["groups"]) + "）"
    except cmcc.AuthError:
        raise
    except Exception as exc:
        return [{"k": "88元秒杀", "v": "查询失败: %s" % str(exc)[:40], "cls": "warn"}]
    rec = _seckill_record()
    pre = (rec or {}).get("precheck") or {}
    if pre.get("date") == time.strftime("%Y-%m-%d"):
        if pre.get("ok"):
            txt += " · 预检 %s ok" % (pre.get("ts") or "")[11:16]
        else:
            txt += " · ⚠ 预检失败: %s" % (pre.get("msg") or "")[:48]
            cls = "warn"
    if rec and rec.get("ok"):
        txt += " · 上次中: %s" % (rec.get("prize") or rec.get("msg"))
        cls = "ok"
    return [{"k": "88元秒杀", "v": txt, "cls": cls}]


def status(client):
    d = _act(client)
    metrics = _metrics(d) + _sec_metric(client)
    return {"metrics": metrics, "note": "", "done_today": str(d.get("isTodaySign")) == "1"}


def run(client):
    steps = []
    d = _act(client)

    if str(d.get("isTodaySign")) == "1":
        steps.append("今日已打卡")
    else:
        day = int(d.get("signTimes") or 0) + 1
        tid = "llym" if day <= 1 else "ljdk%d" % day
        r = _post(client, "/signFinishTask", {"taskId": tid})
        if r.get("code") == "0":
            steps.append("打卡成功（%s）" % tid)
        else:
            steps.append("打卡返回: %s %s" % (r.get("code"), r.get("msg")))

    # 满 7 天：rdStatus=2 才可领
    if d.get("rdStatus") == 2:
        r = _post(client, "/receiveSign")
        if r.get("code") == "0":
            steps.append("8 折券领取成功")
        else:
            steps.append("领券: %s %s" % (r.get("code"), r.get("msg")))

    # 抽奖机会（有次数才能抽，无次数/未开始会返回非 0，静默记录）
    try:
        r = _post(client, "/drawPrizeNew")
        if r.get("code") == "0":
            steps.append("抽奖成功: %s" % str(r.get("data"))[:80])
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("抽奖跳过: %s" % exc)

    d2 = _act(client)
    return {"ok": True, "msg": "；".join(steps) or "完成", "steps": steps,
            "metrics": _metrics(d2), "done_today": str(d2.get("isTodaySign")) == "1"}
