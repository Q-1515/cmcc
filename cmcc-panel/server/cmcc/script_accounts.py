"""Run selected panel accounts sequentially inside the current script process."""

import json
import os
import sys
from contextlib import redirect_stdout

from . import execution


def account_env_key(key):
    return key.startswith("ACCOUNT_") or key in (
        "PANEL_ACCOUNT_ID", "QWHD_SESSION_TOKEN", "HLWHD_SESSION_TOKEN")


class AccountOutput:
    def __init__(self, stream, account_id, label):
        self.stream, self.account_id = stream, account_id
        self.label = label
        self.buffer, self.summary, self.skipped = "", "", ""

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, text):
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self.line(line + "\n")
        return len(text)

    def line(self, line):
        if line.startswith("[[SUMMARY]]"):
            self.summary = line[len("[[SUMMARY]]"):].strip()
            line = "[账号结果] " + self.label + "：" + self.summary + "\n"
        elif line.startswith("[[SKIPPED]]"):
            self.skipped = line[len("[[SKIPPED]]"):].strip()
            line = "[账号跳过] " + self.skipped + "\n"
        elif line.startswith("[[PRIZE]]"):
            try:
                payload = json.loads(line[len("[[PRIZE]]"):])
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                payload["account_id"] = self.account_id
                line = "[[PRIZE]] " + json.dumps(payload, ensure_ascii=False) + "\n"
        self.stream.write(line)

    def flush(self):
        if self.buffer:
            line, self.buffer = self.buffer, ""
            self.line(line)
        self.stream.flush()


def run_accounts(main):
    raw = os.environ.get("PANEL_ACCOUNTS")
    if not raw:
        return main()
    try:
        accounts = json.loads(raw)
        if not isinstance(accounts, list) or any(not isinstance(account, dict) for account in accounts):
            raise ValueError
    except ValueError:
        execution.emit_summary("运行失败：多账号参数格式不正确", successful=False)
        return 1
    if not accounts:
        return main()

    original = {key: value for key, value in os.environ.items() if account_env_key(key)}
    original_write = execution.business_write_started()
    successes = failures = skipped = 0
    results = []
    try:
        for index, account in enumerate(accounts, 1):
            for key in list(os.environ):
                if account_env_key(key):
                    del os.environ[key]
            os.environ.update({
                "ACCOUNT_ID": str(account.get("id") or ""),
                "PANEL_ACCOUNT_ID": str(account.get("id") or ""),
                "ACCOUNT_NAME": str(account.get("name") or ""),
                "ACCOUNT_PHONE": str(account.get("phone") or ""),
                "ACCOUNT_APP_TOKEN": str(account.get("app_token") or ""),
                "ACCOUNT_SESSION_TOKEN": str(account.get("session_token") or ""),
                "QWHD_SESSION_TOKEN": str(account.get("session_token") or ""),
                "ACCOUNT_COC3_TICKET": str(account.get("coc3_ticket") or ""),
                "ACCOUNT_EXTRA": account.get("extra") or "{}",
            })
            execution._BUSINESS_WRITE_STARTED = False
            phone = str(account.get("phone") or "")
            account_label = phone[-4:] if len(phone) >= 4 and phone[-4:].isdigit() else "xxxx"
            label = "账号 %s/%s · %s" % (index, len(accounts), account_label)
            print("[账号开始] " + label, flush=True)
            output = AccountOutput(sys.stdout, str(account.get("id") or ""), account_label)
            with redirect_stdout(output):
                try:
                    code = main()
                except SystemExit as error:
                    code = error.code
                except Exception as error:
                    code = 1
                    print("[[SUMMARY]] 运行失败：脚本异常（%s）" % type(error).__name__, flush=True)
                finally:
                    output.flush()
            code = code if isinstance(code, int) else 0 if code is None else 1
            failed = code != 0
            detail = output.summary or (
                "运行失败：脚本退出码 %s" % code if failed
                else "已跳过：" + output.skipped if output.skipped else "执行完成")
            try:
                detail = execution.format_task_summary(detail, successful=not failed and not output.skipped)
            except ValueError:
                failed = True
                detail = execution.format_task_summary("运行失败：脚本任务统计无效", successful=False)
            results.append(account_label + "：" + detail)
            if failed:
                failures += 1
            elif output.skipped:
                skipped += 1
            else:
                successes += 1
            print("[账号结束] %s · %s" % (
                label, "失败" if failed else "已跳过" if output.skipped else "完成"), flush=True)
    finally:
        for key in list(os.environ):
            if account_env_key(key):
                del os.environ[key]
        os.environ.update(original)
        execution._BUSINESS_WRITE_STARTED = original_write

    if skipped == len(accounts):
        print("[[SKIPPED]] 全部账号已跳过", flush=True)
    execution.emit_summary("；".join(results), successful=not failures and bool(successes))
    return 1 if failures else 0
