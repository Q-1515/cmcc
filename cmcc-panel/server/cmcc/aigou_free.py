"""Resolve the official free-drink page rules instead of calling an invented order API."""

import datetime
import json
import re
from typing import Callable, Optional

from .activities import ActivityError, CN_TZ, TaskSummary, number
from .coc_activities import CocClient
from .execution import progress
from .module_result import summarize
from .pacing import paced

ENTRY = ("https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/qnxldwtf"
         "?channelCode=P00000068954&channelId=P00000025139&yx=1141251001")
LAYOUT_PREFIX = "https://res.coc.10086.cn/res/cdn/coc1/fixedPath/production.rightsmarket-h5-canvas.online.layout."


def _page(client, path):
    if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", path):
        raise ActivityError("免单活动页面标识格式不正确")
    value = client._request("GET", LAYOUT_PREFIX + path + ".json", public=True)
    if not isinstance(value, dict) or value.get("path") != path:
        raise ActivityError("免单活动官方页面配置不匹配")
    return value


def _time_rule(detail, now_ms):
    if not isinstance(detail, dict) or detail.get("dimensionType") != 2:
        raise ActivityError("免单活动分流规则已变化，需要核实新的客户端协议")
    params = detail.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            raise ActivityError("免单活动时间规则格式不正确") from None
    if not isinstance(params, dict) or params.get("timeMode") != 1:
        raise ActivityError("免单活动时间规则尚未核实")
    times = params.get("timestamp1")
    if not isinstance(times, list) or len(times) != 2:
        raise ActivityError("免单活动时间区间格式不正确")
    start, end = (number(v, "免单活动时间") for v in times)
    if not start < end:
        raise ActivityError("免单活动时间区间无效")
    contains = detail.get("isContain")
    if type(contains) is not int or contains not in (0, 1):
        raise ActivityError("免单活动分流条件格式不正确")
    matches = start < now_ms < end
    return (not matches) if contains == 0 else matches


def free_activity_state(client):
    """Apply only the time-rule schema verified in the current canvas client."""
    now_ms = datetime.datetime.now(CN_TZ).timestamp() * 1000
    path, seen = "qnxldwtf", set()
    for _ in range(4):
        if path in seen:
            raise ActivityError("免单活动页面分流形成循环")
        seen.add(path)
        page = _page(client, path)
        rules = page.get("ruleCases")
        if not isinstance(rules, list) or any(not isinstance(r, dict) for r in rules):
            raise ActivityError("免单活动页面分流列表格式不正确")
        next_path = None
        for rule in sorted(rules, key=lambda r: (number(r.get("priority"), "活动分流顺序"),
                                                   -number(r.get("id"), "活动分流编号"))):
            spec = rule.get("specify")
            details = spec.get("ruleDetails") if isinstance(spec, dict) else None
            if not isinstance(details, list) or not details:
                raise ActivityError("免单活动分流条件缺失")
            if all(_time_rule(detail, now_ms) for detail in details):
                if rule.get("type") != 0 or rule.get("outUrl"):
                    raise ActivityError("免单活动转向新的外部入口，需要核实当前业务协议")
                next_path = rule.get("toPagePath")
                break
        if next_path:
            path = next_path
            continue
        if path == "hdjsjqqd" and page.get("title") == "活动结束敬请期待":
            return {"status": "ended", "path": path, "title": page["title"]}
        raise ActivityError("当前免单活动页面已变化，自动抢购接口尚未核实")
    raise ActivityError("免单活动页面分流层级超出已核实范围")


@paced('爱购免费抢购', kind='task', time_sensitive=True)
def run_aigou_free(
    client: CocClient,
    dry_run: bool = False,
    emit_prize: Optional[Callable[[dict], None]] = None,
) -> str:
    progress(client, "[步骤] 查询移动请你喝一杯的官方活动入口和分流状态")
    state = free_activity_state(client)
    if state["status"] == "ended":
        result = TaskSummary(summarize("移动请你喝一杯", "只读检测成功" if dry_run else "",
                                       "任务 0/0", "本次抢购 0 份"))
        result.task_count = result.completed_count = result.reported_prize_count = 0
        result.availability_reason = "活动已结束（官方页面：活动结束敬请期待）"
        return result
    raise ActivityError("免单活动状态尚未核实")
