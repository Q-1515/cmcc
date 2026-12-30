"""Numeric-only official mail attachments and one verified ordinary Gold claim.

Mail bodies and receipt messages are never inspected or copied. Attachment
offers alone are not awards: fresh claimed state and an actual Pipe Gold
notification must both confirm the single submitted mail ID.
"""

import hashlib
import json
import re

from .activities import ActivityError


MAIL_LIST_ROUTE = [5, 1]
MAIL_GOLD_ROUTE = [5, 2]
MAIL_GOLD_SOURCE = "guandan_mail_gold"
MAIL_GOLD_MARKER = "[[GUANDAN_MAIL_GOLD]] "


def checked_mail_int(value, label, minimum=0, maximum=10**12):
    # 服务端部分版本用字符串回传数字字段（如 "0"/"1"），统一转成整数再校验
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,12}", value.strip()):
        value = int(value.strip())
    if type(value) is not int or not minimum <= value <= maximum:
        raise ActivityError("掼蛋邮件" + label + "格式未核实")
    return value


def mail_id_number(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,12}", value):
        value = int(value)
    return checked_mail_int(value, "ID", 1)


def _numeric_slot(row):
    # Only slot0 is accessed. Even a malformed/unparseable slot1 is irrelevant.
    if isinstance(row, list) and len(row) == 2:
        return row[0]
    if isinstance(row, dict) and len(row) == 2:
        if set(row) == {"0", "1"}:
            return row["0"]
        if all(type(key) is int for key in row) and set(row) == {0, 1}:
            return row[0]
    raise ActivityError("掼蛋邮件数字附件槽位格式未核实")


def parse_mail_attachments(values):
    """NotifyArea Mail.List parses Lo[0]; Lo[1] contains private mail text."""
    if (not isinstance(values, dict) or values.get("2") != 33
            or values.get("3") != MAIL_LIST_ROUTE):
        raise ActivityError("掼蛋邮件附件清单路由不匹配")
    collection = values.get("4")
    if isinstance(collection, dict):
        if any(not (type(key) is int and key >= 0 or isinstance(key, str)
                    and re.fullmatch(r"[0-9]{1,13}", key)) for key in collection):
            raise ActivityError("掼蛋邮件附件清单索引未核实")
        rows = collection.values()
    elif isinstance(collection, list):
        rows = collection
    else:
        raise ActivityError("掼蛋邮件附件清单结构未核实")
    if len(collection) > 1000:
        raise ActivityError("掼蛋邮件附件清单数量超出有效范围")
    result, seen = [], set()
    for raw in rows:
        payload = _numeric_slot(raw)
        if not isinstance(payload, str) or len(payload) > 50000:
            raise ActivityError("掼蛋邮件数字附件正文格式未核实")
        try:
            numbers = json.loads(payload)
        except (TypeError, ValueError):
            raise ActivityError("掼蛋邮件数字附件清单未解析") from None
        if not isinstance(numbers, list) or len(numbers) > 210:
            raise ActivityError("掼蛋邮件数字附件字段格式未核实")
        position = 0

        def take(label, minimum=0, maximum=10**12):
            nonlocal position
            if position >= len(numbers):
                raise ActivityError("掼蛋邮件数字附件字段被截断")
            value = checked_mail_int(numbers[position], label, minimum, maximum)
            position += 1
            return value

        version = take("版本", 1, 4)
        game_id = take("游戏 ID") if version >= 3 else None
        # 附件状态 0=可领取 1=已领取 2=无附件纯文本系统邮件（如托管包赔提示）
        mail_id, state, attachment = take("ID", 1), take("阅读状态", maximum=1), take("附件状态", maximum=4)
        ids = [take("奖励道具 ID", 1) for _ in range(take("道具数量", maximum=100))]
        counts = [take("奖励数量") for _ in range(take("数量字段数", maximum=100))]
        model = take("模板 ID")
        sort_time = take("排序时间") if position < len(numbers) else None
        if position != len(numbers) or len(ids) != len(counts) or mail_id in seen:
            raise ActivityError("掼蛋邮件数字附件清单存在重复或未解析字段")
        seen.add(mail_id)
        items = [{"id": item_id, "num": counts[index]} for index, item_id in enumerate(ids)]
        gold_only = bool(items) and all(item["id"] == 20001 and item["num"] > 0 for item in items)
        result.append({"mail_id": mail_id, "mail_id_hash": hashlib.sha256(str(mail_id).encode()).hexdigest(),
                       "version": version, "game_id": game_id, "mail_state": state,
                       "attachment_state": attachment, "model_id": model, "sort_time": sort_time,
                       "items": items, "gold_only": gold_only, "claimed": attachment == 1,
                       "can_claim": attachment == 0 and gold_only})
    return result


def numeric_mail_receipt(values):
    """Copy only the actual safe numeric fields; never access info field7."""
    if not isinstance(values, dict):
        raise ActivityError("掼蛋邮件领取回执结构未核实")
    receipt = {}
    for key in ("2", "3", "4", "5", "6"):
        if key not in values:
            continue
        value = values[key]
        if key == "3":
            if not isinstance(value, list) or len(value) != 2:
                raise ActivityError("掼蛋邮件领取回执路由格式未核实")
            value = [checked_mail_int(part, "回执路由") for part in value]
        elif value is not None:
            if key == "4" and type(value) is bool:
                pass
            elif type(value) is int:
                checked_mail_int(value, "回执字段", -10**12)
            elif key in ("5", "6") and isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,13}", value):
                checked_mail_int(int(value), "回执字段", -10**12)
            else:
                raise ActivityError("掼蛋邮件领取回执数字字段未核实")
        receipt[key] = value
    return receipt


def parse_mail_gold_receipt(values, mail_id):
    receipt = numeric_mail_receipt(values)
    success = receipt.get("4")
    if (receipt.get("2") != 33 or receipt.get("3") != MAIL_GOLD_ROUTE
            or not (success is True or type(success) is int and success == 1)
            or mail_id_number(receipt.get("5")) != mail_id_number(mail_id)):
        raise ActivityError("掼蛋邮件未返回当前 ID 的普通成功回执")
    # Field6 is the real code, if supplied. Its success value is not guessed.
    return receipt


def _wallet(client):
    user, state = client.user, client.state
    if not isinstance(user, dict) or not isinstance(state, dict):
        raise ActivityError("掼蛋邮件当前认证用户未核实")
    user_id = checked_mail_int(user.get("mid"), "认证用户 ID", 1)
    if str(state.get("1")) != str(user_id):
        raise ActivityError("掼蛋邮件钱包未绑定当前认证用户")
    wallet = client.wallet_snapshot()
    if not isinstance(wallet, dict) or wallet.get("source") not in (
            "authenticated_user_data", "official_pipe_gold"):
        raise ActivityError("掼蛋邮件当前钱包来源未核实")
    return {"gold": checked_mail_int(wallet.get("gold"), "当前金豆"),
            "gem": checked_mail_int(wallet.get("gem"), "当前钻石"),
            "revision": checked_mail_int(wallet.get("revision"), "正式钱包通知序号"),
            "source": wallet["source"]}


def _claim_guard(client):
    for name in ("mail_gold_unconfirmed", "cumulative_sign_unconfirmed", "free_grants_unconfirmed"):
        if getattr(client, name, None) is not False:
            raise ActivityError("掼蛋此前奖励写入尚未核验；停止执行且未重复领取邮件")
    if getattr(client, "pending_game", None) is not False:
        raise ActivityError("掼蛋邮件金豆仅用于当前无牌局且普通房间金豆不足")
    if not isinstance(getattr(client, "mail_gold_rewards", None), list):
        raise ActivityError("掼蛋邮件领取审计状态未核实")


def _mail_request(client, route, extra, *, business_write=False, observer=None):
    client.game.send(45, [1, 33, 2, route] + extra, business_write=business_write)

    def matches(message):
        outer = message.get("vals", {})
        inner = outer.get("6") if isinstance(outer, dict) else None
        return (message.get("evt") == 75 and outer.get("1") == 45
                and isinstance(inner, dict) and inner.get("3") == route)

    return client.game.wait(matches, observer=observer or client.observe_wallet)["vals"]["6"]


def query_mail_attachments(client, *, observer=None):
    _wallet(client)
    client.progress("[步骤] 查询掼蛋官方邮箱数字附件奖励")
    return parse_mail_attachments(_mail_request(client, MAIL_LIST_ROUTE, [3, 20], observer=observer))


def _same_attachment(before, after):
    return (all(before[key] == after[key] for key in ("mail_id", "version", "game_id", "model_id"))
            and sorted((item["id"], item["num"]) for item in before["items"])
            == sorted((item["id"], item["num"]) for item in after["items"]))


def claim_current_mail_gold(client, *, minimum_gold=4000):
    """Claim at most one current pure-Gold mail, only to fund an ordinary room."""
    from .guandan import game_item_prize, parse_wallet_notification

    minimum_gold = checked_mail_int(minimum_gold, "普通房间最低金豆", 1)
    _claim_guard(client)
    if _wallet(client)["gold"] >= minimum_gold:
        return None
    rows = client.query_mail_attachments()
    _claim_guard(client)
    before = _wallet(client)
    if before["gold"] >= minimum_gold:
        return None
    candidates = [row for row in rows if row["can_claim"] and not row["claimed"] and row["gold_only"]]
    if not candidates:
        client.progress("[响应] 掼蛋当前邮箱未确认可领取的全金豆附件")
        return None
    row = min(candidates, key=lambda item: item["mail_id"])
    gold = checked_mail_int(sum(item["num"] for item in row["items"]), "附件金豆总量", 1)
    expected_gold = checked_mail_int(before["gold"] + gold, "领取后金豆", 1)
    items = [{"id": 20001, "num": gold}]
    record = {"source": MAIL_GOLD_SOURCE, "mail_id": row["mail_id"], "mail_id_hash": row["mail_id_hash"],
              "minimum_gold": minimum_gold, "query": row, "receipt": None,
              "attachment_after": None, "expected_items": items, "items": [],
              "attachment_verified": False, "wallet_before": before, "wallet_after": None,
              "wallet_notifications": [], "wallet_verified": False,
              "status": "unconfirmed", "write_attempted": True, "business_task_credit": False}
    client.mail_gold_rewards.append(record)
    client.mail_gold_unconfirmed = True

    def observe(message):
        client.observe_wallet(message)
        notification = parse_wallet_notification(message)
        if notification is not None:
            current = _wallet(client)
            if (current["source"] != "official_pipe_gold" or current["gold"] != notification["gold"]
                    or current["gem"] != notification["gem"]):
                raise ActivityError("掼蛋邮件实际钱包通知与当前用户钱包不一致")
            raw = message["vals"]["6"]["4"]
            record["wallet_notifications"].append({
                "receipt": {"evt": 75, "vals": {"1": 45, "6": {"2": 50, "3": 1, "4": raw[:2]}}},
                "wallet": current})

    def wallet_confirmed():
        current = _wallet(client)
        return (current["source"] == "official_pipe_gold" and current["revision"] > before["revision"]
                and current["gold"] == expected_gold and current["gem"] == before["gem"]
                and any(update["wallet"] == current for update in record["wallet_notifications"]))

    stage = "领取回执"
    try:
        client.progress("[步骤] 领取掼蛋官方邮件金豆附件（单封普通领取，无广告）")
        reply = _mail_request(client, MAIL_GOLD_ROUTE, [4, str(row["mail_id"])],
                              business_write=True, observer=observe)
        record["receipt"] = numeric_mail_receipt(reply)
        parse_mail_gold_receipt(reply, row["mail_id"])
        stage = "附件领取状态"
        fresh = client.query_mail_attachments(observer=observe)
        after = [item for item in fresh if item["mail_id"] == row["mail_id"]]
        record["attachment_after"] = after[0] if len(after) == 1 else None
        if len(after) != 1 or not after[0]["claimed"] or after[0]["can_claim"] or not _same_attachment(row, after[0]):
            raise ActivityError("掼蛋邮件最新数字附件未确认当前 ID 已领取")
        record["attachment_after"], record["attachment_verified"] = after[0], True
        stage = "正式钱包到账"
        if not wallet_confirmed():
            client.game.wait(lambda message: wallet_confirmed(), observer=observe)
        record["wallet_after"] = _wallet(client)
        if not wallet_confirmed():
            raise ActivityError("掼蛋邮件金豆与正式钱包增量未确认")
    except Exception:
        # Neither private mail text nor server info/error text enters the audit.
        try:
            record["wallet_after"] = _wallet(client)
        except Exception:
            record["wallet_after"] = None
        record["error"] = "掼蛋邮件" + stage + "未核验"
        client.emit(MAIL_GOLD_MARKER + json.dumps(record, ensure_ascii=False))
        raise ActivityError("掼蛋邮件金豆领取结果待复查：%s；停止执行且未重复领取" % record["error"]) from None
    record["items"], record["wallet_verified"], record["status"] = items, True, "confirmed"
    client.mail_gold_unconfirmed = False
    client.emit(MAIL_GOLD_MARKER + json.dumps(record, ensure_ascii=False))
    client.progress("[响应] 掼蛋官方邮件金豆已核验：金豆 %s → %s" % (before["gold"], expected_gold))
    prize = game_item_prize("掼蛋官方邮件金豆附件", items, MAIL_GOLD_SOURCE)
    if client.prize_sink is not None:
        client.prize_sink(prize)
    else:
        client.emit("[[PRIZE]] " + json.dumps(prize, ensure_ascii=False))
    return record
