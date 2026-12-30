#!/usr/bin/env python3
"""串行核验任务的只读入口，保存脱敏结果，不写运行、定时或中奖记录。"""

import argparse
import base64
import collections
import contextlib
import datetime
import json
import os
import queue
import re
import signal
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CN_TZ = datetime.timezone(datetime.timedelta(hours=8))
MASK = "[已脱敏]"
SENSITIVE = re.compile(r"token|ticket|cookie|secret|password|authorization|jsession|\buid\b|xk|imei|caid|device|cellnum|phone|\btel\b", re.I)
WRITE_PATH = re.compile(r"(?:^|[/_?=&-])(?:domark|finishTask|draw|lottery|claim|exchange|submit|delete|update|purchase|recharge|seckill|signIn)(?:$|[/_?=&-])", re.I)


def extra_of(account):
    try:
        extra = json.loads((account or {}).get("extra") or "{}")
        return extra if isinstance(extra, dict) else {}
    except (ValueError, TypeError):
        return {}


class Redactor:
    """Redact account values and unknown token fields before any output."""

    def __init__(self, accounts=(), tasks=()):
        self.secrets = set()
        for key, value in os.environ.items():
            if key.startswith("ACCOUNT_") or SENSITIVE.search(key):
                self.add(value)
        for account in accounts:
            self.account(account)
        for task in tasks:
            self.walk(task.get("executor") or {}, all_values=False)

    def add(self, value):
        if not isinstance(value, str) or not value:
            return
        self.secrets.add(value)
        self.secrets.add(urllib.parse.quote(value, safe=""))
        self.secrets.add(json.dumps(value, ensure_ascii=True)[1:-1])
        if len(value) >= 8:
            self.secrets.add(base64.b64encode(value.encode()).decode())
        for fragment in re.findall(r"(?:JSESSIONID|UID|ticketID|token)\s*=\s*([^;\s]+)", value, re.I):
            if len(fragment) >= 4:
                self.secrets.add(fragment)

    def walk(self, value, key="", all_values=False):
        if isinstance(value, dict):
            for child_key, child in value.items():
                self.walk(child, str(child_key), all_values)
        elif isinstance(value, (list, tuple)):
            for child in value:
                self.walk(child, key, all_values)
        elif isinstance(value, str) and (SENSITIVE.search(key) or all_values and len(value) >= 4):
            self.add(value)

    def account(self, account):
        for field in ("phone", "app_token", "session_token", "coc3_ticket"):
            self.add(account.get(field))
        self.walk(extra_of(account), all_values=True)

    def __call__(self, value):
        text = str(value)
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = re.sub(r"(?<!\w)" + re.escape(secret) + r"(?!\w)", lambda match: MASK, text) if len(secret) < 4 else text.replace(secret, MASK)
        text = re.sub(r"(?<!\d)1\d{10}(?!\d)", MASK, text)
        text = re.sub(r"(?im)\b(?:Cookie|Set-Cookie|Authorization)\s*:\s*[^\r\n]*", "凭据：" + MASK, text)
        text = re.sub(r"(?i)([\w-]*(?:token|ticket|secret|password)|JSESSIONID|UID|xk|imei|caid|deviceId)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s;,}&]+)", lambda match: match.group(1) + "=" + MASK, text)
        text = re.sub(r"[A-Za-z0-9_+/=-]{28,}", MASK, text)
        return text


def read_database(path):
    if not path.is_file():
        return [], {}, "数据库未找到，请先在面板添加账号"
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
            connection.row_factory = sqlite3.Row
            accounts = [dict(row) for row in connection.execute("SELECT * FROM accounts")]
            settings = {}
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
                for row in connection.execute("SELECT key,value FROM settings WHERE key='python'"):
                    try:
                        settings[row["key"]] = json.loads(row["value"])
                    except (ValueError, TypeError):
                        settings[row["key"]] = row["value"]
        return accounts, settings, None
    except sqlite3.Error:
        return [], {}, "账号数据库无法读取或结构不正确"


def context_of(account):
    account = account or {}
    return {**{field: str(account.get(field) or "") for field in
               ("id", "phone", "app_token", "session_token", "coc3_ticket")}, "extra": extra_of(account)}


def render(value, context):
    def replace(match):
        current = context
        for key in match.group(1).strip().split("."):
            current = current.get(key) if isinstance(current, dict) else None
        if current in (None, ""):
            raise ValueError("缺少请求占位字段：" + match.group(1).strip())
        return str(current)
    return re.sub(r"\{\{\s*([\w.]+)\s*\}\}", replace, str(value))


def missing_credentials(account, requires):
    context = context_of(account)
    missing = []
    for field in requires:
        if field == "cmcc_profile":
            profile = context["extra"].get("cmcc")
            params = profile.get("params") if isinstance(profile, dict) else None
            valid = isinstance(params, dict) and isinstance(params.get("xk"), str) and bool(params["xk"].strip())
        else:
            valid = bool(context.get(field))
        if not valid:
            missing.append(field)
    return missing


def environment(account, task_id, data_dir, version):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("ACCOUNT_") and key not in
           ("QWHD_SESSION_TOKEN", "HLWHD_SESSION_TOKEN", "PANEL_ACCOUNT_ID", "PANEL_TASK_ID")}
    context = context_of(account)
    env.update({"ACCOUNT_ID": context["id"], "PANEL_ACCOUNT_ID": context["id"],
                "ACCOUNT_PHONE": context["phone"], "ACCOUNT_APP_TOKEN": context["app_token"],
                "ACCOUNT_SESSION_TOKEN": context["session_token"], "QWHD_SESSION_TOKEN": context["session_token"],
                "ACCOUNT_COC3_TICKET": context["coc3_ticket"], "ACCOUNT_EXTRA": json.dumps(context["extra"], ensure_ascii=False),
                "PANEL_TASK_ID": task_id, "PANEL_DATA_DIR": str(data_dir), "PANEL_VERSION": str(version),
                "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
    return env


def terminate(process):
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def safe_summary(output, redact):
    lines = output.decode("utf-8", errors="replace").splitlines()
    summaries = [line.split("[[SUMMARY]]", 1)[1].strip() for line in lines if line.startswith("[[SUMMARY]]")]
    errors = [line.strip() for line in lines if re.match(r"\w+(?:Error|Exception):", line)]
    text = summaries[-1] if summaries else errors[-1] if errors else "脚本退出，未提供结构化摘要"
    if "{" in text or re.search(r"\[\s*(?:\{|\"|')", text):
        text = re.split(r"\{|\[\s*(?:\{|\"|')", text, maxsplit=1)[0] + "[原始响应已隐藏]"
    return redact(text)[:1600]


def run_script(script, args, env, root, python, timeout, redact):
    try:
        process = subprocess.Popen([python, "-u", str(script)] + args, cwd=str(root), env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=os.name != "nt")
    except OSError:
        return {"status": "failed", "exit_code": None, "entry_loadable": False,
                "summary": "无法启动当前 Python 解释器或脚本"}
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
    captured, size, truncated, tail = collections.deque(), 0, False, b""
    deadline, status = time.monotonic() + timeout, None
    try:
        while True:
            if time.monotonic() >= deadline:
                status = "timeout"
                terminate(process)
                break
            try:
                chunk = events.get(timeout=min(0.1, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if chunk is None:
                break
            captured.append(chunk)
            size += len(chunk)
            while size > 262144:
                size -= len(captured.popleft())
                truncated = True
            if b"[[WRITE_STARTED]]" in tail + chunk:
                status = "dry_run_violation"
                terminate(process)
                break
            tail = (tail + chunk)[-32:]
        try:
            exit_code = process.wait(timeout=max(0.001, deadline - time.monotonic()) if not status else 2)
        except subprocess.TimeoutExpired:
            status = "timeout"
            terminate(process)
            exit_code = process.wait(timeout=2)
    finally:
        process.stdout.close()
    output = b"".join(captured)
    loadable = not re.search(rb"(?:ModuleNotFoundError|ImportError|SyntaxError|IndentationError):", output)
    summary = safe_summary(output, redact)
    if status == "dry_run_violation":
        summary = "只读违例：检测到业务 WRITE_STARTED，已终止进程与整轮检查；写入尝试结果未知"
    elif status == "timeout":
        summary = "只读检查超时，已终止进程"
    return {"status": status or ("passed" if exit_code == 0 and loadable else "failed"), "exit_code": exit_code,
            "entry_loadable": loadable, "summary": summary, "output_truncated": truncated}


def safe_get_url(url):
    parsed = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parsed.path + "?" + parsed.query)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("HTTP 查询地址无效")
    if WRITE_PATH.search(path):
        raise ValueError("HTTP GET 地址含业务写入操作，未执行")
    return parsed


class ReadOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        safe_get_url(newurl)
        return super().redirect_request(request, fp, code, message, headers, newurl)


def run_http(spec, account, timeout):
    if str(spec.get("method") or "GET").upper() != "GET":
        return {"status": "not_verified", "exit_code": None, "entry_loadable": False,
                "summary": "只读检查不执行非 GET HTTP 请求"}
    try:
        if spec.get("body") not in (None, "", {}, []):
            raise ValueError("未执行带请求体的 GET，需确认接口是否只读")
        context = context_of(account)
        url = render(spec.get("url") or "", context)
        safe_get_url(url)
        headers = {str(key): render(value, context) for key, value in (spec.get("headers") or {}).items()}
        tls = ssl.create_default_context()
        if (spec.get("tls") or {}).get("legacy_renegotiation"):
            tls.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls), ReadOnlyRedirect())
        with opener.open(urllib.request.Request(url, headers=headers, method="GET"), timeout=timeout) as response:
            status = response.status
            condition = spec.get("ok_when") or {}
            matched = 200 <= status < 300
            if condition.get("path"):
                value = json.loads(response.read(262144))
                for key in str(condition["path"]).split("."):
                    value = value.get(key) if isinstance(value, dict) else None
                matched = matched and value == condition.get("equals")
            else:
                response.read(2048)
        return {"status": "passed" if matched else "failed", "exit_code": None,
                "http_status": status, "entry_loadable": True,
                "summary": "HTTP %s；%s" % (status, "只读通道核验通过" if matched else "HTTP 或业务判定未通过")}
    except urllib.error.HTTPError as error:
        return {"status": "failed", "exit_code": None, "http_status": error.code,
                "entry_loadable": True, "summary": "只读通道返回 HTTP %s" % error.code}
    except ValueError as error:
        return {"status": "not_verified", "exit_code": None, "entry_loadable": False, "summary": str(error)}
    except Exception:
        return {"status": "failed", "exit_code": None, "entry_loadable": True,
                "summary": "只读 HTTP 网络请求或响应解析失败"}


def run_audit(task_ids=None, account_id=None, db=None, timeout=180, root=None, tasks=None, emit=None,
              skip_failures=False):
    root = Path(root or ROOT).resolve()
    db = Path(db or root / "data" / "panel.db").resolve()
    if db.is_dir():
        db = db / "panel.db"
    if db.name != "panel.db":
        raise ValueError("--db 必须指向 panel.db 或现有数据目录")
    if timeout <= 0:
        raise ValueError("--timeout 必须大于 0 秒")
    if tasks is None:
        config = json.loads((root / "config" / "tasks.json").read_text(encoding="utf-8-sig"))
        tasks, version = config["tasks"], config.get("version", "")
    else:
        version = "audit"
    accounts, settings, db_error = read_database(db)
    redact = Redactor(accounts, tasks)
    report = {"mode": "read_only", "started_at": datetime.datetime.now(CN_TZ).isoformat(timespec="seconds"),
              "skip_failures": bool(skip_failures),
              "scope": "核验当前只读入口与接口状态；未执行的签到、领奖和客户端业务不算已验证", "results": [], "errors": []}
    if db_error:
        report["errors"].append(db_error)
    if task_ids:
        unknown = set(task_ids) - {task["id"] for task in tasks}
        if unknown:
            raise ValueError(redact("任务不存在：" + "、".join(sorted(unknown))))
        tasks = [task for task in tasks if task["id"] in task_ids]
    selected = [account for account in accounts if str(account.get("id")) == account_id] if account_id else [
        account for account in accounts if account.get("enabled", True)]
    if account_id and not selected:
        report["errors"].append("指定账号不存在")
    python = str(settings.get("python") or sys.executable)
    cache, aborted = {}, False
    for task in tasks:
        requires = task.get("requires") or []
        per_account = task.get("per_account", bool(requires))
        targets = (selected or [None]) if per_account else (selected[:1] or [None]) if requires and account_id else [None]
        global_credentials = not per_account and any(not missing_credentials(row, requires) for row in selected)
        for account in targets:
            if account:
                current, _, _ = read_database(db)
                account = next((row for row in current if row.get("id") == account.get("id")), account)
                redact.account(account)
            spec = task.get("executor") or {}
            record = {"task_id": redact(task["id"]), "task_name": redact(task.get("name") or task["id"]),
                      "account_tail": str((account or {}).get("phone") or "")[-4:] or None,
                      "executor_type": spec.get("type"), "entry": redact(spec.get("script") or "内置换票"),
                      "entry_loadable": None, "exit_code": None, "cached": False,
                      "evidence_from_task": None, "checked_at": datetime.datetime.now(CN_TZ).isoformat(timespec="seconds")}
            if emit:
                emit(redact("[检查] %s；账号 %s" % (task["id"], record["account_tail"] or "全局")))
            if aborted:
                record.update(status="not_run", summary="前序任务发生只读违例，本任务未执行")
            elif requires and not account and not global_credentials:
                record.update(status="missing_credentials", summary="没有可用账号，未调用业务接口")
            elif account and missing_credentials(account, requires):
                record.update(status="missing_credentials", summary="缺凭据：" + "、".join(missing_credentials(account, requires)))
            elif spec.get("type") == "cmcc_refresh":
                record.update(status="ready_only", entry_loadable=True,
                              summary="设备档案就绪；未重复换票，登录业务未执行验证")
            elif spec.get("type") == "script":
                try:
                    script = (root / str(spec.get("script") or "")).resolve()
                    script.relative_to(root)
                    if not script.is_file():
                        raise ValueError("脚本文件未找到")
                    compile(script.read_bytes(), str(script), "exec")
                    args = [render(value, context_of(account)) for value in spec.get("args") or []]
                    if "--force" in args:
                        raise ValueError("只读检查不执行配置中的 --force")
                    if task["id"] != "selfcheck" and "--dry-run" not in args:
                        args.append("--dry-run")
                    if account_id and not per_account and script.name == "team_sign.py":
                        if "--account-id" in args:
                            index = args.index("--account-id")
                            if index + 1 >= len(args) or args[index + 1] != account_id:
                                raise ValueError("组队脚本账号参数与所选账号不一致，未执行")
                        else:
                            args.extend(("--account-id", account_id))
                    key = (context_of(account)["id"], str(script), tuple(args), python)
                    if key in cache and task["id"] != "full_run":
                        source, result = cache[key]
                        record.update(result, cached=True, evidence_from_task=source)
                    else:
                        result = run_script(script, args, environment(account, task["id"], db.parent, version),
                                            root, python, timeout, redact)
                        record.update(result)
                        cache[key] = (redact(task["id"]), result)
                        aborted = result["status"] == "dry_run_violation"
                except (ValueError, OSError, SyntaxError) as error:
                    message = "脚本语法检查未通过" if isinstance(error, SyntaxError) else str(error)
                    record.update(status="failed", entry_loadable=False, summary=redact(message))
            elif spec.get("type") == "http":
                parsed = urllib.parse.urlsplit(str(spec.get("url") or ""))
                record["entry"] = redact("%s %s://%s%s" % (str(spec.get("method") or "GET").upper(), parsed.scheme, parsed.hostname or "", parsed.path))
                record.update(run_http(spec, account, timeout))
            else:
                record.update(status="not_verified", entry_loadable=False, summary="任务执行器未接入")
            record["summary"] = redact(record["summary"])
            if skip_failures and record["status"] in ("failed", "timeout") and record["entry_loadable"]:
                record["original_status"] = record["status"]
                record["status"] = "skipped"
                record["summary"] = "本轮已跳过：" + record["summary"]
            report["results"].append(record)
            if emit:
                emit(redact("[%s] %s：%s" % (record["status"], task["id"], record["summary"])))
    report["finished_at"] = datetime.datetime.now(CN_TZ).isoformat(timespec="seconds")
    report["passed_count"] = sum(row["status"] == "passed" for row in report["results"])
    report["ready_only_count"] = sum(row["status"] == "ready_only" for row in report["results"])
    report["skipped_count"] = sum(row["status"] == "skipped" for row in report["results"])
    report["failed_count"] = sum(row["status"] not in ("passed", "ready_only", "skipped") for row in report["results"])
    report["ok"] = report["failed_count"] == 0 and not report["errors"]
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", nargs="+", action="append", help="只检查指定任务 ID，可多选或重复传入")
    parser.add_argument("--account", help="只检查指定账号 ID；默认检查启用账号")
    parser.add_argument("--db", type=Path, help="panel.db 路径或现有数据目录")
    parser.add_argument("--output", "--output-json", "--outputJSON", dest="output", type=Path, help="保存脱敏 JSON 报告")
    parser.add_argument("--timeout", type=float, default=180, help="每个入口的最大检查秒数（默认 180）")
    parser.add_argument("--skip-failures", action="store_true", help="保留失败原因和退出码，标记本轮已跳过并继续检查")
    args = parser.parse_args(argv)
    try:
        report = run_audit(task_ids=[item for group in args.task or [] for item in group], account_id=args.account,
                           db=args.db, timeout=args.timeout, skip_failures=args.skip_failures,
                           emit=lambda line: print(line, file=sys.stderr, flush=True))
    except (OSError, ValueError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, ValueError) else "任务配置或数据库路径无法读取"
        print(json.dumps({"mode": "read_only", "ok": False, "failed_count": 1,
                          "error": Redactor()(message)}, ensure_ascii=False))
        return 2
    result = 0 if report["ok"] else 1
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            report["ok"] = False
            report["errors"].append("JSON 报告无法写入指定文件")
            result = 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    sys.exit(main())
