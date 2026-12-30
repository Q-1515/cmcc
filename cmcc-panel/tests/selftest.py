#!/usr/bin/env python3
"""面板自验套件：不依赖外部服务，跑完自动清理临时数据。

用法： python3 tests/selftest.py
覆盖：cron 匹配/推算、脚本执行与中奖解析、凭证注入、取消、超时、HTTP 执行器与
ok_when/prize_path、入库与脱敏、未接入任务的拒绝路径。
"""

import datetime
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP_DATA = tempfile.mkdtemp(prefix="panel-selftest-")
os.environ["PANEL_DATA_DIR"] = TMP_DATA
sys.path.insert(0, str(ROOT / "server"))

import core  # noqa: E402
import runner  # noqa: E402

PROBE_DIR = ROOT / "scripts" / "example"
PRIZE_SCRIPT = PROBE_DIR / "_selftest_prize.py"
SLEEP_SCRIPT = PROBE_DIR / "_selftest_sleep.py"
FAILURES = []


def check(label, cond, extra=""):
    if not cond:
        FAILURES.append(label)
    print(("PASS " if cond else "FAIL ") + label + (" | " + str(extra) if extra else ""))


def serve_json(payload):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    # ---- cron ----
    wed = datetime.datetime(2026, 11, 11, 9, 0)
    check("cron 精确匹配 9 点", runner.cron_match("0 9 * * 3", wed))
    check("cron 不匹配 9:01", not runner.cron_match("0 9 * * 3", wed.replace(minute=1)))
    check("cron 步长 */15", runner.cron_match("*/15 * * * *", wed.replace(minute=45)))
    check("cron 周日=0", runner.cron_match("0 9 * * 0", datetime.datetime(2026, 11, 15, 9, 0)))
    nxt = runner.cron_next("0 8 * * *", datetime.datetime(2026, 11, 12, 9, 0))
    check("cron_next 推到次日 8 点", nxt.startswith("2026-11-13T08:00"), nxt)

    PRIZE_SCRIPT.write_text(
        "import os\n"
        "print('账号注入:', bool(os.environ.get('ACCOUNT_PHONE')), "
        "bool(os.environ.get('ACCOUNT_APP_TOKEN')), flush=True)\n"
        "print('[[PRIZE]] {\"title\": \"5元话费券\", \"amount\": 5, \"code\": \"ABC123\"}', flush=True)\n"
        "print('[[PRIZE]] {\"title\": \"1元话费券\", \"amount\": 1}', flush=True)\n"
        "print('[[SUMMARY]] 领到 2 张券', flush=True)\n",
        encoding="utf-8",
    )
    SLEEP_SCRIPT.write_text(
        "import time\nfor i in range(30):\n    print('tick', i, flush=True)\n    time.sleep(0.4)\n",
        encoding="utf-8",
    )

    db = core.Database()
    db.add_account({"id": "a1", "name": "主号", "phone": "13800138000",
                    "app_token": "SECRET-TOKEN-123456", "coc3_ticket": "T"})
    account = db.get_account("a1")
    settings = db.get_settings()
    prizes, lines = [], []

    # ---- 脚本执行 ----
    ok, summary, code, canceled = runner.exec_script(
        {"id": "selftest_prize", "name": "中奖解析", "timeout": 30,
         "executor": {"type": "script", "script": "scripts/example/_selftest_prize.py"}},
        account, settings, lines.append, prizes.append, threading.Event(), lambda p: None,
    )
    check("脚本退出码 0", ok and code == 0, code)
    check("summary 取自标记", summary == "领到 2 张券", summary)
    check("解析出 2 条中奖", len(prizes) == 2, prizes)
    check("凭证注入到子进程环境", "账号注入: True True" in lines,
          [line for line in lines if "账号注入" in line])
    check("日志不包含明文凭证", not any("SECRET-TOKEN" in line for line in lines))

    # ---- 取消 ----
    cancel = threading.Event()
    holder = {}

    def do_sleep():
        return runner.exec_script(
            {"id": "selftest_sleep", "name": "长任务", "timeout": 60,
             "executor": {"type": "script", "script": "scripts/example/_selftest_sleep.py"}},
            account, settings, lambda line: None, lambda prize: None, cancel,
            lambda proc: holder.__setitem__("proc", proc),
        )

    result = {}
    thread = threading.Thread(target=lambda: result.update(value=do_sleep()))
    thread.start()
    time.sleep(1.2)
    cancel.set()
    if holder.get("proc"):
        holder["proc"].kill()
    thread.join(10)
    check("取消后标记为已取消", bool(result.get("value")) and result["value"][3] is True,
          result.get("value"))

    # ---- 超时 ----
    started = time.time()
    ok, summary, code, _ = runner.exec_script(
        {"id": "selftest_sleep", "name": "超时任务", "timeout": 2,
         "executor": {"type": "script", "script": "scripts/example/_selftest_sleep.py"}},
        account, settings, lambda line: None, lambda prize: None, threading.Event(),
        lambda proc: None,
    )
    cost = time.time() - started
    check("超时被终止", (not ok) and "超时" in summary and cost < 8, (summary, round(cost, 1)))

    # ---- HTTP 执行器（本地假接口） ----
    server = serve_json({"code": 0, "data": {"prizeName": "5元话费券", "amount": 5}})
    port = server.server_address[1]
    captured, http_prizes = [], []
    ok, summary, status, _ = runner.exec_http(
        {"id": "selftest_http", "name": "http", "timeout": 10,
         "executor": {"type": "http", "method": "GET",
                      "url": f"http://127.0.0.1:{port}/api/checkin?phone={{{{phone}}}}",
                      "ok_when": {"path": "code", "equals": 0},
                      "prize_path": "data.prizeName",
                      "prize_amount_path": "data.amount"}},
        account, settings, captured.append, http_prizes.append, threading.Event(),
    )
    server.shutdown()
    check("HTTP 执行器成功", ok and status == 200, summary)
    check("占位符已替换", any("phone=13800138000" in line for line in captured), captured[:2])
    check("ok_when 判定生效", any("判定条件" in line for line in captured))
    check("HTTP 中奖解析", http_prizes and http_prizes[0]["amount"] == 5, http_prizes)

    # ---- 入库与脱敏 ----
    run_id = db.create_run("selftest_prize", "中奖解析", "a1", "主号 138****8000")
    for prize in prizes:
        db.add_prize(run_id, "selftest_prize", "中奖解析", "主号", prize["title"],
                     prize.get("amount", 0), prize.get("code", ""))
    rows = db.list_prizes()
    check("中奖入库", len(rows) == 2, [(r["title"], r["amount"]) for r in rows])
    masked = db.list_accounts()
    check("账号脱敏", masked[0]["phone"] == "138****8000" and masked[0]["has_token"] is True,
          masked[0])
    run = db.get_run(run_id)
    check("运行记录带日志路径", bool(run["log_path"]))

    # ---- 未接入任务必须报错而不是假成功 ----
    queue_runner = runner.Runner(db, core.Hub())
    for task_id, keyword in (("sign_daily", "脚本未就绪"), ("rank_lexiaoxiao", "脚本未就绪")):
        try:
            queue_runner.enqueue(task_id)
            check(f"{task_id} 被拒绝", False)
        except runner.TaskError as exc:
            check(f"{task_id} 被拒绝", keyword in str(exc), str(exc))

    print()
    if FAILURES:
        print(f"RESULT: {len(FAILURES)} 项失败 -> {FAILURES}")
        return 1
    print("RESULT: 全部通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        PRIZE_SCRIPT.unlink(missing_ok=True)
        SLEEP_SCRIPT.unlink(missing_ok=True)
        for path in Path(TMP_DATA).glob("**/*"):
            if path.is_file():
                path.unlink(missing_ok=True)
        try:
            os.rmdir(TMP_DATA)
        except OSError:
            pass
