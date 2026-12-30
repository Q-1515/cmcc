#!/usr/bin/env python3
"""面板自检：验证执行环境、凭证注入与到运营商站点的连通性。

这个脚本不碰任何活动接口、不产出奖励，只把面板"能不能真的跑起来"逐项验一遍，
输出会被面板实时采集到日志页，末尾的 [[SUMMARY]] 行会作为本次运行的结论。
"""

import json
import os
import platform
import socket
import ssl
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent


def line(text):
    print(text, flush=True)
    time.sleep(0.25)


def mask(value):
    if not value:
        return "未注入"
    if len(value) <= 6:
        return "已注入（长度 %d）" % len(value)
    return "已注入（%s…%s，长度 %d）" % (value[:3], value[-2:], len(value))


def main():
    problems = []

    line(f"Python {platform.python_version()} / {platform.system()} {platform.machine()}")
    line(f"解释器 {sys.executable}")
    line(f"工作目录 {os.getcwd()}")

    tasks_file = BASE / "config" / "tasks.json"
    if tasks_file.exists():
        count = len(json.loads(tasks_file.read_text(encoding="utf-8")).get("tasks", []))
        line(f"任务注册表 {tasks_file}（{count} 个任务）")
    else:
        problems.append("任务注册表缺失")
        line(f"[失败] 任务注册表缺失：{tasks_file}")

    data_dir = Path(os.environ.get("PANEL_DATA_DIR") or (BASE / "data"))
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        line(f"数据目录可写 {data_dir}")
    except OSError as exc:
        problems.append(f"数据目录不可写：{exc}")
        line(f"[失败] 数据目录不可写：{exc}")

    line("凭证注入检查（仅显示是否存在，不打印明文）")
    for key in ("ACCOUNT_PHONE", "ACCOUNT_APP_TOKEN", "ACCOUNT_COC3_TICKET"):
        value = os.environ.get(key, "")
        line(f"  {key}: {mask(value)}")

    host = "www.10086.cn"
    try:
        started = time.monotonic()
        ip = socket.gethostbyname(host)
        line(f"DNS {host} → {ip}（{int((time.monotonic() - started) * 1000)} ms）")
    except OSError as exc:
        problems.append(f"DNS 解析失败：{exc}")
        line(f"[失败] DNS 解析失败：{exc}")

    request = urllib.request.Request(
        "https://www.10086.cn/", headers={"User-Agent": "CMCCPanel/1.0 selfcheck"}
    )

    def probe(opener):
        started = time.monotonic()
        with opener.open(request, timeout=8) as resp:
            resp.read(2048)
            return resp.status, int((time.monotonic() - started) * 1000)

    try:
        status, cost = probe(urllib.request.build_opener())
        line(f"HTTPS https://www.10086.cn/ → {status}（{cost} ms）")
    except Exception as exc:
        if "UNSAFE_LEGACY_RENEGOTIATION" in repr(exc) and hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            line("站点要求旧式 TLS 重协商（部分 10086 后端仍如此），已自动重试")
            context = ssl.create_default_context()
            context.options |= ssl.OP_LEGACY_SERVER_CONNECT
            opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
            try:
                status, cost = probe(opener)
                line(f"HTTPS https://www.10086.cn/ → {status}（{cost} ms，旧式重协商）")
            except Exception as retry_exc:
                problems.append(f"网络请求失败：{retry_exc}")
                line(f"[失败] HTTPS 请求失败：{retry_exc!r}")
        else:
            problems.append(f"网络请求失败：{exc}")
            line(f"[失败] HTTPS 请求失败：{exc!r}")

    if problems:
        print("[[SUMMARY]] 自检未通过：" + "；".join(problems), flush=True)
        return 1
    print("[[SUMMARY]] 自检通过：环境、注入与网络均正常", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
