"""Official YDRZ login, verified sign-in and real client cloud tasks."""

import hashlib
import re
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError, record_prize, today_cn
from .cloud_ai import CloudTaskUnavailable
from .execution import (DONE_STAGES, TASK_PROGRESS_RE, ModuleSummary, NetworkFailure, completed_delta,
                        format_task_summary, progress, progress_sink, request, summary_task_totals)
from .protocol import ProtocolError, UA_WEB
from .pacing import paced

BASE = "https://m.mcloud.139.com"
ENTRY = native_data.CLOUD_ENTRY
TIMESTAMP = "/ycloud/api/timestamp"
LOGIN = "/ycloud/auth-service/auth/tyrzLogin"
STATE = "/ycloud/signin/page/infoV3"
TASKS = "/ycloud/signin/task/taskListV3"
SPEC_TOKEN = "/ycloud/api/cloud/userdomain/v2/querySpecToken"
SIGN = "/ycloud/signin/page/startSignIn"
INITIALIZE = "/ycloud/signin/page/doTaskPost"
CLICK = "/ycloud/signin/task/click"
RECEIVE = "/ycloud/signin/page/receiveV3"
EXPANSION = "/ycloud/signin/page/receiveTaskExpansion"
SIGN_SALT = "sekaMdYYLIZfbCfm"
# Only executable API flows enter the current task inventory. Native
# permissions and external client duties remain outside the script's scope.
AUTOMATED_TASK_IDS = frozenset((106, 118, 409, 434, 522, 547, 604, 607, 609, 619, 620))
AUTOMATED_ENTRY_STAGE_IDS = frozenset()
H5_TASK_IDS = frozenset((604, 620))
CLOUD_DEPENDENCY_EXCLUSIONS = {
    105: "需要同号微信公众号绑定，依赖外部微信授权",
    113: "需要独立PC客户端登录及客户端上传回传",
    319: "小云原生互动未提供可自动执行的业务接口",
    431: "云手机登录依赖该业务的真实SDK设备指纹，当前未提供",
    548: "需要真实手机相册备份及原生客户端回传",
    550: "需要操作手机云盘App的系统通知权限",
    585: "需要原生AI相机拍照与任务回传",
}
SURVEY_CODE = "/ycloud/signin/page/getCode"
_SDK_REWARD_UNAVAILABLE = "领奖需要官方SDK设备档案，当前未提供"


class CloudClient:
    def __init__(self, app_token, phone, params, emit=print, session=None, device=None, progress=None,
                 file_client_factory=None, browser_factory=None, task_options=None, ai_client_factory=None):
        self.emit = emit
        self.progress = progress_sink(emit, progress)
        self.device_id = ""
        self._task_entry_identity = hashlib.sha256(phone.encode()).hexdigest() if isinstance(phone, str) and phone else None
        self._file_client = None
        self._ai_client = None
        self._file_client_factory = file_client_factory
        self._ai_client_factory = ai_client_factory
        if task_options is not None and not isinstance(task_options, dict):
            raise ActivityError("云盘任务选项必须为 JSON 对象")
        self.task_options = dict(task_options or {})
        self._ticket_factory = lambda: native_data.query_cloud_ticket(app_token, phone, params)
        user_agent = UA_WEB
        if device is not None:
            if (not isinstance(device, dict) or not isinstance(device.get("deviceId"), str)
                    or not device["deviceId"].startswith("B") or len(device["deviceId"]) < 2
                    or not isinstance(device.get("userAgent"), str) or not device["userAgent"].strip()
                    or any(c in device["deviceId"] + device["userAgent"] for c in "\r\n")):
                raise ActivityError("云盘设备标识档案格式不正确，请用官方SDK重新采集")
            self.device_id = device["deviceId"]
            user_agent = device["userAgent"]
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.session.cookies.clear()
        self.headers = {"User-Agent": user_agent, "Accept": "application/json, text/plain, */*",
                        "Content-Type": "application/json;charset=UTF-8", "Origin": BASE,
                        "Referer": ENTRY, "activityId": "sign_in_3", "appVersion": "0.0.0.0"}
        if self._file_client_factory is None:
            from .cloud_client import CloudFileClient
            self._file_client_factory = lambda: CloudFileClient(app_token, phone, params, emit=emit,
                                        progress=self.progress, user_agent=user_agent)
        if self._ai_client_factory is None:
            from .cloud_ai import CloudAiClient
            self._ai_client_factory = lambda: CloudAiClient(app_token, phone, params, emit=emit, progress=self.progress)
        try:
            try:
                self.progress("[步骤] 获取云盘统一认证票据")
                native = native_data.query_cloud_ticket(app_token, phone, params)
            except ProtocolError:
                raise
            except Exception:
                raise ActivityError("云盘原生换票失败，请刷新 App 登录") from None
            ticket = native.get("token") if isinstance(native, dict) else None
            if not isinstance(ticket, str) or not ticket.strip() or any(c in ticket for c in "\r\n;"):
                raise ActivityError("云盘换票未返回有效票据，请刷新 App 登录")
            self._login(ticket, "1389")
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.device_id = ""
        self._task_entry_identity = None
        self._ticket_factory = None
        self._file_client_factory = None
        self._ai_client_factory = None
        self.task_options = {}
        if self._file_client is not None:
            self._file_client.close()
            self._file_client = None
        if self._ai_client is not None:
            self._ai_client.close()
            self._ai_client = None
        self.headers.pop("jwtToken", None)
        self.session.cookies.clear()
        self.session.close()

    def _login(self, ticket, source):
        signed = self._signed_headers()
        result = self._request("POST", LOGIN, {"token": ticket, "openAccount": 0,
                               "marketName": "sign_in_3", "sourceId": source}, signed)
        account = result.get("result")
        if (not isinstance(account, dict) or not isinstance(account.get("token"), str)
                or not account["token"].strip()):
            raise ActivityError("云盘登录未返回有效账户状态")
        jwt = self.session.cookies.get("jwtToken")
        if not isinstance(jwt, str) or not jwt.strip() or any(c in jwt for c in "\r\n;"):
            raise ActivityError("云盘登录未下发 JWT Cookie，请刷新 App 登录")
        self.headers["jwtToken"] = jwt

    def _signed_headers(self):
        timestamp = self._request("GET", TIMESTAMP).get("result")
        if isinstance(timestamp, bool) or not re.fullmatch(r"\d{10,13}", str(timestamp)):
            raise ActivityError("云盘时间服务格式不正确")
        request_id, nonce = str(uuid.uuid4()), str(uuid.uuid4())
        signature = hashlib.md5((SIGN_SALT + request_id + str(timestamp) + nonce + SIGN_SALT).encode()).hexdigest()
        return {**self.headers, "x-request-id": request_id, "x-timestamp": str(timestamp),
                "x-nonce": nonce, "x-signature": signature}

    def _request(self, method, path, payload=None, headers=None):
        options = {"headers": headers or self.headers, "timeout": 20, "allow_redirects": False}
        if method == "GET":
            options["params"] = payload or {}
        else:
            options["json"] = payload or {}
        labels = {TIMESTAMP: "查询云盘服务器时间", LOGIN: "登录云盘活动",
                  SPEC_TOKEN: "获取官方业务入口统一认证票据",
                  SURVEY_CODE: "获取云盘官方问卷加密号码",
                  STATE: "查询云盘签到和 AI 豆余额", TASKS: "查询云朵任务进度", SIGN: "执行云盘签到",
                  INITIALIZE: "核验云盘客户端任务状态", CLICK: "执行云盘任务步骤",
                  RECEIVE: "领取云盘已完成任务 AI 豆", EXPANSION: "领取云盘已完成备份奖励"}
        try:
            response = request(self.session, method, BASE + path, stage=labels.get(path, "执行云盘接口"),
                               emit=self.progress, read_only=path in (TIMESTAMP, LOGIN, STATE, TASKS, SPEC_TOKEN, SURVEY_CODE),
                               business_write=path not in (TIMESTAMP, LOGIN, STATE, TASKS, SPEC_TOKEN, SURVEY_CODE), **options)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("云盘接口 HTTP %s，请核对登录状态" % response.status_code)
        try:
            result = response.json()
        except Exception:
            raise ActivityError("云盘返回非 JSON，登录或活动协议可能已变化") from None
        if not isinstance(result, dict):
            raise ActivityError("云盘响应必须为 JSON 对象")
        code = result.get("code")
        if type(code) is not int or code != 0:
            safe = str(code) if type(code) is int and re.fullmatch(r"-?\d{1,8}", str(code)) else "未知"
            raise ActivityError("云盘请求未成功（code=%s），请刷新登录或核对活动资格" % safe)
        return result

    def data(self, path, payload=None, method="GET"):
        if (path, method) not in ((STATE, "GET"), (TASKS, "POST")):
            raise ActivityError("未核实的云盘只读接口")
        return self._request(method, path, payload).get("result")

    @paced('云盘签到', kind='action')
    def start_sign(self):
        if not self.device_id:
            raise ActivityError("云盘签到缺少官方SDK设备标识，请先采集设备档案")
        result = self._request("GET", SIGN, {"client": "app", "deviceId": self.device_id}).get("result")
        if not isinstance(result, dict) or type(result.get("todaySignIn")) is not bool:
            raise ActivityError("云盘签到结果格式不正确，请在App核对状态，未重复请求")
        _integer(result.get("signInPoints"), "云盘签到AI豆")
        return result

    def initialize_tasks(self):
        if not self.device_id:
            raise ActivityError("云盘任务缺少官方SDK设备标识")
        self._request("POST", INITIALIZE, {"client": "app", "deviceId": self.device_id})

    @paced('云朵任务操作', kind='action')
    def task_click(self, task_id, key="task"):
        if type(task_id) is not int or task_id <= 0 or key not in ("task", "task2"):
            raise ActivityError("云盘任务步骤参数不正确")
        return self._request("GET", CLICK, {"key": key, "id": task_id}).get("result")

    @paced('选择文件上传', kind='action')
    def upload_check_file(self):
        if self._file_client is None:
            self._file_client = self._file_client_factory()
        return self._file_client.upload_check_file()

    @paced('选择当月批量文件上传', kind='action')
    def upload_month_check_files(self):
        if self._file_client is None:
            self._file_client = self._file_client_factory()
        return self._file_client.upload_month_check_files()

    def verify_month_check_files(self):
        if self._file_client is None:
            self._file_client = self._file_client_factory()
        return self._file_client.verify_month_check_files()

    def month_check_file_inventory(self):
        if self._file_client is None:
            self._file_client = self._file_client_factory()
        return self._file_client.month_check_file_inventory()

    @paced('填写并提交云朵问卷', kind='action')
    def submit_survey(self, task):
        """Submit only explicit answers to the live official questionnaire."""
        from .cloud_survey import CloudSurveyClient
        if not isinstance(task, dict) or task.get("id") != 118:
            raise ActivityError("未核验的云盘问卷任务")
        answers = self.task_options.get("survey")
        with CloudSurveyClient(progress=self.progress) as survey:
            questionnaire = survey.questions()
            submission = survey.prepare(questionnaire, answers)
            code = self._request("GET", SURVEY_CODE, {"op": "code"}).get("result")
            if not isinstance(code, str) or not code.strip() or any(c in code for c in "\r\n"):
                raise ActivityError("官方问卷未返回有效加密号码，未提交")
            _register_task(self, task)
            survey.submit(submission, code)

    @paced('创建文件分享', kind='action')
    def share_check_file(self, task):
        if not isinstance(task, dict) or task.get("id") != 434:
            raise ActivityError("未核验的云盘分享任务")
        if self._file_client is None:
            self._file_client = self._file_client_factory()
        return self._file_client.share_today_check_file(before_create=lambda: _register_task(self, task))

    def ai_chat_check(self, task):
        if not isinstance(task, dict) or task.get("id") != 609:
            raise ActivityError("未核验的云盘AI问答任务")
        if self._ai_client is None:
            self._ai_client = self._ai_client_factory()
        return self._ai_client.chat_check(task, before_send=lambda: _register_task(self, task))

    def join_knowledge_check(self, task):
        if not isinstance(task, dict) or task.get("id") != 547:
            raise ActivityError("未核验的云盘知识库加入任务")
        if self._ai_client is None:
            self._ai_client = self._ai_client_factory()
        return self._ai_client.join_check(task, before_join=lambda: _register_task(self, task))

    def ai_task_availability(self, task):
        if self._ai_client is None:
            self._ai_client = self._ai_client_factory()
        return self._ai_client.task_availability(task)

    def refresh_task_session(self):
        """Refresh only authentication when a completed file operation is stale."""
        native = self._ticket_factory()
        ticket = native.get("token") if isinstance(native, dict) else None
        if not isinstance(ticket, str) or not ticket.strip() or any(c in ticket for c in "\r\n;"):
            raise ActivityError("云盘进度复查未返回有效认证票据")
        query = dict(parse_qsl(urlsplit(self.headers.get("Referer", ENTRY)).query))
        source = query.get("sourceid", "1389")
        self.session.cookies.clear()
        self.headers.pop("jwtToken", None)
        self._login(ticket, source)

    @paced('打开云盘固定入口', kind='action')
    def visit_fixed_entry(self, task_id):
        if task_id not in (409, 619):
            raise ActivityError("未核验的云盘入口任务")
        source = "1002" if task_id == 409 else "1097"
        parts = urlsplit(ENTRY)
        query = dict(parse_qsl(parts.query))
        query["sourceid"] = source
        self.headers["Referer"] = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
        native = self._ticket_factory()
        ticket = native.get("token") if isinstance(native, dict) else None
        if not isinstance(ticket, str) or not ticket.strip() or any(c in ticket for c in "\r\n;"):
            raise ActivityError("云盘入口换票未返回有效票据")
        self.session.cookies.clear()
        self.headers.pop("jwtToken", None)
        self._login(ticket, source)
        # The entry is authenticated by sourceId. The separate SDK-dependent
        # refresh is optional; it must not block a real entry visit or upload.
        if self.device_id:
            _initialize_optional(self)

    def official_task_entry(self, task):
        """Use the task's actual H5 URL and the official target-source token bridge."""
        entries = {604: ("h.139.com", "001005"), 620: ("qqt.cmicrwx.cn", "001191"),
                   431: ("cloud.139.com", "001216")}
        if not isinstance(task, dict) or task.get("id") not in entries:
            raise ActivityError("未核验的云盘H5任务入口")
        host, source = entries[task["id"]]
        buttons = task.get("button")
        button = buttons.get("app") if isinstance(buttons, dict) else None
        if not isinstance(button, dict):
            raise ActivityError("云盘H5任务按钮格式不正确")
        url = button.get("link")
        if not isinstance(url, str) or not url or any(c in url for c in "\r\n"):
            raise ActivityError("云盘H5任务未提供有效官方入口")
        # Parse before replacement only to enforce the official host. The token
        # placeholder contains '#' and is not a conventional URL fragment.
        try:
            target = urlsplit(url)
            valid = (target.scheme == "https" and target.hostname == host
                     and target.port in (None, 443) and not target.username and not target.password)
        except ValueError:
            valid = False
        if not valid:
            raise ActivityError("云盘H5任务主机与官方配置不匹配")
        if "#ssoToken#" not in url:
            return url
        token = self._request("GET", SPEC_TOKEN, {"targetSourceId": source}, self._signed_headers()).get("result")
        if not isinstance(token, str) or not token.strip() or any(c in token for c in "\r\n;&#"):
            raise ActivityError("云盘H5入口换票未获得有效凭据")
        return url.replace("#ssoToken#", token)

    @paced('打开云盘H5任务页面', kind='action')
    def open_task_page(self, task):
        url = self.official_task_entry(task)
        from .cloud_h5 import complete_h5_entry
        complete_h5_entry(self, task, url)
        progress(self, "[确认] 云盘任务%s官方API入口已执行，继续复查任务状态" % task["id"])

    @paced('领取云朵任务奖励', kind='action')
    def receive(self, record):
        if not isinstance(record, dict):
            raise ActivityError("云盘奖励记录格式不正确")
        cloud_type = record.get("cloudType")
        if type(cloud_type) is not int:
            raise ActivityError("云盘奖励类型格式不正确")
        if cloud_type == 1:
            date = record.get("acceptDate")
            if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}:\d{2})?|\d{8}", date):
                raise ActivityError("云盘备份奖励日期格式不正确")
            return self._request("GET", EXPANSION, {"acceptDate": date}).get("result")
        if cloud_type not in (0, 3):
            raise ActivityError("未核验或尚未到期的云盘奖励类型")
        if not self.device_id:
            raise ActivityError("云盘领奖缺少官方SDK设备标识")
        record_id = record.get("recordId")
        if type(record_id) is not int or record_id <= 0:
            raise ActivityError("云盘待领奖励编号格式不正确")
        return self._request("POST", RECEIVE, {"client": "app", "cloudId": record_id,
                             "cloudType": cloud_type, "deviceId": self.device_id}).get("result")


def _integer(value, label):
    if type(value) is not int or value < 0:
        raise ActivityError(label + "格式不正确")
    return value


def _state(client):
    state = client.data(STATE, {"client": "app"})
    if not isinstance(state, dict) or not isinstance(state.get("cal"), list):
        raise ActivityError("云盘签到日历格式不正确")
    _integer(state.get("total"), "云盘专属 AI 豆")
    _integer(state.get("signCount"), "云盘签到统计")
    _integer(state.get("monthDays"), "云盘月签到统计")
    calendar = state["cal"]
    for row in calendar:
        if (not isinstance(row, dict) or type(row.get("d")) is not int or not 1 <= row["d"] <= 31
                or type(row.get("s")) is not bool or type(row.get("t")) is not bool
                or type(row.get("currentMonth")) is not int or row["currentMonth"] not in (0, 1)):
            raise ActivityError("云盘签到日历项目格式不正确")
    today = [row for row in calendar if row["t"]]
    if len(today) != 1 or today[0]["currentMonth"] != 1 or today[0]["d"] != int(today_cn()[-2:]):
        raise ActivityError("云盘签到日历未提供唯一的当日状态")
    pending = state.get("receiveList")
    if not isinstance(pending, list) or any(not isinstance(row, dict) for row in pending):
        raise ActivityError("云盘待领收益列表格式不正确")
    return state, today[0]["s"]


class CloudTaskSummary(str):
    def __new__(cls, text, failed_count=0, manual_count=0, total_count=0, completed_count=0,
                incomplete_tasks=(), entry_stages=(), excluded_tasks=(), added_count=0):
        result = super().__new__(cls, text)
        result.failed_count = failed_count
        result.manual_count = manual_count
        result.task_count = result.total_count = total_count
        result.completed_count = completed_count
        result.incomplete_tasks = tuple(incomplete_tasks)
        result.entry_stages = tuple(entry_stages)
        result.excluded_tasks = tuple(excluded_tasks)
        result.excluded_count = len(excluded_tasks)
        result.added_count = added_count
        return result


def _tasks(client):
    tasks = client.data(TASKS, {"marketname": "sign_in_3", "client": 0, "clientVersion": ""}, "POST")
    if not isinstance(tasks, list):
        raise ActivityError("云朵任务列表格式不正确")
    ids = []
    for task in tasks:
        if (not isinstance(task, dict) or _integer(task.get("id"), "云朵任务 ID") == 0
                or not isinstance(task.get("state"), str) or not re.fullmatch(r"[A-Z_]{1,30}", task["state"])):
            raise ActivityError("云朵任务项目格式不正确")
        _integer(task.get("currstep"), "云朵任务进度")
        ids.append(task["id"])
    if len(ids) != len(set(ids)):
        raise ActivityError("云朵任务 ID 重复")
    return tasks


def _done(task):
    return task["state"] in DONE_STAGES


def cloud_task_exclusion(task, client, *, check_availability=True):
    reason = CLOUD_DEPENDENCY_EXCLUSIONS.get(task["id"])
    if reason:
        return reason
    if task["id"] == 118:
        answers = getattr(client, "task_options", {}).get("survey")
        if (not isinstance(answers, dict) or type(answers.get("score")) is not int
                or not 1 <= answers["score"] <= 10 or type(answers.get("follow_up")) is not bool
                or answers["score"] <= 6 and not answers.get("improvements")):
            return "需要本人提供完整的真实问卷答案，当前没有配置"
        improvements = answers.get("improvements", [])
        if (not isinstance(improvements, list) or any(not isinstance(item, str) for item in improvements)
                or len(improvements) != len(set(improvements))
                or answers["score"] > 6 and improvements
                or any(not isinstance(answers.get(field, ""), str) or len(answers.get(field, "")) > 500
                       for field in ("other", "suggestion"))
                or "其他" in improvements and not answers.get("other", "").strip()
                or answers.get("other") and "其他" not in improvements):
            return "本人提供的问卷答案尚不完整，当前无法提交"
    name = _task_name(task)
    if re.search(r"邀请|好友助力|实际充值|充值满|消费满|购买会员|开通会员", name):
        if not re.search(r"浏览|查询|了解", name):
            return "需要邀请、实际付费或外部授权"
    if _done(task):
        return None
    action = _button_action(task)
    if action in _CLAIM_ACTIONS:
        if action == "receiveTaskAiDou":
            if task.get("cloudType") in (0, 3) and not getattr(client, "device_id", ""):
                return _SDK_REWARD_UNAVAILABLE
            if not callable(getattr(client, "receive", None)):
                return "当前没有可执行的官方领奖接口"
        elif not callable(getattr(client, "task_click", None)):
            return "当前没有可执行的官方领奖接口"
        return None
    if task["id"] not in AUTOMATED_TASK_IDS:
        return "当前没有已接通的自动完成接口"
    operations = {106: "upload_check_file", 118: "submit_survey", 409: "visit_fixed_entry",
                  434: "share_check_file", 522: "upload_month_check_files",
                  547: "join_knowledge_check", 604: "open_task_page", 607: "task_click",
                  609: "ai_chat_check", 619: "visit_fixed_entry", 620: "open_task_page"}
    if not callable(getattr(client, operations.get(task["id"], ""), None)):
        return "当前没有已接通的自动完成接口"
    if task["id"] == 607 and (action != "pop" or "reservationstep" not in task.get("stepTypeSet", ())):
        return "当前没有可执行的官方预约步骤"
    if task["id"] in (547, 609):
        inventory = getattr(client, "_cloud_task_run_inventory", None)
        cache = getattr(inventory, "availability_cache", {})
        preflight = getattr(client, "ai_task_availability", None)
        if check_availability and task["id"] not in cache and callable(preflight):
            cache[task["id"]] = preflight(task)
        reason = cache.get(task["id"])
        if reason:
            return reason
    if task["id"] == 434:
        inventory = getattr(client, "_cloud_task_run_inventory", None)
        attempted = task["id"] in getattr(inventory, "business_attempts", ())
        exhausted = getattr(inventory, "share_exhausted", False)
        # A real unconfirmed write remains a failure. A saved share from an
        # earlier attempt, however, establishes that today's one share is used.
        if not attempted or exhausted:
            fraction = re.search(r"(?<!\d)(\d+)\s*/\s*(\d+)(?!\d)", name)
            if fraction:
                current, target = map(int, fraction.groups())
            elif task.get("limitType") == "MONTH" and type(task.get("process")) is int:
                current, target = task["process"], 7
            else:
                current = target = None
            if current is not None and 0 <= current < target and current + int(not exhausted) < target:
                return "本月分享累计%s/%s，须后续日期继续，本次无法达到目标" % (current, target)
    return None


class _CloudTaskRunInventory:
    """Remember only this execution's verified task identities and exclusions."""

    def __init__(self):
        self.known, self.raw, self.excluded = {}, {}, {}
        self.current_ids, self.raw_current_ids = set(), set()
        self.initial_tasks = None
        self.has_read = self.failed_read = False
        self.business_attempts = set()
        self.share_exhausted = False
        self.availability_cache = {}

    def update(self, raw, kept, excluded):
        self.has_read, self.failed_read = True, False
        if self.initial_tasks is None:
            self.initial_tasks = [dict(row) for row in kept]
        self.current_ids = {row["id"] for row in kept}
        self.raw_current_ids = {row["id"] for row in raw}
        self.raw.update((row["id"], dict(row)) for row in raw)
        self.known.update((row["id"], dict(row)) for row in kept)
        for row in kept:
            self.excluded.pop(row["id"], None)
        for row in excluded:
            self.excluded[row["id"]] = dict(row)
            self.known.pop(row["id"], None)

    def rows(self, force_unknown=False):
        return [dict(row, inventory_state_verified=True)
                if identity in self.current_ids and not force_unknown else
                dict(row, state=None, button={}, inventory_state_verified=False)
                for identity, row in self.known.items()]

    def raw_rows(self):
        return [dict(row, inventory_state_verified=True)
                if identity in self.raw_current_ids and not self.failed_read else
                dict(row, state=None, button={}, inventory_state_verified=False)
                for identity, row in self.raw.items()]


def _script_tasks(client):
    inventory = getattr(client, "_cloud_task_run_inventory", None)
    try:
        raw = _tasks(client)
    except Exception:
        if inventory is not None:
            inventory.failed_read = True
        raise
    if inventory is not None:
        # The official task list is already known even if an independent
        # eligibility query later fails. Preserve those task states and totals.
        known, exclusions = _scope_tasks(raw, client, check_availability=False)
        inventory.update(raw, known, exclusions)
    kept, excluded = _scope_tasks(raw, client)
    if inventory is not None:
        inventory.update(raw, kept, excluded)
        client.raw_internal_tasks = inventory.raw_rows()
        client.excluded_tasks = list(inventory.excluded.values())
    else:
        client.raw_internal_tasks, client.excluded_tasks = raw, excluded
    return kept


def _scope_tasks(raw, client, *, check_availability=True):
    kept, excluded = [], []
    for task in raw:
        reason = cloud_task_exclusion(task, client, check_availability=check_availability)
        if reason:
            excluded.append({"id": task["id"], "name": _task_name(task), "reason": reason})
        else:
            kept.append(task)
    return kept, excluded


def _task_name(task):
    name = re.sub(r"<[^>]*>", "", str(task.get("name") or "任务"))
    return " ".join(name.replace("[", "（").replace("]", "）").split())[:60]


def _record_key(record):
    cloud_type = record.get("cloudType")
    # Identity follows the actual request: backup claims use acceptDate;
    # receiveV3 uses cloudType/cloudId and ignores date metadata.
    return (cloud_type, record.get("acceptDate") if cloud_type == 1 else record.get("recordId"))


def _initialize_optional(client):
    try:
        client.initialize_tasks()
    except (ActivityError, ProtocolError) as error:
        progress(client, "[跳过] 云盘SDK状态同步失败：%s；继续核对已执行的客户端步骤" % error)


def _claim(client, state, record, task_id=None):
    before = state["total"]
    result, uncertainty = None, None
    try:
        result = client.receive(record)
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] 云盘领奖响应中断，查询待领记录与到账，未重复领取")
    after, _ = _state(client)
    pending = any(_record_key(row) == _record_key(record) for row in after["receiveList"])
    points = result.get("receive") if isinstance(result, dict) else None
    if points is None:
        points = record.get("cloudNum")
    expected = _integer(points, "云盘任务奖励") if points is not None else 0
    gain = after["total"] - before
    task_confirmed = True
    if task_id is not None:
        current = next((task for task in _script_tasks(client) if task["id"] == task_id), None)
        task_confirmed = current is not None and _done(current)
    if points is None and uncertainty and task_id is not None and task_confirmed and gain > 0:
        expected = gain
    if pending or not task_confirmed or expected <= 0 or gain < expected:
        if uncertainty:
            raise uncertainty
        raise ActivityError("云盘领奖后待领记录或 AI 豆到账未确认，未重复领取")
    record_prize({"prizeName": "云盘任务专属AI豆 +%s" % expected}, client.emit)
    return after


def _claim_click(client, state, task, key="task", require_award=True):
    result, uncertainty = None, None
    try:
        result = client.task_click(task["id"], key)
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] 云盘任务响应中断，查询任务状态与到账，未重复提交")
    after, _ = _state(client)
    tasks = _script_tasks(client)
    current = next((row for row in tasks if row["id"] == task["id"]), None)
    gain = after["total"] - state["total"]
    points = result.get("num") if isinstance(result, dict) else None
    if points is None:
        points = task.get("cloudNum")
    expected = _integer(points, "云盘任务奖励") if points is not None else 0
    confirmed = current is not None and (_done(current) or not require_award and _button_action(current) in _CLAIM_ACTIONS)
    if points is None and uncertainty and confirmed and gain > 0:
        expected = gain
    if not confirmed or require_award and (expected <= 0 or gain < expected):
        if uncertainty:
            raise uncertainty
        raise ActivityError("云盘任务步骤或奖励到账未确认，未重复提交")
    if expected > 0 and gain >= expected and _done(current):
        record_prize({"prizeName": "云盘任务专属AI豆 +%s" % expected}, client.emit)
    return after, tasks


def _await_task_status(client, task_id, attempts=12):
    """Wait for asynchronous server progress without replaying uploads or clicks."""
    tasks = []
    for attempt in range(attempts):
        tasks = _script_tasks(client)
        current = _current_task(client, tasks, task_id)
        if current and (_done(current) or _button_action(current) in _CLAIM_ACTIONS):
            return tasks
        if attempt + 1 == attempts:
            break
        if attempt == 2:
            refresh = getattr(client, "refresh_task_session", None)
            if callable(refresh):
                progress(client, "[复查] 刷新云盘只读认证会话以核对异步任务进度")
                refresh()
        progress(client, "[复查] 等待云盘任务%s状态同步，未重复上传或点击" % task_id)
        time.sleep(3)
    return tasks


def _current_task(client, tasks, task_id):
    current = next((row for row in tasks if row["id"] == task_id), None)
    if current is not None:
        return current
    # An upload can be fully acknowledged while its SDK-only reward cannot be
    # claimed here. Keep that acknowledgment for the write's verification; the
    # excluded reward still never returns to execution or task totals.
    raw = next((row for row in getattr(client, "raw_internal_tasks", ()) if row["id"] == task_id), None)
    if (raw and raw.get("inventory_state_verified") is not False
            and _button_action(raw) in _CLAIM_ACTIONS
            and cloud_task_exclusion(raw, client) == _SDK_REWARD_UNAVAILABLE):
        return raw
    return None


def _register_task(client, task):
    if task["currstep"] != 0:
        return
    try:
        client.task_click(task["id"])
    except ActivityNetworkError as error:
        progress(client, "[复查] 云盘任务登记响应中断，查询任务进度，未重复点击")
        current = next((row for row in _script_tasks(client) if row["id"] == task["id"]), None)
        if not current or current["currstep"] == 0 and not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
            raise error


@paced('打开云盘任务入口', kind='action')
def _open_registered_entry(client, task, *, fixed_entry=False):
    """Registration and its automatic destination are one user opening action."""
    _register_task(client, task)
    if fixed_entry:
        return client.visit_fixed_entry(task["id"])
    return client.open_task_page(task)


def _run_tasks(client, state, dry_run):
    """Keep known task denominators when a later read is missing or fails."""
    inventory = _CloudTaskRunInventory()
    previous = getattr(client, "_cloud_task_run_inventory", None)
    client._cloud_task_run_inventory = inventory
    try:
        try:
            summary = _execute_tasks(client, state, dry_run)
        except Exception as error:
            if not inventory.has_read:
                raise
            rows = inventory.rows(force_unknown=inventory.failed_read)
            done = sum(_done(row) for row in rows)
            added = completed_delta(inventory.initial_tasks, rows, _done, key="id")
            reason = str(error) if isinstance(error, (ActivityError, ProtocolError)) else (
                "响应或执行异常（%s）" % type(error).__name__)
            progress(client, "[复查失败] 云朵任务已知清单保留，未重复业务：" + reason)
            incomplete = [{"id": row["id"], "name": _task_name(row), "state": row["state"],
                           "reason": "末尾任务或到账复查失败，当前状态待核实"}
                          for row in rows if not _done(row)]
            summary = CloudTaskSummary(
                "云盘任务：任务 %s/%s；本次完成 +%s；末尾复查失败；云朵任务清单待核实" %
                (done, len(rows), added), failed_count=max(1, len(incomplete)),
                total_count=len(rows), completed_count=done, added_count=added,
                incomplete_tasks=incomplete, excluded_tasks=inventory.excluded.values())
            summary.inventory_stale = True
            summary.unknown_inventory_count = 1
        else:
            rows = inventory.rows(force_unknown=inventory.failed_read)
            missing = [row for row in rows if not row["inventory_state_verified"]]
            if missing or inventory.failed_read:
                done = sum(_done(row) for row in rows)
                added = completed_delta(inventory.initial_tasks, rows, _done, key="id")
                incomplete = {row["id"]: row for row in summary.incomplete_tasks}
                for row in missing:
                    reason = ("末尾任务列表查询失败，完成状态待核实" if inventory.failed_read else
                              "末尾任务列表缺少本项，完成状态未确认")
                    incomplete[row["id"]] = {"id": row["id"], "name": _task_name(row), "state": None,
                                              "reason": reason}
                    progress(client, "[任务失败] 云盘任务%s：%s" % (row["id"], reason))
                text = TASK_PROGRESS_RE.sub("任务 %s/%s" % (done, len(rows)), str(summary))
                text = re.sub(r"本次完成\s*\+\d+", "本次完成 +%s" % added, text)
                text += ("；末尾任务列表查询失败，云朵任务清单待核实" if inventory.failed_read else
                         "；任务清单缺少 %s 项，末尾状态未确认" % len(missing))
                summary = CloudTaskSummary(text, failed_count=max(summary.failed_count, len(incomplete), 1),
                    manual_count=summary.manual_count, total_count=len(rows), completed_count=done,
                    incomplete_tasks=incomplete.values(), entry_stages=summary.entry_stages,
                    excluded_tasks=inventory.excluded.values(), added_count=added)
            summary.inventory_stale = bool(missing) or inventory.failed_read
            summary.unknown_inventory_count = int(summary.inventory_stale)
        summary.internal_tasks = inventory.rows(force_unknown=inventory.failed_read)
        summary.raw_internal_tasks = inventory.raw_rows()
        client.raw_internal_tasks = summary.raw_internal_tasks
        client.excluded_tasks = list(inventory.excluded.values())
        return summary
    finally:
        if previous is None:
            del client._cloud_task_run_inventory
        else:
            client._cloud_task_run_inventory = previous


def _execute_tasks(client, state, dry_run):
    before = _script_tasks(client)
    tasks = before
    before_total = state["total"]
    failures = []
    execution_reasons = {}
    entry_stages = []
    attempted_task_ids = client._cloud_task_run_inventory.business_attempts
    device_ready = bool(getattr(client, "device_id", ""))
    wrote = False
    if not dry_run:
        upload = next((task for task in tasks if task["id"] == 106 and not _done(task)
                       and _button_action(task) not in _CLAIM_ACTIONS), None)
        if upload:
            try:
                attempted_task_ids.add(106)
                wrote = True
                _register_task(client, upload)
                result = client.upload_check_file()
                if not isinstance(result, dict) or type(result.get("size")) is not int or result["size"] <= 0:
                    raise ActivityError("云盘校验文件未确认真实大小")
                progress(client, "[确认] 云盘校验文件%s并已下载核对内容" % (
                    "上传" if result.get("created") else "复用"))
                if device_ready:
                    _initialize_optional(client)
                tasks = _await_task_status(client, 106)
                state, _ = _state(client)
                current = _current_task(client, tasks, 106)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    raise ActivityError("真实文件已核验，服务端未在限时内确认任务106，未重复上传")
                progress(client, "[确认] 云盘上传任务已由服务端认可")
            except (ActivityError, ProtocolError) as error:
                failures.append("上传任务：" + str(error))
                progress(client, "[任务失败] " + failures[-1])
        monthly = next((task for task in tasks if task["id"] == 522 and not _done(task)
                        and _button_action(task) not in _CLAIM_ACTIONS), None)
        if monthly:
            try:
                attempted_task_ids.add(522)
                inventory_reader = getattr(client, "month_check_file_inventory", None)
                inventory = inventory_reader() if callable(inventory_reader) else None
                if inventory is not None and (not isinstance(inventory, dict)
                        or type(inventory.get("missing_count")) is not int
                        or not 0 <= inventory["missing_count"] <= 100):
                    raise ActivityError("月度文件清单未通过核验，未重复登记或上传")
                has_all_files = inventory is not None and inventory["missing_count"] == 0
                if not has_all_files:
                    wrote = True
                    _register_task(client, monthly)
                result = client.verify_month_check_files() if has_all_files else client.upload_month_check_files()
                if (not isinstance(result, dict) or type(result.get("verified_count")) is not int
                        or result["verified_count"] != 100
                        or type(result.get("created_count")) is not int or not 0 <= result["created_count"] <= 100
                        or type(result.get("size")) is not int or result["size"] <= 0):
                    raise ActivityError("月度100文件未确认真实上传和下载核验")
                if result["created_count"]:
                    wrote = True
                if device_ready and result["created_count"]:
                    _initialize_optional(client)
                if has_all_files:
                    progress(client, "[复查] 本月100文件已存在，仅下载核验及查询任务；未重新登记或上传")
                tasks = _await_task_status(client, 522)
                state, _ = _state(client)
                current = _current_task(client, tasks, 522)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    raise ActivityError("100个真实文件已核验，服务端未确认任务522，未重复上传")
                progress(client, "[确认] 云盘月度100文件任务已由服务端认可")
            except (ActivityError, ProtocolError) as error:
                failures.append("月度100文件任务：" + str(error))
                execution_reasons[522] = str(error)
                progress(client, "[任务失败] " + failures[-1])
        survey = next((task for task in tasks if task["id"] == 118 and not _done(task)
                       and _button_action(task) not in _CLAIM_ACTIONS), None)
        if survey and isinstance(getattr(client, "task_options", {}).get("survey"), dict):
            try:
                attempted_task_ids.add(118)
                wrote = True
                uncertainty = None
                try:
                    client.submit_survey(survey)
                except ActivityNetworkError as error:
                    uncertainty = error
                    progress(client, "[复查] 问卷提交响应中断，仅核对云盘任务；未重复提交答案")
                tasks = _await_task_status(client, 118)
                state, _ = _state(client)
                current = _current_task(client, tasks, 118)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    if uncertainty:
                        raise uncertainty
                    raise ActivityError("真实问卷提交后服务端未认可任务118，未重复提交")
                progress(client, "[确认] 用户填写的问卷已由云盘服务端认可")
            except (ActivityError, ProtocolError) as error:
                failures.append("调查问卷：" + str(error))
                execution_reasons[118] = str(error)
                progress(client, "[任务失败] " + failures[-1])
        share = next((task for task in tasks if task["id"] == 434 and not _done(task)
                      and _button_action(task) not in _CLAIM_ACTIONS), None)
        if share:
            try:
                attempted_task_ids.add(434)
                result = client.share_check_file(share)
                if (not isinstance(result, dict) or result.get("server_saved") is not True
                        or type(result.get("created")) is not bool or type(result.get("shared_file_count")) is not int
                        or result["shared_file_count"] != 1
                        or type(result.get("size")) is not int or result["size"] <= 0):
                    raise ActivityError("当日实际分享链接尚未通过保存和文件内容核验")
                wrote = wrote or result["created"]
                if not result["created"]:
                    client._cloud_task_run_inventory.share_exhausted = True
                tasks = _await_task_status(client, 434, attempts=3) if result["created"] else _script_tasks(client)
                state, _ = _state(client)
                current = next((task for task in tasks if task["id"] == 434), None)
                excluded = next((row for row in client.excluded_tasks if row["id"] == 434), None)
                if not (current is None and excluded and not result["created"]):
                    if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                        label = _task_name(current) if current else "任务434未下发"
                        raise ActivityError("当日面板文件分享已真实核验；服务端仍为%s，月任务需要真实累计7次，未补造历史进度" % label)
                    progress(client, "[确认] 真实分享累计已获云盘服务端认可")
            except (ActivityError, ProtocolError) as error:
                failures.append("文件分享任务：" + str(error))
                execution_reasons[434] = str(error)
                progress(client, "[任务失败] " + failures[-1])
        for task_id, operation, label in ((609, "ai_chat_check", "AI助手对话"),
                                          (547, "join_knowledge_check", "加入公开知识库")):
            task = next((row for row in tasks if row["id"] == task_id and not _done(row)
                         and _button_action(row) not in _CLAIM_ACTIONS), None)
            runner = getattr(client, operation, None)
            if not task or not callable(runner):
                continue
            try:
                attempted_task_ids.add(task_id)
                wrote = True
                result = runner(task)
                if not isinstance(result, dict) or type(result.get("created")) is not bool:
                    raise ActivityError("云盘AI业务执行结果未通过核验")
                if task_id == 609:
                    if result.get("answered") is not True or result.get("free_model") is not True or not isinstance(result.get("answer"), str) or not result["answer"].strip():
                        raise ActivityError("云盘AI助手未确认免费模型实际完整回答")
                elif result.get("joined") is not True or result.get("server_saved") is not True or result.get("free_join") is not True:
                    raise ActivityError("云盘公开知识库未确认免费加入和实际保存")
                tasks = _await_task_status(client, task_id, attempts=6) if result["created"] else _script_tasks(client)
                previous = state["total"]
                state, _ = _state(client)
                current = _current_task(client, tasks, task_id)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    raise ActivityError("%s业务已真实核验，云盘服务端尚未认可本周期任务%s，未重复执行" % (label, task_id))
                if _done(current) and state["total"] > previous:
                    record_prize({"prizeName": "云盘任务专属AI豆 +%s" % (state["total"] - previous)}, client.emit)
                progress(client, "[确认] 云盘%s任务已由服务端认可" % label)
            except CloudTaskUnavailable as error:
                client._cloud_task_run_inventory.availability_cache[task_id] = str(error)
                tasks = _script_tasks(client)
            except (ActivityError, ProtocolError) as error:
                failures.append("%s：%s" % (label, error))
                execution_reasons[task_id] = str(error)
                progress(client, "[任务失败] " + failures[-1])
        for task_id in (409, 619):
            fixed = next((task for task in tasks if task["id"] == task_id and not _done(task)
                          and _button_action(task) not in _CLAIM_ACTIONS), None)
            if not fixed:
                continue
            try:
                attempted_task_ids.add(task_id)
                wrote = True
                _open_registered_entry(client, fixed, fixed_entry=True)
                tasks = _script_tasks(client)
                previous = state["total"]
                state, _ = _state(client)
                current = _current_task(client, tasks, task_id)
                if current and _done(current) and state["total"] > previous:
                    record_prize({"prizeName": "云盘任务专属AI豆 +%s" % (state["total"] - previous)}, client.emit)
                if current and current["currstep"] == 1 and not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    state, tasks = _claim_click(client, state, current, "task2", require_award=False)
                current = _current_task(client, tasks, task_id)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    tasks = _await_task_status(client, task_id)
                    state, _ = _state(client)
                    current = _current_task(client, tasks, task_id)
                    if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                        raise ActivityError("入口登录已执行，服务端未在限时内认可任务%s，未重复点击" % task_id)
                progress(client, "[详情] 云盘入口任务%s已由服务端认可" % task_id)
            except (ActivityError, ProtocolError) as error:
                failures.append("入口任务%s：%s" % (task_id, error))
                progress(client, "[任务失败] " + failures[-1])
        reservation = next((task for task in tasks if task["id"] == 607 and not _done(task)
                            and _button_action(task) == "pop"), None)
        if reservation:
            try:
                attempted_task_ids.add(607)
                if "reservationstep" not in reservation.get("stepTypeSet", ()):
                    raise ActivityError("云盘下月预约步骤已变化，停止提交")
                wrote = True
                uncertainty = None
                try:
                    client.task_click(607)
                except ActivityNetworkError as error:
                    uncertainty = error
                    progress(client, "[复查] 云盘预约响应中断，只查询预约状态，未重复提交")
                tasks = _script_tasks(client)
                state, _ = _state(client)
                current = next((task for task in tasks if task["id"] == 607), None)
                if not current or not _done(current):
                    if uncertainty:
                        raise uncertainty
                    raise ActivityError("云盘预约未获服务端确认，未重复提交")
                # The official confirmation promises 50 beans after next month's
                # sign-in. Reserving now must never invent that future credit.
                progress(client, "[确认] 下月签到福利已预约；50豆须在次月签到后领取")
            except (ActivityError, ProtocolError) as error:
                failures.append("下月预约：" + str(error))
                progress(client, "[任务失败] " + failures[-1])
        for task_id in sorted(H5_TASK_IDS):
            task = next((row for row in tasks if row["id"] == task_id and not _done(row)
                         and _button_action(row) not in _CLAIM_ACTIONS), None)
            if not task:
                continue
            try:
                attempted_task_ids.add(task_id)
                wrote = True
                _open_registered_entry(client, task)
                tasks = _await_task_status(client, task_id)
                state, _ = _state(client)
                current = _current_task(client, tasks, task_id)
                if not current or not _done(current) and _button_action(current) not in _CLAIM_ACTIONS:
                    raise ActivityError("官方入口API执行后服务端未确认任务%s，未重复点击" % task_id)
                progress(client, "[确认] 云盘API任务%s已由服务端认可" % task_id)
            except (ActivityError, ProtocolError) as error:
                failures.append("H5任务%s：%s" % (task_id, error))
                progress(client, "[任务失败] " + failures[-1])
        # Read server eligibility, then claim once. A click on a WAIT task is
        # never treated as a completion or an award.
        for task in list(tasks):
            current = next((row for row in tasks if row["id"] == task["id"]), None)
            if current and _button_action(current) in ("receiveCloud", "receive"):
                try:
                    attempted_task_ids.add(current["id"])
                    wrote = True
                    state, tasks = _claim_click(client, state, current)
                except (ActivityError, ProtocolError) as error:
                    failures.append("任务%s领奖：%s" % (task["id"], str(error)))
                    progress(client, "[任务失败] " + failures[-1])
        excluded_ids = {row["id"] for row in getattr(client, "excluded_tasks", ())}
        excluded_cloud_ids = {row.get("cloudId") for row in getattr(client, "raw_internal_tasks", ())
                              if row["id"] in excluded_ids and row.get("cloudId") is not None}
        kept_cloud_ids = {row.get("cloudId") for row in tasks if row.get("cloudId") is not None}
        kept_task_ids = {row["id"] for row in tasks}
        candidates = {_record_key(record): (dict(record), None) for record in state["receiveList"]
                      if tasks and record.get("taskId") not in excluded_ids
                      and record.get("recordId") not in excluded_cloud_ids
                      and (not excluded_ids or record.get("recordId") in kept_cloud_ids
                           or record.get("taskId") in kept_task_ids)}
        for task in tasks:
            if _button_action(task) == "receiveTaskAiDou":
                record = {"recordId": task.get("cloudId"), "cloudType": task.get("cloudType"),
                          "cloudNum": task.get("cloudNum")}
                identity = _record_key(record)
                existing = candidates.get(identity, ({}, None))[0]
                record = {**existing, **{key: value for key, value in record.items() if value is not None}}
                candidates[identity] = (record, task["id"])
        attempted = set()
        for record, task_id in candidates.values():
            cloud_type = record.get("cloudType")
            if cloud_type not in (0, 1, 3) or cloud_type != 1 and not device_ready:
                continue
            identity = _record_key(record)
            if identity in attempted:
                continue
            attempted.add(identity)
            try:
                if task_id is not None:
                    attempted_task_ids.add(task_id)
                wrote = True
                state = _claim(client, state, record, task_id)
            except (ActivityError, ProtocolError) as error:
                failures.append("待领奖励：" + str(error))
                progress(client, "[任务失败] " + failures[-1])
        if wrote:
            tasks = _script_tasks(client)
            state, _ = _state(client)
    # Only retained API tasks contribute to totals. DAY/MONTH progress is always
    # reread so a reset task re-enters its business flow.
    unfinished = [task for task in tasks if not _done(task)]
    unattempted = [task for task in unfinished if task["id"] not in attempted_task_ids]
    reasons = {118: "需要用户真实问卷答案", 548: "需要实际开启并完成手机照片备份",
               550: "需要读取并开启真实系统通知权限", 105: "需要完成同号微信公众号绑定",
               585: "需要实际体验AI相机并完成拍照提问", 609: "需要真实AI助手对话及回答",
               319: "需官方小云互动业务触发，当前未下发可执行入口",
               113: "需要真实PC客户端登录并上传文件", 434: "需完成本周期实际文件分享",
               547: "需要实际加入官方知识库"}
    incomplete_details = [{"id": task["id"], "name": _task_name(task), "state": task["state"],
                           "limit_type": task.get("limitType"), "process": task.get("process"),
                           "reason": execution_reasons.get(task["id"], reasons.get(task["id"], "本周期任务或奖励尚未获服务端完成确认"))}
                          for task in unfinished]
    for task in unattempted:
        progress(client, "[待接入] 云盘任务%s %s：%s" % (
            task["id"], _task_name(task), execution_reasons.get(task["id"], reasons.get(task["id"], "当前官方流程或前置条件尚未核验"))))
    finished = sum(_done(task) for task in tasks)
    added = completed_delta(before, tasks, _done, key="id")
    gain = max(0, state["total"] - before_total)
    summary = "%s：任务 %s/%s；本次完成 +%s；专属 AI 豆 +%s；余额 %s；待领 %s 项" % (
        "云盘只读查询" if dry_run else "云盘任务", finished, len(tasks), added,
        gain, state["total"], len(_scoped_pending_records(client, tasks, state)))
    if failures:
        summary += "；失败 %s 项（%s）" % (len(failures), "；".join(failures))
    if unattempted:
        summary += "；待接入 %s 项（%s）" % (len(unattempted), "、".join(
            "%s %s" % (task["id"], _task_name(task)) for task in unattempted))
    excluded = getattr(client, "excluded_tasks", ())
    return CloudTaskSummary(summary, failed_count=0 if dry_run else len(failures) + len(unattempted),
                            manual_count=len(unattempted), total_count=len(tasks), completed_count=finished,
                            incomplete_tasks=incomplete_details, entry_stages=entry_stages,
                            excluded_tasks=excluded, added_count=added)


_CLAIM_ACTIONS = ("receiveTaskAiDou", "receiveCloud", "receive")
def _button_action(task):
    buttons = task.get("button")
    button = buttons.get("app") if isinstance(buttons, dict) else None
    return button.get("action") if isinstance(button, dict) else None


def _scoped_pending_records(client, tasks, state):
    """Do not show pending rewards owned by tasks outside this execution."""
    if not tasks:
        return []
    excluded_ids = {row["id"] for row in getattr(client, "excluded_tasks", ())}
    excluded_cloud_ids = {row.get("cloudId") for row in getattr(client, "raw_internal_tasks", ())
                          if row["id"] in excluded_ids and row.get("cloudId") is not None}
    return [row for row in state["receiveList"]
            if row.get("taskId") not in excluded_ids and row.get("recordId") not in excluded_cloud_ids
            and (row.get("cloudType") == 1 or getattr(client, "device_id", ""))]


def review_cloud_monthly(client):
    """Review the existing 100-file attempt without any task or upload writes."""
    before = _tasks(client)
    task = next((row for row in before if row["id"] == 522), None)
    if task is None:
        raise ActivityError("云盘月度上传任务当前未下发，仅复查，未创建文件")
    files = client.verify_month_check_files()
    if (not isinstance(files, dict) or type(files.get("verified_count")) is not int
            or files["verified_count"] != 100 or type(files.get("created_count")) is not int
            or files["created_count"] != 0 or type(files.get("size")) is not int or files["size"] <= 0):
        raise ActivityError("云盘月度只读复查未确认全部100个已有文件，未上传或领奖")
    after = _tasks(client)
    task = next((row for row in after if row["id"] == 522), None)
    if task is None:
        raise ActivityError("云盘月度上传任务复查时已变化")
    state, _ = _state(client)
    scoped, excluded = _scope_tasks(after, client)
    client.raw_internal_tasks, client.excluded_tasks = after, excluded
    exclusion = cloud_task_exclusion(task, client)
    return {"task_id": 522, "name": _task_name(task), "state": task["state"],
            "currstep": task["currstep"], "process": task.get("process"),
            "server_confirmed": _done(task), "claimable": _button_action(task) in _CLAIM_ACTIONS,
            "file_verification": files, "balance": state["total"],
            "pending_count": len(_scoped_pending_records(client, scoped, state)),
            "task_count": int(exclusion is None), "completed_count": int(exclusion is None and _done(task)),
            "excluded_count": int(exclusion is not None), "exclusion_reason": exclusion,
            "uploads": 0, "claims": 0}


@paced('云盘活动', kind='task')
def run_cloud(client, action="sign", dry_run=False):
    if action not in ("sign", "tasks", "all"):
        raise ActivityError("云盘查询类型不支持")
    if action == "all":
        return run_cloud_all(client, dry_run)
    state, signed = _state(client)
    if action == "tasks":
        return _run_tasks(client, state, dry_run)
    before_total = state["total"]
    signed_now = False
    device_ready = bool(getattr(client, "device_id", ""))
    if not device_ready and not signed:
        reason = "签到需要官方SDK设备档案，当前未提供"
        return CloudTaskSummary(
            "云盘只读查询：本次完成 +0；专属 AI 豆 +0；余额 %s；任务 0/0" % state["total"],
            excluded_tasks=({"id": "sign", "name": "云盘签到", "reason": reason},))
    if action == "sign" and device_ready and not dry_run and not signed:
        result = None
        uncertainty = None
        try:
            result = client.start_sign()
        except ActivityNetworkError as error:
            uncertainty = error
            progress(client, "[复查] 云盘签到响应中断，查询今日状态与到账，未重复签到")
        state, signed = _state(client)
        if not signed:
            if uncertainty:
                raise uncertainty
            raise ActivityError("云盘签到后未确认今日已签，请在App核对状态，未重复请求")
        if result is None or not result["todaySignIn"]:
            points = state["total"] - before_total if result is None else result["signInPoints"]
            if state["total"] < before_total + points:
                raise ActivityError("云盘签到AI豆尚未确认到账，请在App核对，未重复请求")
            if points:
                record_prize({"prizeName": "云盘签到专属AI豆 +%s" % points}, client.emit)
            signed_now = True
    gain = max(0, state["total"] - before_total)
    details = "%s；任务 %s/1；本次完成 +%s" % (
        "签到成功并已复查" if signed_now else "今日已签到" if signed else "今日未签到",
        int(signed), int(signed_now))
    progress(client, "[详情] 签到统计 %s 天" % state["signCount"])
    text = "%s：%s；专属 AI 豆 +%s；余额 %s" % (
        "云盘只读查询" if dry_run or not device_ready else "云盘签到",
        details, gain, state["total"])
    return CloudTaskSummary(text, failed_count=0 if dry_run or signed else 1,
                            total_count=1, completed_count=int(signed), added_count=int(signed_now))


def run_cloud_all(client, dry_run=False):
    """One cloud page entry: sign and tasks are isolated and counted once."""
    results, failures = [], []
    completed = total = added = manual = 0
    unknown_inventory_count = 0
    for action, label in (("sign", "云盘签到"), ("tasks", "云朵任务")):
        try:
            detail = run_cloud(client, action, dry_run)
            results.append(detail)
            done, count = summary_task_totals(detail)
            completed += done
            total += count
            added += getattr(detail, "added_count", sum(int(value) for value in
                              re.findall(r"本次完成\s*\+(\d+)", str(detail))))
            manual += getattr(detail, "manual_count", 0)
            unknown_inventory_count += getattr(detail, "unknown_inventory_count", 0)
            if getattr(detail, "failed_count", 0):
                failures.append((label, detail.failed_count))
            progress(client, "[页面结果] %s：%s" % (label, format_task_summary(detail)))
        except (ActivityError, ProtocolError) as error:
            failures.append((label, 1))
            if action == "sign":
                total += 1
            else:
                unknown_inventory_count += 1
            progress(client, "[页面失败] %s：%s" % (label, error))
        except Exception as error:
            failures.append((label, 1))
            if action == "sign":
                total += 1
            else:
                unknown_inventory_count += 1
            progress(client, "[页面失败] %s：响应或执行异常（%s）" % (label, type(error).__name__))
    gain = sum(float(value) for detail in results
               for value in re.findall(r"专属 AI 豆 \+(\d+(?:\.\d+)?)", str(detail)))
    excluded = sum(getattr(detail, "excluded_count", 0) for detail in results)
    parts = ["云盘签到与任务：API执行结束", "本次完成 +%s" % added,
             "专属 AI 豆 +%g" % gain]
    if failures:
        parts.append("未完成 %s 项（%s）" % (
            sum(count for _, count in failures), "、".join(label for label, _ in failures)))
    if unknown_inventory_count:
        parts.append("云朵任务清单待核实")
    parts.append("任务 %s/%s" % (completed, total))
    result = ModuleSummary("；".join(parts), task_count=total, completed_count=completed,
                           added_count=min(added, completed),
                           failed_count=sum(count for _, count in failures),
                           manual_count=manual, excluded_count=excluded,
                           unknown_inventory_count=unknown_inventory_count)
    result.excluded_tasks = tuple(row for detail in results for row in getattr(detail, "excluded_tasks", ()))
    result.raw_internal_tasks = tuple(row for detail in results for row in getattr(detail, "raw_internal_tasks", ()))
    result.internal_tasks = tuple(row for detail in results for row in getattr(detail, "internal_tasks", ()))
    return result
