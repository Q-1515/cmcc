"""执行层：脚本/HTTP 执行器、任务队列、取消、定时与一次性对时。"""

import datetime
import json
import os
import queue
import signal
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core import BASE_DIR, VERSION, load_tasks, now_iso

PRIZE_RE = re.compile(r"^\[\[PRIZE\]\]\s*(\{.*\})\s*$")
SUMMARY_RE = re.compile(r"^\[\[SUMMARY\]\]\s*(.+)\s*$")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


class TaskError(Exception):
    """可预期的任务错误，直接展示给用户。"""


# ---------------------------------------------------------------- 渲染与工具


def _context(task, account):
    extra = {}
    if account:
        try:
            extra = json.loads(account.get("extra") or "{}")
        except ValueError:
            extra = {}
    return {
        "task_id": task["id"],
        "account_id": (account or {}).get("id") or "",
        "phone": (account or {}).get("phone") or "",
        "app_token": (account or {}).get("app_token") or "",
        "session_token": (account or {}).get("session_token") or "",
        "coc3_ticket": (account or {}).get("coc3_ticket") or "",
        "extra": extra,
    }


def render(text, ctx):
    missing = []

    def sub(match):
        key = match.group(1)
        if key.startswith("extra."):
            value = ctx["extra"].get(key[6:])
        else:
            value = ctx.get(key)
        if value in (None, ""):
            missing.append(key)
            return ""
        return str(value)

    out = PLACEHOLDER_RE.sub(sub, text)
    if missing:
        raise TaskError("缺少凭证/参数：" + "、".join(sorted(set(missing))))
    return out


def _pick(data, path):
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


# ---------------------------------------------------------------- 执行器


def exec_script(task, account, settings, emit, on_prize, cancel, register_proc):
    spec = task["executor"]
    script = (BASE_DIR / str(spec.get("script") or "")).resolve()
    if not str(script).startswith(str(BASE_DIR)):
        raise TaskError("脚本路径越界")
    if not script.exists():
        raise TaskError(f"脚本未就绪：{spec.get('script')}（放入项目目录后重试）")

    ctx = _context(task, account)
    args = [render(str(a), ctx) for a in (spec.get("args") or [])]
    python = str(settings.get("python") or "python3")
    cmd = [python, str(script)] + args

    env = os.environ.copy()
    env.update(
        {
            "ACCOUNT_PHONE": ctx["phone"],
            "ACCOUNT_APP_TOKEN": ctx["app_token"],
            "ACCOUNT_SESSION_TOKEN": ctx["session_token"],
            "QWHD_SESSION_TOKEN": ctx["session_token"],
            "PANEL_ACCOUNT_ID": ctx["account_id"],
            "ACCOUNT_ID": ctx["account_id"],
            "ACCOUNT_COC3_TICKET": ctx["coc3_ticket"],
            "ACCOUNT_EXTRA": json.dumps(ctx["extra"], ensure_ascii=False),
            "PANEL_RUN": "1",
            "PANEL_TASK_ID": task["id"],
            "PANEL_VERSION": VERSION,
        }
    )

    emit(f"$ {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    register_proc(proc)

    timeout = int(task.get("timeout") or settings.get("task_timeout") or 600)
    killed = {"timeout": False}

    def _timeout_guard():
        if proc.poll() is None:
            killed["timeout"] = True
            proc.kill()

    guard = threading.Timer(timeout, _timeout_guard)
    guard.daemon = True
    guard.start()

    summary = ""
    tail_lines = []
    try:
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            tail_lines.append(line)
            if len(tail_lines) > 60:
                tail_lines.pop(0)
            emit(line)
            prize = PRIZE_RE.match(line)
            if prize:
                try:
                    payload = json.loads(prize.group(1))
                except ValueError:
                    payload = {"title": prize.group(1)}
                on_prize(payload)
                continue
            mark = SUMMARY_RE.match(line)
            if mark:
                summary = mark.group(1)
            if cancel.is_set():
                proc.kill()
                break
    finally:
        guard.cancel()
        code = proc.wait()
        register_proc(None)

    if cancel.is_set():
        return False, "已取消", code, True
    if killed["timeout"]:
        return False, f"超时（>{timeout}s）已终止", code, False
    if code == 0:
        return True, summary or "执行完成（退出码 0）", code, False
    return False, summary or _extract_error(tail_lines, code), code, False


def _extract_error(lines, code):
    """失败且脚本未输出 [[SUMMARY]] 时，从尾部日志提取真正原因，避免只显示退出码。"""
    strong = re.compile(r"\[ERROR\]|\[失败\]|RuntimeError:|ApiError:|Exception:|Error:|"
                        r"error:|失败:|异常:|usage:|没有 profile|缺少|未配置|未找到")
    # 限频/回落类 WARNING 只是过程提示，不是最终失败原因
    noise = ("autoLogin 现签失败", "jwt 续期失败", "auto_refresh_token", "跳过现签")
    for line in reversed(lines):
        clean = re.sub(r"^\d{2}:\d{2}:\d{2}\s*", "", line).strip()
        if clean and strong.search(clean) and not any(n in clean for n in noise):
            return clean[:180]
    for line in reversed(lines):
        clean = re.sub(r"^\d{2}:\d{2}:\d{2}\s*", "", line).strip()
        if clean and not clean.startswith(("$ ", "[external]", "[开始]", "[failed]", "  File ")) \
                and not any(n in clean for n in noise):
            return clean[:180]
    return f"执行失败（退出码 {code}）"


def exec_http(task, account, settings, emit, on_prize, cancel):
    spec = task["executor"]
    ctx = _context(task, account)

    url = render(str(spec.get("url") or ""), ctx)
    if not url:
        raise TaskError("接口未配置")
    method = str(spec.get("method") or "GET").upper()
    headers = {k: render(str(v), ctx) for k, v in (spec.get("headers") or {}).items()}
    body = spec.get("body")
    data = None
    if body not in (None, "", {}):
        text = render(json.dumps(body, ensure_ascii=False), ctx)
        data = text.encode("utf-8")
        headers.setdefault("Content-Type", "application/json")

    timeout = int(task.get("timeout") or settings.get("task_timeout") or 600)
    timeout = min(max(timeout, 5), 120)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    emit(f"{method} {url}")

    tls = spec.get("tls") or {}
    if tls.get("legacy_renegotiation"):
        context = ssl.create_default_context()
        if hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            context.options |= ssl.OP_LEGACY_SERVER_CONNECT
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
        emit("TLS：已按任务配置启用旧式重协商")
    else:
        opener = urllib.request.build_opener()

    started = time.monotonic()
    status, payload = 0, b""
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.status
            payload = resp.read(200000)
    except urllib.error.HTTPError as exc:
        status = exc.code
        payload = exc.read(200000)
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        if "UNSAFE_LEGACY_RENEGOTIATION" in reason:
            raise TaskError(
                "该站点需要旧式 TLS 重协商：在任务 executor 里加 \"tls\": {\"legacy_renegotiation\": true}"
            ) from None
        raise TaskError(f"请求失败：{exc.reason}") from exc
    except TimeoutError:
        raise TaskError(f"请求超时（{timeout}s）") from None

    cost = int((time.monotonic() - started) * 1000)
    emit(f"← {status}（{cost} ms，{len(payload)} 字节）")
    text = payload.decode("utf-8", "replace")
    if text:
        emit(text if len(text) <= 4000 else text[:4000] + "…（已截断）")

    parsed = None
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None

    ok = 200 <= status < 400
    ok_when = spec.get("ok_when") or {}
    if parsed is not None and ok_when.get("path"):
        actual = _pick(parsed, ok_when["path"])
        ok = actual == ok_when.get("equals")
        emit(f"判定条件 {ok_when['path']} = {actual!r}（期望 {ok_when.get('equals')!r}）")

    prize_path = spec.get("prize_path")
    if ok and prize_path and parsed is not None:
        title = _pick(parsed, prize_path)
        if title:
            amount = 0
            if spec.get("prize_amount_path"):
                try:
                    amount = float(_pick(parsed, spec["prize_amount_path"]) or 0)
                except (TypeError, ValueError):
                    amount = 0
            on_prize({"title": str(title), "amount": amount})

    return ok, f"HTTP {status}（{cost} ms）", status, False


# ---------------------------------------------------------------- 定时表达式


def _field_match(field, value):
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_raw = part.split("/", 1)
            try:
                step = max(1, int(step_raw))
            except ValueError:
                step = 1
        if part in ("*", ""):
            low, high = 0, 10 ** 6
        elif "-" in part:
            low_raw, high_raw = part.split("-", 1)
            low, high = int(low_raw), int(high_raw)
        else:
            low = high = int(part)
        if low <= value <= high and (value - low) % step == 0:
            return True
    return False


def cron_match(expr, moment):
    fields = str(expr or "").split()
    if len(fields) != 5:
        return False
    minute, hour, dom, month, dow = fields
    cron_dow = (moment.weekday() + 1) % 7  # 0=周日
    try:
        return (
            _field_match(minute, moment.minute)
            and _field_match(hour, moment.hour)
            and _field_match(dom, moment.day)
            and _field_match(month, moment.month)
            and _field_match(dow, cron_dow)
        )
    except ValueError:
        return False


def cron_next(expr, start=None):
    moment = (start or datetime.datetime.now()).replace(second=0, microsecond=0)
    for _ in range(60 * 24 * 8):
        moment += datetime.timedelta(minutes=1)
        if cron_match(expr, moment):
            return moment.astimezone().isoformat(timespec="seconds")
    return ""


# ---------------------------------------------------------------- 队列


def _orphan_pids(needle):
    """找上次面板遗留的子进程：命令行含 needle 且环境带 PANEL_RUN=1（手动跑的不带，不会被误杀）。"""
    proc = Path("/proc")
    if not proc.is_dir():
        return []  # Windows / macOS 本地调试：无 /proc，跳过孤儿回收
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().decode("utf-8", "replace").replace("\0", " ").strip()
            env = (entry / "environ").read_bytes()
        except Exception:
            continue
        if needle in cmd and "python" in cmd and b"PANEL_RUN=1" in env:
            found.append((pid, cmd))
    return found


class Runner:
    def __init__(self, db, hub):
        self.db = db
        self.hub = hub
        self.notify = None
        self.on_finish = None
        self.queue = queue.Queue()
        self._procs = {}
        self._cancels = {}
        self._lock = threading.Lock()
        self._reconcile()
        settings = db.get_settings()
        workers = max(1, min(6, int(settings.get("max_workers") or 1)))
        for index in range(workers):
            thread = threading.Thread(target=self._worker, name=f"worker-{index}", daemon=True)
            thread.start()

    def _reconcile(self):
        """面板重启后收拾残局：上次还挂在 running/queued 的记录标为 interrupted，杀掉遗留孤儿脚本。"""
        scripts = str(Path(__file__).resolve().parent.parent / "scripts")
        for pid, cmd in _orphan_pids(scripts):
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
        try:
            stale = [r for r in self.db.list_runs(limit=500) if r["status"] in ("running", "queued")]
        except Exception:
            stale = []
        for row in stale:
            self.db.update_run(row["id"], status="interrupted", ended_at=now_iso(),
                               summary="面板重启前未结束，已标记中断")
        for row in stale:
            self.hub.publish({"type": "run", "run": self.db.get_run(row["id"])})

    # -- 对外 --
    def tasks_map(self):
        return {task["id"]: task for task in load_tasks()["tasks"]}

    def enqueue(self, task_id, account_ids=None):
        task = self.tasks_map().get(task_id)
        if not task:
            raise TaskError(f"任务不存在：{task_id}")
        from core import _account_has, task_applicable, task_config_state

        ready, reason = task_config_state(task)
        if not ready:
            raise TaskError(reason)
        accounts = self.db.list_accounts(with_secrets=True)
        enabled = [a for a in accounts if a["enabled"]]
        if account_ids:
            enabled = [a for a in enabled if a["id"] in set(account_ids)]
            if not enabled:
                raise TaskError("选中的账号不存在或已停用")

        if task.get("per_account") and enabled:
            usable, reasons = [], []
            for acc in enabled:
                ok, why = task_applicable(acc, task)
                if ok and not self.db.account_task_enabled(acc["id"], task["id"]):
                    ok, why = False, "该账号未启用此任务"
                if ok:
                    usable.append(acc)
                else:
                    reasons.append(why)
            if not usable:
                raise TaskError("；".join(dict.fromkeys(reasons)) or "当前账号不适用该任务")
            enabled = usable
        elif task.get("per_account") and not enabled:
            raise TaskError("请先在「账号」页添加至少一个启用账号")

        if task.get("per_account") and task.get("requires"):
            usable = [a for a in enabled if all(_account_has(a, field) for field in task["requires"])]
            if not usable:
                raise TaskError("没有满足凭证要求的账号，请先在「账号」页补齐 appToken / 活动会话 / 设备档案 / coc3 ticket")
            accounts = usable
        elif task.get("per_account"):
            accounts = enabled
        else:
            accounts = [None]

        run_ids = []
        for account in accounts:
            label = (account["name"] + " " + str(account["phone"])) if account else "通用"
            run_id = self.db.create_run(task["id"], task["name"], account["id"] if account else "", label)
            self.queue.put({"run_id": run_id, "task": task, "account": account})
            self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
            run_ids.append(run_id)
        self.hub.publish({"type": "queue", "pending": self.queue.qsize()})
        return run_ids

    def cancel(self, run_id):
        with self._lock:
            event = self._cancels.get(run_id)
            proc = self._procs.get(run_id)
            row = self.db.get_run(run_id)
            if row and row["status"] == "queued":
                self.db.update_run(run_id, status="canceled", ended_at=now_iso(), summary="排队中已取消")
                canceled_queued = True
            else:
                canceled_queued = False
        if event:
            event.set()
        if proc and proc.poll() is None:
            proc.kill()
        if canceled_queued:
            self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
            return True
        return bool(event or proc)

    # -- 内部 --
    def _emit(self, run_id, line):
        path = None
        row = self.db.get_run(run_id)
        if row:
            path = row.get("log_path")
        if path:
            with self._lock:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        self.hub.publish({"type": "log", "run_id": run_id, "line": line})

    def _register_proc(self, run_id, proc):
        with self._lock:
            if proc is None:
                self._procs.pop(run_id, None)
            else:
                self._procs[run_id] = proc

    def _worker(self):
        while True:
            item = self.queue.get()
            run_id = item["run_id"]
            try:
                row = self.db.get_run(run_id)
                if row and row.get("status") == "canceled":
                    continue
                account = item["account"]
                # 队列可能排队数十分钟，执行前重新读取最新凭证，避免拿到已过期的快照
                if account and account.get("id"):
                    latest = self.db.get_account(account["id"])
                    if latest:
                        account = latest
                self._execute(run_id, item["task"], account)
            except Exception as exc:  # 兜底：任何异常都要落库，不能卡队列
                self._emit(run_id, f"[面板异常] {exc!r}")
                self.db.update_run(
                    run_id, status="failed", ended_at=now_iso(), summary=f"面板异常：{exc}"
                )
                self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
            finally:
                self.queue.task_done()

    def _execute(self, run_id, task, account):
        settings = self.db.get_settings()
        cancel = threading.Event()
        with self._lock:
            row = self.db.get_run(run_id)
            if row and row.get("status") == "canceled":
                return
            self._cancels[run_id] = cancel

        self.db.update_run(run_id, status="running", started_at=now_iso())
        self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
        self._emit(run_id, f"[开始] {task['name']} · {now_iso()}")

        def emit(line):
            self._emit(run_id, line)

        def on_prize(payload):
            title = str(payload.get("title") or payload.get("name") or "奖励")
            amount = payload.get("amount") or 0
            try:
                amount = float(amount)
            except (TypeError, ValueError):
                amount = 0
            label = (f"{account['name']} {account['phone']}" if account else "通用")
            self.db.add_prize(
                run_id, task["id"], task["name"], label, title, amount, str(payload.get("code") or ""),
                account["id"] if account else "",
            )
            self.hub.publish({"type": "prize", "prize": {
                "run_id": run_id, "task_id": task["id"], "account": label,
                "title": title, "amount": amount,
            }})
            if self.notify:
                self.notify.send_event(
                    self.db, "prize", f"中奖啦：{title}",
                    f"任务：{task['name']}\n账号：{label}\n金额：¥{amount:.2f}\n时间：{now_iso()}",
                    self.hub,
                )

        ready, reason = self._config_state(task)
        if not ready:
            self._emit(run_id, f"[未接入] {reason}")
            self.db.update_run(run_id, status="failed", ended_at=now_iso(), summary=reason,
                               exit_code=-1)
            self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
            with self._lock:
                self._cancels.pop(run_id, None)
            return

        kind = task["executor"]["type"]
        try:
            if kind == "script":
                ok, summary, code, canceled = exec_script(
                    task, account, settings, emit, on_prize, cancel,
                    lambda proc, rid=run_id: self._register_proc(rid, proc),
                )
            else:
                ok, summary, code, canceled = exec_http(
                    task, account, settings, emit, on_prize, cancel
                )
        except TaskError as exc:
            self._emit(run_id, f"[失败] {exc}")
            self.db.update_run(run_id, status="failed", ended_at=now_iso(), summary=str(exc),
                               exit_code=-1)
            self.hub.publish({"type": "run", "run": self.db.get_run(run_id)})
            self._notify(task, summary=str(exc), ok=False)
            with self._lock:
                self._cancels.pop(run_id, None)
            return

        status = "canceled" if canceled else ("success" if ok else "failed")
        self._emit(run_id, f"[{status}] {summary}")
        self.db.update_run(
            run_id, status=status, ended_at=now_iso(), exit_code=code, summary=summary
        )
        row = self.db.get_run(run_id)
        self.hub.publish({"type": "run", "run": row})
        with self._lock:
            self._cancels.pop(run_id, None)
        if status != "canceled":
            self._notify(task, summary=summary, ok=status == "success")
        if self.on_finish and status != "canceled":
            try:
                self.on_finish(row, task, account)
            except Exception as exc:
                self._emit(run_id, f"[AI 调度异常] {exc}")

    def _config_state(self, task):
        from core import task_config_state

        return task_config_state(task)

    def _notify(self, task, summary, ok):
        if not self.notify:
            return
        self.notify.send_event(
            self.db, "success" if ok else "failure",
            f"{'成功' if ok else '失败'}：{task['name']}",
            f"{summary}\n时间：{now_iso()}", self.hub,
        )


# ---------------------------------------------------------------- 调度


class Scheduler:
    def __init__(self, db, runner, hub, auto=None):
        self.db = db
        self.runner = runner
        self.hub = hub
        self.auto = auto
        self._stop = threading.Event()
        self._last_minute = ""
        self._last_err_at = 0.0
        thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                if self.auto:
                    self.auto.tick()
                self._tick()
            except Exception as exc:
                now = time.monotonic()
                if now - self._last_err_at > 60:
                    self._last_err_at = now
                    self.hub.publish({"type": "system", "message": f"调度异常：{exc}"})
            # AI 托管与对时任务需要秒级精度，按 0.5s 轮询；cron 只在分钟变化时计算
            self._stop.wait(0.5)

    def _tick(self):
        now = datetime.datetime.now()
        stamp = now.strftime("%Y-%m-%d %H:%M")
        if stamp == self._last_minute:
            self._check_timers(now)
            return
        self._last_minute = stamp

        for row in self.db.list_schedules():
            if not row["enabled"]:
                continue
            if row["last_fire"] == stamp:
                continue
            if not cron_match(row["cron"], now):
                continue
            self.db.mark_fired(row["task_id"], stamp)
            try:
                run_ids = self.runner.enqueue(row["task_id"])
                self.hub.publish(
                    {"type": "system", "message": f"定时触发 {row['task_id']}，共 {len(run_ids)} 个任务"}
                )
            except TaskError as exc:
                self.hub.publish({"type": "system", "message": f"定时触发失败：{exc}"})
        self._check_timers(now)

    def _check_timers(self, now):
        for row in self.db.list_timers():
            if row["status"] != "pending":
                continue
            try:
                fire_at = datetime.datetime.fromisoformat(row["fire_at"])
            except ValueError:
                self.db.update_timer(row["id"], status="invalid")
                continue
            if fire_at.tzinfo is None:
                fire_at = fire_at.astimezone()
            if fire_at > now.astimezone():
                continue
            try:
                account_ids = json.loads(row["account_ids"] or "[]")
                run_ids = self.runner.enqueue(row["task_id"], account_ids or None)
                self.db.update_timer(row["id"], status="fired", fired_at=now_iso())
                self.hub.publish(
                    {"type": "system", "message": f"对时任务已触发 {row['task_id']}（{len(run_ids)} 个）"}
                )
            except TaskError as exc:
                self.db.update_timer(row["id"], status="failed", fired_at=now_iso())
                self.hub.publish({"type": "system", "message": f"对时任务失败：{exc}"})
