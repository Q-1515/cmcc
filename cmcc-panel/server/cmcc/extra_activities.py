"""已核实的评价币兑换及签到页单次秒杀。"""

import time

from .activities import ActivityError, ActivityNetworkError, TaskSummary, identifier, number, record_prize
from .execution import progress
from .pacing import paced

ASSESS = "/qwhdhub/assess/"
ASSESS_ENTRY = ("https://wx.10086.cn/qwhdhub/assess/1024071116"
                "?A_C_CODE=mbQ0p2z44K&channelId=P00000054182&yx=1182211444")
SECKILL = "/qwhdhub/api/mark/markSeckill/"


def flag(value, label):
    if value in (True, 1, "1", "true"):
        return True
    if value in (False, 0, "0", "false"):
        return False
    raise ActivityError(label + "缺失或格式不正确")


def accepted(result):
    if result.get("status") not in (None, "", "SUCCESS"):
        raise ActivityError("兑换未确认成功，请在 App 核对资格和结果")


def _seckill_scope_summary(zones, *, eligible=None, reason="", prizes=0, added=0, dry_run=False):
    done = lambda zone: isinstance(zone.get("prize"), dict) and str(zone["prize"].get("status")) == "1"
    tasks = [zone for zone in zones if done(zone) or zone is eligible]
    completed = sum(done(zone) for zone in tasks)
    text = ("只读：" if dry_run else "") + ("单次秒杀成功" if added else "单次秒杀查询成功")
    text += "；奖品 +%s 项；任务 %s/%s；本次完成 +%s" % (prizes, completed, len(tasks), added)
    result = TaskSummary(text)
    result.task_count, result.completed_count = len(tasks), completed
    result.reported_prize_count = prizes
    result.internal_tasks, result.raw_internal_tasks = tasks, zones
    result.excluded_tasks = [{**zone, "excluded_reason": reason} for zone in zones if zone not in tasks]
    result.excluded_count = len(result.excluded_tasks)
    result.availability_reason = reason
    return result


@paced('评价有礼', kind='task')
def rate_gift(client, dry_run=False, exchange=True):
    state = client.data(ASSESS + "markStatus", method="GET")
    flag(state.get("chance"), "本周评价状态")
    account = client.data("/qwhdhub/account/query")
    balance = number(account.get("balance"), "评价币余额")
    summary = "%s评价币查询成功；评价币余额 %g；话费券兑换 0 张" % (
        "只读：" if dry_run else "", balance)
    if not exchange:
        return summary
    info = client.data("/qwhdhub/activity/info", method="GET")
    prizes = info.get("prizes")
    if not isinstance(prizes, list) or any(not isinstance(p, dict) for p in prizes):
        raise ActivityError("评价奖品列表格式不正确")
    status = client.data(ASSESS + "prizeStatus", method="GET")
    remain = number(status.get("remain"), "评价兑换次数")
    eligibility = status.get("prizeStatusHashMap")
    if not isinstance(eligibility, dict):
        raise ActivityError("评价兑换资格格式不正确")
    target = next((p for p in prizes if p.get("name") == "2元话费券"), None)
    if target is None or remain == 0:
        progress(client, "[详情] 当前无可兑换的 2元话费券")
        return summary
    pid = identifier(target.get("id"))
    chance = eligibility.get(pid)
    if not isinstance(chance, dict):
        raise ActivityError("评价奖品资格缺失")
    if not flag(chance.get("stockStatus"), "评价奖品库存状态"):
        progress(client, "[详情] 2元话费券无库存")
        return summary
    if not flag(chance.get("chanceStatus"), "评价奖品兑换资格"):
        progress(client, "[详情] 2元话费券已兑换或暂无资格")
        return summary
    cost = number(target.get("exchangePrice"), "评价奖品兑换价格")
    if cost <= 0:
        raise ActivityError("评价奖品兑换价格必须大于零")
    if balance < cost:
        progress(client, "[详情] 评价币不足，需 %g" % cost)
        return summary
    if dry_run:
        progress(client, "[详情] 可兑换 2元话费券，消耗 %g 评价币；未兑换" % cost)
        return summary
    result = None
    uncertainty = None
    try:
        result = client.call(ASSESS + "redeem", {"prizeId": pid,
                             "time": int(time.time() * 1000)}, method="GET")
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] 评价兑换响应中断，查询余额和领取资格，未重复兑换")
    if result is not None:
        accepted(result)
    reward = result.get("data") if isinstance(result, dict) else None
    reward = dict(reward) if isinstance(reward, dict) else {}
    reward.setdefault("prizeName", target["name"])
    after_balance = number(client.data("/qwhdhub/account/query").get("balance"), "兑换后评价币余额")
    after = client.data(ASSESS + "prizeStatus", method="GET")
    after_map = after.get("prizeStatusHashMap")
    after_chance = after_map.get(pid) if isinstance(after_map, dict) else None
    if not isinstance(after_chance, dict):
        raise ActivityError("评价兑换已返回成功，但兑换后的资格未确认，请在 App 核对")
    after_eligible = flag(after_chance.get("chanceStatus"), "兑换后资格")
    after_remain = number(after.get("remain"), "兑换后次数")
    if (after_balance > balance - cost and after_eligible and after_remain >= remain):
        if uncertainty:
            raise uncertainty
        raise ActivityError("评价兑换已返回成功，但余额和资格尚未更新，请在 App 核对")
    if uncertainty and after_eligible and after_remain >= remain:
        raise uncertainty
    reward["prizeCategory"] = "FEE"
    reward["prizeValue"] = 2
    record_prize(reward, client.emit)
    return "评价币查询成功；评价币余额 %g；话费券兑换 1 张" % after_balance


@paced('假期秒杀', kind='task', time_sensitive=True)
def holiday_seckill(client, dry_run=False):
    now = number(client.data(SECKILL + "sysTime").get("sysTime"), "服务器时间")
    if now <= 0:
        raise ActivityError("服务器时间格式不正确")
    config = client.call(SECKILL + "secConfig").get("data")
    if config is None:
        return _seckill_scope_summary([], reason="活动当前没有配置场次", dry_run=dry_run)
    if not isinstance(config, dict):
        raise ActivityError("秒杀活动配置格式不正确")
    data = config.get("secKillData")
    zones = data.get("secKillZones") if isinstance(data, dict) else None
    if not isinstance(zones, list):
        raise ActivityError("秒杀场次列表格式不正确")
    active = []
    for zone in zones:
        if not isinstance(zone, dict):
            raise ActivityError("秒杀场次格式不正确")
        start = number(zone.get("startTime"), "场次开始时间")
        end = number(zone.get("endTime"), "场次结束时间")
        if start >= end:
            raise ActivityError("秒杀场次时间范围不正确")
        if start <= now < end:
            active.append((zone, start, end))
    if not active:
        return _seckill_scope_summary(zones, reason="当前没有开放场次", dry_run=dry_run)
    zone, start, end = active[0]
    prize = zone.get("prize")
    if not isinstance(prize, dict):
        raise ActivityError("秒杀奖品格式不正确")
    prize_status = str(prize.get("status"))
    if prize_status == "1":
        return _seckill_scope_summary([zone], reason="本场已领取", dry_run=dry_run)
    if prize_status != "0":
        raise ActivityError("秒杀奖品领取状态未知，停止操作")
    stock = number(prize.get("leaveStock"), "秒杀库存")
    if stock == 0:
        return _seckill_scope_summary([zone], reason="本场库存为零", dry_run=dry_run)
    mark = client.data(SECKILL + "todayMarkStatus").get("markStatus")
    if not isinstance(mark, str) or not mark:
        raise ActivityError("秒杀签到资格缺失或格式不正确")
    if mark != "marked":
        return _seckill_scope_summary([zone], reason="未获得当日签到资格，请先运行每日签到", dry_run=dry_run)
    sid, pid = identifier(zone.get("id")), identifier(prize.get("id"))
    if dry_run:
        return _seckill_scope_summary([zone], eligible=zone, dry_run=True)
    fresh = number(client.data(SECKILL + "sysTime").get("sysTime"), "服务器时间")
    if not start <= fresh < end:
        return _seckill_scope_summary([zone], reason="场次窗口已结束或时间变化")
    result = None
    uncertainty = None
    try:
        result = client.call(SECKILL + "redeem", {
            "secId": sid, "prizeId": pid},
            allowed_statuses=("ZONE_TODAY_COMPLETE",))
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] 秒杀响应中断，查询本场领取状态，未重复提交")
    if result is not None and result.get("status") == "ZONE_TODAY_COMPLETE":
        completed_zone = {**zone, "prize": {**prize, "status": "1"}}
        return _seckill_scope_summary([completed_zone], reason="服务端确认本场已领取")
    if result is not None:
        accepted(result)
    reward = result.get("data") if isinstance(result, dict) else None
    reward = dict(reward) if isinstance(reward, dict) else {}
    if prize.get("name"):
        reward.setdefault("prizeName", prize["name"])
    latest = client.data(SECKILL + "secConfig").get("secKillData")
    latest_zones = latest.get("secKillZones") if isinstance(latest, dict) else None
    if not isinstance(latest_zones, list):
        raise ActivityError("秒杀已返回成功，但领取后场次状态格式不正确")
    current = next((z for z in latest_zones if isinstance(z, dict) and str(z.get("id")) == sid), None)
    if (not isinstance(current, dict) or not isinstance(current.get("prize"), dict)
            or str(current["prize"].get("status")) != "1"):
        if uncertainty:
            raise uncertainty
        raise ActivityError("秒杀已返回成功，但领取状态尚未确认，请在 App 核对")
    record_prize(reward, client.emit)
    return _seckill_scope_summary([current], prizes=1, added=1)
