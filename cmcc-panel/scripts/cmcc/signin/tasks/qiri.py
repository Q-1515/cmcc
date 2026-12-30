"""7日打卡分百万（dev.coc.10086.cn / daily-login-event）。

与周周有权益同域不同前缀：
  host    dev.coc.10086.cn
  prefix  /coc                       （周周是 /coc3/coc3-market-activity/cmpp-manage）
  host 活动页  .../coc/web6/dailyLoginEvent/index?pageId=2090341662452445184&channelId=P00000121418
  头        X-Requested-With: com.cqmc.client / Origin dev.coc.10086.cn / Cookie: config.json#cookie_coc

两个活动：
  打卡 ACT = 2125483965567111168（V0~V3 场；V4/V5 场是 2125475757811294208）
      节点奖励（第 N 天）：3 天 0.5 元 sku 67769，5 天 1 元 sku 67828，7 天 2 元 sku 67829
  夺宝 HUNT = 2125485811118845952（天天来夺宝），shareTaskId 2125493622409601024，
      每日 2 次，touchCode 固定 P00000001090

加密：clockIn / templatePrize/new 两个接口走 wasm 信封（coc-aurora + coc-en-version 头，
body 为 {"cocEnContent": <base64>}）。wasm 在 wasm/ 下，由 node 子进程调用 wasm/coc.mjs 生成。
明文 JSON 直发会被判 {"code":"50","message":"参数不合法..."}；用信封后服务端能正常进业务层
（今日已打卡 / 今日次数用完时回 {"code":"10","message":"领取失败！"}）。

接口（前缀 /coc/）：
  POST activities/prize/consecutiveClockInQuery {activityId}            -> clockInDateList, taskCompleted
  POST activities/prize/stock                   {activityId, rightSkuId} -> stock
  POST activities/prize/clockIn                 [加密] {lotteryId, mobile, provinceCode, jsonExtParam}
  POST activities/prize/drawDayNum              {activityId}             -> dayRemainNum/remainNum/shareTaskDone
  POST activities/task/task                     {activityId, taskId, extParam:{touchCode}}
  POST activities/prize/templatePrize/new       [加密] {lotteryId, jsonExtParam}
  POST activities/prize/activityOrderListNew    {activityIds: []}        -> 中奖记录
  POST activities/growth/query                  {touchCode, provinceCode} -> level（V3 等）
"""
import json
import os
import subprocess
import time

import cmcc

ID = "qiri"
TITLE = "7日打卡分百万（连打 7 天领话费红包）"
ORDER = 5

HOST = "dev.coc.10086.cn"
BASE = "/coc"
REF = ("https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/index"
       "?pageId=2090341662452445184&channelId=P00000121418")
XRW = "com.cqmc.client"

ACT = "2125483965567111168"        # 7 日打卡场次
HUNT = "2125485811118845952"       # 天天来夺宝
SHARE_TASK = "2125493622409601024" # 分享任务 id
TOUCH = "P00000001090"             # 前端写死的 touchCode
DAILY_DRAW_LIMIT = 2

NODES = [(3, "67769", "0.5"), (5, "67828", "1"), (7, "67829", "2")]

_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wasm", "coc.mjs")


def _extra(client):
    cfg = getattr(client, "cfg", None) or {}
    cookie = cfg.get("cookie_coc") or ""
    if not cookie:
        raise cmcc.AuthError("7日打卡缺少 cookie_coc，需要重新抓包")
    return {"Cookie": cookie, "X-Requested-With": XRW,
            "Origin": "https://dev.coc.10086.cn",
            "Accept": "application/json, text/plain, */*"}


def _plain(client, path, payload):
    r = client.post(path, payload, base=BASE, referer=REF, xrw=XRW,
                    host=HOST, extra=_extra(client))
    if str(r.get("code")) == "40" and "无权限" in str(r.get("message") or ""):
        raise cmcc.AuthError("cookie_coc 已失效（code 40 无权限），需要重新抓包")
    return r


def _enc(client, path, payload):
    """走 wasm 信封调接口：node 子进程生成 coc-aurora / cocEnContent 后发出。"""
    cookie = (getattr(client, "cfg", None) or {}).get("cookie_coc") or ""
    if not cookie:
        raise cmcc.AuthError("7日打卡缺少 cookie_coc")
    if not os.path.exists(_SCRIPT):
        raise cmcc.ApiError("缺少 wasm 加密脚本: %s" % _SCRIPT)
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    proc = subprocess.run(["node", _SCRIPT, cookie, path, body],
                          capture_output=True, timeout=90)
    out = proc.stdout.decode("utf-8", "replace").strip()
    line = ""
    for ln in out.splitlines():
        if ln.startswith("200 "):
            line = ln[4:]
    if not line:
        raise cmcc.ApiError("wasm 加密调用失败: %s" % (out[:160] or proc.stderr.decode()[-160:]))
    try:
        return json.loads(line)
    except Exception:
        raise cmcc.ApiError("wasm 调用返回非 JSON: %s" % line[:160])


def _dates(client):
    r = _plain(client, "/activities/prize/consecutiveClockInQuery", {"activityId": ACT})
    if str(r.get("code")) != "0":
        raise cmcc.ApiError("查询打卡记录失败: %s" % r.get("message"))
    d = r.get("data") or {}
    return [str(x) for x in (d.get("clockInDateList") or [])], str(d.get("taskCompleted") or "")


def _draw_num(client):
    r = _plain(client, "/activities/prize/drawDayNum", {"activityId": HUNT})
    return r.get("data") or {}


def _orders(client):
    r = _plain(client, "/activities/prize/activityOrderListNew",
               {"activityIds": [ACT, HUNT]})
    return (r.get("data") or {}).get("activityOrderDTO") or {}


def status(client):
    dates, _ = _dates(client)
    num = _draw_num(client)
    today = time.strftime("%Y%m%d")
    clocked = today in dates
    remain = num.get("dayRemainNum")
    metrics = [
        {"k": "已打卡", "v": "%d / 7 天" % len(dates), "cls": "ok" if dates else "warn"},
        {"k": "今日打卡", "v": "已打" if clocked else "未打", "cls": "ok" if clocked else "warn"},
        {"k": "夺宝机会", "v": "%s 次" % (remain if remain is not None else "—"),
         "cls": "ok" if (remain or 0) > 0 else ""},
    ]
    note = "最近打卡: %s" % "、".join(dates[-3:]) if dates else ""
    return {"metrics": metrics, "note": note, "done_today": clocked}


def run(client):
    steps = []
    prizes = []
    today = time.strftime("%Y%m%d")

    dates, done_flag = _dates(client)
    steps.append("打卡记录 %d 天%s" % (len(dates), "（今日已打）" if today in dates else ""))

    if today not in dates:
        r = _enc(client, "/activities/prize/clockIn", {
            "lotteryId": ACT, "mobile": "", "provinceCode": "",
            "jsonExtParam": json.dumps({"touchCode": TOUCH}, separators=(",", ":")),
        })
        code = str(r.get("code"))
        if code in ("0", "1000007038", "1000006006"):
            steps.append("打卡成功" if code == "0" else "已打卡过(%s)" % code)
            data = r.get("data") or {}
            if isinstance(data, dict) and data.get("skuCode"):
                prizes.append({"name": str(data.get("skuCode"))})
                steps.append("解锁红包: %s" % data.get("skuCode"))
        else:
            steps.append("打卡失败: %s %s" % (code, r.get("message")))

    # 分享任务 -> 夺宝次数
    num = _draw_num(client)
    if not num.get("shareTaskDone"):
        r = _plain(client, "/activities/task/task",
                   {"activityId": HUNT, "taskId": SHARE_TASK,
                    "extParam": {"touchCode": TOUCH}})
        steps.append("分享任务: %s" % ("完成" if str(r.get("code")) == "0" else r.get("message")))
        time.sleep(1.5)
        num = _draw_num(client)

    remain = num.get("dayRemainNum")
    if remain is None:
        remain = 0
    remain = min(int(remain or 0), DAILY_DRAW_LIMIT)
    steps.append("夺宝剩余 %d 次" % remain)

    for i in range(remain):
        r = _enc(client, "/activities/prize/templatePrize/new", {
            "lotteryId": HUNT,
            "jsonExtParam": json.dumps({"touchCode": TOUCH}, separators=(",", ":")),
        })
        if str(r.get("code")) != "0":
            steps.append("第 %d 抽失败: %s" % (i + 1, r.get("message")))
            break
        data = r.get("data") or {}
        sku = str(data.get("skuCode") or "")
        steps.append("第 %d 抽: %s" % (i + 1, sku or "已抽"))
        if sku and sku != "999999999999":
            prizes.append({"name": sku})
        time.sleep(1.5)

    # 今日战果
    try:
        t = time.strftime("%Y-%m-%d")
        for act, items in (_orders(client) or {}).items():
            for it in (items or []):
                if str(it.get("createTime") or "").startswith(t) and \
                        str(it.get("skuCode")) != "999999999999":
                    steps.append("中奖: %s" % it.get("skuName"))
                    prizes.append({"name": it.get("skuName")})
    except cmcc.ApiError as exc:
        steps.append("中奖记录查询跳过: %s" % exc)

    dates2, _ = _dates(client)
    num2 = _draw_num(client)
    remain2 = num2.get("dayRemainNum") or 0
    metrics = [
        {"k": "已打卡", "v": "%d / 7 天" % len(dates2), "cls": "ok" if dates2 else "warn"},
        {"k": "今日打卡", "v": "已打" if today in dates2 else "未打",
         "cls": "ok" if today in dates2 else "warn"},
        {"k": "夺宝机会", "v": "%s 次" % (remain2 if remain2 is not None else 0),
         "cls": "ok" if (remain2 or 0) > 0 else ""},
    ]
    return {"ok": True, "msg": "；".join(steps[:8]) or "完成", "steps": steps,
            "prizes": prizes, "metrics": metrics,
            "done_today": (today in dates2) and int(remain2 or 0) == 0}
