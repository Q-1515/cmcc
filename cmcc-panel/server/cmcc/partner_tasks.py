"""Run official direct task completion or consume partner return receipts once.

The normal task-center script first uses the verified token-completion API.
Explicit partner receipts retain their own fixed return schemas; a taskInfo
cToken is never substituted for fields in those different partner APIs.
"""

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.parse

from .activities import ActivityError, TASK, identifier, task_list, _task_done
from .execution import progress

USER_INFO = "/qwhdhub/api/mark/user/info"
PARTNER_API = "/qwhdhub/api/mark/_pub/"
PARTNER_ROUTER = "/qwhdhub/api/mark/markRouter/doPartnerTask"
RETURN_PATHS = ("/qwhdhub/qwhdmark/1021122301", "/qwhdhub/qwhdmark/index.html")
BYTE_PARTNERS = frozenset(("jrttjsb", "jrtt", "wukongbrowser", "fanqienovel",
                           "hongguoduanju", "fanqiechangting", "fanqieapp"))
PARTNER_NAMES = {
    "QQReader": "QQ阅读", "etao": "一淘", "ucbrowser": "UC极速版",
    "jrttjsb": "头条极速版", "jrtt": "今日头条", "wukongbrowser": "悟空浏览器",
    "fanqienovel": "番茄小说", "hongguoduanju": "红果短剧",
    "fanqiechangting": "番茄畅听", "fanqieapp": "番茄畅听音乐版",
    "meituanvideo": "美团视频", "jdhd": "京东", "cainiao": "菜鸟",
    "iqiyilite": "爱奇艺极速版", "wesing": "全民K歌", "diantao": "点淘",
    "hemajuchang": "河马剧场", "xiguavideo": "西瓜视频", "tab2": "淘宝逛逛",
    "kuakebrowser": "夸克", "qutoutiao": "趣头条", "yangmao": "淘宝薅羊毛",
    "ucbrowserMain": "UC浏览器", "hcz": "平安好车主",
    "kuaishou": "快手极速版", "babafarm": "芭芭农场", "alipay_sqhy": "支付宝",
    "alipay_myzy": "支付宝", "alipay_hy": "支付宝", "alipay_myslnew": "蚂蚁森林",
    "jdjr": "京东金融", "youku": "优酷", "ctrip": "携程", "taobao": "淘宝",
    "taote": "淘特", "xianyu": "闲鱼", "feizhu": "飞猪", "tmall": "天猫",
    "eleme": "淘宝闪购", "kingcamp": "王者营地", "yunpan": "移动云盘",
    "baiduboxapp": "百度", "baidulite": "百度极速版", "baidu": "百度",
    "migu": "咪咕视频", "migu_gd": "咪咕视频",
    "suningjinrong": "星图金融", "tencent_cloud_game": "腾讯王者云游戏",
}
_PROTOCOLS = json.loads(Path(__file__).with_name("partner_launches.json").read_text(encoding="utf-8"))
LAUNCH_PROTOCOLS = _PROTOCOLS["partners"]
KNOWN_PARTNERS = frozenset(PARTNER_NAMES) | frozenset(LAUNCH_PROTOCOLS)
RECEIPT_DIR = Path(__file__).resolve().parents[2] / "data" / "partner-receipts"
TOKEN_ROUTES = {"QQReader": "QQReader", "etao": "etao", "ucbrowser": "uc",
                "jdjr": "jingdong", "youku": "youku", "kuaishou": "kuaishou",
                "feizhu": "feizhu", "tmall": "tmall", "eleme": "eleme", "yunpan": "yunpan"}
# These exact server entries use the public doTask generic URL branch. Their
# launch token remains at the server-supplied parameter, without a new field.
GENERIC_ENTRIES = {
    ("3847", "tb.ele.me", "/wow/alsc/mod/a2c3564091469e014622495c"): "eleme",
    ("4136", "fres.suning.com", "/ffsrs/downloadPage/index.html"): "suningjinrong",
    ("2318", "outfliggys.m.taobao.com", "/app/trip/rx-router-all/pages/home"): "feizhu",
    ("1985", "huodong.taobao.com", "/wow/go/mx-growth/sec-flow/20d071c0fd4f4b0789cc89076c559892"): "tmall",
    ("4342", "h5.igame.qq.com", "/pmd-mobile.merchant.next.user-routing/views/auto"): "tencent_cloud_game",
    ("4998", "activity.baidu.com", "/mbox/4a89ad9166/home"): "baidu",
    ("4996", "activity.baidu.com", "/mbox/4a89ad9166/home"): "baidu",
}
# The official home handler also has a final pageResource/wbToken router branch
# for UC main and Xigua. It uses their real return receipt, not the launch token.
GENERIC_RETURN_PARTNERS = frozenset(("ucbrowserMain", "xiguavideo"))
RETURN_PARTNERS = frozenset(TOKEN_ROUTES) | BYTE_PARTNERS | frozenset((
    "ctrip", "taobao", "diantao", "taobaolive", "yangmao", "taote", "xianyu",
    "iqiyilite", "tab2", "meituanvideo", "jdhd", "kugougainian", "kugou", "ximalaya",
    "mgtv", "qqbrowser", "namiai", "kuakebrowser", "suningjinrong", "qutoutiao",
    "hemajuchang", "keep", "cainiao", "wesing", "kingcamp", "babafarm", "alipay_sqhy",
    "alipay_myzy", "alipay_hy", "alipay_myslnew", "baidulite", "baidu", "baiduboxapp", "hcz")) | GENERIC_RETURN_PARTNERS


class PartnerTaskBlocked(ActivityError):
    """Keep an unfulfilled real prerequisite in scope, with observed evidence."""

    def __init__(self, reason, evidence=None, captcha_required=False):
        super().__init__(reason)
        self.evidence = evidence or {}
        self.captcha_required = captcha_required


def partner_key(task):
    """Match evidenced task destinations without using card titles as APIs."""
    if not isinstance(task, dict) or str(task.get("taskCategory")) != "6":
        return None
    jump = str(task.get("jumpUrl") or "")
    if jump in KNOWN_PARTNERS:
        return jump
    try:
        target = urllib.parse.urlsplit(jump)
        query = urllib.parse.parse_qs(target.query, max_num_fields=80)
    except ValueError:
        return None
    if target.scheme != "https" or target.username or target.password:
        return None
    generic = GENERIC_ENTRIES.get((str(task.get("taskId")), target.netloc, target.path))
    if generic:
        return generic
    if (target.netloc == "iyuedu.reader.qq.com"
            and target.path == "/event/act12223/index.html"):
        return "QQReader"
    if (target.netloc == "market.m.taobao.com"
            and target.path == "/app/starlink/wakeup-transit/pages/download"
            and query.get("star_id") == ["7614"]):
        return "etao"
    if (target.netloc == "market.m.taobao.com"
            and target.path == "/app/tb-zhibo-app/callapp-mid-center/home.html"):
        return "diantao"
    if (target.netloc == "hcz-static.pingan.com.cn"
            and target.path == "/cps/hcz-miniprogram/msgOpenMiniProgram/msgOpenMiniProgram.html"):
        return "hcz"
    return None


def official_partner_launch(task, info, platform="android"):
    """Use the exact public launch branch, preserving its supplied cToken."""
    key = partner_key(task)
    tid = identifier(task.get("taskId"))
    if (key is None or str(info.get("taskId")) != tid or str(info.get("taskType")) != "6"
            or str(info.get("status")) != "0" or str(info.get("provinceTask")) != "0"
            or str(info.get("scanTime")) not in ("0", "0.0")):
        raise ActivityError("合作任务启动信息与当前官方任务不一致")
    launch_token = _value(info.get("cToken"), "当前服务端启动票据", 32768)
    if platform not in ("ios", "android"):
        raise ActivityError("合作方启动环境尚未核验")
    if key in LAUNCH_PROTOCOLS:
        choices = LAUNCH_PROTOCOLS[key][platform]
        substitutions = {_PROTOCOLS["launch_marker"]: urllib.parse.quote(launch_token, safe="~()*!.'-"),
                         _PROTOCOLS["task_marker"]: urllib.parse.quote(tid, safe="~()*!.'-")}

        def render(value):
            for marker, actual in substitutions.items():
                value = value.replace(marker, actual)
            if "__REAL_APP_VERSION__" in value:
                raise ActivityError("合作方启动需要真实 App 版本，未使用替代参数")
            return value

        web = [render(url) for url in choices["web_urls"]]
        native = [{**row, "scheme": render(row["scheme"])} for row in choices["native"]]
        if len(web) != 1:
            raise ActivityError("该合作任务的真实 H5 启动入口尚未确认")
        url = web[0]
    else:
        # The official generic branch concatenates the encoded token directly.
        # Its query parameter name is supplied by the server, never invented.
        url = str(task.get("jumpUrl") or "") + urllib.parse.quote(launch_token, safe="~()*!.'-")
        native = []
    target = urllib.parse.urlsplit(url)
    if (target.scheme != "https" or not target.hostname or target.username or target.password
            or re.search(r"[\x00-\x1f\x7f]", url)):
        raise ActivityError("合作方的官方 H5 启动入口不可用")
    return {"partner": key, "url": url, "native": native,
            "launch_sha256": hashlib.sha256(launch_token.encode()).hexdigest()}


def official_business_pages(launch):
    """Extract only HTTPS pages literally embedded in the official launch."""
    found, seen = [], set()
    excluded = {"wx.10086.cn", "h.app.coc.10086.cn", "touch.10086.cn", "apps.apple.com", "play.google.com"}

    def visit(value, depth=0):
        if not isinstance(value, str) or depth > 5 or len(value) > 32768 or value in seen:
            return
        seen.add(value)
        try:
            target = urllib.parse.urlsplit(value)
            if (target.scheme == "https" and target.hostname and target.hostname not in excluded
                    and not target.username and not target.password and value != launch["url"]
                    and not re.search(r"[\x00-\x1f\x7f]", value)):
                found.append(value)
            if target.scheme:
                for _, child in urllib.parse.parse_qsl(target.query, keep_blank_values=True, max_num_fields=100):
                    visit(child, depth + 1)
                for _, child in urllib.parse.parse_qsl(target.fragment.partition("?")[2], keep_blank_values=True, max_num_fields=100):
                    visit(child, depth + 1)
            elif re.match(r"^[A-Za-z][A-Za-z0-9.+-]*%3a", value, re.I):
                # Native schemes can encode a URL inside their encoded JSON
                # action. Decode that explicit URL layer, never a token value.
                visit(urllib.parse.unquote(value), depth + 1)
            elif value.startswith(("{", "[")):
                decoded = json.loads(value)
                for child in decoded.values() if isinstance(decoded, dict) else decoded:
                    if isinstance(child, (dict, list)):
                        visit(json.dumps(child), depth + 1)
                    else:
                        visit(child, depth + 1)
        except (ValueError, TypeError):
            return

    visit(launch["url"])
    for row in launch.get("native", []):
        visit(row.get("scheme"))
    return list(dict.fromkeys(found))[:3]


def partner_pending_reason(task):
    key = partner_key(task)
    name = PARTNER_NAMES.get(key, "对应合作方应用")
    if key in ("jrtt", "jrttjsb", "meituanvideo", "xiguavideo", "tab2", "hemajuchang"):
        action = "登录并完成观看任务"
    elif key in ("fanqiechangting", "fanqieapp", "fanqienovel", "QQReader", "wesing"):
        action = "登录并完成阅读、收听或福利任务"
    else:
        action = "登录并完成该业务任务"
    return "需在%s%s；缺少该任务的真实完成回跳记录" % (name, action)


def _value(value, label, limit=8192):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ActivityError("合作方回跳记录缺少有效的" + label)
    return value


def _query_pairs(raw):
    try:
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True, max_num_fields=80)
    except ValueError:
        raise ActivityError("合作方回跳参数格式不正确") from None
    result = {}
    for key, value in pairs:
        if key in result:
            raise ActivityError("合作方回跳参数重复，未提交完成记录")
        result[key] = value
    return result


def _url_params(url):
    url = _value(url, "回跳URL", 32768)
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise ActivityError("合作方回跳URL格式不正确") from None
    if (parsed.scheme != "https" or parsed.netloc != "wx.10086.cn"
            or parsed.username or parsed.password or parsed.path not in RETURN_PATHS):
        raise ActivityError("合作方回跳URL必须是已核验的官方签到入口")
    params = _query_pairs(parsed.query)
    if parsed.fragment:
        fragment_path, separator, fragment_query = parsed.fragment.partition("?")
        if fragment_path != "/pages/qwhdmark/views/home/index":
            raise ActivityError("合作方回跳URL指向未知页面")
        if separator:
            for key, value in _query_pairs(fragment_query).items():
                if key in params:
                    raise ActivityError("合作方回跳参数重复，未提交完成记录")
                params[key] = value
    return params


def callback_payload(task, callback):
    """Validate a receipt and return the fixed endpoint and official JSON body."""
    key = partner_key(task)
    if key is None:
        raise ActivityError("该合作方的回跳完成协议尚未核实")
    if key not in RETURN_PARTNERS:
        raise ActivityError("该合作方只有已核验的启动协议，完成回传接口尚未核实；未猜测提交")
    tid = identifier(task.get("taskId"))
    if isinstance(callback, str):
        params = _url_params(callback)
        record = params
    elif isinstance(callback, dict):
        record = callback
        if "url" in record and "params" in record:
            raise ActivityError("合作方回跳记录同时提供URL和参数，未提交")
        if "url" in record:
            params = _url_params(record["url"])
        elif "params" in record:
            if not isinstance(record["params"], dict):
                raise ActivityError("合作方回跳参数必须为对象")
            params = record["params"]
        else:
            params = record
    else:
        raise ActivityError("合作方回跳记录必须为官方URL或参数对象")
    record_tid = record.get("taskId", params.get("taskId"))
    if isinstance(record_tid, bool) or str(record_tid) != tid:
        raise ActivityError("合作方回跳记录的任务ID与当前任务不一致")
    if "taskId" in params and str(params["taskId"]) != tid:
        raise ActivityError("合作方回跳URL的任务ID与当前任务不一致")
    if (record.get("channel", "app") != "app"
            or params.get("channel", "app") != "app"):
        raise ActivityError("合作方回跳记录不属于App渠道")
    resource = "haochezhu" if key == "hcz" else key
    resources = {"baidu", "baidulite", "baiduboxapp"} if key in ("baidu", "baidulite", "baiduboxapp") else {resource}
    if params.get("pageResource") not in resources:
        raise ActivityError("合作方回跳来源与当前任务不一致")
    if key in BYTE_PARTNERS:
        mapping = (("product_id", "ProductId"), ("scene", "Scene"),
                   ("callback_param", "CallbackParam"), ("request_id", "RequestId"))
        payload = {name: _value(params.get(field), field) for field, name in mapping}
        return PARTNER_API + "zijie/complete", payload
    def fields(mapping):
        return {destination: _value(params.get(source), source) for source, destination in mapping}

    def source_platform():
        value = record.get("source_platform", params.get("platform"))
        if value not in ("ios", "android"):
            raise ActivityError("合作方回跳缺少真实 App 系统信息")
        return value

    if key in ("taobao", "diantao", "taobaolive", "yangmao"):
        mapping = (("wbToken", "from_token"), ("delivery_id", "delivery_id"),
                   ("impl_id", "impl_id"), ("scene_id", "scene_id")) if key == "taobao" else (
                       ("fromToken", "from_token"), ("deliveryId", "delivery_id"),
                       ("implId", "impl_id"), ("sceneId", "scene_id"))
        payload = fields(mapping)
        payload.update(app_version=_value(record.get("appVersion", params.get("appVersion")), "真实App版本"),
                       platform=source_platform())
        if key == "diantao":
            payload["open_id"] = _value(params.get("openId"), "openId")
        return PARTNER_API + "taobao/complete", payload
    if key == "xianyu":
        return PARTNER_API + "xianyu/complete", fields((
            ("wbToken", "user_token"), ("deliveryId", "delivery_id"), ("sceneId", "scene_id")))
    if key == "taote":
        payload = fields((("userToken", "user_token"), ("bizCode", "biz_code"), ("subBizCode", "sub_biz_code")))
        payload["platform"] = {"ios": "iOS", "android": "Android"}[source_platform()]
        return PARTNER_API + "taote/complete", payload
    if key == "qutoutiao":
        payload = fields((("qtt_hash", "token"), ("qtt_source", "source"),
                          ("qtt_task_key", "task_key"), ("qtt_version", "version"), ("qtt_hash", "hash")))
    elif key == "hcz":
        payload = fields((("userNo", "token"), ("taskNo", "taskNo"), ("actId", "actId")))
    else:
        token = _value(params.get("wbToken"), "wbToken完成收据")
        if key in TOKEN_ROUTES:
            return PARTNER_API + TOKEN_ROUTES[key] + "/complete", {"token": token}
        payload = {"token": token}
        if key == "meituanvideo":
            payload.update(fields((("taskCode", "taskCode"), ("playId", "playId"))))
        elif key == "hemajuchang":
            payload["osVersion"] = {"ios": "2", "android": "1"}[source_platform()]
        elif key == "kingcamp":
            payload["phone"] = _value(params.get("phoneNumber"), "phoneNumber")
        elif key in ("babafarm", "alipay_sqhy", "alipay_myzy", "alipay_hy", "alipay_myslnew"):
            payload["convert_tag"] = _value(params.get("sceneCode"), "sceneCode")
    payload["partner"] = "baidu" if key in ("baidulite", "baiduboxapp") else resource
    return PARTNER_ROUTER, payload


def _current_task(client, task):
    tid = identifier(task.get("taskId"))
    current = next((row for row in task_list(client) if str(row.get("taskId")) == tid), None)
    if current is None:
        raise ActivityError("合作方回传前的任务列表缺少当前任务")
    if str(current.get("taskCategory")) != "6" or partner_key(current) != partner_key(task):
        raise ActivityError("合作方任务配置已变化，未提交旧回跳记录")
    return current


def verify_partner_account(client, expected_phone=None):
    """Verify the exact QWHD account before opening or completing a partner."""
    expected_phone = expected_phone or getattr(client, "account_phone", None)
    if not isinstance(expected_phone, str) or not re.fullmatch(r"1[3-9]\d{9}", expected_phone):
        raise ActivityError("合作任务缺少参考手机号，无法核验当前账号")
    user = client.data(USER_INFO)
    if user.get("channel") != "app":
        raise ActivityError("当前活动会话不是App渠道，未提交合作方完成记录")
    phone_fields = [user.get(field) for field in ("phone", "mobile", "phoneNumber", "msisdn")]
    plain = [value for value in phone_fields if isinstance(value, str) and re.fullmatch(r"1[3-9]\d{9}", value)]
    if plain and any(value != expected_phone for value in plain):
        raise ActivityError("合作任务活动账号与参考手机号不一致，未打开合作方")
    identity = (hashlib.sha256(str(client.headers.get("Cookie", "")).encode()).hexdigest(),
                hashlib.sha256(expected_phone.encode()).hexdigest())
    if not plain and getattr(client, "_partner_verified_account", None) != identity:
        # QWHD encrypts its mobile fields. This official source exchange is
        # tied to the same cookie and yields an independently decrypted phone.
        from .video_h5 import authenticate_video
        with authenticate_video(client, expected_phone=expected_phone) as auth:
            if not auth.same_account_verified:
                raise ActivityError("合作任务的当前活动账号未由官方服务核验")
    client._partner_verified_account = identity
    return expected_phone


class ReceiptJournal:
    """Reserve a receipt durably before a write; only fingerprints are saved."""

    def __init__(self, root=None):
        self.root = Path(root or RECEIPT_DIR)

    @staticmethod
    def _sync_dir(path):
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _fingerprint(endpoint, payload):
        return hashlib.sha256(json.dumps({"endpoint": endpoint, "payload": payload},
                                        sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def assert_new(self, endpoint, payload):
        if self.root.is_symlink():
            raise ActivityError("合作收据防重目录不可用，未提交完成")
        if (self.root / (self._fingerprint(endpoint, payload) + ".json")).exists():
            raise ActivityError("该合作完成收据已提交或结果待确认，未重复回传；请取得本期新的真实回跳")

    def reserve(self, endpoint, payload, task_id, phone, launch_hash):
        fingerprint = self._fingerprint(endpoint, payload)
        try:
            if self.root.is_symlink():
                raise ActivityError("合作收据防重目录不可用，未提交完成")
            existed = self.root.exists()
            self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
            if not existed:
                self._sync_dir(self.root.parent)
            path = self.root / (fingerprint + ".json")
            record = {"version": 1, "task_id": task_id, "receipt_sha256": fingerprint,
                      "account_sha256": hashlib.sha256(phone.encode()).hexdigest(),
                      "launch_sha256": launch_hash, "state": "write_started",
                      "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            self._sync_dir(self.root)
            return path, record
        except FileExistsError:
            raise ActivityError("该合作完成收据已提交或结果待确认，未重复回传；请取得本期新的真实回跳") from None
        except OSError:
            raise ActivityError("合作完成收据未能可靠保存防重记录，未提交完成") from None

    def finish(self, path, record, completed):
        record = {**record, "state": "server_confirmed" if completed else "not_confirmed"}
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root,
                                             prefix=".receipt-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            self._sync_dir(self.root)
        except OSError:
            # The initial fsynced reservation still prevents a second write.
            raise ActivityError("合作回传结果的防重记录更新失败；原收据未重复提交") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def complete_partner_task(client, task, callback=None, expected_phone=None, info=None,
                          profile=None, audit=lambda _: None, receipt_dir=None,
                          prefer_direct=False):
    """Use the selected official completion flow and independently check it."""
    if getattr(client, "prefix", None) != "/qwhdhub/":
        raise ActivityError("合作方任务需要当前签到活动会话")
    prepared = callback_payload(task, callback) if callback is not None else None
    tid = identifier(task.get("taskId"))
    current = _current_task(client, task)
    if _task_done(current):
        audit({"flow": "official_partner_return", "already_done": True, "completion_writes": 0})
        progress(client, "[确认] 合作方任务 %s 已完成，未重复回传" % tid)
        return True
    if prefer_direct and callback is None:
        from .direct_partner_task import complete_direct_partner_task
        return complete_direct_partner_task(client, current, info=info,
                                             expected_phone=expected_phone,
                                             audit=audit, receipt_dir=receipt_dir)
    phone = verify_partner_account(client, expected_phone)
    info = info or client.data(TASK + "taskInfo", {"taskId": tid})
    key = partner_key(current)
    if callback is None and key in ("migu", "tencent_cloud_game"):
        # These channels complete inside their own authenticated business
        # service. Their launch ticket is used only by that evidenced flow;
        # it must never be passed to a generic partner return endpoint.
        if key == "migu":
            from .migu_task import complete_migu_task
            handler = complete_migu_task
        else:
            from .tencent_cloud_game_task import complete_tencent_cloud_game_task
            handler = complete_tencent_cloud_game_task
        handler(client, current, info, expected_phone=phone, audit=audit,
                receipt_dir=receipt_dir)
        current = _current_task(client, task)
        if not _task_done(current):
            raise ActivityError("合作方真实业务执行后任务中心尚未确认完成，未提交通用完成记录")
        audit({"server_confirmed_business_completion": True})
        return True
    launch = official_partner_launch(current, info)
    audit({"flow": "official_partner_return", "partner": launch["partner"],
           "same_account_verified": True, "has_launch_ticket": True,
           "has_native_entry": bool(launch["native"]), "completion_writes": 0})
    if callback is None:
        from .partner_browser import collect_partner_receipt
        callback, evidence = collect_partner_receipt(client, current, launch, expected_phone=phone)
        audit({"partner_business": evidence, "real_return_received": callback is not None})
        if callback is None:
            current = _current_task(client, task)
            if _task_done(current):
                audit({"server_confirmed_without_return": True, "completion_writes": 0})
                progress(client, "[确认] 合作方真实业务执行后服务端已确认任务 %s 完成" % tid)
                return True
            raise PartnerTaskBlocked(partner_pending_reason(task), evidence,
                                     captcha_required=bool(evidence.get("captcha_required")))
        prepared = callback_payload(current, callback)
        # The browser may return after the service has already recorded the task.
        current = _current_task(client, task)
        if _task_done(current):
            return True
    endpoint, payload = prepared
    if any(value == info.get("cToken") for value in payload.values()):
        raise ActivityError("当前合作启动票据不能作为完成收据，未提交完成")
    if payload.get("phone") is not None and payload["phone"] != phone:
        raise ActivityError("合作方回跳账号与当前任务手机号不一致，未提交完成")
    journal = ReceiptJournal(receipt_dir or getattr(client, "_partner_receipt_dir", None))
    path, record = journal.reserve(endpoint, payload, tid, phone, launch["launch_sha256"])
    progress(client, "[步骤] 回传%s真实任务完成记录" % PARTNER_NAMES.get(partner_key(task), "合作方"))
    uncertainty = None
    try:
        client.call(endpoint, payload)
    except ActivityError as error:
        uncertainty = error
        progress(client, "[复查] 合作方回传响应异常，核对服务端任务状态，未重复提交")
    audit({"completion_writes": 1, "receipt_journal": "durably_reserved"})
    try:
        current = _current_task(client, task)
    except ActivityError:
        journal.finish(path, record, False)
        raise
    completed = _task_done(current)
    journal.finish(path, record, completed)
    if not completed:
        if uncertainty:
            raise uncertainty
        raise ActivityError("合作方回传后服务端尚未确认任务完成，未重复提交")
    progress(client, "[确认] 合作方任务 %s 服务端已确认完成" % tid)
    return True
