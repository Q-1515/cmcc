"""Execute the official seed task buttons in an isolated real Chrome session."""

import json
import os
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from curl_cffi import CurlECode, CurlError, CurlInfo, CurlWsFlag, requests

from .activities import ActivityError
from .execution import mark_business_write_started

ORIGIN = "https://dev.coc.10086.cn"
CANVAS = "/coc3/canvas/rightsmarket-h5-canvas/online/"
SEED_ENTRY = ORIGIN + CANVAS + "2026dmycj"
# Task 3243 was genuinely clicked, but its completion chain is still unknown.
# Keep it in the review evidence rather than retrying it during normal runs.
BROWSE_TASK_IDS = frozenset((3097, 3098, 3099, 3108, 3244, 3245, 3246, 3247))
# EXPIRES_TIME is 30 minutes in the official canvas authentication store.
LOGIN_MINUTES = 30


def chrome_binary():
    """Return a usable local browser path; missing Chrome removes browse scope."""
    explicit = os.environ.get("CMCC_CHROME_BINARY")
    if explicit:
        return explicit if Path(explicit).is_file() and os.access(explicit, os.X_OK) else None
    for candidate in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                      "C:/Program Files/Google/Chrome/Application/chrome.exe",
                      "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def can_browse(task):
    """Only verified free canvas browsing tasks are executable in this browser."""
    if (not isinstance(task, dict) or type(task.get("taskId")) is not int
            or task["taskId"] not in BROWSE_TASK_IDS or type(task.get("taskType")) is not int
            or task["taskType"] != 1 or type(task.get("unfinishRedirectType")) is not int
            or task["unfinishRedirectType"] != 1 or type(task.get("isVipPass")) not in (bool, int)
            or task.get("isVipPass") not in (True, 1)):
        return False
    title, button, url = (task.get("taskMainTitle"), task.get("unfinishButtonText"),
                          task.get("unfinishRedirectUrl"))
    if (not isinstance(title, str) or not title.strip() or len(title) > 100
            or not isinstance(button, str) or button not in ("去浏览", "去看看")
            or not isinstance(url, str) or any(c in title + url for c in "\r\n")):
        return False
    try:
        target = urlsplit(url)
        return (target.scheme == "https" and target.hostname == "dev.coc.10086.cn"
                and target.port in (None, 443) and not target.username and not target.password
                and bool(re.fullmatch(re.escape(CANVAS) + r"[A-Za-z0-9_-]+", target.path)))
    except ValueError:
        return False



class SeedBrowser:
    """The official page registers visits; this module only clicks its real UI."""

    def __init__(self, user_info, binary, progress=lambda _: None):
        if (not isinstance(user_info, dict) or not isinstance(user_info.get("phone"), str)
                or not user_info["phone"] or any(c in user_info["phone"] for c in "\r\n")):
            raise ActivityError("豆苗浏览缺少有效的活动登录状态")
        self._initialize(binary, progress, user_info)

    def _initialize(self, binary, progress, user_info):
        if not binary:
            raise ActivityError("豆苗浏览程序不可用")
        self.user_info = dict(user_info)
        self.binary, self.progress = binary, progress
        self._profile = self._process = self._session = self._websocket = None
        self._next_id, self._clicked = 0, set()
        self._fragments = []

    def __enter__(self):
        try:
            self._start()
            return self
        except Exception as error:
            self.close()
            if isinstance(error, ActivityError):
                raise
            raise ActivityError("豆苗浏览器启动失败，请检查 Chrome 运行环境") from None

    def __exit__(self, *args):
        self.close()

    def _start(self):
        self._profile = tempfile.TemporaryDirectory(prefix="cmcc-seed-chrome-")
        args = [self.binary, "--headless=new", "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1", "--user-data-dir=" + self._profile.name,
                "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage"]
        if (os.environ.get("CMCC_CHROME_NO_SANDBOX") == "1"
                or hasattr(os, "geteuid") and os.geteuid() == 0):
            args.append("--no-sandbox")
        args.append("about:blank")
        with open(os.devnull, "wb") as quiet:
            self._process = subprocess.Popen(args, stdout=quiet, stderr=quiet, start_new_session=True)
        port_file = Path(self._profile.name) / "DevToolsActivePort"
        deadline = time.monotonic() + 10
        while (not port_file.exists() and self._process.poll() is None
               and time.monotonic() < deadline):
            time.sleep(.1)
        if not port_file.exists():
            raise ActivityError("豆苗浏览器调试接口未就绪")
        port = port_file.read_text().splitlines()[0]
        if not re.fullmatch(r"\d{1,5}", port) or not 0 < int(port) < 65536:
            raise ActivityError("豆苗浏览器本地调试地址格式不正确")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:" + port + "/json/list", timeout=5) as response:
            pages = json.load(response)
        page = next((p for p in pages if isinstance(p, dict) and p.get("type") == "page"), None)
        address = page.get("webSocketDebuggerUrl") if page else None
        target = urlsplit(address) if isinstance(address, str) else None
        if (target is None or target.scheme != "ws" or target.hostname != "127.0.0.1"
                or target.port != int(port) or target.username or target.password):
            raise ActivityError("豆苗浏览器本地会话格式不正确")
        self._session = requests.Session(trust_env=False)
        self._websocket = self._session.ws_connect(address, timeout=5)
        self.call("Page.enable")
        if not self.user_info:
            return
        now = int(time.time() * 1000)
        auth = {"user_info": self.user_info, "login_flag": {
            "isLogin": 1, "expires": now + LOGIN_MINUTES * 60 * 1000,
            "loginTimestamp": now, "currentRenewTimes": 0}}
        source = ("if(location.origin===" + json.dumps(ORIGIN) + "){"
                  "localStorage.setItem('canvasworkbenchweb_auth',"
                  + json.dumps(json.dumps(auth, ensure_ascii=False)) + ");}")
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": source})

    def _receive(self, deadline):
        """Drain curl's buffered frames before waiting for its socket to wake."""
        fd = self._websocket.curl.getinfo(CurlInfo.ACTIVESOCKET)
        while time.monotonic() < deadline:
            try:
                chunk, frame = self._websocket.recv_fragment()
            except CurlError as error:
                if error.code != CurlECode.AGAIN:
                    raise
                select.select([fd], [], [], min(.2, max(.001, deadline - time.monotonic())))
                continue
            if frame.flags & CurlWsFlag.CLOSE:
                raise ActivityError("豆苗浏览器连接已关闭，待服务端结果复查")
            self._fragments.append(chunk)
            if frame.bytesleft == 0 and not frame.flags & CurlWsFlag.CONT:
                raw = b"".join(self._fragments)
                self._fragments.clear()
                message = json.loads(raw)
                if not isinstance(message, dict):
                    raise ActivityError("豆苗浏览器页面响应格式不正确")
                return message
        return None

    def call(self, method, params=None, timeout=10):
        """A CDP command is sent once. Responses are bounded and never logged."""
        try:
            self._next_id += 1
            wanted = self._next_id
            self._websocket.send_json({"id": wanted, "method": method, "params": params or {}})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                message = self._receive(deadline)
                if message is None:
                    break
                if message.get("id") == wanted:
                    if "error" in message:
                        raise ActivityError("豆苗浏览器页面调用未成功")
                    return message.get("result", {})
            raise ActivityError("豆苗浏览器页面响应超时，未重复执行点击")
        except ActivityError:
            raise
        except Exception:
            raise ActivityError("豆苗浏览器连接中断，未重复执行点击") from None

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if result.get("exceptionDetails"):
            raise ActivityError("豆苗官方页面尚未就绪")
        return result.get("result", {}).get("value")

    def wait(self, seconds):
        """Allow the real page JavaScript to run while draining CDP events."""
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                if self._receive(deadline) is None:
                    break
        except Exception:
            raise ActivityError("豆苗浏览器连接中断，待服务端结果复查") from None

    def _wait_for(self, expression, timeout=25, stage="官方任务页面"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.evaluate(expression):
                    return
            except ActivityError:
                # Only DOM observations are retried, never a click or visit.
                pass
            self.wait(.25)
        raise ActivityError("豆苗%s未在限时内就绪" % stage)

    @staticmethod
    def _task_expression(task, click=False):
        # Read the official component's item identity when available, and
        # require the same unique visible title/button before firing its UI.
        spec = json.dumps({"id": task["taskId"], "type": task["taskType"], "title": task["taskMainTitle"].strip(),
                           "button": task["unfinishButtonText"],
                           "url": task["unfinishRedirectUrl"]}, ensure_ascii=False)
        action = "matches[0].click();return true" if click else "return true"
        return """(()=>{
          const expected=%s;
          const matches=Array.from(document.querySelectorAll('.taskList-popup .task-item'))
            .filter(row=>{
              const title=row.querySelector('.title1 .inner-text');
              const btn=row.querySelector('.btn-box .btn > span');
              const item=row.__vue__ && row.__vue__.item;
              const identity=item ? String(item.taskId)===String(expected.id) && !item.isFinish &&
                item.taskType===expected.type && item.unfinishRedirectType===1 &&
                item.taskMainTitle.trim()===expected.title && item.unfinishRedirectUrl===expected.url :
                title && title.innerText.trim()===expected.title;
              return row.getClientRects().length && title && btn &&
                identity && btn.innerText.trim()===expected.button;
            }).map(row=>row.querySelector('.btn-box .btn > span'));
          if(matches.length!==1)return false;
          %s;
        })()""" % (spec, action)

    def visit_task(self, task):
        if not can_browse(task) or task.get("isFinish") not in (0, False):
            raise ActivityError("豆苗浏览任务尚未核验或已完成，停止点击")
        self._open_task_page(task)

    def _open_task_page(self, task):
        task_id = task["taskId"]
        if task_id in self._clicked:
            raise ActivityError("豆苗浏览任务本次已尝试，停止重复点击")
        channel = parse_qs(urlsplit(task["unfinishRedirectUrl"]).query).get("channelCode", [])
        source = SEED_ENTRY
        if len(channel) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,50}", channel[0]):
            source += "?" + urlencode({"channelCode": channel[0]})
        self.call("Page.navigate", {"url": source})
        # The button is painted before the home API resolves. The official
        # handler ignores premature clicks while resultCode/status are unset.
        self._wait_for("""(()=>{
          let el=document.querySelector('img.content-btn');
          while(el){
            const vm=el.__vue__;
            if(vm && vm.$options.name==='GetRightBeanAreaComp')
              return vm.resultCode===0 && vm.status===1 && Number(vm.taskListId)>0;
            el=el.parentElement;
          }
          return false;
        })()""", stage="官方首页数据")
        self.wait(2)
        if not self.evaluate("(()=>{const el=document.querySelector('img.content-btn');"
                             "if(!el)return false;el.click();return true})()"):
            raise ActivityError("豆苗官方任务列表未打开")
        self._wait_for(self._task_expression(task), stage="官方任务按钮")
        self._clicked.add(task_id)
        mark_business_write_started(self.progress)
        self.progress("[步骤] 执行豆苗官方任务按钮：任务%s" % task_id)
        if not self.evaluate(self._task_expression(task, click=True)):
            raise ActivityError("豆苗官方任务按钮状态变化，停止再次点击")
        target_path = urlsplit(task["unfinishRedirectUrl"]).path
        self._wait_for("location.origin===" + json.dumps(ORIGIN)
                       + " && location.pathname===" + json.dumps(target_path)
                       + " && document.readyState!=='loading'", stage="真实任务目标页面")
        self.wait(2)

    def close(self):
        self.user_info.clear()
        self._fragments.clear()
        if self._websocket is not None:
            try:
                self._websocket.close()
            except Exception:
                pass
            self._websocket = None
        if self._session is not None:
            self._session.close()
            self._session = None
        if self._process is not None:
            if self._process.poll() is None:
                try:
                    if os.name == "nt":
                        self._process.terminate()
                    else:
                        os.killpg(self._process.pid, signal.SIGTERM)
                    self._process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    if self._process.poll() is None:
                        if os.name == "nt":
                            self._process.kill()
                        else:
                            os.killpg(self._process.pid, signal.SIGKILL)
                        self._process.wait(timeout=5)
            self._process = None
        if self._profile is not None:
            self._profile.cleanup()
            self._profile = None


class OfficialPageBrowser(SeedBrowser):
    """Isolated official H5 pages with their own URL-bound SSO, without Coc auth."""

    HOSTS = frozenset(("h.139.com", "cloud.139.com", "capp.139.com", "qqt.cmicrwx.cn", "yun.139.com"))

    def __init__(self, binary, progress=lambda _: None):
        self._initialize(binary, progress, {})

    def open_page(self, url, settle_seconds=5):
        try:
            target = urlsplit(url)
            allowed = (target.scheme == "https" and target.hostname in self.HOSTS
                       and target.port in (None, 443) and not target.username and not target.password)
        except ValueError:
            allowed = False
        if not allowed or any(c in url for c in "\r\n"):
            raise ActivityError("未核验的官方H5浏览地址")
        self.call("Page.navigate", {"url": url})
        self._wait_for("document.readyState!=='loading' && !!document.body", stage="官方H5页面")
        self.wait(settle_seconds)

    def page_state(self):
        return self.evaluate("({host:location.host,path:location.pathname,title:document.title,"
                             "text:document.body.innerText.slice(0,8000)})")
