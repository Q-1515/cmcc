"""花式宠你季 / 周六游戏日（diy-client 1126086939）：签到 -> 攒游戏币 -> 每日抽奖。

宿主 wx.10086.cn /qwhdhub，与 qwhd_mark 同域同 cookie（QWHD_SESSION_TOKEN）。
低代码组件 clientServer.js 接口表（basePath=/qwhdhub）：

  POST /api/diySaturdayGame/getClockInStatus  {}          -> signed / consecutiveDays / cycleStatus / prizeList
  POST /api/diySaturdayGame/clockIn           {} 或 {prizeCode}   -> 签到（满 7 天要带 prizeCode）
  GET  /diyTask/list/{签到区elementId}                     -> 任务表（20 个，type/url/param/taskStage/todayRemain）
  POST /diyLottery/period/remain/{签到区elementId}  {}    -> remain(次数) / remainGameVal(游戏币)
  GET  /diyLottery/lotterySafely/{签到区elementId}        -> 每日抽奖（GET 即抽，扣 10 游戏币）
  GET  /qwhdhub/diyTask/startBrowse/<hash>?...            -> browse/business/share 类任务：GET 即完成（302 落地页）
  POST /api/open/_pub/task/getOneTaskInfo {jtToken:param} -> cToken + scanTime
  POST /api/open/_pub/task/openFinish     {cToken}        -> inapp_cdt 类任务上报完成
  POST /diyTask/receive                   {taskId}        -> 领取任务奖励（WAIT_RECEIVE）
  POST /diyTask/queryTmpCache             {"type":"auto_prize"} -> 领取缓存的抽奖机会/奖品

周六秒杀（每周六 10/12/14 点三场，消耗 10 游戏币）：
  POST /diyLottery/querySeckillCoupons {componentId, activityId}       -> 场次 + 奖品
  POST /api/seckill/lotterySafely {componentId, prizeCode, activityId} -> 秒杀抽奖
  注意每场 activityId 不同（10点 1026082965 / 12点 1726082940 / 14点 1826082943）。
"""
import json
import os
import time
import urllib.parse

import cmcc

ID = "huashi"
TITLE = "花式宠你季（周六游戏日）"
ORDER = 7

BASE = "/qwhdhub"
ACT = "1126086939"                       # 活动 id（页面）
REF = "https://wx.10086.cn/qwhdhub/diy-client/%s" % ACT
XRW = "com.cqmc.client"
GROUP = "50HQAg0-9YaSW4St7MDT"           # 签到区按钮玩法 elementId：任务表 / remain / 抽奖 subPath
SECKILL_COMP = "50E3cC0-lD5Gw0gMrrZ9"    # 秒杀组件 elementId
SECKILL_LOTTERY_ACT = 1026082965         # 默认场次 activityId（querySeckillCoupons 传参用）
COST = 10                                # 每次抽奖消耗的游戏币
DEAD_TTL = 7 * 86400                     # 失败任务 7 天内不再重试
DEAD_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "data", "huashi_dead.json")


# ---------------------------------------------------------------- HTTP 封装
def _get(client, path, params=None):
    return client.get(path, params, base=BASE, referer=REF, xrw=XRW)


def _post(client, path, payload=None):
    return client.post(path, payload, base=BASE, referer=REF, xrw=XRW)


def _split_url(url):
    """/qwhdhub/diyTask/startBrowse/x?targetUrl=... -> ("/diyTask/startBrowse/x", {...})"""
    path, _, query = (url or "").partition("?")
    if path.startswith(BASE):
        path = path[len(BASE):]
    params = dict(urllib.parse.parse_qsl(query, keep_blank_values=True)) if query else None
    return path, params


def _hit(client, url):
    """GET 任务 url 触发完成。startBrowse 会 302 到落地页，cmcc.get 会抛「非 JSON」，视为成功。"""
    path, params = _split_url(url)
    try:
        return client.get(path, params, base=BASE, referer=REF, xrw=XRW)
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        msg = str(exc)
        if "HTTP 302" in msg or "HTTP 301" in msg or "非 JSON" in msg:
            return {"code": "SUCCESS", "msg": "已跳转", "data": None}
        raise


# ---------------------------------------------------------------- 基础查询
def _remain(client):
    r = _post(client, "/diyLottery/period/remain/%s" % GROUP, {})
    d = r.get("data") or {}
    return int(d.get("remain") or 0), int(d.get("remainGameVal") or 0)


def _clock_status(client):
    r = _post(client, "/api/diySaturdayGame/getClockInStatus", {})
    return r.get("data") or {}


def _tasks(client):
    r = _get(client, "/diyTask/list/%s" % GROUP)
    if r.get("code") != "SUCCESS":
        raise cmcc.ApiError("diyTask/list 失败: %s %s" % (r.get("code"), r.get("msg")))
    return r.get("data") or []


def _wins(client):
    try:
        r = _get(client, "/diyLottery/queryWinRecord", {"withStatus": "true"})
    except cmcc.ApiError as exc:
        # 活动无中奖记录时接口返回 JSON null，按 0 条处理，不中断签到主流程
        if "响应体异常: null" in str(exc):
            return 0, []
        raise
    d = r.get("data") or {}
    return int(d.get("total") or 0), (d.get("data") or [])


def _todo(tasks):
    out = []
    for t in tasks:
        try:
            left = int(t.get("todayRemain") or 0)
        except Exception:
            left = 0
        if left > 0 and str(t.get("taskStage")) != "DONE":
            out.append(t)
    return out


def _wait_receive(tasks):
    return [t for t in tasks if str(t.get("taskStage")) == "WAIT_RECEIVE"]


MANUAL_TYPES = ("business",)


def _manual(tasks):
    """需真实办理（对局/办业务）的任务：openFinish 返回「非法调用来源」，只统计不尝试。"""
    return [t for t in _todo(tasks) if str(t.get("type")) in MANUAL_TYPES]


def _auto(tasks):
    return [t for t in _todo(tasks) if str(t.get("type")) not in MANUAL_TYPES]


# ---------------------------------------------------------------- dead 表
def _dead_load():
    try:
        with open(DEAD_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _dead_save(d):
    try:
        os.makedirs(os.path.dirname(DEAD_FILE), exist_ok=True)
        with open(DEAD_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
    except Exception:
        pass


def _dead_prune(dead, now):
    for k in [k for k, v in dead.items() if now - float(v or 0) > DEAD_TTL * 2]:
        dead.pop(k, None)
    return dead


# ---------------------------------------------------------------- 秒杀场次
def _parse_dt(s):
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


def seckill_sessions(client):
    r = _post(client, "/diyLottery/querySeckillCoupons",
              {"componentId": SECKILL_COMP, "activityId": SECKILL_LOTTERY_ACT})
    return r.get("data") or []


def seckill_next(sessions):
    """返回下一场 (开始时间戳, 文案)。"""
    now = time.time()
    best = None
    for it in sessions or []:
        s = it.get("activitySession") or {}
        st = _parse_dt(s.get("startTime"))
        if not st:
            continue
        if st + 4 * 3600 < now:          # 已结束（场次最长 2 小时，留余量）
            continue
        names = [p.get("name") for p in (it.get("prizes") or []) if p.get("name")]
        txt = "%s %s" % (time.strftime("%m-%d %H:%M", time.localtime(st)),
                         names[0] if names else ("场次%d" % (s.get("id") or 0)))
        if best is None or st < best[0]:
            best = (st, txt)
    return best


def seckill_fire(client, steps=None):
    """对此刻进行中的场次各发一枪。返回 (是否中奖列表, 说明)。"""
    steps = steps if steps is not None else []
    got = []
    now = time.time()
    try:
        sessions = seckill_sessions(client)
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("秒杀场次查询失败: %s" % exc)
        return got, "场次查询失败"
    _, gameval = _remain(client)
    if gameval < COST:
        return got, "游戏币不足（%d < %d）" % (gameval, COST)
    live = []
    for it in sessions:
        s = it.get("activitySession") or {}
        st, et = _parse_dt(s.get("startTime")), _parse_dt(s.get("endTime"))
        if st and et and st <= now < et:
            live.append(it)
    if not live:
        return got, "当前没有进行中的场次"
    for it in live:
        s = it.get("activitySession") or {}
        prizes = [p for p in (it.get("prizes") or []) if p.get("id") or p.get("stockId")]
        usable = [p for p in prizes if str(p.get("useStatus")) not in ("NOSTOCK", "USED")]
        pick = (usable or prizes or [None])[0]
        if not pick:
            steps.append("场次 %s 无奖品配置" % s.get("startTime"))
            continue
        payload = {"componentId": SECKILL_COMP,
                   "prizeCode": pick.get("id") or pick.get("stockId"),
                   "activityId": s.get("activityId")}
        try:
            r = _post(client, "/api/seckill/lotterySafely", payload)
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("秒杀异常(%s): %s" % (s.get("startTime"), exc))
            continue
        code, data = r.get("code"), r.get("data")
        if data == "LOTTERY" or r.get("success"):
            if data == "LOTTERY":
                got.append(pick.get("name") or "秒杀奖品")
                steps.append("秒杀命中: %s（%s）" % (pick.get("name"), s.get("startTime")))
            else:
                steps.append("秒杀返回: %s %s" % (code, r.get("msg")))
        else:
            steps.append("秒杀未中: %s %s" % (code, r.get("msg")))
        time.sleep(0.5)
    return got, "；".join(steps[-3:]) or "已执行"


# ---------------------------------------------------------------- 状态
def status(client):
    cs = _clock_status(client)
    remain, gameval = _remain(client)
    tasks = _tasks(client)
    todo = _auto(tasks)
    man = _manual(tasks)
    total, rows = _wins(client)
    signed = bool(cs.get("signed"))
    days = int(cs.get("consecutiveDays") or 0)

    sec_txt = "—"
    try:
        nxt = seckill_next(seckill_sessions(client))
        if nxt:
            sec_txt = nxt[1]
    except cmcc.AuthError:
        raise
    except Exception:
        pass

    metrics = [
        {"k": "今日签到", "v": ("已签 · 连续 %d 天" % days) if signed else "未签到",
         "cls": "ok" if signed else "warn"},
        {"k": "游戏币", "v": "%d（可抽 %d 次）" % (gameval, gameval // COST),
         "cls": "ok" if gameval >= COST else ""},
        {"k": "待做任务", "v": "%d 个（需人工 %d）" % (len(todo), len(man)),
         "cls": "ok" if not todo else "warn"},
        {"k": "周六秒杀", "v": sec_txt, "cls": ""},
        {"k": "已中奖品", "v": ("%d 个 · 最近 %s" % (total, rows[0].get("prizeName") or "")) if total else "—",
         "cls": ""},
    ]
    note = "签到 %d 天 / 满签 7 天；每次抽奖 %d 游戏币" % (days, COST)
    return {"metrics": metrics, "note": note,
            "done_today": signed and gameval < COST and not todo}


# ---------------------------------------------------------------- 执行
def _do_clock(client, cs, steps):
    """签到：未满 7 天直接 clockIn；第 7 天要从满签奖池挑 prize 带 prizeCode。"""
    if cs.get("signed"):
        steps.append("今日已签到（连续 %d 天）" % int(cs.get("consecutiveDays") or 0))
        return False
    day = int(cs.get("currentCycleDay") or 1)
    payload = {}
    if day >= 7:
        plist = cs.get("prizeList") or []
        pool_name = cs.get("poolName") or ""
        groups = {}
        for p in plist:
            if pool_name and pool_name not in str(p.get("pool") or ""):
                continue
            groups.setdefault(str(p.get("pool") or ""), []).append(p)
        keys = sorted(groups.keys())
        cand = [p for p in (groups.get(keys[6]) if len(keys) > 6 else []) or []
                if str(p.get("useStatus")) != "NOSTOCK"] or \
               [p for p in plist if str(p.get("useStatus")) != "NOSTOCK"]
        cur = [p for p in cand if int(p.get("type") or 0) == 904]
        other = [p for p in cand if int(p.get("type") or 0) != 904]
        pick = (other or cur or [None])[0]
        if pick and pick.get("id"):
            payload = {"prizeCode": pick.get("id")}
    try:
        r = _post(client, "/api/diySaturdayGame/clockIn", payload)
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("签到失败: %s" % exc)
        return False
    code = r.get("code")
    if code == "NO_WON":
        steps.append("签到返回 NO_WON（今日已签到）")
        return False
    if payload and code == "SUCCESS":
        nm = ""
        d = r.get("data")
        if isinstance(d, list) and d:
            nm = d[0].get("name") or d[0].get("prizeName") or ""
        steps.append("满签领奖: %s" % (nm or "已领取"))
        return True
    if code == "SUCCESS":
        steps.append("签到成功")
        return True
    steps.append("签到返回: %s %s" % (code, r.get("msg")))
    return False


def _do_pub_task(client, t, steps):
    """inapp_cdt：getOneTaskInfo(jtToken=param) -> 等 scanTime -> openFinish(cToken)。"""
    name = t.get("name") or t.get("taskId")
    param = t.get("param")
    if not param:
        steps.append("任务「%s」无 param，跳过" % name)
        return False
    r = _post(client, "/api/open/_pub/task/getOneTaskInfo", {"jtToken": param})
    data = r.get("data") or {}
    token = data.get("cToken")
    if not token:
        steps.append("任务「%s」取 token 失败: %s %s" % (name, r.get("code"), r.get("msg")))
        return False
    try:
        wait = int(data.get("scanTime") or 5)
    except Exception:
        wait = 5
    time.sleep(min(max(wait, 1), 15) + 1)
    fr = _post(client, "/api/open/_pub/task/openFinish", {"cToken": token})
    if fr.get("success") or fr.get("data") is True:
        steps.append("完成任务: %s" % name)
        return True
    steps.append("任务「%s」上报返回: %s %s" % (name, fr.get("code"), fr.get("msg")))
    return False


def _sweep(client, steps):
    """跑今日可做任务，返回 (完成数, 失败数)。"""
    now = time.time()
    dead = _dead_prune(_dead_load(), now)
    tasks = _tasks(client)
    todo = _todo(tasks)
    steps.append("任务 %d 个，今日待做 %d 个" % (len(tasks), len(todo)))

    for t in _wait_receive(tasks):
        nm = t.get("name") or t.get("taskId")
        try:
            _post(client, "/diyTask/receive", {"taskId": t.get("taskId")})
            steps.append("领取奖励: %s" % nm)
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("领取「%s」失败: %s" % (nm, exc))

    ok = fail = 0
    man = [t for t in todo if str(t.get("type")) in MANUAL_TYPES]
    if man:
        steps.append("需人工任务 %d 个（对局/办理业务）：%s" % (len(man), "、".join((t.get("name") or "")[:8] for t in man)))
    for t in todo:
        if str(t.get("type")) in MANUAL_TYPES:
            continue
        tid = t.get("taskId") or ""
        name = t.get("name") or tid
        if tid and now - float(dead.get(tid) or 0) < DEAD_TTL:
            continue
        typ = str(t.get("type") or "")
        try:
            if typ in ("browse", "browse_out", "browse_app", "share"):
                url = t.get("url") or ""
                if not url:
                    steps.append("任务「%s」无 url，跳过" % name)
                    continue
                _hit(client, url)
                steps.append("完成任务(%s): %s" % (typ, name))
                dead.pop(tid, None)
                ok += 1
            elif typ == "inapp_cdt":
                if _do_pub_task(client, t, steps):
                    dead.pop(tid, None)
                    ok += 1
                else:
                    dead[tid] = now
                    fail += 1
            else:
                steps.append("任务「%s」类型 %s 未支持，跳过" % (name, typ))
                continue
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            dead[tid] = now
            fail += 1
            steps.append("任务「%s」失败: %s" % (name, exc))
        time.sleep(0.6)
    _dead_save(dead)
    return ok, fail


def _seckill_reserve():
    """周六 10/12/14 三场秒杀要留 10 币：当天 09:00~16:00 不自动抽奖。"""
    lt = time.localtime()
    if lt.tm_wday != 5:
        return False
    hm = lt.tm_hour * 60 + lt.tm_min
    return 9 * 60 <= hm < 16 * 60


def _draw(client, steps):
    """每日抽奖：GET lotterySafely/{GROUP} 即抽一次，扣 10 游戏币。"""
    got = []
    if _seckill_reserve():
        steps.append("周六秒杀日：留住游戏币给 10/12/14 点三场，跳过每日抽奖")
        return got
    for _ in range(20):
        remain, gameval = _remain(client)
        if gameval < COST:
            break
        try:
            r = client.get("/diyLottery/lotterySafely/%s" % GROUP, None,
                           base=BASE, referer=REF, xrw=XRW, timeout=15)
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("抽奖异常: %s" % exc)
            break
        code = r.get("code")
        if code == "NO_WON":
            steps.append("抽奖未中奖（余 %d 币）" % max(gameval - COST, 0))
        elif code == "SUCCESS":
            d = r.get("data")
            item = d[0] if isinstance(d, list) and d else (d if isinstance(d, dict) else {})
            nm = item.get("name") or item.get("prizeName") or "奖品"
            got.append(nm)
            steps.append("抽中: %s" % nm)
        else:
            steps.append("抽奖返回: %s %s" % (code, r.get("msg")))
            break
        time.sleep(1.2)
    return got


def run(client):
    steps = []
    prizes = []

    cs = _clock_status(client)
    _do_clock(client, cs, steps)

    ok, fail = _sweep(client, steps)
    if ok or fail:
        steps.append("任务完成 %d 个，失败 %d 个" % (ok, fail))

    try:
        r = _post(client, "/diyTask/queryTmpCache", {"type": "auto_prize"})
        dl = (r.get("data") or {}).get("dataList") or []
        if dl:
            steps.append("缓存领出: %s" % (dl[0] if isinstance(dl[0], str) else json.dumps(dl[0], ensure_ascii=False)[:60]))
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("缓存领取跳过: %s" % exc)

    remain, gameval = _remain(client)
    steps.append("抽奖前: %d 币 / %d 次" % (gameval, remain))
    prizes += _draw(client, steps)

    # 秒杀时点若正好撞上（一般由 app.py 的秒杀线程触发，这里兜底）
    remain2, gameval2 = _remain(client)
    cs2 = _clock_status(client)
    tasks2 = _tasks(client)
    todo2 = _auto(tasks2)
    man2 = _manual(tasks2)
    total, rows = _wins(client)

    metrics = [
        {"k": "今日签到", "v": ("已签 · 连续 %d 天" % int(cs2.get("consecutiveDays") or 0))
                                if cs2.get("signed") else "未签到",
         "cls": "ok" if cs2.get("signed") else "warn"},
        {"k": "游戏币", "v": "%d（可抽 %d 次）" % (gameval2, gameval2 // COST),
         "cls": "ok" if gameval2 >= COST else ""},
        {"k": "待做任务", "v": "%d 个（需人工 %d）" % (len(todo2), len(man2)),
         "cls": "ok" if not todo2 else "warn"},
        {"k": "已中奖品", "v": ("%d 个 · 最近 %s" % (total, rows[0].get("prizeName") or "")) if total else "—",
         "cls": ""},
    ]
    msg = "；".join(steps[:6]) or "完成"
    return {"ok": True, "msg": msg, "steps": steps, "prizes": prizes, "metrics": metrics,
            "done_today": bool(cs2.get("signed")) and gameval2 < COST and not todo2}
