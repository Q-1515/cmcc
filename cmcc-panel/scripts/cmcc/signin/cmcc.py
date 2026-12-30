"""10086 签到有礼 (qwhdmark) 接口客户端。

关键点：wx.10086.cn 只握手在低安全级别的 CBC 套件上，Python 默认 SECLEVEL=2 会被拒绝，
所以这里显式把密码等级降到 0，否则 TLS 直接握手失败。
"""
import http.client
import json
import os
import ssl
import threading
import time
import urllib.parse

HOST = "wx.10086.cn"
BASE = "/qwhdhub/api/mark"            # 签到有礼
BASE_HLWY = "/hlwyxhdhub/api/wedrecharge"  # 周三充值日
UA = (
    "Mozilla/5.0 (Linux; Android 17; 25102RK69C Build/CP2A.260605.016; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/159.0.8154.58 "
    "Mobile Safari/537.36 leadeon/12.0.5/CMCCIT"
)

_SSL_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE
_SSL_CTX.set_ciphers("DEFAULT:@SECLEVEL=0")

# Set-Cookie 里的属性名（不是 cookie 键）
_COOKIE_ATTRS = {"path", "domain", "expires", "max-age", "secure", "httponly",
                 "samesite", "priority", "partitioned"}


def cookie_to_dict(s):
    """'k=v; k2=v2' -> {"k": "v", "k2": "v2"}（保持原顺序）。"""
    d = {}
    for part in (s or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            d[k] = v.strip()
    return d


def dict_to_cookie(d):
    return "; ".join("%s=%s" % (k, v) for k, v in d.items())


def _set_cookie_pairs(headers):
    """从响应头里挑出 Set-Cookie，返回 (updates, deleted)。"""
    up, de = {}, set()
    for k, v in headers or []:
        if (k or "").lower() != "set-cookie":
            continue
        segs = v.split(";")
        if "=" not in segs[0]:
            continue
        name, val = segs[0].split("=", 1)
        name, val = name.strip(), val.strip()
        if not name or name.lower() in _COOKIE_ATTRS:
            continue
        dead = val in ('""', "''", "deleted", "null") or val == ""
        for a in segs[1:]:
            low = a.strip().lower()
            if low.startswith("max-age="):
                try:
                    dead = dead or int(a.split("=", 1)[1]) <= 0
                except Exception:
                    pass
        if dead:
            up.pop(name, None)
            de.add(name)
        else:
            up[name] = val
            de.discard(name)
    return up, de


def _find_result_code(obj, want=-516):
    """外层 code 200 但内嵌 resultCode -516（phone 头/biz_token 失效）的探测。"""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            v = o.get("resultCode")
            if v == want or str(v) == str(want):
                return True
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return False


class ApiError(Exception):
    pass


class AuthError(ApiError):
    """登录态失效（GOTO_LOGIN）。"""


class QwhdClient:
    """Cookie 里必须同时含 QWHD_SESSION_TOKEN 与 HLWHD_SESSION_TOKEN。"""

    def __init__(self, cookie, referer, cfg=None, cfg_path=None):
        self.cookie = cookie or ""
        self.referer = referer or "https://wx.10086.cn/"
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.on_log = None          # 回调: fn(msg)
        self.phone_stale = False    # 命中 resultCode -516
        self._lock = threading.Lock()
        self._warned = set()

    # ---- 自动续期 -------------------------------------------------
    def _say(self, msg):
        fn = self.on_log
        if callable(fn):
            try:
                fn(msg)
                return
            except Exception:
                pass
        if self._log_stdout:
            print(msg, flush=True)

    _log_stdout = False

    def absorb(self, resp, host):
        """把响应里的 Set-Cookie 合回 Cookie，并回写 config.json。"""
        up, de = _set_cookie_pairs(resp.getheaders())
        if not up and not de:
            return
        key = "cookie_coc" if "coc.10086.cn" in (host or "") else "cookie"
        cur = (self.cfg or {}).get(key) if self.cfg is not None else (
            self.cookie if key == "cookie" else "")
        if cur is None and key == "cookie":
            cur = self.cookie
        d = cookie_to_dict(cur or "")
        before = dict(d)
        for k in de:
            d.pop(k, None)
        d.update(up)
        if d == before:
            return
        new = dict_to_cookie(d)
        with self._lock:
            if key == "cookie":
                self.cookie = new
            if self.cfg is not None:
                self.cfg[key] = new
                if key == "cookie":
                    self.cfg["cookie_auto_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
                self._persist(key, new)
        self._say("Cookie 自动续期[%s]: +%s -%s，共 %d B" % (
            key, ",".join(up.keys()) or "-", ",".join(de) or "-", len(new)))

    def _persist(self, key=None, value=None):
        """写回 config.json：只改自己动的那一斤键，其余以磁盘为准（避免盖掉别处的改动）。"""
        if not self.cfg_path:
            return
        cur = {}
        try:
            with open(self.cfg_path, encoding="utf-8") as fh:
                cur = json.load(fh) or {}
        except Exception:
            cur = dict(self.cfg or {})
        if key is not None:
            cur[key] = value
            if key == "cookie" and self.cfg:
                at = self.cfg.get("cookie_auto_at")
                if at:
                    cur["cookie_auto_at"] = at
        try:
            tmp = str(self.cfg_path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cur, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.cfg_path)
        except Exception as exc:
            self._say("Cookie 回写 config.json 失败: %s" % exc)

    def _look(self, data):
        """顺手查一下 phone 头是不是已经失效（内嵌 resultCode -516）。"""
        if not self.phone_stale and _find_result_code(data):
            self.phone_stale = True
            if "phone" not in self._warned:
                self._warned.add("phone")
                self._say("⚠ 出现 resultCode -516：biz_token(phone 头) 可能已失效，需重抓")
        return data

    def get(self, path, params=None, timeout=25, base=None, referer=None, xrw=None,
            host=None, extra=None):
        """GET 请求（diyTask/list、diyLottery/queryWinRecord 等）。

        host/extra 用于 coc 系接口（dev.coc.10086.cn 需要额外的 phone 风控头）。
        """
        if params:
            path = path + "?" + urllib.parse.urlencode(params)
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "x-requested-with": xrw or "XMLHttpRequest",
            "login-check": "1",
            "User-Agent": UA,
            "Origin": "https://wx.10086.cn",
            "Referer": referer or self.referer,
            "Accept": "*/*",
        }
        headers["Cookie"] = self.cookie
        if extra:
            headers.update(extra)
        conn = http.client.HTTPSConnection(host or HOST, 443, context=_SSL_CTX, timeout=timeout)
        try:
            conn.request("GET", (base or BASE) + path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            try:
                self.absorb(resp, host or HOST)
            except Exception:
                pass
        except Exception as exc:
            raise ApiError("网络请求失败: %s" % exc) from exc
        finally:
            conn.close()
        text = raw.decode("utf-8", "replace")
        try:
            data = json.loads(text)
        except Exception:
            raise ApiError("HTTP %s 非 JSON 响应: %s" % (status, text[:180]))
        if not isinstance(data, dict):
            raise ApiError("HTTP %s 响应体异常: %s" % (status, text[:180]))
        self._look(data)
        if data.get("code") == "GOTO_LOGIN":
            raise AuthError("Cookie 已失效，需要重新抓包更新")
        return data

    def post(self, path, payload=None, timeout=25, base=None, referer=None, xrw=None,
             host=None, extra=None, cookie=None):
        body = json.dumps(
            payload if payload is not None else {}, separators=(",", ":"), ensure_ascii=False
        ).encode()
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "x-requested-with": xrw or "XMLHttpRequest",
            "login-check": "1",
            "User-Agent": UA,
            "Origin": "https://wx.10086.cn",
            "Referer": referer or self.referer,
            "Accept": "*/*",
        }
        headers["Cookie"] = cookie or self.cookie
        if extra:
            headers.update(extra)
        conn = http.client.HTTPSConnection(host or HOST, 443, context=_SSL_CTX, timeout=timeout)
        try:
            conn.request("POST", (base or BASE) + path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            try:
                self.absorb(resp, host or HOST)
            except Exception:
                pass
        except Exception as exc:  # 网络层异常
            raise ApiError("网络请求失败: %s" % exc) from exc
        finally:
            conn.close()

        text = raw.decode("utf-8", "replace")
        try:
            data = json.loads(text)
        except Exception:
            raise ApiError("HTTP %s 非 JSON 响应: %s" % (status, text[:180]))
        if not isinstance(data, dict):
            raise ApiError("HTTP %s 响应体异常: %s" % (status, text[:180]))
        self._look(data)
        if data.get("code") == "GOTO_LOGIN":
            raise AuthError("Cookie 已失效，需要重新抓包更新")
        return data


def today_str():
    return time.strftime("%Y%m%d")


def _pick_next_target(acc_list):
    """accumulateTaskInfo 里找下一个还差几天的奖励。"""
    items = []
    for t in acc_list or []:
        try:
            num = int(t.get("num") or 0)
        except Exception:
            continue
        lack = t.get("lackDay")
        items.append((num, lack, t))
    items.sort(key=lambda x: x[0])
    for num, lack, t in items:
        if lack is not None and int(lack or 0) > 0:
            prize = t.get("prize") or {}
            return {"num": num, "lackDay": int(lack), "name": prize.get("name") or "满签奖励"}
    return None


def get_status(client):
    """读当月签到状态。"""
    r = client.post("/mark31/markstatus")
    if r.get("code") != "SUCCESS":
        raise ApiError("markstatus 失败: %s %s" % (r.get("code"), r.get("msg")))
    d = r.get("data") or {}
    days = {x.get("date"): x.get("status") for x in (d.get("markstatus") or [])}
    ui = d.get("userinfo") or {}
    today = today_str()
    signed_days = sum(1 for v in days.values() if str(v) == "1")
    return {
        "today": today,
        "today_signed": str(days.get(today) or "0") == "1",
        "signed_days": signed_days,
        "accumulateTimes": ui.get("accumulateTimes"),
        "redoCard": ui.get("redoCard"),
        "next_target": _pick_next_target(d.get("accumulateTaskInfo")),
    }


def _claim_awards(client, chances, steps):
    """领取签到带来的奖励机会（/mark31/taskAward/{id}）。"""
    got = []
    for ch in chances or []:
        cid = ch.get("id")
        if not cid:
            continue
        try:
            rr = client.post("/mark31/taskAward/%s" % cid)
        except AuthError:
            raise
        except ApiError as exc:
            steps.append("领奖 %s 失败: %s" % (cid, exc))
            continue
        if rr.get("code") == "SUCCESS":
            prize = rr.get("data") or {}
            got.append({"name": prize.get("prizeName"), "time": prize.get("winAt")})
            steps.append("领到奖励: %s" % (prize.get("prizeName") or "奖励"))
        else:
            steps.append("领奖 %s: %s %s" % (cid, rr.get("code"), rr.get("msg")))
    return got


def do_checkin(client):
    """每日签到 + 领奖。返回结构化结果。"""
    steps = []
    prizes = []
    st = get_status(client)
    today = st["today"]

    if st["today_signed"]:
        steps.append("今日已签到，跳过签到")
    else:
        r = client.post("/mark31/domark", {"date": today})
        code, status, msg = r.get("code"), r.get("status"), r.get("msg")
        if code == "SUCCESS":
            steps.append("签到成功（%s）" % (msg or "ok"))
            data = r.get("data") or {}
            if data.get("markPrize"):
                steps.append("签到奖品: %s" % (data["markPrize"].get("name") or ""))
            prizes += _claim_awards(client, data.get("taskAwardChance"), steps)
        elif status == "HAVE_MARKED":
            steps.append("今日已签到（HAVE_MARKED）")
        else:
            raise ApiError("签到失败: %s / %s / %s" % (code, status, msg))

    # 补一次机会查询，避免上次签到中断时漏领
    try:
        ch = client.post("/mark31/taskAwardChance")
        if ch.get("code") == "SUCCESS" and ch.get("data"):
            prizes += _claim_awards(client, ch["data"], steps)
    except AuthError:
        raise
    except ApiError as exc:
        steps.append("机会查询跳过: %s" % exc)

    st2 = get_status(client)
    return {"ok": True, "steps": steps, "prizes": prizes, "status": st2}
