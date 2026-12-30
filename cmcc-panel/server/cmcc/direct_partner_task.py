"""Use the official token-completion API and confirm the actual task state.

The public mark client exposes finishTaskByToken -> mark/_pub/task/openFinish.
The token returned for the current task is passed unchanged. The service decides
whether it is accepted; a successful response alone never counts as completion.
"""

import hashlib
import re

from .activities import ActivityError, TASK, _task_done, identifier, number
from .execution import progress
from .pacing import browse_wait, pause
from .partner_tasks import (ReceiptJournal, _current_task, partner_key,
                            verify_partner_account)

DIRECT_API = "/qwhdhub/api/mark/_pub/task/openFinish"


def complete_direct_partner_task(client, task, info=None, expected_phone=None,
                                 audit=lambda _: None, receipt_dir=None):
    """Submit one current server token; independently verify before returning."""
    if (getattr(client, "prefix", None) != "/qwhdhub/"
            or not isinstance(task, dict) or str(task.get("taskCategory")) != "6"):
        raise ActivityError("直接完成接口只用于当前签到中心合作任务")
    tid = identifier(task.get("taskId"))
    current = _current_task(client, task)
    audit({"flow": "official_direct_token_completion", "completion_writes": 0,
           "partner": partner_key(current) or "unknown"})
    if _task_done(current):
        progress(client, "[确认] 任务 %s 已完成，未重复调用完成接口" % tid)
        return True
    if str(current.get("status")) != "0":
        raise ActivityError("当前任务状态未知，未调用完成接口")
    phone = verify_partner_account(client, expected_phone)
    audit({"same_account_verified": True})
    if info is None:
        info = client.data(TASK + "taskInfo", {"taskId": tid})
    if (not isinstance(info, dict) or str(info.get("taskId")) != tid
            or str(info.get("taskType")) != "6" or str(info.get("status")) != "0"
            or str(info.get("provinceTask")) != "0"):
        raise ActivityError("当前任务票据信息不一致，未调用完成接口")
    token = info.get("cToken")
    if (not isinstance(token, str) or not token.strip() or len(token) > 32768
            or re.search(r"[\x00-\x1f\x7f]", token)):
        raise ActivityError("当前任务缺少有效完成票据，未调用完成接口")
    seconds = number(info.get("scanTime"), "任务要求时长")
    payload = {"cToken": token}
    journal = ReceiptJournal(receipt_dir or getattr(client, "_partner_receipt_dir", None))
    journal.assert_new(DIRECT_API, payload)
    if seconds:
        browse_wait(seconds, emit=client.progress)
    else:
        if not pause("提交AI豆任务完成", emit=client.progress):
            raise ActivityError("任务等待已取消，未提交完成")
    # Another run can finish while this one waits. Re-read before the write.
    current = _current_task(client, task)
    if _task_done(current):
        progress(client, "[确认] 任务 %s 等待期间已完成，未重复提交" % tid)
        return True
    if str(current.get("status")) != "0":
        raise ActivityError("等待后任务状态未知，未调用完成接口")
    path, record = journal.reserve(DIRECT_API, payload, tid, phone,
                                   hashlib.sha256(token.encode()).hexdigest())
    audit({"completion_writes": 1})
    progress(client, "[步骤] 直接调用任务 %s 的官方完成接口" % tid)
    uncertainty = None
    try:
        client.call(DIRECT_API, payload)
    except ActivityError as error:
        uncertainty = error
        progress(client, "[复查] 完成接口响应异常，查询实际任务状态")
    try:
        current = _current_task(client, task)
    except ActivityError:
        journal.finish(path, record, False)
        raise
    completed = _task_done(current)
    journal.finish(path, record, completed)
    if not completed:
        if uncertainty:
            raise uncertainty
        raise ActivityError("官方完成接口调用后任务仍未达标，未重复提交或领取奖励")
    audit({"server_confirmed_business_completion": True})
    progress(client, "[确认] 任务 %s 服务端已确认完成" % tid)
    return True
