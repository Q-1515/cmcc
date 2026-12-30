"""网龄惊喜礼（盲盒抽奖，dev.coc.10086.cn / activityId 16096）。

页面    https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/wljxmh
        ?channelCode=P00000122499
        dev.coc.10086.cn /coc3/coc3-market-activity/cmpp-manage（与周周/幸运转转赚同网关）
参数    channelNo P00000122499 / wtAc P00000131356_
        抽奖 referer 字段是带 & 的旧页路径 "https://dev.coc.10086.cn/coc/web6/ageFeedbackV2/&wljxmh"
次数    每月按网龄给对应次数（ndraw 1），当月不用清零、不累计；盲盒 lotteryType 1
活动期  2026-05-01 ~ 2026-12-31
任务    页面无任务列表，只有一条访问上报：{"channelCode":"P00000122499","visitUrl":"wljxmh"}
抽中后 lotteryRecord 会给在 lottery 响应里，必须再 receivePrize 带 serialNumbers 才到账。

实测：不带头部 wasmParams / gr-risk-p3 也能进入业务层（2026-12-24 验证返回 -61004 无次数）。
"""
import time

import cmcc

from . import cmpp3

ID = "wljxmh"
TITLE = "网龄惊喜礼（每月盲盒抽奖）"
ORDER = 9

ACT = 16096
CHANNEL = "P00000122499"
REF = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/"
       "wljxmh?channelCode=" + CHANNEL)
REFERER = "https://dev.coc.10086.cn/coc/web6/ageFeedbackV2/&wljxmh"
WTAC = "P00000131356_"

_LAST_WINS = []


def _shop(client):
    return cmpp3.Shop(client, ACT, CHANNEL, REF, REFERER, WTAC, "网龄惊喜礼")


def _end_time(client, shop):
    """活动名/截止日，顺带当一次连通性检查。"""
    try:
        r = shop.post("/lottery/currentLottery", {"activityId": ACT, "scene": 1})
    except cmcc.AuthError:
        raise
    except cmcc.ApiError:
        return ""
    act = ((r.get("data") or {}).get("activity") or {})
    end = str(act.get("endTime") or "")[:10]
    return end


def status(client):
    s = _shop(client)
    remain = s.remain()
    end = _end_time(client, s)
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain, "cls": "ok" if remain > 0 else "warn"},
        {"k": "本轮已中", "v": "、".join(_LAST_WINS) if _LAST_WINS else "—",
         "cls": "ok" if _LAST_WINS else ""},
    ]
    note = "活动至 %s，次数按月清零（线上说明：2026-12-31 截止）" % (end or "2026-12-31")
    return {"metrics": metrics, "note": note, "done_today": remain == 0}


def run(client):
    global _LAST_WINS
    s = _shop(client)
    steps = []
    prizes = []

    remain0 = s.remain()
    steps.append("初始抽奖机会 %d 次" % remain0)

    # 访问上报（页面无任务，只有这一条）
    try:
        r = s.visit({"channelCode": CHANNEL, "visitUrl": "wljxmh"})
        steps.append("页面访问上报: %s" % ("成功" if cmpp3.ok(r) else str(r.get("msg") or r.get("code"))))
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("页面访问上报跳过: %s" % exc)
    time.sleep(1.5)

    remain = s.remain()
    steps.append("上报后抽奖机会 %d 次" % remain)
    wins = cmpp3.draw_all(s, steps) if remain > 0 else []
    prizes += [{"name": w} for w in wins]
    if wins:
        _LAST_WINS = wins

    remain2 = s.remain()
    metrics = [
        {"k": "抽奖机会", "v": "%d 次" % remain2, "cls": "ok" if remain2 > 0 else "warn"},
        {"k": "本轮已中", "v": "、".join(wins) if wins else "—", "cls": "ok" if wins else ""},
    ]
    return {"ok": True, "msg": "；".join(steps[:8]) or "完成", "steps": steps, "prizes": prizes,
            "metrics": metrics, "done_today": remain2 == 0}
