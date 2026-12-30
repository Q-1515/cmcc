"""Verified four-step Lingxi authentication; credentials stay in memory."""

import base64
import hashlib
import json
import os
import re
import time
import uuid

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad
from curl_cffi import requests

from .activities import ActivityError

SDK_KEY = "zgydAppSDK"
GATEWAY = "https://10086.online-cmcc.cn:20010/cmcc-cloud-gateway"
DOMAIN_URL = GATEWAY + "/wmhopenapi/sdkAuth/domain/login"
AUTH_URL = GATEWAY + "/wmh/auth/sdk/getAuthCode"
VALID_URL = "https://wx.10086.cn/api/nguac/model/vaildAuthCode"
AGREEMENT_URL = "https://cmkf.cmcc-cs.cn/xiaohe/internet/llmManager/getUserAgreementStatus"

# Extracted once from the supplied app and verified against the native routines.
# Runtime authentication does not load the app bundle or research files.
SECRET = bytes.fromhex("7a456a507261545a6f4f495570666876")
IV = bytes.fromhex("31506130664d6538586c497a36325a6b")
HEADER_KEY = bytes.fromhex("31323334313233343132414243444546")
HEADER_IV = bytes.fromhex("41424344454631323334313233343132")
PUBLIC_KEY = base64.b64decode("MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBALt90/AYrF1TBnRO4YbI9IFHnr0XsTTNf447RP2GA/9iXWDcgM0aDQ2oZQ/MHB7PzprWMt0s2JtVi6BcFx7X6AUCAwEAAQ==")
DEVICE_MODELS = {
    "iPhone10,1": "iPhone 8",
    "iPhone10,2": "iPhone 8 Plus",
    "iPhone10,3": "iPhone X",
    "iPhone10,4": "iPhone 8",
    "iPhone10,5": "iPhone 8 Plus",
    "iPhone10,6": "iPhone X",
    "iPhone11,2": "iPhone XS",
    "iPhone11,4": "iPhone XS Max",
    "iPhone11,6": "iPhone XS Max",
    "iPhone11,8": "iPhone XR",
    "iPhone12,1": "iPhone 11",
    "iPhone12,3": "iPhone 11 Pro",
    "iPhone12,5": "iPhone 11 Pro Max",
    "iPhone12,8": "iPhone SE (2nd generation)",
    "iPhone13,1": "iPhone 12 mini",
    "iPhone13,2": "iPhone 12",
    "iPhone13,3": "iPhone 12 Pro",
    "iPhone13,4": "iPhone 12 Pro Max",
    "iPhone14,2": "iPhone 13 Pro",
    "iPhone14,3": "iPhone 13 Pro Max",
    "iPhone14,4": "iPhone 13 mini",
    "iPhone14,5": "iPhone 13",
    "iPhone14,6": "iPhone SE (3rd generation)",
    "iPhone14,7": "iPhone 14",
    "iPhone14,8": "iPhone 14 Plus",
    "iPhone15,2": "iPhone 14 Pro",
    "iPhone15,3": "iPhone 14 Pro Max",
    "iPhone15,4": "iPhone 15",
    "iPhone15,5": "iPhone 15 Plus",
    "iPhone16,1": "iPhone 15 Pro",
    "iPhone16,2": "iPhone 15 Pro Max",
    "iPhone17,1": "iPhone 16 Pro",
    "iPhone17,2": "iPhone 16 Pro Max",
    "iPhone17,3": "iPhone 16",
    "iPhone17,4": "iPhone 16 Plus",
    "iPhone17,5": "iPhone 16E",
    "iPhone18,1": "iPhone 17 Pro",
    "iPhone18,2": "iPhone 17 Pro Max",
    "iPhone18,3": "iPhone 17",
    "iPhone18,4": "iPhone 17 Plus",
    "iPhone4,1": "iPhone 4S",
    "iPhone5,1": "iPhone 5",
    "iPhone5,2": "iPhone 5",
    "iPhone5,3": "iPhone 5c",
    "iPhone5,4": "iPhone 5c",
    "iPhone6,1": "iPhone 5s",
    "iPhone6,2": "iPhone 5s",
    "iPhone7,1": "iPhone 6 Plus",
    "iPhone7,2": "iPhone 6",
    "iPhone8,1": "iPhone 6s",
    "iPhone8,2": "iPhone 6s Plus",
    "iPhone8,4": "iPhone SE",
    "iPhone9,1": "iPhone 7",
    "iPhone9,2": "iPhone 7 Plus"
}


def _required(value, label):
    if not isinstance(value, str) or not value or "\r" in value or "\n" in value:
        raise ActivityError(label + "缺失或格式不正确")
    return value


def _cookie_value(cookie, key):
    for part in cookie.split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == key:
            return _required(value, "灵犀原生会话字段")
    raise ActivityError("灵犀原生会话缺少必要字段，请先换票")


def _encrypt(text, key=SECRET, vector=IV):
    return base64.b64encode(AES.new(key, AES.MODE_CBC, vector).encrypt(
        pad(text.encode("utf-8"), 16))).decode("ascii")


def _decrypt(cipher, key=SECRET, vector=IV):
    # The native AES helper removes CR/LF before Base64 decoding.
    cipher = _required(cipher.replace("\r", "").replace("\n", "")
                       if isinstance(cipher, str) else cipher, "灵犀认证密文")
    return unpad(AES.new(key, AES.MODE_CBC, vector).decrypt(
        base64.b64decode(cipher, validate=True)), 16).decode("utf-8")


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("/", "\\/")


def _random_string(length):
    return base64.b64encode(os.urandom(length * 3 // 4)).decode("ascii")


def _code(result, key, stage):
    code = result.get(key)
    if code == "0":
        return
    diagnostic = code if code is not None else result.get("retCode")
    safe = isinstance(diagnostic, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,48}", diagnostic)
    suffix = "（业务码 " + diagnostic + "）" if safe else ""
    raise ActivityError(stage + "失败" + suffix)


def _response(response, stage):
    if response.status_code != 200:
        code = response.status_code
        suffix = "（HTTP %s）" % code if type(code) is int and 100 <= code <= 599 else ""
        raise ActivityError(stage + "请求失败" + suffix)
    value = response.json()
    if not isinstance(value, dict):
        raise ActivityError(stage + "响应格式不正确")
    return value


def _decode_object(cipher, stage, key=SECRET, vector=IV):
    value = json.loads(_decrypt(cipher, key, vector))
    if not isinstance(value, dict):
        raise ActivityError(stage + "响应格式不正确")
    return value


def _header(phone, version, imei, region, account=None):
    account = account or {}

    def prefer(key, fallback):
        value = account.get(key)
        return value if isinstance(value, str) and value.strip() else fallback

    return {"lt": prefer("phoneNumber", phone), "pr": prefer("provinceCode", region["provinceCode"]),
            "ct": prefer("cityCode", region["cityCode"]), "av": version,
            "im": imei, "ot": "iOS", "rs": "SDK"}


def _native_request(session, url, body, cookie, phone, sdk_token, a_header, stage):
    stamp = time.time()
    plain = "appKey=" + SDK_KEY + "&currentTime=" + str(int(stamp))
    sign = hashlib.sha256(_encrypt(plain).encode("utf-8")).hexdigest()
    params = _compact({"encryptData": _encrypt("&".join(key + "=" + body[key] for key in sorted(body)))})
    random_key = _random_string(32)
    key, vector = random_key[:16].encode("ascii"), random_key[16:].encode("ascii")
    nonce, milliseconds = _random_string(16), format(stamp * 1000, ".0f")
    envelope = {"nonce": nonce, "params": params, "timestamp": milliseconds,
                "sign": hashlib.sha256(("nonce=" + nonce + "$$params=" + params + "$$timestamp=" + milliseconds).encode("utf-8")).hexdigest()}
    seconds = format(stamp, ".0f")
    audio = _encrypt(SDK_KEY + "#" + seconds + "#" + sdk_token + "#1", HEADER_KEY, HEADER_IV)
    phone_hash = hashlib.sha256(_encrypt(phone + "#" + seconds).encode("utf-8")).hexdigest()
    app_session = _cookie_value(cookie, "JSESSIONID") + "#" + seconds + "#" + phone_hash
    headers = {"Content-Type": "application/json",
               "X-AUDIOVIDEO-SDK-JWT": base64.b64encode(audio.encode("ascii")).decode("ascii"),
               "X-APP-SDK-SESSION-JWT": _encrypt(app_session), "appSession": cookie,
               "a-key": base64.b64encode(PKCS1_v1_5.new(RSA.import_key(PUBLIC_KEY)).encrypt(
                   random_key.encode("ascii"))).decode("ascii"),
               "a-header": _encrypt(_compact(a_header), key, vector)}
    response = session.post(url + "?" + plain + "&sign=" + sign,
                            data=_compact({"cmccBody": _encrypt(_compact(envelope), key, vector)}).encode("utf-8"),
                            headers=headers, timeout=20, allow_redirects=False)
    result = _response(response, stage)
    if "cmccBody" in result:
        result = _decode_object(result["cmccBody"], stage, key, vector)
    return result


def authenticate(app_token, phone, params, login_region, *, sdk_device_id, session=None):
    """Return H5 authCode/sessionId after checking the existing user agreement.

    params contains captured sn/sv/cv/imei/packageName. login_region contains
    province_code/city_code from the native login response, never GPS fields.
    sdk_device_id is the account's persisted uppercase UUID, following the SDK.
    Each request runs once; an unaccepted agreement is never accepted here.
    """
    stage = "灵犀认证配置"
    owned = False
    try:
        cookie = _required(app_token, "灵犀原生会话")
        phone = _required(phone, "灵犀手机号")
        if not re.fullmatch(r"1[0-9]{10}", phone):
            raise ActivityError("灵犀手机号格式不正确")
        uid = _cookie_value(cookie, "UID")
        _cookie_value(cookie, "JSESSIONID")
        if not isinstance(params, dict) or not isinstance(login_region, dict):
            raise ActivityError("缺少灵犀设备或登录地区信息，请先换票")
        imei = _required(params.get("imei"), "灵犀设备标识")
        app_name = _required(params.get("packageName"), "灵犀实际应用标识")
        if len(app_name) > 255 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9][A-Za-z0-9-]*)+", app_name):
            raise ActivityError("灵犀实际应用标识格式不正确")
        version = _required(params.get("cv"), "灵犀实际应用版本")
        system_version = _required(params.get("sv"), "灵犀实际系统版本")
        # 抓包里的系统版本是纯整数（如 Android API 17），灵犀要求 x.y 形式。
        if re.fullmatch(r"[0-9]+", version):
            version += ".0"
        if re.fullmatch(r"[0-9]+", system_version):
            system_version += ".0"
        if any(not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", value) for value in (version, system_version)):
            raise ActivityError("灵犀应用或系统版本格式不正确")
        hardware = params.get("sn")
        if not isinstance(hardware, str) or hardware not in DEVICE_MODELS:
            raise ActivityError("当前设备型号没有已核验的灵犀映射，停止认证")
        device_model = DEVICE_MODELS[hardware] + "-" + system_version
        region = {key: _required(login_region.get(source), "灵犀原生登录地区")
                  for key, source in (("provinceCode", "province_code"), ("cityCode", "city_code"))}
        device_id = _required(sdk_device_id, "灵犀SDK设备标识")
        parsed_id = uuid.UUID(device_id)
        if parsed_id.version != 4 or str(parsed_id).upper() != device_id:
            raise ActivityError("灵犀SDK设备标识格式不正确，请先换票")
        if session is None:
            session = requests.Session(impersonate="chrome120", trust_env=False)
            owned = True

        stage = "灵犀域登录"
        domain = _native_request(session, DOMAIN_URL, {
            "appKey": SDK_KEY, "appName": app_name, "authType": "jituan_auth", "authCode": uid,
            "userId": device_id[:32], "phoneNumber": phone, "appVersion": version,
            "os": "iOS", "deviceModel": device_model,
        }, cookie, phone, "", _header(phone, version, imei, region), stage)
        _code(domain, "rtnCode", stage)
        account = _decode_object(domain.get("object"), stage)
        _code(account, "code", stage)
        for key in ("phoneNumber", "provinceCode", "token"):
            _required(account.get(key), "灵犀SDK登录字段")
        city, area = account.get("cityCode") or "", account.get("areaName") or ""
        if not isinstance(city, str) or not isinstance(area, str):
            raise ActivityError("灵犀SDK登录地区格式不正确")

        stage = "灵犀SDK认证"
        auth = _native_request(session, AUTH_URL, {
            "encrypt": "true", "businessType": "xunfei", "appName": app_name,
            "token": account["token"], "provinceCode": account["provinceCode"],
            "cityCode": city, "areaName": area, "location": "", "security": "true",
        }, cookie, phone, account["token"], _header(phone, version, imei, region, account), stage)
        if "encryptData" in auth:
            auth = _decode_object(auth["encryptData"], stage)
        _code(auth, "returnCode", stage)
        bean = auth.get("bean")
        if not isinstance(bean, dict):
            raise ActivityError("灵犀SDK认证未返回有效身份")
        native_code = _required(bean.get("authCode"), "灵犀SDK认证码")

        stage = "灵犀H5认证"
        h5 = _response(session.get(VALID_URL, params={"authCode": native_code, "sdkAppkey": SDK_KEY},
                                   headers={"Content-Type": "application/json", "sessionId": ""},
                                   timeout=10, allow_redirects=False), stage)
        _code(h5, "rtnCode", stage)
        bean = h5.get("bean")
        if not isinstance(bean, dict):
            raise ActivityError("灵犀H5认证未返回有效身份")
        identity = {key: _required(bean.get(key), "灵犀H5认证身份") for key in ("authCode", "sessionId")}

        stage = "灵犀协议状态"
        agreement = _response(session.post(AGREEMENT_URL, json={"authCode": identity["authCode"], "sdkAppKey": SDK_KEY},
                                          headers={"Content-Type": "application/json", "X-App-Code": "lingxi_front"},
                                          timeout=10, allow_redirects=False), stage)
        if agreement.get("rtnCode") != "0":
            raise ActivityError("灵犀用户协议尚未接受或状态不可用，请先在官方App确认")
        return identity
    except ActivityError:
        raise
    except Exception:
        # Request exceptions can contain signed URLs; never expose their text.
        raise ActivityError(stage + "请求或响应处理失败") from None
    finally:
        if owned:
            session.close()
