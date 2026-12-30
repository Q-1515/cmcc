"""移动爱家年末狂欢季（diy-client 1126126012）：做任务 -> 领机会 -> 翻卡抽话费。

接口基址 /qwhdhub（不是 /qwhdhub/api/mark），GET/POST JSON，
必须带 x-requested-with: com.cqmc.client + login-check: 1，Referer 为 diy-client 活动页。

链路（来自低代码组件 clientServer.js 的接口表）：
  GET  /diyTask/list/{actId}                  -> 任务列表（taskStage/todayRemain/type/param）
  POST /api/open/_pub/task/getOneTaskInfo      {"jtToken": task.param} -> cToken + scanTime
  POST /api/open/_pub/task/openFinish          {"cToken": ...}         -> 完成任务
  POST /diyTask/queryTmpCache                  {"type": "auto_prize"}  -> 把机会从缓存领出来
  POST /diyLottery/queryCoupons                {"componentId": actId}  -> 可抽奖品（取 id 作 prizeCode）
  POST /diyLottery/lotterySafely               {"componentId","prizeCode","activityId"} -> 翻卡
  POST /diyLottery/period/remain/{actId}       {}                      -> 剩余次数
  GET  /diyLottery/queryWinRecord?withStatus=true                      -> 我的奖品
实测：type=business（预约/续约宽带、宽带提速）openFinish 返回「非法调用来源」——需真实办理，跳过。
"""
import time

import cmcc

ID = "aimfamily"
TITLE = "移动爱家年末狂欢季（做任务翻卡抽话费）"
ORDER = 3

BASE = "/qwhdhub"
ACT = "YhHD5Q0-63BDgsyj7trp"                       # 活动 elementId / actId
LOTTERY_ACT = 2026120901                            # actLotteryLogics[0].activityId
REF = ("https://wx.10086.cn/qwhdhub/diy-client/1126126012"
       "?A_C_CODE=Fhn1Sgmhlj&yx=1620740001&channelId=P00000118781")
XRW = "com.cqmc.client"


def _get(client, path, params=None):
    return client.get(path, params, base=BASE, referer=REF, xrw=XRW)


def _post(client, path, payload=None):
    return client.post(path, payload, base=BASE, referer=REF, xrw=XRW)


def _tasks(client):
    r = _get(client, "/diyTask/list/%s" % ACT)
    if r.get("code") != "SUCCESS":
        raise cmcc.ApiError("diyTask/list 失败: %s %s" % (r.get("code"), r.get("msg")))
    return r.get("data") or []


def _remain(client):
    r = _post(client, "/diyLottery/period/remain/%s" % ACT, {})
    d = r.get("data") or {}
    return int(d.get("remain") or 0), int(d.get("winRemain") or 0)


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
    """今日还能做的任务：有剩余次数且未完成。"""
    out = []
    for t in tasks:
        try:
            left = int(t.get("todayRemain") or 0)
        except Exception:
            left = 0
        if left > 0 and str(t.get("taskStage")) != "DONE":
            out.append(t)
    return out


def status(client):
    tasks = _tasks(client)
    remain, win_remain = _remain(client)
    total, rows = _wins(client)
    todo = _todo(tasks)
    biz = [t for t in todo if t.get("type") == "business"]
    auto = [t for t in todo if t.get("type") != "business"]
    latest = rows[0] if rows else None
    metrics = [
        {"k": "抽奖机会", "v": "%d 次（保底 %d）" % (remain, win_remain),
         "cls": "ok" if remain > 0 else "warn"},
        {"k": "今日待做任务", "v": "%d 个（需办理 %d）" % (len(auto), len(biz)),
         "cls": "ok" if not auto else "warn"},
        {"k": "已中奖品", "v": ("%d 个 · 最近 %s" % (total, latest.get("prizeName") or "")) if total else "—"},
    ]
    return {"metrics": metrics, "note": "", "done_today": remain == 0 and not auto}


def _do_task(client, t, steps):
    """浏览类任务：getOneTaskInfo 拿 cToken -> 等 scanTime -> openFinish。"""
    name = t.get("name") or t.get("taskId")
    try:
        r = _post(client, "/api/open/_pub/task/getOneTaskInfo", {"jtToken": t.get("param")})
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("任务「%s」取 token 失败: %s" % (name, exc))
        return False
    data = r.get("data") or {}
    token = data.get("cToken")
    if not token:
        steps.append("任务「%s」无 cToken（%s %s）" % (name, r.get("code"), r.get("msg")))
        return False
    try:
        wait = int(data.get("scanTime") or 5)
    except Exception:
        wait = 5
    time.sleep(min(max(wait, 1), 15) + 1)
    try:
        fr = _post(client, "/api/open/_pub/task/openFinish", {"cToken": token})
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("任务「%s」上报失败: %s" % (name, exc))
        return False
    if fr.get("data") is True or fr.get("code") == "SUCCESS" and fr.get("data") is not False:
        steps.append("完成任务: %s" % name)
        return True
    steps.append("任务「%s」: %s %s" % (name, fr.get("code"), fr.get("msg")))
    return False


def _draw(client, count, steps):
    """翻卡：拿可抽奖品列表，逐个 lotterySafely，直到次数用尽。"""
    got = []
    if count <= 0:
        return got
    try:
        r = _post(client, "/diyLottery/queryCoupons", {"componentId": ACT})
        coupons = [c for c in (r.get("data") or []) if c.get("id")]
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("奖品池读取失败: %s" % exc)
        return got
    if not coupons:
        steps.append("奖品池为空，跳过翻卡")
        return got
    for i in range(min(count, 20)):
        c = coupons[i % len(coupons)]
        payload = {"componentId": ACT, "prizeCode": c.get("id"), "activityId": LOTTERY_ACT}
        try:
            d = _post(client, "/diyLottery/lotterySafely", payload)
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("翻卡异常: %s" % exc)
            break
        code = d.get("code")
        if code == "SUCCESS":
            prize = d.get("data") or {}
            nm = (prize.get("prizeName") if isinstance(prize, dict) else None) or c.get("name") or "奖品"
            got.append(nm)
            steps.append("翻卡中奖: %s" % nm)
        elif code == "NOT_WON":
            steps.append("翻卡未中奖")
        else:
            steps.append("翻卡返回: %s %s" % (code, d.get("msg")))
            break
        time.sleep(1)
    return got


def run(client):
    steps = []
    prizes = []
    tasks = _tasks(client)

    if any(str(t.get("taskStage")) == "DONE" for t in tasks) or tasks:
        steps.append("任务 %d 个，今日待做 %d 个" % (len(tasks), len(_todo(tasks))))

    done = 0
    for t in _todo(tasks):
        if t.get("type") == "business":
            steps.append("任务「%s」需真实办理业务，跳过" % (t.get("name") or t.get("taskId")))
            continue
        if _do_task(client, t, steps):
            done += 1

    # 把刚拿到/缓存的抽奖机会领出来
    try:
        r = _post(client, "/diyTask/queryTmpCache", {"type": "auto_prize"})
        dl = (r.get("data") or {}).get("dataList") or []
        steps.append("领机会: %s" % (dl[0] if dl else "无缓存"))
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("领机会跳过: %s" % exc)

    remain, win_remain = _remain(client)
    steps.append("剩余抽奖次数: %d" % remain)
    prizes += _draw(client, remain, steps)

    remain2, win_remain2 = _remain(client)
    total, rows = _wins(client)
    latest = rows[0] if rows else None
    auto_left = [t for t in _todo(_tasks(client)) if t.get("type") != "business"]
    metrics = [
        {"k": "抽奖机会", "v": "%d 次（保底 %d）" % (remain2, win_remain2),
         "cls": "ok" if remain2 > 0 else "warn"},
        {"k": "今日待做任务", "v": "%d 个" % len(auto_left), "cls": "ok" if not auto_left else "warn"},
        {"k": "已中奖品", "v": ("%d 个 · 最近 %s" % (total, latest.get("prizeName") or "")) if total else "—"},
    ]
    msg = "；".join(steps[:6]) or "完成"
    return {"ok": True, "msg": msg, "steps": steps, "prizes": prizes, "metrics": metrics,
            "done_today": remain2 == 0 and not auto_left}
