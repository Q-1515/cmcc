"""全渠道消息推送中心：Server酱 / Bark / 企业微信 / 钉钉 / 飞书 / Telegram /
PushPlus / PushMe / WxPusher / SMTP 邮件 / 自定义 Webhook + 站内通知 + 浏览器通知。"""

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import smtplib
import ssl
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

from core import now_iso

ROOT = Path(__file__).resolve().parent.parent
NOTIFY_USERS_PATH = Path(os.environ.get("PANEL_NOTIFY_USERS", ROOT / "data" / "notify_users.json"))
EVENT_FLAGS = ("notify_on_success", "notify_on_failure", "notify_on_prize", "notify_on_alert", "notify_on_ai")
MASK = "••••"
_notif_lock = threading.Lock()

CHANNELS = [
    {"id": "serverchan", "name": "Server 酱", "icon": "bell", "desc": "微信服务号推送（Turbo / 旧版 SendKey 均可）",
     "fields": [("notify_serverchan_key", "SendKey", "SCT… 或 SCU…")]},
    {"id": "bark", "name": "Bark", "icon": "bell", "desc": "iOS / Android App 推送，支持分组与音效",
     "fields": [("notify_bark_url", "推送地址", "https://api.day.app/你的设备Key"),
                ("notify_bark_sound", "音效（可选）", "bell / pulse / minimus")]},
    {"id": "wecom", "name": "企业微信机器人", "icon": "bell", "desc": "群机器人 Webhook，Markdown 卡片",
     "fields": [("notify_wecom_webhook", "Webhook 地址或 Key", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…")]},
    {"id": "dingtalk", "name": "钉钉机器人", "icon": "bell", "desc": "群机器人 Webhook，支持加签校验",
     "fields": [("notify_dingtalk_webhook", "Webhook 地址", "https://oapi.dingtalk.com/robot/send?access_token=…"),
                ("notify_dingtalk_secret", "加签密钥（可选）", "SEC…")]},
    {"id": "feishu", "name": "飞书机器人", "icon": "bell", "desc": "群机器人 Webhook，支持签名校验",
     "fields": [("notify_feishu_webhook", "Webhook 地址", "https://open.feishu.cn/open-apis/bot/v2/hook/…"),
                ("notify_feishu_secret", "签名密钥（可选）", "留空表示未开启签名")]},
    {"id": "telegram", "name": "Telegram Bot", "icon": "bell", "desc": "机器人私聊或频道推送",
     "fields": [("notify_telegram_token", "Bot Token", "123456:ABC…"),
                ("notify_telegram_chat_id", "Chat ID", "-100… 或 12345678")]},
    {"id": "pushplus", "name": "PushPlus", "icon": "bell", "desc": "微信公众号 / 企业微信 / 邮件聚合推送",
     "fields": [("notify_pushplus_token", "Token", "pushplus 官网获取"),
                ("notify_pushplus_topic", "群组编码（可选）", "留空为单人推送")]},
    {"id": "pushme", "name": "PushMe", "icon": "bell", "desc": "Android 轻量推送 App，装 App 获取 push_key 即可",
     "fields": [("notify_pushme_key", "push_key", "PushMe App 里获取"),
                ("notify_pushme_url", "服务地址（可选）", "留空用官方 https://push.i-i.me/"),
                ("notify_pushme_group", "消息分组（可选）", "留空为移动活动助手")]},
    {"id": "wxpusher", "name": "WxPusher", "icon": "bell", "desc": "微信实时推送，支持多人 UID",
     "fields": [("notify_wxpusher_token", "应用 Token", "AT_…"),
                ("notify_wxpusher_uids", "用户 UID（逗号分隔）", "UID_…,UID_…")]},
    {"id": "email", "name": "邮件 SMTP", "icon": "bell", "desc": "QQ / 163 / Gmail 等 SMTP 邮箱",
     "fields": [("notify_smtp_host", "SMTP 主机", "smtp.qq.com"),
                ("notify_smtp_port", "端口", "465 / 587 / 25"),
                ("notify_smtp_user", "账号", "xxx@qq.com"),
                ("notify_smtp_pass", "授权码", "邮箱授权码"),
                ("notify_smtp_from", "发件人（可选）", "默认同账号"),
                ("notify_smtp_to", "收件人（逗号分隔）", "yyy@qq.com")]},
    {"id": "webhook", "name": "自定义 Webhook", "icon": "bell", "desc": "对接任意 HTTP 服务、Home Assistant、n8n 等",
     "fields": [("notify_webhook_url", "请求地址", "https://…"),
                ("notify_webhook_headers", "请求头 JSON（可选）", '{"Authorization":"Bearer …"}'),
                ("notify_webhook_body", "正文模板（可选）", '{"title":"{{title}}","body":"{{body}}"}')]},
]

# 兼容旧版设置字段
LEGACY_MAP = {
    "notify_serverchan_key": "serverchan_sendkey",
    "notify_bark_url": "bark_url",
}


def get_cfg(settings, key):
    value = settings.get(key) or ""
    if not value and key in LEGACY_MAP:
        value = settings.get(LEGACY_MAP[key]) or ""
    return str(value).strip()


def channel_configured(channel_id, settings):
    fields = next((c["fields"] for c in CHANNELS if c["id"] == channel_id), [])
    if not fields:
        return False
    required = [f[0] for f in fields if "可选" not in f[1]]
    return all(get_cfg(settings, key) for key in required)


def _post_json(url, payload, headers=None, timeout=10):
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(4096).decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        if isinstance(data, dict) and str(data.get("code", data.get("errcode", 0))) not in ("0", "200", "0.0"):
            raise RuntimeError(raw[:200])
        return raw


def _dingtalk_sign(secret):
    stamp = str(int(time.time() * 1000))
    h = hmac.new(secret.encode("utf-8"), (stamp + "\n" + secret).encode("utf-8"), hashlib.sha256).digest()
    return stamp, base64.b64encode(h).decode("utf-8")


def _feishu_sign(secret):
    stamp = str(int(time.time()))
    h = hmac.new(secret.encode("utf-8"), (stamp + "\n" + secret).encode("utf-8"), hashlib.sha256).digest()
    return stamp, base64.b64encode(h).decode("utf-8")


def _send_one(channel_id, title, body, settings):
    cfg = lambda k: get_cfg(settings, k)

    if channel_id == "serverchan":
        key = cfg("notify_serverchan_key")
        data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
        if key.startswith("sctp"):
            url = "https://sctapi.ftqq.com/" + key + ".send"
        else:
            url = "https://sc.ftqq.com/" + key + ".send"
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(2048).decode("utf-8", "replace")
            if '"errno":0' not in raw and '"code":0' not in raw and '"errcode":0' not in raw:
                raise RuntimeError(raw[:180])
        return "已送达"

    if channel_id == "bark":
        base = cfg("notify_bark_url").rstrip("/")
        payload = {"title": title, "body": body, "group": "移动活动助手"}
        sound = cfg("notify_bark_sound")
        if sound:
            payload["sound"] = sound
        _post_json(base, payload)
        return "已送达"

    if channel_id == "wecom":
        url = cfg("notify_wecom_webhook")
        if not url.startswith("http"):
            url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + url
        _post_json(url, {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{body}"}})
        return "已送达"

    if channel_id == "dingtalk":
        url = cfg("notify_dingtalk_webhook")
        secret = cfg("notify_dingtalk_secret")
        if secret:
            stamp, sign = _dingtalk_sign(secret)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={stamp}&sign={urllib.parse.quote(sign)}"
        _post_json(url, {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n\n{body}"}})
        return "已送达"

    if channel_id == "feishu":
        url = cfg("notify_feishu_webhook")
        secret = cfg("notify_feishu_secret")
        payload = {"msg_type": "interactive", "card": {
            "header": {"title": {"tag": "plain_text", "content": title}, "template": "blue"},
            "elements": [{"tag": "markdown", "content": body}]}}
        if secret:
            stamp, sign = _feishu_sign(secret)
            payload["timestamp"] = stamp
            payload["sign"] = sign
        _post_json(url, payload)
        return "已送达"

    if channel_id == "telegram":
        token = cfg("notify_telegram_token")
        chat = cfg("notify_telegram_chat_id")
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        _post_json(url, {"chat_id": chat, "text": f"{title}\n\n{body}"})
        return "已送达"

    if channel_id == "pushplus":
        payload = {"token": cfg("notify_pushplus_token"), "title": title, "content": body, "template": "html"}
        topic = cfg("notify_pushplus_topic")
        if topic:
            payload["topic"] = topic
        _post_json("https://www.pushplus.plus/send", payload)
        return "已送达"

    if channel_id == "pushme":
        url = cfg("notify_pushme_url") or "https://push.i-i.me/"
        group = cfg("notify_pushme_group") or "移动活动助手"
        data = urllib.parse.urlencode({
            "push_key": cfg("notify_pushme_key"),
            "title": f"{title}[#{group}]",
            "content": body,
            "type": "text",
        }).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(2048).decode("utf-8", "replace")
            if resp.status >= 400:
                raise RuntimeError(raw[:180])
        return "已送达"

    if channel_id == "wxpusher":
        uids = [u.strip() for u in cfg("notify_wxpusher_uids").split(",") if u.strip()]
        payload = {"appToken": cfg("notify_wxpusher_token"), "content": f"{title}\n\n{body}",
                   "uids": uids, "contentType": 1}
        _post_json("https://wxpusher.zjiecode.com/api/send/message", payload)
        return "已送达"

    if channel_id == "email":
        host = cfg("notify_smtp_host")
        try:
            port = int(cfg("notify_smtp_port") or 465)
        except ValueError:
            port = 465
        user = cfg("notify_smtp_user")
        pwd = cfg("notify_smtp_pass")
        sender = cfg("notify_smtp_from") or user
        to = [x.strip() for x in cfg("notify_smtp_to").split(",") if x.strip()]
        if not to:
            raise RuntimeError("未填写收件人")
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = sender
        msg["To"] = ", ".join(to)
        msg.set_content(f"{title}\n\n{body}\n\n—— 移动活动助手")
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=12, context=ssl.create_default_context()) as smtp:
                smtp.login(user, pwd)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=12) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(user, pwd)
                smtp.send_message(msg)
        return "已送达"

    if channel_id == "webhook":
        url = cfg("notify_webhook_url")
        headers = {}
        raw_headers = cfg("notify_webhook_headers")
        if raw_headers:
            try:
                headers = json.loads(raw_headers)
            except ValueError:
                raise RuntimeError("请求头不是合法 JSON")
        tpl = cfg("notify_webhook_body")
        if tpl:
            try:
                payload = json.loads(tpl.replace("{{title}}", json.dumps(title, ensure_ascii=False))
                                     .replace("{{body}}", json.dumps(body, ensure_ascii=False)))
            except ValueError:
                raise RuntimeError("正文模板不是合法 JSON")
        else:
            payload = {"title": title, "body": body, "time": now_iso()}
        _post_json(url, payload, headers=headers)
        return "已送达"

    raise RuntimeError("未知推送渠道：" + channel_id)


def test_channel(channel_id, settings):
    if channel_id not in {c["id"] for c in CHANNELS}:
        raise RuntimeError("未知推送渠道")
    if not channel_configured(channel_id, settings):
        raise RuntimeError("该渠道尚未配置完整")
    title = "移动活动助手 · 推送测试"
    body = f"所有渠道已打通，测试消息发送成功。\n时间：{now_iso()}"
    try:
        detail = _send_one(channel_id, title, body, settings)
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"{channel_id} 发送失败：{reason}") from None
    return {"ok": True, "channel": channel_id, "detail": detail}


def channel_status(settings):
    return [{"id": c["id"], "name": c["name"], "desc": c["desc"], "icon": c["icon"],
             "configured": channel_configured(c["id"], settings),
             "fields": [{"key": k, "label": label, "placeholder": ph} for k, label, ph in c["fields"]]}
            for c in CHANNELS]


# ---------------- 按用户独立推送配置 ----------------
def _all_field_keys():
    keys = []
    for c in CHANNELS:
        keys.extend(f[0] for f in c["fields"])
    keys.extend(LEGACY_MAP.values())
    return keys


def _allowed_keys():
    return set(_all_field_keys()) | {"notify_enabled"} | set(EVENT_FLAGS)


def _flag_on(cfg, key, default=True):
    if key not in cfg or cfg[key] in (None, ""):
        return default
    return str(cfg[key]).strip().lower() in ("1", "true", "on", "yes")


def _load_user_map():
    try:
        if NOTIFY_USERS_PATH.exists():
            data = json.loads(NOTIFY_USERS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_user_map(data):
    NOTIFY_USERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(NOTIFY_USERS_PATH) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, NOTIFY_USERS_PATH)


def _known_users():
    try:
        import auth
        return [str(u["user"]) for u in auth.list_users()]
    except Exception:
        return list(_load_user_map().keys())


def user_settings(user):
    return dict(_load_user_map().get(str(user)) or {})


def remove_user(user):
    """删除用户时清理其推送配置。"""
    with _notif_lock:
        data = _load_user_map()
        if str(user) in data:
            data.pop(str(user), None)
            _save_user_map(data)


def save_user_settings(user, updates):
    user = str(user or "")
    if not user:
        raise RuntimeError("缺少用户名")
    allowed = _allowed_keys()
    clean = {}
    for key, value in (updates or {}).items():
        if key not in allowed:
            continue
        if isinstance(value, str) and MASK in value:
            continue
        if isinstance(value, bool):
            clean[key] = 1 if value else 0
        elif value is None:
            clean[key] = ""
        else:
            clean[key] = str(value).strip()
    with _notif_lock:
        data = _load_user_map()
        cfg = dict(data.get(user) or {})
        for key, value in clean.items():
            if value == "":
                cfg.pop(key, None)
            else:
                cfg[key] = value
        data[user] = cfg
        _save_user_map(data)
    return cfg


def ensure_migrated(db):
    """首次启用按用户推送时，把旧版全局渠道配置迁移给现有用户，并清空全局渠道字段。"""
    if NOTIFY_USERS_PATH.exists():
        return
    glob = db.get_settings()
    keys = set(_all_field_keys()) | {"notify_enabled"} | set(EVENT_FLAGS)
    inherited = {k: glob[k] for k in keys if glob.get(k) not in (None, "")}
    with _notif_lock:
        if NOTIFY_USERS_PATH.exists():
            return
        data = {u: dict(inherited) for u in _known_users()}
        _save_user_map(data)
        wipe = {k: "" for k in keys if k in glob}
        if wipe:
            db.set_settings(wipe)


def user_channel_status(user):
    return channel_status(user_settings(user))


def user_summary():
    data = _load_user_map()
    out = []
    for uname in _known_users():
        cfg = data.get(uname) or {}
        out.append({
            "user": uname,
            "enabled": _flag_on(cfg, "notify_enabled"),
            "channels": [c["id"] for c in CHANNELS if channel_configured(c["id"], cfg)],
            "events": {k: _flag_on(cfg, k) for k in EVENT_FLAGS},
        })
    return out


def test_user_channel(user, channel_id=None):
    cfg = user_settings(user)
    ids = {c["id"] for c in CHANNELS}
    targets = [channel_id] if channel_id else [c["id"] for c in CHANNELS if channel_configured(c["id"], cfg)]
    if not targets:
        raise RuntimeError("该用户尚未配置任何推送渠道")
    title = "移动活动助手 · 推送测试"
    body = f"用户 {user} 的推送渠道测试送达。\n时间：{now_iso()}"
    results = {}
    for cid in targets:
        if cid not in ids:
            raise RuntimeError("未知推送渠道")
        if not channel_configured(cid, cfg):
            raise RuntimeError("渠道 %s 尚未配置完整" % cid)
        try:
            results[cid] = _send_one(cid, title, body, cfg)
        except Exception as exc:
            results[cid] = "失败：" + str(getattr(exc, "reason", exc))[:180]
    if channel_id:
        val = results[channel_id]
        if val.startswith("失败："):
            raise RuntimeError(val)
        return {"ok": True, "user": user, "channels": [channel_id], "detail": val}
    ok = [cid for cid, val in results.items() if not val.startswith("失败：")]
    if not ok:
        raise RuntimeError("全部渠道发送失败：" + "；".join(results.values())[:300])
    return {"ok": True, "user": user, "channels": ok, "results": results}


def send_event(db, event_type, title, body, hub=None):
    """按每个用户各自的渠道与事件开关推送 + 站内通知；任何失败不影响其它用户/渠道。"""
    ensure_migrated(db)
    flag = {
        "success": "notify_on_success",
        "failure": "notify_on_failure",
        "prize": "notify_on_prize",
        "alert": "notify_on_alert",
        "ai": "notify_on_ai",
    }.get(event_type, "notify_on_alert")

    # 站内通知全局记录一次
    try:
        db.add_notification(event_type, title, body, "inbox")
        if hub:
            row = db.list_notifications(limit=1)
            if row:
                hub.publish({"type": "notification", "notification": row[0]})
    except Exception:
        pass

    user_map = _load_user_map()
    jobs = []
    for uname in _known_users():
        cfg = user_map.get(uname)
        if cfg is None:
            continue  # 未配置用户级推送的用户不接收外部推送
        if not _flag_on(cfg, "notify_enabled") or not _flag_on(cfg, flag):
            continue
        for cid in [c["id"] for c in CHANNELS if channel_configured(c["id"], cfg)]:
            jobs.append((uname, cid, cfg))

    if not jobs:
        return {"channels": [], "sent": 0, "failed": 0}

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_send_one, cid, title, body, cfg): (uname, cid)
                   for uname, cid, cfg in jobs}
        done, pending = concurrent.futures.wait(futures.keys(), timeout=20)
        for future in done:
            key = futures[future]
            try:
                future.result()
                results[key] = "ok"
            except Exception as exc:
                results[key] = str(getattr(exc, "reason", exc))[:180]
        for future in pending:
            key = futures[future]
            future.cancel()
            results[key] = "发送超时"

    sent = ["%s/%s" % key for key, val in results.items() if val == "ok"]
    failed = {"%s/%s" % key: val for key, val in results.items() if val != "ok"}
    for key, err in failed.items():
        try:
            db.add_notification("alert", "推送失败：" + key, err, "push:" + key)
        except Exception:
            pass
    return {"channels": sent, "sent": len(sent), "failed": len(failed), "errors": failed}
