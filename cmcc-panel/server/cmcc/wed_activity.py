"""当前周三充值日七天打卡，按公开前端允许的按钮状态执行。"""

import time

from .activities import ActivityClient, ActivityError, ActivityNetworkError, TaskSummary, identifier, number, record_prize
from .execution import progress
from .protocol import DEFAULT_ACT_URL
from .pacing import browse_wait, paced, pause

ENTRY = ("https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/1024101716"
         "?pageId=1849008675699650560&channelId=P00000093619")
API = "/hlwyxhdhub/api/wedrecharge/"
REWARD_STATUS = {2: "可领取", 3: "已领取待使用", 4: "未解锁", 5: "无库存",
                 6: "已使用", 7: "已过期", 9: "已锁定"}
SCRIPT_TASK_IDS = frozenset({"llym", "ljdk2", "ljdk4", "ljdk6", "ljdk7"})


def count(value, label):
    value = number(value, label)
    if not value.is_integer():
        raise ActivityError(label + "必须为整数")
    return int(value)


def binary(value, label):
    value = count(value, label)
    if value not in (0, 1):
        raise ActivityError(label + "格式不正确")
    return value == 1


def sign_state(client):
    state = client.data(API + "querySignActInfo")
    times = count(state.get("signTimes"), "连续打卡次数")
    if times > 7:
        raise ActivityError("连续打卡次数超出当前活动范围")
    today = binary(state.get("isTodaySign"), "今日打卡状态")
    broken = binary(state.get("isBroken"), "断签状态")
    end_month = binary(state.get("isEndMonth"), "月末状态")
    rd = count(state.get("rdStatus"), "打卡领奖状态")
    if rd not in REWARD_STATUS:
        raise ActivityError("打卡领奖状态未知，活动协议可能已变化")
    prize = state.get("prizeInfo")
    if not isinstance(prize, dict):
        raise ActivityError("打卡奖品状态格式不正确")
    stock = number(prize.get("stcok", prize.get("stock")), "打卡奖品库存")
    tasks = state.get("taskList")
    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
        raise ActivityError("周三打卡任务列表格式不正确")
    stages = {}
    for task in tasks:
        tid = identifier(task.get("taskId"))
        status = count(task.get("status"), "周三打卡任务状态")
        if status not in (0, 2) or tid in stages:
            raise ActivityError("周三打卡任务状态未知或重复")
        stages[tid] = status
    day = 1 if broken else min(times + (0 if today else 1), 7)
    return {"times": times, "today": today, "broken": broken, "end_month": end_month,
            "rd": rd, "stock": stock, "stages": stages, "day": day}


def can_punch(state):
    return (not state["today"] and not state["end_month"] and state["stock"] > 0
            and state["times"] < 7 and state["day"] in (2, 4, 6, 7)
            and state["stages"].get("ljdk%s" % state["day"]) == 0)


def can_browse_punch(state):
    return (not state["today"] and not state["end_month"] and state["stock"] > 0
            and state["times"] < 7 and state["day"] == 1
            and state["stages"].get("llym") == 0)


@paced('周三七天打卡', kind='task')
def run_wed(client, dry_run=False, sign_token=None):
    client.headers["login-check"] = "1"
    activity = client.data(API + "queryActivityInfo")
    show = activity.get("isSignShow")
    if not isinstance(show, bool):
        raise ActivityError("周三七天打卡展示状态格式不正确")
    if not show:
        return "周三充值日：当前未开放七天打卡，跳过"
    state = sign_state(client)
    before_times = state["times"]
    rewards = 0
    unknown_reward = False
    attempted_tasks = set()
    lines = []
    if can_browse_punch(state) and not dry_run:
        latest = sign_state(client)
        state = latest
        if can_browse_punch(latest):
            if not sign_token:
                raise ActivityError("第1天浏览需要签到页活动会话，请先运行登录换票")
            with ActivityClient(sign_token, emit=client.emit, progress=client.progress,
                                referer=DEFAULT_ACT_URL) as sign_client:
                sign_client.visit(DEFAULT_ACT_URL)
            progress(client, "[等待] 浏览签到页，官方最低 5 秒")
            browse_wait(5, emit=client.progress, sleeper=time.sleep)
            # A concurrent completion may have occurred while the page was open.
            state = sign_state(client)
        if can_browse_punch(state):
            uncertainty = None
            try:
                attempted_tasks.add("llym")
                client.call(API + "signFinishTask", {"taskId": "llym"})
            except ActivityNetworkError as error:
                uncertainty = error
                progress(client, "[复查] 浏览打卡响应中断，查询打卡状态，未重复提交")
            after = sign_state(client)
            if not after["today"] or after["times"] != state["times"] + 1:
                if uncertainty:
                    raise uncertainty
                raise ActivityError("周三浏览打卡后状态未确认，请在 App 核对")
            state = after
            lines.append("第1天浏览打卡成功并已复查")
    if can_punch(state) and not dry_run:
        latest = sign_state(client)
        if can_punch(latest) and latest["day"] == state["day"]:
            uncertainty = None
            try:
                attempted_tasks.add("ljdk%s" % state["day"])
                client.call(API + "signFinishTask", {"taskId": "ljdk%s" % state["day"]})
            except ActivityNetworkError as error:
                uncertainty = error
                progress(client, "[复查] 打卡响应中断，查询打卡状态，未重复提交")
            after = sign_state(client)
            if not after["today"] or after["times"] != state["times"] + 1:
                if uncertainty:
                    raise uncertainty
                raise ActivityError("周三打卡后状态未确认，停止领奖，请在 App 核对")
            state = after
            lines.append("轻松打卡成功并已复查")
        else:
            state = latest
    if state["rd"] == 2 and not dry_run:
        pause("领取周三七天打卡奖励", emit=client.progress)
        latest = sign_state(client)
        if latest["rd"] == 2:
            data = None
            uncertainty = None
            try:
                data = client.data(API + "receiveSign")
            except ActivityNetworkError as error:
                uncertainty = error
                progress(client, "[复查] 打卡领奖响应中断，查询领取状态，未重复领取")
            after = sign_state(client)
            if after["rd"] not in (3, 6):
                if uncertainty:
                    raise uncertainty
                raise ActivityError("周三领奖返回后状态未确认，请在 App 核对，未重复领取")
            prizes = data.get("actPrizes") if isinstance(data, dict) else None
            if data is None:
                unknown_reward = True
                prizes = []
                progress(client, "[确认] 七天打卡奖励状态已领取；奖品明细需核对活动记录")
            if not isinstance(prizes, list) or (not prizes and not unknown_reward) or any(
                    not isinstance(prize, dict) or not isinstance(prize.get("prizeName"), str)
                    or not prize["prizeName"].strip() or "\n" in prize["prizeName"]
                    or "\r" in prize["prizeName"] for prize in prizes):
                raise ActivityError("周三领奖成功但奖品列表格式不正确，请在 App 核对")
            for prize in prizes:
                # 八折充值券不按现金金额汇总，也不输出卡号。
                record_prize({"prizeName": prize["prizeName"]}, client.emit)
                rewards += 1
            state = after
            lines.append("七天打卡充值券已领取并复查")
        else:
            state = latest
    lines.append("连续打卡 %s/7，今日%s，奖励%s" % (
        state["times"], "已打卡" if state["today"] else "未打卡", REWARD_STATUS[state["rd"]]))
    if dry_run:
        lines.append("只读：未提交打卡或领奖")
    for line in lines:
        progress(client, "[详情] " + line)
    available_id = ("llym" if can_browse_punch(state) else
                    "ljdk%s" % state["day"] if can_punch(state) else None)
    script_stages = {tid: stage for tid, stage in state["stages"].items()
                     if tid in SCRIPT_TASK_IDS and (stage == 2 or tid == available_id or tid in attempted_tasks)}
    parts = ["打卡 %s/7" % state["times"],
             "今日%s" % ("已打卡" if state["today"] else "未打卡"),
             "本次打卡 +%s" % max(0, state["times"] - before_times)]
    if script_stages:
        parts.append("任务 %s/%s" % (
            sum(stage == 2 for stage in script_stages.values()), len(script_stages)))
    else:
        parts.insert(0, "周三打卡查询成功")
    parts.append("奖励 +%s 项" % rewards)
    summary = ("只读：" if dry_run else "") + "；".join(parts)
    unresolved = sum(state["stages"].get(tid) != 2 for tid in attempted_tasks)
    if unresolved:
        summary += "；已提交打卡任务状态尚未确认"
    result = TaskSummary(summary + ("；领奖已确认，奖品明细待核对" if unknown_reward else ""),
                         failed_count=unresolved + int(unknown_reward))
    result.task_count, result.completed_count = len(script_stages), sum(stage == 2 for stage in script_stages.values())
    result.reported_prize_count = rewards
    result.internal_tasks = [{"taskId": tid, "status": stage} for tid, stage in script_stages.items()]
    result.raw_internal_tasks = [{"taskId": tid, "status": stage} for tid, stage in state["stages"].items()]
    result.excluded_tasks = [{"taskId": tid, "status": stage,
                              "excluded_reason": "需后续签到天数或当前不具备执行资格"}
                             for tid, stage in state["stages"].items() if tid not in script_stages]
    result.excluded_count = len(result.excluded_tasks)
    return result
