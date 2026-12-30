"""五项已核验的只读查询摘要，不输出账户字段或完整响应。"""

import datetime
from decimal import Decimal, InvalidOperation

from . import native_data, protocol
from .activities import ActivityClient, ActivityError, CN_TZ, sign
from .execution import progress_sink
from .pacing import paced, pause

FLOW_NAMES = {"0": "国内通用", "1": "专属", "2": "国内其他", "3": "WLAN"}
FLOW_UNITS = {"01": "B", "02": "KB", "03": "MB", "04": "GB"}


class DataSummary(str):
    """Keep partial query details while allowing the runner to report failure."""

    def __new__(cls, text, failed_count=0, success_count=0):
        result = super().__new__(cls, text)
        result.failed_count = failed_count
        result.success_count = success_count
        result.skip_metrics = True
        return result


def numeric(value):
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError()
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise ValueError()
        return format(amount, "f")
    except (ValueError, InvalidOperation):
        raise ActivityError("数据查询数值格式不正确") from None


def rows(value):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ActivityError("数据查询明细列表格式不正确")
    return value


def fee_line(fee):
    available = fee.get("realBalanceFee")
    if available in (None, ""):
        available = fee.get("curFee")
    return "可用余额 %s 元；本月已消费 %s 元" % (numeric(available), numeric(fee.get("realFee")))


def flow_values(flow):
    """Preserve each confirmed traffic category, unit and signed allowance."""
    try:
        details = rows(flow["newPlanRemainQryRes"]["planRemianFlowListRes"]["planRemianFlowRes"])
        values = []
        for row in details:
            name, unit = FLOW_NAMES.get(str(row.get("flowtype"))), FLOW_UNITS.get(str(row.get("unit")))
            if not name or not unit:
                raise ActivityError("流量类型或单位已变化，请核对当前协议")
            values.append("%s %s %s" % (name, numeric(row.get("flowRemainNum")), unit))
        return values
    except (KeyError, TypeError):
        raise ActivityError("流量余量响应字段不完整，协议可能已变化") from None


def bill_line(bill, month):
    return "%s 账单 %s 份" % (month, len(rows(bill["historyBillInfo"])))


def business_line(business, month):
    count = 0
    for monthly in rows(business["allBusiQryList"]):
        for plan in rows(monthly["allBusiInfoList"]):
            for kind in rows(plan["busiTypeInfoList"]):
                for group in rows(kind["busiInfoList"]):
                    count += len(rows(group["productInfoList"]))
    return "%s 已订业务 %s 项" % (month, count)


@paced('原生数据查询', kind='task')
def run_data(app_token, phone, params, session_token, emit=print):
    progress = progress_sink(emit)
    now = datetime.datetime.now(CN_TZ)
    current = now.strftime("%Y-%m")
    previous = (now.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")

    def query_sign():
        with ActivityClient(session_token, emit=emit) as client:
            return sign(client, dry_run=True, claim=False)

    queries = (
        ("话费余额", lambda: fee_line(native_data.query_fee(app_token, phone, params))),
        ("流量余量", lambda: "流量余量：" + (
            "、".join(flow_values(native_data.query_flow(app_token, phone, params))) or "服务端返回空明细")),
        ("已完成月份账单", lambda: bill_line(native_data.query_bill(app_token, phone, params, previous), previous)),
        ("本月已订业务", lambda: business_line(native_data.query_business(app_token, phone, params, current), current)),
        ("签到状态", query_sign),
    )
    lines, failures = [], []
    for index, (label, query) in enumerate(queries, 1):
        if index > 1:
            pause("切换至%s查询" % label, emit=progress)
        progress("[步骤 %s/5] 查询%s" % (index, label))
        try:
            line = query()
        except (ActivityError, protocol.ProtocolError) as error:
            failure = "%s：%s" % (label, error)
        except (KeyError, TypeError, AttributeError):
            failure = "%s：响应字段不完整，协议可能已变化" % label
        else:
            lines.append(line)
            progress("[详情] " + line)
            continue
        failures.append(failure)
        progress("[失败] " + failure)
    if failures:
        text = "查询 %s/5；失败 %s 项；%s" % (len(lines), len(failures), "；".join(failures + lines))
    else:
        text = "查询 5/5；" + "；".join(lines[:2])
    return DataSummary(text, failed_count=len(failures), success_count=len(lines))
