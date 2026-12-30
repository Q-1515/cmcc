"""Official Migu mini-app login, live inventories and checked normal sign-in."""

import json
import re
import time
import uuid

from .activities import ActivityError, ActivityNetworkError, TaskSummary
from .execution import NetworkFailure, completed_delta, progress_sink, request, tasks_summary
from .game_socket import PhotonSocket, checked_socket_url
from .guandan_lock import NativeGameLock
from .guandan_mail import claim_current_mail_gold, query_mail_attachments
from .mini_app import GUANDAN_APP_ID, MiniAppBridge
from .protocol import UA_NATIVE
from .pacing import paced, pause

ENTRY = ("https://h.app.coc.10086.cn/activity/transferXcx/index.html?platform=cmcc"
         "&appId=8405952527514361&path=pages%2Findex%2Findex")
BASE = "https://gd-api.migufun.com/"
DEFAULT_LAUNCH = {"channel": "GD_GF", "touchpoint": "GDGF2026000001", "mc": "GD_GDGF", "sc": "GD_GDGF_0001"}
APP_LAUNCH = {"channel": "40257751680", "touchpoint": "FSQD2026100030", "mc": "GD_FSQD", "sc": "GD_FSQD_1030"}


class GuandanRoomUnavailable(ActivityError):
    """A verified balance or admission condition prevents starting a new round."""


def integer(value, label, minimum=0):
    if isinstance(value, bool) or not re.fullmatch(r"-?\d+", str(value)) or int(value) < minimum:
        raise ActivityError(label + "格式不正确")
    return int(value)


def parse_sign7(values):
    if not isinstance(values, dict) or values.get("3") != [13, 3]:
        raise ActivityError("掼蛋七日签到响应不匹配")
    state, day = integer(values.get("4"), "掼蛋签到状态"), integer(values.get("6"), "掼蛋签到日期")
    if day > 6:
        raise ActivityError("掼蛋签到日期超出有效范围")
    try:
        data, position = json.loads(values["5"]), 0

        def take():
            nonlocal position
            value = integer(data[position], "掼蛋签到奖励字段")
            position += 1
            return value

        rows = []
        for _ in range(take()):
            item_id, kind, icon, advert = take(), take(), take(), take()
            bonus_count = take()
            bonus = [take() for _ in range(bonus_count)]
            if bonus_count % 2 or kind not in (0, 1, 2) or kind == 0 and not 1 <= item_id <= 7:
                raise ValueError()
            claimed = (state >> (item_id - 1)) & 1 if kind == 0 else (
                (state >> (item_id + 7)) & 1 if kind == 2 else None)
            available = not claimed and item_id <= (day + 1 if kind == 0 else state >> 16)
            rows.append({"id": item_id, "type": kind, "icon": icon, "ad": advert, "bonus": bonus,
                         "claimed": claimed, "can_claim": bool(available) if kind in (0, 2) else False,
                         "current_day": kind == 0 and item_id == day + 1})
        if position != len(data) or not any(row["current_day"] for row in rows):
            raise ValueError()
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋七日签到奖励清单格式不正确") from None
    return {"state": state, "dayweek": day, "today_signed": bool((state >> day) & 1),
            "total_signed": state >> 16, "mode": values.get("7"), "items": rows}


def cumulative_sign_items(bonus):
    if not isinstance(bonus, list) or not bonus or len(bonus) % 2 or len(bonus) > 100:
        raise ActivityError("掼蛋累计签到实际奖励格式不正确")
    items = [{"id": integer(bonus[index], "掼蛋累计签到奖励道具", 1),
              "num": integer(bonus[index + 1], "掼蛋累计签到奖励数量", 1)}
             for index in range(0, len(bonus), 2)]
    if len({item["id"] for item in items}) != len(items):
        raise ActivityError("掼蛋累计签到奖励包含重复道具")
    return items


def parse_cumulative_sign_award(values, cumulative_id):
    """NotifyArea.s7_Tatal uses fields code4/days5/state6/bonus7."""
    cumulative_id = integer(cumulative_id, "掼蛋累计签到档位 ID", 1)
    if cumulative_id > 7:
        raise ActivityError("掼蛋累计签到档位超出正式七日清单范围")
    if (not isinstance(values, dict) or values.get("2") != 33
            or values.get("3") != [13, 5] or values.get("4") != 0
            or values.get("5") != cumulative_id):
        raise ActivityError("掼蛋累计签到未返回当前档位的普通成功回执")
    state = integer(values.get("6"), "掼蛋累计签到领取状态")
    if not (state >> (cumulative_id + 7)) & 1 or state >> 16 < cumulative_id:
        raise ActivityError("掼蛋累计签到回执未确认当前档位已领取")
    return {"id": cumulative_id, "state": state,
            "items": cumulative_sign_items(values.get("7"))}


def parse_matches(values):
    """MNotify.OpGm.List's official numeric/string arrays, format 0."""
    if (not isinstance(values, dict) or values.get("2") != 19 or values.get("3") != 5
            or values.get("7", 0) != 0):
        raise ActivityError("掼蛋赛事响应或格式版本未核实")
    count = integer(values.get("5"), "掼蛋赛事数量")
    if count == 0:
        return []
    try:
        numbers, strings = json.loads(values["6"])
        features, rows_count = numbers[:2]
        if not isinstance(numbers, list) or not isinstance(strings, list) or rows_count != count:
            raise ValueError()
        index, text_index = 2, 0

        def take():
            nonlocal index
            value = numbers[index]
            index += 1
            return value

        rows = []
        for _ in range(count):
            row = {name: take() for name in ("wait", "end", "num", "score", "rank")}
            block_length = integer(take(), "掼蛋赛事字段长度")
            block_end = index + block_length
            url_fields = take()
            row.update(id=integer(take(), "掼蛋赛事 ID", 1), type=take(), priority=take())
            row["options"] = [take() for _ in range(integer(take(), "掼蛋赛事选项数量"))]
            row["finish_rules"] = [take() for _ in range(integer(take(), "掼蛋赛事结束规则数量"))]
            fees = []
            for _ in range(integer(take(), "掼蛋赛事门票种类")):
                costs = []
                for _ in range(integer(take(), "掼蛋赛事门票阶梯")):
                    threshold = take()
                    items = [{"id": take(), "num": take()} for _ in range(integer(take(), "掼蛋赛事门票道具数量"))]
                    costs.append({"threshold": threshold, "items": items})
                fees.append(costs)
            row["sign_items"] = fees
            take()
            if features > 0:
                row["can_play"] = take()
            if features > 1:
                row.update(tomorrow=take(), decrease=take())
            if features > 2:
                row["warm"] = take()
            if features > 3:
                row["open_position"] = take()
            index = block_end
            # MNotify consumes the key before applying the string block length.
            string_end = text_index + 1 + integer(take(), "掼蛋赛事说明长度")
            names = ("key", "name", "description", "title", "icon", "rule_description",
                     "time_description", "condition_description", "desk_prize")
            row.update({name: strings[text_index + offset] for offset, name in enumerate(names)})
            text_index += len(names) + int(url_fields > 0)
            if url_fields > 1 and len(row["options"]) > 14 and row["options"][14]:
                text_index += 1
            row["rank_prize_definition"] = strings[text_index]
            text_index += 1
            if features > 2:
                row["eligibility_description"], row["warm_description"] = strings[text_index:text_index + 2]
            text_index = string_end
            if index > len(numbers) or text_index > len(strings) or len(row["options"]) < 6:
                raise ValueError()
            rows.append(row)
        if index != len(numbers) or text_index != len(strings):
            raise ValueError()
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋赛事门票或规则清单格式不正确") from None
    return rows


def parse_exchange(values):
    if not isinstance(values, dict) or values.get("3") != [6, 1] or not isinstance(values.get("4"), list):
        raise ActivityError("掼蛋商城库存响应不匹配")
    rows = []
    try:
        for item in values["4"]:
            if not isinstance(item, list) or len(item) < 18 or not isinstance(item[1], str):
                raise ValueError()
            rows.append({"id": integer(item[0], "掼蛋商品 ID", 1), "name": item[1],
                "stock": integer(item[3], "掼蛋商品库存", -1), "cost": integer(item[6], "掼蛋兑换消耗"),
                "currency": integer(item[7], "掼蛋兑换货币"), "type": integer(item[8], "掼蛋商品类型"),
                "category": integer(item[10], "掼蛋商品分类"), "remaining": integer(item[16], "掼蛋兑换次数", -1),
                "red_point": integer(item[17], "掼蛋兑换提醒"), "definition": item[2]})
    except (ValueError, TypeError, IndexError):
        raise ActivityError("掼蛋商城商品清单格式不正确") from None
    return {"current": integer(values.get("5"), "掼蛋今日兑换次数"),
            "maximum": integer(values.get("6"), "掼蛋兑换次数上限"), "items": rows}


def parse_missions(values, kind=0):
    """NotifyMission.Request's real numeric/string arrays, including ad flags."""
    if (not isinstance(values, dict) or values.get("2") != 4 or values.get("3") != 1
            or values.get("4") != kind):
        raise ActivityError("掼蛋任务清单响应不匹配")
    try:
        numbers, strings = json.loads(values["5"])
        if not isinstance(numbers, list) or not isinstance(strings, list) or len(numbers) < 2:
            raise ValueError()
        version, count = numbers[:2]
        integer(version, "掼蛋任务清单版本")
        integer(count, "掼蛋任务数量")
        position, text_position, rows = 2, 0, []

        def take(label):
            nonlocal position
            value = integer(numbers[position], label)
            position += 1
            return value

        for _ in range(count):
            name, desc = strings[text_position:text_position + 2]
            text_position += 2
            if not isinstance(name, str) or not isinstance(desc, str):
                raise ValueError()
            row = {"id": take("掼蛋任务 ID"), "action": take("掼蛋任务类型"),
                   "done": take("掼蛋任务进度"), "aim": take("掼蛋任务目标"),
                   "name": name, "description": desc}
            length = take("掼蛋任务奖励长度")
            if length % 2:
                raise ValueError()
            row["items"] = [{"id": take("掼蛋奖励道具"), "num": take("掼蛋奖励数量")}
                            for _ in range(length // 2)]
            row["state"] = take("掼蛋任务领取状态")
            if row["state"] not in (0, 1):
                raise ValueError()
            row["claimed"] = row["state"] == 1
            row["can_claim"] = not row["claimed"] and row["done"] >= row["aim"]
            rows.append(row)
        for row in rows:
            row["ad"] = take("掼蛋任务广告状态")
        date = ""
        if count and version >= 1:
            date = strings[text_position]
            text_position += 1
            if not isinstance(date, str):
                raise ValueError()
        if position != len(numbers) or text_position != len(strings):
            raise ValueError()
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋任务清单格式不正确") from None
    return {"type": kind, "version": version, "date": date, "items": rows}


def parse_mission_award(values, mission_id, kind=0):
    """NotifyMission.Award accepts ret=1 and the actual claimed mission row."""
    if (not isinstance(values, dict) or values.get("2") != 4 or values.get("3") != 3
            or values.get("4") != kind or values.get("5") != 1 or values.get("7", 0) != 0):
        raise ActivityError("掼蛋任务领奖未返回官方成功回执，未重复提交")
    try:
        numbers = json.loads(values["6"])
        if not isinstance(numbers, list) or len(numbers) < 8 or numbers[1] != 1:
            raise ValueError()
        version = integer(numbers[0], "掼蛋领奖版本")
        identifier, action, done, aim, length = numbers[2:7]
        if identifier != mission_id or length % 2 or not 0 <= length <= 100:
            raise ValueError()
        position = 7
        rewards = [{"id": integer(numbers[index], "掼蛋实际奖励道具", 1),
                    "num": integer(numbers[index + 1], "掼蛋实际奖励数量")}
                   for index in range(position, position + length, 2)]
        position += length
        state = integer(numbers[position], "掼蛋任务领取状态")
        if state != 1 or integer(done, "掼蛋任务进度") < integer(aim, "掼蛋任务目标"):
            raise ValueError()
        return {"type": kind, "version": version, "id": identifier,
                "action": integer(action, "掼蛋任务类型"), "done": done, "aim": aim,
                "state": state, "claimed": True, "items": rewards}
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋任务领奖未确认当前任务和实际奖励") from None


def parse_props(values):
    """UserResp passes arrays 2/3/4/12 to PropData.initProps."""
    ids, durations, counts, expiring = (values.get(key) for key in ("2", "3", "4", "12"))
    if (not all(isinstance(part, list) for part in (ids, durations, counts))
            or len(ids) != len(durations) or len(ids) != len(counts)
            or expiring is not None and (not isinstance(expiring, list) or len(expiring) != len(ids))):
        raise ActivityError("掼蛋当前道具库存未核实")
    rows = [{"id": integer(item_id, "掼蛋道具 ID", 1),
             "duration": integer(durations[index] or 0, "掼蛋道具有效秒数"),
             "num": integer(counts[index], "掼蛋道具数量"),
             "expiring": integer((expiring[index] if expiring else 0) or 0, "掼蛋临期道具数量")}
            for index, item_id in enumerate(ids)]
    if len({row["id"] for row in rows}) != len(rows):
        raise ActivityError("掼蛋当前道具库存包含重复记录")
    return rows


def parse_rooms(values):
    """GdNotify.calcRooms's complete official room and rule arrays."""
    if not isinstance(values, dict) or values.get("2") != 18 or values.get("3") != 4:
        raise ActivityError("掼蛋普通房间响应不匹配")
    try:
        numbers, strings = json.loads(values["7"])
        if not isinstance(numbers, list) or not isinstance(strings, list) or not numbers:
            raise ValueError()
        count = integer(numbers[0], "掼蛋普通房间数量")
        position, rows = 1, []
        for index in range(count):
            order, room_id, kind, length = numbers[position:position + 4]
            position += 4
            length = integer(length, "掼蛋房间规则长度")
            rules = numbers[position:position + length]
            position += length
            if len(rules) != length or not all(type(rule) is int for rule in rules):
                raise ValueError()
            name = strings[index]
            if not isinstance(name, str):
                raise ValueError()
            rows.append({"index": integer(order, "掼蛋房间顺序"), "id": integer(room_id, "掼蛋房间 ID", 1),
                         "type": integer(kind, "掼蛋房间类型"), "name": name, "rules": rules})
        if position != len(numbers) or len(strings) != count:
            raise ValueError()
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋普通房间规则格式不正确") from None
    return rows


def parse_free_grants(values, *, claim=False):
    """ADCore.Rupt: the normal UI sends type 1 and multiplier 0."""
    if (not isinstance(values, dict) or values.get("2") != 33
            or values.get("3") != [26, 22]):
        raise ActivityError("掼蛋免费补助响应不匹配")
    try:
        row = {name: integer(values.get(key), "掼蛋免费补助" + name) for key, name in (
            ("4", "code"), ("5", "type"), ("6", "remaining"), ("7", "total"), ("8", "gold"))}
        row["noad"] = integer(values.get("10", 0) or 0, "掼蛋免费补助广告开关")
        row["extra_flag"] = integer(values.get("11", 0) or 0, "掼蛋额外补助开关")
        row["extra"] = {name: integer(values.get(key), "掼蛋额外补助" + name) for key, name in (
            ("12", "remaining"), ("13", "total"), ("14", "adtype"))} if row["extra_flag"] else None
        row["random_coin_max"] = integer(values.get("17", 0) or 0, "掼蛋随机补助上限")
        if row["remaining"] > row["total"] or row["extra"] and (
                row["extra"]["remaining"] > row["extra"]["total"]
                or row["extra"]["total"] > row["total"]):
            raise ValueError()
        bonus = values.get("9")
        if bonus is None and not claim:
            row["items"] = []
        else:
            if not isinstance(bonus, list) or len(bonus) > 100:
                raise ValueError()
            row["items"] = [{"id": integer(item["itemId"], "掼蛋补助实际道具", 1),
                             "num": integer(item["num"], "掼蛋补助实际数量", 1)} for item in bonus]
        if claim and (row["code"] != 0 or row["type"] != 1 or not row["items"]):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise ActivityError("掼蛋免费补助回执或实际奖励未确认") from None
    return row


def parse_wallet_notification(message):
    """NotifyPipe.Gold, on the socket already bound to the current user."""
    if not isinstance(message, dict):
        return None
    outer = message.get("vals", {})
    if not isinstance(outer, dict):
        return None
    inner = outer.get("6")
    if (message.get("evt") == 75 and outer.get("1") == 45 and isinstance(inner, dict)
            and inner.get("2") == 50 and inner.get("3") == 1):
        values = inner.get("4")
        if not isinstance(values, list) or len(values) < 2:
            raise ActivityError("掼蛋正式钱包通知格式未确认")
        return {"gold": integer(values[0], "掼蛋正式钱包金豆"),
                "gem": integer(values[1], "掼蛋正式钱包钻石"), "source": "official_pipe_gold"}
    return None


class GuandanClient:
    def __init__(self, app_token, phone, params, *, profile=None, launch=None, emit=print, progress=None, session=None,
                 lock_timeout=0):
        self.emit, self.progress = emit, progress_sink(emit, progress)
        self.profile, self.launch = profile or {}, dict(DEFAULT_LAUNCH if launch is None else launch)
        if set(self.launch) != {"channel", "touchpoint", "mc", "sc"} or any(
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_]+", v) for v in self.launch.values()):
            raise ActivityError("掼蛋官方启动渠道参数不完整")
        self.bridge, self.session, self.game, self._lock = None, None, None, None
        self.user, self.state, self.headers = {}, {}, {}
        self.props, self.props_checked_at = None, None
        self.pending_game = False
        self.wallet_revision, self.wallet_source = 0, None
        self.free_grants, self.free_grants_unconfirmed, self.prize_sink = [], False, None
        self.cumulative_signs, self.cumulative_sign_unconfirmed = [], False
        self.mail_gold_rewards, self.mail_gold_unconfirmed = [], False
        try:
            self._lock = NativeGameLock(phone, timeout=lock_timeout, progress=self.progress)
            self.bridge = MiniAppBridge(app_token, phone, params, emit=emit, progress=self.progress, session=session)
            self.session = self.bridge.session
            self.resource = self.bridge.resource(GUANDAN_APP_ID)
            self.headers = {"User-Agent": UA_NATIVE, "Referer": self.resource["entry"],
                            "Origin": "https://gd.migufun.com", "Accept": "application/json"}
            env_result = self._http("common/env", {}, read_only=True, extra_headers={
                "appType": "1", "appVersion": "1.3.0.0", "appChannel": "migufun_w"})
            env = env_result.get("data", {}).get("env")
            if str(env_result.get("code")) != "200" or not isinstance(env, dict) or env.get("api") != BASE:
                raise ActivityError("掼蛋官方游戏环境查询未成功")
            self.version = integer(env.get("server_version"), "掼蛋游戏服务器版本", 1)
            token = self.bridge.ticket(GUANDAN_APP_ID)
            region = self.profile.get("login_region") or {}
            ext = {"appType": 1, "appVersion": "1.2.0.9", "appChannel": "migufun_w", **self.launch,
                   "province": region.get("province_code"), "city": region.get("city_code")}
            login = self._http("api/login", {"ap": 1001, "cc": "migufun_w", "ccu": "", "mode": 3,
                "cat": "ANDT" + token, "cuid": "", "ext": json.dumps(ext, ensure_ascii=False, separators=(",", ":")),
                "v": "1.2.0.9", "vc": 30009})
            user = login.get("data")
            if (str(login.get("code")) != "200" or login.get("success") is not True or not isinstance(user, dict)
                    or not 1 <= integer(user.get("code"), "掼蛋独立登录状态") <= 100):
                raise ActivityError("掼蛋独立登录未成功，未执行游戏或领奖")
            integer(user.get("mid"), "掼蛋当前用户 ID", 1)
            if not isinstance(user.get("cat"), str) or not user["cat"] or any(c in user["cat"] for c in "\r\n"):
                raise ActivityError("掼蛋独立登录未返回真实游戏票据")
            self.user = user
            login_socket = PhotonSocket(self.session, env["login_ip"], headers=self.headers,
                                         access_token=user.get("accessToken", ""), emit=self.progress)
            try:
                login_socket.send(1, [1, user["mid"], 2, user["cat"], 3, "9000", 4, "1", 5, 0,
                                     7, 1, 8, "web", 9, "migufun_w", 10, self.version, 11, "1301", 12, 1, 13, 1])
                routed = login_socket.wait(lambda value: value.get("res") == 1)
                if routed.get("err") != 0:
                    raise ActivityError("掼蛋登录网关未接受当前独立票据")
                remote = routed["vals"]
                address, ports = remote.get("3"), remote.get("4")
                if not isinstance(address, str) or not isinstance(ports, list) or len(ports) < 2:
                    raise ActivityError("掼蛋登录网关未返回真实游戏地址")
                destination = "wss://" + address.replace(":", "", 1) if "/" in address else (
                    "wss://" + address + str(ports[1]))
                checked_socket_url(destination)
            finally:
                login_socket.close()
            self.game = PhotonSocket(self.session, destination, headers=self.headers,
                                      access_token=user.get("accessToken", ""), emit=self.progress)
            self._authenticate_game(remote, region)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        try:
            if self.game is not None:
                self.game.close()
                self.game = None
            self.user.clear()
            self.state.clear()
            self.headers.clear()
            self.props, self.props_checked_at = None, None
            self.pending_game = False
            if self.bridge is not None:
                self.bridge.close()
        finally:
            lock, self._lock = self._lock, None
            if lock is not None:
                lock.close()

    def _http(self, path, body, *, read_only=False, business_write=False, extra_headers=None):
        labels = {"common/env": "查询掼蛋官方服务器", "api/login": "执行掼蛋独立登录",
                  "api/gameCenter/task/token": "注册当前掼蛋任务入口"}
        if path not in labels:
            raise ActivityError("掼蛋接口路径尚未核实")
        try:
            response = request(self.session, "POST", BASE + path, stage=labels[path], emit=self.progress,
                read_only=read_only, business_write=business_write, headers={**self.headers, **(extra_headers or {})},
                json=body, timeout=25, allow_redirects=False)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("掼蛋接口 HTTP %s" % response.status_code)
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, TypeError):
            raise ActivityError("掼蛋接口返回非 JSON，协议可能已变化") from None

    def _authenticate_game(self, remote, region):
        user = self.user
        options = {**self.launch, "province": user.get("provinceId") or region.get("province_code"),
            "city": user.get("city") or region.get("city_code"), "appType": "1", "appVersion": "1.3.0.0",
            "matchId": "", "netId": user.get("netId", 0)}
        values = [1, user["mid"], 2, user.get("u", ""), 3, 2, 4, user["cat"], 5, self.version,
                  6, 0, 7, "migufun_w", 8, "", 9, 0, 12, 1, 13, "1301", 29, 0,
                  30, uuid.uuid4().hex, 38, 1, 39, 1, 40, [1, 1, 0, 1, 1],
                  34, json.dumps(options, ensure_ascii=False, separators=(",", ":"))]
        if user.get("cuid"):
            values.extend([22, user["cuid"]])
        if remote.get("6"):
            values.extend([41, remote["6"]])
        self.progress("[步骤] 核验掼蛋当前游戏用户")
        self.game.send(16, values)
        message = self.game.wait(lambda value: value.get("res") == 16)
        state = message.get("vals", {}).get("1")
        if message.get("err") != 0 or not isinstance(state, dict) or str(state.get("1")) != str(user["mid"]):
            raise ActivityError("掼蛋游戏网关未确认当前账号，未执行对局或领奖")
        self.state = state
        self.wallet_source = "authenticated_user_data"
        self.props = parse_props(message["vals"])
        self.props_checked_at = time.monotonic()
        self.pending_game = bool(message["vals"].get("8") or state.get("84"))
        self.progress("[响应] 掼蛋独立游戏用户已确认")

    def _module(self, operation, values, module, route, *, business_write=False):
        self.game.send(operation, values, business_write=business_write)

        def matches(message):
            outer = message.get("vals", {})
            inner = outer.get("6")
            return (message.get("evt") == 75 and outer.get("1") == module and isinstance(inner, dict)
                    and inner.get("3") == route)

        return self.game.wait(matches, observer=self.observe_wallet)["vals"]["6"]

    def observe_wallet(self, message):
        wallet = parse_wallet_notification(message)
        if wallet is None:
            return False
        if str(self.state.get("1")) != str(self.user.get("mid")) or not self.user.get("mid"):
            raise ActivityError("掼蛋正式钱包未绑定当前已认证用户")
        self.state["4"], self.state["81"] = wallet["gold"], wallet["gem"]
        self.wallet_revision += 1
        self.wallet_source = wallet["source"]
        return True

    def wallet_snapshot(self):
        if (str(self.state.get("1")) != str(self.user.get("mid")) or not self.user.get("mid")
                or self.wallet_source is None):
            raise ActivityError("掼蛋当前用户钱包尚未核验")
        return {"gold": integer(self.state.get("4"), "掼蛋当前金豆"),
                "gem": integer(self.state.get("81"), "掼蛋当前钻石"),
                "revision": self.wallet_revision, "source": self.wallet_source}

    def query_free_grants(self):
        self.progress("[步骤] 查询掼蛋官方免费补助资格")
        row = parse_free_grants(self._module(45, [1, 33, 2, [26, 22], 3, 0, 4, 0], 45, [26, 22]))
        self.state["30"] = row["remaining"]
        return row

    def query_mail_attachments(self, *, observer=None):
        return query_mail_attachments(self, observer=observer)

    @paced('领取掼蛋邮件金豆', kind='action', idle_game=True)
    def claim_current_mail_gold(self, *, minimum_gold=4000):
        return claim_current_mail_gold(self, minimum_gold=minimum_gold)

    def _free_grants_limits(self):
        threshold = integer(self.state.get("58"), "掼蛋服务端免费补助金豆门槛", 1)
        options = self.state.get("90")
        if not isinstance(options, list) or len(options) <= 61:
            raise ActivityError("掼蛋服务端免费补助渠道条件尚未核验")
        return threshold, integer(options[61], "掼蛋免费补助钻石条件")

    @paced('领取掼蛋免费补助', kind='action', idle_game=True)
    def claim_free_grants(self, *, minimum_gold):
        """One verified direct grant; an uncertain write blocks another attempt."""
        minimum_gold = integer(minimum_gold, "掼蛋普通房间最低金豆", 1)
        if self.free_grants_unconfirmed:
            raise ActivityError("掼蛋上次免费补助写入尚未核验；停止执行且未重复领取")
        before = self.wallet_snapshot()
        threshold, gem_limit = self._free_grants_limits()
        remaining = integer(self.state.get("30"), "掼蛋服务端剩余免费补助")
        if self.pending_game or before["gold"] >= minimum_gold:
            raise ActivityError("掼蛋免费补助仅用于当前无牌局且普通房间金豆不足")
        if before["gold"] >= threshold or remaining < 1 or gem_limit > 0 and before["gem"] >= gem_limit:
            raise ActivityError("掼蛋当前金豆或剩余次数不满足服务端免费补助条件")
        query = self.query_free_grants()
        before = self.wallet_snapshot()
        threshold, gem_limit = self._free_grants_limits()
        if (query["code"] != 0 or query["type"] != 0 or query["remaining"] < 1 or query["gold"] < 1
                or query["extra"] and query["extra"]["adtype"] > 0
                or before["gold"] >= minimum_gold or before["gold"] >= threshold
                or gem_limit > 0 and before["gem"] >= gem_limit or self.pending_game):
            raise ActivityError("掼蛋服务器未确认可直接领取的无广告免费补助")
        record = {"room_id": 301, "minimum_gold": minimum_gold, "threshold": threshold,
                  "query": query, "claim": None, "items": [], "wallet_before": before,
                  "wallet_after": None, "wallet_verified": False, "status": "unconfirmed",
                  "write_attempted": True, "business_task_credit": False}
        self.free_grants.append(record)
        self.free_grants_unconfirmed = True
        self.progress("[步骤] 领取掼蛋官方无广告免费补助（普通领取，无倍增）")
        try:
            claimed = parse_free_grants(self._module(45, [1, 33, 2, [26, 22], 3, 1, 4, 0],
                                                    45, [26, 22], business_write=True), claim=True)
            record["claim"], record["items"] = claimed, claimed["items"]
            gold = sum(item["num"] for item in claimed["items"] if item["id"] == 20001)
            if gold < 1 or claimed["remaining"] >= query["remaining"]:
                raise ActivityError("掼蛋免费补助未确认实际金豆奖励或剩余次数减少")
            expected_gold = before["gold"] + gold
            if self.wallet_revision <= before["revision"] or self.state["4"] != expected_gold:
                self.game.wait(lambda message: self.wallet_revision > before["revision"]
                               and self.state["4"] == expected_gold, observer=self.observe_wallet)
            after = self.wallet_snapshot()
            record["wallet_after"] = after
            if after["revision"] <= before["revision"] or after["gold"] != before["gold"] + gold:
                raise ActivityError("掼蛋免费补助实际奖励与服务器钱包金豆增量不一致")
        except ActivityError as error:
            record["wallet_after"] = self.wallet_snapshot()
            record["error"] = str(error)
            self.emit("[[GUANDAN_FREE_GRANT]] " + json.dumps(record, ensure_ascii=False))
            raise ActivityError("掼蛋免费补助写入结果待复查：%s；停止执行且未重复领取" % error) from None
        self.state["30"] = claimed["remaining"]
        self.free_grants_unconfirmed = False
        record["wallet_verified"], record["status"] = True, "confirmed"
        self.emit("[[GUANDAN_FREE_GRANT]] " + json.dumps(record, ensure_ascii=False))
        self.progress("[响应] 掼蛋官方免费补助已核验：金豆 %s → %s" % (before["gold"], after["gold"]))
        prize = game_item_prize("掼蛋官方免费补助", claimed["items"], "guandan_free_subsidy")
        if self.prize_sink is not None:
            self.prize_sink(prize)
        else:
            self.emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False))
        if after["gold"] < minimum_gold:
            raise ActivityError("掼蛋免费补助已核验，但金豆仍低于普通房间门槛 %s" % minimum_gold)
        return record

    def area(self, route, extra=None, *, business_write=False):
        if route not in ([13, 1], [13, 3], [13, 4], [13, 5], [6, 1], [6, 2]):
            raise ActivityError("掼蛋活动操作尚未核实")
        if (route in ([13, 4], [13, 5])) != business_write:
            raise ActivityError("掼蛋写入标记与官方操作不匹配")
        self.progress("[步骤] %s掼蛋活动状态" % ("提交" if business_write else "查询"))
        return self._module(45, [1, 33, 2, route] + (extra or []), 45, route, business_write=business_write)

    def sign7(self):
        return parse_sign7(self.area([13, 3]))

    def matches(self):
        self.progress("[步骤] 查询掼蛋真实赛事和门票规则")
        return parse_matches(self._module(75, [1, 19, 2, 5, 3, 0, 18, [0, 1]], 18, 5))

    def missions(self, kind=0):
        kind = integer(kind, "掼蛋任务分组")
        if kind > 11:
            raise ActivityError("掼蛋任务分组尚未核实")
        self.progress("[步骤] 查询掼蛋服务端任务进度")
        self.game.send(45, [1, 4, 2, 1, 3, kind])

        def matches(message):
            outer = message.get("vals", {})
            inner = outer.get("6")
            return (message.get("evt") == 75 and outer.get("1") == 45 and isinstance(inner, dict)
                    and inner.get("2") == 4 and inner.get("3") == 1 and inner.get("4") == kind)

        return parse_missions(self.game.wait(matches)["vals"]["6"], kind)

    @paced('领取掼蛋任务奖励', kind='action', idle_game=True)
    def claim_mission(self, mission_id, kind=0):
        mission_id = integer(mission_id, "掼蛋领奖任务 ID", 1)
        kind = integer(kind, "掼蛋任务分组")
        current = self.missions(kind)
        row = next((row for row in current["items"] if row["id"] == mission_id), None)
        if row is None:
            raise ActivityError("掼蛋当前官方任务清单不包含拟领取任务")
        if row["claimed"]:
            return False, []
        if not row["can_claim"] or row["ad"] != 0:
            raise ActivityError("掼蛋服务端未确认无广告任务领奖条件")
        self.progress("[步骤] 领取掼蛋已达标任务 %s 的实际奖励" % mission_id)
        # MissCenter.doAward sends the mission ID and the real type, with no
        # fabricated ad callback, progress value, score or result payload.
        self.game.send(45, [1, 4, 2, 3, 3, mission_id, 4, kind], business_write=True)

        def matches(message):
            outer = message.get("vals", {})
            inner = outer.get("6")
            return (message.get("evt") == 75 and outer.get("1") == 45 and isinstance(inner, dict)
                    and inner.get("2") == 4 and inner.get("3") == 3 and inner.get("4") == kind)

        receipt = parse_mission_award(self.game.wait(matches)["vals"]["6"], mission_id, kind)
        after = self.missions(kind)
        confirmed = next((row for row in after["items"] if row["id"] == mission_id), None)
        if confirmed is None or not confirmed["claimed"]:
            raise ActivityError("掼蛋任务领奖回执后未确认已领取状态，未重复提交")
        return True, receipt["items"]

    def rooms(self):
        self.progress("[步骤] 查询掼蛋普通房间规则")
        return parse_rooms(self._module(75, [1, 18, 2, 4, 3, [501, 18], 4, 0, 5, 0, 18, [1, 3]], 18, 4))

    def resume_current(self):
        if not self.pending_game:
            return None
        self.progress("[步骤] 恢复服务端已存在的掼蛋牌局")
        # UserResp calls GameCenter.sendAgainJoinCommand only when login's
        # actual back/lobby state says that this user already has a game.
        self.game.send(26, [1, self.user["mid"]])

        def matches(message):
            outer = message.get("vals", {})
            inner = outer.get("6")
            return (message.get("evt") == 75 and outer.get("1") == 18 and isinstance(inner, dict)
                    and inner.get("2") == 18 and inner.get("3") == 1)

        return self.game.wait(matches, observer=self.observe_wallet)["vals"]["6"]

    def item_count(self, item_id):
        item_id = integer(item_id, "掼蛋道具 ID", 1)
        if self.props is None or self.props_checked_at is None:
            raise ActivityError("掼蛋当前道具库存未核实")
        row = next((row for row in self.props if row["id"] == item_id), None)
        if row is None:
            return 0
        # The official getNumber returns remaining seconds for timed passes.
        return max(0, row["duration"] - (time.monotonic() - self.props_checked_at)) if row["duration"] else row["num"]

    def exchange(self):
        return parse_exchange(self.area([6, 1]))

    def exchange_awards(self):
        rows = self.area([6, 2]).get("4")
        if not isinstance(rows, list) or any(not isinstance(item, list) or len(item) < 16 for item in rows):
            raise ActivityError("掼蛋已领奖励清单格式不正确")
        return [{"name": item[9], "num": integer(item[4], "掼蛋奖励数量"),
            "status": integer(item[5], "掼蛋奖励领取状态"), "received": integer(item[14], "掼蛋奖励回执")} for item in rows]

    @paced('登记当前游戏任务', kind='action', idle_game=True)
    def register_task(self, token):
        if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
            raise ActivityError("当前掼蛋任务入口缺少官方任务参数")
        result = self._http("api/gameCenter/task/token", {"jtToken": token}, business_write=True,
                            extra_headers={"userId": str(self.user["mid"])})
        if result.get("success") is not True:
            raise ActivityError("掼蛋任务入口注册未成功；未推断任务完成")

    @paced('掼蛋普通签到', kind='action', idle_game=True)
    def sign_current(self):
        before = self.sign7()
        if before["today_signed"]:
            return False, []
        current = next(row for row in before["items"] if row["current_day"])
        if not current["can_claim"]:
            raise ActivityError("掼蛋服务端未确认今日普通签到领取条件")
        # uiAdSign7.reqSignInNormal sends day index and mode 0 without a video
        # callback. The separate video doubling branch sends mode 1.
        result = self.area([13, 4], [3, before["dayweek"], 4, 0], business_write=True)
        if result.get("4") != 0:
            raise ActivityError("掼蛋普通签到返回未成功，未重复提交")
        after = self.sign7()
        if after["dayweek"] != before["dayweek"] or not after["today_signed"]:
            raise ActivityError("掼蛋普通签到写入后未确认今日状态")
        bonus = result.get("8")
        if not isinstance(bonus, list) or len(bonus) % 2:
            raise ActivityError("掼蛋普通签到已确认，实际奖励字段未确认")
        return True, bonus

    @paced('领取掼蛋累计签到奖励', kind='action', idle_game=True)
    def claim_cumulative_sign(self, cumulative_id):
        """Claim one fresh available wallet reward, once, using normal mode0."""
        cumulative_id = integer(cumulative_id, "掼蛋累计签到档位 ID", 1)
        if cumulative_id > 7:
            raise ActivityError("掼蛋累计签到档位超出正式七日清单范围")
        if self.cumulative_sign_unconfirmed:
            raise ActivityError("掼蛋上次累计签到写入尚未核验；停止执行且未重复领取")
        if self.pending_game:
            raise ActivityError("掼蛋累计签到需等待当前真实牌局结束后核验钱包")
        before_sign = self.sign7()
        rows = [row for row in before_sign["items"] if row["type"] == 2 and row["id"] == cumulative_id]
        if len(rows) != 1:
            raise ActivityError("掼蛋累计签到当前档位清单未核实")
        row = rows[0]
        if row["claimed"]:
            return None
        if not row["can_claim"] or before_sign["total_signed"] < cumulative_id:
            raise ActivityError("掼蛋服务端未确认当前累计签到领取资格")
        expected_items = cumulative_sign_items(row["bonus"])
        if any(item["id"] not in (20001, 10021) for item in expected_items):
            raise ActivityError("掼蛋累计签到此档道具尚未接入独立库存核验，未提交领取")
        before_wallet = self.wallet_snapshot()
        expected_gold = before_wallet["gold"] + sum(item["num"] for item in expected_items if item["id"] == 20001)
        expected_gem = before_wallet["gem"] + sum(item["num"] for item in expected_items if item["id"] == 10021)
        expected_state = before_sign["state"] | (1 << (cumulative_id + 7))
        record = {"id": cumulative_id, "items": [], "receipt": None,
                  "sign_before": before_sign["state"], "sign_after": None,
                  "wallet_before": before_wallet, "wallet_after": None,
                  "sign_verified": False, "wallet_verified": False,
                  "status": "unconfirmed", "write_attempted": True,
                  "business_task_credit": False}
        self.cumulative_signs.append(record)
        self.cumulative_sign_unconfirmed = True
        self.progress("[步骤] 领取掼蛋累计签到 %s 天普通奖励（无广告）" % cumulative_id)
        try:
            # uiAdSign7 sends the ID directly; AreaReq's second arg defaults0.
            claimed = parse_cumulative_sign_award(
                self.area([13, 5], [3, cumulative_id, 4, 0], business_write=True), cumulative_id)
            record["receipt"], record["items"] = claimed, claimed["items"]
            if (claimed["state"] != expected_state
                    or sorted(claimed["items"], key=lambda item: item["id"])
                    != sorted(expected_items, key=lambda item: item["id"])):
                raise ActivityError("掼蛋累计签到回执状态或实际奖励与当前档位不一致")
            after_sign = self.sign7()
            record["sign_after"] = after_sign["state"]
            after_rows = [item for item in after_sign["items"]
                          if item["type"] == 2 and item["id"] == cumulative_id]
            if (after_sign["dayweek"] != before_sign["dayweek"] or after_sign["state"] != expected_state
                    or len(after_rows) != 1 or not after_rows[0]["claimed"] or after_rows[0]["can_claim"]):
                raise ActivityError("掼蛋累计签到写入后未确认当前档位已领取状态")
            record["sign_verified"] = True
            if (self.wallet_revision <= before_wallet["revision"] or self.state["4"] != expected_gold
                    or self.state["81"] != expected_gem):
                self.game.wait(lambda message: self.wallet_revision > before_wallet["revision"]
                               and self.state["4"] == expected_gold and self.state["81"] == expected_gem,
                               observer=self.observe_wallet)
            after_wallet = self.wallet_snapshot()
            record["wallet_after"] = after_wallet
            if (after_wallet["revision"] <= before_wallet["revision"] or after_wallet["gold"] != expected_gold
                    or after_wallet["gem"] != expected_gem):
                raise ActivityError("掼蛋累计签到实际奖励与正式钱包增量不一致")
        except ActivityError as error:
            record["wallet_after"] = self.wallet_snapshot()
            record["error"] = str(error)
            self.emit("[[GUANDAN_CUMULATIVE_SIGN]] " + json.dumps(record, ensure_ascii=False))
            raise ActivityError("掼蛋累计签到写入结果待复查：%s；停止执行且未重复领取" % error) from None
        record["wallet_verified"], record["status"] = True, "confirmed"
        self.cumulative_sign_unconfirmed = False
        self.emit("[[GUANDAN_CUMULATIVE_SIGN]] " + json.dumps(record, ensure_ascii=False))
        self.progress("[响应] 掼蛋累计签到 %s 天普通奖励已核验：金豆 %s → %s；钻石 %s → %s" % (
            cumulative_id, before_wallet["gold"], after_wallet["gold"], before_wallet["gem"], after_wallet["gem"]))
        prize = game_item_prize("掼蛋累计签到 %s 天普通奖励" % cumulative_id,
                                claimed["items"], "guandan_cumulative_sign")
        if self.prize_sink is not None:
            self.prize_sink(prize)
        else:
            self.emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False))
        return record

    def claim_cumulative_current(self):
        if self.cumulative_sign_unconfirmed:
            raise ActivityError("掼蛋上次累计签到写入尚未核验；停止执行且未重复领取")
        if self.pending_game:
            self.progress("[响应] 掼蛋当前存在真实牌局，累计奖励等待离桌后再核验")
            return []
        sign = self.sign7()
        claimed = []
        for row in sign["items"]:
            if row["type"] != 2 or not row["can_claim"] or row["claimed"]:
                continue
            items = cumulative_sign_items(row["bonus"])
            if any(item["id"] not in (20001, 10021) for item in items):
                self.progress("[响应] 掼蛋累计签到 %s 天道具需独立库存核验，当前未提交领取" % row["id"])
                continue
            record = self.claim_cumulative_sign(row["id"])
            if record is not None:
                claimed.append(record)
        return claimed


def game_item_prize(title, items, source, mission_id=None):
    confirmed = [{"id": integer(item["id"], "掼蛋实际奖励道具", 1),
                  "num": integer(item["num"], "掼蛋实际奖励数量")}
                 for item in items if item.get("num", 0) > 0]
    if not confirmed:
        return None
    names = {20001: "金豆", 10021: "钻石"}
    prize = {"title": title + "：" + "、".join("%s × %s" % (
        names.get(item["id"], "道具 %s" % item["id"]), item["num"]) for item in confirmed),
        "amount": 0, "source": source, "items": confirmed}
    if mission_id is not None:
        prize["mission_id"] = mission_id
    return prize


def mission_exclusion_reason(row):
    """Keep only missions that need no invitation, payment or ad callback."""
    if row.get("ad", 0) != 0:
        return "需要真实广告播放，无法通过游戏 API 完成"
    requirement = " ".join(str(row.get(key) or "") for key in ("name", "description"))
    if re.search(r"邀请|助力|拉新", requirement):
        return "需要邀请或其他账号协助"
    if re.search(r"充值(?!券)|充话费|付费|支付|购买|订购|办理套餐|开通会员", requirement):
        return "需要实际充值、支付或订购"
    if (not row.get("claimed") and not row.get("can_claim")
            and row.get("done", 0) < row.get("aim", 0)
            and (row.get("id") not in (21, 22, 23, 24, 25, 26) or row.get("action") != 15)):
        return "当前任务业务 API 尚未接入"
    return None


def daily_ordinary_room(client, unfinished):
    """Use a qualified higher ordinary room only for the last win-value task."""
    if client.pending_game or len(unfinished) != 1 or unfinished[0].get("id") != 23:
        return 301
    task = unfinished[0]
    if (task.get("action") != 15 or task.get("ad") != 0 or task.get("claimed")
            or task.get("can_claim") or integer(task.get("aim"), "掼蛋单局赢取目标", 1) < 8000):
        return 301
    if any(getattr(client, name, False) for name in (
            "mail_gold_unconfirmed", "cumulative_sign_unconfirmed", "free_grants_unconfirmed")):
        raise ActivityError("掼蛋已有奖励写入待复查，未选择新的普通房间")
    rooms = client.rooms()
    for room_id in (303, 302):
        candidates = [row for row in rooms if row["id"] == room_id]
        if not candidates:
            continue
        if len(candidates) != 1:
            raise ActivityError("掼蛋普通高房的官方规则重复，未选择新房间")
        row = candidates[0]
        rules = row["rules"]
        if row["type"] != 0 or len(rules) < 8 or rules[7] != 0:
            continue
        minimum = integer(rules[5], "掼蛋普通高房最低金豆", 1)
        maximum = integer(rules[6], "掼蛋普通高房最大金豆")
        if maximum and maximum < minimum:
            raise ActivityError("掼蛋普通高房金豆区间未核实，未选择新房间")
        wallet = client.wallet_snapshot()
        if not isinstance(wallet, dict) or wallet.get("source") not in (
                "authenticated_user_data", "official_pipe_gold"):
            raise ActivityError("掼蛋普通高房当前钱包来源未核实")
        gold = integer(wallet.get("gold"), "掼蛋普通高房当前金豆")
        if gold < minimum or maximum and gold > maximum:
            continue
        # The round executor queries the manifest and preflight again. A
        # balance alone neither enters nor proves the task's win requirement.
        return room_id
    return 301


def _dry_room_unavailability(client, room, sign):
    """Exclude a low balance only after checking the normal free funding path."""
    from .guandan_round import _require_room_balance, _wallet_gold
    try:
        _require_room_balance(client, room)
        return None
    except GuandanRoomUnavailable as error:
        reason = str(error)
    minimum = room["rules"][5]
    if _wallet_gold(client) >= minimum:
        return reason
    if (not isinstance(sign.get("items"), list) or type(sign.get("total_signed")) is not int
            or type(sign.get("today_signed")) is not bool):
        return None
    gold_bonus, gem_bonus = 0, 0
    total = sign["total_signed"]
    if not sign["today_signed"]:
        current = [row for row in sign["items"] if row["current_day"]]
        if len(current) != 1 or not current[0]["can_claim"]:
            return None
        bonus = current[0]["bonus"]
        gold_bonus += sum(bonus[index + 1] for index in range(0, len(bonus), 2) if bonus[index] == 20001)
        gem_bonus += sum(bonus[index + 1] for index in range(0, len(bonus), 2) if bonus[index] == 10021)
        total += 1
    for row in sign["items"]:
        if row["type"] != 2 or row["claimed"] or row["id"] > total:
            continue
        if row["id"] > 7:
            return None
        items = cumulative_sign_items(row["bonus"])
        if any(item["id"] not in (20001, 10021) for item in items):
            continue
        gold_bonus += sum(item["num"] for item in items if item["id"] == 20001)
        gem_bonus += sum(item["num"] for item in items if item["id"] == 10021)
    wallet = client.wallet_snapshot()
    if wallet["gold"] + gold_bonus >= minimum:
        return None
    # Absent native grant conditions leave eligibility unknown. Do not turn
    # that lack of evidence into an unavailable mission or make a claim.
    if any(key not in client.state for key in ("30", "58", "90")):
        return None
    threshold, gem_limit = client._free_grants_limits()
    remaining = integer(client.state["30"], "掼蛋服务端剩余免费补助")
    eligible = lambda value: (value["gold"] + gold_bonus < minimum
                             and value["gold"] + gold_bonus < threshold
                             and (not gem_limit or value["gem"] + gem_bonus < gem_limit))
    grant_bonus = 0
    if remaining > 0 and eligible(wallet):
        query = client.query_free_grants()
        wallet = client.wallet_snapshot()
        if wallet["gold"] + gold_bonus >= minimum:
            return None
        if (eligible(wallet) and query["code"] == 0 and query["type"] == 0
                and query["remaining"] > 0 and query["gold"] > 0
                and not (query["extra"] and query["extra"]["adtype"] > 0)):
            grant_bonus = query["gold"]
    if wallet["gold"] + gold_bonus + grant_bonus >= minimum:
        return None
    mails = client.query_mail_attachments()
    wallet = client.wallet_snapshot()
    candidates = [row for row in mails if row["can_claim"] and not row["claimed"] and row["gold_only"]]
    mail_bonus = 0
    if candidates:
        # Normal funding claims one attachment, choosing the oldest ID. A
        # later large offer cannot be added to that first insufficient mail.
        first = min(candidates, key=lambda row: row["mail_id"])
        mail_bonus = sum(item["num"] for item in first["items"])
    if wallet["gold"] + gold_bonus + grant_bonus + mail_bonus >= minimum:
        return None
    return reason


@paced('掼蛋活动', kind='task', idle_game=True, wait_kind='action')
def run_guandan_match(client, match_type="general", dry_run=False, emit_prize=None,
                      max_rounds=None, max_seconds=None, min_rounds=0, repeat_until_blocked=True):
    if not isinstance(client, GuandanClient):
        raise ActivityError("尚未取得掼蛋独立原生认证，请使用官方小程序游戏客户端")
    if max_rounds is not None:
        max_rounds = integer(max_rounds, "掼蛋单次运行局数上限", 1)
    if max_seconds is not None:
        max_seconds = integer(max_seconds, "掼蛋单次运行秒数上限", 30)
    min_rounds = integer(min_rounds, "掼蛋本次至少执行局数")
    if type(repeat_until_blocked) is not bool:
        raise ActivityError("掼蛋持续开局选项必须为布尔值")
    if (max_rounds is not None and max_rounds > 100
            or max_seconds is not None and max_seconds > 86400):
        raise ActivityError("掼蛋单次运行上限超过允许范围")
    if max_rounds is not None and min_rounds > max_rounds:
        raise ActivityError("掼蛋至少执行局数不能大于本次局数上限")
    started = time.monotonic()
    grants_start = len(client.free_grants)
    cumulative_start = len(client.cumulative_signs)
    mail_start = len(client.mail_gold_rewards)
    client.prize_sink = emit_prize
    raw_missions, excluded_tasks = [], []
    unconfirmed_progress = {}

    def scope_missions(inventory):
        nonlocal raw_missions, excluded_tasks
        raw_missions = inventory["items"]
        items, excluded_tasks = [], []
        for row in raw_missions:
            expected = unconfirmed_progress.get(row["id"])
            if expected is not None and (row["claimed"] or row["can_claim"] or row["done"] >= expected):
                del unconfirmed_progress[row["id"]]
            reason = mission_exclusion_reason(row)
            if reason:
                excluded_tasks.append({**row, "excluded_reason": reason})
            else:
                items.append(row)
        return {**inventory, "items": items}

    def current_missions():
        return scope_missions(client.missions(0))

    def record_prize(title, items, source, mission_id=None):
        prize = game_item_prize(title, items, source, mission_id)
        if prize is not None:
            if emit_prize is not None:
                emit_prize(prize)
            else:
                client.emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False))

    matches, sign, shop, awards = client.matches(), client.sign7(), client.exchange(), client.exchange_awards()
    before_missions = current_missions()
    added, bonus, rounds, claimed_rewards, run_error, inventory_stale = False, [], [], [], None, False
    stop_reason = room_unavailable = None
    if not dry_run:
        from .guandan_round import play_ordinary_round
        missions = before_missions
        try:
            if (client.mail_gold_unconfirmed or client.cumulative_sign_unconfirmed
                    or client.free_grants_unconfirmed):
                raise ActivityError("掼蛋此前奖励写入尚未核验；停止执行且未重复领取")
            added, bonus = client.sign_current()
            sign = client.sign7()
            if added:
                record_prize("掼蛋今日普通签到", [{"id": bonus[index], "num": bonus[index + 1]}
                    for index in range(0, len(bonus), 2)], "guandan_normal_sign")
            client.claim_cumulative_current()
            sign = client.sign7()
            while True:
                for row in missions["items"]:
                    if row["can_claim"] and row["ad"] == 0:
                        claimed, actual = client.claim_mission(row["id"], 0)
                        if claimed:
                            award = {"id": row["id"], "description": row["description"], "items": actual}
                            claimed_rewards.append(award)
                            record_prize("掼蛋任务 " + row["description"], actual,
                                         "guandan_daily_mission", row["id"])
                missions = current_missions()
                unfinished = [row for row in missions["items"] if not row["claimed"]]
                if (not repeat_until_blocked and min_rounds and len(rounds) >= min_rounds
                        and not client.pending_game):
                    break
                requested_round = repeat_until_blocked or client.pending_game or len(rounds) < min_rounds
                if not unfinished and not requested_round:
                    break
                playable = [row for row in unfinished if row["id"] in (21, 22, 23, 24, 25, 26)
                            and row["action"] == 15 and row["ad"] == 0 and not row["can_claim"]]
                if not playable and not requested_round:
                    raise ActivityError("掼蛋剩余官方任务条件尚未满足；已保留完整任务清单")
                remaining_seconds = None if max_seconds is None else max_seconds - (time.monotonic() - started)
                if (max_rounds is not None and len(rounds) >= max_rounds
                        or remaining_seconds is not None and remaining_seconds < 30):
                    limits = (["%s 局" % max_rounds] if max_rounds is not None else [])
                    if max_seconds is not None:
                        limits.append("%s 秒" % max_seconds)
                    stop_reason = "掼蛋达到本次执行上限（%s），下次按服务端进度继续" % "/".join(limits)
                    break
                count_before = {row["id"]: row["done"] for row in playable if row["id"] in (21, 24, 25, 26)}
                if not client.pending_game:
                    pause("开始下一局普通对局", emit=client.progress)
                room_id = daily_ordinary_room(client, unfinished)
                client.progress("[对局] 掼蛋第 %s 局，官方普通房间 %s；剩余日任务 %s 项" % (
                    len(rounds) + 1, room_id, len(unfinished)))
                remaining_seconds = None if max_seconds is None else max_seconds - (time.monotonic() - started)
                if remaining_seconds is not None and remaining_seconds < 30:
                    stop_reason = "掼蛋达到本次执行时间上限，未开始新对局"
                    break
                round_options = {"timeout": 360 if remaining_seconds is None else min(360, remaining_seconds)}
                if room_id != 301:
                    round_options["room_id"] = room_id
                try:
                    round_result = play_ordinary_round(client, **round_options)
                except GuandanRoomUnavailable:
                    if (room_id == 301 or client.pending_game
                            or client.free_grants_unconfirmed or client.cumulative_sign_unconfirmed
                            or client.mail_gold_unconfirmed):
                        raise
                    remaining_seconds = None if max_seconds is None else max_seconds - (time.monotonic() - started)
                    if remaining_seconds is not None and remaining_seconds < 30:
                        stop_reason = "掼蛋达到本次执行时间上限，未开始新对局"
                        break
                    client.progress("[响应] 掼蛋普通房间 %s 无法开局，尝试普通房间 301" % room_id)
                    round_result = play_ordinary_round(client, timeout=(
                        360 if remaining_seconds is None else min(360, remaining_seconds)))
                if (not isinstance(round_result, dict) or round_result.get("round_completed") is not True
                        or round_result.get("exit_confirmed") is not True):
                    raise ActivityError("掼蛋本次牌局未确认真实结算和离桌")
                rounds.append(round_result)
                missions = scope_missions(round_result["missions"])
                # Daily progress is applied after the server acknowledges exit;
                # wait for that real readback instead of inventing +1 locally.
                if count_before:
                    for _ in range(3):
                        if any(row["done"] > count_before.get(row["id"], row["done"]) for row in missions["items"]):
                            break
                        time.sleep(1)
                        missions = current_missions()
                    latest_counts = {row["id"]: row["done"] for row in missions["items"]}
                    unconfirmed_progress.update({identity: amount + 1 for identity, amount in count_before.items()
                                                 if latest_counts.get(identity, amount) <= amount})
                    if not any(row["done"] > count_before.get(row["id"], row["done"]) for row in missions["items"]):
                        message = "掼蛋真实结算和离桌后，服务端任务进度仍未增长；未推断对局计数"
                        if not repeat_until_blocked:
                            raise ActivityError(message)
                        client.progress("[复查] " + message + "；继续按实际开局条件执行")
                win_goal = next((row["aim"] for row in playable if row["id"] == 23), None)
                actual_win = round_result.get("result", {}).get("current_player", {}).get("coin_delta")
                if win_goal is not None and type(actual_win) is int and actual_win >= win_goal:
                    # The official win-value task can lag the real settlement.
                    # Its own readback, rather than the settlement amount,
                    # decides whether the reward can be claimed.
                    for _ in range(3):
                        row = next((row for row in missions["items"] if row["id"] == 23), None)
                        if row is not None and (row["claimed"] or row["done"] >= row["aim"]):
                            break
                        time.sleep(1)
                        missions = current_missions()
                    row = next((row for row in missions["items"] if row["id"] == 23), None)
                    if row is None or not (row["claimed"] or row["done"] >= row["aim"]):
                        unconfirmed_progress[23] = win_goal
                        message = "掼蛋真实单局赢取已达到目标，但任务23回传仍未确认"
                        if not repeat_until_blocked:
                            raise ActivityError(message + "；停止新开桌并保留未完成")
                        client.progress("[复查] " + message + "；保留未完成，继续按实际开局条件执行")
                achieved = lambda row: row["claimed"] or row["done"] >= row["aim"]
                progress_added = completed_delta(before_missions["items"], missions["items"], achieved, key="id")
                client.progress("[响应] " + tasks_summary(missions["items"], achieved, progress_added))
        except GuandanRoomUnavailable as error:
            if (client.pending_game is False and client.free_grants_unconfirmed is False
                    and client.cumulative_sign_unconfirmed is False and client.mail_gold_unconfirmed is False):
                stop_reason = "掼蛋无法继续开局：" + str(error)
                room_unavailable = str(error)
                client.progress("[停止] " + stop_reason)
            else:
                run_error = str(error)
        except ActivityError as error:
            run_error = str(error)
        try:
            missions = current_missions()
        except ActivityError as error:
            inventory_stale = True
            run_error = (run_error + "；" if run_error else "") + "最新任务复查失败：" + str(error)
        if not run_error:
            if client.pending_game is not False:
                run_error = "掼蛋已有牌局尚未确认真实结算和离桌"
            elif (client.free_grants_unconfirmed is not False or client.cumulative_sign_unconfirmed is not False
                  or client.mail_gold_unconfirmed is not False):
                run_error = "掼蛋奖励写入尚未核验；停止执行且未重复领取"
    else:
        missions = current_missions()
        if (client.pending_game is False and client.free_grants_unconfirmed is False
                and client.cumulative_sign_unconfirmed is False and client.mail_gold_unconfirmed is False
                and any(not row["claimed"] and not row["can_claim"] for row in missions["items"])):
            from .guandan_round import _ordinary_room
            room_id = daily_ordinary_room(client, [row for row in missions["items"] if not row["claimed"]])
            room = _ordinary_room(client.rooms(), room_id)
            if not any(row["can_claim"] for row in missions["items"]):
                room_unavailable = _dry_room_unavailability(client, room, sign)
    if room_unavailable and not run_error and not inventory_stale:
        retained = []
        for row in missions["items"]:
            if (not row["claimed"] and not row["can_claim"] and row["done"] < row["aim"]
                    and row["id"] not in unconfirmed_progress):
                excluded_tasks.append({**row, "excluded_reason": room_unavailable})
            else:
                retained.append(row)
        missions = {**missions, "items": retained}
    if unconfirmed_progress and not run_error:
        run_error = "掼蛋真实业务完成后任务进度仍未确认"
    prefix = "中国移动 APP 掼蛋比赛" if match_type == "lingxi" else "全民掼蛋挑战赛"
    text = "%s：独立游戏登录成功；赛事 %s 项；商城 %s 项；已领奖励 %s 项；今日普通签到%s" % (
        prefix, len(matches), len(shop["items"]), len(awards), "已完成" if sign["today_signed"] else "未完成")
    if added:
        text += "；本次签到 +1"
        if bonus:
            text += "；服务端奖励 " + "、".join("道具 %s × %s" % (bonus[i], bonus[i + 1]) for i in range(0, len(bonus), 2))
    cumulative = client.cumulative_signs[cumulative_start:]
    if any(record["status"] == "confirmed" for record in cumulative):
        text += "；累计签到普通奖励已核验 %s 档" % sum(record["status"] == "confirmed" for record in cumulative)
    mail_rewards = client.mail_gold_rewards[mail_start:]
    if any(record["status"] == "confirmed" for record in mail_rewards):
        text += "；邮件金豆附件已核验 %s 封" % sum(record["status"] == "confirmed" for record in mail_rewards)
    done = lambda row: row["claimed"] or row["done"] >= row["aim"]
    added_tasks = completed_delta(before_missions["items"], missions["items"], done, key="id")
    text += "；" + tasks_summary(missions["items"], done, added_tasks)
    if dry_run:
        result = TaskSummary(text + "；登录与库存只读检测通过")
    else:
        text += "；本次真实对局 %s 局；已确认任务领奖 %s 项" % (len(rounds), len(claimed_rewards))
        if stop_reason and room_unavailable is None:
            text += "；" + stop_reason
        if run_error:
            text += "；" + run_error
        result = TaskSummary(text, failed_count=max(
            int(bool(run_error) or len(rounds) < min_rounds),
            sum(not row["claimed"] for row in missions["items"])))
    result.task_count = len(missions["items"])
    result.completed_count = sum(done(row) for row in missions["items"])
    result.internal_tasks = missions["items"]
    result.raw_internal_tasks = raw_missions
    result.excluded_tasks = excluded_tasks
    result.excluded_count = len(excluded_tasks)
    result.rounds = rounds
    result.claimed_rewards = claimed_rewards
    result.free_grants = client.free_grants[grants_start:]
    result.free_grants_unconfirmed = client.free_grants_unconfirmed
    result.cumulative_signs = cumulative
    result.cumulative_sign_unconfirmed = client.cumulative_sign_unconfirmed
    result.mail_gold_rewards = mail_rewards
    result.mail_gold_unconfirmed = client.mail_gold_unconfirmed
    result.inventory_stale = inventory_stale
    result.stop_reason = stop_reason
    return result
