"""签到有礼·组队签到（组团共签瓜分5元话费券）核心协议与调度模块。

支持系统内账号自动互助组队：
1. 默认查询已启用账号列表；
2. 固定第一个参与账号获取团队邀请口令（groupMarkCode）；
3. 其余账号使用各自会话接受第一个账号的邀请并入团；
4. 全队监控累签进度，满 35 次达标自动领取 5 元话费券团队奖励。
"""

import json
import logging
import os
import sqlite3
import urllib.parse
from contextlib import ExitStack
from pathlib import Path

from .activities import ActivityClient, ActivityError, ActivityNetworkError, record_prize
from .execution import ModuleSummary, progress
from .module_result import integer
from .protocol import ProtocolError
from .token_helper import ensure_session_token, persist_tokens
from .pacing import paced

logger = logging.getLogger(__name__)

ENTRY = "https://wx.10086.cn/qwhdhub/qwhdmark/1021122301?channelId=P00000150517&yx=1569511002"
STATUS_API = "/qwhdhub/api/mark/groupmark/status"
JOIN_API = "/qwhdhub/api/mark/groupmark/joingroup"
AWARD_API = "/qwhdhub/api/mark/groupmark/award"

STATUS_DESC = {
    0: "邀请组团",
    1: "邀请组团",
    2: "已满员",
    3: "可领奖励",
    4: "已领取待使用",
    5: "已核销",
    6: "已过期",
}

JOIN_CODE_DESC = {
    "SUCCESS": "成功加入团队",
    "YOURSELF_GROUP": "已在自己的团队中",
    "HAVE_GROUP": "本月已加入过团队",
    "FULL_GROUP": "团队已满员",
    "FINISH_GROUP": "团队已完成本月目标",
    "SERVICE_BUSI": "业务受限，请稍后重试",
}
JOIN_UNAVAILABLE = frozenset(("FULL_GROUP", "FINISH_GROUP"))
JOIN_EXISTING_GROUP = frozenset(("YOURSELF_GROUP", "HAVE_GROUP"))


def extract_group_token(url_or_code):
    """Extract the invite code, including official targetUrl share wrappers."""
    if not isinstance(url_or_code, str):
        return ""
    text = url_or_code.strip()
    if not text.lower().startswith("http"):
        return text if len(text) > 5 else ""
    for _ in range(6):
        try:
            url = urllib.parse.urlsplit(text)
        except ValueError:
            return ""
        if url.scheme not in ("http", "https") or not url.netloc:
            decoded = urllib.parse.unquote(text)
            if decoded == text:
                return ""
            text = decoded
            continue
        # Split each URL layer before decoding. Encoded '&' and literal '+'
        # within an invitation code must remain part of the code.
        parameters = {}
        for item in url.query.split("&"):
            key, separator, value = item.partition("=")
            if separator and value:
                parameters.setdefault(urllib.parse.unquote(key), urllib.parse.unquote(value))
        for key in ("groupMarkCode", "shareCode"):
            if parameters.get(key):
                # The invitation page decodes queryString's decoded code
                # once more before submitting it to joingroup.
                return urllib.parse.unquote(parameters[key]) if key == "groupMarkCode" else parameters[key]
        text = parameters.get("targetUrl", "").strip()
        if not text:
            return ""
    return ""


def query_group_status(client):
    """查询当前账号的组团共签状态与团队详情。"""
    resp = client.call(STATUS_API, {})
    if not isinstance(resp, dict):
        raise ActivityError("组队状态返回格式不正确")
    code = resp.get("code")
    if code != "SUCCESS":
        raise ActivityError("组队状态查询未成功")

    data = resp.get("data")
    if not isinstance(data, dict):
        return {"active": False, "msg": "当前未开放组队活动"}

    status = data.get("status")
    if status is None or status == -1:
        return {"active": False, "msg": "当前未开放组队活动"}
    if type(status) is not int or status not in STATUS_DESC:
        raise ActivityError("组队状态格式不正确")

    my_group = data.get("myGroup") or {}
    base_config = data.get("baseConfig") or {}
    my_prize = data.get("myPrize") or {}
    share_url = data.get("shareUrl") or ""

    leader_str = my_group.get("leader") or ""
    members_str = my_group.get("members") or ""

    members = []
    total_signs = 0
    if leader_str:
        parts = leader_str.split("-")
        p_num = parts[0]
        p_times = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        members.append({"phone": p_num, "role": "leader", "times": p_times})
        total_signs += p_times

    if members_str:
        for m_item in members_str.split("|"):
            if m_item:
                parts = m_item.split("-")
                p_num = parts[0]
                p_times = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
                members.append({"phone": p_num, "role": "member", "times": p_times})
                total_signs += p_times

    max_members = integer(base_config.get("maxMemberNum"), "团队人数上限")
    min_members = integer(base_config.get("minMemberNum"), "团队人数下限")
    target_signs = integer(base_config.get("totalMarkTimes"), "团队累签目标")
    if not target_signs or not min_members or max_members < min_members:
        raise ActivityError("团队活动配置不正确")
    prize_name = base_config.get("expectPrizeName") or ""
    group_token = extract_group_token(share_url)

    return {
        "active": True,
        "status": status,
        "status_desc": STATUS_DESC.get(status, f"状态{status}"),
        "members": members,
        "member_count": len(members),
        "max_members": max_members,
        "min_members": min_members,
        "total_signs": total_signs,
        "target_signs": target_signs,
        "prize_name": prize_name,
        "share_url": share_url,
        "group_token": group_token,
        "my_prize": my_prize,
    }


@paced('加入签到团队', kind='action')
def join_group(client, token):
    """加入指定口令的团队。"""
    if not token:
        raise ActivityError("缺少组队邀请口令")
    resp = client.call(JOIN_API, {"token": token},
                       allowed_codes=tuple(JOIN_UNAVAILABLE | JOIN_EXISTING_GROUP))
    if not isinstance(resp, dict):
        raise ActivityError("加入团队接口返回格式不正确")
    code = resp.get("code")
    if not isinstance(code, str):
        raise ActivityError("加入团队返回码格式不正确")
    statuses = [resp[key] for key in ("status", "finishCode") if resp.get(key) not in (None, "")]
    if any(not isinstance(status, str) for status in statuses) or len(set(statuses)) > 1:
        raise ActivityError("加入团队状态格式不正确")
    status = statuses[0] if statuses else ""
    if code in JOIN_UNAVAILABLE | JOIN_EXISTING_GROUP:
        if status and status != code:
            raise ActivityError("加入团队结果状态不一致")
        status = code
    elif code != "SUCCESS":
        raise ActivityError("加入签到团队未成功")
    msg = JOIN_CODE_DESC.get(status, "入团结果需复查")
    return {"success": code == "SUCCESS" and status in ("", "SUCCESS", "YOURSELF_GROUP", "HAVE_GROUP"),
            "status": status, "msg": msg}


@paced('领取组队奖励', kind='action')
def claim_group_award(client):
    """领取团队累签达标奖励（5元话费券）。"""
    before = query_group_status(client)
    if not before.get("active") or before.get("status") != 3:
        raise ActivityError("团队奖励当前不可领取")
    progress(client, "[步骤] 领取团队话费券")
    try:
        resp = client.call(AWARD_API, {})
    except ActivityNetworkError as error:
        progress(client, "[步骤] 复查团队奖励状态，未重复提交")
        after = query_group_status(client)
        if not after.get("active") or after.get("status") not in (4, 5):
            raise error
        resp = {"code": "SUCCESS", "data": {"myPrize": after.get("my_prize")}}
    if not isinstance(resp, dict):
        raise ActivityError("领取团队奖励返回格式不正确")
    if resp.get("code") != "SUCCESS":
        raise ActivityError("团队奖励领取未成功")
    data = resp.get("data") or {}
    my_prize = data.get("myPrize") or {}
    prize_name = my_prize.get("name")
    if not isinstance(prize_name, str) or not prize_name.strip():
        raise ActivityError("团队领取未返回奖品，新增奖励待核验")
    after = query_group_status(client)
    if not after.get("active") or after.get("status") not in (4, 5):
        raise ActivityError("团队奖励到账状态未确认")
    if client.emit:
        record_prize({"prizeName": prize_name}, client.emit)
    return prize_name


def _in_target_group(info, invite_token):
    return bool(invite_token) and (info.get("_confirmed_invite_token") == invite_token
                                  or info.get("_invite_verification_required") != invite_token
                                  and info.get("group_token") == invite_token)


def _group_roster(info):
    if not info.get("active") or not info.get("members"):
        return None
    roster = tuple(sorted((member["role"], str(member["phone"]).strip()) for member in info["members"]))
    numbers = [phone for _, phone in roster]
    if (sum(role == "leader" for role, _ in roster) != 1
            or any(len(phone) < 4 or not phone[-4:].isdigit() for phone in numbers)
            or len(set(numbers)) != len(numbers)):
        return None
    return roster


def _matches_phone(identifier, phone):
    phone = str(phone or "").strip()
    if not phone.isdigit():
        return False
    if identifier.isdigit():
        return phone.endswith(identifier) if len(identifier) == 4 else phone == identifier
    parts = identifier.split("*")
    if len(parts) < 2 or any(parts[1:-1]):
        return False
    prefix, suffix = parts[0], parts[-1]
    return (bool(suffix) and suffix.isdigit() and (not prefix or prefix.isdigit())
            and phone.startswith(prefix) and phone.endswith(suffix))


def _verify_invited_group(info, inviter_client, inviter_phone, member_phone):
    """Compare account rosters; an issued share code can rotate on reread."""
    roster = _group_roster(info)
    inviter = [index for index, (_, number) in enumerate(roster or ()) if _matches_phone(number, inviter_phone)]
    member = [index for index, (_, number) in enumerate(roster or ()) if _matches_phone(number, member_phone)]
    if roster and len(member) == 1 and not inviter:
        return "other"
    if not roster or len(inviter) != 1 or len(member) != 1 or inviter == member:
        return ""
    progress(inviter_client, "[步骤] 核对邀请者与接受者的团队成员")
    target = query_group_status(inviter_client)
    if roster != _group_roster(target):
        raise ActivityError("邀请者与接受者的团队成员信息不一致，入团状态未确认")
    return "target"


def _confirm_target_group(info, invite_token, verify_group=None):
    if not invite_token or verify_group is None:
        return info
    info = {**info, "_invite_verification_required": invite_token}
    if info.get("_confirmed_invite_token") == invite_token or not info.get("members"):
        return info
    relation = verify_group(info)
    if relation == "target":
        return {**info, "_confirmed_invite_token": invite_token}
    if relation == "other":
        return {**info, "_other_group_confirmed": True}
    return info


def _join_exclusion(info, invite_token):
    if not invite_token or _in_target_group(info, invite_token):
        return ""
    if info.get("_join_excluded_reason"):
        return info["_join_excluded_reason"]
    if info.get("group_token") and info.get("status") in (2, 3, 4, 5, 6):
        return "当前账号已有固定签到团队"
    return ""


def _perform_account(client, info, invite_token=None, dry_run=False, verify_group=None):
    info = dict(info)
    claimed = 0
    exclusion = _join_exclusion(info, invite_token)
    if exclusion:
        info["_join_excluded_reason"] = exclusion
        progress(client, "[详情] 跳过接受组队邀请：" + exclusion)
    elif invite_token and not dry_run and not _in_target_group(info, invite_token):
        progress(client, "[步骤] 接受组队邀请，申请加入签到团队")
        try:
            result = join_group(client, invite_token)
        except ActivityNetworkError as error:
            info = _confirm_target_group(query_group_status(client), invite_token, verify_group)
            if not _in_target_group(info, invite_token):
                raise error
        else:
            if result["status"] in JOIN_UNAVAILABLE:
                info["_join_excluded_reason"] = result["msg"]
            elif result["success"] or result["status"] in JOIN_EXISTING_GROUP:
                info = _confirm_target_group(query_group_status(client), invite_token, verify_group)
                if not _in_target_group(info, invite_token):
                    if (result["status"] in JOIN_EXISTING_GROUP and info.get("group_token")
                            and (verify_group is None or info.get("_other_group_confirmed"))):
                        info["_join_excluded_reason"] = "当前账号本月已有其他签到团队"
                    else:
                        raise ActivityError("入团状态未确认")
                else:
                    progress(client, "[详情] 入团状态已确认")
            else:
                raise ActivityError("加入签到团队未成功")
    if info.get("status") == 3 and not dry_run:
        name = claim_group_award(client)
        progress(client, "[详情] 团队奖励已领取：" + name)
        claimed = 1
        info = _confirm_target_group(query_group_status(client), invite_token, verify_group)
    return info, claimed


def _executable_progress(before, after, invite_token=None):
    """Count a supplied join and an unlocked reward, not the team sign target."""
    tasks = [row for row in _account_tasks(before, after, invite_token) if not row["excluded_reason"]]
    return sum(row["completed"] for row in tasks), len(tasks)


def _account_tasks(before, after, invite_token=None):
    tasks = []
    if invite_token and not _in_target_group(before, invite_token):
        completed = _in_target_group(after, invite_token)
        tasks.append({"task_id": "join_group", "name": "加入签到团队", "completed": completed,
                      "initial_completed": False,
                      "excluded_reason": "" if completed else _join_exclusion(after, invite_token)
                      or _join_exclusion(before, invite_token)})
    reward_available = before.get("status") in (3, 4, 5) or after.get("status") in (3, 4, 5)
    tasks.append({"task_id": "group_award", "name": "领取团队奖励",
                  "completed": after.get("status") in (4, 5),
                  "initial_completed": before.get("status") in (4, 5),
                  "excluded_reason": "" if reward_available else "当前团队奖励尚未达到领取条件"})
    return tasks


def _task_summary(text, raw_tasks, claimed=0):
    retained = [row for row in raw_tasks if not row["excluded_reason"]]
    excluded = [row for row in raw_tasks if row["excluded_reason"]]
    result = ModuleSummary(text, task_count=len(retained),
                           completed_count=sum(row["completed"] for row in retained),
                           added_count=sum(row["completed"] and not row["initial_completed"] for row in retained),
                           excluded_count=len(excluded))
    result.internal_tasks, result.raw_internal_tasks = retained, raw_tasks
    result.excluded_tasks = excluded
    result.reported_prize_count = claimed
    return result


def _account_summary(info, claimed=0, task_progress=None):
    done, total = task_progress or _executable_progress(info, info)
    lines = ["团队 %s/%s 人；累签 %s/%s 次" %
             (info["member_count"], info["max_members"], info["total_signs"], info["target_signs"])]
    if total:
        lines.append("任务 %s/%s" % (done, total))
    else:
        lines.append("当前无可执行任务")
    lines.append("本次领券 %s 张" % claimed)
    return "；".join(lines)


@paced('组队签到', kind='task')
def run_single_account(client, invite_token=None, dry_run=False, *, inviter_client=None, inviter_phone=None,
                       member_phone=None, inviter_info=None):
    """Query, join and claim once, retaining the full process in detailed logs."""
    info = query_group_status(client)
    if not info.get("active"):
        return _task_summary("组队签到：活动未开放；本次领券 0 张", [])
    verify_group = None
    if inviter_client is not None:
        if not inviter_phone or not member_phone:
            raise ActivityError("缺少邀请者或接受者账号信息，无法核对团队")
        # Bind to the state that issued the invite. Later status reads may
        # return a newly generated code for the same account and team.
        source = inviter_info if inviter_info is not None else query_group_status(inviter_client)
        if invite_token and source.get("group_token") != invite_token:
            raise ActivityError("邀请口令与邀请者账号不一致，入团状态未确认")
        verify_group = lambda state: _verify_invited_group(
            state, inviter_client, inviter_phone, member_phone)
    info = _confirm_target_group(info, invite_token, verify_group)
    before = info
    info, claimed = _perform_account(client, info, invite_token, dry_run, verify_group)
    progress(client, "[详情] 团队状态：" + info["status_desc"])
    return _task_summary(_account_summary(info, claimed, _executable_progress(before, info, invite_token)),
                         _account_tasks(before, info, invite_token), claimed)


@paced('批量组队签到', kind='task')
def run_system_group_sign(db_path=None, dry_run=False, account_ids=None):
    """Let the first participating account invite the rest, then verify results."""
    data_dir = Path(os.environ.get("PANEL_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
    db_file = Path(db_path) if db_path else data_dir / "panel.db"
    if not db_file.exists():
        raise ActivityError("组队签到数据库未找到")
    with sqlite3.connect(str(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        accounts = [dict(row) for row in conn.execute(
            "SELECT * FROM accounts WHERE enabled = 1 ORDER BY created_at")]
    if account_ids is not None:
        selected = list(dict.fromkeys(str(account_id) for account_id in account_ids))
        accounts_by_id = {str(account["id"]): account for account in accounts}
        if any(account_id not in accounts_by_id for account_id in selected):
            raise ActivityError("组队签到：指定账号不存在或未启用")
        accounts = [accounts_by_id[account_id] for account_id in selected]
    if not accounts:
        raise ActivityError("组队签到：请先启用至少一个账号")
    print("[开始] 系统组队签到，共 %s 个账号" % len(accounts), flush=True)
    keys = ("ACCOUNT_ID", "PANEL_ACCOUNT_ID", "ACCOUNT_PHONE", "ACCOUNT_APP_TOKEN", "ACCOUNT_EXTRA",
            "ACCOUNT_SESSION_TOKEN", "QWHD_SESSION_TOKEN")
    previous = {key: os.environ.get(key) for key in keys}
    master_token = ""
    invite_unavailable = "第一个账号未能准备组队邀请"
    first = accounts[0]
    inviter_label = (first.get("phone") or "")[-4:] or first.get("name") or "账号"
    inviter_client = None
    inviter_scope = ExitStack()
    checked = task_total = completed = claimed = failures = 0
    raw_tasks = []
    try:
        for index, account in enumerate(accounts):
            phone = account.get("phone") or ""
            label = phone[-4:] or account.get("name") or "账号"
            role = "发起邀请" if index == 0 else "接受邀请"
            print("[步骤] %s/%s，处理账号 %s（%s）" %
                  (index + 1, len(accounts), label, role), flush=True)
            os.environ.update({
                "ACCOUNT_ID": str(account["id"]), "PANEL_ACCOUNT_ID": str(account["id"]),
                "ACCOUNT_PHONE": phone, "ACCOUNT_APP_TOKEN": account.get("app_token") or "",
                "ACCOUNT_EXTRA": account.get("extra") or "{}",
                "ACCOUNT_SESSION_TOKEN": account.get("session_token") or "",
                "QWHD_SESSION_TOKEN": account.get("session_token") or "",
            })
            try:
                token = ensure_session_token(ENTRY) or account.get("session_token")
                if not token:
                    raise ActivityError("缺少有效活动会话，请先换票")
                with ExitStack() as account_scope:
                    scope = inviter_scope if index == 0 else account_scope
                    client = scope.enter_context(ActivityClient(token, print, hub="qwhdhub"))
                    if index == 0:
                        inviter_client = client
                    try:
                        info = query_group_status(client)
                    except ActivityError as error:
                        if not any(word in str(error) for word in ("失效", "过期", "换票", "未登录")):
                            raise
                        from .token_helper import auto_refresh_session_token
                        print("[步骤] %s：活动会话失效，换票后重新查询" % label, flush=True)
                        fresh_token = auto_refresh_session_token(ENTRY)
                        if not fresh_token or fresh_token == token:
                            raise error
                        client.headers["Cookie"] = "QWHD_SESSION_TOKEN=" + fresh_token
                        info = query_group_status(client)
                    if not info.get("active"):
                        if index == 0:
                            invite_unavailable = "第一个账号的组队活动未开放"
                        checked += 1
                        print("[账号结果] %s：活动未开放；本次领券 0 张" % label, flush=True)
                        continue
                    if index == 0:
                        master_token = info.get("group_token") or ""
                        if info.get("status") in (0, 1) and info["member_count"] < info["max_members"]:
                            if not master_token and len(accounts) > 1:
                                invite_unavailable = "第一个账号的组队邀请口令未解析成功"
                                raise ActivityError(invite_unavailable)
                            invite_unavailable = ""
                            if master_token and len(accounts) > 1:
                                print("[详情] %s：已获取组队邀请，供其余 %s 个账号接受%s" %
                                      (label, len(accounts) - 1, "（本次仅查询）" if dry_run else ""),
                                      flush=True)
                        elif info.get("status") == 2 or info["member_count"] >= info["max_members"]:
                            invite_unavailable = "第一个账号的签到团队已满员"
                        else:
                            invite_unavailable = "第一个账号的团队%s，当前不能邀请" % info["status_desc"]
                    invite_token = master_token if index > 0 else None
                    verify_group = None
                    if invite_token and inviter_client is not None:
                        verify_group = lambda state: _verify_invited_group(
                            state, inviter_client, first.get("phone"), phone)
                        info = _confirm_target_group(info, invite_token, verify_group)
                    if index > 0:
                        if _in_target_group(info, invite_token):
                            print("[详情] %s：已在第一个账号 %s 的团队中" %
                                  (label, inviter_label), flush=True)
                        elif not invite_token or invite_unavailable:
                            if invite_token:
                                info = {**info, "_join_excluded_reason": invite_unavailable}
                            print("[详情] %s：跳过接受邀请，%s" % (label, invite_unavailable), flush=True)
                        elif dry_run:
                            print("[详情] %s：待接受第一个账号 %s 的邀请（本次仅查询）" %
                                  (label, inviter_label), flush=True)
                        else:
                            print("[详情] %s：使用当前账号接受第一个账号 %s 的邀请" %
                                  (label, inviter_label), flush=True)
                    before = info
                    info, received = _perform_account(client, info, invite_token, dry_run, verify_group)
                    checked += 1
                    task_progress = _executable_progress(before, info, invite_token)
                    completed += task_progress[0]
                    task_total += task_progress[1]
                    claimed += received
                    raw_tasks.extend({**row, "account_id": str(account["id"])}
                                     for row in _account_tasks(before, info, invite_token))
                    print("[账号结果] %s：%s" % (label, _account_summary(info, received, task_progress)), flush=True)
                    print("[详情] %s：%s" % (label, info["status_desc"]), flush=True)
            except Exception as error:
                failures += 1
                reason = str(error) if isinstance(error, (ActivityError, ProtocolError)) else "响应格式异常"
                print("[账号失败] %s：%s" % (label, reason), flush=True)
        summary = "组队签到：账号执行 %s/%s；%s；本次领券 %s 张" % (
            checked, len(accounts), "任务 %s/%s" % (completed, task_total)
            if task_total else "当前无可执行任务", claimed)
        if failures:
            raise ActivityError(summary + "；失败 %s 个账号" % failures)
        return _task_summary(summary, raw_tasks, claimed)
    finally:
        try:
            inviter_scope.close()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
