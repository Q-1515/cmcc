#!/usr/bin/env python3
"""Review all task-center flows and preserve genuine execution evidence."""

import argparse
import contextlib
import datetime
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from cmcc.activities import (ActivityClient, ActivityError, TASK, _click_task,
                             _click_task_supported, _click_page_url, _claim_task_reward, _task_done,
                             _token_page_task, _token_task_supported, task_list)
from cmcc.execution import NetworkFailure, request
from cmcc.protocol import DEFAULT_ACT_URL, ProtocolError, mint_session
from cmcc.task_center_scope import captcha_exclusion_allowed, task_context_exclusion, task_exclusion
from cmcc import token_helper
from verify_tasks import Redactor, read_database

MANUAL_REASONS = {
    "4": "需要真实充值；按用户要求不自动执行充值。",
    "11": "需要真实好友受邀/助力；按用户要求不自动邀请。",
}
PAGE_HOSTS = frozenset(("wx.10086.cn", "h.app.coc.10086.cn", "dev.coc.10086.cn",
                        "v.cmcc-cs.cn", "capp.139.com"))
ACCOUNT_ENV_KEYS = frozenset(("PANEL_ACCOUNT_ID", "PANEL_DATA_DIR", "PANEL_TASK_ID",
                              "QWHD_SESSION_TOKEN", "HLWHD_SESSION_TOKEN"))
PUBLIC_TASK_FIELDS = ("taskId", "taskName", "status", "taskCategory", "taskType",
                      "jumpUrlType", "awardType", "awardNum")


def safe_destination(url):
    parsed = urlsplit(str(url or ""))
    route = parsed.fragment.split("?", 1)[0] if parsed.fragment.startswith("/") else ""
    return urlunsplit(parsed._replace(query="", fragment=route))


def redact_report(value, redact, key=""):
    """Redact values without changing JSON keys or public official page paths."""
    if isinstance(value, dict):
        return {child_key: redact_report(child, redact, str(child_key))
                for child_key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_report(child, redact, key) for child in value]
    if not isinstance(value, str):
        return value
    if key == "jumpUrl":
        destination = safe_destination(value)
        target = urlsplit(destination)
        if ((target.scheme == "https" and target.hostname and not target.username and not target.password)
                or not target.scheme and re.fullmatch(r"[A-Za-z0-9_./-]*", destination)):
            # These are server-supplied public paths, already stripped of every
            # query value. Keep static route IDs, while masking actual secrets.
            for secret in sorted(redact.secrets, key=len, reverse=True):
                if len(secret) >= 4:
                    destination = destination.replace(secret, "[已脱敏]")
            return re.sub(r"(?<!\d)1\d{10}(?!\d)", "[已脱敏]", destination)
        return redact(destination)
    if key in ("official_entry", "official_destination", "resolved_official_destination", "redirect_destination"):
        target = urlsplit(value)
        if (target.scheme == "https" and target.hostname in PAGE_HOSTS
                and not target.username and not target.password):
            # Official paths can resemble a long token to the log redactor.
            # The report stores only the public URL; all query credentials go.
            return safe_destination(value)
    if key in ("evidence_file", "attempt_evidence_files") and value.startswith("data/research/"):
        path = (ROOT / value).resolve()
        if path.is_relative_to(ROOT / "data" / "research") and path.is_file():
            return value
    if key == "response_fields" and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,100}", value):
        return value
    if key in ("path", "hash_route") and re.fullmatch(r"[#/]?[A-Za-z0-9_.~/-]{0,500}", value):
        if (re.search(r"(?<!\d)1\d{10}(?!\d)", value)
                or any(len(secret) >= 4 and secret in value for secret in redact.secrets)):
            return redact(value)
        # The recorder has already removed URL queries. Keep static API names
        # readable while suppressing opaque identifiers carried in path segments.
        return re.sub(r"(?<=/)[A-Za-z0-9_.~-]{48,}(?=/|$)|[A-Fa-f0-9]{32,}", "[已脱敏]", value)
    return redact(value)


def public_tasks(rows):
    """Snapshot the complete server list without task or partner credentials."""
    return [{**{key: row[key] for key in PUBLIC_TASK_FIELDS if key in row},
             "jumpUrl": safe_destination(row.get("jumpUrl"))} for row in rows]


def account_profile(account):
    extra = json.loads(account.get("extra") or "{}")
    if not isinstance(extra, dict):
        raise ActivityError("当前账号设备档案必须为 JSON 对象")
    profile = extra.get("cmcc")
    if profile is None:
        profile = {}
    if not isinstance(profile, dict):
        raise ActivityError("当前账号设备档案必须为 JSON 对象")
    return extra, profile


@contextlib.contextmanager
def account_environment(account):
    """Bind token_helper to this account, then restore only credential keys."""
    def scoped(key):
        return key.startswith("ACCOUNT_") or key in ACCOUNT_ENV_KEYS

    original = {key: value for key, value in os.environ.items() if scoped(key)}
    extra, _ = account_profile(account)
    if not account.get("id") or not account.get("phone"):
        raise ActivityError("审查需要明确的账号 ID 与手机号")
    for key in list(os.environ):
        if scoped(key):
            os.environ.pop(key, None)
    os.environ.update({
        "ACCOUNT_ID": str(account["id"]), "PANEL_ACCOUNT_ID": str(account["id"]),
        "ACCOUNT_PHONE": str(account["phone"]),
        "ACCOUNT_APP_TOKEN": str(account.get("app_token") or ""),
        "ACCOUNT_SESSION_TOKEN": str(account.get("session_token") or ""),
        "QWHD_SESSION_TOKEN": str(account.get("session_token") or ""),
        "ACCOUNT_COC3_TICKET": str(account.get("coc3_ticket") or ""),
        "ACCOUNT_EXTRA": json.dumps(extra, ensure_ascii=False),
        "PANEL_DATA_DIR": str(ROOT / "data"),
    })
    try:
        yield
    finally:
        for key in list(os.environ):
            if scoped(key):
                os.environ.pop(key, None)
        os.environ.update(original)


def register_current_secrets(redact):
    """Catch newly minted values even if a later authentication step fails."""
    context = token_helper.parse_context()
    for key, value in os.environ.items():
        if ((key.startswith("ACCOUNT_") and key != "ACCOUNT_ID")
                or key in ("QWHD_SESSION_TOKEN", "HLWHD_SESSION_TOKEN")):
            redact.add(value)
    redact.walk(context.get("extra") or {}, all_values=True)


@contextlib.contextmanager
def initial_task_client(account, redact, report, sink):
    """Refresh at most once around initial authentication and a read-only list."""
    refreshed_token = None
    for attempt in range(2):
        with contextlib.ExitStack() as clients:
            try:
                token = refreshed_token or account.get("session_token")
                if not token:
                    context = token_helper.parse_context()
                    profile = context["profile"]
                    minted = mint_session(context["app_token"], context["phone"],
                                          profile["province"], profile["city"], DEFAULT_ACT_URL)
                    token = minted.get("token")
                    redact.add(token)
                    token_helper.save_activity_session(token, DEFAULT_ACT_URL)
                redact.add(token)
                client = clients.enter_context(ActivityClient(token, emit=sink, progress=sink))
                client.account_phone = account["phone"]
                rows = task_list(client)
            except (ActivityError, ProtocolError) as error:
                if attempt or not token_helper.is_authentication_error(error):
                    raise
                report.update(initial_session_error_type=type(error).__name__,
                              initial_session_error=str(error), authentication_refresh_attempted=True)
                clients.close()
                try:
                    refreshed_token = token_helper.auto_refresh_session_token(DEFAULT_ACT_URL)
                finally:
                    register_current_secrets(redact)
                redact.add(refreshed_token)
                if not refreshed_token:
                    raise ActivityError("初始活动认证刷新失败，未执行任务") from None
                continue
            # The caller's business execution is deliberately outside the catch
            # above: an execution or final-read error can never replay it.
            yield client, rows
            return


def probe_page(client, url, task_token=None, app_token=None, phone=None, profile=None):
    """Read an official H5 destination without sending cookies to another host."""
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in PAGE_HOSTS
            or parsed.username or parsed.password or "/api/" in parsed.path
            or any(c in url for c in "\r\n")):
        raise ActivityError("任务目的地不是本轮已核验的官方免费 H5 页面")
    if task_token:
        pairs = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                 if key not in ("taskToken", "jtToken")]
        pairs.append(("taskToken", task_token))
        url = urlunsplit(parsed._replace(query=urlencode(pairs)))
    if (parsed.netloc == "wx.10086.cn" and parsed.path.startswith("/qwhdhub/diy-client/")
            and app_token and phone and isinstance(profile, dict)):
        token = mint_session(app_token, phone, profile["province"], profile["city"], url)["token"]
        with ActivityClient(token, emit=client.emit, progress=client.progress, referer=url) as destination:
            result = probe_page(destination, url, task_token)
        result["session_scope"] = "destination_entry"
        return result
    headers = {"User-Agent": client.headers["User-Agent"], "Accept": "text/html"}
    if parsed.netloc == "wx.10086.cn" and parsed.path.startswith(client.prefix):
        headers = dict(client.headers)
    try:
        response = request(client.session, "GET", url, stage="审查官方任务目的页",
                           read_only=True, emit=client.progress, headers=headers,
                           timeout=20, allow_redirects=False)
    except NetworkFailure as error:
        raise ActivityError("官方任务目的页请求失败：" + error.reason) from None
    text = response.text if response.status_code == 200 else ""
    scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)', text)
    return {"http_status": response.status_code,
            "page_opened": response.status_code == 200,
            "javascript_resource_count": len(scripts),
            "redirect_destination": safe_destination(response.headers.get("Location", "")),
            "page_read_does_not_prove_business_completion": True}


def current_review_task(rows, tid):
    current = next((item for item in rows if str(item.get("taskId")) == tid), None)
    if current is None:
        raise ActivityError("验证码独立复查列表缺少当前任务，完成状态未确认")
    if str(current.get("status")) not in ("0", "1", "2"):
        raise ActivityError("验证码独立复查任务状态未知")
    return current


def synchronize_review_results(results, final_rows, read_error=None):
    """Only preserve a captcha exemption while the final read confirms it."""
    final_by_id = {str(item.get("taskId")): item for item in final_rows or ()}
    for row in results:
        current = final_by_id.get(row["task_id"])
        verified = current is not None and str(current.get("status")) in ("0", "1", "2")
        row.update(status_after=str(current["status"]) if verified else None,
                   final_state_verified=verified)
        was_exempt = bool(row.get("captcha_exempt"))
        if not was_exempt and not row.get("captcha_recovered"):
            continue
        reward_attempted = bool(row.get("reward_claim_attempted"))
        if not read_error and was_exempt and verified and captcha_exclusion_allowed(current, reward_attempted):
            row["included_in_task_total"] = False
            continue
        row.update(captcha_exempt=False, included_in_task_total=True)
        if not read_error and verified and _task_done(current) and not reward_attempted:
            row.update(attempt_status="server_confirmed_completion", captcha_recovered=True,
                       reason="末尾独立清单确认任务已达标，保留任务且未重复执行或领取。")
        else:
            row.update(attempt_status="attempt_failed",
                       reason="验证码任务末尾状态未确认，保留任务且未重复执行。")


def review(client, rows, execute=False, selected=None, save=lambda _: None,
           app_token=None, phone=None, profile=None, browser=False):
    """Audit the same executable task range as the normal task-center entry."""
    results = []
    chosen = set(selected or ())
    for task in rows:
        tid = str(task["taskId"])
        if chosen and tid not in chosen:
            continue
        category = str(task.get("taskCategory"))
        row = {"task_id": tid, "name": task.get("taskName"), "category": category,
               "status_before": str(task.get("status")), "status_after": None,
               "official_destination": safe_destination(task.get("jumpUrl")),
               "automatic_click_supported": _click_task_supported(task),
               "business_write_count": 0, "attempt_status": "not_attempted",
               "included_in_task_total": True}
        results.append(row)
        callbacks = profile.get("partner_callbacks", {}) if isinstance(profile, dict) else None
        exclusion = (task_exclusion(task, callbacks)
                     or task_context_exclusion(task, app_token, phone, profile))
        if exclusion is not None:
            row.update(attempt_status="excluded_unavailable_partner" if exclusion["exclusion_kind"] == "unavailable_partner" else "excluded_manual",
                       exclusion_kind=exclusion["exclusion_kind"], reason=exclusion["reason"], included_in_task_total=False)
            save(results)
            continue
        original_progress = client.progress

        def tracked_progress(line):
            if line == "[[WRITE_STARTED]]":
                row["business_write_count"] += 1
            original_progress(line)

        client.progress = tracked_progress
        try:
            info = client.data(TASK + "taskInfo", {"taskId": tid})
            row["detail"] = {key: info.get(key) for key in
                             ("taskId", "taskType", "status", "scanTime", "provinceTask")}
            if str(info.get("taskId")) != tid:
                raise ActivityError("任务详情与审查任务 ID 不一致")
            row["has_task_token"] = bool(info.get("taskToken"))
            if execute:
                if category == "6" and not _task_done(task):
                    from cmcc.partner_tasks import complete_partner_task
                    callbacks = profile.get("partner_callbacks", {}) if isinstance(profile, dict) else {}
                    if not isinstance(callbacks, dict):
                        raise ActivityError("合作方回跳记录必须按任务 ID 保存")
                    complete_partner_task(client, task, callbacks.get(tid), expected_phone=phone,
                                          info=info, profile=profile, audit=row.update, prefer_direct=True)
                elif category == "15" and not _task_done(task):
                    raise ActivityError("当前订阅任务缺少真实小程序订阅授权与官方完成回跳，任务保留为未完成")
                elif category == "10" and not _task_done(task) and not _token_task_supported(task):
                    from cmcc.task_center_api import (capp_task_supported, complete_capp_task,
                                                      complete_video_task)
                    if capp_task_supported(task):
                        complete_capp_task(client, task, info, phone, audit=row.update)
                    else:
                        complete_video_task(client, task, info, phone, audit=row.update)
                elif _click_task_supported(task) and str(info.get("status")) == "0":
                    attempted, uncertainty = _click_task(task, info, client, app_token, phone, profile)
                    if not attempted:
                        raise ActivityError("当前入口任务协议与已核验分支不一致，未提交完成")
                    if uncertainty:
                        row["uncertain_write"] = True
                elif category not in ("6", "15"):
                    destination = _click_page_url(task) if _click_task_supported(task) else str(task.get("jumpUrl") or "")
                    if destination != str(task.get("jumpUrl") or ""):
                        row["resolved_official_destination"] = safe_destination(destination)
                    row["page_probe"] = probe_page(client, destination,
                                                  info.get("taskToken"), app_token, phone, profile)
                    if not row["page_probe"]["page_opened"]:
                        raise ActivityError("官方目的页返回 HTTP %s；页面进入未成功，不能证明业务完成" %
                                            row["page_probe"]["http_status"])
                    if _token_task_supported(task):
                        _token_page_task(client, task, info, app_token, phone, profile,
                                         execute=not _task_done(task),
                                         audit=lambda details: row.update(token_page_probe=details))
                    if browser and urlsplit(str(task.get("jumpUrl") or "")).netloc in ("v.cmcc-cs.cn", "capp.139.com"):
                        from cmcc.task_center_browser import probe_video_page
                        row["browser_probe"] = probe_video_page(
                            client, str(task["jumpUrl"]), info.get("taskToken"), phone,
                            already_done=_task_done(task), seconds=info.get("scanTime", 5))
                latest = task_list(client)
                current = next((item for item in latest if str(item.get("taskId")) == tid), None)
                if current is None:
                    raise ActivityError("真实尝试后任务列表中缺少当前任务")
                row["status_after"] = str(current.get("status"))
                if str(current.get("status")) == "1":
                    row["reward_claim_attempted"] = True
                    award, latest, kind = _claim_task_reward(client, current)
                    row["confirmed_reward"] = {"kind": kind, "amount": award}
                    row["status_after"] = str(next(item for item in latest if str(item.get("taskId")) == tid)["status"])
                if _task_done(task):
                    row.update(attempt_status="already_done_before_attempt",
                               reason="本日任务已达标，实际查询/进入页面；未重复完成，旧完成不计本次新增。" +
                               ("本次按服务端待领状态领取一次并确认。" if "confirmed_reward" in row else "已领奖项未重复领取。"))
                elif row["status_after"] in ("1", "2"):
                    row.update(attempt_status="server_confirmed_completion",
                               reason="按已核验入口步骤执行后，服务端确认任务达标。")
                else:
                    row.update(attempt_status="completion_not_confirmed",
                               reason="已实际取得任务详情并进入官方目的页，服务端尚未确认完成；须继续核实目的页业务。")
            else:
                row["attempt_status"] = "details_checked_only"
        except (ActivityError, ProtocolError) as error:
            from cmcc.partner_tasks import PartnerTaskBlocked
            if isinstance(error, PartnerTaskBlocked) and error.captcha_required:
                row.update(captcha_reason=str(error), captcha_evidence=error.evidence,
                           captcha_exempt=False, captcha_recheck_verified=False)
                try:
                    current = current_review_task(task_list(client), tid)
                    row.update(status_after=str(current["status"]), captcha_recheck_verified=True)
                    reward_attempted = bool(row.get("reward_claim_attempted"))
                    if captcha_exclusion_allowed(current, reward_attempted):
                        row.update(attempt_status="excluded_captcha", reason=str(error),
                                   included_in_task_total=False, captcha_exempt=True)
                    elif _task_done(current) and not reward_attempted:
                        row.update(attempt_status="server_confirmed_completion", captcha_recovered=True,
                                   reason="验证码后独立清单确认本项已达标，保留任务且未重复执行或领取。")
                    else:
                        row.update(attempt_status="attempt_failed", reason=str(error))
                except (ActivityError, ProtocolError) as read_error:
                    row.update(attempt_status="attempt_failed", reason=str(read_error), status_after=None,
                               captcha_recheck_error=str(read_error), included_in_task_total=True)
            else:
                row.update(attempt_status="attempt_failed", reason=str(error))
        finally:
            client.progress = original_progress
        save(results)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", help="指定账号 ID；默认使用唯一启用账号")
    parser.add_argument("--task", nargs="+", help="任务 ID；默认审查完整服务端任务列表")
    parser.add_argument("--execute", action="store_true", help="执行真实任务流程；仅排除充值、邀请和实际需要验证码的任务")
    parser.add_argument("--browser", action="store_true", help="真实 Chrome 核验站内视频目的页；已完成任务不重复播放")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "research" / "task-center-internal-review.json")
    args = parser.parse_args(argv)
    accounts, _, error = read_database(ROOT / "data" / "panel.db")
    candidates = [row for row in accounts if row.get("enabled") and
                  (not args.account or row.get("id") == args.account)]
    redact = Redactor(accounts)
    if error or len(candidates) != 1:
        print("[[SUMMARY]] 审查失败：" + (error or "请用 --account 明确选择一个启用账号"))
        return 1
    account = candidates[0]
    report = {"checked_at": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds"),
              "account_tail": str(account.get("phone") or "")[-4:],
              "mode": "execute" if args.execute else "read_only", "results": [],
              "authentication_refresh_attempted": False, "business_write_count": 0,
              "raw_task_count": None, "initial_tasks": [], "final_tasks": None,
              "final_task_list_verified": False}

    def save(rows):
        report["results"] = rows
        register_current_secrets(redact)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(redact_report(report, redact), ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")

    def sink(line):
        if line == "[[WRITE_STARTED]]":
            report["business_write_count"] += 1
        register_current_secrets(redact)
        print(redact(line), flush=True)

    try:
        with account_environment(account):
            with initial_task_client(account, redact, report, sink) as (client, rows):
                report["initial_tasks"] = public_tasks(rows)
                report["raw_task_count"] = len(rows)
                save([])
                try:
                    if args.task and set(args.task) - {str(row["taskId"]) for row in rows}:
                        raise ActivityError("审查任务 ID 不在当前服务端任务列表中")
                    context = token_helper.parse_context()
                    results = review(client, rows, args.execute, args.task, save,
                                     context["app_token"], context["phone"], context["profile"], args.browser)
                    save(results)
                finally:
                    final_rows = None
                    final_read_error = None
                    try:
                        final_rows = task_list(client)
                        report["final_tasks"] = public_tasks(final_rows)
                        missing = sorted({str(row["taskId"]) for row in rows}
                                         - {str(row["taskId"]) for row in final_rows})
                        if missing:
                            report["final_task_list_missing_task_ids"] = missing
                            raise ActivityError("末尾任务清单缺少初始任务，完整覆盖未确认")
                        report["final_task_list_verified"] = True
                    except (ActivityError, ProtocolError, OSError, KeyError, ValueError) as error:
                        report["final_task_list_error"] = str(error)
                        final_read_error = error
                    synchronize_review_results(report["results"], final_rows, final_read_error)
                    save(report["results"])
    except (ActivityError, ProtocolError, OSError, KeyError, ValueError) as error:
        report["error"] = str(error)
    failures = sum(row["attempt_status"] in ("attempt_failed", "completion_not_confirmed") for row in report["results"])
    report["failed_count"] = failures
    report["ok"] = not failures and not report.get("error") and report["final_task_list_verified"]
    report["finished_at"] = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")
    save(report["results"])
    if report.get("error") or report.get("final_task_list_error"):
        error = report.get("error") or "末尾任务清单独立复查失败：" + report["final_task_list_error"]
        print("[[SUMMARY]] 审查失败：" + redact(error), flush=True)
        return 1
    print("[[SUMMARY]] 完整任务中心审查 %s 项；实际失败或未确认 %s 项；详细证据已保存" %
          (sum(row.get("included_in_task_total", True) for row in report["results"]), failures), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
