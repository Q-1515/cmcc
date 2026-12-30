"""Official AI-helper H5 authentication and verified, free cloud task flows.

The H5 uses its own thirdlogin credential, never the activity JWT or the
personal-file token. This client reports a real Web source channel.
"""

import base64
import datetime
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
import uuid

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError, today_cn
from .execution import NetworkFailure, progress_sink, request
from .pacing import paced

USER_LOGIN = "https://user-njs.yun.139.com/user/thirdlogin"
BASE = "https://ai.yun.139.com/api/outer"
ENTRY = "https://yun.139.com/ai-helper/"
H5_VERSION = "2.3.5"
SOURCE_CHANNEL = "10104"
DEVICE_INFO = "||36|2.3.5|chrome|120|||windows 10||zh-CN|||"
LOGIN_DATA_KEY = b"qPqDw263XgFgL3u8"
CONFIG = "/assistant/chat/config/get"
ACCREDIT = "/assistant/accredit/get"
PROTOCOL = "/assistant/accredit/protocol/get"
POLL = "/assistant/chat/v2/pollingUpdate"
HISTORY = "/assistant/chat/v2/list"
CONTENT = "/assistant/chat/v2/contentList"
KNOWLEDGE_PREFIX = "/assistant/knowledge/personal/v2"
SQUARE = KNOWLEDGE_PREFIX + "/square/list"
JOIN_STATUS = KNOWLEDGE_PREFIX + "/base/share/get"
BASE_LIST = KNOWLEDGE_PREFIX + "/base/list"
JOIN = KNOWLEDGE_PREFIX + "/base/share/join"
CHAT = "/assistant/chat/v2/add"
READ_PATHS = frozenset((CONFIG, ACCREDIT, PROTOCOL, POLL, HISTORY, CONTENT,
                        SQUARE, JOIN_STATUS, BASE_LIST))
TZ = datetime.timezone(datetime.timedelta(hours=8))
CHECK_PROMPT = "云盘脚本功能验证（%s）：请只回复“测试成功”。"


class CloudTaskUnavailable(ActivityError):
    """Verified lack of eligibility before any new business request."""


def _period(task):
    if not isinstance(task, dict) or type(task.get("id")) is not int or task["id"] not in (609, 547):
        raise ActivityError("未核验的云盘AI任务")
    day = today_cn()
    if not re.fullmatch(r"\d{8}", day):
        raise ActivityError("云盘AI任务日期格式不正确")
    limit = task.get("limitType")
    if limit == "MONTH":
        return day[:6]
    if limit == "DAY":
        return day
    if limit == "EVER":
        return "ever"
    raise ActivityError("云盘AI任务周期尚未核验，未执行")


def _input_time():
    current = datetime.datetime.now(TZ)
    return current.strftime("%Y-%m-%dT%H:%M:%S.") + "%02d" % (current.microsecond // 10000) + "+08:00"


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_journal(marker, data, *, exclusive=False):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    temporary = None
    try:
        if exclusive:
            descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
        else:
            temporary = marker.with_suffix(".tmp-" + secrets.token_hex(6))
            with temporary.open("x", encoding="utf-8") as target:
                temporary.chmod(0o600)
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, marker)
        _sync_directory(marker.parent)
    except FileExistsError:
        raise ActivityError("本周期云盘AI任务已有请求记录，未并发重复执行") from None
    except OSError:
        raise ActivityError("云盘AI任务防重记录未完整保存，保留待核对状态，未重复执行") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise ActivityError(label + "格式不正确")
    return value


def _secret(value, label):
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "\r\n"):
        raise ActivityError(label + "格式不正确")
    return value


class CloudAiClient:
    def __init__(self, app_token, phone, params, *, emit=print, progress=None, session=None, state_dir=None):
        if not isinstance(phone, str) or not re.fullmatch(r"1\d{10}", phone):
            raise ActivityError("云盘AI助手账号格式不正确")
        self.progress = progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.session.cookies.clear()
        self.account = phone
        self.user_id = ""
        self._state_dir = Path(state_dir) if state_dir is not None else Path(__file__).resolve().parents[2] / "data" / "cloud-ai"
        self.headers = {"Accept": "application/json", "Content-Type": "application/json;charset=UTF-8",
                        "Origin": "https://yun.139.com", "Referer": ENTRY,
                        "x-yun-api-version": "v1", "x-yun-app-channel": "101",
                        "x-yun-client-info": DEVICE_INFO, "x-DeviceInfo": DEVICE_INFO}
        try:
            native = native_data.query_cloud_ticket(app_token, phone, params)
            ticket = _secret(native.get("token") if isinstance(native, dict) else None,
                             "云盘AI助手统一认证票据")
            self._login(ticket)
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.headers.pop("Authorization", None)
        self.account = self.user_id = ""
        self.session.cookies.clear()
        self.session.close()

    def _login(self, ticket):
        # RF -> WL -> BL calls UserDomain directly, with passTmpTicker and
        # without RSA or whole-request coolFlag encryption.
        body = {"cpid": "255", "puzzleCodePivotal": "CREATPUZZLE03F9A",
                "userZonePivotal": "qPqDw263XgFgL3u8", "clienttype": "937",
                "coolFlagPivotal": "h7DLzCTAjn+altjy2a9E9FSt7AC6pmx1",
                "coolFlagTerminalType": "3", "dycpwd": ticket, "loginStyle": "passTmpTicker",
                "extInfo": {"ifOpenAccount": 0}, "pintype": "13", "clientCode": "10805"}
        headers = {"Accept": "application/json", "Content-Type": "application/json;charset=UTF-8",
                   "Origin": "https://yun.139.com", "Referer": ENTRY, "x-MM-Source": "001",
                   "x-NetType": "", "x-huawei-channelSrc": "10000023", "x-DeviceInfo": DEVICE_INFO,
                   "x-yun-tid": str(uuid.uuid4())}
        result = self._send(USER_LOGIN, body, "登录官方云盘AI助手H5", read_only=False,
                            business_write=False, headers=headers)
        if not isinstance(result, str):
            raise ActivityError("云盘AI助手登录响应不是官方加密账户信息")
        try:
            raw = AES.new(LOGIN_DATA_KEY, AES.MODE_ECB).decrypt(bytes.fromhex(result))
            account = json.loads(unpad(raw, 16))
        except Exception:
            raise ActivityError("云盘AI助手登录账户信息无法解密") from None
        if not isinstance(account, dict) or account.get("account") != self.account:
            raise ActivityError("云盘AI助手登录返回账号与当前号码不一致")
        token = _secret(account.get("authToken"), "云盘AI助手会话")
        self.user_id = _identifier(account.get("userDomainId"), "云盘AI助手用户编号")
        self.headers["Authorization"] = "Basic " + base64.b64encode(
            ("mobile:" + self.account + ":" + token).encode()).decode()

    def _send(self, url, payload, stage, *, read_only, headers, business_write=None):
        business_write = not read_only if business_write is None else business_write
        try:
            response = request(self.session, "POST", url, stage=stage, emit=self.progress,
                               read_only=read_only, business_write=business_write, json=payload,
                               headers=headers, timeout=25, allow_redirects=False)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200:
            raise ActivityError(stage + " HTTP %s" % response.status_code)
        try:
            result = response.json()
        except Exception:
            raise ActivityError(stage + "返回非 JSON") from None
        if not isinstance(result, dict) or result.get("success") is not True or result.get("code") != "0000":
            code = result.get("code") if isinstance(result, dict) else None
            safe = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", code) else "未知"
            raise ActivityError(stage + "未获官方成功确认（code=%s）" % safe)
        return result.get("data")

    def _request(self, path, payload, *, read_only=True):
        if not (read_only is True and path in READ_PATHS or read_only is False and path == JOIN):
            raise ActivityError("未核验的云盘AI助手接口，未发送请求")
        if path == JOIN and (not isinstance(payload, dict) or set(payload) != {"sourceChannel", "userId", "baseId"}
                or payload.get("sourceChannel") != SOURCE_CHANNEL or payload.get("userId") != self.user_id):
            raise ActivityError("云盘知识库加入请求与官方页面不一致，未发送")
        headers = {**self.headers, "x-yun-tid": str(uuid.uuid4())}
        if path == CONFIG:
            headers.update({"x-yun-api-version": "v2", "x-yun-app-channel": SOURCE_CHANNEL})
        return self._send(BASE + path, payload, "加入真实公开云盘知识库" if path == JOIN else "查询官方云盘AI助手状态",
                          read_only=read_only, headers=headers)

    def _identity(self, extra=None):
        value = {"sourceChannel": SOURCE_CHANNEL, "userId": self.user_id}
        if extra:
            if any(key in extra for key in ("sourceChannel", "userId")):
                raise ActivityError("云盘AI助手请求不能覆盖当前账号或真实来源")
            value.update(extra)
        return value

    def config(self):
        result = self._request(CONFIG, self._identity())
        if not isinstance(result, dict) or not isinstance(result.get("modelList"), list):
            raise ActivityError("云盘AI助手模型配置格式不正确")
        return result

    def accredit(self):
        result = self._request(ACCREDIT, {"sourceBusiness": 1})
        if (not isinstance(result, dict) or type(result.get("authStatus")) is not int
                or result["authStatus"] not in (0, 1)):
            raise ActivityError("云盘AI助手授权状态格式不正确")
        return result

    def square(self):
        result = self._request(SQUARE, self._identity())
        if not isinstance(result, dict) or not isinstance(result.get("list"), list):
            raise ActivityError("云盘知识库广场列表格式不正确")
        return result

    def join_status(self, base_id):
        result = self._request(JOIN_STATUS, self._identity({"baseId": _identifier(base_id, "知识库编号")}))
        if not isinstance(result, dict) or type(result.get("isJoined")) is not bool:
            raise ActivityError("云盘知识库加入状态格式不正确")
        return result

    def joined_bases(self):
        """Read the official joined-base list without changing chat selections."""
        values, cursor, seen = [], None, set()
        for _ in range(10):
            result = self._request(BASE_LIST, self._identity({"baseType": 2,
                "pageInfo": {"pageCursor": cursor, "pageSize": 30, "needTotalCount": 1}}))
            if not isinstance(result, dict) or "baseList" not in result:
                raise ActivityError("云盘已加入知识库列表格式不正确")
            rows = result["baseList"]
            # The official UI normalizes data.baseList || []. A live empty
            # account returns explicit null for baseList, counts and cursor.
            if rows is None:
                if ("nextPageCursor" not in result or result["nextPageCursor"] is not None
                        or "totalCount" not in result or result["totalCount"] is not None):
                    raise ActivityError("云盘空知识库列表与官方空状态不一致")
                rows = []
            if not isinstance(rows, list):
                raise ActivityError("云盘已加入知识库列表格式不正确")
            for row in rows:
                if not isinstance(row, dict):
                    raise ActivityError("云盘已加入知识库记录格式不正确")
                base_id = _identifier(row.get("baseId"), "已加入知识库编号")
                if any(item.get("baseId") == base_id for item in values):
                    raise ActivityError("云盘已加入知识库记录重复")
                values.append(row)
            cursor = result.get("nextPageCursor")
            if not cursor:
                return values
            if not isinstance(cursor, str) or cursor in seen:
                raise ActivityError("云盘已加入知识库翻页状态不正确")
            seen.add(cursor)
        raise ActivityError("云盘已加入知识库超过核验页数，未执行新加入")

    def _journal(self, task, *, create_directory=True):
        period = _period(task)
        if create_directory:
            try:
                self._state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                # Sync ancestors too if this run or a competing process created
                # the state directory before a crash.
                for directory in (self._state_dir, *self._state_dir.parents):
                    _sync_directory(directory)
            except OSError:
                raise ActivityError("云盘AI任务防重目录无法完整保存，未执行") from None
        identity = hashlib.sha256((self.account + ":" + str(task["id"]) + ":" + period).encode()).hexdigest()[:32]
        marker = self._state_dir / (identity + ".json")
        if marker.is_symlink():
            raise ActivityError("云盘AI任务记录不是普通文件，未执行")
        if not marker.exists():
            return marker, {"task_id": task["id"], "period": period, "state": "dispatch_started"}, False
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:
            raise ActivityError("云盘AI任务请求记录无法核验，未重复执行") from None
        if not isinstance(data, dict) or data.get("task_id") != task["id"] or data.get("period") != period:
            raise ActivityError("云盘AI任务请求记录周期或身份不一致，未重复执行")
        return marker, data, True

    @staticmethod
    def _free_model(config):
        rows = config.get("modelList")
        if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
            raise ActivityError("云盘AI助手未返回可核验的模型")
        if any(type(row.get("defaultMode")) is not int or row["defaultMode"] not in (0, 1) for row in rows):
            raise ActivityError("云盘AI助手默认模型状态格式不正确")
        defaults = [row for row in rows if type(row.get("defaultMode")) is int and row["defaultMode"] == 1]
        if len(defaults) > 1:
            raise ActivityError("云盘AI助手默认模型重复，未发送对话")
        model = defaults[0] if defaults else rows[0]
        if type(model.get("paid")) is not bool:
            raise ActivityError("云盘AI助手当前默认模型未确认免费，未发送对话")
        _identifier(model.get("modelType"), "云盘AI模型编号")
        if type(model.get("maxInputLength")) is not int or model["maxInputLength"] <= 0:
            raise ActivityError("云盘AI助手模型输入限制格式不正确")
        for field in ("enableNetworkSearch", "enableSetThinking"):
            if type(model.get(field)) is not bool:
                raise ActivityError("云盘AI助手模型能力格式不正确")
        for field in ("networkSearchStatus", "modelThinkingStatus"):
            if type(config.get(field)) is not bool:
                raise ActivityError("云盘AI助手模型开关格式不正确")
        if model["paid"]:
            raise CloudTaskUnavailable("云盘AI助手当前默认模型需要付费")
        return model

    def task_availability(self, task):
        """Read eligibility without submitting business or creating a journal."""
        _, _, exists = self._journal(task, create_directory=False)
        if exists:
            # An earlier write must be verified, even when present eligibility
            # changed; it must never disappear as an unavailable new task.
            return None
        if self.accredit()["authStatus"] != 1:
            return "云盘AI助手需要本人完成真实授权，当前未授权"
        if task["id"] == 609:
            try:
                self._free_model(self.config())
            except CloudTaskUnavailable as error:
                return str(error)
        elif self._available_public_base() is None:
            return "当前没有可免费直接加入的新公开知识库"
        return None

    def _chat_body(self, prompt, config):
        model = self._free_model(config)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > min(model["maxInputLength"], 600):
            raise ActivityError("云盘AI助手测试问题超出实际模型限制")
        # tq().toolSetting is absent for a plain text question. The UI adds
        # imageToolSetting.enableLlmDescribe even for text; model choice stays
        # in the live server config and is not changed by this task.
        dialogue = {"dialogue": prompt, "prompt": "", "inputTime": _input_time(),
                    "enableForceLlm": False,
                    "enableForceNetworkSearch": model["enableNetworkSearch"] and config["networkSearchStatus"],
                    "enableModelThinking": model["enableSetThinking"] and config["modelThinkingStatus"],
                    "enableAllNetworkSearch": False, "enableKnowledgeAndNetworkSearch": False,
                    "enableRegenerate": False, "versionInfo": {"h5Version": H5_VERSION},
                    "extInfo": "{}", "sortInfo": {}, "attachment": {},
                    "toolSetting": {"imageToolSetting": {"enableLlmDescribe": True}}}
        return self._identity({"sessionId": "", "applicationType": "chat", "applicationId": "",
                               "dialogueInput": dialogue}), model

    def _chat_request(self, body, on_data=None):
        headers = {**self.headers, "Accept": "text/event-stream", "x-yun-app-channel": SOURCE_CHANNEL,
                   "x-yun-tid": str(uuid.uuid4())}
        try:
            response = request(self.session, "POST", BASE + CHAT, stage="执行一次真实云盘AI问答",
                               emit=self.progress, read_only=False, business_write=True, json=body,
                               headers=headers, timeout=45, allow_redirects=False)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200:
            raise ActivityError("云盘AI问答 HTTP %s，未重复提问" % response.status_code)
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "text/event-stream":
            raise ActivityError("云盘AI问答未返回官方事件流，未重复提问")
        return self._parse_sse(response.text, on_data)

    @staticmethod
    def _parse_sse(raw, on_data=None):
        if not isinstance(raw, str) or len(raw) > 512000:
            raise ActivityError("云盘AI回答事件流大小或格式不正确")
        answer, completed, dialogue_id, session_id, model_type = [], False, "", "", ""
        for block in re.split(r"\r?\n\r?\n", raw.lstrip("\ufeff")):
            pieces = [line[5:].lstrip(" ") for line in block.splitlines() if line.startswith("data:")]
            if not pieces:
                continue
            payload = "\n".join(pieces)
            if payload == "[DONE]":
                continue
            try:
                event = json.loads(payload)
            except Exception:
                raise ActivityError("云盘AI回答事件格式不正确，未重复提问") from None
            if not isinstance(event, dict) or event.get("success") is not True or event.get("code") != "0000":
                code = event.get("code") if isinstance(event, dict) else None
                safe = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", code) else "未知"
                raise ActivityError("云盘AI回答未成功（code=%s），未重复提问" % safe)
            data = event.get("data")
            if not isinstance(data, dict):
                raise ActivityError("云盘AI回答内容格式不正确，未重复提问")
            for key, previous in (("dialogueId", dialogue_id), ("sessionId", session_id)):
                if data.get(key):
                    value = _identifier(data[key], "云盘AI实际对话编号")
                    if previous and previous != value:
                        raise ActivityError("云盘AI回答跨越不同对话，未确认")
                    if key == "dialogueId":
                        dialogue_id = value
                    else:
                        session_id = value
            if on_data is not None:
                on_data(data)
            flow = data.get("flowResult") or {}
            if not isinstance(flow, dict):
                raise ActivityError("云盘AI回答流程格式不正确")
            if (data.get("finishReason") == "error" or flow.get("finishReason") == "error"
                    or flow.get("errorCode") not in (None, "", "0000")):
                raise ActivityError("云盘AI服务端报告回答失败，未重复提问")
            if type(flow.get("resultType")) is int and flow["resultType"] in (1, 5):
                text = flow.get("outContent")
                if text is not None and not isinstance(text, str):
                    raise ActivityError("云盘AI回答文本格式不正确")
                if text:
                    answer.append(text)
                if flow.get("modelType"):
                    model_type = _identifier(flow["modelType"], "云盘AI实际回答模型")
            completed = completed or data.get("finishReason") == "stop" or flow.get("finishReason") == "stop"
        return {"answer": "".join(answer), "completed": completed, "dialogue_id": dialogue_id,
                "session_id": session_id, "model_type": model_type}

    def _poll_reply(self, dialogue_id, expected_prompt=None):
        dialogue_id = _identifier(dialogue_id, "云盘AI实际对话编号")
        result = self._request(POLL, {"userId": self.user_id, "dialogueId": dialogue_id})
        if (not isinstance(result, dict) or result.get("dialogueId") != dialogue_id
                or result.get("userId") != self.user_id):
            raise ActivityError("云盘AI对话复查身份未确认，未重复提问")
        if expected_prompt:
            original = result.get("dialogueInputInfo")
            if not isinstance(original, dict) or original.get("dialogue") != expected_prompt:
                raise ActivityError("云盘AI对话复查问题与本次真实请求不一致，未重复提问")
        outputs = result.get("outputList") or []
        if not isinstance(outputs, list) or any(not isinstance(row, dict) for row in outputs):
            raise ActivityError("云盘AI对话复查回答格式不正确")
        text_outputs = [row for row in outputs if type(row.get("resultType")) is int and row["resultType"] in (1, 5)]
        if any(row.get("errorCode") != "0000" or not isinstance(row.get("outContent"), str) for row in text_outputs):
            raise ActivityError("云盘AI对话复查报告回答失败，未重复提问")
        text = "".join(row["outContent"] for row in text_outputs)
        # VP.chatStatusMap: processing=0, stop=1, fail=2, success=3, block=4.
        # Polling stores no finishReason or top-level resultCode. A manually
        # stopped partial answer is not represented as a complete answer.
        if type(result.get("status")) is not int or result["status"] != 3 or not text.strip():
            raise ActivityError("云盘AI回答尚未由服务端复查确认，未重复提问")
        return {"answer": text, "completed": True, "dialogue_id": dialogue_id,
                "session_id": _identifier(result.get("sessionId"), "云盘AI实际会话编号"),
                "model_type": result.get("modelType") or ""}

    @paced('执行真实AI问答', kind='action')
    def chat_check(self, task, *, before_send=None):
        if not isinstance(task, dict) or task.get("id") != 609:
            raise ActivityError("未核验的云盘AI问答任务")
        marker, journal, exists = self._journal(task)
        if self.accredit()["authStatus"] != 1:
            error = ActivityError if exists else CloudTaskUnavailable
            raise error("云盘AI助手尚未真实授权，未发送测试问题")
        if exists:
            if not journal.get("dialogue_id"):
                raise ActivityError("本周期已有云盘AI问答请求记录但回答未确认，未重复提问")
            reply = self._poll_reply(journal["dialogue_id"], journal.get("prompt"))
            created = False
        else:
            config = self.config()
            period = journal["period"]
            label = period[:4] + "-" + period[4:] if re.fullmatch(r"\d{6,8}", period) else period
            prompt = CHECK_PROMPT % label
            body, model = self._chat_body(prompt, config)
            journal.update(prompt=prompt, input_time=body["dialogueInput"]["inputTime"],
                           model_type=model["modelType"], free_model=True)
            _write_journal(marker, journal, exclusive=True)
            if before_send is not None:
                before_send()
            def save_ids(data):
                for key, target in (("dialogueId", "dialogue_id"), ("sessionId", "session_id")):
                    if data.get(key):
                        journal[target] = _identifier(data[key], "云盘AI实际对话编号")
                _write_journal(marker, journal)
            try:
                reply = self._chat_request(body, save_ids)
            except ActivityNetworkError:
                if not journal.get("dialogue_id"):
                    raise
                self.progress("[复查] AI回答连接中断，只查询实际对话，未重复提问")
                reply = self._poll_reply(journal["dialogue_id"], journal.get("prompt"))
            if not reply["completed"] and reply["dialogue_id"]:
                self.progress("[复查] AI事件流尚未完成，只查询实际对话，未重复提问")
                reply = self._poll_reply(reply["dialogue_id"], journal.get("prompt"))
            created = True
        if not reply["completed"] or not reply["answer"].strip() or not reply["dialogue_id"] or not reply["session_id"]:
            raise ActivityError("云盘AI助手未确认实际完整回答，未重复提问")
        journal.update(state="server_confirmed", answer=reply["answer"], dialogue_id=reply["dialogue_id"],
                       session_id=reply["session_id"], response_model=reply["model_type"])
        _write_journal(marker, journal)
        self.progress("[确认] 免费云盘AI助手已实际回答测试问题")
        return {"created": created, "answered": True, "free_model": journal.get("free_model") is True,
                "answer": reply["answer"], "period": journal["period"]}

    @staticmethod
    def _public_base(row):
        if not isinstance(row, dict):
            return False
        # The live square/detail UI permits a direct join to public, visible
        # bases. No sponsor, payment, admin invitation or message is submitted.
        return (type(row.get("openLevel")) is int and row["openLevel"] == 1
                and type(row.get("squareStatus")) is int and row["squareStatus"] == 1
                and type(row.get("squareAuditStatus")) is int and row["squareAuditStatus"] == 5
                and type(row.get("permissionType")) is int and row["permissionType"] in (2, 3)
                and (row.get("sponsorStatus") is None or type(row.get("sponsorStatus")) is int and row["sponsorStatus"] == 0)
                and row.get("paid", False) is False
                and isinstance(row.get("name"), str) and bool(row["name"].strip()))

    def _available_public_base(self):
        joined_ids = {row["baseId"] for row in self.joined_bases()}
        for row in self.square()["list"]:
            if not isinstance(row, dict):
                raise ActivityError("云盘知识库广场项目格式不正确")
            _identifier(row.get("baseId"), "公开知识库编号")
            if not isinstance(row.get("name"), str) or not row["name"].strip():
                raise ActivityError("云盘知识库名称格式不正确")
            for field in ("openLevel", "squareStatus", "squareAuditStatus", "permissionType"):
                if type(row.get(field)) is not int:
                    raise ActivityError("云盘知识库公开资格字段格式不正确")
            if (row.get("sponsorStatus") is not None and type(row["sponsorStatus"]) is not int
                    or type(row.get("paid", False)) is not bool):
                raise ActivityError("云盘知识库付费或审核资格格式不正确")
            if not self._public_base(row):
                continue
            base_id = _identifier(row.get("baseId"), "公开知识库编号")
            if base_id in joined_ids:
                continue
            status = self.join_status(base_id)
            if status["isJoined"]:
                continue
            if status.get("auditStatus") is not None and type(status["auditStatus"]) is not int:
                raise ActivityError("云盘知识库加入审核状态格式不正确")
            if status.get("auditStatus") == 0:
                continue
            return row
        return None

    @paced('加入知识库', kind='action')
    def join_check(self, task, *, before_join=None):
        if not isinstance(task, dict) or task.get("id") != 547:
            raise ActivityError("未核验的云盘知识库加入任务")
        marker, journal, exists = self._journal(task)
        if self.accredit()["authStatus"] != 1:
            error = ActivityError if exists else CloudTaskUnavailable
            raise error("云盘AI助手尚未真实授权，未加入知识库")
        if exists:
            base_id = _identifier(journal.get("base_id"), "本周期知识库编号")
            if self.join_status(base_id)["isJoined"] is not True:
                raise ActivityError("本周期已有知识库加入请求但服务端尚未确认，未重复加入")
            created = False
        else:
            candidate = self._available_public_base()
            if candidate is None:
                raise CloudTaskUnavailable("本次官方广场未找到可免费直接加入的新公开知识库，未重复加入已有知识库")
            base_id = candidate["baseId"]
            journal.update(base_id=base_id, base_name=candidate["name"], public_base=True, free_join=True)
            _write_journal(marker, journal, exclusive=True)
            if before_join is not None:
                before_join()
            failure = None
            try:
                # Exact Tl() UI body: RY adds identity, only baseId is extra.
                self._request(JOIN, self._identity({"baseId": base_id}), read_only=False)
            except ActivityError as error:
                failure = error
                self.progress("[复查] 知识库加入响应未确认，只查询实际加入状态，未重复提交")
            if self.join_status(base_id)["isJoined"] is not True:
                if failure:
                    raise failure
                raise ActivityError("真实知识库加入请求尚未获服务端状态确认，未重复提交")
            created = True
        saved = [row for row in self.joined_bases() if row.get("baseId") == base_id]
        if len(saved) != 1:
            raise ActivityError("实际知识库加入状态存在，但已加入列表未确认保存，未重复提交")
        journal.update(state="server_confirmed")
        _write_journal(marker, journal)
        self.progress("[确认] 公开知识库已实际加入并保存到当前账号列表")
        return {"created": created, "joined": True, "server_saved": True,
                "free_join": journal.get("free_join") is True, "period": journal["period"]}
