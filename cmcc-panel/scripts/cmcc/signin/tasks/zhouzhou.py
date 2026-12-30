"""周周有权益（dev.coc.10086.cn / activityId 17765）：做浏览任务 -> 攒次数 -> 抽奖。

与 wx.10086.cn 那套不是同一个域：
  host  dev.coc.10086.cn
  base  /coc3/coc3-market-activity/cmpp-manage
  头    X-Requested-With: com.cqmc.client
        phone: <bizToken>      <- wasm/gettoken 返回的 benefit_phone，实测固定可用
        Referer: .../online/zzcj2?channelCode=P00000152631
        Cookie: config.json 里的 cookie_coc

实测（无需 wasmParams / gr-risk-p3 也能抽）：
  抽奖机会 = 每月首访 2 次 + 每周来访 1 次 + 每个浏览任务 1 次，当月清零。
  每个浏览任务只要 POST task/visit {channelCode, visitUrl, taskId} 即可完成，
  同一时刻连发会返回 data:"访问过于频繁"，隔 ~15s 重发即可。
  完成一个任务后 residueLotteryCount +1。

接口：
  POST /lottery/currentLottery        {"activityId":17765,"scene":1}   活动信息/lotteryCheck
  POST /lottery/residueLotteryCount   {"activityId":17765}             -> data: 剩余次数(int)
  POST /task/getTaskList              {taskIdList,scene,moduleSource,queryType} -> taskQueryTimeVOS[]
  POST /task/visit                    {"channelCode","visitUrl","taskId"?}  上报访问/完成任务
  POST /lottery/lottery               {"activityId","channelNo","referer","wtAc","wtAcId"}
                                        -> data.activitySales.salesUnitName（"未中奖" 或奖品名）
"""
import time
import uuid

import cmcc

ID = "zhouzhou"
TITLE = "周周有权益（做任务抽天猫满减券）"
ORDER = 4

HOST = "dev.coc.10086.cn"
BASE = "/coc3/coc3-market-activity/cmpp-manage"
ACT = 17765
CHANNEL = "P00000152631"
REF = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/"
       "zzcj2?channelCode=" + CHANNEL)
XRW = "com.cqmc.client"

TASK_IDS = [3144, 3145, 3146, 3147, 3148, 3149, 3150, 3151, 3152]
# taskId -> 任务页 page code（来自 zzcj3.layout.json 的 btnUnDoneUrl）
TASK_PAGE = {
    3144: "wdqy",             # 浏览我的权益页
    3145: "zzcj3",            # 浏览签到有礼活动
    3146: "home",             # 访问移动爱购商城
    3147: "zzcj3",            # 浏览探索频道（站外 feed，沿用活动页码）
    3148: "szshhyy",          # 逛甄选专区
    3149: "jzhw",             # 逛九州好物专区
    3150: "tjhw2025MALL",     # 逛 19.9 元特价专区
    3151: "newbojin",         # 浏览铂金会员页面
    3152: "agzbj",            # 访问爱购直播间
}
TASK_NAME = {
    3144: "浏览我的权益页", 3145: "浏览签到有礼活动", 3146: "访问移动爱购商城",
    3147: "浏览探索频道", 3148: "逛甄选专区", 3149: "逛九州好物专区",
    3150: "逛19.9元特价专区", 3151: "浏览铂金会员页面", 3152: "访问爱购直播间",
}

_LAST_WINS = []          # 最近一轮抽到的奖品名（内存缓存，供 status 展示）


def _headers(client):
    cfg = getattr(client, "cfg", None) or {}
    cookie = cfg.get("cookie_coc") or ""
    phone = cfg.get("biz_token") or ""
    if not cookie or not phone:
        raise cmcc.AuthError("周周有权益缺少 cookie_coc / biz_token，需要重新抓包")
    return {"X-Requested-With": XRW, "phone": phone, "Cookie": cookie,
            "Origin": "https://dev.coc.10086.cn",
            "Accept": "application/json, text/plain, */*"}


def _post(client, path, payload):
    r = client.post(path, payload, base=BASE, referer=REF, xrw=XRW,
                    host=HOST, extra=_headers(client))
    if str(r.get("code")) in ("401", "403", "GOTO_LOGIN") or \
            str(r.get("resultCode")) in ("401", "403"):
        raise cmcc.AuthError("Cookie 已失效（%s），需要重新抓包更新" % r.get("msg"))
    return r


def _remain(client):
    r = _post(client, "/lottery/residueLotteryCount", {"activityId": ACT})
    data = r.get("data")
    if isinstance(data, dict):
        rc = str(data.get("resultCode"))
        if rc in ("-516", "401", "403"):
            raise cmcc.AuthError("登录票据已失效（%s），需要重新抓包" % rc)
        for k in ("remainNum", "residueCount", "residueLotteryCount", "count", "num"):
            if k in data:
                data = data.get(k)
                break
        else:
            data = 0
    try:
        return int(data or 0)
    except (TypeError, ValueError):
        return 0


def _tasks(client):
    r = _post(client, "/task/getTaskList",
              {"taskIdList": TASK_IDS, "scene": 0, "moduleSource": 0, "queryType": 0})
    if r.get("resultCode") != 0:
        raise cmcc.ApiError("getTaskList 失败: %s %s" % (r.get("resultCode"), r.get("msg")))
    return (r.get("data") or {}).get("taskQueryTimeVOS") or []


def _todo(tasks):
    return [t for t in tasks if int(t.get("completedNum") or 0) < int(t.get("totalNum") or 1)]


def _visit(client, task_id, tries=5):
    """上报某个任务页访问；限流时（访问过于频繁）等 15s 重试。"""
    page = TASK_PAGE.get(task_id, "zzcj3")
    for i in range(tries):
        r = _post(client, "/task/visit",
                  {"channelCode": CHANNEL, "visitUrl": page, "taskId": task_id})
        data = r.get("data")
        if isinstance(data, str) and "频繁" in data:
            time.sleep(15)
            continue
        if r.get("resultCode") == 0 and not isinstance(data, str):
            return True, "完成"
        return False, str(data or r.get("msg"))
    return False, "重试 %d 次仍被限流" % tries


def _draw(client, steps):
    """把剩余次数一次抽完，返回抽到的奖品名列表。"""
    cfg = getattr(client, "cfg", None) or {}
    ref = cfg.get("coc_referer") or "zzcj3"
    wins = []
    for i in range(10):
        r = _post(client, "/lottery/lottery", {
            "activityId": ACT, "channelNo": CHANNEL,
            "referer": ref,
            "wtAc": "P00000153130_", "wtAcId": str(uuid.uuid4()),
        })
        data = r.get("data") or {}
        sale = (data.get("activitySales") or {})
        name = sale.get("salesUnitName") or ""
        if name and name != "未中奖":
            wins.append(name)
            steps.append("抽中: %s" % name)
        else:
            steps.append("第 %d 抽未中奖" % (i + 1))
        time.sleep(1.5)
        if _remain(client) <= 0:
            break
    return wins


def _conf(client):
    try:
        r = _post(client, "/lottery/currentLottery", {"activityId": ACT, "scene": 1})
    except cmcc.AuthError:
        raise
    except cmcc.ApiError:
        return {}
    return (r.get("data") or {}).get("activity") or {}


def status(client):
    act = _conf(client)
    remain = _remain(client)
    todo = _todo(_tasks(client))
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain, "cls": "ok" if remain > 0 else "warn"},
        {"k": "待做任务", "v": "%d 个" % len(todo), "cls": "ok" if not todo else "warn"},
        {"k": "本轮已中", "v": "、".join(_LAST_WINS) if _LAST_WINS else "—",
         "cls": "ok" if _LAST_WINS else ""},
    ]
    note = ""
    if act.get("endTime"):
        note = "活动至 %s" % act["endTime"][:10]
    return {"metrics": metrics, "note": note, "done_today": remain == 0 and not todo}


def run(client):
    global _LAST_WINS
    steps = []
    prizes = []

    remain0 = _remain(client)
    steps.append("初始抽奖机会 %d 次" % remain0)

    # 先上报活动页本身（每周来访 +1 次就靠这个）
    try:
        _post(client, "/task/visit", {"channelCode": CHANNEL, "visitUrl": "zzcj3"})
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("页面访问上报跳过: %s" % exc)
    time.sleep(2)

    todo = _todo(_tasks(client))
    steps.append("待做任务 %d 个" % len(todo))
    for t in todo:
        tid = int(t["taskId"])
        ok, info = _visit(client, tid)
        steps.append("%s: %s" % (TASK_NAME.get(tid, tid), "完成" if ok else "失败(%s)" % info))
        time.sleep(3)

    remain = _remain(client)
    steps.append("任务后抽奖机会 %d 次" % remain)
    wins = _draw(client, steps) if remain > 0 else []
    prizes += [{"name": w} for w in wins]
    _LAST_WINS = wins

    remain2 = _remain(client)
    todo2 = _todo(_tasks(client))
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain2, "cls": "ok" if remain2 > 0 else "warn"},
        {"k": "待做任务", "v": "%d 个" % len(todo2), "cls": "ok" if not todo2 else "warn"},
        {"k": "本轮已中", "v": "、".join(wins) if wins else "—", "cls": "ok" if wins else ""},
    ]
    msg = "；".join(steps[:8]) or "完成"
    return {"ok": True, "msg": msg, "steps": steps, "prizes": prizes, "metrics": metrics,
            "done_today": remain2 == 0 and not todo2}
