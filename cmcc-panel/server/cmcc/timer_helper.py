"""高精度定时等待与毫秒级对时对齐工具模块。

用于秒杀抢购、灵犀口令等定时活动的提前预热与整点准时触发。
"""

import datetime
import time
from typing import Callable, List, Optional, Tuple

CN_TZ = datetime.timezone(datetime.timedelta(hours=8))


def next_target_time(target_slots: List[Tuple[int, int, int]]) -> Optional[datetime.datetime]:
    """计算今天或紧邻的下一个目标场次时刻 (hour, minute, second)。"""
    now = datetime.datetime.now(CN_TZ)
    today = now.date()

    # 排序场次
    sorted_slots = sorted(target_slots)
    for h, m, s in sorted_slots:
        target_dt = datetime.datetime(today.year, today.month, today.day, h, m, s, tzinfo=CN_TZ)
        # 如果距离现在在过去 30 秒以内，认为当前场次刚开始
        if (target_dt - now).total_seconds() >= -30:
            return target_dt

    # 若今天场次全已过，取明天第一场
    first_h, first_m, first_s = sorted_slots[0]
    tomorrow = today + datetime.timedelta(days=1)
    return datetime.datetime(tomorrow.year, tomorrow.month, tomorrow.day, first_h, first_m, first_s, tzinfo=CN_TZ)


def wait_until_target(
    target_dt: datetime.datetime,
    advance_ms: int = 80,
    max_wait_seconds: int = 900,
    emit: Callable[[str], None] = print,
    force_now: bool = False,
) -> bool:
    """等待直到目标时刻。

    :param target_dt: 目标时间 (带时区)
    :param advance_ms: 提前毫秒数 (默认 80ms 抢跑以抵消请求网络 RTT)
    :param max_wait_seconds: 最长等待时间 (默认 15 分钟，超过则不等待)
    :param emit: 日志输出函数
    :param force_now: 是否强制立即执行不等待
    :return: True 表示已对准整点时刻，False 表示无需等待或超时
    """
    if force_now:
        emit("强制立即执行模式，跳过定时等待")
        return False

    now = datetime.datetime.now(CN_TZ)
    diff_sec = (target_dt - now).total_seconds()

    # 如果已经在目标时刻附近（比如过去不超过 10 秒），直接执行
    if -10 <= diff_sec <= 0.05:
        emit(f"已到达目标场次时刻 {target_dt.strftime('%H:%M:%S')}，立即发起请求")
        return True

    # 如果距离目标太远（超过预热等待窗口，如 > 15 分钟），或者已经严重过期
    if diff_sec > max_wait_seconds or diff_sec < -10:
        target_str = target_dt.strftime("%H:%M:%S")
        if diff_sec > max_wait_seconds:
            emit(f"目标场次为 {target_str}，距当前还有 {int(diff_sec // 60)} 分钟（超过预热等待窗口），按当前状态执行")
        else:
            emit(f"当前场次已结束（目标 {target_str} 已过），按当前状态执行")
        return False

    target_str = target_dt.strftime("%H:%M:%S")
    emit(f"[对时预热] 账号准备完毕，目标场次时刻为 {target_str}，剩余等待 {diff_sec:.1f} 秒...")

    # 阶段 1: 粗粒度等待 (留出最后 2 秒)
    while True:
        now = datetime.datetime.now(CN_TZ)
        remaining = (target_dt - now).total_seconds()
        if remaining <= 2.0:
            break
        # 每隔 1 秒检测一次
        sleep_chunk = min(1.0, remaining - 2.0)
        time.sleep(sleep_chunk)

    # 阶段 2: 细粒度自旋对齐 (考虑提前量 advance_ms)
    advance_sec = advance_ms / 1000.0
    while True:
        now = datetime.datetime.now(CN_TZ)
        remaining = (target_dt - now).total_seconds()
        if remaining <= advance_sec:
            break
        # 极短 sleep
        if remaining > 0.05:
            time.sleep(0.01)
        else:
            time.sleep(0.001)

    emit(f"[对时就绪] 目标时刻 {target_str} 到达（提前 {advance_ms}ms 触发），并发冲刺请求！")
    return True
