"""移动 AI 你·爱购日秒杀状态查询与抢购执行模块。

基于 dev.coc.10086.cn/coc3 体系：
- 采用 CocClient APP 会话桥接
- 查询 17523 移动AI你周五爱购日秒杀配置及子活动场次
- 准确判断子活动状态 (0: 未开始, 1: 进行中, 2: 已结束)
- 仅在活动进行中尝试秒杀，其余状态如实返回场次报告
- 支持 --dry-run 只读模式
"""

import datetime
from typing import Callable, Optional

from .activities import ActivityError, TaskSummary, record_prize
from .coc_activities import BASE, CocClient, reported_prize_name
from .module_result import business_data
from .pacing import paced

ENTRY = "https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/yidongaini"


def _unavailable_summary(name, tasks, reason):
    result = TaskSummary("%s：任务 0/0；本次抢购 0 份" % name)
    result.task_count = result.completed_count = result.reported_prize_count = 0
    result.internal_tasks = []
    result.raw_internal_tasks = tasks
    result.excluded_tasks = [{**row, "excluded_reason": reason} for row in tasks]
    result.excluded_count = len(tasks)
    result.availability_reason = reason
    return result


@paced('爱购日秒杀', kind='task', time_sensitive=True)
def run_aigou_seckill(
    client: CocClient,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
) -> str:
    """执行爱购日秒杀场次检测与抢购。"""
    client.headers["Referer"] = ENTRY

    url = (
        BASE + "/coc3-market-activity/arrange/getProByActId"
        "?activityId=17523&selfChannelCode=P0000011939&batchId=0&showLimit=1&seckillType=1&from=page"
    )
    res = client._request("GET", url)
    if str(res.get("code")) != "0" and str(res.get("resultCode")) != "0":
        raise ActivityError(f"爱购秒杀查询失败：{res.get('msg') or res.get('code')}")

    data = res.get("data")
    if not isinstance(data, dict):
        raise ActivityError("爱购秒杀未返回真实场次配置")
    act_name = data.get("name") or "爱购日秒杀"
    sub_list = data.get("subActivityList")
    if not isinstance(sub_list, list) or any(not isinstance(row, dict) for row in sub_list):
        raise ActivityError("爱购秒杀场次清单格式不正确")

    if not sub_list:
        return _unavailable_summary(act_name, [], "当前未配置秒杀场次")

    active_subs = []
    upcoming_subs = []
    ended_subs = []

    for sub in sub_list:
        status = sub.get("activityStatus")
        if type(status) is not int or status not in (0, 1, 2):
            raise ActivityError("爱购秒杀场次状态未核实")
        sub_id = sub.get("id")
        start_ms = sub.get("startTime") or 0
        end_ms = sub.get("endTime") or 0
        start_dt = datetime.datetime.fromtimestamp(start_ms / 1000, datetime.timezone.utc) if start_ms else None
        end_dt = datetime.datetime.fromtimestamp(end_ms / 1000, datetime.timezone.utc) if end_ms else None

        if status == 1:
            active_subs.append((sub_id, start_dt, end_dt))
        elif status == 0:
            upcoming_subs.append((sub_id, start_dt, end_dt))
        else:
            ended_subs.append((sub_id, start_dt, end_dt))

    if not active_subs:
        if upcoming_subs:
            next_dt = upcoming_subs[0][1]
            next_start = next_dt.strftime("%H:%M") if next_dt else "下期"
            if next_dt and not dry_run:
                from .timer_helper import wait_until_target
                if wait_until_target(next_dt, advance_ms=80, max_wait_seconds=900, emit=print):
                    active_subs.append(upcoming_subs[0])
            if not active_subs:
                return _unavailable_summary(act_name, sub_list, "未到场次（下一场次 %s）" % next_start)
        if ended_subs:
            last_end = ended_subs[-1][2].strftime("%Y-%m-%d") if ended_subs[-1][2] else ""
            return _unavailable_summary(act_name, sub_list, "当前场次已结束（上一场次 %s）" % last_end)
        return _unavailable_summary(act_name, sub_list, "当前无有效场次")

    target_sub = active_subs[0]
    sub_id = target_sub[0]

    if dry_run:
        return f"{act_name}：只读检测到当前有进行中场次（ID: {sub_id}）"

    # 执行秒杀
    seckill_url = BASE + "/coc3-market-activity/arrange/seckill"
    draw_res = client._request("POST", seckill_url, {"activityId": 17523, "subActivityId": sub_id})
    if str(draw_res.get("code")) != "0":
        return TaskSummary(f"{act_name}：秒杀抢购未成功，已跳过", failed_count=1)

    try:
        draw_data = business_data(draw_res, "爱购日秒杀")
    except ActivityError:
        draw_data = None
    prize_name = reported_prize_name(draw_data)
    if not prize_name:
        return TaskSummary(f"{act_name}：秒杀结果未知，奖品待核对，已跳过；未重复秒杀", failed_count=1)
    sink = client.emit if emit_prize is None else emit_prize
    record_prize({"prizeName": prize_name}, sink)
    return f"{act_name}：成功抢得「{prize_name}」"
