#!/usr/bin/env python3
"""统一执行 external/ 下的全网中国移动脚本，注入面板账号凭证。

用法: python3 external_runner.py <repo> <script_relpath> [args...]
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent / "external"
DB = Path(__file__).resolve().parents[2] / "data" / "panel.db"


def load_account(phone=""):
    if not DB.exists():
        return None
    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    if phone:
        row = con.execute("SELECT * FROM accounts WHERE phone=?", (phone,)).fetchone()
    else:
        row = con.execute("SELECT * FROM accounts ORDER BY id LIMIT 1").fetchone()
    con.close()
    return dict(row) if row else None


def main():
    if len(sys.argv) < 3:
        print("用法: external_runner.py <repo> <script> [args...]", file=sys.stderr)
        return 2
    repo, script_rel = sys.argv[1], sys.argv[2]
    extra_args = sys.argv[3:]
    repo_dir = (BASE / repo).resolve()
    if not str(repo_dir).startswith(str(BASE.resolve())) or not repo_dir.is_dir():
        print(f"脚本仓库不存在: {repo}", file=sys.stderr)
        return 2
    script = (repo_dir / script_rel).resolve()
    if not str(script).startswith(str(repo_dir)) or not script.is_file():
        print(f"脚本不存在: {repo}/{script_rel}", file=sys.stderr)
        return 2

    acc = load_account(os.environ.get("ACCOUNT_PHONE", ""))
    env = os.environ.copy()
    if acc:
        extra = json.loads(acc.get("extra") or "{}")
        cmcc = extra.get("cmcc") or {}
        phone = acc.get("phone") or ""
        app_token = acc.get("app_token") or ""
        coc3_ticket = acc.get("coc3_ticket") or ""
        session_token = acc.get("session_token") or ""
        jwt = cmcc.get("jwt") or ""
        region = cmcc.get("login_region") or {}
        prov = str(region.get("province") or cmcc.get("province") or "931")
        city = str(region.get("city") or cmcc.get("city") or "0943")
        user_check_id = format(int(phone), "x") if phone.isdigit() else "44385a489"
        env.update({
            "CMCC_PHONE": phone,
            "PHONE": phone,
            "CMCC_APP_TOKEN": app_token,
            "APP_TOKEN": app_token,
            "ACCOUNT_APP_TOKEN": app_token,
            "CMCC_COC3_TICKET": coc3_ticket,
            "COC3_TICKET": coc3_ticket,
            "ACCOUNT_COC3_TICKET": coc3_ticket,
            "CMCC_PROVINCE_CODE": prov,
            "CMCC_CITY_CODE": city,
            "PROVINCE_CODE": prov,
            "CITY_CODE": city,
            "QWHD_SESSION_TOKEN": session_token,
            "ACCOUNT_SESSION_TOKEN": session_token,
            "ACCOUNT_EXTRA": json.dumps(extra, ensure_ascii=False),
            "CMCC_JWT": jwt,
            "CMCC_CONFIG": str(repo_dir / "config.json"),
            "CMCC_ACCOUNTS": json.dumps({"accounts": [{
                "provinceCode": prov, "cityCode": city, "appVersionCode": "12.5.9",
                "userCheckId": user_check_id, "carrierOperator": "002",
                "jwtToken": jwt or None, "jwt": jwt, "token": app_token,
                "app_token": app_token, "took": 251,
            }]}, ensure_ascii=False),
        })
        cfg = repo_dir / "config.json"
        if cfg.exists():
            try:
                d = json.loads(cfg.read_text(encoding="utf-8"))
                d.update({
                    "app_token": app_token, "phone": phone, "coc3_ticket": coc3_ticket,
                    "province_code": prov, "city_code": city, "jwt": jwt,
                })
                if isinstance(d.get("accounts"), list):
                    for item in d["accounts"]:
                        if isinstance(item, dict):
                            item.update({"token": app_token, "app_token": app_token,
                                         "jwtToken": jwt or None})
                cfg.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
                # yuri 仓库各脚本读取 configs/*.json（而不是根目录 config.json）。
                if repo == "yuri":
                    cdir = repo_dir / "configs"
                    cdir.mkdir(exist_ok=True)
                    name = (phone[-4:] if phone else "account") + ".json"
                    target = cdir / name
                    target.write_text(cfg.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass

    env["PYTHONUNBUFFERED"] = "1"
    env["NO_PROXY"] = ".10086.cn,10086.cn"
    env["no_proxy"] = ".10086.cn,10086.cn"
    print(f"[external] {repo}/{script_rel} {' '.join(extra_args)}", flush=True)
    cmd = [sys.executable, str(script)] + extra_args
    try:
        return subprocess.call(cmd, cwd=str(repo_dir), env=env)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
