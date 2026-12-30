"""Random waits at user-action boundaries, before signed requests are built."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import inspect
import math
import os
from pathlib import Path
import random
import sys
import time


TIME_SENSITIVE_TASK_IDS = frozenset(("seckill", "holiday_seckill", "aigou_seckill", "aigou_free"))
TIME_SENSITIVE_ACTIONS = frozenset(("holiday", "aigou_seckill", "aigou_free"))
_suspended = ContextVar("cmcc_normal_pacing_suspended", default=False)
_task_depth = ContextVar("cmcc_normal_pacing_task_depth", default=0)
_action_depth = ContextVar("cmcc_normal_pacing_action_depth", default=0)
_entry_wait_consumed = ContextVar("cmcc_normal_pacing_entry_wait_consumed", default=False)
_random = random.SystemRandom()


def time_sensitive_run(task=None, argv=None):
    """Recognize both registered panel tasks and standalone grabbing entries."""
    if task is not None:
        if task.get("id") in TIME_SENSITIVE_TASK_IDS:
            return True
        if any(tag in ("秒杀", "抢购") for tag in (task.get("tags") or ())):
            return True
        executor = task.get("executor") or {}
        argv = [str(executor.get("script") or ""), *(executor.get("args") or ())]
    elif os.environ.get("CMCC_TIME_SENSITIVE_TASK") == "1" or os.environ.get("PANEL_TASK_ID") in TIME_SENSITIVE_TASK_IDS:
        return True
    argv = sys.argv if argv is None else argv
    if not argv:
        return False
    entry = Path(str(argv[0])).name
    return (entry in ("aigou_seckill.py", "aigou_free.py")
            or entry == "activity.py" and len(argv) > 1 and argv[1] in TIME_SENSITIVE_ACTIONS)


def delay_range(kind="action", env=None):
    env = os.environ if env is None else env
    defaults = {"action": (2.0, 5.0), "task": (5.0, 12.0), "browse": (2.0, 5.0)}
    if kind not in defaults:
        raise ValueError("未知的随机等待类型")
    prefix = "CMCC_%s_DELAY_" % kind.upper()
    try:
        low, high = (float(env.get(prefix + field, default))
                     for field, default in zip(("MIN", "MAX"), defaults[kind]))
    except (TypeError, ValueError):
        raise ValueError("随机等待范围必须为秒数") from None
    if not math.isfinite(low) or not math.isfinite(high) or not 0 <= low <= high <= 60:
        raise ValueError("随机等待范围必须满足0≤最小值≤最大值≤60秒")
    return low, high


@contextmanager
def suspend_pacing():
    token = _suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(token)


def pause(label="普通任务操作", *, kind="action", emit=None, cancel=None,
          enabled=None, sampler=None, sleeper=None):
    """Wait once before an action; cancellation never dispatches that action."""
    if cancel is not None and cancel.is_set():
        return False
    if enabled is None:
        enabled = os.environ.get("CMCC_NORMAL_DELAY_ENABLED", "1") != "0"
    if not enabled or _suspended.get() or "--dry-run" in sys.argv or time_sensitive_run():
        return True
    low, high = delay_range(kind)
    seconds = (sampler or _random.uniform)(low, high)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or not low <= seconds <= high:
        raise ValueError("随机等待结果超出配置范围")
    if seconds <= 0:
        return True
    if emit is not None:
        emit("[等待] %s：随机间隔 %.1f 秒" % (label, seconds))
    if cancel is not None:
        return not cancel.wait(seconds)
    (sleeper or time.sleep)(seconds)
    return True


def paced(label, *, kind="task", time_sensitive=False, idle_game=False, wait_kind=None):
    """Keep CLI/library signatures and pause before building operation data."""
    def decorate(function):
        signature = inspect.signature(function)

        @wraps(function)
        def run(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            client = bound.arguments.get("client", bound.arguments.get("self"))
            if time_sensitive or bound.arguments.get("dry_run"):
                with suspend_pacing():
                    return function(*args, **kwargs)
            depth = _task_depth if kind == "task" else _action_depth
            sink = getattr(client, "progress", None) or bound.arguments.get("emit") or getattr(client, "emit", None)
            already_waited = (kind == "task" and depth.get() == 0
                              and os.environ.get("CMCC_INITIAL_TASK_WAIT_DONE") == "1"
                              and not _entry_wait_consumed.get())
            if already_waited:
                _entry_wait_consumed.set(True)
            active_game = idle_game and getattr(client, "pending_game", False) is True
            if depth.get() == 0 and not already_waited and not active_game:
                pause(label, kind=wait_kind or kind, emit=sink)
            token = depth.set(depth.get() + 1)
            try:
                return function(*args, **kwargs)
            finally:
                depth.reset(token)

        return run
    return decorate


def dry_run_context(function):
    """Propagate a composite dry run to children without changing task depth."""
    signature = inspect.signature(function)

    @wraps(function)
    def run(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        if bound.arguments.get("dry_run"):
            with suspend_pacing():
                return function(*args, **kwargs)
        return function(*args, **kwargs)

    return run


def browse_wait(minimum_seconds, *, emit=None, sleeper=None, sampler=None):
    """Honor the full official dwell time and add bounded reading-time jitter."""
    minimum_seconds = float(minimum_seconds)
    if not math.isfinite(minimum_seconds) or minimum_seconds < 0:
        raise ValueError("官方浏览时长必须为非负秒数")
    extra = 0.0
    if (os.environ.get("CMCC_NORMAL_DELAY_ENABLED", "1") != "0" and not _suspended.get()
            and "--dry-run" not in sys.argv and not time_sensitive_run()):
        low, high = delay_range("browse")
        extra = (sampler or _random.uniform)(low, high)
        if type(extra) not in (int, float) or not math.isfinite(extra) or not low <= extra <= high:
            raise ValueError("随机浏览等待结果超出配置范围")
    seconds = minimum_seconds + extra
    if emit is not None and extra > 0:
        emit("[等待] 浏览停留 %.1f 秒（官方最低 %.1f 秒）" % (seconds, minimum_seconds))
    (sleeper or time.sleep)(seconds)
    return seconds
