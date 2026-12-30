#!/usr/bin/env python3
"""周三充值日 · 08:00 秒杀（cmcc-panel 执行器版）。

用法：python3 scripts/cmcc/seckill_wed.py [HH:MM]      # 默认 08:00
面板 cron 建议：`58 7 * * 3`（07:58 起跑，脚本自己校时并等到整点）

流程：预热（rdStatus + currentTime 校时）→ 卡点 08:00:00 前 0.3s 发起
      wedrecharge.seckill_claim() → [[PRIZE]] / [[SUMMARY]] 回写面板。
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
from tasks import wedrecharge as wed  # noqa: E402

CFG_PATH = Path(os.environ.get("CMMC_CFG") or (PANEL / "data" / "cmcc" / "config.json"))


def log(msg):
    print("%s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def make_client(cfg):
    c = cmcc.QwhdClient(cfg.get("cookie", ""), cfg.get("referer", ""), cfg, CFG_PATH)
    c.cfg = cfg
    c._log_stdout = True
    c.on_log = lambda m: log("[cookie] " + m)
    return c


def parse_hhmm(text, default=(8, 0)):
    try:
        hh, mm = str(text).split(":")
        return int(hh), int(mm)
    except Exception:  # noqa: BLE001
        return default


def target_ts(hh, mm):
    lt = time.localtime()
    t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    if t < time.time() - 10:
        t += 86400
    return t


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    hh, mm = parse_hhmm(args[0] if args else "08:00")
    target = target_ts(hh, mm)
    slot = time.strftime("%Y-%m-%d %H:%M", time.localtime(target))
    log("==> 周三秒杀 %s（现在 %s）" % (slot, time.strftime("%Y-%m-%d %H:%M:%S")))

    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    client = make_client(cfg)

    offset = 0.0
    try:
        st = wed.seckill_status(client)
        ct = st.get("currentTime")
        if ct:
            offset = float(ct) / 1000.0 - time.time()
        groups = " / ".join(wed._coupon_text(c) for _, c in (st.get("groups") or []))
        log("预热 rdStatus=%s（%s）校时偏移=%+.2fs %s" % (
            st.get("rdStatus"), wed.SE_STATUS.get(st.get("rdStatus"), "?"), offset,
            ("券组: " + groups) if groups else ""))
    except cmcc.AuthError as exc:
        print("[[SUMMARY]] Cookie 已失效：%s —— 需重抓 hlwyxhdhub Cookie" % exc, flush=True)
        return 1
    except Exception as exc:  # noqa: BLE001
        log("预热失败: %s" % exc)

    fire_at = target - offset
    left = fire_at - time.time()
    if left > 3:
        log("等待 %d 秒到点" % int(left - 0.3))
    while time.time() < fire_at - 0.30:
        time.sleep(min(0.5, max(0.02, fire_at - 0.30 - time.time())))

    try:
        res = wed.seckill_claim(client, prefer_group=cfg.get("wed_seckill_group"),
                                budget=10.0, log=lambda s: log("[seckill] " + s))
    except Exception as exc:  # noqa: BLE001
        print("[[SUMMARY]] 秒杀异常：%s" % exc, flush=True)
        log(traceback.format_exc()[-600:])
        return 1

    prize = res.get("prize")
    if prize:
        print("[[PRIZE]] " + json.dumps({"title": str(prize)}, ensure_ascii=False), flush=True)
    log("结果 ok=%s %s" % (res.get("ok"), res.get("msg")))
    print("[[SUMMARY]] %s" % (res.get("msg") or ("成功" if res.get("ok") else "未抢到")), flush=True)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
