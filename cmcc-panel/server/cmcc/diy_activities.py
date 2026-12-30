"""三个 DIY 活动的状态查询、每日签到、任务自动推进完成和窗口内单次抽奖。"""

import base64
from contextlib import ExitStack
import datetime
import json
import posixpath
import re
import time
import urllib.parse
import zlib

from .activities import (ActivityError, ActivityNetworkError, BASE, CN_TZ,
                         TaskSummary, identifier, number, record_prize)
from .execution import (DONE_STAGES, NetworkFailure, completed_delta, diy_done,
                        progress, request, tasks_summary)
from .diy_draw_guard import draw_record, reserve_draw
from .h5_channel import GAME_CHANNEL, GAME_REDIRECT, H5ChannelClient
from .protocol import ProtocolError
from .guandan_lock import GameSessionBusy
from .video_author import (author_task_context, complete_author_task, dry_author_task_exclusion,
                           is_author_task)
from .pacing import browse_wait, paced, pause
from .guandan_round import GuandanRoomUnavailable
from .lord_round import LordGoldShortage

ENTRIES = {
    "game_center": "https://wx.10086.cn/qwhdhub/diy-client/1126086939?A_C_CODE=pXMkQhEmZ7&channelId=P00000119581",
    "video_day": "https://wx.10086.cn/qwhdhub/diy-client/1126082530?A_C_CODE=10hep1ZhkL&channelId=P00000119581",
    "game_day": "https://wx.10086.cn/qwhdhub/diy-client/1126090514?A_C_CODE=aEvxYYAV3C&channelId=P00000119581",
}
COMPONENTS = {
    "game_center": "50HQAg0-9YaSW4St7MDT",
    "video_day": "4EC96l0-9btuobajC9Yu",
    "game_day": "7M6vIq0-TFMj5T-ZGjks",
}
SIGNS = {
    "game_center": ("POST", "/qwhdhub/api/diySaturdayGame/getClockInStatus",
                    "/qwhdhub/api/diySaturdayGame/clockIn", "signed"),
    "video_day": ("GET", "/qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus",
                  "/qwhdhub/api/diyVideoDayRedesign/sign/doSign", "todaySignFlag"),
}
BROWSE_PAGE_PREFIXES = ("/qwhdhub/diy-client/", "/qwhdhub/qwhdmark/", "/qwhdhub/activity/")
OPEN_TASK_INFO = "/qwhdhub/api/open/_pub/task/getOneTaskInfo"
OPEN_TASK_FINISH = "/qwhdhub/api/open/_pub/task/openFinish"
SUPPORTED_TASK_TYPES = frozenset(("browse", "inapp_cdt"))
NATIVE_AUTH_TASK = "-CrapU0-ehO2tyHJ4I4B"
MIGU_GUANDAN_TASK = "cW5MBcrvcrW1-BAbBYp80"
MIGU_GUANDAN_LAUNCH = {"channel": "40257751680", "touchpoint": "BSZT2026000034",
                       "mc": "GD_ZYZT", "sc": "GD_BSZT_0002"}
MIGU_GUANDAN_TARGET = "https://h.app.coc.10086.cn/activity/transferXcx/index.html"
MIGU_LORD_TASK = "oNWgJcMGaJp4-BAbCj7F0"
MIGU_LORD_LAUNCH = {"channel": "40257751680", "touchpoint": "BSZT2026000036",
                    "mc": "GD_ZYZT", "sc": "GD_BSZT_0002"}
DIY_NO_PRIZE = ("NOT_WON", "NO_WON")
H5_DESTINATIONS = {
    "wx.10086.cn": BROWSE_PAGE_PREFIXES + ("/hlwyxhdhub/act-wedrecharge/",),
    "h.app.coc.10086.cn": ("/activity/transferXcx/index.html", "/activity/transit/transferDownload.html",
                            "/cmcc-app/authorization/authorization.html",
                            "/cmcc-app/setMealSurplus/setMealSurplusNew.html",
                            "/cmcc-app/personalBill/phoneBillsNew.html"),
    "dev.coc.10086.cn": ("/coc/web6/ageFeedbackV2/",),
    "jjlordmt.srv.jj.cn": ("/cmcc-mahjong-release/index.html",),
    "gongyi.coc.10086.cn": ("/charity/open-frontend/wap/index.html",),
    "qqt.cmicrwx.cn": ("/2016tyjf/xhmqqthy/new/ssoTokenLogin.action",),
    "v.cmcc-cs.cn": ("/cmlive/live/feed",),
    "plus.migu.cn": ("/c/",),
}


def decode_diy_config(raw):
    if not isinstance(raw, str):
        raise ActivityError("DIY 活动页面配置格式不正确")
    try:
        try:
            config = json.loads(raw)
        except ValueError:
            config = json.loads(zlib.decompress(base64.b64decode(raw, validate=True)))
    except (ValueError, zlib.error):
        raise ActivityError("DIY 活动页面配置无法解析") from None
    if not isinstance(config, dict) or not isinstance(config.get("pages"), list):
        raise ActivityError("DIY 活动页面列表格式不正确")
    return config


def task_identity(task):
    """The server changes the encrypted taskId when a row becomes DONE."""
    extra = task.get("extendMap")
    logical = extra.get("_id") if isinstance(extra, dict) else None
    return "config:" + identifier(logical) if logical else "task:" + identifier(task.get("taskId"))


def verified_h5_url(target):
    if not isinstance(target, str) or not target or re.search(r"[\x00-\x1f\x7f]", target):
        return None
    if target.startswith("/qwhdhub/"):
        target = BASE + target
    try:
        parsed = urllib.parse.urlsplit(target)
        path = posixpath.normpath(urllib.parse.unquote(parsed.path))
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.netloc not in H5_DESTINATIONS):
            return None
        if not any(path == prefix.rstrip("/") or path.startswith(prefix if prefix.endswith("/") else prefix + "/")
                   for prefix in H5_DESTINATIONS[parsed.netloc]):
            return None
        return target
    except ValueError:
        return None


def browse_target(task):
    target = task.get("url") or task.get("jumpUrl")
    if not isinstance(target, str):
        return None
    parsed = urllib.parse.urlsplit(target)
    if parsed.path.startswith("/qwhdhub/diyTask/startBrowse/"):
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=80)
        targets = [value for key, value in pairs if key == "targetUrl"]
        return verified_h5_url(targets[0]) if len(targets) == 1 else None
    return verified_h5_url(target)


def now_cn():
    return datetime.datetime.now(CN_TZ)


def signed(client, task_id):
    method, query, _, key = SIGNS[task_id]
    value = client.data(query, method=method).get(key)
    if value in (True, 1, "1"):
        return True
    if value in (False, 0, "0"):
        return False
    raise ActivityError("活动每日签到状态缺失或格式不正确")


def lottery_window(task_id):
    now = now_cn()
    return ((now.isoweekday() == 6 and now.hour >= 12) if task_id == "game_center"
            else now.isoweekday() == 7)


def balance(client, task_id):
    data = client.data("/qwhdhub/diyLottery/period/remain/" + COMPONENTS[task_id])
    if task_id == "game_center":
        return number(data.get("remainGameVal"), "游戏币余额"), number(data.get("remain"), "剩余抽奖次数"), 10
    return number(data.get("remain"), "剩余抽奖次数"), None, 1


def task_list(client, component):
    rows = client.call("/qwhdhub/diyTask/list/" + component, method="GET").get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("DIY 任务列表格式不正确")
    ids = [identifier(row.get("taskId")) for row in rows if row.get("taskId") not in (None, "")]
    if len(ids) != len(set(ids)):
        raise ActivityError("DIY 任务 ID 重复")
    return rows


def script_task_url(task):
    """Accept the official startBrowse and cToken timer task flows."""
    context = author_task_context(task)
    if context is not None:
        return context[0]
    if (not isinstance(task, dict) or task.get("type") not in SUPPORTED_TASK_TYPES
            or str(task.get("taskStage")) not in DONE_STAGES | {"UNDO", "WAIT_RECEIVE"}):
        return None
    try:
        identifier(task.get("taskId"))
        target = task.get("url") or task.get("jumpUrl")
        if not isinstance(target, str) or not target:
            return None
        if target.startswith("/qwhdhub/"):
            target = BASE + target
        parsed = urllib.parse.urlsplit(target)
        path = posixpath.normpath(urllib.parse.unquote(parsed.path))
        if task.get("type") == "inapp_cdt":
            param = task.get("param")
            if (not diy_done(task) and (not isinstance(param, str) or not param.startswith("QWHD_")
                                      or len(param) > 2048 or re.search(r"[\x00-\x1f\x7f]", param))):
                return None
            verified = verified_h5_url(target)
            if needs_native_authorization(task):
                values = urllib.parse.parse_qs(parsed.query)
                redirect = values.get("redirectUri", [])
                if (parsed.netloc != "h.app.coc.10086.cn"
                        or parsed.path != "/cmcc-app/authorization/authorization.html"
                        or values.get("channelId") != [GAME_CHANNEL]
                        or len(redirect) != 1 or redirect[0].split("#", 1)[0] != GAME_REDIRECT):
                    return None
            return verified
        if path.startswith("/qwhdhub/diyTask/startBrowse/"):
            if (parsed.scheme != "https" or parsed.netloc != "wx.10086.cn"
                    or parsed.username or parsed.password
                    or path != "/qwhdhub/diyTask/startBrowse/" + identifier(task.get("_liveTaskId") or task["taskId"])):
                return None
            return target if browse_target(task) else None
        if (parsed.scheme != "https" or parsed.netloc != "wx.10086.cn"
                or parsed.username or parsed.password or not path.startswith(BROWSE_PAGE_PREFIXES)):
            return None
        if path.startswith(("/qwhdhub/api/", "/qwhdhub/diyTask/", "/qwhdhub/diyLottery/",
                            "/qwhdhub/diyActivity/")) or path == "/qwhdhub/assess/redeem":
            return None
        keys = {key.lower() for key, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)}
        if keys & {"targeturl", "redirecturi", "redirect_uri", "jttoken", "qwhd_ydrz"}:
            return None
        return target
    except (ActivityError, ValueError):
        return None


def needs_native_authorization(task):
    """This known game route uses the official channel JWT exchange."""
    extra = task.get("extendMap") if isinstance(task, dict) else None
    return (isinstance(extra, dict) and extra.get("_id") == NATIVE_AUTH_TASK
            and task.get("type") == "inapp_cdt" and task.get("name") == "浏览精选小游戏")


def is_guandan_business_task(task):
    extra = task.get("extendMap") if isinstance(task, dict) else None
    return (isinstance(extra, dict) and extra.get("_id") == MIGU_GUANDAN_TASK
            and task.get("type") == "business" and task.get("name") == "咪咕掼蛋")


def is_lord_business_task(task):
    extra = task.get("extendMap") if isinstance(task, dict) else None
    return (isinstance(extra, dict) and extra.get("_id") == MIGU_LORD_TASK
            and task.get("type") == "business" and task.get("name") == "咪咕斗地主")


def _migu_task_context(task, name, game_name, launch):
    """Validate the exact live task wrapper before passing its genuine token."""
    from .mini_app import GUANDAN_APP_ID
    target = task.get("url") or task.get("jumpUrl")
    param = task.get("param")
    if (not isinstance(target, str) or len(target) > 131072
            or re.search(r"[\x00-\x1f\x7f]", target)
            or not isinstance(param, str) or not re.fullmatch(r"QWHD_[0-9a-fA-F]{128}", param)
            or task.get("launchSign") != "normal"
            or not isinstance(task.get("description"), str)
            or "完成1次" + game_name + "对局" not in task["description"]
            or re.search(r"比赛|话费赛", task["description"])):
        raise ActivityError(name + "尚未取得真实普通任务启动参数")
    try:
        parsed = urllib.parse.urlsplit(target)
        live_id = identifier(task.get("_liveTaskId") or task.get("taskId"))
        if (parsed.username or parsed.password or parsed.fragment
                or parsed.scheme not in ("", "https")
                or parsed.netloc not in ("", "wx.10086.cn")
                or bool(parsed.scheme) != bool(parsed.netloc)
                or parsed.path != "/qwhdhub/diyTask/startBrowse/" + live_id):
            raise ValueError()
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True,
            strict_parsing=True, max_num_fields=20)
        query = dict(pairs)
        if len(query) != len(pairs) or set(query) != {
                "appId", "channel", "jtToken", "mc", "path", "platform", "sc", "targetUrl", "token", "touchpoint"}:
            raise ValueError()
        if (query["targetUrl"] != MIGU_GUANDAN_TARGET or query["platform"] != "cmcc"
                or query["appId"] != GUANDAN_APP_ID or query["path"] != "pages/index/index"
                or query["jtToken"] != param
                # The official wrapper includes token=""; native auth uses this account's AppToken.
                or len(query["token"]) > 32768
                or re.search(r"[\x00-\x1f\x7f]", query["token"])
                or {key: query[key] for key in launch} != launch):
            raise ValueError()
    except (ValueError, KeyError):
        raise ActivityError(name + "的同一任务ID、AppId、jtToken或普通对局渠道未核实") from None
    return {"app_id": GUANDAN_APP_ID, "launch": dict(launch), "jt_token": param}


def guandan_task_context(task):
    """Use the live ordinary-game launch; the cash match has another identity."""
    if not is_guandan_business_task(task):
        raise ActivityError("未核实为游戏中心咪咕掼蛋普通任务")
    return _migu_task_context(task, "咪咕掼蛋", "掼蛋", MIGU_GUANDAN_LAUNCH)


def lord_task_context(task):
    if not is_lord_business_task(task):
        raise ActivityError("未核实为游戏中心咪咕斗地主普通任务")
    return _migu_task_context(task, "咪咕斗地主", "斗地主", MIGU_LORD_LAUNCH)


def native_game_credentials(client, native_context, label):
    native = native_context if isinstance(native_context, dict) else {}
    profile = native.get("profile")
    phone, app_token = native.get("phone"), native.get("app_token")
    if (not isinstance(phone, str) or not re.fullmatch(r"1[3-9]\d{9}", phone)
            or getattr(client, "account_phone", None) != phone
            or not isinstance(app_token, str) or not app_token or re.search(r"[\r\n]", app_token)
            or not isinstance(profile, dict) or not isinstance(profile.get("params"), dict)
            or not profile["params"] or profile["params"].get("tel") not in (None, phone)):
        raise ActivityError(label + "缺少当前同号原生登录及真实设备档案")
    return phone, app_token, profile


def _dry_lord_room_with_mail(game, shortage):
    """Forecast only the single current Gold mail the normal flow would claim."""
    from .guandan_mail import checked_mail_int
    from .lord_round import _lord_wallet, choose_ordinary_lord_room, query_ordinary_lord_rooms

    query = getattr(game, "query_mail_attachments", None)
    if not callable(query):
        raise ActivityError("咪咕斗地主当前免费邮件资格未读取")
    rows = query()
    if (not isinstance(rows, list) or any(not isinstance(row, dict)
            or any(type(row.get(field)) is not bool for field in
                   ("can_claim", "claimed", "gold_only")) for row in rows)):
        raise ActivityError("咪咕斗地主当前免费邮件资格格式未核实")
    candidates = [row for row in rows if row["can_claim"] and not row["claimed"] and row["gold_only"]]
    for row in candidates:
        checked_mail_int(row.get("mail_id"), "ID", 1)

    rooms = query_ordinary_lord_rooms(game)
    wallet = _lord_wallet(game)
    if wallet["gold"] < shortage.minimum_gold and candidates:
        row = min(candidates, key=lambda item: item["mail_id"])
        items = row.get("items")
        if (not isinstance(items, list) or not items
                or any(not isinstance(item, dict) or item.get("id") != 20001 for item in items)):
            raise ActivityError("咪咕斗地主免费邮件金豆附件未核实")
        gold = checked_mail_int(sum(checked_mail_int(item.get("num"), "附件金豆", 1)
                                   for item in items), "附件金豆总量", 1)
        wallet = dict(wallet, gold=checked_mail_int(wallet["gold"] + gold, "领取后金豆", 1))
    return choose_ordinary_lord_room(rooms, wallet)


def dry_game_task_exclusion(client, task, native_context):
    """Read the same game's wallet and room rules without binding or playing."""
    from .guandan import GuandanClient
    from .guandan_round import _ordinary_room, _require_room_balance, _round_guard
    from .lord_round import require_ordinary_lord_room
    lord = is_lord_business_task(task)
    context = lord_task_context(task) if lord else guandan_task_context(task)
    label = "咪咕斗地主" if lord else "咪咕掼蛋"
    phone, app_token, profile = native_game_credentials(client, native_context, label)
    try:
        with GuandanClient(app_token, phone, profile["params"], profile=profile,
                           launch=context["launch"], emit=lambda message: progress(client, message)) as game:
            if game.pending_game:
                return None
            if lord:
                try:
                    require_ordinary_lord_room(game)
                except LordGoldShortage as shortage:
                    _dry_lord_room_with_mail(game, shortage)
            else:
                _round_guard(game)
                _require_room_balance(game, _ordinary_room(game.rooms(), 301))
    except (LordGoldShortage, GuandanRoomUnavailable, GameSessionBusy) as unavailable:
        return str(unavailable)
    except ProtocolError as error:
        raise ActivityError(str(error)) from None
    return None


def complete_guandan_business_task(client, task, attempt, resources, native_context):
    """Bind the actual token, play a server round, and leave DIY credit to DIY."""
    if task.get("taskStage") != "UNDO":
        raise ActivityError("咪咕掼蛋最新状态未确认为UNDO，未登录、绑定或创建对局")
    context = guandan_task_context(task)
    phone, app_token, profile = native_game_credentials(client, native_context, "咪咕掼蛋")
    from .guandan import GuandanClient
    from .guandan_round import play_ordinary_round
    attempt.update(flow="official_migu_guandan_round", game_app_id=context["app_id"],
        game_launch=context["launch"], task_registration_writes=0, task_registration_confirmed=False)
    try:
        game = resources.enter_context(GuandanClient(app_token, phone, profile["params"],
            profile=profile, launch=context["launch"], emit=lambda message: progress(client, message)))
    except ProtocolError as error:
        raise ActivityError(str(error)) from None
    if game.pending_game:
        raise ActivityError("咪咕掼蛋有未关联本任务的既有牌局，未重新绑定或创建新桌")
    attempt["task_registration_writes"] = 1
    game.register_task(context["jt_token"])
    attempt["task_registration_confirmed"] = True
    progress(client, "[步骤] 咪咕掼蛋普通任务已绑定；执行官方301真实对局")
    played = play_ordinary_round(game)
    result = played.get("result") if isinstance(played, dict) else None
    if (not isinstance(played, dict) or played.get("room_id") != 301
            or played.get("resumed") is not False or played.get("round_completed") is not True
            or played.get("exit_confirmed") is not True or not isinstance(result, dict)
            or result.get("current_user_confirmed") is not True
            or not isinstance(result.get("current_player"), dict)):
        raise ActivityError("咪咕掼蛋普通对局尚未确认当前用户真实结算及离桌")
    player = result["current_player"]
    attempt.update(round_completed=True, exit_confirmed=True, game_room_id=301,
        accepted_card_plays=played.get("accepted_card_plays"), accepted_passes=played.get("accepted_passes"),
        current_user_confirmed=True, game_coin_delta=player.get("coin_delta"), runaway=player.get("runaway"))
    progress(client, "[复查] 咪咕掼蛋真实对局与离桌已确认；回查DIY任务和实际游戏币")


def complete_lord_business_task(client, task, attempt, resources, native_context):
    """Check the actual affordable room before binding and playing the task."""
    if task.get("taskStage") != "UNDO":
        raise ActivityError("咪咕斗地主最新状态未确认为UNDO，未登录、绑定或创建对局")
    context = lord_task_context(task)
    phone, app_token, profile = native_game_credentials(client, native_context, "咪咕斗地主")
    from .guandan import GuandanClient
    from .lord_round import LordGoldShortage, play_ordinary_lord_round, require_ordinary_lord_room
    attempt.update(flow="official_migu_lord_round", game_app_id=context["app_id"],
        game_launch=context["launch"], task_registration_writes=0, task_registration_confirmed=False)
    try:
        game = resources.enter_context(GuandanClient(app_token, phone, profile["params"],
            profile=profile, launch=context["launch"], emit=lambda message: progress(client, message)))
    except ProtocolError as error:
        raise ActivityError(str(error)) from None
    if game.pending_game:
        raise ActivityError("咪咕斗地主有未处理的既有牌局，未重新绑定或创建新桌")
    try:
        room = require_ordinary_lord_room(game)
    except LordGoldShortage as shortage:
        mail_claim = getattr(game, "claim_current_mail_gold", None)
        if not callable(mail_claim):
            raise
        attempt["resource_flow"] = "official_free_mail_gold"
        reward = mail_claim(minimum_gold=shortage.minimum_gold)
        attempt["mail_gold_reward_confirmed"] = bool(isinstance(reward, dict)
                                                      and reward.get("status") == "confirmed")
        if any(getattr(game, field, False) for field in
               ("mail_gold_unconfirmed", "free_grants_unconfirmed", "cumulative_sign_unconfirmed")):
            raise ActivityError("咪咕斗地主奖励写入待复查，未绑定任务或创建对局")
        room = require_ordinary_lord_room(game)
    attempt.update(game_room_id=room["id"], minimum_gold=room["min_gold"], room_eligibility_confirmed=True)
    attempt["task_registration_writes"] = 1
    game.register_task(context["jt_token"])
    attempt["task_registration_confirmed"] = True
    progress(client, "[步骤] 咪咕斗地主普通任务已绑定；执行官方房间 %s 真实对局" % room["id"])
    played = play_ordinary_lord_round(game, room=room)
    if (not isinstance(played, dict) or played.get("room_id") != room["id"]
            or played.get("round_completed") is not True or played.get("exit_confirmed") is not True
            or played.get("current_user_confirmed") is not True or played.get("wallet_verified") is not True
            or played.get("actual_dealt_card_count") != 17 or not isinstance(played.get("current_player"), dict)):
        raise ActivityError("咪咕斗地主普通对局尚未确认当前用户真实发牌、结算、钱包及离桌")
    attempt.update(round_completed=True, exit_confirmed=True, current_user_confirmed=True,
        actual_dealt_card_count=played["actual_dealt_card_count"],
        server_card_plays=played.get("server_card_plays"), server_passes=played.get("server_passes"),
        trustee_confirmed=played.get("trustee_confirmed"), wallet_verified=True,
        game_coin_delta=played["current_player"].get("coin_delta"))
    progress(client, "[复查] 咪咕斗地主真实对局、钱包与离桌已确认；回查DIY任务和实际游戏币")


def task_exclusion_reason(task, component=None, native_context=None):
    """Omit tasks without an executable flow or currently required resources."""
    runtime_reason = task.get("_script_excluded_reason")
    if runtime_reason and not diy_done(task) and task.get("taskStage") != "WAIT_RECEIVE":
        return runtime_reason
    name = str(task.get("name") or task.get("taskName") or "")
    kind = str(task.get("type") or "").lower()
    if kind in ("invite", "invitation") or re.search(r"邀请|邀好友|邀朋友", name):
        return "邀请任务"
    if kind.startswith("share") or re.search(r"分享.{0,4}(好友|朋友)", name):
        return "需要向外部联系人分享"
    if kind in ("recharge", "topup") or ("充值" in name and not (
            kind in SUPPORTED_TASK_TYPES and re.match(r"浏览|查看|了解|体验", name))):
        return "充值任务"
    if re.search(r"验证码|短信验证", name):
        return "需要验证码的任务"
    extra = task.get("extendMap")
    logical = extra.get("_id") if isinstance(extra, dict) else None
    external_dependencies = {
        "98E8GI0-Ujvjz9iiSGHo": ("登录王者云游戏领奖", "需要 QQ/微信等外部账号登录后完成翻牌"),
        "RvJ1UMJN_yyy-BAbCBjK0": ("掼蛋话费赛", "该比赛任务依赖未接通的外部比赛业务和门票"),
        "FqTmby2RB0Qr-BAbC43R0": ("兑换商城", "需要实际商城兑换订单"),
        "wA9PDw0-lbOBvlEqWSRd": ("追剧圈", "需要尚未接通的外部小程序身份和观看完成回传"),
    }
    dependency = external_dependencies.get(logical)
    if dependency is not None and name == dependency[0]:
        return dependency[1]
    if diy_done(task) or task.get("taskStage") == "WAIT_RECEIVE":
        return None
    # Unknown/missing states are a protocol failure, not an unavailable task.
    if task.get("taskStage") != "UNDO":
        return None
    native_game = is_guandan_business_task(task) or is_lord_business_task(task)
    if native_game and component is not None and component != COMPONENTS["game_center"]:
        return "当前活动没有接通此游戏任务的执行流程"
    if native_context is not None and (native_game or needs_native_authorization(task)):
        profile = native_context.get("profile") if isinstance(native_context, dict) else None
        if (not isinstance(native_context, dict) or not native_context.get("app_token")
                or not native_context.get("phone") or not isinstance(profile, dict)
                or not isinstance(profile.get("params"), dict) or not profile["params"]):
            return "当前账号缺少此任务所需的原生会话或设备档案"
    if native_game or is_author_task(task):
        return None
    if script_task_url(task) is None:
        return "当前任务没有已接通的执行 API"
    return None


def script_tasks(rows, component=None, native_context=None):
    """Keep executable and claimable rows; retain invalid states for diagnosis."""
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("DIY 内部任务列表格式不正确")
    return [task for task in rows if task_exclusion_reason(task, component, native_context) is None]


def prepare_task_scope(client, rows, component, native_context, dry_run=False):
    """Read current eligibility in dry mode; never mutate the service's rows."""
    if not dry_run:
        return rows
    scoped = [dict(task) for task in rows]
    for task in scoped:
        if (task.get("taskStage") != "UNDO"
                or task_exclusion_reason(task, component, native_context) is not None):
            continue
        reason = None
        if is_author_task(task):
            reason = dry_author_task_exclusion(client, task)
        elif (component == COMPONENTS["game_center"]
              and (is_guandan_business_task(task) or is_lord_business_task(task))):
            reason = dry_game_task_exclusion(client, task, native_context)
        if reason:
            task["_script_excluded_reason"] = reason
    return scoped


def current_script_tasks(before, rows):
    """Reconcile all eligible tasks when completed rows change encrypted IDs."""
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActivityError("DIY 任务复查列表格式不正确")
    latest = {}
    supported_ids = {task_identity(task) for task in before}
    for row in rows:
        if task_exclusion_reason(row) is not None:
            continue
        key = task_identity(row)
        if key not in supported_ids:
            continue
        if key in latest:
            raise ActivityError("DIY 任务复查 ID 重复")
        latest[key] = row
    result = []
    for task in before:
        current = latest.get(task_identity(task))
        if (current is not None and current.get("type") == task.get("type")
                and current.get("name", current.get("taskName")) == task.get("name", task.get("taskName"))):
            current = dict(current)
            current["_liveTaskId"] = current["taskId"]
            current["taskId"] = task["taskId"]
            result.append(current)
        else:
            result.append({**task, "_recheck_missing": True})
    return result


def game_channel_jwt(client, native_context):
    if (not isinstance(native_context, dict) or not native_context.get("app_token")
            or not native_context.get("phone") or not isinstance(native_context.get("profile"), dict)):
        raise ActivityError("小游戏精选需要当前账号的原生登录会话和设备档案")
    try:
        with H5ChannelClient(native_context["app_token"], native_context["phone"],
                             native_context["profile"], emit=client.progress) as channel:
            return channel.session_jwt(allow_authorization=True)
    except ProtocolError as error:
        raise ActivityError(str(error)) from None


def open_game_channel_api(client, jwt):
    """Use the same two API calls as the authenticated game portal H5."""
    if not isinstance(jwt, str) or not jwt or re.search(r"[\s\x00-\x1f\x7f]", jwt):
        raise ActivityError("小游戏精选 API 缺少有效的渠道 JWT")
    origin = "https://mygames.gpcard.cn"
    headers = {"User-Agent": client.headers["User-Agent"], "Accept": "application/json",
               "Referer": GAME_REDIRECT}

    def get(path, payload, label):
        try:
            response = request(client.session, "GET", origin + path, params=payload,
                               headers=headers, stage=label, emit=client.progress,
                               read_only=True, timeout=20, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("小游戏精选API请求未成功（HTTP %s）" % response.status_code)
        try:
            value = response.json()
        except Exception:
            raise ActivityError("小游戏精选API未返回可核验数据") from None
        if not isinstance(value, dict):
            raise ActivityError("小游戏精选API响应格式不正确")
        return value

    login = get("/mygames/api/user/login", {"jwt": jwt}, "登录小游戏精选API")
    data = login.get("data")
    user_id = data.get("userId") if isinstance(data, dict) else None
    if str(login.get("code")) != "200" or not isinstance(user_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", user_id):
        raise ActivityError("小游戏精选API尚未确认真实登录用户")
    portal = get("/mygames/api/portal/modpage", {"userId": user_id}, "查询小游戏精选列表API")
    games = portal.get("allGames")
    if not isinstance(games, list) or not games or any(not isinstance(row, dict) for row in games):
        raise ActivityError("小游戏精选API尚未返回有效游戏列表")
    return {"authenticated": True, "portal_game_count": len(games), "api_only": True}


def browse_seconds(client, task):
    for key in ("scanTime", "waitTime", "browseSeconds"):
        if task.get(key) is not None:
            seconds = number(task[key], "任务停留时长")
            break
    else:
        referer = urllib.parse.urlsplit(client.headers.get("Referer", ""))
        match = re.fullmatch(r"/qwhdhub/diy-client/(\d+)", referer.path)
        if referer.netloc != "wx.10086.cn" or not match:
            raise ActivityError("浏览任务缺少对应的官方页面时长配置")
        activity = match.group(1)
        cache = getattr(client, "_diy_browse_config", {})
        if activity not in cache:
            data = client.data("/qwhdhub/diyActivity/info/" + activity, method="GET")
            config = decode_diy_config(data.get("activityPageConfigJson"))
            definitions, pending = [], []
            for page in config["pages"]:
                if not isinstance(page, dict) or not isinstance(page.get("elements"), list):
                    raise ActivityError("DIY 活动页面元素格式不正确")
                pending.extend(page["elements"])
            while pending:
                element = pending.pop()
                if not isinstance(element, dict) or not isinstance(element.get("children", []), list):
                    raise ActivityError("DIY 活动页面元素格式不正确")
                pending.extend(element.get("children", []))
                props = element.get("pluginProps") or {}
                if element.get("componentName") == "taskGroup" and isinstance(props, dict):
                    definitions.extend(props.get("taskList") or [])
            cache[activity] = definitions
            client._diy_browse_config = cache
        matches = [row for row in cache[activity] if isinstance(row, dict)
                   and row.get("type") == task.get("type")
                   and row.get("name") == (task.get("name") or task.get("taskName"))]
        if len(matches) != 1:
            raise ActivityError("浏览任务未唯一匹配官方页面时长配置")
        seconds = number(matches[0].get("browseSeconds"), "官方浏览时长")
    if not seconds.is_integer() or not 0 <= seconds <= 300:
        raise ActivityError("浏览任务停留时长不是有效的整秒数")
    return seconds


def advance_tasks(client, component, before, fetch=None, native_context=None):
    """Run the official navigation/timer flow once, then reconcile stable IDs."""
    with ExitStack() as resources:
        return _advance_tasks(client, component, before, fetch, resources, native_context)


def register_browse_api(client, url):
    """Call the official startBrowse route once without following its redirect."""
    target = urllib.parse.urlsplit(url)
    if (target.scheme != "https" or target.netloc != "wx.10086.cn"
            or not target.path.startswith("/qwhdhub/diyTask/startBrowse/")
            or target.username or target.password):
        raise ActivityError("DIY浏览登记API地址未核实")
    try:
        response = request(client.session, "GET", url, stage="登记DIY浏览任务API",
                           emit=client.progress, read_only=False, business_write=True,
                           headers=client.headers, timeout=20, allow_redirects=False)
    except NetworkFailure as failure:
        raise ActivityNetworkError(failure) from None
    if response.status_code not in (200, 301, 302, 303, 307, 308):
        raise ActivityError("DIY浏览登记API未成功（HTTP %s）" % response.status_code)
    return {"http_status": response.status_code, "api_registration": True}


def _advance_tasks(client, component, before, fetch, resources, native_context):
    fetch = fetch or (lambda: task_list(client, component))
    before = script_tasks(before, component, native_context)
    latest, earned = before, 0
    attempts = getattr(client, "_diy_task_attempts", [])
    client._diy_task_attempts = attempts
    flow_failures, flow_skips, flow_exclusions = set(), {}, {}
    for index, task in enumerate(before, 1):
        if task.get("taskStage") not in ("UNDO", "WAIT_RECEIVE"):
            continue
        tid = identifier(task.get("taskId"))
        latest = current_script_tasks(before, fetch())
        current = next((row for row in latest if str(row.get("taskId")) == tid), None)
        if any(str(row.get("taskId")) == tid and diy_done(row) for row in latest):
            continue
        if current is None or current.get("_recheck_missing"):
            progress(client, "[待完成] 任务 %s 未在最新列表中核实，停止提交" % tid)
            continue
        if current.get("taskStage") not in ("UNDO", "WAIT_RECEIVE"):
            progress(client, "[待完成] 任务 %s 最新状态未核实为可执行状态，仅保留只读复查" % tid)
            continue
        task = current
        pause("核验下一项拓展任务", emit=client.progress)
        progress(client, "[任务 %s/%s] %s：开始核验" % (
            index, len(before), task.get("taskName") or task.get("name") or tid))
        target = script_task_url(task)
        result = None
        error = None
        attempt = {"task_id": task["taskId"], "logical_id": task_identity(task),
                   "name": task.get("name") or task.get("taskName"), "type": task.get("type"),
                   "before_stage": task.get("taskStage"), "completion_writes": 0}
        attempts.append(attempt)
        try:
            live_id = identifier(task.get("_liveTaskId") or tid)
            if task.get("taskStage") == "WAIT_RECEIVE":
                pause("领取拓展任务奖励", emit=client.progress)
                attempt["flow"] = "official_receive"
                attempt["completion_writes"] += 1
                result = client.call("/qwhdhub/diyTask/receive", {"taskId": live_id}, method="POST")
            elif is_author_task(task):
                attempt["flow"] = "official_author_api"
                complete_author_task(client, task, attempt)
            elif component == COMPONENTS["game_center"] and (is_guandan_business_task(task) or is_lord_business_task(task)):
                # Release the same-account game lock before the next task
                # creates its own authenticated game connection.
                with ExitStack() as game_resources:
                    if is_guandan_business_task(task):
                        complete_guandan_business_task(client, task, attempt, game_resources, native_context)
                    else:
                        complete_lord_business_task(client, task, attempt, game_resources, native_context)
                refreshed = current_script_tasks(before, fetch())
                reward_task = next((row for row in refreshed if str(row.get("taskId")) == tid), None)
                attempt["diy_post_round_reads"] = 1
                for recheck in range(3):
                    if (reward_task is None or reward_task.get("_recheck_missing")
                            or diy_done(reward_task) or reward_task.get("taskStage") != "UNDO"):
                        break
                    progress(client, "[复查] %sDIY业务尚未确认，等待后只读复查（%s/3），不重打或重绑" % (task["name"], recheck + 1))
                    time.sleep(2)
                    refreshed = current_script_tasks(before, fetch())
                    reward_task = next((row for row in refreshed if str(row.get("taskId")) == tid), None)
                    attempt["diy_post_round_reads"] += 1
                if (reward_task is not None and not reward_task.get("_recheck_missing")
                        and reward_task.get("taskStage") == "WAIT_RECEIVE"):
                    pause("领取实际对局任务奖励", emit=client.progress)
                    attempt["official_reward_receive_writes"] = 1
                    attempt["completion_writes"] += 1
                    result = client.call("/qwhdhub/diyTask/receive", {
                        "taskId": identifier(reward_task.get("_liveTaskId") or reward_task["taskId"])}, method="POST")
            else:
                if target is None:
                    attempt["flow"] = "protocol_unverified"
                    raise ActivityError("该内部任务的实际执行协议尚未接入：" +
                                        str(task.get("name") or task.get("taskName") or task.get("type") or tid))
                wrapped = urllib.parse.urlsplit(target).path.startswith("/qwhdhub/diyTask/startBrowse/")
                if task.get("type") == "inapp_cdt":
                    attempt["flow"] = "official_ctoken_timer"
                    client.headers["login-check"] = "1"
                    info = client.data(OPEN_TASK_INFO, {"jtToken": task["param"]}, method="POST")
                    token = info.get("cToken")
                    seconds = number(info.get("scanTime"), "官方 App 内停留时长")
                    if (str(info.get("status")) != "1" or not isinstance(token, str) or not token
                            or len(token) > 32768 or re.search(r"[\x00-\x1f\x7f]", token)
                            or not seconds.is_integer() or not 0 <= seconds <= 300):
                        raise ActivityError("App 内浏览的一次性凭证或停留状态未核实")
                    attempt.update(scan_time=seconds, task_info_status=info.get("status"))
                    if needs_native_authorization(task):
                        jwt = game_channel_jwt(client, native_context)
                        attempt["game_portal"] = open_game_channel_api(client, jwt)
                        attempt["flow"] = "official_game_channel_api_timer"
                        attempt["native_channel_authenticated"] = True
                    if seconds:
                        progress(client, "[等待] 任务 API 规定停留 %g 秒" % seconds)
                        browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
                    attempt["api_timer_seconds"] = seconds
                    attempt["completion_writes"] += 1
                    result = client.call(OPEN_TASK_FINISH, {"cToken": token}, method="POST")
                elif wrapped:
                    seconds = browse_seconds(client, task)
                    launch = task.get("launchSign") == "launch"
                    attempt["flow"] = "official_finishBrowse_api"
                    if not launch:
                        attempt["registration"] = register_browse_api(client, target)
                    if seconds:
                        progress(client, "[等待] 浏览 API 规定停留 %g 秒" % seconds)
                        browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
                    refreshed = current_script_tasks(before, fetch())
                    checked = next((row for row in refreshed if str(row.get("taskId")) == tid), None)
                    if checked is not None and not checked.get("_recheck_missing") and diy_done(checked):
                        latest = refreshed
                    elif checked is not None and not checked.get("_recheck_missing") and checked.get("taskStage") == "UNDO":
                        attempt["completion_writes"] += 1
                        checked_id = identifier(checked.get("_liveTaskId") or live_id)
                        result = client.call("/qwhdhub/diyTask/finishBrowse/" + checked_id, method="GET")
                    else:
                        raise ActivityError("浏览登记后任务状态已变化，未提交过期任务完成")
                else:
                    attempt["flow"] = "official_finishBrowse"
                    client.visit(target)
                    seconds = browse_seconds(client, task)
                    if seconds:
                        progress(client, "[等待] 任务 %s，%g 秒" % (tid, seconds))
                        browse_wait(seconds, emit=client.progress, sleeper=time.sleep)
                    attempt["completion_writes"] += 1
                    result = client.call("/qwhdhub/diyTask/finishBrowse/" + live_id, method="GET")
        except GameSessionBusy as problem:
            error = problem
            attempt.update(skipped=True, error_type=type(problem).__name__, error=str(problem))
            flow_skips[task_identity(task)] = str(problem)
            progress(client, "[跳过] %s：%s" % (attempt["name"] or tid, problem))
        except (LordGoldShortage, GuandanRoomUnavailable) as problem:
            error = problem
            attempt.update(excluded=True, error_type=type(problem).__name__, error=str(problem))
            flow_exclusions[task_identity(task)] = str(problem)
        except ActivityError as problem:
            error = problem
            attempt.update(error_type=type(problem).__name__, error=str(problem))
            progress(client, "[复查] 任务 %s 执行结果待确认，查询状态，未重复提交" % tid)
        latest = current_script_tasks(before, fetch())
        current = next((row for row in latest if str(row.get("taskId")) == tid), None)
        attempt["after_stage"] = current.get("taskStage") if current else None
        unavailable_reason = attempt.get("excluded_reason")
        if isinstance(error, (GameSessionBusy, LordGoldShortage, GuandanRoomUnavailable)) or unavailable_reason:
            # Another run owns this game step; its completion is not our write.
            if current is not None and not current.get("_recheck_missing") and current.get("taskStage") == "UNDO":
                reason = unavailable_reason or str(error)
                current["_script_excluded_reason"] = reason
                flow_exclusions[task_identity(current)] = reason
        elif current is not None and diy_done(current):
            progress(client, "[确认] 任务 %s 已完成" % tid)
            if error is not None and not isinstance(error, ActivityNetworkError):
                current["_script_flow_failed"] = True
                flow_failures.add(task_identity(current))
                progress(client, "[详情] 服务端已完成；API执行异常：%s" % error)
            data = result.get("data") if isinstance(result, dict) else None
            if isinstance(data, dict) and data.get("awardNum") is not None:
                earned += number(data["awardNum"], "任务实际到账奖励")
        else:
            progress(client, "[待完成] 任务 %s：%s" % (tid, error or "服务端尚未确认完成"))
        if isinstance(result, dict):
            attempt["response_code"] = result.get("code")
    for row in latest:
        if task_identity(row) in flow_failures:
            row["_script_flow_failed"] = True
        if task_identity(row) in flow_skips:
            row["_script_skipped"] = True
            row["skip_reason"] = flow_skips[task_identity(row)]
        if (task_identity(row) in flow_exclusions and not row.get("_recheck_missing")
                and row.get("taskStage") == "UNDO"):
            row["_script_excluded_reason"] = flow_exclusions[task_identity(row)]
    return latest, earned


def complete_diy_tasks(client, task_id, native_context=None):
    before = script_tasks(task_list(client, COMPONENTS[task_id]))
    latest, earned = advance_tasks(client, COMPONENTS[task_id], before, native_context=native_context)
    return completed_delta(before, latest, diy_done), earned


@paced('拓展活动任务', kind='task')
def run_diy(client, task_id, dry_run=False, auto_tasks=False, app_token=None, phone=None, profile=None):
    if task_id not in ENTRIES:
        raise ActivityError("未支持的 DIY 活动")
    initial_wallet = None
    if task_id != "game_day":
        initial_wallet, initial_limit, cost = balance(client, task_id)
    lines, sign_row, sign_added = [], None, 0
    if task_id in SIGNS:
        done = signed(client, task_id)
        if not done and not dry_run:
            method, _, action, _ = SIGNS[task_id]
            uncertainty = None
            try:
                client.call(action, method=method)
            except ActivityNetworkError as error:
                uncertainty = error
                progress(client, "[复查] 每日签到响应中断，查询今日状态，未重复签到")
            if not signed(client, task_id):
                if uncertainty:
                    raise uncertainty
                raise ActivityError("每日签到后未查到已签状态，停止后续操作")
            done, sign_added = True, 1
            lines.append("每日签到成功并已复查")
        else:
            lines.append("每日已签到" if done else "每日尚未签到")
        sign_row = {"taskId": "daily-sign-" + task_id, "taskStage": "DONE" if done else "UNDO"}
    native_context = {"app_token": app_token, "phone": phone, "profile": profile}
    raw_tasks = task_list(client, COMPONENTS[task_id])
    raw_tasks = prepare_task_scope(client, raw_tasks, COMPONENTS[task_id], native_context, dry_run)
    before_tasks = script_tasks(raw_tasks, COMPONENTS[task_id], native_context)
    raw_inventory = [{"taskId": task.get("taskId"), "logical_id": task_identity(task),
                      "name": task.get("name") or task.get("taskName") or "",
                      "type": task.get("type"), "taskStage": task.get("taskStage"),
                      "excluded_reason": task_exclusion_reason(task, COMPONENTS[task_id], native_context)}
                     for task in raw_tasks]
    if task_id == "game_day" and not before_tasks:
        result = TaskSummary(("只读：" if dry_run else "") + "活动查询成功；当前无可执行任务")
        result.task_count, result.completed_count, result.added_count = 0, 0, 0
        result.excluded_count, result.raw_internal_tasks = len(raw_tasks), raw_inventory
        result.excluded_tasks = [task for task in raw_inventory if task["excluded_reason"]]
        return result
    latest, declared_reward = before_tasks, 0
    if auto_tasks and not dry_run:
        latest, declared_reward = advance_tasks(client, COMPONENTS[task_id], before_tasks,
                                               native_context=native_context)
    exclusions = {task_identity(task): task_exclusion_reason(task, COMPONENTS[task_id], native_context)
                  for task in latest}
    for row in raw_inventory:
        if exclusions.get(row["logical_id"]):
            row["excluded_reason"] = exclusions[row["logical_id"]]
    retained = [task for task in latest if not exclusions[task_identity(task)]]
    added = completed_delta(before_tasks, latest, diy_done,
                            visible=lambda task: not task.get("_script_skipped")
                            and not task_exclusion_reason(task, COMPONENTS[task_id], native_context)) + sign_added
    lines.append(tasks_summary(retained + ([sign_row] if sign_row is not None else []), diy_done, added))
    failures = sum(not diy_done(task) or task.get("_script_flow_failed", False)
                   for task in retained if not task.get("_script_skipped")) if auto_tasks and not dry_run else 0
    skipped = [task for task in latest if task.get("_script_skipped")]
    def finish(text):
        result = TaskSummary(text, failed_count=failures)
        rows = retained + ([sign_row] if sign_row is not None else [])
        result.task_count, result.completed_count = len(rows), sum(diy_done(task) for task in rows)
        result.added_count = added
        result.raw_internal_tasks = raw_inventory
        result.excluded_tasks = [task for task in raw_inventory if task["excluded_reason"]]
        result.excluded_count = len(result.excluded_tasks)
        result.internal_tasks = rows
        result.skipped_count, result.skipped_tasks = len(skipped), skipped
        return result
    if task_id == "game_day":
        if declared_reward:
            lines.append("奖励 +%g" % declared_reward)
        return finish(("只读：" if dry_run else "") + "；".join(lines))
    wallet, limit, cost = balance(client, task_id)
    gained = max(0, wallet - initial_wallet)
    label = "游戏币" if task_id == "game_center" else "抽奖机会"
    lines.append("%s +%g；余额 %g" % (label, gained, wallet))
    day = now_cn().date().isoformat()
    prior_draw = draw_record(client, task_id, day) if getattr(client, "account_phone", None) else None
    if prior_draw is not None:
        confirmed = prior_draw.get("state") == "confirmed"
        detail = "今日单次抽奖已执行并确认消耗" if confirmed else "今日抽奖已有执行尝试，结果待核对"
        progress(client, "[详情] " + detail + "，不再提交")
        text = ("只读：" if dry_run else "") + "；".join(lines + [detail, "抽奖 0 次"])
        return finish(text) if confirmed else TaskSummary(text, failed_count=failures + (0 if dry_run else 1))
    if wallet < cost or limit == 0:
        progress(client, "[详情] 本次无足够抽奖机会")
        return finish(("只读：" if dry_run else "") + "；".join(lines + ["抽奖 0 次"]))
    if not lottery_window(task_id):
        progress(client, "[详情] 未到抽奖窗口：周六12点后" if task_id == "game_center" else "[详情] 未到抽奖窗口：周日")
        return finish(("只读：" if dry_run else "") + "；".join(lines + ["抽奖 0 次"]))
    if dry_run:
        progress(client, "[详情] 当前可抽一次，未提交")
        return finish("只读：" + "；".join(lines + ["抽奖 0 次"]))
    pause("活动抽奖前", emit=client.progress)
    wallet, limit, cost = balance(client, task_id)
    if wallet < cost or limit == 0 or not lottery_window(task_id):
        progress(client, "[详情] 等待后无足够抽奖机会或已离开抽奖窗口，本次未抽奖")
        return finish("；".join(lines + ["抽奖 0 次"]))
    day = now_cn().date().isoformat()
    reservation = reserve_draw(client, task_id, day)
    if reservation is None:
        return TaskSummary("；".join(lines + ["今日抽奖已有并发执行尝试，结果待核对", "抽奖 0 次"]),
                           failed_count=failures + 1)
    result = None
    uncertainty = None
    try:
        result = client.call("/qwhdhub/diyLottery/lotterySafely/" + COMPONENTS[task_id],
                             method="GET", allowed_codes=DIY_NO_PRIZE, allowed_statuses=DIY_NO_PRIZE)
    except ActivityNetworkError as error:
        uncertainty = error
        progress(client, "[复查] 抽奖响应中断，查询机会消耗，未重复抽奖")
    if result is not None and (result.get("code") not in ("SUCCESS",) + DIY_NO_PRIZE
            or result.get("status") not in (None, "", "SUCCESS") + DIY_NO_PRIZE):
        raise ActivityError("抽奖返回异常状态，请在 App 核对次数")
    after, after_limit, _ = balance(client, task_id)
    if after > wallet - cost or (limit is not None and after_limit > limit - 1):
        if uncertainty:
            raise uncertainty
        raise ActivityError("抽奖返回后消耗次数尚未确认，请在 App 核对，未重复请求")
    if result is None:
        reservation.confirm("response_lost", before_balance=wallet, after_balance=after,
                            before_limit=limit, after_limit=after_limit)
        progress(client, "[确认] 已消耗一次抽奖机会；响应未返回奖品，需核对中奖记录")
        return finish("；".join(lines + ["抽奖 1 次；奖品待核对"]))
    if result.get("code") in DIY_NO_PRIZE or result.get("status") in DIY_NO_PRIZE:
        reservation.confirm("no_prize", before_balance=wallet, after_balance=after,
                            before_limit=limit, after_limit=after_limit)
        return finish("；".join(lines + ["抽奖 1 次；未中奖"]))
    prizes = result.get("data")
    if not isinstance(prizes, list) or any(not isinstance(prize, dict) for prize in prizes):
        raise ActivityError("抽奖奖品列表格式不正确")
    if not prizes:
        reservation.confirm("no_prize", before_balance=wallet, after_balance=after,
                            before_limit=limit, after_limit=after_limit)
        return finish("；".join(lines + ["抽奖 1 次；未中奖"]))
    messages = []
    for prize in prizes:
        record_prize(prize, messages.append)
    reservation.confirm("prize", before_balance=wallet, after_balance=after,
                        before_limit=limit, after_limit=after_limit)
    for message in messages:
        client.emit(message)
    return finish("；".join(lines + ["单次抽奖中奖 %s 项" % len(prizes)]))
