"""Shared execution progress, safe network diagnostics and verified task totals."""

import os
import re
import time
from urllib.parse import urlsplit


DONE_STAGES = frozenset(("DONE", "FINISH", "FINISHED", "COMPLETE", "COMPLETED",
                         "RECEIVED", "AWARDED", "CLAIMED"))
_BUSINESS_WRITE_STARTED = False
TASK_PROGRESS_RE = re.compile(r"任务\s*(\d+)\s*/\s*(\d+)(?:\s*项)?")
ACCOUNT_SUMMARY_RE = re.compile(r"^(?:\d{4}|xxxx)：.*(?:任务\s*\d+\s*/\s*\d+|执行 [01]/1)$")


class ModuleSummary(str):
    """One page's verified totals, independent of its human-readable details."""

    def __new__(cls, text, *, task_count=0, completed_count=0, added_count=0,
                failed_count=0, manual_count=0, excluded_count=0,
                unknown_inventory_count=0):
        values = (task_count, completed_count, added_count, failed_count,
                  manual_count, excluded_count, unknown_inventory_count)
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("任务统计必须为非负整数")
        if completed_count > task_count or added_count > completed_count:
            raise ValueError("任务完成数超出真实任务总数")
        result = super().__new__(cls, text)
        result.task_count = result.total_count = task_count
        result.completed_count = completed_count
        result.added_count = added_count
        result.failed_count, result.manual_count = failed_count, manual_count
        result.excluded_count = excluded_count
        result.unknown_inventory_count = unknown_inventory_count
        return result


def summary_task_totals(summary):
    """Prefer explicit totals so an aggregate never recounts child text."""
    if getattr(summary, "skip_metrics", False):
        return 0, 0
    if hasattr(summary, "task_count") and summary.task_count is None:
        return 0, 0
    total = getattr(summary, "task_count", getattr(summary, "total_count", None))
    completed = getattr(summary, "completed_count", None)
    if type(total) is int and type(completed) is int and 0 <= completed <= total:
        return completed, total
    pairs = [(int(done), int(total)) for done, total in TASK_PROGRESS_RE.findall(str(summary))]
    if any(done > total for done, total in pairs):
        raise ValueError("任务完成数大于总数")
    return sum(done for done, _ in pairs), sum(total for _, total in pairs)


def format_task_summary(summary, successful=None):
    """Put the verified x/x last; taskless executors report their own outcome."""
    text = str(summary).strip()
    if ACCOUNT_SUMMARY_RE.match(text):
        # Account results already own their progress and executor outcome.
        summary_task_totals(summary)
        return text
    unknown_inventory = hasattr(summary, "task_count") and summary.task_count is None
    if getattr(summary, "skip_metrics", False) or unknown_inventory:
        # Query detail can contain a read-only sign-in result; it does not own
        # that page's task and cannot add it to the aggregate a second time.
        text = TASK_PROGRESS_RE.sub("", text)
        text = re.sub(r"[；;]\s*[；;]+", "；", text)
        text = re.sub(r"[：:]\s*[；;]", "：", text).strip(" ；;")
    completed, total = summary_task_totals(summary)
    has_inventory = (bool(TASK_PROGRESS_RE.search(text))
                     or type(getattr(summary, "task_count", None)) is int
                     or type(getattr(summary, "total_count", None)) is int)
    has_inventory = (has_inventory and not getattr(summary, "skip_metrics", False)
                     and not unknown_inventory)
    if has_inventory:
        text = TASK_PROGRESS_RE.sub("", text)
        text = re.sub(r"[；;]\s*[；;]+", "；", text)
        text = re.sub(r"[：:]\s*[；;]", "：", text).strip(" ；;")
        suffix = "任务 %s/%s" % (completed, total)
    else:
        # A balance query or a login has no business-task inventory. This pair
        # describes the single executor rather than inventing its task list.
        if successful is None:
            successful = (not bool(getattr(summary, "failed_count", 0))
                          and not re.match(r"(?:运行失败|尚未接入|执行失败)[：:]", text))
        text = re.sub(r"[；;]\s*执行 [01]/1$", "", text)
        suffix = "执行 %s/1" % int(bool(successful))
    return text + ("；" if text else "") + suffix


def emit_summary(summary, successful=None, emit=print):
    line = "[[SUMMARY]] " + format_task_summary(summary, successful)
    if emit is print:
        print(line, flush=True)
    else:
        emit(line)


def business_write_started():
    """A CLI must not replay its activity after it has attempted a business write."""
    return _BUSINESS_WRITE_STARTED


def mark_business_write_started(emit):
    """Mark a real browser or native write before it can leave this process."""
    global _BUSINESS_WRITE_STARTED
    _BUSINESS_WRITE_STARTED = True
    emit("[[WRITE_STARTED]]")


def progress_sink(emit, explicit=None):
    """Panel scripts always report steps; library callers can opt in separately."""
    if explicit is not None:
        return explicit
    return emit if emit is print or os.environ.get("PANEL_TASK_ID") else lambda message: None


def progress(client, message):
    sink = getattr(client, "progress", None)
    if sink:
        sink(message)


def safe_network_reason(error):
    """Classify the transport failure without exposing URLs, cookies or bodies."""
    code = getattr(error, "code", None)
    try:
        code = int(code) if code is not None else None
    except (ValueError, TypeError):
        code = None
    if code is None:
        match = re.search(r"(?:curl:?\s*\(|curl error\s*)(\d{1,3})", str(error), re.I)
        if match:
            code = int(match.group(1))
    reasons = {
        5: "代理域名解析失败", 6: "域名解析失败", 7: "无法连接服务器",
        28: "请求超时", 35: "TLS 握手失败", 52: "服务器未返回响应",
        55: "发送连接中断", 56: "接收连接中断", 60: "TLS 证书校验失败",
        92: "HTTP/2 连接异常", 97: "代理连接失败",
    }
    reason = reasons.get(code)
    if reason is None:
        name = type(error).__name__.lower()
        if isinstance(error, TimeoutError) or "timeout" in name:
            reason = "请求超时"
        elif "ssl" in name or "certificate" in name:
            reason = "TLS 连接失败"
        elif isinstance(error, ConnectionError) or isinstance(error, OSError):
            reason = "网络连接异常"
        else:
            reason = "请求连接异常"
    return reason + ("（curl %s）" % code if code is not None and 0 <= code < 1000 else "")


class NetworkFailure(RuntimeError):
    def __init__(self, stage, reason, read_only, business_write=None):
        super().__init__("%s：%s" % (stage, reason))
        self.stage, self.reason, self.read_only = stage, reason, read_only
        self.business_write = not read_only if business_write is None else bool(business_write)


def request(session, method, url, *, stage, emit, read_only=False, business_write=None, **options):
    """Retry a known read once; writes, including GET writes, are never replayed."""
    business_write = not read_only if business_write is None else bool(business_write)
    if business_write:
        mark_business_write_started(emit)
    attempts = 2 if read_only and not business_write else 1
    for attempt in range(attempts):
        started = time.monotonic()
        emit("[步骤] %s%s" % (stage, "（复查）" if attempt else ""))
        try:
            response = session.request(method, url, **options)
        except Exception as error:
            reason = safe_network_reason(error)
            emit("[网络] %s失败：%s" % (stage, reason))
            retryable = isinstance(error, OSError) or isinstance(error, TimeoutError) or getattr(error, "code", None) is not None
            if retryable and attempt + 1 < attempts:
                emit("[重试] %s只读查询，将再查询一次" % stage)
                time.sleep(0.3)
                continue
            raise NetworkFailure(stage, reason, read_only, business_write) from None
        status = getattr(response, "status_code", 0)
        emit("[响应] %s：HTTP %s，%.1f 秒" % (stage, status, time.monotonic() - started))
        if business_write and status in (500, 502, 503, 504):
            emit("[复查] %s网关返回 HTTP %s，写入结果待核验，未重复提交" % (stage, status))
            raise NetworkFailure(stage, "服务返回 HTTP %s" % status, read_only, business_write)
        if status in (429, 502, 503, 504) and attempt + 1 < attempts:
            close = getattr(response, "close", None)
            if callable(close):
                close()
            emit("[重试] %s服务暂不可用，将再查询一次" % stage)
            time.sleep(0.3)
            continue
        return response


def task_totals(rows, done, visible=lambda row: True):
    shown = [row for row in rows if visible(row)]
    return sum(bool(done(row)) for row in shown), len(shown)


def completed_delta(before, after, done, key="taskId", visible=lambda row: True):
    """Count only a task whose same identity changed into a confirmed done state."""
    previous = {str(row.get(key)): bool(done(row)) for row in before
                if row.get(key) not in (None, "") and visible(row)}
    current = {str(row.get(key)) for row in after if row.get(key) not in (None, "")
               and visible(row) and done(row)}
    return sum(previous.get(task_id) is False for task_id in current)


def tasks_summary(rows, done, added=0, visible=lambda row: True):
    finished, total = task_totals(rows, done, visible)
    return "任务 %s/%s；本次完成 +%s" % (finished, total, added)


def diy_done(row):
    return str(row.get("taskStage")) in DONE_STAGES


def plain_path(url):
    """Only use the endpoint path for matching; never put query values in logs."""
    return urlsplit(url).path
