#!/usr/bin/env python3
"""定时保活入口：每 20 分钟刷新长效 JWT 与活动会话，无需抓包/验证码。

用法：
  python3 scripts/cmcc/keepalive.py                 # 保活所有启用账号
  python3 scripts/cmcc/keepalive.py --account-id X  # 只保活指定账号
  python3 scripts/cmcc/keepalive.py --status        # 只查看凭证健康状态
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "server"))

from cmcc import keepalive  # noqa: E402


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account-id")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    if args.status:
        print(json.dumps(keepalive.all_status(), ensure_ascii=False, indent=2))
        return 0

    con = keepalive._connect()
    try:
        if args.account_id:
            rows = [dict(r) for r in con.execute(
                "SELECT id FROM accounts WHERE id=?", (args.account_id,))]
        else:
            rows = [dict(r) for r in con.execute(
                "SELECT id FROM accounts WHERE enabled=1 ORDER BY id")]
    finally:
        con.close()

    if not rows:
        print(f"[{stamp()}] 没有启用账号")
        return 0

    ok_count, need_sms = 0, 0
    for row in rows:
        res = keepalive.refresh_account(account_id=row["id"])
        tag = res["account"]["name"] or res["account"]["phone"][-4:]
        if res["ok"]:
            ok_count += 1
            print(f"[{stamp()}] [{tag}] 保活成功：{' | '.join(res['steps'])}")
        else:
            need_sms += 1
            print(f"[{stamp()}] [{tag}] 保活失败，需短信验证码：{res.get('error')}")
    print(f"[{stamp()}] 汇总：成功 {ok_count}，需要验证码 {need_sms}")
    return 0 if ok_count else 1


if __name__ == "__main__":
    sys.exit(main())
