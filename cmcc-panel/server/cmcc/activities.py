"""Verified QWHD calls with progress, bounded read retries and checked writes."""

import datetime
import hashlib
import json
import math
import posixpath
import re
import time
import urllib.parse

from curl_cffi import requests

from .protocol import BASE, DEFAULT_ACT_URL, ProtocolError, UA_WEB
from .execution import (NetworkFailure, completed_delta, progress as log_progress,
                        progress_sink, request, tasks_summary)
from .pacing import browse_wait, paced, pause

MARK = "/qwhdhub/api/mark/mark31/"
TASK = "/qwhdhub/api/mark/task/"
OPEN_TASK_ENTRY = (BASE + "/hlwyxhdhub/act-wedrecharge/1024101716"
                   "?pageId=1849008675699650560&channelId=P00000093619")
TIERS = (("5元话费券", 5), ("2元话费券", 2),
         ("1.5元话费券", 1.5), ("1元话费券", 1))
CN_TZ = datetime.timezone(datetime.timedelta(hours=8))
NO_PRIZE = ("PRIZE_NO_CONFIG", "PRIZE_NO_STOCK", "NOT_WON", "NO_MATCHED_PRIZE")
# The official task button uses taskInfo -> finishTask -> openUrl for category 8.
# These are page-entry tasks; the destination's purchases/games are separate.
CLICK_TASK_PAGES = {
    "5751": ("wx.10086.cn", "/qwhdhub/diy-client/1126095600"),
    "4464": ("dev.coc.10086.cn", "/coc3/canvas/rightsmarket-h5-canvas/online/zzcj"),
    "5475": ("dev.coc.10086.cn", "/coc/web6/ageFeedbackV2/"),
    "5611": ("wx.10086.cn", "/qwhdhub/diy-client/1126082530"),
    "5685": ("dev.coc.10086.cn", "/coc3/canvas/rightsmarket-h5-canvas/online/bpzq"),
    "5707": ("wx.10086.cn", "/qwhdhub/diy-client/1126036587"),
}
TOKEN_TASK_PAGES = {"5579": ("wx.10086.cn", "/hlwyxhdhub/act-wedrecharge/index.html")}


class ActivityError(RuntimeError):
    """Safe diagnostic: never includes upstream bodies or credentials."""


class TaskUnavailable(ActivityError):
    """A validated task has no executable flow or prerequisite for this run."""


class ActivityNetworkError(ActivityError):
    """Transport error that a write caller can resolve through a state query."""

    def __init__(self, failure):
        suffix = "；写操作结果待确认，未重复提交" if failure.business_write else ""
        super().__init__("%s请求失败：%s%s" % (failure.stage, failure.reason, suffix))
        self.read_only = failure.read_only


class TaskSummary(str):
    """Keep partial task failures visible to the CLI and aggregate runner."""

    def __new__(cls, text, failed_count=0, manual_count=0):
        result = super().__new__(cls, text)
        result.failed_count = failed_count
        result.manual_count = manual_count
        return result


def request_info(path):
    clean = urllib.parse.urlsplit(path).path
    reads = {
        MARK + "markstatus": "查询每日签到状态",
        "/qwhdhub/api/mark/groupmark/status": "查询组队签到进度",
        TASK + "taskList": "查询 AI 豆任务列表",
        TASK + "taskInfo": "查询任务详情",
        TASK + "getCardTaskList": "查询补签卡任务和余额",
        "/qwhdhub/api/mark/user/info": "核验合作任务当前账号渠道",
        TASK + "getExchangeList": "查询 AI 豆余额和话费券",
        TASK + "checkStock": "查询话费券实时库存",
        "/qwhdhub/user/getYDRZToken": "查询当前活动的一点登录授权",
        "/qwhdhub/user/info": "核验当前活动登录账号",
        MARK + "myTaskInfo": "查询连签和累计签到任务资格",
        "/qwhdhub/account/query": "查询评价币余额",
        "/qwhdhub/activity/info": "查询评价活动奖品",
        "/qwhdhub/activity/components": "查询活动组件配置",
        "/qwhdhub/task/list": "查询周末转盘任务进度",
        "/qwhdhub/lottery/remain": "查询周末转盘剩余机会",
        "/qwhdhub/lottery/queryWinRecord": "查询周末转盘实际奖品记录",
        "/qwhdhub/assess/markStatus": "查询评价状态",
        "/qwhdhub/assess/prizeStatus": "查询评价兑换资格",
        "/qwhdhub/api/diySaturdayGame/getClockInStatus": "查询游戏中心签到",
        "/qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus": "查询视频日签到",
        "/hlwyxhdhub/api/wedrecharge/queryActivityInfo": "查询周三充值日活动",
        "/hlwyxhdhub/api/wedrecharge/querySignActInfo": "查询周三打卡进度",
        "/hlwyxhdhub/api/wedrecharge/getInviteCode": "查询周三打卡邀请口令",
        "/hlwyxhdhub/api/open/_pub/task/getOneTaskInfo": "查询开放平台任务",
        "/qwhdhub/api/open/_pub/task/getOneTaskInfo": "查询活动页面倒计时任务",
        "/qwhdhub/api/diyLxWelfareOfficer/diyQueryClockInRecordList": "查询福利官每周有效打卡记录",
        "/qwhdhub/api/diyLxWelfareOfficer/diyQueryAllPrize": "查询福利官奖励档位",
        "/qwhdhub/api/diyLxWelfareOfficer/diyQueryPrizeList": "查询福利官实际中奖记录",
    }
    if clean in reads:
        return reads[clean], True
    read_prefixes = {
        "/qwhdhub/diyActivity/info/": "查询活动配置",
        "/qwhdhub/diyTask/list/": "查询活动任务进度",
        "/qwhdhub/diyLottery/period/remain/": "查询抽奖机会",
        "/qwhdhub/api/mark/markSeckill/sysTime": "查询秒杀服务器时间",
        "/qwhdhub/api/mark/markSeckill/secConfig": "查询秒杀场次",
        "/qwhdhub/api/mark/markSeckill/todayMarkStatus": "查询秒杀签到资格",
    }
    for prefix, label in read_prefixes.items():
        if clean.startswith(prefix):
            return label, True
    writes = {
        "/hlwyxhdhub/api/open/_pub/task/openFinish": "提交省任务浏览完成",
        "/qwhdhub/api/open/_pub/task/openFinish": "提交活动页面倒计时完成",
        "/qwhdhub/api/mark/_pub/task/openFinish": "按当前票据完成 AI 豆任务",
        "/qwhdhub/api/diyLxWelfareOfficer/diyLotterySafely": "领取已达标福利官奖励",
        "/qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn": "提交福利官今日有效浏览打卡",
        MARK + "domark": "执行每日签到",
        "/qwhdhub/api/mark/groupmark/joingroup": "加入签到团队",
        "/qwhdhub/api/mark/groupmark/award": "领取组队话费券",
        TASK + "finishTask": "提交任务完成",
        TASK + "getTaskAward": "领取任务 AI 豆",
        TASK + "exchange": "兑换话费券",
        "/qwhdhub/assess/redeem": "兑换评价话费券",
        "/qwhdhub/task/receive": "领取周末转盘任务奖励",
        "/qwhdhub/lottery/lotterySafely": "执行单次周末转盘抽奖",
        "/qwhdhub/api/diySaturdayGame/clockIn": "执行游戏中心签到",
        "/qwhdhub/api/diyVideoDayRedesign/sign/doSign": "执行视频日签到",
        "/hlwyxhdhub/api/wedrecharge/signFinishTask": "执行周三打卡",
        "/hlwyxhdhub/api/wedrecharge/receiveSign": "领取周三打卡奖励",
    }
    if clean in writes:
        return writes[clean], False
    if clean.startswith(MARK + "taskAward/"):
        return "领取累计或连签奖励", False
    if clean.startswith("/qwhdhub/diyTask/finish/"):
        return "提交活动任务完成", False
    if clean.startswith("/qwhdhub/diyTask/finishBrowse/"):
        return "提交官方活动浏览完成", False
    if clean.startswith("/qwhdhub/diyLottery/lotterySafely/"):
        return "执行单次抽奖", False
    if clean.endswith(("/queryLxWord", "/queryHisWinRecord")):
        return "查询灵犀口令或奖励记录", True
    return "执行活动接口", False


def today_cn():
    return datetime.datetime.now(CN_TZ).strftime("%Y%m%d")


def number(value, label):
    try:
        result = float(value)
        if isinstance(value, bool) or not math.isfinite(result) or result < 0:
            raise ValueError()
        return result
    except (ValueError, TypeError, OverflowError):
        raise ActivityError(label + "格式不正确") from None


def identifier(value):
    value = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ActivityError("活动任务/奖品 ID 格式不正确")
    return value


class ActivityClient:
    def __init__(self, session_token, emit=print, session=None, referer=DEFAULT_ACT_URL, hub="qwhdhub", progress=None):
        if not isinstance(session_token, str) or not session_token.strip():
            raise ActivityError("缺少活动会话，请在账号页换票")
        if any(ch in session_token for ch in "\r\n;"):
            raise ActivityError("活动会话格式不正确")
        if hub not in ("qwhdhub", "hlwyxhdhub"):
            raise ActivityError("活动会话类型不支持")
        self.prefix = "/" + hub + "/"
        self.success_code = "SUCCESS" if hub == "qwhdhub" else "0"
        cookie_name = "QWHD_SESSION_TOKEN" if hub == "qwhdhub" else "HLWHD_SESSION_TOKEN"
        self.emit = emit
        self.progress = progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.headers = {
            "User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": BASE, "Referer": referer,
            "Cookie": cookie_name + "=" + session_token,
            "X-Requested-With": "XMLHttpRequest",
        }
        if hub == "hlwyxhdhub":
            self.headers["login-check"] = "1"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.session.close()

    def call(self, path, payload=None, method="POST", allowed_statuses=(), allowed_codes=()):
        if not path.startswith(self.prefix) or ".." in path or "#" in path:
            raise ActivityError("活动接口路径不正确")
        options = {"headers": self.headers, "timeout": 20, "allow_redirects": False}
        if method == "POST":
            options["json"] = {} if payload is None else payload
        elif method == "GET":
            if payload is not None:
                options["params"] = payload
        else:
            raise ActivityError("活动请求方法不支持")
        stage, read_only = request_info(path)
        try:
            response = request(self.session, method, BASE + path, stage=stage,
                               emit=self.progress, read_only=read_only, **options)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        headers_dict = getattr(response, "headers", None) or {}
        loc = headers_dict.get("Location") or headers_dict.get("location") or ""
        if read_only and response.status_code in (301, 302, 303, 307, 308) and "channelNonsupport" in loc:
            if "qwhd_center_router" not in self.headers.get("Cookie", ""):
                self.headers["Cookie"] = self.headers["Cookie"] + "; qwhd_center_router=hua"
                options["headers"] = self.headers
                self.progress("[步骤] 更新活动路由后重新查询")
                try:
                    response = request(self.session, method, BASE + path, stage=stage,
                                       emit=self.progress, read_only=read_only, **options)
                except NetworkFailure as failure:
                    raise ActivityNetworkError(failure) from None
        if response.status_code in (301, 302, 303, 307, 308, 401, 403):
            raise ActivityError("活动会话已失效或无权限，请在账号页换票")
        if response.status_code != 200:
            raise ActivityError("活动接口 HTTP %s" % response.status_code)
        try:
            result = response.json()
        except Exception:
            raise ActivityError("活动返回非 JSON（登录页或网关异常），请换票后再试") from None
        if not isinstance(result, dict):
            raise ActivityError("活动响应必须为 JSON 对象")
        # The open-task widget uses SUCCESS even inside the HLW hub.  Other
        # activities retain their own success code; accepting every code masks
        # unrelated or changed response schemas.
        expected_code = "SUCCESS" if path.startswith("/hlwyxhdhub/api/open/_pub/task/") else self.success_code
        if (result.get("code") not in allowed_codes and result.get("status") not in allowed_statuses
                and (str(result.get("code")) != expected_code
                     or result.get("status") in NO_PRIZE)):
            code = str(result.get("code") or "UNKNOWN")
            status = str(result.get("status") or "UNKNOWN")
            safe = lambda text: text if re.fullmatch(r"[A-Z0-9_]{1,64}", text) else "UNKNOWN"
            raise ActivityError("活动未成功（code=%s，status=%s），请核对活动资格或换票" %
                                (safe(code), safe(status)))
        return result

    def data(self, path, payload=None, method="POST"):
        data = self.call(path, payload, method).get("data")
        if not isinstance(data, dict):
            raise ActivityError("活动 data 必须为对象，协议可能已变化")
        return data

    def visit(self, url):
        target = urllib.parse.urlsplit(url)
        path = posixpath.normpath(urllib.parse.unquote(target.path))
        if (target.scheme != "https" or target.netloc != "wx.10086.cn"
                or target.username or target.password):
            raise ActivityError("浏览任务仅支持已核实的同源活动页面")
        if (path.startswith(("/qwhdhub/", "/hlwyxhdhub/"))
                and not path.startswith(self.prefix)):
            raise ActivityError("浏览任务的活动会话类型不匹配")
        if (path.startswith(("/qwhdhub/api/", "/hlwyxhdhub/api/", "/qwhdhub/diyTask/",
                                    "/qwhdhub/diyLottery/"))
                or path == "/qwhdhub/assess/redeem"):
            raise ActivityError("浏览地址是活动接口，停止作为页面访问或重试")
        try:
            response = request(self.session, "GET", url, stage="打开浏览任务页面",
                               emit=self.progress, read_only=True, headers=self.headers,
                               timeout=20, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("浏览页面未成功打开，停止完成上报")

    def visit_official_page(self, url):
        """Read the official native H5 page without exporting the QWHD cookie."""
        target = urllib.parse.urlsplit(url)
        if target.netloc == "wx.10086.cn":
            return self.visit(url)
        path = posixpath.normpath(urllib.parse.unquote(target.path))
        verified_click_page = (target.netloc, path) in set(CLICK_TASK_PAGES.values())
        if (target.scheme != "https"
                or not (target.netloc == "h.app.coc.10086.cn" or verified_click_page)
                or target.username or target.password or "/api/" in path):
            raise ActivityError("该任务页面尚无已核实的客户端浏览流程")
        try:
            response = request(self.session, "GET", url, stage="打开原生 H5 浏览页面",
                               emit=self.progress, read_only=True,
                               headers={"User-Agent": self.headers["User-Agent"], "Accept": "text/html"},
                               timeout=20, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("原生 H5 浏览页面未成功打开，停止完成上报")


def record_prize(data, emit):
    if not isinstance(data, dict):
        raise ActivityError("奖励响应格式不正确")
    name = data.get("prizeName") or data.get("name")
    if not isinstance(name, str) or not name.strip() or "\n" in name or "\r" in name:
        raise ActivityError("成功响应缺少有效奖品名称")
    amount = number(data.get("prizeValue"), "话费金额") if data.get("prizeCategory") == "FEE" else 0
    emit("[[PRIZE]] " + json.dumps({"title": name, "amount": amount}, ensure_ascii=False))


def mark_state(client, today):
    data = client.data(MARK + "markstatus")
    rows = data.get("markstatus")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("签到状态列表格式不正确")
    row = next((row for row in rows if str(row.get("date")) == today), None)
    if row is None or str(row.get("status")) not in ("0", "1", "2"):
        raise ActivityError("签到响应缺少今日状态，活动可能已下线或协议已变化")
    is_signed = str(row.get("status")) in ("1", "2")
    if "isMark" in row:
        is_signed = str(row["isMark"]) in ("1", "true", "True")
    elif "isSign" in row:
        is_signed = str(row["isSign"]) in ("1", "true", "True")
    return data, is_signed


@paced('每日签到', kind='task')
def sign(client, dry_run=False, claim=True, force=False):
    today = today_cn()
    state, signed = mark_state(client, today)
    originally_signed = signed
    sign_rewards = 0
    rows = state.get("markstatus") or []
    days = sum(1 for r in rows if str(r.get("status")) in ("1", "2") or str(r.get("isMark")) in ("1", "true"))
    days_before = days
    day_str = f"（累计 {days} 天）" if days > 0 else ""
    summary = f"今日已签到 +1 天{day_str}" if signed else f"今日未签到{day_str}"
    if (not signed or force) and not dry_run:
        result = None
        uncertainty = None
        try:
            result = client.call(MARK + "domark", {"date": today},
                                 allowed_statuses=("HAVE_MARKED", "PRIZE_NO_CONFIG", "PRIZE_NO_STOCK", "ALREADY_SIGNED", "0000"))
        except ActivityNetworkError as error:
            uncertainty = error
            log_progress(client, "[复查] 签到响应中断，查询今日状态，未重复签到")
        state, signed = mark_state(client, today)
        if not signed:
            if uncertainty:
                raise uncertainty
            raise ActivityError("签到请求后未查到今日已签，停止领奖，请核对状态")
        rows = state.get("markstatus") or []
        days = sum(1 for r in rows if str(r.get("status")) in ("1", "2") or str(r.get("isMark")) in ("1", "true"))
        day_str = (f"（累计 {days_before}→{days} 天）" if days != days_before
                   else f"（累计 {days} 天）" if days > 0 else "")
        summary = f"签到成功并已复查 +1 天{day_str}"
        if result is None:
            log_progress(client, "[确认] 今日签到已完成；响应未返回奖励明细，未推测奖品")
        elif result.get("status") in ("HAVE_MARKED", "ALREADY_SIGNED"):
            summary = f"今日已签到（服务端确认） +1 天{day_str}"
        else:
            detail = result.get("data")
            if not isinstance(detail, dict):
                raise ActivityError("签到成功响应的 data 格式不正确")
            prize = detail.get("markPrize")
            if result.get("status") in NO_PRIZE:
                prize = None
            if prize:
                record_prize(prize, client.emit)
                sign_rewards += 1
    chances = state.get("taskAwardChance")
    if claim and not isinstance(chances, list):
        raise ActivityError("可领取奖励列表格式不正确")
    ids = []
    if claim:
        for row in chances:
            if not isinstance(row, dict):
                raise ActivityError("可领取奖励条目格式不正确")
            tid = identifier(row.get("id"))
            if tid not in ids:
                ids.append(tid)
    if dry_run:
        result = TaskSummary("只读检查：%s，可领奖励 %s 项；任务 %s/1；本次完成 +0" %
                             (summary, len(ids), int(signed)))
        result.task_count, result.completed_count, result.added_count = 1, int(signed), 0
        return result
    claimed = 0
    for tid in ids:
        pause("领取下一项累计签到奖励", emit=client.progress)
        # Recheck before every write; another run may already have claimed it.
        latest, _ = mark_state(client, today)
        current = latest.get("taskAwardChance")
        if not isinstance(current, list):
            raise ActivityError("可领取奖励列表格式不正确")
        if not any(isinstance(row, dict) and str(row.get("id")) == tid for row in current):
            continue
        try:
            result = client.call(MARK + "taskAward/" + tid)
        except ActivityNetworkError as error:
            log_progress(client, "[复查] 累计奖励响应中断，查询待领奖记录，未重复领取")
            latest, _ = mark_state(client, today)
            current = latest.get("taskAwardChance")
            if not isinstance(current, list) or any(str(row.get("id")) == tid for row in current):
                raise error
            claimed += 1
            log_progress(client, "[确认] 累计奖励领取状态已更新；奖品明细请查看活动记录")
            continue
        if result.get("status") in NO_PRIZE:
            raise ActivityError("累计/连签奖励未发放（%s），请稍后在 App 核对" % result["status"])
        data = result.get("data")
        record_prize(data, client.emit)
        claimed += 1
    log_progress(client, "[结果] 累计/连签奖励领取 %s 项" % claimed)
    result = TaskSummary("%s；任务 %s/1；本次完成 +%s；奖励 +%s 项" % (
        summary, int(signed), int(signed and not originally_signed), claimed + sign_rewards))
    result.task_count, result.completed_count = 1, int(signed)
    result.added_count, result.claimed_count = int(signed and not originally_signed), claimed + sign_rewards
    return result


def exchange_state(client):
    data = client.data(TASK + "getExchangeList", {"channel": "app"})
    balance = number(data.get("currentFee"), "AI 豆余额")
    prizes = data.get("prizes")
    if not isinstance(prizes, list) or any(not isinstance(row, dict) for row in prizes):
        raise ActivityError("兑换商品列表格式不正确")
    stocks = data.get("prizeStocks")
    if stocks is not None:
        if not isinstance(stocks, list) or any(not isinstance(row, dict) for row in stocks):
            raise ActivityError("实时商品库存列表格式不正确")
        stock_map = {str(row.get("id")): row.get("stock") for row in stocks}
        prizes = [dict(row, stock=stock_map.get(str(row.get("id")), row.get("stock"))) for row in prizes]
    return balance, prizes


@paced('AI豆兑换', kind='task')
def exchange(client, dry_run=False):
    attempted = set()
    completed = 0
    while True:
        balance, prizes = exchange_state(client)
        candidates = []
        for name, amount in TIERS:
            for row in prizes:
                if row.get("name") != name or row.get("status") != "WITHOUT":
                    continue
                pid = identifier(row.get("id"))
                if (pid not in attempted and number(row.get("stock"), "库存") > 100
                        and number(row.get("cost"), "兑换所需 AI 豆") <= balance):
                    candidates.append((row, pid, amount))
        if dry_run:
            return "只读检查：AI 豆 %g，可兑换话费券 %s 档" % (balance, len(candidates))
        if not candidates:
            log_progress(client, "[详情] 其余档位已兑、库存不足或余额不足")
            return "话费券兑换 %s 张；剩余 AI 豆 %g" % (completed, balance)
        row, pid, amount = candidates[0]
        attempted.add(pid)
        pause("兑换下一张话费券", emit=client.progress)
        stock = client.data(TASK + "checkStock", {"prizeId": pid})
        if number(stock.get("stock"), "实时库存") <= 100:
            continue
        result = None
        uncertainty = None
        try:
            result = client.call(TASK + "exchange", {"prizeId": pid})
        except ActivityNetworkError as error:
            uncertainty = error
            log_progress(client, "[复查] 兑换响应中断，查询商品领取状态，未重复兑换")
        if result is not None and result.get("status") in NO_PRIZE:
            raise ActivityError("兑换未发放奖品（%s）" % result["status"])
        _, latest = exchange_state(client)
        current = next((item for item in latest if str(item.get("id")) == pid), None)
        if current is None or current.get("status") not in ("USED", "IN_QUEUE"):
            if uncertainty:
                raise uncertainty
            raise ActivityError("兑换已返回成功，但商品状态尚未确认；停止后续兑换，请在 App 核对")
        record_prize({"prizeName": row["name"], "prizeCategory": "FEE", "prizeValue": amount}, client.emit)
        completed += 1


def task_list(client):
    tasks = client.data(TASK + "taskList").get("tasks")
    if not isinstance(tasks, list) or any(not isinstance(row, dict) for row in tasks):
        raise ActivityError("AI 豆任务列表格式不正确")
    unique = {}
    for row in tasks:
        tid = identifier(row.get("taskId"))
        if str(row.get("status")) not in ("0", "1", "2"):
            raise ActivityError("AI 豆任务状态未知")
        if tid in unique and str(unique[tid].get("status")) != str(row.get("status")):
            raise ActivityError("AI 豆同一任务的状态不一致")
        unique.setdefault(tid, row)
    return list(unique.values())


def _task_done(row):
    return str(row.get("status")) in ("1", "2")


def _task_in_scope(task, partner_callbacks=None):
    """Apply the user's internal-task exclusions without removing activities."""
    from .task_center_scope import task_exclusion
    return task_exclusion(task, partner_callbacks) is None


def _validate_pending_task_info(task, info):
    """An existing API returning malformed details is a failure, not an exclusion."""
    category = str(task.get("taskCategory"))
    expected = {"2": {"1", "2", "3"}, "8": {"8"}, "10": {"10"}}
    if str(info.get("taskType")) not in expected[category]:
        raise ActivityError("任务详情类型与当前可执行接口不一致，未提交完成")
    province = str(info.get("provinceTask"))
    if province not in ("0", "1") or category in ("8", "10") and province != "0":
        raise ActivityError("任务详情的省任务状态与当前执行接口不一致，未提交完成")


def _task_supported(task, client, partner_callbacks=None, allow_province=True):
    """Select known flows for the separate legacy browse command."""
    category = str(task.get("taskCategory"))
    if category == "6":
        return isinstance(partner_callbacks, dict) and partner_callbacks.get(str(task.get("taskId"))) is not None
    if category == "8":
        return _click_task_supported(task)
    if category == "10":
        from .task_center_api import video_task_supported
        return _token_task_supported(task) or video_task_supported(task)
    if category != "2" or str(task.get("jumpUrlType")) not in ("1", "3"):
        return False
    try:
        target = urllib.parse.urlsplit(str(task.get("jumpUrl") or ""))
        path = posixpath.normpath(urllib.parse.unquote(target.path))
    except ValueError:
        return False
    if (target.scheme != "https" or target.netloc not in ("wx.10086.cn", "h.app.coc.10086.cn")
            or target.username or target.password or "/api/" in path):
        return False
    if path.startswith(("/qwhdhub/diyTask/", "/qwhdhub/diyLottery/")) or path == "/qwhdhub/assess/redeem":
        return False
    if target.netloc == "h.app.coc.10086.cn":
        return True
    if path.startswith(("/qwhdhub/", "/hlwyxhdhub/")) and not path.startswith(client.prefix):
        # Province tasks deliberately use their own separately minted HLW session.
        return allow_province and path.startswith("/hlwyxhdhub/") and client.prefix == "/qwhdhub/"
    return True


def _click_task_supported(task):
    if (str(task.get("taskCategory")) != "8" or str(task.get("jumpUrlType")) != "1"
            or str(task.get("taskType")) not in ("1", "2", "3")):
        return False
    try:
        target = urllib.parse.urlsplit(str(task.get("jumpUrl") or ""))
        return (target.scheme == "https" and not target.username and not target.password
                and CLICK_TASK_PAGES.get(str(task.get("taskId"))) == (target.netloc, target.path))
    except ValueError:
        return False


def _click_page_url(task):
    """Use the current page when the official task entry has moved by redirect."""
    if str(task.get("taskId")) == "5707" and _click_task_supported(task):
        # The old 1126036587 entry really returns HTTP 302 to this game page.
        # Mint a new session at the current destination before opening it.
        from .diy_activities import ENTRIES
        return ENTRIES["game_center"]
    return str(task.get("jumpUrl") or "")


def _open_click_page(task, client, app_token=None, phone=None, profile=None):
    page = _click_page_url(task)
    target = urllib.parse.urlsplit(page)
    if (target.netloc == "wx.10086.cn" and target.path.startswith("/qwhdhub/diy-client/")
            and app_token and phone and isinstance(profile, dict) and profile.get("province") and profile.get("city")):
        from .protocol import mint_session
        log_progress(client, "[步骤] 获取活动目的页独立会话")
        token = mint_session(app_token, phone, profile["province"], profile["city"], page).get("token")
        with ActivityClient(token, emit=client.emit, progress=client.progress, referer=page) as destination:
            destination.visit(page)
    else:
        client.visit_official_page(page)


def _click_task(task, info, client, app_token=None, phone=None, profile=None):
    """Follow the official entry-click branch once; the caller checks task state."""
    tid = identifier(task.get("taskId"))
    if (not _click_task_supported(task) or str(info.get("taskId")) != tid
            or str(info.get("taskType")) != "8" or str(info.get("status")) != "0"
            or str(info.get("provinceTask")) != "0" or number(info.get("scanTime"), "入口任务时长") != 0):
        return False, None
    uncertainty = None
    log_progress(client, "[步骤] 打开官方活动入口任务 %s" % tid)
    try:
        client.call(TASK + "finishTask", _finish_task_body(tid, info["taskType"]))
    except ActivityNetworkError as error:
        uncertainty = error
        log_progress(client, "[复查] 入口登记响应中断，核对任务状态，未重复登记")
    _open_click_page(task, client, app_token, phone, profile)
    return True, uncertainty


def _token_task_supported(task):
    if str(task.get("taskCategory")) != "10" or str(task.get("jumpUrlType")) != "1":
        return False
    try:
        target = urllib.parse.urlsplit(str(task.get("jumpUrl") or ""))
        return (target.scheme == "https" and not target.username and not target.password
                and TOKEN_TASK_PAGES.get(str(task.get("taskId"))) == (target.netloc, target.path))
    except ValueError:
        return False


def _token_page_task(client, task, info, app_token, phone, profile, execute=True, audit=lambda _: None):
    """Run the official HLW taskToken countdown; recharge is not part of this task."""
    tid = identifier(task.get("taskId"))
    if (not _token_task_supported(task) or str(info.get("taskId")) != tid
            or str(info.get("taskType")) != "10" or str(info.get("provinceTask")) != "0"):
        return False, None
    task_token = info.get("taskToken")
    if (not isinstance(task_token, str) or not task_token.strip()
            or any(c in task_token for c in "\r\n")):
        raise ActivityError("任务目的页未返回本次浏览凭据")
    if not app_token or not phone or not isinstance(profile, dict) or not profile.get("province") or not profile.get("city"):
        raise TaskUnavailable("任务目的页需要当前 App 登录与省市档案")
    target = urllib.parse.urlsplit(str(task["jumpUrl"]))
    pairs = [(key, value) for key, value in urllib.parse.parse_qsl(target.query, keep_blank_values=True)
             if key not in ("taskToken", "jtToken")]
    pairs.extend((("taskToken", task_token), ("jtToken", task_token)))
    page = urllib.parse.urlunsplit(target._replace(query=urllib.parse.urlencode(pairs)))
    from .protocol import mint_session
    from .wed_activity import ENTRY as WED_ENTRY
    log_progress(client, "[步骤] 获取浏览目的页独立活动会话")
    # The index.html link is an App navigation alias; SSO uses the canonical
    # current Wednesday entry, then the page receives its own taskToken.
    token = mint_session(app_token, phone, profile["province"], profile["city"], WED_ENTRY).get("token")
    uncertainty = None
    with ActivityClient(token, emit=client.emit, progress=client.progress, hub="hlwyxhdhub", referer=page) as destination:
        destination.visit(page)
        one = destination.data("/hlwyxhdhub/api/open/_pub/task/getOneTaskInfo", {"jtToken": task_token})
        status = str(one.get("status"))
        audit({"widget_status": status if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", status) else "unknown",
               "response_fields": sorted(one), "scan_time": one.get("scanTime"),
               "has_completion_token": bool(one.get("cToken")), "execute": execute,
               "server_already_done": status == "2"})
        if status == "2":
            # The widget may already be complete while the caller's list is
            # stale. Recheck the task instead of replaying its frontend timer.
            return True, None
        if status not in ("0", "1"):
            raise ActivityError("目的页倒计时状态未知，未提交完成")
        if execute:
            c_token = one.get("cToken")
            if not isinstance(c_token, str) or not c_token or any(c in c_token for c in "\r\n"):
                raise ActivityError("目的页倒计时缺少服务端完成凭据")
            seconds = max(1, number(one.get("scanTime"), "目的页浏览时长"))
            log_progress(client, "[等待] 浏览官方任务目的页 %g 秒" % seconds)
            browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
            try:
                destination.call("/hlwyxhdhub/api/open/_pub/task/openFinish", {"cToken": c_token})
            except ActivityNetworkError as error:
                uncertainty = error
                log_progress(client, "[复查] 目的页浏览上报中断，核对原任务状态，未重复上报")
    return True, uncertainty


def _finish_task_body(task_id, task_type):
    """The current task client signs every finishTask request this way."""
    random_value = "4xani51zw4aokw2tv73i206easvcntf2" + str(int(time.time() * 1000))
    return {"taskId": task_id, "taskType": task_type, "random": random_value,
            "sign": hashlib.md5((task_id + "|" + random_value).encode()).hexdigest()}


def _ordinary_browse(task, info, client):
    target = urllib.parse.urlsplit(str(task.get("jumpUrl") or ""))
    same_hub = (not target.path.startswith(("/qwhdhub/", "/hlwyxhdhub/"))
                or target.path.startswith(client.prefix))
    return (str(task.get("taskCategory")) == "2"
            and str(task.get("jumpUrlType")) in ("1", "3")
            and target.scheme == "https"
            and target.netloc in ("wx.10086.cn", "h.app.coc.10086.cn")
            and same_hub and str(info.get("provinceTask")) == "0"
            and str(info.get("taskId")) == str(task.get("taskId"))
            and str(info.get("status")) == "0"
            and str(info.get("taskType")) in ("1", "2", "3"))


@paced('领取任务AI豆', kind='action')
def _claim_task_award(client, tid):
    """Return an actual award amount and the confirmed list, never replay a claim."""
    award = None
    uncertainty = None
    try:
        data = client.data(TASK + "getTaskAward", {"taskId": tid})
        award = number(data.get("awardNum"), "AI 豆奖励")
    except ActivityNetworkError as error:
        uncertainty = error
        log_progress(client, "[复查] 任务 %s 领奖响应中断，查询领取状态，未重复领取" % tid)
    latest = task_list(client)
    current = next((row for row in latest if str(row.get("taskId")) == tid), None)
    if current is None or str(current.get("status")) != "2":
        if uncertainty:
            raise uncertainty
        raise ActivityError("AI 豆领取后任务状态未确认，请在 App 核对")
    if award is None:
        log_progress(client, "[确认] 任务 %s 已领取；奖励数额以执行前后余额为准" % tid)
    else:
        log_progress(client, "[确认] 任务 %s 已领取 %g 签到专属 AI 豆" % (tid, award))
        if award:
            record_prize({"prizeName": "签到专属 AI 豆 +%g" % award}, client.emit)
    return award, latest


def _card_state(client):
    data = client.data(TASK + "getCardTaskList")
    count = number(data.get("cardNum"), "补签卡余额")
    if not count.is_integer():
        raise ActivityError("补签卡余额必须为非负整数")
    return int(count)


@paced('领取任务补签卡', kind='action')
def _claim_card_award(client, task):
    """Card rewards use their own balance, never the AI-bean award amount."""
    tid = identifier(task.get("taskId"))
    before = _card_state(client)
    uncertainty = None
    try:
        client.call(TASK + "getTaskAward", {"taskId": tid})
    except ActivityNetworkError as error:
        uncertainty = error
        log_progress(client, "[复查] 补签卡领取响应中断，查询卡片余额和任务状态，未重复领取")
    except ActivityError as error:
        if "code=FAILED" in str(error) and str(task.get("taskCategory")) == "11":
            raise ActivityError("补签卡未发放；服务端拒绝分享任务奖励，请核对有效好友邀请；%s" % error) from None
        raise
    latest = task_list(client)
    current = next((row for row in latest if str(row.get("taskId")) == tid), None)
    after = _card_state(client)
    gain = after - before
    if current is None or str(current.get("status")) == "1" or gain <= 0:
        if uncertainty:
            raise uncertainty
        raise ActivityError("补签卡领取后任务状态或卡片到账未确认，未重复领取")
    log_progress(client, "[确认] 任务 %s 已领取补签卡 %s 张" % (tid, gain))
    record_prize({"prizeName": "签到补签卡 +%s" % gain}, client.emit)
    return gain, latest


def _claim_task_reward(client, task):
    kind = str(task.get("awardType", "1"))
    if kind == "3":
        amount, latest = _claim_card_award(client, task)
        return amount, latest, "card"
    if kind not in ("1", "2"):
        raise ActivityError("任务奖励类型尚未核实，停止领取")
    amount, latest = _claim_task_award(client, identifier(task.get("taskId")))
    return amount, latest, "bean"


@paced('领取任务中心奖励', kind='task')
def task_rewards(client, dry_run=False, partner_callbacks=None):
    """Claim only completed tasks and show rewards added during this execution."""
    if partner_callbacks is None:
        partner_callbacks = {}
    if not isinstance(partner_callbacks, dict):
        raise ActivityError("合作方回跳记录必须按任务 ID 保存")
    from .task_center_scope import captcha_exclusion_allowed, task_exclusion
    # The initial inventory is already known even if the earlier task runner's
    # final API query failed before it could publish individual results.
    source_rows = [{"task_id": str(row["taskId"]), "name": row.get("name"),
                    "category": row.get("category"), "status_after": row.get("status")}
                   for row in getattr(client, "_task_center_raw_tasks", ())
                   if isinstance(row, dict) and row.get("taskId")]
    source_rows.extend(row for row in getattr(client, "_task_center_results", ()) if isinstance(row, dict))
    exclusions = {str(row["task_id"]): dict(row)
                  for row in getattr(client, "_task_center_exclusions", ())
                  if isinstance(row, dict) and row.get("task_id")}
    captcha_ids = {str(tid) for tid in getattr(client, "_task_center_captcha_ids", ())}
    captcha_ids.update(str(row.get("task_id")) for row in source_rows if row.get("excluded_captcha") is True)
    captcha_ids.update(tid for tid, row in exclusions.items() if row.get("exclusion_kind") == "verified_captcha")
    captcha_sources = set(captcha_ids)
    captcha_unknown = set()
    captcha_recovered = set()
    attempts = getattr(client, "_task_center_attempts", [])
    attempts = attempts if isinstance(attempts, list) else list(attempts)
    attempts_by_id = {str(row.get("task_id")): row for row in attempts if isinstance(row, dict)}
    reward_attempted_ids = {tid for tid, row in attempts_by_id.items() if row.get("reward_claim_attempted")}
    confirmed_reward_ids = {str(row.get("task_id")) for row in source_rows + attempts
                            if isinstance(row, dict) and "claimed_reward" in row}
    reward_attempted_ids.update(confirmed_reward_ids)
    unconfirmed_reward_ids = reward_attempted_ids - confirmed_reward_ids
    unavailable_ids = {str(tid) for tid in getattr(client, "_task_center_unavailable_ids", ())}

    def reconcile_captcha(raw):
        current = {str(row.get("taskId")): row for row in raw}
        restored = set()
        for tid in tuple(captcha_ids):
            if captcha_exclusion_allowed(current.get(tid), tid in reward_attempted_ids):
                continue
            captcha_ids.discard(tid)
            exclusions.pop(tid, None)
            restored.add(tid)
            if _task_done(current.get(tid, {})):
                captcha_recovered.add(tid)
            else:
                captcha_unknown.add(tid)
        client._task_center_captcha_ids = set(captcha_ids)
        client._task_center_exclusions = list(exclusions.values())
        return restored

    def in_scope(row):
        tid = str(row.get("taskId"))
        if not _task_in_scope(row, partner_callbacks) or tid in captcha_ids:
            return False
        if tid in unavailable_ids:
            if not _task_done(row):
                return False
            unavailable_ids.discard(tid)
            exclusions.pop(tid, None)
        return True
    read_error = None
    try:
        raw_before = task_list(client)
    except (ActivityError, ProtocolError) as error:
        if not captcha_sources:
            raise
        raw_before, read_error = [], error
    reconcile_captcha(raw_before)
    before = [row for row in raw_before if in_scope(row)]
    pending = {identifier(row.get("taskId")) for row in before if str(row.get("status")) == "1"
               and str(row.get("taskId")) not in reward_attempted_ids}
    retained = {str(row["task_id"]): {"taskId": str(row["task_id"]),
                                    "taskName": row.get("name") or str(row["task_id"]),
                                    "taskCategory": row.get("category"), "status": None}
                for row in source_rows if row.get("task_id")
                and str(row["task_id"]) not in exclusions
                and str(row["task_id"]) not in captcha_ids | unavailable_ids}
    retained.update((str(row["taskId"]), dict(row)) for row in before)
    for row in source_rows:
        tid = str(row.get("task_id") or "")
        if tid and tid in captcha_ids and tid not in exclusions:
            exclusions[tid] = {"task_id": tid, "name": row.get("name") or tid,
                               "exclusion_kind": "verified_captcha",
                               "reason": "本轮官方流程已实证要求验证码", "status": row.get("status_after")}

    def result_summary(raw, claims, detail=None):
        restored = reconcile_captcha(raw)
        current = {str(row.get("taskId")): row for row in raw}
        captcha_unknown.update(tid for tid in captcha_recovered if not _task_done(current.get(tid, {})))
        for row in source_rows:
            tid = str(row.get("task_id") or "")
            if tid in restored:
                retained.setdefault(tid, {"taskId": tid, "taskName": row.get("name") or tid,
                                          "taskCategory": row.get("category"), "status": None})
        latest = [row for row in raw if in_scope(row)]
        for row in raw_before + raw:
            tid = str(row["taskId"])
            exclusion = task_exclusion(row, partner_callbacks)
            if tid in unavailable_ids and exclusion is None:
                exclusion = exclusions.get(tid)
            if tid in captcha_ids and exclusion is None:
                exclusion = {"task_id": tid, "name": row.get("taskName") or tid,
                             "exclusion_kind": "verified_captcha",
                             "reason": "本轮官方流程已实证要求验证码", "status": str(row.get("status"))}
            if exclusion is not None:
                exclusions[tid] = exclusion
            else:
                exclusions.pop(tid, None)
        retained.update((str(row["taskId"]), dict(row)) for row in latest)
        final_ids = {str(row["taskId"]) for row in raw}
        missing = [dict(row, status=None) for tid, row in retained.items()
                   if tid not in final_ids and tid not in exclusions and tid not in captcha_ids]
        latest += missing
        if dry_run:
            text = "只读检查：%s；待领奖 %s 项" % (tasks_summary(latest, _task_done), len(pending))
        else:
            text = "%s；%s；领奖 %s 项" % (tasks_summary(latest, _task_done), detail, claims)
        if missing:
            text += "；失败 %s 项，末尾状态未确认" % len(missing)
            for row in missing:
                log_progress(client, "[任务失败] %s：末尾任务列表缺少本项，完成状态未确认" % row["taskId"])
        failed_ids = ({str(row["taskId"]) for row in missing}
                      | ((captcha_unknown | unconfirmed_reward_ids) & set(retained)))
        other_failed = failed_ids - {str(row["taskId"]) for row in missing}
        if other_failed:
            text += "；失败 %s 项，领奖或任务状态待确认" % len(other_failed)
        result = TaskSummary(text, failed_count=len(failed_ids))
        result.task_count, result.completed_count = len(latest), sum(_task_done(row) for row in latest)
        result.added_count, result.claimed_count = 0, claims
        result.internal_tasks = [{"task_id": str(row.get("taskId")),
                                  "name": row.get("taskName") or str(row.get("taskId")),
                                  "category": str(row.get("taskCategory")),
                                  "status_after": str(row.get("status")) if row.get("status") is not None else None,
                                  "final_state_verified": str(row.get("taskId")) in final_ids} for row in latest]
        result.raw_internal_tasks = [{"task_id": str(row.get("taskId")),
                                      "name": row.get("taskName") or str(row.get("taskId")),
                                      "category": str(row.get("taskCategory")),
                                      "status_after": str(row.get("status")) if row.get("status") is not None else None,
                                      "final_state_verified": str(row.get("taskId")) in final_ids} for row in raw + missing]
        result.excluded_tasks = list(exclusions.values())
        result.excluded_count = len(result.excluded_tasks)
        client._task_center_unavailable_ids = unavailable_ids
        client._task_center_captcha_ids = set(captcha_ids)
        client._task_center_exclusions = list(exclusions.values())
        return result

    def failed_read_summary(error, claims, detail="AI 豆 +0"):
        log_progress(client, "[复查失败] 任务中心奖励清单读取失败：" + str(error))
        result = result_summary([], claims, detail)
        result.failed_count = max(1, result.failed_count)
        result.inventory_stale, result.unknown_inventory_count = True, 1
        return result

    if read_error is not None:
        return failed_read_summary(read_error, 0)
    if dry_run:
        return result_summary(raw_before, 0)
    claimed, earned, cards, unknown = 0, 0, 0, False
    for tid in sorted(pending):
        current = task_list(client)
        task = next((row for row in current if str(row.get("taskId")) == tid), None)
        if task is None:
            log_progress(client, "[复查] %s：领奖前列表缺少本项，未提交领取；末尾继续核验状态" % tid)
            continue
        if not in_scope(task) or str(task.get("status")) != "1":
            continue
        attempt = attempts_by_id.get(tid)
        if attempt is None:
            attempt = {"task_id": tid}
            attempts.append(attempt)
            attempts_by_id[tid] = attempt
        attempt["reward_claim_attempted"] = True
        client._task_center_attempts = attempts
        reward_attempted_ids.add(tid)
        unconfirmed_reward_ids.add(tid)
        award, _unfiltered, kind = _claim_task_reward(client, task)
        attempt["claimed_reward"] = {"kind": kind, "amount": award}
        unconfirmed_reward_ids.discard(tid)
        if kind == "card":
            cards += award
        else:
            earned += award or 0
            unknown = unknown or award is None
        claimed += 1
    detail = "AI 豆 +%g" % earned if not unknown else "已确认 AI 豆 +%g；其余到账待核对" % earned
    if cards:
        detail += "；补签卡 +%s 张" % cards
    try:
        raw_latest = task_list(client)
    except (ActivityError, ProtocolError) as error:
        if not captcha_sources:
            raise
        return failed_read_summary(error, claimed, detail)
    return result_summary(raw_latest, claimed, detail)


@paced('浏览任务', kind='task')
def browse(client, dry_run=False):
    before = [task for task in task_list(client) if _task_supported(task, client, allow_province=False)]
    latest = before
    excluded = set()
    claimed, earned, cards, unknown = 0, 0, 0, False
    for index, task in enumerate(before, 1):
        tid = identifier(task.get("taskId"))
        status = str(task.get("status"))
        if status != "2" and not dry_run:
            pause("处理下一项浏览任务", emit=client.progress)
        log_progress(client, "[任务 %s/%s] %s" % (index, len(before), task.get("taskName") or tid))
        if status == "0" and str(task.get("taskCategory")) == "8":
            info = client.data(TASK + "taskInfo", {"taskId": tid})
            if dry_run:
                continue
            attempted, uncertainty = _click_task(task, info, client)
            if not attempted:
                excluded.add(tid)
                continue
            latest = task_list(client)
            current = next((row for row in latest if str(row.get("taskId")) == tid), None)
            if current is None or not _task_done(current):
                if uncertainty:
                    raise uncertainty
                raise ActivityError("活动入口任务登记后状态未确认，停止领奖")
            status = str(current["status"])
        elif status == "0":
            url = str(task.get("jumpUrl") or "")
            target = urllib.parse.urlsplit(url)
            if (str(task.get("taskCategory")) != "2"
                    or str(task.get("jumpUrlType")) not in ("1", "3")
                    or target.scheme != "https" or target.netloc not in ("wx.10086.cn", "h.app.coc.10086.cn")
                    or (target.path.startswith(("/qwhdhub/", "/hlwyxhdhub/"))
                        and not target.path.startswith(client.prefix))):
                continue
            info = client.data(TASK + "taskInfo", {"taskId": tid})
            if not _ordinary_browse(task, info, client):
                excluded.add(tid)
                continue
            seconds = max(5, number(info.get("scanTime"), "浏览时长"))
            if dry_run:
                log_progress(client, "[只读] 浏览任务 %s，需要停留 %g 秒" % (tid, seconds))
                continue
            log_progress(client, "[浏览] 任务 %s，停留 %g 秒" % (tid, seconds))
            client.visit_official_page(url)
            browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
            uncertainty = None
            try:
                client.call(TASK + "finishTask", _finish_task_body(tid, info["taskType"]))
            except ActivityNetworkError as error:
                uncertainty = error
                log_progress(client, "[复查] 浏览上报响应中断，查询完成状态，未重复提交")
            latest = task_list(client)
            current = next((row for row in latest if str(row.get("taskId")) == tid), None)
            if not current or not _task_done(current):
                if uncertainty:
                    raise uncertainty
                raise ActivityError("浏览完成上报后状态未确认，停止领奖")
            status = str(current["status"])
        if status == "1" and not dry_run:
            award, latest, kind = _claim_task_reward(client, task)
            if kind == "card":
                cards += award
            else:
                earned += award or 0
                unknown = unknown or award is None
            claimed += 1
    before = [task for task in before if str(task.get("taskId")) not in excluded]
    latest = [task for task in latest if _task_supported(task, client, allow_province=False)
              and str(task.get("taskId")) not in excluded]
    added = completed_delta(before, latest, _task_done)
    if dry_run:
        return "只读：%s；待领奖 %s 项" % (
            tasks_summary(before, _task_done), sum(str(row.get("status")) == "1" for row in before))
    detail = "AI 豆 +%g" % earned if not unknown else "已确认 AI 豆 +%g；其余到账待核对" % earned
    if cards:
        detail += "；补签卡 +%s 张" % cards
    return "%s；%s；领奖 %s 项" % (tasks_summary(latest, _task_done, added), detail, claimed)


def _province_browse(client, task, info, app_token, phone, profile, hlw_token=None):
    """Run the current HLW countdown widget only on a verified province H5 page."""
    jump = str(task.get("jumpUrl") or "")
    target = urllib.parse.urlsplit(jump)
    if (str(task.get("taskCategory")) != "2"
            or str(task.get("jumpUrlType")) not in ("1", "3")
            or str(info.get("provinceTask")) != "1"
            or target.scheme != "https" or target.netloc != "wx.10086.cn"
            or not target.path.startswith("/hlwyxhdhub/")):
        return False
    task_token = info.get("taskToken")
    if not isinstance(task_token, str) or not task_token or any(c in task_token for c in "\r\n"):
        raise ActivityError("省任务缺少本次倒计时票据")
    params = dict(urllib.parse.parse_qsl(target.query, keep_blank_values=True))
    params.update(taskToken=task_token, jtToken=task_token)
    page = urllib.parse.urlunsplit(target._replace(query=urllib.parse.urlencode(params)))
    if not hlw_token:
        if not app_token or not phone or not isinstance(profile, dict) \
                or not profile.get("province") or not profile.get("city"):
            raise TaskUnavailable("该省任务需要当前 APP 登录与省市档案")
        from .protocol import mint_session
        log_progress(client, "[步骤] 获取该省任务页面的活动会话")
        hlw_token = mint_session(app_token, phone, profile["province"], profile["city"], page).get("token")
    with ActivityClient(hlw_token, emit=client.emit, progress=client.progress,
                        hub="hlwyxhdhub", referer=page) as target_client:
        target_client.visit(page)
        one = target_client.data("/hlwyxhdhub/api/open/_pub/task/getOneTaskInfo", {"jtToken": task_token})
        c_token = one.get("cToken")
        if not isinstance(c_token, str) or not c_token or any(c in c_token for c in "\r\n"):
            raise ActivityError("省任务倒计时未返回完成凭据")
        seconds = max(1, number(one.get("scanTime"), "省任务浏览时长"))
        log_progress(client, "[等待] 省任务 %s，%g 秒" % (task["taskId"], seconds))
        browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
        target_client.call("/hlwyxhdhub/api/open/_pub/task/openFinish", {"cToken": c_token})
    return True


@paced('AI豆任务中心', kind='task')
def complete_task_center(client, app_token=None, phone=None, profile=None, hlw_token=None,
                         dry_run=False, partner_callbacks=None):
    """Call verified task interfaces and claims, preserving each task failure."""
    if partner_callbacks is None:
        partner_callbacks = profile.get("partner_callbacks", {}) if isinstance(profile, dict) else {}
    if not isinstance(partner_callbacks, dict):
        raise ActivityError("合作方回跳记录必须按任务 ID 保存")
    raw_tasks = task_list(client)
    from .task_center_scope import captcha_exclusion_allowed, task_context_exclusion, task_exclusion
    client._task_center_captcha_ids = set()
    client._task_center_unavailable_ids = set()
    client._task_center_raw_tasks = [{"taskId": str(task.get("taskId")),
                                      "name": task.get("taskName") or str(task.get("taskId")),
                                      "category": str(task.get("taskCategory")),
                                      "status": str(task.get("status"))} for task in raw_tasks]
    client._task_center_exclusions = []
    client._task_center_results = []
    client._task_center_audit_results = []
    for task in raw_tasks:
        excluded = task_exclusion(task, partner_callbacks)
        if excluded is None:
            excluded = task_context_exclusion(task, app_token, phone, profile, hlw_token)
            if excluded is not None:
                client._task_center_unavailable_ids.add(str(task["taskId"]))
        if excluded is not None:
            client._task_center_exclusions.append(excluded)
    excluded_ids = {row["task_id"] for row in client._task_center_exclusions}
    before = [task for task in raw_tasks if str(task["taskId"]) not in excluded_ids]
    initial_tasks = [dict(task) for task in before]
    latest = before
    if dry_run:
        result = TaskSummary("任务中心只读检查：%s；待领奖 %s 项" % (
            tasks_summary(before, _task_done), sum(str(t.get("status")) == "1" for t in before)))
        result.task_count, result.completed_count = len(before), sum(_task_done(row) for row in before)
        result.added_count, result.excluded_count = 0, len(raw_tasks) - len(before)
        result.raw_internal_tasks = client._task_center_raw_tasks
        result.excluded_tasks = client._task_center_exclusions
        return result
    beans, cards, claims, unknown, failures, manual = 0, 0, 0, False, 0, 0
    attempts = []
    client._task_center_attempts = attempts
    for index, task in enumerate(before, 1):
        tid = identifier(task.get("taskId"))
        status = str(task.get("status"))
        if status == "2":
            continue
        pause("核验下一项AI豆任务", emit=client.progress)
        log_progress(client, "[任务 %s/%s] %s：开始核验" % (
            index, len(before), task.get("taskName") or tid))
        attempt = {"task_id": tid, "category": str(task.get("taskCategory")),
                   "status_before": status, "status_after": None,
                   "business_write_count": 0}
        attempts.append(attempt)
        original_progress = client.progress

        def tracked_progress(line):
            if line == "[[WRITE_STARTED]]":
                attempt["business_write_count"] += 1
            original_progress(line)

        client.progress = tracked_progress
        try:
            attempted, uncertainty, click_page_opened = False, None, False
            if status == "0":
                category = str(task.get("taskCategory"))
                callback = partner_callbacks.get(tid)
                if category == "6":
                    from .partner_tasks import complete_partner_task
                    attempted = complete_partner_task(client, task, callback, expected_phone=phone,
                                                       profile=profile, audit=attempt.update,
                                                       prefer_direct=True)
                    latest = task_list(client)
                    current = next((row for row in latest if str(row.get("taskId")) == tid), None)
                    if current is None:
                        raise ActivityError("合作方回传后的任务列表缺少当前任务")
                    status = str(current.get("status"))
                    attempt["status_after"] = status
                    if status == "0":
                        raise ActivityError("合作方完成回传尚未确认")
                elif category == "15":
                    attempt["flow"] = "official_subscription_authorization"
                    raise TaskUnavailable("当前订阅任务缺少真实小程序订阅授权与官方完成回跳")
                elif category not in ("2", "8", "10"):
                    if not category.isdigit():
                        raise ActivityError("任务类型缺失或格式不正确，完成状态待核实")
                    raise TaskUnavailable("当前任务的官方业务完成协议尚未接入")
                else:
                    info = client.data(TASK + "taskInfo", {"taskId": tid})
                    if str(info.get("taskId")) != tid or str(info.get("status")) != "0":
                        log_progress(client, "[复查] 任务 %s 状态已变化，未提交完成" % tid)
                    else:
                        _validate_pending_task_info(task, info)
                        try:
                            if category == "8":
                                attempted, uncertainty = _click_task(task, info, client, app_token, phone, profile)
                                click_page_opened = attempted
                            elif category == "10":
                                if _token_task_supported(task):
                                    attempt["flow"] = "official_hlw_task_token_countdown"
                                    attempted, uncertainty = _token_page_task(
                                        client, task, info, app_token, phone, profile,
                                        audit=attempt.update)
                                else:
                                    from .task_center_api import (capp_task_supported, complete_capp_task,
                                                                  complete_video_task)
                                    if capp_task_supported(task):
                                        attempted = complete_capp_task(client, task, info, phone,
                                                                      audit=attempt.update)
                                    else:
                                        attempted = complete_video_task(client, task, info, phone,
                                                                       audit=attempt.update)
                            elif _ordinary_browse(task, info, client):
                                client.visit_official_page(str(task["jumpUrl"]))
                                seconds = max(5, number(info.get("scanTime"), "浏览时长"))
                                log_progress(client, "[等待] 任务 %s，%g 秒" % (tid, seconds))
                                browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
                                attempted = True
                                client.call(TASK + "finishTask", _finish_task_body(tid, info["taskType"]))
                            else:
                                attempted = _province_browse(client, task, info, app_token, phone, profile, hlw_token)
                        except ActivityNetworkError as error:
                            if category == "8" and error.read_only:
                                # A registered click does not prove that its
                                # destination opened. Keep the page failure and
                                # require that step before a later reward claim.
                                raise
                            uncertainty = error
                            log_progress(client, "[复查] 任务 %s 请求中断，查询服务端状态，未重复上报" % tid)
                    latest = task_list(client)
                    current = next((row for row in latest if str(row.get("taskId")) == tid), None)
                    if current is None:
                        raise ActivityError("执行后的任务列表缺少当前任务")
                    status = str(current.get("status"))
                    attempt["status_after"] = status
                    if status == "0":
                        if uncertainty:
                            raise uncertainty
                        if attempted:
                            raise ActivityError("客户端浏览完成后服务端尚未确认任务完成")
                        if str(info.get("taskId")) != tid or str(info.get("status")) != "0":
                            raise ActivityError("当前任务详情与列表不一致，完成状态待核实")
                        raise TaskUnavailable("当前任务的官方执行协议尚未接入")
            if status == "1":
                if _click_task_supported(task) and not click_page_opened:
                    _open_click_page(task, client, app_token, phone, profile)
                attempt["reward_claim_attempted"] = True
                award, latest, kind = _claim_task_reward(client, task)
                if kind == "card":
                    cards += award
                else:
                    beans += award or 0
                    unknown = unknown or award is None
                claims += 1
                attempt["status_after"] = "2"
                attempt["claimed_reward"] = {"kind": kind, "amount": award}
            elif status == "2":
                log_progress(client, "[确认] 任务 %s 已完成并已领奖" % tid)
        except (ActivityError, ProtocolError) as error:
            from .partner_tasks import PartnerTaskBlocked
            captcha = isinstance(error, PartnerTaskBlocked) and error.captcha_required
            verified_captcha = recovered_captcha = False
            if captcha:
                # A confirmed challenge rejects the operation; a fresh state
                # query must still prove it is unfinished before excluding it.
                attempt["captcha_evidence"] = error.evidence
                try:
                    latest = task_list(client)
                    current = next((row for row in latest if str(row.get("taskId")) == tid), None)
                    if current is None:
                        raise ActivityError("验证码独立复查列表缺少当前任务，完成状态未确认")
                    attempt["status_after"] = str(current.get("status"))
                    verified_captcha = captcha_exclusion_allowed(
                        current, bool(attempt.get("reward_claim_attempted")))
                    recovered_captcha = _task_done(current) and not attempt.get("reward_claim_attempted")
                    if recovered_captcha:
                        attempt["captcha_recovered"] = True
                except (ActivityError, ProtocolError) as read_error:
                    error = read_error
            unavailable = (not captcha and isinstance(error, (TaskUnavailable, PartnerTaskBlocked))
                           and not attempt["business_write_count"])
            if verified_captcha or unavailable:
                if captcha:
                    client._task_center_captcha_ids.add(tid)
                    attempt["captcha_exempt"] = True
                else:
                    client._task_center_unavailable_ids.add(tid)
                attempt["excluded_unavailable"] = True
                client._task_center_exclusions.append({"task_id": tid,
                                                        "name": task.get("taskName") or tid,
                                                        "partner": attempt.get("partner"),
                                                        "exclusion_kind": "verified_captcha" if captcha else "unavailable_prerequisite",
                                                        "reason": str(error), "status": "0"})
                before = [row for row in before if str(row.get("taskId")) != tid]
            elif not recovered_captcha:
                failures += 1
            if not recovered_captcha:
                attempt["error"] = str(error)
                if not attempt.get("excluded_unavailable"):
                    log_progress(client, "[任务失败] %s：%s" % (tid, error))
        finally:
            client.progress = original_progress
    attempted_by_id = {row["task_id"]: row for row in attempts}
    try:
        final_tasks = task_list(client)
    except (ActivityError, ProtocolError):
        # A failed last read cannot leave a captcha exemption for later reward
        # passes. The caller keeps the real read failure and the known rows.
        client._task_center_captcha_ids.clear()
        client._task_center_exclusions = [row for row in client._task_center_exclusions
                                         if row.get("exclusion_kind") != "verified_captcha"]
        for attempt in attempts:
            if attempt.get("captcha_exempt"):
                attempt.update(captcha_exempt=False, excluded_unavailable=False)
        raise
    final_by_id = {str(row.get("taskId")): row for row in final_tasks}
    for task in initial_tasks:
        tid = str(task["taskId"])
        detail = attempted_by_id.get(tid, {})
        was_exempt = bool(detail.get("captcha_exempt"))
        if not was_exempt and not detail.get("captcha_recovered"):
            continue
        final = final_by_id.get(tid)
        if was_exempt and captcha_exclusion_allowed(final, bool(detail.get("reward_claim_attempted"))):
            continue
        if was_exempt:
            detail.update(captcha_exempt=False, excluded_unavailable=False)
            client._task_center_captcha_ids.discard(tid)
            client._task_center_exclusions = [row for row in client._task_center_exclusions
                                             if str(row.get("task_id")) != tid]
            before.append(task)
        if final is not None and _task_done(final):
            detail.pop("error", None)
            detail["status_after"] = str(final["status"])
        else:
            failures += 1
            detail["error"] = "验证码任务末尾状态未确认，保留任务且未重复执行"
    selected = {str(row.get("taskId")) for row in before}
    latest = [row for row in final_tasks if str(row.get("taskId")) in selected]
    missing_ids = selected - set(final_by_id)
    for task in initial_tasks:
        tid = str(task["taskId"])
        if tid not in missing_ids:
            continue
        if not attempted_by_id.get(tid, {}).get("error"):
            failures += 1
        # Unknown final state stays in the denominator and is never counted
        # as a confirmed completion. It is not a replacement server status.
        latest.append({"taskId": tid, "status": None})
        log_progress(client, "[任务失败] %s：末尾任务列表缺少本项，完成状态未确认" % tid)
    results, audit_results = [], []
    for task in initial_tasks:
        tid = str(task["taskId"])
        detail = attempted_by_id.get(tid, {})
        if detail.get("excluded_unavailable") and not detail.get("captcha_exempt"):
            continue
        final = final_by_id.get(tid)
        result = {"task_id": tid, "name": task.get("taskName") or tid,
                  "category": str(task.get("taskCategory")),
                  "status_before": str(task.get("status")),
                  "status_after": str(final.get("status")) if final is not None else None,
                  "final_state_verified": final is not None,
                  "attempted": bool(detail),
                  "business_write_count": detail.get("business_write_count", 0),
                  "excluded_captcha": bool(detail.get("captcha_exempt"))}
        for field in ("flow", "partner", "error", "claimed_reward", "completion_writes",
                      "same_account_verified", "server_confirmed_business_completion"):
            if field in detail:
                result[field] = detail[field]
        if tid in missing_ids:
            result["error"] = "末尾任务列表缺少本项，完成状态未确认"
        audit_results.append(result)
        if not detail.get("excluded_unavailable"):
            results.append(result)
    client._task_center_results = results
    client._task_center_audit_results = audit_results
    # Public task metadata and confirmed state only: no launch URLs, login
    # tokens, partner response bodies or raw browser receipts enter this log.
    log_progress(client, "[[TASK_RESULTS]] " + json.dumps(audit_results, ensure_ascii=False, separators=(",", ":")))
    added = completed_delta(before, latest, _task_done)
    reward = "AI 豆 +%g" % beans if not unknown else "已确认 AI 豆 +%g；其余到账待核对" % beans
    if cards:
        reward += "；补签卡 +%s 张" % cards
    summary = "%s；%s；领奖 %s 项" % (tasks_summary(latest, _task_done, added), reward, claims)
    if failures:
        summary += "；失败 %s 项，详情见日志" % failures
    if manual:
        summary += "；验证码豁免 %s 项" % manual
    result = TaskSummary(summary, failed_count=failures, manual_count=manual)
    result.task_count, result.completed_count = len(latest), sum(_task_done(row) for row in latest)
    result.added_count, result.excluded_count = added, len(raw_tasks) - len(latest)
    result.raw_internal_tasks = client._task_center_raw_tasks
    result.internal_tasks = results
    result.excluded_tasks = client._task_center_exclusions
    return result
