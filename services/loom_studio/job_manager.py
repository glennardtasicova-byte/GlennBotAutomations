"""Job Manager, Scoped AI Studio Handoff Tokens, Single-Render Worker Lock & Admin Files Vault Integration."""

from __future__ import annotations

import hmac
import importlib.util
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.config import MANILA_TZ
from core.database import db_load_kv_state, db_save_kv_state
from services.loom_studio.edit_plan_runner import (
    get_edit_plan_schema_guide,
    get_loom_agent_instructions,
    run_edit_plan,
    validate_edit_plan_dict,
)


LOOM_STUDIO_TRIGGER_EVENT = "trigger.loom_studio"
LOOM_STUDIO_WORKFLOW_CANONICAL_SLOT = "glennbot_loom_studio_video_editor"
LOOM_STUDIO_WORKFLOW_FILENAME = "Loom_Studio_AIStudio_Video_Editor_Workflow.json"
LOOM_STUDIO_JOBS_KV_KEY = "loom_studio_jobs_v1"

LOOM_HANDOFF_TOKEN_TTL_SECONDS = 7200  # 2 hours single-job scoped handoff token
LOOM_MAX_STORED_JOBS = 25
LOOM_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

LOOM_STUDIO_VOICE_OPTIONS = [
    {"id": "en-US-AndrewNeural", "label": "Andrew (US Male · Warm Tech Founder · Default)"},
    {"id": "en-US-AriaNeural", "label": "Aria (US Female · Crisp SaaS Narrator)"},
    {"id": "en-US-GuyNeural", "label": "Guy (US Male · Energetic Product Demo)"},
    {"id": "en-US-JennyNeural", "label": "Jenny (US Female · Friendly Walkthrough)"},
    {"id": "en-GB-RyanNeural", "label": "Ryan (UK Male · Executive Brief)"},
    {"id": "en-PH-JamesNeural", "label": "James (PH Male · Natural English)"},
]

_LOOM_JOBS_LOCK = threading.RLock()
_LOOM_RENDER_SEMAPHORE = threading.Semaphore(1)  # Strictly 1 heavy FFmpeg/OpenCV render at a time
_LOOM_JOBS_LOADED = False
_LOOM_JOBS: Dict[str, Dict[str, Any]] = {}

_LOOM_TMP_ROOT = Path(
    os.environ.get("LOOM_STUDIO_WORK_DIR")
    or (Path(__file__).resolve().parent.parent.parent / "loom_studio_jobs_cache")
)
_LOOM_BRAND_ASSETS_DIR = Path(__file__).resolve().parent / "brand_assets"


def _now_manila_iso() -> str:
    return datetime.now(MANILA_TZ).isoformat()


def _now_manila_label() -> str:
    return datetime.now(MANILA_TZ).strftime("%b %d, %H:%M:%S GMT+8")


def _safe_job_dir(job_id: str) -> Path:
    clean_id = "".join(ch for ch in str(job_id or "") if ch.isalnum() or ch in ("_", "-"))[:48]
    if not clean_id:
        raise ValueError("Invalid job_id.")
    _LOOM_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    target = (_LOOM_TMP_ROOT / clean_id).resolve()
    root_res = _LOOM_TMP_ROOT.resolve()
    if not str(target).startswith(str(root_res) + os.sep):
        raise ValueError("Invalid job workspace path.")
    return target


def check_loom_studio_runtime_deps() -> Dict[str, Any]:
    ffmpeg_ok = bool(shutil.which("ffmpeg"))
    ffprobe_ok = bool(shutil.which("ffprobe"))
    cv2_ok = importlib.util.find_spec("cv2") is not None
    numpy_ok = importlib.util.find_spec("numpy") is not None
    pil_ok = importlib.util.find_spec("PIL") is not None
    edge_tts_ok = importlib.util.find_spec("edge_tts") is not None
    whisper_ok = importlib.util.find_spec("faster_whisper") is not None

    missing_extract = []
    if not ffmpeg_ok:
        missing_extract.append("ffmpeg")
    if not ffprobe_ok:
        missing_extract.append("ffprobe")
    if not cv2_ok:
        missing_extract.append("opencv-python-headless")
    if not numpy_ok:
        missing_extract.append("numpy")

    missing_render = list(missing_extract)
    if not pil_ok:
        missing_render.append("Pillow")
    if not edge_tts_ok:
        missing_render.append("edge-tts")
    if not whisper_ok:
        missing_render.append("faster-whisper")

    return {
        "ffmpeg": ffmpeg_ok,
        "ffprobe": ffprobe_ok,
        "cv2": cv2_ok,
        "numpy": numpy_ok,
        "pillow": pil_ok,
        "edge_tts": edge_tts_ok,
        "faster_whisper": whisper_ok,
        "ready_for_extract": len(missing_extract) == 0,
        "ready_for_render": len(missing_render) == 0,
        "missing_extract": missing_extract,
        "missing_render": missing_render,
        "install_hint": "pip install opencv-python-headless numpy Pillow edge-tts faster-whisper",
    }


def _load_jobs_locked() -> None:
    global _LOOM_JOBS_LOADED
    if _LOOM_JOBS_LOADED:
        return
    try:
        saved = db_load_kv_state(LOOM_STUDIO_JOBS_KV_KEY)
        if isinstance(saved, dict) and isinstance(saved.get("jobs"), list):
            for item in saved["jobs"][:LOOM_MAX_STORED_JOBS]:
                if isinstance(item, dict) and item.get("job_id"):
                    _LOOM_JOBS[str(item["job_id"])] = dict(item)
    except Exception as exc:
        print(f"[LoomStudio] KV load warning: {exc}")
    _LOOM_JOBS_LOADED = True


def _persist_jobs_locked() -> None:
    try:
        ordered = sorted(
            _LOOM_JOBS.values(),
            key=lambda j: float(j.get("created_epoch") or 0.0),
            reverse=True,
        )[:LOOM_MAX_STORED_JOBS]
        keep_ids = {str(j["job_id"]) for j in ordered}
        for stale_id in list(_LOOM_JOBS.keys()):
            if stale_id not in keep_ids:
                _LOOM_JOBS.pop(stale_id, None)
        db_save_kv_state(
            LOOM_STUDIO_JOBS_KV_KEY,
            {"updated_at": _now_manila_iso(), "jobs": ordered},
        )
    except Exception as exc:
        print(f"[LoomStudio] KV persist warning: {exc}")


def _append_job_log_locked(job: Dict[str, Any], message: str, level: str = "info") -> None:
    logs = job.setdefault("logs", [])
    logs.append({
        "ts": datetime.now(MANILA_TZ).strftime("%H:%M:%S"),
        "level": level,
        "msg": str(message)[:400],
    })
    if len(logs) > 60:
        del logs[:-60]
    job["updated_at"] = _now_manila_iso()
    job["updated_label"] = _now_manila_label()


def build_magic_trigger_line(job_id: str, token: str, public_base_url: str) -> str:
    base = str(public_base_url or "").rstrip("/")
    handoff_url = f"{base}/api/v1/loom-studio/handoff/{job_id}?token={token}" if base else f"/api/v1/loom-studio/handoff/{job_id}?token={token}"
    return (
        f"LOOM_STUDIO_RUN job={job_id} handoff={handoff_url} "
        "— Read LOOM_STUDIO_AGENT.md, inspect the pixel-grid keyframes from the handoff URL, "
        "and POST edit_plan.json back to submit_plan_url."
    )


def build_polish_magic_trigger_line(
    job_id: str,
    token: str,
    public_base_url: str,
    polish_round: int = 1,
) -> str:
    base = str(public_base_url or "").rstrip("/")
    handoff_url = f"{base}/api/v1/loom-studio/handoff/{job_id}?token={token}" if base else f"/api/v1/loom-studio/handoff/{job_id}?token={token}"
    rnd = max(1, int(polish_round or 1))
    return (
        f"LOOM_STUDIO_POLISH job={job_id} round={rnd} handoff={handoff_url} "
        "— Read LOOM_STUDIO_AGENT.md (Post-Render Polish Mode), inspect rendered_audit_sheet_urls + "
        "previous_edit_plan + raw pixel-grid keyframes, fix any wrong clips/crops/popups/blurs, "
        "and POST the refined edit_plan.json back to submit_plan_url."
    )


def get_loom_studio_job_public_summary(job: Dict[str, Any], include_token: bool = False) -> Dict[str, Any]:
    out = {
        "job_id": job.get("job_id"),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "progress": int(job.get("progress") or 0),
        "status_text": job.get("status_text") or "",
        "source_file_id": job.get("source_file_id") or "",
        "source_filename": job.get("source_filename") or "",
        "source_size_human": job.get("source_size_human") or "",
        "edited_video_file_id": job.get("edited_video_file_id") or "",
        "edited_video_filename": job.get("edited_video_filename") or "",
        "mode": job.get("mode") or "pause_qa",
        "skip_qa_pause": bool(job.get("skip_qa_pause", False)),
        "voice": job.get("voice") or "en-US-AndrewNeural",
        "guidance": job.get("guidance") or "",
        "script_source": job.get("script_source") or "auto",
        "script_source_name": job.get("script_source_name") or "",
        "script_matched_count": int(job.get("script_matched_count") or 0),
        "handoff_mode": job.get("handoff_mode") or "initial",
        "polish_round": int(job.get("polish_round") or 0),
        "polish_feedback": job.get("polish_feedback") or "",
        "save_edit_plan_to_vault": bool(job.get("save_edit_plan_to_vault", True)),
        "video_info": job.get("video_info") or {},
        "keyframe_count": len(job.get("keyframes") or []),
        "contact_sheets": list(job.get("contact_sheets") or []),
        "qa_previews": list(job.get("qa_previews") or []),
        "qa_final": list(job.get("qa_final") or []),
        "audit_sheets": list(job.get("audit_sheets") or []),
        "audit_frames": list(job.get("audit_frames") or []),
        "has_edit_plan": bool(job.get("edit_plan")),
        "edit_plan_summary": job.get("edit_plan_summary") or {},
        "saved_vault_outputs": list(job.get("saved_vault_outputs") or []),
        "error": job.get("error") or "",
        "created_at": job.get("created_at") or "",
        "created_label": job.get("created_label") or "",
        "updated_label": job.get("updated_label") or "",
        "token_expires_epoch": float(job.get("token_expires_epoch") or 0.0),
        "token_active": bool(
            job.get("handoff_token")
            and not job.get("token_revoked")
            and time.time() < float(job.get("token_expires_epoch") or 0.0)
        ),
        "logs": list(job.get("logs") or [])[-20:],
    }
    if include_token and out["token_active"]:
        out["magic_trigger"] = job.get("magic_trigger") or ""
        out["handoff_url"] = job.get("handoff_url") or ""
    else:
        out["magic_trigger"] = ""
        out["handoff_url"] = ""
    return out


def list_loom_studio_jobs(limit: int = 12, include_active_token: bool = False) -> List[Dict[str, Any]]:
    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        ordered = sorted(
            _LOOM_JOBS.values(),
            key=lambda j: float(j.get("created_epoch") or 0.0),
            reverse=True,
        )[: max(1, min(limit, LOOM_MAX_STORED_JOBS))]
        return [get_loom_studio_job_public_summary(j, include_token=include_active_token) for j in ordered]


def get_loom_studio_job(job_id: str, include_token: bool = False) -> Optional[Dict[str, Any]]:
    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(str(job_id or "").strip())
        if not job:
            return None
        return get_loom_studio_job_public_summary(job, include_token=include_token)


def verify_loom_handoff_token(job_id: str, token: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Strictly verifies single-job expiring handoff token using constant-time comparison."""
    clean_id = str(job_id or "").strip()
    clean_tok = str(token or "").strip()
    if not clean_id or not clean_tok:
        return None, "Missing job_id or handoff token.", 401
    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(clean_id)
        if not job:
            return None, "Loom Studio job not found.", 404
        expected = str(job.get("handoff_token") or "")
        if not expected or job.get("token_revoked"):
            return None, "This Loom Studio handoff token has been revoked or completed.", 401
        if time.time() > float(job.get("token_expires_epoch") or 0.0):
            job["token_revoked"] = True
            _persist_jobs_locked()
            return None, "This Loom Studio handoff token has expired. Click Prepare in Triggers Modal to generate a fresh link.", 401
        if not hmac.compare_digest(clean_tok, expected):
            return None, "Invalid handoff token for this Loom Studio job.", 401
        return dict(job), None, 200


def resolve_safe_job_media_path(job_id: str, kind: str, filename: str) -> Optional[Path]:
    """Strictly confines media resolution inside the job's allowed working folder."""
    allowed_subdirs = {
        "keyframes": ("05_working_files", "inspect"),
        "qa_previews": ("05_working_files", "qa_previews"),
        "qa_final": ("05_working_files", "qa_final"),
    }
    rel_parts = allowed_subdirs.get(str(kind or "").strip().lower())
    if not rel_parts:
        return None
    safe_name = Path(str(filename or "")).name
    if not safe_name or safe_name in (".", "..") or safe_name != str(filename):
        return None
    if Path(safe_name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        return None
    try:
        base_dir = (_safe_job_dir(job_id) / rel_parts[0] / rel_parts[1]).resolve()
        target = (base_dir / safe_name).resolve()
    except Exception:
        return None
    if not str(target).startswith(str(base_dir) + os.sep):
        return None
    if not target.is_file():
        return None
    return target


def list_admin_vault_video_files() -> List[Dict[str, Any]]:
    """Lists video files stored in the Admin Files Modal (owner_scope == '')."""
    from routers.files_routes import _load_files_vault_store, _record_owner_scope, _format_file_size_human

    store = _load_files_vault_store(force_cloud=False)
    files = list(store.get("files") or [])
    videos: List[Dict[str, Any]] = []
    for rec in files:
        if not isinstance(rec, dict):
            continue
        if _record_owner_scope(rec) != "":
            continue
        fname = str(rec.get("filename") or rec.get("name") or "").strip()
        ctype = str(rec.get("content_type") or "").strip().lower()
        ext = Path(fname).suffix.lower()
        if ext not in LOOM_VIDEO_EXTENSIONS and not ctype.startswith("video/"):
            continue
        size_b = int(rec.get("size_bytes") or 0)
        videos.append({
            "file_id": str(rec.get("file_id") or "").strip(),
            "filename": fname or "video.mp4",
            "content_type": ctype or "video/mp4",
            "size_bytes": size_b,
            "size_human": str(rec.get("size_human") or _format_file_size_human(size_b)),
            "uploaded_at": str(rec.get("uploaded_at") or rec.get("updated_at") or ""),
            "notes": str(rec.get("notes") or "")[:140],
        })
    videos.sort(key=lambda v: v.get("uploaded_at") or "", reverse=True)
    return videos


def _stage_brand_assets(job_dir: Path) -> None:
    assets_dst = job_dir / "02_brand_assets"
    assets_dst.mkdir(parents=True, exist_ok=True)
    if _LOOM_BRAND_ASSETS_DIR.is_dir():
        for item in _LOOM_BRAND_ASSETS_DIR.iterdir():
            if item.is_file():
                dst = assets_dst / item.name
                if not dst.exists():
                    shutil.copy2(item, dst)


def _ensure_job_workspace_ready(job_dir: Path, job_snapshot: Dict[str, Any]) -> Tuple[bool, str]:
    """Self-healing workspace check: restores raw video from Admin Files Modal if wiped by service restart."""
    raw_dir = job_dir / "01_raw_video"
    plan_dir = job_dir / "04_captions_and_plan"
    raw_dir.mkdir(parents=True, exist_ok=True)
    plan_dir.mkdir(parents=True, exist_ok=True)
    _stage_brand_assets(job_dir)

    raw_name = Path(str(job_snapshot.get("source_filename") or "")).name
    if not raw_name:
        return False, "Missing source_filename on Loom Studio job."

    raw_path = raw_dir / raw_name
    if not raw_path.is_file() or raw_path.stat().st_size == 0:
        file_id = str(job_snapshot.get("source_file_id") or "").strip()
        if not file_id:
            return False, f"Raw video '{raw_name}' is missing on disk and source_file_id is unavailable."
        from routers.files_routes import read_vault_file_bytes_by_id, _record_owner_scope

        raw_bytes, file_rec = read_vault_file_bytes_by_id(file_id)
        if not file_rec or _record_owner_scope(file_rec) != "" or not raw_bytes:
            return False, (
                f"Raw video '{raw_name}' was not on disk and could not be restored from Admin Files Modal ({file_id})."
            )
        raw_path.write_bytes(raw_bytes)
        jid = str(job_snapshot.get("job_id") or "").strip()
        if jid:
            with _LOOM_JOBS_LOCK:
                live = _LOOM_JOBS.get(jid)
                if live:
                    _append_job_log_locked(
                        live,
                        f"Restored raw video '{raw_name}' from Admin Files Modal for render.",
                    )
                    _persist_jobs_locked()

    plan_obj = job_snapshot.get("edit_plan")
    plan_file = plan_dir / "edit_plan.json"
    if isinstance(plan_obj, dict) and not plan_file.is_file():
        plan_file.write_text(json.dumps(plan_obj, indent=2, ensure_ascii=False), encoding="utf-8")

    vinfo = job_snapshot.get("video_info")
    vinfo_file = plan_dir / "video_info.json"
    if isinstance(vinfo, dict) and vinfo and not vinfo_file.is_file():
        vinfo_file.write_text(json.dumps(vinfo, indent=2), encoding="utf-8")

    return True, ""


def create_or_extract_loom_job_sync(
    *,
    file_id: str,
    mode: str = "pause_qa",
    voice: str = "en-US-AndrewNeural",
    guidance: str = "",
    script_source: str = "auto",
    interval_sec: float = 2.5,
    save_edit_plan_to_vault: bool = True,
    public_base_url: str = "",
    job_id: str = "",
) -> Dict[str, Any]:
    """Atomic Phase-1 worker: reads raw video from Admin Files Modal, extracts pixel-grid keyframes, issues expiring handoff token."""
    from routers.files_routes import read_vault_file_bytes_by_id, _record_owner_scope, _format_file_size_human
    from services.loom_studio.script_context import load_script_context_for_loom_job

    clean_fid = str(file_id or "").strip()
    if not clean_fid:
        return {"status": "error", "http_status": 400, "message": "source_file_id is required."}

    deps = check_loom_studio_runtime_deps()
    if not deps["ready_for_extract"]:
        return {
            "status": "error",
            "http_status": 400,
            "missing_dependencies": deps["missing_extract"],
            "message": (
                f"Missing Loom Studio server dependencies: {', '.join(deps['missing_extract'])}. "
                f"Install on server: {deps['install_hint']} (plus system ffmpeg)."
            ),
        }

    raw_bytes, file_rec = read_vault_file_bytes_by_id(clean_fid)
    if not file_rec or _record_owner_scope(file_rec) != "":
        return {
            "status": "error",
            "http_status": 404,
            "message": f"Video file '{clean_fid}' was not found in the Admin Files Modal.",
        }
    if not raw_bytes:
        return {
            "status": "error",
            "http_status": 404,
            "message": f"Could not load binary bytes for Admin Files Modal file '{clean_fid}'.",
        }

    src_fname = Path(str(file_rec.get("filename") or file_rec.get("name") or f"{clean_fid}.mp4")).name
    if Path(src_fname).suffix.lower() not in LOOM_VIDEO_EXTENSIONS:
        src_fname = f"{Path(src_fname).stem}.mp4"

    jid = str(job_id or "").strip() or f"loom_{uuid.uuid4().hex[:10]}"
    job_dir = _safe_job_dir(jid)
    raw_dir = job_dir / "01_raw_video"
    inspect_dir = job_dir / "05_working_files" / "inspect"
    plan_dir = job_dir / "04_captions_and_plan"
    raw_dir.mkdir(parents=True, exist_ok=True)
    inspect_dir.mkdir(parents=True, exist_ok=True)
    plan_dir.mkdir(parents=True, exist_ok=True)
    _stage_brand_assets(job_dir)

    raw_video_path = raw_dir / src_fname
    raw_video_path.write_bytes(raw_bytes)

    clean_mode = "full_autopilot" if str(mode or "").strip().lower() in ("full_autopilot", "autopilot", "skip_qa") else "pause_qa"
    skip_qa = clean_mode == "full_autopilot"
    token = f"lt_{secrets.token_urlsafe(24)}"
    expires_epoch = time.time() + LOOM_HANDOFF_TOKEN_TTL_SECONDS
    base_url = str(public_base_url or "").rstrip("/")
    handoff_url = f"{base_url}/api/v1/loom-studio/handoff/{jid}?token={token}" if base_url else f"/api/v1/loom-studio/handoff/{jid}?token={token}"
    magic_trigger = build_magic_trigger_line(jid, token, base_url)

    clean_script_source = str(script_source or "auto").strip() or "auto"
    script_ctx = load_script_context_for_loom_job(
        script_source=clean_script_source,
        source_filename=src_fname,
        guidance=str(guidance or "").strip()[:2000],
    )

    job_obj: Dict[str, Any] = {
        "job_id": jid,
        "status": "extracting",
        "stage": "analyze",
        "progress": 15,
        "status_text": f"Probing {src_fname} and extracting pixel-grid keyframes...",
        "source_file_id": clean_fid,
        "source_filename": src_fname,
        "source_size_bytes": len(raw_bytes),
        "source_size_human": _format_file_size_human(len(raw_bytes)),
        "mode": clean_mode,
        "skip_qa_pause": skip_qa,
        "voice": str(voice or "en-US-AndrewNeural").strip(),
        "guidance": str(guidance or "").strip()[:2000],
        "script_source": clean_script_source,
        "script_source_name": (script_ctx or {}).get("source_name") or "",
        "script_matched_count": int((script_ctx or {}).get("matched_count") or 0),
        "script_context": script_ctx,
        "save_edit_plan_to_vault": bool(save_edit_plan_to_vault),
        "public_base_url": base_url,
        "handoff_token": token,
        "token_expires_epoch": expires_epoch,
        "token_revoked": False,
        "handoff_url": handoff_url,
        "magic_trigger": magic_trigger,
        "video_info": {},
        "keyframes": [],
        "contact_sheets": [],
        "qa_previews": [],
        "qa_final": [],
        "edit_plan": None,
        "edit_plan_summary": {},
        "saved_vault_outputs": [],
        "error": "",
        "created_epoch": time.time(),
        "created_at": _now_manila_iso(),
        "created_label": _now_manila_label(),
        "updated_at": _now_manila_iso(),
        "updated_label": _now_manila_label(),
        "logs": [],
    }
    _append_job_log_locked(job_obj, f"Loaded {src_fname} ({job_obj['source_size_human']}) from Admin Files Modal ({clean_fid}).")
    if script_ctx:
        _append_job_log_locked(
            job_obj,
            f"Attached Knowledge Base '{script_ctx['source_name']}' ({script_ctx['matched_count']} matched rows / {script_ctx['total_rows']} total) for AI Studio concept grounding.",
        )
    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        _LOOM_JOBS[jid] = job_obj
        _persist_jobs_locked()

    try:
        from services.loom_studio import analyze_video as av

        meta = av.probe_video(raw_video_path)
        interval_val = max(1.0, min(float(interval_sec or 2.5), 10.0))
        frames = av.sample_keyframes(raw_video_path, inspect_dir, interval_sec=interval_val, max_grid_frames=60)
        sheets = sorted([p.name for p in inspect_dir.glob("inspect_sheet_*.png")])
        meta["sampled_frame_count"] = len(frames)
        (plan_dir / "video_info.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

        with _LOOM_JOBS_LOCK:
            job = _LOOM_JOBS[jid]
            job["video_info"] = meta
            job["keyframes"] = frames
            job["contact_sheets"] = sheets
            job["status"] = "awaiting_plan"
            job["stage"] = "handoff"
            job["progress"] = 35
            job["status_text"] = (
                f"Extracted {len(frames)} pixel-grid keyframes ({meta['width']}x{meta['height']}, {meta['duration_sec']:.1f}s). "
                "Copy the 1-line Magic Trigger into AI Studio."
            )
            _append_job_log_locked(job, job["status_text"], level="success")
            _persist_jobs_locked()
            summary = get_loom_studio_job_public_summary(job, include_token=True)

        return {
            "status": "success",
            "job_id": jid,
            "job": summary,
            "magic_trigger": magic_trigger,
            "handoff_url": handoff_url,
            "keyframe_count": len(frames),
            "video_info": meta,
            "skip_qa_pause": skip_qa,
        }
    except Exception as exc:
        with _LOOM_JOBS_LOCK:
            job = _LOOM_JOBS.get(jid)
            if job:
                job["status"] = "error"
                job["error"] = str(exc)[:400]
                job["status_text"] = f"Keyframe extraction failed: {str(exc)[:220]}"
                _append_job_log_locked(job, job["status_text"], level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": jid, "message": f"Keyframe extraction failed: {exc}"}


def get_loom_handoff_payload_sync(job_id: str, token: str, request_base_url: str = "") -> Tuple[Dict[str, Any], int]:
    job, err, code = verify_loom_handoff_token(job_id, token)
    if err or not job:
        return {"status": "error", "message": err or "Unauthorized"}, code

    base = str(request_base_url or job.get("public_base_url") or "").rstrip("/")
    prefix = f"{base}/api/v1/loom-studio/handoff/{job_id}" if base else f"/api/v1/loom-studio/handoff/{job_id}"
    submit_url = f"{prefix}/plan?token={token}"

    contact_sheet_urls = [f"{prefix}/keyframes/{name}?token={token}" for name in (job.get("contact_sheets") or [])]
    keyframe_urls = [f"{prefix}/keyframes/{name}?token={token}" for name in (job.get("keyframes") or [])]
    audit_sheet_urls = [f"{prefix}/audit/{name}?token={token}" for name in (job.get("audit_sheets") or [])]
    audit_frame_urls = [f"{prefix}/audit/{name}?token={token}" for name in (job.get("audit_frames") or [])]

    h_mode = str(job.get("handoff_mode") or "initial").strip().lower()
    p_round = int(job.get("polish_round") or 0)
    p_feedback = str(job.get("polish_feedback") or "").strip()

    # Refresh live Script.xlsx context if enabled so edits to Script.xlsx apply immediately
    script_source_val = str(job.get("script_source") or "auto").strip()
    script_ctx = job.get("script_context")
    try:
        from services.loom_studio.script_context import load_script_context_for_loom_job

        fresh_ctx = load_script_context_for_loom_job(
            script_source=script_source_val,
            source_filename=str(job.get("source_filename") or ""),
            guidance=f"{job.get('guidance') or ''} {p_feedback}".strip(),
        )
        if fresh_ctx is not None:
            script_ctx = fresh_ctx
        elif script_source_val.lower() in ("none", "off", "disabled", "false", "0"):
            script_ctx = None
    except Exception:
        pass

    payload: Dict[str, Any] = {
        "status": "success",
        "job_id": job_id,
        "job_status": job.get("status"),
        "handoff_mode": h_mode,
        "polish_round": p_round,
        "polish_feedback": p_feedback,
        "source_filename": job.get("source_filename"),
        "edited_video_file_id": job.get("edited_video_file_id") or "",
        "edited_video_filename": job.get("edited_video_filename") or "",
        "mode": job.get("mode"),
        "skip_qa_pause": bool(job.get("skip_qa_pause", False)),
        "voice": job.get("voice") or "en-US-AndrewNeural",
        "guidance": job.get("guidance") or "",
        "script_source": script_source_val,
        "script_context": script_ctx,
        "video_info": job.get("video_info") or {},
        "contact_sheet_urls": contact_sheet_urls,
        "keyframe_urls": keyframe_urls,
        "rendered_audit_sheet_urls": audit_sheet_urls,
        "rendered_audit_frame_urls": audit_frame_urls,
        "submit_plan_url": submit_url,
        "agent_instructions": get_loom_agent_instructions(
            job_id,
            submit_url,
            handoff_mode=h_mode,
            polish_round=p_round,
            polish_feedback=p_feedback,
            has_script_context=bool(script_ctx),
            script_source_name=(script_ctx or {}).get("source_name") or "",
        ),
        "edit_plan_schema_example": get_edit_plan_schema_guide(),
    }
    if isinstance(job.get("edit_plan"), dict):
        payload["previous_edit_plan"] = job.get("edit_plan")
    return payload, 200


def submit_loom_edit_plan_sync(
    job_id: str,
    token: str,
    raw_plan: Any,
) -> Tuple[Dict[str, Any], int]:
    """Validates and stores AI Studio's edit_plan.json on the job (caller then dispatches Pure JSON workflow)."""
    job, err, code = verify_loom_handoff_token(job_id, token)
    if err or not job:
        return {"status": "error", "message": err or "Unauthorized"}, code

    default_stem = Path(str(job.get("source_filename") or "Loom_Demo")).stem + "_Polished"
    normalized, val_errors = validate_edit_plan_dict(
        raw_plan=raw_plan,
        video_info=job.get("video_info"),
        default_voice=str(job.get("voice") or "en-US-AndrewNeural"),
        default_output_stem=default_stem,
    )
    if val_errors or not normalized:
        return {
            "status": "error",
            "message": "Invalid edit_plan.json payload.",
            "validation_errors": val_errors,
        }, 400

    job_dir = _safe_job_dir(job_id)
    plan_dir = job_dir / "04_captions_and_plan"
    plan_dir.mkdir(parents=True, exist_ok=True)
    (plan_dir / "edit_plan.json").write_text(json.dumps(normalized, indent=2, ensure_ascii=False), encoding="utf-8")

    total_clips = sum(len(b.get("clips") or []) for ch in normalized["chapters"] for b in ch.get("beats") or [])
    total_blurs = sum(len(c.get("blurs") or []) for ch in normalized["chapters"] for b in ch.get("beats") or [] for c in b.get("clips") or [])
    plan_summary = {
        "output_stem": normalized["output_stem"],
        "voice": normalized["voice"],
        "chapter_count": len(normalized["chapters"]),
        "clip_count": total_clips,
        "blur_box_count": total_blurs,
    }

    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        live_job = _LOOM_JOBS.get(job_id)
        if not live_job:
            return {"status": "error", "message": "Job disappeared."}, 404
        live_job["edit_plan"] = normalized
        live_job["edit_plan_summary"] = plan_summary
        live_job["status"] = "plan_received"
        live_job["stage"] = "storyboard"
        live_job["progress"] = 48
        live_job["error"] = ""
        live_job["status_text"] = (
            f"Received edit_plan.json from AI Studio ({plan_summary['chapter_count']} chapters, "
            f"{plan_summary['clip_count']} clips, {plan_summary['blur_box_count']} blur boxes). Dispatching Pure JSON workflow..."
        )
        _append_job_log_locked(live_job, live_job["status_text"], level="success")
        _persist_jobs_locked()
        skip_qa = bool(live_job.get("skip_qa_pause", False))

    return {
        "status": "success",
        "job_id": job_id,
        "skip_qa_pause": skip_qa,
        "edit_plan_summary": plan_summary,
    }, 200


def render_loom_qa_previews_sync(job_id: str) -> Dict[str, Any]:
    """Atomic Phase-2A worker: renders Privacy Blur QA preview PNGs so Admin can verify before full 1080p render."""
    deps = check_loom_studio_runtime_deps()
    if not deps["ready_for_render"]:
        return {
            "status": "error",
            "http_status": 400,
            "missing_dependencies": deps["missing_render"],
            "message": f"Missing render dependencies: {', '.join(deps['missing_render'])}. Run: {deps['install_hint']}",
        }

    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(str(job_id or "").strip())
        if not job:
            return {"status": "error", "http_status": 404, "message": f"Loom Studio job '{job_id}' not found."}
        plan = job.get("edit_plan")
        raw_name = str(job.get("source_filename") or "")
        if not plan:
            return {"status": "error", "http_status": 400, "message": "No edit_plan.json has been submitted for this job yet."}
        job["status"] = "rendering_qa"
        job["stage"] = "preview_qa"
        job["progress"] = 54
        job["status_text"] = "Generating Privacy Blur QA preview frames..."
        _append_job_log_locked(job, job["status_text"])
        _persist_jobs_locked()
        job_snapshot = dict(job)

    job_dir = _safe_job_dir(job_id)
    ok_stage, stage_err = _ensure_job_workspace_ready(job_dir, job_snapshot)
    if not ok_stage:
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS.get(job_id)
            if live:
                live["status"] = "error"
                live["error"] = stage_err[:400]
                live["status_text"] = f"QA Preview render failed: {stage_err[:220]}"
                _append_job_log_locked(live, live["status_text"], level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": job_id, "message": f"QA Preview failed: {stage_err}"}

    acquired = _LOOM_RENDER_SEMAPHORE.acquire(timeout=300)
    if not acquired:
        return {"status": "error", "http_status": 503, "message": "Another Loom Studio render is currently busy. Please retry shortly."}
    try:
        res = run_edit_plan(job_dir, raw_name, plan, preview_only=True)
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS[job_id]
            live["qa_previews"] = list(res.get("qa_previews") or [])
            live["status"] = "awaiting_qa_approval"
            live["stage"] = "preview_qa"
            live["progress"] = 60
            live["status_text"] = (
                f"Privacy Blur QA ready ({len(live['qa_previews'])} preview frames). "
                "Review blurs in Triggers Modal, then click Approve & Render 1080p."
            )
            _append_job_log_locked(live, live["status_text"], level="success")
            _persist_jobs_locked()
            summary = get_loom_studio_job_public_summary(live, include_token=True)
        return {
            "status": "success",
            "job_id": job_id,
            "qa_previews": res.get("qa_previews") or [],
            "job": summary,
        }
    except Exception as exc:
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS.get(job_id)
            if live:
                live["status"] = "error"
                live["error"] = str(exc)[:400]
                live["status_text"] = f"QA Preview render failed: {str(exc)[:220]}"
                _append_job_log_locked(live, live["status_text"], level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": job_id, "message": f"QA Preview failed: {exc}"}
    finally:
        _LOOM_RENDER_SEMAPHORE.release()


def render_loom_final_video_sync(job_id: str) -> Dict[str, Any]:
    """Atomic Phase-3 worker: renders full 1920x1080@30fps MP4 + SRT + Thumbnail using shared loom_engine."""
    deps = check_loom_studio_runtime_deps()
    if not deps["ready_for_render"]:
        return {
            "status": "error",
            "http_status": 400,
            "missing_dependencies": deps["missing_render"],
            "message": f"Missing render dependencies: {', '.join(deps['missing_render'])}. Run: {deps['install_hint']}",
        }

    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(str(job_id or "").strip())
        if not job:
            return {"status": "error", "http_status": 404, "message": f"Loom Studio job '{job_id}' not found."}
        plan = job.get("edit_plan")
        raw_name = str(job.get("source_filename") or "")
        if not plan:
            return {"status": "error", "http_status": 400, "message": "No edit_plan.json found for this job."}
        job["status"] = "rendering_final"
        job["stage"] = "render"
        job["progress"] = 70
        job["status_text"] = "Rendering 1920x1080 @ 30fps studio video, captions & -14 LUFS audio..."
        _append_job_log_locked(job, job["status_text"])
        _persist_jobs_locked()
        job_snapshot = dict(job)

    job_dir = _safe_job_dir(job_id)
    ok_stage, stage_err = _ensure_job_workspace_ready(job_dir, job_snapshot)
    if not ok_stage:
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS.get(job_id)
            if live:
                live["status"] = "error"
                live["error"] = stage_err[:400]
                live["status_text"] = f"1080p render failed: {stage_err[:220]}"
                _append_job_log_locked(live, live["status_text"], level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": job_id, "message": f"1080p render failed: {stage_err}"}

    acquired = _LOOM_RENDER_SEMAPHORE.acquire(timeout=600)
    if not acquired:
        return {"status": "error", "http_status": 503, "message": "Loom Studio render queue is busy. Please retry."}
    try:
        res = run_edit_plan(job_dir, raw_name, plan, preview_only=False)
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS[job_id]
            live["render_result"] = res
            live["qa_final"] = list(res.get("qa_final") or [])
            live["stage"] = "audit"
            live["progress"] = 90
            live["status_text"] = "1080p render complete! Saving outputs to Admin Files Modal..."
            _append_job_log_locked(live, live["status_text"], level="success")
            _persist_jobs_locked()
        return {
            "status": "success",
            "job_id": job_id,
            "output_stem": res.get("output_stem"),
            "mp4_ready": bool(res.get("mp4_path")),
            "srt_ready": bool(res.get("srt_path")),
            "thumbnail_ready": bool(res.get("thumbnail_path")),
        }
    except Exception as exc:
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS.get(job_id)
            if live:
                live["status"] = "error"
                live["error"] = str(exc)[:400]
                live["status_text"] = f"1080p render failed: {str(exc)[:220]}"
                _append_job_log_locked(live, live["status_text"], level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": job_id, "message": f"1080p render failed: {exc}"}
    finally:
        _LOOM_RENDER_SEMAPHORE.release()


def _cleanup_heavy_job_temp_artifacts(job_dir: Path, keep_audit_assets: bool = True) -> None:
    """Frees large MP4/WAV temp artifacts while optionally keeping tiny audit/inspect PNGs for instant AI polishing."""
    if not job_dir.exists():
        return
    if not keep_audit_assets:
        shutil.rmtree(job_dir, ignore_errors=True)
        return
    for heavy_sub in (
        job_dir / "01_raw_video",
        job_dir / "06_final_output",
        job_dir / "05_working_files" / "chapters",
        job_dir / "05_working_files" / "audio",
        job_dir / "05_working_files" / "qa_previews",
    ):
        if heavy_sub.exists():
            shutil.rmtree(heavy_sub, ignore_errors=True)
    wf_dir = job_dir / "05_working_files"
    if wf_dir.is_dir():
        for item in wf_dir.iterdir():
            if item.is_file() and item.suffix.lower() in (".mp4", ".wav", ".mkv", ".mov", ".tmp"):
                item.unlink(missing_ok=True)


def save_loom_outputs_to_vault_sync(job_id: str, cleanup_temp: bool = True) -> Dict[str, Any]:
    """Atomic Phase-4 worker: saves rendered MP4, SRT, Thumbnail (+ optional edit_plan.json) to Admin Files Modal, auto-deletes replaced previous outputs, extracts post-render audit frames, and rotates to a fresh 1-Line Polish Magic Trigger."""
    from routers.files_routes import save_uploaded_bytes_to_files_vault, _delete_vault_file_internal

    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(str(job_id or "").strip())
        if not job:
            return {"status": "error", "http_status": 404, "message": f"Loom Studio job '{job_id}' not found."}
        render_res = dict(job.get("render_result") or {})
        save_plan_flag = bool(job.get("save_edit_plan_to_vault", True))
        src_fname = str(job.get("source_filename") or "")
        source_fid = str(job.get("source_file_id") or "").strip()
        previous_outputs = list(job.get("saved_vault_outputs") or [])
        prev_edited_fid = str(job.get("edited_video_file_id") or "").strip()
        base_url = str(job.get("public_base_url") or "").rstrip("/")
        next_polish_round = int(job.get("polish_round") or 0) + 1

    job_dir = _safe_job_dir(job_id)
    stem = str(render_res.get("output_stem") or (job.get("edit_plan") or {}).get("output_stem") or f"Loom_{job_id}")

    candidates: List[Tuple[str, Path, str, str]] = []
    mp4_p = Path(render_res.get("mp4_path") or (job_dir / "06_final_output" / f"{stem}.mp4"))
    srt_p = Path(render_res.get("srt_path") or (job_dir / "06_final_output" / f"{stem}.srt"))
    thumb_p = Path(render_res.get("thumbnail_path") or (job_dir / "06_final_output" / "thumbnail.png"))
    plan_p = job_dir / "04_captions_and_plan" / "edit_plan.json"

    if mp4_p.is_file():
        candidates.append(("video", mp4_p, f"{stem}.mp4", "video/mp4"))
    if srt_p.is_file():
        candidates.append(("captions", srt_p, f"{stem}.srt", "application/x-subrip"))
    if thumb_p.is_file():
        candidates.append(("thumbnail", thumb_p, f"{stem}_thumbnail.png", "image/png"))
    if save_plan_flag and plan_p.is_file():
        candidates.append(("edit_plan", plan_p, f"{stem}_edit_plan.json", "application/json"))

    if not candidates:
        return {"status": "error", "http_status": 400, "message": "No rendered Loom Studio output files found to save."}

    saved_outputs: List[Dict[str, Any]] = []
    edited_video_file_id = ""
    edited_video_filename = ""
    for role, fpath, out_name, ctype in candidates:
        fbytes = fpath.read_bytes()
        vault_res = save_uploaded_bytes_to_files_vault(
            filename=out_name,
            file_bytes=fbytes,
            content_type=ctype,
            notes=f"Loom Studio ({job_id}) rendered from {src_fname}",
            owner_scope="",
        )
        rec = (vault_res or {}).get("record") or {}
        fid = str(rec.get("file_id") or "")
        saved_name = str(rec.get("filename") or out_name)
        if role == "video" and fid:
            edited_video_file_id = fid
            edited_video_filename = saved_name
        saved_outputs.append({
            "role": role,
            "file_id": fid,
            "filename": saved_name,
            "size_human": str(rec.get("size_human") or ""),
            "stream_url": f"/api/files/{fid}/stream" if fid else "",
            "download_url": f"/api/files/{fid}/download" if fid else "",
        })

    # Auto-delete superseded outputs from previous render/polish rounds ONLY after the new revision is safely saved
    new_fids = {str(item.get("file_id") or "").strip() for item in saved_outputs if item.get("file_id")}
    old_candidate_fids: List[str] = []
    for old_item in previous_outputs:
        if isinstance(old_item, dict):
            ofid = str(old_item.get("file_id") or "").strip()
            if ofid and ofid not in old_candidate_fids:
                old_candidate_fids.append(ofid)
    if prev_edited_fid and prev_edited_fid not in old_candidate_fids:
        old_candidate_fids.append(prev_edited_fid)

    deleted_previous_fids: List[str] = []
    for ofid in old_candidate_fids:
        if not ofid or ofid == source_fid or ofid in new_fids:
            continue
        try:
            del_res = _delete_vault_file_internal(ofid)
            if isinstance(del_res, dict) and (del_res.get("deleted") or del_res.get("status") == "success"):
                deleted_previous_fids.append(ofid)
        except Exception as del_exc:
            print(f"[LoomStudio] Previous output cleanup warning ({job_id}, {ofid}): {del_exc}")

    # Post-render self-audit: extract 16 labeled frames + 4x4 contact sheet from finished MP4 before cleaning heavy temp
    audit_frames: List[str] = []
    audit_sheets: List[str] = []
    if mp4_p.is_file():
        try:
            from services.loom_studio import analyze_video as av

            audit_dir = job_dir / "05_working_files" / "qa_final"
            audit_res = av.extract_rendered_audit_frames(mp4_p, audit_dir, num_frames=16)
            audit_frames = list(audit_res.get("frames") or [])
            audit_sheets = list(audit_res.get("sheets") or [])
        except Exception as audit_exc:
            print(f"[LoomStudio] Post-render audit frame extraction note ({job_id}): {audit_exc}")

    if cleanup_temp and job_dir.exists():
        # Keep tiny audit PNGs only when real rendered audit frames were extracted; otherwise clean whole job folder
        _cleanup_heavy_job_temp_artifacts(job_dir, keep_audit_assets=bool(audit_sheets or audit_frames))

    # Rotate token: immediately invalidate previous token & mint a fresh Post-Render Polish token if audit succeeded
    new_polish_token = f"lt_{secrets.token_urlsafe(24)}" if (audit_sheets or audit_frames) else ""
    new_polish_expires = (time.time() + LOOM_HANDOFF_TOKEN_TTL_SECONDS) if new_polish_token else 0.0
    new_polish_handoff_url = (
        (f"{base_url}/api/v1/loom-studio/handoff/{job_id}?token={new_polish_token}" if base_url else f"/api/v1/loom-studio/handoff/{job_id}?token={new_polish_token}")
        if new_polish_token else ""
    )
    new_polish_trigger = (
        build_polish_magic_trigger_line(job_id, new_polish_token, base_url, polish_round=next_polish_round)
        if new_polish_token else ""
    )

    with _LOOM_JOBS_LOCK:
        live = _LOOM_JOBS[job_id]
        live["saved_vault_outputs"] = saved_outputs
        if edited_video_file_id:
            live["edited_video_file_id"] = edited_video_file_id
            live["edited_video_filename"] = edited_video_filename
        if audit_frames:
            live["audit_frames"] = audit_frames
            live["qa_final"] = audit_frames
        if audit_sheets:
            live["audit_sheets"] = audit_sheets

        if new_polish_token:
            live["handoff_mode"] = "polish"
            live["polish_round"] = next_polish_round
            live["handoff_token"] = new_polish_token
            live["token_expires_epoch"] = new_polish_expires
            live["token_revoked"] = False
            live["handoff_url"] = new_polish_handoff_url
            live["magic_trigger"] = new_polish_trigger
        else:
            live["token_revoked"] = True

        live["status"] = "completed"
        live["stage"] = "completed"
        live["progress"] = 100
        replaced_note = (
            f" Auto-deleted {len(deleted_previous_fids)} previous output file(s)."
            if deleted_previous_fids else ""
        )
        if new_polish_trigger:
            live["status_text"] = (
                f"Completed! Saved {len(saved_outputs)} file(s) to Admin Files Modal & extracted {len(audit_frames)} post-render audit frames.{replaced_note} "
                "Watch the video — if anything still needs revising, copy the new 1-Line Polish Magic Trigger below for AI Studio."
            )
        else:
            live["status_text"] = (
                f"Completed! Saved {len(saved_outputs)} file(s) straight into Admin Files Modal and cleaned temp workspace.{replaced_note}"
            )
        _append_job_log_locked(live, live["status_text"], level="success")
        _persist_jobs_locked()
        summary = get_loom_studio_job_public_summary(live, include_token=bool(new_polish_token))

    return {
        "status": "success",
        "job_id": job_id,
        "saved_count": len(saved_outputs),
        "saved_vault_outputs": saved_outputs,
        "replaced_previous_count": len(deleted_previous_fids),
        "replaced_previous_file_ids": deleted_previous_fids,
        "audit_sheets": audit_sheets,
        "audit_frames": audit_frames,
        "polish_magic_trigger": new_polish_trigger,
        "temp_cleaned": bool(cleanup_temp),
        "job": summary,
    }


def prepare_loom_polish_round_sync(
    *,
    job_id: str,
    polish_feedback: str = "",
    mode: str = "",
    public_base_url: str = "",
) -> Dict[str, Any]:
    """Atomic Phase-5 worker: reads the finished edited video + raw source from Admin Files Modal, extracts audit sheets & keyframes if needed, and mints a fresh 1-Line Polish Magic Trigger."""
    from routers.files_routes import read_vault_file_bytes_by_id, _record_owner_scope

    clean_jid = str(job_id or "").strip()
    if not clean_jid:
        return {"status": "error", "http_status": 400, "message": "job_id is required."}

    deps = check_loom_studio_runtime_deps()
    if not deps["ready_for_extract"]:
        return {
            "status": "error",
            "http_status": 400,
            "missing_dependencies": deps["missing_extract"],
            "message": f"Missing Loom Studio server dependencies: {', '.join(deps['missing_extract'])}.",
        }

    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(clean_jid)
        if not job:
            return {"status": "error", "http_status": 404, "message": f"Loom Studio job '{clean_jid}' not found."}
        job_snap = dict(job)

    edited_fid = str(job_snap.get("edited_video_file_id") or "").strip()
    if not edited_fid:
        for item in (job_snap.get("saved_vault_outputs") or []):
            if isinstance(item, dict) and item.get("role") == "video" and item.get("file_id"):
                edited_fid = str(item["file_id"]).strip()
                break
    if not edited_fid:
        return {
            "status": "error",
            "http_status": 400,
            "message": "No rendered edited video was found on this job yet. Complete a 1080p render first.",
        }

    job_dir = _safe_job_dir(clean_jid)
    audit_dir = job_dir / "05_working_files" / "qa_final"
    inspect_dir = job_dir / "05_working_files" / "inspect"
    audit_dir.mkdir(parents=True, exist_ok=True)
    inspect_dir.mkdir(parents=True, exist_ok=True)

    try:
        # 1) Ensure rendered edited video audit frames + 4x4 contact sheet exist
        existing_audit_sheets = sorted([p.name for p in audit_dir.glob("audit_sheet_*.png")])
        existing_audit_frames = sorted([p.name for p in audit_dir.glob("audit_[0-9][0-9]_*.png")])
        if not existing_audit_sheets or not existing_audit_frames:
            from services.loom_studio import analyze_video as av

            ed_bytes, ed_rec = read_vault_file_bytes_by_id(edited_fid)
            if not ed_rec or _record_owner_scope(ed_rec) != "" or not ed_bytes:
                return {
                    "status": "error",
                    "http_status": 404,
                    "message": f"Could not load edited video '{edited_fid}' from Admin Files Modal for post-render audit.",
                }
            tmp_ed = job_dir / "05_working_files" / "_tmp_audit_edited.mp4"
            tmp_ed.parent.mkdir(parents=True, exist_ok=True)
            tmp_ed.write_bytes(ed_bytes)
            try:
                audit_res = av.extract_rendered_audit_frames(tmp_ed, audit_dir, num_frames=16)
                existing_audit_frames = list(audit_res.get("frames") or [])
                existing_audit_sheets = list(audit_res.get("sheets") or [])
            finally:
                tmp_ed.unlink(missing_ok=True)

        # 2) Ensure raw source pixel-grid keyframes exist so AI Studio can pick exact replacement timestamps/blurs
        existing_kf_sheets = sorted([p.name for p in inspect_dir.glob("inspect_sheet_*.png")])
        existing_kfs = sorted([p.name for p in inspect_dir.glob("frame_*.png")])
        if not existing_kf_sheets or not existing_kfs:
            from services.loom_studio import analyze_video as av

            src_fid = str(job_snap.get("source_file_id") or "").strip()
            if src_fid:
                raw_bytes, raw_rec = read_vault_file_bytes_by_id(src_fid)
                if raw_rec and _record_owner_scope(raw_rec) == "" and raw_bytes:
                    tmp_raw = job_dir / "05_working_files" / "_tmp_audit_raw.mp4"
                    tmp_raw.write_bytes(raw_bytes)
                    try:
                        existing_kfs = av.sample_keyframes(tmp_raw, inspect_dir, interval_sec=2.5, max_grid_frames=60)
                        existing_kf_sheets = sorted([p.name for p in inspect_dir.glob("inspect_sheet_*.png")])
                    finally:
                        tmp_raw.unlink(missing_ok=True)

        base_url = str(public_base_url or job_snap.get("public_base_url") or "").rstrip("/")
        next_round = int(job_snap.get("polish_round") or 0) + 1
        token = f"lt_{secrets.token_urlsafe(24)}"
        expires_epoch = time.time() + LOOM_HANDOFF_TOKEN_TTL_SECONDS
        handoff_url = f"{base_url}/api/v1/loom-studio/handoff/{clean_jid}?token={token}" if base_url else f"/api/v1/loom-studio/handoff/{clean_jid}?token={token}"
        polish_trigger = build_polish_magic_trigger_line(clean_jid, token, base_url, polish_round=next_round)
        clean_fb = str(polish_feedback or "").strip()[:2000]

        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS[clean_jid]
            if base_url:
                live["public_base_url"] = base_url
            req_mode = str(mode or "").strip().lower()
            if req_mode == "pause_qa":
                live["mode"] = "pause_qa"
                live["skip_qa_pause"] = False
            else:
                # Default polish passes to direct 1080p re-render -> replace old outputs -> fresh post-render audit
                live["mode"] = "full_autopilot"
                live["skip_qa_pause"] = True
            live["edited_video_file_id"] = edited_fid
            live["audit_sheets"] = existing_audit_sheets
            live["audit_frames"] = existing_audit_frames
            live["qa_final"] = existing_audit_frames
            if existing_kfs:
                live["keyframes"] = existing_kfs
            if existing_kf_sheets:
                live["contact_sheets"] = existing_kf_sheets
            live["handoff_mode"] = "polish"
            live["polish_round"] = next_round
            live["polish_feedback"] = clean_fb
            live["handoff_token"] = token
            live["token_expires_epoch"] = expires_epoch
            live["token_revoked"] = False
            live["handoff_url"] = handoff_url
            live["magic_trigger"] = polish_trigger
            live["status"] = "awaiting_polish_plan"
            live["stage"] = "polish_handoff"
            live["progress"] = 35
            live["error"] = ""
            live["status_text"] = (
                f"Polish Round #{next_round} ready ({len(existing_audit_frames)} edited-video audit frames + {len(live.get('keyframes') or [])} raw keyframes). "
                "Copy the 1-Line Polish Magic Trigger below into AI Studio to audit & refine edit_plan.json."
            )
            _append_job_log_locked(live, live["status_text"], level="success")
            _persist_jobs_locked()
            summary = get_loom_studio_job_public_summary(live, include_token=True)

        return {
            "status": "success",
            "job_id": clean_jid,
            "polish_round": next_round,
            "audit_frame_count": len(existing_audit_frames),
            "audit_sheets": existing_audit_sheets,
            "magic_trigger": polish_trigger,
            "handoff_url": handoff_url,
            "job": summary,
        }
    except Exception as exc:
        with _LOOM_JOBS_LOCK:
            live = _LOOM_JOBS.get(clean_jid)
            if live:
                live["error"] = str(exc)[:400]
                _append_job_log_locked(live, f"Polish audit prep failed: {str(exc)[:220]}", level="error")
                _persist_jobs_locked()
        return {"status": "error", "http_status": 500, "job_id": clean_jid, "message": f"Polish audit prep failed: {exc}"}


def cancel_loom_studio_job_sync(job_id: str) -> Dict[str, Any]:
    clean_id = str(job_id or "").strip()
    with _LOOM_JOBS_LOCK:
        _load_jobs_locked()
        job = _LOOM_JOBS.get(clean_id)
        if not job:
            return {"status": "error", "http_status": 404, "message": f"Job '{clean_id}' not found."}
        job["token_revoked"] = True
        job["status"] = "cancelled"
        job["status_text"] = "Cancelled by Admin; handoff token revoked and temp folder cleaned."
        _append_job_log_locked(job, job["status_text"], level="warning")
        _persist_jobs_locked()
    try:
        jdir = _safe_job_dir(clean_id)
        if jdir.exists():
            shutil.rmtree(jdir, ignore_errors=True)
    except Exception:
        pass
    return {"status": "success", "job_id": clean_id, "message": "Job cancelled and temp workspace cleaned."}
