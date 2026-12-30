"""Submit the signed welfare float callback after its official dwell time."""

import base64
import datetime
import re
import time

from .activities import ActivityError, ActivityNetworkError, CN_TZ
from .coc_activities import BASE as COC_BASE
from .execution import NetworkFailure, safe_network_reason
from .lingxi_entry import _valid_sign_token
from . import pacing


FINISH_CLOCK_IN = ("/qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn"
                   "?enableSessionTokenTrust=true")
COC_FINISH_CLOCK_IN = "/coc3-market-activity/cmpp-manage/task/insertSignRecord"
# The official qwhdmark home uses this getDay() order to create its float;
# diyVideoComponents independently confirms the fixed SUNDAY_ACTIVITY entry.
SUPPORTED_CHANNELS = frozenset(("SUNDAY_ACTIVITY", "MONDAY_ACTIVITY", "TUESDAY_ACTIVITY",
                                "WEDNESDAY_ACTIVITY", "THURSDAY_ACTIVITY", "FRIDAY_ACTIVITY",
                                "SATURDAY_ACTIVITY"))
OFFICIAL_BROWSE_SECONDS = 5
TOKEN_FRESH_SECONDS = 50
_PUBLIC_MODULUS = int(
    "db33462ebef1d4f770b21ce65e2cd10d9a25be610d477205eda7935b7f866171d"
    "49344f8810aed0fea77a4662e1f7137a78813258f0febc30238e4f97a40585eff4"
    "bb9176c5ba41ed058b3bef2158848a76e28a3299e6a54bb4f7cd387355dc2d9192"
    "f0e24b4aeccc7e773a05f8ba5ed9fe12b376e6a61f2656d0dac0f078ec64930a3"
    "5f7717f2bc39fa4dc0888aa56dc26878893f82e2cbd692da2fcf3954cb23bb05f2"
    "28fe900a2bed57d987698c6b05987e56529c039ae1290bf63349d1254e58152f2b9"
    "c866bd17733beeb05fc45ddd55678fd0a3545b4bc062bdddbf51f4f798a9c74baf9"
    "a75e27ec047a11e7f0cddc16f46770117ad6055137976cb501", 16)
_PUBLIC_EXPONENT = 65537
_PUBLIC_WIDTH = 256
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9+/_-]{342}(?:==)?", re.ASCII)


def _validate_sign_token(sign_token):
    """Match the float's RSA type-1 recovery and initial 50-second time gate."""
    try:
        if not isinstance(sign_token, str) or not _TOKEN_PATTERN.fullmatch(sign_token):
            raise ValueError()
        normalized = sign_token.replace("-", "+").replace("_", "/")
        cipher = base64.b64decode(normalized + "=" * (-len(normalized) % 4), validate=True)
        if (len(cipher) != _PUBLIC_WIDTH
                or base64.b64encode(cipher).decode("ascii").rstrip("=") != normalized.rstrip("=")):
            raise ValueError()
        value = int.from_bytes(cipher, "big")
        if value >= _PUBLIC_MODULUS:
            raise ValueError()
        clear = pow(value, _PUBLIC_EXPONENT, _PUBLIC_MODULUS).to_bytes(_PUBLIC_WIDTH, "big")
        if clear[:2] != b"\x00\x01":
            raise ValueError()
        split = clear.index(b"\x00", 2)
        if split < 10 or clear[2:split] != b"\xff" * (split - 2):
            raise ValueError()
        payload = clear[split + 1:].decode("utf-8")
        fields = payload.split("|")
        if len(fields) < 2 or not re.fullmatch(r"[0-9]{14}", fields[1], flags=re.ASCII):
            raise ValueError()
        stamp = datetime.datetime.strptime(fields[1], "%Y%m%d%H%M%S").replace(tzinfo=CN_TZ)
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise ActivityError("福利官打卡签名缺失、来源无法验证或格式不正确") from None
    if abs(time.time() - stamp.timestamp()) > TOKEN_FRESH_SECONDS:
        raise ActivityError("福利官打卡签名已超过官方 50 秒有效窗口")


def finish_welfare_clockin(client, sign_token, channel_name) -> bool:
    """One callback only; the caller confirms completion from weekly records."""
    if not isinstance(channel_name, str) or channel_name not in SUPPORTED_CHANNELS:
        raise ActivityError("福利官打卡渠道没有已核验的官方入口来源")
    _validate_sign_token(sign_token)
    # The float validates once before starting its timer, never after waiting.
    try:
        pacing.browse_wait(OFFICIAL_BROWSE_SECONDS, emit=client.progress)
    except Exception:
        raise ActivityError("福利官官方浏览等待未完成，未提交打卡") from None
    try:
        result = client.call(FINISH_CLOCK_IN, {"lxParam": sign_token, "channelName": channel_name})
    except ActivityNetworkError:
        raise
    except ActivityError:
        raise ActivityError("福利官打卡请求未获成功响应；未重复提交") from None
    except Exception as error:
        failure = NetworkFailure("提交福利官浏览打卡", safe_network_reason(error), False, True)
        raise ActivityNetworkError(failure) from None
    if (not isinstance(result, dict) or result.get("code") != "SUCCESS"
            or not isinstance(result.get("data"), dict) or result["data"].get("status") is not True):
        raise ActivityError("福利官打卡接口未返回有效成功状态；未重复提交")
    return True


def finish_coc_welfare_clockin(client, sign_token) -> bool:
    """Match Rights-LingxiCountdownComp's five-second, token-only callback."""
    if not _valid_sign_token(sign_token):
        raise ActivityError("福利官打卡签名缺失或格式不正确")
    try:
        pacing.browse_wait(OFFICIAL_BROWSE_SECONDS, emit=client.progress)
    except Exception:
        raise ActivityError("福利官官方浏览等待未完成，未提交打卡") from None
    result = client._request("POST", COC_BASE + COC_FINISH_CLOCK_IN, {"token": sign_token})
    code = result.get("resultCode") if isinstance(result, dict) else None
    if isinstance(code, bool) or str(code) not in ("0", "-9014"):
        raise ActivityError("福利官打卡接口未返回有效成功状态；未重复提交")
    return True
