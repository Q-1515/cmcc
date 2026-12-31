"""路径、数据库、设置、任务注册表与事件广播。"""

import datetime
import json
import os
import queue
import sqlite3
import threading
import uuid
from collections import deque
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR") or (BASE_DIR / "data"))
LOG_DIR = DATA_DIR / "logs"
CONFIG_DIR = BASE_DIR / "config"
WEB_DIR = BASE_DIR / "web"
TASKS_FILE = CONFIG_DIR / "tasks.json"
DB_FILE = DATA_DIR / "panel.db"
VERSION = "4.4.6"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT DEFAULT '',
    app_token TEXT DEFAULT '',
    session_token TEXT DEFAULT '',
    coc3_ticket TEXT DEFAULT '',
    extra TEXT DEFAULT '{}',
    enabled INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    task_name TEXT DEFAULT '',
    account_id TEXT DEFAULT '',
    account_label TEXT DEFAULT '',
    status TEXT NOT NULL,
    queued_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    exit_code INTEGER,
    summary TEXT DEFAULT '',
    log_path TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS prizes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    task_id TEXT,
    task_name TEXT,
    account TEXT,
    account_id TEXT DEFAULT '',
    title TEXT,
    amount REAL DEFAULT 0,
    code TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules(
    task_id TEXT PRIMARY KEY,
    cron TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    last_fire TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS timers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    fire_at TEXT NOT NULL,
    account_ids TEXT DEFAULT '[]',
    status TEXT DEFAULT 'pending',
    created_at TEXT NOT NULL,
    fired_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_plans(
    account_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    kind TEXT DEFAULT 'daily',
    interval_min INTEGER NOT NULL DEFAULT 1440,
    base_interval INTEGER NOT NULL DEFAULT 1440,
    min_interval INTEGER NOT NULL DEFAULT 360,
    max_interval INTEGER NOT NULL DEFAULT 4320,
    preferred_hour INTEGER DEFAULT -1,
    next_run TEXT NOT NULL,
    last_run TEXT DEFAULT '',
    last_status TEXT DEFAULT '',
    last_signal TEXT DEFAULT '',
    streak INTEGER DEFAULT 0,
    runs_count INTEGER DEFAULT 0,
    ok_count INTEGER DEFAULT 0,
    hourly_stats TEXT DEFAULT '{}',
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(account_id, task_id)
);
CREATE TABLE IF NOT EXISTS ai_decisions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT DEFAULT '',
    task_id TEXT DEFAULT '',
    task_name TEXT DEFAULT '',
    signal TEXT DEFAULT '',
    before_interval INTEGER DEFAULT 0,
    after_interval INTEGER DEFAULT 0,
    next_run TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_tasks(
    account_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(account_id, task_id)
);
CREATE TABLE IF NOT EXISTS notifications(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT DEFAULT 'info',
    title TEXT DEFAULT '',
    body TEXT DEFAULT '',
    channel TEXT DEFAULT 'inbox',
    read INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id);
CREATE INDEX IF NOT EXISTS idx_runs_account ON runs(account_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
CREATE INDEX IF NOT EXISTS idx_auto_next ON auto_plans(next_run);
CREATE INDEX IF NOT EXISTS idx_notify_read ON notifications(read, id DESC);
"""

DEFAULT_SETTINGS = {
    "max_workers": 2,
    "task_timeout": 600,
    "python": "python3",
    "allowed_origins": "",
    "api_token": "",
    # 旧字段（兼容）
    "serverchan_sendkey": "",
    "bark_url": "",
    # 全渠道通知
    "notify_enabled": 1,
    "notify_on_success": 0,
    "notify_on_failure": 1,
    "notify_on_prize": 1,
    "notify_on_alert": 1,
    "notify_on_ai": 0,
    "notify_serverchan_key": "",
    "notify_bark_url": "",
    "notify_bark_sound": "",
    "notify_wecom_webhook": "",
    "notify_dingtalk_webhook": "",
    "notify_dingtalk_secret": "",
    "notify_feishu_webhook": "",
    "notify_feishu_secret": "",
    "notify_telegram_token": "",
    "notify_telegram_chat_id": "",
    "notify_pushplus_token": "",
    "notify_pushplus_topic": "",
    "notify_pushme_key": "",
    "notify_pushme_url": "",
    "notify_pushme_group": "",
    "notify_wxpusher_token": "",
    "notify_wxpusher_uids": "",
    "notify_smtp_host": "",
    "notify_smtp_port": "465",
    "notify_smtp_user": "",
    "notify_smtp_pass": "",
    "notify_smtp_from": "",
    "notify_smtp_to": "",
    "notify_webhook_url": "",
    "notify_webhook_headers": "",
    "notify_webhook_body": "",
    # AI 自适应调度
    "auto_enabled": 1,
    "auto_batch_size": 3,
    "auto_peak_hours": "7-22",
    "team_enabled": 1,
}

BOOL_SETTINGS = {
    "notify_enabled", "notify_on_success", "notify_on_failure", "notify_on_prize",
    "notify_on_alert", "notify_on_ai", "auto_enabled", "team_enabled",
}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class Database:
    def __init__(self, path=DB_FILE):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(accounts)")}
        if "session_token" not in cols:
            self._conn.execute("ALTER TABLE accounts ADD COLUMN session_token TEXT DEFAULT ''")
        prize_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(prizes)")}
        if "account_id" not in prize_cols:
            self._conn.execute("ALTER TABLE prizes ADD COLUMN account_id TEXT DEFAULT ''")
        # 迁移旧版推送密钥到统一字段
        for old, new in (("serverchan_sendkey", "notify_serverchan_key"), ("bark_url", "notify_bark_url")):
            row = self.one("SELECT value FROM settings WHERE key=?", (old,))
            if row and row["value"] and row["value"] not in ("''", '""'):
                exists = self.one("SELECT value FROM settings WHERE key=?", (new,))
                if not exists or exists["value"] in ("''", '""', ""):
                    self.execute("INSERT INTO settings(key,value) VALUES(?,?)"
                                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (new, row["value"]))
        self._conn.commit()

    def query(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            return [dict(row) for row in cur.fetchall()]

    def one(self, sql, args=()):
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def execute(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur.lastrowid

    # ---- 账号 ----
    def list_accounts(self, with_secrets=False):
        rows = self.query("SELECT * FROM accounts ORDER BY created_at")
        if with_secrets:
            return rows
        out = []
        for row in rows:
            extra = {}
            try:
                extra = json.loads(row["extra"] or "{}")
            except ValueError:
                pass
            out.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "phone": mask_phone(row["phone"]),
                    "enabled": bool(row["enabled"]),
                    "created_at": row["created_at"],
                    "has_token": bool(row["app_token"]),
                    "has_session": bool(row.get("session_token")),
                    "has_profile": bool((extra.get("cmcc") or {}).get("params")),
                    "has_ticket": bool(row["coc3_ticket"]),
                    "extra_keys": sorted(extra.keys()),
                }
            )
        return out

    def get_account(self, account_id):
        return self.one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    def add_account(self, payload):
        account_id = payload.get("id") or uuid.uuid4().hex[:8]
        self.execute(
            "INSERT INTO accounts(id,name,phone,app_token,session_token,coc3_ticket,extra,enabled,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                account_id,
                str(payload.get("name") or "账号"),
                str(payload.get("phone") or ""),
                str(payload.get("app_token") or ""),
                str(payload.get("session_token") or ""),
                str(payload.get("coc3_ticket") or ""),
                json.dumps(payload.get("extra") or {}, ensure_ascii=False),
                1 if payload.get("enabled", True) else 0,
                now_iso(),
            ),
        )
        return account_id

    def update_account(self, account_id, payload):
        row = self.get_account(account_id)
        if not row:
            return False
        fields, args = [], []
        for key in ("name", "phone", "app_token", "session_token", "coc3_ticket"):
            if key in payload and payload[key] is not None:
                fields.append(f"{key}=?")
                args.append(str(payload[key]))
        if "extra" in payload:
            fields.append("extra=?")
            args.append(json.dumps(payload["extra"] or {}, ensure_ascii=False))
        if "enabled" in payload:
            fields.append("enabled=?")
            args.append(1 if payload["enabled"] else 0)
        if not fields:
            return True
        args.append(account_id)
        self.execute(f"UPDATE accounts SET {','.join(fields)} WHERE id=?", args)
        return True

    def delete_account(self, account_id):
        self.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        self.execute("DELETE FROM account_tasks WHERE account_id=?", (account_id,))
        self.execute("DELETE FROM auto_plans WHERE account_id=?", (account_id,))

    # ---- 账号级任务开关 ----
    def account_task_map(self, account_id):
        return {row["task_id"]: bool(row["enabled"])
                for row in self.query("SELECT task_id,enabled FROM account_tasks WHERE account_id=?",
                                      (account_id,))}

    def set_account_task(self, account_id, task_id, enabled):
        self.execute(
            "INSERT INTO account_tasks(account_id,task_id,enabled,updated_at) VALUES(?,?,?,?)"
            " ON CONFLICT(account_id,task_id) DO UPDATE SET enabled=excluded.enabled,"
            " updated_at=excluded.updated_at",
            (account_id, task_id, 1 if enabled else 0, now_iso()),
        )

    def account_task_enabled(self, account_id, task_id):
        row = self.one("SELECT enabled FROM account_tasks WHERE account_id=? AND task_id=?",
                       (account_id, task_id))
        return True if row is None else bool(row["enabled"])

    def delete_account_tasks(self, account_id):
        self.execute("DELETE FROM account_tasks WHERE account_id=?", (account_id,))

    # ---- 运行记录 ----
    def create_run(self, task_id, task_name, account_id, account_label):
        run_id = self.execute(
            "INSERT INTO runs(task_id,task_name,account_id,account_label,status,queued_at)"
            " VALUES(?,?,?,?,?,?)",
            (task_id, task_name, account_id or "", account_label or "", "queued", now_iso()),
        )
        log_path = LOG_DIR / f"run-{run_id}.log"
        self.execute("UPDATE runs SET log_path=? WHERE id=?", (str(log_path), run_id))
        return run_id

    def update_run(self, run_id, **fields):
        if not fields:
            return
        keys = list(fields)
        values = [fields[k] for k in keys]
        self.execute(
            f"UPDATE runs SET {','.join(k + '=?' for k in keys)} WHERE id=?",
            values + [run_id],
        )

    def get_run(self, run_id):
        return self.one("SELECT * FROM runs WHERE id=?", (run_id,))

    def list_runs(self, limit=100, task_id=None, account_id=None):
        where, args = [], []
        if task_id:
            where.append("task_id=?")
            args.append(task_id)
        if account_id:
            where.append("account_id=?")
            args.append(account_id)
        sql = "SELECT * FROM runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return self.query(sql, tuple(args))

    def last_runs_by_task(self, account_id=None):
        if account_id:
            rows = self.query(
                "SELECT * FROM runs r WHERE r.account_id=? AND r.id = "
                "(SELECT MAX(id) FROM runs WHERE task_id = r.task_id AND account_id=?)",
                (account_id, account_id),
            )
        else:
            rows = self.query(
                "SELECT * FROM runs r WHERE r.id = (SELECT MAX(id) FROM runs WHERE task_id = r.task_id)"
            )
        return {row["task_id"]: row for row in rows}

    # ---- 中奖 ----
    def add_prize(self, run_id, task_id, task_name, account, title, amount=0, code="", account_id=""):
        self.execute(
            "INSERT INTO prizes(run_id,task_id,task_name,account,account_id,title,amount,code,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (run_id, task_id, task_name, account, account_id or "", title, float(amount or 0), code, now_iso()),
        )

    def list_prizes(self, limit=200, account_id=None):
        if account_id:
            return self.query("SELECT * FROM prizes WHERE account_id=? ORDER BY id DESC LIMIT ?",
                              (account_id, limit))
        return self.query("SELECT * FROM prizes ORDER BY id DESC LIMIT ?", (limit,))

    # ---- 定时 ----
    def list_schedules(self):
        return self.query("SELECT * FROM schedules")

    def upsert_schedule(self, task_id, cron, enabled):
        self.execute(
            "INSERT INTO schedules(task_id,cron,enabled,last_fire,updated_at) VALUES(?,?,?,'',?)"
            " ON CONFLICT(task_id) DO UPDATE SET cron=excluded.cron,"
            " enabled=excluded.enabled, updated_at=excluded.updated_at",
            (task_id, cron, 1 if enabled else 0, now_iso()),
        )

    def mark_fired(self, task_id, stamp):
        self.execute("UPDATE schedules SET last_fire=? WHERE task_id=?", (stamp, task_id))

    def delete_schedule(self, task_id):
        self.execute("DELETE FROM schedules WHERE task_id=?", (task_id,))

    # ---- 一次性对时 ----
    def add_timer(self, task_id, fire_at, account_ids):
        return self.execute(
            "INSERT INTO timers(task_id,fire_at,account_ids,status,created_at)"
            " VALUES(?,?,?,'pending',?)",
            (task_id, fire_at, json.dumps(account_ids or []), now_iso()),
        )

    def list_timers(self):
        return self.query("SELECT * FROM timers ORDER BY fire_at")

    def get_timer(self, timer_id):
        return self.one("SELECT * FROM timers WHERE id=?", (timer_id,))

    def update_timer(self, timer_id, **fields):
        keys = list(fields)
        self.execute(
            f"UPDATE timers SET {','.join(k + '=?' for k in keys)} WHERE id=?",
            [fields[k] for k in keys] + [timer_id],
        )

    # ---- 站内通知 / 推送日志 ----
    def add_notification(self, level, title, body, channel="inbox"):
        return self.execute(
            "INSERT INTO notifications(level,title,body,channel,read,created_at) VALUES(?,?,?,?,0,?)",
            (level, title, body, channel, now_iso()),
        )

    def list_notifications(self, limit=100, unread_only=False):
        sql = "SELECT * FROM notifications"
        if unread_only:
            sql += " WHERE read=0"
        sql += " ORDER BY id DESC LIMIT ?"
        return self.query(sql, (limit,))

    def unread_notifications(self):
        return self.one("SELECT COUNT(*) AS n FROM notifications WHERE read=0")["n"]

    def mark_notifications_read(self, ids=None):
        if ids:
            marks = ",".join("?" for _ in ids)
            self.execute(f"UPDATE notifications SET read=1 WHERE id IN ({marks})", tuple(ids))
        else:
            self.execute("UPDATE notifications SET read=1 WHERE read=0")

    def clear_notifications(self):
        self.execute("DELETE FROM notifications")

    # ---- AI 自适应 ----
    def list_auto_plans(self, account_id=None):
        if account_id:
            return self.query("SELECT * FROM auto_plans WHERE account_id=? ORDER BY next_run", (account_id,))
        return self.query("SELECT * FROM auto_plans ORDER BY next_run")

    def get_auto_plan(self, account_id, task_id):
        return self.one("SELECT * FROM auto_plans WHERE account_id=? AND task_id=?", (account_id, task_id))

    def upsert_auto_plan(self, plan):
        keys = list(plan)
        self.execute(
            "INSERT INTO auto_plans({cols}) VALUES({vals}) ON CONFLICT(account_id,task_id) DO UPDATE SET {upd}"
            .format(
                cols=",".join(keys),
                vals=",".join("?" for _ in keys),
                upd=",".join(f"{k}=excluded.{k}" for k in keys if k not in ("account_id", "task_id")),
            ),
            [plan[k] for k in keys],
        )

    def delete_auto_plans(self, account_id=None):
        if account_id:
            self.execute("DELETE FROM auto_plans WHERE account_id=?", (account_id,))
        else:
            self.execute("DELETE FROM auto_plans")

    def add_ai_decision(self, row):
        keys = list(row)
        return self.execute(
            "INSERT INTO ai_decisions({cols}) VALUES({vals})".format(
                cols=",".join(keys), vals=",".join("?" for _ in keys)
            ),
            [row[k] for k in keys],
        )

    def list_ai_decisions(self, limit=80, account_id=None):
        if account_id:
            return self.query(
                "SELECT * FROM ai_decisions WHERE account_id=? ORDER BY id DESC LIMIT ?",
                (account_id, limit),
            )
        return self.query("SELECT * FROM ai_decisions ORDER BY id DESC LIMIT ?", (limit,))

    # ---- 设置 ----
    def get_settings(self):
        data = dict(DEFAULT_SETTINGS)
        for row in self.query("SELECT key,value FROM settings"):
            raw = row["value"]
            try:
                data[row["key"]] = json.loads(raw)
            except ValueError:
                data[row["key"]] = raw
        return data

    def set_settings(self, payload):
        for key, value in payload.items():
            if key not in DEFAULT_SETTINGS:
                continue
            self.execute(
                "INSERT INTO settings(key,value) VALUES(?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )


def mask_phone(phone):
    phone = str(phone or "")
    if len(phone) < 7:
        return phone
    return f"{phone[:3]}****{phone[-4:]}"


class Hub:
    """事件广播：SSE 订阅者 + 最近事件回放。"""

    def __init__(self):
        self._subs = set()
        self._lock = threading.Lock()
        self._recent = deque(maxlen=300)

    def subscribe(self):
        q = queue.Queue(maxsize=1000)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def publish(self, event):
        event.setdefault("ts", now_iso())
        with self._lock:
            self._recent.append(event)
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def recent(self, limit=100):
        with self._lock:
            return list(self._recent)[-limit:]


def load_tasks():
    if not TASKS_FILE.exists():
        raise RuntimeError(f"任务注册表不存在：{TASKS_FILE}")
    raw = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    tasks = []
    seen = set()
    for item in raw.get("tasks", []):
        task_id = str(item.get("id") or "").strip()
        if not task_id or task_id in seen:
            raise RuntimeError(f"任务 id 缺失或重复：{task_id!r}")
        seen.add(task_id)
        item["id"] = task_id
        item.setdefault("group", "task_center")
        item.setdefault("requires", [])
        item.setdefault("internal", False)
        item.setdefault("per_account", bool(item["requires"]))
        item.setdefault("timeout", 0)
        item.setdefault("executor", {"type": "none"})
        tasks.append(item)
    return {"version": raw.get("version", "1.0.0"), "groups": raw.get("groups", []),
            "banner": raw.get("banner", {}), "tasks": tasks}


def task_config_state(task):
    """判断任务是否已接入：返回 (ready, reason)。"""
    executor = task.get("executor") or {}
    kind = executor.get("type")
    if kind == "script":
        script = executor.get("script") or ""
        if not script:
            return False, "未配置脚本路径"
        path = (BASE_DIR / script).resolve()
        if not str(path).startswith(str(BASE_DIR)):
            return False, "脚本路径越界"
        if not path.exists():
            return False, f"脚本未就绪：{script}"
        return True, ""
    if kind == "http":
        url = str(executor.get("url") or "")
        if not url or "example.invalid" in url:
            return False, "接口未配置"
        if "{{" in url:
            return True, ""
        return True, ""
    return False, "未配置执行方式"


def _account_has(account, field):
    if field == "cmcc_profile":
        try:
            extra = json.loads(account.get("extra") or "{}")
        except ValueError:
            return False
        return bool(((extra.get("cmcc") or {}).get("params")))
    if field == "h5_web_ok":
        _, cmcc = _account_cmcc(account)
        return bool(cmcc.get("h5_web_ok") or cmcc.get("h5_biz_token"))
    return bool(account.get(field))


PROVINCE_NAMES = {
    "911": "北京", "922": "天津", "311": "河北", "351": "山西",
    "471": "内蒙古", "211": "辽宁", "431": "吉林", "451": "黑龙江",
    "921": "上海", "251": "江苏", "571": "浙江", "551": "安徽",
    "591": "福建", "791": "江西", "531": "山东", "371": "河南",
    "271": "湖北", "731": "湖南", "201": "广东", "771": "广西",
    "898": "海南", "231": "重庆", "281": "四川", "851": "贵州",
    "871": "云南", "891": "西藏", "291": "陕西", "931": "甘肃",
    "971": "青海", "951": "宁夏", "991": "新疆",
}
NEED_LABELS = {
    "fee_session_cookie": "充值页会话 Cookie",
    "yun139_auth": "云盘授权凭证",
    "fj_bearer": "福建活动 Bearer",
    "hnmcc_cookie": "河南移动 Cookie",
    "yd66_query": "郑州微信查询串",
}
REQUIRE_LABELS = {
    "phone": "手机号", "app_token": "appToken", "session_token": "活动会话",
    "cmcc_profile": "设备档案", "coc3_ticket": "coc3 ticket", "h5_web_ok": "网页会话",
}


def _account_cmcc(account):
    try:
        extra = json.loads(account.get("extra") or "{}")
    except ValueError:
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    cmcc = extra.get("cmcc")
    if not isinstance(cmcc, dict):
        cmcc = {}
    return extra, cmcc


def account_province(account):
    _, cmcc = _account_cmcc(account)
    region = cmcc.get("login_region") if isinstance(cmcc.get("login_region"), dict) else {}
    return str(region.get("province") or cmcc.get("province") or "")


def account_province_name(account):
    code = account_province(account)
    return PROVINCE_NAMES.get(code, code or "未知地区")


def task_applicable(account, task):
    """判断一个活动是否适用于当前账号，返回 (applicable, reason)。"""
    if not account:
        return False, "未选择账号"
    ready, reason = task_config_state(task)
    if not ready:
        return False, reason
    for field in (task.get("requires") or []):
        if not _account_has(account, field):
            return False, "缺少" + REQUIRE_LABELS.get(field, field)
    scope = task.get("scope") or {}
    provinces = [str(x) for x in (scope.get("provinces") or [])]
    if provinces and account_province(account) not in provinces:
        label = scope.get("label") or "指定地区"
        current = account_province_name(account)
        return False, f"仅限{label}（当前 {current}）"
    if task.get("channel") == "native":
        _, cmcc = _account_cmcc(account)
        if not cmcc.get("native_session_ok"):
            return False, "需原生 App 会话（未登录，请短信验证码激活）"
    needs = task.get("needs") or []
    if needs:
        extra, cmcc = _account_cmcc(account)
        credentials = cmcc.get("credentials") if isinstance(cmcc.get("credentials"), dict) else {}
        missing = []
        for key in needs:
            if not (credentials.get(key) or cmcc.get(key) or extra.get(key)):
                missing.append(NEED_LABELS.get(key, key))
        if missing:
            return False, "缺少" + "、".join(missing)
    return True, ""


def task_scope_label(task):
    scope = task.get("scope") or {}
    if scope.get("label"):
        return scope["label"]
    return "全国"


def accounts_ready(accounts, requires):
    """requires 中的字段是否有任一启用账号满足。"""
    if not requires:
        return True, ""
    for account in accounts:
        if not account["enabled"]:
            continue
        if all(_account_has(account, field) for field in requires):
            return True, ""
    labels = {"phone": "手机号", "app_token": "appToken", "session_token": "活动会话",
              "cmcc_profile": "设备档案", "coc3_ticket": "coc3 ticket", "h5_web_ok": "网页会话"}
    return False, "缺凭证：" + "、".join(labels.get(f, f) for f in requires)


def read_log(run_row, limit_bytes=200000):
    path = Path(run_row.get("log_path") or "")
    if not run_row.get("log_path") or not path.exists():
        return ""
    data = path.read_bytes()
    if len(data) > limit_bytes:
        data = data[-limit_bytes:]
    return data.decode("utf-8", "replace")
