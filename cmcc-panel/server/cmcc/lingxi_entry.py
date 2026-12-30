"""Read bounded Lingxi events and verify official welfare activity entries."""

import base64
import codecs
from dataclasses import dataclass, field
import html
import json
import re
import urllib.parse
import zlib

from .activities import ActivityError, identifier


_MAX_NODES = 8192
_MAX_DEPTH = 32
_MAX_TEXT = 4 * 1024 * 1024
_MAX_CONFIG = 2 * 1024 * 1024
_MAX_URL = 4096
_MAX_CARD = 256 * 1024
_PUBLIC_QUERY = {"channelId", "A_C_CODE", "yx"}
_ENTRY_PATH = re.compile(r"/qwhdhub/diy-client/([0-9]{1,32})\Z")
_WELFARE_ENTRY_PATH = re.compile(r"/qwhdhub/(?:diy-client|qwhdmark)/([0-9]{1,32})\Z")
_WELFARE_COC_ENTRY_PATH = re.compile(r"/coc3/canvas/rightsmarket-h5-canvas/online/[A-Za-z0-9_-]{1,128}\Z")
_BAD_URL = re.compile(r"[\x00-\x20\x7f\\]")
_URL_START = re.compile(r"https://", re.IGNORECASE)
_URL_END = re.compile(r"[\s<>\"'`\\，。；）\]\)}]")
_RAW_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PERCENT = re.compile(r"(?:%[0-9a-fA-F]{2})+")
_ENTITY = re.compile(r"&(?:#[xX][0-9a-fA-F]+|#[0-9]+|[a-zA-Z][a-zA-Z0-9]+);")
_NEWLINE = re.compile(r"\r\n|\r|\n")
_CARD_START = re.compile(r"<card>", re.IGNORECASE)
_CARD_END = re.compile(r"</card>", re.IGNORECASE)
_WELFARE_CARD_NAME = "灵犀福利官打卡入口"
_WELFARE_CHANNEL = "P00000154511"


class WelfareEntryMismatch(ActivityError):
    """A valid activity page belongs to a different activity."""


@dataclass(frozen=True)
class WelfareEntryContext:
    """Keep a daily welfare sign-in token out of printable entry metadata."""

    entry: str
    sign_token: str = field(repr=False)


def read_chat_events(response, max_bytes=1048576):
    """Decode standard SSE, including split UTF-8, without exposing response data."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ActivityError("灵犀聊天响应大小限制格式不正确")
    decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
    events, line_parts, data_lines = [], [], []
    previous_cr, stopped, size = False, False, 0

    def dispatch():
        nonlocal stopped
        if not data_lines:
            return
        raw = "\n".join(data_lines)
        data_lines.clear()
        if raw.strip() == "[DONE]":
            stopped = True
            return
        try:
            value = json.loads(raw)
        except ValueError:
            return
        except RecursionError:
            raise ActivityError("灵犀聊天事件层级过深") from None
        if isinstance(value, dict):
            if len(events) >= _MAX_NODES:
                raise ActivityError("灵犀聊天事件数量过多")
            events.append(value)

    def accept_line(line):
        if not line:
            dispatch()
        elif not line.startswith(":"):
            field, separator, value = line.partition(":")
            if field == "data":
                data_lines.append(value[1:] if separator and value.startswith(" ") else value)

    def feed(value):
        nonlocal previous_cr
        if not value:
            return
        start = 1 if previous_cr and value.startswith("\n") else 0
        previous_cr = False
        for match in _NEWLINE.finditer(value, start):
            line_parts.append(value[start:match.start()])
            accept_line("".join(line_parts))
            line_parts.clear()
            start = match.end()
            if stopped:
                return
            previous_cr = match.group() == "\r" and start == len(value)
        if start < len(value):
            line_parts.append(value[start:])

    try:
        for chunk in response.iter_content():
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", errors="strict")
            elif isinstance(chunk, (bytes, bytearray, memoryview)):
                chunk = bytes(chunk)
            else:
                raise ActivityError("灵犀聊天响应分块格式不正确")
            size += len(chunk)
            if size > max_bytes:
                raise ActivityError("灵犀聊天响应超过大小限制")
            feed(decoder.decode(chunk))
            if stopped:
                return events
        feed(decoder.decode(b"", final=True))
        if line_parts and not stopped:
            accept_line("".join(line_parts))
        if not stopped:
            dispatch()
    except UnicodeError:
        raise ActivityError("灵犀聊天响应不是有效的 UTF-8") from None
    return events


def _decode_text(value):
    # Keep encoded whitespace/control characters inside a URL token so they
    # cannot turn a malformed URL into an apparently valid truncated URL.
    def decoded(match):
        raw = match.group()
        text = html.unescape(raw) if raw.startswith("&") else urllib.parse.unquote(raw, errors="strict")
        return "".join("\x7f" if ord(char) <= 32 or ord(char) == 127 else char for char in text)

    for _ in range(3):
        latest = _PERCENT.sub(decoded, _ENTITY.sub(decoded, value)).replace("\\/", "/")
        if latest == value:
            break
        value = latest
    return value


def _clean_entry(value, path_pattern=_ENTRY_PATH, host="wx.10086.cn"):
    if not isinstance(value, str) or len(value) > _MAX_URL or _BAD_URL.search(value):
        return None
    try:
        inspected = value
        for _ in range(3):
            latest = urllib.parse.unquote(inspected, errors="strict")
            if _BAD_URL.search(latest):
                return None
            if latest == inspected:
                break
            inspected = latest
        parsed = urllib.parse.urlsplit(value)
        if (parsed.scheme != "https" or parsed.netloc != host
                or parsed.username or parsed.password or parsed.port is not None
                or not path_pattern.fullmatch(parsed.path)):
            return None
        public = {}
        for key, item in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True,
                                               errors="strict", max_num_fields=32):
            if key not in _PUBLIC_QUERY:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.~-]{1,256}", item):
                return None
            if key in public and public[key] != item:
                return None
            public[key] = item
        return urllib.parse.urlunsplit(("https", host, parsed.path,
                                        urllib.parse.urlencode(public), ""))
    except (ValueError, UnicodeError):
        return None


def welfare_entry_candidates(events):
    """Extract ordered, distinct official entries, retaining only public parameters."""
    if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
        raise ActivityError("灵犀聊天事件列表格式不正确")
    if len(events) > _MAX_NODES:
        raise ActivityError("灵犀聊天入口数据规模超限")
    pending = [(event, 0) for event in reversed(events)]
    entries, seen, nodes, text_size, urls = [], set(), 0, 0, 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            raise ActivityError("灵犀聊天入口数据规模或层级超限")
        if isinstance(value, dict):
            if nodes + len(pending) + len(value) > _MAX_NODES:
                raise ActivityError("灵犀聊天入口数据规模超限")
            pending.extend((item, depth + 1) for item in reversed(list(value.values())))
        elif isinstance(value, list):
            if nodes + len(pending) + len(value) > _MAX_NODES:
                raise ActivityError("灵犀聊天入口数据规模超限")
            pending.extend((item, depth + 1) for item in reversed(value))
        elif isinstance(value, str):
            text_size += len(value)
            if text_size > _MAX_TEXT:
                raise ActivityError("灵犀聊天入口文本规模超限")
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            except RecursionError:
                raise ActivityError("灵犀聊天入口数据层级超限") from None
            if isinstance(parsed, (dict, list, str)) and parsed != value:
                pending.append((parsed, depth + 1))
                continue
            try:
                text = _decode_text(value)
            except UnicodeError:
                continue
            if text.startswith("https://") and _RAW_CONTROL.search(text):
                continue
            for match in _URL_START.finditer(text):
                urls += 1
                if urls > _MAX_NODES:
                    raise ActivityError("灵犀聊天入口链接数量超限")
                limit = min(len(text), match.start() + _MAX_URL + 1)
                boundary = _URL_END.search(text, match.end(), limit)
                end = boundary.start() if boundary else limit
                # A quoted href is one URL even when it contains illegal newlines.
                if match.start() and text[match.start() - 1] in ("\"", "'"):
                    closing = text.find(text[match.start() - 1], match.end(), limit)
                    if closing >= 0:
                        end = closing
                candidate = text[match.start():end].rstrip(").,;]}，。；）")
                entry = _clean_entry(candidate)
                if entry is not None and entry not in seen:
                    seen.add(entry)
                    entries.append(entry)
    return entries


def _valid_sign_token(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9+/_-]{128,2048}={0,2}", token):
        return False
    if "=" in token and len(token) % 4:
        return False
    normalized = token.replace("-", "+").replace("_", "/")
    try:
        raw = base64.b64decode(normalized + "=" * (-len(normalized) % 4), validate=True)
    except ValueError:
        return False
    return base64.b64encode(raw).decode("ascii").rstrip("=") == normalized.rstrip("=")


def _welfare_card_context(card):
    name, url = card.get("cardName"), card.get("rtnText")
    if not isinstance(name, str) or name.strip() != _WELFARE_CARD_NAME or not isinstance(url, str):
        return None
    entry = (_clean_entry(url, _WELFARE_ENTRY_PATH)
             or _clean_entry(url, _WELFARE_COC_ENTRY_PATH, "dev.coc.10086.cn"))
    if entry is None:
        return None
    try:
        query = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True,
                                      errors="strict", max_num_fields=32)
    except (ValueError, UnicodeError):
        return None
    if len({key for key, _ in query}) != len(query):
        return None
    channels = [value for key, value in query if key == "channelId"]
    tokens = [value for key, value in query if key == "lingxi_sign_token"]
    if channels != [_WELFARE_CHANNEL] or len(tokens) != 1 or not _valid_sign_token(tokens[0]):
        return None
    return WelfareEntryContext(entry, tokens[0])


def welfare_entry_contexts(events):
    """Read explicit welfare cards; ordinary activity links never authorize sign-in."""
    if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
        raise ActivityError("灵犀聊天事件列表格式不正确")
    if len(events) > _MAX_NODES:
        raise ActivityError("灵犀福利卡片数据规模超限")
    pending = [(event, 0) for event in reversed(events)]
    contexts, seen, nodes, text_size, card_count = [], set(), 0, 0, 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            raise ActivityError("灵犀福利卡片数据规模或层级超限")
        if isinstance(value, dict):
            context = _welfare_card_context(value)
            if context is not None:
                identity = (context.entry, context.sign_token)
                if identity not in seen:
                    seen.add(identity)
                    contexts.append(context)
            if nodes + len(pending) + len(value) > _MAX_NODES:
                raise ActivityError("灵犀福利卡片数据规模超限")
            pending.extend((item, depth + 1) for item in reversed(list(value.values())))
        elif isinstance(value, list):
            if nodes + len(pending) + len(value) > _MAX_NODES:
                raise ActivityError("灵犀福利卡片数据规模超限")
            pending.extend((item, depth + 1) for item in reversed(value))
        elif isinstance(value, str):
            text_size += len(value)
            if text_size > _MAX_TEXT:
                raise ActivityError("灵犀福利卡片文本规模超限")
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            except RecursionError:
                raise ActivityError("灵犀福利卡片数据层级超限") from None
            if isinstance(parsed, (dict, list, str)) and parsed != value:
                pending.append((parsed, depth + 1))
                continue
            cards, cursor = [], 0
            while True:
                start = _CARD_START.search(value, cursor)
                if start is None:
                    break
                end = _CARD_END.search(value, start.end(), start.end() + _MAX_CARD + 7)
                if end is None:
                    if len(value) - start.end() > _MAX_CARD:
                        raise ActivityError("灵犀福利卡片内容超过大小限制")
                    break
                card_count += 1
                if card_count > _MAX_NODES:
                    raise ActivityError("灵犀福利卡片数量超限")
                cards.append(value[start.end():end.start()])
                cursor = end.end()
            if nodes + len(pending) + len(cards) > _MAX_NODES:
                raise ActivityError("灵犀福利卡片数据规模超限")
            pending.extend((card, depth + 1) for card in reversed(cards))
    return contexts


def _page_config(raw):
    if not isinstance(raw, str) or len(raw) > _MAX_CONFIG:
        raise ActivityError("灵犀福利官活动页面配置格式不正确")
    try:
        if len(raw.encode("utf-8")) > _MAX_CONFIG:
            raise ActivityError("灵犀福利官活动页面配置超过大小限制")
        try:
            return json.loads(raw)
        except ValueError:
            compressed = base64.b64decode(raw, validate=True)
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(compressed, _MAX_CONFIG + 1)
            if len(decoded) > _MAX_CONFIG or decoder.unconsumed_tail:
                raise ActivityError("灵犀福利官活动页面配置超过大小限制")
            decoded += decoder.flush(_MAX_CONFIG + 1 - len(decoded))
            if len(decoded) > _MAX_CONFIG:
                raise ActivityError("灵犀福利官活动页面配置超过大小限制")
            if not decoder.eof or decoder.unused_data:
                raise ActivityError("灵犀福利官活动页面配置无法解析")
            return json.loads(decoded.decode("utf-8", errors="strict"))
    except (ValueError, UnicodeError, zlib.error, RecursionError):
        raise ActivityError("灵犀福利官活动页面配置无法解析") from None


def verify_welfare_entry(client, entry):
    """Verify the selected page contains exactly one valid welfare component."""
    entry = _clean_entry(entry)
    if entry is None:
        raise ActivityError("灵犀福利官活动入口格式不正确")
    activity_id = _ENTRY_PATH.fullmatch(urllib.parse.urlsplit(entry).path).group(1)
    data = client.data("/qwhdhub/diyActivity/info/" + activity_id, method="GET")
    if not isinstance(data, dict):
        raise ActivityError("灵犀福利官活动页面配置格式不正确")
    config = _page_config(data.get("activityPageConfigJson"))
    if not isinstance(config, dict) or not isinstance(config.get("pages"), list):
        raise ActivityError("灵犀福利官活动页面列表格式不正确")
    pending, found, nodes = [], [], 0
    if len(config["pages"]) > _MAX_NODES:
        raise ActivityError("灵犀福利官活动页面规模超限")
    for page in config["pages"]:
        if not isinstance(page, dict) or not isinstance(page.get("elements"), list):
            raise ActivityError("灵犀福利官活动页面元素格式不正确")
        if len(pending) + len(page["elements"]) > _MAX_NODES:
            raise ActivityError("灵犀福利官活动页面规模超限")
        pending.extend((element, 0) for element in page["elements"])
    while pending:
        element, depth = pending.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            raise ActivityError("灵犀福利官活动页面规模或层级超限")
        if not isinstance(element, dict) or not isinstance(element.get("children", []), list):
            raise ActivityError("灵犀福利官活动页面元素格式不正确")
        children = element.get("children", [])
        if nodes + len(pending) + len(children) > _MAX_NODES:
            raise ActivityError("灵犀福利官活动页面规模超限")
        if element.get("componentName") == "diyLxWelfareOfficer":
            element_id = element.get("elementId")
            if (isinstance(element_id, bool) or not isinstance(element_id, (str, int))
                    or len(str(element_id)) > 128):
                raise ActivityError("灵犀福利官组件标识格式不正确")
            found.append(identifier(element_id))
        pending.extend((child, depth + 1) for child in children)
    if not found:
        raise WelfareEntryMismatch("当前活动页面没有灵犀福利官组件")
    if len(found) != 1:
        raise ActivityError("当前活动页面没有唯一的灵犀福利官组件")
    return entry
