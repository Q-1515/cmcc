"""Explicit ordinary rooms: official live play, settlement and mission reads."""

import json
import time
from collections import Counter

from .activities import ActivityError
from .guandan import GuandanRoomUnavailable, integer
from .guandan_cards import CardPlay, card_positions, checked_cards, choose_play, classify, owned_cards


ORDINARY_ROOM_IDS = frozenset((301, 302, 303, 304))


def _ordinary_room_id(value):
    if type(value) is not int:
        raise ActivityError("掼蛋普通房间 ID 未核实")
    room_id = integer(value, "掼蛋普通房间 ID", 1)
    if room_id not in ORDINARY_ROOM_IDS:
        raise ActivityError("掼蛋当前房间不属于允许的普通无组队房间")
    return room_id


def _ordinary_room(rooms, room_id):
    if not isinstance(rooms, list):
        raise ActivityError("掼蛋当前官方普通房间清单未核实")
    matches = [row for row in rooms if isinstance(row, dict) and row.get("id") == room_id]
    if len(matches) != 1:
        raise ActivityError("掼蛋当前官方普通房间 %s 缺失或重复" % room_id)
    room = matches[0]
    rules = room.get("rules")
    if (type(room.get("id")) is not int or type(room.get("type")) is not int or room["type"] != 0
            or not isinstance(rules, list) or len(rules) < 8 or any(type(value) is not int for value in rules)
            or rules[7] != 0):
        raise ActivityError("掼蛋当前官方普通房间 %s 或无组队规则未核实" % room_id)
    integer(rules[0], "掼蛋普通房间底分", 1)
    integer(rules[1], "掼蛋普通房间桌费")
    minimum = integer(rules[5], "掼蛋普通房间最低金豆", 1)
    maximum = integer(rules[6], "掼蛋普通房间最大金豆")
    if maximum and maximum < minimum:
        raise ActivityError("掼蛋普通房间金豆上下限未核实")
    return {"id": room_id, "type": 0, "rules": list(rules)}


def _round_guard(client):
    if any(getattr(client, field, None) is not False for field in
           ("free_grants_unconfirmed", "cumulative_sign_unconfirmed", "mail_gold_unconfirmed")):
        raise ActivityError("掼蛋已有奖励写入待复查，停止创建或继续牌局")


def _wallet_gold(client):
    wallet = client.wallet_snapshot()
    if not isinstance(wallet, dict) or wallet.get("source") not in (
            "authenticated_user_data", "official_pipe_gold"):
        raise ActivityError("掼蛋当前普通房间钱包来源未核实")
    if any(type(wallet.get(key)) is not int for key in ("gold", "gem", "revision")):
        raise ActivityError("掼蛋当前普通房间钱包数字未核实")
    integer(wallet.get("gem"), "掼蛋当前钱包钻石")
    integer(wallet.get("revision"), "掼蛋正式钱包通知序号")
    return integer(wallet.get("gold"), "掼蛋当前钱包金豆")


def _require_room_balance(client, room):
    gold, minimum, maximum = _wallet_gold(client), room["rules"][5], room["rules"][6]
    if gold < minimum:
        raise GuandanRoomUnavailable("掼蛋普通房间 %s 需 %s 金豆，当前金豆不足" % (room["id"], minimum))
    if maximum and gold > maximum:
        raise GuandanRoomUnavailable("掼蛋当前金豆超过普通房间 %s 最大金豆" % room["id"])


def _room_preflight(values, room_id):
    if (not isinstance(values, dict) or type(values.get("2")) is not int or values["2"] != 33
            or values.get("3") != [52, 1] or any(type(part) is not int for part in values["3"])
            or any(type(values.get(key)) is not int for key in ("4", "5", "6", "7", "8"))
            or values["5"] != room_id or values["6"] != 2 or values["7"] != 0):
        raise ActivityError("掼蛋普通房间 %s 当前入场回执未核实" % room_id)
    return values


def game_event(message):
    if not isinstance(message, dict):
        return None
    outer = message.get("vals", {})
    inner = outer.get("6")
    return inner if (message.get("evt") == 75 and outer.get("1") == 18
                     and isinstance(inner, dict) and inner.get("2") == 18) else None


def parse_round_result(values, user_id, seat):
    if not isinstance(values, dict) or values.get("2") != 18 or values.get("3") != 13:
        raise ActivityError("掼蛋真实对局结算响应不匹配")
    try:
        data = json.loads(values["4"])
        numbers, strings = data[:2]
        version, dealer, level, multiplier, order, current_multiplier, count = numbers[:7]
        if not isinstance(numbers, list) or not isinstance(strings, list) or count != 4:
            raise ValueError()
        position, current = 7, None
        for _ in range(count):
            uid, actor_seat, role, rank, delta, plus, bei, state, runaway, length = numbers[position:position + 10]
            length = integer(length, "掼蛋结算剩余牌数")
            position += 10 + length
            if str(uid) == str(user_id):
                if actor_seat != seat or current is not None or not 1 <= rank <= 4:
                    raise ValueError()
                current = {"seat": actor_seat, "order": rank,
                           "coin_delta": integer(delta, "掼蛋服务端结算金豆", -10**12),
                           "state": integer(state, "掼蛋服务端结算状态"),
                           "runaway": integer(runaway, "掼蛋服务端托管计数"),
                           "remaining_card_count": length}
        if current is None or position > len(numbers):
            raise ValueError()
        return {"version": version, "dealer": dealer, "level": level, "multiplier": multiplier,
                "current_multiplier": current_multiplier, "server_player_count": count,
                "current_user_confirmed": True, "current_player": current}
    except (ValueError, TypeError, IndexError, KeyError):
        raise ActivityError("掼蛋真实对局结算未确认当前用户和座位") from None


class LiveBoard:
    def __init__(self, joined, *, room_id=301, room=None):
        """Observe this room's real Join; a supplied manifest also verifies fees."""
        self.room_id = _ordinary_room_id(room_id)
        if not isinstance(joined, dict):
            raise ActivityError("掼蛋正式加入房间回执未核实")
        self.seat = integer(joined.get("4"), "掼蛋真实座位", 1)
        if (self.seat > 4 or any(type(joined.get(key)) is not int for key in ("2", "3", "4", "7", "13", "15", "16", "22"))
                or joined.get("2") != 18 or joined.get("3") != 1 or joined.get("7") != self.room_id
                or joined["13"] != 0 or joined.get("22") != 18):
            raise ActivityError("掼蛋未确认加入指定普通房间 %s" % self.room_id)
        ante = integer(joined.get("15"), "掼蛋正式房间底分", 1)
        levy = integer(joined.get("16"), "掼蛋正式房间桌费")
        if room is not None:
            expected = _ordinary_room([room], self.room_id)
            if ante != expected["rules"][0] or levy != expected["rules"][1]:
                raise ActivityError("掼蛋正式房间底分或桌费与当前官方规则不一致")
        try:
            params = json.loads(joined["25"])
            self.series = params[4:6]
            if len(self.series) != 2 or any(type(rank) is not int or not 2 <= rank <= 14 for rank in self.series):
                raise ValueError()
            self.phase = integer(params[1], "掼蛋牌局阶段")
        except (ValueError, TypeError, IndexError, KeyError):
            raise ActivityError("掼蛋正式牌局参数未核实") from None
        self.level, self.hand, self.next_seat, self.out_seat = self.series[0], [], 0, 0
        self.previous, self.pending_cards, self.result = None, None, None
        self.finished, self.trustee, self.doubled = False, False, False
        self.accepted_card_plays, self.accepted_passes, self.actual_dealt_count = 0, 0, 0

    def observe(self, message):
        values = game_event(message)
        if values is None:
            return
        route = values.get("3")
        if route == 20:
            self.phase = 2
        elif route == 6:
            self.phase = 3
            self.hand = checked_cards(json.loads(values["7"]))
            self.actual_dealt_count = len(self.hand)
            dealer = integer(values["4"], "掼蛋正式庄家")
            self.level = self.series[dealer if dealer < 2 else 0]
        elif route == 7:
            self.phase = integer(values.get("4"), "掼蛋正式牌局阶段")
        elif route == 9:
            self.next_seat = integer(values.get("5"), "掼蛋下一出牌座位", 1)
            self.out_seat, self.previous = 0, None
        elif route == 13:
            self.result, self.finished, self.phase = values, True, 10
        elif route == 29 and values.get("5") == self.seat and values.get("4") == 0:
            self.trustee = values.get("6") == 1
        elif route == 10:
            action, code, actor = values.get("4"), values.get("5"), values.get("6")
            if action == 2 and actor == self.seat and code in (0, 2):
                self.doubled = True
            if action != 1:
                return
            if code != 0:
                if actor == self.seat:
                    self.pending_cards = None
                    raise ActivityError("掼蛋服务端拒绝当前出牌（code=%s）" % integer(code, "掼蛋出牌响应码"))
                return
            try:
                fields = json.loads(values["7"])
                count = integer(fields[1], "掼蛋实际出牌数")
                cards = checked_cards(fields[2:2 + count])
                if len(cards) != count:
                    raise ValueError()
                position = 2 + count
                if count:
                    hope = fields[position]
                    # Official GdNotify uses the following q value only for
                    # remote seats. Our count comes from the owned dealt hand.
                    position += 2
                    self.out_seat = actor
                    self.previous = classify(cards, self.level, hope)
                    if self.previous.type == 0:
                        raise ActivityError("掼蛋服务端实际出牌组合未解析")
                if actor == self.seat:
                    if not owned_cards(self.hand, cards):
                        raise ActivityError("掼蛋当前座位实际出牌与真实手牌不匹配")
                    for card in cards:
                        self.hand.remove(card)
                    if self.pending_cards is not None and Counter(cards) == Counter(self.pending_cards):
                        if cards:
                            self.accepted_card_plays += 1
                        else:
                            self.accepted_passes += 1
                    self.pending_cards = None
                self.finished = bool(fields[position + 3])
                position += 4
                if not self.finished:
                    self.next_seat = integer(fields[position], "掼蛋下一出牌座位", 1)
                    if fields[position + 2] > 0:
                        self.out_seat, self.previous = 0, None
            except (ValueError, TypeError, IndexError, KeyError):
                raise ActivityError("掼蛋正式出牌回执格式未核实") from None

    def select(self):
        if self.phase != 9 or self.next_seat != self.seat or self.pending_cards is not None or self.finished or not self.hand:
            return None
        previous = self.previous if self.out_seat and self.out_seat != self.seat else None
        partner = self.seat + 2 if self.seat <= 2 else self.seat - 2
        selected = choose_play(self.hand, self.level, previous)
        if self.out_seat == partner and len(selected.cards) != len(self.hand):
            selected = CardPlay()
        if selected.type == 0 and previous is None:
            raise ActivityError("掼蛋当前先手没有确认合法牌面")
        return selected


def play_ordinary_round(client, *, room_id=301, timeout=360):
    """Never submit scores or completion callbacks; the server plays and settles."""
    room_id = _ordinary_room_id(room_id)
    _round_guard(client)
    resumed = client.pending_game
    if type(resumed) is not bool:
        raise ActivityError("掼蛋当前已有牌局状态未核实")
    grants_start = len(getattr(client, "free_grants", []))
    mail_start = len(getattr(client, "mail_gold_rewards", []))
    observer = getattr(client, "observe_wallet", None)

    def wait_target(predicate, *, timeout=15):
        options = {"timeout": timeout}
        if observer is not None:
            options["observer"] = observer
        return client.game.wait(predicate, **options)

    rooms = client.rooms()
    if resumed:
        joined = client.resume_current()
        # The actual resumed Join decides the room. No guessed room or new
        # table is used, and its already-paid desk fee cannot bar recovery.
        if not isinstance(joined, dict):
            raise ActivityError("掼蛋已有牌局真实房间未核实")
        room_id = _ordinary_room_id(joined.get("7"))
        room = _ordinary_room(rooms, room_id)
    else:
        room = _ordinary_room(rooms, room_id)
        minimum_gold = room["rules"][5]
        # Higher rooms only use an already eligible authenticated wallet.
        # Their denial or unknown eligibility never starts a reward claim.
        if room_id != 301:
            _require_room_balance(client, room)
        request = [1, 33, 2, [52, 1], 3, room_id, 4, 2]
        allowed = _room_preflight(client._module(45, request, 45, [52, 1]), room_id)
        if room_id == 301 and allowed["4"] == 1 and allowed["8"] == 4:
            if _wallet_gold(client) < minimum_gold:
                try:
                    client.claim_free_grants(minimum_gold=minimum_gold)
                except ActivityError:
                    if (getattr(client, "free_grants_unconfirmed", False)
                            or getattr(client, "cumulative_sign_unconfirmed", False)
                            or getattr(client, "mail_gold_unconfirmed", False)):
                        raise
                    mail_claim = getattr(client, "claim_current_mail_gold", None)
                    if not callable(mail_claim):
                        raise
                    mail_claim(minimum_gold=minimum_gold)
                _round_guard(client)
                if _wallet_gold(client) < minimum_gold:
                    raise GuandanRoomUnavailable("掼蛋普通房间需 %s 金豆，当前奖励或余额尚未满足" % minimum_gold)
                # The real wallet change is necessary, but a fresh official
                # preflight still decides whether this same room can be joined.
                allowed = _room_preflight(client._module(45, request, 45, [52, 1]), room_id)
        # Gdman continues this same room for code=0/state=3; hopeID is only
        # the recommended upgrade and is never joined by this handler.
        if allowed["4"] != 0 or allowed["8"] not in (0, 3):
            raise GuandanRoomUnavailable("掼蛋普通房间 %s 不满足当前业务条件" % room_id)
        _round_guard(client)
        _require_room_balance(client, room)
        client.progress("[步骤] 加入掼蛋官方普通房间 %s" % room_id)
        client.pending_game = True
        client.game.send(75, [1, 18, 2, 1, 3, [client.user["mid"], 501, 18, room_id, 0, 0]], business_write=True)
        joined = wait_target(lambda row: game_event(row) is not None and game_event(row).get("3") == 1,
                             timeout=45)["vals"]["6"]
    _round_guard(client)
    board = LiveBoard(joined, room_id=room_id, room=room)
    mode, fallback_reason = ("official_server_trustee_recovery" if resumed else "actual_dealt_card_actions"), None

    def trustee():
        client.progress("[步骤] 启用掼蛋官方托管并等待真实结算")
        client.game.send(75, [1, 18, 2, 29, 3, 1, 18, [1, 1]], business_write=True)
        result = wait_target(lambda row: game_event(row) is not None and game_event(row).get("3") == 29
            and game_event(row).get("5") == board.seat, timeout=15)["vals"]["6"]
        if result.get("4") != 0 or result.get("6") != 1:
            raise ActivityError("掼蛋服务端未确认官方托管操作")
        board.trustee = True

    if joined.get("26"):
        board.result = {"2": 18, "3": 13, "4": joined["26"]}
    elif resumed:
        trustee()
    started = last_progress = time.monotonic()
    while board.result is None and time.monotonic() - started < timeout:
        try:
            message = client.game.receive(timeout=15)
        except ActivityError as error:
            if str(error) == "游戏状态查询超时":
                continue
            raise
        if observer is not None:
            observer(message)
        if mode == "actual_dealt_card_actions":
            try:
                board.observe(message)
                if board.phase == 2 and not board.doubled:
                    # GuanMgr's ordinary "不加倍" uses 0; tasks do not require
                    # volunteering a higher multiplier with the free balance.
                    client.game.send(75, [1, 18, 2, 10, 3, 2, 4, 0, 18, [1, 2]], business_write=True)
                    board.doubled = True
                selected = board.select()
                if selected is not None:
                    if board.trustee:
                        client.game.send(75, [1, 18, 2, 29, 3, 0, 18, [1, 1]], business_write=True)
                        cancelled = wait_target(lambda row: game_event(row) is not None and game_event(row).get("3") == 29
                            and game_event(row).get("5") == board.seat, timeout=15)["vals"]["6"]
                        if cancelled.get("4") != 0 or cancelled.get("6") != 0:
                            raise ActivityError("掼蛋服务端未确认取消托管")
                        board.trustee = False
                    positions = card_positions(board.hand, selected.cards, board.level)
                    client.game.send(75, [1, 18, 2, 10, 3, 1, 4, selected.type, 5, list(selected.cards),
                                          6, positions, 18, [1, 4]], business_write=True)
                    board.pending_cards = selected.cards
            except ActivityError as error:
                # An explicitly rejected/unsupported card action cannot become
                # a fabricated completion; official trustee finishes this live
                # server table, and the subsequent missions query decides credit.
                fallback_reason = str(error)
                client.progress("[响应] " + fallback_reason + "；当前真实牌局交给官方托管继续")
                mode = "official_server_trustee_after_card_rejection"
                trustee()
        else:
            values = game_event(message)
            if values is not None and values.get("3") == 13:
                board.result = values
        if time.monotonic() - last_progress >= 30:
            client.progress("[对局] 掼蛋真实牌局进行中；已确认出牌 %s 次，等待服务端结算" % board.accepted_card_plays)
            last_progress = time.monotonic()
    if board.result is None:
        raise ActivityError("掼蛋真实牌局尚未返回结算，保留已有牌局供下次恢复")
    settled = parse_round_result(board.result, client.user["mid"], board.seat)
    client.progress("[响应] 掼蛋真实对局已结算，当前用户金豆变动 %s" % settled["current_player"]["coin_delta"])
    client.game.send(75, [1, 18, 2, 3, 3, 0, 4, 0, 18, [1, 2]], business_write=True)
    left = wait_target(lambda row: game_event(row) is not None and game_event(row).get("3") == 3
        and str(game_event(row).get("6")) == str(client.user["mid"]), timeout=15)["vals"]["6"]
    if left.get("4") != 0:
        raise ActivityError("掼蛋结算后未确认离桌，未创建下一局")
    client.pending_game = False
    missions = client.missions(0)
    return {"room_id": board.room_id, "resumed": resumed, "mode": mode, "fallback_reason": fallback_reason,
            "actual_dealt_count": board.actual_dealt_count,
            "accepted_card_plays": board.accepted_card_plays, "accepted_passes": board.accepted_passes,
            "result": settled, "round_completed": True, "exit_confirmed": True,
            "elapsed_seconds": round(time.monotonic() - started, 2), "missions": missions,
            "free_grants": getattr(client, "free_grants", [])[grants_start:],
            "mail_gold_rewards": getattr(client, "mail_gold_rewards", [])[mail_start:]}
