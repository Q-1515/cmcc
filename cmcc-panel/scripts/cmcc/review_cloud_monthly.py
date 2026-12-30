#!/usr/bin/env python3
"""Read-only review of task 522 and this month's existing panel upload files."""

import argparse
import contextlib
import datetime
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
from cmcc.activities import ActivityError
from cmcc.cloud_activity import CloudClient, review_cloud_monthly
from cmcc.protocol import ProtocolError


def load_account(path, account_id):
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT id,phone,app_token,extra FROM accounts WHERE id=?" if account_id else
                          "SELECT id,phone,app_token,extra FROM accounts WHERE enabled=1",
                          (account_id,) if account_id else ()).fetchall()
    if len(rows) != 1:
        raise ActivityError("请指定唯一账号 ID 进行只读复查")
    account = dict(rows[0])
    extra = json.loads(account["extra"] or "{}")
    if not isinstance(extra, dict):
        raise ActivityError("当前账号设备档案必须为 JSON 对象")
    profile = extra.get("cmcc")
    if not account["app_token"] or not account["phone"] or not isinstance(profile, dict) or not isinstance(profile.get("params"), dict):
        raise ActivityError("当前账号缺少云盘认证或设备档案")
    return account, profile


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅下载已有面板文件并查询云盘任务522，绝不上传或领奖")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "panel.db")
    parser.add_argument("--account", help="当前明确选定的账号 ID")
    parser.add_argument("--report", type=Path, help="可选：将只读核验结果追加到 JSON 数组")
    args = parser.parse_args(argv)
    try:
        account, profile = load_account(args.db, args.account)
        with CloudClient(account["app_token"], account["phone"], profile["params"],
                         device=profile.get("cloud_device")) as client:
            result = review_cloud_monthly(client)
        if args.report:
            history = json.loads(args.report.read_text()) if args.report.exists() else []
            if not isinstance(history, list):
                raise ActivityError("只读复查报告必须为 JSON 数组，未覆盖原文件")
            history.append({"checked_at": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
                            "stage": "explicit_read_only_monthly_review", "account_tail": account["phone"][-4:],
                            "result": result})
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n")
        if result.get("excluded_count"):
            print("[[SUMMARY]] 云盘月度只读复查：当前不可执行任务已排除；本次上传 0、领奖 0；任务 0/0", flush=True)
        else:
            print("[[SUMMARY]] 云盘月度只读复查：文件 %s/100；服务端 %s、进度 %s；余额 %s；待领 %s 项；本次上传 0、领奖 0" % (
                  result["file_verification"]["verified_count"], "已确认" if result["server_confirmed"] else "未确认",
                  result["process"], result["balance"], result["pending_count"]), flush=True)
        return 0
    except (ActivityError, ProtocolError) as error:
        print("[[SUMMARY]] 云盘月度只读复查失败：" + str(error), flush=True)
        return 1
    except (OSError, ValueError, sqlite3.Error):
        print("[[SUMMARY]] 云盘月度只读复查失败：账号或报告文件不可读取", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
