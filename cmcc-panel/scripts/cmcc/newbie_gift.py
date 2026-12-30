#!/usr/bin/env python3
"""Run newcomer gifts with the selected enabled account's latest DB session."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
from cmcc.activities import ActivityError
from cmcc.execution import emit_summary
from cmcc.newbie_gift import run_newbie_gift
from cmcc.protocol import ProtocolError


def load_account_context(account_id=None):
    path = Path(os.environ.get("PANEL_DATA_DIR") or Path(__file__).resolve().parents[2] / "data") / "panel.db"
    selected = account_id or os.environ.get("ACCOUNT_ID") or os.environ.get("PANEL_ACCOUNT_ID")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            if selected:
                rows = connection.execute("SELECT id, phone, app_token, extra FROM accounts WHERE id=? AND enabled=1",
                                          (selected,)).fetchall()
            else:
                rows = connection.execute("SELECT id, phone, app_token, extra FROM accounts WHERE enabled=1").fetchall()
            if len(rows) != 1:
                raise ActivityError("新人礼尚未选择唯一的启用账号，请指定 --account-id")
            row = rows[0]
            if os.environ.get("ACCOUNT_PHONE") not in (None, "", row["phone"]):
                raise ActivityError("新人礼环境账号与数据库中的选定账号不一致")
            extra = json.loads(row["extra"] or "{}")
            profile = extra.get("cmcc") if isinstance(extra, dict) else None
            if not isinstance(profile, dict) or not isinstance(profile.get("params"), dict):
                raise ActivityError("新人礼尚未取得当前账号的原生设备档案")
            return {"app_token": row["app_token"], "phone": row["phone"], "params": profile["params"],
                    "profile": profile}
    except (sqlite3.Error, OSError):
        raise ActivityError("新人礼尚未读取到当前账号数据库") from None
    except (ValueError, TypeError):
        raise ActivityError("新人礼账号设备档案格式不正确") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="新人礼真实卡券领取及券包核验")
    parser.add_argument("--account-id", help="面板中启用的账号 ID；每次读取最新数据库凭据")
    parser.add_argument("--dry-run", action="store_true", help="只查询官方卡片、资格及券包")
    args = parser.parse_args(argv)
    try:
        context = load_account_context(args.account_id)
        summary = run_newbie_gift(**context, dry_run=args.dry_run)
        emit_summary(summary)
        return 1 if getattr(summary, "failed_count", 0) else 0
    except (ActivityError, ProtocolError) as error:
        emit_summary('运行失败：' + str(error), successful=False)
        return 1
    except Exception:
        emit_summary('运行失败：新人礼响应格式异常或网络不可用', successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
