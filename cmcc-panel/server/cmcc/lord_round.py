"""Official ordinary Lord rooms, observed trustee play and verified settlement.

The caller supplies an authenticated game client. A completed server round is
independent of DIY task credit, which the caller must read back separately.
"""

import json
import time
from collections import Counter

from .activities import ActivityError
from .guandan import parse_wallet_notification


SPECIAL_LORD_ROOMS = frozenset({100, 101, 105, 110, 115})
LORD_PREFLIGHT_ROUTE = [62, 1]


def checked_int(value, label, minimum=0, maximum=10**12):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ActivityError(label + "格式未核实")
    return value


def checked_mapping(value, label):
    if not isinstance(value, dict):
        raise ActivityError(label + "格式未核实")
    return value


class LordGoldShortage(ActivityError):
    """A verified classic-room manifest has no affordable minimum threshold."""

    def __init__(self, wallet_gold, minimum_gold):
        self.wallet_gold = checked_int(wallet_gold, "斗地主真实钱包金豆")
        self.minimum_gold = checked_int(minimum_gold, "斗地主普通经典房间最低金豆", 1)
        if self.wallet_gold >= self.minimum_gold:
            raise ActivityError("斗地主当前余额未构成已确认的最低金豆不足")
        super().__init__("斗地主当前金豆 %s，官方普通经典房间最低需 %s 金豆；当前资格不满足" % (
            self.wallet_gold, self.minimum_gold))


def checked_cards(value, label, *, count=None):
    if (not isinstance(value, list) or len(value) > 20
            or any(type(card) is not int or not 1 <= card <= 999 for card in value)
            or len(set(value)) != len(value)
            or (count is not None and len(value) != count)):
        raise ActivityError(label + "格式未核实")
    return list(value)


def parse_lord_rooms(message):
    """LordCore.doRoomList: req15 [1,4], top-level evt15, vals2=4."""
    if not isinstance(message, dict) or message.get("evt") != 15:
        raise ActivityError("斗地主官方房间清单响应不匹配")
    values = checked_mapping(message.get("vals"), "斗地主房间字段")
    if values.get("2") != 4:
        raise ActivityError("斗地主官方房间清单路由不匹配")
    payload = values.get("3")
    if not isinstance(payload, str) or len(payload) > 500_000:
        raise ActivityError("斗地主房间清单正文格式未核实")
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        raise ActivityError("斗地主房间清单正文未解析") from None
    if (not isinstance(data, list) or len(data) != 2
            or not isinstance(data[0], list) or not data[0]
            or not isinstance(data[1], list)):
        raise ActivityError("斗地主房间清单结构未核实")
    numbers, strings = data
    count = checked_int(numbers[0], "斗地主房间数量", maximum=1000)
    if len(strings) != count:
        raise ActivityError("斗地主房间名称数量不匹配")
    position, seen, rooms = 1, set(), []
    for row_index in range(count):
        if position + 4 > len(numbers):
            raise ActivityError("斗地主房间清单被截断")
        index, room_id, room_type, length = numbers[position:position + 4]
        index = checked_int(index, "斗地主官方房间排序", 1, 1000)
        room_id = checked_int(room_id, "斗地主官方房间 ID", 1, 100000)
        room_type = checked_int(room_type, "斗地主官方房间类型", maximum=4)
        length = checked_int(length, "斗地主房间规则数量", 6, 100)
        position += 4
        if position + length > len(numbers) or room_id in seen:
            raise ActivityError("斗地主房间规则被截断或房间重复")
        rules = numbers[position:position + length]
        position += length
        if any(type(value) is not int or not 0 <= value <= 10**12 for value in rules):
            raise ActivityError("斗地主房间规则数值未核实")
        name = strings[row_index]
        if not isinstance(name, str) or not name or any(c in name for c in "\r\n\0"):
            raise ActivityError("斗地主官方房间名称未核实")
        # ListRoomItem explicitly uses rules[4]/[5] for Lord, unlike Gd[5]/[6].
        ante, levy, winlose, sign, min_gold, max_gold = rules[:6]
        if max_gold and max_gold < min_gold:
            raise ActivityError("斗地主官方房间金豆区间不正确")
        seen.add(room_id)
        rooms.append({"id": room_id, "index": index, "type": room_type,
                      "name": name, "rules": rules, "ante": ante, "levy": levy,
                      "winlose": winlose, "sign": sign,
                      "min_gold": min_gold, "max_gold": max_gold})
    if position != len(numbers):
        raise ActivityError("斗地主房间清单存在未解析字段")
    return rooms


def choose_ordinary_lord_room(rooms, wallet):
    gold = checked_int(checked_mapping(wallet, "斗地主已核验钱包").get("gold"),
                       "斗地主真实钱包金豆")
    if not isinstance(rooms, list):
        raise ActivityError("斗地主官方房间清单格式未核实")
    ordinary, candidates = [], []
    for room in rooms:
        room = checked_mapping(room, "斗地主已核验房间")
        for field in ("id", "type", "sign", "min_gold", "max_gold", "ante", "levy"):
            checked_int(room.get(field), "斗地主房间 " + field)
        if room["max_gold"] and room["max_gold"] < room["min_gold"]:
            raise ActivityError("斗地主官方房间金豆区间不正确")
        if room["type"] != 0 or room["id"] in SPECIAL_LORD_ROOMS or room["sign"] != 0:
            continue
        ordinary.append(room)
        if gold >= room["min_gold"] and (room["max_gold"] == 0 or gold <= room["max_gold"]):
            candidates.append(room)
    if not candidates:
        if ordinary:
            minimum_gold = min(row["min_gold"] for row in ordinary)
            if gold < minimum_gold:
                raise LordGoldShortage(wallet_gold=gold, minimum_gold=minimum_gold)
            raise ActivityError("斗地主当前金豆 %s，官方普通经典房间最低需 %s 金豆；当前资格不满足" % (
                gold, minimum_gold))
        raise ActivityError("斗地主当前官方清单未确认可进入的普通经典金豆房间")
    return dict(min(candidates, key=lambda row: (row["min_gold"], row["ante"], row["levy"], row["id"])))


def _authenticated_lord_user(client):
    user = checked_mapping(client.user, "斗地主当前认证用户")
    state = checked_mapping(client.state, "斗地主当前认证游戏状态")
    user_id = checked_int(user.get("mid"), "斗地主当前认证用户 ID", 1)
    if str(state.get("1")) != str(user_id):
        raise ActivityError("斗地主当前游戏用户尚未绑定原生认证会话")
    return user_id


def _require_idle_lord_client(client):
    if any(getattr(client, flag, False) for flag in (
            "mail_gold_unconfirmed", "free_grants_unconfirmed", "cumulative_sign_unconfirmed")):
        raise ActivityError("当前账号存在未确认的奖励或钱包变动，斗地主须先独立复查，停止查询或入桌")
    if type(client.pending_game) is not bool or client.pending_game:
        raise ActivityError("当前账号存在未处理或未核验牌局，斗地主不覆盖其他游戏恢复")
    _authenticated_lord_user(client)
    if not callable(getattr(client, "observe_wallet", None)):
        raise ActivityError("斗地主正式钱包通知观察器尚未核实")


def _lord_channel51(client):
    options = client.state.get("90")
    if not isinstance(options, list) or len(options) <= 51:
        raise ActivityError("斗地主channelOptions[51]正常结束分支尚未核实")
    return checked_int(options[51], "斗地主当前channelOptions[51]")


def _lord_wallet(client):
    _authenticated_lord_user(client)
    wallet = checked_mapping(client.wallet_snapshot(), "斗地主正式钱包")
    if wallet.get("source") not in ("authenticated_user_data", "official_pipe_gold"):
        raise ActivityError("斗地主钱包来源尚未核实")
    return {"gold": checked_int(wallet.get("gold"), "斗地主真实钱包金豆"),
            "gem": checked_int(wallet.get("gem"), "斗地主真实钱包钻石"),
            "revision": checked_int(wallet.get("revision"), "斗地主正式钱包通知序号"),
            "source": wallet["source"]}


def query_ordinary_lord_rooms(client):
    """Read the current official Lord manifest on the authenticated socket."""
    _require_idle_lord_client(client)
    client.game.send(15, [1, 4], business_write=False)

    def matches(message):
        values = message.get("vals") if isinstance(message, dict) else None
        return (isinstance(values, dict) and message.get("evt") == 15
                and values.get("2") == 4)

    reply = client.game.wait(matches, observer=client.observe_wallet)
    return parse_lord_rooms(reply)


def _require_ordinary_lord_room(client, expected=None):
    _require_idle_lord_client(client)
    _lord_channel51(client)
    _lord_wallet(client)
    rooms = query_ordinary_lord_rooms(client)
    wallet = _lord_wallet(client)
    if expected is None:
        return choose_ordinary_lord_room(rooms, wallet), wallet
    expected = checked_mapping(expected, "斗地主预先核验房间")
    room_id = checked_int(expected.get("id"), "斗地主预先核验房间 ID", 1)
    current = next((row for row in rooms if row["id"] == room_id), None)
    if current is None or any(expected.get(field) != current[field] for field in current):
        raise ActivityError("斗地主预先核验房间已变化，停止入桌并保留任务待复查")
    return choose_ordinary_lord_room([current], wallet), wallet


def require_ordinary_lord_room(client):
    """Verify a currently affordable classic room before binding a DIY task.

    Only a room query is sent. Unknown wallet/channel conditions and an
    insufficient balance never start a game or claim a task completion.
    """
    room, _ = _require_ordinary_lord_room(client)
    return room


def parse_lord_preflight(values, room):
    values = checked_mapping(values, "斗地主房间准入")
    if values.get("2") != 33 or values.get("3") != LORD_PREFLIGHT_ROUTE:
        raise ActivityError("斗地主房间准入路由不匹配")
    if (values.get("4") != 0 or values.get("5") != room["id"]
            or values.get("6") != 2 or values.get("7") != 0
            or values.get("8") not in (0, 3) or values.get("10") != 0):
        raise ActivityError("斗地主普通房间准入未确认；未自动降级、升级或购买门票")
    return {"code": 0, "room_id": room["id"], "pos": 2, "type": 0,
            "state": values["8"], "ready": 0}


def checked_actors(values, user_id, seat, *, full=False):
    actors = checked_mapping(values.get("249"), "斗地主正式玩家字段")
    own = actors.get(str(seat))
    if not isinstance(own, dict) or str(own.get("1")) != str(user_id):
        raise ActivityError("斗地主真实座位未确认当前认证用户")
    checked_int(own.get("88" if full else "8"), "斗地主当前玩家正式金豆")
    result, seen = {}, set()
    for key, actor in actors.items():
        if key not in ("1", "2", "3"):
            raise ActivityError("斗地主正式玩家座位范围未核实")
        actor = checked_mapping(actor, "斗地主正式玩家")
        uid = checked_int(actor.get("1"), "斗地主正式玩家 ID", 1)
        if uid in seen:
            raise ActivityError("斗地主正式玩家 ID 重复")
        seen.add(uid)
        result[int(key)] = uid
    if full and set(result) != {1, 2, 3}:
        raise ActivityError("斗地主真实发牌未确认三名玩家")
    return result


class LordBoard:
    """Tracks this ordinary table; server trustee is never counted as a reward."""

    def __init__(self, joined, user_id, room):
        if (not isinstance(joined, dict) or joined.get("res") != 10
                or joined.get("err") != 0):
            raise ActivityError("斗地主正式入桌响应未成功")
        self.room = dict(room)
        if room.get("type") != 0 or room.get("id") in SPECIAL_LORD_ROOMS or room.get("sign") != 0:
            raise ActivityError("斗地主仅支持官方普通经典金豆房间")
        values = checked_mapping(joined.get("vals"), "斗地主正式入桌字段")
        self.user_id = checked_int(user_id, "斗地主当前认证用户 ID", 1)
        self.seat = checked_int(values.get("254"), "斗地主真实座位", 1, 3)
        self.game_id = checked_int(values.get("255"), "斗地主正式桌标识", 1)
        self.actors = checked_actors(values, self.user_id, self.seat)
        self.entry_gold = checked_int(values["249"][str(self.seat)]["8"], "斗地主入桌当前金豆")
        self.gold_after_deal = None
        self.hand, self.result = [], None
        self.round_number, self.actual_dealt_count, self.deal_notifications = 0, 0, 0
        self.trustee, self.trustee_confirmed, self.ready_confirmed = False, False, False
        self.server_card_plays, self.server_passes = 0, 0

    def observe(self, message):
        if not isinstance(message, dict):
            return
        response = message.get("res")
        if response in (12, 19) and message.get("err") != 0:
            raise ActivityError("斗地主服务端未接受准备或托管操作")
        if response == 12:
            self.ready_confirmed = True
        event = message.get("evt")
        if event not in (20, 23, 24, 27):
            return
        values = checked_mapping(message.get("vals"), "斗地主正式牌局字段")
        if "255" in values and values["255"] != self.game_id:
            raise ActivityError("斗地主正式事件桌标识不匹配")
        if self.result is not None:
            if event == 24 and values.get("29") == 2 and values == self.result:
                return
            if event == 27:
                # Trustee cleanup notifications do not start another game.
                return
            raise ActivityError("斗地主结算后收到另一局牌局事件，停止创建新局")
        if event == 20:
            self.actors = checked_actors(values, self.user_id, self.seat, full=True)
            self.gold_after_deal = checked_int(values["249"][str(self.seat)]["88"],
                                             "斗地主真实发牌后金豆")
            self.hand = checked_cards(values.get("20"), "斗地主真实发牌", count=17)
            self.actual_dealt_count = len(self.hand)
            self.deal_notifications += 1
            # LordInit.resetGame, invoked by DealEvent, sets desk.Round=0.
            self.round_number, self.trustee = 0, False
        elif event == 27:
            actor = checked_int(values.get("254"), "斗地主托管座位", 1, 3)
            if actor == self.seat:
                state = checked_int(values.get("42"), "斗地主正式托管状态", maximum=1)
                self.trustee = state == 1
                self.trustee_confirmed |= self.trustee
        elif event == 23:
            if not self.actual_dealt_count:
                raise ActivityError("斗地主未确认真实发牌前收到地主结果")
            landlord = checked_int(values.get("254"), "斗地主正式地主座位", 1, 3)
            cards = checked_cards(values.get("20"), "斗地主正式底牌", count=3)
            if landlord == self.seat:
                if set(cards) & set(self.hand):
                    raise ActivityError("斗地主正式底牌与手牌重复")
                self.hand.extend(cards)
        elif event == 24:
            if not self.actual_dealt_count:
                raise ActivityError("斗地主未确认真实发牌，不能接受出牌或结算")
            actor = checked_int(values.get("254"), "斗地主真实出牌座位", 1, 3)
            cards = checked_cards(values.get("20", []), "斗地主正式出牌")
            self.round_number = checked_int(values.get("31"), "斗地主正式轮次", 1)
            if actor == self.seat:
                if Counter(cards) - Counter(self.hand):
                    raise ActivityError("斗地主服务端出牌与当前真实手牌不匹配")
                for card in cards:
                    self.hand.remove(card)
                if cards:
                    self.server_card_plays += 1
                else:
                    self.server_passes += 1
            if values.get("29") == 2:
                self.parse_settlement(values)
                self.result, self.trustee = values, False

    def parse_settlement(self, values):
        if not self.actual_dealt_count or values.get("29") != 2:
            raise ActivityError("斗地主真实结算条件未确认")
        results = checked_mapping(values.get("36"), "斗地主正式输赢结果")
        golds = checked_mapping(values.get("46"), "斗地主正式结算金豆")
        rests = checked_mapping(values.get("38"), "斗地主正式剩余手牌")
        final_multiplier = checked_mapping(values.get("85"), "斗地主用户结算倍数")
        if str(self.user_id) not in final_multiplier or set(self.actors) != {1, 2, 3}:
            raise ActivityError("斗地主结算未绑定当前认证用户")
        players = []
        for seat in (1, 2, 3):
            key = str(seat)
            delta = checked_int(results.get(key), "斗地主正式金豆输赢", -10**12)
            post_gold = checked_int(golds.get(key), "斗地主正式结算后金豆")
            cards = checked_cards(rests.get(key), "斗地主结算剩余手牌")
            players.append({"seat": seat, "coin_delta": delta, "gold_after": post_gold,
                            "remaining_card_count": len(cards)})
        own = next(row for row in players if row["seat"] == self.seat)
        if Counter(rests[str(self.seat)]) != Counter(self.hand):
            raise ActivityError("斗地主正式结算剩余牌与真实手牌不匹配")
        return {"room_id": self.room["id"], "game_id": self.game_id,
                "server_player_count": 3, "current_user_confirmed": True,
                "current_player": own, "players": players,
                "ante": checked_int(values.get("37"), "斗地主正式结算底分"),
                "multiplier": checked_int(values.get("39"), "斗地主正式结算倍数", 1)}


def play_ordinary_lord_round(client, *, room=None, timeout=360):
    """Real official trustee round; caller must independently recheck DIY rows.

    Missing/unknown real replies leave pending_game true. No other room,
    purchase, lottery, advertised completion or synthetic score is submitted.
    """
    room, wallet_before = _require_ordinary_lord_room(client, room)
    user_id = _authenticated_lord_user(client)
    wallet_observer = client.observe_wallet
    board, reported_deals, wallet_updates = None, 0, []

    def flush_deals():
        nonlocal reported_deals
        if board is None:
            return
        while reported_deals < board.deal_notifications:
            # Match DealEvent's hook even while waiting for a different ACK.
            # Mark before writing; an uncertain hook must not be replayed.
            reported_deals += 1
            client.game.send(45, [1, 33, 2, [16, 13]], business_write=True)

    def observe(message):
        wallet_observer(message)
        notification = parse_wallet_notification(message)
        if notification is not None:
            wallet = _lord_wallet(client)
            if (wallet["source"] != "official_pipe_gold"
                    or wallet["gold"] != notification["gold"]
                    or wallet["gem"] != notification["gem"]):
                raise ActivityError("斗地主真实钱包通知与当前认证钱包不匹配")
            wallet_updates.append(wallet)
        if board is not None:
            board.observe(message)
            flush_deals()

    def wait(predicate, seconds=15):
        result = client.game.wait(predicate, timeout=seconds, observer=observe)
        flush_deals()
        return result

    allowed = client._module(45, [1, 33, 2, LORD_PREFLIGHT_ROUTE, 3, room["id"], 4, 2, 5, 0],
                             45, LORD_PREFLIGHT_ROUTE)
    preflight = parse_lord_preflight(allowed, room)
    # An unrelated push during preflight cannot make a stale balance usable.
    wallet_before = _lord_wallet(client)
    choose_ordinary_lord_room([room], wallet_before)
    _lord_channel51(client)
    client.progress("[步骤] 加入斗地主官方普通经典房间 %s" % room["id"])
    # Set before the write: a lost join reply cannot permit a second game.
    client.pending_game = True
    client.game.send(10, [248, [1, room["id"], 10, 1], 250, True, 84, 0], business_write=True)
    joined = wait(lambda row: row.get("res") == 10, 45)
    board = LordBoard(joined, user_id, room)
    client.game.send(12, [20, 0], business_write=True)
    wait(lambda row: row.get("res") == 12)
    started, last_progress = time.monotonic(), time.monotonic()
    while board.result is None and time.monotonic() - started < timeout:
        flush_deals()
        if board.actual_dealt_count and not board.trustee:
            client.progress("[步骤] 斗地主已收到真实手牌，启用官方托管等待结算")
            client.game.send(19, [1, board.round_number], business_write=True)
            wait(lambda row: board.result is not None or row.get("evt") == 27
                 and row.get("vals", {}).get("254") == board.seat
                 and row.get("vals", {}).get("42") == 1)
            if board.result is not None:
                break
        try:
            message = client.game.receive(timeout=15)
        except ActivityError as error:
            if str(error) == "游戏状态查询超时":
                continue
            raise
        observe(message)
        if time.monotonic() - last_progress >= 30:
            client.progress("[对局] 斗地主正式牌局进行中，已观察当前座位有效出牌 %s 次" % board.server_card_plays)
            last_progress = time.monotonic()
    if board.result is None:
        raise ActivityError("斗地主真实牌局尚未返回结算，停止新局并保留待复查状态")
    flush_deals()
    settled = board.parse_settlement(board.result)
    # AreaReq.doBoom is a normal real game-end hook. ADVideo[26,26] and every
    # ad completion/gain branch are deliberately absent from this executor.
    channel51 = _lord_channel51(client)
    if channel51 < 1:
        client.game.send(45, [1, 33, 2, [16, 12]], business_write=True)
    client.progress("[响应] 斗地主正式对局已结算，当前用户金豆变动 %s" % settled["current_player"]["coin_delta"])
    client.game.send(11, [], business_write=True)
    left = wait(lambda row: row.get("res") == 11)
    if left.get("err") != 0:
        raise ActivityError("斗地主真实结算后未确认成功离桌")
    expected_gold = settled["current_player"]["gold_after"]

    def settled_wallet_is_current():
        wallet = _lord_wallet(client)
        return (wallet["source"] == "official_pipe_gold"
                and wallet["revision"] > wallet_before["revision"]
                and wallet["gold"] == expected_gold
                and wallet["gem"] == wallet_before["gem"]
                and any(update == wallet for update in wallet_updates))

    if not settled_wallet_is_current():
        client.progress("[步骤] 核验斗地主正式结算金豆与当前用户实际钱包通知")
        wait(lambda row: settled_wallet_is_current(), 30)
    if not settled_wallet_is_current():
        raise ActivityError("斗地主真实结算后钱包通知未确认，保留待复查状态")
    wallet_after = _lord_wallet(client)
    client.pending_game = False
    return {**settled, "preflight": preflight, "mode": "official_server_trustee",
            "round_completed": True, "wallet_verified": True,
            "wallet_before": wallet_before, "wallet_after": wallet_after,
            "wallet_net_gold_change": wallet_after["gold"] - wallet_before["gold"],
            "wallet_update_count": len(wallet_updates),
            "entry_gold": board.entry_gold, "gold_after_deal": board.gold_after_deal,
            "actual_dealt_card_count": board.actual_dealt_count,
            "deal_notifications": board.deal_notifications,
            "server_card_plays": board.server_card_plays, "server_passes": board.server_passes,
            "trustee_confirmed": board.trustee_confirmed,
            "exit_confirmed": True, "task_completion_confirmed": False}
