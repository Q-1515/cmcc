"""Run the sign-in page as one API module without replaying its subactivities."""

import re

from .activities import ActivityError, _task_done, complete_task_center, exchange, sign, task_rewards
from .execution import (ModuleSummary, TASK_PROGRESS_RE, completed_delta, format_task_summary,
                        progress, summary_task_totals)
from .extra_activities import holiday_seckill
from .protocol import ProtocolError
from .week7_checkin import _progress_summary, _seven_tasks


def run_sign_page(client, dry_run=False, *, app_token=None, phone=None, profile=None,
                  claim=True, force=False, partner_callbacks=None):
    results, failures = [], []
    completed = total = added = manual = excluded = 0
    unknown_inventories = set()

    def additions(detail):
        return getattr(detail, "added_count", sum(int(value) for value in
                       re.findall(r"本次完成\s*\+(\d+)", str(detail))))

    def execute(label, action, *, count_tasks=True):
        nonlocal completed, total, added, manual, excluded
        try:
            detail = action()
            done, count = summary_task_totals(detail)
            if count_tasks:
                completed += done
                total += count
                added += additions(detail)
                manual += getattr(detail, "manual_count", 0)
                excluded += getattr(detail, "excluded_count", 0)
            failed = getattr(detail, "failed_count", 0)
            if failed:
                failures.append((label, failed))
            if count or failed or str(detail):
                progress(client, "[页面%s] %s：%s" % (
                    "未完成" if failed else "完成", label, format_task_summary(detail)))
            results.append(detail)
            return detail
        except (ActivityError, ProtocolError) as error:
            failures.append((label, 1))
            if label == "每日签到及累计奖励":
                total += 1
            elif label in ("AI豆任务", "七日签到目标"):
                unknown_inventories.add(label)
            progress(client, "[页面失败] %s：%s" % (label, error))
        except Exception as error:
            failures.append((label, 1))
            if label == "每日签到及累计奖励":
                total += 1
            elif label in ("AI豆任务", "七日签到目标"):
                unknown_inventories.add(label)
            progress(client, "[页面失败] %s：响应或执行异常（%s）" % (label, type(error).__name__))

    sign_result = execute("每日签到及累计奖励", lambda: sign(client, dry_run, claim, force=force))
    task_result = execute("AI豆任务", lambda: complete_task_center(
        client, app_token=app_token, phone=phone, profile=profile,
        dry_run=dry_run, partner_callbacks=partner_callbacks))
    execute("AI豆兑换", lambda: exchange(client, dry_run))

    def weekly():
        raw_tasks = _seven_tasks(client)
        tasks = [row for row in raw_tasks if row["lack"] == 0]
        detail = _progress_summary(tasks)
        return ModuleSummary("七日签到：" + detail if detail else "",
                             task_count=len(tasks), completed_count=len(tasks),
                             excluded_count=len(raw_tasks) - len(tasks))

    execute("七日签到目标", weekly)
    execute("本场秒杀", lambda: holiday_seckill(client, dry_run))
    # Exchange or a draw can complete another row on the same page. Only
    # claim eligible rewards and reread here; never replay its business.
    # A failed initial read still gets this final, independent API query.
    callbacks = (profile.get("partner_callbacks", {}) if partner_callbacks is None
                 and isinstance(profile, dict) else partner_callbacks)
    final_tasks = execute("末尾任务领奖与复查", lambda: task_rewards(
        client, dry_run=dry_run, partner_callbacks=callbacks), count_tasks=False)
    if final_tasks is not None:
        old_done, old_total = summary_task_totals(task_result)
        new_done, new_total = summary_task_totals(final_tasks)
        completed += new_done - old_done
        total += new_total - old_total
        excluded += getattr(final_tasks, "excluded_count", 0) - getattr(task_result, "excluded_count", 0)
        unknown_inventories.discard("AI豆任务")
        initial_results = [row for row in getattr(task_result, "internal_tasks", ())
                           if not row.get("excluded_captcha")]
        after_rows = [{"taskId": row.get("task_id"), "status": row.get("status_after")}
                      for row in getattr(final_tasks, "internal_tasks", ())]
        old_added = additions(task_result)
        if initial_results and all(str(row.get("status_before")) in ("0", "1", "2")
                                   for row in initial_results):
            before_rows = [{"taskId": row.get("task_id"), "status": row.get("status_before")}
                           for row in initial_results]
            # Recompute against the original identities: a completion that
            # became unverified in the last read cannot remain a new task.
            center_added = completed_delta(before_rows, after_rows, _task_done)
        else:
            before_rows = [{"taskId": row.get("task_id"), "status": row.get("status_after")}
                           for row in initial_results]
            late_added = completed_delta(before_rows, after_rows, _task_done,
                                        visible=lambda row: str(row.get("status")) in ("0", "1", "2"))
            center_added = min(new_done, min(old_added, new_done) + late_added)
        added += center_added - old_added
    # Rewards are reported separately from task completion. Subactivity detail
    # remains in the log, while the card contains exactly one task denominator.
    reward_count = sum(int(value) for detail in results
                       for value in re.findall(r"(?:奖励|奖品) \+(\d+) 项", str(detail)))
    beans = sum(float(value) for detail in results
                for value in re.findall(r"AI ?豆 \+(\d+(?:\.\d+)?)", str(detail)))
    vouchers = sum(int(value) for detail in results
                   for value in re.findall(r"话费券兑换 (\d+) 张", str(detail)))
    added = min(added, completed)
    sign_detail = (TASK_PROGRESS_RE.sub("", str(sign_result).split("；", 1)[0]).strip()
                   if sign_result is not None else "")
    parts = ["签到有礼：" + (sign_detail or "API执行结束"), "本次完成 +%s" % added]
    if reward_count:
        parts.append("奖励 +%s 项" % reward_count)
    if beans:
        parts.append("AI 豆 +%g" % beans)
    if vouchers:
        parts.append("话费券兑换 %s 张" % vouchers)
    if failures:
        parts.append("未完成 %s 项（%s）" % (
            sum(count for _, count in failures), "、".join(label for label, _ in failures)))
    if unknown_inventories:
        parts.append("另有 %s 项任务清单待核实" % len(unknown_inventories))
    parts.append("任务 %s/%s" % (completed, total))
    return ModuleSummary("；".join(parts), task_count=total, completed_count=completed,
                         added_count=added,
                         failed_count=sum(count for _, count in failures),
                         manual_count=manual, excluded_count=excluded,
                         unknown_inventory_count=len(unknown_inventories))
