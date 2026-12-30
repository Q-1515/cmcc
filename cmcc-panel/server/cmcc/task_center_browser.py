"""Observe and try official video pages with a real isolated browser."""

from contextlib import ExitStack
import hashlib
import json
import math
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .activities import ActivityError, ActivityNetworkError, number
from .coc_browser import OfficialPageBrowser, chrome_binary
from .execution import mark_business_write_started

VIDEO_HOST = "v.cmcc-cs.cn"
VIDEO_TASKS = {"5257": (VIDEO_HOST, "/cmlive/live/feed"),
               "5627": (VIDEO_HOST, "/cmlive/live/room")}
TASK_PAGES = frozenset(((VIDEO_HOST, "/cmlive/live/feed"),
                        (VIDEO_HOST, "/cmlive/live/room"),
                        ("capp.139.com", "/")))
TASK_WRITES = frozenset(("/qwhdhub/api/mark/task/finishTask",
                         "/qwhdhub/api/mark/_pub/task/openFinish",
                         "/qwhdhub/api/open/_pub/task/openFinish"))
VIDEO_TASK_WRITES = frozenset(("/cmlive/api/advert/signIn/openFinish",))
CAPP_TASK_WRITES = frozenset(("/cloud-trial/cloudDisk/openFinish",))
COMPLETED_MEDIA_GUARD = """(()=>{
  const media=node=>node instanceof HTMLMediaElement;
  const stop=node=>{if(!media(node))return;
    if(node.autoplay)node.autoplay=false;
    if(node.hasAttribute('autoplay'))node.removeAttribute('autoplay');
    node.pause();};
  const scan=()=>document.querySelectorAll('video,audio').forEach(stop);
  HTMLMediaElement.prototype.play=function(){stop(this);return Promise.resolve();};
  for(const type of ['play','playing'])document.addEventListener(type,event=>{
    if(media(event.target)){stop(event.target);event.stopImmediatePropagation();}
  },true);
  new MutationObserver(scan).observe(document,{childList:true,subtree:true,
    attributes:true,attributeFilter:['autoplay','src']});
  document.addEventListener('DOMContentLoaded',scan,{once:true});scan();
})()"""


class TaskReviewBrowser(OfficialPageBrowser):
    """Observe a neutral isolated official H5 browser without Coc credentials."""

    def __init__(self, binary, progress=lambda _: None):
        self.observed_requests = {}
        super().__init__(binary, progress=progress)

    def _receive(self, deadline):
        event = super()._receive(deadline)
        if not isinstance(event, dict):
            return event
        data = event.get("params") or {}
        if event.get("method") == "Network.requestWillBeSent":
            request = data.get("request") or {}
            target = urlsplit(str(request.get("url") or ""))
            if target.scheme in ("http", "https"):
                record = {"host": target.hostname, "path": target.path,
                          "method": request.get("method"), "http_status": None,
                          "known_task_write": ((target.hostname == "wx.10086.cn" and target.path in TASK_WRITES)
                                               or (target.hostname == VIDEO_HOST and target.path in VIDEO_TASK_WRITES)
                                               or (target.hostname == "capp.139.com" and target.path in CAPP_TASK_WRITES))}
                self.observed_requests[data.get("requestId")] = record
                if record["known_task_write"]:
                    mark_business_write_started(self.progress)
        elif event.get("method") == "Network.responseReceived":
            record = self.observed_requests.get(data.get("requestId"))
            if record is not None:
                record["http_status"] = (data.get("response") or {}).get("status")
        return event

    def media_state(self, play=False):
        """Read the visible media element; media time is never synthesized."""
        return self.evaluate("""(()=>{
          const candidates=Array.from(document.querySelectorAll(MEDIA_SELECTOR)).map(video=>{
            const rect=video.getBoundingClientRect(),style=getComputedStyle(video);
            const area=Math.max(0,Math.min(rect.right,innerWidth)-Math.max(rect.left,0))*
              Math.max(0,Math.min(rect.bottom,innerHeight)-Math.max(rect.top,0));
            return {video,rect,area,visible:area>0&&style.visibility!=='hidden'&&style.display!=='none'};
          }).filter(item=>item.visible).sort((a,b)=>b.area-a.area);
          if(!candidates.length)return null;
          const {video,rect}=candidates[0];
          if(PLAY){video.muted=true;video.play().catch(()=>{});}
          return {source:video.currentSrc||video.src,time:video.currentTime,
            paused:video.paused,ended:video.ended,ready_state:video.readyState,
            host:location.hostname,path:location.pathname,document_ready:document.readyState,
            x:Math.max(1,Math.min(innerWidth-1,rect.left+rect.width/2)),
            top:Math.max(20,rect.top+rect.height*.25),
            bottom:Math.min(innerHeight-20,rect.top+rect.height*.8)};
        })()""".replace("PLAY", "true" if play else "false")
                             .replace("MEDIA_SELECTOR", json.dumps(getattr(self, "media_selector", "video"))))

    def advance_video(self, state):
        x, top, bottom = state.get("x"), state.get("top"), state.get("bottom")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in (x, top, bottom)) or bottom - top < 70:
            raise ActivityError("无法在真实视频页面核验下一条视频的滑动区域")
        self.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": bottom}]})
        for ratio in (.3, .6, 1):
            self.call("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints":
                                                   [{"x": x, "y": bottom + (top - bottom) * ratio}]})
        self.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def watch_media(self, count, seconds):
        if isinstance(count, bool) or count not in (1, 4, 5) or not 0 < seconds <= 300:
            raise ActivityError("视频观看步骤超出已核验的官方任务范围")
        evidence, seen = [], set()
        for index in range(count):
            deadline = time.monotonic() + 30
            initial = None
            while time.monotonic() < deadline:
                state = self.media_state(play=True)
                if (isinstance(state, dict) and isinstance(state.get("source"), str) and state["source"]
                        and state["source"] not in seen and state.get("ready_state", 0) >= 2):
                    if getattr(self, "expected_media_host", state.get("host")) != state.get("host"):
                        raise ActivityError("实际媒体页面已离开已核验的官方任务站点")
                    initial = state
                    break
                self.wait(.5)
            if initial is None:
                raise ActivityError("官方页面未开始播放新的真实视频，未提交任务完成")
            started, remaining = time.monotonic(), seconds + 25
            start_time = number(initial.get("time"), "实际视频播放时间")
            final = initial
            while remaining > 0:
                self.wait(min(.5, remaining))
                remaining -= .5
                current = self.media_state()
                if not isinstance(current, dict) or current.get("source") != initial["source"]:
                    raise ActivityError("视频在本次真实观看完成前已切换，未提交任务完成")
                if getattr(self, "expected_media_host", current.get("host")) != current.get("host"):
                    raise ActivityError("实际媒体页面已离开已核验的官方任务站点")
                current_time = number(current.get("time"), "实际视频播放时间")
                elapsed = time.monotonic() - started
                final = current
                if current_time - start_time >= seconds and elapsed >= seconds:
                    break
                if current.get("ended") or (current.get("paused") and elapsed > 3):
                    raise ActivityError("真实视频未达到官方要求的播放时长，未提交任务完成")
            else:
                raise ActivityError("真实视频播放未达到官方要求，未提交任务完成")
            seen.add(initial["source"])
            evidence.append({"index": index + 1,
                             "source_sha256": hashlib.sha256(initial["source"].encode()).hexdigest(),
                             "media_time_start": start_time, "media_time_end": current_time,
                             "wall_time_seconds": elapsed, "required_seconds": seconds})
            if index + 1 < count:
                self.advance_video(final)
                self.wait(1)
        return evidence


class CappTaskBrowser(TaskReviewBrowser):
    """Journal the official widget's real POST before allowing it to leave."""

    def __init__(self, binary, task_id, task_token, phone, seconds, progress=lambda _: None):
        from .partner_tasks import ReceiptJournal
        self.receipt_journal = ReceiptJournal()
        self.receipt_records = []
        self.completion_error = None
        self.started = None
        self.task_id, self.task_token, self.phone, self.seconds = str(task_id), task_token, phone, seconds
        super().__init__(binary, progress=progress)

    def _send(self, method, params):
        self._next_id += 1
        self._websocket.send_json({"id": self._next_id, "method": method, "params": params})

    def _receive(self, deadline):
        event = super()._receive(deadline)
        if not isinstance(event, dict) or event.get("method") != "Fetch.requestPaused":
            return event
        data = event.get("params") or {}
        request = data.get("request") or {}
        target = urlsplit(str(request.get("url") or ""))
        if target.netloc != "capp.139.com" or target.path not in CAPP_TASK_WRITES:
            self._send("Fetch.continueRequest", {"requestId": data["requestId"]})
            return event
        try:
            payload = json.loads(request.get("postData", ""))
            if (request.get("method") != "POST" or not isinstance(payload, dict)
                    or set(payload) != {"token"} or not isinstance(payload["token"], str)
                    or not payload["token"] or re.search(r"[\x00-\x1f\x7f]", payload["token"])
                    or self.started is None or time.monotonic() - self.started < self.seconds):
                raise ActivityError("云应用浮窗完成请求缺少真实浏览步骤，未发送")
            if self.receipt_records:
                raise ActivityError("云应用浮窗已提交过完成请求，未重复发送")
            path, record = self.receipt_journal.reserve(
                "https://capp.139.com" + target.path, payload, self.task_id, self.phone,
                hashlib.sha256(self.task_token.encode()).hexdigest())
            self.receipt_records.append((path, record))
            self._send("Fetch.continueRequest", {"requestId": data["requestId"]})
        except (ActivityError, ValueError, TypeError) as error:
            self.completion_error = str(error) if isinstance(error, ActivityError) else "云应用浮窗完成请求格式无法核验"
            self._send("Fetch.failRequest", {"requestId": data["requestId"], "errorReason": "Aborted"})
        return event

    def finish_receipts(self, completed):
        for path, record in self.receipt_records:
            self.receipt_journal.finish(path, record, completed)


def video_task_supported(task):
    if str(task.get("taskCategory")) != "10" or str(task.get("jumpUrlType")) != "1":
        return False
    try:
        target = urlsplit(str(task.get("jumpUrl") or ""))
        return (target.scheme == "https" and not target.username and not target.password
                and VIDEO_TASKS.get(str(task.get("taskId"))) == (target.netloc, target.path))
    except ValueError:
        return False


def capp_task_supported(task):
    if (str(task.get("taskId")) != "5437" or str(task.get("taskCategory")) != "10"
            or str(task.get("jumpUrlType")) != "1"):
        return False
    try:
        from .capp_h5 import app_id_from_url
        app_id_from_url(str(task.get("jumpUrl") or ""))
        return True
    except (ActivityError, ValueError):
        return False


def complete_capp_task(client, task, info, phone=None, audit=lambda _: None):
    """Let the authenticated official cloud-app widget run its real countdown."""
    if (not capp_task_supported(task) or str(info.get("taskId")) != str(task["taskId"])
            or str(info.get("taskType")) != "10" or str(info.get("provinceTask")) != "0"
            or str(info.get("status")) != "0"):
        raise ActivityError("云应用任务详情与已核验的当前任务协议不一致")
    task_token = info.get("taskToken")
    if not isinstance(task_token, str) or not task_token or re.search(r"[\x00-\x1f\x7f]", task_token):
        raise ActivityError("云应用任务缺少当前服务端启动票据")
    from .capp_h5 import authenticate_capp
    with authenticate_capp(client, str(task["jumpUrl"]), expected_phone=phone) as auth:
        widget = auth.signin_task(task_token)
        if str(widget.get("status")) in ("1", "2"):
            audit({"flow": "official_capp_widget", "widget_already_done": True,
                   "widget_status": str(widget["status"]),
                   "same_account_verified": True, "completion_writes": 0})
            return True
        seconds = auth.browse_seconds()
        from .partner_tasks import ReceiptJournal
        ReceiptJournal().assert_new("https://capp.139.com/cloud-trial/cloudDisk/openFinish", {"token": widget["ctoken"]})
        target = urlsplit(str(task["jumpUrl"]))
        path, _, fragment_query = target.fragment.partition("?")
        dropped = ("appEnv", "token", "taskToken", "jtToken")
        pairs = [(key, value) for key, value in parse_qsl(target.query, keep_blank_values=True) if key not in dropped]
        fragments = [(key, value) for key, value in parse_qsl(fragment_query, keep_blank_values=True) if key not in dropped]
        fragments.append(("taskToken", task_token))
        page = urlunsplit(target._replace(query=urlencode(pairs), fragment=path + "?" + urlencode(fragments)))
        binary = chrome_binary()
        if not binary:
            raise ActivityError("真实浏览器不可用，云应用任务没有执行")
        token_json = json.dumps(task_token)
        expression = ("(()=>{const root=document.querySelector('#app');const todo=root&&root.__vue__?[root.__vue__]:[];"
                      "const found=[];const seen=new Set();while(todo.length){const v=todo.pop();if(!v||seen.has(v))continue;"
                      "seen.add(v);if(v.taskToken===" + token_json + "&&typeof v.getTaskInfo==='function'&&"
                      "typeof v.countDown==='function')found.push(v);todo.push(...(v.$children||[]));}"
                      "if(found.length!==1)return null;const v=found[0],r=v.$el.getBoundingClientRect();"
                      "return {visible:r.width>0&&r.height>0,status:v.status,seconds:v.second,"
                      "has_completion_token:!!v.cToken,show_instance:!!v.showInstance,host:location.hostname};})()")
        with CappTaskBrowser(binary, task["taskId"], task_token, phone or getattr(client, "account_phone", None),
                             seconds, progress=client.progress) as browser:
            auth.bind_browser(browser)
            browser.call("Network.enable")
            browser.call("Emulation.setDeviceMetricsOverride", {"width": 430, "height": 900,
                                                               "deviceScaleFactor": 1, "mobile": True})
            started = time.monotonic()
            browser.started = started
            browser.call("Fetch.enable", {"patterns": [{"urlPattern": "https://capp.139.com/cloud-trial/cloudDisk/openFinish",
                                                         "requestStage": "Request"}]})
            browser.call("Page.navigate", {"url": page})
            browser._wait_for("location.hostname==='capp.139.com' && document.readyState==='complete'",
                              timeout=25, stage="官方云应用任务页面")
            browser._wait_for("Boolean((" + expression + ")?.visible)", timeout=35,
                              stage="云应用真实浏览任务浮窗")
            initial = browser.evaluate(expression)
            if (not isinstance(initial, dict) or initial.get("host") != "capp.139.com"
                    or not initial.get("visible") or not initial.get("show_instance")):
                raise ActivityError("云应用真实实例和任务浮窗未就绪，未提交完成")
            try:
                browser._wait_for("(" + expression + ")?.status!==0", timeout=seconds + 10,
                                  stage="云应用真实浏览倒计时")
            except ActivityError:
                browser.finish_receipts(False)
                if browser.completion_error:
                    raise ActivityError(browser.completion_error) from None
                raise
            final = browser.evaluate(expression)
            if not isinstance(final, dict) or str(final.get("status")) != "1":
                raise ActivityError("云应用官方浏览浮窗未确认任务完成")
            elapsed = time.monotonic() - started
            if elapsed < seconds:
                raise ActivityError("云应用页面的真实浏览时长不足，停止领奖")
            confirmed = auth.signin_task(task_token)
            if str(confirmed.get("status")) not in ("1", "2"):
                browser.finish_receipts(False)
                raise ActivityError("云应用浏览后服务端尚未确认完成，未重复提交")
            writes = sum(record.get("known_task_write", False) for record in browser.observed_requests.values())
            if writes > 1:
                browser.finish_receipts(True)
                raise ActivityError("云应用浏览浮窗重复上报，停止后续领奖")
            browser.finish_receipts(True)
            audit({"flow": "official_capp_widget", "same_account_verified": True,
                   "required_seconds": seconds, "wall_time_seconds": elapsed,
                   "widget_initial": initial, "widget_final": final,
                   "completion_writes": writes, "widget_confirmed_done": True})
            return True


def complete_video_task(client, task, info, phone=None, audit=lambda _: None):
    """Watch actual media, submit the official video token once, then recheck."""
    if (not video_task_supported(task) or str(info.get("taskId")) != str(task.get("taskId"))
            or str(info.get("taskType")) != "10" or str(info.get("provinceTask")) != "0"
            or str(info.get("status")) != "0"):
        raise ActivityError("视频任务详情与已核验的当前任务协议不一致")
    task_token = info.get("taskToken")
    if not isinstance(task_token, str) or not task_token or re.search(r"[\x00-\x1f\x7f]", task_token):
        raise ActivityError("视频任务缺少当前服务端启动票据")
    from .video_h5 import authenticate_video, VIDEO_ORIGIN, SIGNIN_FINISH
    from .execution import progress
    with authenticate_video(client, expected_phone=phone) as auth:
        widget = auth.signin_task(task_token)
        if str(widget.get("status")) in ("1", "2"):
            audit({"flow": "official_video_watch", "widget_already_done": True,
                   "widget_status": str(widget["status"]), "completion_writes": 0})
            return True
        if str(widget.get("status")) != "0":
            raise ActivityError("官方视频任务当前不可执行，未提交完成")
        seconds = 5 if str(task["taskId"]) == "5257" else max(1, number(widget.get("scanTime"), "官方视频观看时长"))
        from .partner_tasks import ReceiptJournal
        journal = ReceiptJournal(getattr(client, "_partner_receipt_dir", None))
        endpoint, completion_body = VIDEO_ORIGIN + SIGNIN_FINISH, {"cToken": widget["cToken"]}
        journal.assert_new(endpoint, completion_body)
        target = urlsplit(str(task["jumpUrl"]))
        pairs = [(key, value) for key, value in parse_qsl(target.query, keep_blank_values=True)
                 if key not in ("taskToken", "jtToken")]
        # Genuine video auth supports Chrome. Its actual web player is used;
        # native SDK callbacks and the native task widget are not fabricated.
        page = urlunsplit(target._replace(query=urlencode(pairs)))
        binary = chrome_binary()
        if not binary:
            raise ActivityError("真实浏览器不可用，视频任务没有执行")
        with TaskReviewBrowser(binary, progress=client.progress) as browser:
            browser.expected_media_host = VIDEO_HOST
            auth.bind_browser(browser)
            browser.call("Emulation.setDeviceMetricsOverride", {"width": 430, "height": 900,
                                                               "deviceScaleFactor": 1, "mobile": True})
            browser.call("Emulation.setTouchEmulationEnabled", {"enabled": True})
            browser.call("Network.enable")
            browser.call("Page.navigate", {"url": page})
            browser._wait_for("location.hostname==='v.cmcc-cs.cn' && document.readyState==='complete'",
                              timeout=25, stage="官方视频任务目的页")
            documents = [record for record in browser.observed_requests.values()
                         if record.get("host") == VIDEO_HOST and record.get("path") == target.path
                         and record.get("method") == "GET"]
            if not documents or documents[-1].get("http_status") != 200:
                raise ActivityError("官方视频目的页未成功返回，未提交任务完成")
            count = (5 if dict(pairs).get("svd") == "1" else 4) if str(task["taskId"]) == "5257" else 1
            proof = browser.watch_media(count, seconds)
            if (not isinstance(proof, list) or len(proof) != count
                    or any(not isinstance(row, dict) for row in proof)
                    or any(not isinstance(row.get("source_sha256"), str)
                           or not re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"])
                           or number(row.get("media_time_end"), "媒体播放结束时间")
                           - number(row.get("media_time_start"), "媒体播放开始时间") < seconds
                           or number(row.get("wall_time_seconds"), "媒体实际观看时长") < seconds for row in proof)
                    or len({row["source_sha256"] for row in proof}) != count):
                raise ActivityError("真实媒体观看记录未达到官方要求，未提交任务完成")
            audit({"flow": "official_video_watch", "same_account_verified": True,
                   "required_videos": count, "media_evidence": proof})
            progress(client, "[确认] 已实际观看官方视频任务要求的媒体与时长")
            path, record = journal.reserve(endpoint, completion_body, str(task["taskId"]),
                                           phone or getattr(client, "account_phone", None),
                                           hashlib.sha256(task_token.encode()).hexdigest())
            uncertainty = None
            try:
                auth.finish_signin(widget["cToken"])
            except ActivityError as error:
                uncertainty = error
                progress(client, "[复查] 视频完成响应中断，查询官方任务状态，未重复提交")
            try:
                final = auth.signin_task(task_token)
            except ActivityError:
                journal.finish(path, record, False)
                raise
            if str(final.get("status")) not in ("1", "2"):
                journal.finish(path, record, False)
                if uncertainty:
                    raise uncertainty
                raise ActivityError("真实观看后官方视频任务仍未确认完成，未重复提交")
            journal.finish(path, record, True)
        audit({"flow": "official_video_watch", "widget_confirmed_done": True, "completion_writes": 1})
        return True


def probe_video_page(client, url, task_token, phone, already_done=True, seconds=5):
    """Play only an unfinished task; keep old completions out of write attempts."""
    target = urlsplit(url)
    if (target.scheme != "https" or (target.netloc, target.path) not in TASK_PAGES
            or target.username or target.password or any(c in url for c in "\r\n")):
        raise ActivityError("审查任务目的页与已核验的官方 H5 入口不一致")
    binary = chrome_binary()
    if not binary:
        raise ActivityError("真实浏览器不可用，视频任务没有执行")
    pairs = [(key, value) for key, value in parse_qsl(target.query, keep_blank_values=True)
             if key not in ("taskToken", "jtToken")]
    fragment_path, _, fragment_query = target.fragment.partition("?")
    fragment_pairs = [(key, value) for key, value in parse_qsl(fragment_query, keep_blank_values=True)
                      if key not in ("taskToken", "jtToken")]
    fragment = fragment_path + ("?" + urlencode(fragment_pairs) if fragment_pairs else "")
    if task_token and not already_done:
        pairs.append(("taskToken", task_token))
    url = urlunsplit(target._replace(query=urlencode(pairs), fragment=fragment))
    with ExitStack() as stack:
        auth_evidence = None
        if target.netloc == VIDEO_HOST:
            from .video_h5 import authenticate_video
            auth = stack.enter_context(authenticate_video(client, expected_phone=phone))
        browser = stack.enter_context(TaskReviewBrowser(binary, progress=client.progress))
        if target.netloc == VIDEO_HOST:
            auth_evidence = auth.bind_browser(browser)
        browser.call("Network.enable")
        if already_done:
            browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": COMPLETED_MEDIA_GUARD})
        browser.call("Page.navigate", {"url": url})
        browser._wait_for("location.href !== 'about:blank' && document.readyState === 'complete'",
                          timeout=25, stage="任务目的页")
        browser.wait(3)
        play_attempted = False
        if not already_done:
            play_attempted = bool(browser.evaluate("""(()=>{
              const video=document.querySelector('video');
              if(!video)return false;
              video.muted=true;video.play().catch(()=>{});return true;
            })()"""))
            if play_attempted:
                browser.wait(max(5, min(60, float(seconds))))
        state = browser.evaluate("""(()=>{
          const text=document.body ? document.body.innerText : '';
          const root=document.querySelector('#app');
          return {title:document.title,ready_state:document.readyState,
            host:location.hostname,path:location.pathname,
            hash_route:location.hash.split('?')[0],
            app_prompt:/请在.*客户端|下载.*客户端|打开中国移动APP|打开APP观看/.test(text),
            login_prompt:/登录后|请登录|登录\/注册/.test(text),
            sms_prompt:/验证码|短信验证/.test(text),
            vue_app_present:!!(root && (root.__vue__ || root.__vue_app__)),
            cmcc_bridge_object_present:!!(window.cmcc || window.leadeon),
            visible_hints:['请在客户端打开','请在中国移动APP打开','活动已结束','暂无视频','网络异常','加载失败']
              .filter(hint=>text.includes(hint)),
            videos:Array.from(document.querySelectorAll('video')).map(video=>({
              ready_state:video.readyState,paused:video.paused,
              current_time:video.currentTime,ended:video.ended,
              has_source:!!(video.currentSrc || video.src)}))};
        })()""")
        if not isinstance(state, dict):
            raise ActivityError("真实视频页面没有返回可验证的观察结果")
        state.update(play_attempted=play_attempted,already_done_before_attempt=already_done,
                     completed_media_guard_installed=already_done,
                     authentication=auth_evidence,
                     observed_requests=list(browser.observed_requests.values()),
                     known_task_write_count=sum(row["known_task_write"] for row in browser.observed_requests.values()))
        state["new_business_completion_requires_server_recheck"] = True
        return state
