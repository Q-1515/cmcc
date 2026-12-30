"""管理员上传活动脚本 → 自动注册为系统活动并加入智能托管。

脚本存放于 data/scripts/，通过 runner 注入的 ACCOUNT_* 环境变量获取当前账号信息。
同名脚本重复上传会覆盖脚本文件并更新对应活动注册，便于活动脚本迭代。
"""
import ast
import base64
import datetime
import json
import os
import re
import shlex
import shutil
import threading
from pathlib import Path

from core import BASE_DIR, TASKS_FILE, now_iso

SCRIPT_DIR = BASE_DIR / "data" / "scripts"
MAX_BYTES = 512 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
UPLOADED_GROUP = {"id": "uploaded", "name": "上传脚本", "desc": "管理员上传的活动脚本"}
_lock = threading.RLock()
_resync_cb = None


def set_resync_callback(cb):
    """注册后台 resync 回调（避免上传接口阻塞）。"""
    global _resync_cb
    _resync_cb = cb


def _trigger_resync():
    cb = _resync_cb
    if cb:
        threading.Thread(target=_safe_call, args=(cb,), daemon=True).start()


def _safe_call(cb):
    try:
        cb()
    except Exception:
        import traceback
        traceback.print_exc()


def _read_config():
    raw = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), list):
        raise ValueError("活动注册表格式异常")
    raw.setdefault("groups", [])
    return raw


def _write_config(raw):
    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    backup = TASKS_FILE.with_name(TASKS_FILE.name + ".bak-scripts-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(TASKS_FILE, backup)
    tmp = str(TASKS_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, TASKS_FILE)


def _bump_version(old):
    today = datetime.date.today().strftime("%Y.%m.%d")
    prefix = today + "."
    try:
        if str(old).startswith(prefix):
            seq = int(str(old).split(".")[-1]) + 1
            return prefix + str(seq)
    except (ValueError, IndexError):
        pass
    return prefix + "1"


def _decode_content(content_b64, content):
    if content_b64:
        try:
            data = base64.b64decode(content_b64, validate=True)
        except Exception:
            raise ValueError("脚本文件编码无效") from None
    elif content is not None:
        data = str(content).encode("utf-8")
    else:
        raise ValueError("缺少脚本内容")
    if not data:
        raise ValueError("脚本内容为空")
    if len(data) > MAX_BYTES:
        raise ValueError("脚本不能超过 512KB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("脚本需为 UTF-8 编码") from None
    try:
        ast.parse(text)
    except SyntaxError as exc:
        raise ValueError("脚本语法错误：第 %s 行 %s" % (exc.lineno, exc.msg)) from None
    return text


def _safe_filename(filename):
    name = str(filename or "").strip().replace("\\", "/").split("/")[-1]
    if not name.lower().endswith(".py"):
        raise ValueError("只允许上传 .py 脚本文件")
    stem = name[:-3]
    if not SAFE_NAME.match(stem):
        raise ValueError("文件名仅支持字母、数字、下划线、点和连字符，且不超过 64 字符")
    return stem, stem + ".py"


def _parse_args(args):
    if not args:
        return []
    if isinstance(args, list):
        return [str(x) for x in args]
    try:
        parsed = json.loads(str(args))
        if isinstance(parsed, list):
            return [str(x) for x in parsed]
    except ValueError:
        pass
    try:
        return shlex.split(str(args))
    except ValueError:
        raise ValueError("启动参数格式不正确") from None


def list_scripts():
    with _lock:
        raw = _read_config()
        groups = {g.get("id"): g.get("name") for g in raw.get("groups", [])}
        rows = []
        for t in raw["tasks"]:
            if not t.get("uploaded"):
                continue
            rel = str((t.get("executor") or {}).get("script") or "")
            path = (BASE_DIR / rel).resolve() if rel else None
            rows.append({
                "task_id": t["id"],
                "name": t.get("name") or t["id"],
                "group": t.get("group") or UPLOADED_GROUP["id"],
                "group_name": groups.get(t.get("group") or UPLOADED_GROUP["id"], t.get("group") or UPLOADED_GROUP["id"]),
                "filename": t.get("filename") or Path(rel).name,
                "desc": t.get("desc") or "",
                "exists": bool(path and path.is_file() and str(path).startswith(str(SCRIPT_DIR.resolve()))),
                "created_at": t.get("created_at") or "",
            })
        return rows


def _file_meta(rel):
    abs_path = (BASE_DIR / rel).resolve()
    in_base = str(abs_path).startswith(str(BASE_DIR.resolve()))
    exists = bool(in_base and abs_path.is_file())
    size, mtime = 0, ""
    if exists:
        try:
            st = abs_path.stat()
            size = st.st_size
            mtime = datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
        except OSError:
            exists = False
    return exists, size, mtime


def inventory():
    """系统全部脚本文件清单：内置脚本 + 上传脚本 + 未注册的孤立脚本。"""
    with _lock:
        raw = _read_config()
        groups = {g.get("id"): g.get("name") for g in raw.get("groups", [])}
        by_path = {}
        for t in raw["tasks"]:
            executor = t.get("executor") or {}
            if executor.get("type") != "script":
                continue
            rel = str(executor.get("script") or "").strip()
            if not rel:
                continue
            info = by_path.setdefault(rel, {"tasks": [], "uploaded": False})
            info["tasks"].append({
                "id": t["id"],
                "name": t.get("name") or t["id"],
                "group": t.get("group") or "",
                "group_name": groups.get(t.get("group") or "", t.get("group") or ""),
                "internal": bool(t.get("internal")),
                "uploaded": bool(t.get("uploaded")),
                "args": executor.get("args") or [],
                "desc": (t.get("desc") or "")[:160],
                "created_at": t.get("created_at") or "",
            })
            if t.get("uploaded"):
                info["uploaded"] = True

        files = []
        for rel, info in by_path.items():
            exists, size, mtime = _file_meta(rel)
            first = info["tasks"][0]
            files.append({
                "path": rel,
                "filename": Path(rel).name,
                "kind": "uploaded" if info["uploaded"] else "builtin",
                "uploaded": info["uploaded"],
                "exists": exists,
                "size": size,
                "modified_at": mtime,
                "created_at": first.get("created_at") or "",
                "desc": first.get("desc") or "",
                "task_id": first["id"] if info["uploaded"] else "",
                "task_count": len(info["tasks"]),
                "internal_count": sum(1 for x in info["tasks"] if x["internal"]),
                "tasks": info["tasks"],
            })

        # 数据目录里已上传但注册表缺失的脚本也展示出来，便于管理员清理
        if SCRIPT_DIR.is_dir():
            registered = {f["path"] for f in files}
            for path in sorted(SCRIPT_DIR.glob("*.py")):
                rel = "data/scripts/" + path.name
                if rel in registered:
                    continue
                exists, size, mtime = _file_meta(rel)
                files.append({
                    "path": rel,
                    "filename": path.name,
                    "kind": "orphan",
                    "uploaded": True,
                    "exists": exists,
                    "size": size,
                    "modified_at": mtime,
                    "created_at": "",
                    "desc": "未注册到活动清单的脚本文件",
                    "task_id": "",
                    "task_count": 0,
                    "internal_count": 0,
                    "tasks": [],
                })

        files.sort(key=lambda f: (0 if f["kind"] == "uploaded" else 1 if f["kind"] == "builtin" else 2,
                                  f["path"].lower()))
        uploaded = {}
        for item in files:
            if item["task_id"]:
                first = item["tasks"][0]
                uploaded[item["task_id"]] = {
                    "task_id": item["task_id"],
                    "name": first["name"],
                    "group": first["group"],
                    "group_name": first["group_name"],
                    "filename": item["filename"],
                    "desc": item["desc"],
                    "exists": item["exists"],
                    "created_at": item["created_at"],
                }
        return {
            "files": files,
            "scripts": list(uploaded.values()),
            "stats": {
                "files": len(files),
                "builtin": sum(1 for f in files if f["kind"] == "builtin"),
                "uploaded": sum(1 for f in files if f["kind"] == "uploaded"),
                "orphan": sum(1 for f in files if f["kind"] == "orphan"),
                "script_tasks": sum(f["task_count"] for f in files),
                "missing": sum(1 for f in files if not f["exists"]),
            },
        }


def upload_script(filename, content_b64=None, content=None, name=None, group=None,
                  desc=None, args=None, timeout=600):
    stem, safe_file = _safe_filename(filename)
    text = _decode_content(content_b64, content)
    task_id = "upload_" + stem.lower()
    rel_path = "data/scripts/" + safe_file
    abs_path = (BASE_DIR / rel_path).resolve()
    if not str(abs_path).startswith(str(SCRIPT_DIR.resolve())):
        raise ValueError("脚本路径越界")
    argv = _parse_args(args)

    with _lock:
        raw = _read_config()
        tasks = raw["tasks"]
        existing = next((t for t in tasks if t.get("id") == task_id), None)
        if existing and not existing.get("uploaded"):
            raise ValueError("任务 ID 与系统内置活动冲突：" + task_id)

        gid = str(group or UPLOADED_GROUP["id"]).strip() or UPLOADED_GROUP["id"]
        if not SAFE_NAME.match(gid):
            raise ValueError("活动分组标识不合法")
        groups = raw.setdefault("groups", [])
        if not any(g.get("id") == UPLOADED_GROUP["id"] for g in groups):
            groups.append(dict(UPLOADED_GROUP))
        if gid != UPLOADED_GROUP["id"] and not any(g.get("id") == gid for g in groups):
            groups.append({"id": gid, "name": str(group), "desc": "管理员上传脚本分组"})

        SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            timeout = max(10, min(int(timeout), 7200))
        except (TypeError, ValueError):
            timeout = 600
        task = {
            "id": task_id,
            "name": str(name or stem).strip()[:60] or stem,
            "group": gid,
            "tags": ["上传脚本"],
            "desc": str(desc or "").strip()[:240] or "管理员上传的活动脚本",
            "requires": [],
            "per_account": False,
            "timeout": timeout,
            "executor": {"type": "script", "script": rel_path, "args": argv},
            "internal": False,
            "channel": "native",
            "uploaded": True,
            "filename": safe_file,
            "created_at": now_iso(),
        }
        # 先写脚本文件，再写注册表；写文件失败不会影响现有任务
        tmp = str(abs_path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, abs_path)
        try:
            os.chmod(abs_path, 0o644)
        except OSError:
            pass

        if existing:
            idx = tasks.index(existing)
            tasks[idx] = task
            action = "updated"
        else:
            tasks.append(task)
            action = "created"
        raw["version"] = _bump_version(raw.get("version"))
        _write_config(raw)

    _trigger_resync()
    gname = next((g.get("name") for g in groups if g.get("id") == gid), gid)
    return {"ok": True, "action": action, "task_id": task_id, "name": task["name"],
            "group": gid, "group_name": gname, "filename": safe_file, "version": raw["version"]}


def delete_script(task_id):
    task_id = str(task_id or "")
    if not task_id.startswith("upload_") or not SAFE_NAME.match(task_id[7:]):
        raise ValueError("只能删除上传脚本活动")
    with _lock:
        raw = _read_config()
        tasks = raw["tasks"]
        target = next((t for t in tasks if t.get("id") == task_id), None)
        if not target or not target.get("uploaded"):
            raise ValueError("上传脚本不存在")
        rel = str((target.get("executor") or {}).get("script") or "")
        path = (BASE_DIR / rel).resolve() if rel else None
        if path and path.is_file() and str(path).startswith(str(SCRIPT_DIR.resolve())):
            path.unlink()
        raw["tasks"] = [t for t in tasks if t.get("id") != task_id]
        raw["version"] = _bump_version(raw.get("version"))
        _write_config(raw)
    _trigger_resync()
    return {"ok": True, "task_id": task_id}


def delete_orphan(filename):
    """删除 data/scripts/ 下未注册到活动清单的孤立 .py 文件。"""
    _, safe_file = _safe_filename(filename)
    path = (SCRIPT_DIR / safe_file).resolve()
    if not str(path).startswith(str(SCRIPT_DIR.resolve())):
        raise ValueError("脚本路径越界")
    with _lock:
        raw = _read_config()
        for t in raw["tasks"]:
            rel = str((t.get("executor") or {}).get("script") or "")
            if rel and (BASE_DIR / rel).resolve() == path:
                raise ValueError("该脚本仍被活动「%s」使用，不能作为孤立文件删除" % t["id"])
        if path.is_file():
            path.unlink()
    return {"ok": True, "filename": safe_file}
