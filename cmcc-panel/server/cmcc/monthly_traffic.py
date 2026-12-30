"""北京月月赢流量：通过活动 API 完成跳转任务，按服务端状态浇水和领奖。"""

import re
import time

from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError, TaskSummary, record_prize
from .bj_checkin import BJ_BASE, UA_IOS, get_bj_user_token
from .execution import NetworkFailure, progress_sink, request
from .module_result import integer
from .pacing import paced, pause

ENTRY = (BJ_BASE + "/cmcc_vact/task-tree/index.html"
         "?yx=1216915001&channelId=P00000100909")
TREE = "/task-system/lookFlowTreeSt"
TASKS = "/task-system/queryMyTaskListSt"
FRIENDS = "/task-system/queryMyFriendSt"
WATER = "/task-system/wateringSt"
SIGN_FRUIT = "/task-system/pickSign"
PICK = "/task-system/pickFruitSt"
COMPLETE = "/task-system/skipTaskToFinishSt"
CLAIM_TASK = "/task-system/getExperienceSt"
SETTLE = "/task-system/getTaskFruitSt"
CLAIM_STAGE = "/task-system/customStageTaskPrize/JT/TaskSystem"
READS = frozenset((TREE, TASKS, FRIENDS))
WRITES = frozenset((WATER, SIGN_FRUIT, PICK, COMPLETE, CLAIM_TASK, SETTLE, CLAIM_STAGE))
STAGES = {TREE: "查询月月赢流量小树和成熟果", TASKS: "查询月月赢流量任务及阶段奖励",
          FRIENDS: "查询月月赢流量已有好友", WATER: "给小树浇水", SIGN_FRUIT: "领取月月赢流量签到果",
          PICK: "摘取月月赢流量成熟果", COMPLETE: "提交月月赢流量跳转任务",
          CLAIM_TASK: "领取月月赢流量已达标任务奖励", SETTLE: "结算月月赢流量任务奖励果",
          CLAIM_STAGE: "领取月月赢流量已达标阶段奖励"}
# The official jump-task handler reports task_id before opening a normal
# destination URL. Type 103 reports the assistant launch through the same API.
# Type 13 needs a separate reward API and is excluded until it is connected.
SKIP_TASK_TYPES = frozenset((4, 6, 103))


class MonthlyTrafficApiError(ActivityError):
    def __init__(self, result):
        self.result = result
        super().__init__("月月赢流量服务端未确认成功（result=%s）" % result)


def _id(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9]\d{0,19}", str(value)):
        raise ActivityError("月月赢流量任务或果实 ID 格式不正确")
    return str(value)


def _state(value, values, label):
    if isinstance(value, bool) or str(value) not in values:
        raise ActivityError("月月赢流量" + label + "状态缺失或格式不正确")
    return str(value)


def _title(value, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > 200
            or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ActivityError("月月赢流量" + label + "名称格式不正确")
    return value.strip()


def tree_state(reply):
    if not isinstance(reply, dict) or not isinstance(reply.get("fruit_info"), list):
        raise ActivityError("月月赢流量小树未返回真实果实列表")
    fruits = {}
    for row in reply["fruit_info"]:
        if not isinstance(row, dict):
            raise ActivityError("月月赢流量果实列表格式不正确")
        identity = _id(row.get("id"))
        if identity in fruits:
            raise ActivityError("月月赢流量果实 ID 重复")
        fruits[identity] = {**row, "id": identity,
                            "status": _state(row.get("status"), {"0", "1", "2"}, "果实"),
                            "type": _state(row.get("type"), {"1", "2"}, "果实类型")}
    # The official TREE reply omits signFruit after pickSign; its UI only
    # offers a claim when signFruit > 0. Explicit values remain validated.
    sign_fruit = integer(reply["signFruit"], "待领签到能量果") if "signFruit" in reply else 0
    return {"fruits": fruits, "watering": integer(reply.get("wateringCount"), "可用浇水次数"),
            "sign_fruit": sign_fruit,
            "level": integer(reply.get("level"), "小树等级"),
            "experience": integer(reply.get("experience_next_current"), "当前经验值")}


def task_inventory(reply):
    if not isinstance(reply, dict) or not isinstance(reply.get("task_info"), list):
        raise ActivityError("月月赢流量未返回真实任务清单")
    tasks = {}
    for row in reply["task_info"]:
        if not isinstance(row, dict):
            raise ActivityError("月月赢流量任务列表格式不正确")
        identity = _id(row.get("id"))
        if identity in tasks:
            raise ActivityError("月月赢流量任务 ID 重复")
        task = {**row, "id": identity, "title": _title(row.get("title") or row.get("taskName"), "任务"),
                "status": _state(row.get("status"), {"1", "2", "3", "4"}, "任务")}
        value = row.get("taskType")
        if type(value) is not int:
            raise ActivityError("月月赢流量任务类型格式不正确")
        task["taskType"] = value
        task["exclusion_reason"] = (
            "真实邀请好友" if value in (2, 7, 8, 9, 10, 12) else
            "需通过企业微信添加好友" if value == 14 else
            "实际订购付费业务" if value == 3 and (
                row.get("businessIds") or re.search(r"订购|付费|充值|缴费", task["title"])) else None)
        tasks[identity] = task
    if integer(reply.get("size"), "服务端任务总数") != len(tasks):
        raise ActivityError("月月赢流量任务列表数量与服务端总数不一致")
    awards = reply.get("awardInfo")
    if not isinstance(awards, list):
        raise ActivityError("月月赢流量阶段奖励清单格式不正确")
    stages = {}
    for row in awards:
        if not isinstance(row, dict):
            raise ActivityError("月月赢流量阶段奖励清单格式不正确")
        name = _id(row.get("awardName"))
        if name in stages:
            raise ActivityError("月月赢流量阶段奖励标识重复")
        stages[name] = {**row, "awardName": name,
                        "stageNum": integer(row.get("stageNum"), "阶段任务门槛"),
                        "awardState": _state(row.get("awardState"), {"0", "1", "2"}, "阶段奖励")}
    return {"tasks": tasks, "stages": stages,
            "monthly_completed": integer(reply.get("curTaskNum"), "本月完成任务数")}


def friend_targets(reply):
    if (not isinstance(reply, dict) or not isinstance(reply.get("myuser"), dict)
            or not isinstance(reply.get("level_list"), list)
            or not isinstance(reply.get("not_level_list"), list)):
        raise ActivityError("月月赢流量未返回真实好友清单")
    own, rows = reply["myuser"], reply["level_list"]
    rank = integer(reply.get("rank"), "本人好友榜位置")

    def is_own(row):
        return any(own.get(key) not in (None, "") and row.get(key) == own[key]
                   for key in ("id", "friendCode", "s_misdn"))

    # The official roster includes the current user at rank (one-based).
    # Only friends with an existing tree can be helped; pick means ripe fruit.
    if (not 1 <= rank <= len(rows) or not isinstance(rows[rank - 1], dict)
            or not is_own(rows[rank - 1])):
        raise ActivityError("月月赢流量好友榜未确认自己的记录，未给其他小树浇水")
    targets, seen = [], set()
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ActivityError("月月赢流量好友记录格式不正确")
        if position == rank or is_own(row):
            continue
        if row.get("id") not in (None, ""):
            target = {"id": _id(row["id"])}
        else:
            code = row.get("friendCode")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", code):
                raise ActivityError("月月赢流量好友树标识格式不正确")
            target = {"friendCode": code}
        identity = tuple(target.items())
        if identity in seen:
            raise ActivityError("月月赢流量好友树记录重复")
        seen.add(identity)
        targets.append(target)
    return targets


class MonthlyTrafficClient:
    def __init__(self, app_token, phone, params, *, emit=print, progress=None, session=None):
        self.emit, self.progress = emit, progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.token = ""
        if not isinstance(params, dict) or not params:
            self.close()
            raise ActivityError("缺少月月赢流量当前账号设备档案")
        self.app_info = {"ver": 840, "version": "bjservice_ios_8.4.0", "os": "ios"}
        # The official page maps these native profile fields into window.appInfo.
        for source, dest in (("cid", "clientid"), ("imei", "imei"), ("sb", "sb"),
                             ("sv", "systemversion")):
            if isinstance(params.get(source), str):
                self.app_info[dest] = params[source]
        version = params.get("cv")
        if isinstance(version, str) and re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
            self.app_info.update(dotVersion=version, jtVersion=int(version.replace(".", "")))
        try:
            self.token = get_bj_user_token(app_token, phone, params, emit=self.progress,
                                            entry=ENTRY, label="月月赢流量")
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def close(self):
        self.token = ""
        self.app_info = {}
        self.session.close()

    def call(self, path, payload=None):
        if path not in READS | WRITES or not self.token:
            raise ActivityError("月月赢流量接口未核实或独立会话不可用")
        values = {**(payload or {}), "channel": "JT", "token": self.token,
                  "transactionid": str(int(time.time() * 1000))}
        method = "POST" if path == SIGN_FRUIT else "GET"
        options = {"headers": {"User-Agent": UA_IOS, "Referer": ENTRY,
                                "Content-Type": "application/json; charset=utf-8"},
                   "params": values, "timeout": 20, "allow_redirects": False}
        if method == "POST":
            options["json"] = {}
        try:
            response = request(self.session, method, BJ_BASE + path, stage=STAGES[path],
                               emit=self.progress, read_only=path in READS,
                               business_write=path in WRITES, **options)
        except NetworkFailure as failure:
            raise ActivityNetworkError(failure) from None
        if response.status_code != 200:
            raise ActivityError("月月赢流量接口 HTTP %s，请核对登录或活动状态" % response.status_code)
        try:
            reply = response.json()
        except Exception:
            raise ActivityError("月月赢流量返回非 JSON，活动协议可能已变化") from None
        if not isinstance(reply, dict):
            raise ActivityError("月月赢流量响应必须为对象")
        result = reply.get("result")
        if type(result) is bool or str(result) not in ({"0", "610"} if path == SETTLE else {"0"}):
            safe = str(result) if re.fullmatch(r"-?\d{1,8}", str(result)) else "未知"
            raise MonthlyTrafficApiError(safe)
        return reply

    def tree(self):
        return tree_state(self.call(TREE))

    def inventory(self):
        return task_inventory(self.call(TASKS, self.app_info))


    def friends(self):
        return friend_targets(self.call(FRIENDS))


def _report_prize(name, client, emit_prize):
    if emit_prize:
        emit_prize({"title": name, "amount": 0})
    else:
        record_prize({"prizeName": name}, client.emit)


def _record_energy(reply, client, *, amount_key="traffic_num", emit_prize=None):
    amount = integer(reply.get(amount_key), "本次已确认能量果")
    if amount > 0:
        _report_prize("月月赢流量 · %s能量果" % amount, client, emit_prize)
    return amount


def _task_current(client, identity):
    inventory = client.inventory()
    row = inventory["tasks"].get(identity)
    if row is None:
        raise ActivityError("月月赢流量操作后原任务记录消失，未确认本次完成")
    return inventory, row


def _unavailable_reason(task):
    if task["exclusion_reason"]:
        return task["exclusion_reason"]
    if task["status"] == "3":
        return None
    if task["status"] == "4":
        return "服务端当前不允许执行此任务"
    if task["taskType"] == 13:
        return "独立活动领奖 API 尚未接入"
    if task["status"] == "1" and task["taskType"] not in SKIP_TASK_TYPES | {11}:
        return "该任务类型的业务 API 尚未接入"
    return None


@paced("月月赢流量", kind="task")
def run_monthly_traffic(client, dry_run=False, *, emit_prize=None):
    before = inventory = client.inventory()
    tree = client.tree()
    scoped, excluded = {}, []
    for identity, task in inventory["tasks"].items():
        reason = _unavailable_reason(task)
        if reason:
            excluded.append(dict(task, exclusion_reason=reason))
        else:
            scoped[identity] = task

    def exclude(identity, task, reason):
        scoped.pop(identity, None)
        excluded.append(dict(task, exclusion_reason=reason))

    # An empty, validated roster is an unavailable prerequisite, not a failed
    # task. Recheck on every run so new friends restore the API task naturally.
    friends, friend_error = None, None
    friend_tasks = [task for task in scoped.values()
                    if task["taskType"] == 11 and task["status"] == "1"]
    if friend_tasks:
        try:
            friends = client.friends()
        except ActivityError as error:
            friend_error = error
        else:
            if not friends:
                for task in friend_tasks:
                    exclude(task["id"], task, "当前无可帮助浇水的好友")
    if dry_run:
        done = sum(task["status"] == "3" for task in scoped.values())
        result = TaskSummary("月月赢流量：只读检查；任务 %s/%s；当前可浇水 %s 次；待领签到果 %s；成熟果 %s；本月完成任务 %s" % (
            done, len(scoped), tree["watering"], tree["sign_fruit"],
            sum(row["status"] == "1" for row in tree["fruits"].values()),
            inventory["monthly_completed"]))
        result.task_count, result.completed_count, result.reported_prize_count = len(scoped), done, 0
        result.excluded_count, result.excluded_tasks = len(excluded), excluded
        result.raw_internal_tasks = list(before["tasks"].values())
        if friend_error:
            raise friend_error
        return result

    watered = helped = picked = energy = stages = energy_prizes = 0
    errors = []
    picked_ids = set()

    def perform(path, payload, read_back, confirmed):
        reply, uncertain = None, None
        pause(STAGES[path], emit=client.progress)
        try:
            reply = client.call(path, payload)
        except ActivityNetworkError as error:
            uncertain = error
            client.progress("[复查] 月月赢流量写请求中断，先查询状态，未重复提交")
        try:
            latest = read_back()
        except ActivityError:
            if uncertain:
                raise uncertain
            raise
        if not confirmed(latest):
            if uncertain:
                raise uncertain
            raise ActivityError(STAGES[path] + "后服务端状态未确认，未重复提交")
        if uncertain:
            raise ActivityError(STAGES[path] + "状态已变化，奖品响应待核验，未重复提交")
        return reply, latest

    def collect_ripe():
        nonlocal tree, picked, energy, energy_prizes
        # Snapshot each batch once; never revisit a fruit ID picked during
        # this run even if the server immediately starts a new fruit cycle.
        ripe = [row for row in tree["fruits"].values()
                if row["status"] == "1" and row["id"] not in picked_ids]
        for fruit in ripe:
            tree = client.tree()
            current = tree["fruits"].get(fruit["id"])
            if current is None or current["status"] != "1":
                continue
            picked_ids.add(fruit["id"])
            reply, tree = perform(PICK, {"id": fruit["id"], "type": fruit["type"]}, client.tree,
                                  lambda latest: fruit["id"] not in latest["fruits"]
                                  or latest["fruits"][fruit["id"]]["status"] != "1")
            picked += 1
            amount = _record_energy(reply, client, emit_prize=emit_prize)
            energy += amount
            energy_prizes += int(amount > 0)

    if tree["watering"] > 0:
        count = tree["watering"]
        _, tree = perform(WATER, {}, client.tree, lambda latest: latest["watering"] == count - 1)
        watered = 1
    if tree["sign_fruit"] > 0:
        reply, tree = perform(SIGN_FRUIT, {}, client.tree, lambda latest: latest["sign_fruit"] == 0)
        amount = _record_energy(reply, client, emit_prize=emit_prize)
        energy += amount
        energy_prizes += int(amount > 0)
    collect_ripe()

    for identity in list(scoped):
        inventory, task = _task_current(client, identity)
        if task["status"] == "3":
            continue
        if task["status"] == "4":
            exclude(identity, task, "服务端当前不允许执行此任务")
            continue
        try:
            if task["status"] == "1":
                if task["taskType"] == 11:
                    if friend_error:
                        raise friend_error
                    if friends is None:
                        friends = client.friends()
                    if not friends:
                        exclude(identity, task, "当前无可帮助浇水的好友")
                        continue
                    # Type 11's skip call marks entry; real watering must
                    # advance the task before its reward can be claimed.
                    _, pair = perform(COMPLETE, {"task_id": identity},
                                      lambda: _task_current(client, identity),
                                      lambda latest: latest[1]["status"] in ("1", "2", "3"))
                    inventory, task = pair
                    for friend in friends:
                        if task["status"] != "1":
                            break
                        tree_state(client.call(TREE, friend))
                        client.progress("[好友浇水] 通过活动 API 帮助已有好友")
                        try:
                            _, pair = perform(WATER, friend,
                                              lambda: _task_current(client, identity),
                                              lambda latest: latest[1]["status"] in ("2", "3"))
                        except MonthlyTrafficApiError as error:
                            if error.result != "-102":
                                raise
                            inventory, task = _task_current(client, identity)
                            client.progress("[好友浇水] 该好友今日已帮助，查询下一位已有好友")
                            continue
                        inventory, task = pair
                        helped += 1
                    if task["status"] == "1":
                        exclude(identity, task, "已有好友今日均已帮助，当前无法再次浇水")
                        continue
                    if task["status"] == "4":
                        exclude(identity, task, "服务端当前不允许执行此任务")
                        continue
                elif task["taskType"] not in SKIP_TASK_TYPES:
                    exclude(identity, task, "该任务类型的业务 API 尚未接入")
                    continue
                else:
                    client.progress("[任务] %s：通过活动 API 提交跳转任务" % task["title"])
                    _, pair = perform(COMPLETE, {"task_id": identity},
                                      lambda: _task_current(client, identity),
                                      lambda latest: latest[1]["status"] in ("2", "3"))
                    inventory, task = pair
            if task["status"] == "2":
                # Type 13 uses the underlying native prize page, not the
                # generic experience reward endpoint.
                if task["taskType"] == 13:
                    exclude(identity, task, "独立活动领奖 API 尚未接入")
                    continue
                _, pair = perform(CLAIM_TASK, {"task_id": identity},
                                  lambda: _task_current(client, identity),
                                  lambda latest: latest[1]["status"] == "3")
                inventory, task = pair
        except ActivityNetworkError:
            # Any write with an unresolved result stops this activity.
            # Neither remaining tasks nor a later authentication retry
            # should replay a possibly accepted business operation.
            raise
        except ActivityError as error:
            errors.append("%s：%s" % (task["title"], error))
            client.progress("[待完成] " + errors[-1])

    inventory = client.inventory()
    new_tasks = sum(task["status"] == "3" and before["tasks"][identity]["status"] != "3"
                    for identity, task in inventory["tasks"].items() if identity in scoped)
    if new_tasks:
        tree_before = client.tree()
        pause(STAGES[SETTLE], emit=client.progress)
        try:
            reply = client.call(SETTLE, client.app_info)
        except ActivityNetworkError as error:
            client.progress("[复查] 任务奖励果结算响应中断，查询小树状态，未重复结算")
            try:
                client.tree()
            except ActivityError:
                pass
            raise error
        tree = client.tree()
        if str(reply["result"]) == "0":
            changed = (tree["level"] > tree_before["level"] or tree["experience"] > tree_before["experience"]
                       or set(tree["fruits"]) - set(tree_before["fruits"]))
            if not changed:
                errors.append("任务奖励果结算响应成功，树或经验状态尚未确认，未计新增奖励")
            else:
                client.progress("[确认] 月月赢流量任务奖励结算后树或经验状态已变化")
                collect_ripe()
    for previous_stage in sorted(inventory["stages"].values(), key=lambda item: item["stageNum"]):
        inventory = client.inventory()
        stage = inventory["stages"].get(previous_stage["awardName"])
        if stage is None:
            raise ActivityError("月月赢流量阶段奖励记录消失，未重复领取")
        if stage["awardState"] != "1" or inventory["monthly_completed"] < stage["stageNum"]:
            continue
        reply, inventory = perform(CLAIM_STAGE, {"awardName": stage["awardName"]}, client.inventory,
                                   lambda latest: latest["stages"].get(stage["awardName"], {}).get("awardState") == "2")
        prize_rows = reply.get("prizelist")
        if not isinstance(prize_rows, list) or not prize_rows or any(not isinstance(row, dict) for row in prize_rows):
            raise ActivityError("月月赢流量阶段奖励状态已领取，奖品明细待核验")
        for row in prize_rows:
            name = _title(row.get("prizeName") or row.get("prizeDesc"), "阶段奖品")
            _report_prize(name, client, emit_prize)
            stages += 1

    inventory = client.inventory()
    missing = set(scoped) - set(inventory["tasks"])
    if missing:
        errors.append("末尾任务清单缺少 %s 项，完成状态待核实" % len(missing))
    done = sum(inventory["tasks"].get(identity, {}).get("status") == "3" for identity in scoped)
    pending = len(scoped) - done
    text = ("月月赢流量：任务 %s/%s；本次完成 +%s；本次浇水 +%s；摘成熟果 %s；"
            "本次确认能量果 +%s；阶段奖励 +%s；本月完成任务 %s" %
            (done, len(scoped), new_tasks, watered, picked, energy, stages, inventory["monthly_completed"]))
    if helped:
        text += "；好友浇水 +%s" % helped
    if pending:
        text += "；待完成 %s 项" % pending
    if errors:
        text += "；" + "；".join(errors[:8])
    result = TaskSummary(text, failed_count=pending + len(errors))
    result.task_count, result.completed_count = len(scoped), done
    result.reported_prize_count = stages + energy_prizes
    result.excluded_count, result.excluded_tasks = len(excluded), excluded
    result.raw_internal_tasks = list(before["tasks"].values())
    return result
