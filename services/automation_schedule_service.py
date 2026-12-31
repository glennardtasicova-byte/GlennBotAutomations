"""
Native n8n Schedule Trigger (`n8n-nodes-base.scheduleTrigger` / `n8n-nodes-base.cron`)
parser and APScheduler reconciliation service for GlennBot Automations Modal.

All scheduled automation jobs use the dedicated prefix `auto_sched_wf::` so they
never collide with social post scheduling jobs, and invoke the top-level picklable
function `run_scheduled_automation_workflow_job` for full SQLAlchemyJobStore
compatibility.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import pytz

logger = logging.getLogger(__name__)

SCHEDULE_JOB_ID_PREFIX = "auto_sched_wf::"
DEFAULT_SCHEDULE_TIMEZONE = "Asia/Manila"

_WEEKDAY_MAP = {
    "0": "sun",
    "7": "sun",
    "sun": "sun",
    "sunday": "sun",
    "1": "mon",
    "mon": "mon",
    "monday": "mon",
    "2": "tue",
    "tue": "tue",
    "tuesday": "tue",
    "3": "wed",
    "wed": "wed",
    "wednesday": "wed",
    "4": "thu",
    "thu": "thu",
    "thursday": "thu",
    "5": "fri",
    "fri": "fri",
    "friday": "fri",
    "6": "sat",
    "sat": "sat",
    "saturday": "sat",
}


def _safe_int(val: Any, default: int, min_val: int, max_val: int) -> int:
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, parsed))


def _resolve_timezone_name(tz_raw: Any) -> str:
    candidate = str(tz_raw or "").strip()
    if candidate:
        try:
            pytz.timezone(candidate)
            return candidate
        except Exception:
            pass
    return DEFAULT_SCHEDULE_TIMEZONE


def _format_hour_minute_12h(hour: int, minute: int) -> str:
    suffix = "AM" if hour < 12 else "PM"
    hr12 = hour % 12
    if hr12 == 0:
        hr12 = 12
    return f"{hr12:02d}:{minute:02d} {suffix}"


def _parse_cron_expression(expr: str, tz_name: str, node_name: str) -> Optional[Dict[str, Any]]:
    parts = [p for p in re.split(r"\s+", str(expr or "").strip()) if p]
    if len(parts) == 6:
        # 6-field cron (with leading seconds) -> drop seconds to 5-field cron
        parts = parts[1:]
    if len(parts) != 5:
        return None
    minute_f, hour_f, day_f, month_f, dow_f = parts
    return {
        "mode": "cron_expr",
        "minute": minute_f,
        "hour": hour_f,
        "day": day_f,
        "month": month_f,
        "day_of_week": dow_f,
        "timezone": tz_name,
        "node_name": node_name,
        "label": f"Cron ({' '.join(parts)}) [{tz_name}]",
    }


def _normalize_weekday_list(raw_days: Any) -> Optional[str]:
    if raw_days is None:
        return None
    items = raw_days if isinstance(raw_days, list) else [raw_days]
    mapped: List[str] = []
    for item in items:
        key = str(item).strip().lower()
        if key in _WEEKDAY_MAP and _WEEKDAY_MAP[key] not in mapped:
            mapped.append(_WEEKDAY_MAP[key])
    return ",".join(mapped) if mapped else None


def extract_schedule_triggers_from_workflow(workflow_json: Any) -> List[Dict[str, Any]]:
    """
    Pure parser: extracts normalized schedule trigger definitions from an n8n workflow JSON.
    Supports:
      - `n8n-nodes-base.scheduleTrigger` (v1 / v1.1 / v1.2 `rule.interval` list)
      - `n8n-nodes-base.cron` (legacy `triggerTimes.item` list)
    Disabled nodes are ignored.
    """
    if not isinstance(workflow_json, dict):
        return []
    nodes = workflow_json.get("nodes")
    if not isinstance(nodes, list):
        return []

    wf_settings = workflow_json.get("settings") if isinstance(workflow_json.get("settings"), dict) else {}
    wf_tz = _resolve_timezone_name(wf_settings.get("timezone"))
    specs: List[Dict[str, Any]] = []

    for node in nodes:
        if not isinstance(node, dict) or node.get("disabled") is True:
            continue
        ntype = str(node.get("type") or "").strip().lower()
        if "scheduletrigger" not in ntype and not ntype.endswith(".cron"):
            continue
        node_name = str(node.get("name") or "Schedule Trigger").strip()
        params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
        tz_name = _resolve_timezone_name(params.get("timezone") or wf_tz)

        # 1. Modern n8n Schedule Trigger: parameters.rule.interval = [ {...} ]
        rule_obj = params.get("rule") if isinstance(params.get("rule"), dict) else {}
        intervals = rule_obj.get("interval") if isinstance(rule_obj.get("interval"), list) else []
        for item in intervals:
            if not isinstance(item, dict):
                continue
            field = str(item.get("field") or "days").strip().lower()
            if field == "cronexpression":
                expr = str(item.get("expression") or "").strip()
                parsed = _parse_cron_expression(expr, tz_name, node_name)
                if parsed:
                    specs.append(parsed)
            elif field == "days":
                hour = _safe_int(item.get("triggerAtHour"), 3, 0, 23)
                minute = _safe_int(item.get("triggerAtMinute"), 0, 0, 59)
                days_interval = _safe_int(item.get("daysInterval"), 1, 1, 31)
                day_field = "*" if days_interval == 1 else f"*/{days_interval}"
                specs.append({
                    "mode": "cron",
                    "hour": hour,
                    "minute": minute,
                    "day": day_field,
                    "day_of_week": None,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": (
                        f"Daily at {_format_hour_minute_12h(hour, minute)} ({tz_name})"
                        if days_interval == 1
                        else f"Every {days_interval} days at {_format_hour_minute_12h(hour, minute)} ({tz_name})"
                    ),
                })
            elif field == "weeks":
                hour = _safe_int(item.get("triggerAtHour"), 3, 0, 23)
                minute = _safe_int(item.get("triggerAtMinute"), 0, 0, 59)
                dow = _normalize_weekday_list(item.get("triggerAtDay")) or "mon"
                specs.append({
                    "mode": "cron",
                    "hour": hour,
                    "minute": minute,
                    "day": "*",
                    "day_of_week": dow,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Weekly ({dow}) at {_format_hour_minute_12h(hour, minute)} ({tz_name})",
                })
            elif field == "hours":
                hours_interval = _safe_int(item.get("hoursInterval"), 1, 1, 24)
                minute = _safe_int(item.get("triggerAtMinute"), 0, 0, 59)
                specs.append({
                    "mode": "cron",
                    "hour": "*" if hours_interval == 1 else f"*/{hours_interval}",
                    "minute": minute,
                    "day": "*",
                    "day_of_week": None,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Every {hours_interval} hour(s) at :{minute:02d} ({tz_name})",
                })
            elif field == "minutes":
                mins_interval = _safe_int(item.get("minutesInterval"), 15, 1, 1440)
                specs.append({
                    "mode": "interval",
                    "minutes": mins_interval,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Every {mins_interval} minute(s) ({tz_name})",
                })

        # 2. Legacy n8n Cron node: parameters.triggerTimes.item = [ {...} ]
        trigger_times = params.get("triggerTimes") if isinstance(params.get("triggerTimes"), dict) else {}
        tt_items = trigger_times.get("item") if isinstance(trigger_times.get("item"), list) else []
        for item in tt_items:
            if not isinstance(item, dict):
                continue
            mode = str(item.get("mode") or "everyDay").strip().lower()
            if mode == "custom":
                parsed = _parse_cron_expression(str(item.get("cronExpression") or ""), tz_name, node_name)
                if parsed:
                    specs.append(parsed)
            elif mode == "everyhour":
                minute = _safe_int(item.get("minute"), 0, 0, 59)
                specs.append({
                    "mode": "cron",
                    "hour": "*",
                    "minute": minute,
                    "day": "*",
                    "day_of_week": None,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Every hour at :{minute:02d} ({tz_name})",
                })
            elif mode == "everyminute":
                specs.append({
                    "mode": "interval",
                    "minutes": 1,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Every 1 minute ({tz_name})",
                })
            else:
                hour = _safe_int(item.get("hour"), 3, 0, 23)
                minute = _safe_int(item.get("minute"), 0, 0, 59)
                dow = _normalize_weekday_list(item.get("weekday")) if mode == "everyweek" else None
                specs.append({
                    "mode": "cron",
                    "hour": hour,
                    "minute": minute,
                    "day": "*",
                    "day_of_week": dow,
                    "timezone": tz_name,
                    "node_name": node_name,
                    "label": f"Daily at {_format_hour_minute_12h(hour, minute)} ({tz_name})",
                })

    return specs


def build_apscheduler_trigger_for_spec(spec: Dict[str, Any]) -> Any:
    """Converts a normalized schedule spec into an APScheduler CronTrigger or IntervalTrigger."""
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    tz = pytz.timezone(_resolve_timezone_name(spec.get("timezone")))
    mode = str(spec.get("mode") or "cron")
    if mode == "interval":
        return IntervalTrigger(minutes=max(1, int(spec.get("minutes") or 15)), timezone=tz)
    if mode == "cron_expr":
        return CronTrigger(
            minute=str(spec.get("minute", "0")),
            hour=str(spec.get("hour", "3")),
            day=str(spec.get("day", "*")),
            month=str(spec.get("month", "*")),
            day_of_week=str(spec.get("day_of_week", "*")),
            timezone=tz,
        )
    cron_kwargs: Dict[str, Any] = {
        "hour": spec.get("hour", 3),
        "minute": spec.get("minute", 0),
        "day": spec.get("day", "*"),
        "timezone": tz,
    }
    if spec.get("day_of_week"):
        cron_kwargs["day_of_week"] = spec["day_of_week"]
    return CronTrigger(**cron_kwargs)


def retain_execution_history_per_workflow(
    history: List[Dict[str, Any]],
    max_per_workflow: int = 15,
    max_total: int = 160,
) -> List[Dict[str, Any]]:
    """
    Pure per-workflow execution history retention filter.
    Guarantees each distinct workflow retains up to `max_per_workflow` recent runs
    so high-frequency workflows (e.g., Excel 2-way sync, comments, DMs) can never
    evict low-frequency scheduled runs (e.g., Daily 3AM PostgreSQL Backup Sync),
    while keeping total payload bounded by `max_total`.
    Preserves reverse-chronological order.
    """
    if not isinstance(history, list) or not history:
        return []
    per_wf_cap = max(1, int(max_per_workflow or 15))
    total_cap = max(per_wf_cap, int(max_total or 160))

    per_wf_counts: Dict[str, int] = {}
    seen_exec_ids = set()
    retained: List[Dict[str, Any]] = []

    for item in history:
        if not isinstance(item, dict):
            continue
        eid = str(item.get("execution_id") or "").strip()
        if eid:
            if eid in seen_exec_ids:
                continue
            seen_exec_ids.add(eid)
        wf_key = (
            str(item.get("canonical_slot") or "").strip().lower()
            or str(item.get("workflow_id") or "").strip().lower()
            or str(item.get("workflow_name") or "").strip().lower()
            or "__unknown_workflow__"
        )
        cur_cnt = per_wf_counts.get(wf_key, 0)
        if cur_cnt >= per_wf_cap:
            continue
        per_wf_counts[wf_key] = cur_cnt + 1
        retained.append(item)
        if len(retained) >= total_cap:
            break

    return retained


def get_scheduled_automation_jobs_status(scheduler: Any) -> Dict[str, Dict[str, Any]]:
    """
    Inspects all live `auto_sched_wf::*` jobs registered on APScheduler and returns
    a lookup map keyed by `workflow_id` with armed state and next run time in Asia/Manila.
    """
    status_by_wf: Dict[str, Dict[str, Any]] = {}
    if scheduler is None:
        return status_by_wf
    manila_tz = pytz.timezone(DEFAULT_SCHEDULE_TIMEZONE)
    try:
        jobs = scheduler.get_jobs() or []
    except Exception as exc:
        logger.warning("Failed reading APScheduler jobs for status: %s", exc)
        return status_by_wf

    for job in jobs:
        jid = str(getattr(job, "id", "") or "")
        if not jid.startswith(SCHEDULE_JOB_ID_PREFIX):
            continue
        rest = jid[len(SCHEDULE_JOB_ID_PREFIX):]
        wf_id = rest.rsplit("::", 1)[0] if "::" in rest else rest
        if not wf_id:
            continue
        next_dt = getattr(job, "next_run_time", None)
        next_iso = ""
        next_manila = ""
        if isinstance(next_dt, datetime):
            try:
                dt_m = next_dt.astimezone(manila_tz) if next_dt.tzinfo else manila_tz.localize(next_dt)
                next_iso = dt_m.isoformat()
                next_manila = dt_m.strftime("%b %d, %I:%M %p GMT+8")
            except Exception:
                next_iso = next_dt.isoformat()
                next_manila = str(next_dt)
        entry = status_by_wf.get(wf_id)
        if entry is None:
            status_by_wf[wf_id] = {
                "armed": True,
                "job_ids": [jid],
                "next_run_iso": next_iso,
                "next_run_manila": next_manila,
            }
        else:
            entry["job_ids"].append(jid)
            if next_iso and (not entry["next_run_iso"] or next_iso < entry["next_run_iso"]):
                entry["next_run_iso"] = next_iso
                entry["next_run_manila"] = next_manila
    return status_by_wf


def run_scheduled_automation_workflow_job(workflow_id: str, trigger_label: str = "") -> Dict[str, Any]:
    """
    Top-level picklable APScheduler callback invoked when a scheduled Automations Modal
    workflow fires. Re-verifies the workflow still exists and is ACTIVE before running.
    """
    from routers.automations_routes import (
        AUTOMATIONS_CANVAS_STATE,
        _execute_n8n_workflow_json_natively,
        _load_automations_canvas_state,
        _schedule_debounced_automations_canvas_save,
    )

    clean_id = str(workflow_id or "").strip()
    if not clean_id:
        print("[⏰ SCHEDULED AUTOMATION SKIP] Empty workflow_id passed to scheduled job.")
        return {"status": "skipped", "reason": "empty_workflow_id"}

    try:
        _load_automations_canvas_state(force_cloud=False)
        workflows = list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        wf_rec = next((w for w in workflows if isinstance(w, dict) and str(w.get("id") or "") == clean_id), None)
        if not wf_rec:
            print(f"[⏰ SCHEDULED AUTOMATION SKIP] Workflow '{clean_id}' no longer exists.")
            return {"status": "skipped", "reason": "workflow_deleted", "workflow_id": clean_id}
        if not bool(wf_rec.get("active", False)):
            print(f"[⏰ SCHEDULED AUTOMATION SKIP] Workflow '{wf_rec.get('name') or clean_id}' is PAUSED.")
            return {"status": "skipped", "reason": "workflow_paused", "workflow_id": clean_id}

        wf_json = wf_rec.get("workflow_json")
        if not isinstance(wf_json, dict) or not isinstance(wf_json.get("nodes"), list):
            print(f"[⏰ SCHEDULED AUTOMATION SKIP] Workflow '{clean_id}' has invalid JSON.")
            return {"status": "skipped", "reason": "invalid_workflow_json", "workflow_id": clean_id}

        manila_now = datetime.now(pytz.timezone(DEFAULT_SCHEDULE_TIMEZONE))
        payload = {
            "trigger_source": "apscheduler_schedule_trigger",
            "workflow_id": clean_id,
            "workflow_name": str(wf_rec.get("name") or wf_json.get("name") or "Scheduled Workflow"),
            "schedule_label": trigger_label or "Scheduled Run",
            "scheduled_at_manila": manila_now.strftime("%Y-%m-%d %I:%M:%S %p"),
            "scheduled_at_iso": manila_now.isoformat(),
        }
        print(f"[⏰ SCHEDULED AUTOMATION] Firing '{payload['workflow_name']}' ({payload['schedule_label']}) at {payload['scheduled_at_manila']}...")
        result = _execute_n8n_workflow_json_natively(
            wf_json,
            "schedule.triggered",
            payload,
            is_test_run=False,
            workflow_id=clean_id,
        )
        _schedule_debounced_automations_canvas_save()
        print(f"[⏰ SCHEDULED AUTOMATION DONE] '{payload['workflow_name']}' -> status={result.get('status')} ({result.get('duration_ms', 0)}ms)")
        return result
    except Exception as exc:
        print(f"[❌ SCHEDULED AUTOMATION ERROR] Workflow '{clean_id}' failed: {exc}")
        logger.exception("Scheduled automation workflow '%s' raised an exception", clean_id)
        return {"status": "error", "reason": str(exc), "workflow_id": clean_id}


def sync_scheduled_automation_workflows(
    workflows: List[Dict[str, Any]],
    scheduler: Any,
    job_func: Callable[..., Any] = run_scheduled_automation_workflow_job,
) -> Dict[str, Any]:
    """
    Reconciles all `auto_sched_wf::*` jobs on APScheduler against the current
    Automations Modal workflows list:
      - Active workflows with `scheduleTrigger`/`cron` nodes are registered/updated.
      - Paused or deleted workflows have their scheduled jobs removed immediately.
    """
    if scheduler is None:
        return {"status": "skipped", "reason": "no_scheduler", "registered": [], "removed": []}

    desired_jobs: Dict[str, Dict[str, Any]] = {}
    for wf in workflows or []:
        if not isinstance(wf, dict):
            continue
        wf_id = str(wf.get("id") or "").strip()
        if not wf_id or not bool(wf.get("active", False)):
            continue
        specs = extract_schedule_triggers_from_workflow(wf.get("workflow_json"))
        for idx, spec in enumerate(specs):
            job_id = f"{SCHEDULE_JOB_ID_PREFIX}{wf_id}::{idx}"
            desired_jobs[job_id] = {
                "workflow_id": wf_id,
                "workflow_name": str(wf.get("name") or "Scheduled Workflow"),
                "spec": spec,
            }

    existing_sched_ids: List[str] = []
    try:
        for job in scheduler.get_jobs() or []:
            jid = str(getattr(job, "id", "") or "")
            if jid.startswith(SCHEDULE_JOB_ID_PREFIX):
                existing_sched_ids.append(jid)
    except Exception as exc:
        logger.warning("Failed listing APScheduler jobs during schedule sync: %s", exc)

    removed: List[str] = []
    for jid in existing_sched_ids:
        if jid not in desired_jobs:
            try:
                scheduler.remove_job(jid)
                removed.append(jid)
            except Exception:
                pass

    registered: List[Dict[str, Any]] = []
    for jid, meta in desired_jobs.items():
        try:
            trigger = build_apscheduler_trigger_for_spec(meta["spec"])
            job_obj = scheduler.add_job(
                job_func,
                trigger=trigger,
                id=jid,
                args=[meta["workflow_id"], meta["spec"]["label"]],
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            next_run = getattr(job_obj, "next_run_time", None)
            registered.append({
                "job_id": jid,
                "workflow_id": meta["workflow_id"],
                "workflow_name": meta["workflow_name"],
                "schedule": meta["spec"]["label"],
                "next_run_time": next_run.isoformat() if isinstance(next_run, datetime) else "",
            })
        except Exception as exc:
            logger.warning("Failed scheduling workflow '%s' (%s): %s", meta["workflow_name"], jid, exc)

    if registered or removed:
        print(f"[⏰ SCHEDULED AUTOMATIONS SYNC] Active scheduled jobs: {len(registered)} | Removed: {len(removed)}")
    return {
        "status": "success",
        "registered": registered,
        "removed": removed,
    }
