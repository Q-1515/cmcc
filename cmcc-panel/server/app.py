"""面板 HTTP 服务：前后端同源一体化 + REST API + SSE 实时日志 + AI 自适应调度 + 全渠道推送。"""

import argparse
import json
import mimetypes
import queue
import re
import sys
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import auth as authmod
authmod.ensure_bootstrap()
import notify as notify_mod
from auto_scheduler import AutoScheduler
from cmcc import keepalive as keepalive_mod
from cmcc import quick_add as quick_add_mod
from cmcc import session_import as session_import_mod
from cmcc.protocol import ProtocolError
import scripts_upload as scripts_mod
from core import (
    BOOL_SETTINGS,
    DB_FILE,
    VERSION,
    WEB_DIR,
    Database,
    Hub,
    _account_has,
    account_province,
    account_province_name,
    accounts_ready,
    load_tasks,
    now_iso,
    read_log,
    task_applicable,
    task_config_state,
    task_scope_label,
)
from runner import Runner, Scheduler, TaskError, cron_next

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

DB = Database()
HUB = Hub()
RUNNER = Runner(DB, HUB)
NOTIFY = notify_mod
RUNNER.notify = NOTIFY
AUTO = AutoScheduler(DB, RUNNER, HUB, NOTIFY)
RUNNER.on_finish = AUTO.on_run_finished
SCHED = Scheduler(DB, RUNNER, HUB, AUTO)
scripts_mod.set_resync_callback(AUTO.sync_all)
NOTIFY.ensure_migrated(DB)

# 管理员端仅开放后台管理接口；以下用户业务接口仅用户端可写。
# 管理员 GET 这些接口返回空数据（兼容旧版页面缓存，避免误判登录过期闪退），写操作一律 403。
USER_ONLY_PREFIXES = (
    "/api/account", "/api/accounts", "/api/runs",
    "/api/prizes", "/api/earnings", "/api/auto", "/api/schedules",
    "/api/timers", "/api/notifications",
)
ADMIN_EMPTY_GET = {
    "/api/runs": {"runs": []},
    "/api/prizes": {"prizes": []},
    "/api/prizes/summary": {"total": 0, "count": 0, "money": 0, "kinds": []},
    "/api/earnings": {"total": 0, "count": 0, "items": [], "months": [], "kinds": []},
    "/api/account/assets": {},
    "/api/account/status": {"accounts": []},
    "/api/accounts": {"accounts": []},
    "/api/schedules": {"schedules": []},
    "/api/timers": {"timers": []},
    "/api/notifications": {"notifications": [], "unread": 0},
    "/api/auto": {"auto": {"enabled": True, "plans": [], "decisions": [],
                           "decisions_today": 0, "active_plans": 0, "ok_rate": 0, "upcoming": []}},
}

MASK = "••••"
SECRET_FIELDS = (
    "api_token", "notify_serverchan_key", "notify_bark_url",
    "notify_dingtalk_secret", "notify_feishu_secret", "notify_telegram_token",
    "notify_pushplus_token", "notify_pushme_key", "notify_wxpusher_token", "notify_smtp_pass",
    "notify_webhook_headers", "serverchan_sendkey", "bark_url",
)


def mask_secret(value):
    value = str(value or "")
    if not value:
        return ""
    if len(value) <= 8:
        return MASK
    return value[:5] + MASK + value[-3:]


def public_settings():
    data = DB.get_settings()
    for key in SECRET_FIELDS:
        if data.get(key):
            data[key] = mask_secret(data[key])
    data["has_api_token"] = bool(data.get("api_token"))
    return data


def task_views(account_id=None):
    config = load_tasks()
    accounts = DB.list_accounts(with_secrets=True)
    account = next((a for a in accounts if a["id"] == account_id), None) if account_id else None
    if account is None and not account_id and accounts:
        account = accounts[0]
    last_runs = DB.last_runs_by_task(account_id if account else None)
    active = {}
    for row in DB.list_runs(limit=100, account_id=account["id"] if account else None):
        if row["status"] in ("queued", "running"):
            active[row["task_id"]] = row["status"]
    task_switches = DB.account_task_map(account["id"]) if account else {}
    schedules = {row["task_id"]: row for row in DB.list_schedules()}
    auto_plans = {}
    for plan in AUTO.planner_views(account["id"] if account else None):
        auto_plans.setdefault(plan["task_id"], []).append(plan)

    views = []
    for task in config["tasks"]:
        internal = bool(task.get("internal"))
        ready, reason = task_config_state(task)
        if account is not None:
            applicable, skip_reason = task_applicable(account, task)
            auth_ok = all(_account_has(account, f) for f in (task.get("requires") or []))
            if not auth_ok:
                auth_reason = skip_reason or "缺少账号凭证"
        else:
            applicable, skip_reason = (ready, reason) if not task.get("requires") else accounts_ready(
                accounts, task.get("requires") or [])
            auth_ok, auth_reason = applicable, skip_reason
        last = last_runs.get(task["id"])
        schedule = schedules.get(task["id"])
        plans = auto_plans.get(task["id"]) or []
        primary_plan = min(plans, key=lambda p: p["next_run"]) if plans else None

        if internal:
            state, state_text = ("ready", "可运行") if ready else ("unconfigured", reason)
        elif active.get(task["id"]):
            state, state_text = active[task["id"]], "执行中"
        elif not applicable:
            state, state_text = "skipped", skip_reason
        elif account is not None and task_switches.get(task["id"], True) is False:
            state, state_text = "paused", "未对该账号启用"
        elif last and last["status"] == "success":
            state, state_text = "done", "上次成功"
        elif last and last["status"] == "failed":
            state, state_text = "failed", "上次失败"
        else:
            state, state_text = "ready", "可参与"

        views.append(
            {
                "id": task["id"],
                "name": task["name"],
                "group": task.get("group"),
                "desc": task.get("desc", ""),
                "tags": task.get("tags", []),
                "requires": task.get("requires", []),
                "per_account": task.get("per_account", True),
                "internal": internal,
                "uploaded": bool(task.get("uploaded")),
                "channel": task.get("channel") or "h5",
                "executor": task["executor"].get("type"),
                "ready": bool(ready and applicable and not internal) if not internal else bool(ready),
                "applicable": bool(applicable),
                "enabled": True if internal else (bool(task_switches.get(task["id"], True)) if account else True),
                "skip_reason": "" if internal else ("" if applicable else skip_reason),
                "scope_label": task_scope_label(task),
                "state": state,
                "state_text": state_text,
                "last_run": None if not last else {
                    "id": last["id"],
                    "status": last["status"],
                    "summary": last["summary"],
                    "ended_at": last["ended_at"] or last["queued_at"],
                    "account": last["account_label"],
                },
                "schedule": None if not schedule else {
                    "cron": schedule["cron"],
                    "enabled": bool(schedule["enabled"]),
                    "next_fire": cron_next(schedule["cron"]) if schedule["enabled"] else "",
                },
                "auto": None if not primary_plan else {
                    "next_run": primary_plan["next_run"],
                    "interval_min": primary_plan["interval_min"],
                    "signal": primary_plan["last_signal"],
                    "note": primary_plan["note"],
                    "enabled": primary_plan["enabled"],
                },
            }
        )
    return config, views, account



PRIZE_MONEY_PATTERNS = (
    re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)"),
    re.compile(r"(\d+(?:\.\d+)?)\s*元(?:话费|话费券|券|红包|现金)?"),
    re.compile(r"满\s*\d+(?:\.\d+)?\s*减\s*(\d+(?:\.\d+)?)"),
)
PRIZE_TRAFFIC = re.compile(r"(\d+(?:\.\d+)?)\s*(G|GB|M|MB)(?:流量)?", re.I)


THIRD_PARTY_BRANDS = (
    "天猫", "淘宝", "京东", "拼多多", "饿了么", "美团", "外卖", "滴滴", "一嗨", "携程",
    "飞猪", "去哪儿", "同程", "加油", "商超", "电影", "茶饮", "咖啡", "肯德基", "麦当劳",
    "超市", "商城", "购物", "租车", "出行", "券包", "兑换券", "水果", "生鲜", "服饰",
)


def prize_kind(title):
    """奖品归类：话费 / 话费券 / 流量 / 第三方券 / 会员权益 / 积分豆 / 权益。

    只有明确指向中国移动话费或现金的奖励才计入话费收益；
    天猫、滴滴、租车等第三方满减券属于「第三方券」，不折算为话费金额。
    """
    text = str(title or "")
    if "流量" in text or PRIZE_TRAFFIC_RE.search(text):
        return "流量"
    if any(k in text for k in ("会员", "短剧", "视频", "咪咕", "体验券")):
        return "会员权益"
    if any(k in text for k in ("金豆", "AI豆", "AI 豆", "阳光值", "积分", "金币", "豆苗")):
        return "积分豆"
    if "话费券" in text or "充值券" in text or ("话费" in text and "券" in text):
        return "话费券"
    if any(k in text for k in ("话费", "现金", "话费红包")) and not any(k in text for k in THIRD_PARTY_BRANDS):
        return "话费"
    if any(k in text for k in THIRD_PARTY_BRANDS) or any(k in text for k in ("券", "满减", "优惠", "代金")):
        return "第三方券"
    return "权益"


def prize_value(title):
    """仅解析真正的话费/现金面值与流量额度；第三方券、会员、积分不计金额。"""
    text = str(title or "")
    kind = prize_kind(text)
    money = 0.0
    if kind in ("话费", "话费券"):
        for pat in PRIZE_MONEY_PATTERNS:
            m = pat.search(text)
            if m:
                money = float(m.group(1))
                break
    traffic = 0.0
    if kind == "流量":
        m = PRIZE_TRAFFIC.search(text)
        if m:
            val = float(m.group(1))
            traffic = val if m.group(2).upper().startswith("G") else val / 1024.0
    return money, traffic


def prize_summary(account_id=None):
    rows = DB.list_prizes(limit=1000, account_id=account_id)
    groups = {}
    total, traffic, count = 0.0, 0.0, 0
    for row in rows:
        money, gb = prize_value(row.get("title"))
        if not money and row.get("amount"):
            money = float(row["amount"])
        key = row.get("task_id") or row.get("task_name") or "其他"
        g = groups.setdefault(key, {"task_id": key, "task_name": row.get("task_name") or key,
                                    "count": 0, "amount": 0.0, "traffic_g": 0.0})
        g["count"] += 1
        g["amount"] += money
        g["traffic_g"] += gb
        total += money
        traffic += gb
        count += 1
    items = sorted(groups.values(), key=lambda x: (-x["amount"], -x["count"]))
    for g in items:
        g["amount"] = round(g["amount"], 2)
        g["traffic_g"] = round(g["traffic_g"], 2)
    return {"total_amount": round(total, 2), "total_traffic_g": round(traffic, 2),
            "total_count": count, "activity_count": len(items), "groups": items}



PRIZE_TRAFFIC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(G|GB|M|MB)(?:流量)?", re.I)


def _month_of(value):
    text = str(value or "")
    return text[:7] if re.fullmatch(r"\d{4}-\d{2}", text[:7]) else ""


def earnings_report(account_id=None, month=None, kind=None, q=None):
    """收益中心：按月 / 分类 / 活动来源 / 手机号汇总（金额单位：分）。"""
    rows = DB.list_prizes(limit=2000)
    if account_id:
        acc = DB.one("SELECT phone FROM accounts WHERE id=?", (account_id,))
        phone = (acc or {}).get("phone") or ""
        rows = [r for r in rows
                if r.get("account_id") == account_id
                or (not r.get("account_id") and phone and phone in (r.get("account") or ""))]
    today = time.strftime("%Y-%m-%d")
    cur_month = month or time.strftime("%Y-%m")

    months = sorted({_month_of(r.get("created_at")) for r in rows if _month_of(r.get("created_at"))}, reverse=True)
    if time.strftime("%Y-%m") not in months:
        months.insert(0, time.strftime("%Y-%m"))

    def enrich(row):
        title = row.get("title") or ""
        money, gb = prize_value(title)
        if not money and row.get("amount"):
            try:
                money = float(row["amount"])
            except (TypeError, ValueError):
                money = 0.0
        k = prize_kind(title)
        amount_cents = int(round(money * 100))
        return {
            "id": row.get("id"), "run_id": row.get("run_id"),
            "task_id": row.get("task_id") or "", "task_name": row.get("task_name") or "",
            "title": title, "kind": k,
            "amount_cents": amount_cents,
            "cash_amount_cents": amount_cents if k == "话费" else 0,
            "coupon_amount_cents": amount_cents if k == "话费券" else 0,
            "traffic_g": round(gb, 2),
            "code": row.get("code") or "", "account": row.get("account") or "",
            "account_id": row.get("account_id") or "",
            "created_at": row.get("created_at") or "", "month": _month_of(row.get("created_at")),
        }

    items = [enrich(r) for r in rows]
    in_month = [x for x in items if x["month"] == cur_month]

    def summarize(group):
        by_kind, by_activity, by_phone = {}, {}, {}
        total_cents, coupon_cents, traffic, count = 0, 0, 0.0, 0
        for x in group:
            count += 1
            total_cents += x.get("cash_amount_cents", 0)
            coupon_cents += x.get("coupon_amount_cents", 0)
            traffic += x["traffic_g"]
            k = by_kind.setdefault(x["kind"], {"kind": x["kind"], "count": 0, "amount_cents": 0, "traffic_g": 0.0})
            k["count"] += 1; k["amount_cents"] += x["amount_cents"]; k["traffic_g"] = round(k["traffic_g"] + x["traffic_g"], 2)
            a = by_activity.setdefault(x["task_id"], {"activity": x["task_name"] or x["task_id"], "task_id": x["task_id"],
                                                      "count": 0, "amount_cents": 0, "traffic_g": 0.0})
            a["count"] += 1; a["amount_cents"] += x["amount_cents"]; a["traffic_g"] = round(a["traffic_g"] + x["traffic_g"], 2)
            ph = (x["account"] or "").replace("主号 ", "") or "未知号码"
            p = by_phone.setdefault(ph, {"phone": ph, "count": 0, "amount_cents": 0, "traffic_g": 0.0,
                                         "last": ""})
            p["count"] += 1; p["amount_cents"] += x["amount_cents"]; p["traffic_g"] = round(p["traffic_g"] + x["traffic_g"], 2)
            if x["created_at"] > p["last"]:
                p["last"] = x["created_at"]
        return {
            "total_count": count, "total_amount_cents": total_cents,
            "total_coupon_cents": coupon_cents,
            "total_traffic_g": round(traffic, 2),
            "by_kind": sorted(by_kind.values(), key=lambda v: (-v["amount_cents"], -v["count"])),
            "by_activity": sorted(by_activity.values(), key=lambda v: (-v["amount_cents"], -v["count"])),
            "by_phone": sorted(by_phone.values(), key=lambda v: (-v["amount_cents"], -v["count"])),
        }

    month_summary = summarize(in_month)
    # 今日
    today_items = [x for x in items if str(x["created_at"])[:10] == today]
    # 明细筛选
    q = (q or "").strip().lower()
    detail = in_month if not month or True else items
    if month:
        detail = [x for x in items if x["month"] == cur_month]
    else:
        detail = items
    if kind:
        detail = [x for x in detail if x["kind"] == kind]
    if q:
        detail = [x for x in detail
                  if q in ((x["title"] + " " + x["task_name"] + " " + x["account"]).lower())]

    return {
        "month": cur_month, "available_months": months,
        "summary": month_summary,
        "overall": summarize(items),
        "today": summarize(today_items),
        "items": sorted(detail, key=lambda x: x["created_at"], reverse=True)[:300],
        "total": len(detail),
    }


def asset_snapshot(account_id=None):
    """从最近一次成功查询里提取账号资产快照（流量余量），并给出登录健康摘要。"""
    snap = {"flow": None, "flow_at": "", "source": ""}
    if account_id:
        row = DB.one("SELECT summary, queued_at, ended_at FROM runs WHERE task_id='ext_unified_flow' "
                     "AND status='success' AND account_id=? ORDER BY id DESC LIMIT 1", (account_id,))
    else:
        row = DB.one("SELECT summary, queued_at, ended_at FROM runs WHERE task_id='ext_unified_flow' "
                     "AND status='success' ORDER BY id DESC LIMIT 1")
    if row:
        text = row.get("summary") or ""
        parts = []
        for m in re.finditer(r"(国内通用|国内其他|专属|定向|通用|其他)\s*([\d.]+)\s*(MB|GB)", text):
            val = float(m.group(2))
            gb = val / 1024.0 if m.group(3).upper() == "MB" else val
            parts.append({"label": m.group(1), "g": round(gb, 2)})
        if parts:
            snap["flow"] = {"parts": parts, "total_g": round(sum(p["g"] for p in parts), 2)}
            snap["flow_at"] = row.get("ended_at") or row.get("queued_at") or ""
            snap["source"] = "最近一次流量余量查询"
    return snap


class Handler(BaseHTTPRequestHandler):
    server_version = "CMCCPanel/" + VERSION
    protocol_version = "HTTP/1.1"

    # ---------------- 基础 ----------------
    def log_message(self, fmt, *args):
        if "/api/events" in getattr(self, "path", ""):
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def log_error(self, fmt, *args):
        # 畸形 HTTP 请求可能在 self.path 建立前就触发 send_error，避免二次异常刷屏
        if hasattr(self, "path"):
            self.log_message(fmt, *args)

    def _internal_ids(self):
        return {t["id"] for t in load_tasks()["tasks"] if t.get("internal")}

    def _origin(self):
        return self.headers.get("Origin") or ""

    def _same_origin(self, origin):
        """同源请求永远放行：前端与 API 由同一服务提供，不依赖外部来源白名单。"""
        host = (self.headers.get("Host") or "").strip().lower()
        if not origin or not host or origin in ("null", "file://"):
            return True
        try:
            return urllib.parse.urlparse(origin).netloc.lower() == host
        except ValueError:
            return False

    def _origin_allowed(self, origin):
        if self._same_origin(origin):
            return True
        if not origin:
            return True
        if origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
            return True
        configured = str(DB.get_settings().get("allowed_origins") or "")
        allowed = {item.strip().rstrip("/") for item in configured.split(",") if item.strip()}
        return origin.rstrip("/") in allowed

    def _token_ok(self):
        """接口令牌校验：未配置令牌时，仅在未启用登录的情况下放行。"""
        expected = str(DB.get_settings().get("api_token") or "")
        if not expected:
            return not authmod.enabled()
        given = self.headers.get("X-Panel-Token") or ""
        if not given:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            given = (query.get("token") or [""])[0]
        return given == expected

    def _authed(self):
        """两种身份任一通过即放行：Cookie 会话（浏览器）或 X-Panel-Token（脚本）。"""
        if authmod.session_user(self.headers.get("Cookie") or ""):
            return True
        return self._token_ok()

    def _role(self):
        """当前身份角色：admin / user；有效脚本令牌视为 admin。"""
        role = authmod.session_role(self.headers.get("Cookie") or "")
        if role:
            return role
        return "admin" if self._token_ok() else ""

    def _require_admin(self):
        if self._role() != "admin":
            self._error("仅管理员可执行此操作", 403)
            return False
        return True

    def _login(self):
        if not self._origin_allowed(self._origin()):
            self._error("来源未授权，请在「设置 → 允许的网页来源」中加入该站点", 403)
            return
        body = self._body()
        user = str(body.get("user") or body.get("username") or "").strip()
        password = str(body.get("password") or "")
        remember = bool(body.get("remember"))
        if not authmod.enabled():
            self._error("还没有设置登录账号，先在服务器上执行 auth.set_account()", 503)
            return
        # 按用户名计数（手机网络/代理出口 IP 可能频繁变化，按 IP 会漏掉限流）
        key = ("u:" + user.lower()) if user else self._client_key()
        left = authmod.lock_left(key)
        if left:
            self._json({"error": "失败次数过多，%d 分钟后再试" % ((left + 59) // 60),
                        "retry_after": left, "need_login": True}, 429,
                       extra={"Retry-After": str(left)})
            return
        if not authmod.verify(user, password):
            tries = authmod.note_fail(key)
            time.sleep(0.5)
            msg = "账号或密码不正确"
            if tries:
                msg += "（再错 %d 次要等 %d 分钟）" % (tries, authmod.LOCK // 60)
            else:
                msg += "，已锁定 %d 分钟" % (authmod.LOCK // 60)
            self._json({"error": msg, "need_login": True, "tries_left": tries}, 401)
            return
        authmod.reset_fail(key)
        ttl = authmod.TTL_REMEMBER if remember else authmod.TTL
        self._json({"ok": True, "user": user, "role": authmod.role_of(user),
                    "expires_in": ttl, "remember": remember}, 200,
                   extra={"Set-Cookie": authmod.cookie_header(authmod.issue(user, ttl), ttl)})

    def _client_key(self):
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        return fwd if fwd else (self.client_address[0] if self.client_address else "?")

    def _logout(self):
        self._json({"ok": True}, 200, extra={"Set-Cookie": authmod.clear_cookie()})

    def _password(self):
        """当前登录用户修改自己的密码（需验证旧密码）。"""
        user = authmod.session_user(self.headers.get("Cookie") or "")
        if not user:
            self._error("请先登录", 401)
            return
        body = self._body()
        old = str(body.get("old_password") or "")
        new = str(body.get("new_password") or "")
        if not authmod.verify(user, old):
            self._error("当前密码不正确", 400)
            return
        if len(new) < 6:
            self._error("新密码不能少于 6 位", 400)
            return
        if new == old:
            self._error("新密码不能与当前密码相同", 400)
            return
        authmod.update_user(user, password=new)
        # 旧会话全部失效，仅给当前设备续发新会话
        cookie = authmod.cookie_header(authmod.issue(user, authmod.TTL), authmod.TTL)
        self._json({"ok": True, "user": user}, extra={"Set-Cookie": cookie})

    def _headers_common(self):
        origin = self._origin()
        if origin and self._origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Panel-Token")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")

    def _json(self, payload, status=200, extra=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self._headers_common()
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message, status=400):
        self._json({"error": str(message)}, status)

    def _body(self):
        raw = getattr(self, "_raw_body", None)
        if raw is None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            self._raw_body = raw
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TaskError("请求体不是合法 JSON")
        return data if isinstance(data, dict) else {}

    def _read_body_once(self):
        """在分发前一次性读完请求体，避免提前 401/403 返回时残留字节污染 keep-alive 连接。"""
        length = int(self.headers.get("Content-Length") or 0)
        self._raw_body = self.rfile.read(length) if length > 0 else b""

    # ---------------- 分发 ----------------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._headers_common()
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        self._read_body_once()

        if path == "/api/login" and method == "POST":
            self._login()
            return
        if path == "/api/logout" and method == "POST":
            self._logout()
            return
        if path == "/api/password" and method == "POST":
            self._password()
            return
        if path.startswith("/api/") and path not in ("/api/health", "/api/me", "/api/password") and not self._authed():
            self._json({"error": "登录已过期，请重新登录", "need_login": True}, 401)
            return
        if path.startswith("/api/") and not self._origin_allowed(self._origin()):
            self._error("来源未授权，请在「设置 → 允许的网页来源」中加入该站点", 403)
            return
        if self._role() == "admin" and path.startswith("/api/") and any(
            path == p or path.startswith(p if p.endswith("/") else p + "/")
            for p in USER_ONLY_PREFIXES
        ):
            internal_ids = self._internal_ids()
            allow = False
            m_run = re.fullmatch(r"/api/tasks/([^/]+)/run", path)
            if method == "POST" and m_run and urllib.parse.unquote(m_run.group(1)) in internal_ids:
                allow = True  # 运维诊断工具允许管理员执行
            elif method == "GET" and path == "/api/runs":
                allow = True  # 仅返回内部诊断运行记录（见下方路由过滤）
            elif method == "GET" and re.fullmatch(r"/api/runs/\d+", path):
                row = DB.get_run(int(path.rsplit("/", 1)[1]))
                allow = bool(row and row.get("task_id") in internal_ids)
            if not allow:
                if method == "GET":
                    self._json(ADMIN_EMPTY_GET.get(path, {}))
                else:
                    self._error("管理员端仅用于后台管理，添加账号与运行活动请在用户端完成", 403)
                return

        try:
            if method == "GET" and path == "/api/me":
                user = authmod.session_user(self.headers.get("Cookie") or "")
                self._json({"login": bool(authmod.enabled()), "user": user,
                            "role": self._role(),
                            "auth": "cookie" if user else ("token" if self._token_ok() else "")})
            elif method == "GET" and path == "/api/health":
                self._json({"ok": True, "version": VERSION, "server_time": now_iso()})
            elif method == "GET" and path == "/api/manifest.json":
                self._json({"name": "移动活动助手", "short_name": "移动助手", "start_url": "/",
                            "display": "standalone", "background_color": "#f4f6fb",
                            "theme_color": "#2563eb", "description": "中国移动活动自动托管面板"})
            elif method == "GET" and path == "/api/state":
                self._state()
            elif method == "GET" and path == "/api/events":
                self._stream()
            elif method == "GET" and path == "/api/runs":
                limit = min(int((query.get("limit") or ["100"])[0]), 500)
                account_id = (query.get("account_id") or [""])[0] or None
                rows = DB.list_runs(limit=limit, account_id=account_id)
                if self._role() == "admin":
                    internal_ids = self._internal_ids()
                    rows = [r for r in rows if r.get("task_id") in internal_ids]
                self._json({"runs": rows})
            elif method == "GET" and re.fullmatch(r"/api/runs/\d+", path):
                run_id = int(path.rsplit("/", 1)[1])
                row = DB.get_run(run_id)
                if not row:
                    self._error("运行记录不存在", 404)
                else:
                    row["log"] = read_log(row)
                    self._json({"run": row})
            elif method == "POST" and re.fullmatch(r"/api/runs/\d+/cancel", path):
                run_id = int(path.split("/")[3])
                self._json({"ok": RUNNER.cancel(run_id)})
            elif method == "POST" and re.fullmatch(r"/api/tasks/[^/]+/run", path):
                task_id = urllib.parse.unquote(path.split("/")[3])
                tasks_all = load_tasks()["tasks"]
                internal = any(x.get("id") == task_id and x.get("internal") for x in tasks_all)
                if internal:
                    if not self._require_admin():
                        return
                elif self._role() == "admin":
                    self._error("管理员端仅用于后台管理，添加账号与运行活动请在用户端完成", 403)
                    return
                body = self._body()
                run_ids = RUNNER.enqueue(task_id, body.get("accounts") or None)
                self._json({"run_ids": run_ids})
            elif method == "GET" and path == "/api/prizes":
                account_id = (query.get("account_id") or [""])[0] or None
                self._json({"prizes": DB.list_prizes(limit=300, account_id=account_id)})
            elif method == "GET" and path == "/api/prizes/summary":
                account_id = (query.get("account_id") or [""])[0] or None
                self._json(prize_summary(account_id))
            elif method == "GET" and path == "/api/earnings":
                account_id = (query.get("account_id") or [""])[0] or None
                month = (query.get("month") or [""])[0] or None
                kind = (query.get("kind") or [""])[0] or None
                keyword = (query.get("q") or [""])[0] or None
                self._json(earnings_report(account_id, month=month, kind=kind, q=keyword))
            elif method == "GET" and path == "/api/account/assets":
                account_id = (query.get("account_id") or [""])[0] or None
                self._json(asset_snapshot(account_id))
            elif method == "GET" and path == "/api/account/status":
                self._json({"accounts": keepalive_mod.all_status()})
            elif method == "POST" and path == "/api/account/quick-add/sms":
                body = self._body()
                self._json(quick_add_mod.send_sms(body.get("phone")))
            elif method == "POST" and path == "/api/account/quick-add":
                body = self._body()
                res = quick_add_mod.add_and_login(
                    DB, body.get("phone"), body.get("code"), name=body.get("name"))
                aid = res["id"]
                try:
                    keepalive_mod.refresh_account(account_id=aid)
                except Exception:
                    pass
                try:
                    res["auto_plans"] = AUTO.sync_account(aid, bootstrap=True)
                except Exception:
                    res["auto_plans"] = 0
                try:
                    NOTIFY.send_event(
                        DB, "alert", "新账号已添加并激活",
                        "手机号 %s 已通过短信验证码登录，自动托管已开启。" % res["phone"], HUB)
                except Exception:
                    pass
                self._json(res)
            elif method == "POST" and path == "/api/account/sms/send":
                body = self._body()
                self._json(keepalive_mod.send_sms(
                    account_id=body.get("account_id"), phone=body.get("phone"),
                    channel=body.get("channel")))
            elif method == "POST" and path == "/api/account/session/import":
                body = self._body()
                res = session_import_mod.import_session(
                    body.get("account_id"),
                    content=body.get("content"),
                    content_b64=body.get("content_b64"),
                    filename=body.get("filename") or "",
                )
                aid = body.get("account_id")
                if aid and res.get("ok"):
                    try:
                        AUTO.sync_account(aid, bootstrap=True)
                    except Exception:
                        pass
                self._json(res)
            elif method == "POST" and path == "/api/account/sms/login":
                body = self._body()
                res = keepalive_mod.sms_login(
                    account_id=body.get("account_id"), phone=body.get("phone"),
                    code=body.get("code"), channel=body.get("channel"))
                if res.get("ok"):
                    aid = (res.get("account") or {}).get("id") or body.get("account_id")
                    if aid:
                        created = AUTO.sync_account(aid, bootstrap=True)
                        res["auto_plans"] = created
                        NOTIFY.send_event(DB, "alert", "账号已激活，AI 自动托管已开启",
                                          f"已自动生成 {created} 项自适应任务计划，将按日志自动调整执行时间。", HUB)
                self._json(res)
            elif method == "POST" and path == "/api/account/keepalive":
                body = self._body()
                res = keepalive_mod.refresh_account(
                    account_id=body.get("account_id"), phone=body.get("phone"))
                if res.get("ok"):
                    aid = (res.get("account") or {}).get("id") or body.get("account_id")
                    if aid:
                        res["auto_plans"] = AUTO.sync_account(aid, bootstrap=False)
                self._json(res)
            elif method == "GET" and path == "/api/accounts":
                self._json({"accounts": DB.list_accounts()})
            elif method == "POST" and path == "/api/accounts":
                body = self._body()
                if not str(body.get("name") or "").strip():
                    raise TaskError("账号名称不能为空")
                account_id = DB.add_account(body)
                AUTO.sync_account(account_id, bootstrap=True)
                self._json({"ok": True, "id": account_id})
            elif method == "POST" and re.fullmatch(r"/api/accounts/[^/]+/tasks", path):
                account_id = urllib.parse.unquote(path.split("/")[-2])
                account = DB.get_account(account_id)
                if not account:
                    self._error("账号不存在", 404)
                    return
                body = self._body()
                task_id = str(body.get("task_id") or "")
                if task_id:
                    DB.set_account_task(account_id, task_id, bool(body.get("enabled", True)))
                elif isinstance(body.get("task_ids"), list):
                    enabled = bool(body.get("enabled", True))
                    for tid in body["task_ids"]:
                        DB.set_account_task(account_id, str(tid), enabled)
                elif isinstance(body.get("switches"), dict):
                    for tid, val in body["switches"].items():
                        DB.set_account_task(account_id, str(tid), bool(val))
                else:
                    raise TaskError("缺少 task_id 或 switches")
                AUTO.sync_account(account_id, bootstrap=False)
                self._json({"ok": True, "account_id": account_id})
            elif method == "PUT" and re.fullmatch(r"/api/accounts/[^/]+", path):
                account_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
                if not DB.update_account(account_id, self._body()):
                    self._error("账号不存在", 404)
                else:
                    AUTO.sync_account(account_id, bootstrap=False)
                    self._json({"ok": True})
            elif method == "DELETE" and re.fullmatch(r"/api/accounts/[^/]+", path):
                account_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
                DB.delete_account(account_id)
                DB.delete_auto_plans(account_id)
                self._json({"ok": True})
            elif method == "GET" and path == "/api/auto":
                account_id = (query.get("account_id") or [""])[0] or None
                self._json({"auto": AUTO.insights(account_id)})
            elif method == "POST" and path == "/api/auto/sync":
                body = self._body()
                self._json({"auto": AUTO.resync(body.get("account_id"))})
            elif method == "POST" and path == "/api/auto/plan":
                body = self._body()
                plan = AUTO.set_plan(str(body.get("account_id") or ""), str(body.get("task_id") or ""), **body)
                self._json({"ok": True, "plan": plan})
            elif method == "GET" and path == "/api/notifications":
                self._json({"notifications": DB.list_notifications(limit=100),
                            "unread": DB.unread_notifications()})
            elif method == "POST" and path == "/api/notifications/read":
                body = self._body()
                DB.mark_notifications_read(body.get("ids"))
                self._json({"ok": True, "unread": DB.unread_notifications()})
            elif method == "DELETE" and path == "/api/notifications":
                DB.clear_notifications()
                self._json({"ok": True, "unread": 0})
            elif method == "GET" and path == "/api/notify/users":
                if not self._require_admin():
                    return
                self._json({"users": NOTIFY.user_summary()})
            elif method == "GET" and path == "/api/notify/channels":
                target = self._notify_target((query.get("user") or [None])[0])
                if target is None:
                    return
                self._json(self._notify_payload(target))
            elif method == "POST" and path == "/api/notify/settings":
                body = self._body()
                target = self._notify_target(body.get("user"))
                if target is None:
                    return
                NOTIFY.save_user_settings(target, body)
                self._json({"ok": True, **self._notify_payload(target)})
            elif method == "POST" and path == "/api/notify/test":
                body = self._body()
                target = self._notify_target(body.get("user"))
                if target is None:
                    return
                res = NOTIFY.test_user_channel(target, body.get("channel") or None)
                self._json({"ok": True, "user": target, "channels": res["channels"],
                            "detail": res.get("detail"), "results": res.get("results")})
            elif method == "GET" and path == "/api/schedules":
                self._schedules()
            elif method == "POST" and path == "/api/schedules":
                self._save_schedule()
            elif method == "DELETE" and re.fullmatch(r"/api/schedules/[^/]+", path):
                task_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
                DB.delete_schedule(task_id)
                self._json({"ok": True})
            elif method == "GET" and path == "/api/timers":
                self._json({"timers": DB.list_timers()})
            elif method == "POST" and path == "/api/timers":
                self._add_timer()
            elif method == "DELETE" and re.fullmatch(r"/api/timers/\d+", path):
                timer_id = int(path.rsplit("/", 1)[1])
                DB.update_timer(timer_id, status="canceled")
                self._json({"ok": True})
            elif method == "GET" and path == "/api/users":
                if not self._require_admin():
                    return
                self._json({"users": authmod.list_users()})
            elif method == "POST" and path == "/api/users":
                if not self._require_admin():
                    return
                body = self._body()
                try:
                    res = authmod.add_user(body.get("user"), body.get("password"),
                                           body.get("role") or "user")
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                self._json({"ok": True, "user": res})
            elif method == "PUT" and re.fullmatch(r"/api/users/[^/]+", path):
                if not self._require_admin():
                    return
                uname = urllib.parse.unquote(path.rsplit("/", 1)[1])
                body = self._body()
                try:
                    res = authmod.update_user(uname, password=body.get("password") or None,
                                              role=body.get("role"))
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                extra = {}
                if uname == authmod.session_user(self.headers.get("Cookie") or ""):
                    extra["Set-Cookie"] = authmod.cookie_header(authmod.issue(uname), authmod.TTL)
                self._json({"ok": True, "user": res}, extra=extra)
            elif method == "DELETE" and re.fullmatch(r"/api/users/[^/]+", path):
                if not self._require_admin():
                    return
                uname = urllib.parse.unquote(path.rsplit("/", 1)[1])
                try:
                    authmod.delete_user(uname)
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                NOTIFY.remove_user(uname)
                self._json({"ok": True})
            elif method == "GET" and path == "/api/scripts":
                if not self._require_admin():
                    return
                self._json(scripts_mod.inventory())
            elif method == "POST" and path == "/api/scripts":
                if not self._require_admin():
                    return
                body = self._body()
                try:
                    res = scripts_mod.upload_script(
                        body.get("filename"),
                        content_b64=body.get("content_b64"),
                        content=body.get("content"),
                        name=body.get("name"),
                        group=body.get("group"),
                        desc=body.get("desc"),
                        args=body.get("args"),
                        timeout=body.get("timeout") or 600,
                    )
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                self._json(res)
            elif method == "DELETE" and re.fullmatch(r"/api/scripts/orphan/[^/]+", path):
                if not self._require_admin():
                    return
                filename = urllib.parse.unquote(path.rsplit("/", 1)[1])
                try:
                    res = scripts_mod.delete_orphan(filename)
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                self._json(res)
            elif method == "DELETE" and re.fullmatch(r"/api/scripts/[^/]+", path):
                if not self._require_admin():
                    return
                task_id = urllib.parse.unquote(path.rsplit("/", 1)[1])
                try:
                    res = scripts_mod.delete_script(task_id)
                except ValueError as exc:
                    raise TaskError(str(exc)) from None
                DB.execute("DELETE FROM schedules WHERE task_id=?", (task_id,))
                DB.execute("DELETE FROM timers WHERE task_id=?", (task_id,))
                DB.execute("DELETE FROM auto_plans WHERE task_id=?", (task_id,))
                DB.execute("DELETE FROM account_tasks WHERE task_id=?", (task_id,))
                self._json(res)
            elif method == "GET" and path == "/api/settings":
                self._json({"settings": public_settings()})
            elif method == "POST" and path == "/api/settings":
                if self._role() != "admin" and set(self._body().keys()) != {"auto_enabled"}:
                    self._error("仅管理员可执行此操作", 403)
                    return
                self._save_settings()
            elif path.startswith("/api/"):
                self._error("接口不存在", 404)
            else:
                self._static(path)
        except (TaskError, ProtocolError) as exc:
            self._error(exc, 400)
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            self._error("服务内部错误", 500)

    # ---------------- 业务 ----------------
    def _state(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        account_id = (query.get("account_id") or [""])[0] or None
        if self._role() == "admin":
            cfg = load_tasks()
            admin_tools = [{"id": t["id"], "name": t["name"], "desc": t.get("desc") or "", "ready": True}
                           for t in cfg["tasks"] if t.get("internal")]
            self._json({
                "version": VERSION,
                "role": "admin",
                "user": authmod.session_user(self.headers.get("Cookie") or ""),
                "config_version": cfg["version"],
                "server_time": now_iso(),
                "groups": [],
                "task_total": sum(1 for t in cfg["tasks"] if not t.get("internal")),
                "internal_total": len(admin_tools),
                "plan_total": len(AUTO.planner_views()),
                "settings": public_settings(),
                "channels": NOTIFY.user_channel_status(authmod.session_user(self.headers.get("Cookie") or "")),
                "notify_users": NOTIFY.user_summary(),
                "internal_tools": admin_tools,
            })
            return
        config, tasks, account = task_views(account_id)
        selected_id = account["id"] if account else ""
        self._json(
            {
                "version": VERSION,
                "role": self._role(),
                "user": authmod.session_user(self.headers.get("Cookie") or ""),
                "config_version": config["version"],
                "server_time": now_iso(),
                "groups": config["groups"],
                "banner": config.get("banner") or {},
                "tasks": tasks,
                "accounts": DB.list_accounts(),
                "selected_account": None if not account else {
                    "id": account["id"],
                    "name": account["name"],
                    "phone": account["phone"],
                    "province": account_province(account),
                    "province_name": account_province_name(account),
                    "task_total": sum(1 for t in tasks if not t.get("internal")),
                    "task_applicable": sum(1 for t in tasks if not t.get("internal") and t.get("applicable")),
                    "task_enabled": sum(1 for t in tasks
                                        if not t.get("internal") and t.get("applicable") and t.get("enabled")),
                },
                "account_status": keepalive_mod.all_status(),
                "settings": public_settings(),
                "queue": RUNNER.queue.qsize(),
                "schedules": DB.list_schedules(),
                "timers": DB.list_timers(),
                "prizes_total": len(DB.list_prizes(limit=1000, account_id=selected_id or None)),
                "native_pending": sum(1 for x in tasks
                                      if x.get("channel") == "native" and not x.get("internal")
                                      and not x.get("applicable")
                                      and "需原生 App 会话" in str(x.get("skip_reason") or "")),
                "auto": AUTO.insights(selected_id or None),
                "channels": NOTIFY.user_channel_status(authmod.session_user(self.headers.get("Cookie") or "")),
                "notifications": DB.list_notifications(limit=60),
                "unread": DB.unread_notifications(),
            }
        )

    def _schedules(self):
        config, tasks, _ = task_views()
        by_id = {row["task_id"]: row for row in DB.list_schedules()}
        rows = []
        for task in tasks:
            row = by_id.get(task["id"])
            rows.append({
                "task_id": task["id"], "name": task["name"],
                "cron": row["cron"] if row else "",
                "enabled": bool(row["enabled"]) if row else False,
                "running": bool(row),
                "next_fire": cron_next(row["cron"]) if row and row["enabled"] else "",
                "last_fire": row["last_fire"] if row else "",
            })
        self._json({"schedules": rows})

    def _save_schedule(self):
        body = self._body()
        task_id = str(body.get("task_id") or "")
        cron = str(body.get("cron") or "").strip()
        enabled = bool(body.get("enabled", True))
        tasks = {t["id"] for t in load_tasks()["tasks"]}
        if task_id not in tasks:
            raise TaskError("任务不存在")
        if cron and len(cron.split()) != 5:
            raise TaskError("cron 需要 5 段：分 时 日 月 周")
        if not cron:
            DB.delete_schedule(task_id)
            self._json({"ok": True, "removed": True})
            return
        DB.upsert_schedule(task_id, cron, enabled)
        self._json({"ok": True, "next_fire": cron_next(cron) if enabled else ""})

    def _add_timer(self):
        body = self._body()
        task_id = str(body.get("task_id") or "")
        fire_at = str(body.get("fire_at") or "")
        tasks = {t["id"] for t in load_tasks()["tasks"]}
        if task_id not in tasks:
            raise TaskError("任务不存在")
        try:
            import datetime
            moment = datetime.datetime.fromisoformat(fire_at)
        except ValueError:
            raise TaskError("时间格式不正确，应为 2026-11-12T23:59:50") from None
        if moment.tzinfo is None:
            moment = moment.astimezone()
        if moment.timestamp() < time.time() - 2:
            raise TaskError("时间已过期")
        timer_id = DB.add_timer(task_id, moment.isoformat(timespec="seconds"), body.get("accounts") or [])
        self._json({"ok": True, "id": timer_id, "fire_at": moment.isoformat(timespec="seconds")})

    def _save_settings(self):
        body = self._body()
        clean = {}
        for key, value in body.items():
            # 推送渠道按用户独立配置，不再写入全局设置
            if key.startswith("notify_") or key in ("serverchan_sendkey", "bark_url"):
                continue
            if isinstance(value, str) and MASK in value:
                continue
            clean[key] = value
        for key in ("max_workers", "task_timeout", "notify_smtp_port", "auto_batch_size"):
            if key in clean:
                try:
                    clean[key] = int(clean[key])
                except (TypeError, ValueError):
                    raise TaskError(f"{key} 必须是整数") from None
        if "max_workers" in clean:
            clean["max_workers"] = max(1, min(8, clean["max_workers"]))
        if "task_timeout" in clean:
            clean["task_timeout"] = max(10, min(7200, clean["task_timeout"]))
        if "notify_smtp_port" in clean:
            clean["notify_smtp_port"] = max(1, min(65535, clean["notify_smtp_port"]))
        if "auto_batch_size" in clean:
            clean["auto_batch_size"] = max(1, min(8, clean["auto_batch_size"]))
        for key in BOOL_SETTINGS:
            if key in clean:
                clean[key] = 1 if clean[key] in (True, 1, "1", "true", "on") else 0
        clean.pop("has_api_token", None)
        DB.set_settings(clean)
        self._json({"ok": True, "settings": public_settings()})

    def _notify_target(self, user):
        """确定推送配置归属用户：普通用户仅可操作自己，管理员可指定任意用户。"""
        cur = authmod.session_user(self.headers.get("Cookie") or "")
        if self._role() != "admin":
            if user and str(user) != cur:
                self._error("普通用户只能配置自己的推送渠道", 403)
                return None
            return cur
        target = str(user or "").strip() or cur
        if target not in {str(u["user"]) for u in authmod.list_users()}:
            raise TaskError("用户不存在：" + target)
        return target

    def _notify_payload(self, user):
        cfg = NOTIFY.user_settings(user)
        values = {k: (mask_secret(v) if k in SECRET_FIELDS else v) for k, v in cfg.items()}
        on = lambda key: str(cfg.get(key, 1)).strip().lower() not in ("0", "false", "")
        return {
            "user": user,
            "channels": NOTIFY.channel_status(cfg),
            "values": values,
            "enabled": on("notify_enabled"),
            "events": {k: on(k) for k in NOTIFY.EVENT_FLAGS},
        }

    def _notify_test(self):
        body = self._body()
        target = self._notify_target(body.get("user"))
        if target is None:
            return
        try:
            res = NOTIFY.test_user_channel(target, str(body.get("channel") or "").strip() or None)
        except RuntimeError as exc:
            raise TaskError(str(exc)) from None
        self._json({"ok": True, "user": target, "channels": res["channels"],
                    "detail": res.get("detail"), "results": res.get("results")})

    # ---------------- SSE ----------------
    def _stream(self):
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self._headers_common()
        self.end_headers()

        queue_ = HUB.subscribe()
        admin = self._role() == "admin"
        skip = {"log", "run", "prize", "ai", "notification"} if admin else set()
        internal_ids = self._internal_ids() if admin else set()
        internal_runs = set()
        if admin:
            for row in DB.list_runs(limit=200):
                if row.get("task_id") in internal_ids:
                    internal_runs.add(row["id"])

        def _send(event):
            if not admin:
                self._sse_write(event)
                return
            etype = event.get("type")
            if etype == "run":
                row = event.get("run") or {}
                if row.get("task_id") in internal_ids:
                    internal_runs.add(row.get("id"))
                    self._sse_write(event)
            elif etype == "log":
                if event.get("run_id") in internal_runs:
                    self._sse_write(event)
            elif etype not in skip:
                self._sse_write(event)

        try:
            self._sse_write({"type": "hello", "version": VERSION, "server_time": now_iso()})
            for event in HUB.recent(60):
                _send(event)
            last_ping = time.monotonic()
            while True:
                try:
                    event = queue_.get(timeout=10)
                    _send(event)
                except queue.Empty:
                    pass
                if time.monotonic() - last_ping > 15:
                    last_ping = time.monotonic()
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            HUB.unsubscribe(queue_)

    def _sse_write(self, event):
        payload = json.dumps(event, ensure_ascii=False)
        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
        self.wfile.flush()

    # ---------------- 静态 ----------------
    def _static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = urllib.parse.unquote(path.lstrip("/"))
        target = (WEB_DIR / rel).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            body = "404 Not Found".encode("utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._headers_common()
            self.end_headers()
            self.wfile.write(body)
            return
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._headers_common()
        self.end_headers()
        self.wfile.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description="中国移动活动面板")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)

    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            import traceback
            exc = traceback.format_exc()
            if any(k in exc for k in ("ConnectionResetError", "BrokenPipeError",
                                      "ConnectionAbortedError", "socket.timeout")):
                return
            sys.stderr.write("Exception during request from %s:\n%s" % (client_address, exc))

    server = QuietServer((args.host, args.port), Handler)
    server.daemon_threads = True
    settings = DB.get_settings()
    print(f"中国移动活动面板 v{VERSION}")
    print(f"  界面：http://{args.host}:{args.port}/")
    print(f"  数据：{DB_FILE}")
    print(f"  并发：{settings.get('max_workers')}  任务超时：{settings.get('task_timeout')}s")
    print(f"  AI 自适应：{'开启' if settings.get('auto_enabled', 1) else '关闭'}  托管计划：{len(AUTO.planner_views())}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
