"""The official Migu Photon text framing, with bounded reads and safe logs."""

import json
import re
import select
import time
from urllib.parse import urlencode, urlsplit, urlunsplit

from curl_cffi import CurlError, CurlInfo, CurlOpt, CurlWsFlag

from .activities import ActivityError
from .execution import mark_business_write_started, safe_network_reason


def _js_length(text):
    return len(text.encode("utf-16-le")) // 2


def encode_frame(value):
    """Photon.js prefixes JSON with ~j~ and counts JavaScript UTF-16 units."""
    payload = "~j~" + json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return "~m~%s~m~%s" % (_js_length(payload), payload)


def decode_frames(text):
    if not isinstance(text, str) or len(text) > 4_000_000:
        raise ActivityError("游戏消息格式不正确")
    text = text.replace("\0", "")
    frames = []
    while text:
        match = re.match(r"~m~(\d{1,7})~m~", text)
        if not match:
            raise ActivityError("游戏消息帧格式不正确")
        count = int(match.group(1))
        body = text[match.end():]
        used = 0
        end = 0
        if count:
            for end, character in enumerate(body, 1):
                used += 2 if ord(character) > 0xFFFF else 1
                if used >= count:
                    break
        if used != count:
            raise ActivityError("游戏消息帧长度不正确")
        payload = body[:end]
        text = body[end:]
        if payload.startswith("~j~"):
            try:
                value = json.loads(payload[3:])
                if not isinstance(value, dict):
                    raise ValueError()
            except (ValueError, TypeError):
                raise ActivityError("游戏返回非 JSON 对象") from None
            values = value.get("vals", [])
            if not isinstance(values, list) or len(values) % 2:
                raise ActivityError("游戏返回的字段列表格式不正确")
            value["vals"] = {str(values[index]): values[index + 1]
                             for index in range(0, len(values), 2)}
            for field in ("res", "evt", "irs"):
                if field in value and isinstance(value[field], str) and re.fullmatch(r"\d{1,3}", value[field]):
                    value[field] = int(value[field])
            frames.append(value)
        else:
            frames.append(payload)
    return frames


def checked_socket_url(url, access_token=""):
    """Send a game token only to the Migu gateway returned by official env."""
    try:
        target = urlsplit(url)
        port = target.port
    except (TypeError, ValueError):
        raise ActivityError("游戏网关地址格式不正确") from None
    host = target.hostname or ""
    if (target.scheme != "wss" or not host.endswith(".migufun.com")
            or target.username or target.password or target.query or target.fragment
            or port not in (None, 443, 444, 8444)):
        raise ActivityError("游戏网关主机不匹配，停止传递独立会话")
    if not isinstance(access_token, str) or any(c in access_token for c in "\r\n"):
        raise ActivityError("游戏登录票据格式不正确")
    query = urlencode({"access_token": access_token}) if access_token else ""
    return urlunsplit((target.scheme, target.netloc, target.path, query, ""))


class PhotonSocket:
    def __init__(self, session, url, *, headers, access_token="", emit=None):
        self.emit = emit or (lambda message: None)
        self.pending = []
        self.socket = None
        self.session_ready = False
        self.last_send_at = self.last_receive_at = time.monotonic()
        destination = checked_socket_url(url, access_token)
        self.emit("[步骤] 连接掼蛋游戏网关")
        try:
            self.socket = session.ws_connect(destination, headers=headers,
                                             impersonate="chrome120", timeout=20,
                                             allow_redirects=False,
                                             curl_options={CurlOpt.PROXY: ""})
            first = self.receive(timeout=12)
            if not isinstance(first, str) or not first:
                raise ActivityError("游戏网关未返回真实连接会话")
            self.session_ready = True
            self.emit("[响应] 掼蛋游戏网关已连接")
        except ActivityError:
            self.close()
            raise
        except Exception as error:
            self.close()
            raise ActivityError("游戏网关连接失败：" + safe_network_reason(error)) from None

    def close(self):
        socket, self.socket = self.socket, None
        self.pending.clear()
        self.session_ready = False
        if socket is not None:
            try:
                socket.close()
            except Exception:
                pass

    def send(self, operation, values, *, business_write=False):
        if self.socket is None or not self.session_ready:
            raise ActivityError("游戏网关会话尚未建立")
        if type(operation) is not int or not 1 <= operation <= 255:
            raise ActivityError("游戏操作码格式不正确")
        if not isinstance(values, list) or len(values) % 2:
            raise ActivityError("游戏请求字段列表格式不正确")
        if business_write:
            mark_business_write_started(self.emit)
        try:
            self.socket.send(encode_frame({"req": operation, "vals": values}),
                             CurlWsFlag.TEXT)
            self.last_send_at = time.monotonic()
        except Exception as error:
            suffix = "；结果待复查，未重复发送" if business_write else ""
            raise ActivityError("游戏请求发送失败：" + safe_network_reason(error) + suffix) from None

    def keep_alive(self):
        """PhotonPeer uses irq=1, rather than a fabricated business operation."""
        if self.socket is None or not self.session_ready:
            raise ActivityError("游戏网关会话尚未建立")
        try:
            self.socket.send(encode_frame({"irq": 1, "vals": [1, int(time.time() * 1000)]}), CurlWsFlag.TEXT)
            self.last_send_at = time.monotonic()
        except Exception as error:
            raise ActivityError("游戏连接保活失败：" + safe_network_reason(error)) from None

    def receive(self, *, timeout=12):
        if self.pending:
            return self.pending.pop(0)
        if self.socket is None:
            raise ActivityError("游戏网关连接已关闭")
        deadline = time.monotonic() + timeout
        chunks = []
        try:
            while time.monotonic() < deadline:
                if self.session_ready and time.monotonic() - self.last_send_at >= 3:
                    self.keep_alive()
                try:
                    chunk, frame = self.socket.recv_fragment()
                except CurlError as error:
                    if int(error.code) == 81:  # CURLE_AGAIN: no frame yet.
                        socket_fd = self.socket.curl.getinfo(CurlInfo.ACTIVESOCKET)
                        select.select([socket_fd], [], [], min(0.2, max(0, deadline - time.monotonic())))
                        continue
                    raise
                if frame.flags & CurlWsFlag.CLOSE:
                    raise ActivityError("游戏网关在返回状态前关闭了连接")
                chunks.append(chunk)
                if sum(len(value) for value in chunks) > 4_000_000:
                    raise ActivityError("游戏消息长度超出预期")
                if frame.bytesleft == 0 and not frame.flags & CurlWsFlag.CONT:
                    decoded = decode_frames(b"".join(chunks).decode("utf-8"))
                    if not decoded:
                        raise ActivityError("游戏网关返回空消息")
                    self.pending.extend(decoded[1:])
                    self.last_receive_at = time.monotonic()
                    return decoded[0]
        except ActivityError:
            raise
        except Exception as error:
            raise ActivityError("游戏状态接收失败：" + safe_network_reason(error)) from None
        raise ActivityError("游戏状态查询超时")

    def wait(self, predicate, *, timeout=12, observer=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.receive(timeout=max(0.1, deadline - time.monotonic()))
            if observer is not None and isinstance(message, dict):
                observer(message)
            if isinstance(message, dict) and predicate(message):
                return message
        raise ActivityError("游戏状态查询未返回目标操作结果")
