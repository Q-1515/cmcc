"""AI 自适应自动调度：账号验证码激活后自动接管全部任务，无需手动添加定时任务。

核心思路：
1. 按任务类型给出初始节奏（签到每日一次、可重复活动每 6 小时、秒杀对齐整点）。
2. 每次运行结束解析日志信号（成功/已领过/限频/凭证失效/超时/活动下线），
   用指数退避 + 时段成功率学习动态调整下一次运行时间与周期。
3. 首轮错峰分批，避免并发探针触发移动网关限流。
"""

import datetime
import json
import random
import re
import threading
import time

from core import _account_has, load_tasks, now_iso, read_log, task_applicable, task_config_state
from runner import TaskError

# 这些聚合卡由独立卡覆盖，AI 托管不重复执行；秒杀单独按整点计算
AUTO_EXCLUDE = {"full_run", "daily_sign", "ext_unified_seckill", "ext_yuri_run_all"}

PRIZE_RE = re.compile(r"\[\[PRIZE\]\]")
SIGNALS = [
    ("rate_limit", re.compile(r"429|限流|频繁|稍后再试|请稍后|系统繁忙|服务繁忙|WAF|风控|502|503|504|"
                              r"gateway|网关|连接被重置|Connection reset|too many requests|访问过于频繁", re.I)),
    ("stale_cookie", re.compile(r"Cookie\s*失效|登录票据已失效|biz_token.{0,12}失效|"
                                r"phone\(tok\).{0,12}失效|[- ]516\b", re.I)),
    ("not_applicable", re.compile(r"仅限.{0,12}号码|省份不支持|号码所在省份|非北京|当前.{0,6}不支持|"
                                  r"不适用于当前账号|当前账号不适用", re.I)),
    ("unconfigured", re.compile(r"未配置环境变量|缺少.{0,14}(cookie|凭证|token|环境变量|bearer|配置)|"
                                r"没有可用.{0,8}(bearer|token|配置)|找不到配置|需配置|需要重新抓包|"
                                r"请先导入抓包|未配置", re.I)),
    ("expired", re.compile(r"401|token\s*(失效|无效|过期)|登录已过期|未登录|请重新登录|凭证失效|"
                           r"session\s*(失效|过期)|未授权|unauthorized|auth fail|invalid token", re.I)),
    ("not_eligible", re.compile(r"无资格|已领取|已参与|已参加|已签到|今日已|活动已结束|活动下线|"
                                r"未开始|不存在|不支持|无权限|省份|未找到活动|没有可领|HAVE_NEW_OUT_TIME|"
                                r"当前无可用口令|已过期|不满足|跳过|无活动|已兑完|已抢完", re.I)),
    ("timeout", re.compile(r"超时|Timeout|timed out", re.I)),
]
PARTIAL_RE = re.compile(r"任务\s*\d+/\d+")
PRIZE_WORDS = re.compile(r"\[\[PRIZE\]\]|中奖|领取成功|签到成功|获得\d|抽中|兑换成功|发放成功")


def _dt(text=None):
    if not text:
        return datetime.datetime.now().astimezone()
    try:
        val = datetime.datetime.fromisoformat(text)
        return val if val.tzinfo else val.astimezone()
    except ValueError:
        return datetime.datetime.now().astimezone()


def _iso(dt):
    return dt.astimezone().isoformat(timespec="seconds")


def _plus_minutes(dt, minutes, jitter=0):
    return dt + datetime.timedelta(minutes=minutes + (random.uniform(0, jitter) if jitter else 0))


def fmt_period(minutes):
    minutes = int(minutes or 0)
    if minutes < 60:
        return f"{minutes} 分钟"
    if minutes < 1440:
        return f"{minutes / 60:.1f} 小时".replace(".0 ", " ")
    return f"{minutes / 1440:.1f} 天".replace(".0 ", " ")


def _cmcc_of(account):
    try:
        extra = json.loads(account.get("extra") or "{}")
    except ValueError:
        extra = {}
    return extra, (extra.get("cmcc") or {})


def _need_sms(account):
    _, cmcc = _cmcc_of(account)
    return bool(cmcc.get("need_sms"))


def classify_signal(summary, log_text, ok):
    """把运行摘要与日志尾部归类为可执行的调度信号。"""
    tail = (log_text or "")[-6000:]
    text = (summary or "") + "\n" + tail
    if ok:
        if PRIZE_RE.search(tail) or PRIZE_WORDS.search(summary or ""):
            return "prize"
        if re.search(r"今日已|已领取|已参与|已签到|跳过|无资格|活动已结束|不支持|非北京", text):
            return "already_done"
        return "success"
    for name, pattern in SIGNALS:
        if pattern.search(summary or ""):
            return name
    for name, pattern in SIGNALS:
        if pattern.search(tail):
            return name
    if PARTIAL_RE.search(summary or ""):
        return "partial"
    return "error"


def task_cadence(task):
    """按任务属性给出 (kind, 基础周期分钟, 最小, 最大, 首选时段)。"""
    tid = task["id"]
    group = task.get("group")
    name = task.get("name") or ""
    if "seckill" in tid or "秒杀" in name:
        return "seckill", 1440, 720, 10080, -1
    if tid == "refresh_ticket" or tid == "ext_unified_flow":
        return "ops", 60, 30, 240, -1
    if group == "ops":
        return "ops", 720, 360, 1440, 3
    if tid in ("seed", "lingxi_welfare", "lingxi_words", "ebean_shop", "lucky_wheel",
               "ext_unified_extra", "ext_unified_seed", "ext_unified_gold"):
        return "periodic", 360, 180, 1440, -1
    if tid.startswith("ext_yuri_") or tid.startswith("ext_unified_"):
        return "external", 720, 360, 2880, -1
    if "口令" in name or "转盘" in name or "寻宝" in name:
        return "periodic", 360, 180, 1440, -1
    return "daily", 1440, 720, 4320, -1


def _next_seckill(task, now):
    """秒杀任务自动对齐固定整点，提前 2 秒触发（周三 08:00 / 周六 10、12、14 点 / 每日 10:00）。"""
    tid = task["id"]
    if tid == "seckill_wed":
        days, hour = {2}, 8      # 周三
    elif tid == "seckill_hs_1000":
        days, hour = {5}, 10     # 周六
    elif tid == "seckill_hs_1200":
        days, hour = {5}, 12
    elif tid == "seckill_hs_1400":
        days, hour = {5}, 14
    elif tid == "aigou_seckill":
        days, hour = set(range(7)), 10
    else:
        days, hour = set(range(7)), 10
    for step in range(15):
        day = now + datetime.timedelta(days=step)
        if day.weekday() in days:
            target = day.replace(hour=hour, minute=0, second=0, microsecond=0) - datetime.timedelta(seconds=2)
            if target > now + datetime.timedelta(seconds=10):
                return target
    return now + datetime.timedelta(days=1)


class AutoScheduler:
    def __init__(self, db, runner, hub, notify=None):
        self.db = db
        self.runner = runner
        self.hub = hub
        self.notify = notify
        self._lock = threading.RLock()
        self._alerted_accounts = set()
        self._last_sync = 0.0
        self._last_prune = 0.0
        self._last_tick = 0.0
        self.sync_all(bootstrap=True)

    # ---------------------------------------------------------------- 初始化 / 同步
    def sync_all(self, bootstrap=False):
        with self._lock:
            accounts = [a for a in self.db.list_accounts(with_secrets=True) if a["enabled"]]
            for account in accounts:
                if not _need_sms(account) and (account.get("app_token") or account.get("session_token")):
                    self.sync_account(account["id"], bootstrap=bootstrap)
            self._last_sync = time.monotonic()

    def sync_account(self, account_id, bootstrap=False):
        """账号激活后按适用性生成计划：适用活动自动托管，不适用活动标记跳过。"""
        account = self.db.get_account(account_id)
        if not account or not account["enabled"] or _need_sms(account):
            return 0
        config = load_tasks()
        switches = self.db.account_task_map(account_id)
        existing = {p["task_id"]: p for p in self.db.list_auto_plans(account_id)}
        visible_tasks = []
        for task in config["tasks"]:
            tid = task["id"]
            if task.get("internal") or tid in AUTO_EXCLUDE:
                continue
            ok, _ = task_config_state(task)
            if not ok:
                continue
            visible_tasks.append(task)

        now = datetime.datetime.now().astimezone()
        created = 0
        slot_idx = 0
        for task in visible_tasks:
            tid = task["id"]
            applicable, reason = task_applicable(account, task)
            user_on = switches.get(tid, True)
            active_ok = applicable and user_on
            if applicable and not user_on:
                reason = "未对该账号启用"
            plan = existing.get(tid)
            if plan:
                if active_ok:
                    if plan["last_signal"] == "skipped" and not plan["enabled"]:
                        kind, base, lo, hi, hour = task_cadence(task)
                        nxt = _next_seckill(task, now) if kind == "seckill" else self._first_slot(slot_idx, now)
                        self.db.upsert_auto_plan({
                            **plan, "enabled": 1, "kind": kind, "interval_min": plan["base_interval"] or base,
                            "next_run": _iso(nxt), "last_signal": "", "note": "账号已适用，恢复自动托管",
                            "updated_at": now_iso(),
                        })
                        slot_idx += 1
                        created += 1
                    elif bootstrap and _dt(plan["next_run"]) < now - datetime.timedelta(minutes=30):
                        nxt = self._first_slot(slot_idx, now)
                        self.db.upsert_auto_plan({**plan, "next_run": _iso(nxt), "updated_at": now_iso()})
                        slot_idx += 1
                    continue
                # 不再适用或账号已停用：停用并说明原因
                if plan["enabled"] or plan["last_signal"] != "skipped":
                    self.db.upsert_auto_plan({
                        **plan, "enabled": 0, "last_signal": "skipped",
                        "note": ("不适用：" if not applicable else "已停用：") + reason,
                        "updated_at": now_iso(),
                    })
                continue
            kind, base, lo, hi, hour = task_cadence(task)
            if not active_ok:
                self.db.upsert_auto_plan({
                    "account_id": account_id, "task_id": tid, "enabled": 0, "kind": kind,
                    "interval_min": base, "base_interval": base, "min_interval": lo, "max_interval": hi,
                    "preferred_hour": hour, "next_run": _iso(now), "last_run": "", "last_status": "",
                    "last_signal": "skipped", "streak": 0, "runs_count": 0, "ok_count": 0,
                    "hourly_stats": "{}",
                    "note": ("不适用：" if not applicable else "已停用：") + reason,
                    "updated_at": now_iso(),
                })
                continue
            history = self._history_hint(tid)
            if kind == "seckill":
                nxt = _next_seckill(task, now)
            elif bootstrap:
                nxt = self._first_slot(slot_idx, now)
            else:
                nxt = _plus_minutes(now, 5 + slot_idx % 10, 3)
            slot_idx += 1
            plan = {
                "account_id": account_id,
                "task_id": tid,
                "enabled": 1,
                "kind": kind,
                "interval_min": history.get("interval") or base,
                "base_interval": base,
                "min_interval": lo,
                "max_interval": hi,
                "preferred_hour": hour,
                "next_run": _iso(nxt),
                "last_run": history.get("last_run") or "",
                "last_status": history.get("last_status") or "",
                "last_signal": history.get("last_signal") or "",
                "streak": history.get("streak") or 0,
                "runs_count": history.get("runs_count") or 0,
                "ok_count": history.get("ok_count") or 0,
                "hourly_stats": json.dumps(history.get("hourly", {}), ensure_ascii=False),
                "note": "已由 AI 自动托管" if not history.get("last_signal") else "已学习历史运行日志",
                "updated_at": now_iso(),
            }
            self.db.upsert_auto_plan(plan)
            created += 1
        # 清理已下线 / 已归为运维工具的历史计划
        keep = {t["id"] for t in visible_tasks}
        for tid in [x for x in existing if x not in keep]:
            self.db.execute("DELETE FROM auto_plans WHERE account_id=? AND task_id=?", (account_id, tid))
        return created

    @staticmethod
    def _first_slot(idx, now):
        """首轮错峰：前 4 个 1~4 分钟，其余按 8~50 分钟铺开，避免瞬间高并发。"""
        if idx < 4:
            return now + datetime.timedelta(minutes=1 + idx + random.uniform(0, 0.5))
        bucket = (idx - 4) // 3
        return now + datetime.timedelta(minutes=8 + bucket * 2.5 + random.uniform(0, 1.5))

    def _history_hint(self, task_id):
        """从数据库历史运行记录学习初始周期与最佳时段。"""
        rows = self.db.list_runs(limit=200, task_id=task_id)
        rows = rows[:40]
        if not rows:
            return {}
        hourly = {}
        ok_count = 0
        last_signal = ""
        streak = 0
        for row in reversed(rows):
            try:
                moment = _dt(row.get("ended_at") or row.get("queued_at"))
                hour = str(moment.hour)
            except Exception:
                continue
            bucket = hourly.setdefault(hour, [0, 0])
            bucket[1] += 1
            ok = row["status"] == "success"
            if ok:
                bucket[0] += 1
                ok_count += 1
            if row is rows[-1] or row["id"] == rows[-1]["id"]:
                last_signal = classify_signal(row.get("summary") or "", "", ok)
                streak = 1
                for prev in reversed(rows[:-1]):
                    sig = classify_signal(prev.get("summary") or "", "", prev["status"] == "success")
                    if sig == last_signal:
                        streak += 1
                    else:
                        break
        rate = ok_count / len(rows)
        kind, base, lo, hi, _ = task_cadence({"id": task_id, "name": "", "group": ""})
        interval = base
        if rate < 0.35:
            interval = min(hi, int(base * 1.6))
        if last_signal == "rate_limit":
            interval = min(hi, int(base * 1.8))
        elif last_signal == "not_eligible":
            interval = min(hi, int(base * 2.0))
        # 签到类最多放宽到 28 小时，保证每天至少执行一次，不漏签到窗口
        cap = {"daily": 1680, "periodic": 720, "external": 1440, "ops": 720, "seckill": 1440}.get(kind, 1440)
        interval = min(cap, interval)
        return {
            "hourly": hourly, "last_signal": last_signal, "streak": streak,
            "runs_count": len(rows), "ok_count": ok_count, "interval": interval,
            "last_run": rows[-1].get("ended_at") or rows[-1].get("queued_at") or "",
            "last_status": rows[-1]["status"],
        }

    # ---------------------------------------------------------------- 到期触发
    def tick(self, now=None):
        if time.monotonic() - self._last_tick < 0.45:
            return
        self._last_tick = time.monotonic()
        settings = self.db.get_settings()
        if not settings.get("auto_enabled", 1):
            return
        now = now or datetime.datetime.now().astimezone()
        stamp = _iso(now)
        if time.monotonic() - self._last_sync > 600:
            self.sync_all()
        if time.monotonic() - self._last_prune > 3600:
            self._prune()
            self._last_prune = time.monotonic()

        accounts = {a["id"]: a for a in self.db.list_accounts(with_secrets=True)}
        tasks = {t["id"]: t for t in load_tasks()["tasks"]}
        due = self.db.query("SELECT * FROM auto_plans WHERE enabled=1 AND next_run<=? ORDER BY next_run", (stamp,))
        queue_limit = max(4, int(settings.get("auto_batch_size") or 3) * 3)
        for plan in due:
            account = accounts.get(plan["account_id"])
            if not account or not account["enabled"]:
                self.db.execute("DELETE FROM auto_plans WHERE account_id=? AND task_id=?",
                                (plan["account_id"], plan["task_id"]))
                continue
            if _need_sms(account):
                self._handle_need_sms(account)
                continue
            task = tasks.get(plan["task_id"])
            if not task:
                continue
            ready, _ = task_config_state(task)
            if not ready or not all(_account_has(account, f) for f in (task.get("requires") or [])):
                self.db.upsert_auto_plan({**plan, "next_run": _iso(now + datetime.timedelta(minutes=30)),
                                          "note": "等待凭证就绪，30 分钟后重试", "updated_at": now_iso()})
                continue
            if self.runner.queue.qsize() >= queue_limit:
                self.db.upsert_auto_plan({**plan, "next_run": _iso(now + datetime.timedelta(minutes=3)),
                                          "updated_at": now_iso()})
                continue
            # 临时顺延防止下次 tick 重复入队；运行结束后由 _adapt_one 按日志信号精确设定下一周期
            interval = int(plan["interval_min"] or plan["base_interval"] or 1440)
            self.db.upsert_auto_plan({**plan, "next_run": _iso(now + datetime.timedelta(minutes=180)),
                                      "updated_at": now_iso()})
            try:
                self.runner.enqueue(task["id"], [account["id"]])
                self.hub.publish({"type": "system",
                                  "message": f"AI 自动触发 {task['name']} · 当前周期 {fmt_period(interval)}"})
            except TaskError as exc:
                self.db.upsert_auto_plan({**plan,
                                          "next_run": _iso(now + datetime.timedelta(minutes=30)),
                                          "note": f"自动触发失败：{exc}", "updated_at": now_iso()})
                self._alerted_accounts.discard(account["id"] + ":task")

    def _handle_need_sms(self, account):
        key = account["id"] + ":sms"
        if key in self._alerted_accounts:
            return
        self._alerted_accounts.add(key)
        self.db.execute("UPDATE auto_plans SET enabled=0, note='等待短信验证码恢复' WHERE account_id=?",
                        (account["id"],))
        if self.notify:
            self.notify.send_event(self.db, "alert", "自动续期中断，需要验证码",
                                   f"账号 {account.get('phone') or account['name']} 的自动调度已暂停，"
                                   "收一次短信验证码即可恢复全部任务。", self.hub)

    def _prune(self):
        """删除已下线/不可用任务计划，避免无效触发。"""
        tasks = {t["id"]: t for t in load_tasks()["tasks"]}
        for plan in self.db.list_auto_plans():
            if plan["task_id"] not in tasks:
                self.db.execute("DELETE FROM auto_plans WHERE account_id=? AND task_id=?",
                                (plan["account_id"], plan["task_id"]))

    # ---------------------------------------------------------------- 运行后自适应
    def on_run_finished(self, run_row, task, account):
        """每次运行结束由 Runner 回调：解析日志 -> 调整周期与时段 -> 记录 AI 决策。"""
        if not run_row:
            return
        if account:
            plan = self.db.get_auto_plan(account["id"], task["id"])
            if plan:
                self._adapt_one(run_row, task, account["id"], plan)
            return
        # 通用任务（per_account=False）没有绑定账号，应用到所有启用该任务的托管计划
        for plan in self.db.list_auto_plans():
            if plan["task_id"] == task["id"] and plan["enabled"]:
                self._adapt_one(run_row, task, plan["account_id"], plan)

    def _adapt_one(self, run_row, task, aid, plan):
        ok = run_row["status"] == "success"
        log_text = ""
        try:
            log_text = read_log(run_row, limit_bytes=12000)
        except Exception:
            pass
        signal = classify_signal(run_row.get("summary") or "", log_text, ok)
        before = int(plan["interval_min"] or plan["base_interval"])
        lo, hi = int(plan["min_interval"]), int(plan["max_interval"])
        base = int(plan["base_interval"])
        interval = before
        streak = int(plan["streak"] or 0) + 1 if signal == plan["last_signal"] else 1
        now = datetime.datetime.now().astimezone()
        reason = ""
        disabled = False

        if signal in ("success", "prize"):
            if streak >= 3:
                interval = max(lo, int(before * 0.9))
                reason = f"连续 {streak} 次成功且稳定，周期由 {fmt_period(before)} 收紧至 {fmt_period(interval)}，避免错过奖励窗口"
            elif plan["kind"] == "daily":
                interval = min(1680, max(lo, int(before * 1.1)))
                reason = "每日签到类保持一天一次的稳定节奏并错峰"
            else:
                interval = min(hi, int(before * 1.25))
                reason = ("检测到奖励/中奖，保持稳态并错峰" if signal == "prize"
                          else "执行成功，适度拉长周期减少无意义重复请求")
        elif signal == "already_done":
            interval = min(1680 if plan["kind"] == "daily" else hi, int(before * 1.18))
            reason = "日志显示今日已领取/已跳过，按日周期错峰安排下一轮"
        elif signal == "not_applicable":
            interval = hi
            disabled = True
            reason = "日志显示当前账号不适用该活动，AI 已自动停用，不再占用执行队列"
        elif signal == "unconfigured":
            interval = min(hi, max(4320, int(before * 2)))
            if streak >= 2:
                disabled = True
                reason = "该活动需要额外专属凭证且连续未配置，AI 已自动停用"
            else:
                reason = "缺少活动专属凭证，暂缓执行并等待配置后再启用"
        elif signal == "partial":
            interval = min(1680 if plan["kind"] == "daily" else hi, max(before, int(before * 1.1)))
            reason = "本次部分完成（有分项未达标），按日节奏继续跟进"
        elif signal == "rate_limit":
            interval = min(hi, int(before * 1.8 + 20))
            reason = f"识别到限频/风控信号（连续 {streak} 次），指数退避并错峰，降低触发概率"
        elif signal == "stale_cookie":
            interval = min(hi, max(1440, int(before * 2.0)))
            if streak >= 2:
                interval = min(hi, 4320)
            reason = "旧 H5 会话 Cookie 失效，自动续期无法覆盖，转入低频探活减少失败噪音"
        elif signal == "expired":
            interval = max(30, min(240, int(before * 0.5)))
            reason = "凭证失效，缩短重试间隔并等待保活续期"
        elif signal == "not_eligible":
            interval = min(hi, int(before * 2.0))
            if streak >= 3:
                interval = min(4320, max(interval, 2880))
            reason = "活动已下线/不满足条件，转入低频探活"
        elif signal == "timeout":
            interval = min(hi, int(before * 1.5 + 15))
            reason = "任务超时，拉长间隔并避开高峰时段"
        else:
            interval = min(hi, int(before * 1.4 + 10))
            reason = "运行失败，自动降频并等待下一轮重试"

        # 时段学习：成功小时加权，选成功率最高的小时作为长期首选时段
        hourly = {}
        try:
            hourly = json.loads(plan.get("hourly_stats") or "{}")
        except ValueError:
            hourly = {}
        hour_key = str(now.hour)
        bucket = hourly.setdefault(hour_key, [0, 0])
        bucket[1] += 1
        if ok:
            bucket[0] += 1
        preferred = int(plan.get("preferred_hour") or -1)
        if interval >= 720 and sum(v[1] for v in hourly.values()) >= 3:
            ranked = sorted(((v[0] / v[1], v[1], int(h)) for h, v in hourly.items()
                             if v[1] >= 2 and 6 <= int(h) <= 23), reverse=True)
            if ranked and ranked[0][0] >= 0.6:
                preferred = ranked[0][2]
                reason += f"；历史成功率最高的活跃时段为 {preferred}:00"

        next_at = self._compute_next(plan, task, now, interval, signal, preferred)
        if disabled:
            next_at = now + datetime.timedelta(days=365)
        updated = {
            **plan,
            "enabled": 0 if disabled else plan["enabled"],
            "interval_min": interval,
            "preferred_hour": preferred,
            "next_run": _iso(next_at),
            "last_run": now_iso(),
            "last_status": run_row["status"],
            "last_signal": signal,
            "streak": streak,
            "runs_count": int(plan["runs_count"] or 0) + 1,
            "ok_count": int(plan["ok_count"] or 0) + (1 if ok else 0),
            "hourly_stats": json.dumps(hourly, ensure_ascii=False),
            "note": reason,
            "updated_at": now_iso(),
        }
        self.db.upsert_auto_plan(updated)
        self.db.add_ai_decision({
            "account_id": aid, "task_id": task["id"], "task_name": task["name"],
            "signal": signal, "before_interval": before, "after_interval": interval,
            "next_run": _iso(next_at), "reason": reason, "created_at": now_iso(),
        })
        self.hub.publish({"type": "ai", "task_id": task["id"], "signal": signal,
                          "before": before, "after": interval, "reason": reason,
                          "disabled": disabled})

        if self.notify:
            settings = self.db.get_settings()
            if signal == "expired" or (signal == "rate_limit" and streak >= 3):
                self.notify.send_event(self.db, "alert", f"AI 调度已自动调整：{task['name']}",
                                       f"{reason}\n下次运行：{_iso(next_at)}", self.hub)
            elif settings.get("notify_on_ai") and interval != before:
                self.notify.send_event(self.db, "ai", f"AI 调度调整：{task['name']}",
                                       f"{reason}\n下次运行：{_iso(next_at)}", self.hub)

    def _compute_next(self, plan, task, now, interval, signal, preferred=None):
        if plan["kind"] == "seckill":
            return _next_seckill(task, now)
        raw_hour = plan.get("preferred_hour") if preferred is None else preferred
        try:
            hour = int(raw_hour)
        except (TypeError, ValueError):
            hour = -1
        if interval >= 720 and 0 <= hour <= 23:
            jitter_min = random.randint(0, 45)
            target = now + datetime.timedelta(minutes=interval)
            target = target.replace(hour=hour, minute=0, second=0, microsecond=0) + datetime.timedelta(minutes=jitter_min)
            if target <= now + datetime.timedelta(minutes=20):
                target += datetime.timedelta(days=1)
            return target
        jitter = min(25, max(3, interval * 0.06))
        if signal == "rate_limit":
            jitter = min(45, max(10, interval * 0.1))
        return _plus_minutes(now, interval, jitter)

    # ---------------------------------------------------------------- 前端数据
    def planner_views(self, account_id=None):
        tasks = {t["id"]: t for t in load_tasks()["tasks"]}
        accounts = {a["id"]: a for a in self.db.list_accounts()}
        out = []
        for p in self.db.list_auto_plans(account_id):
            task = tasks.get(p["task_id"])
            account = accounts.get(p["account_id"])
            if not task:
                continue
            out.append({
                "account_id": p["account_id"],
                "account_name": (account or {}).get("name") or p["account_id"],
                "task_id": p["task_id"],
                "task_name": task["name"],
                "group": task.get("group"),
                "kind": p["kind"],
                "enabled": bool(p["enabled"]),
                "interval_min": p["interval_min"],
                "base_interval": p["base_interval"],
                "preferred_hour": p["preferred_hour"],
                "next_run": p["next_run"],
                "last_run": p["last_run"],
                "last_status": p["last_status"],
                "last_signal": p["last_signal"],
                "streak": p["streak"],
                "runs_count": p["runs_count"],
                "ok_count": p["ok_count"],
                "note": p["note"],
            })
        return out

    def insights(self, account_id=None):
        plans = self.planner_views(account_id)
        decisions = self.db.list_ai_decisions(limit=40, account_id=account_id)
        enabled = [p for p in plans if p["enabled"]]
        all_enabled = [p for p in self.planner_views() if p["enabled"]]
        signals = {}
        for p in plans:
            if p["last_signal"]:
                signals[p["last_signal"]] = signals.get(p["last_signal"], 0) + 1
        now = datetime.datetime.now().astimezone()
        upcoming = sorted(enabled, key=lambda x: x["next_run"])[:8]
        return {
            "enabled": bool(self.db.get_settings().get("auto_enabled", 1)),
            "total_plans": len(plans),
            "active_plans": len(enabled),
            "all_active_plans": len(all_enabled),
            "skipped_plans": len([p for p in plans if not p["enabled"]]),
            "decisions_today": sum(1 for d in decisions if str(d["created_at"]).startswith(now.strftime("%Y-%m-%d"))),
            "ok_rate": round(100 * sum(p["ok_count"] for p in plans) / max(1, sum(p["runs_count"] for p in plans))),
            "signals": signals,
            "upcoming": upcoming,
            "decisions": decisions,
            "plans": plans,
        }

    def set_plan(self, account_id, task_id, **fields):
        plan = self.db.get_auto_plan(account_id, task_id)
        if not plan:
            raise TaskError("自动计划不存在")
        plan.update({k: v for k, v in fields.items() if k in ("enabled", "interval_min", "note")})
        if "interval_min" in fields:
            plan["interval_min"] = max(15, min(10080, int(fields["interval_min"])))
            plan["next_run"] = _iso(datetime.datetime.now().astimezone() +
                                    datetime.timedelta(minutes=plan["interval_min"]))
        plan["updated_at"] = now_iso()
        self.db.upsert_auto_plan(plan)
        return plan

    def resync(self, account_id=None):
        if account_id:
            self.sync_account(account_id, bootstrap=False)
        else:
            self.sync_all(bootstrap=False)
        return self.insights(account_id)
