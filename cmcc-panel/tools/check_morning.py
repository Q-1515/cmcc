#!/usr/bin/env python3
"""早报：核对某天定时任务（默认今天）有没有跑、跑得怎样。

用法：
    python3 tools/check_morning.py              # 今天，从 06:50 起算
    python3 tools/check_morning.py 2026-12-25   # 指定日期
    python3 tools/check_morning.py 2026-12-26 --from 09:50 --only seckill_hs
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "panel.db"
TASKS_JSON = ROOT / "config" / "tasks.json"

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
OK, WARN, BAD, MUTE = ("\033[32m", "\033[33m", "\033[31m", "\033[2m") if _COLOR else ("", "", "", "")
BOLD = "\033[1m" if _COLOR else ""
END = "\033[0m" if _COLOR else ""


def _match_field(spec, value, low, high):
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, _, step_s = part.partition("/")
            step = int(step_s or 1)
        if part == "*":
            start, end = low, high
        elif "-" in part:
            a, _, b = part.partition("-")
            start, end = int(a), int(b)
        else:
            start = end = int(part)
            if step > 1:
                end = high
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_due(cron, day):
    """这个 cron 当天会不会触发（5 段，支持 * a a-b */n a/n 逗号；不认 @daily 之类）。"""
    parts = str(cron).split()
    if len(parts) != 5:
        return True  # 认不出来就别乱报「没跑」
    minute, hour, dom, mon, dow = parts
    cron_dow = (day.weekday() + 1) % 7          # cron: 0=周日
    dow_vals = {cron_dow, 7} if cron_dow == 0 else {cron_dow}
    dom_ok = _match_field(dom, day.day, 1, 31)
    dow_ok = any(_match_field(dow, v, 0, 7) for v in dow_vals)
    if dom != "*" and dow != "*":
        day_ok = dom_ok or dow_ok
    else:
        day_ok = dom_ok and dow_ok
    # 时刻字段（分/时）只要格式能解析就算当天有触发点，不参与「该不该跑」判断
    return bool(day_ok and _match_field(mon, day.month, 1, 12)
                and _match_field(hour, 0, 0, 23) is not None
                and _match_field(minute, 0, 0, 59) is not None)


def load_task_meta():
    try:
        import json
        data = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
        items = data.get("tasks", data) if isinstance(data, dict) else data
        return {t["id"]: t for t in items}
    except Exception:
        return {}


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--from", dest="start", default="06:50", help="窗口起点 HH:MM，默认 06:50")
    ap.add_argument("--to", dest="end", default=None, help="窗口终点 HH:MM，默认当前时间/次日 00:00")
    ap.add_argument("--only", default="", help="只看 task_id 含该字符串的任务")
    return ap.parse_args()


def window(args):
    day = datetime.strptime(args.date, "%Y-%m-%d")
    start = day.replace(hour=int(args.start.split(":")[0]), minute=int(args.start.split(":")[1]))
    if args.end:
        end = day.replace(hour=int(args.end.split(":")[0]), minute=int(args.end.split(":")[1]))
    else:
        end = day + timedelta(days=1)
    return start, end


def log_notes(log_path):
    p = Path(log_path or "")
    if not p.is_absolute():
        p = ROOT / (log_path or "")
    if not log_path or not p.exists():
        return [], []
    text = p.read_text(encoding="utf-8", errors="replace")
    summary, problems = [], []
    for line in text.splitlines():
        if line.startswith("[[SUMMARY]]"):
            summary.append(line[len("[[SUMMARY]]"):].strip())
        elif line.startswith("[[PRIZE]]"):
            summary.append("中奖 " + line[len("[[PRIZE]]"):].strip()[:120])
        elif any(k in line for k in ("Traceback", "错误", "失败", "AuthError", "ApiError",
                                     "data:null", "未就绪", "超时", "Exception")):
            problems.append(line.strip()[:160])
    return summary, problems[-3:]


def main():
    args = parse_args()
    start, end = window(args)
    if not DB.exists():
        sys.exit("找不到 %s" % DB)
    db = sqlite3.connect(str(DB))
    db.row_factory = sqlite3.Row

    scheds = db.execute("select task_id, cron, enabled from schedules order by task_id").fetchall()
    if args.only:
        scheds = [s for s in scheds if args.only in s["task_id"]]
    meta = load_task_meta()

    print("%s早报 %s（窗口 %s ~ %s）%s" % (
        BOLD, args.date, start.strftime("%H:%M"), end.strftime("%H:%M"), END))

    bad = 0
    problems = []
    for sch in scheds:
        tid = sch["task_id"]
        if tid == "morning_report":
            continue  # 不把自己算进去
        rows = db.execute(
            "select * from runs where task_id=? and started_at>=? and started_at<? order by id desc",
            (tid, start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"))
        ).fetchall()
        title = (rows[0]["task_name"] if rows else "") or (meta.get(tid, {}).get("name") or tid)
        if not rows:
            due = cron_due(sch["cron"], start)
            if not sch["enabled"]:
                print(" %s·%s  %-22s cron=%-14s %s停用%s" % (MUTE, END, tid, sch["cron"], MUTE, END))
            elif not due:
                print(" %s·%s  %-22s cron=%-14s %s今天不该跑%s" % (MUTE, END, tid, sch["cron"], MUTE, END))
            else:
                bad += 1
                problems.append(tid + "(没跑)")
                print(" %s*%s  %-22s cron=%-14s %s没跑（应有而未见记录）%s" % (WARN, END, tid, sch["cron"], WARN, END))
            continue
        for row in rows:
            st = row["status"]
            color = OK if st == "success" else (WARN if st in ("running", "queued") else BAD)
            if st != "success":
                bad += 1
                problems.append("%s(%s)" % (tid, st))
            when = (row["started_at"] or "")[11:19]
            dur = ""
            if row["started_at"] and row["ended_at"]:
                try:
                    a = datetime.fromisoformat(row["started_at"])
                    b = datetime.fromisoformat(row["ended_at"])
                    dur = " %.1fs" % (b - a).total_seconds()
                except Exception:
                    pass
            print(" %s%s%s  %-22s %s %-8s%s  run#%s  %s" % (
                color, "✔" if st == "success" else "✘", END, tid, when, st, dur, row["id"], title))
            notes, alerts = log_notes(row["log_path"])
            for s in notes[:2]:
                print("      %s└ %s%s" % (MUTE, s[:170], END))
            for p in alerts:
                print("      %s└ %s%s" % (BAD, p, END))

    print("")
    print("结论：%s" % ("%s%d 项异常%s" % (BAD, bad, END) if bad else "%s全部正常%s" % (OK, END)))
    print("[[SUMMARY]] 早报 %s：%s" % (args.date, ("异常 %d 项 — %s" % (bad, "、".join(problems))) if bad else "全部正常"))
    print("%s库：%s · 日志：data/logs/%s" % (MUTE, DB.name, END))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
