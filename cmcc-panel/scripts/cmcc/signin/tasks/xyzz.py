"""幸运转转赚（dev.coc.10086.cn / activityId 17926）：做浏览任务 + 每月抽奖。

页面    https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/xyzzz?pageRecorded=true
        dev.coc.10086.cn /coc3/coc3-market-activity/cmpp-manage（与周周有权益同网关）
身份    phone: biz_token + Cookie: cookie_coc（同 cmpp3.headers）
参数    channelNo P00000011939 / wtAc P00000131356_ / 抽奖 referer 字段固定 "xyzzz"
次数    每月 1 次直接抽 + 1 次「浏览我的权益页」任务（taskId 3274），当月不累计、次月清零
活动期  2026-11-18 ~ 2027-01-15

上报口径（抓包还原）：
  进页面      POST task/visit {"channelCode":"P00000010835","visitUrl":"wdqy"}
  完成任务    POST task/visit {"channelCode":"P00000011939","visitUrl":"xyzzz","taskId":3274}
抽中后 lotteryRecord 会给在 lottery 响应里，必须再 receivePrize 带 serialNumbers 才到账。

实测：不带头部 wasmParams / gr-risk-p3 也能进入业务层（2026-12-24 验证返回 -61004 无次数）。
"""
import time

import cmcc

from . import cmpp3

ID = "xyzz"
TITLE = "幸运转转赚（月度抽奖 + 浏览我的权益页）"
ORDER = 8

ACT = 17926
CHANNEL = "P00000011939"
PAGE_CHANNEL = "P00000010835"
REF = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/"
       "xyzzz?pageRecorded=true")
REFERER = "xyzzz"
WTAC = "P00000131356_"

TASK_IDS = [3274]
TASK_NAME = {3274: "浏览我的权益页"}
TASK_PAGE = {3274: "xyzzz"}

_LAST_WINS = []


def _shop(client):
    return cmpp3.Shop(client, ACT, CHANNEL, REF, REFERER, WTAC, "幸运转转赚")


def status(client):
    s = _shop(client)
    remain = s.remain()
    todo = s.todo(TASK_IDS)
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain, "cls": "ok" if remain > 0 else "warn"},
        {"k": "待做任务", "v": "%d 个" % len(todo), "cls": "ok" if not todo else "warn"},
        {"k": "本轮已中", "v": "、".join(_LAST_WINS) if _LAST_WINS else "—",
         "cls": "ok" if _LAST_WINS else ""},
    ]
    return {"metrics": metrics, "note": "活动至 2027-01-15，次数当月清零",
            "done_today": remain == 0 and not todo}


def run(client):
    global _LAST_WINS
    s = _shop(client)
    steps = []
    prizes = []

    remain0 = s.remain()
    steps.append("初始抽奖机会 %d 次" % remain0)

    # 页面访问上报（前端进页即发，先补一条）
    try:
        r = s.visit({"channelCode": PAGE_CHANNEL, "visitUrl": "wdqy"})
        steps.append("页面访问上报: %s" % ("成功" if cmpp3.ok(r) else str(r.get("msg") or r.get("code"))))
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("页面访问上报跳过: %s" % exc)
    time.sleep(1.5)

    todo = s.todo(TASK_IDS)
    steps.append("待做任务 %d 个" % len(todo))
    for t in todo:
        tid = int(t.get("taskId"))
        try:
            r = s.visit({"channelCode": CHANNEL, "visitUrl": TASK_PAGE.get(tid, "xyzzz"), "taskId": tid})
            steps.append("%s: %s" % (TASK_NAME.get(tid, tid),
                                     "完成" if cmpp3.ok(r) else "失败(%s)" % (r.get("msg") or r.get("code"))))
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("%s: 异常(%s)" % (TASK_NAME.get(tid, tid), exc))
        time.sleep(2)

    remain = s.remain()
    steps.append("任务后抽奖机会 %d 次" % remain)
    wins = cmpp3.draw_all(s, steps) if remain > 0 else []
    prizes += [{"name": w} for w in wins]
    if wins:
        _LAST_WINS = wins

    remain2 = s.remain()
    todo2 = s.todo(TASK_IDS)
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain2, "cls": "ok" if remain2 > 0 else "warn"},
        {"k": "待做任务", "v": "%d 个" % len(todo2), "cls": "ok" if not todo2 else "warn"},
        {"k": "本轮已中", "v": "、".join(wins) if wins else "—", "cls": "ok" if wins else ""},
    ]
    return {"ok": True, "msg": "；".join(steps[:8]) or "完成", "steps": steps, "prizes": prizes,
            "metrics": metrics, "done_today": remain2 == 0 and not todo2}
