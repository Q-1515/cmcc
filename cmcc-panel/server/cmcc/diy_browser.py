"""Render verified DIY destinations in a temporary, isolated real Chrome."""

import base64
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from curl_cffi import requests

from .activities import ActivityError, BASE
from .coc_browser import SeedBrowser, chrome_binary
from .execution import mark_business_write_started
from .h5_channel import GAME_REDIRECT


# These are real Vue states populated by the official JWT login and portal
# requests.  Reading them neither invokes nor substitutes a native callback.
_GAME_READY = """(() => {
  const app = document.querySelector('#appShell');
  const home = document.querySelector('.home-page');
  const store = app && app.__vue__ && app.__vue__.$store;
  const state = store && store.state;
  const page = home && home.__vue__;
  return !!(state && state.isLoggedIn === true && state.userInfo &&
            state.userInfo.userId && page && page.loading === false &&
            page.gamesById && Object.keys(page.gamesById).length > 0);
})()"""


class DiyBrowser:
    """Only inject the genuine QWHD session into its own host and path."""

    def __init__(self, client, binary=None):
        match = re.search(r"(?:^|;\s*)QWHD_SESSION_TOKEN=([^;\r\n]+)", client.headers.get("Cookie", ""))
        if client.prefix != "/qwhdhub/" or not match:
            raise ActivityError("DIY 浏览缺少有效的独立活动会话")
        self.binary = binary or chrome_binary()
        if not self.binary:
            raise ActivityError("DIY 网页浏览需要可用的 Chrome")
        self._token = match.group(1)
        self._user_agent = client.headers["User-Agent"]
        self.progress = client.progress
        self._profile = self._process = self._session = self._websocket = None
        self._next_id = 0
        self._fragments = []
        self._documents = []
        self._game_responses = []
        self._secrets = {self._token}
        self._main_frame = None
        self._visited = set()

    def __enter__(self):
        try:
            self._start()
            return self
        except Exception as error:
            self.close()
            if isinstance(error, ActivityError):
                raise
            raise ActivityError("DIY 浏览器启动失败，请检查 Chrome 运行环境") from None

    def __exit__(self, *args):
        self.close()

    def _start(self):
        self._profile = tempfile.TemporaryDirectory(prefix="cmcc-diy-chrome-")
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
            raise ActivityError("DIY 浏览器调试接口未就绪")
        port = port_file.read_text().splitlines()[0]
        if not re.fullmatch(r"\d{1,5}", port) or not 0 < int(port) < 65536:
            raise ActivityError("DIY 浏览器本地调试地址格式不正确")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:" + port + "/json/list", timeout=5) as response:
            pages = json.load(response)
        page = next((item for item in pages if isinstance(item, dict) and item.get("type") == "page"), None)
        address = page.get("webSocketDebuggerUrl") if page else None
        target = urlsplit(address) if isinstance(address, str) else None
        if (target is None or target.scheme != "ws" or target.hostname != "127.0.0.1"
                or target.port != int(port) or target.username or target.password):
            raise ActivityError("DIY 浏览器本地会话格式不正确")
        self._session = requests.Session(trust_env=False)
        self._websocket = self._session.ws_connect(address, timeout=5)
        self.call("Page.enable")
        self.call("Network.enable")
        self._main_frame = self.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.call("Network.setUserAgentOverride", {"userAgent": self._user_agent})
        cookie = self.call("Network.setCookie", {"name": "QWHD_SESSION_TOKEN", "value": self._token,
                                                "url": BASE + "/qwhdhub/", "path": "/qwhdhub/",
                                                "secure": True, "httpOnly": True})
        if cookie.get("success") is not True:
            raise ActivityError("DIY 浏览器活动会话未正确绑定")

    def _receive(self, deadline):
        # Reuse only CDP frame transport; no Coc auth initializer is invoked.
        message = SeedBrowser._receive(self, deadline)
        if message and message.get("method") == "Network.responseReceived":
            params = message.get("params", {})
            if params.get("type") == "Document" and params.get("frameId") == self._main_frame:
                self._documents.append(params.get("response", {}))
            response = params.get("response", {})
            target = urlsplit(str(response.get("url") or ""))
            if (target.netloc == "mygames.gpcard.cn"
                    and target.path in ("/mygames/api/user/login", "/mygames/api/portal/modpage")):
                self._game_responses.append({"request_id": params.get("requestId"),
                                             "path": target.path, "status": response.get("status"),
                                             "query": parse_qs(target.query)})
        return message

    def call(self, method, params=None, timeout=10):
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
                        raise ActivityError("DIY 浏览器页面调用未成功")
                    return message.get("result", {})
            raise ActivityError("DIY 浏览器页面响应超时，未重复执行跳转")
        except ActivityError as error:
            raise ActivityError(str(error).replace("豆苗", "DIY")) from None
        except Exception:
            raise ActivityError("DIY 浏览器连接中断，未重复执行跳转") from None

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if result.get("exceptionDetails"):
            raise ActivityError("DIY 官方页面尚未就绪")
        return result.get("result", {}).get("value")

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                if self._receive(deadline) is None:
                    break
        except Exception:
            raise ActivityError("DIY 浏览器连接中断，待服务端结果复查") from None

    def visit(self, url, seconds=0, task_key=None, ready_expression=None):
        target = urlsplit(url)
        if (target.scheme != "https" or not target.netloc or target.username or target.password
                or any(character in url for character in "\r\n")):
            raise ActivityError("DIY 浏览页面地址格式不正确")
        visit_key = task_key or url
        if visit_key in self._visited:
            raise ActivityError("DIY 目标页面本次已访问，停止重复跳转")
        if type(seconds) not in (int, float) or not 0 <= seconds <= 300:
            raise ActivityError("DIY 浏览停留时长格式不正确")
        self._visited.add(visit_key)
        self._documents.clear()
        if target.netloc == "wx.10086.cn" and target.path.startswith("/qwhdhub/diyTask/startBrowse/"):
            mark_business_write_started(self.progress)
        result = self.call("Page.navigate", {"url": url})
        if result.get("errorText"):
            raise ActivityError("DIY 官方目标页面未成功打开")
        deadline = time.monotonic() + 25
        page = None
        expected_redirect = None
        if (target.netloc == "h.app.coc.10086.cn"
                and target.path == "/cmcc-app/authorization/authorization.html"):
            values = parse_qs(target.query).get("redirectUri", [])
            if len(values) == 1:
                expected_redirect = urlsplit(values[0])
        expression = "({ready:document.readyState,url:location.href,type:document.contentType,title:document.title,text:document.body?document.body.innerText:''})"
        ready = ready_expression is None
        while time.monotonic() < deadline:
            page = self.evaluate(expression)
            if ready_expression is not None:
                ready = self.evaluate(ready_expression) is True
            current = urlsplit(page.get("url", "")) if isinstance(page, dict) else None
            redirected = (expected_redirect is None or current is not None
                          and (current.hostname, current.path) == (expected_redirect.hostname, expected_redirect.path))
            if isinstance(page, dict) and page.get("ready") != "loading" and self._documents and redirected and ready:
                break
            self.wait(.25)
        if expected_redirect is not None and not redirected:
            raise ActivityError("该授权页面需要 App 原生登录回调，尚未进入实际游戏页面")
        if not ready:
            raise ActivityError("小游戏精选真实登录或游戏列表未在限时内加载，停止完成上报")
        response = self._documents[-1] if self._documents else {}
        final = urlsplit(page.get("url", "")) if isinstance(page, dict) else None
        if (not page or not final or final.scheme != "https" or response.get("status") != 200
                or page.get("type") != "text/html"):
            raise ActivityError("DIY 官方目标页面未在限时内成功加载")
        if seconds:
            self.progress("[等待] 官方网页实际停留 %g 秒" % seconds)
            remaining = seconds
            while remaining:
                duration = min(30, remaining)
                self.wait(duration)
                remaining -= duration
        page = self.evaluate(expression)
        final = urlsplit(page.get("url", "")) if isinstance(page, dict) else None
        response = self._documents[-1] if self._documents else {}
        document_url = urlsplit(str(response.get("url") or ""))
        if (not final or final.scheme != "https" or response.get("status") != 200
                or page.get("type") != "text/html" or page.get("ready") == "loading"
                or document_url.netloc != final.netloc):
            raise ActivityError("DIY 浏览期间目标页面已失效，停止完成上报")
        if ready_expression is not None and self.evaluate(ready_expression) is not True:
            raise ActivityError("小游戏精选浏览期间真实登录或游戏列表已失效，停止完成上报")
        def mask(value):
            value = str(value)
            for secret in self._secrets:
                if secret:
                    value = value.replace(secret, "[登录会话已隐藏]")
            return re.sub(r"1[3-9]\d{9}", "[手机号已隐藏]", value)[:2000]
        return {"http_status": 200, "host": final.hostname, "path": final.path,
                "title": mask(page.get("title", "")), "page_text": mask(page.get("text", "")),
                "dwell_seconds": seconds, "real_chrome": True}

    def _game_response(self, row):
        if row.get("status") != 200 or not row.get("request_id"):
            raise ActivityError("小游戏精选实际接口没有成功响应")
        result = self.call("Network.getResponseBody", {"requestId": row["request_id"]})
        try:
            body = result["body"]
            if result.get("base64Encoded"):
                body = base64.b64decode(body, validate=True).decode("utf-8")
            value = json.loads(body)
        except (KeyError, ValueError, TypeError, UnicodeError):
            raise ActivityError("小游戏精选实际接口响应格式不正确") from None
        if not isinstance(value, dict):
            raise ActivityError("小游戏精选实际接口响应不是有效对象")
        return value

    def visit_game_channel(self, jwt, seconds=0, task_key=None):
        if (not isinstance(jwt, str) or not jwt or len(jwt) > 8192
                or re.search(r"[\s\x00-\x1f\x7f]", jwt)):
            raise ActivityError("小游戏精选缺少有效的官方 JWT")
        self._secrets.add(jwt)
        self._game_responses.clear()
        result = self.visit(GAME_REDIRECT + "?jwt=" + quote(jwt, safe="") + "#/home", seconds,
                            task_key=task_key, ready_expression=_GAME_READY)
        if (result.get("host"), result.get("path")) != ("mygames.gpcard.cn", "/game-center.html"):
            raise ActivityError("小游戏精选网页没有停留在官方登录目标")
        logins = [row for row in self._game_responses if row["path"] == "/mygames/api/user/login"]
        portals = [row for row in self._game_responses if row["path"] == "/mygames/api/portal/modpage"]
        if len(logins) != 1 or len(portals) != 1 or logins[0]["query"].get("jwt") != [jwt]:
            raise ActivityError("小游戏精选未观察到一次真实 JWT 登录和游戏列表查询")
        login = self._game_response(logins[0])
        user = login.get("data")
        if login.get("code") not in (0, 200) or not isinstance(user, dict) or not user.get("userId"):
            raise ActivityError("小游戏精选实际登录未返回有效用户")
        if portals[0]["query"].get("userId") != [str(user["userId"])]:
            raise ActivityError("小游戏精选游戏列表没有绑定刚登录的真实用户")
        portal = self._game_response(portals[0])
        games = portal.get("allGames")
        if not isinstance(games, list) or not games or any(not isinstance(game, dict) for game in games):
            raise ActivityError("小游戏精选实际游戏列表为空或格式不正确")
        result.update(authenticated=True, authentication_source="official_jwt_login",
                      portal_game_count=len(games), login_requests=1, portal_requests=1,
                      gameplay_writes=0)
        return result

    def close(self):
        self._token = ""
        self._fragments.clear()
        self._documents.clear()
        self._game_responses.clear()
        self._secrets.clear()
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
                        self._process.kill()
                        self._process.wait(timeout=5)
            self._process = None
        if self._profile is not None:
            self._profile.cleanup()
            self._profile = None
