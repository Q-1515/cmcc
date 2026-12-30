"""Execute the verified video-day author task through its official APIs."""

import re
import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit

from .activities import ActivityError, BASE, identifier
from .execution import DONE_STAGES
from .partner_tasks import ReceiptJournal
from .video_h5 import AUTHOR_FINISH, AUTHOR_FOLLOW, AUTHOR_PAGE, VIDEO_ORIGIN, authenticate_video


AUTHOR_TASK_NAME = "关注优质作者"
AUTHOR_CONFIG_ID = "_faU5k0-nDWLRCcYjCAi"
# AuthorPageNew.pickGzzzAuthorId's public pool includes 99. Reusing this
# official author lets a later period use its existing real follow state.
AUTHOR_ID = 99


def is_author_task(task):
    if not isinstance(task, dict) or task.get("type") != "business" or task.get("name") != AUTHOR_TASK_NAME:
        return False
    extra = task.get("extendMap")
    return isinstance(extra, dict) and extra.get("_id") == AUTHOR_CONFIG_ID


def author_task_context(task):
    """Preserve the genuine task token and channel from the supplied redirect."""
    if not is_author_task(task):
        return None
    if str(task.get("taskStage")) not in DONE_STAGES | {"UNDO", "WAIT_RECEIVE"}:
        return None
    try:
        tid = identifier(task.get("_liveTaskId") or task.get("taskId"))
        raw = task.get("url") or task.get("jumpUrl")
        if not isinstance(raw, str) or not raw or re.search(r"[\x00-\x1f\x7f]", raw):
            return None
        if raw.startswith("/qwhdhub/"):
            raw = BASE + raw
        wrapper = urlsplit(raw)
        if (wrapper.scheme != "https" or wrapper.netloc != "wx.10086.cn" or wrapper.fragment
                or wrapper.path != "/qwhdhub/diyTask/startBrowse/" + tid):
            return None
        pairs = parse_qsl(wrapper.query, keep_blank_values=True, max_num_fields=40)
        destinations = [value for key, value in pairs if key == "targetUrl"]
        if len(destinations) != 1:
            return None
        destination = urlsplit(destinations[0])
        if (destination.scheme != "https" or destination.netloc != "v.cmcc-cs.cn"
                or destination.path != AUTHOR_PAGE or destination.fragment):
            return None
        parameters = [(key, value) for key, value in pairs if key != "targetUrl"]
        parameters += parse_qsl(destination.query, keep_blank_values=True, max_num_fields=40)
        values = {}
        for key, value in parameters:
            if key in values or key not in ("cmliveChannelId", "channelId", "activityCode", "jtToken"):
                return None
            values[key] = value
        if (values.get("cmliveChannelId") != "1" or values.get("channelId") != "1"
                or values.get("activityCode") != "gzzz"):
            return None
        token = values.get("jtToken")
        if (not isinstance(token, str) or not token.startswith("QWHD_") or len(token) > 2048
                or re.search(r"[\x00-\x1f\x7f]", token) or token != task.get("param")):
            return None
        return VIDEO_ORIGIN + AUTHOR_PAGE + "?" + urlencode(parameters), token
    except (ValueError, ActivityError):
        return None


def dry_author_task_exclusion(client, task):
    context = author_task_context(task)
    if context is None:
        raise ActivityError("视频作者任务的官方入口未核实")
    with authenticate_video(client) as auth:
        widget = auth.author_task(context[1])
        if str(widget["status"]) == "3":
            return "官方作者任务当前不可执行"
    return None


def complete_author_task(client, task, attempt):
    context = author_task_context(task)
    if context is None or task.get("taskStage") != "UNDO":
        raise ActivityError("视频作者任务的官方入口或待完成状态未核实")
    _url, token = context
    with authenticate_video(client) as auth:
        attempt.update(flow="official_author_api", same_account_verified=True,
                       completion_writes=0, follow_writes=0)
        widget = auth.author_task(token)
        if str(widget["status"]) == "0":
            attempt["official_api_confirmed"] = True
            return
        if str(widget["status"]) != "1":
            attempt["excluded_reason"] = "官方作者任务当前不可执行"
            return
        actual = auth.query_author(AUTHOR_ID)
        attempt["author_before"] = {"author_id": AUTHOR_ID,
                                    "is_follower": int(actual["isFollower"])}
        if str(actual["isFollower"]) == "0":
            attempt["follow_writes"] = 1
            uncertainty = None
            try:
                auth.follow_author(AUTHOR_ID)
            except ActivityError as error:
                uncertainty = error
            actual = auth.query_author(AUTHOR_ID)
            if str(actual["isFollower"]) != "1":
                if uncertainty:
                    raise uncertainty
                raise ActivityError("作者关注后服务端未确认，未重复提交")
        attempt["server_follow_verified"] = True
        endpoint, payload = VIDEO_ORIGIN + AUTHOR_FINISH, {"token": widget["cToken"]}
        journal = ReceiptJournal(getattr(client, "_partner_receipt_dir", None))
        path, record = journal.reserve(endpoint, payload, identifier(task["taskId"]),
                                       getattr(client, "account_phone", None),
                                       hashlib.sha256(token.encode()).hexdigest())
        attempt["completion_writes"] = 1
        uncertainty = None
        try:
            auth.finish_author_task(widget["cToken"])
        except ActivityError as error:
            uncertainty = error
        try:
            final = auth.author_task(token)
        except ActivityError:
            journal.finish(path, record, False)
            raise
        confirmed = str(final["status"]) == "0"
        journal.finish(path, record, confirmed)
        if not confirmed:
            if uncertainty:
                raise uncertainty
            raise ActivityError("视频日作者任务完成回执未确认，未重复提交")
        attempt.update(official_api_confirmed=True,
                       author_after={"author_id": AUTHOR_ID, "is_follower": 1,
                                     "task_status": "0"})
