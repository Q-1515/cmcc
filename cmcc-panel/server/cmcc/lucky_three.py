"""幸运三日签活动状态检测与抽奖执行模块。

基于 dev.coc.10086.cn/coc3 体系：
- 采用 CocClient APP 会话桥接
- 查询 17451（第二天）、17452（第三天）抽奖场次与资格
- 如实判断活动起止时间与抽奖资格（lotteryCheck）
- 支持 --dry-run 只读模式与真实奖名记录
"""

import datetime
from typing import Callable, Optional

from .activities import ActivityError, TaskSummary, record_prize
from .coc_activities import BASE, CURRENT_LOTTERY, CocClient, reported_prize_name
from .module_result import boolean, business_data
from .pacing import paced, pause


def parse_iso_time(ts_str: Optional[str]) -> Optional[datetime.datetime]:
    if not ts_str:
        return None
    try:
        # 支持形如 '2026-09-30T16:00:00.000+00:00'
        return datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except Exception:
        return None


def _lottery_data(client, activity_id, day_label):
    result = client._request(
        "POST", BASE + CURRENT_LOTTERY, {"activityId": activity_id, "scene": 1})
    if str(result.get("code")) != "200":
        raise ActivityError(f"幸运三日签({day_label})查询失败：{result.get('msg') or result.get('code')}")
    data = result.get("data")
    if not isinstance(data, dict):
        raise ActivityError("幸运三日签未返回真实抽奖资格")
    return {**data, "lotteryCheck": boolean(data.get("lotteryCheck"), "幸运三日签抽奖资格")}


@paced('幸运三日签', kind='task')
def run_lucky_three(
    client: CocClient,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
) -> str:
    """执行幸运三日签活动状态检测与抽奖。"""
    client.headers["Referer"] = (
        "https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/26xysrqtyld?channelCode=P00000156964"
    )

    act_summaries = []
    failures = 0
    raw_tasks, tasks, excluded = [], [], []
    draws = rewards = 0

    for aid in (17451, 17452):
        day_label = "第二天" if aid == 17451 else "第三天"
        data = _lottery_data(client, aid, day_label)
        act = data.get("activity") or {}
        act_name = act.get("name") or f"幸运三日签{day_label}"
        end_time_str = act.get("endTime")
        end_time = parse_iso_time(end_time_str)
        row = {"activityId": aid, "name": act_name, "can_lottery": data["lotteryCheck"],
               "endTime": end_time_str, "completed": False}
        raw_tasks.append(row)

        # 检查是否过期
        is_expired = end_time is not None and datetime.datetime.now(datetime.timezone.utc) > end_time
        can_lottery = bool(data.get("lotteryCheck"))

        if is_expired:
            excluded.append({**row, "excluded_reason": "该抽奖场次已结束"})
            continue

        if not can_lottery:
            excluded.append({**row, "excluded_reason": "当前未取得抽奖资格"})
            continue

        if dry_run:
            tasks.append(row)
            act_summaries.append(f"{day_label}：只读检测满足抽奖资格")
            continue

        pause(f"执行幸运三日签{day_label}抽奖", emit=client.progress)
        # The wait may cross the deadline or another run may consume the chance.
        data = _lottery_data(client, aid, day_label)
        act = data.get("activity") or {}
        end_time_str = act.get("endTime")
        end_time = parse_iso_time(end_time_str)
        row.update(can_lottery=data["lotteryCheck"], endTime=end_time_str)
        if end_time is not None and datetime.datetime.now(datetime.timezone.utc) > end_time:
            excluded.append({**row, "excluded_reason": "该抽奖场次已结束"})
            continue
        if not bool(data.get("lotteryCheck")):
            excluded.append({**row, "excluded_reason": "当前未取得抽奖资格"})
            continue

        # 符合条件且非 dry-run，发起抽奖
        tasks.append(row)
        sku_id = data.get("skuId")
        draw_res = client._request(
            "POST",
            BASE + "/coc3-market-activity/cmpp-manage/lottery/draw",
            {"activityId": aid, "skuId": sku_id},
        )
        if str(draw_res.get("code")) != "200":
            failures += 1
            act_summaries.append(f"{day_label}：抽奖未成功，已跳过")
            continue

        try:
            draw_data = business_data(draw_res, "幸运三日签抽奖")
        except ActivityError:
            draw_data = None
        prize_name = reported_prize_name(draw_data)
        if not prize_name:
            failures += 1
            act_summaries.append(f"{day_label}：抽奖结果未知，奖品待核对，已跳过；未重复抽奖")
            continue
        sink = client.emit if emit_prize is None else emit_prize
        record_prize({"prizeName": prize_name}, sink)
        row["completed"] = True
        draws += 1
        rewards += 1
        act_summaries.append(f"{day_label}：抽奖获得「{prize_name}」")

    text = "幸运三日签：" + ("；".join(act_summaries) + "；" if act_summaries else "")
    text += "任务 %s/%s；本次抽奖 %s 次；本次确认奖励 %s 项" % (
        sum(row["completed"] for row in tasks), len(tasks), draws, rewards)
    result = TaskSummary(text, failed_count=failures)
    result.task_count, result.completed_count = len(tasks), sum(row["completed"] for row in tasks)
    result.reported_prize_count = rewards
    result.internal_tasks, result.raw_internal_tasks = tasks, raw_tasks
    result.excluded_tasks, result.excluded_count = excluded, len(excluded)
    return result
