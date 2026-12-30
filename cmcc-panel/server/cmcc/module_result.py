"""Validate activity results before counting work or recording rewards."""

import re

from .activities import ActivityError, number, record_prize
from .execution import task_totals


def business_data(result, label):
    if not isinstance(result, dict):
        raise ActivityError(label + "响应格式不正确")
    codes = [result[key] for key in ("resultCode", "code") if key in result]
    if not codes or any(isinstance(code, bool) or str(code) not in ("0", "200", "SUCCESS")
                        for code in codes):
        value = str(codes[0]) if codes else "未知"
        safe = value if re.fullmatch(r"[A-Z0-9_-]{1,24}", value) else "未知"
        raise ActivityError("%s未成功（code=%s）" % (label, safe))
    data = result.get("data")
    if not isinstance(data, dict):
        raise ActivityError(label + "未返回有效状态")
    return data


def integer(value, label):
    value = number(value, label)
    if not value.is_integer():
        raise ActivityError(label + "必须为非负整数")
    return int(value)


def boolean(value, label):
    if value is True or type(value) is int and value == 1 or value in ("1", "true", "True", "Y"):
        return True
    if value is False or type(value) is int and value == 0 or value in ("0", "false", "False", "N"):
        return False
    raise ActivityError(label + "状态未返回或格式不正确")


def reported_tasks(data):
    """Only show x/x when the response contains an actual task denominator."""
    if "completedCount" in data and "totalCount" in data:
        finished = integer(data["completedCount"], "已完成任务数")
        total = integer(data["totalCount"], "任务总数")
        if finished > total:
            raise ActivityError("任务完成数大于总数")
        return "任务 %s/%s" % (finished, total)
    rows = data.get("tasks")
    if not isinstance(rows, list):
        return ""
    if any(not isinstance(row, dict) or "isFinish" not in row for row in rows):
        raise ActivityError("任务完成状态不完整")
    finished, total = task_totals(rows, lambda row: boolean(row["isFinish"], "任务完成"))
    return "任务 %s/%s" % (finished, total)


def actual_prize(data, client=None, emit_prize=None):
    prize = data.get("prize") if isinstance(data.get("prize"), dict) else data
    name = prize.get("prizeName") or prize.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ActivityError("领取结果未返回奖品，新增奖励待核验")
    sink = emit_prize or (getattr(client, "emit", None) if client is not None else None)
    if sink:
        record_prize(prize, sink)
    return name


def summarize(label, *parts):
    return label + "：" + "；".join(str(part) for part in parts if part)
