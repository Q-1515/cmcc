"""Reserve one DIY draw per account, activity and China-calendar date."""

import datetime
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

from .activities import ActivityError


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _valid_confirmed(value, activity):
    if (value.get("result") not in ("no_prize", "prize", "response_lost")
            or not isinstance(value.get("confirmed_at"), str)):
        return False
    amounts = [value.get(key) for key in ("before_balance", "after_balance")]
    if not all(_nonnegative_number(amount) for amount in amounts):
        return False
    before_limit, after_limit = value.get("before_limit"), value.get("after_limit")
    if "before_limit" not in value or "after_limit" not in value:
        return False
    if activity == "game_center" and before_limit is None:
        return False
    if before_limit is not None:
        limits = [before_limit, after_limit]
        if not all(_nonnegative_number(limit) for limit in limits):
            return False
        if after_limit > before_limit - 1:
            return False
    elif after_limit is not None:
        return False
    return amounts[1] <= amounts[0] - (10 if activity == "game_center" else 1)


def _nonnegative_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _record_path(client, activity, day):
    phone = getattr(client, "account_phone", None)
    if not isinstance(phone, str) or not re.fullmatch(r"1[3-9]\d{9}", phone):
        raise ActivityError("单次抽奖缺少参考账号，无法核验今日是否已执行")
    if activity not in ("game_center", "video_day"):
        raise ActivityError("单次抽奖活动范围未核验")
    try:
        datetime.date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ActivityError("单次抽奖日期格式不正确") from None
    fingerprint = hashlib.sha256((phone + "\0" + activity + "\0" + day).encode()).hexdigest()
    base = Path(os.environ.get("PANEL_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
    return base / "diy-draws" / (fingerprint + ".json")


def draw_record(client, activity, day):
    path = _record_path(client, activity, day)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"state": "pending"}
    if (not isinstance(value, dict) or value.get("version") != 1
            or value.get("activity") != activity or value.get("date") != day
            or value.get("state") not in ("pending", "confirmed")):
        return {"state": "pending"}
    if value["state"] == "confirmed" and not _valid_confirmed(value, activity):
        return {"state": "pending"}
    return value


class DrawReservation:
    def __init__(self, path, value):
        self.path, self.value = path, value

    def confirm(self, result_kind, *, before_balance, after_balance, before_limit, after_limit, source=None):
        if result_kind not in ("no_prize", "prize", "response_lost"):
            raise ActivityError("抽奖结果类型尚未核实")
        value = {**self.value, "state": "confirmed", "result": result_kind,
                 "confirmed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 "before_balance": before_balance, "after_balance": after_balance,
                 "before_limit": before_limit, "after_limit": after_limit}
        if source is not None:
            value["source"] = source
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".diy-draw-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            _sync_directory(self.path.parent)
            self.value = value
        except OSError:
            raise ActivityError("抽奖消耗已确认，但防重记录更新失败；保留待核对记录，今日不再提交") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()


def reserve_draw(client, activity, day):
    """O_EXCL reserves before the request; uncertain writes keep the reservation."""
    path = _record_path(client, activity, day)
    value = {"version": 1, "activity": activity, "date": day, "state": "pending",
             "reserved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
             "source": {"kind": "normal_script_attempt"}}
    try:
        # Sync the ancestor chain even when a concurrent process created it.
        directories_to_sync = [path.parent, *path.parent.parents]
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    except OSError:
        raise ActivityError("无法保存单次抽奖防重记录，本次未抽奖") from None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        for directory in directories_to_sync:
            _sync_directory(directory)
    except OSError:
        # An incomplete reservation still blocks replay after a process crash.
        raise ActivityError("抽奖防重记录未完整保存，本次未抽奖且保留待核对状态") from None
    return DrawReservation(path, value)
