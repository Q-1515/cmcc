"""多用户登录与角色权限：凭据存 data/users.json（pbkdf2 加盐），会话用 HMAC 签名的 HttpOnly Cookie。

角色：
  admin —— 管理员端：用户管理、脚本上传、按用户推送、系统设置与运维诊断（不操作账号/活动任务）
  user  —— 用户端：添加/激活/删除账号、跑任务、看收益与动态、自动托管、自有推送
兼容旧版 data/auth.json：首次启动自动迁移为 admin 角色，原密码与已签发 Cookie 继续有效。
"""
import base64, hashlib, hmac, json, os, re, secrets, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUTH_PATH = Path(os.environ.get("PANEL_AUTH", ROOT / "data" / "auth.json"))
USERS_PATH = Path(os.environ.get("PANEL_USERS", ROOT / "data" / "users.json"))
COOKIE = "pv_sid"
TTL = 7 * 24 * 3600                 # 普通登录：7 天
TTL_REMEMBER = 30 * 24 * 3600       # 勾「记住我」：30 天
_ITER = 200_000
ROLES = ("admin", "user")

# 登录限流：同一来源 WINDOW 秒内错 MAX_FAILS 次 → 锁 LOCK 秒
MAX_FAILS = 5
WINDOW = 600
LOCK = 300
_fails = {}
_fail_lock = threading.Lock()


def _digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                               salt.encode("utf-8"), _ITER).hex()


def _save(data):
    USERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(USERS_PATH) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, USERS_PATH)


def _load():
    if USERS_PATH.exists():
        try:
            data = json.loads(USERS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("users"), list):
                return data
        except Exception:
            return None
    # 迁移旧版单用户 auth.json
    if AUTH_PATH.exists():
        try:
            old = json.loads(AUTH_PATH.read_text(encoding="utf-8"))
            if old and old.get("user") and old.get("salt") and old.get("hash"):
                data = {
                    "secret": old.get("secret") or secrets.token_hex(32),
                    "users": [{"user": str(old["user"]), "role": "admin",
                               "salt": old["salt"], "hash": old["hash"],
                               "created_at": int(time.time())}],
                }
                _save(data)
                return data
        except Exception:
            return None
    return None


def enabled():
    # 用户库文件存在但损坏时也要保持鉴权开启（fail-closed），避免意外裸奔
    return bool(_load()) or USERS_PATH.exists() or AUTH_PATH.exists()


def _find(data, user):
    for rec in data.get("users") or []:
        if hmac.compare_digest(str(rec.get("user", "")), str(user)):
            return rec
    return None


def verify(user, password):
    data = _load()
    if not data:
        return False
    rec = _find(data, user)
    if not rec:
        return False
    return hmac.compare_digest(_digest(password, rec["salt"]), rec["hash"])


def role_of(user):
    data = _load()
    rec = _find(data or {}, user) if data else None
    return str((rec or {}).get("role") or "user")


def list_users():
    data = _load() or {}
    return [{"user": str(r.get("user")), "role": str(r.get("role") or "user"),
             "created_at": r.get("created_at")}
            for r in (data.get("users") or [])]


def _check_user_name(user):
    user = str(user or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", user):
        raise ValueError("用户名需为 2-32 位字母、数字、下划线、点或连字符")
    return user


def _check_password(password):
    password = str(password or "")
    if len(password) < 6:
        raise ValueError("密码不能少于 6 位")
    return password


def add_user(user, password, role="user"):
    user = _check_user_name(user)
    password = _check_password(password)
    if role not in ROLES:
        raise ValueError("角色只能是 admin 或 user")
    data = _load() or {"secret": secrets.token_hex(32), "users": []}
    if _find(data, user):
        raise ValueError("用户已存在：" + user)
    salt = secrets.token_hex(16)
    data["users"].append({"user": user, "role": role, "salt": salt, "pv": 1,
                          "hash": _digest(password, salt), "created_at": int(time.time())})
    _save(data)
    return {"user": user, "role": role}


def update_user(user, password=None, role=None):
    data = _load()
    if not data:
        raise ValueError("用户库未初始化")
    rec = _find(data, user)
    if not rec:
        raise ValueError("用户不存在：" + user)
    if role is not None:
        if role not in ROLES:
            raise ValueError("角色只能是 admin 或 user")
        if rec.get("role") == "admin" and role != "admin":
            admins = [r for r in data["users"] if r.get("role") == "admin"]
            if len(admins) <= 1:
                raise ValueError("必须保留至少一位管理员")
        rec["role"] = role
    if password is not None:
        salt = secrets.token_hex(16)
        rec["salt"] = salt
        rec["hash"] = _digest(_check_password(password), salt)
        # 密码版本递增：除当前设备续发的新会话外，其余旧会话立即失效
        rec["pv"] = int(rec.get("pv") or 1) + 1
    _save(data)
    return {"user": rec["user"], "role": rec.get("role")}


def delete_user(user):
    data = _load()
    if not data:
        raise ValueError("用户库未初始化")
    rec = _find(data, user)
    if not rec:
        raise ValueError("用户不存在：" + user)
    if rec.get("role") == "admin":
        admins = [r for r in data["users"] if r.get("role") == "admin"]
        if len(admins) <= 1:
            raise ValueError("不能删除最后一位管理员")
    data["users"] = [r for r in data["users"] if r.get("user") != user]
    _save(data)
    return True


def set_account(user, password):
    """兼容旧接口：设置/重设管理员账号密码，并让旧会话失效。"""
    user = _check_user_name(user)
    password = _check_password(password)
    data = _load() or {"secret": secrets.token_hex(32), "users": []}
    rec = _find(data, user)
    salt = secrets.token_hex(16)
    if rec:
        rec["salt"] = salt
        rec["hash"] = _digest(password, salt)
        rec["role"] = "admin"
        rec["pv"] = int(rec.get("pv") or 1) + 1
    else:
        data["users"].append({"user": user, "role": "admin", "salt": salt, "pv": 1,
                              "hash": _digest(password, salt), "created_at": int(time.time())})
    data["secret"] = secrets.token_hex(32)
    _save(data)


# ---------------- 会话签名 ----------------
def _sign(payload, secret):
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def issue(user, ttl=None):
    ttl = int(ttl or TTL)
    data = _load()
    now = int(time.time())
    rec = _find(data, user)
    raw = json.dumps({"u": user, "r": role_of(user), "pv": int((rec or {}).get("pv") or 1),
                      "iat": now, "exp": now + ttl}, ensure_ascii=False)
    body = base64.urlsafe_b64encode(raw.encode("utf-8")).decode().rstrip("=")
    return body + "." + _sign(body, data["secret"])


def _parse(token):
    data = _load()
    if not data or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(body, data["secret"])):
        return None
    try:
        pad = "=" * (-len(body) % 4)
        info = json.loads(base64.urlsafe_b64decode(body + pad))
    except Exception:
        return None
    if info.get("exp", 0) < time.time():
        return None
    rec = _find(data, info.get("u"))
    if not rec:
        return None
    if int(info.get("pv") or 1) != int(rec.get("pv") or 1):
        return None
    return info


def session_info(cookie_header):
    if not cookie_header:
        return {}
    for part in cookie_header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and v:
            return _parse(v) or {}
    return {}


def session_user(cookie_header):
    return str(session_info(cookie_header).get("u") or "")


def session_role(cookie_header):
    info = session_info(cookie_header)
    if not info:
        return ""
    # 始终以用户库中的实时角色为准，管理员降权后旧 Cookie 立即失效
    return role_of(info.get("u"))


def cookie_header(token, ttl=None):
    return "%s=%s; Max-Age=%d; Path=/; HttpOnly; SameSite=Lax" % (COOKIE, token, int(ttl or TTL))


def clear_cookie():
    return "%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax" % COOKIE


# ---------------- 登录限流 ----------------
def lock_left(key):
    """还在锁期内则返回剩余秒数，否则 0。"""
    now = time.time()
    with _fail_lock:
        rec = _fails.get(key)
        if not rec:
            return 0
        if rec["until"] > now:
            return int(rec["until"] - now) + 1
        if now - rec["first"] > WINDOW:
            _fails.pop(key, None)
        return 0


def note_fail(key):
    """记一次失败；返回还允许再错几次（0 = 刚触发锁定）。"""
    now = time.time()
    with _fail_lock:
        rec = _fails.get(key)
        if not rec or now - rec["first"] > WINDOW:
            rec = {"first": now, "count": 0, "until": 0.0}
        rec["count"] += 1
        if rec["count"] >= MAX_FAILS:
            rec["until"] = now + LOCK
            rec["count"] = 0
            rec["first"] = now
            _fails[key] = rec
            return 0
        _fails[key] = rec
        return MAX_FAILS - rec["count"]


def reset_fail(key):
    with _fail_lock:
        _fails.pop(key, None)


def fails_snapshot():
    with _fail_lock:
        return {k: dict(v) for k, v in _fails.items()}


def ensure_bootstrap():
    """首次部署无用户库时自动创建随机管理员密码，避免默认密码与无鉴权裸奔。"""
    if _load() or USERS_PATH.exists() or AUTH_PATH.exists():
        return None
    user = os.environ.get("PANEL_ADMIN_USER", "admin")
    pwd = os.environ.get("PANEL_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
    try:
        add_user(user, pwd, "admin")
    except ValueError:
        return None
    info = USERS_PATH.parent / "INITIAL_ADMIN.txt"
    try:
        USERS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(str(info), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                       "w", encoding="utf-8") as fh:
            fh.write("用户名: %s\n初始密码: %s\n\n登录后请立即修改密码并删除本文件。\n" % (user, pwd))
    except Exception:
        pass
    print("=" * 60)
    print("首次启动已创建管理员：%s" % user)
    print("初始密码：%s" % pwd)
    print("请登录后立即修改密码；凭据保存在 %s" % info)
    print("=" * 60)
    return {"user": user, "password": pwd}
