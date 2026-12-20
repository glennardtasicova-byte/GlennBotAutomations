import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from core.config import HTTP_SESSION
from routers.settings_rbac_routes import _get_authenticated_dashboard_session

router = APIRouter()

_VAPI_CALL_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,80}$")
_VAPI_ASSISTANT_CACHE: Dict[str, Any] = {
    "assistant_id": "",
    "fetched_at": 0.0,
    "data": None,
}
_VAPI_ASSISTANT_CACHE_TTL_SEC = 120.0


def _get_vapi_env_config() -> Dict[str, str]:
    """Read VAPI credentials strictly from environment variables (never hardcoded)."""
    base_url = str(os.getenv("VAPI_BASE_URL") or "https://api.vapi.ai").strip().rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        base_url = "https://api.vapi.ai"
    return {
        "base_url": base_url,
        "private_key": str(os.getenv("VAPI_PRIVATE_KEY") or "").strip(),
        "public_key": str(os.getenv("VAPI_PUBLIC_KEY") or "").strip(),
        "assistant_id": str(os.getenv("VAPI_ASSISTANT_ID") or "").strip(),
    }


def _is_valid_vapi_call_id(call_id: str) -> bool:
    return bool(call_id and _VAPI_CALL_ID_RE.match(str(call_id).strip()))


def _sanitize_recording_url(url: Any) -> str:
    """Only allow safe https:// recording URLs (blocks javascript:, http://, data:, etc.)."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        return ""
    try:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            return ""
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return ""
        return raw
    except Exception:
        return ""


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw)
    except Exception:
        return None


def _compute_duration_seconds(
    started_at: Any,
    ended_at: Any,
    raw_duration: Any = None,
) -> Optional[int]:
    if raw_duration is not None and raw_duration != "":
        try:
            val = float(raw_duration)
            if val >= 0:
                return int(round(val))
        except Exception:
            pass
    dt_start = _parse_iso_datetime(started_at)
    dt_end = _parse_iso_datetime(ended_at)
    if dt_start and dt_end:
        delta = (dt_end - dt_start).total_seconds()
        if delta >= 0:
            return int(round(delta))
    return None


def _extract_safe_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        if num < 0:
            return 0.0
        return round(num, 6)
    except Exception:
        return None


def _normalize_vapi_messages(raw_call: Dict[str, Any]) -> List[Dict[str, Any]]:
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    raw_messages = artifact.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raw_messages = raw_call.get("messages")

    normalized: List[Dict[str, Any]] = []
    if isinstance(raw_messages, list):
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role in ("system", "tool_calls", "tool_call_result", "tool"):
                continue
            text = str(item.get("message") or item.get("content") or "").strip()
            if not text:
                continue
            speaker = "assistant" if role in ("assistant", "bot", "ai") else "user"
            normalized.append({
                "role": speaker,
                "message": text,
                "seconds_from_start": _extract_safe_float(item.get("secondsFromStart")),
                "time": item.get("time"),
            })

    if not normalized:
        transcript = str(artifact.get("transcript") or raw_call.get("transcript") or "").strip()
        if transcript:
            for line in transcript.splitlines():
                clean_line = line.strip()
                if not clean_line:
                    continue
                lower = clean_line.lower()
                if lower.startswith("ai:") or lower.startswith("assistant:") or lower.startswith("bot:"):
                    normalized.append({
                        "role": "assistant",
                        "message": clean_line.split(":", 1)[1].strip(),
                        "seconds_from_start": None,
                        "time": None,
                    })
                elif lower.startswith("user:") or lower.startswith("caller:") or lower.startswith("customer:"):
                    normalized.append({
                        "role": "user",
                        "message": clean_line.split(":", 1)[1].strip(),
                        "seconds_from_start": None,
                        "time": None,
                    })
                else:
                    normalized.append({
                        "role": "transcript",
                        "message": clean_line,
                        "seconds_from_start": None,
                        "time": None,
                    })
    return normalized


def _normalize_vapi_call_summary(raw_call: Dict[str, Any]) -> Dict[str, Any]:
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    analysis = raw_call.get("analysis") if isinstance(raw_call.get("analysis"), dict) else {}
    customer = raw_call.get("customer") if isinstance(raw_call.get("customer"), dict) else {}
    assistant_obj = raw_call.get("assistant") if isinstance(raw_call.get("assistant"), dict) else {}

    started_at = str(raw_call.get("startedAt") or raw_call.get("createdAt") or "").strip()
    ended_at = str(raw_call.get("endedAt") or "").strip()
    created_at = str(raw_call.get("createdAt") or started_at).strip()
    duration_seconds = _compute_duration_seconds(
        started_at,
        ended_at,
        raw_call.get("durationSeconds") if "durationSeconds" in raw_call else raw_call.get("duration"),
    )

    recording_url = _sanitize_recording_url(
        artifact.get("recordingUrl") or raw_call.get("recordingUrl")
    )
    stereo_recording_url = _sanitize_recording_url(
        artifact.get("stereoRecordingUrl") or raw_call.get("stereoRecordingUrl")
    )

    transcript_text = str(artifact.get("transcript") or raw_call.get("transcript") or "").strip()
    summary_text = str(analysis.get("summary") or raw_call.get("summary") or "").strip()
    preview_source = summary_text or transcript_text
    transcript_preview = (preview_source[:180] + "...") if len(preview_source) > 180 else preview_source

    status = str(raw_call.get("status") or "unknown").strip().lower()
    ended_reason = str(raw_call.get("endedReason") or "").strip()
    call_type = str(raw_call.get("type") or "webCall").strip()

    return {
        "id": str(raw_call.get("id") or "").strip(),
        "type": call_type,
        "status": status,
        "ended_reason": ended_reason,
        "started_at": started_at,
        "ended_at": ended_at,
        "created_at": created_at,
        "duration_seconds": duration_seconds,
        "cost": _extract_safe_float(raw_call.get("cost")),
        "assistant_id": str(raw_call.get("assistantId") or assistant_obj.get("id") or "").strip(),
        "assistant_name": str(assistant_obj.get("name") or "").strip(),
        "customer_number": str(customer.get("number") or "").strip(),
        "customer_name": str(customer.get("name") or "").strip(),
        "summary": summary_text,
        "transcript_preview": transcript_preview,
        "has_recording": bool(recording_url or stereo_recording_url),
        "recording_url": recording_url,
        "stereo_recording_url": stereo_recording_url,
    }


def _normalize_vapi_call_detail(raw_call: Dict[str, Any]) -> Dict[str, Any]:
    base = _normalize_vapi_call_summary(raw_call)
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    analysis = raw_call.get("analysis") if isinstance(raw_call.get("analysis"), dict) else {}
    cost_breakdown = raw_call.get("costBreakdown") if isinstance(raw_call.get("costBreakdown"), dict) else {}

    safe_cost_breakdown: Dict[str, float] = {}
    for key in ("transport", "stt", "llm", "tts", "vapi", "total"):
        val = _extract_safe_float(cost_breakdown.get(key))
        if val is not None:
            safe_cost_breakdown[key] = val

    base.update({
        "transcript": str(artifact.get("transcript") or raw_call.get("transcript") or "").strip(),
        "messages": _normalize_vapi_messages(raw_call),
        "cost_breakdown": safe_cost_breakdown,
        "success_evaluation": str(analysis.get("successEvaluation") or "").strip(),
        "structured_data": analysis.get("structuredData") if isinstance(analysis.get("structuredData"), dict) else None,
    })
    return base


def _filter_vapi_calls(
    calls: List[Dict[str, Any]],
    status_filter: str = "all",
    search_query: str = "",
) -> List[Dict[str, Any]]:
    st = str(status_filter or "all").strip().lower()
    q = str(search_query or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for call in calls:
        call_status = str(call.get("status") or "").strip().lower()
        ended_reason = str(call.get("ended_reason") or "").strip().lower()
        is_failed = (
            "error" in ended_reason
            or "failed" in ended_reason
            or "fault" in ended_reason
            or call_status == "failed"
        )
        if st and st != "all":
            if st == "failed":
                if not is_failed:
                    continue
            elif st == "in-progress":
                if call_status not in ("in-progress", "ringing", "queued", "forwarding"):
                    continue
            elif call_status != st:
                continue
        if q:
            haystack = " ".join([
                str(call.get("id") or ""),
                str(call.get("type") or ""),
                str(call.get("status") or ""),
                str(call.get("ended_reason") or ""),
                str(call.get("customer_number") or ""),
                str(call.get("customer_name") or ""),
                str(call.get("assistant_name") or ""),
                str(call.get("summary") or ""),
                str(call.get("transcript_preview") or ""),
            ]).lower()
            if q not in haystack:
                continue
        out.append(call)
    return out


def _compute_vapi_summary_metrics(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    total_calls = len(calls)
    completed = 0
    in_progress = 0
    failed = 0
    durations: List[int] = []
    total_cost = 0.0

    for c in calls:
        st = str(c.get("status") or "").lower()
        er = str(c.get("ended_reason") or "").lower()
        is_fail = "error" in er or "failed" in er or "fault" in er or st == "failed"
        if is_fail:
            failed += 1
        elif st in ("in-progress", "ringing", "queued", "forwarding"):
            in_progress += 1
        elif st == "ended":
            completed += 1
        dur = c.get("duration_seconds")
        if isinstance(dur, (int, float)) and dur >= 0:
            durations.append(int(dur))
        cost = c.get("cost")
        if isinstance(cost, (int, float)) and cost >= 0:
            total_cost += float(cost)

    total_duration = sum(durations)
    avg_duration = int(round(total_duration / len(durations))) if durations else 0
    return {
        "total_calls": total_calls,
        "completed_calls": completed,
        "in_progress_calls": in_progress,
        "failed_calls": failed,
        "total_duration_seconds": total_duration,
        "avg_duration_seconds": avg_duration,
        "total_cost": round(total_cost, 4),
    }


def _require_vapi_admin(request: Request) -> Optional[JSONResponse]:
    sess = _get_authenticated_dashboard_session(request)
    if not sess:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "message": "Authentication required. Calls (VAPI) is strictly reserved for the Administrator.",
            },
        )
    if not sess.get("is_admin"):
        return JSONResponse(
            status_code=403,
            content={
                "status": "error",
                "message": "Restricted Access: Calls (VAPI) is strictly reserved for the Administrator.",
            },
        )
    return None


def _fetch_vapi_assistant_summary(cfg: Dict[str, str], force_refresh: bool = False) -> Optional[Dict[str, Any]]:
    private_key = cfg.get("private_key") or ""
    assistant_id = cfg.get("assistant_id") or ""
    if not private_key or not assistant_id or not _is_valid_vapi_call_id(assistant_id):
        return None

    now = time.time()
    if (
        not force_refresh
        and _VAPI_ASSISTANT_CACHE.get("assistant_id") == assistant_id
        and _VAPI_ASSISTANT_CACHE.get("data") is not None
        and (now - float(_VAPI_ASSISTANT_CACHE.get("fetched_at") or 0.0)) < _VAPI_ASSISTANT_CACHE_TTL_SEC
    ):
        return dict(_VAPI_ASSISTANT_CACHE["data"])

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/assistant/{assistant_id}",
            headers={
                "Authorization": f"Bearer {private_key}",
                "Accept": "application/json",
            },
            timeout=10,
        )
        if not resp.ok:
            return None
        payload = resp.json()
        if not isinstance(payload, dict):
            return None
        model_obj = payload.get("model") if isinstance(payload.get("model"), dict) else {}
        voice_obj = payload.get("voice") if isinstance(payload.get("voice"), dict) else {}
        summary = {
            "id": str(payload.get("id") or assistant_id).strip(),
            "name": str(payload.get("name") or "VAPI Voice Assistant").strip(),
            "first_message": str(payload.get("firstMessage") or "").strip()[:240],
            "model_provider": str(model_obj.get("provider") or "").strip(),
            "model_name": str(model_obj.get("model") or "").strip(),
            "voice_provider": str(voice_obj.get("provider") or "").strip(),
            "voice_id": str(voice_obj.get("voiceId") or "").strip(),
        }
        _VAPI_ASSISTANT_CACHE["assistant_id"] = assistant_id
        _VAPI_ASSISTANT_CACHE["fetched_at"] = now
        _VAPI_ASSISTANT_CACHE["data"] = summary
        return dict(summary)
    except Exception:
        return None


@router.get("/api/vapi/config")
async def api_get_vapi_config(request: Request, refresh: bool = Query(default=False)):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    cfg = _get_vapi_env_config()
    has_private = bool(cfg["private_key"])
    has_public = bool(cfg["public_key"])
    has_assistant = bool(cfg["assistant_id"])

    assistant_meta = _fetch_vapi_assistant_summary(cfg, force_refresh=refresh) if (has_private and has_assistant) else None

    # SECURITY: NEVER return VAPI_PRIVATE_KEY to the browser!
    return {
        "status": "success",
        "provider": "vapi",
        "configured": {
            "has_private_key": has_private,
            "has_public_key": has_public,
            "has_assistant_id": has_assistant,
            "can_fetch_logs": has_private,
            "can_start_web_call": bool(has_public and has_assistant),
        },
        "public_key": cfg["public_key"],
        "assistant_id": cfg["assistant_id"],
        "assistant": assistant_meta,
    }


@router.get("/api/vapi/calls")
async def api_list_vapi_calls(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    status: str = Query(default="all"),
    search: str = Query(default=""),
):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    cfg = _get_vapi_env_config()
    if not cfg["private_key"]:
        return JSONResponse(
            status_code=200,
            content={
                "status": "unconfigured",
                "message": "VAPI_PRIVATE_KEY is not set in .env yet. Add VAPI credentials to your server .env and restart GlennBot.",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/call",
            params={"limit": int(limit)},
            headers={
                "Authorization": f"Bearer {cfg['private_key']}",
                "Accept": "application/json",
            },
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={
                "status": "error",
                "message": f"Unable to reach VAPI API: {type(exc).__name__}",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    if not resp.ok:
        detail_msg = ""
        try:
            err_json = resp.json()
            if isinstance(err_json, dict):
                detail_msg = str(err_json.get("message") or err_json.get("error") or "").strip()
        except Exception:
            detail_msg = ""
        return JSONResponse(
            status_code=502 if resp.status_code >= 500 else resp.status_code,
            content={
                "status": "error",
                "message": detail_msg or f"VAPI API returned HTTP {resp.status_code}. Check VAPI_PRIVATE_KEY in .env.",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    try:
        raw_payload = resp.json()
    except Exception:
        raw_payload = []

    raw_list = raw_payload if isinstance(raw_payload, list) else (
        raw_payload.get("results") if isinstance(raw_payload, dict) and isinstance(raw_payload.get("results"), list) else []
    )

    normalized_all = [
        _normalize_vapi_call_summary(item)
        for item in raw_list
        if isinstance(item, dict)
    ]
    filtered = _filter_vapi_calls(normalized_all, status_filter=status, search_query=search)
    return {
        "status": "success",
        "calls": filtered,
        "total": len(filtered),
        "total_unfiltered": len(normalized_all),
        "summary_metrics": _compute_vapi_summary_metrics(normalized_all),
    }


@router.get("/api/vapi/calls/{call_id}")
async def api_get_vapi_call_detail(call_id: str, request: Request):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    clean_id = str(call_id or "").strip()
    if not _is_valid_vapi_call_id(clean_id):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid VAPI call ID format."},
        )

    cfg = _get_vapi_env_config()
    if not cfg["private_key"]:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "VAPI_PRIVATE_KEY is not configured in .env."},
        )

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/call/{clean_id}",
            headers={
                "Authorization": f"Bearer {cfg['private_key']}",
                "Accept": "application/json",
            },
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": f"Unable to reach VAPI API: {type(exc).__name__}"},
        )

    if not resp.ok:
        return JSONResponse(
            status_code=404 if resp.status_code == 404 else (502 if resp.status_code >= 500 else resp.status_code),
            content={"status": "error", "message": f"Could not load VAPI call details (HTTP {resp.status_code})."},
        )

    try:
        raw_call = resp.json()
    except Exception:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Invalid JSON returned from VAPI API."},
        )

    if not isinstance(raw_call, dict):
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Unexpected VAPI call detail response."},
        )

    return {
        "status": "success",
        "call": _normalize_vapi_call_detail(raw_call),
    }
