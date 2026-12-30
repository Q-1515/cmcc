#!/usr/bin/env python3
"""cmcc-panel 适配器：把 cmcc-signin 的 tasks/*.py 接进面板执行器。

用法：
    python3 scripts/cmcc/run_task.py <task_id> [<task_id> ...]
    python3 scripts/cmcc/run_task.py all

配置：data/cmcc/config.json（Cookie 等敏感数据，已 gitignore；可用 CMMC_CFG 覆盖）
输出：步骤走 stdout（面板实时日志），结论打 [[SUMMARY]]，中奖打 [[PRIZE]]。
"""
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
PANEL = HERE.parents[1]
SIGNIN = HERE / "signin"
sys.path.insert(0, str(SIGNIN))

import cmcc  # noqa: E402
import tasks as task_modules  # noqa: E402

CFG_PATH = Path(os.environ.get("CMMC_CFG") or (PANEL / "data" / "cmcc" / "config.json"))


def log(msg):
    print("%s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def load_cfg():
    with open(CFG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def save_cfg(cfg):
    tmp = str(CFG_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_PATH)


def make_client(cfg):
    """和 app.py:make_client 一致：挂 cfg 与回写路径，Set-Cookie 自动落盘。"""
    c = cmcc.QwhdClient(cfg.get("cookie", ""), cfg.get("referer", ""), cfg, CFG_PATH)
    c.cfg = cfg
    c._log_stdout = True
    c.on_log = lambda m: log("[cookie] " + m)
    return c


def prize_line(p):
    name = p.get("name") or p.get("title") or "奖励"
    payload = {"title": str(name)}
    if p.get("amount"):
        payload["amount"] = p["amount"]
    if p.get("code"):
        payload["code"] = str(p["code"])
    return "[[PRIZE]] " + json.dumps(payload, ensure_ascii=False)


def main():
    ids = [a for a in sys.argv[1:] if a and not a.startswith("-")]
    if not ids:
        print("usage: run_task.py <task_id> [...] | all", flush=True)
        return 2
    if not CFG_PATH.exists():
        print("缺配置文件：%s（把 config.json 放到 data/cmcc/ 下）" % CFG_PATH, flush=True)
        return 2
    mods = [m for m in task_modules.ALL if "all" in ids or m.ID in ids]
    unknown = [i for i in ids if i != "all" and all(m.ID != i for m in task_modules.ALL)]
    if unknown:
        print("未知任务：%s（可用：%s）" % ("、".join(unknown),
                                          "、".join(m.ID for m in task_modules.ALL)), flush=True)
        return 2

    cfg = load_cfg()
    client = make_client(cfg)
    results = []
    for mod in mods:
        log("==> [%s] %s" % (mod.ID, mod.TITLE))
        t0 = time.time()
        try:
            res = mod.run(client) or {}
            ok = bool(res.get("ok", True))
            msg = res.get("msg") or "完成"
            for step in (res.get("steps") or []):
                log("    · %s" % step)
            for p in (res.get("prizes") or []):
                print(prize_line(p), flush=True)
            log("    -> %s（%.1fs）%s" % ("OK" if ok else "FAIL", time.time() - t0, msg))
        except cmcc.AuthError as exc:
            ok, msg = False, "Cookie 失效：%s" % exc
            log("    -> FAIL %s" % msg)
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, str(exc)
            log("    -> FAIL %s\n%s" % (exc, traceback.format_exc()[-800:]))
        results.append((mod.ID, mod.TITLE, ok, msg))

    ok_all = bool(results) and all(r[2] for r in results)
    summary = " | ".join("%s: %s" % (r[1], r[3]) for r in results)
    print("[[SUMMARY]] " + (summary or "无任务执行"), flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
