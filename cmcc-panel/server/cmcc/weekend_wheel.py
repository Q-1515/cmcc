"""The official weekend turntable, with one checked free draw per day."""

import datetime

from . import protocol
from .activities import ActivityClient, ActivityError, ActivityNetworkError, TaskSummary, record_prize
from .module_result import integer
from .pacing import paced, pause


ENTRY = ("https://wx.10086.cn/qwhdhub/turntable/1026091458?A_C_CODE=FmTgUbbTHJ"
         "&channelId=P00000140399&yx=9000352575")
INFO = "/qwhdhub/activity/info"
TASKS = "/qwhdhub/task/list"
REMAIN = "/qwhdhub/lottery/remain"
RECORDS = "/qwhdhub/lottery/queryWinRecord"
DRAW = "/qwhdhub/lottery/lotterySafely"
CN_TZ = datetime.timezone(datetime.timedelta(hours=8))


def now_cn():
    return datetime.datetime.now(CN_TZ)


def _record_id(row):
    # The live turntable returns id=null and a stable esId for each award.
    # Prefer that identity; winAt is only its display timestamp and cannot
    # distinguish two awards with the same name issued in the same second.
    for key in ("esId", "id", "recordId", "winRecordId", "prizeCode"):
        value = row.get(key)
        if type(value) in (str, int) and str(value).strip():
            return key, str(value)
    name = row.get("prizeName") or row.get("name")
    for key in ("winTime", "createdAt", "createTime", "prizeAt"):
        if isinstance(row.get(key), str) and row[key] and isinstance(name, str) and name:
            return key, row[key], name
    raise ActivityError("周末转盘奖品缺少可复查的中奖记录标识")


def _records(client):
    # The current endpoint paginates even for the popup's GET request. Read all
    # pages before comparing new rewards; its default page size is only one.
    rows, expected_total = [], None
    for page in range(1, 101):
        data = client.call(RECORDS, {"withStatus": True, "pageIndex": page,
                                    "pageSize": 100}, method="GET").get("data")
        if isinstance(data, list):
            if page != 1:
                raise ActivityError("周末转盘奖品分页格式变化")
            rows = data
            break
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ActivityError("周末转盘未返回完整奖品记录列表")
        total = integer(data.get("total"), "周末转盘中奖记录总数")
        pages = integer(data.get("pageCount"), "周末转盘奖品页数")
        returned_page = integer(data.get("pageIndex"), "周末转盘奖品页码")
        if returned_page != page or pages > 100 or (expected_total is not None and total != expected_total):
            raise ActivityError("周末转盘奖品分页未完整返回或记录发生变化")
        expected_total = total
        rows.extend(data["data"])
        if page >= pages:
            if len(rows) != total:
                raise ActivityError("周末转盘奖品记录与服务端总数不一致")
            break
    else:
        raise ActivityError("周末转盘未取得完整奖品记录")
    if any(not isinstance(row, dict) for row in rows):
        raise ActivityError("周末转盘奖品记录格式不正确")
    keys = [_record_id(row) for row in rows]
    if len(keys) != len(set(keys)):
        raise ActivityError("周末转盘中奖记录标识重复")
    return rows


def _remain(client):
    value = integer(client.call(REMAIN, {}).get("data"), "周末转盘剩余机会")
    if value > 1:
        raise ActivityError("周末转盘机会数与官方每天一次规则不一致，未执行抽奖")
    return value


def _tasks(client):
    rows = client.call(TASKS, {"backUrl": ENTRY}, method="GET").get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("周末转盘未返回有效的附加任务列表")
    for row in rows:
        if not row.get("taskId") or not isinstance(row.get("name"), str):
            raise ActivityError("周末转盘附加任务缺少实际标识或名称")
    return rows


def _active(client):
    data = client.data(INFO, method="GET")
    info = data.get("activityInfo")
    if (not isinstance(info, dict) or str(info.get("id")) != "1026091458"
            or info.get("name") != "周末转转乐"):
        raise ActivityError("当前会话未确认周末转转乐活动，未执行抽奖")
    try:
        start = datetime.datetime.strptime(info["startAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)
        finish = datetime.datetime.strptime(info["finishAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)
    except (KeyError, TypeError, ValueError):
        raise ActivityError("周末转盘活动时间未核实") from None
    current = now_cn()
    if current < start:
        return "活动尚未开始"
    if current > finish:
        return "活动已结束"
    return "" if current.weekday() in (5, 6) else "未到周末活动时间"


def _summary(tasks, remaining, draws, prizes, *, dry_run=False, reason=""):
    scoped = [row for row in tasks if row.get("taskStage") in ("FINISH", "DONE", "RECEIVED")]
    excluded = [{**row, "excluded_reason": "附加任务需要 App 操作，当前没有执行 API"}
                for row in tasks if row.get("taskStage") not in ("FINISH", "DONE", "RECEIVED")]
    completed = len(scoped)
    parts = ["周末转转乐", "任务 %s/%s" % (completed, len(scoped)),
             "剩余免费机会 %s" % remaining, "本次抽奖 %s 次" % draws, "本次领奖 %s" % prizes]
    if dry_run:
        parts.insert(1, "只读检查")
    if reason == "本次未中奖":
        parts.append(reason)
    result = TaskSummary("；".join(parts))
    result.task_count, result.completed_count = len(scoped), completed
    result.reported_prize_count = prizes
    result.internal_tasks, result.raw_internal_tasks = scoped, tasks
    result.excluded_tasks, result.excluded_count = excluded, len(excluded)
    result.availability_reason = reason
    return result


@paced("周末转转乐", kind="task")
def run_weekend_activity(client, dry_run=False, emit_prize=None):
    reason = _active(client)
    if reason:
        return _summary([], 0, 0, 0, dry_run=dry_run, reason=reason)
    tasks = _tasks(client)
    remaining = _remain(client)
    before = _records(client)
    if dry_run or remaining == 0:
        return _summary(tasks, remaining, 0, 0, dry_run=dry_run,
                        reason="今日无剩余免费机会" if remaining == 0 else "")
    previous = {_record_id(row) for row in before}
    pause("进行周末每日一次免费抽奖", emit=client.progress)
    try:
        reply = client.call(DRAW, method="GET", allowed_statuses=("NOT_WON",),
                            allowed_codes=("NOT_WON", "FAILED", "DO_TASK", "NO_OPPORTUNITY"))
    except ActivityNetworkError as error:
        # Only read back; a missing response must never trigger another draw.
        remaining = _remain(client)
        _records(client)
        raise ActivityError("周末转盘抽奖结果待确认；剩余机会 %s；未重复提交" % remaining) from error
    remaining = _remain(client)
    after = _records(client)
    if remaining != 0:
        raise ActivityError("周末转盘单次抽奖机会扣减未确认，未重复提交")
    new = [row for row in after if _record_id(row) not in previous]
    code, status = str(reply.get("code")), reply.get("status")
    if code not in ("SUCCESS", "NOT_WON", "FAILED"):
        raise ActivityError("周末转盘未确认抽奖结果，未重复提交")
    data = reply.get("data")
    won = code == "SUCCESS" and status != "NOT_WON"
    if won:
        if not isinstance(data, dict) or not isinstance(data.get("prizeName"), str):
            raise ActivityError("周末转盘成功响应缺少奖品名称，新增奖品待确认")
        matched = [row for row in new if (row.get("prizeName") or row.get("name")) == data["prizeName"]]
        if len(matched) != 1 or len(new) != 1:
            raise ActivityError("周末转盘新奖品未由独立中奖记录确认，未重复抽奖")
        prize = dict(matched[0])
        prize["prizeName"] = data["prizeName"]
        # Traffic vouchers have no RMB face value; record only the actual prize.
        prize.pop("prizeCategory", None)
        if emit_prize:
            emit_prize({"title": data["prizeName"], "amount": 0})
        else:
            record_prize(prize, client.emit)
        return _summary(tasks, remaining, 1, 1)
    if new:
        raise ActivityError("周末转盘未中奖响应与新增记录不一致，领奖结果待确认")
    return _summary(tasks, remaining, 1, 0, reason="本次未中奖")


def run_weekend_wheel(app_token, phone, params, *, profile=None, dry_run=False,
                      emit=print, emit_prize=None):
    profile = profile or {}
    if (not isinstance(profile, dict) or not isinstance(params, dict)
            or not profile.get("province") or not profile.get("city")):
        raise ActivityError("周末转转乐缺少当前账号的设备档案和登录省市")
    minted = protocol.mint_session(app_token, phone, profile["province"], profile["city"], ENTRY)
    with ActivityClient(minted.get("token"), emit=emit, referer=ENTRY) as client:
        return run_weekend_activity(client, dry_run=dry_run, emit_prize=emit_prize)
