#!/usr/bin/env python3
"""Read the official SMSdk callback in isolated real Chrome; no business login."""

import argparse
import contextlib
import json
import os
import select
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from curl_cffi import CurlInfo, requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
from cmcc.native_data import CLOUD_ENTRY

SDK_URL = "https://m.mcloud.139.com/portal/mobilecloud/js/fp.min.js"
def chrome_binary(explicit=None):
    if explicit:
        if Path(explicit).is_file():
            return str(explicit)
        raise RuntimeError("指定的 Chrome 程序不存在")
    for candidate in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                      "C:/Program Files/Google/Chrome/Application/chrome.exe",
                      "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"):
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("未找到 Chrome；设备档案采集已跳过")


def capture(chrome_path=None):
    chrome = None
    blocked = 0
    sdk_loaded = False
    document_ready = False
    chrome_path = chrome_binary(chrome_path)
    with tempfile.TemporaryDirectory(prefix="cloud-sdk-chrome-") as profile:
        with open(os.devnull, "wb") as quiet:
            chrome = subprocess.Popen([chrome_path, "--headless=new", "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1", "--user-data-dir=" + profile,
                "--no-first-run", "--no-default-browser-check", "about:blank"],
                stdout=quiet, stderr=quiet, start_new_session=True)
        try:
            port_file = Path(profile) / "DevToolsActivePort"
            deadline = time.monotonic() + 8
            while not port_file.exists() and time.monotonic() < deadline and chrome.poll() is None:
                time.sleep(.1)
            if not port_file.exists():
                raise RuntimeError("Chrome 调试接口未就绪")
            port = port_file.read_text().splitlines()[0]
            with urllib.request.urlopen("http://127.0.0.1:" + port + "/json/list", timeout=5) as response:
                pages = json.load(response)
            page = next(item for item in pages if item.get("type") == "page")
            with requests.Session(trust_env=False) as session:
                websocket = session.ws_connect(page["webSocketDebuggerUrl"], timeout=5)
                next_id = 0

                def send(method, params=None):
                    nonlocal next_id
                    next_id += 1
                    websocket.send_json({"id": next_id, "method": method, "params": params or {}})
                    return next_id

                def event(message):
                    nonlocal blocked, sdk_loaded, document_ready
                    if message.get("method") in ("Page.domContentEventFired", "Page.loadEventFired"):
                        document_ready = True
                    if message.get("method") != "Fetch.requestPaused":
                        return
                    data = message["params"]
                    url = data["request"]["url"]
                    parsed = urllib.parse.urlsplit(url)
                    kind = data.get("resourceType")
                    if url.startswith(SDK_URL):
                        sdk_loaded = True
                    # The page can load public resources; activity/auth XHRs are
                    # stopped. Only the official SDK may submit device metadata.
                    allowed = parsed.hostname == "slw.h5cmpassport.com" or kind in (
                        "Script", "Stylesheet", "Image", "Font", "Media") or (
                        kind == "Document" and parsed.hostname == "m.mcloud.139.com")
                    if allowed:
                        send("Fetch.continueRequest", {"requestId": data["requestId"]})
                    else:
                        blocked += 1
                        send("Fetch.failRequest", {"requestId": data["requestId"], "errorReason": "BlockedByClient"})

                def call(method, params=None, seconds=8):
                    wanted = send(method, params)
                    limit = time.monotonic() + seconds
                    fd = websocket.curl.getinfo(CurlInfo.ACTIVESOCKET)
                    while time.monotonic() < limit:
                        if not select.select([fd], [], [], min(.5, max(.001, limit - time.monotonic())))[0]:
                            continue
                        message = websocket.recv_json()
                        event(message)
                        if message.get("id") == wanted:
                            if "error" in message:
                                raise RuntimeError("Chrome 调试调用未成功")
                            return message.get("result", {})
                    raise RuntimeError("官方 SDK 等待超时，本轮跳过")

                call("Page.enable")
                call("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
                call("Page.addScriptToEvaluateOnNewDocument", {"source":
                    "window._smConf={organization:'FXlyfmWg2AzwbrxDKSv5',appId:'default',"
                    "apiHost:'slw.h5cmpassport.com:9090',protocol:'https'};"})
                document_ready = False
                call("Page.navigate", {"url": CLOUD_ENTRY})
                deadline = time.monotonic() + 10
                fd = websocket.curl.getinfo(CurlInfo.ACTIVESOCKET)
                while not document_ready and time.monotonic() < deadline:
                    if select.select([fd], [], [], .5)[0]:
                        event(websocket.recv_json())
                if not document_ready:
                    raise RuntimeError("公开页面未加载完成，本轮跳过")
                expression = """new Promise(resolve=>{
                  let finished=false, installed=false;
                  const finish=v=>{if(!finished){finished=true;resolve(v)}};
                  const ready=()=>{
                    if(window.SMSdk && typeof window.SMSdk.ready==='function'){
                      window.SMSdk.ready(()=>{
                        try{finish({deviceId:window.SMSdk.getDeviceId(),userAgent:navigator.userAgent,sdkCallback:true})}
                        catch(e){finish({error:'SDK callback unavailable'})}
                      });
                    } else if(document.querySelector('script[src*="fp.min.js"]')){
                      setTimeout(ready,100);
                    } else if(!installed && document.head){
                      installed=true; const script=document.createElement('script');
                      script.src='https://m.mcloud.139.com/portal/mobilecloud/js/fp.min.js';
                      script.onload=ready; script.onerror=()=>finish({error:'SDK load unavailable'});
                      document.head.appendChild(script);
                    } else if(!installed){setTimeout(ready,100)}
                  };
                  setTimeout(()=>finish({error:'SDK timeout'}),25000);ready();
                })"""
                result = call("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                    "returnByValue": True, "timeout": 28000}, seconds=30)
                value = result.get("result", {}).get("value")
                websocket.close()
                if result.get("exceptionDetails"):
                    raise RuntimeError("浏览器页面上下文或官方 SDK 执行未就绪，本轮跳过")
                if not isinstance(value, dict) or not value.get("sdkCallback"):
                    raise RuntimeError("官方 SDK 回调不可用，本轮跳过")
                device = value.get("deviceId")
                ua = value.get("userAgent")
                if not isinstance(device, str) or not device.startswith("B") or len(device) < 32:
                    raise RuntimeError("官方 SDK 未返回有效 B 设备档案，本轮跳过")
                if not isinstance(ua, str) or not ua.startswith("Mozilla/5.0") or "Chrome/" not in ua:
                    raise RuntimeError("真实 Chrome User-Agent 未取得")
                return {"deviceId": device, "userAgent": ua}, {"sdk_callback": True,
                    "official_sdk_requested": sdk_loaded, "blocked_activity_requests": blocked,
                    "sdk_source": SDK_URL, "user_agent": ua}
        finally:
            if chrome is not None and chrome.poll() is None:
                if os.name == "nt":
                    chrome.terminate()
                else:
                    os.killpg(chrome.pid, signal.SIGTERM)
                try:
                    chrome.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        chrome.kill()
                    else:
                        os.killpg(chrome.pid, signal.SIGKILL)
                    chrome.wait(timeout=2)


def main(argv=None):
    parser = argparse.ArgumentParser(description="从真实 Chrome 官方 SDK 采集云盘设备档案")
    parser.add_argument("--account", help="账号 ID；不提供时需只有一个启用账号")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "panel.db")
    parser.add_argument("--chrome", help="可选：指定已安装的 Chrome 程序路径")
    args = parser.parse_args(argv)
    try:
        with contextlib.closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT id,phone FROM accounts WHERE id=?" if args.account else
                                "SELECT id,phone FROM accounts WHERE enabled=1", (args.account,) if args.account else ()).fetchall()
        if len(rows) != 1:
            raise RuntimeError("请明确指定唯一账号 ID")
        account_id, phone = rows[0]
        profile, evidence = capture(args.chrome)
        with sqlite3.connect(args.db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT extra FROM accounts WHERE id=?", (account_id,)).fetchone()
            extra = json.loads(row[0] or "{}")
            if not isinstance(extra, dict) or not isinstance(extra.get("cmcc"), dict):
                raise RuntimeError("账号设备档案结构无效")
            extra["cmcc"]["cloud_device"] = profile
            conn.execute("UPDATE accounts SET extra=? WHERE id=?", (json.dumps(extra, ensure_ascii=False), account_id))
        print(json.dumps({"ok": True, "account_tail": str(phone)[-4:], "device_profile_saved": True,
                          "evidence": evidence}, ensure_ascii=False), flush=True)
        return 0
    except Exception as error:
        message = str(error) if isinstance(error, RuntimeError) else "设备档案获取不可用，本轮跳过"
        print(json.dumps({"ok": False, "skipped": True, "reason": message}, ensure_ascii=False), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
