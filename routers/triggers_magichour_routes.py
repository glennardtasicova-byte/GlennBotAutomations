import os
import shutil
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from core.config import HTTP_SESSION, MANILA_TZ
from services.kie_ai_service import (
    DEFAULT_KIE_KITTEN_COUPLE_PROMPT,
    KIE_BACKUP_KEYS_FILE_ID,
    KIE_KITTEN_TRIGGER_EVENT,
    KIE_KITTEN_WORKFLOW_CANONICAL_SLOT,
    KIE_KITTEN_WORKFLOW_FILENAME,
    KIE_VEO_DURATION_OPTIONS,
    KIE_VEO_MODEL_OPTIONS,
    estimate_kie_veo_plan,
    get_kie_ai_api_key,
    get_kie_api_key_pool,
    kie_create_veo_video_sync,
    kie_extend_sequence_sync,
    kie_extend_veo_video_sync,
    kie_get_account_sync,
    kie_get_task_status_sync,
    kie_wait_for_task_sync,
)

router = APIRouter()

MAGIC_HOUR_API_BASE = "https://api.magichour.ai/v1"
TRIGGERS_ADMIN_EMAIL = "glennardtasico@gmail.com"
ASMR_WORKFLOW_CANONICAL_SLOT = "glennbot_asmr_magichour_autopost"
ASMR_WORKFLOW_FILENAME = "ASMR_MagicHour_Facebook_AutoPost_Workflow.json"

DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT = (
    "Create a random, ultra-realistic, visually satisfying ASMR video lasting approximately 10 seconds.\n\n"
    "Randomly choose a unique subject, object, material, and satisfying action. Examples include cutting kinetic sand, "
    "crushing colorful crystals, slicing soft soap, pouring glossy liquid, squishing slime, breaking delicate objects, "
    "or manipulating unusual textures.\n\n"
    "**Visual Style:** Extreme macro close-up, photorealistic details, cinematic studio lighting, vibrant yet natural "
    "colors, sharp focus, and beautifully detailed textures.\n\n"
    "**ASMR Experience:** Focus on realistic, crisp, satisfying sounds synchronized perfectly with every movement. "
    "Include subtle crunching, squishing, slicing, crackling, dripping, popping, or scraping sounds depending on the "
    "selected activity.\n\n"
    "**Camera:** Static macro camera, smooth natural movements, shallow depth of field, no unnecessary camera transitions.\n\n"
    "**Timing:** Start the action immediately. Keep the entire activity engaging and satisfying from beginning to end. "
    "Finish with a visually pleasing final moment.\n\n"
    "**Audio:** Pure ASMR sound effects only. No music, no narration, no talking, and no background noise.\n\n"
    "**Restrictions:** No text, no captions, no logos, no watermarks, no people speaking, and no unnecessary scenes.\n\n"
    "Make every generation unique by randomly selecting a different ASMR concept. Vertical 9:16 format, approximately 10 seconds."
)

MAGIC_HOUR_MODEL_OPTIONS = [
    {"id": "minimax-h3", "label": "MiniMax H3 (Recommended · Free Tier · Audio)", "supports_audio": True, "free_tier": True, "default": True},
    {"id": "ltx-2.5", "label": "LTX-2.5 (Fastest · Free Tier · Audio)", "supports_audio": True, "free_tier": True, "default": False},
    {"id": "wan-2.2", "label": "Wan 2.2 (Free Tier · Motion)", "supports_audio": False, "free_tier": True, "default": False},
    {"id": "kling-3.0", "label": "Kling 3.0 (Paid Plan · Audio)", "supports_audio": True, "free_tier": False, "default": False},
    {"id": "veo-3.1", "label": "Veo 3.1 (Paid Plan · Audio)", "supports_audio": True, "free_tier": False, "default": False},
    {"id": "seedance-2.5", "label": "Seedance 2.5 (Paid Plan · Audio)", "supports_audio": True, "free_tier": False, "default": False},
    {"id": "default", "label": "Magic Hour Auto (Default)", "supports_audio": True, "free_tier": True, "default": False},
]

_TRIGGER_RUNS_LOCK = threading.RLock()
_RECENT_TRIGGER_RUNS: List[Dict[str, Any]] = []


def _get_magic_hour_api_key() -> str:
    return str(os.getenv("MAGIC_HOUR_API_KEY") or "").strip()


def _is_strict_triggers_admin(sess: Optional[Dict[str, Any]]) -> bool:
    """Strictly restricts the Triggers modal and endpoints to Admin account glennardtasico@gmail.com."""
    if not isinstance(sess, dict) or not sess.get("is_admin"):
        return False
    email_val = str(sess.get("email") or "").strip().lower()
    if email_val and email_val != TRIGGERS_ADMIN_EMAIL:
        return False
    return True


def _require_triggers_admin(request: Request) -> Optional[JSONResponse]:
    from routers.settings_rbac_routes import _get_authenticated_dashboard_session
    sess = _get_authenticated_dashboard_session(request)
    if not sess:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "message": f"Authentication required. Please sign in as Administrator ({TRIGGERS_ADMIN_EMAIL}) to access Triggers.",
            },
        )
    if not _is_strict_triggers_admin(sess):
        return JSONResponse(
            status_code=403,
            content={
                "status": "error",
                "message": f"Restricted Access: Triggers is strictly reserved for Administrator ({TRIGGERS_ADMIN_EMAIL}).",
            },
        )
    return None


def _require_v1_key_or_triggers_admin(request: Request) -> Optional[JSONResponse]:
    from routers.internal_api_routes import _verify_internal_api_key
    from routers.settings_rbac_routes import _get_authenticated_dashboard_session
    if _verify_internal_api_key(request):
        return None
    sess = _get_authenticated_dashboard_session(request)
    if _is_strict_triggers_admin(sess):
        return None
    if not sess:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Invalid or missing X-API-Key header."},
        )
    return JSONResponse(
        status_code=403,
        content={"status": "error", "message": f"Administrator ({TRIGGERS_ADMIN_EMAIL}) or Internal API Key required."},
    )


def _magic_hour_headers() -> Dict[str, str]:
    api_key = _get_magic_hour_api_key()
    if not api_key:
        raise RuntimeError(
            "MAGIC_HOUR_API_KEY is not configured in .env yet. Add MAGIC_HOUR_API_KEY=<your_key> to .env and restart GlennBot."
        )
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _extract_magic_hour_error_message(resp: Any) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            msg = data.get("message") or data.get("error") or data.get("detail")
            if isinstance(msg, dict):
                return str(msg.get("message") or msg)
            if msg:
                return str(msg)
    except Exception:
        pass
    return (getattr(resp, "text", "") or f"HTTP {getattr(resp, 'status_code', 502)}")[:320]


def magic_hour_get_account_sync() -> Dict[str, Any]:
    api_key = _get_magic_hour_api_key()
    if not api_key:
        return {
            "status": "unconfigured",
            "configured": False,
            "credits": None,
            "message": "MAGIC_HOUR_API_KEY is not set in .env yet.",
        }
    try:
        resp = HTTP_SESSION.get(
            f"{MAGIC_HOUR_API_BASE}/account",
            headers=_magic_hour_headers(),
            timeout=15,
        )
        if resp.status_code != 200:
            if resp.status_code == 404:
                return {
                    "status": "configured",
                    "configured": True,
                    "credits": None,
                    "message": "API Key active (ready)",
                }
            return {
                "status": "error",
                "configured": True,
                "credits": None,
                "http_status": resp.status_code,
                "message": _extract_magic_hour_error_message(resp),
            }
        data = resp.json() if resp.content else {}
        credits_val = (
            data.get("credits")
            if data.get("credits") is not None
            else (
                data.get("credit_balance")
                if data.get("credit_balance") is not None
                else data.get("remaining_credits")
            )
        )
        if credits_val is None and isinstance(data.get("account"), dict):
            credits_val = data["account"].get("credits")
        return {
            "status": "success",
            "configured": True,
            "credits": credits_val,
            "account": data,
        }
    except Exception as exc:
        return {
            "status": "error",
            "configured": True,
            "credits": None,
            "message": str(exc),
        }


def _magic_hour_create_single_clip_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    prompt_val = str(
        body.get("prompt")
        or (body.get("style") or {}).get("prompt")
        or DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT
    ).strip()
    if not prompt_val:
        return {"status": "error", "message": "Missing 'prompt' for Magic Hour text-to-video."}
    try:
        end_seconds = float(body.get("end_seconds") or body.get("duration_seconds") or 10.0)
    except Exception:
        end_seconds = 10.0
    end_seconds = max(3.0, min(end_seconds, 60.0))
    aspect_ratio = str(body.get("aspect_ratio") or "9:16").strip() or "9:16"
    resolution = str(body.get("resolution") or "480p").strip() or "480p"
    model_val = str(body.get("model") or "minimax-h3").strip() or "minimax-h3"
    audio_flag = bool(body.get("audio", True))
    if model_val.lower() == "wan-2.2":
        audio_flag = False
    name_val = str(body.get("name") or f"GlennBot ASMR {datetime.now(MANILA_TZ).strftime('%Y%m%d_%H%M%S')}").strip()[:120]

    payload: Dict[str, Any] = {
        "name": name_val,
        "end_seconds": end_seconds,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "audio": audio_flag,
        "style": {"prompt": prompt_val},
    }
    if model_val and model_val.lower() != "auto":
        payload["model"] = model_val

    try:
        headers = _magic_hour_headers()
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}

    try:
        resp = HTTP_SESSION.post(
            f"{MAGIC_HOUR_API_BASE}/text-to-video",
            headers=headers,
            json=payload,
            timeout=45,
        )
        resolution_fallback_from = ""
        if resp.status_code == 402 and resolution.lower() != "480p":
            err_preview = _extract_magic_hour_error_message(resp).lower()
            if "resolution" in err_preview or "subscription tier" in err_preview:
                resolution_fallback_from = resolution
                resolution = "480p"
                payload["resolution"] = "480p"
                print(
                    f"[⚠️ MAGIC HOUR FREE TIER FALLBACK] Resolution '{resolution_fallback_from}' requires paid tier — retrying with '480p'."
                )
                resp = HTTP_SESSION.post(
                    f"{MAGIC_HOUR_API_BASE}/text-to-video",
                    headers=headers,
                    json=payload,
                    timeout=45,
                )
        if resp.status_code not in (200, 201, 202):
            return {
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Magic Hour text-to-video failed ({resp.status_code}): {_extract_magic_hour_error_message(resp)}",
                "request_payload": {
                    "name": name_val,
                    "end_seconds": end_seconds,
                    "aspect_ratio": aspect_ratio,
                    "resolution": resolution,
                    "model": model_val,
                    "audio": audio_flag,
                },
            }
        data = resp.json() if resp.content else {}
        project_id = str(data.get("id") or data.get("project_id") or "").strip()
        if not project_id:
            return {
                "status": "error",
                "message": "Magic Hour API returned success without a project 'id'.",
                "raw": data,
            }
        out_obj: Dict[str, Any] = {
            "status": "success",
            "project_id": project_id,
            "id": project_id,
            "project_ids": [project_id],
            "clip_count": 1,
            "credits_charged": data.get("credits_charged"),
            "estimated_frame_cost": data.get("estimated_frame_cost"),
            "model": model_val,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "end_seconds": end_seconds,
            "audio": audio_flag,
            "raw": data,
        }
        if resolution_fallback_from:
            out_obj["resolution_fallback_from"] = resolution_fallback_from
        return out_obj
    except Exception as exc:
        return {"status": "error", "message": f"Magic Hour request exception: {exc}"}


def magic_hour_create_text_to_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    raw_prompts = body.get("clip_prompts") or body.get("prompts")
    clip_prompts: List[str] = []
    if isinstance(raw_prompts, list):
        clip_prompts = [str(p or "").strip() for p in raw_prompts if str(p or "").strip()][:4]

    if len(clip_prompts) <= 1:
        single_body = dict(body)
        if len(clip_prompts) == 1 and not str(single_body.get("prompt") or "").strip():
            single_body["prompt"] = clip_prompts[0]
        return _magic_hour_create_single_clip_sync(single_body)

    base_name = str(body.get("name") or f"GlennBot ASMR {datetime.now(MANILA_TZ).strftime('%Y%m%d_%H%M%S')}").strip()[:100]

    def _run_one(idx_prompt):
        idx, p_text = idx_prompt
        clip_body = dict(body)
        clip_body.pop("clip_prompts", None)
        clip_body.pop("prompts", None)
        clip_body["prompt"] = p_text
        clip_body["name"] = f"{base_name} [Clip {idx + 1}/{len(clip_prompts)}]"[:120]
        return idx, _magic_hour_create_single_clip_sync(clip_body)

    results_by_idx: Dict[int, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(len(clip_prompts), 4)) as pool:
        for idx, res in pool.map(_run_one, list(enumerate(clip_prompts))):
            results_by_idx[idx] = res

    ordered = [results_by_idx[i] for i in range(len(clip_prompts))]
    failed = [r for r in ordered if r.get("status") != "success"]
    if failed:
        first_err = failed[0]
        return {
            "status": "error",
            "http_status": first_err.get("http_status") or 400,
            "message": f"Batch Magic Hour render failed ({len(failed)}/{len(clip_prompts)} clips failed): {first_err.get('message')}",
            "clips": ordered,
        }

    project_ids = [str(r.get("project_id") or r.get("id") or "") for r in ordered]
    total_credits = sum(int(r.get("credits_charged") or 0) for r in ordered if r.get("credits_charged") is not None)
    return {
        "status": "success",
        "project_id": project_ids[0],
        "id": project_ids[0],
        "project_ids": project_ids,
        "clip_count": len(project_ids),
        "credits_charged": total_credits or None,
        "model": ordered[0].get("model"),
        "resolution": ordered[0].get("resolution"),
        "aspect_ratio": ordered[0].get("aspect_ratio"),
        "end_seconds": ordered[0].get("end_seconds"),
        "audio": ordered[0].get("audio"),
        "clips": ordered,
    }


def magic_hour_get_video_project_sync(project_id: str) -> Dict[str, Any]:
    clean_id = str(project_id or "").strip()
    if not clean_id:
        return {"status": "error", "message": "Missing Magic Hour 'project_id'."}
    try:
        headers = _magic_hour_headers()
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}
    try:
        resp = HTTP_SESSION.get(
            f"{MAGIC_HOUR_API_BASE}/video-projects/{clean_id}",
            headers=headers,
            timeout=30,
        )
        if resp.status_code != 200:
            return {
                "status": "error",
                "project_id": clean_id,
                "http_status": resp.status_code,
                "message": f"Magic Hour status check failed ({resp.status_code}): {_extract_magic_hour_error_message(resp)}",
            }
        data = resp.json() if resp.content else {}
        mh_status = str(data.get("status") or "rendering").strip().lower()
        downloads = data.get("downloads") if isinstance(data.get("downloads"), list) else []
        download_url = ""
        expires_at = ""
        if downloads and isinstance(downloads[0], dict):
            download_url = str(downloads[0].get("url") or "").strip()
            expires_at = str(downloads[0].get("expires_at") or "").strip()
        err_obj = data.get("error")
        err_msg = ""
        if isinstance(err_obj, dict):
            err_msg = str(err_obj.get("message") or err_obj.get("code") or "")
        elif err_obj:
            err_msg = str(err_obj)
        return {
            "status": "success",
            "project_id": clean_id,
            "id": clean_id,
            "render_status": mh_status,
            "complete": mh_status == "complete",
            "failed": mh_status in ("error", "failed", "canceled", "cancelled"),
            "download_url": download_url,
            "expires_at": expires_at,
            "downloads": downloads,
            "error_message": err_msg,
            "raw": data,
        }
    except Exception as exc:
        return {"status": "error", "project_id": clean_id, "message": f"Magic Hour status exception: {exc}"}


def _magic_hour_wait_single_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    project_id = str(body.get("project_id") or body.get("id") or "").strip()
    if not project_id:
        return {"status": "error", "message": "Missing 'project_id' for Magic Hour render wait."}
    try:
        poll_interval = max(1.0, min(float(body.get("poll_interval_seconds") or 5.0), 30.0))
    except Exception:
        poll_interval = 5.0
    try:
        max_wait = max(10.0, min(float(body.get("max_wait_seconds") or 420.0), 900.0))
    except Exception:
        max_wait = 420.0

    started = time.time()
    polls = 0
    while True:
        polls += 1
        st = magic_hour_get_video_project_sync(project_id)
        if st.get("status") != "success":
            return {**st, "polls": polls, "elapsed_seconds": round(time.time() - started, 2)}
        if st.get("complete") and st.get("download_url"):
            dl_u = str(st.get("download_url") or "")
            return {
                "status": "success",
                "project_id": project_id,
                "project_ids": [project_id],
                "render_status": "complete",
                "complete": True,
                "download_url": dl_u,
                "download_urls": [dl_u],
                "clip_count": 1,
                "use_ffmpeg": False,
                "expires_at": st.get("expires_at") or "",
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        if st.get("failed"):
            return {
                "status": "error",
                "project_id": project_id,
                "render_status": st.get("render_status") or "error",
                "complete": False,
                "message": st.get("error_message") or f"Magic Hour render ended with status '{st.get('render_status')}'.",
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        elapsed = time.time() - started
        if elapsed >= max_wait:
            return {
                "status": "error",
                "project_id": project_id,
                "render_status": st.get("render_status") or "rendering",
                "complete": False,
                "message": f"Timed out waiting for Magic Hour video render after {int(elapsed)}s (last status: {st.get('render_status')}).",
                "polls": polls,
                "elapsed_seconds": round(elapsed, 2),
            }
        time.sleep(min(poll_interval, max(0.2, max_wait - elapsed)))


def magic_hour_wait_for_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    raw_ids = body.get("project_ids")
    project_ids: List[str] = []
    if isinstance(raw_ids, list):
        project_ids = [str(pid or "").strip() for pid in raw_ids if str(pid or "").strip()][:4]

    if len(project_ids) <= 1:
        single_body = dict(body)
        if len(project_ids) == 1 and not str(single_body.get("project_id") or single_body.get("id") or "").strip():
            single_body["project_id"] = project_ids[0]
        return _magic_hour_wait_single_video_sync(single_body)

    started = time.time()

    def _wait_one(idx_pid):
        idx, pid = idx_pid
        b = dict(body)
        b.pop("project_ids", None)
        b["project_id"] = pid
        return idx, _magic_hour_wait_single_video_sync(b)

    results_by_idx: Dict[int, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(len(project_ids), 4)) as pool:
        for idx, res in pool.map(_wait_one, list(enumerate(project_ids))):
            results_by_idx[idx] = res

    ordered = [results_by_idx[i] for i in range(len(project_ids))]
    failed = [r for r in ordered if r.get("status") != "success" or not r.get("download_url")]
    if failed:
        first_err = failed[0]
        return {
            "status": "error",
            "project_ids": project_ids,
            "render_status": first_err.get("render_status") or "error",
            "complete": False,
            "message": f"Batch Magic Hour render wait failed ({len(failed)}/{len(project_ids)} clips failed): {first_err.get('message')}",
            "clips": ordered,
            "elapsed_seconds": round(time.time() - started, 2),
        }

    download_urls = [str(r.get("download_url") or "") for r in ordered]
    total_polls = sum(int(r.get("polls") or 0) for r in ordered)
    return {
        "status": "success",
        "project_id": project_ids[0],
        "project_ids": project_ids,
        "render_status": "complete",
        "complete": True,
        "download_url": download_urls[0],
        "download_urls": download_urls,
        "clip_count": len(download_urls),
        "use_ffmpeg": len(download_urls) >= 2,
        "polls": total_polls,
        "elapsed_seconds": round(time.time() - started, 2),
        "clips": ordered,
    }


@router.get("/api/v1/magichour/account")
async def api_v1_magichour_account(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    return await run_in_threadpool(magic_hour_get_account_sync)


@router.post("/api/v1/magichour/text-to-video")
async def api_v1_magichour_text_to_video(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: magic_hour_create_text_to_video_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 400))
    return res


@router.get("/api/v1/magichour/video-projects/{project_id}")
async def api_v1_magichour_get_video_project(project_id: str, request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    res = await run_in_threadpool(lambda: magic_hour_get_video_project_sync(project_id))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 400))
    return res


@router.post("/api/v1/magichour/wait-video")
async def api_v1_magichour_wait_video(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: magic_hour_wait_for_video_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=502 if res.get("render_status") else 400)
    return res


def _find_asmr_workflow_status_sync() -> Dict[str, Any]:
    from routers.automations_routes import (
        _canonical_automation_slot,
        _load_automations_canvas_state,
    )
    from routers.internal_api_routes import _load_internal_api_state
    canvas_state = _load_automations_canvas_state(force_cloud=False)
    canvas_wfs = list(canvas_state.get("workflows") or [])
    matched_canvas = None
    for wf in canvas_wfs:
        if not isinstance(wf, dict):
            continue
        evts = wf.get("events") if isinstance(wf.get("events"), dict) else {}
        if _canonical_automation_slot(wf) == ASMR_WORKFLOW_CANONICAL_SLOT or bool(evts.get("trigger.asmr_video", False)):
            matched_canvas = wf
            break
    api_state = _load_internal_api_state(force_cloud=False)
    n8n_active = False
    for nw in (api_state.get("n8n_workflows") or []):
        if not isinstance(nw, dict) or not nw.get("active", True):
            continue
        evts = nw.get("events") if isinstance(nw.get("events"), dict) else {}
        if bool(evts.get("trigger.asmr_video", False)):
            n8n_active = True
            break
    return {
        "found_in_automations": bool(matched_canvas),
        "workflow_id": str((matched_canvas or {}).get("id") or ""),
        "workflow_name": str((matched_canvas or {}).get("name") or "ASMR Video Factory — Magic Hour AI to Facebook Auto-Post"),
        "active": bool((matched_canvas or {}).get("active", False)) or n8n_active,
        "canvas_active": bool((matched_canvas or {}).get("active", False)),
        "external_n8n_active": n8n_active,
        "json_filename": ASMR_WORKFLOW_FILENAME,
    }


def _find_kie_kitten_workflow_status_sync() -> Dict[str, Any]:
    from routers.automations_routes import (
        _canonical_automation_slot,
        _load_automations_canvas_state,
    )
    from routers.internal_api_routes import _load_internal_api_state
    canvas_state = _load_automations_canvas_state(force_cloud=False)
    canvas_wfs = list(canvas_state.get("workflows") or [])
    matched_canvas = None
    for wf in canvas_wfs:
        if not isinstance(wf, dict):
            continue
        evts = wf.get("events") if isinstance(wf.get("events"), dict) else {}
        if _canonical_automation_slot(wf) == KIE_KITTEN_WORKFLOW_CANONICAL_SLOT or bool(evts.get(KIE_KITTEN_TRIGGER_EVENT, False)):
            matched_canvas = wf
            break
    api_state = _load_internal_api_state(force_cloud=False)
    n8n_active = False
    for nw in (api_state.get("n8n_workflows") or []):
        if not isinstance(nw, dict) or not nw.get("active", True):
            continue
        evts = nw.get("events") if isinstance(nw.get("events"), dict) else {}
        if bool(evts.get(KIE_KITTEN_TRIGGER_EVENT, False)):
            n8n_active = True
            break
    return {
        "found_in_automations": bool(matched_canvas),
        "workflow_id": str((matched_canvas or {}).get("id") or ""),
        "workflow_name": str((matched_canvas or {}).get("name") or "Kitten Couple Comedy Series — Kie.ai Veo 3.1 Lite Multi-Platform Auto-Post"),
        "active": bool((matched_canvas or {}).get("active", False)) or n8n_active,
        "canvas_active": bool((matched_canvas or {}).get("active", False)),
        "external_n8n_active": n8n_active,
        "json_filename": KIE_KITTEN_WORKFLOW_FILENAME,
    }


SUPPORTED_TRIGGER_SOCIAL_PLATFORMS = ("facebook", "instagram", "youtube")
_PLATFORM_SORT_ORDER = {"facebook": 0, "instagram": 1, "youtube": 2}


def _list_connected_social_pages_sync(force: bool = False) -> List[Dict[str, Any]]:
    try:
        from services.zernio_service import refresh_connected_accounts_cache
        items = refresh_connected_accounts_cache(force=force) or []
    except Exception:
        items = []
    pages: List[Dict[str, Any]] = []
    seen_keys = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        plat = str(item.get("platform") or "").strip().lower()
        if plat not in SUPPORTED_TRIGGER_SOCIAL_PLATFORMS:
            continue
        aid = str(item.get("account_id") or item.get("id") or "").strip()
        aname = str(item.get("account_name") or item.get("name") or f"{plat.capitalize()} Account").strip()
        dedup_k = f"{plat}::{aid or aname.lower()}"
        if dedup_k in seen_keys:
            continue
        seen_keys.add(dedup_k)
        pages.append({
            "platform": plat,
            "account_id": aid,
            "account_name": aname,
            "is_default_glennbot": (plat == "facebook" and "glennbot automations" in aname.lower()),
        })
    pages.sort(key=lambda p: (not p["is_default_glennbot"], _PLATFORM_SORT_ORDER.get(p["platform"], 9), p["account_name"].lower()))
    return pages


def _list_connected_facebook_pages_sync(force: bool = False) -> List[Dict[str, Any]]:
    return [p for p in _list_connected_social_pages_sync(force=force) if p.get("platform") == "facebook"]


def _get_recent_asmr_executions_sync(limit: int = 12) -> List[Dict[str, Any]]:
    from routers.automations_routes import (
        AUTOMATIONS_CANVAS_LOCK,
        _LIVE_ACTIVE_EXECUTIONS,
        _load_automations_canvas_state,
        _sanitize_execution_record,
    )
    items: List[Dict[str, Any]] = []
    seen_ids = set()
    _trigger_event_types = ("trigger.asmr_video", KIE_KITTEN_TRIGGER_EVENT, "trigger.loom_studio")
    _trigger_slots = (ASMR_WORKFLOW_CANONICAL_SLOT, KIE_KITTEN_WORKFLOW_CANONICAL_SLOT, "glennbot_loom_studio_video_editor")
    with AUTOMATIONS_CANVAS_LOCK:
        for rec in list(_LIVE_ACTIVE_EXECUTIONS.values()):
            if not isinstance(rec, dict):
                continue
            if str(rec.get("event_type") or "") in _trigger_event_types or str(rec.get("canonical_slot") or "") in _trigger_slots:
                clean = _sanitize_execution_record(rec, for_public=False)
                eid = str(clean.get("execution_id") or "")
                if eid and eid not in seen_ids:
                    seen_ids.add(eid)
                    items.append(clean)
    st = _load_automations_canvas_state(force_cloud=False)
    for rec in (st.get("execution_history") or []):
        if not isinstance(rec, dict):
            continue
        if str(rec.get("event_type") or "") in _trigger_event_types or str(rec.get("canonical_slot") or "") in _trigger_slots:
            clean = _sanitize_execution_record(rec, for_public=False)
            eid = str(clean.get("execution_id") or "")
            if eid and eid not in seen_ids:
                seen_ids.add(eid)
                items.append(clean)
    now_epoch = time.time()
    # Match in-memory recently-dispatched runs cleanly so finished runs never leave ghost "Running" rows.
    exec_display_times = {str(it.get("display_time") or "") for it in items}
    with _TRIGGER_RUNS_LOCK:
        pruned_runs = []
        for run in list(_RECENT_TRIGGER_RUNS):
            started_epoch = float(run.get("started_epoch") or 0.0)
            started_label = str(run.get("started_at") or "")
            age_sec = now_epoch - started_epoch if started_epoch > 0 else 9999.0
            # Keep only very fresh (<12s) in-flight dispatches that have not yet appeared in execution_history
            if age_sec <= 12.0 and started_label not in exec_display_times:
                pruned_runs.append(run)
                items.insert(0, dict(run))
        _RECENT_TRIGGER_RUNS[:] = pruned_runs[:10]
    return items[: max(1, min(limit, 30))]


@router.get("/api/triggers/config")
async def api_get_triggers_config(request: Request, check_credits: bool = True):
    """Admin-only (glennardtasico@gmail.com) configuration payload for the Triggers modal."""
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny

    def _build_cfg():
        mh_account = magic_hour_get_account_sync() if check_credits else {
            "status": "configured" if _get_magic_hour_api_key() else "unconfigured",
            "configured": bool(_get_magic_hour_api_key()),
            "credits": None,
        }
        if check_credits:
            kie_account = kie_get_account_sync(include_backup_pool=True, force_refresh=False)
        else:
            kie_pool_fast = get_kie_api_key_pool(force_refresh=False)
            kie_account = {
                "status": "configured" if kie_pool_fast else "unconfigured",
                "configured": bool(kie_pool_fast),
                "credits": None,
                "pool_keys_count": len(kie_pool_fast),
                "backup_keys_count": sum(1 for k in kie_pool_fast if not k.get("is_primary")),
                "backup_file_id": KIE_BACKUP_KEYS_FILE_ID,
            }
        wf_status = _find_asmr_workflow_status_sync()
        kie_wf_status = _find_kie_kitten_workflow_status_sync()
        from routers.loom_studio_routes import _find_loom_studio_workflow_status_sync
        loom_wf_status = _find_loom_studio_workflow_status_sync()
        social_pages = _list_connected_social_pages_sync(force=bool(check_credits))
        fb_pages = [p for p in social_pages if p.get("platform") == "facebook"]
        recent_execs = _get_recent_asmr_executions_sync(limit=12)
        return {
            "status": "success",
            "admin_email": TRIGGERS_ADMIN_EMAIL,
            "magic_hour": mh_account,
            "asmr_workflow": wf_status,
            "kie_ai": kie_account,
            "kie_kitten_workflow": kie_wf_status,
            "loom_studio_workflow": loom_wf_status,
            "social_pages": social_pages,
            "facebook_pages": fb_pages,
            "supported_platforms": list(SUPPORTED_TRIGGER_SOCIAL_PLATFORMS),
            "default_target_page": "GlennBot Automations",
            "default_prompt": DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT,
            "model_options": MAGIC_HOUR_MODEL_OPTIONS,
            "resolutions": ["480p", "720p", "1080p"],
            "default_model": "minimax-h3",
            "default_resolution": "480p",
            "default_clip_count": 1,
            "max_clip_count": 4,
            "kie_default_prompt": DEFAULT_KIE_KITTEN_COUPLE_PROMPT,
            "kie_model_options": KIE_VEO_MODEL_OPTIONS,
            "kie_duration_options": KIE_VEO_DURATION_OPTIONS,
            "kie_resolutions": ["720p", "1080p"],
            "kie_default_model": "veo3_lite",
            "kie_default_resolution": "720p",
            "kie_default_duration_seconds": 16,
            "ffmpeg_available": bool(shutil.which("ffmpeg")),
            "default_timezone": "Asia/Manila",
            "recent_executions": recent_execs,
        }

    return await run_in_threadpool(_build_cfg)


@router.post("/api/triggers/asmr-video/run")
async def api_run_asmr_video_trigger(request: Request):
    """
    Admin-only (glennardtasico@gmail.com) draft trigger dispatcher.
    Strictly dispatches the `trigger.asmr_video` event into the active Pure n8n/Automations `.JSON` workflow
    (zero hardcoded workflow orchestration!).
    """
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON payload."}, status_code=400)

    mode = str(body.get("mode") or "post_now").strip().lower()
    if mode not in ("post_now", "post_later"):
        return JSONResponse(
            {"status": "error", "message": "Invalid mode. Must be 'post_now' or 'post_later'."},
            status_code=400,
        )

    date_val = str(body.get("date") or "").strip()
    time_val = str(body.get("time") or "").strip()
    tz_val = str(body.get("timezone") or "Asia/Manila").strip() or "Asia/Manila"
    if mode == "post_later":
        if not date_val or not time_val:
            return JSONResponse(
                {"status": "error", "message": "Please select both Date and Time for 'Generate Video and Post Later'."},
                status_code=400,
            )
        try:
            datetime.strptime(f"{date_val} {time_val[:5]}", "%Y-%m-%d %H:%M")
        except Exception:
            return JSONResponse(
                {"status": "error", "message": "Invalid Date or Time format (expected YYYY-MM-DD and HH:MM)."},
                status_code=400,
            )

    prompt_val = str(body.get("prompt") or DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT).strip()
    if not prompt_val:
        prompt_val = DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT

    raw_target_accounts = body.get("target_accounts")
    target_accounts: List[Dict[str, str]] = []
    if isinstance(raw_target_accounts, list):
        seen_tk = set()
        for t_item in raw_target_accounts:
            if not isinstance(t_item, dict):
                continue
            t_plat = str(t_item.get("platform") or "").strip().lower()
            if t_plat not in SUPPORTED_TRIGGER_SOCIAL_PLATFORMS:
                continue
            t_aid = str(t_item.get("account_id") or t_item.get("page_id") or t_item.get("id") or "").strip()
            t_name = str(t_item.get("account_name") or t_item.get("page_name") or t_item.get("name") or "").strip() or t_plat.capitalize()
            tk = f"{t_plat}::{t_aid or t_name.lower()}"
            if tk in seen_tk:
                continue
            seen_tk.add(tk)
            target_accounts.append({
                "platform": t_plat,
                "account_id": t_aid,
                "account_name": t_name,
            })

    target_page_name = str(body.get("target_page_name") or body.get("account_name") or "").strip()
    target_account_id = str(body.get("account_id") or body.get("page_id") or "").strip()
    if not target_accounts:
        if isinstance(raw_target_accounts, list) and len(raw_target_accounts) == 0 and not target_page_name:
            return JSONResponse(
                {"status": "error", "message": "Please select at least one Social Media Page (Facebook, Instagram, or YouTube) before triggering."},
                status_code=400,
            )
        fallback_name = target_page_name or "GlennBot Automations"
        target_accounts = [{
            "platform": "facebook",
            "account_id": target_account_id,
            "account_name": fallback_name,
        }]

    primary_target = target_accounts[0]
    target_page_name = primary_target["account_name"]
    target_account_id = primary_target["account_id"]
    platforms_list = list(dict.fromkeys(t["platform"] for t in target_accounts))
    target_summary = ", ".join(f"{t['account_name']} ({t['platform'].capitalize()})" for t in target_accounts)

    model_val = str(body.get("model") or "minimax-h3").strip() or "minimax-h3"
    resolution_val = str(body.get("resolution") or "480p").strip() or "480p"
    try:
        duration_seconds = max(3, min(int(float(body.get("duration_seconds") or 10)), 20))
    except Exception:
        duration_seconds = 10
    try:
        clip_count = max(1, min(int(float(body.get("clip_count") or 1)), 4))
    except Exception:
        clip_count = 1

    if clip_count >= 2 and not shutil.which("ffmpeg"):
        return JSONResponse(
            {
                "status": "error",
                "missing_ffmpeg": True,
                "message": (
                    f"FFmpeg is required to stitch {clip_count} clips together, but 'ffmpeg' is not installed on this server yet. "
                    "Install FFmpeg (`sudo apt update && sudo apt install -y ffmpeg`) or set Video Clips to 1 (no FFmpeg needed)."
                ),
            },
            status_code=400,
        )

    if not _get_magic_hour_api_key():
        return JSONResponse(
            {
                "status": "error",
                "needs_env_key": True,
                "message": "MAGIC_HOUR_API_KEY is not configured in .env yet. Add MAGIC_HOUR_API_KEY to .env and restart GlennBot first.",
            },
            status_code=400,
        )

    def _dispatch_trigger():
        wf_status = _find_asmr_workflow_status_sync()
        if not wf_status.get("active"):
            return (
                409,
                {
                    "status": "error",
                    "workflow_paused": True,
                    "message": (
                        "The 'ASMR Video Factory — Magic Hour AI Multi-Platform Auto-Post' workflow is currently Paused or not loaded "
                        "in Automations Modal. Activate it in Automations first (Pure JSON workflow required)."
                    ),
                    "asmr_workflow": wf_status,
                },
            )

        run_id = f"trig_asmr_{uuid.uuid4().hex[:10]}"
        now_manila = datetime.now(MANILA_TZ)
        event_payload: Dict[str, Any] = {
            "trigger_run_id": run_id,
            "triggered_by": TRIGGERS_ADMIN_EMAIL,
            "triggered_at": now_manila.isoformat(),
            "mode": mode,
            "publish_now": mode == "post_now",
            "date": date_val if mode == "post_later" else "",
            "time": time_val[:5] if mode == "post_later" else "",
            "timezone": tz_val,
            "target_accounts": target_accounts,
            "platforms": platforms_list,
            "target_summary": target_summary,
            "target_page_name": target_page_name,
            "account_id": target_account_id,
            "platform": primary_target["platform"],
            "post_type": "reels",
            "prompt": prompt_val,
            "model": model_val,
            "resolution": resolution_val,
            "aspect_ratio": "9:16",
            "duration_seconds": duration_seconds,
            "clip_count": clip_count,
            "use_ffmpeg": clip_count >= 2,
            "audio": model_val.lower() != "wan-2.2",
        }

        with _TRIGGER_RUNS_LOCK:
            _RECENT_TRIGGER_RUNS.insert(
                0,
                {
                    "trigger_run_id": run_id,
                    "event_type": "trigger.asmr_video",
                    "workflow_name": wf_status.get("workflow_name"),
                    "mode": mode,
                    "target_page_name": target_summary,
                    "target_accounts": target_accounts,
                    "clip_count": clip_count,
                    "scheduled_label": f"{date_val} {time_val[:5]} ({tz_val})" if mode == "post_later" else "Immediate (Post Now)",
                    "status": "running",
                    "started_at": now_manila.strftime("%b %d, %H:%M:%S GMT+8"),
                    "started_epoch": time.time(),
                },
            )
            del _RECENT_TRIGGER_RUNS[15:]

        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async("trigger.asmr_video", event_payload)

        clip_note = f"{clip_count}×{duration_seconds}s FFmpeg stitched" if clip_count >= 2 else f"1×{duration_seconds}s (No FFmpeg)"
        return (
            200,
            {
                "status": "success",
                "trigger_run_id": run_id,
                "event_type": "trigger.asmr_video",
                "mode": mode,
                "workflow_id": wf_status.get("workflow_id") or "",
                "workflow_name": wf_status.get("workflow_name"),
                "target_accounts": target_accounts,
                "target_page_name": target_page_name,
                "target_summary": target_summary,
                "clip_count": clip_count,
                "use_ffmpeg": clip_count >= 2,
                "scheduled_label": f"{date_val} {time_val[:5]} ({tz_val})" if mode == "post_later" else "Immediate (Post Now)",
                "message": (
                    f"Triggered Pure-JSON ASMR workflow ({'Post Now' if mode == 'post_now' else f'Post Later: {date_val} {time_val[:5]} {tz_val}'}) "
                    f"[{clip_note}] for {len(target_accounts)} social page(s)! Track live progress in Automations → Executions."
                ),
            },
        )

    code, payload = await run_in_threadpool(_dispatch_trigger)
    if code != 200:
        return JSONResponse(payload, status_code=code)
    return payload


# ==============================================================================
# KIE.AI VEO 3.1 LITE INTERNAL PROXY ROUTES (/api/v1/kie/*) & KITTEN TRIGGER
# ==============================================================================

@router.get("/api/v1/kie/account")
async def api_v1_kie_account(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    return await run_in_threadpool(kie_get_account_sync)


@router.post("/api/v1/kie/veo-generate")
async def api_v1_kie_veo_generate(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: kie_create_veo_video_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 400))
    return res


@router.post("/api/v1/kie/veo-extend")
async def api_v1_kie_veo_extend(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: kie_extend_veo_video_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 400))
    return res


@router.post("/api/v1/kie/veo-extend-sequence")
async def api_v1_kie_veo_extend_sequence(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: kie_extend_sequence_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 502))
    return res


@router.get("/api/v1/kie/veo-status/{task_id}")
async def api_v1_kie_veo_status(task_id: str, request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    res = await run_in_threadpool(lambda: kie_get_task_status_sync(task_id))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=int(res.get("http_status") or 400))
    return res


@router.post("/api/v1/kie/wait-video")
async def api_v1_kie_wait_video(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    res = await run_in_threadpool(lambda: kie_wait_for_task_sync(body))
    if res.get("status") != "success":
        return JSONResponse(res, status_code=502 if res.get("render_status") else 400)
    return res


@router.post("/api/triggers/kie-kitten/run")
async def api_run_kie_kitten_trigger(request: Request):
    """
    Admin-only (glennardtasico@gmail.com) Kie.ai Veo 3.1 Lite trigger dispatcher.
    Strictly dispatches the `trigger.kie_kitten_video` event into the active Pure n8n/Automations `.JSON` workflow.
    """
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON payload."}, status_code=400)

    mode = str(body.get("mode") or "post_now").strip().lower()
    if mode not in ("post_now", "post_later"):
        return JSONResponse(
            {"status": "error", "message": "Invalid mode. Must be 'post_now' or 'post_later'."},
            status_code=400,
        )

    date_val = str(body.get("date") or "").strip()
    time_val = str(body.get("time") or "").strip()
    tz_val = str(body.get("timezone") or "Asia/Manila").strip() or "Asia/Manila"
    if mode == "post_later":
        if not date_val or not time_val:
            return JSONResponse(
                {"status": "error", "message": "Please select both Date and Time for 'Generate Video and Post Later'."},
                status_code=400,
            )
        try:
            datetime.strptime(f"{date_val} {time_val[:5]}", "%Y-%m-%d %H:%M")
        except Exception:
            return JSONResponse(
                {"status": "error", "message": "Invalid Date or Time format (expected YYYY-MM-DD and HH:MM)."},
                status_code=400,
            )

    prompt_val = str(body.get("prompt") or DEFAULT_KIE_KITTEN_COUPLE_PROMPT).strip()
    if not prompt_val:
        prompt_val = DEFAULT_KIE_KITTEN_COUPLE_PROMPT

    raw_target_accounts = body.get("target_accounts")
    target_accounts: List[Dict[str, str]] = []
    if isinstance(raw_target_accounts, list):
        seen_tk = set()
        for t_item in raw_target_accounts:
            if not isinstance(t_item, dict):
                continue
            t_plat = str(t_item.get("platform") or "").strip().lower()
            if t_plat not in SUPPORTED_TRIGGER_SOCIAL_PLATFORMS:
                continue
            t_aid = str(t_item.get("account_id") or t_item.get("page_id") or t_item.get("id") or "").strip()
            t_name = str(t_item.get("account_name") or t_item.get("page_name") or t_item.get("name") or "").strip() or t_plat.capitalize()
            tk = f"{t_plat}::{t_aid or t_name.lower()}"
            if tk in seen_tk:
                continue
            seen_tk.add(tk)
            target_accounts.append({
                "platform": t_plat,
                "account_id": t_aid,
                "account_name": t_name,
            })

    target_page_name = str(body.get("target_page_name") or body.get("account_name") or "").strip()
    target_account_id = str(body.get("account_id") or body.get("page_id") or "").strip()
    if not target_accounts:
        if isinstance(raw_target_accounts, list) and len(raw_target_accounts) == 0 and not target_page_name:
            return JSONResponse(
                {"status": "error", "message": "Please select at least one Social Media Page (Facebook, Instagram, or YouTube) before triggering."},
                status_code=400,
            )
        fallback_name = target_page_name or "GlennBot Automations"
        target_accounts = [{
            "platform": "facebook",
            "account_id": target_account_id,
            "account_name": fallback_name,
        }]

    primary_target = target_accounts[0]
    target_page_name = primary_target["account_name"]
    target_account_id = primary_target["account_id"]
    platforms_list = list(dict.fromkeys(t["platform"] for t in target_accounts))
    target_summary = ", ".join(f"{t['account_name']} ({t['platform'].capitalize()})" for t in target_accounts)

    plan = estimate_kie_veo_plan(
        model=body.get("model") or "veo3_lite",
        resolution=body.get("resolution") or "720p",
        target_duration_seconds=body.get("target_duration_seconds") or body.get("duration_seconds") or 16,
        aspect_ratio=body.get("aspect_ratio") or "9:16",
    )

    if not get_kie_api_key_pool(force_refresh=False):
        return JSONResponse(
            {
                "status": "error",
                "needs_env_key": True,
                "message": "KIE_AI_API_KEY is not configured in .env yet (and no backup keys found in API_Kyes.xlsx Column A). Add KIE_AI_API_KEY to .env or populate API_Kyes.xlsx first.",
            },
            status_code=400,
        )

    def _dispatch_kie_trigger():
        wf_status = _find_kie_kitten_workflow_status_sync()
        if not wf_status.get("active"):
            return (
                409,
                {
                    "status": "error",
                    "workflow_paused": True,
                    "message": (
                        "The 'Kitten Couple Comedy Series — Kie.ai Veo 3.1 Lite Multi-Platform Auto-Post' workflow is currently Paused "
                        "or not loaded in Automations Modal. Activate it in Automations first (Pure JSON workflow required)."
                    ),
                    "kie_kitten_workflow": wf_status,
                },
            )

        run_id = f"trig_kie_{uuid.uuid4().hex[:10]}"
        now_manila = datetime.now(MANILA_TZ)
        event_payload: Dict[str, Any] = {
            "trigger_run_id": run_id,
            "triggered_by": TRIGGERS_ADMIN_EMAIL,
            "triggered_at": now_manila.isoformat(),
            "provider": "kie_ai",
            "mode": mode,
            "publish_now": mode == "post_now",
            "date": date_val if mode == "post_later" else "",
            "time": time_val[:5] if mode == "post_later" else "",
            "timezone": tz_val,
            "target_accounts": target_accounts,
            "platforms": platforms_list,
            "target_summary": target_summary,
            "target_page_name": target_page_name,
            "account_id": target_account_id,
            "platform": primary_target["platform"],
            "post_type": "reels",
            "prompt": prompt_val,
            "model": plan["model"],
            "resolution": plan["resolution"],
            "aspect_ratio": plan["aspect_ratio"],
            "target_duration_seconds": plan["target_duration_seconds"],
            "segments": plan["segments"],
            "extend_steps": plan["extend_steps"],
            "estimated_credits": plan["estimated_credits"],
        }

        with _TRIGGER_RUNS_LOCK:
            _RECENT_TRIGGER_RUNS.insert(
                0,
                {
                    "trigger_run_id": run_id,
                    "event_type": KIE_KITTEN_TRIGGER_EVENT,
                    "workflow_name": wf_status.get("workflow_name"),
                    "mode": mode,
                    "target_page_name": target_summary,
                    "target_accounts": target_accounts,
                    "target_duration_seconds": plan["target_duration_seconds"],
                    "scheduled_label": f"{date_val} {time_val[:5]} ({tz_val})" if mode == "post_later" else "Immediate (Post Now)",
                    "status": "running",
                    "started_at": now_manila.strftime("%b %d, %H:%M:%S GMT+8"),
                    "started_epoch": time.time(),
                },
            )
            del _RECENT_TRIGGER_RUNS[15:]

        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async(KIE_KITTEN_TRIGGER_EVENT, event_payload)

        return (
            200,
            {
                "status": "success",
                "trigger_run_id": run_id,
                "event_type": KIE_KITTEN_TRIGGER_EVENT,
                "mode": mode,
                "workflow_id": wf_status.get("workflow_id") or "",
                "workflow_name": wf_status.get("workflow_name"),
                "target_accounts": target_accounts,
                "target_page_name": target_page_name,
                "target_summary": target_summary,
                "plan": plan,
                "scheduled_label": f"{date_val} {time_val[:5]} ({tz_val})" if mode == "post_later" else "Immediate (Post Now)",
                "message": (
                    f"Triggered Pure-JSON Kie.ai Kitten Couple workflow ({'Post Now' if mode == 'post_now' else f'Post Later: {date_val} {time_val[:5]} {tz_val}'}) "
                    f"[{plan['summary']}] for {len(target_accounts)} social page(s)! Track live progress in Automations → Executions."
                ),
            },
        )

    code, payload = await run_in_threadpool(_dispatch_kie_trigger)
    if code != 200:
        return JSONResponse(payload, status_code=code)
    return payload

