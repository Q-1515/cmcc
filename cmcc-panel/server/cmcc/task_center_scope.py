"""Apply the user's exclusions to internal tasks, preserving activity entries.

Unavailable partner cards and task types without an executable API are omitted
from the current queue. A task whose API becomes available is selected again;
failed reads and unconfirmed writes never serve as exclusion evidence.
"""

import re
import posixpath
from urllib.parse import unquote, urlsplit

MANUAL_EXCLUSIONS = {
    "4": ("manual_recharge", "需要真实充值；按用户要求不自动执行充值。"),
    "11": ("manual_invitation", "需要真实好友受邀或助力；按用户要求不自动邀请。"),
}

USER_EXCLUDED_PARTNER_TASKS = {
    "5281": {"name": "头条极速版刷视频", "partner": "jrttjsb", "reason": "缺少头条极速版真实业务回传字段，已实测直接接口未达标。"},
    "5377": {"name": "头条看热门视频赚钱", "partner": "jrtt", "reason": "缺少今日头条真实业务回传字段，已实测直接接口未达标。"},
    "5487": {"name": "去美团视频领现金", "partner": "meituanvideo", "reason": "官方配置仅提供原生视频入口，缺少真实 taskCode、playId 和完成回执。"},
    "5124": {"name": "去好车主签到领积分", "partner": "hcz", "reason": "官方入口转至微信小程序，缺少真实 userNo、taskNo、actId 及签到完成回传。"},
    "5369": {"name": "去京东瓜分千万京豆", "partner": "jdhd", "reason": "官方 uploadInteractiveAssignment 实测 code=0/subCode=300，独立清单仍未达标。"},
    "4226": {"name": "去菜鸟0元领好物", "partner": "cainiao", "reason": "缺少菜鸟当前业务会话和真实完成回传，已实测直接接口未达标。"},
    "3694": {"name": "去爱奇艺极速版赚钱", "partner": "iqiyilite", "reason": "公开接口只发行启动口令，缺少原生福利任务的真实完成回传。"},
    "5062": {"name": "前往全民K歌领现金", "partner": "wesing", "reason": "官方配置关闭外部 H5 业务入口，缺少 App 内 vMission 的真实完成回传。"},
    "3287": {"name": "去UC极速版领现金", "partner": "ucbrowser", "reason": "真实完成接口需要 UC 设备桥 ut、sign、kps，当前未提供这些真实数据。"},
    "3221": {"name": "去一淘签到领现金", "partner": "etao", "reason": "当前入口仅提供启动流程，缺少一淘真实签到回执；直接接口未确认完成。"},
    "3321": {"name": "去点淘赚零花钱", "partner": "diantao", "reason": "缺少点淘真实业务会话、openId 和官方完成回传字段。"},
    "4170": {"name": "去河马剧场看剧赚钱", "partner": "hemajuchang", "reason": "官方落地页仅启动原生福利 hlTask，缺少真实观看任务完成回传。"},
    "4416": {"name": "去西瓜视频边看边赚", "partner": "xiguavideo", "reason": "完成回传分支已接入，当前缺少原生 page_xigua 业务的真实 wbToken 回执。"},
    "3688": {"name": "去逛短视频领现金", "partner": "tab2", "reason": "缺少淘宝逛逛真实业务会话和观看完成回传，直接接口未达标。"},
    "4398": {"name": "去QQ阅读领福利", "partner": "QQReader", "reason": "缺少 QQ 阅读当前业务会话和真实福利完成回执，直接接口未达标。"},
    "4036": {"name": "去夸克天天领现金", "partner": "kuakebrowser", "reason": "匿名业务配置返回 NEED_LOGIN，完成请求还需真实夸克设备桥 ut、sign、kps。"},
    "4152": {"name": "来趣头条赚金币", "partner": "qutoutiao", "reason": "官方 reportqtata 依赖 App getWholeInfo 和 doQDataEncrypt，缺少真实加密业务数据。"},
    "4496": {"name": "去薅羊毛免费领话费", "partner": "yangmao", "reason": "缺少淘宝真实业务会话及 deliveryId、implId、sceneId、版本等完成回传字段。"},
    "5373": {"name": "去UC浏览器领现金", "partner": "ucbrowserMain", "reason": "完成回传分支已接入，当前缺少真实 UC 设备桥签名或 wbToken 完成回执。"},
    "5371": {"name": "去番茄畅听听书赚钱", "partner": "fanqiechangting", "reason": "缺少番茄畅听真实收听业务回传字段，已实测直接接口未达标。"},
}


def _protocol_exclusion(task):
    tid, name = str(task.get("taskId") or ""), str(task.get("taskName") or "")
    category, status = str(task.get("taskCategory")), str(task.get("status"))
    if not tid or not name or not category.isdigit() or status not in ("0", "1"):
        return None
    reason = None
    if status == "1":
        if str(task.get("awardType", "1")) not in ("1", "2", "3"):
            reason = "当前任务奖励类型没有可执行的领取接口。"
    elif category == "2":
        try:
            target = urlsplit(str(task.get("jumpUrl") or ""))
            path = posixpath.normpath(unquote(target.path))
            supported = (str(task.get("jumpUrlType")) in ("1", "3")
                         and target.scheme == "https"
                         and target.netloc in ("wx.10086.cn", "h.app.coc.10086.cn")
                         and not target.username and not target.password and "/api/" not in path
                         and not path.startswith(("/qwhdhub/diyTask/", "/qwhdhub/diyLottery/"))
                         and path != "/qwhdhub/assess/redeem")
        except ValueError:
            supported = False
        if not supported:
            reason = "当前浏览入口没有已接通的任务完成接口。"
    elif category == "8":
        from .activities import _click_task_supported
        if not _click_task_supported(task):
            reason = "当前入口任务没有已接通的执行接口。"
    elif category == "10":
        from .activities import _token_task_supported
        from .task_center_api import capp_task_supported, video_task_supported
        if not any(check(task) for check in (_token_task_supported, capp_task_supported, video_task_supported)):
            reason = "当前体验任务没有已接通的执行接口。"
    elif category != "6":
        reason = "当前任务类型没有已接通的执行接口。"
    if reason:
        return {"task_id": tid, "name": name, "partner": None,
                "exclusion_kind": "unavailable_protocol", "reason": reason, "status": status}
    return None


def task_exclusion(task, partner_callbacks=None, resolved_partner=None):
    """Return public exclusion metadata, or None for a retained task."""
    if not isinstance(task, dict):
        return None
    tid = str(task.get("taskId") or "")
    category, status = str(task.get("taskCategory")), str(task.get("status"))
    name = str(task.get("taskName") or "")
    if re.search(r"邀请|邀好友|邀朋友|分享.{0,4}(好友|朋友)", name):
        return {"task_id": tid, "name": name or tid, "partner": None,
                "exclusion_kind": "manual_invitation", "reason": "需要外部联系人参与或分享，按用户要求排除。",
                "status": status}
    if category in MANUAL_EXCLUSIONS:
        kind, reason = MANUAL_EXCLUSIONS[category]
        return {"task_id": tid, "name": task.get("taskName") or tid, "partner": None,
                "exclusion_kind": kind, "reason": reason, "status": status}
    if category == "15":
        return {"task_id": tid, "name": name or tid, "partner": None,
                "exclusion_kind": "unavailable_subscription",
                "reason": "需要在外部小程序完成订阅授权，当前没有可独立执行的API。", "status": status}
    if category != "6" or status not in ("0", "1", "2") or not tid or not name:
        return _protocol_exclusion(task)
    if partner_callbacks is not None and not isinstance(partner_callbacks, dict):
        return None
    if isinstance(partner_callbacks, dict) and partner_callbacks.get(tid) is not None:
        return None
    if resolved_partner is None:
        from .partner_tasks import partner_key
        resolved_partner = partner_key(task)
    # An updated card ID or title cannot make a missing App/device completion
    # bridge executable. The same evidenced partner protocol keeps its scope.
    entry = next((row for row in USER_EXCLUDED_PARTNER_TASKS.values()
                  if row["partner"] == resolved_partner), None)
    if entry is None:
        return _protocol_exclusion(task)
    return {"task_id": tid, "name": name, "partner": entry["partner"],
            "exclusion_kind": "unavailable_partner", "reason": entry["reason"], "status": status}


def task_context_exclusion(task, app_token=None, phone=None, profile=None, hlw_token=None):
    """Apply known native-session prerequisites before normal or read-only work."""
    if str(task.get("status")) != "0":
        return None
    from .activities import _token_task_supported
    category = str(task.get("taskCategory"))
    try:
        target = urlsplit(str(task.get("jumpUrl") or ""))
        province_task = (category == "2" and target.netloc == "wx.10086.cn"
                         and target.path.startswith("/hlwyxhdhub/"))
    except ValueError:
        province_task = False
    needs_native = _token_task_supported(task) or province_task and not hlw_token
    if not needs_native or (app_token and phone and isinstance(profile, dict)
                            and profile.get("province") and profile.get("city")):
        return None
    tid = str(task.get("taskId") or "")
    return {"task_id": tid, "name": task.get("taskName") or tid, "partner": None,
            "exclusion_kind": "unavailable_prerequisite",
            "reason": "当前任务需要App登录与省市档案，尚未提供完整执行条件。", "status": "0"}


def captcha_exclusion_allowed(task, reward_claim_attempted=False):
    """Use only a fresh unfinished row with no reward-claim attempt."""
    return (isinstance(task, dict) and str(task.get("status")) == "0"
            and reward_claim_attempted is False)


def retained_verification_tasks(before_tasks, after_tasks, cli_results):
    """Keep every selected task, even if only the actual CLI observed it.

    Snapshot rows already carry the scope decision made against the real full
    task and account configuration. Only an independently confirmed unfinished
    captcha task is removed; missing or achieved final states remain selectable.
    """
    before = {str(row["taskId"]): row for row in before_tasks}
    after = {str(row["taskId"]): row for row in after_tasks}
    actual = {str(row["task_id"]): row for row in cli_results}
    selected = {tid for document in (before, after) for tid, row in document.items()
                if row.get("included_in_task_total") is True} | set(actual)
    captcha_exempt = {tid for tid, row in actual.items()
                      if row.get("excluded_captcha") is True
                      and captcha_exclusion_allowed(after.get(tid),
                          "claimed_reward" in row or row.get("reward_claim_attempted", False))}
    selected.difference_update(captcha_exempt)
    inventory = []
    for tid in sorted(selected):
        record = after.get(tid, before.get(tid))
        if record is None:
            observed = actual[tid]
            record = {"taskId": tid, "taskName": observed.get("name") or tid,
                      "taskCategory": observed.get("category")}
        row = dict(record)
        row.update(taskId=tid, status=after.get(tid, {}).get("status"),
                   included_in_task_total=True)
        inventory.append(row)
    return inventory, sorted(captcha_exempt)
