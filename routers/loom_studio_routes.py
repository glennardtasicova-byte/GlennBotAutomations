"""Loom Studio Triggers, Pure-JSON Atomic Endpoints & Scoped AI Studio Handoff Routes.

Architecture:
- Triggers Modal (Admin-only glennardtasico@gmail.com) dispatches `trigger.loom_studio` events
  into the active Pure JSON workflow (`Loom_Studio_AIStudio_Video_Editor_Workflow.json`) in
  Automations Modal or external n8n.
- Atomic `/api/v1/loom-studio/*` endpoints execute each pipeline stage on demand without
  duplicating any per-video .py files.
- AI Studio connects ONLY via a short-lived, single-job scoped handoff token to inspect
  extracted pixel-grid keyframes and POST `edit_plan.json` back.
"""

from __future__ import annotations

import mimetypes
import time
import uuid
from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from core.config import MANILA_TZ, _extract_origin_from_request
from routers.triggers_magichour_routes import (
    TRIGGERS_ADMIN_EMAIL,
    _RECENT_TRIGGER_RUNS,
    _TRIGGER_RUNS_LOCK,
    _require_triggers_admin,
    _require_v1_key_or_triggers_admin,
)
from services.loom_studio import (
    LOOM_STUDIO_TRIGGER_EVENT,
    LOOM_STUDIO_VOICE_OPTIONS,
    LOOM_STUDIO_WORKFLOW_CANONICAL_SLOT,
    LOOM_STUDIO_WORKFLOW_FILENAME,
    cancel_loom_studio_job_sync,
    check_loom_studio_runtime_deps,
    create_or_extract_loom_job_sync,
    get_loom_handoff_payload_sync,
    get_loom_studio_job,
    list_admin_vault_video_files,
    list_loom_studio_jobs,
    render_loom_final_video_sync,
    render_loom_qa_previews_sync,
    resolve_safe_job_media_path,
    save_loom_outputs_to_vault_sync,
    prepare_loom_polish_round_sync,
    submit_loom_edit_plan_sync,
    verify_loom_handoff_token,
)

router = APIRouter()


def _find_loom_studio_workflow_status_sync() -> Dict[str, Any]:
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
        if _canonical_automation_slot(wf) == LOOM_STUDIO_WORKFLOW_CANONICAL_SLOT or bool(evts.get(LOOM_STUDIO_TRIGGER_EVENT, False)):
            matched_canvas = wf
            break

    api_state = _load_internal_api_state(force_cloud=False)
    n8n_active = False
    for nw in (api_state.get("n8n_workflows") or []):
        if not isinstance(nw, dict) or not bool(nw.get("enabled", nw.get("active", True))):
            continue
        evts = nw.get("events") if isinstance(nw.get("events"), dict) else {}
        wh_path = str(nw.get("webhook_path") or "").lower()
        if bool(evts.get(LOOM_STUDIO_TRIGGER_EVENT, False)) or "trigger-loom-studio" in wh_path:
            n8n_active = True
            break

    return {
        "found_in_automations": bool(matched_canvas),
        "workflow_id": str((matched_canvas or {}).get("id") or ""),
        "workflow_name": str((matched_canvas or {}).get("name") or "Loom Studio — AI Studio Branded Video Editor (Files Modal)"),
        "active": bool((matched_canvas or {}).get("active", False)) or n8n_active,
        "canvas_active": bool((matched_canvas or {}).get("active", False)),
        "external_n8n_active": n8n_active,
        "json_filename": LOOM_STUDIO_WORKFLOW_FILENAME,
    }


def _resolve_public_origin(request: Request) -> str:
    try:
        origin = _extract_origin_from_request(request)
        if origin:
            return str(origin).rstrip("/")
    except Exception:
        pass
    return str(request.base_url).rstrip("/")


def _record_trigger_run(run_id: str, workflow_name: str, mode_label: str, target_summary: str) -> None:
    now_manila = datetime.now(MANILA_TZ)
    with _TRIGGER_RUNS_LOCK:
        _RECENT_TRIGGER_RUNS.insert(
            0,
            {
                "trigger_run_id": run_id,
                "event_type": LOOM_STUDIO_TRIGGER_EVENT,
                "workflow_name": workflow_name,
                "mode": mode_label,
                "target_page_name": target_summary,
                "status": "running",
                "started_at": now_manila.strftime("%b %d, %H:%M:%S GMT+8"),
                "started_epoch": time.time(),
            },
        )
        del _RECENT_TRIGGER_RUNS[15:]


# ==============================================================================
# ADMIN TRIGGERS MODAL ROUTES (/api/triggers/loom-studio/*)
# ==============================================================================

@router.get("/api/triggers/loom-studio/status")
async def api_triggers_loom_studio_status(request: Request, job_id: str = ""):
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny

    def _build():
        from services.loom_studio.script_context import list_admin_script_sources

        wf = _find_loom_studio_workflow_status_sync()
        deps = check_loom_studio_runtime_deps()
        videos = list_admin_vault_video_files()
        script_sources = list_admin_script_sources()
        jobs = list_loom_studio_jobs(limit=12, include_active_token=True)
        active_job = None
        if job_id:
            active_job = get_loom_studio_job(job_id, include_token=True)
        if not active_job and jobs:
            for candidate in jobs:
                if candidate.get("status") not in ("cancelled",):
                    active_job = candidate
                    break
        return {
            "status": "success",
            "workflow": wf,
            "runtime_deps": deps,
            "vault_videos": videos,
            "script_sources": script_sources,
            "voice_options": LOOM_STUDIO_VOICE_OPTIONS,
            "active_job": active_job,
            "jobs": jobs,
        }

    return await run_in_threadpool(_build)


@router.post("/api/triggers/loom-studio/prepare")
async def api_triggers_loom_studio_prepare(request: Request):
    """Admin-only trigger: dispatches Pure JSON workflow `action=prepare` to extract keyframes & issue Magic Trigger."""
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)

    file_id = str(body.get("source_file_id") or body.get("file_id") or "").strip()
    if not file_id:
        return JSONResponse({"status": "error", "message": "Please select a raw Loom video from Admin Files Modal first."}, status_code=400)

    mode = "full_autopilot" if str(body.get("mode") or "").strip().lower() in ("full_autopilot", "autopilot") else "pause_qa"
    voice = str(body.get("voice") or "en-US-AndrewNeural").strip() or "en-US-AndrewNeural"
    guidance = str(body.get("guidance") or "").strip()[:2000]
    script_source = str(body.get("script_source") or "auto").strip()[:120] or "auto"
    save_edit_plan = bool(body.get("save_edit_plan_to_vault", True))
    try:
        interval_sec = max(1.0, min(float(body.get("interval_sec") or 2.5), 10.0))
    except Exception:
        interval_sec = 2.5

    public_origin = _resolve_public_origin(request)

    def _dispatch():
        deps = check_loom_studio_runtime_deps()
        if not deps["ready_for_extract"]:
            return 400, {
                "status": "error",
                "missing_dependencies": deps["missing_extract"],
                "message": (
                    f"Missing Loom Studio server package(s): {', '.join(deps['missing_extract'])}. "
                    f"Install on Hetzner VPS: {deps['install_hint']} (plus system ffmpeg)."
                ),
            }

        wf_status = _find_loom_studio_workflow_status_sync()
        if not wf_status.get("active"):
            return 409, {
                "status": "error",
                "workflow_paused": True,
                "message": (
                    "The 'Loom Studio — AI Studio Branded Video Editor' workflow is currently Paused or not loaded "
                    "in Automations Modal. Activate it in Automations first (Pure JSON workflow required)."
                ),
                "workflow": wf_status,
            }

        videos = list_admin_vault_video_files()
        matched_vid = next((v for v in videos if v.get("file_id") == file_id), None)
        if not matched_vid:
            return 404, {
                "status": "error",
                "message": f"Selected video '{file_id}' was not found in Admin Files Modal. Click Refresh Videos and try again.",
            }

        jid = f"loom_{uuid.uuid4().hex[:10]}"
        run_id = f"trig_loom_{uuid.uuid4().hex[:10]}"
        now_manila = datetime.now(MANILA_TZ)

        event_payload = {
            "trigger_run_id": run_id,
            "action": "prepare",
            "job_id": jid,
            "source_file_id": file_id,
            "source_filename": matched_vid.get("filename") or "",
            "mode": mode,
            "skip_qa_pause": mode == "full_autopilot",
            "voice": voice,
            "guidance": guidance,
            "script_source": script_source,
            "interval_sec": interval_sec,
            "save_edit_plan_to_vault": save_edit_plan,
            "public_base_url": public_origin,
            "triggered_by": TRIGGERS_ADMIN_EMAIL,
            "triggered_at": now_manila.isoformat(),
        }

        _record_trigger_run(
            run_id=run_id,
            workflow_name=wf_status.get("workflow_name") or "Loom Studio",
            mode_label=f"prepare ({mode})",
            target_summary=str(matched_vid.get("filename") or file_id),
        )

        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async(LOOM_STUDIO_TRIGGER_EVENT, event_payload)

        return 200, {
            "status": "success",
            "job_id": jid,
            "trigger_run_id": run_id,
            "event_type": LOOM_STUDIO_TRIGGER_EVENT,
            "action": "prepare",
            "source_filename": matched_vid.get("filename"),
            "workflow_id": wf_status.get("workflow_id") or "",
            "message": f"Dispatched Pure-JSON Loom Studio Prepare workflow for '{matched_vid.get('filename')}'. Extracting pixel-grid keyframes...",
        }

    code, payload = await run_in_threadpool(_dispatch)
    return JSONResponse(payload, status_code=code)


@router.post("/api/triggers/loom-studio/approve-render")
async def api_triggers_loom_studio_approve_render(request: Request):
    """Admin-only trigger: after inspecting Blur QA frames, dispatches Pure JSON workflow `action=approve_render`."""
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_id = str((body or {}).get("job_id") or "").strip()
    if not job_id:
        return JSONResponse({"status": "error", "message": "job_id is required."}, status_code=400)

    def _dispatch():
        wf_status = _find_loom_studio_workflow_status_sync()
        if not wf_status.get("active"):
            return 409, {
                "status": "error",
                "workflow_paused": True,
                "message": "Loom Studio Pure JSON workflow is currently Paused in Automations Modal. Activate it before approving render.",
            }
        job = get_loom_studio_job(job_id, include_token=False)
        if not job:
            return 404, {"status": "error", "message": f"Loom Studio job '{job_id}' not found."}
        if not job.get("has_edit_plan"):
            return 400, {"status": "error", "message": "AI Studio has not submitted edit_plan.json for this job yet."}

        run_id = f"trig_loom_render_{uuid.uuid4().hex[:8]}"
        event_payload = {
            "trigger_run_id": run_id,
            "action": "approve_render",
            "job_id": job_id,
            "source_filename": job.get("source_filename") or "",
            "skip_qa_pause": True,
            "triggered_by": TRIGGERS_ADMIN_EMAIL,
            "triggered_at": datetime.now(MANILA_TZ).isoformat(),
        }
        _record_trigger_run(
            run_id=run_id,
            workflow_name=wf_status.get("workflow_name") or "Loom Studio",
            mode_label="approve_render",
            target_summary=str(job.get("source_filename") or job_id),
        )
        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async(LOOM_STUDIO_TRIGGER_EVENT, event_payload)

        return 200, {
            "status": "success",
            "job_id": job_id,
            "trigger_run_id": run_id,
            "action": "approve_render",
            "message": f"Approved! Dispatched Pure-JSON 1080p render & Admin Files Modal export for job '{job_id}'.",
        }

    code, payload = await run_in_threadpool(_dispatch)
    return JSONResponse(payload, status_code=code)


@router.post("/api/triggers/loom-studio/prepare-polish")
async def api_triggers_loom_studio_prepare_polish(request: Request):
    """Admin-only trigger: dispatches Pure JSON workflow `action=prepare_polish` to audit rendered video and mint a new 1-Line Polish Magic Trigger."""
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_id = str((body or {}).get("job_id") or "").strip()
    if not job_id:
        return JSONResponse({"status": "error", "message": "job_id is required."}, status_code=400)

    polish_feedback = str((body or {}).get("polish_feedback") or "").strip()[:2000]
    mode = str((body or {}).get("mode") or "").strip().lower()
    public_origin = _resolve_public_origin(request)

    def _dispatch():
        wf_status = _find_loom_studio_workflow_status_sync()
        if not wf_status.get("active"):
            return 409, {
                "status": "error",
                "workflow_paused": True,
                "message": "Loom Studio Pure JSON workflow is currently Paused in Automations Modal. Activate it before preparing a polish pass.",
            }
        job = get_loom_studio_job(job_id, include_token=False)
        if not job:
            return 404, {"status": "error", "message": f"Loom Studio job '{job_id}' not found."}

        run_id = f"trig_loom_polish_{uuid.uuid4().hex[:8]}"
        event_payload = {
            "trigger_run_id": run_id,
            "action": "prepare_polish",
            "job_id": job_id,
            "source_filename": job.get("source_filename") or "",
            "polish_feedback": polish_feedback,
            "mode": mode,
            "public_base_url": public_origin,
            "triggered_by": TRIGGERS_ADMIN_EMAIL,
            "triggered_at": datetime.now(MANILA_TZ).isoformat(),
        }
        _record_trigger_run(
            run_id=run_id,
            workflow_name=wf_status.get("workflow_name") or "Loom Studio",
            mode_label="prepare_polish",
            target_summary=str(job.get("source_filename") or job_id),
        )
        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async(LOOM_STUDIO_TRIGGER_EVENT, event_payload)

        return 200, {
            "status": "success",
            "job_id": job_id,
            "trigger_run_id": run_id,
            "action": "prepare_polish",
            "message": f"Dispatched Pure-JSON Post-Render Audit for '{job_id}'. Generating a fresh 1-Line Polish Magic Trigger...",
        }

    code, payload = await run_in_threadpool(_dispatch)
    return JSONResponse(payload, status_code=code)


@router.post("/api/triggers/loom-studio/jobs/{job_id}/cancel")
async def api_triggers_loom_studio_cancel(job_id: str, request: Request):
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    res = await run_in_threadpool(lambda: cancel_loom_studio_job_sync(job_id))
    return JSONResponse(res, status_code=int(res.get("http_status") or 200))


@router.get("/api/triggers/loom-studio/jobs/{job_id}/preview/{kind}/{filename}")
async def api_triggers_loom_studio_preview_image(job_id: str, kind: str, filename: str, request: Request):
    deny = _require_triggers_admin(request)
    if deny is not None:
        return deny
    img_path = await run_in_threadpool(lambda: resolve_safe_job_media_path(job_id, kind, filename))
    if not img_path:
        return JSONResponse({"status": "error", "message": "Preview image not found."}, status_code=404)
    ctype = mimetypes.guess_type(img_path.name)[0] or "image/png"
    return FileResponse(path=str(img_path), media_type=ctype)


# ==============================================================================
# PURE-JSON ATOMIC INTERNAL ENDPOINTS (/api/v1/loom-studio/*)
# ==============================================================================

@router.post("/api/v1/loom-studio/extract-keyframes")
async def api_v1_loom_extract_keyframes(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)

    public_origin = str(body.get("public_base_url") or _resolve_public_origin(request)).strip()
    res = await run_in_threadpool(
        lambda: create_or_extract_loom_job_sync(
            file_id=str(body.get("source_file_id") or body.get("file_id") or "").strip(),
            mode=str(body.get("mode") or "pause_qa"),
            voice=str(body.get("voice") or "en-US-AndrewNeural"),
            guidance=str(body.get("guidance") or ""),
            script_source=str(body.get("script_source") or "auto"),
            interval_sec=float(body.get("interval_sec") or 2.5),
            save_edit_plan_to_vault=bool(body.get("save_edit_plan_to_vault", True)),
            public_base_url=public_origin,
            job_id=str(body.get("job_id") or "").strip(),
        )
    )
    return JSONResponse(res, status_code=int(res.get("http_status") or (200 if res.get("status") == "success" else 400)))


@router.post("/api/v1/loom-studio/render-qa")
async def api_v1_loom_render_qa(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_id = str((body or {}).get("job_id") or "").strip()
    res = await run_in_threadpool(lambda: render_loom_qa_previews_sync(job_id))
    return JSONResponse(res, status_code=int(res.get("http_status") or (200 if res.get("status") == "success" else 400)))


@router.post("/api/v1/loom-studio/render-final")
async def api_v1_loom_render_final(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_id = str((body or {}).get("job_id") or "").strip()
    res = await run_in_threadpool(lambda: render_loom_final_video_sync(job_id))
    return JSONResponse(res, status_code=int(res.get("http_status") or (200 if res.get("status") == "success" else 400)))


@router.post("/api/v1/loom-studio/save-to-vault")
async def api_v1_loom_save_to_vault(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_id = str((body or {}).get("job_id") or "").strip()
    cleanup_temp = bool((body or {}).get("cleanup_temp", True))
    res = await run_in_threadpool(lambda: save_loom_outputs_to_vault_sync(job_id, cleanup_temp=cleanup_temp))
    return JSONResponse(res, status_code=int(res.get("http_status") or (200 if res.get("status") == "success" else 400)))


@router.post("/api/v1/loom-studio/prepare-polish")
async def api_v1_loom_prepare_polish(request: Request):
    deny = _require_v1_key_or_triggers_admin(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    public_origin = str(body.get("public_base_url") or _resolve_public_origin(request)).strip()
    res = await run_in_threadpool(
        lambda: prepare_loom_polish_round_sync(
            job_id=str(body.get("job_id") or "").strip(),
            polish_feedback=str(body.get("polish_feedback") or ""),
            mode=str(body.get("mode") or ""),
            public_base_url=public_origin,
        )
    )
    return JSONResponse(res, status_code=int(res.get("http_status") or (200 if res.get("status") == "success" else 400)))


# ==============================================================================
# AI STUDIO SCOPED HANDOFF ROUTES (Expiring Single-Job Token Auth)
# ==============================================================================

def _extract_handoff_token(request: Request, token_query: str = "") -> str:
    return str(
        token_query
        or request.query_params.get("token")
        or request.query_params.get("t")
        or request.headers.get("X-Loom-Handoff-Token")
        or ""
    ).strip()


@router.get("/api/v1/loom-studio/handoff/{job_id}")
async def api_v1_loom_handoff_get(job_id: str, request: Request, token: str = ""):
    tok = _extract_handoff_token(request, token)
    origin = _resolve_public_origin(request)
    payload, code = await run_in_threadpool(lambda: get_loom_handoff_payload_sync(job_id, tok, request_base_url=origin))
    return JSONResponse(payload, status_code=code)


@router.get("/api/v1/loom-studio/handoff/{job_id}/keyframes/{filename}")
async def api_v1_loom_handoff_keyframe(job_id: str, filename: str, request: Request, token: str = ""):
    tok = _extract_handoff_token(request, token)
    _, err, code = await run_in_threadpool(lambda: verify_loom_handoff_token(job_id, tok))
    if err:
        return JSONResponse({"status": "error", "message": err}, status_code=code)
    img_path = await run_in_threadpool(lambda: resolve_safe_job_media_path(job_id, "keyframes", filename))
    if not img_path:
        return JSONResponse({"status": "error", "message": "Keyframe image not found."}, status_code=404)
    ctype = mimetypes.guess_type(img_path.name)[0] or "image/png"
    return FileResponse(path=str(img_path), media_type=ctype)


@router.get("/api/v1/loom-studio/handoff/{job_id}/audit/{filename}")
async def api_v1_loom_handoff_audit_frame(job_id: str, filename: str, request: Request, token: str = ""):
    tok = _extract_handoff_token(request, token)
    _, err, code = await run_in_threadpool(lambda: verify_loom_handoff_token(job_id, tok))
    if err:
        return JSONResponse({"status": "error", "message": err}, status_code=code)
    img_path = await run_in_threadpool(lambda: resolve_safe_job_media_path(job_id, "qa_final", filename))
    if not img_path:
        return JSONResponse({"status": "error", "message": "Audit image not found."}, status_code=404)
    ctype = mimetypes.guess_type(img_path.name)[0] or "image/png"
    return FileResponse(path=str(img_path), media_type=ctype)


@router.post("/api/v1/loom-studio/handoff/{job_id}/plan")
async def api_v1_loom_handoff_submit_plan(job_id: str, request: Request, token: str = ""):
    """Accepts AI Studio's edit_plan.json via scoped single-job token and dispatches Pure JSON workflow `plan_submitted`."""
    tok = _extract_handoff_token(request, token)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "Body must be a JSON object."}, status_code=400)

    raw_plan = body.get("edit_plan") if isinstance(body.get("edit_plan"), dict) else body

    def _submit_and_dispatch():
        _, tok_err, tok_code = verify_loom_handoff_token(job_id, tok)
        if tok_err:
            return {"status": "error", "message": tok_err}, tok_code

        wf_status = _find_loom_studio_workflow_status_sync()
        if not wf_status.get("active"):
            return {
                "status": "error",
                "workflow_paused": True,
                "message": "Loom Studio Pure JSON workflow is currently Paused in Automations Modal. Activate it first.",
            }, 409

        res, code = submit_loom_edit_plan_sync(job_id, tok, raw_plan)
        if code != 200:
            return res, code

        run_id = f"trig_loom_plan_{uuid.uuid4().hex[:8]}"
        skip_qa = bool(res.get("skip_qa_pause", False))
        event_payload = {
            "trigger_run_id": run_id,
            "action": "plan_submitted",
            "job_id": job_id,
            "skip_qa_pause": skip_qa,
            "edit_plan_summary": res.get("edit_plan_summary") or {},
            "triggered_by": "ai_studio_handoff",
            "triggered_at": datetime.now(MANILA_TZ).isoformat(),
        }
        _record_trigger_run(
            run_id=run_id,
            workflow_name=wf_status.get("workflow_name") or "Loom Studio",
            mode_label="plan_submitted (autopilot)" if skip_qa else "plan_submitted (blur QA)",
            target_summary=str((res.get("edit_plan_summary") or {}).get("output_stem") or job_id),
        )

        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async
        _dispatch_outbound_n8n_webhook_async(LOOM_STUDIO_TRIGGER_EVENT, event_payload)

        return {
            "status": "success",
            "job_id": job_id,
            "trigger_run_id": run_id,
            "action": "plan_submitted",
            "skip_qa_pause": skip_qa,
            "edit_plan_summary": res.get("edit_plan_summary"),
            "next_step": (
                "Full Autopilot active: Pure JSON workflow is now rendering 1080p video and saving directly to Admin Files Modal."
                if skip_qa
                else "Pure JSON workflow is generating Privacy Blur QA preview frames for Admin approval in Triggers Modal."
            ),
        }, 200

    payload, code = await run_in_threadpool(_submit_and_dispatch)
    return JSONResponse(payload, status_code=code)
