"""从手机侧数据同步现有登录票据与真实设备档案（绝不主动发起短信/自动登录）。

支持三种来源：
1. cmcc_log 日志文本或 .log/.txt 文件（与代挂平台小助手同源：读取手机 App 在线票据）
2. ProxyPin / 小黄鸟导出的 .har 文件
3. 直接粘贴的一段抓包文本 / curl / JSON

原理：
- 只提取其中已经存在的 app_token / jwtToken / QWHD_SESSION_TOKEN 等票据，
  用 appTokenLogin（纯 SSO 换活动会话，非登录接口）做活性自验证，成功后交由保活模块
  统一换发原生活动会话与 H5 网页票据并落库。
- 同时从加密登录请求中解密出手机 App 真实设备档案（xk / cid / ctid / imei 等），
  保存到全局设备档案，此后掉线、自动续期、新增账号只需手机号 + 验证码即可复用，
  无需再次抓包。
"""

import base64
import copy
import io
import json
import re
import time
import urllib.parse
import zipfile
from urllib.parse import parse_qs, urlsplit

from . import protocol

TOKEN_CHARS = r"[A-Za-z0-9_-]"
MIN_TOKEN_LEN = 36


def _decode_payload(content=None, content_b64=None, filename=""):
    """返回纯文本内容列表（支持 zip 内多个文件）。"""
    name = (filename or "").lower()
    if content_b64:
        raw = base64.b64decode(content_b64)
        if name.endswith(".zip") or raw[:2] == b"PK":
            out = []
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for info in zf.infolist()[:60]:
                    if info.is_dir() or info.file_size > 25 * 1024 * 1024:
                        continue
                    try:
                        out.append(zf.read(info).decode("utf-8", "ignore"))
                    except Exception:
                        continue
            return "\n".join(out)
        if raw[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "ignore")
    return content or ""


def _kv_pairs_from_json(obj, tokens, jwts, cookies, pos_info):
    """递归遍历 JSON 对象提取 token / jwt / cookie。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if isinstance(v, str):
                vs = v.strip()
                if kl in ("jwttoken", "jwt_token", "jwt") and len(vs) >= 40:
                    jwts.append(vs)
                elif kl in ("token", "app_token", "apptoken", "app_token_value", "jsid", "coc3_ticket"):
                    if len(vs) >= MIN_TOKEN_LEN and vs != "MOBILE" and not vs.startswith("eyJ"):
                        tokens.append(vs)
                elif kl == "ticket" and len(vs) >= MIN_TOKEN_LEN and not vs.startswith("eyJ"):
                    # userLoginV2 ticketType=11 的 ticket 即 app_token
                    tokens.append(vs)
            if kl in ("set-cookie", "cookie") and isinstance(v, str):
                cookies.append(v)
            _kv_pairs_from_json(v, tokens, jwts, cookies, pos_info)
    elif isinstance(obj, list):
        for item in obj:
            _kv_pairs_from_json(item, tokens, jwts, cookies, pos_info)
    elif isinstance(obj, str) and len(obj) > 40 and ('"token"' in obj or '"jwtToken"' in obj or "token=" in obj):
        try:
            sub = json.loads(obj)
            _kv_pairs_from_json(sub, tokens, jwts, cookies, pos_info)
        except Exception:
            pass


def _parse_cookie_str(cookie_text, found):
    for m in re.finditer(r"(QWHD_SESSION_TOKEN|HLWHD_SESSION_TOKEN|coc3_ticket)\s*=\s*([^;\s\"']+)", cookie_text):
        found[m.group(1)] = m.group(2)


def extract(text):
    """从文本或 HAR 中提取候选票据，按「出现位置越靠后越新」排序并做邻近配对。"""
    tokens = []   # (pos, token)
    jwts = []     # (pos, jwt)
    found = {}    # cookie name -> value

    # 1) HAR JSON 结构化解析（文件不太大时优先）
    stripped = text.lstrip()
    if stripped.startswith("{") and '"entries"' in stripped[:5000]:
        try:
            har = json.loads(text)
            entries = (har.get("log") or {}).get("entries") or []
            for idx, e in enumerate(entries):
                pos = idx * 10000
                req = e.get("request") or {}
                resp = e.get("response") or {}
                url = req.get("url") or ""
                try:
                    qs = parse_qs(urlsplit(url).query)
                    for key in ("token", "app_token", "ticket", "jsid"):
                        for val in qs.get(key) or []:
                            if len(val) >= MIN_TOKEN_LEN and not val.startswith("eyJ"):
                                tokens.append((pos, val))
                except Exception:
                    pass
                host = urlsplit(url).hostname or ""
                for h in req.get("headers") or []:
                    hn = str(h.get("name") or "").lower()
                    hv = str(h.get("value") or "")
                    if hn == "token" and len(hv) >= MIN_TOKEN_LEN:
                        tokens.append((pos + 1, hv))
                    if hn in ("cookie", "set-cookie"):
                        _parse_cookie_str(hv, found)
                        if host == "dev.coc.10086.cn" and hn == "cookie" and hv:
                            found["cookie_coc"] = hv
                        if "coc3_ticket=" in hv and "coc3" in found:
                            pass
                pd = (req.get("postData") or {}).get("text") or ""
                rt = (resp.get("content") or {}).get("text") or ""
                for body_offset, blob in ((pos + 2, pd), (pos + 4, rt)):
                    if not blob:
                        continue
                    sub_t, sub_j, sub_c = [], [], []
                    try:
                        _kv_pairs_from_json(json.loads(blob), sub_t, sub_j, sub_c, None)
                    except Exception:
                        pass
                    for i, t in enumerate(sub_t):
                        tokens.append((body_offset + i, t))
                    for i, j in enumerate(sub_j):
                        jwts.append((body_offset + i, j))
                    # 正则兜底转义内容
                    for m in re.finditer(r'\\?"(?:jwtToken|jwt)\\?"\s*:\s*\\?"([A-Za-z0-9._-]{50,})', blob):
                        jwts.append((body_offset + m.start(), m.group(1)))
                    for m in re.finditer(r'\\?"(?:appToken|app_token|token)\\?"\s*:\s*\\?"([A-Za-z0-9_-]{40,200})', blob):
                        val = m.group(1)
                        if not val.startswith("eyJ"):
                            tokens.append((body_offset + m.start(), val))
                    _parse_cookie_str(blob, found)
        except Exception:
            pass

    # 2) 通用文本正则（cmcc_log 日志 / 粘贴抓包文本 / HAR 兜底）
    # 手机号检查
    # jwt：显式键名或三段式 JWT
    for m in re.finditer(r'(?:jwtToken|jwt_token|\\?"jwt\\?")\s*["\'\s:=\\]{1,8}(?:\\?")?([A-Za-z0-9._-]{50,})', text):
        jwts.append((m.start(), m.group(1)))
    for m in re.finditer(r'(eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})', text):
        jwts.append((m.start(), m.group(1)))

    # app_token 候选：显式 token/appToken/app_token/coc3_ticket 键值
    tok_pat = r'(?:appToken|app_token|coc3_ticket|\\?"token\\?")\s*["\'\s:=\\]{1,8}(?:\\?")?([A-Za-z0-9_-]{36,220})'
    for m in re.finditer(tok_pat, text):
        val = m.group(1)
        if val != "MOBILE" and not val.startswith("eyJ"):
            tokens.append((m.start(), val))
    # 请求头 token: xxx 或 Cookie 中的 coc3_ticket
    for m in re.finditer(r'(?:^|[\s,{])token\s*[:=]\s*([A-Za-z0-9_-]{40,200})', text, re.M):
        val = m.group(1)
        if not val.startswith("eyJ"):
            tokens.append((m.start(), val))
    for m in re.finditer(r'coc3_ticket=([A-Za-z0-9_.-]{20,200})', text):
        val = m.group(1)
        found.setdefault("coc3_ticket", val)
        if len(val) >= MIN_TOKEN_LEN and not val.startswith("eyJ"):
            tokens.append((m.start(), val))
    for name in ("QWHD_SESSION_TOKEN", "HLWHD_SESSION_TOKEN"):
        for m in re.finditer(name + r'=([A-Za-z0-9_-]{16,200})', text):
            found[name] = m.group(1)

    # 去重，按位置倒序（最新优先）
    def dedup_rev(items):
        seen = {}
        for pos, val in items:
            seen[val] = pos
        return sorted(seen.items(), key=lambda kv: -kv[1])

    t_list = [(pos, t) for t, pos in dedup_rev(tokens)]
    j_list = [(pos, j) for j, pos in dedup_rev(jwts)]
    return t_list, j_list, found


def build_attempt_pairs(t_list, j_list, max_pairs=12):
    """优先配对「位置最接近的 token + jwt」，同时生成纯 token 组合。"""
    pairs = []
    seen = set()
    for tpos, tok in t_list[:16]:
        near_jwts = sorted(j_list, key=lambda kv: abs(kv[0] - tpos))[:3]
        for jpos, jwt in near_jwts:
            key = (tok, jwt)
            if key in seen:
                continue
            seen.add(key)
            pairs.append((tok, jwt))
            if len(pairs) >= max_pairs - 3:
                break
        if len(pairs) >= max_pairs - 3:
            break
    # 纯 token（不带 jwt 也允许换票）
    for _, tok in t_list[:4]:
        if (tok, None) not in seen and len(pairs) < max_pairs:
            seen.add((tok, None))
            pairs.append((tok, None))
    return pairs


DEVICE_DROP_KEYS = ("phone", "province_code", "city_code", "host", "ticketID",
                    "jsessionid", "uid")
DEVICE_REQ_DROP_KEYS = ("cellNum", "verifyCode", "devToken", "randCode", "t")


def _clean_device_params(raw):
    """从解密后的登录请求体中清理出可复用的设备档案。"""
    if not isinstance(raw, dict) or not raw.get("xk"):
        return None
    params = copy.deepcopy(raw)
    for key in DEVICE_DROP_KEYS:
        params.pop(key, None)
    req = params.get("reqBody")
    if not isinstance(req, dict):
        params["reqBody"] = {}
    else:
        for key in DEVICE_REQ_DROP_KEYS:
            req.pop(key, None)
        params["reqBody"] = req
    params["t"] = ""
    return params


def _device_extras(headers, decrypted):
    """从抓包请求头与解密体中提取 devToken / device_t / login_cookie。"""
    head = {}
    for h in headers or []:
        if isinstance(h, dict):
            key = str(h.get("name") or "").lower()
            val = str(h.get("value") or "")
            if key in ("t", "cookie", "devtoken"):
                head[key] = val
    req = (decrypted or {}).get("reqBody") or {}
    dev_token = str(req.get("devToken") or "") or head.get("devtoken", "")
    cookie = ""
    raw_cookie = head.get("cookie", "")
    if "JSESSIONID=" in raw_cookie:
        cookie = raw_cookie.strip()
    return dev_token, head.get("t", ""), cookie


def extract_device_profile(text):
    """从 HAR / 抓包文本中解密出手机 App 的真实设备档案（只需抓一次）。"""
    stripped = text.lstrip()
    if stripped.startswith("{") and '"entries"' in stripped[:5000]:
        try:
            har = json.loads(text)
            entries = (har.get("log") or {}).get("entries") or []
            ordered = sorted((e for e in entries if isinstance(e, dict)),
                             key=lambda e: str(e.get("startedDateTime") or ""), reverse=True)
            for entry in ordered:
                req = entry.get("request") or {}
                url = urllib.parse.urlsplit(req.get("url") or "")
                body = (req.get("postData") or {}).get("text") or ""
                if url.hostname != "client.app.coc.10086.cn" or not body:
                    continue
                if not re.search(r"/uam\w*login/", url.path, re.I):
                    continue
                try:
                    decrypted = protocol.decrypt_request_body(body)
                except protocol.ProtocolError:
                    continue
                params = _clean_device_params(decrypted)
                if not params:
                    continue
                dev_token, device_t, login_cookie = _device_extras(req.get("headers"), decrypted)
                return {"params": params, "dev_token": dev_token,
                        "device_t": device_t, "login_cookie": login_cookie}
        except Exception:
            pass

    # 文本兜底：扫描较长的 base64 加密请求体
    for blob in re.findall(r"[A-Za-z0-9+/=]{240,}", text):
        try:
            decrypted = protocol.decrypt_request_body(blob)
        except protocol.ProtocolError:
            continue
        params = _clean_device_params(decrypted)
        if params:
            dev_token, device_t, login_cookie = _device_extras([], decrypted)
            m = re.search(r"devToken[\"'\s:=]+([A-Za-z0-9]{16,80})", text)
            if m:
                dev_token = m.group(1)
            m = re.search(r"JSESSIONID=[^;\"'\s]+", text)
            if m:
                login_cookie = m.group(0)
            return {"params": params, "dev_token": dev_token,
                    "device_t": device_t, "login_cookie": login_cookie}
    return None


def import_session(account_id, content=None, content_b64=None, filename=""):
    from . import keepalive

    text = _decode_payload(content=content, content_b64=content_b64, filename=filename)
    if not text or len(text) < 40:
        raise protocol.ProtocolError("内容为空或过短，请上传日志文件 / HAR 或粘贴抓包内容")

    account = keepalive._load_account(account_id=account_id)
    if not account:
        raise protocol.ProtocolError("账号不存在")
    phone = account.get("phone") or ""
    extra, cmcc = keepalive._cmcc_of(account)
    province, city = keepalive._region_of(cmcc)
    province = province or "931"
    city = city or "0943"

    # 第一步：无论票据是否仍有效，先把真实设备档案永久保存，后续验证码登录即可复用
    profile = extract_device_profile(text)
    device_steps = []
    if profile:
        saved = protocol.save_device_profile(
            profile["params"], dev_token=profile["dev_token"],
            device_t=profile["device_t"], login_cookie=profile["login_cookie"])
        cmcc.update({
            "params": saved,
            "dev_token": profile["dev_token"] or saved.get("dev_token") or "",
            "device_t": profile["device_t"] or saved.get("device_t") or "",
            "login_cookie": profile["login_cookie"] or saved.get("login_cookie") or "",
            "profile_source": "captured",
            "login_region": {"province": str(saved.get("prov") or province), "city": str(saved.get("city") or city)},
            "device_isolated": False,
            "native_risk_until": 0,
        })
        extra["cmcc"] = cmcc
        keepalive._save_account(account["id"], extra=extra)
        device_steps.append("已保存手机 App 真实设备档案：只需抓包一次，后续掉线、续期和新增账号用验证码登录即可")

    t_list, j_list, cookies = extract(text)
    if cookies.get("cookie_coc"):
        try:
            cfg_path = keepalive.DATA_DIR / "cmcc" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
            if not isinstance(cfg, dict):
                cfg = {}
            cfg["cookie_coc"] = cookies["cookie_coc"]
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cfg_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(cfg_path)
            device_steps.append("已从抓包导入 cookie_coc（dev.coc.10086.cn）")
        except Exception:
            pass
    if not t_list:
        if device_steps:
            return {"ok": True, "device_only": True, "steps": device_steps + [
                    "本次未包含有效票据，请直接用手机号 + 验证码登录（将自动复用已保存的设备）"],
                    "account": keepalive.account_status(keepalive._load_account(account_id=account["id"]))}
        raise protocol.ProtocolError("没有从内容里识别到 token / app_token 票据；请确认在打开移动 App 停留 15 秒后导出的抓包或当天日志")

    pairs = build_attempt_pairs(t_list, j_list)
    last_err = ""
    for idx, (tok, jwt) in enumerate(pairs):
        try:
            res = protocol.mint_session(tok, phone, province, city, protocol.DEFAULT_ACT_URL, jwt=jwt)
        except Exception as exc:
            last_err = str(exc)[:140]
            if idx < len(pairs) - 1:
                time.sleep(1.2)
            continue

        # 找到真实有效的 app_token！立即落库并交给保活模块全套刷新
        new_jwt = res.get("jwt") or jwt or ""
        qwhd_direct = res.get("token") or cookies.get("QWHD_SESSION_TOKEN") or ""
        cmcc.update({
            "jwt": new_jwt or cmcc.get("jwt") or "",
            "need_sms": False,
            "last_error": "",
            "session_mode": "synced_app",
            "device_isolated": False,
            "native_risk_until": 0,
        })
        extra["cmcc"] = cmcc
        keepalive._save_account(
            account["id"],
            app_token=tok,
            session_token=qwhd_direct or account.get("session_token") or "",
            coc3_ticket=tok,
            extra=extra,
        )
        # 顺带保存 cookie_coc（若有）以便 H5 请求使用
        if cookies.get("HLWHD_SESSION_TOKEN"):
            cmcc["wed_session_token"] = cookies["HLWHD_SESSION_TOKEN"]
            extra["cmcc"] = cmcc
            keepalive._save_account(account["id"], extra=extra)

        refreshed = keepalive.refresh_account(account_id=account["id"])
        steps = device_steps + [
            f"已从导入内容中验证出有效票据（候选第 {idx + 1} 组）",
            "已用 appTokenLogin 纯换票建立活动会话（未发送短信、未调用 autoLogin）",
        ] + list(refreshed.get("steps") or [])
        return {
            "ok": bool(refreshed.get("ok") or True),
            "native_session_ok": refreshed.get("native_session_ok"),
            "h5_web_ok": refreshed.get("h5_web_ok"),
            "steps": steps,
            "account": refreshed.get("account") or keepalive.account_status(keepalive._load_account(account_id=account["id"])),
        }

    if device_steps:
        return {"ok": True, "device_only": True, "steps": device_steps + [
                "导入的票据已过期，但设备档案已就绪；现在只需用手机号 + 验证码登录即可解锁全部活动"],
                "account": keepalive.account_status(keepalive._load_account(account_id=account["id"]))}
    raise protocol.ProtocolError(
        f"提取到 {len(t_list)} 个候选 token，但 appTokenLogin 换票均未通过（最后错误：{last_err or '未知'}）。"
        "说明票据已过期，请在手机上保持移动 App 前台打开 15 秒后重新导出最新抓包或当天 cmcc_log 日志。"
    )
