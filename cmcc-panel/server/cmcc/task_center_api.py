"""Authenticated API timers for task-center video and cloud-app cards."""

import hashlib
import re
import time
from urllib.parse import urlsplit

from .activities import ActivityError, number
from .execution import progress
from .pacing import browse_wait
from .partner_tasks import ReceiptJournal

VIDEO_TASKS = {"5257": ("v.cmcc-cs.cn", "/cmlive/live/feed"),
               "5627": ("v.cmcc-cs.cn", "/cmlive/live/room")}


def video_task_supported(task):
    if str(task.get("taskCategory")) != "10" or str(task.get("jumpUrlType")) != "1":
        return False
    try:
        target = urlsplit(str(task.get("jumpUrl") or ""))
        return (target.scheme == "https" and not target.username and not target.password
                and VIDEO_TASKS.get(str(task.get("taskId"))) == (target.netloc, target.path))
    except ValueError:
        return False


def capp_task_supported(task):
    if (str(task.get("taskId")) != "5437" or str(task.get("taskCategory")) != "10"
            or str(task.get("jumpUrlType")) != "1"):
        return False
    try:
        from .capp_h5 import app_id_from_url
        app_id_from_url(str(task.get("jumpUrl") or ""))
        return True
    except (ActivityError, ValueError):
        return False


def _context(task, info, supported):
    if (not supported(task) or str(info.get("taskId")) != str(task.get("taskId"))
            or str(info.get("taskType")) != "10" or str(info.get("provinceTask")) != "0"
            or str(info.get("status")) != "0"):
        raise ActivityError("任务详情与已核验的当前官方 API 不一致")
    token = info.get("taskToken")
    if (not isinstance(token, str) or not token or len(token) > 32768
            or re.search(r"[\x00-\x1f\x7f]", token)):
        raise ActivityError("任务缺少当前服务端启动票据")
    return token


def _finish_widget(client, task, task_token, auth, widget, completion_key, endpoint,
                   seconds, flow, phone, audit):
    status = str(widget.get("status"))
    audit({"flow": flow, "same_account_verified": True, "completion_writes": 0,
           "widget_status": status})
    if status in ("1", "2"):
        audit({"widget_already_done": True})
        return True
    if status != "0":
        raise ActivityError("官方任务 API 当前不可执行，未提交完成")
    seconds = number(seconds, "官方任务停留时长")
    if not seconds.is_integer() or not 0 < seconds <= 300:
        raise ActivityError("官方任务停留时长超出已核验范围")
    completion_token = widget.get(completion_key)
    if (not isinstance(completion_token, str) or not completion_token or len(completion_token) > 32768
            or re.search(r"[\x00-\x1f\x7f]", completion_token)):
        raise ActivityError("官方任务 API 未返回有效完成票据")
    payload = {"token" if completion_key == "ctoken" else "cToken": completion_token}
    journal = ReceiptJournal(getattr(client, "_partner_receipt_dir", None))
    journal.assert_new(endpoint, payload)
    progress(client, "[等待] 官方任务 API 规定停留 %g 秒" % seconds)
    started = time.monotonic()
    browse_wait(seconds, emit=client.progress)
    if time.monotonic() - started < seconds:
        raise ActivityError("官方任务 API 规定等待尚未完成，未提交完成")
    # Another legitimate session can complete during the timer. Do not replay it.
    current = auth.signin_task(task_token)
    if str(current.get("status")) in ("1", "2"):
        audit({"widget_already_done": True, "required_seconds": seconds})
        return True
    if str(current.get("status")) != "0" or current.get(completion_key) != completion_token:
        raise ActivityError("等待后官方任务票据已变化，未使用过期票据提交完成")
    path, record = journal.reserve(endpoint, payload, str(task["taskId"]),
                                   phone or getattr(client, "account_phone", None),
                                   hashlib.sha256(task_token.encode()).hexdigest())
    uncertainty = None
    try:
        auth.finish_signin(completion_token)
    except ActivityError as error:
        uncertainty = error
        progress(client, "[复查] 官方任务完成 API 响应异常，未重复提交")
    try:
        final = auth.signin_task(task_token)
    except ActivityError:
        journal.finish(path, record, False)
        raise
    completed = str(final.get("status")) in ("1", "2")
    journal.finish(path, record, completed)
    audit({"completion_writes": 1, "required_seconds": seconds,
           "wall_time_seconds": time.monotonic() - started,
           "widget_confirmed_done": completed})
    if not completed:
        if uncertainty:
            raise uncertainty
        raise ActivityError("官方任务完成 API 调用后服务端尚未确认完成，未重复提交")
    return True


def complete_video_task(client, task, info, phone=None, audit=lambda _: None):
    task_token = _context(task, info, video_task_supported)
    from .video_h5 import SIGNIN_FINISH, VIDEO_ORIGIN, authenticate_video
    with authenticate_video(client, expected_phone=phone) as auth:
        widget = auth.signin_task(task_token)
        minimum = 5 if str(task["taskId"]) == "5257" else 1
        seconds = max(minimum, number(widget.get("scanTime", info.get("scanTime", minimum)), "官方视频任务时长"))
        return _finish_widget(client, task, task_token, auth, widget, "cToken",
                              VIDEO_ORIGIN + SIGNIN_FINISH, seconds, "official_video_api",
                              phone, audit)


def complete_capp_task(client, task, info, phone=None, audit=lambda _: None):
    task_token = _context(task, info, capp_task_supported)
    from .capp_h5 import BASE_PATH, ORIGIN, TASK_FINISH, authenticate_capp
    with authenticate_capp(client, str(task["jumpUrl"]), expected_phone=phone) as auth:
        widget = auth.signin_task(task_token)
        return _finish_widget(client, task, task_token, auth, widget, "ctoken",
                              ORIGIN + BASE_PATH + TASK_FINISH, auth.browse_seconds(),
                              "official_capp_api", phone, audit)
