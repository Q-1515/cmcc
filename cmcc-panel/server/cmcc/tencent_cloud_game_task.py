"""Run task 4342 through its official Tencent lottery component.

The launch-auto configuration and next.convert router identify this H5 page.
Its type3 component calls QueryBrandLottByAttribute and, only after the server
has confirmed the game requirements, BrandLottSendGiftByLoginGame. The latter
receives the current extplatuid as ctoken. This is unrelated to the separate
game-center task-lottery/RecordChinaMobileTaskSession flow.

Use the real page's installed SDK and account context. This module does not
create a Tencent login, game session, score, or generic CMCC completion call.
An isolated browser without a Tencent login remains a reported prerequisite.
"""

import base64
import hashlib
import json
import re
import time
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .activities import ActivityError, _task_done, task_list
from .coc_browser import chrome_binary
from .execution import mark_business_write_started, progress
from . import pacing
from .task_center_browser import TaskReviewBrowser


TASK_ID = "4342"
BRAND_ID = "b1709104516"
CONFIG_ID = "QD-CMCC"
GID = 331
AUTO_PATH = "/pmd-mobile.merchant.next.user-routing/views/auto"
LOTTERY_PATH = "/pmd-mobile.merchant.next.convert/sub/lottery/views/index"
SDK_URL = "https://image-1251917893.file.myqcloud.com/assets/pmd-pkg.Bpv4_xda.js"
BRAND_API_PATH = "/merc.plugin.brandlott_cgi.brandlott_cgi/"
QUERY_PATH = BRAND_API_PATH + "QueryBrandLottByAttribute"
QUERY_URL = "https://api.igame.qq.com" + QUERY_PATH
SEND_GIFT_PATH = BRAND_API_PATH + "BrandLottSendGiftByLoginGame"
SEND_GIFT_URL = "https://api.igame.qq.com" + SEND_GIFT_PATH
READ_METHODS = frozenset(("QueryBrandLottByAttribute", "QueryBrandLottByMoreGameAttribute",
                          "QueryLotteryInfoByGid", "QueryUserPreFinishTaskWater",
                          "GetLottActInfo"))
CAPTCHA_CODES = frozenset((25016014, 25016018))


def tencent_cloud_game_task_supported(task):
    if (not isinstance(task, dict) or str(task.get("taskId")) != TASK_ID
            or str(task.get("taskCategory")) != "6"):
        return False
    try:
        target = urlsplit(str(task.get("jumpUrl") or ""))
        return (target.scheme == "https" and target.netloc == "h5.igame.qq.com"
                and target.path == AUTO_PATH and not target.username and not target.password)
    except ValueError:
        return False


def tencent_task_page(task, info):
    """Preserve the current official launch query, including encoded extplatuid."""
    from .partner_tasks import official_partner_launch
    if not tencent_cloud_game_task_supported(task):
        raise ActivityError("王者云游戏任务与已核验的 AI 豆入口不一致")
    launch = official_partner_launch(task, info)
    target = urlsplit(launch["url"])
    try:
        pairs = parse_qsl(target.query, keep_blank_values=True, max_num_fields=80)
    except ValueError:
        raise ActivityError("王者云游戏官方入口参数无法核验") from None
    params = {}
    for key, value in pairs:
        if key in params:
            raise ActivityError("王者云游戏官方入口含重复参数")
        params[key] = value
    if (params.get("brandid") != BRAND_ID or params.get("configid") != CONFIG_ID
            or not params.get("extplatuid") or params.get("gid", str(GID)) != str(GID)
            or params.get("type", "3") != "3" or params.get("__env", "release") != "release"):
        raise ActivityError("王者云游戏活动配置已变化，未使用旧协议")
    # SDK g/me reads the raw query value; re-encoding the entire URL changes
    # the ctoken passed by the official component. Only append proven fields.
    raw_values = [item.partition("=")[2] for item in target.query.split("&")
                  if item.partition("=")[0] == "extplatuid"]
    if len(raw_values) != 1 or not raw_values[0]:
        raise ActivityError("王者云游戏缺少当前渠道关联参数")
    query = target.query
    for key, value in (("gid", str(GID)), ("type", "3")):
        if key not in params:
            query += ("&" if query else "") + key + "=" + value
    return {"url": urlunsplit(("https", "h5.igame.qq.com", LOTTERY_PATH, query, "")),
            "extplatuid": raw_values[0], "launch_sha256": launch["launch_sha256"]}


def _current_task(client, task):
    current = next((row for row in task_list(client) if str(row.get("taskId")) == TASK_ID), None)
    if current is None or not tencent_cloud_game_task_supported(current):
        raise ActivityError("独立任务列表未确认当前王者云游戏任务配置")
    return current


def _component_readable(state):
    return (isinstance(state, dict) and all(state.get(field) is True for field in
            ("official_page", "widget_context_valid", "sdk_build_known")))


def _can_claim(state):
    return (_component_readable(state)
            and state.get("tencent_session_present") is True
            and state.get("query_confirmed") is True
            and state.get("extplatuid_matches") is True
            and state.get("finish_recv_limit") is True and state.get("send_gift") is False
            and isinstance(state.get("account_sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", state["account_sha256"]) is not None
            and isinstance(state.get("lott_order_id"), (str, int))
            and not isinstance(state.get("lott_order_id"), bool)
            and str(state["lott_order_id"]).strip() not in ("", "0"))


def _safe_state(state):
    fields = ("official_page", "widget_context_valid", "sdk_build_known",
              "tencent_session_present", "query_confirmed", "extplatuid_matches",
              "finish_recv_limit", "send_gift", "has_order", "role_present",
              "required_rounds", "finished_rounds", "captcha_required", "native_error_code",
              "query_http_status", "query_response_code", "query_failure")
    return {key: state[key] for key in fields if isinstance(state, dict) and key in state}


# Vue traversal observes the actual component; no substitute login or callback
# objects are installed. Dynamic import reuses the exact SDK loaded by the page.
WIDGET_SCRIPT = r"""(async()=>{
  const expected=EXPECTED;
  const official=()=>location.origin==='https://h5.igame.qq.com'&&location.pathname===expected.path;
  const visible=node=>{const r=node.getBoundingClientRect(),s=getComputedStyle(node);
    return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
  const captcha=()=>Array.from(document.querySelectorAll('input')).filter(visible)
    .some(node=>/验证码|短信/.test(node.placeholder||'')||
      /(?:sms|captcha|verify).*code/i.test(node.name||node.id||''))||
    Array.from(document.querySelectorAll('iframe')).filter(visible)
      .some(node=>/captcha|tcaptcha/i.test(node.src||''));
  const findWidget=()=>{
    const root=document.querySelector('#app'),todo=[window.app&&window.app._instance,
      root&&root.__vue_app__&&root.__vue_app__._instance,root&&root.__vue__];
    for(const node of document.querySelectorAll('#app,.uni-page-body'))
      todo.push(node.__vueParentComponent,node.__vue__);
    const seen=new Set(),matches=new Set();
    while(todo.length&&seen.size<4000){
      const item=todo.pop();if(!item||typeof item!=='object'||seen.has(item))continue;
      seen.add(item);
      if(Array.isArray(item)){todo.push(...item);continue;}
      const vm=item.proxy||item.ctx||item;
      if(typeof vm.QueryBrandLottByAttribute==='function'&&
         typeof vm.BrandLottSendGiftByLoginGame==='function'&&
         String(vm.mBrandId)===expected.brand&&String(vm.mConfigId)===expected.config&&
         Number(vm.mGid)===expected.gid)matches.add(vm);
      for(const key of ['subTree','component','children','vnode','$children'])
        if(item[key])todo.push(item[key]);
    }
    return matches.size===1?Array.from(matches)[0]:null;
  };
  const state={official_page:official(),captcha_required:captcha(),
    widget_context_valid:false,sdk_build_known:false,tencent_session_present:false,
    query_confirmed:false,extplatuid_matches:false};
  if(!state.official_page)return state;
  const assets=performance.getEntriesByType('resource').map(item=>item.name);
  if(!assets.includes(expected.sdk))return state;
  let sdk;
  try{sdk=await import(expected.sdk);}catch(_){return state;}
  state.sdk_build_known=typeof sdk.g==='function'&&typeof sdk.m==='function'&&
    typeof sdk.U?.tipUid==='function'&&typeof sdk.U?.tipUtype==='function';
  if(!state.sdk_build_known)return state;
  const vm=findWidget();state.widget_context_valid=!!vm;if(!vm)return state;
  state.extplatuid_matches=sdk.g('extplatuid')===expected.extplatuid;
  const uid=sdk.U.tipUid(),utype=sdk.U.tipUtype();
  state.tencent_session_present=!!uid;
  const digest=uid?await crypto.subtle.digest('SHA-256',new TextEncoder()
    .encode(String(utype)+':'+String(uid))):null;
  state.account_sha256=digest?Array.from(new Uint8Array(digest))
    .map(value=>value.toString(16).padStart(2,'0')).join(''):'';
  const read=()=>{
    const info=vm.brandLotteryInfo||{},limit=info.lott_cfg_show_info?.gift_recv_limit||{};
    state.finish_recv_limit=info.finish_recv_limit===true||info.finish_recv_limit===1;
    state.send_gift=!!info.send_gift;
    state.lott_order_id=info.lott_order_id??'';
    state.has_order=!!info.lott_order_id;
    state.role_idx=info.role_info?.role_idx??'';
    state.role_present=!!state.role_idx;
    state.required_rounds=Number(limit.game_today_round)||0;
    state.finished_rounds=Number(limit.finish_schedule)||0;
    state.captcha_required=state.captcha_required||captcha();
    state.official_page=official();
    return state;
  };
  read();
  if(expected.step==='observe'||!state.tencent_session_present||
     !state.extplatuid_matches||state.captcha_required)return state;
  try{
    if(expected.step==='query'){
      state.query_dispatched=true;
      state.query_role_idx=state.role_idx;
      state.query_plat_type=sdk.m().isAndroid?1:2;
      await vm.QueryBrandLottByAttribute(state.role_idx);
    }else if(expected.step==='claim'){
      if(!state.finish_recv_limit||state.send_gift||!state.has_order||
         String(state.lott_order_id)!==String(expected.order)||
         state.account_sha256!==expected.account)return state;
      await vm.BrandLottSendGiftByLoginGame(true);
      state.native_method_invoked=true;
    }
  }catch(error){
    const code=Number(error&&((error.ret??error.r)??error.retcode));
    if(Number.isFinite(code))state.native_error_code=code;
    if(code===25016014||code===25016018)state.captcha_required=true;
  }
  return read();
})()"""


class TencentCloudGameBrowser(TaskReviewBrowser):
    """Block automatic writes; release one genuine, verified SDK gift request."""

    def __init__(self, binary, spec, journal, phone, progress=lambda _: None):
        self.spec, self.journal, self.phone = spec, journal, phone
        self.claim_state = None
        self.claim_error = None
        self.receipt_records = []
        self.blocked_writes = 0
        self.claim_network_id = None
        self._query_sequence = 0
        self._query_requests = {}
        self._query_proof = None
        super().__init__(binary, progress=progress)

    def _send(self, method, params):
        self._next_id += 1
        self._websocket.send_json({"id": self._next_id, "method": method, "params": params})

    def _claim_payload(self, request):
        state = self.claim_state
        target = urlsplit(str(request.get("url") or ""))
        if (not _can_claim(state) or self._query_proof is None
                or state != self._query_proof["state"] or self.receipt_records
                or request.get("method") != "POST"
                or target.scheme != "https" or target.netloc != "api.igame.qq.com"
                or target.path != SEND_GIFT_PATH):
            raise ActivityError("腾讯领奖未由当前真实账号和服务端完成状态授权")
        try:
            payload = json.loads(request.get("postData") or "")
        except (ValueError, TypeError):
            raise ActivityError("腾讯官方领奖请求无法核验") from None
        if (not isinstance(payload, dict)
                or set(payload) != {"lott_order_id", "exchange_param", "ctoken"}
                or str(payload["lott_order_id"]) != str(state["lott_order_id"])
                or payload["ctoken"] != self.spec["extplatuid"]):
            raise ActivityError("腾讯领奖订单或渠道票据与当前真实任务不一致")
        exchange = payload["exchange_param"]
        water_log = exchange.get("echange_water_log") if isinstance(exchange, dict) else None
        role = exchange.get("role") if isinstance(exchange, dict) else None
        if (not isinstance(water_log, dict) or water_log.get("create_brand_id") != BRAND_ID
                or water_log.get("actid") != CONFIG_ID or not isinstance(role, dict)
                or str(role.get("roleIdx") or "") != str(state.get("role_idx") or "")):
            raise ActivityError("腾讯领奖活动或角色与服务端当前数据不一致")
        return payload

    def _receive(self, deadline):
        event = super()._receive(deadline)
        if not isinstance(event, dict):
            return event
        data = event.get("params") or {}
        event_method = event.get("method")
        request_id = data.get("requestId")
        if event_method == "Network.requestWillBeSent":
            request = data.get("request") or {}
            target = urlsplit(str(request.get("url") or ""))
            if (target.scheme == "https" and target.netloc == "api.igame.qq.com"
                    and target.path == QUERY_PATH and request.get("method") == "POST"):
                self._query_sequence += 1
                try:
                    payload = json.loads(request.get("postData") or "")
                except (TypeError, ValueError):
                    payload = None
                self._query_requests[request_id] = {
                    "sequence": self._query_sequence, "payload": payload,
                    "http_status": None, "finished": False, "cached": False,
                    "failed": bool(data.get("redirectResponse"))}
            return event
        record = self._query_requests.get(request_id)
        if record is not None:
            if event_method == "Network.responseReceived":
                response = data.get("response") or {}
                record["http_status"] = response.get("status")
                record["cached"] = any(response.get(key) for key in
                                       ("fromDiskCache", "fromServiceWorker", "fromPrefetchCache"))
            elif event_method == "Network.loadingFinished":
                record["finished"] = True
            elif event_method == "Network.loadingFailed":
                record["failed"] = True
        if event_method != "Fetch.requestPaused":
            return event
        request = data.get("request") or {}
        target = urlsplit(str(request.get("url") or ""))
        method = target.path.removeprefix(BRAND_API_PATH)
        if (target.scheme == "https" and target.netloc in ("a.igame.qq.com", "api.igame.qq.com")
                and target.path.startswith(BRAND_API_PATH) and method in READ_METHODS):
            self._send("Fetch.continueRequest", {"requestId": data["requestId"]})
            return event
        if target.path == SEND_GIFT_PATH and self.claim_state is not None:
            try:
                self._claim_payload(request)
                # A new launch ctoken must not replay the same Tencent order.
                order = {"lott_order_id": str(self.claim_state["lott_order_id"]),
                         "tencent_account_sha256": self.claim_state["account_sha256"]}
                record = self.journal.reserve(SEND_GIFT_URL, order, TASK_ID, self.phone,
                                              self.spec["launch_sha256"])
                self.receipt_records.append(record)
                self.claim_network_id = data.get("networkId")
                self.claim_state = None
                mark_business_write_started(self.progress)
                self._send("Fetch.continueRequest", {"requestId": data["requestId"]})
                return event
            except ActivityError as error:
                self.claim_error = str(error)
        self.blocked_writes += 1
        self._send("Fetch.failRequest", {"requestId": data["requestId"], "errorReason": "Aborted"})
        return event

    def install_guards(self):
        self.call("Network.enable")
        self.call("Network.setCacheDisabled", {"cacheDisabled": True})
        self.call("Fetch.enable", {"patterns": [
            {"urlPattern": "https://" + host + BRAND_API_PATH + "*", "requestStage": "Request"}
            for host in ("a.igame.qq.com", "api.igame.qq.com")
        ] + [{"urlPattern": "https://*.igame.qq.com/gmp.welfarecgi.gift.gift/Exchange*",
              "requestStage": "Request"}]})

    def _evaluate_widget(self, step="observe", authorized=None):
        expected = {"brand": BRAND_ID, "config": CONFIG_ID, "gid": GID, "path": LOTTERY_PATH,
                    "sdk": SDK_URL, "extplatuid": self.spec["extplatuid"], "step": step}
        if authorized is not None:
            expected.update(order=authorized["lott_order_id"], account=authorized["account_sha256"])
        expression = WIDGET_SCRIPT.replace("EXPECTED", json.dumps(expected, ensure_ascii=True))
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                               "awaitPromise": True}, timeout=35)
        if result.get("exceptionDetails"):
            raise ActivityError("腾讯真实官方组件调用未完成")
        state = (result.get("result") or {}).get("value")
        if not isinstance(state, dict):
            raise ActivityError("腾讯真实官方组件未返回可核验状态")
        return state

    @staticmethod
    def _native_code(body):
        """Match the observed SDK cr response normalization, without hiding errors."""
        if not isinstance(body, dict):
            return None
        codes = []
        for field in ("r", "ret", "retcode"):
            if field not in body:
                continue
            value = body[field]
            if isinstance(value, bool) or re.fullmatch(r"-?\d+", str(value)) is None:
                return None
            codes.append(int(value))
        # SDK cr supplies r=0 when the successful protobuf JSON omits ret/r.
        return next((code for code in codes if code != 0), 0)

    def _confirm_query(self, state, after_sequence):
        state["query_confirmed"] = False
        if (state.get("query_dispatched") is not True
                or not state.get("tencent_session_present")
                or not state.get("widget_context_valid") or not state.get("extplatuid_matches")):
            state["query_failure"] = "官方 SDK 未发起本次真实查询"
            return state
        expected = {"brand_id": BRAND_ID, "gid": GID, "lott_cfg_id": CONFIG_ID,
                    "plat_type": state.get("query_plat_type"),
                    "role_idx": state.get("query_role_idx"), "cfg_type": "H5"}
        matches = [(request_id, record) for request_id, record in self._query_requests.items()
                   if record["sequence"] > after_sequence and record["payload"] == expected]
        if len(matches) != 1:
            state["query_failure"] = "本次固定参数查询缺少唯一网络请求"
            return state
        request_id, record = matches[0]
        state["query_http_status"] = record["http_status"]
        if record["http_status"] != 200 or record["failed"] or record["cached"] or not record["finished"]:
            state["query_failure"] = "本次查询未取得实时服务器成功响应"
            return state
        try:
            response = self.call("Network.getResponseBody", {"requestId": request_id})
            raw = response.get("body") or ""
            if response.get("base64Encoded"):
                raw = base64.b64decode(raw, validate=True).decode("utf-8")
            body = json.loads(raw)
        except (ActivityError, ValueError, TypeError, UnicodeError):
            state["query_failure"] = "本次查询响应内容无法核验"
            return state
        code = self._native_code(body)
        state["query_response_code"] = code
        if code != 0:
            state["query_failure"] = "本次腾讯业务查询未成功"
            if code in CAPTCHA_CODES:
                state["captcha_required"] = True
            return state
        if (not isinstance(body.get("lott_cfg_show_info"), dict)
                or body.get("brand_id", BRAND_ID) != BRAND_ID or body.get("gid", GID) != GID):
            state["query_failure"] = "本次响应不含当前活动的真实业务状态"
            return state
        info = body.get("role_info") or {}
        if not isinstance(info, dict):
            state["query_failure"] = "本次响应的真实角色无法核验"
            return state
        finish, sent = body.get("finish_recv_limit", False), body.get("send_gift", False)
        if type(finish) not in (bool, int) or finish not in (False, True, 0, 1):
            state["query_failure"] = "本次响应的完成状态无法核验"
            return state
        if type(sent) not in (bool, int) or sent not in (False, True, 0, 1):
            state["query_failure"] = "本次响应的发奖状态无法核验"
            return state
        order, role = body.get("lott_order_id", ""), info.get("role_idx", "")
        # The component is an execution channel; its cached fields cannot
        # override this fresh response or silently select an old order/role.
        if (state.get("finish_recv_limit") != bool(finish) or state.get("send_gift") != bool(sent)
                or str(state.get("lott_order_id", "")) != str(order)
                or str(state.get("role_idx", "")) != str(role)):
            state["query_failure"] = "组件缓存与本次真实服务器状态不一致"
            return state
        limit = body["lott_cfg_show_info"].get("gift_recv_limit") or {}
        if not isinstance(limit, dict):
            state["query_failure"] = "本次响应的游戏要求无法核验"
            return state
        state.update(finish_recv_limit=bool(finish), send_gift=bool(sent),
                     lott_order_id=order, has_order=bool(order), role_idx=role,
                     role_present=bool(role), required_rounds=limit.get("game_today_round", 0),
                     finished_rounds=limit.get("finish_schedule", 0), query_confirmed=True)
        self._query_proof = {"request_id": request_id, "state": dict(state),
                             "payload_sha256": hashlib.sha256(json.dumps(
                                 expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
        return state

    def widget_state(self, step="observe", authorized=None):
        if step != "query":
            return self._evaluate_widget(step, authorized=authorized)
        self.claim_state = self._query_proof = None
        # Drain all earlier CDP events before marking this explicit Query.
        self.call("Runtime.evaluate", {"expression": "true", "returnByValue": True})
        marker = self._query_sequence
        state = self._evaluate_widget(step)
        self.call("Runtime.evaluate", {"expression": "true", "returnByValue": True})
        return self._confirm_query(state, marker)

    def authorize_claim(self, state):
        if (not _can_claim(state) or self.receipt_records or self._query_proof is None
                or state != self._query_proof["state"]):
            raise ActivityError("腾讯服务端尚未确认领奖条件，未提交完成")
        self.claim_state = dict(state)

    def wait_for_widget(self, timeout=10):
        deadline = time.monotonic() + timeout
        state = {}
        while time.monotonic() < deadline:
            state = self.widget_state()
            if (state.get("widget_context_valid") or not state.get("official_page")
                    or state.get("captcha_required")):
                return state
            self.wait(.25)
        return state

    def response_code(self):
        if not self.claim_network_id:
            return None
        try:
            response = self.call("Network.getResponseBody", {"requestId": self.claim_network_id})
            if response.get("base64Encoded"):
                return None
            body = json.loads(response.get("body") or "")
            if not isinstance(body, dict):
                return None
            code = body.get("ret", body.get("r", body.get("retcode")))
            return int(code) if not isinstance(code, bool) and re.fullmatch(r"-?\d+", str(code)) else None
        except (ActivityError, ValueError, TypeError):
            return None


def complete_tencent_cloud_game_task(client, task, info, expected_phone=None,
                                    audit=lambda _: None, receipt_dir=None, browser_factory=None):
    """Execute the real ready-to-claim branch; CMCC taskList decides success."""
    from .partner_tasks import PartnerTaskBlocked, ReceiptJournal
    if getattr(client, "prefix", None) != "/qwhdhub/" or not tencent_cloud_game_task_supported(task):
        raise ActivityError("王者云游戏任务需要当前 AI 豆活动会话")
    current = _current_task(client, task)
    if _task_done(current):
        audit({"flow": "official_tencent_cloud_game", "already_done": True, "completion_writes": 0})
        return True
    phone = expected_phone or getattr(client, "account_phone", None)
    if not isinstance(phone, str) or re.fullmatch(r"1[3-9]\d{9}", phone) is None:
        raise ActivityError("王者云游戏任务缺少已核验的移动账号")
    spec = tencent_task_page(current, info)
    journal = ReceiptJournal(receipt_dir or getattr(client, "_partner_receipt_dir", None))
    evidence = {"flow": "official_tencent_cloud_game", "partner": "tencent_cloud_game",
                "official_h5_route": LOTTERY_PATH, "current_extplatuid_preserved": True,
                "cmcc_cookie_copied": False, "completion_writes": 0, "captcha_required": False}
    binary = chrome_binary()
    if not binary:
        audit({**evidence, "browser_available": False})
        raise PartnerTaskBlocked("真实浏览器不可用，王者云游戏任务未执行", evidence)
    browser = (browser_factory or TencentCloudGameBrowser)(
        binary, spec, journal, phone, progress=getattr(client, "progress", lambda _: None))
    reason = "腾讯真实业务状态尚未满足领奖条件"
    try:
        with browser:
            browser.install_guards()
            progress(client, "[步骤] 核验王者云游戏官方抽奖页真实账号与游戏完成状态")
            browser.call("Page.navigate", {"url": spec["url"]})
            browser._wait_for("location.origin==='https://h5.igame.qq.com'&&"
                              "document.readyState==='complete'", stage="腾讯官方任务页")
            state = browser.wait_for_widget()
            if _component_readable(state):
                state = browser.widget_state("query")
            evidence["initial"] = _safe_state(state)
            if state.get("captcha_required"):
                reason = "腾讯官方任务实际要求验证码"
            elif not _component_readable(state):
                reason = "腾讯官方页面、SDK 或业务组件无法核验"
            elif not state.get("extplatuid_matches"):
                reason = "腾讯当前官方配置或渠道上下文无法核验"
            elif not state.get("tencent_session_present"):
                reason = "官方腾讯页面缺少真实 QQ/微信登录，移动渠道票据不能替代该登录"
            elif not state.get("query_confirmed"):
                reason = "腾讯真实账号尚未完成本次服务端查询核验"
            elif not state.get("finish_recv_limit"):
                reason = ("腾讯服务端尚未确认真实游戏登录和所需对局"
                          if state.get("required_rounds", 0) else "腾讯服务端尚未确认真实游戏登录")
            elif state.get("send_gift"):
                reason = "腾讯订单已发奖，移动任务状态仍待确认"
            elif not state.get("has_order"):
                reason = "腾讯缺少可核验的真实抽奖订单，未创建替代订单"
            elif _can_claim(state):
                if pacing.pause("王者云游戏真实领奖", kind="action", emit=getattr(client, "progress", None)):
                    # Wait before either signed SDK request is constructed,
                    # then recheck live eligibility instead of using pre-wait data.
                    latest = browser.widget_state("query")
                    evidence["claim_check"] = _safe_state(latest)
                    evidence["captcha_required"] = bool(latest.get("captcha_required"))
                    if not _component_readable(latest):
                        reason = "等待后腾讯官方页面、SDK 或业务组件无法核验，未发起领奖"
                    elif (not _can_claim(latest)
                            or latest.get("account_sha256") != state.get("account_sha256")):
                        reason = "等待后真实腾讯资格或账号变化，未发起领奖"
                    else:
                        browser.authorize_claim(latest)
                        progress(client, "[步骤] 执行腾讯官方 SDK 的真实游戏领奖")
                        browser.widget_state("claim", authorized=latest)
                        final = browser.widget_state("query")
                        evidence["final"] = _safe_state(final)
                        evidence["captcha_required"] = bool(final.get("captcha_required"))
                        reason = "腾讯领奖已尝试，移动任务状态仍待独立确认"
                else:
                    reason = "正常操作间隔已取消，未执行腾讯领奖"
            else:
                reason = "腾讯当前官方配置或渠道上下文无法核验"
            code = browser.response_code()
            if code is not None:
                evidence["native_error_code"] = code
            evidence["captcha_required"] = (evidence["captcha_required"]
                                            or bool(state.get("captcha_required")) or code in CAPTCHA_CODES)
            if evidence["captcha_required"]:
                reason = "腾讯官方任务实际要求验证码"
    except ActivityError:
        reason = "腾讯官方页面调用未完成，真实业务结果待核验"
    evidence.update(completion_writes=len(browser.receipt_records),
                    automatic_writes_blocked=browser.blocked_writes)
    if browser.claim_error:
        evidence["claim_guard_reason"] = browser.claim_error
        reason = browser.claim_error
    try:
        current = _current_task(client, task)
        completed = _task_done(current)
    except ActivityError:
        for path, record in browser.receipt_records:
            journal.finish(path, record, False)
        audit(evidence)
        raise
    for path, record in browser.receipt_records:
        journal.finish(path, record, completed)
    evidence["server_confirmed_business_completion"] = completed
    audit(evidence)
    if not completed:
        raise PartnerTaskBlocked(reason, evidence, captcha_required=evidence["captcha_required"])
    progress(client, "[确认] 独立任务列表已确认王者云游戏任务完成")
    return True
