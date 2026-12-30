"""Execute verified sign-in and show server-provided seven-day task progress."""

import datetime
import re
from typing import Callable, Optional

from .activities import ActivityClient, ActivityError, MARK, sign
from .execution import progress
from .pacing import paced


QUERY_TASKS = MARK + "myTaskInfo"


def _seven_tasks(client):
    result = client.call(QUERY_TASKS)
    rows = result.get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("七日签到任务列表格式不正确")
    selected = []
    for row in rows:
        label = None
        if row.get("taskType") == "accumulate" and str(row.get("num")) == "7":
            label = "月累计七次"
        elif row.get("taskType") == "continue":
            try:
                start, end = datetime.date.fromisoformat(row["start"]), datetime.date.fromisoformat(row["end"])
            except (KeyError, TypeError, ValueError):
                raise ActivityError("连续签到任务日期格式不正确") from None
            if (end - start).days == 6:
                label = "本周连续七日"
        if label is None:
            continue
        task_id = row.get("id")
        if isinstance(task_id, bool) or not isinstance(task_id, (int, str)) or not re.fullmatch(r"[0-9]{1,32}", str(task_id)):
            raise ActivityError("七日签到任务标识不正确")
        lack = row.get("lackDay")
        if isinstance(lack, bool) or not isinstance(lack, (int, str)) or not re.fullmatch(r"[0-7]", str(lack)):
            raise ActivityError("七日签到任务缺少真实剩余天数")
        prize = row.get("prize")
        name = prize.get("name") if isinstance(prize, dict) else None
        if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(c in name for c in "\r\n"):
            raise ActivityError("七日签到任务未返回有效奖励名称")
        selected.append({"id": str(task_id), "label": label, "lack": int(lack), "prize": name.strip()})
    if len({row["id"] for row in selected}) != len(selected):
        raise ActivityError("七日签到任务标识重复")
    return selected


def _available_seven_tasks(client):
    """Only targets already reached can be completed during this run."""
    return [row for row in _seven_tasks(client) if row["lack"] == 0]


def _progress_summary(tasks):
    available = [row for row in tasks if row["lack"] == 0]
    return "；".join("%s 7/7（%s）" % (row["label"], row["prize"])
                    for row in available)


@paced('七日签到目标', kind='task')
def run_week7_checkin(
    client: ActivityClient,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
) -> str:
    progress(client, "[步骤] 查询官方七日签到任务")
    before = _seven_tasks(client)
    progress(client, "[步骤] 执行并复查签到")
    summary = sign(client, dry_run=dry_run, claim=not dry_run)
    tasks = before if dry_run else _seven_tasks(client)
    details = _progress_summary(tasks)
    if details:
        progress(client, "[详情] " + details)
    return "7日打卡分百万：" + ("只读检测成功；" if dry_run else "") + summary + ("；" + details if details else "")
