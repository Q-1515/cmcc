"""Official Fujian mini-app authentication and checked App participation."""

import re
import time

from .activities import ActivityError, ActivityNetworkError, TaskSummary
from .execution import NetworkFailure, completed_delta, progress_sink, request, tasks_summary
from .mini_app import LUCKY_WHEEL_APP_ID, MiniAppBridge
from .protocol import UA_NATIVE
from .pacing import paced

APP_ID = "3998516324156551"
BASE = "https://wap.fj.10086.cn"
AUTH_PATH = "/bass-applet-authServer/auth/loginByHangYan"
INDEX_PATH = "/bass-preferentialAreaServer/luck/index"
RECORDS_PATH = "/bass-preferentialAreaServer/luck/getUserLuckRecord"
ENTRY = ("https://h.app.coc.10086.cn/activity/transferXcx/index.html?platform=cmcc"
         "&appId=" + APP_ID + "&path=pages%2Findex%2Findex&miniProgramType=0"
         "&channelId=P00000025132&yx=1138987001")

def integer(value, label):
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
        raise ActivityError(label + "格式不正确")
    return int(value)


def boolean(value, label):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    raise ActivityError(label + "状态未核实")


class LuckyWheelError(ActivityError):
    def __init__(self, label, result):
        value = str(result.get("code", ""))
        self.code = value if re.fullmatch(r"\d{1,8}", value) else "未知"
        message = result.get("msg") or result.get("message")
        if isinstance(message, str):
            message = re.sub(r"\(bssplog=\d+\)$", "", message).strip()
        verified_messages = {"用户资料不存在", "未登录", "用户未登录", "活动已结束", "请先登录", "请重新登录"}
        suffix = "；" + message if message in verified_messages else ""
        super().__init__("%s未成功（code=%s）%s" % (label, self.code, suffix))


def parse_inventory(result):
    if not isinstance(result, dict):
        raise ActivityError("大转盘返回非 JSON 对象")
    if result.get("code") != "0000":
        raise LuckyWheelError("大转盘状态查询", result)
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("taskList"), list):
        raise ActivityError("大转盘未返回真实任务清单")
    can_join = boolean(data.get("canJoin"), "大转盘抽奖资格")
    joined = integer(data.get("joinCount"), "大转盘今日抽奖次数")
    surplus = integer(data.get("surplusLuckCount"), "大转盘剩余机会")
    rows = []
    for item in data["taskList"]:
        if not isinstance(item, dict):
            raise ActivityError("大转盘任务清单格式不正确")
        row = {"id": integer(item.get("id"), "大转盘任务 ID"),
               "taskType": integer(item.get("taskType"), "大转盘任务类型"),
               "complete": boolean(item.get("complete"), "大转盘任务完成"),
               "name": item.get("taskName"), "description": item.get("taskDesc"),
               "url": item.get("taskUrl"), "source": item.get("sourceId"),
               "showScene": item.get("showScene") or []}
        if (not isinstance(row["name"], str) or not isinstance(row["showScene"], list)
                or any(type(scene) is not int for scene in row["showScene"])):
            raise ActivityError("大转盘任务名称或场景字段未核实")
        rows.append(row)
    if len({row["id"] for row in rows}) != len(rows):
        raise ActivityError("大转盘任务 ID 重复")
    visible_ids = {row["id"] for row in rows if 2 in row["showScene"]}
    if not visible_ids:
        visible_ids = {row["id"] for row in rows if row["taskType"] != 8}
    for row in rows:
        row["app_visible"] = row["id"] in visible_ids
        # The published finishTask branch uses helpShareInfo for type 3 and
        # newcomerShareInfo for type 4; both invite another person to act.
        row["exclusion_reason"] = {3: "邀请好友助力", 4: "邀请新人参与"}.get(row["taskType"])
    return {"can_join": can_join, "joined": joined, "surplus": surplus, "tasks": rows}


class LuckyWheelClient:
    def __init__(self, app_token, phone, params, *, profile=None, emit=print, progress=None, session=None):
        self.emit, self.progress = emit, progress_sink(emit, progress)
        self.bridge = MiniAppBridge(app_token, phone, params, emit=emit, progress=self.progress, session=session)
        self.session = self.bridge.session
        self.auth_token, self.headers, self.inventory = "", {}, None
        try:
            self.resource = self.bridge.resource(LUCKY_WHEEL_APP_ID)
            self.headers = {"User-Agent": UA_NATIVE, "Referer": self.resource["entry"],
                            "Accept": "application/json", "Content-Type": "application/json"}
            ticket = self.bridge.ticket(LUCKY_WHEEL_APP_ID)
            # openId=1231 is the published App branch's literal value.
            result = self._http("POST", AUTH_PATH, {"openId": "1231", "token": ticket}, read_only=False)
            if result.get("code") != "0000":
                raise LuckyWheelError("大转盘独立登录", result)
            data = result.get("data")
            if not isinstance(data, dict) or data.get("phone") != self.bridge.phone:
                raise ActivityError("大转盘未确认当前账号，未执行任务或抽奖")
            token = data.get("token")
            if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
                raise ActivityError("大转盘独立登录未返回真实会话")
            self.auth_token = token
            self.headers["Authorization"] = "Bearer " + token
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.auth_token = ""
        self.headers.clear()
        self.inventory = None
        self.bridge.close()

    def _http(self, method, path, data=None, *, read_only=True, business_write=False):
        paths = {AUTH_PATH: "大转盘独立登录", INDEX_PATH: "大转盘真实任务与机会查询",
                 RECORDS_PATH: "大转盘实际奖励记录查询"}
        task_path = re.fullmatch(r"/bass-preferentialAreaServer/luck/doTask/2/\d+", path)
        if path not in paths and not task_path:
            raise ActivityError("大转盘接口路径尚未核实")
        if bool(task_path) != business_write:
            raise ActivityError("大转盘业务写入标记与官方操作不匹配")
        if path != AUTH_PATH and not self.auth_token:
            raise ActivityError("大转盘缺少当前账号独立会话")
        # The official wrapper sends numeric appId when data exists, otherwise
        # the appidServer string. Never replay business writes, including GET.
        payload = {"appId": 26 if data else "26", "timestamp": int(time.time() * 1000), **(data or {})}
        options = {"json" if method == "POST" else "params": payload}
        try:
            response = request(self.session, method, BASE + path, stage=paths.get(path, "完成大转盘 App 参与任务"),
                emit=self.progress, read_only=read_only, business_write=business_write,
                headers=dict(self.headers), timeout=25, allow_redirects=False, **options)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("大转盘接口 HTTP %s" % response.status_code)
        try:
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (ValueError, TypeError):
            raise ActivityError("大转盘返回非 JSON 对象，协议可能已变化") from None

    def index(self):
        self.inventory = parse_inventory(self._http("GET", INDEX_PATH))
        return self.inventory

    def records(self):
        result = self._http("POST", RECORDS_PATH, {"pageNum": 1, "pageSize": 10})
        if result.get("code") != "0000":
            raise LuckyWheelError("大转盘奖励记录查询", result)
        data = result.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise ActivityError("大转盘奖励记录格式未核实")
        return data["list"]

    @paced('执行大转盘参与任务', kind='action')
    def participate(self, task_id):
        task_id = integer(task_id, "大转盘任务 ID")
        before = self.index()
        task = next((row for row in before["tasks"] if row["id"] == task_id), None)
        if task is None or task["taskType"] != 2 or not task["app_visible"]:
            raise ActivityError("大转盘未返回当前 App 参与任务")
        if task["complete"]:
            return False
        result = self._http("GET", "/bass-preferentialAreaServer/luck/doTask/2/%s" % task_id,
                            read_only=False, business_write=True)
        if result.get("code") != "0000":
            raise LuckyWheelError("大转盘 App 参与任务", result)
        after = self.index()
        changed = next((row for row in after["tasks"] if row["id"] == task_id), None)
        if changed is None or not changed["complete"]:
            raise ActivityError("大转盘 App 参与写入后未确认任务完成，未重复提交")
        return True


@paced('好礼大转盘', kind='task')
def run_lucky_wheel(client, dry_run=False, emit_prize=None):
    if not isinstance(client, LuckyWheelClient):
        raise ActivityError("尚未取得大转盘独立原生认证，请使用官方小程序客户端")
    before = client.index()
    if not dry_run:
        for row in before["tasks"]:
            if row["app_visible"] and row["taskType"] == 2 and not row["complete"]:
                client.participate(row["id"])
    after = client.index()
    visible = lambda row: (row["app_visible"] and not row["exclusion_reason"]
                           and (row["complete"] or row["taskType"] == 2
                                or row.get("completion_unverified", False)))
    tasks = list(after["tasks"])
    latest_ids = {row["id"] for row in tasks}
    for row in before["tasks"]:
        if visible(row) and row["id"] not in latest_ids:
            # A disappearing row is missing readback, not evidence that the
            # known task was excluded or that its old completion still holds.
            tasks.append({**row, "complete": False, "completion_unverified": True})
    unverified = [row for row in tasks if row.get("completion_unverified", False)]
    added = completed_delta(before["tasks"], tasks, lambda row: row["complete"], key="id", visible=visible)
    unfinished = [row for row in tasks if visible(row) and not row["complete"]]
    excluded = [{**row, "exclusion_reason": row["exclusion_reason"] or "当前任务业务 API 尚未接入"}
                for row in after["tasks"] if row["app_visible"] and not visible(row)]
    text = "好礼大转盘：" + tasks_summary(tasks, lambda row: row["complete"], added, visible=visible)
    text += "；今日抽奖 %s 次；剩余机会 %s；本次抽奖 0 次" % (after["joined"], after["surplus"])
    if unfinished and not dry_run:
        text += "；未完成 " + "、".join(row["name"] for row in unfinished)
    if unverified:
        text += "；最新任务复查缺失，完成状态未确认"
    elif dry_run:
        text += "；登录与任务库存只读检测通过"
    result = TaskSummary(text, failed_count=len(unfinished) if not dry_run else len(unverified))
    result.task_count = sum(bool(visible(row)) for row in tasks)
    result.completed_count = sum(row["complete"] for row in tasks if visible(row))
    result.internal_tasks = [row for row in tasks if visible(row)]
    result.raw_internal_tasks = after["tasks"]
    result.excluded_tasks, result.excluded_count = excluded, len(excluded)
    return result
