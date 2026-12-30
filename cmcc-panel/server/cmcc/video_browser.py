"""Run the official author page without fabricating login or follow callbacks."""

import json
from urllib.parse import parse_qs, urlsplit

from .activities import ActivityError
from .diy_browser import DiyBrowser
from .execution import mark_business_write_started
from .video_h5 import AUTHOR_FINISH, AUTHOR_FOLLOW, AUTHOR_PAGE, AUTHOR_TASK, VIDEO_ORIGIN


AUTHOR_COMPONENT = """
const roots=Array.from(document.querySelectorAll('*')).map(node=>node.__vue__).filter(Boolean);
const queue=roots.slice(),seen=new Set();let author=null;
while(queue.length&&seen.size<3000){
  const vm=queue.shift();if(!vm||seen.has(vm))continue;seen.add(vm);
  if(vm.$options&&vm.$options.name==='AuthorPageNew'&&vm.authorInfo){author=vm;break;}
  if(Array.isArray(vm.$children))queue.push(...vm.$children);
}
const focus=author&&author.$refs&&author.$refs.videoDayActivityFocusRef;
const task=focus&&focus.videoDayActivityFocusData;
"""


class VideoTaskBrowser(DiyBrowser):
    def __init__(self, client, binary=None):
        super().__init__(client, binary)
        self._video_requests = {}
        self._follow_clicked = False

    def _receive(self, deadline):
        message = super()._receive(deadline)
        if not isinstance(message, dict):
            return message
        data = message.get("params") or {}
        if message.get("method") == "Network.requestWillBeSent":
            request = data.get("request") or {}
            target = urlsplit(str(request.get("url") or ""))
            if target.hostname == "v.cmcc-cs.cn" and target.path in (AUTHOR_TASK, AUTHOR_FOLLOW, AUTHOR_FINISH):
                row = {"host": target.hostname, "path": target.path, "method": request.get("method"),
                       "http_status": None, "business_write": target.path in (AUTHOR_FOLLOW, AUTHOR_FINISH)}
                if target.path == AUTHOR_FOLLOW:
                    try:
                        status = json.loads(request.get("postData") or "{}").get("status")
                    except (ValueError, AttributeError):
                        status = None
                    row["requested_follow_status"] = status if status in (0, 1) else None
                elif target.path in (AUTHOR_TASK, AUTHOR_FINISH):
                    row["genuine_token_supplied"] = bool(parse_qs(target.query).get("token"))
                self._video_requests[data.get("requestId")] = row
                if row["business_write"]:
                    mark_business_write_started(self.progress)
        elif message.get("method") == "Network.responseReceived":
            row = self._video_requests.get(data.get("requestId"))
            if row is not None:
                row["http_status"] = (data.get("response") or {}).get("status")
        return message

    def author_state(self, expected_token):
        expression = ("(()=>{" + AUTHOR_COMPONENT + "const expected=" + json.dumps(expected_token) + ";"
                      "const text=document.body?document.body.innerText:'';"
                      "return {host:location.hostname,path:location.pathname,ready_state:document.readyState,"
                      "author_component_present:!!author,logged_in:!!(author&&author.$store&&author.$store.getters.isLogin),"
                      "author_id:author&&author.authorInfo.authorId,is_follower:author&&author.authorInfo.isFollower,"
                      "task_overlay_present:!!focus,task_overlay_visible:!!(focus&&focus.isShow),"
                      "task_status:task&&task.status,genuine_ctoken_present:!!(task&&task.cToken),"
                      "task_context_matches:!!(task&&task.jtToken===expected&&expected),"
                      "login_prompt:/请登录|登录后|登录\\/注册/.test(text),"
                      "visible_hints:['获取信息失败','活动已结束','网络异常','加载失败','打开中国移动APP']"
                      ".filter(hint=>text.includes(hint))};})()")
        state = self.evaluate(expression)
        if not isinstance(state, dict):
            raise ActivityError("官方作者页面没有返回可核验的任务状态")
        return state

    def click_follow(self, expected_token):
        """Click the original visible button once, only while actually unfollowed."""
        if self._follow_clicked:
            raise ActivityError("作者关注已实际尝试，停止重复点击")
        expression = ("(()=>{" + AUTHOR_COMPONENT + "const expected=" + json.dumps(expected_token) + ";"
                      "if(location.origin!==" + json.dumps(VIDEO_ORIGIN) + "||location.pathname!==" + json.dumps(AUTHOR_PAGE)
                      + "||!author||author.authorInfo.isFollower!==0||!author.$store.getters.isLogin"
                      "||!focus||!focus.isShow||!task||Number(task.status)!==1||!task.cToken"
                      "||task.jtToken!==expected||!expected)return null;"
                      "const buttons=Array.from(author.$el.querySelectorAll('.follow-btn,.mini-follow-btn'));"
                      "const button=buttons.find(node=>{const r=node.getBoundingClientRect();"
                      "const s=getComputedStyle(node);const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);"
                      "return !!hit&&node.contains(hit)&&node.innerText.trim()==='关注'&&r.width>0&&r.height>0"
                      "&&s.display!=='none'&&s.visibility!=='hidden'&&r.left>=0&&r.top>=0"
                      "&&r.right<=innerWidth&&r.bottom<=innerHeight;});"
                      "if(!button)return null;const r=button.getBoundingClientRect();"
                      "return {x:r.left+r.width/2,y:r.top+r.height/2,author_id:author.authorInfo.authorId};})()")
        button = self.evaluate(expression)
        if (not isinstance(button, dict) or type(button.get("x")) not in (int, float)
                or type(button.get("y")) not in (int, float) or not 0 <= button["x"] <= 20000
                or not 0 <= button["y"] <= 20000):
            raise ActivityError("尚未核实可点击的未关注作者按钮，停止执行")
        self._follow_clicked = True
        mark_business_write_started(self.progress)
        self.call("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "clickCount": 1,
                                              "x": button["x"], "y": button["y"]})
        self.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1,
                                              "x": button["x"], "y": button["y"]})
        return {"clicked_original_button": True, "author_id": button.get("author_id")}

    def request_evidence(self):
        return [dict(row) for row in self._video_requests.values()]
