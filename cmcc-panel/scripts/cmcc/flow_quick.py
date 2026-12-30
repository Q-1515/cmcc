#!/usr/bin/env python3
"""流量余量速查：复用面板已验证的原生查询协议（替代旧 hub/mli84 现签方案）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from cmcc.activities import ActivityError
from cmcc.data_activity import flow_values
from cmcc.execution import emit_summary
from cmcc.native_data import query_flow
from cmcc.protocol import ProtocolError
from cmcc.token_helper import ensure_app_token, parse_context


def main():
    token = ensure_app_token()
    ctx = parse_context()
    phone, params = ctx["phone"], ctx["params"]
    if not token or not phone or not isinstance(params, dict):
        emit_summary("运行失败：缺少登录凭证或设备档案，请先在面板续期", successful=False)
        return 1
    try:
        data = query_flow(token, phone, params)
        values = flow_values(data) or []
        detail = "；".join(values[:10]) if values else "查询成功"
        emit_summary("流量余量：" + detail)
        return 0
    except (ActivityError, ProtocolError) as error:
        emit_summary("运行失败：" + str(error), successful=False)
        return 1
    except Exception:
        emit_summary("运行失败：流量余量响应格式异常或网络不可用", successful=False)
        return 1


if __name__ == "__main__":
    from cmcc.script_accounts import run_accounts
    sys.exit(run_accounts(main))
