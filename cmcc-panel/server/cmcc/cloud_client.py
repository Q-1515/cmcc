"""A small official cloud file client used to perform real upload tasks.

Protocol: cloud web 7.18.1 (app.56b4a805.js and its upload SDK).
Only generated, non-private panel check files are uploaded or shared. Other
existing files are never edited, shared, moved or deleted. Signed file URLs use an isolated session
so the activity JWT and file-service Authorization cannot leak to a CDN.
"""

import base64
import datetime
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from . import native_data
from .activities import ActivityError, ActivityNetworkError, today_cn
from .execution import NetworkFailure, progress_sink, request
from .pacing import paced

USER_BASE = "https://user-njs.yun.139.com/user"
FILE_BASE = "https://personal-kd-njs.yun.139.com/hcy"
WEB_ENTRY = "https://yun.139.com/w/"
WEB_VERSION = "7.18.1"
SHARE_BASE = "https://share-kd-njs.yun.139.com/yun-share"
SHARE_LIST = "https://yun.139.com/orchestration/personalCloud-rebuild/outlink/v1.0/getOutLinkList"
COOL_KEY = b"UqEZkrjCKfa02pP6jntzFmkzOz86zHUC"
LOGIN_DATA_KEY = b"qPqDw263XgFgL3u8"
FILE_NAME = "cmcc-panel-cloud-task-%s.txt"
FILE_TEXT = "CMCC panel cloud task check.\nDate: %s\n"
MONTH_FOLDER = "cmcc-panel-cloud-count-%s"
MONTH_FILE_NAME = "cmcc-panel-cloud-count-%s-%03d.txt"
MONTH_FILE_TEXT = "CMCC panel cloud upload count check.\nMonth: %s\nFile: %03d\n"
MONTH_FILE_COUNT = 100


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _encrypt(value):
    iv = secrets.token_bytes(16)
    raw = AES.new(COOL_KEY, AES.MODE_CBC, iv).encrypt(pad(_json(value).encode(), 16))
    return base64.b64encode(iv + raw).decode()


def _decrypt(value):
    try:
        raw = base64.b64decode(value, validate=True)
        return json.loads(unpad(AES.new(COOL_KEY, AES.MODE_CBC, raw[:16]).decrypt(raw[16:]), 16))
    except Exception:
        raise ActivityError("云盘文件登录响应无法解密，请核对客户端协议") from None


def _sign(body):
    timestamp = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d%H%M%S")
    nonce = "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789") for _ in range(16))
    # This is getNewSign, including encodeURIComponent and sorted characters.
    encoded = "".join(sorted(quote(_json(body), safe="~!*'()-._")))
    digest = hashlib.md5(base64.b64encode(encoded.encode())).hexdigest()
    key = hashlib.md5((timestamp + ":" + nonce).encode()).hexdigest()
    return timestamp + "," + nonce + "," + hashlib.md5((digest + key).encode()).hexdigest().upper()


def _id(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise ActivityError(label + "格式不正确")
    return value


def _upload_flag(value, field):
    # The official web adapter checks rapidUpload || exist.  File-service
    # responses also use null/0 for the false branch, not only JSON booleans.
    # Do not treat arbitrary strings such as "false" as a completed upload.
    if value is None:
        return False
    if type(value) in (bool, int) and value in (0, 1):
        return bool(value)
    raise ActivityError("云盘上传申请状态格式不正确（%s 类型为 %s），请在云盘核对，未重复上传" %
                        (field, type(value).__name__))


def _file_url(value):
    if not isinstance(value, str) or any(char in value for char in "\r\n"):
        raise ActivityError("云盘文件地址格式不正确")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise ActivityError("云盘文件地址格式不正确") from None
    if (parts.scheme != "https" or parts.username or parts.password or port not in (None, 443)
            or parts.fragment or not any(host.endswith("." + suffix) for suffix in
                ("139.com", "10086.cn", "aliyuncs.com", "cmecloud.cn"))):
        raise ActivityError("云盘文件地址不是已核验的官方 HTTPS 服务")
    return value


class CloudFileClient:
    def __init__(self, app_token, phone, params, *, emit=print, progress=None, user_agent=None,
                 session=None, transfer_session=None, share_state_dir=None):
        self.progress = progress_sink(emit, progress)
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.transfer_session = transfer_session or requests.Session(impersonate="chrome120", trust_env=False)
        self.session.cookies.clear()
        self.transfer_session.cookies.clear()
        self.file_base = FILE_BASE
        self.share_base = SHARE_BASE
        self.account = phone
        self.user_domain_id = ""
        self._share_authorization = ""
        self._share_state_dir = Path(share_state_dir) if share_state_dir is not None else Path(__file__).resolve().parents[2] / "data" / "cloud-share"
        self.headers = {"Accept": "application/json", "Content-Type": "application/json;charset=UTF-8",
                        "Origin": "https://yun.139.com", "Referer": WEB_ENTRY,
                        "x-yun-api-version": "v1", "x-yun-module-type": "100",
                        "x-yun-app-channel": "10000034", "x-yun-op-type": "1",
                        "x-yun-client-info": "||9|7.18.1|chrome|120|||windows 10||zh-CN|||dW5kZWZpbmVk||"}
        if user_agent:
            self.headers["User-Agent"] = user_agent
        try:
            self.progress("[步骤] 登录云盘文件客户端")
            try:
                native = native_data.query_cloud_ticket(app_token, phone, params)
            except Exception:
                raise ActivityError("云盘文件原生换票失败，请刷新 App 登录") from None
            ticket = native.get("token") if isinstance(native, dict) else None
            if not isinstance(ticket, str) or not ticket.strip() or any(c in ticket for c in "\r\n"):
                raise ActivityError("云盘文件登录未获得统一认证票据")
            body = {"random": "", "dycpwd": ticket, "cpid": 292, "clienttype": 670,
                    "version": "mCloud_4.3.0_536", "pintype": 13,
                    "secinfo": hashlib.sha1(("fetion.com.cn:" + ticket).encode()).hexdigest().upper(),
                    "loginMode": "0", "extInfo": {"ifOpenAccount": "0"}}
            login_headers = {**self.headers, "hcy-cool-flag": "1", "mcloud-sign": _sign(body),
                             "mcloud-client": "10701", "mcloud-version": WEB_VERSION,
                             "mcloud-channel": "1000101", "mcloud-route": "001",
                             "x-yun-channel-source": "10000034", "x-huawei-channelSrc": "10000034",
                             "CMS-DEVICE": "default", "INNER-HCY-ROUTER-HTTPS": "1",
                             "x-m4c-caller": "PC", "x-m4c-src": "10002", "x-inner-ntwk": "2",
                             "X-Deviceinfo": "||9|7.18.1|chrome|120|||windows 10||zh-CN|||",
                             "x-yun-svc-type": "1", "x-SvcType": "1"}
            data = self._request(USER_BASE + "/thirdlogin", body, "云盘文件统一认证", read_only=True,
                                 encrypted=True, headers=login_headers)
            if isinstance(data, str):
                try:
                    raw = AES.new(LOGIN_DATA_KEY, AES.MODE_ECB).decrypt(bytes.fromhex(data))
                    data = json.loads(unpad(raw, 16))
                except Exception:
                    raise ActivityError("云盘文件账户信息无法解密") from None
            if not isinstance(data, dict) or data.get("account") != phone:
                raise ActivityError("云盘文件登录返回的号码与当前账号不一致")
            token = data.get("token")
            if not isinstance(token, str) or not token.strip() or any(c in token for c in "\r\n"):
                raise ActivityError("云盘文件登录未返回有效会话")
            self.headers["Authorization"] = "Basic " + base64.b64encode(("pc:" + phone + ":" + token).encode()).decode()
            auth_token = data.get("authToken")
            domain = data.get("userDomainId")
            if isinstance(auth_token, str) and auth_token.strip() and not any(c in auth_token for c in "\r\n"):
                self._share_authorization = "Basic " + base64.b64encode(("pc:" + phone + ":" + auth_token).encode()).decode()
            if domain is not None:
                self.user_domain_id = _id(domain, "云盘分享用户编号")
            for route in data.get("routerInfo") or []:
                if isinstance(route, dict) and route.get("modName") == "personal":
                    base = route.get("httpsUrl", "")
                    try:
                        parts = urlsplit(base)
                        port = parts.port
                    except (TypeError, ValueError):
                        raise ActivityError("云盘个人文件路由格式不正确") from None
                    if (parts.scheme != "https" or not re.fullmatch(r"personal-[a-z0-9-]+\.yun\.139\.com", parts.hostname or "")
                            or parts.path != "/hcy" or parts.query or parts.fragment or parts.username or parts.password
                            or port not in (None, 443)):
                        raise ActivityError("云盘个人文件路由格式不正确")
                    self.file_base = base.rstrip("/")
                    break
            shared = [route for route in data.get("routerInfo") or []
                      if isinstance(route, dict) and route.get("modName") == "shared"]
            if shared:
                if len(shared) != 1:
                    raise ActivityError("云盘分享路由重复")
                base = shared[0].get("httpsUrl")
                try:
                    parts = urlsplit(base)
                    port = parts.port
                except (TypeError, ValueError):
                    raise ActivityError("云盘分享路由格式不正确") from None
                if (parts.scheme != "https" or not re.fullmatch(r"share-[a-z0-9-]+\.yun\.139\.com", parts.hostname or "")
                        or parts.path != "/yun-share" or parts.query or parts.fragment or parts.username or parts.password
                        or port not in (None, 443)):
                    raise ActivityError("云盘分享路由格式不正确")
                self.share_base = base.rstrip("/")
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.headers.pop("Authorization", None)
        self._share_authorization = ""
        self.account = self.user_domain_id = ""
        for session in (self.session, self.transfer_session):
            session.cookies.clear()
            session.close()

    def _request(self, url, payload, stage, *, read_only=False, encrypted=False, headers=None):
        options = {"headers": headers or self.headers, "timeout": 20, "allow_redirects": False}
        options["data" if encrypted else "json"] = _encrypt(payload) if encrypted else payload
        try:
            response = request(self.session, "POST", url, stage=stage, emit=self.progress,
                               read_only=read_only, business_write=not read_only, **options)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200:
            raise ActivityError(stage + " HTTP %s" % response.status_code)
        try:
            result = _decrypt(response.text) if encrypted else response.json()
        except ActivityError:
            raise
        except Exception:
            raise ActivityError(stage + "返回非 JSON") from None
        if not isinstance(result, dict) or result.get("success") is not True or result.get("code") != "0000":
            code = result.get("code") if isinstance(result, dict) else None
            safe = str(code) if re.fullmatch(r"\d{1,12}", str(code)) else "未知"
            raise ActivityError(stage + "未成功（code=%s）" % safe)
        return result.get("data")

    def _share_request(self, url, payload, stage, *, read_only):
        if not self.user_domain_id or not self._share_authorization:
            raise ActivityError("云盘分享缺少真实登录用户编号或会话，未发起分享")
        if url not in (SHARE_LIST, self.share_base + "/richlifeApp/devapp/IOutLink/getOutLink"):
            raise ActivityError("未核验的云盘分享接口")
        headers = {**self.headers, "Authorization": self._share_authorization,
                   "X-Deviceinfo": "||9|7.18.1|chrome|120|||windows 10||zh-CN|||",
                   "CMS-DEVICE": "default", "x-yun-channel-source": "10000034",
                   "x-huawei-channelSrc": "10000034", "x-yun-svc-type": "1", "x-SvcType": "1",
                   "x-m4c-caller": "PC", "x-m4c-src": "10002", "x-inner-ntwk": "2",
                   "mcloud-route": "001", "mcloud-version": WEB_VERSION,
                   "mcloud-channel": "1000101", "mcloud-client": "10701",
                   "mcloud-sign": _sign(payload), "INNER-HCY-ROUTER-HTTPS": "1"}
        if url == SHARE_LIST:
            headers["caller"] = "web"
        else:
            headers["x-yun-userDomainId"] = "enabled"
        try:
            response = request(self.session, "POST", url, json=payload, headers=headers,
                               timeout=20, allow_redirects=False, stage=stage, emit=self.progress,
                               read_only=read_only, business_write=not read_only)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200:
            raise ActivityError(stage + " HTTP %s，未重复分享" % response.status_code)
        try:
            result = response.json()
        except (ValueError, TypeError):
            raise ActivityError(stage + "返回非 JSON，未重复分享") from None
        if not isinstance(result, dict):
            raise ActivityError(stage + "响应格式不正确，未重复分享")
        legacy = type(result.get("statusCode")) is int and result["statusCode"] == 200 and result.get("mcsCode") in (None, "0")
        nested = result.get("data", {}).get("result") if isinstance(result.get("data"), dict) else None
        modern = result.get("success") is True and (result.get("code") == "0000"
                 or result.get("code") == "0" and isinstance(nested, dict)
                 and nested.get("resultCode") in ("0", "0000"))
        if not legacy and not modern:
            raise ActivityError(stage + "未获官方成功确认，未重复分享")
        return result.get("data")

    def share_list(self):
        """Read real outlinks without creating, sending, or revoking any link."""
        rows, start, seen = [], 1, set()
        for _ in range(10):
            body = {"getOutLinkLstReq": {"needSetAccount": True, "srt": 1, "srtDr": 0,
                    "bNum": start, "eNum": start + 99, "qryType": 1,
                    "commonAccountInfo": {"account": self.account, "accountType": 1}}}
            data = self._share_request(SHARE_LIST, body, "查询云盘实际分享记录", read_only=True)
            value = data.get("getOutLinkLstRes") if isinstance(data, dict) else None
            if not isinstance(value, dict) or not isinstance(value.get("outLinks"), list):
                raise ActivityError("云盘分享记录格式不正确，未发起分享")
            count = value.get("count")
            if not (type(count) is int or isinstance(count, str) and re.fullmatch(r"\d{1,4}", count)):
                raise ActivityError("云盘分享记录总数格式不正确，未发起分享")
            count = int(count)
            if count < 0 or count > 1000:
                raise ActivityError("云盘分享记录超过核验上限，未发起分享")
            page = value["outLinks"]
            for row in page:
                if not isinstance(row, dict):
                    raise ActivityError("云盘分享记录项目格式不正确，未发起分享")
                identity = _id(row.get("linkID"), "云盘分享记录编号")
                if identity in seen:
                    raise ActivityError("云盘分享记录重复，未发起分享")
                seen.add(identity)
                rows.append(row)
            if len(rows) >= count:
                return rows
            if not page:
                raise ActivityError("云盘分享记录分页未完成，未发起分享")
            start += 100
        raise ActivityError("云盘分享记录超过核验上限，未发起分享")

    @staticmethod
    def _share_expiry(value):
        if not isinstance(value, str):
            raise ActivityError("面板云盘分享未返回有效到期时间，未重复分享")
        for pattern in ("%Y%m%d%H%M%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.datetime.strptime(value, pattern).date()
            except ValueError:
                pass
        try:
            return datetime.datetime.fromisoformat(value).date()
        except ValueError:
            raise ActivityError("面板云盘分享到期时间无法核验，未重复分享") from None

    def _today_share(self, rows, name, day):
        matches = [row for row in rows if row.get("lkName") == name]
        if not matches:
            return None
        if len(matches) != 1:
            raise ActivityError("面板当日分享记录重复，请核对，未创建更多链接")
        row = matches[0]
        tomorrow = datetime.datetime.strptime(day, "%Y%m%d").date() + datetime.timedelta(days=1)
        if (row.get("pubType") not in (1, "1") or row.get("encrypt") not in (1, "1")
                or row.get("isOutLinkInvalid") not in (0, "0")
                or self._share_expiry(row.get("expireTime")) != tomorrow):
            raise ActivityError("面板当日分享的类型、密码保护或一天有效期未确认，未重复分享")
        _id(row.get("linkID"), "面板当日分享编号")
        return row

    @paced('创建真实文件分享', kind='action')
    def share_today_check_file(self, *, before_create=None):
        """Create one password-protected, one-day outlink for today's check file.

        The link is never sent to a recipient. A durable dispatch marker plus
        the real server list prevent same-day replay after an uncertain response.
        """
        day = today_cn()
        name, content = FILE_NAME % day, (FILE_TEXT % day).encode()
        files = [row for row in self._files() if row.get("name") == name]
        if len(files) != 1 or files[0].get("type") != "file" or files[0].get("size") != len(content):
            raise ActivityError("当日面板生成文件不存在、重名或大小不匹配，未分享用户文件")
        file_id = _id(files[0].get("fileId"), "面板分享文件编号")
        self._download(file_id, content)
        saved = self._today_share(self.share_list(), name, day)
        if saved:
            self.progress("[复查] 当日面板文件已有经核验的一天有效分享，仅复用，未发送给他人")
            return {"created": False, "server_saved": True, "shared_file_count": 1,
                    "size": len(content), "day": day, "expires_day": self._share_expiry(saved["expireTime"]).strftime("%Y%m%d")}
        identity = hashlib.sha256((self.account + ":" + day).encode()).hexdigest()[:32]
        self._share_state_dir.mkdir(parents=True, exist_ok=True)
        marker = self._share_state_dir / (identity + ".json")
        evidence = {"day": day, "state": "dispatch_started", "file_sha256": hashlib.sha256(content).hexdigest()}
        try:
            descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise ActivityError("当天已有分享请求记录，服务端尚未确认；仅核对，未再次生成链接") from None
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(_json(evidence) + "\n")
            target.flush()
            os.fsync(target.fileno())
        if before_create is not None:
            before_create()
        payload = {"getOutLinkReq": {"linkType": 0, "subLinkType": 0, "encrypt": 1,
                   "coIDLst": {"item": [file_id]}, "caIDLst": {"item": []}, "pubType": 1,
                   "dedicatedName": name, "period": 1, "periodUnit": 1, "viewerLst": {},
                   "userDomainId": self.user_domain_id, "extInfo": {"isWatermark": 0, "shareChannel": "3001"},
                   "passwdAutoFill": False, "commonAccountInfo": {"account": self.account, "accountType": 1}}}
        failure = None
        try:
            self._share_request(self.share_base + "/richlifeApp/devapp/IOutLink/getOutLink", payload,
                                "生成面板文件一天有效的真实分享链接", read_only=False)
        except ActivityError as error:
            failure = error
            self.progress("[复查] 分享响应未确认，仅读取真实分享记录，未重发创建请求")
        saved = self._today_share(self.share_list(), name, day)
        if not saved:
            if failure:
                raise failure
            raise ActivityError("真实分享请求后服务端列表未确认保存，未重复生成链接")
        evidence.update(state="server_confirmed", link_id_sha256=hashlib.sha256(saved["linkID"].encode()).hexdigest())
        temporary = marker.with_suffix(".tmp-" + secrets.token_hex(6))
        try:
            temporary.write_text(_json(evidence) + "\n", encoding="utf-8")
            temporary.chmod(0o600)
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)
        self.progress("[确认] 面板专用文件已真实生成密码保护、一天有效的分享，未发送给他人")
        return {"created": True, "server_saved": True, "shared_file_count": 1,
                "size": len(content), "day": day, "expires_day": self._share_expiry(saved["expireTime"]).strftime("%Y%m%d")}

    def _files(self, parent_file_id="/"):
        cursor = None
        seen = set()
        for _ in range(10):
            page = {"pageSize": 100}
            if cursor is not None:
                page["pageCursor"] = cursor
            data = self._request(self.file_base + "/file/list", {"parentFileId": parent_file_id, "pageInfo": page,
                                 "orderBy": "created_at", "orderDirection": "DESC"}, "查询面板云盘文件", read_only=True)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise ActivityError("云盘文件列表格式不正确")
            for item in data["items"]:
                if not isinstance(item, dict):
                    raise ActivityError("云盘文件项目格式不正确")
                yield item
            cursor = data.get("nextPageCursor")
            if not cursor:
                return
            if not isinstance(cursor, str) or cursor in seen:
                raise ActivityError("云盘文件翻页状态异常")
            seen.add(cursor)
        raise ActivityError("云盘文件超过查询上限，未重复上传，请先核对面板自检文件")

    def _download(self, file_id, content):
        data = self._request(self.file_base + "/file/getDownloadUrl", {"fileId": file_id},
                             "获取面板云盘文件下载地址", read_only=True)
        if not isinstance(data, dict):
            raise ActivityError("云盘下载地址响应格式不正确")
        url = _file_url(data.get("url"))
        try:
            response = request(self.transfer_session, "GET", url, stage="下载并校验面板云盘文件", emit=self.progress,
                               read_only=True, headers={"Accept": "application/octet-stream"}, timeout=20,
                               allow_redirects=False)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200 or response.content != content:
            raise ActivityError("云盘自检文件下载内容与本次上传不一致，请在云盘核对，未重复上传")

    @paced('选择上传文件', kind='action')
    def upload_check_file(self):
        """Upload a small generated file once per day and verify its bytes."""
        day = today_cn()
        name = FILE_NAME % day
        content = (FILE_TEXT % day).encode()
        for item in self._files():
            if item.get("name") == name and item.get("type") == "file":
                file_id = _id(item.get("fileId"), "云盘自检文件编号")
                self._download(file_id, content)
                self.progress("[详情] 今日面板自检文件已存在并通过下载校验，未重复上传")
                return {"created": False, "size": len(content)}
        return self._upload_generated_file(name, content)

    def _upload_generated_file(self, name, content, parent_file_id="/"):
        digest = hashlib.sha256(content).hexdigest()
        body = {"parentFileId": parent_file_id, "fileRenameMode": "auto_rename", "contentType": "application/oct-stream",
                "type": "file", "name": name, "size": len(content), "contentHashAlgorithm": "SHA256",
                "contentHash": digest, "parallelUpload": False,
                "partInfos": [{"parallelHashCtx": {"partOffset": 0}, "partNumber": 1, "partSize": len(content)}]}
        data = self._request(self.file_base + "/file/create", body, "创建面板专用云盘自检文件")
        if not isinstance(data, dict):
            raise ActivityError("云盘上传申请响应格式不正确，请在云盘核对，未重复上传")
        file_id = _id(data.get("fileId"), "云盘自检文件编号")
        rapid = _upload_flag(data.get("rapidUpload"), "rapidUpload")
        exists = _upload_flag(data.get("exist"), "exist")
        if not rapid and not exists:
            parts = data.get("partInfos")
            if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict) or parts[0].get("partNumber") != 1:
                raise ActivityError("云盘自检文件分片格式不正确，请在云盘核对，未重复上传")
            url = _file_url(parts[0].get("uploadUrl"))
            upload_id = _id(data.get("uploadId"), "云盘上传编号")
            try:
                response = request(self.transfer_session, "PUT", url, stage="上传面板自检文件实际内容", emit=self.progress,
                                   read_only=False, business_write=True, data=content,
                                   headers={"Content-Type": "application/octet-stream"}, timeout=20, allow_redirects=False)
            except NetworkFailure as error:
                raise ActivityNetworkError(error) from None
            if response.status_code not in (200, 201, 204):
                raise ActivityError("云盘文件内容上传未成功（HTTP %s），未重复上传" % response.status_code)
            self._request(self.file_base + "/file/complete", {"fileId": file_id, "uploadId": upload_id,
                          "contentHash": digest, "contentHashAlgorithm": "SHA256"}, "提交云盘文件上传完成")
        info = self._request(self.file_base + "/file/get", {"fileId": file_id}, "复查云盘自检文件", read_only=True)
        if not isinstance(info, dict) or info.get("fileId") != file_id or info.get("size") != len(content):
            raise ActivityError("云盘自检文件尚未确认保存，请在云盘核对，未重复上传")
        self._download(file_id, content)
        self.progress("[详情] 面板专用文件 %s 字节已保存并通过下载校验" % len(content))
        return {"created": True, "size": len(content)}

    def _month_folder(self, name, *, create=True):
        matches = [item for item in self._files() if item.get("name") == name]
        if matches:
            if len(matches) != 1 or matches[0].get("type") != "folder":
                raise ActivityError("面板上传计数目录重名或类型不正确，未操作已有文件")
            return _id(matches[0].get("fileId"), "面板上传计数目录编号")
        if not create:
            raise ActivityError("本月面板核验目录不存在，仅复查，未创建目录或上传文件")
        # Payload follows the official personal-cloud createCatalog adapter.
        created = self._request(self.file_base + "/file/create", {"parentFileId": "/", "name": name,
                                "description": "", "type": "folder", "fileRenameMode": "force_rename"},
                                "创建面板月度上传校验目录")
        if not isinstance(created, dict):
            raise ActivityError("面板上传计数目录响应格式不正确，未重复创建")
        folder_id = _id(created.get("fileId"), "面板上传计数目录编号")
        info = self._request(self.file_base + "/file/get", {"fileId": folder_id},
                             "复查面板月度上传校验目录", read_only=True)
        if (not isinstance(info, dict) or info.get("fileId") != folder_id or info.get("type") != "folder"
                or info.get("name", info.get("fileName")) != name):
            raise ActivityError("面板上传计数目录尚未确认保存，未重复创建")
        return folder_id

    @paced('选择批量上传文件', kind='action')
    def upload_month_check_files(self):
        """Perform 100 real uploads in a dedicated monthly folder, never a fake count."""
        return self._month_check_files(create_missing=True)

    def verify_month_check_files(self):
        """Only download existing check files; never create a directory or file."""
        return self._month_check_files(create_missing=False)

    def month_check_file_inventory(self):
        """Inspect this month's generated files before registering a new upload."""
        month = today_cn()[:6]
        folder_name = MONTH_FOLDER % month
        folders = [item for item in self._files() if item.get("name") == folder_name]
        if not folders:
            return {"month": month, "folder_exists": False, "present_count": 0,
                    "missing_count": MONTH_FILE_COUNT}
        if len(folders) != 1 or folders[0].get("type") != "folder":
            raise ActivityError("面板上传计数目录重名或类型不正确，未操作已有文件")
        folder_id = _id(folders[0].get("fileId"), "面板上传计数目录编号")
        expected = {MONTH_FILE_NAME % (month, index) for index in range(1, MONTH_FILE_COUNT + 1)}
        present = set()
        for row in self._files(folder_id):
            if row.get("name") not in expected:
                continue
            if row["name"] in present or row.get("type") != "file":
                raise ActivityError("面板上传计数文件重名或类型不正确，未重复上传")
            _id(row.get("fileId"), "面板上传计数文件编号")
            present.add(row["name"])
        return {"month": month, "folder_exists": True, "present_count": len(present),
                "missing_count": MONTH_FILE_COUNT - len(present)}

    def _month_check_files(self, *, create_missing):
        month = today_cn()[:6]
        folder_name = MONTH_FOLDER % month
        folder_id = self._month_folder(folder_name, create=create_missing)
        existing = {}
        for item in self._files(folder_id):
            name = item.get("name")
            if name in existing:
                raise ActivityError("面板上传计数文件重名，停止上传以避免重复")
            existing[name] = item
        created, total_size, verified_files = 0, 0, []
        for index in range(1, MONTH_FILE_COUNT + 1):
            name = MONTH_FILE_NAME % (month, index)
            content = (MONTH_FILE_TEXT % (month, index)).encode()
            previous = existing.get(name)
            if previous:
                if previous.get("type") != "file":
                    raise ActivityError("面板上传计数文件类型不正确，未覆盖已有内容")
                self._download(_id(previous.get("fileId"), "面板上传计数文件编号"), content)
                was_created = False
            else:
                if not create_missing:
                    raise ActivityError("本月面板核验文件缺少第%s个，仅复查，未补传" % index)
                result = self._upload_generated_file(name, content, folder_id)
                created += int(result["created"])
                was_created = bool(result["created"])
            total_size += len(content)
            verified_files.append({"name": name, "size": len(content),
                                   "sha256": hashlib.sha256(content).hexdigest(), "created": was_created})
            if index % 10 == 0 or index == MONTH_FILE_COUNT:
                self.progress("[确认] 月度真实文件%s下载核验 %s/%s，未重复已有文件" % (
                    "上传及" if create_missing else "", index, MONTH_FILE_COUNT))
        return {"created_count": created, "verified_count": MONTH_FILE_COUNT,
                "size": total_size, "folder": folder_name, "files": verified_files}
