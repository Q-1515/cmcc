"""日日领好礼（dev.coc.10086.cn / coc3 画布 271rrlhlbld）：累计签到 + 砸金蛋。

页面：/coc3/canvas/rightsmarket-h5-canvas/online/271rrlhlbld?channelCode=P00000131356
画布 layout：production.rightsmarket-h5-canvas.online.layout.271rrlhlbld.json
  -> 组件 Rights-AccumulatedSignComp（累计签到，taskId 3157）
  -> 组件 Rights-PicLotteryComp（砸金蛋，activityId 18091「新版幸运三日签砸金蛋每日抽奖」）

接口（POST，dev.coc.10086.cn/coc3/coc3-market-activity/cmpp-manage，头与 zhouzhou 相同）：
  task/visit                 {channelCode, visitUrl}            上报活动页访问（每周来访）
  task/getTaskSignInfo       {taskId:3157, needLimit:0}
        -> accumulateCount（本月累计签到天数）/ signToday / skuList（第1/2/3次奖励）
  task/sign                  {taskId:3157}                      今日签到；已签返 -1108 您今天已经完成打卡
  lottery/residueLotteryCount {activityId:18091}                -> data: 剩余砸蛋次数
  lottery/lottery            {activityId,channelNo,referer,wtAc,wtAcId}  砸金蛋
资格：每个自然月累计互动满 3 日后，自第 3 日起每日可砸 1 次；
      未达标时 lottery/currentLottery 返 resultCode -18106「抱歉，活动资格不符」。
"""
import time
import uuid

import cmcc

ID = "rrllh"
TITLE = "日日领好礼（累计签到 + 砸金蛋）"
ORDER = 6

HOST = "dev.coc.10086.cn"
BASE = "/coc3/coc3-market-activity/cmpp-manage"
ACT = 18091
SIGN_TASK = 3157
CHANNEL = "P00000131356"
PAGE = "271rrlhlbld"
REF = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/"
       + PAGE + "?channelCode=" + CHANNEL)
XRW = "com.cqmc.client"
UNLOCK_DAYS = 3          # 月累计签到满 3 天解锁每日砸蛋

_LAST_WINS = []          # 本轮砸到的奖品名


def _headers(client):
    cfg = getattr(client, "cfg", None) or {}
    cookie = cfg.get("cookie_coc") or ""
    phone = cfg.get("biz_token") or ""
    if not cookie or not phone:
        raise cmcc.AuthError("日日领好礼缺少 cookie_coc / biz_token，需要重新抓包")
    return {"X-Requested-With": XRW, "phone": phone, "Cookie": cookie,
            "Origin": "https://dev.coc.10086.cn",
            "Accept": "application/json, text/plain, */*"}


def _post(client, path, payload):
    r = client.post(path, payload, base=BASE, referer=REF, xrw=XRW,
                    host=HOST, extra=_headers(client))
    rc = r.get("resultCode")
    # 外层 code=200、内层 resultCode=-516 是 phone 头过期；外层 code=40 是 Cookie 失效
    if str(r.get("code")) == "40":
        raise cmcc.AuthError("Cookie 已失效（%s），需要重新抓包更新" % r.get("msg"))
    if isinstance(r.get("data"), dict) and str(r["data"].get("resultCode")) == "-516":
        raise cmcc.AuthError("phone(tok) 已失效，需要重新抓包更新 biz_token")
    if rc == -516:
        raise cmcc.AuthError("phone(tok) 已失效，需要重新抓包更新 biz_token")
    return r


def _sign_info(client):
    """本月累计签到天数 / 今日是否已签。"""
    r = _post(client, "/task/getTaskSignInfo", {"taskId": SIGN_TASK, "needLimit": 0})
    if r.get("resultCode") != 0:
        raise cmcc.ApiError("getTaskSignInfo 失败: %s %s"
                            % (r.get("resultCode"), r.get("msg")))
    d = r.get("data") or {}
    return {"days": int(d.get("accumulateCount") or 0),
            "today": bool(d.get("signToday")),
            "skus": d.get("skuList") or []}


def _remain(client):
    r = _post(client, "/lottery/residueLotteryCount", {"activityId": ACT})
    d = r.get("data")
    if isinstance(d, dict):                      # 内层业务失败
        return 0
    return int(d or 0)


def _prize_name(data):
    if not isinstance(data, dict):
        return ""
    for path in (("activitySales", "salesUnitName"), ("salesUnitName",),
                 ("prizeName",), ("skuName",), ("awardName",)):
        cur = data
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if cur:
            return str(cur)
    return ""


def _draw(client, steps, limit=5):
    wins = []
    for i in range(limit):
        r = _post(client, "/lottery/lottery", {
            "activityId": ACT, "channelNo": CHANNEL, "referer": PAGE,
            "wtAc": CHANNEL + "_", "wtAcId": str(uuid.uuid4()),
        })
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        name = _prize_name(data)
        if str(r.get("code")) == "200":
            if name and name != "未中奖":
                wins.append(name)
                steps.append("砸金蛋命中: %s" % name)
            else:
                steps.append("第 %d 次砸金蛋未中奖" % (i + 1))
        else:
            steps.append("第 %d 次砸金蛋失败: %s %s" % (i + 1, r.get("code"), r.get("msg")))
            break
        time.sleep(1.5)
        if _remain(client) <= 0:
            break
    return wins


def status(client):
    info = _sign_info(client)
    days, today = info["days"], info["today"]
    remain = _remain(client)
    unlocked = days >= UNLOCK_DAYS
    metrics = [
        {"k": "本月累计签到", "v": "%d/%d 天" % (days, UNLOCK_DAYS),
         "cls": "ok" if unlocked else "warn"},
        {"k": "今日签到", "v": "已签" if today else "未签",
         "cls": "ok" if today else "warn"},
        {"k": "砸金蛋机会", "v": "%d 次" % remain,
         "cls": "ok" if remain > 0 else "warn"},
        {"k": "本轮已中", "v": "、".join(_LAST_WINS) if _LAST_WINS else "—",
         "cls": "ok" if _LAST_WINS else ""},
    ]
    note = "签到满 3 天解锁每日砸金蛋" if not unlocked else "每日砸金蛋已解锁"
    return {"metrics": metrics, "note": note, "done_today": today and remain == 0}


def run(client):
    global _LAST_WINS
    steps = []
    prizes = []

    # 1) 上报活动页访问
    try:
        _post(client, "/task/visit", {"channelCode": CHANNEL, "visitUrl": PAGE})
        steps.append("活动页访问上报: 完成")
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("活动页访问上报跳过: %s" % exc)
    time.sleep(2)

    # 2) 今日签到
    info = _sign_info(client)
    steps.append("签到前: 本月累计 %d 天，今日%s" % (info["days"], "已签" if info["today"] else "未签"))
    if not info["today"]:
        r = _post(client, "/task/sign", {"taskId": SIGN_TASK})
        rc, msg = r.get("resultCode"), r.get("msg")
        if rc == 0:
            steps.append("今日签到: 成功 %s" % (msg or ""))
        elif rc == -1108:
            steps.append("今日签到: 已打过卡")
        else:
            steps.append("今日签到失败: %s %s" % (rc, msg))
        time.sleep(1)
        info = _sign_info(client)
        steps.append("签到后: 本月累计 %d 天" % info["days"])

    # 3) 砸金蛋
    remain = _remain(client)
    steps.append("砸金蛋机会 %d 次（需累计满 %d 天）" % (remain, UNLOCK_DAYS))
    wins = _draw(client, steps) if remain > 0 else []
    prizes += [{"name": w} for w in wins]
    _LAST_WINS = wins

    # 4) 复检
    info2 = _sign_info(client)
    remain2 = _remain(client)
    metrics = [
        {"k": "本月累计签到", "v": "%d/%d 天" % (info2["days"], UNLOCK_DAYS),
         "cls": "ok" if info2["days"] >= UNLOCK_DAYS else "warn"},
        {"k": "今日签到", "v": "已签" if info2["today"] else "未签",
         "cls": "ok" if info2["today"] else "warn"},
        {"k": "砸金蛋机会", "v": "%d 次" % remain2,
         "cls": "ok" if remain2 > 0 else "warn"},
        {"k": "本轮已中", "v": "、".join(wins) if wins else "—",
         "cls": "ok" if wins else ""},
    ]
    msg = "；".join(steps[:6]) or "完成"
    return {"ok": True, "msg": msg, "steps": steps, "prizes": prizes,
            "metrics": metrics, "done_today": info2["today"] and remain2 == 0}
