"""Enter official partner H5 pages and capture their real completion return."""

import json
import re
from urllib.parse import urlsplit

from .activities import ActivityError
from .coc_browser import chrome_binary
from .task_center_browser import TaskReviewBrowser


class PartnerReviewBrowser(TaskReviewBrowser):
    """Keep partner login separate and stop a captured CMCC return before load."""

    def __init__(self, binary, task_id, progress=lambda _: None):
        self.task_id = str(task_id)
        self.return_url = None
        self.native_navigations = []
        super().__init__(binary, progress=progress)
        self.media_selector = "video,audio"

    def _send(self, method, params):
        # An event handler cannot wait for its own CDP reply: an outer command
        # might be awaiting a response. The one-shot reply is drained normally.
        self._next_id += 1
        self._websocket.send_json({"id": self._next_id, "method": method, "params": params})

    def _receive(self, deadline):
        event = super()._receive(deadline)
        if not isinstance(event, dict):
            return event
        data = event.get("params") or {}
        if event.get("method") == "Fetch.requestPaused":
            url = str((data.get("request") or {}).get("url") or "")
            target = urlsplit(url)
            from .partner_tasks import RETURN_PATHS, _url_params
            if (target.scheme == "https" and target.netloc == "wx.10086.cn"
                    and target.path in RETURN_PATHS):
                try:
                    params = _url_params(url)
                except ActivityError:
                    params = {}
                if params.get("pageResource") and self.return_url is None:
                    self.return_url = url
                # The normal official page would submit the receipt on mount.
                # The script instead checks the account and uses its journal.
                self._send("Fetch.failRequest", {"requestId": data["requestId"], "errorReason": "Aborted"})
            else:
                self._send("Fetch.continueRequest", {"requestId": data["requestId"]})
        elif event.get("method") == "Page.frameRequestedNavigation":
            target = urlsplit(str(data.get("url") or ""))
            if target.scheme and target.scheme not in ("http", "https", "about", "data", "blob"):
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9.+-]{0,40}", target.scheme):
                    self.native_navigations.append(target.scheme)
        return event

    def page_state(self, expected_phone=None):
        phone = json.dumps(expected_phone, ensure_ascii=True)
        result = self.evaluate(r"""(()=>{
          const visible=node=>{const r=node.getBoundingClientRect(),s=getComputedStyle(node);
            return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
          const text=document.body?document.body.innerText:'';
          const inputs=Array.from(document.querySelectorAll('input')).filter(visible);
          const codeInput=inputs.some(node=>/验证码|短信/.test(node.placeholder||'')||
            /(?:sms|captcha|verify|verification).*code|smscode/i.test(node.name||node.id||''));
          const mobileInput=inputs.some(node=>node.type==='tel'||/手机号|手机号码/.test(node.placeholder||''));
          const buttons=Array.from(document.querySelectorAll('button,a,[role=button]')).filter(visible)
            .map(node=>(node.innerText||'').trim());
          const captcha=codeInput||(mobileInput&&buttons.some(t=>/获取验证码|发送验证码|短信登录/.test(t)));
          const articles=Array.from(document.querySelectorAll('.chapter-content,.read-content,.reader-content,.article-content'))
            .filter(visible).filter(node=>(node.innerText||'').length>=200);
          const media=Array.from(document.querySelectorAll('video,audio')).filter(visible);
          const phones=text.match(/(?<!\d)1[3-9]\d{9}(?!\d)/g)||[];
          const expected=EXPECTED;
          const timed=text.match(/(?:观看|阅读|收听|听书)(?:满|够)?\s*(\d{1,3})\s*秒/);
          return {host:location.hostname,path:location.pathname,ready_state:document.readyState,
            captcha_required:captcha,login_prompt:/请登录|登录后|登录\/注册|立即登录/.test(text),
            app_prompt:/请在.*(?:APP|客户端)打开|打开.*APP(?:观看|阅读)|下载.*(?:APP|客户端)/i.test(text),
            article_present:articles.length>0,media_present:media.length>0,
            visible_phone_matches:phones.length>0&&phones.every(value=>value===expected),
            visible_phone_mismatch:!!expected&&phones.some(value=>value!==expected),
            required_seconds:timed?Number(timed[1]):null,
            source_platform:/iPhone|iPad|iPod/i.test(navigator.userAgent)?'ios':
              /Android/i.test(navigator.userAgent)?'android':'web',
            visible_hints:['请先登录','请登录','获取验证码','短信登录','请在客户端打开','活动已结束','网络异常','加载失败','暂无内容']
              .filter(hint=>text.includes(hint))};
        })()""".replace("EXPECTED", phone))
        if not isinstance(result, dict):
            raise ActivityError("合作方页面没有返回可核验的真实状态")
        return result

    def click_business_entry(self):
        """Click an actual free reading/watching/login entry shown by the page."""
        return self.evaluate("""(()=>{
          const allowed=['去观看','去阅读','去听书','去收听','开始阅读','继续阅读','立即观看','去登录','立即登录','登录'];
          const visible=node=>{const r=node.getBoundingClientRect(),s=getComputedStyle(node);
            return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
          const candidates=Array.from(document.querySelectorAll('button,a,[role=button]')).filter(visible)
            .filter(node=>allowed.includes((node.innerText||'').trim()));
          if(candidates.length!==1)return null;
          const node=candidates[0],label=node.innerText.trim();
          if(node.disabled)return null;
          node.click();return label;
        })()""")


def collect_partner_receipt(client, task, launch, expected_phone=None):
    """Try real business UI; a timer alone can never create a completion receipt."""
    binary = chrome_binary()
    if not binary:
        return None, {"browser_available": False, "captcha_required": False,
                      "real_return_received": False, "reason": "真实浏览器不可用"}
    from .partner_tasks import official_business_pages
    business_pages = official_business_pages(launch)
    evidence = {"browser_available": True, "partner": launch["partner"],
                "captcha_required": False, "business_actions": [], "page_attempts": [],
                "embedded_business_page_count": len(business_pages), "real_return_received": False,
                "native_entry_available": bool(launch["native"]), "cmcc_cookie_copied": False}
    with PartnerReviewBrowser(binary, task["taskId"], progress=client.progress) as browser:
        browser.call("Network.enable")
        browser.call("Emulation.setDeviceMetricsOverride", {"width": 430, "height": 900,
                                                           "deviceScaleFactor": 1, "mobile": True})
        browser.call("Fetch.enable", {"patterns": [{"urlPattern": "https://wx.10086.cn/qwhdhub/qwhdmark/*",
                                                     "requestStage": "Request"}]})
        expected_phone = expected_phone or getattr(client, "account_phone", None)
        state = {}

        def observe():
            current = browser.page_state(expected_phone)
            if current.get("visible_phone_mismatch"):
                raise ActivityError("合作方可见登录手机号与当前任务账号不一致，停止业务交互")
            return current

        for index, url in enumerate([launch["url"], *business_pages]):
            target = urlsplit(url)
            page = {"source": "official_launch" if index == 0 else "official_embedded_business_page",
                    "host": target.hostname, "path": target.path, "loaded": False,
                    "business_actions": []}
            evidence["page_attempts"].append(page)
            try:
                browser.call("Page.navigate", {"url": url})
                browser._wait_for("location.href!=='about:blank' && document.readyState==='complete'",
                                  timeout=25, stage="合作方官方入口" if index == 0 else "合作方原始业务页")
                browser.wait(2)
            except ActivityError:
                page["reason"] = "真实页面未完成可核验加载"
                if browser.return_url:
                    break
                continue
            state = observe()
            page["loaded"] = state.get("ready_state", "complete") == "complete"
            for _ in range(3):
                if browser.return_url or state.get("captcha_required"):
                    break
                if state.get("app_prompt") and not state.get("media_present") and not state.get("article_present"):
                    break
                action = browser.click_business_entry()
                if not action:
                    break
                page["business_actions"].append(action)
                browser.wait(2)
                state = observe()
            if (not browser.return_url and not state.get("captcha_required")
                    and not state.get("login_prompt") and state.get("media_present")):
                seconds = state.get("required_seconds")
                seconds = seconds if type(seconds) is int and 0 < seconds <= 60 else 5
                page["media_evidence"] = browser.watch_media(1, seconds)
                page["business_actions"].append("实际播放媒体")
                browser.wait(2)
                state = observe()
            elif (not browser.return_url and not state.get("captcha_required")
                  and not state.get("login_prompt") and state.get("article_present")):
                seconds = state.get("required_seconds")
                seconds = seconds if type(seconds) is int and 0 < seconds <= 60 else 5
                for _ in range(3):
                    browser.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 215, "y": 600,
                                                              "deltaX": 0, "deltaY": 420})
                    browser.wait(seconds / 3)
                page["business_actions"].append("实际滚动阅读")
                browser.wait(2)
                state = observe()
            page["page_state"] = state
            evidence["business_actions"].extend(page["business_actions"])
            if browser.return_url or state.get("captcha_required"):
                break
        evidence.update(page_state=state, captcha_required=bool(state.get("captcha_required")),
                        native_navigation_schemes=sorted(set(browser.native_navigations)),
                        observed_requests=list(browser.observed_requests.values()),
                        real_return_received=browser.return_url is not None)
        if not browser.return_url:
            return None, evidence
        return {"taskId": str(task["taskId"]), "url": browser.return_url,
                "source_platform": state.get("source_platform")}, evidence
