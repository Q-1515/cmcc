# -*- coding: utf-8 -*-
"""
yun139_sign.py —— 中国移动云盘(139) 自动签到脚本（呆呆面板 / 青龙风格）

来源：yun139-sign-keeper (Kotlin) Engine.kt 核心签到引擎的 Python 还原版。
只保留「签到 + 领豆」核心链路，去掉 Android 的 WebView / 无障碍保活 / UI 部分。

链路（与 App 版逐行对齐）：
  1. parse_auth        解析 authorization（Basic base64 = prefix:phone:token）
  2. refresh           令牌 30 天内自动续期（caiyun 续期接口）
  3. get_jwt           querySpecTokenV2 / querySpecToken → sso 票 → tyrzLogin 换 jwt
  4. sign_state        infoV3 查今日是否已签
  5. start_sign_in     执行签到（GET/POST 四形态容错）
  6. do_easy_tasks     doTaskPost 注册设备 + click 一键任务 + 领任务豆
  7. receive_clouds    气泡一键领取(cloudType=4) + 逐个兜底 + 对账轮询；deviceId 失效自动轮换

环境变量（在面板「环境变量」页配置）：
  YUN139_AUTH       必填。抓包得到的 authorization 原文。
                    形如 'Basic JXNlcjoxMzk...' 或裸 base64（prefix:phone:token）。
                    多个账号用换行分隔，每行一个。
  YUN139_DEVICE_ID  选填。领豆强校验的 deviceId(SMID，65 字节随机数的 Base64)。
                    多个用英文逗号分隔，领豆遇 614/615 自动轮换。
                    留空则签到正常、领豆会失败（code=614），需自行抓包填入。
  YUN139_XQEN       选填。签到接口的 deviceId 参数（App 侧配置），默认 "2"。

用法：
  task yun139_sign.py                # 签到全部账号
  task yun139_sign.py --dry-run      # 只校验令牌解析，不发包
  task yun139_sign.py --json         # 以 JSON 输出结果（便于通知）
  task yun139_sign.py --phone 138xxx # 只签指定手机号

免责声明：本脚本仅用于本人账号的自动化签到，令牌等价于账号凭证，请妥善保管。
"""
import os
import sys
import json
import time
import uuid
import base64
import hashlib
import argparse
import requests
import urllib3
from datetime import datetime, timezone, timedelta
from urllib.parse import quote, urlencode

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ----------------------------- 常量（对齐 Kotlin Engine）-----------------------------
UA = "MCloudApp/10.3.0"
UA_H5 = ("Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UQ1A.240205.002; wv) "
         "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/136.0.0.0 Mobile Safari/537.36")
UA_CLOUD = ("Mozilla/5.0 (Linux; Android 12; Mi 10 Pro Build/SKQ1.211006.001; wv) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/99.0.4844.88 Mobile Safari/537.36 MCloudApp/10.3.0")
UA13 = ("Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UQ1A.240205.002; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/143.0.7499.192 Mobile Safari/537.36 MCloudApp/13.2.4.0")
H5_SALT = "sekaMdYYLIZfbCfm"          # 云朵 H5 前端公开签名盐（非账号凭据）
REFRESH_DAYS = 30
CST = timezone(timedelta(hours=8))
CY_HOSTS = ["https://caiyun.feixin.10086.cn:7071", "https://caiyun.feixin.10086.cn", "https://yun.139.com"]
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".yun139_state.json")


def log(msg):
    print(f"[{datetime.now(CST).strftime('%H:%M:%S')}] {msg}", flush=True)


def md5hex(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def bjd(fmt):
    return datetime.now(CST).strftime(fmt)


class TokenDead(Exception):
    """令牌彻底失效，需重新抓包"""


# ----------------------------- HTTP -----------------------------
_SESSION = requests.Session()


def http(method, url, body=None, headers=None, tries=3, timeout=20, allow_redirects=False):
    """返回 (http_code, text)。body 为 dict/list 时自动 JSON 序列化。"""
    headers = headers or {}
    payload = body
    if isinstance(body, (dict, list)):
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    last = None
    for a in range(1, tries + 1):
        try:
            r = _SESSION.request(method, url, data=payload, headers=headers,
                                 timeout=timeout, verify=False, allow_redirects=allow_redirects)
            return r.status_code, (r.text or "")
        except Exception as e:
            last = e
            if a < tries:
                time.sleep(2 * a)
    raise RuntimeError(f"网络连续{tries}次失败: {type(last).__name__} {str(last)[:80]}")


def http_cookies(method, url, body=None, headers=None, timeout=20):
    """返回 (code, text, [(name, value), ...]) 捕获 Set-Cookie。"""
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    r = _SESSION.request(method, url, data=body, headers=headers or {},
                         timeout=timeout, verify=False, allow_redirects=False)
    pairs = []
    for sc in r.raw.headers.getlist("Set-Cookie") if hasattr(r.raw, "headers") else []:
        v = sc.split(";")[0].strip()
        if "=" in v:
            n, val = v.split("=", 1)
            if n.strip() and val.strip():
                pairs.append((n.strip(), val.strip()))
    # 兜底：从原始 headers 取
    if not pairs:
        raw = r.headers.get("Set-Cookie", "")
        for part in raw.split(","):
            v = part.split(";")[0].strip()
            if "=" in v:
                n, val = v.split("=", 1)
                if n.strip() and val.strip():
                    pairs.append((n.strip(), val.strip()))
    return r.status_code, (r.text or ""), pairs


# ----------------------------- 凭证解析 -----------------------------
def parse_auth(auth):
    """解析 authorization → (prefix, phone, token)。"""
    raw = auth.replace("Basic ", "").strip()
    dec = base64.b64decode(raw + "=" * ((4 - len(raw) % 4) % 4)).decode("utf-8", "replace")
    parts = dec.split(":")
    if len(parts) < 3:
        raise ValueError("authorization 格式非法（少于3段）")
    return parts[0], parts[1], ":".join(parts[2:])


def token_expiry(token):
    segs = token.split("|")
    if len(segs) < 4:
        return None
    try:
        return int(segs[3])
    except ValueError:
        return None


def phone_of(auth, cache=""):
    if cache:
        return cache
    try:
        return parse_auth(auth)[1]
    except Exception:
        return ""


# ----------------------------- 令牌与 JWT -----------------------------
def refresh(phone, token):
    """令牌续期。返回新 token；4006 = 彻底失效。"""
    body = f"<root><token>{token}</token><account>{phone}</account><clienttype>656</clienttype></root>".encode("utf-8")
    _, text = http("POST", "https://aas.caiyun.feixin.10086.cn:443/tellin/authTokenRefresh.do", body,
                   {"User-Agent": "okhttp/4.12.0", "Content-Type": "application/xml;charset=UTF-8",
                    "Accept": "application/xml"})
    import re
    ret = (re.search(r"<return[^>]*>([^<]*)</return>", text) or [None, "?"])[1]
    tok_m = re.search(r"<token[^>]*>([^<]*)</token>", text)
    desc = (re.search(r"<desc[^>]*>([^<]*)</desc>", text) or [None, "?"])[1]
    if ret != "0" or not tok_m:
        if ret == "4006":
            raise TokenDead(f"续期 return=4006 desc={desc}（令牌彻底失效，需重新抓取 authorization）")
        raise RuntimeError(f"续期失败 return={ret} desc={desc}")
    return tok_m.group(1)


def cloud_server_time():
    try:
        _, t = http("GET", "https://m.mcloud.139.com/ycloud/api/timestamp", None,
                    {"User-Agent": UA_CLOUD, "Accept": "*/*"}, tries=1, timeout=5)
        v = json.loads(t).get("result")
        if isinstance(v, (int, float)):
            return int(v)
        if isinstance(v, str):
            return int(v)
    except Exception:
        pass
    return int(time.time() * 1000)


def tyrz_login(sso):
    """sso 票 → jwtToken（纯 HTTP，H5 签名）。"""
    ref = ("https://m.mcloud.139.com/portal/mobilecloud/index.html?path=newsignin"
           "&sourceid=1097&enableShare=1&token=" + sso)
    last = None
    for host in ["https://m.mcloud.139.com", "https://gp.mcloud.139.com"]:
        for _round in range(2):
            try:
                rid = str(uuid.uuid4())
                nonce = str(uuid.uuid4())
                ts = cloud_server_time()
                sig = md5hex(H5_SALT + rid + str(ts) + nonce + H5_SALT)
                body = {"token": sso, "openAccount": 0, "marketName": "sign_in_3", "sourceId": "1097"}
                headers = {
                    "Content-Type": "application/json;charset=UTF-8",
                    "x-request-id": rid, "x-timestamp": str(ts), "x-nonce": nonce, "x-signature": sig,
                    "showLoading": "true", "Origin": "https://m.mcloud.139.com", "Referer": ref,
                    "X-Requested-With": "com.chinamobile.mcloud", "activityid": "sign_in_3",
                    "appversion": "13.2.5.0", "User-Agent": UA_CLOUD, "Accept": "*/*",
                }
                code, text = http("POST", host + "/ycloud/auth-service/auth/tyrzLogin", body, headers)
                if code not in range(200, 300):
                    raise RuntimeError(f"tyrzLogin HTTP {code}")
                j = json.loads(text)
                token = (j.get("result") or {}).get("token", "")
                if j.get("code") == 0 and token:
                    return token
                raise RuntimeError(f"tyrzLogin 失败: {text[:120]}")
            except Exception as e:
                last = e
                if _round < 1:
                    time.sleep(0.8)
    raise RuntimeError(f"tyrzLogin 全部候选失败: {str(last)[:120]}")


def get_jwt(auth, account):
    """authorization + 手机号 → jwtToken。多主机 querySpecToken 容错。"""
    sso = ""
    last = None
    for h in ["https://user-njs.yun.139.com", "https://orches.yun.139.com", "https://yun.139.com"]:
        try:
            path = ("/user/querySpecTokenV2" if "user-njs" in h
                    else "/orchestration/auth-rebuild/token/v1.0/querySpecToken")
            payload = {"account": account, "toSourceId": "001005"}
            code, text = http("POST", h + path, payload,
                              {"Authorization": auth, "Content-Type": "application/json",
                               "User-Agent": UA, "Referer": "https://yun.139.com/w/", "Accept": "application/json"})
            if not text.lstrip().startswith("{"):
                raise RuntimeError(f"querySpecToken 非JSON({h}): {text[:100]}")
            j = json.loads(text)
            if str(j.get("code", "")) != "0" and str(j.get("success", "")).lower() != "true":
                c = j.get("code"); m = str(j.get("msg", "")) + str(j.get("message", ""))
                if str(c) == "1010010015" or "鉴权" in m:
                    raise TokenDead(f"服务端拒绝令牌(code={c} msg={m})——请重新抓取 authorization")
                raise RuntimeError(f"querySpecToken code={c} msg={m} via={h}")
            sso = ((j.get("data") or {}).get("token") or "")
            if not sso:
                raise RuntimeError(f"querySpecToken data.token 为空 via={h}")
            break
        except TokenDead:
            raise
        except Exception as e:
            last = e
    if not sso:
        raise last or RuntimeError("querySpecToken 全部主机失败")
    return tyrz_login(sso)


# ----------------------------- 签到 -----------------------------
def sign_state(jwt, today):
    """查今日是否已签。返回 True/False。"""
    h = {"Host": "m.mcloud.139.com", "jwtToken": jwt, "Origin": "https://m.mcloud.139.com",
         "Referer": "https://m.mcloud.139.com/", "Accept": "application/json, text/plain, */*",
         "X-Requested-With": "XMLHttpRequest", "User-Agent": UA}
    code, text = http("GET", "https://m.mcloud.139.com/ycloud/signin/page/infoV3?client=app", None, h)
    try:
        root = json.loads(text)
    except Exception:
        raise RuntimeError(f"infoV3 非JSON(HTTP{code}): {text[:80]}")
    cal = ((root.get("result") or {}).get("cal")) or []
    for c in cal:
        if c.get("currentMonth") and str(c.get("d", "")).isdigit() and int(c["d"]) == today:
            return bool(c.get("s"))
    return False


def start_sign_in(jwt, xqen):
    """执行签到。四形态容错，返回 (ok, msg)。"""
    day = bjd("%Y-%m-%d")
    dev = quote(xqen or "2", safe="")
    u_full = f"https://m.mcloud.139.com/ycloud/signin/page/startSignIn?client=app&deviceId={dev}"
    u_noclient = f"https://m.mcloud.139.com/ycloud/signin/page/startSignIn?deviceId={dev}"
    h = {"Host": "m.mcloud.139.com", "jwtToken": jwt, "Origin": "https://m.mcloud.139.com",
         "Referer": "https://m.mcloud.139.com/", "Accept": "application/json, text/plain, */*", "User-Agent": UA}
    forms = [
        ("GET", u_full, None, h),
        ("POST-FORM", u_full, b"", {**h, "Content-Type": "application/x-www-form-urlencoded"}),
        ("POST-JSON", u_full, b"{}", {**h, "Content-Type": "application/json"}),
        ("GET", u_noclient, None, h),
    ]
    j = None
    for tag, url, body, hh in forms:
        code, text = http("GET" if tag == "GET" else "POST", url, body, hh)
        try:
            j = json.loads(text)
            break
        except Exception:
            continue
    if j is None:
        raise RuntimeError("startSignIn 四形态全非JSON")
    c = str(j.get("code", "")); m = str(j.get("msg", ""))
    if c == "0" or "已签" in m:
        return True, m
    return False, f"code={c} msg={m}"


# ----------------------------- 云朵任务 -----------------------------
def cloud_headers(jwt, device_id):
    return {
        "jwtToken": jwt, "jwttoken": jwt, "User-Agent": UA_CLOUD,
        "X-Requested-With": "com.chinamobile.mcloud", "Origin": "https://m.mcloud.139.com",
        "Referer": "https://m.mcloud.139.com/portal/mobilecloud/index.html?path=newsignin&sourceid=1097",
        "activityId": "sign_in_3", "activityid": "sign_in_3",
        "appVersion": "13.2.5.0", "appversion": "13.2.5.0",
        "deviceId": device_id, "Accept": "*/*",
    }


def fetch_task_list(jwt, device_id):
    body = {"marketname": "sign_in_3", "client": 0, "clientVersion": "13.2.5"}
    try:
        code, text = http("POST", "https://m.mcloud.139.com/ycloud/signin/task/taskListV3",
                          body, cloud_headers(jwt, device_id), tries=1)
        if code not in range(200, 300):
            return []
        arr = (json.loads(text).get("result")) or []
    except Exception:
        return []
    out = []
    for t in arr:
        steps = []
        for key in ("stepTypeSet", "steps"):
            for s in (t.get(key) or []):
                if s not in steps:
                    steps.append(s)
        import re
        out.append({
            "id": str(t.get("id", "")),
            "name": re.sub(r"<[^>]*>", "", str(t.get("name", ""))),
            "state": str(t.get("state", "")),
            "steps": steps,
        })
    return out


def click_task(jwt, tid, device_id):
    for u in [f"https://m.mcloud.139.com/ycloud/signin/task/click?key=task&id={tid}",
              f"https://caiyun.feixin.10086.cn/market/signin/task/click?key=task&id={tid}"]:
        try:
            code, text = http("GET", u, None, cloud_headers(jwt, device_id), tries=1)
            if code in range(200, 300) and json.loads(text).get("code") == 0:
                return True
        except Exception:
            pass
    return False


def do_task_post(jwt, device_id, task_id=""):
    body = {"client": "app", "deviceId": device_id}
    if task_id:
        body["taskId"] = task_id
    try:
        code, text = http("POST", "https://m.mcloud.139.com/ycloud/signin/page/doTaskPost",
                          body, cloud_headers(jwt, device_id), tries=1)
        return code in range(200, 300) and json.loads(text).get("code") == 0
    except Exception:
        return False


def receive_task_reward(jwt, tid, device_id):
    try:
        code, text = http("GET", f"https://m.mcloud.139.com/ycloud/signin/page/receiveTask?taskId={tid}",
                          None, cloud_headers(jwt, device_id), tries=1)
        return code in range(200, 300) and json.loads(text).get("code") == 0
    except Exception:
        return False


def do_easy_tasks(jwt, device_id):
    """做一键 click 类任务 + 领任务豆。返回完成的任务名列表。"""
    done = []
    do_task_post(jwt, device_id)  # 注册设备
    try:
        prev_sig = None
        for _ in range(4):
            tasks = fetch_task_list(jwt, device_id)
            sig = "|".join(f"{t['id']}:{t['state']}" for t in tasks)
            if sig == prev_sig:
                break
            prev_sig = sig
            for t in tasks:
                if t["state"] == "FINISH" or "click" not in t["steps"]:
                    continue
                if click_task(jwt, t["id"], device_id):
                    time.sleep(0.45)
            for t in fetch_task_list(jwt, device_id):
                if t["state"] == "FINISH" and t["name"] not in done:
                    done.append(t["name"])
        for t in fetch_task_list(jwt, device_id):
            if t["state"] == "FINISH" and t["id"] and receive_task_reward(jwt, t["id"], device_id):
                if t["name"] not in done:
                    done.append(t["name"])
    except Exception:
        pass
    return done


# ----------------------------- 领豆 -----------------------------
class DeviceIdPool:
    def __init__(self, ids):
        self.ids = [x.strip() for x in ids.split(",") if x.strip()] if ids else []
        self.idx = 0

    def current(self):
        return self.ids[self.idx] if self.ids else ""

    def rotate(self):
        if len(self.ids) > 1:
            self.idx = (self.idx + 1) % len(self.ids)
            log(f"  ↻ deviceId 轮换到 #{self.idx + 1}")

    def has(self):
        return bool(self.ids)


def cloud_num(jwt, h):
    try:
        code, text = http("GET", "https://m.mcloud.139.com/ycloud/signin/page/getCloudNum", None, h)
        j = json.loads(text)
        v = j.get("result")
        if v is None:
            v = (j.get("data") or {}).get("cloudNum", -1)
        return int(v)
    except Exception:
        return -1


def receive_clouds(jwt, pool):
    """领豆。返回 (本轮到账, 当前总豆数)。"""
    ck = f"jwtToken={jwt}"
    ref13 = ("https://m.mcloud.139.com/portal/mobilecloud/index.html?"
             "path=newsignin&sourceid=1002&enableShare=1")
    h = {"Host": "m.mcloud.139.com", "jwtToken": jwt, "Origin": "https://m.mcloud.139.com",
         "Referer": ref13, "Accept": "*/*", "X-Requested-With": "com.chinamobile.mcloud",
         "User-Agent": UA13, "Cookie": ck, "activityid": "sign_in_3",
         "isdeviceid": "true", "showloading": "true", "appversion": "13.2.4.0"}

    def pull():
        try:
            code, text = http("GET", "https://m.mcloud.139.com/ycloud/signin/page/infoV3?client=app", None, h)
            return (json.loads(text).get("result")) or {}
        except Exception:
            return None

    def post_receive(cid, ct, cli="app"):
        body = {"client": cli, "cloudId": cid, "cloudType": ct, "deviceId": pool.current()}
        hh = {**h, "Content-Type": "application/json;charset=UTF-8"}
        try:
            code, text = http("POST", "https://m.mcloud.139.com/ycloud/signin/page/receiveV3", body, hh)
            j = json.loads(text)
            recv = ((j.get("result") or {}).get("receive")) or 0
            return str(j.get("code", "?")), int(recv)
        except Exception:
            return "?", 0

    b0 = cloud_num(jwt, h)
    if b0 < 0:
        b0 = 0
    r0 = pull()
    if r0 is None:
        return 0, b0
    arr = r0.get("receiveList") or r0.get("taskList") or r0.get("list") or []
    if arr:
        # ① 一键领取（cloudType=4），614/615 换 deviceId 重试
        c1 = "?"
        for _ in range(max(len(pool.ids), 1)):
            body = {"client": "app", "cloudId": "", "cloudType": 4, "deviceId": pool.current()}
            hh = {**h, "Content-Type": "application/json;charset=UTF-8"}
            try:
                code, text = http("POST", "https://m.mcloud.139.com/ycloud/signin/page/receiveV3", body, hh)
                c1 = str(json.loads(text).get("code", "?"))
            except Exception:
                c1 = "?"
            if c1 not in ("615", "614"):
                break
            pool.rotate()
        if c1 in ("615", "614"):
            log("  ⚠ 领豆 deviceId 全部失效(code=%s)，请在 YUN139_DEVICE_ID 填自己抓包的值" % c1)
        time.sleep(0.6)
        # ② 逐个领取兜底
        for x in arr:
            ct = int(x.get("cloudType", -1))
            if ct == 2:
                continue
            rid = int(x.get("recordId") or 0)
            cid = int(x.get("cloudId") or 0)
            if rid <= 0 and cid <= 0:
                continue
            target = rid if rid > 0 else cid
            code, recv = post_receive(target, ct, "app")
            if not (code == "0" and recv > 0):
                code, recv = post_receive(target, ct, "out")
            time.sleep(0.6)
    # ③ 对账轮询（异步入账，最多 3 轮）
    total = cloud_num(jwt, h)
    if total < 0:
        total = b0
    prev_left, prev_total = -1, total
    for _ in range(3):
        r = pull()
        left = int((r or {}).get("toReceive", 0))
        if left > 0:
            for x in ((r or {}).get("receiveList") or []):
                ct = int(x.get("cloudType", -1))
                if ct == 2:
                    continue
                rid = int(x.get("recordId") or 0)
                cid = int(x.get("cloudId") or 0)
                if rid > 0 or cid > 0:
                    post_receive(rid if rid > 0 else cid, ct, "app")
                    time.sleep(0.4)
            total = cloud_num(jwt, h)
            if total < 0:
                total = b0
        if left <= 0 or (left == prev_left and total == prev_total):
            break
        prev_left, prev_total = left, total
        time.sleep(4)
    got = max(total - b0, 0)
    return got, total


# ----------------------------- 状态（避免当日重复签到）-----------------------------
def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def body_key(auth):
    return hashlib.md5(auth.encode("utf-8")).hexdigest()[:16]


# ----------------------------- 单账号执行 -----------------------------
def sign_one(auth, pool, xqen, dry_run=False):
    prefix, phone, token = parse_auth(auth)
    key = body_key(auth)
    mask = (phone[:3] + "****" + phone[-4:]) if len(phone) >= 7 else (phone or "待识别")
    if dry_run:
        exp = token_expiry(token)
        exp_s = datetime.fromtimestamp(exp / 1000, CST).strftime("%Y-%m-%d %H:%M") if exp else "未知"
        return {"phone": mask, "ok": True, "msg": f"[dry-run] 解析成功 · 令牌有效期至 {exp_s}", "dry": True}
    if not phone:
        return {"phone": mask, "ok": False, "msg": "authorization 未含手机号，无法换 jwt"}

    notes = []
    cur_auth, cur_token, prefix = auth, token, prefix
    # ① 令牌续期（剩余 ≤ 30 天时）
    exp = token_expiry(cur_token)
    if exp is not None:
        remain_days = (exp - int(time.time() * 1000)) / 86400000.0
        if remain_days <= REFRESH_DAYS:
            try:
                new_tok = refresh(phone, cur_token)
                cur_auth = "Basic " + base64.b64encode(f"{prefix}:{phone}:{new_tok}".encode()).decode()
                cur_token = new_tok
                notes.append("✅令牌已续期")
            except TokenDead as e:
                if remain_days <= 0:
                    raise
                notes.append(f"⚠续期失败({str(e)[:30]})，降级用旧令牌")
            except Exception as e:
                if remain_days <= 0:
                    raise TokenDead(f"令牌过期且续期异常({str(e)[:30]})")
                notes.append(f"⚠续期失败，降级用旧令牌")

    # ② 换 jwt（含半死态自救）
    try:
        jwt = get_jwt(cur_auth, phone)
    except TokenDead:
        try:
            new_tok = refresh(phone, cur_token)
            cur_auth = "Basic " + base64.b64encode(f"{prefix}:{phone}:{new_tok}".encode()).decode()
            cur_token = new_tok
            jwt = get_jwt(cur_auth, phone)
            notes.append("✅令牌自救成功")
        except Exception:
            raise
    # ③ 查签到态
    day_num = int(bjd("%d"))
    already = sign_state(jwt, day_num)
    tasks_done, got, total = [], 0, 0
    if not already:
        ok, m = start_sign_in(jwt, xqen)
        if not ok:
            return {"phone": mask, "ok": False, "msg": f"签到失败 {m} · {'；'.join(notes)}"}
        notes.append("签到成功")
    else:
        notes.append("今日已签")
    # ④ 做任务 → ⑤ 领豆（顺序不可反：先做任务才产生新气泡）
    tasks_done = do_easy_tasks(jwt, pool.current() if pool.has() else "")
    got, total = receive_clouds(jwt, pool)
    tip = "".join(notes)
    if tasks_done:
        tip += f" · 任务{len(tasks_done)}个"
    if got > 0:
        tip += f" · 领豆+{got}"
    if total > 0:
        tip += f" · 共{total}豆"
    return {"phone": mask, "ok": True, "msg": tip}


# ----------------------------- 主流程 -----------------------------
def load_accounts():
    raw = os.environ.get("YUN139_AUTH", "").strip()
    accs = [line.strip() for line in raw.replace("\\n", "\n").splitlines() if line.strip()]
    return accs


def main():
    ap = argparse.ArgumentParser(description="139 云盘自动签到")
    ap.add_argument("--dry-run", action="store_true", help="只校验令牌解析，不发包")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--phone", default="", help="只签指定手机号（含该号码的账号）")
    args = ap.parse_args()

    accs = load_accounts()
    if not accs:
        msg = "❌ 未配置环境变量 YUN139_AUTH（请填入抓包得到的 authorization，多账号换行分隔）"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        else:
            log(msg)
        sys.exit(1)

    pool = DeviceIdPool(os.environ.get("YUN139_DEVICE_ID", ""))
    xqen = os.environ.get("YUN139_XQEN", "2") or "2"

    if not args.json:
        log(f"共 {len(accs)} 个账号 · deviceId 池 {len(pool.ids)} 个 · 模式={'dry-run' if args.dry_run else 'live'}")

    results = []
    for i, auth in enumerate(accs):
        try:
            if args.phone and args.phone not in auth:
                continue
            if not args.json:
                log(f"—— 账号 {i + 1}/{len(accs)} ——")
            res = sign_one(auth, pool, xqen, args.dry_run)
            res["index"] = i + 1
        except TokenDead as e:
            res = {"phone": "?", "ok": False, "msg": f"令牌失效：{str(e)[:80]}", "index": i + 1}
        except Exception as e:
            res = {"phone": "?", "ok": False, "msg": f"异常：{type(e).__name__} {str(e)[:80]}", "index": i + 1}
        results.append(res)
        if not args.json:
            log(("✅ " if res["ok"] else "❌ ") + res["msg"])

    ok_cnt = sum(1 for r in results if r["ok"])
    if args.json:
        print(json.dumps({"ok": ok_cnt == len(results) and len(results) > 0,
                          "total": len(results), "success": ok_cnt, "results": results},
                         ensure_ascii=False))
    else:
        log(f"===== 完成：{ok_cnt}/{len(results)} 个账号成功 =====")


if __name__ == "__main__":
    main()
