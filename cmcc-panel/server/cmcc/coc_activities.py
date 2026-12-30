"""官方爱购票据桥接、豆苗任务 API、签到及阳光值领取；写请求不重放。"""

import datetime
import json
import posixpath
import re
import time
from urllib.parse import unquote, urlsplit

from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, TaskSummary, number, record_prize
from .execution import (NetworkFailure, completed_delta, progress as log_progress,
                        progress_sink, request)
from .coc_task_scope import BROWSE_TASK_IDS, can_browse
from .protocol import UA_WEB
from .pacing import paced, pause

BASE = "https://dev.coc.10086.cn/coc3"
ENTRY = BASE + "/canvas/rightsmarket-h5-canvas/online/2026dmycj?pageRecorded=true"
LAYOUT = ("https://res.coc.10086.cn/res/cdn/coc1/fixedPath/"
          "production.rightsmarket-h5-canvas.online.layout.2026dmycj.json")
LOGIN = "/gr/login/ssoRights/userLoginV2"
API = "/coc3-market-activity"
HOME = API + "/api/activity/slgCredits/getSlgCreditsHomePage"
GROWTH = API + "/api/activity/slgCredits/queryGrowthValue"
CLAIM = API + "/api/activity/slgCredits/getGrowthBubble"
TASKS = API + "/cmpp-manage/task/getGrowthTaskList"
TASK_VISIT = API + "/cmpp-manage/task/visit"
SIGN_INFO = API + "/cmpp-manage/task/getTaskSignInfo"
SIGN = API + "/cmpp-manage/task/accumulateSign"
CURRENT_LOTTERY = API + "/cmpp-manage/lottery/currentLottery"
CHANNEL = "P00000011939"


def chrome_binary():
    """Compatibility hook; the normal seed API does not require a browser."""
    return None


class CocClient:
    def __init__(self, app_token, emit=print, session=None, progress=None):
        if not isinstance(app_token, str) or not app_token.strip() or any(
                c in app_token for c in "\r\n"):
            raise ActivityError("缺少有效的 AppToken，请先在账号页刷新登录")
        self.emit = emit
        self.progress = progress_sink(emit, progress)
        self.browser_user_info = {}
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.headers = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
                        "Content-Type": "application/json;charset=UTF-8",
                        "Origin": "https://dev.coc.10086.cn", "Referer": ENTRY}
        try:
            result = self._request("POST", BASE + LOGIN, {
                "ticket": app_token, "ticketType": 11, "businessType": "RIGHTS_MARKET",
                "wxoaType": "", "m1": "", "m2": "", "s1": "", "s2": "",
                "from": "", "jsid": app_token})
            if str(result.get("code")) == "10":
                raise ActivityError("爱购登录需要在 App 完成风控验证")
            self._success(result, "code")
            data = result.get("data")
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token or any(c in token for c in "\r\n;"):
                raise ActivityError("爱购登录未返回有效活动票据")
            self.headers["phone"] = token
            self.browser_user_info = {
                "iswhite": 0, "medalType": None, "phone": token,
                "phoneMask": data.get("mobileMask"), "provinceCode": data.get("provinceCode"),
                "cityCode": data.get("cityCode"), "numberNet": data.get("numberNet"),
                "loginType": 11, "loginChannel": data.get("loginChannel"),
                "refreshToken": data.get("refreshToken")}
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.headers.pop("phone", None)
        self.browser_user_info.clear()
        self.session.close()

    def _request(self, method, url, payload=None, public=False):
        target = urlsplit(url)
        if (target.scheme != "https" or target.username or target.password
                or target.hostname != ("res.coc.10086.cn" if public else "dev.coc.10086.cn")):
            raise ActivityError("爱购请求主机不匹配，停止传递活动会话")
        headers = {"User-Agent": UA_WEB, "Accept": "application/json"} if public else self.headers
        options = {"headers": headers, "timeout": 20, "allow_redirects": False}
        if method == "POST":
            options["json"] = payload or {}
        path = target.path.removeprefix("/coc3")
        labels = {LOGIN: "爱购登录换票", HOME: "查询豆苗首页和待领奖励", GROWTH: "查询豆苗阳光值",
                  TASKS: "查询豆苗任务进度", SIGN_INFO: "查询豆苗签到状态",
                  SIGN: "执行豆苗签到", CLAIM: "领取豆苗阳光值",
                  TASK_VISIT: "登记豆苗客户端浏览任务",
                  API + "/cmpp-manage/task/insertSignRecord": "提交福利官浏览打卡",
                  CURRENT_LOTTERY: "查询幸运三日签抽奖资格",
                  API + "/cmpp-manage/lottery/draw": "执行幸运三日签单次抽奖",
                  API + "/arrange/getProByActId": "查询爱购日秒杀场次",
                  API + "/arrange/seckill": "执行爱购日单次秒杀"}
        read_only = public or path in (LOGIN, HOME, GROWTH, TASKS, SIGN_INFO, CURRENT_LOTTERY)
        if method == "GET" and not any(part in target.path.lower() for part in
                ("/draw", "/redeem", "/finish", "/claim", "/accumulatesign", "/placeorder")):
            read_only = True
        stage = labels.get(path, "查询爱购活动状态" if read_only else "提交爱购活动操作")
        try:
            response = request(self.session, method, url, stage=stage, emit=self.progress,
                               read_only=read_only, business_write=not read_only and path != LOGIN, **options)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("爱购接口 HTTP %s，请核对登录状态" % response.status_code)
        try:
            result = response.json()
        except Exception:
            raise ActivityError("爱购返回非 JSON，登录或活动协议可能已变化") from None
        if not isinstance(result, dict):
            raise ActivityError("爱购响应必须为 JSON 对象")
        return result

    @staticmethod
    def _success(result, field):
        code = result.get(field)
        if isinstance(code, bool) or str(code) != "0":
            safe = str(code) if re.fullmatch(r"-?\d{1,8}", str(code)) else "未知"
            raise ActivityError("爱购请求未成功（%s=%s），请核对活动资格或刷新 App 登录" % (field, safe))

    def call(self, path, payload):
        if path not in (HOME, GROWTH, CLAIM, TASKS, TASK_VISIT, SIGN_INFO, SIGN):
            raise ActivityError("未核实的爱购接口路径")
        result = self._request("POST", BASE + path, payload)
        self._success(result, "resultCode")
        return result

    def data(self, path, payload):
        value = self.call(path, payload).get("data")
        if not isinstance(value, dict):
            raise ActivityError("爱购活动 data 格式不正确")
        return value

    def layout(self):
        return self._request("GET", LAYOUT, public=True)

    def visit(self, url):
        target = urlsplit(url)
        path = posixpath.normpath(unquote(target.path))
        if (target.scheme != "https" or target.username or target.password
                or target.hostname not in ("dev.coc.10086.cn", "h.app.coc.10086.cn")):
            raise ActivityError("该豆苗任务需要在 App 打开真实业务页面")
        if "/api/" in path or "/coc3-market-" in path or "/gr/login/" in path:
            raise ActivityError("豆苗浏览地址是活动接口，停止作为页面访问或重试")
        # Browsing another official host must not receive the independent phone token.
        headers = self.headers if target.hostname == "dev.coc.10086.cn" else {"User-Agent": UA_WEB}
        try:
            response = request(self.session, "GET", url, stage="打开豆苗浏览任务页面",
                               emit=self.progress, read_only=True, headers=headers,
                               timeout=20, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("豆苗任务页面未成功打开")


def reported_prize_name(data):
    """Use an actual, displayable prize field from a successful response."""
    if not isinstance(data, dict):
        return None
    for field in ("prizeName", "awardName"):
        name = data.get(field)
        if isinstance(name, str) and name.strip() and not any(c in name for c in "\r\n"):
            return name.strip()
    return None


def positive_id(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9]\d*", str(value)):
        raise ActivityError("爱购活动、任务或奖励 ID 格式不正确")
    return int(value)


def flag(value, label):
    if type(value) not in (bool, int) or value not in (0, 1):
        raise ActivityError(label + "格式不正确")
    return bool(value)


def seed_config(client):
    rows = client.layout().get("instanceList")
    if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
        raise ActivityError("豆苗官方页面配置格式不正确")
    matches = [item["instance"] for row in rows for item in row
               if isinstance(item, dict) and isinstance(item.get("instance"), dict)
               and item["instance"].get("moduleId") == "Rights-GetRightBeanAreaComp"]
    if len(matches) != 1:
        raise ActivityError("豆苗官方页面缺少唯一的签到活动组件")
    try:
        spec = json.loads(matches[0]["specify"])
        activity, task = spec["activities"], spec["taskList"]
        if len(activity) != 1 or len(task) != 1:
            raise ValueError()
        start = datetime.datetime.fromisoformat(activity[0]["startTime"].replace("Z", "+00:00"))
        end = datetime.datetime.fromisoformat(activity[0]["endTime"].replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError()
        active = start <= datetime.datetime.now(datetime.timezone.utc) < end
        return positive_id(activity[0]["id"]), positive_id(task[0]["id"]), active
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ActivityError("豆苗官方活动配置字段不完整或格式不正确") from None


def seed_home(client, activity_id):
    state = client.data(HOME, {"activityId": activity_id})
    if positive_id(state.get("activityId")) != activity_id:
        raise ActivityError("豆苗首页活动 ID 与官方页面不匹配")
    status = state.get("status")
    if isinstance(status, bool) or status not in (1, 2):
        raise ActivityError("豆苗参与状态未知，停止操作")
    task_list = positive_id(state.get("slgTaskListId"))
    rows = state.get("unreceivedCreditsVOList")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("豆苗待领阳光值列表格式不正确")
    records = [positive_id(row.get("recordId")) for row in rows]
    if len(set(records)) != len(records):
        raise ActivityError("豆苗待领奖励 ID 重复，停止操作")
    return status, task_list, records


def seed_sign_state(client, task_id):
    data = client.data(SIGN_INFO, {"taskId": task_id, "needQyCredits": 1, "needLimit": 0})
    done = flag(data.get("signToday"), "豆苗今日签到状态")
    limited = flag(data.get("limitCount"), "豆苗签到限次状态")
    count = number(data.get("accumulateCount"), "豆苗累计签到次数")
    skus = data.get("skuList")
    if not count.is_integer() or not isinstance(skus, list) or any(not isinstance(sku, dict) for sku in skus):
        raise ActivityError("豆苗签到奖励状态格式不正确")
    current = skus[int(count)] if count < len(skus) else None
    available = current is not None and flag(current.get("hasRemainCount"), "豆苗当前签到奖励库存状态")
    return done, limited, available


def seed_tasks(client, task_list_id, scoped_ids=None):
    tasks = client.call(TASKS, {"taskListId": task_list_id}).get("data")
    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
        raise ActivityError("豆苗任务列表格式不正确")
    if scoped_ids is not None:
        tasks = [task for task in tasks if task.get("taskId") in scoped_ids and can_browse(task)]
    ids = []
    for task in tasks:
        ids.append(positive_id(task.get("taskId")))
        flag(task.get("isFinish"), "豆苗任务完成状态")
        flag(task.get("needShow"), "豆苗任务展示状态")
    if len(set(ids)) != len(ids):
        raise ActivityError("豆苗任务 ID 重复")
    return tasks


def seed_task_exclusion(task):
    """Keep confirmed work and tasks that the current API can execute."""
    kind = task.get("taskType")
    if kind == 6:
        return "实际邀请好友助力"
    if kind == 2:
        return "需要向外部联系人分享"
    if kind == 5:
        return "需要微信或微博等外部 App 的真实关注授权"
    if kind in (3, 15, 16):
        return "需要实际订购、支付或消费订单"
    if task.get("taskId") == 3103 and task.get("taskType") == 4:
        return "福利社确认页已实证要求短信验证码"
    if not task.get("isFinish"):
        if not task.get("needShow"):
            return "当前任务未开放可执行入口"
        if not seed_browse_supported(task):
            return "当前任务没有已接通的执行 API"
    return None


def seed_uncompleted_reason(task, binary=None):
    if not task["needShow"]:
        return "已提交任务尚未在服务端确认完成"
    if seed_browse_supported(task):
        return "官方浏览 API 执行后服务端未确认完成；未重复提交"
    return {1: "当前浏览目的页或完成协议尚未核实", 2: "需要真实分享回执；未发送给外部联系人",
            3: "需要真实订购、金额授权及订单复查", 4: "真实权益资格、领取和订单复查尚未完成",
            5: "需要真实外部关注授权及关注回执", 6: "真实助力业务尚未完成",
            15: "需要真实AI豆订单及成本授权", 16: "实际消费门槛和有效订单尚未满足"}.get(
                task.get("taskType"), "当前业务协议尚未核实")


def seed_browse_supported(task):
    """The current TaskItem posts task/visit for every free canvas browse row."""
    return can_browse(task)


def complete_seed_browse(client, task):
    if not seed_browse_supported(task) or task.get("isFinish") not in (0, False):
        raise ActivityError("豆苗浏览 API 的任务类型、目的页或待完成状态未核实")
    target = urlsplit(task["unfinishRedirectUrl"])
    from urllib.parse import parse_qs
    channels = parse_qs(target.query, max_num_fields=80).get("channelCode", [])
    if len(channels) > 1 or channels and not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", channels[0]):
        raise ActivityError("豆苗浏览任务的官方渠道格式不正确")
    payload = {"channelCode": channels[0] if channels else CHANNEL,
               "visitUrl": "2026dmycj", "taskId": positive_id(task["taskId"])}
    log_progress(client, "[步骤] 调用豆苗官方浏览任务 API：任务%s" % task["taskId"])
    client.call(TASK_VISIT, payload)


def _await_seed_task(client, task_list_id, task_id, browser=None, attempts=8):
    """A visit is attempted once; asynchronous task updates are read repeatedly."""
    tasks = []
    for attempt in range(attempts):
        tasks = seed_tasks(client, task_list_id)
        current = next((row for row in tasks if row["taskId"] == task_id), None)
        if current and current["isFinish"]:
            return tasks
        if attempt + 1 < attempts:
            log_progress(client, "[复查] 等待豆苗浏览任务%s同步，未重复点击" % task_id)
            time.sleep(2)
    return tasks


def _await_seed_growth(client, activity_id, before, attempts=8):
    """A removed bubble alone is not evidence that its sunlight was credited."""
    value = before
    for attempt in range(attempts):
        value = number(client.data(GROWTH, {"activityId": activity_id}).get("growthValue"), "领取后阳光值余额")
        if value > before:
            return value
        if attempt + 1 < attempts:
            log_progress(client, "[复查] 等待豆苗阳光值到账，未重复领取")
            time.sleep(1)
    raise ActivityError("豆苗奖励记录已领取，但阳光值到账未在限时内确认，未重复领取")


@paced('AI豆苗养成记', kind='task')
def run_seed(client, dry_run=False, browser_factory=None):
    def unavailable_result(reason):
        result = TaskSummary("AI豆苗养成记：当前无可执行任务")
        result.task_count = result.completed_count = result.added_count = result.excluded_count = 0
        result.internal_tasks = result.raw_internal_tasks = result.excluded_tasks = []
        result.unavailable = result.skip_metrics = True
        result.unavailable_reason = reason
        result.skipped_count = 1
        return result

    activity_id, sign_id, active = seed_config(client)
    if not active:
        return unavailable_result("活动尚未开始或已结束")
    status, task_list_id, records = seed_home(client, activity_id)
    if status == 2:
        return unavailable_result("暂不符合活动参与条件")
    before_growth = number(client.data(GROWTH, {"activityId": activity_id}).get("growthValue"), "阳光值余额")
    before_tasks = seed_tasks(client, task_list_id)
    tasks = before_tasks
    failures = []
    attempted_ids = set()
    done, limited, available = seed_sign_state(client, sign_id)
    signed_now = False
    sign_summary = "今日已签到" if done else "今日未签到"
    if not done and not limited and available and not dry_run:
        pause("执行豆苗普通签到", emit=client.progress)
        uncertainty = None
        try:
            client.call(SIGN, {"taskId": sign_id, "channelCode": CHANNEL, "needLimit": 0})
        except ActivityNetworkError as error:
            uncertainty = error
            log_progress(client, "[复查] 豆苗签到响应中断，查询今日状态，未重复签到")
        done, _, _ = seed_sign_state(client, sign_id)
        if not done:
            if uncertainty:
                raise uncertainty
            raise ActivityError("豆苗签到后未确认今日已签，停止后续领取，请在 App 核对")
        signed_now = True
        sign_summary = "签到成功并已复查"
        status, _, records = seed_home(client, activity_id)
        if status != 1:
            raise ActivityError("豆苗签到后参与状态变化，停止领取")
    elif not done:
        log_progress(client, "[详情] 本次未签到：只读、限次或奖励无库存")
        if limited or not available:
            sign_summary = "豆苗活动查询完成"
    pending = [task for task in tasks if task["needShow"] and not task["isFinish"]
               and seed_task_exclusion(task) is None and seed_browse_supported(task)]
    if pending and not dry_run:
        for task in pending:
            pause("执行下一项豆苗任务API", emit=client.progress)
            tasks = seed_tasks(client, task_list_id)
            current = next((row for row in tasks if row["taskId"] == task["taskId"]), None)
            if not current or current["isFinish"] or not current["needShow"]:
                continue
            if seed_task_exclusion(current) is not None:
                continue
            uncertainty = None
            attempted_ids.add(task["taskId"])
            try:
                complete_seed_browse(client, current)
            except ActivityError as error:
                uncertainty = error
                log_progress(client, "[复查] 豆苗浏览 API 响应异常，核对任务%s，未重复提交" % task["taskId"])
            tasks = _await_seed_task(client, task_list_id, task["taskId"])
            confirmed = next((row for row in tasks if row["taskId"] == task["taskId"]), None)
            if not confirmed or not confirmed["isFinish"]:
                reason = str(uncertainty) if uncertainty else "浏览 API 执行后服务端尚未确认完成"
                failures.append("任务%s：%s" % (task["taskId"], reason))
                log_progress(client, "[任务失败] " + failures[-1])
            else:
                log_progress(client, "[确认] 豆苗任务%s已由服务端确认完成" % task["taskId"])
        status, _, records = seed_home(client, activity_id)
        if status != 1:
            raise ActivityError("豆苗浏览后参与状态变化，停止领取")
    claimed = 0
    current_growth = before_growth
    if not dry_run:
        for record_id in records:
            pause("领取下一项豆苗阳光值", emit=client.progress)
            uncertainty = None
            try:
                client.call(CLAIM, {"activityId": activity_id, "creditsRecordId": record_id,
                                   "referer": "2026dmycj", "channelNo": CHANNEL})
            except ActivityNetworkError as error:
                uncertainty = error
                log_progress(client, "[复查] 阳光值领取响应中断，查询奖励记录，未重复领取")
            status, _, remaining = seed_home(client, activity_id)
            if status != 1 or record_id in remaining:
                if uncertainty:
                    raise uncertainty
                raise ActivityError("豆苗领取后奖励状态未确认，停止操作，请在 App 核对，未重复领取")
            after_growth = _await_seed_growth(client, activity_id, current_growth)
            claimed += 1
            gain = max(0, after_growth - current_growth)
            current_growth = after_growth
            log_progress(client, "[确认] 阳光值领取已确认，到账 +%g" % gain)
            if gain:
                record_prize({"prizeName": "AI豆苗阳光值 +%g（领取已确认）" % gain}, client.emit)
    after = number(client.data(GROWTH, {"activityId": activity_id}).get("growthValue"), "执行后阳光值余额")
    tasks = seed_tasks(client, task_list_id)
    # A known task disappearing is not proof of ineligibility or completion.
    # Keep missing records unresolved instead of shrinking the denominator.
    current_ids = {task["taskId"] for task in tasks}
    missing_ids = {task["taskId"] for task in before_tasks
                   if seed_task_exclusion(task) is None and task["taskId"] not in current_ids}
    tasks += [{**task, "isFinish": 0, "_recheck_missing": True} for task in before_tasks
              if task["taskId"] in missing_ids]
    protected_ids = attempted_ids | missing_ids
    exclusion = lambda task: None if task["taskId"] in protected_ids else seed_task_exclusion(task)
    included = lambda task: exclusion(task) is None
    completed = sum(bool(task["isFinish"]) for task in tasks if included(task))
    total = sum(included(task) for task in tasks)
    added = completed_delta(before_tasks, tasks, lambda task: bool(task["isFinish"]), visible=included)
    remaining = [task for task in tasks if included(task) and not task["isFinish"]]
    internal = [{"taskId": task["taskId"], "name": task.get("taskMainTitle") or task.get("taskName") or "",
                 "taskType": task.get("taskType"), "isFinish": task["isFinish"], "needShow": task["needShow"],
                 "excluded_reason": exclusion(task),
                 "uncompleted_reason": ("任务未在最新服务端清单中核实" if task.get("_recheck_missing") else
                                         seed_uncompleted_reason(task))
                 if not task["isFinish"] and included(task) else None}
                for task in tasks]
    for task in internal:
        if task["uncompleted_reason"]:
            log_progress(client, "[未完成] 豆苗任务%s：%s" % (task["taskId"], task["uncompleted_reason"]))
    task_detail = "任务 %s/%s；本次完成 +%s；本次签到 +%s" % (completed, total, added, int(signed_now))
    if remaining:
        task_detail += "；未完成 %s 项" % len(remaining)
    log_progress(client, "[结果] %s；阳光值 %g；领取奖励 %s 项" % (sign_summary, after, claimed))
    if dry_run:
        text = "只读：%s；阳光值 %g；%s；待领奖励 %s 项" % (sign_summary, after, task_detail, len(records))
    else:
        text = "%s；阳光值 +%g；余额 %g；%s；领取奖励 %s 项" % (
            sign_summary, max(0, after - before_growth), after, task_detail, claimed)
        if failures:
            text += "；失败 %s 项（%s）" % (len(failures), "；".join(failures))
    result = TaskSummary(text, failed_count=0 if dry_run else max(len(failures), len(remaining)))
    result.task_count, result.completed_count = total, completed
    result.internal_tasks = [task for task in internal if not task["excluded_reason"]]
    result.added_count, result.excluded_count = added, len(tasks) - total
    result.raw_internal_tasks = internal
    result.excluded_tasks = [task for task in internal if task["excluded_reason"]]
    return result
