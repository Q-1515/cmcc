#!/usr/bin/env python3
"""逐项执行注册任务，保留真实退出码、业务状态与脱敏日志；--execute 才执行。"""

import argparse
import collections
import contextlib
import datetime
import json
import math
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from audit_tasks import (CN_TZ, ROOT, Redactor, context_of, environment,
                         missing_credentials, read_database, render, run_http,
                         safe_summary, terminate)

WRAPPERS = {"sign_gift.py": "sign", "wed_sign.py": "wed"}
LEGACY_FULL_FLAGS = frozenset(("--tasks", "--games", "--seed", "--wed", "--gold"))
CLI_ENTRIES = {"activity.py", "aigou_free.py", "aigou_seckill.py", "bj_checkin.py",
               "cmcc_sign.py", "ebean_shop.py", "guandan.py", "kouling_claim.py",
               "lingxi_guandan.py", "lingxi_welfare.py", "lingxi_words.py",
               "lucky_three.py", "lucky_wheel.py", "newbie_gift.py",
               "monthly_traffic.py", "lucky_dice.py", "weekend_wheel.py",
               "rank_lexiaoxiao.py", "sign_gift.py", "team_sign.py",
               "traffic_more.py", "wed_sign.py", "week7_checkin.py"}


def now():
    return datetime.datetime.now(CN_TZ).isoformat(timespec="seconds")


def safe_task_results(line, redact):
    """Keep only the task-center's fixed public result schema in CLI logs."""
    marker = "[[TASK_RESULTS]] "
    if not line.startswith(marker) or len(line) > 524288:
        return None
    required = {"task_id", "name", "category", "status_before", "status_after",
                "final_state_verified", "attempted", "business_write_count", "excluded_captcha"}
    optional = {"flow", "partner", "error", "claimed_reward", "completion_writes",
                "same_account_verified", "server_confirmed_business_completion"}
    booleans = {"final_state_verified", "attempted", "excluded_captcha",
                "same_account_verified", "server_confirmed_business_completion"}
    try:
        rows = json.loads(line[len(marker):])
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(rows, list) or len(rows) > 1000:
        return None
    seen, public = set(), []
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - optional:
            return None
        tid = row["task_id"]
        if (not isinstance(tid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tid)
                or tid in seen):
            return None
        seen.add(tid)
        if row["status_before"] not in ("0", "1", "2") or row["status_after"] not in (None, "0", "1", "2"):
            return None
        if any(type(row[key]) is not bool for key in booleans & row.keys()):
            return None
        if any(type(row[key]) is not int or not 0 <= row[key] <= 100000
               for key in ("business_write_count", "completion_writes") if key in row):
            return None
        clean = {}
        for key, value in row.items():
            if key == "claimed_reward":
                if (not isinstance(value, dict) or set(value) != {"kind", "amount"}
                        or value["kind"] not in ("bean", "card")
                        or value["amount"] is not None and (type(value["amount"]) not in (int, float)
                            or not 0 <= value["amount"] <= 1000000
                            or type(value["amount"]) is float and not math.isfinite(value["amount"]))):
                    return None
                clean[key] = value
            elif key in ("task_id", "name", "category", "flow", "partner", "error"):
                if (not isinstance(value, str) or len(value) > 2048 or "://" in value
                        or value.startswith(marker) or "\r" in value or "\n" in value):
                    return None
                clean[key] = safe_line(value, redact)
            else:
                clean[key] = value
        public.append(clean)
    return marker + json.dumps(public, ensure_ascii=False, separators=(",", ":"))


def safe_line(line, redact):
    """Keep progress readable without exporting raw upstream JSON bodies."""
    if line.startswith("[[TASK_RESULTS]]"):
        public = safe_task_results(line, redact)
        if public is not None:
            return public
        return "[[TASK_RESULTS]] [原始响应已隐藏：任务结果格式未核验]"
    if "{" in line and not line.startswith("[[PRIZE]]"):
        line = line.split("{", 1)[0] + "[原始响应已隐藏]"
    line = re.sub(r'''(?i)(["']?[\w-]*(?:token|ticket|secret|password)|["']?(?:JSESSIONID|UID|xk|imei|caid|deviceId))["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s;,}&]+)''',
                  lambda match: match.group(1).strip("\"'") + "=[已脱敏]", line)
    return redact(line)


def outcome(summary, status, writes=0):
    """An exit code verifies the executor, not completion of every App task."""
    if "用户已取消接入" in summary:
        return "canceled_by_user"
    if status == "overlap_blocked":
        return "not_executed"
    if re.search(r"(?:^|运行失败[：:])\s*尚未接入[：:]", summary):
        return "unavailable"
    new_work = re.search(r"本次(?:完成|签到|新增)\s*\+\s*[1-9]\d*|本次领(?:券|奖)\s*[1-9]\d*|领取奖励\s*[1-9]\d*\s*项", summary)
    if status in ("missing_credentials", "account_disabled"):
        return "blocked"
    if status != "passed":
        return "partial" if new_work else "failed"
    if re.search(r"(?:尚未|未)发布口令|当前未配置(?:秒杀)?场次|当前无有效场次", summary):
        return "partial" if new_work else "not_active"
    manual = re.search(r"需(?:实际)?客户端操作\s*([1-9]\d*)\s*项|待(?:客户端|App|APP)操作|需.*(?:App|APP).*完成", summary)
    if manual:
        return "partial" if new_work else "blocked"
    if re.search(r"只读|只查询|只检查|查询结果|通用AI豆可用|套餐余量", summary):
        return "query_only"
    if re.search(r"活动(?:已结束|已于\s*\d{4}-\d{2}-\d{2}\s*结束|尚未开始|未开放)|(?:当前)?场次已结束|暂未开放|已如实跳过|不符合.*条件|余额不足|未到.*(?:时间|场次)|当前无.*(?:机会|可领)", summary):
        return "partial" if new_work else "ineligible"
    if re.search(r"已跳过\s*[1-9]\d*\s*项|签到状态待核验|新增.*待核验", summary):
        return "partial"
    if any(int(done) < int(total) for done, total in re.findall(r"任务\s*(\d+)/(\d+)", summary)):
        return "partial" if new_work else "blocked"
    if new_work:
        return "completed"
    if "原生票据和活动会话已更新" in summary:
        return "credentials_refreshed"
    if re.search(r"今日已签到|今日已完成签到|已领取|本期已获奖|本期已中奖", summary) and not writes:
        return "already_done"
    return "executed"


def summary_metrics(summary):
    return {"reported_task_progress": [{"completed": int(done), "total": int(total)}
                                        for done, total in re.findall(r"任务\s*(\d+)/(\d+)", summary)],
            "reported_new_task_count": sum(int(value) for value in re.findall(r"本次完成\s*\+\s*(\d+)", summary)),
            "requires_app_count": sum(int(value) for value in re.findall(r"需(?:实际)?客户端操作\s*(\d+)\s*项", summary))}


def business_key(script, args):
    """Deduplicate identical commands and documented compatible wrappers."""
    if script.name in WRAPPERS:
        return str(script.with_name("activity.py")), (WRAPPERS[script.name], *args)
    if script.name == "cmcc_sign.py":
        return str(script.with_name("activity.py")), ("full_run", *(arg for arg in args if arg not in LEGACY_FULL_FLAGS))
    return str(script), tuple(args)


def aggregate_overlaps(tasks, root):
    """A batch cannot re-run the aggregate after separately executing its work."""
    aggregates, singles = [], []
    for task in tasks:
        spec = task.get("executor") or {}
        if spec.get("type") != "script":
            continue
        script = (root / str(spec.get("script") or "")).resolve()
        if script.parent != root / "scripts" / "cmcc" or script.name not in CLI_ENTRIES:
            continue
        args = spec.get("args") or []
        if script.name == "cmcc_sign.py" or (script.name == "activity.py" and args and args[0] == "full_run"):
            aggregates.append(task["id"])
        else:
            singles.append(task["id"])
    return {task_id: singles for task_id in aggregates} if singles else {}


def execute_process(command, env, root, timeout, redact, log_path, emit=None):
    started = time.monotonic()
    started_at = now()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        process = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
    except OSError:
        return {"status": "failed", "entry_loadable": False, "exit_code": None,
                "summary": "无法启动当前 Python 解释器或脚本", "business_write_count": 0,
                "reported_prize_count": 0, "started_at": started_at, "duration_seconds": 0}
    events = queue.Queue()

    def read_output():
        try:
            while True:
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    break
                events.put(chunk)
        finally:
            events.put(None)

    threading.Thread(target=read_output, daemon=True).start()
    captured, size, tail, pending, writes, prizes = collections.deque(), 0, b"", b"", 0, 0
    deadline, timed_out, truncated = started + timeout, False, False
    try:
        log_handle = log_path.open("w", encoding="utf-8")
    except OSError:
        terminate(process)
        process.wait(timeout=2)
        process.stdout.close()
        raise
    with log_handle as log:
        def log_line(raw):
            nonlocal prizes
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if line.startswith("[[PRIZE]]"):
                try:
                    prize = json.loads(line.split("[[PRIZE]]", 1)[1].strip())
                    if isinstance(prize, dict) and isinstance(prize.get("title"), str):
                        prizes += 1
                except (ValueError, TypeError):
                    pass
            safe = safe_line(line, redact)
            log.write(safe + "\n")
            log.flush()
            if emit and safe and not safe.startswith("[[PRIZE]]"):
                emit(safe)

        try:
            while True:
                if time.monotonic() >= deadline:
                    timed_out = True
                    terminate(process)
                    break
                try:
                    chunk = events.get(timeout=min(.1, max(.001, deadline - time.monotonic())))
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                captured.append(chunk)
                size += len(chunk)
                while size > 1048576:
                    size -= len(captured.popleft())
                    truncated = True
                combined = tail + chunk
                writes += combined.count(b"[[WRITE_STARTED]]") - tail.count(b"[[WRITE_STARTED]]")
                tail = combined[-18:]
                pending += chunk
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    log_line(raw)
                # An unbounded single line must not exhaust memory or store a
                # raw response; retain only a bounded diagnostic fragment.
                if len(pending) > 65536:
                    log_line(pending[:4096] + b" [output truncated]")
                    pending = b""
                    truncated = True
            if pending:
                log_line(pending)
            try:
                code = process.wait(timeout=2 if timed_out else max(.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate(process)
                code = process.wait(timeout=2)
        finally:
            if process.poll() is None:
                terminate(process)
                process.wait(timeout=2)
            process.stdout.close()
    raw_output = b"".join(captured)
    loadable = not re.search(rb"(?:ModuleNotFoundError|ImportError|SyntaxError|IndentationError):", raw_output)
    summary = safe_summary(raw_output, redact)
    has_summary = any(line.startswith(b"[[SUMMARY]]") for line in raw_output.splitlines())
    status = "timeout" if timed_out else "passed" if code == 0 and loadable and has_summary else "failed"
    if timed_out:
        summary = "正常执行超时，已终止进程；%s" % ("业务写入已开始，结果需复查，未重试" if writes else "未重复执行")
    elif code == 0 and not has_summary:
        summary = "退出码 0，但没有结构化业务摘要，完成情况未验证"
    if outcome(summary, status, writes) == "unavailable":
        status = "unavailable"
    return {"status": status, "entry_loadable": loadable, "exit_code": code,
            "summary": summary, "business_write_count": writes, "reported_prize_count": prizes,
            "log_path": str(log_path), "output_truncated": truncated, "started_at": started_at,
            "finished_at": now(), "duration_seconds": round(time.monotonic() - started, 3)}


class AccountDatabase:
    """Use AuthService without initializing panel schedules or run history."""

    def __init__(self, path):
        self.path = str(path)

    def query(self, sql, args=()):
        with sqlite3.connect(self.path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql, args)]

    def get_account(self, account_id):
        rows = self.query("SELECT * FROM accounts WHERE id=?", (account_id,))
        return rows[0] if rows else None

    def list_accounts(self, with_secrets=False):
        return self.query("SELECT * FROM accounts")

    def update_account(self, account_id, payload):
        allowed = ("name", "phone", "app_token", "session_token", "coc3_ticket", "extra", "enabled")
        fields, args = [], []
        for key in allowed:
            if key in payload and payload[key] is not None:
                fields.append(key + "=?")
                value = payload[key]
                args.append(json.dumps(value, ensure_ascii=False) if key == "extra" else int(bool(value)) if key == "enabled" else str(value))
        if not fields:
            return True
        with sqlite3.connect(self.path, timeout=10) as connection:
            return connection.execute("UPDATE accounts SET " + ",".join(fields) + " WHERE id=?", (*args, account_id)).rowcount == 1


def refresh_current_account(db, account_id):
    sys.path.insert(0, str(ROOT / "server"))
    from auth import AuthService
    from cmcc.execution import emit_summary
    from cmcc.protocol import ProtocolError
    from runner import TaskError
    try:
        result = AuthService(AccountDatabase(db)).refresh(account_id, {})
        emit_summary(result["message"], successful=True)
        return 0
    except (ProtocolError, TaskError) as error:
        emit_summary("运行失败：" + str(error), successful=False)
        return 1
    except Exception:
        emit_summary("运行失败：登录响应异常，请核对当前账号设备档案", successful=False)
        return 1


REFRESH_SOURCE = """import sys
sys.path.insert(0, sys.argv[1])
from verify_tasks import refresh_current_account
sys.exit(refresh_current_account(sys.argv[2], sys.argv[3]))
"""


def run_verification(task_ids=None, account_id=None, db=None, timeout=None, root=None,
                     tasks=None, execute=False, output=None, logs_dir=None, python=None, emit=None):
    root = Path(root or ROOT).resolve()
    db = Path(db or root / "data" / "panel.db").resolve()
    if db.is_dir():
        db /= "panel.db"
    if db.name != "panel.db":
        raise ValueError("--db 必须指向 panel.db 或现有数据目录")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("--timeout 必须为有限的正秒数")
    if tasks is None:
        config = json.loads((root / "config" / "tasks.json").read_text(encoding="utf-8-sig"))
        tasks, version = config["tasks"], config.get("version", "")
    else:
        version = "verification"
    accounts, settings, db_error = read_database(db)
    redact = Redactor(accounts, tasks)
    report = {"mode": "execute" if execute else "plan", "started_at": now(),
              "scope": "正常模式逐项执行；退出码与业务结果分别记录；活动结束、无资格、需 App 和未接入不计为本次完成",
              "results": [], "errors": [], "deduplicate_identical_commands": True}
    if db_error:
        report["errors"].append(db_error)
    if task_ids:
        unknown = set(task_ids) - {task["id"] for task in tasks}
        if unknown:
            raise ValueError(redact("任务不存在：" + "、".join(sorted(unknown))))
        tasks = [task for task in tasks if task["id"] in task_ids]
    overlaps = aggregate_overlaps(tasks, root)
    selected = [account for account in accounts if str(account.get("id")) == account_id] if account_id else [
        account for account in accounts if account.get("enabled", True)]
    if account_id and not selected:
        report["errors"].append("指定账号不存在")
    elif any(not account.get("enabled", True) for account in selected):
        report["errors"].append("指定账号未启用")
        selected = []
    python = str(python or settings.get("python") or sys.executable)
    logs_dir = Path(logs_dir or (Path(output).with_suffix("").parent / (Path(output).stem + "-logs") if output else
                               db.parent / ("task-verification-" + datetime.datetime.now(CN_TZ).strftime("%Y%m%d-%H%M%S"))))
    cache, help_checks = {}, {}

    def save_report():
        if output:
            destination = Path(output)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for task in tasks:
        requires = task.get("requires") or []
        per_account = task.get("per_account", bool(requires))
        targets = (selected or [None]) if per_account else (selected[:1] or [None]) if requires else [None]
        for target in targets:
            account = target
            if account:
                current, _, read_error = read_database(db)
                account = next((row for row in current if row.get("id") == account.get("id")), None)
                if read_error:
                    report["errors"].append(read_error)
                if account:
                    redact.account(account)
            spec = task.get("executor") or {}
            record = {"task_id": redact(task["id"]), "task_name": redact(task.get("name") or task["id"]),
                      "account_tail": str((account or {}).get("phone") or "")[-4:] or None,
                      "executor_type": spec.get("type"), "entry": redact(spec.get("script") or "内置换票"),
                      "entry_loadable": None, "entry_check": None, "entry_executed": False,
                      "exit_code": None, "cached": False, "evidence_from_task": None,
                      "overlap_with_task_ids": [],
                      "checked_at": now(), "business_write_count": 0, "reported_prize_count": 0}
            if emit:
                emit("[验证] %s；账号 %s" % (record["task_id"], record["account_tail"] or "全局"))
            global_eligible = not per_account and any(not missing_credentials(row, requires) for row in selected)
            if account and not account.get("enabled", True):
                record.update(status="account_disabled", summary="账号已停用；本次未执行")
            elif (requires and not account and not global_eligible) or (account and missing_credentials(account, requires)):
                missing = missing_credentials(account, requires) if account else requires
                record.update(status="missing_credentials", summary="缺凭据：" + "、".join(missing))
            elif spec.get("type") == "script":
                try:
                    script = (root / str(spec.get("script") or "")).resolve()
                    script.relative_to(root)
                    if not script.is_file():
                        raise ValueError("脚本文件未找到")
                    compile(script.read_bytes(), str(script), "exec")
                    record.update(entry_loadable=True, entry_check="syntax")
                    args = [render(value, context_of(account)) for value in spec.get("args") or []]
                    if account_id and not per_account and script.name == "team_sign.py":
                        if "--account-id" in args:
                            index = args.index("--account-id")
                            if index + 1 >= len(args) or args[index + 1] != account_id:
                                raise ValueError("组队脚本账号参数与所选账号不一致，未执行")
                        else:
                            args.extend(("--account-id", account_id))
                    if not execute:
                        record.update(status="planned", summary="入口语法检查通过；加 --execute 后才正常执行")
                    else:
                        env = environment(account, task["id"], db.parent, version)
                        if script.parent == root / "scripts" / "cmcc" and script.name in CLI_ENTRIES:
                            if str(script) not in help_checks:
                                check = subprocess.run([python, "-u", str(script), "--help"], cwd=root,
                                                       env=environment(None, task["id"], db.parent, version),
                                                       capture_output=True, timeout=10)
                                help_checks[str(script)] = check.returncode
                            record["entry_check"] = "cli_help"
                            if help_checks[str(script)] != 0:
                                raise ValueError("脚本命令行入口加载失败，未执行业务")
                        key = (context_of(account)["id"], *business_key(script, args), python)
                        if task["id"] in overlaps:
                            record.update(status="overlap_blocked", entry_executed=False,
                                          overlap_with_task_ids=[redact(task_id) for task_id in overlaps[task["id"]]],
                                          summary="全量入口与单项活动存在业务重叠，本轮未正常执行；请单独指定此全量入口验证")
                        elif key in cache:
                            source, result = cache[key]
                            record.update(result, cached=True, evidence_from_task=source, entry_executed=False)
                        else:
                            log_path = logs_dir / ("%03d-%s-%s.log" % (len(report["results"]) + 1,
                                                       re.sub(r"[^A-Za-z0-9_-]", "_", task["id"]),
                                                       record["account_tail"] or "global"))
                            result = execute_process([python, "-u", str(script), *args], env, root,
                                                     timeout or float(task.get("timeout") or 600), redact, log_path, emit)
                            record.update(result, entry_executed=True)
                            cache[key] = (record["task_id"], result)
                except (ValueError, OSError, SyntaxError, subprocess.TimeoutExpired) as error:
                    message = "脚本语法检查未通过" if isinstance(error, SyntaxError) else "脚本命令行入口加载超时" if isinstance(error, subprocess.TimeoutExpired) else str(error)
                    record.update(status="failed", entry_loadable=False, summary=redact(message))
            elif spec.get("type") == "cmcc_refresh":
                if not execute:
                    record.update(status="planned", entry_loadable=True, entry_check="builtin",
                                  summary="设备档案就绪；加 --execute 后调用共享 AuthService 换票")
                else:
                    command = [python, "-u", "-c", REFRESH_SOURCE, str(ROOT / "scripts" / "cmcc"), str(db), str(account["id"])]
                    log_path = logs_dir / ("%03d-login-%s.log" % (len(report["results"]) + 1, record["account_tail"] or "global"))
                    record.update(execute_process(command, environment(account, task["id"], db.parent, version), root,
                                                  timeout or float(task.get("timeout") or 600), redact, log_path, emit),
                                  entry_executed=True, entry_check="builtin")
            elif spec.get("type") == "http":
                record["entry"] = redact(str(spec.get("method") or "GET") + " " + str(spec.get("url") or ""))
                if not execute:
                    record.update(status="planned", summary="HTTP 配置就绪；加 --execute 后查询通道")
                else:
                    record.update(run_http(spec, account, timeout or float(task.get("timeout") or 30)), entry_executed=True, entry_check="http")
            else:
                record.update(status="unavailable", entry_loadable=False, summary="任务执行器未接入")
            record["summary"] = redact(record["summary"])
            record.update(summary_metrics(record["summary"]))
            record["outcome"] = "not_executed" if not execute else outcome(record["summary"], record["status"], record["business_write_count"])
            if record["status"] == "unavailable":
                record["outcome"] = "unavailable"
            if record["cached"]:
                record["summary"] = "复用 %s 的同一业务执行证据；%s" % (record["evidence_from_task"], record["summary"])
            report["results"].append(record)
            save_report()
            if emit:
                emit("[%s/%s] %s：%s" % (record["status"], record["outcome"], record["task_id"], record["summary"]))
    report["finished_at"] = now()
    report["passed_count"] = sum(row["status"] == "passed" for row in report["results"])
    report["planned_count"] = sum(row["status"] == "planned" for row in report["results"])
    report["failed_count"] = sum(row["status"] not in ("passed", "planned") for row in report["results"])
    report["unavailable_count"] = sum(row["status"] == "unavailable" for row in report["results"])
    report["overlap_blocked_count"] = sum(row["status"] == "overlap_blocked" for row in report["results"])
    report["actual_execution_count"] = sum(row["entry_executed"] for row in report["results"])
    report["completed_count"] = sum(row["outcome"] == "completed" and not row["cached"] for row in report["results"])
    report["reported_prize_count"] = sum(row["reported_prize_count"] for row in report["results"] if not row["cached"])
    report["reported_new_task_count"] = sum(row["reported_new_task_count"] for row in report["results"] if not row["cached"])
    report["outcome_counts"] = dict(collections.Counter(row["outcome"] for row in report["results"]))
    report["ok"] = report["failed_count"] == 0 and not report["errors"]
    save_report()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="正常执行签到、任务及领奖；不传时仅列出待验证项")
    parser.add_argument("--task", nargs="+", action="append", help="指定任务 ID，可多选或重复传入")
    parser.add_argument("--account", help="指定启用账号 ID；默认按账号串行执行")
    parser.add_argument("--db", type=Path, help="panel.db 路径或数据目录")
    parser.add_argument("--python", help="执行脚本的 Python，默认使用数据库设置或当前解释器")
    parser.add_argument("--timeout", type=float, help="覆盖单任务超时，默认使用任务配置")
    parser.add_argument("--output", type=Path, help="逐项写入脱敏 JSON 报告")
    parser.add_argument("--logs-dir", type=Path, help="保存各业务命令的脱敏日志")
    args = parser.parse_args(argv)
    try:
        report = run_verification(task_ids=[item for group in args.task or [] for item in group],
                                  account_id=args.account, db=args.db, timeout=args.timeout,
                                  execute=args.execute, output=args.output, logs_dir=args.logs_dir,
                                  python=args.python, emit=lambda line: print(line, file=sys.stderr, flush=True))
    except (OSError, ValueError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, ValueError) else "任务配置、数据库或报告文件无法读取"
        print(json.dumps({"mode": "execute" if args.execute else "plan", "ok": False,
                          "error": Redactor()(message)}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
