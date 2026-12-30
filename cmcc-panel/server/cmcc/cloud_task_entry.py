"""Register the official camera entry stage once; keep its photo task separate."""

import base64
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import parse_qs, urlsplit

from .activities import ActivityError
from .cloud_ai import _write_journal


def camera_entry_contract(task):
    if (not isinstance(task, dict) or type(task.get("id")) is not int or task["id"] != 585
            or task.get("name") != "去体验AI相机" or task.get("limitType") != "MONTH"
            or task.get("state") != "WAIT" or type(task.get("currstep")) is not int
            or task["currstep"] != 0):
        raise ActivityError("AI相机入口任务的本月官方状态未确认为WAIT0，未点击")
    steps = task.get("stepTypeSet")
    if (not isinstance(steps, list) or any(not isinstance(value, str) for value in steps)
            or set(steps) != {"sendcloud", "click", "interfacecallback"}):
        raise ActivityError("AI相机入口及拍照步骤协议已变化，未点击")
    buttons = task.get("button")
    button = buttons.get("app") if isinstance(buttons, dict) else None
    if not isinstance(button, dict) or button.get("action") != "popjump":
        raise ActivityError("AI相机官方入口动作未确认，未点击")
    link = button.get("link")
    if not isinstance(link, str) or not link or len(link) > 4096 or any(value in link for value in "\r\n"):
        raise ActivityError("AI相机官方入口地址未确认，未点击")
    try:
        target = urlsplit(link)
        query = parse_qs(target.query, strict_parsing=True)
        if (target.scheme != "mcloud" or target.netloc != "main" or target.path != "/aiCamera"
                or target.fragment or set(query) != {"params"} or len(query["params"]) != 1):
            raise ValueError()
        payload = json.loads(base64.b64decode(query["params"][0], validate=True))
        if payload != {"target": "question", "path": "26"}:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ActivityError("AI相机官方入口参数未确认，未点击") from None


def register_camera_entry(client, task, *, period=None, directory=None):
    """Persist dispatch before the click; every existing marker is read-only."""
    from .cloud_activity import _done, _record_key, _state, _tasks

    camera_entry_contract(task)
    identity = getattr(client, "_task_entry_identity", None)
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise ActivityError("AI相机入口缺少当前账号防重身份，未点击")
    if period is None:
        period = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m")
    if not isinstance(period, str) or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", period):
        raise ActivityError("AI相机入口任务周期未确认，未点击")
    if directory is None:
        root = Path(os.environ.get("PANEL_DATA_DIR") or Path(__file__).parents[2] / "data")
        directory = root / "cloud-task-entry"
    directory = Path(directory)
    if directory.is_symlink():
        raise ActivityError("AI相机入口防重目录不能是符号链接")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = directory / (hashlib.sha256((identity + ":585:" + period).encode()).hexdigest() + ".json")
    if marker.is_symlink():
        raise ActivityError("AI相机入口防重记录不能是符号链接")
    descriptor = os.open(marker.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ActivityError("AI相机入口防重锁不是普通文件，未点击")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ActivityError("当前账号本月AI相机入口正在登记，未并发重复点击") from None
        expected = {"version": 1, "identity_hash": identity, "task_id": 585, "period": period, "key": "task"}
        exists = marker.exists()
        if exists:
            try:
                journal = json.loads(marker.read_text())
                if (not isinstance(journal, dict) or type(journal.get("version")) is not int
                        or any(journal.get(key) != value for key, value in expected.items())
                        or journal.get("state") not in ("dispatched", "server_confirmed")):
                    raise ValueError()
            except (ValueError, TypeError):
                raise ActivityError("AI相机入口已有记录但无法核验，只复查且未重复点击") from None
        else:
            journal = {**expected, "state": "dispatched"}
        state_before, _ = _state(client)
        if not exists:
            _write_journal(marker, journal, exclusive=True)
            try:
                client.task_click(585, "task")
            except ActivityError:
                # A response failure cannot authorize another click. Only the
                # fresh server task and pending rewards can resolve it.
                pass
        tasks = _tasks(client)
        state_after, _ = _state(client)
        current = next((row for row in tasks if row["id"] == 585), None)
        if (current is None or current.get("limitType") != "MONTH"
                or not (_done(current) or type(current.get("currstep")) is int and current["currstep"] >= 2)):
            raise ActivityError("AI相机入口已有一次发送记录，官方步骤仍未确认；只复查，未重复点击")
        if journal["state"] != "server_confirmed":
            journal.update(state="server_confirmed", observed_currstep=current["currstep"],
                           observed_task_state=current["state"])
            _write_journal(marker, journal)
        before_keys = {_record_key(row) for row in state_before["receiveList"]}
        new_keys = {_record_key(row) for row in state_after["receiveList"]} - before_keys
        return {"state": state_after, "tasks": tasks,
                "stage": {"task_id": 585, "flow": "official_camera_entry_click",
                          "created": not exists, "entry_registered": True,
                          "observed_currstep": current["currstep"],
                          "full_task_completed": _done(current),
                          "new_pending_reward_identity_hashes": sorted(hashlib.sha256(
                              json.dumps(key, ensure_ascii=False).encode()).hexdigest() for key in new_keys),
                          "photo_questions": 0, "native_camera_callbacks": 0}}
    finally:
        os.close(descriptor)
