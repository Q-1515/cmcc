"""AI 尝鲜专区的资格查询、官方 DIY 浏览流程和单次免费抽奖。"""

import base64
import datetime
import json
import zlib

from .activities import (ActivityError, ActivityNetworkError, CN_TZ, NO_PRIZE,
                         TaskSummary, identifier, number, record_prize)
from .diy_activities import (advance_tasks, prepare_task_scope, script_tasks, task_exclusion_reason,
                              task_identity)
from .execution import completed_delta, diy_done, progress, tasks_summary
from .pacing import paced, pause

ENTRY = "https://wx.10086.cn/qwhdhub/diy-client/1126057252?A_C_CODE=pekBDIovWD&channelId=P00000118845&yx=1601574001"
INFO = "/qwhdhub/diyActivity/info/1126057252"
REMAIN = "/qwhdhub/diyLottery/period/remain/"
TASKS = "/qwhdhub/diyTask/list/"
DRAW = "/qwhdhub/diyLottery/lotterySafely/"
COUNTS = ("remain", "remainGameVal", "todayRemain", "monthRemain", "remainTimes", "winRemain")


class AiUnavailable(ActivityError):
    """The official page explicitly disallows the current execution channel."""


def unavailable_result(reason):
    result = TaskSummary("AI 尝鲜：当前无可执行任务；本次未抽奖")
    result.task_count = result.completed_count = result.added_count = 0
    result.excluded_count = 0
    result.internal_tasks = result.raw_internal_tasks = result.excluded_tasks = []
    result.unavailable = result.skip_metrics = True
    result.unavailable_reason = reason
    result.skipped_count = 1
    return result


def now_cn():
    return datetime.datetime.now(CN_TZ)


def success_data(result):
    if result.get("code") != "SUCCESS" or result.get("status") not in (None, "", "SUCCESS"):
        raise ActivityError("AI 尝鲜查询状态未确认，停止抽奖")
    return result.get("data")


def component_info(client):
    data = success_data(client.call(INFO, method="GET"))
    raw = data.get("activityPageConfigJson") if isinstance(data, dict) else None
    if not isinstance(raw, str):
        raise ActivityError("AI 尝鲜页面配置格式不正确")
    try:
        try:
            config = json.loads(raw)
        except ValueError:
            config = json.loads(zlib.decompress(base64.b64decode(raw, validate=True)))
    except (ValueError, zlib.error):
        raise ActivityError("AI 尝鲜页面配置无法解析") from None
    if not isinstance(config, dict) or not isinstance(config.get("pages"), list):
        raise ActivityError("AI 尝鲜页面列表格式不正确")
    pending, found = [], []
    for page in config["pages"]:
        if not isinstance(page, dict) or not isinstance(page.get("elements"), list):
            raise ActivityError("AI 尝鲜页面元素格式不正确")
        pending.extend(page["elements"])
    while pending:
        element = pending.pop()
        if not isinstance(element, dict) or not isinstance(element.get("children", []), list):
            raise ActivityError("AI 尝鲜页面元素格式不正确")
        if element.get("componentName") == "btnPlay":
            found.append(element)
        pending.extend(element.get("children", []))
    if len(found) != 1:
        raise ActivityError("AI 尝鲜页面没有唯一的抽奖组件，停止抽奖")
    component = identifier(found[0].get("elementId"))
    props = found[0].get("pluginProps")
    if isinstance(props, dict) and "enableSpecificChannel" in props and not isinstance(
            props["enableSpecificChannel"], bool):
        raise ActivityError("AI 尝鲜渠道限制状态格式不正确")
    if not isinstance(props, dict):
        raise ActivityError("AI 尝鲜抽奖渠道配置格式不正确")
    if props.get("enableSpecificChannel") is True:
        channels = props.get("channel")
        if not isinstance(channels, list) or any(not isinstance(channel, str) for channel in channels):
            raise ActivityError("AI 尝鲜抽奖渠道配置格式不正确")
        if "app" not in channels:
            raise AiUnavailable("当前抽奖渠道不支持 App")
    methods = config.get("playMethodInfos")
    if not isinstance(methods, list) or any(not isinstance(item, dict) for item in methods):
        raise ActivityError("AI 尝鲜抽奖玩法配置格式不正确")
    matches = [item for item in methods if isinstance(item.get("actPlayMethod"), dict)
               and item["actPlayMethod"].get("componentId") == component]
    if len(matches) != 1 or matches[0]["actPlayMethod"].get("code") != "btnplay":
        raise ActivityError("AI 尝鲜抽奖组件与玩法未唯一关联")
    activity, high = matches[0].get("activity"), matches[0].get("playMethodHighConfig")
    if not isinstance(activity, dict) or not isinstance(high, dict):
        raise ActivityError("AI 尝鲜活动有效期或机会配置缺失")
    try:
        start = datetime.datetime.strptime(activity["startAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)
        finish = datetime.datetime.strptime(activity["finishAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)
    except (KeyError, TypeError, ValueError):
        raise ActivityError("AI 尝鲜活动有效期格式不正确") from None
    if start > finish:
        raise ActivityError("AI 尝鲜活动有效期格式不正确")
    if (str(high.get("gameHighType")) != "1" or number(high.get("oneTimeValue"), "单次机会消耗") != 1
            or high.get("playMethodHighParticipateTimeRuleList") != []):
        raise ActivityError("AI 尝鲜免费机会或参与时间配置已变化，停止抽奖")
    if not isinstance(high.get("playMethodGroupFlag"), bool):
        raise ActivityError("AI 尝鲜参与资格配置缺失")
    return component, start, finish, high["playMethodGroupFlag"]


def balance(client, component):
    data = success_data(client.call(REMAIN + component))
    if not isinstance(data, dict):
        raise ActivityError("AI 尝鲜剩余机会格式不正确")
    counts = {}
    for key in COUNTS:
        if data.get(key) is None and key not in ("remain", "remainGameVal"):
            continue
        value = number(data.get(key), "AI 尝鲜剩余额度")
        if not value.is_integer():
            raise ActivityError("AI 尝鲜剩余额度必须为整数")
        counts[key] = value
    return counts


def task_list(client, component):
    tasks = success_data(client.call(TASKS + component, method="GET"))
    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
        raise ActivityError("AI 尝鲜任务列表格式不正确")
    ids = [identifier(task.get("taskId")) for task in tasks if task.get("taskId") not in (None, "")]
    if len(ids) != len(set(ids)):
        raise ActivityError("AI 尝鲜任务 ID 重复")
    return tasks


def complete_ai_tasks(client, component, native_context=None):
    before = script_tasks(task_list(client, component))
    after, _ = advance_tasks(client, component, before, lambda: task_list(client, component),
                             native_context=native_context)
    return completed_delta(before, after, diy_done)


@paced('AI尝鲜任务', kind='task')
def run_ai(client, dry_run=False, auto_tasks=False, app_token=None, phone=None, profile=None):
    client.headers["login-check"] = "1"
    try:
        component, start, finish, eligible = component_info(client)
    except AiUnavailable as unavailable:
        return unavailable_result(str(unavailable))
    if not start <= now_cn() <= finish:
        return unavailable_result("当前不在活动有效期")
    if not eligible:
        return unavailable_result("当前不满足参与客群条件")
    before = balance(client, component)
    raw_tasks = task_list(client, component)
    native_context = {"app_token": app_token, "phone": phone, "profile": profile}
    raw_tasks = prepare_task_scope(client, raw_tasks, component, native_context, dry_run)
    initial_tasks = script_tasks(raw_tasks, component, native_context)
    latest_tasks = initial_tasks
    if auto_tasks and initial_tasks and not dry_run:
        latest_tasks, _ = advance_tasks(client, component, initial_tasks,
                                        lambda: task_list(client, component), native_context=native_context)
        available = balance(client, component)
    else:
        available = before
    retained = script_tasks(latest_tasks, component, native_context)
    added = completed_delta(initial_tasks, retained, diy_done,
                            visible=lambda task: not task.get("_script_skipped"))
    lines = ["AI 尝鲜：" + (tasks_summary(retained, diy_done, added) if retained else "资格查询完成"),
             "抽奖机会 +%g；余额 %g" % (max(0, available["remain"] - before["remain"]), available["remain"])]
    failures = sum(not diy_done(task) or task.get("_script_flow_failed", False)
                   for task in retained if not task.get("_script_skipped")) if auto_tasks and not dry_run else 0
    def finish_result(text):
        result = TaskSummary(text, failed_count=failures)
        result.task_count, result.completed_count = len(retained), sum(diy_done(row) for row in retained)
        result.added_count = added
        result.internal_tasks = retained
        dynamic = {task_identity(row): task_exclusion_reason(row, component, native_context) for row in latest_tasks}
        result.raw_internal_tasks = [{"taskId": row.get("taskId"), "logical_id": task_identity(row),
                                      "name": row.get("name") or row.get("taskName") or "",
                                      "type": row.get("type"), "taskStage": row.get("taskStage"),
                                      "excluded_reason": dynamic.get(task_identity(row))
                                      or task_exclusion_reason(row, component, native_context)} for row in raw_tasks]
        result.excluded_tasks = [row for row in result.raw_internal_tasks if row["excluded_reason"]]
        result.excluded_count = len(result.excluded_tasks)
        return result
    if any(value == 0 for value in available.values()):
        progress(client, "[详情] 本次没有可用机会或已达限次")
        return finish_result(("只读：" if dry_run else "") + "；".join(lines + ["抽奖 0 次"]))
    if dry_run:
        progress(client, "[详情] 当前可免费抽一次，未提交")
        return finish_result("只读：" + "；".join(lines + ["抽奖 0 次"]))
    pause("AI尝鲜抽奖前", emit=client.progress)
    before_draw = balance(client, component)
    if not start <= now_cn() <= finish or any(value == 0 for value in before_draw.values()):
        progress(client, "[详情] 复查后无可用机会或不在有效期，本次未抽奖")
        return finish_result("；".join(lines + ["抽奖 0 次"]))
    result = None
    uncertainty = None
    try:
        result = client.call(DRAW + component, method="GET", allowed_codes=NO_PRIZE, allowed_statuses=NO_PRIZE)
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] AI 尝鲜抽奖响应中断，查询机会消耗，未重复抽奖")
    if result is not None and (result.get("code") not in ("SUCCESS",) + NO_PRIZE
            or result.get("status") not in (None, "", "SUCCESS") + NO_PRIZE):
        raise ActivityError("AI 尝鲜抽奖状态未知，请在 App 核对，未重复请求")
    after = balance(client, component)
    if after["remain"] > before_draw["remain"] - 1 or after["remainGameVal"] > before_draw["remainGameVal"] - 1:
        if uncertainty:
            raise uncertainty
        raise ActivityError("AI 尝鲜抽奖消耗尚未确认，请在 App 核对，未重复请求")
    if result is None:
        progress(client, "[确认] 已消耗一次免费抽奖机会；奖品明细需核对活动记录")
        return finish_result("；".join(lines + ["抽奖 1 次；奖品待核对"]))
    if result.get("code") in NO_PRIZE or result.get("status") in NO_PRIZE:
        return finish_result("；".join(lines + ["抽奖 1 次；未中奖"]))
    prizes = result.get("data")
    if not isinstance(prizes, list) or any(not isinstance(prize, dict) for prize in prizes):
        raise ActivityError("AI 尝鲜抽奖奖品列表格式不正确")
    records = []
    for prize in prizes:
        record_prize(prize, records.append)
    for record in records:
        client.emit(record)
    return finish_result("；".join(lines + ["中奖 %s 项" % len(prizes) if prizes else "抽奖 1 次；未中奖"]))
