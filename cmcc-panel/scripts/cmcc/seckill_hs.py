#!/usr/bin/env python3
"""花式宠你季 · 周六 10/12/14 点秒杀（cmcc-panel 执行器版）。

用法：python3 scripts/cmcc/seckill_hs.py [HH:MM]     # 默认 10:00，三张卡各传 10:00 / 12:00 / 14:00
面板 cron 建议：`57 9 * * 6` / `57 11 * * 6` / `57 13 * * 6`

流程：预检（签到态 / 游戏币 ≥ COST / 待做任务）→ 等到整点前 0.25s 首发
      → 每 4 秒重试、最多 6 轮（或过点 90 秒收手）→ [[PRIZE]] / [[SUMMARY]] 回写面板。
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
from tasks import huashi  # noqa: E402

CFG_PATH = Path(os.environ.get("CMMC_CFG") or (PANEL / "data" / "cmcc" / "config.json"))


def log(msg):
    print("%s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def make_client(cfg):
    c = cmcc.QwhdClient(cfg.get("cookie", ""), cfg.get("referer", ""), cfg, CFG_PATH)
    c.cfg = cfg
    c._log_stdout = True
    c.on_log = lambda m: log("[cookie] " + m)
    return c


def parse_hhmm(text, default=(10, 0)):
    try:
        hh, mm = str(text).split(":")
        return int(hh), int(mm)
    except Exception:  # noqa: BLE001
        return default


def target_ts(hh, mm):
    lt = time.localtime()
    t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    if t < time.time() - 30:
        t += 86400
    return t


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    hh, mm = parse_hhmm(args[0] if args else "10:00")
    tgt = target_ts(hh, mm)
    slot = time.strftime("%Y-%m-%d %H:%M", time.localtime(tgt))
    log("==> 周六秒杀 %s（现在 %s）" % (slot, time.strftime("%Y-%m-%d %H:%M:%S")))

    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    client = make_client(cfg)

    # 预检：Cookie 还活着吗、游戏币够不够
    try:
        cs = huashi._clock_status(client)
        remain, gameval = huashi._remain(client)
        live = huashi._todo(huashi._tasks(client))
        log("预检: 签到=%s 游戏币=%d 抽奖次数=%d 待做任务=%d -> %s" % (
            bool(cs.get("signed")), gameval, remain, len(live),
            "可开抢" if gameval >= huashi.COST else "游戏币不足(%d<%d)" % (gameval, huashi.COST)))
    except cmcc.AuthError as exc:
        print("[[SUMMARY]] Cookie 已失效：%s —— 需重抓 wx Cookie 并在 APP 打开花式宠你季页" % exc, flush=True)
        return 1
    except Exception as exc:  # noqa: BLE001
        log("预检失败: %s" % exc)

    left = tgt - time.time()
    if left > 1:
        log("等待 %d 秒到点" % int(left))
    while time.time() < tgt - 0.25:
        time.sleep(min(0.2, max(0.02, tgt - time.time() - 0.25)))

    got, msg = [], "未开抢"
    for i in range(6):
        steps = []
        try:
            got, msg = huashi.seckill_fire(client, steps)
        except cmcc.AuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = "异常: %s" % exc
            log(traceback.format_exc()[-500:])
        for s in steps:
            log("    · %s" % s)
        log("第%d轮 %s" % (i + 1, msg))
        if got:
            break
        if i and time.time() > tgt + 90:
            break
        time.sleep(4)

    if got:
        for name in got:
            print("[[PRIZE]] " + json.dumps({"title": str(name)}, ensure_ascii=False), flush=True)
        print("[[SUMMARY]] 秒杀成功：%s" % "、".join(str(g) for g in got), flush=True)
        return 0
    print("[[SUMMARY]] %s" % msg, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
