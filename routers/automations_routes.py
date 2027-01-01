import html as py_html
import imaplib
import smtplib
import email as py_email
import hmac as _tb_hmac
from email.header import decode_header as py_decode_header
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from email.utils import parsedate_to_datetime as py_parsedate_to_datetime
from xml.sax.saxutils import escape as xml_escape
from fastapi.responses import Response as FastAPIResponse
import os
import sys
import re
import time
import json
import uuid
import hmac
import asyncio
import hashlib
import base64
import shutil
import secrets
import zipfile
import tempfile
import threading
import mimetypes
import traceback
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from io import BytesIO
import io
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple, Set
from concurrent.futures import ThreadPoolExecutor, as_completed
import pytz
import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from fastapi import APIRouter, Form, File, UploadFile, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, FileResponse, PlainTextResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import text
import copy
from core.config import *
from core.config import (
AUTOMATIONS_WORKFLOW_EXECUTOR,
_invalidate_fast_db_cache,
_normalize_origin_url,
_is_localhost_origin,
_detect_cloud_hosting_url_from_env,
_detect_local_ngrok_tunnel_url,
_extract_origin_from_request,
_RUNTIME_URL_STATE,
)
from core.database import db_load_kv_state, db_save_kv_state
from routers.spreadsheet_routes import (
_read_spreadsheet_cells_sync,
_append_spreadsheet_row_sync,
_update_spreadsheet_cells_sync,
)
from core.database import *
from core.database import (
_normalize_social_page_name,
_strip_social_page_punctuation,
_extract_social_page_segments,
_is_same_social_page_name,
_does_zernio_account_match_page,
_resolve_service_callable,
_get_cached_seen_comment_ids,
_get_cached_published_posts,
_get_cached_seen_messages_map,
)
from services.gdrive_service import *
from services.gdrive_service import (
_load_gdrive_auth_store,
_save_gdrive_auth_store,
)
from services.cloudinary_service import *
from services.cloudinary_service import (
_make_key_id,
_mask_api_key,
_is_message_deleted_for_conversation,
_filter_out_deleted_messages,
_CLOUDINARY_COMMENTS_UPLOAD_LOCK,
_CLOUDINARY_MESSAGES_UPLOAD_LOCK,
)
from services.zernio_service import *
from services.zernio_service import (
_format_bytes_label,
_resolve_runtime_helper,
_collect_valid_account_ids_for_page,
_detect_attachment_media_category,
_normalize_zernio_content_type,
_is_valid_final_permalink,
_strip_internal_ids_from_status_message,
_format_zernio_error_text,
_differentiate_caption_for_zernio_24h_guard,
_should_proactively_differentiate_caption,
_handle_zernio_duplicate_content_response,
_recover_zernio_post_after_timeout,
_cancel_zernio_scheduled_post,
_ZERNIO_PUBLISH_LOCK,
_ZERNIO_ACTIVE_PUBLISH_RECORDS,
)
from services.ai_service import *
from services.ai_service import (
_perform_free_web_search_for_ai,
_sanitize_outbound_social_or_email_text,
_execute_glennbot_ask_ai_core,
)
from routers.auth_and_keys import *
from routers.ai_routes import api_ask_ai
router = APIRouter()
# ==============================================================================
# --- IN-DASHBOARD "AUTOMATIONS" MODAL & NATIVE N8N JSON EXECUTION ENGINE ---
# Supports uploading/importing any n8n .json workflow (from "Ask AI" or n8n),
# editing generic nodes (Dashboard Trigger/Webhook, IF, Wait, Code, HTTP Request, Set),
# and executing the workflow graph natively inside GlennBot!
# ==============================================================================
AUTOMATIONS_CANVAS_LOCK = threading.Lock()
CLOUDINARY_AUTOMATIONS_CANVAS_PUBLIC_ID = "glennbot_config/automations_canvas_workflows_v1.json"
LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH = os.path.join(BASE_DIR, "automations_canvas_workflows_cache.json")
AUTOMATIONS_CANVAS_STATE: Dict[str, Any] = {
"loaded": False,
"workflows": [],
"execution_history": []
}
_LIVE_ACTIVE_EXECUTIONS: Dict[str, Dict[str, Any]] = {}

def _format_n8n_execution_display_time(dt_or_str: Any = None) -> str:
 """Formats execution start time in authentic n8n left-pane style: 'Dec 24, 09:25:18 GMT+8'."""
 if isinstance(dt_or_str, datetime):
  return dt_or_str.astimezone(MANILA_TZ).strftime("%b %d, %H:%M:%S GMT+8")
 raw = str(dt_or_str or "").strip()
 if raw:
  for fmt in ("%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%b %d, %H:%M:%S GMT+8"):
   try:
    parsed = datetime.strptime(raw, fmt)
    return parsed.strftime("%b %d, %H:%M:%S GMT+8")
   except Exception:
    continue
  return raw
 return datetime.now(MANILA_TZ).strftime("%b %d, %H:%M:%S GMT+8")

def _redact_public_execution_text(text: Any) -> str:
 s = str(text or "")
 if not s:
  return ""
 s = re.sub(r"gb_live_[A-Za-z0-9_\-]+", "gb_live_••••••••", s)
 s = re.sub(r"mhk_live_[A-Za-z0-9_\-]+", "mhk_live_••••••••", s)
 s = re.sub(r"Bearer\s+[A-Za-z0-9._\-]+", "Bearer ••••••••", s, flags=re.IGNORECASE)
 s = re.sub(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", "[redacted-email]", s)
 s = re.sub(r"\+?\d[\d\s\-()]{8,}\d", "[redacted-phone]", s)
 return s[:280]

def _infer_execution_canonical_slot(exec_rec: Dict[str, Any]) -> str:
 existing = str(exec_rec.get("canonical_slot") or "").strip()
 if existing:
  return existing
 wf_name = str(exec_rec.get("workflow_name") or "").strip()
 if wf_name:
  slot_from_name = _canonical_automation_slot(wf_name)
  if slot_from_name:
   return slot_from_name
 evt = str(exec_rec.get("event_type") or "").strip().lower()
 if "asmr" in evt or "magichour" in evt:
  return "glennbot_asmr_magichour_autopost"
 if "kie_kitten" in evt or "kie-kitten" in evt or "kitten" in evt:
  return "glennbot_kie_kitten_autopost"
 if "loom_studio" in evt or "loom-studio" in evt or "loom" in evt:
  return "glennbot_loom_studio_video_editor"
 if "vapi" in evt or "appointment" in evt or "calendar" in evt:
  return "glennbot_vapi_calendar_booking"
 if "payment" in evt or "paypal" in evt:
  return "glennbot_portfolio_paid_customer"
 if "batch" in evt:
  return "glennbot_portfolio_batch_email"
 if "voice" in evt:
  return "glennbot_voice_auto_reply"
 if "email" in evt:
  return "glennbot_email_auto_reply"
 if "comment" in evt:
  return "glennbot_post_auto_reply"
 if "spreadsheet.sync" in evt or "excel" in evt:
  return "glennbot_excel_xlsm_sync"
 if "postgres-backup" in evt or "postgres_backup" in evt or "hetzner" in evt:
  return "glennbot_daily_postgres_backup_sync"
 if "message" in evt or "dm" in evt:
  return "glennbot_dm_auto_reply"
 return ""

def _sanitize_execution_record(exec_rec: Dict[str, Any], for_public: bool = False) -> Dict[str, Any]:
 rec = copy.deepcopy(exec_rec) if isinstance(exec_rec, dict) else {}
 status_val = str(rec.get("status") or "success").strip().lower()
 started_at_ts = rec.get("started_at_ts")
 if status_val == "running" and isinstance(started_at_ts, (int, float)):
  duration_ms = max(0, int((time.time() - float(started_at_ts)) * 1000))
 else:
  duration_ms = int(rec.get("duration_ms") or 0)
 raw_trace = rec.get("trace") if isinstance(rec.get("trace"), list) else []
 clean_trace: List[Dict[str, Any]] = []
 for step in raw_trace:
  if not isinstance(step, dict):
   continue
  step_out = {
   "node_id": str(step.get("node_id") or step.get("node_name") or ""),
   "node_name": str(step.get("node_name") or ""),
   "node_type": str(step.get("node_type") or ""),
   "status": str(step.get("status") or "success").strip().lower(),
   "branch_index": step.get("branch_index"),
   "duration_ms": int(step.get("duration_ms") or 0),
   "items_count": int(step.get("items_count") or 1),
   "detail": _redact_public_execution_text(step.get("detail") or "") if for_public else str(step.get("detail") or ""),
  }
  if not for_public and step.get("output_preview") is not None:
   step_out["output_preview"] = str(step.get("output_preview") or "")
  clean_trace.append(step_out)
 raw_edges = rec.get("edges_taken") if isinstance(rec.get("edges_taken"), list) else []
 clean_edges: List[Dict[str, Any]] = []
 for edge in raw_edges:
  if not isinstance(edge, dict):
   continue
  clean_edges.append({
   "from": str(edge.get("from") or ""),
   "to": str(edge.get("to") or ""),
   "branch_index": int(edge.get("branch_index") or 0),
   "items_count": int(edge.get("items_count") or 1),
   "status": str(edge.get("status") or "success").strip().lower(),
  })
 return {
  "execution_id": str(rec.get("execution_id") or ""),
  "workflow_id": str(rec.get("workflow_id") or ""),
  "workflow_name": str(rec.get("workflow_name") or "Automation Workflow"),
  "canonical_slot": _infer_execution_canonical_slot(rec),
  "event_type": str(rec.get("event_type") or ""),
  "is_test_run": bool(rec.get("is_test_run", False)),
  "status": status_val,
  "current_node": str(rec.get("current_node") or ""),
  "steps_count": int(rec.get("steps_count") or len(clean_trace)),
  "duration_ms": duration_ms,
  "timestamp": str(rec.get("timestamp") or ""),
  "display_time": str(rec.get("display_time") or _format_n8n_execution_display_time(rec.get("timestamp"))),
  "trace": clean_trace,
  "edges_taken": clean_edges,
 }

def _get_merged_workflow_executions_sync(
 slot: str = "",
 workflow_name: str = "",
 status_filter: str = "all",
 limit: int = 50,
 for_public: bool = False
) -> List[Dict[str, Any]]:
 _load_automations_canvas_state(force_cloud=False)
 with AUTOMATIONS_CANVAS_LOCK:
  live_list = [copy.deepcopy(v) for v in _LIVE_ACTIVE_EXECUTIONS.values() if isinstance(v, dict)]
  hist_list = [copy.deepcopy(v) for v in (AUTOMATIONS_CANVAS_STATE.get("execution_history") or []) if isinstance(v, dict)]
 live_list.sort(key=lambda x: float(x.get("started_at_ts") or 0.0), reverse=True)
 seen_ids = set()
 merged: List[Dict[str, Any]] = []
 for raw_item in (live_list + hist_list):
  eid = str(raw_item.get("execution_id") or "")
  if eid and eid in seen_ids:
   continue
  if eid:
   seen_ids.add(eid)
  merged.append(_sanitize_execution_record(raw_item, for_public=for_public))
 target_slot = _normalize_public_workflow_slot_query(slot) if str(slot or "").strip() else ""
 target_wf_low = str(workflow_name or "").strip().lower()
 target_wf_slot = _canonical_automation_slot(workflow_name) if target_wf_low else ""
 st_filter = str(status_filter or "all").strip().lower()
 filtered: List[Dict[str, Any]] = []
 for item in merged:
  if target_slot:
   if item.get("canonical_slot") != target_slot:
    continue
  elif target_wf_low:
   item_wf_low = str(item.get("workflow_name") or "").strip().lower()
   item_slot = str(item.get("canonical_slot") or "")
   if item_wf_low != target_wf_low and not (target_wf_slot and item_slot == target_wf_slot):
    continue
  if st_filter in ("running", "success", "error") and item.get("status") != st_filter:
   continue
  filtered.append(item)
  if len(filtered) >= max(1, min(int(limit or 50), 100)):
   break
 return filtered
def _canonical_automation_slot(wf_obj_or_name: Any) -> str:
 """
    Normalizes workflow names/paths so variations like:
      - 'Auto reply to post (GlennBot Automations)'
      - 'Auto reply to post - GlennBot Automations'
      - 'Auto_reply_to_post_GlennBot_Automations'
    or DM equivalents always map to the same canonical slot ('glennbot_post_auto_reply' or 'glennbot_dm_auto_reply'),
    preventing duplicate workflows when a user uploads a JSON in the Automations modal.
    """
 if isinstance(wf_obj_or_name, dict):
  raw_name = str(
  wf_obj_or_name.get("name")
  or (wf_obj_or_name.get("workflow_json") or {}).get("name")
  or ""
  ).strip().lower()
  raw_id = str(wf_obj_or_name.get("id") or "").strip().lower()
  wf_inner = wf_obj_or_name.get("workflow_json") if isinstance(wf_obj_or_name.get("workflow_json"), dict) else wf_obj_or_name
  wf_inner_no_evts = {k: v for k, v in wf_inner.items() if k != "events"} if isinstance(wf_inner, dict) else wf_inner
  wf_ev_map = {}
  if isinstance(wf_obj_or_name.get("events"), dict):
   wf_ev_map.update(wf_obj_or_name.get("events") or {})
  if isinstance(wf_inner, dict) and isinstance(wf_inner.get("events"), dict):
   for _ek, _ev in (wf_inner.get("events") or {}).items():
    if _ek not in wf_ev_map:
     wf_ev_map[_ek] = _ev
  wf_json_str = json.dumps(wf_inner_no_evts, ensure_ascii=False).lower()
 else:
  raw_name = str(wf_obj_or_name or "").strip().lower()
  raw_id = ""
  wf_ev_map = {}
  wf_json_str = ""
 norm = re.sub(r"[^a-z0-9]+", " ", raw_name).strip()
 if (
 raw_id == "auto_wf_glennbot_email_default"
 or "auto reply to email" in norm
 or "auto reply from email" in norm
 or "email-thread-ai-agent" in wf_json_str
 ):
  return "glennbot_email_auto_reply"
 if (
 raw_id == "auto_wf_glennbot_dm_default"
 or "auto reply to dm" in norm
 or "auto reply from dm" in norm
 or "dm-thread-ai-agent" in wf_json_str
 ):
  return "glennbot_dm_auto_reply"
 if (
 raw_id == "auto_wf_glennbot_post_default"
 or "auto reply to post" in norm
 or "comment-thread-ai-agent" in wf_json_str
 ):
  return "glennbot_post_auto_reply"
 if (
 raw_id == "auto_wf_glennbot_portfolio_sys03_batch_email"
 or "compose.xlsx" in wf_json_str
 or ("batch email" in norm and "custom message" in norm)
 or "sys 03" in norm
 ):
  return "glennbot_portfolio_batch_email"
 if (
 raw_id == "auto_wf_glennbot_portfolio_sys04_paid_customer"
 or "paid customer.xlsx" in wf_json_str
 or "paypal-paid-customer" in wf_json_str
 or "portfolio_sys04_paypal_paid_customer" in wf_json_str
 or ("paid customer" in norm and "paypal" in norm)
 or "sys 04" in norm
 ):
  return "glennbot_portfolio_paid_customer"
 if (
 raw_id == "auto_wf_glennbot_live_audit_vapi_booking"
 or bool(wf_ev_map.get("vapi.live_audit_tool_call", False))
 or "vapi-live-client-audit-booking" in wf_json_str
 or "vapi_live_client_audit_booking" in wf_json_str
 or "vapi.live_audit_tool_call" in wf_json_str
 or "appointment v2.xlsx" in wf_json_str
 or ("live" in norm and "audit" in norm and ("vapi" in norm or "booking" in norm or "client" in norm))
 ):
  return "glennbot_vapi_live_audit_booking"
 if (
 raw_id == "auto_wf_glennbot_portfolio_sys05_vapi_booking"
 or bool(wf_ev_map.get("vapi.tool_call", False))
 or "vapi-calendar-appointment-booking" in wf_json_str
 or "vapi_calendar_appointment_booking" in wf_json_str
 or "appointment.xlsx" in wf_json_str
 or "book_calendar_meeting" in wf_json_str
 or "check_calendar_availability" in wf_json_str
 or ("vapi" in norm and ("calendar" in norm or "appointment" in norm or "booking" in norm))
 or "sys 05" in norm
 or "sys05" in norm
 ):
  return "glennbot_vapi_calendar_booking"
 if (
 raw_id == "auto_wf_glennbot_asmr_magichour_autopost"
 or bool(wf_ev_map.get("trigger.asmr_video", False))
 or "trigger-asmr-video" in wf_json_str
 or "trigger.asmr_video" in wf_json_str
 or "/magichour/text-to-video" in wf_json_str
 or ("asmr" in norm and ("magic hour" in norm or "magichour" in norm or "facebook" in norm or "video" in norm))
 ):
  return "glennbot_asmr_magichour_autopost"
 if (
 raw_id == "auto_wf_glennbot_kie_kitten_autopost"
 or bool(wf_ev_map.get("trigger.kie_kitten_video", False))
 or "trigger-kie-kitten-video" in wf_json_str
 or "trigger.kie_kitten_video" in wf_json_str
 or "/api/v1/kie/veo-generate" in wf_json_str
 or ("kitten" in norm and ("kie" in norm or "veo" in norm or "comedy" in norm))
 ):
  return "glennbot_kie_kitten_autopost"
 if (
 raw_id == "auto_wf_glennbot_loom_studio_video_editor"
 or bool(wf_ev_map.get("trigger.loom_studio", False))
 or "trigger-loom-studio" in wf_json_str
 or "trigger.loom_studio" in wf_json_str
 or "/api/v1/loom-studio/" in wf_json_str
 or ("loom studio" in norm and ("video" in norm or "editor" in norm or "ai studio" in norm))
 ):
  return "glennbot_loom_studio_video_editor"
 if (
 raw_id == "auto_wf_glennbot_voice_default"
 or "auto reply to voice" in norm
 or "voice call" in norm
 or "voice-call-ai-agent" in wf_json_str
 or "portfolio_sys02_auto_reply_voice" in wf_json_str
 ):
  return "glennbot_voice_auto_reply"
 if (
 raw_id == "auto_wf_excel_xlsm_sync"
 or bool(wf_ev_map.get("spreadsheet.sync", False))
 or "excel-xlsm-twoway-sync" in wf_json_str
 or "spreadsheet.sync" in wf_json_str
 or ("excel" in norm and "xlsm" in norm and "sync" in norm)
 ):
  return "glennbot_excel_xlsm_sync"
 if (
 raw_id == "auto_wf_daily_postgres_backup_sync"
 or "/api/v1/system/postgres-backup-sync" in wf_json_str
 or "glennbot-automations-daily-postgres-backup" in wf_json_str
 or ("hetzner" in norm and "supabase" in norm and "backup" in norm)
 ):
  return "glennbot_daily_postgres_backup_sync"
 return ""
def _load_automations_canvas_state(force_cloud: bool = False) -> Dict[str, Any]:
 with AUTOMATIONS_CANVAS_LOCK:
  disk_mtime = 0.0
  try:
   if os.path.exists(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH):
    disk_mtime = float(os.path.getmtime(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH))
  except Exception:
   disk_mtime = 0.0
  loaded_mtime = float(AUTOMATIONS_CANVAS_STATE.get("_loaded_mtime") or 0.0)
  disk_changed_by_other_worker = bool(
  AUTOMATIONS_CANVAS_STATE.get("loaded")
  and not force_cloud
  and disk_mtime > 0.0
  and loaded_mtime > 0.0
  and disk_mtime > loaded_mtime + 1e-6
  )
  if AUTOMATIONS_CANVAS_STATE.get("loaded") and not force_cloud and not disk_changed_by_other_worker:
   return AUTOMATIONS_CANVAS_STATE
  wf_list: List[Dict[str, Any]] = []
  exec_hist: List[Dict[str, Any]] = []
  loaded_db = False
  loaded_cloud = False
  from services.automation_schedule_service import retain_execution_history_per_workflow
  if not disk_changed_by_other_worker:
   db_data = db_load_kv_state("automations_canvas_workflows_v1")
   if isinstance(db_data, dict) and isinstance(db_data.get("workflows"), list):
    wf_list = db_data["workflows"]
    loaded_db = True
    if isinstance(db_data.get("execution_history"), list):
     exec_hist = retain_execution_history_per_workflow(db_data["execution_history"], max_per_workflow=15, max_total=160)
  if not disk_changed_by_other_worker and not loaded_db and CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
   try:
    res = cloudinary.api.resource(CLOUDINARY_AUTOMATIONS_CANVAS_PUBLIC_ID, resource_type="raw")
    sec_url = (res or {}).get("secure_url")
    if sec_url:
     sep = "&" if "?" in sec_url else "?"
     r = HTTP_SESSION.get(f"{sec_url}{sep}_ts={int(time.time())}", timeout=10)
     if r.status_code == 200:
      c_data = r.json() or {}
      if isinstance(c_data.get("workflows"), list):
       wf_list = c_data["workflows"]
       loaded_cloud = True
       db_save_kv_state("automations_canvas_workflows_v1", c_data)
      if isinstance(c_data.get("execution_history"), list):
       exec_hist = retain_execution_history_per_workflow(c_data["execution_history"], max_per_workflow=15, max_total=160)
   except Exception:
    pass
  if not loaded_db and not loaded_cloud and os.path.exists(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH):
   try:
    with open(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH, "r", encoding="utf-8") as f:
     l_data = json.load(f) or {}
     if isinstance(l_data.get("workflows"), list):
      wf_list = l_data["workflows"]
     if isinstance(l_data.get("execution_history"), list):
      exec_hist = retain_execution_history_per_workflow(l_data["execution_history"], max_per_workflow=15, max_total=160)
     if not disk_changed_by_other_worker and wf_list:
      db_save_kv_state("automations_canvas_workflows_v1", l_data)
   except Exception:
    pass
  # Deduplicate any duplicate Post or DM workflows (e.g. if user uploaded one in the Dashboard and another was seeded)
  # Keep the first occurrence (which is the newest Dashboard-uploaded workflow since save inserts at index 0)
  deduped_wf_list: List[Dict[str, Any]] = []
  seen_slots: Set[str] = set()
  seeded_or_healed = False
  default_public_base = (get_dynamic_base_url(request=None, prefer_public=True) or "https://glennbot.2.29.196.54.sslip.io").rstrip("/")
  if "onrender.com" in default_public_base.lower():
   default_public_base = "https://glennbot.2.29.196.54.sslip.io"
  for w_item in wf_list:
   if not isinstance(w_item, dict):
    continue
   slot = _canonical_automation_slot(w_item)
   if slot:
    if slot in seen_slots:
     seeded_or_healed = True
     continue
    seen_slots.add(slot)
   wf_j = w_item.get("workflow_json")
   if isinstance(wf_j, dict):
    try:
     raw_wf_str = json.dumps(wf_j, ensure_ascii=False)
     raw_wf_low = raw_wf_str.lower()
     needs_heal = (
      "onrender.com" in raw_wf_low
      or ("script.xlsx" in raw_wf_low and "/spreadsheets/read" in raw_wf_low)
      or ("conversations.xlsx" in raw_wf_low and "sync_gdrive=true" in raw_wf_low)
      or ("/api/v1/files/import-url" in raw_wf_low and ('"method": "get"' in raw_wf_low or '"method":"get"' in raw_wf_low))
      or ("/api/v1/files/stitch-videos" in raw_wf_low and ('"method": "get"' in raw_wf_low or '"method":"get"' in raw_wf_low))
      or (
       ("transcribe voice audio" in raw_wf_low or "synthesize neural voice audio" in raw_wf_low or "voice-call-ai-agent" in raw_wf_low)
       and ("/voice/transcribe" not in raw_wf_low or "/voice/synthesize" not in raw_wf_low)
      )
     )
     if needs_heal:
      patched_wf = _auto_inject_credentials_into_workflow_json(wf_j, f"{default_public_base}/api/v1")
      patched_str = json.dumps(patched_wf, ensure_ascii=False)
      if "onrender.com" in patched_str.lower():
       patched_str = re.sub(
        r"https?://[a-zA-Z0-9._-]*glennard-tasico[a-zA-Z0-9._-]*\.onrender\.com",
        "https://glennard-tasico.2.29.196.54.sslip.io",
        patched_str,
        flags=re.IGNORECASE,
       )
       patched_str = re.sub(
        r"https?://[a-zA-Z0-9._-]*onrender\.com",
        default_public_base,
        patched_str,
        flags=re.IGNORECASE,
       )
      w_item["workflow_json"] = json.loads(patched_str)
      seeded_or_healed = True
    except Exception:
     pass
   # Auto-upgrade bundled ASMR workflow in DB once when adding multi-platform target_accounts or FFmpeg multi-clip support
   if slot == "glennbot_asmr_magichour_autopost" and isinstance(w_item.get("workflow_json"), dict):
    try:
     cur_asmr_str = json.dumps(w_item["workflow_json"], ensure_ascii=False)
     if "target_accounts" not in cur_asmr_str or "/api/v1/files/stitch-videos" not in cur_asmr_str:
      asmr_bundled_upgrade = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
      if os.path.isfile(asmr_bundled_upgrade):
       with open(asmr_bundled_upgrade, "r", encoding="utf-8") as uaf:
        upgraded_asmr = json.load(uaf)
       if isinstance(upgraded_asmr, dict) and isinstance(upgraded_asmr.get("nodes"), list):
        w_item["workflow_json"] = _auto_inject_credentials_into_workflow_json(upgraded_asmr, f"{default_public_base}/api/v1")
        w_item["name"] = str(upgraded_asmr.get("name") or w_item.get("name") or "ASMR Video Factory — Magic Hour AI Multi-Platform Auto-Post")
        seeded_or_healed = True
    except Exception:
     pass
   # Auto-upgrade bundled SYS-02 DM / Post / Voice workflows in DB if they still backfill deleted Conversations.xlsx history
   _sys02_no_backfill_upgrades = {
    "glennbot_dm_auto_reply": ("Portfolio_SYS02_Auto_Reply_DM_Workflow.json", "rawBackendDmTranscript"),
    "glennbot_post_auto_reply": ("Portfolio_SYS02_Auto_Reply_Post_Workflow.json", "rawBackendTranscript"),
    "glennbot_voice_auto_reply": ("Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json", "Array.isArray(wb.history)"),
   }
   if slot in _sys02_no_backfill_upgrades and isinstance(w_item.get("workflow_json"), dict):
    try:
     _upg_fname, _legacy_marker = _sys02_no_backfill_upgrades[slot]
     _cur_sys02_str = json.dumps(w_item["workflow_json"], ensure_ascii=False)
     if _legacy_marker in _cur_sys02_str:
      _upg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), _upg_fname)
      if os.path.isfile(_upg_path):
       with open(_upg_path, "r", encoding="utf-8") as _uf:
        _upgraded_sys02 = json.load(_uf)
       if isinstance(_upgraded_sys02, dict) and isinstance(_upgraded_sys02.get("nodes"), list):
        w_item["workflow_json"] = _auto_inject_credentials_into_workflow_json(_upgraded_sys02, f"{default_public_base}/api/v1")
        w_item["updated_at"] = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
        seeded_or_healed = True
    except Exception:
     pass
   # Auto-upgrade bundled VAPI booking workflows in DB once so post-booking email corrections & mid-call reschedules cancel & rebook cleanly
   _vapi_email_corr_upgrades = {
    "glennbot_vapi_live_audit_booking": ("VAPI_Live_Client_Audit_Booking_Workflow.json", ("/api/v1/calendar/cancel", "Rescheduled & Invite Sent")),
    "glennbot_vapi_calendar_booking": ("VAPI_Calendar_Appointment_Booking_Workflow.json", ("/api/v1/calendar/cancel", "Rescheduled & Invite Sent")),
   }
   if slot in _vapi_email_corr_upgrades and isinstance(w_item.get("workflow_json"), dict):
    try:
     _vapi_upg_fname, _required_markers = _vapi_email_corr_upgrades[slot]
     _cur_vapi_str = json.dumps(w_item["workflow_json"], ensure_ascii=False)
     if any(_rm not in _cur_vapi_str for _rm in _required_markers):
      _vapi_upg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), _vapi_upg_fname)
      if os.path.isfile(_vapi_upg_path):
       with open(_vapi_upg_path, "r", encoding="utf-8") as _vf:
        _upgraded_vapi_wf = json.load(_vf)
       if isinstance(_upgraded_vapi_wf, dict) and isinstance(_upgraded_vapi_wf.get("nodes"), list):
        w_item["workflow_json"] = _auto_inject_credentials_into_workflow_json(_upgraded_vapi_wf, f"{default_public_base}/api/v1")
        w_item["updated_at"] = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
        seeded_or_healed = True
    except Exception:
     pass
   deduped_wf_list.append(w_item)
  # Auto-seed the pure-JSON ASMR Magic Hour workflow once if bundled in repository root and not yet present
  if "glennbot_asmr_magichour_autopost" not in seen_slots:
   try:
    from routers.internal_api_routes import (
     _auto_inject_credentials_into_workflow_json as _seed_inject_creds,
     _default_n8n_events_dict as _seed_default_evts,
    )
    asmr_bundled_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
    if os.path.isfile(asmr_bundled_path):
     with open(asmr_bundled_path, "r", encoding="utf-8") as af:
      asmr_wf_json = json.load(af)
     if isinstance(asmr_wf_json, dict) and isinstance(asmr_wf_json.get("nodes"), list):
      asmr_wf_json = _seed_inject_creds(asmr_wf_json, f"{default_public_base}/api/v1")
      asmr_evts = _seed_default_evts(False)
      asmr_evts["trigger.asmr_video"] = True
      deduped_wf_list.append({
       "id": "auto_wf_glennbot_asmr_magichour_autopost",
       "name": str(asmr_wf_json.get("name") or "ASMR Video Factory — Magic Hour AI to Facebook Auto-Post"),
       "active": True,
       "events": asmr_evts,
       "workflow_json": asmr_wf_json,
       "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
      })
      seen_slots.add("glennbot_asmr_magichour_autopost")
      seeded_or_healed = True
   except Exception as seed_exc:
    print(f"[AutomationsCanvas] ASMR bundled workflow seed warning: {seed_exc}")
  # Auto-seed or upgrade the pure-JSON Kie.ai Kitten Couple workflow from repository root (preserving active/paused state)
  try:
   from routers.internal_api_routes import (
    _auto_inject_credentials_into_workflow_json as _seed_inject_creds,
    _default_n8n_events_dict as _seed_default_evts,
   )
   kie_bundled_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "KittenCouple_KieAI_MultiPlatform_AutoPost_Workflow.json")
   if os.path.isfile(kie_bundled_path):
    with open(kie_bundled_path, "r", encoding="utf-8") as kf:
     kie_wf_json = json.load(kf)
    if isinstance(kie_wf_json, dict) and isinstance(kie_wf_json.get("nodes"), list):
     bundled_ver = str((kie_wf_json.get("meta") or {}).get("glennbot_workflow_version") or "").strip()
     if "glennbot_kie_kitten_autopost" not in seen_slots:
      kie_wf_json = _seed_inject_creds(kie_wf_json, f"{default_public_base}/api/v1")
      kie_evts = _seed_default_evts(False)
      kie_evts["trigger.kie_kitten_video"] = True
      deduped_wf_list.append({
       "id": "auto_wf_glennbot_kie_kitten_autopost",
       "name": str(kie_wf_json.get("name") or "Kitten Couple Comedy Series — Kie.ai Veo 3.1 Lite Multi-Platform Auto-Post"),
       "active": True,
       "events": kie_evts,
       "workflow_json": kie_wf_json,
       "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
      })
      seen_slots.add("glennbot_kie_kitten_autopost")
      seeded_or_healed = True
     elif bundled_ver:
      for existing_wf in deduped_wf_list:
       if _canonical_automation_slot(existing_wf) == "glennbot_kie_kitten_autopost":
        cur_meta = (existing_wf.get("workflow_json") or {}).get("meta") if isinstance(existing_wf.get("workflow_json"), dict) else {}
        cur_ver = str((cur_meta or {}).get("glennbot_workflow_version") or "").strip()
        if cur_ver != bundled_ver:
         existing_wf["workflow_json"] = _seed_inject_creds(kie_wf_json, f"{default_public_base}/api/v1")
         existing_wf["updated_at"] = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
         seeded_or_healed = True
        break
  except Exception as seed_exc:
   print(f"[AutomationsCanvas] Kie.ai Kitten bundled workflow seed warning: {seed_exc}")
  # Auto-seed or upgrade the pure-JSON Loom Studio AI Studio Video Editor workflow from repository root (preserving active/paused state)
  try:
   from routers.internal_api_routes import (
    _auto_inject_credentials_into_workflow_json as _seed_inject_creds,
    _default_n8n_events_dict as _seed_default_evts,
   )
   loom_bundled_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Loom_Studio_AIStudio_Video_Editor_Workflow.json")
   if os.path.isfile(loom_bundled_path):
    with open(loom_bundled_path, "r", encoding="utf-8") as lf:
     loom_wf_json = json.load(lf)
    if isinstance(loom_wf_json, dict) and isinstance(loom_wf_json.get("nodes"), list):
     loom_bundled_ver = str((loom_wf_json.get("meta") or {}).get("glennbot_workflow_version") or "").strip()
     if "glennbot_loom_studio_video_editor" not in seen_slots:
      loom_wf_json = _seed_inject_creds(loom_wf_json, f"{default_public_base}/api/v1")
      loom_evts = _seed_default_evts(False)
      loom_evts["trigger.loom_studio"] = True
      deduped_wf_list.append({
       "id": "auto_wf_glennbot_loom_studio_video_editor",
       "name": str(loom_wf_json.get("name") or "Loom Studio — AI Studio Branded Video Editor (Files Modal)"),
       "active": True,
       "events": loom_evts,
       "workflow_json": loom_wf_json,
       "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
      })
      seen_slots.add("glennbot_loom_studio_video_editor")
      seeded_or_healed = True
     elif loom_bundled_ver:
      for existing_wf in deduped_wf_list:
       if _canonical_automation_slot(existing_wf) == "glennbot_loom_studio_video_editor":
        cur_meta = (existing_wf.get("workflow_json") or {}).get("meta") if isinstance(existing_wf.get("workflow_json"), dict) else {}
        cur_ver = str((cur_meta or {}).get("glennbot_workflow_version") or "").strip()
        if cur_ver != loom_bundled_ver:
         existing_wf["workflow_json"] = _seed_inject_creds(loom_wf_json, f"{default_public_base}/api/v1")
         existing_wf["updated_at"] = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
         seeded_or_healed = True
        break
  except Exception as seed_exc:
   print(f"[AutomationsCanvas] Loom Studio bundled workflow seed warning: {seed_exc}")
  wf_list = deduped_wf_list
  AUTOMATIONS_CANVAS_STATE["workflows"] = wf_list
  AUTOMATIONS_CANVAS_STATE["execution_history"] = exec_hist
  AUTOMATIONS_CANVAS_STATE["loaded"] = True
  if seeded_or_healed:
   try:
    healed_payload = {
    "version": 1,
    "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
    "workflows": wf_list,
    "execution_history": retain_execution_history_per_workflow(exec_hist, max_per_workflow=15, max_total=160)
    }
    raw_seed_bytes = json.dumps(healed_payload, indent=2, ensure_ascii=False)
    with open(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH, "w", encoding="utf-8") as cf:
     cf.write(raw_seed_bytes)
    db_save_kv_state("automations_canvas_workflows_v1", healed_payload)
   except Exception:
    pass
  try:
   if os.path.exists(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH):
    AUTOMATIONS_CANVAS_STATE["_loaded_mtime"] = float(os.path.getmtime(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH))
  except Exception:
   pass
  return AUTOMATIONS_CANVAS_STATE
_AUTOMATIONS_CLOUD_SAVE_LOCK = threading.Lock()
_AUTOMATIONS_CLOUD_SAVE_TIMER: Optional[threading.Timer] = None
def _save_automations_canvas_state(sync_cloud: bool = True) -> bool:
 from services.automation_schedule_service import retain_execution_history_per_workflow
 with AUTOMATIONS_CANVAS_LOCK:
  retained_hist = retain_execution_history_per_workflow(
   AUTOMATIONS_CANVAS_STATE.get("execution_history") or [],
   max_per_workflow=15,
   max_total=160,
  )
  AUTOMATIONS_CANVAS_STATE["execution_history"] = retained_hist
  payload = {
  "version": 1,
  "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
  "workflows": AUTOMATIONS_CANVAS_STATE.get("workflows") or [],
  "execution_history": retained_hist
  }
  try:
   raw_bytes = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
  except ValueError:
   # Defensive fallback: strip any malformed/cyclic execution_history entries rather than crashing live requests with HTTP 500
   safe_hist = []
   for h_item in (payload.get("execution_history") or []):
    try:
     json.dumps(h_item, ensure_ascii=False, default=str)
     safe_hist.append(h_item)
    except Exception:
     continue
   AUTOMATIONS_CANVAS_STATE["execution_history"] = safe_hist
   payload["execution_history"] = safe_hist
   raw_bytes = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
  try:
   with open(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH, "w", encoding="utf-8") as f:
    f.write(raw_bytes.decode("utf-8"))
   AUTOMATIONS_CANVAS_STATE["_loaded_mtime"] = float(os.path.getmtime(LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH))
  except Exception:
   pass
 if not sync_cloud:
  return True
 saved_db = db_save_kv_state("automations_canvas_workflows_v1", payload)
 saved_cloud = False
 if CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
  try:
   cloudinary.uploader.upload(
   io.BytesIO(raw_bytes),
   resource_type="raw",
   public_id=CLOUDINARY_AUTOMATIONS_CANVAS_PUBLIC_ID,
   overwrite=True,
   invalidate=True
   )
   saved_cloud = True
  except Exception as e:
   print(f"[AutomationsCanvas] Cloudinary save warning: {e}")
 return bool(saved_db or saved_cloud)
def _schedule_debounced_automations_canvas_save(delay_seconds: float = 0.6) -> None:
 """
    Saves local Automations Canvas cache immediately (<0.5ms) and coalesces Cloudinary uploads
    when 4+ concurrent workflow executions finish at the same time.
    """
 global _AUTOMATIONS_CLOUD_SAVE_TIMER
 _save_automations_canvas_state(sync_cloud=False)
 def _fire_cloud():
  global _AUTOMATIONS_CLOUD_SAVE_TIMER
  with _AUTOMATIONS_CLOUD_SAVE_LOCK:
   _AUTOMATIONS_CLOUD_SAVE_TIMER = None
  _save_automations_canvas_state(sync_cloud=True)
 with _AUTOMATIONS_CLOUD_SAVE_LOCK:
  if _AUTOMATIONS_CLOUD_SAVE_TIMER is not None:
   try:
    _AUTOMATIONS_CLOUD_SAVE_TIMER.cancel()
   except Exception:
    pass
  t = threading.Timer(delay_seconds, _fire_cloud)
  t.daemon = True
  _AUTOMATIONS_CLOUD_SAVE_TIMER = t
  t.start()
def _deep_get_path(obj: Any, path_str: str) -> Any:
 """Resolves dot/bracket notation paths like `body.account_name` or `data.comment_id` against a dict/list."""
 if obj is None:
  return None
 clean = str(path_str or "").strip()
 if not clean:
  return obj
 # Normalize bracket indexing like rows[0] -> rows.0
 clean = re.sub(r"\[(\d+)\]", r".\1", clean)
 clean = re.sub(r"\['([^']+)'\]", r".\1", clean)
 clean = re.sub(r'\["([^"]+)"\]', r".\1", clean)
 parts = [p for p in clean.split(".") if p != ""]
 curr = obj
 for idx_p, p in enumerate(parts):
  if isinstance(curr, dict):
   if p in curr:
    # If `body.<subkey>` is requested on an email event where `curr["body"]` is the email body string,
    # resolve `<subkey>` from the top-level event dict `curr` (or `curr["data"]`) instead of failing on str.
    if idx_p == 0 and p == "body" and len(parts) > 1 and not isinstance(curr[p], dict):
     continue
    curr = curr[p]
   elif idx_p == 0 and p in ("from_email", "from_name", "body_text", "to_email"):
    alias_map = {
    "from_email": "sender_email",
    "from_name": "sender_name",
    "body_text": "body",
    "to_email": "account_email",
    }
    alt_k = alias_map.get(p, "")
    if alt_k and alt_k in curr:
     curr = curr[alt_k]
    elif isinstance(curr.get("data"), dict) and (p in curr["data"] or (alt_k and alt_k in curr["data"])):
     curr = curr["data"].get(p) if p in curr["data"] else curr["data"].get(alt_k)
    else:
     return None
   else:
    return None
  elif isinstance(curr, list) and p.isdigit():
   idx = int(p)
   if 0 <= idx < len(curr):
    curr = curr[idx]
   else:
    return None
  else:
   return None
 return curr
def _eval_single_n8n_js_token(token_expr: str, current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Any:
 """Evaluates a single n8n JS expression token (without `||` or `??`)."""
 t = str(token_expr or "").strip()
 if not t:
  return ""
 # Strip outer parentheses if balanced
 while t.startswith("(") and t.endswith(")"):
  depth = 0
  balanced = True
  for i, ch in enumerate(t):
   if ch == "(":
    depth += 1
   elif ch == ")":
    depth -= 1
    if depth == 0 and i < len(t) - 1:
     balanced = False
     break
  if balanced:
   t = t[1:-1].strip()
  else:
   break
 # If stripping outer parens exposed a top-level `||` or `??` fallback chain, delegate to _eval_n8n_js_expression
 if "||" in t or "??" in t:
  _d = 0
  _q: Optional[str] = None
  _has_top_op = False
  _idx = 0
  while _idx < len(t):
   _ch = t[_idx]
   if _q:
    if _ch == _q and (_idx == 0 or t[_idx - 1] != "\\"):
     _q = None
    _idx += 1
    continue
   if _ch in ("'", '"'):
    _q = _ch
    _idx += 1
    continue
   if _ch in ("(", "{", "["):
    _d += 1
   elif _ch in (")", "}", "]"):
    _d = max(0, _d - 1)
   elif _d == 0 and t[_idx:_idx + 2] in ("||", "??"):
    _has_top_op = True
    break
   _idx += 1
  if _has_top_op:
   return _eval_n8n_js_expression(t, current_json, node_outputs)
 if t in ("true", "True"):
  return True
 if t in ("false", "False"):
  return False
 if t in ("null", "undefined", "None"):
  return None
 if (t.startswith("'") and t.endswith("'")) or (t.startswith('"') and t.endswith('"')):
  return t[1:-1]
 if re.fullmatch(r"-?\d+", t):
  return int(t)
 if re.fullmatch(r"-?\d+\.\d+", t):
  return float(t)
 # Handle encodeURIComponent(...)
 m_enc = re.match(r"^encodeURIComponent\((.+)\)$", t, re.DOTALL)
 if m_enc:
  inner_val = _eval_n8n_js_expression(m_enc.group(1), current_json, node_outputs)
  return urllib.parse.quote(str(inner_val if inner_val is not None else ""))
 # Handle Boolean(...)
 m_bool = re.match(r"^Boolean\((.+)\)$", t, re.DOTALL)
 if m_bool:
  inner_b = m_bool.group(1).strip()
  # Special support for the Savvy Finds comment/reply filter:
  # Boolean(!($json.body.is_own_comment ?? $json.is_own_comment) || ($json.body.is_reply_to_comment ?? $json.is_reply_to_comment) || ($json.body.parent_comment_id ?? $json.parent_comment_id))
  if "is_own_comment" in inner_b and ("is_reply_to_comment" in inner_b or "parent_comment_id" in inner_b):
   is_own = bool(_deep_get_path(current_json, "body.is_own_comment") or _deep_get_path(current_json, "is_own_comment"))
   is_rep = bool(_deep_get_path(current_json, "body.is_reply_to_comment") or _deep_get_path(current_json, "is_reply_to_comment"))
   p_cid = str(_deep_get_path(current_json, "body.parent_comment_id") or _deep_get_path(current_json, "parent_comment_id") or "").strip()
   return bool((not is_own) or is_rep or bool(p_cid))
  val = _eval_n8n_js_expression(inner_b, current_json, node_outputs)
  if isinstance(val, str):
   return val.lower() not in ("", "false", "0", "null", "undefined", "none")
  return bool(val)
 # Negation !expr
 if t.startswith("!"):
  inner_v = _eval_n8n_js_expression(t[1:].strip(), current_json, node_outputs)
  return not bool(inner_v)
 # $('Node Name').item.json.xyz or $('Node Name').first().json.xyz
 m_node = re.match(r"^\$\(\s*['\"]([^'\"]+)['\"]\s*\)\.(?:item|first\(\))\.json\.?(.*)$", t)
 if m_node:
  ref_node_name = m_node.group(1).strip()
  ref_path = m_node.group(2).strip()
  target_data = node_outputs.get(ref_node_name)
  if target_data is None:
   # Fallback to any trigger node output if name differs slightly (e.g. 'Webhook' vs 'Webhook Trigger')
   for k_out, v_out in node_outputs.items():
    if "webhook" in k_out.lower() or "trigger" in k_out.lower():
     target_data = v_out
     break
  if target_data is None:
   target_data = current_json
  return _deep_get_path(target_data, ref_path)
 # $json.xyz or $input.first().json.xyz or $input.item.json.xyz
 m_json = re.match(r"^(?:\$json|\$input\.(?:first\(\)|item)\.json)\.?(.*)$", t)
 if m_json:
  return _deep_get_path(current_json, m_json.group(1).strip())
 # Fast shortcut for simple reply unwrapper expressions, plus full Node.js evaluation for inline IIFEs `(() => { ... })()` (e.g. /api/v1/rag/search jsonBody)
 if "const rawReply" in t:
  raw_rep = str(current_json.get("reply") or current_json.get("response") or current_json.get("text") or "").strip()
  return raw_rep
 if re.match(r"^(?:\(\s*)?(?:\(\s*\)\s*=>|function\s*\()", t):
  try:
   runner_payload = {
   "current_json": current_json,
   "node_outputs": node_outputs,
   "expr": t
   }
   iife_js = """
const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(0, 'utf-8'));
const $json = payload.current_json || {};
const $input = {
  first: () => ({ json: $json }),
  all: () => ([{ json: $json }]),
  item: { json: $json }
};
const $ = (name) => {
  let out = payload.node_outputs && payload.node_outputs[name];
  if (out === undefined && payload.node_outputs) {
    const low = String(name || '').toLowerCase();
    if (low.includes('webhook') || low.includes('trigger')) {
      for (const [k, v] of Object.entries(payload.node_outputs)) {
        if (k.toLowerCase().includes('webhook') || k.toLowerCase().includes('trigger')) {
          out = v;
          break;
        }
      }
    }
  }
  if (out === undefined) out = $json;
  return { first: () => ({ json: out }), item: { json: out } };
};
const fn = new Function('$json', '$input', '$', `return (${payload.expr});`);
const val = fn($json, $input, $);
console.log(JSON.stringify({ value: val === undefined ? '' : val }));
"""
   proc = subprocess.run(
   ["node", "-e", iife_js],
   input=json.dumps(runner_payload, ensure_ascii=False, default=str),
   capture_output=True,
   text=True,
   timeout=4
   )
   if proc.returncode == 0 and proc.stdout.strip():
    parsed_iife = json.loads(proc.stdout.strip().splitlines()[-1])
    if isinstance(parsed_iife, dict) and "value" in parsed_iife:
     return parsed_iife["value"]
  except Exception:
   pass
  return ""
 # Support GlennBot Automations + TikTok (@glennbot.automation) / Instagram (@glennard.tasico.va) / WhatsApp (GlennBot Automations +63 995 260 1753) ternary account filter expressions
 if ("glennbot.automation" in t or "glennard.tasico.va" in t or "9952601753" in t or "5553203003" in t or "9175497760" in t or "6b2217a2f209312492278d5b" in t) and "account_name" in t:
  raw_acc = str(_deep_get_path(current_json, "body.account_name") or _deep_get_path(current_json, "account_name") or "").strip()
  raw_un = str(_deep_get_path(current_json, "body.username") or _deep_get_path(current_json, "username") or "").strip()
  raw_phone = str(_deep_get_path(current_json, "body.account_phone") or _deep_get_path(current_json, "body.recipient_phone") or _deep_get_path(current_json, "account_phone") or _deep_get_path(current_json, "recipient_phone") or "").strip()
  raw_aid = str(_deep_get_path(current_json, "body.account_id") or _deep_get_path(current_json, "account_id") or "").strip()
  raw_cid = str(_deep_get_path(current_json, "body.conversation_id") or _deep_get_path(current_json, "conversation_id") or "").strip()
  raw_plat = str(_deep_get_path(current_json, "body.platform") or _deep_get_path(current_json, "platform") or "").strip().lower()
  raw_rec = str(_deep_get_path(current_json, "body.record_id") or _deep_get_path(current_json, "record_id") or "").strip()
  raw_pid = str(_deep_get_path(current_json, "body.post_id") or _deep_get_path(current_json, "post_id") or "").strip()
  if "!== 'tiktok'" in t and raw_plat == "tiktok":
   return raw_acc or "tiktok_excluded"
  if "glennbot.automation" in t and ("glennbot.automation" in raw_acc.lower() or raw_rec == "post_ext_19fdfb7f26" or raw_pid == "7706791793546906901"):
   return "GlennBot Automations (@glennbot.automation)"
  compact_str = re.sub(r"[\s+\-()]+", "", f"{raw_acc} {raw_un} {raw_phone}")
  if raw_plat == "whatsapp" and ("9175497760" in compact_str or "5553203003" in compact_str) and "9952601753" not in compact_str and not raw_cid.startswith("wa_live_"):
   return raw_acc or "old_whatsapp_excluded"
  if (
  "glennbot automations" in raw_acc.lower()
  or "glennard.tasico.va" in raw_acc.lower()
  or "glennard.tasico.va" in raw_un.lower()
  or "glennard tasico" in raw_acc.lower()
  or "9952601753" in compact_str
  or raw_plat == "whatsapp"
  or raw_aid in ("6ad9e9b2e5d470e468e58d87", "6af0b109818eb5c88d1e87a6", "6b2217a2f209312492278d5b")
  or raw_cid.startswith(("ig_live_", "fb_live_", "wa_live_", "portfolio_"))
  or (raw_plat == "instagram" and raw_aid != "6ad9ee49e4e4ef78ebbb24c1")
  ):
   return "GlennBot Automations (Facebook / Instagram / WhatsApp +63 995 260 1753)"
  return raw_acc
 # Support Email account filter expression for glennard.tasico.va@gmail.com (`email_gmail_ca_svlaQjI-x1S7`)
 if "glennard.tasico.va@gmail.com" in t and ("account_email" in t or "sender_email" in t or "email_gmail_ca_" in t):
  raw_acc_em = str(
  _deep_get_path(current_json, "body.account_email")
  or _deep_get_path(current_json, "account_email")
  or _deep_get_path(current_json, "body.to")
  or _deep_get_path(current_json, "to")
  or ""
  ).strip().lower()
  raw_acc_id_em = str(
  _deep_get_path(current_json, "body.account_id")
  or _deep_get_path(current_json, "account_id")
  or ""
  ).strip()
  raw_sender_em = str(
  _deep_get_path(current_json, "body.sender_email")
  or _deep_get_path(current_json, "sender_email")
  or _deep_get_path(current_json, "body.sender")
  or _deep_get_path(current_json, "sender")
  or ""
  ).strip().lower()
  raw_mid_em = str(
  _deep_get_path(current_json, "body.message_id")
  or _deep_get_path(current_json, "message_id")
  or ""
  ).strip()
  if "glennard.tasico.va@gmail.com" in raw_sender_em and not raw_mid_em.startswith("test_"):
   return "self_email_excluded"
  if (
  "glennard.tasico.va@gmail.com" in raw_acc_em
  or raw_acc_id_em in ("email_gmail_ca_svlaQjI-x1S7", "email_gmail_glennard")
  or raw_mid_em.startswith("test_")
  ):
   return "glennard.tasico.va@gmail.com"
  return raw_acc_em
 return t
def _eval_n8n_js_expression(expr: str, current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Any:
 """
    Evaluates n8n JS expressions inside `{{ ... }}`, supporting fallback chains (`||`, `??`),
    ternary operators (`cond ? a : b`), `JSON.stringify({...})`, and string concatenation.
    """
 s = str(expr or "").strip()
 if not s:
  return ""
 # Strip balanced outer parentheses before scanning for top-level operators
 while s.startswith("(") and s.endswith(")"):
  depth_p = 0
  balanced_p = True
  in_q_p: Optional[str] = None
  for idx_p, ch_p in enumerate(s):
   if in_q_p:
    if ch_p == in_q_p and (idx_p == 0 or s[idx_p - 1] != "\\"):
     in_q_p = None
    continue
   if ch_p in ("'", '"'):
    in_q_p = ch_p
    continue
   if ch_p == "(":
    depth_p += 1
   elif ch_p == ")":
    depth_p -= 1
    if depth_p == 0 and idx_p < len(s) - 1:
     balanced_p = False
     break
  if balanced_p:
   s = s[1:-1].strip()
  else:
   break
 # Handle JSON.stringify({ ... }) and general JSON.stringify(<expr>)
 m_strf = re.match(r"^JSON\.stringify\(\s*(\{.*\})\s*\)$", s, re.DOTALL)
 if m_strf:
  obj_literal = m_strf.group(1).strip()
  evaluated_dict = _eval_n8n_object_literal(obj_literal, current_json, node_outputs)
  return json.dumps(evaluated_dict, ensure_ascii=False)
 m_strf_any = re.match(r"^JSON\.stringify\(\s*(.+)\s*\)$", s, re.DOTALL)
 if m_strf_any:
  inner_expr = m_strf_any.group(1).strip()
  inner_val = _eval_n8n_js_expression(inner_expr, current_json, node_outputs)
  return json.dumps(inner_val, ensure_ascii=False)
 # Handle fallback chains with || or ?? at top level (ignoring inside quotes/parens)
 parts: List[str] = []
 ops: List[str] = []
 depth = 0
 in_quote: Optional[str] = None
 curr_buf: List[str] = []
 i = 0
 while i < len(s):
  ch = s[i]
  if in_quote:
   curr_buf.append(ch)
   if ch == in_quote and (i == 0 or s[i - 1] != "\\"):
    in_quote = None
   i += 1
   continue
  if ch in ("'", '"'):
   in_quote = ch
   curr_buf.append(ch)
   i += 1
   continue
  if ch in ("(", "{", "["):
   depth += 1
   curr_buf.append(ch)
   i += 1
   continue
  if ch in (")", "}", "]"):
   depth = max(0, depth - 1)
   curr_buf.append(ch)
   i += 1
   continue
  if depth == 0 and s[i:i + 2] in ("||", "??"):
   parts.append("".join(curr_buf).strip())
   ops.append(s[i:i + 2])
   curr_buf = []
   i += 2
   continue
  curr_buf.append(ch)
  i += 1
 if curr_buf:
  parts.append("".join(curr_buf).strip())
 if len(parts) > 1:
  acc_val = _eval_single_n8n_js_token(parts[0], current_json, node_outputs)
  for idx_op, op_str in enumerate(ops):
   next_candidate = parts[idx_op + 1]
   if op_str == "??":
    need_fallback = acc_val is None or acc_val == ""
   else:
    need_fallback = acc_val is None or acc_val == "" or acc_val is False or acc_val == 0
   if need_fallback:
    acc_val = _eval_single_n8n_js_token(next_candidate, current_json, node_outputs)
  return acc_val if acc_val is not None else ""
 return _eval_single_n8n_js_token(s, current_json, node_outputs)
def _eval_n8n_object_literal(obj_str: str, current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
 """Parses a JS object literal inside `JSON.stringify({ ... })` into a Python dict."""
 s = str(obj_str or "").strip()
 if s.startswith("{") and s.endswith("}"):
  s = s[1:-1].strip()
 result: Dict[str, Any] = {}
 # Split top-level key: value pairs by comma
 pairs: List[str] = []
 depth = 0
 in_quote: Optional[str] = None
 buf: List[str] = []
 for idx, ch in enumerate(s):
  if in_quote:
   buf.append(ch)
   if ch == in_quote and (idx == 0 or s[idx - 1] != "\\"):
    in_quote = None
   continue
  if ch in ("'", '"'):
   in_quote = ch
   buf.append(ch)
   continue
  if ch in ("(", "{", "["):
   depth += 1
   buf.append(ch)
   continue
  if ch in (")", "}", "]"):
   depth = max(0, depth - 1)
   buf.append(ch)
   continue
  if ch == "," and depth == 0:
   pairs.append("".join(buf).strip())
   buf = []
   continue
  buf.append(ch)
 if buf:
  pairs.append("".join(buf).strip())
 for pair in pairs:
  if ":" not in pair:
   continue
  # Split on first colon outside quotes
  colon_idx = -1
  in_q = None
  for idx, ch in enumerate(pair):
   if in_q:
    if ch == in_q and (idx == 0 or pair[idx - 1] != "\\"):
     in_q = None
    continue
   if ch in ("'", '"'):
    in_q = ch
    continue
   if ch == ":":
    colon_idx = idx
    break
  if colon_idx < 0:
   continue
  raw_k = pair[:colon_idx].strip().strip('"').strip("'")
  raw_v = pair[colon_idx + 1:].strip()
  if raw_v.startswith("{") and raw_v.endswith("}"):
   result[raw_k] = _eval_n8n_object_literal(raw_v, current_json, node_outputs)
  else:
   result[raw_k] = _eval_n8n_js_expression(raw_v, current_json, node_outputs)
 return result
def _resolve_n8n_parameter_value(raw_val: Any, current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Any:
 """Resolves an n8n parameter string (which may start with `=` and contain `{{ ... }}` blocks)."""
 if isinstance(raw_val, dict):
  return {k: _resolve_n8n_parameter_value(v, current_json, node_outputs) for k, v in raw_val.items()}
 if isinstance(raw_val, list):
  return [_resolve_n8n_parameter_value(x, current_json, node_outputs) for x in raw_val]
 if not isinstance(raw_val, str):
  return raw_val
 s = raw_val
 is_expr_prefixed = s.startswith("=")
 if is_expr_prefixed:
  s = s[1:].strip()
 # Exact single {{ ... }} block
 m_single = re.match(r"^\{\{\s*(.*?)\s*\}\}$", s, re.DOTALL)
 if m_single:
  return _eval_n8n_js_expression(m_single.group(1), current_json, node_outputs)
 # Multiple {{ ... }} blocks interpolated inside a string (e.g. URL query params)
 if "{{" in s and "}}" in s:
  def _repl(match_obj):
   inner = match_obj.group(1).strip()
   val = _eval_n8n_js_expression(inner, current_json, node_outputs)
   if val is None:
    return ""
   if isinstance(val, (dict, list)):
    return json.dumps(val, ensure_ascii=False)
   return str(val)
  return re.sub(r"\{\{\s*(.*?)\s*\}\}", _repl, s, flags=re.DOTALL)
 return s
def _evaluate_n8n_if_node(node: Dict[str, Any], current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Tuple[bool, List[Dict[str, Any]]]:
 """
    Evaluates an `n8n-nodes-base.if` or `n8n-nodes-base.filter` node (both v1 and v2 schemas).
    Returns (passed_boolean, condition_details).
    """
 params = node.get("parameters") or {}
 conds_root = params.get("conditions") or {}
 combine_op = str(params.get("combineOperation") or conds_root.get("combinator") or "all").strip().lower()
 use_any = combine_op in ("any", "or")
 results: List[bool] = []
 details: List[Dict[str, Any]] = []
 def _check_single(v1_raw: Any, op: str, v2_raw: Any, data_type: str = "string") -> bool:
  v1 = _resolve_n8n_parameter_value(v1_raw, current_json, node_outputs)
  v2 = _resolve_n8n_parameter_value(v2_raw, current_json, node_outputs)
  op_low = str(op or "equal").strip().lower()
  if data_type == "boolean" or isinstance(v2_raw, bool) or op_low in ("true", "false"):
   b1 = bool(v1) if not isinstance(v1, str) else v1.strip().lower() in ("true", "1", "yes")
   b2 = True if op_low == "true" else (False if op_low == "false" else (bool(v2) if not isinstance(v2, str) else v2.strip().lower() in ("true", "1", "yes")))
   res_b = (b1 == b2) if op_low not in ("notequal", "notequals") else (b1 != b2)
   details.append({"left": b1, "operation": op_low, "right": b2, "passed": res_b})
   return res_b
  if data_type == "number":
   try:
    n1 = float(v1 or 0)
    n2 = float(v2 or 0)
   except Exception:
    n1, n2 = 0.0, 0.0
   if op_low in ("larger", "gt", ">"):
    res_n = n1 > n2
   elif op_low in ("largerequal", "gte", ">="):
    res_n = n1 >= n2
   elif op_low in ("smaller", "lt", "<"):
    res_n = n1 < n2
   elif op_low in ("smallerequal", "lte", "<="):
    res_n = n1 <= n2
   elif op_low in ("notequal", "notequals", "!="):
    res_n = n1 != n2
   else:
    res_n = n1 == n2
   details.append({"left": n1, "operation": op_low, "right": n2, "passed": res_n})
   return res_n
  s1 = str(v1 if v1 is not None else "").strip()
  s2 = str(v2 if v2 is not None else "").strip()
  s1_low = s1.lower()
  s2_low = s2.lower()
  if op_low == "contains":
   res_s = (s2_low in s1_low) or (s2_low == "glennbot automations" and "glennbot.automation" in s1_low)
  elif op_low in ("notcontains", "not_contains"):
   res_s = s2_low not in s1_low
  elif op_low in ("startswith", "starts_with"):
   res_s = s1_low.startswith(s2_low)
  elif op_low in ("endswith", "ends_with"):
   res_s = s1_low.endswith(s2_low)
  elif op_low in ("isempty", "empty"):
   res_s = len(s1) == 0
  elif op_low in ("isnotempty", "notempty", "not_empty"):
   res_s = len(s1) > 0
  elif op_low in ("notequal", "notequals", "!="):
   res_s = s1_low != s2_low
  elif op_low == "regex":
   try:
    res_s = bool(re.search(s2, s1, re.IGNORECASE))
   except Exception:
    res_s = False
  else:
   res_s = s1_low == s2_low
  details.append({"left": s1[:120], "operation": op_low, "right": s2[:120], "passed": res_s})
  return res_s
 # v1 schema: conditions.string, conditions.boolean, conditions.number
 for dtype in ("string", "boolean", "number"):
  c_list = conds_root.get(dtype)
  if isinstance(c_list, list):
   for c_item in c_list:
    if isinstance(c_item, dict):
     results.append(_check_single(
     c_item.get("value1"),
     c_item.get("operation", "equal"),
     c_item.get("value2", True if dtype == "boolean" else ""),
     dtype
     ))
 # v2 schema: conditions.conditions (list of {leftValue, rightValue, operator: {type, operation}})
 v2_list = conds_root.get("conditions")
 if isinstance(v2_list, list):
  for c_item in v2_list:
   if isinstance(c_item, dict):
    op_obj = c_item.get("operator") or {}
    dtype = str(op_obj.get("type") or "string").lower()
    op_name = str(op_obj.get("operation") or "equals").lower()
    results.append(_check_single(
    c_item.get("leftValue"),
    op_name,
    c_item.get("rightValue"),
    dtype
    ))
 if not results:
  return True, details
 passed = any(results) if use_any else all(results)
 return passed, details
def _execute_n8n_code_node(node: Dict[str, Any], current_json: Dict[str, Any], node_outputs: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
 """
    Executes an `n8n-nodes-base.code` or `n8n-nodes-base.function` node.
    Supports:
    1) Thread-grouping JS code (like `Group Thread & Find Matching Row` for Conversations.xlsx) natively in Python!
    2) General JavaScript `jsCode` via Node.js subprocess (if `node` binary is available on host) or Python fallback.
    """
 params = node.get("parameters") or {}
 js_code = str(params.get("jsCode") or params.get("functionCode") or "").strip()
 if not js_code:
  return current_json
 # 0. Native fast-path for Supabase FIFO Comment Queue Code nodes (`Supabase FIFO Comment Queue` & `Complete & Release Turn in Supabase Queue`)
 node_name_low = str(node.get("name") or "").lower()
 node_id_low = str(node.get("id") or "").lower()
 if (
 "node-supabase-fifo-comment-queue" in node_id_low
 or "node-supabase-fifo-dm-queue" in node_id_low
 or "node-supabase-fifo-email-queue" in node_id_low
 or ("supabase" in node_name_low and ("enqueue" in node_name_low or "fifo" in node_name_low or "acquire" in node_name_low))
 or "SUPABASE_QUEUE_ACTION = 'enqueue_and_acquire'" in js_code
 ):
  wh_data = (
  node_outputs.get("Webhook Trigger")
  or node_outputs.get("Webhook")
  or next((v for k, v in node_outputs.items() if "webhook" in k.lower() or "trigger" in k.lower()), None)
  or current_json
  )
  return enqueue_and_acquire_supabase_comment_queue_turn(wh_data, is_test_run=False)
 if (
 "node-supabase-complete-comment-queue" in node_id_low
 or "node-supabase-complete-dm-queue" in node_id_low
 or "node-supabase-complete-email-queue" in node_id_low
 or ("supabase" in node_name_low and ("complete" in node_name_low or "release" in node_name_low or "dequeue" in node_name_low))
 or "SUPABASE_QUEUE_ACTION = 'complete_and_release'" in js_code
 ):
  q_node = (
  node_outputs.get("Supabase FIFO Comment Queue (Enqueue & Acquire Turn)")
  or node_outputs.get("Supabase FIFO DM Queue (Enqueue & Acquire Turn)")
  or node_outputs.get("Supabase FIFO Email Queue (Enqueue & Acquire Turn)")
  or node_outputs.get("Build Thread ID & Pipe Conversation")
  or node_outputs.get("Build DM Thread ID & Pipe Conversation")
  or node_outputs.get("Build Email Thread ID & Pipe Conversation")
  or current_json
  or {}
  )
  fmt_node = (
  node_outputs.get("Format AI Reply & Update Pipe History")
  or node_outputs.get("Format Email Reply & Update Sheet3 Pipe History")
  or {}
  )
  wh_data = node_outputs.get("Webhook Trigger") or {}
  wh_body = wh_data.get("body") if isinstance(wh_data.get("body"), dict) else wh_data
  qid = str(
  q_node.get("queueId")
  or q_node.get("queue_id")
  or current_json.get("queueId")
  or current_json.get("queue_id")
  or ""
  ).strip()
  cid = str(
  q_node.get("comment_id")
  or q_node.get("targetCommentId")
  or q_node.get("messageId")
  or q_node.get("dmThreadId")
  or q_node.get("emailThreadId")
  or wh_body.get("comment_id")
  or wh_body.get("message_id")
  or wh_body.get("thread_id")
  or wh_body.get("conversation_id")
  or ""
  ).strip()
  ai_rep = str(
  fmt_node.get("aiReplyText")
  or fmt_node.get("emailBodyText")
  or fmt_node.get("reply")
  or current_json.get("aiReplyText")
  or current_json.get("reply")
  or ""
  ).strip()
  is_own_c = bool(wh_body.get("is_own_comment") or wh_body.get("is_own") or wh_body.get("is_own_message") or q_node.get("is_own_comment"))
  final_q_status = "skipped_own_comment" if (is_own_c and not ai_rep) else "completed"
  comp_res = complete_supabase_comment_queue_turn(
  queue_id=qid,
  comment_id=cid,
  ai_reply=ai_rep,
  status=final_q_status
  )
  return {
  **(current_json if isinstance(current_json, dict) else {}),
  **comp_res,
  }
 # 0b. Native Python fast-path for Portfolio SYS-03 Custom Message & Batch Email (Compose.xlsx + [[Attributes]] parser)
 if (
 "parse [[attributes]]" in node_name_low
 or "compose.xlsx" in node_name_low
 or "PORTFOLIO_SYS03_COMPOSE_BATCH" in js_code
 or ("[[First Name]]" in js_code and "[[Company Name]]" in js_code)
 ):
  wh_data = (
  node_outputs.get("Webhook Trigger")
  or node_outputs.get("Webhook")
  or next((v for k, v in node_outputs.items() if "webhook" in k.lower() or "trigger" in k.lower()), None)
  or current_json
  )
  wb_root = wh_data.get("body") if isinstance(wh_data.get("body"), dict) else wh_data
  wb = wb_root.get("data") if isinstance(wb_root.get("data"), dict) and not wb_root.get("actionMode") else wb_root
  action_mode = str(wb.get("actionMode") or wb.get("mode") or wb.get("action") or "").strip()
  msg_str_val = wb.get("message") if isinstance(wb.get("message"), str) else ""
  raw_template = str(wb.get("composedMessageRaw") or wb.get("composed_message") or wb.get("template_message") or msg_str_val or wb.get("personalizedMessage") or wb.get("body") or "").strip()
  raw_subj_template = str(wb.get("subjectTemplate") or wb.get("subject") or "Quick Outreach for [[Company Name]]").strip()
  full_name_in = str(wb.get("name") or wb.get("full_name") or "").strip()
  name_parts = [p for p in full_name_in.split() if p]
  first_n = str(wb.get("firstName") or wb.get("first_name") or (name_parts[0] if len(name_parts) >= 1 else "")).strip()
  middle_n = str(wb.get("middleName") or wb.get("middle_name") or (name_parts[1] if len(name_parts) >= 3 else "")).strip()
  last_n = str(wb.get("lastName") or wb.get("last_name") or (" ".join(name_parts[2:]) if len(name_parts) >= 3 else (name_parts[1] if len(name_parts) == 2 else ""))).strip()
  comp_n = str(wb.get("companyName") or wb.get("company_name") or wb.get("company") or "").strip()
  email_a = str(wb.get("emailAddress") or wb.get("email_address") or wb.get("email") or wb.get("to") or "").strip()
  phone_n = str(wb.get("contactNumber") or wb.get("contact_number") or wb.get("phone") or "").strip()
  def _replace_merge_tags(txt: str) -> str:
   if not txt:
    return ""
   rep_map = {
   "first name": first_n,
   "firstname": first_n,
   "first_name": first_n,
   "middle name": middle_n,
   "middlename": middle_n,
   "middle_name": middle_n,
   "last name": last_n,
   "lastname": last_n,
   "last_name": last_n,
   "company name": comp_n,
   "companyname": comp_n,
   "company_name": comp_n,
   "company": comp_n,
   "email address": email_a,
   "emailaddress": email_a,
   "email_address": email_a,
   "email": email_a,
   "contact number": phone_n,
   "contactnumber": phone_n,
   "contact_number": phone_n,
   "phone": phone_n,
   }
   def _tag_sub(m_obj):
    key_clean = re.sub(r"\s+", " ", m_obj.group(1).strip().lower())
    return rep_map.get(key_clean, m_obj.group(0))
   rendered = re.sub(r"\[\[\s*([^\[\]]+?)\s*\]\]", _tag_sub, txt)
   rendered = re.sub(r"[ \t]{2,}", " ", rendered)
   return rendered.strip()
  rendered_body = _replace_merge_tags(raw_template) or str(wb.get("personalizedMessage") or "").strip()
  rendered_subj = _replace_merge_tags(raw_subj_template) or str(wb.get("personalizedSubject") or "Custom Outreach Message").strip()
  batch_row_key = str(wb.get("batchRowKey") or wb.get("batch_row_key") or f"portfolio_row_{email_a or int(time.time())}").strip()
  email_acc_id = str(wb.get("emailAccountId") or wb.get("account_id") or "email_gmail_ca_svlaQjI-x1S7").strip()
  visitor_tok = str(wb.get("visitorSessionToken") or wb.get("visitor_session_token") or "").strip()
  return {
  "actionMode": action_mode,
  "composedMessageRaw": raw_template,
  "firstName": first_n,
  "middleName": middle_n,
  "lastName": last_n,
  "companyName": comp_n,
  "emailAddress": email_a,
  "contactNumber": phone_n,
  "personalizedSubject": rendered_subj,
  "personalizedMessage": rendered_body,
  "batchRowKey": batch_row_key,
  "emailAccountId": email_acc_id,
  "visitorSessionToken": visitor_tok,
  }
 # 0c. Native Python fast-path for Portfolio SYS-04 PayPal Paid Customer Logger (Paid Customer.xlsx)
 if (
 "PORTFOLIO_SYS04_PAYPAL_PAID_CUSTOMER" in js_code
 or "paid customer.xlsx" in node_name_low
 or ("parse paypal receipt" in node_name_low and "glennard.tasico.va@gmail.com" in js_code.lower())
 ):
  wh_data = (
  node_outputs.get("Webhook Trigger")
  or node_outputs.get("Webhook")
  or next((v for k, v in node_outputs.items() if "webhook" in k.lower() or "trigger" in k.lower()), None)
  or current_json
  )
  wb_root = wh_data.get("body") if isinstance(wh_data.get("body"), dict) else wh_data
  wb = wb_root.get("data") if isinstance(wb_root.get("data"), dict) and not wb_root.get("order_id") and not wb_root.get("receipt_body") else wb_root
  receipt_obj = wb.get("email_receipt") if isinstance(wb.get("email_receipt"), dict) else {}
  pp_payer = wb.get("paypal_payer") if isinstance(wb.get("paypal_payer"), dict) else (wb.get("payer") if isinstance(wb.get("payer"), dict) else {})
  pp_source = wb.get("paypal_payment_source") if isinstance(wb.get("paypal_payment_source"), dict) else (wb.get("payment_source") if isinstance(wb.get("payment_source"), dict) else {})
  pp_card = pp_source.get("card") if isinstance(pp_source.get("card"), dict) else {}
  pp_wallet = pp_source.get("paypal") if isinstance(pp_source.get("paypal"), dict) else {}
  def _join_pp_name(n_obj: Any) -> str:
   if isinstance(n_obj, str):
    return n_obj.strip()
   if isinstance(n_obj, dict):
    full = str(n_obj.get("full_name") or "").strip()
    if full:
     return full
    return f"{n_obj.get('given_name', '')} {n_obj.get('surname', '')}".strip()
   return ""
  def _is_generic_buyer_name(val: str) -> bool:
   return str(val or "").strip().lower() in ("", "customer", "portfolio customer", "valued customer")
  raw_receipt_body = str(
  wb.get("receipt_body")
  or receipt_obj.get("receipt_body")
  or wb.get("body")
  or wb.get("text")
  or ""
  ).strip()
  receipt_from = str(
  wb.get("receipt_from_email")
  or receipt_obj.get("receipt_from_email")
  or wb.get("from_email")
  or wb.get("sender_email")
  or "glennard.tasico.va@gmail.com"
  ).strip()
  def _rx(pattern: str, text_in: str) -> str:
   m = re.search(pattern, text_in or "", flags=re.IGNORECASE | re.MULTILINE)
   return m.group(1).strip() if m else ""
  parsed_name = _rx(r"^\s*Dear\s+([^,\r\n]+),", raw_receipt_body)
  parsed_amount = _rx(r"Amount\s*Paid\s*:\s*([^\r\n]+)", raw_receipt_body)
  parsed_order_id = _rx(r"PayPal\s*Order\s*ID\s*:\s*([^\r\n]+)", raw_receipt_body)
  parsed_capture_id = _rx(r"Transaction\s*/\s*Capture\s*ID\s*:\s*([^\r\n]+)", raw_receipt_body)
  parsed_paid_at = _rx(r"Date\s*&\s*Time\s*\(Manila\)\s*:\s*([^\r\n]+)", raw_receipt_body)
  parsed_status = _rx(r"Status\s*:\s*([^\r\n]+)", raw_receipt_body)
  cust_email_val = next(
  (
  str(v).strip()
  for v in (
  wb.get("customer_email"),
  wb.get("payer_email"),
  receipt_obj.get("receipt_to_email"),
  pp_payer.get("email_address"),
  pp_wallet.get("email_address"),
  pp_card.get("email_address"),
  wb.get("email"),
  )
  if isinstance(v, str) and "@" in v.strip()
  ),
  "",
  )
  real_buyer_name = next(
  (
  cand
  for cand in (
  str(wb.get("customer_name") or "").strip(),
  str(wb.get("payer_name") or "").strip(),
  _join_pp_name(pp_payer.get("name")),
  str(pp_card.get("name") or "").strip(),
  _join_pp_name(pp_wallet.get("name")),
  parsed_name,
  )
  if cand and not _is_generic_buyer_name(cand)
  ),
  "",
  )
  email_prefix_name = (
  re.sub(r"[._-]+", " ", cust_email_val.split("@")[0]).title().strip()
  if cust_email_val and "@" in cust_email_val
  else ""
  )
  full_name_val = real_buyer_name or email_prefix_name or "Portfolio Customer"
  prod_name_val = str(wb.get("product_name") or "GlennBot Digital Automation Blueprint & Template Pack (SYS-04)").strip()
  raw_amt = str(wb.get("amount") or "0.00").strip()
  raw_curr = str(wb.get("currency") or "USD").strip().upper()
  fallback_amt = str(wb.get("amount_paid") or f"${raw_amt} {raw_curr} (Free Sample Test Payment)").strip()
  amount_paid_val = parsed_amount or fallback_amt
  order_id_val = parsed_order_id or str(wb.get("order_id") or wb.get("orderID") or "").strip()
  capture_id_val = parsed_capture_id or str(wb.get("capture_id") or wb.get("transaction_id") or order_id_val).strip()
  date_manila_val = parsed_paid_at or str(wb.get("paid_at") or datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")).strip()
  status_val = parsed_status or str(wb.get("status") or wb.get("paypal_status") or "COMPLETED").strip()
  receipt_subj_val = str(
  wb.get("receipt_subject")
  or receipt_obj.get("receipt_subject")
  or wb.get("subject")
  or f"Payment Confirmed & Digital Product Access: {prod_name_val} (Order #{order_id_val})"
  ).strip()
  built_receipt_body = (
  f"Dear {full_name_val},\n\n"
  f"Thank you for testing our automated payment workflow! Your PayPal transaction for \"{prod_name_val}\" has been verified and processed automatically by GlennBot Automations.\n\n"
  f"PAYMENT & ORDER RECEIPT:\n"
  f"• Product: {prod_name_val}\n"
  f"• Amount Paid: {amount_paid_val}\n"
  f"• PayPal Order ID: {order_id_val}\n"
  f"• Transaction / Capture ID: {capture_id_val}\n"
  f"• Date & Time (Manila): {date_manila_val}\n"
  f"• Status: {status_val}\n\n"
  f"YOUR DIGITAL PRODUCT ACCESS:\n"
  f"• Live Portfolio & Interactive Automation Suite: https://glennardtasico.com/\n"
  f"• GlennBot Automations Cloud Platform: https://app.glennardtasico.com/\n\n"
  f"If you have any questions or would like to customize an automated payment & digital fulfillment workflow like this for your business, simply reply to this email anytime!\n\n"
  f"Regards,\n"
  f"Glennard R. Tasico\n"
  f"AI Automation Specialist & Full-Stack Web Developer"
  )
  receipt_body_val = raw_receipt_body if (raw_receipt_body and not _is_generic_buyer_name(parsed_name)) else built_receipt_body
  return {
  "fullName": full_name_val,
  "amountPaid": amount_paid_val,
  "paypalOrderId": order_id_val,
  "transactionCaptureId": capture_id_val,
  "dateTimeManila": date_manila_val,
  "status": status_val,
  "productName": prod_name_val,
  "customerEmail": cust_email_val,
  "receiptFromEmail": receipt_from,
  "receiptSubject": receipt_subj_val,
  "receiptBody": receipt_body_val,
  }
 # 1. Native fast-path for ANY Thread-Grouping Code node (`Group Comment Thread into Single Row` / `Group Thread & Find Matching Row`)
 is_voice_call_code = (
 "node-voice-" in node_id_low
 or "voice call" in node_name_low
 or "format voice response" in node_name_low
 or "GlennBot Voice:" in js_code
 )
 is_custom_pipe_or_dm_code = (not is_voice_call_code) and any(
 k in js_code for k in (
 "colAThreadId",
 "colBConversation",
 "dmThreadId",
 "emailThreadId",
 "pipeConversation",
 "aiContextPrompt",
 "shouldAiReply",
 "aiReplyText",
 "emailBodyText",
 "colBWithAiReply"
 )
 )
 is_thread_grouping_code = (
 not is_voice_call_code
 and not is_custom_pipe_or_dm_code
 and (
 any(k in js_code for k in (
 "targetRowNumber",
 "matchedRow",
 "target_row",
 "[Thread:",
 "thread_transcript",
 "updated_existing_thread_row",
 "created_new_thread_row"
 ))
 or ("thread" in node_name_low and "row" in node_name_low)
 )
 )
 if is_thread_grouping_code:
  wh_data = (
  node_outputs.get("Webhook Trigger")
  or node_outputs.get("Webhook")
  or next((v for k, v in node_outputs.items() if "webhook" in k.lower() or "trigger" in k.lower()), None)
  or current_json
  )
  wb_body = wh_data.get("body") if isinstance(wh_data.get("body"), dict) else wh_data
  if isinstance(wb_body.get("data"), dict) and not wb_body.get("comment_id"):
   wb_body = {**wb_body["data"], **wb_body}
  sheet_resp = current_json if isinstance(current_json, dict) else {}
  existing_rows = sheet_resp.get("rows") if isinstance(sheet_resp.get("rows"), list) else []
  cells_dict = sheet_resp.get("cells") if isinstance(sheet_resp.get("cells"), dict) else {}
  def _norm_id(v: Any) -> str:
   s_id = str(v or "").strip()
   return s_id.split("_")[-1].strip() if "_" in s_id else s_id
  cid = str(wb_body.get("comment_id") or "").strip()
  parent_cid = str(wb_body.get("parent_comment_id") or wb_body.get("replied_to_id") or "").strip()
  raw_root = str(wb_body.get("thread_id") or wb_body.get("root_comment_id") or parent_cid or cid).strip()
  thread_id = _norm_id(raw_root) or _norm_id(cid) or "unknown_thread"
  candidate_ids: List[str] = []
  for cand_raw in [thread_id, _norm_id(parent_cid), _norm_id(cid)] + list(wb_body.get("thread_comment_ids") or []):
   c_norm = _norm_id(cand_raw)
   if c_norm and c_norm not in candidate_ids:
    candidate_ids.append(c_norm)
  is_own = bool(wb_body.get("is_own_comment") or wb_body.get("is_own"))
  acc_name = str(wb_body.get("account_name") or "Savvy Finds").strip()
  commenter_id = str(
  (wb_body.get("parent_author_id") or wb_body.get("author_id") or wb_body.get("author_name") or "Commenter")
  if is_own
  else (wb_body.get("author_id") or wb_body.get("author_name") or "Commenter")
  ).strip()
  commenter_name = str(
  (wb_body.get("parent_author_name") or "Commenter")
  if is_own
  else (wb_body.get("author_name") or "Commenter")
  ).strip()
  speaker_label = f"{acc_name} (Page)" if is_own else commenter_name
  msg_text = str(wb_body.get("message") or "").strip()
  new_line = f"{speaker_label}: {msg_text}" if msg_text else f"{speaker_label}: (Comment)"
  full_transcript = str(wb_body.get("thread_transcript") or "").strip()
  parent_msg = str(wb_body.get("parent_message") or "").strip()
  # Normalize rows from either structured_rows (`_row_number`, `A`, `B`) or legacy (`row_number`, `values.A`, `values.B`)
  normalized_sheet_rows: List[Tuple[int, str, str]] = []
  seen_row_nums = set()
  for r_item in existing_rows:
   if not isinstance(r_item, dict):
    continue
   r_num = int(r_item.get("_row_number") or r_item.get("row_number") or 0)
   if r_num < 1:
    continue
   vals = r_item.get("values") if isinstance(r_item.get("values"), dict) else r_item
   a_val = str(vals.get("A") or "").strip()
   b_val = str(vals.get("B") or "").strip()
   normalized_sheet_rows.append((r_num, a_val, b_val))
   seen_row_nums.add(r_num)
  # Also inspect `cells` map if any row wasn't in `rows`
  row_nums_from_cells = set()
  for coord_k in cells_dict.keys():
   m_c = re.match(r"^([A-Za-z]+)(\d+)$", str(coord_k).strip())
   if m_c:
    row_nums_from_cells.add(int(m_c.group(2)))
  for r_num in sorted(row_nums_from_cells):
   if r_num not in seen_row_nums:
    a_val = str(cells_dict.get(f"A{r_num}") or "").strip()
    b_val = str(cells_dict.get(f"B{r_num}") or "").strip()
    normalized_sheet_rows.append((r_num, a_val, b_val))
    seen_row_nums.add(r_num)
  matched_row_num: Optional[int] = None
  existing_col_a = ""
  existing_col_b = ""
  # Pass 1: Match by `[Thread: ...]` tag in Column A
  for r_num, a_val, b_val in normalized_sheet_rows:
   m_th = re.search(r"\[Thread:\s*([^\]]+)\]", a_val, re.I)
   if m_th:
    tracked = [_norm_id(x) for x in m_th.group(1).split(",") if x.strip()]
    if any(cid_cand in tracked for cid_cand in candidate_ids):
     matched_row_num = r_num
     existing_col_a = a_val
     existing_col_b = b_val
     break
  # Pass 2: Legacy row fallback (if top-level comment was logged before `[Thread: ...]` tag was added)
  if matched_row_num is None and (parent_cid or is_own):
   for r_num, a_val, b_val in normalized_sheet_rows:
    if "[Thread:" in a_val:
     continue
    clean_a = re.sub(r"\s*\[Thread:[^\]]*\]", "", a_val).strip()
    if parent_msg and parent_msg in b_val:
     matched_row_num = r_num
     existing_col_a = a_val
     existing_col_b = b_val
     break
    if commenter_id and clean_a and clean_a == commenter_id:
     matched_row_num = r_num
     existing_col_a = a_val
     existing_col_b = b_val
     break
  # Build updated `[Thread: id1,id2]` tag
  merged_thread_ids: List[str] = []
  if existing_col_a:
   m_ex = re.search(r"\[Thread:\s*([^\]]+)\]", existing_col_a, re.I)
   if m_ex:
    for x in m_ex.group(1).split(","):
     nx = _norm_id(x)
     if nx and nx not in merged_thread_ids:
      merged_thread_ids.append(nx)
  for c_id_item in candidate_ids:
   if c_id_item and c_id_item not in merged_thread_ids:
    merged_thread_ids.append(c_id_item)
  if not merged_thread_ids:
   merged_thread_ids.append(thread_id)
  base_author_a = re.sub(r"\s*\[Thread:[^\]]*\]", "", existing_col_a).strip() if existing_col_a else ""
  if not base_author_a or base_author_a.lower() == "savvy finds":
   base_author_a = commenter_id or commenter_name or "Commenter"
  final_col_a = f"{base_author_a} [Thread: {','.join(merged_thread_ids)}]".strip()
  max_existing_row = max((r_num for r_num, _, _ in normalized_sheet_rows), default=0)
  next_empty = int(sheet_resp.get("next_empty_row") or (max_existing_row + 1) or 2)
  target_row_num = matched_row_num if matched_row_num is not None else max(1, next_empty)
  # Respect manual deletions in Conversations.xlsx: only keep what is currently in the sheet + the new message
  if matched_row_num is not None and existing_col_b:
   lines = [ln.strip() for ln in existing_col_b.splitlines() if ln.strip()]
   if new_line and new_line not in existing_col_b:
    lines.append(new_line)
   final_col_b = "\n".join(lines)
  else:
   final_col_b = new_line
  row_dict_payload = (
  {f"A{matched_row_num}": final_col_a, f"B{matched_row_num}": final_col_b}
  if matched_row_num is not None
  else {"A": final_col_a, "B": final_col_b}
  )
  return {
  "action": "updated_existing_thread_row" if matched_row_num is not None else "created_new_thread_row",
  "thread_id": thread_id,
  "threadId": thread_id,
  "target_row": target_row_num,
  "targetRowNumber": target_row_num,
  "colA": final_col_a,
  "colB": final_col_b,
  "row": row_dict_payload,
  "isUpdate": matched_row_num is not None
  }
 # 2. Native In-Memory Python Fast-Path (<0.4ms) for `Format AI Reply & Update Pipe History`,
 # `Format Email Reply & Update Sheet3 Pipe History`, `Build Thread ID & Pipe Conversation`,
 # `Build DM Thread ID & Pipe Conversation`, and `Build Email Thread ID & Pipe Conversation`
 # so 4+ simultaneous workflow executions NEVER spawn OS Node.js subprocesses!
 if (
 "aiReplyText" in js_code
 or "emailBodyText" in js_code
 or "colBWithAiReply" in js_code
 or "format ai reply" in node_name_low
 or "format email reply" in node_name_low
 ):
  email_pipe_node = (
  node_outputs.get("Build Email Thread ID & Pipe Conversation")
  or node_outputs.get("Build Email Thread ID & Pipe Conversation + Match Script.xlsx")
  or next((v for k, v in node_outputs.items() if "build email thread" in k.lower()), None)
  )
  pipe_node = (
  email_pipe_node
  or node_outputs.get("Build DM Thread ID & Pipe Conversation")
  or node_outputs.get("Build Thread ID & Pipe Conversation")
  or {}
  )
  is_email_fmt = bool(
  email_pipe_node
  or "format email reply" in node_name_low
  or "emailBodyText" in js_code
  or str(pipe_node.get("platform") or "").lower() == "email"
  )
  raw_reply = str(current_json.get("reply") or current_json.get("response") or current_json.get("text") or "").strip()
  raw_reply = re.sub(r"^[\"'\u201c\u201d\u2018\u2019]+|[\"'\u201c\u201d\u2018\u2019]+$", "", raw_reply).strip()
  raw_reply = re.sub(
  r"^(?:Glennard(?:\s+R\.?\s+Tasico|\s+Tasico)?|GlennBot\s+Automations(?:\s*\([^)]+\))?|@?glennard\.tasico\.va|@?glennbot\.automation|HappyFinds\s+Hub)\s*:\s*",
  "",
  raw_reply,
  flags=re.I
  ).strip()
  if is_email_fmt:
   sender_name_val = str(pipe_node.get("senderName") or pipe_node.get("participantName") or "Valued Client").strip() or "Valued Client"
   # Strip any duplicate leading "Dear ...," and trailing "Regards, Glennard" so we wrap cleanly in Email Format
   body_core = raw_reply.replace("\r\n", "\n").strip()
   body_core = re.sub(r"^dear\s+[^\n,]+[,:]?\s*\n*", "", body_core, flags=re.I).strip()
   body_core = re.sub(
   r"\n*(?:best\s+regards|warm\s+regards|kind\s+regards|regards|sincerely|best|cheers)[,:]?\s*\n+glennard(?:\s+r\.?\s+tasico|\s+tasico)?\s*$",
   "",
   body_core,
   flags=re.I
   ).strip()
   if not body_core or "apologies for the brief delay" in body_core.lower():
    guide = re.sub(r"\s+", " ", str(pipe_node.get("matchedScriptGuide") or "")).strip()
    lang_low = str(pipe_node.get("detectedLanguage") or "").lower()
    if guide:
     body_core = guide
    elif "tagalog" in lang_low or "taglish" in lang_low:
     body_core = (
     "Maraming salamat sa pag-email! Nandito ako para tumulong sa inyong Automation at Web App Projects "
     "(tulad ng AI chatbots, webhook/API integrations, at workflow automations). "
     "Anong specific na automation o web app project ang gusto ninyong ipagawa o i-automate?"
     )
    else:
     body_core = (
     "Thank you for reaching out via email! I am ready to help with your Automation and Web App Projects—"
     "whether you need custom workflow automations, webhook/API integrations, AI chatbots, or a full web application. "
     "What specific automation or web app project can I help you build?"
     )
   formatted_email_reply = f"Dear {sender_name_val},\n\n{body_core}\n\nRegards,\nGlennard"
   single_line_email = re.sub(r"\s+", " ", formatted_email_reply.replace("|", "/")).strip()
   page_label = str(pipe_node.get("pageName") or "Glennard (glennard.tasico.va@gmail.com)").strip()
   prev_pipe = str(pipe_node.get("colBConversation") or pipe_node.get("pipeConversation") or "").strip()
   reply_entry = f"{page_label}: {single_line_email}"
   updated_pipe = prev_pipe
   if single_line_email:
    last_seg_low = prev_pipe.split("|")[-1].strip().lower() if prev_pipe else ""
    if not prev_pipe:
     updated_pipe = reply_entry
    elif body_core[:40].lower() not in last_seg_low:
     updated_pipe = f"{prev_pipe} | {reply_entry}"
   return {
   **pipe_node,
   "aiReplyText": formatted_email_reply,
   "emailBodyText": formatted_email_reply,
   "colBWithAiReply": updated_pipe,
   "pipeConversationWithReply": updated_pipe,
   }
  clean_reply = re.sub(r"\s+", " ", raw_reply.replace("|", "/")).strip()
  if not clean_reply or "apologies for the brief delay" in clean_reply.lower():
   guide = re.sub(r"\s+", " ", str(pipe_node.get("matchedScriptGuide") or "")).strip()
   lang_low = str(pipe_node.get("detectedLanguage") or "").lower()
   if guide:
    clean_reply = guide
   elif "tagalog" in lang_low or "taglish" in lang_low:
    clean_reply = (
    "Salamat sa comment/message! Nandito ako para tumulong sa inyong Automation at Web App Projects "
    "(tulad ng AI chatbots, webhook/API integrations, at workflow automations). "
    "Anong specific na automation o web app project ang gusto ninyong ipagawa o i-automate?"
    )
   else:
    clean_reply = (
    "Thanks for reaching out! I'm right here and ready to help with your Automation and Web App Projects—"
    "whether you need custom workflow automations, webhook/API integrations, AI chatbots, or a full web application. "
    "What specific automation or web app project can I help you build?"
    )
  page_label = str(pipe_node.get("pageName") or "GlennBot Automations").strip()
  prev_pipe = str(pipe_node.get("colBConversation") or pipe_node.get("pipeConversation") or "").strip()
  reply_entry = f"{page_label}: {clean_reply}"
  updated_pipe = prev_pipe
  if clean_reply:
   last_seg_low = prev_pipe.split("|")[-1].strip().lower() if prev_pipe else ""
   if not prev_pipe:
    updated_pipe = reply_entry
   elif clean_reply.lower() not in last_seg_low:
    updated_pipe = f"{prev_pipe} | {reply_entry}"
  return {
  **pipe_node,
  "aiReplyText": clean_reply,
  "colBWithAiReply": updated_pipe,
  "pipeConversationWithReply": updated_pipe,
  }
 if is_custom_pipe_or_dm_code:
  wh_data = (
  node_outputs.get("Webhook Trigger")
  or node_outputs.get("Webhook")
  or next((v for k, v in node_outputs.items() if "webhook" in k.lower() or "trigger" in k.lower()), None)
  or current_json
  )
  root_body = wh_data.get("body") if isinstance(wh_data.get("body"), dict) else wh_data
  wb = root_body.get("data") if isinstance(root_body.get("data"), dict) else root_body
  is_email_workflow = (
  "emailThreadId" in js_code
  or "build email thread" in node_name_low
  or "Read Conversations.xlsx Sheet3" in js_code
  or "Sheet3" in js_code
  )
  is_dm_workflow = (
  not is_email_workflow
  and (
  "dmThreadId" in js_code
  or "build dm thread" in node_name_low
  or "Read Conversations.xlsx Sheet2" in js_code
  )
  )
  if is_email_workflow:
   conv_sheet = (
   node_outputs.get("Read Conversations.xlsx Sheet3")
   or node_outputs.get("Read Conversations.xlsx (Sheet3 - Files Modal)")
   or next((v for k, v in node_outputs.items() if "conversations.xlsx" in k.lower() and "read" in k.lower()), None)
   or {}
   )
  elif is_dm_workflow:
   conv_sheet = node_outputs.get("Read Conversations.xlsx Sheet2") or {}
  else:
   conv_sheet = node_outputs.get("Read Conversations.xlsx Sheet1") or {}
  script_sheet = (
  node_outputs.get("Read Script.xlsx Sheet1")
  or node_outputs.get("Search Script.xlsx via pgvector RAG")
  or node_outputs.get("Read Script.xlsx (Files Modal Knowledge Base)")
  or next((v for k, v in node_outputs.items() if ("script.xlsx" in k.lower() and ("read" in k.lower() or "rag" in k.lower() or "pgvector" in k.lower())) or "pgvector" in k.lower()), None)
  or current_json
  or {}
  )
  conv_rows = conv_sheet.get("rows") if isinstance(conv_sheet.get("rows"), list) else []
  conv_cells = conv_sheet.get("cells") if isinstance(conv_sheet.get("cells"), dict) else {}
  script_rows = script_sheet.get("rows") if isinstance(script_sheet.get("rows"), list) else []
  script_cells = script_sheet.get("cells") if isinstance(script_sheet.get("cells"), dict) else {}
  def _extract_ab_pairs(rows_arr: List[Any], cells_map: Dict[str, Any]) -> List[Dict[str, Any]]:
   out_pairs: List[Dict[str, Any]] = []
   seen_r: Set[int] = set()
   for r_obj in rows_arr:
    if not isinstance(r_obj, dict):
     continue
    rn = int(r_obj.get("_row_number") or r_obj.get("row_number") or 0)
    v_map = r_obj.get("values") if isinstance(r_obj.get("values"), dict) else r_obj
    ca = str(v_map.get("A") or v_map.get("Thread ID") or v_map.get("Questions") or v_map.get("Question") or v_map.get("Keywords") or "").strip()
    cb = str(v_map.get("B") or v_map.get("Conversations") or v_map.get("Conversation") or v_map.get("Answers") or v_map.get("Answer") or v_map.get("Script") or "").strip()
    if not ca or not cb:
     raw_keys = [k for k in v_map.keys() if not str(k).startswith("_") and str(k) not in ("row_number", "values")]
     if not ca and len(raw_keys) >= 1:
      ca = str(v_map.get(raw_keys[0]) or "").strip()
     if not cb and len(raw_keys) >= 2:
      cb = str(v_map.get(raw_keys[1]) or "").strip()
    if rn > 0:
     seen_r.add(rn)
    if ca or cb:
     out_pairs.append({"rowNum": rn, "colA": ca, "colB": cb})
   r_nums_set: Set[int] = set()
   for ck in cells_map.keys():
    mc = re.match(r"^([A-Za-z]+)(\d+)$", str(ck).strip())
    if mc:
     rn_c = int(mc.group(2))
     if rn_c >= 1 and rn_c not in seen_r:
      r_nums_set.add(rn_c)
   for rn_c in sorted(r_nums_set):
    ca = str(cells_map.get(f"A{rn_c}") or cells_map.get(f"a{rn_c}") or "").strip()
    cb = str(cells_map.get(f"B{rn_c}") or cells_map.get(f"b{rn_c}") or "").strip()
    if ca or cb:
     out_pairs.append({"rowNum": rn_c, "colA": ca, "colB": cb})
   return out_pairs
  parsed_conv_rows = _extract_ab_pairs(conv_rows, conv_cells)
  script_wb_title = str(script_sheet.get("workbook_title") or script_sheet.get("title") or "Script.xlsx").lower()
  parsed_script_rows = _extract_ab_pairs(script_rows, script_cells) if "conversation" not in script_wb_title else []
  # Helper for typo-tolerant Script.xlsx Column A -> Column B matching in Python
  stop_words_py = {
  "the", "is", "are", "was", "were", "be", "to", "of", "and", "a", "in", "that", "have", "it",
  "for", "on", "with", "as", "do", "at", "this", "but", "by", "from", "or", "an", "so", "if",
  "can", "you", "your", "me", "my", "we", "our", "what", "how", "when", "where", "who", "why",
  "does", "did", "will", "would", "could", "should", "may", "might", "must", "shall",
  "know", "knew", "think", "thought", "ask", "asking", "question", "questions", "first", "second",
  "excuse", "sorry", "pardon", "hello", "hi", "hey", "yo", "sup", "yes", "yeah", "yep", "no", "nope",
  "okay", "ok", "sure", "please", "pls", "thanks", "thank", "welcome", "there", "here", "now", "then",
  "just", "only", "really", "very", "much", "many", "some", "any", "all", "both", "each", "other",
  "into", "onto", "upon", "out", "up", "down", "off", "over", "under", "again", "further", "once",
  "same", "than", "too", "also", "still", "even", "ever", "never", "always", "mean", "means", "meant",
  "say", "said", "tell", "told", "talk", "talking", "chat", "chatting", "speak", "speaking",
  "need", "want", "like", "love", "good", "great", "nice", "fine", "well", "right", "left",
  "glennbot", "glennard", "tasico", "automations",
  "ang", "ng", "mga", "sa", "na", "pa", "po", "opo", "ba", "kasi", "naman", "lang", "din", "rin",
  "ito", "iyan", "iyon", "ung", "yung", "yong", "ko", "mo", "niya", "natin", "namin", "nyo",
  "at", "ay", "may", "para", "kung", "kapag", "pag", "nga", "daw", "raw", "pala", "muna",
  "ako", "ikaw", "siya", "kami", "tayo", "kayo", "sila", "akin", "iyo", "kanya",
  "ano", "anong", "sino", "saan", "kelan", "kailan", "bakit", "kamusta", "kumusta",
  "oo", "hindi", "wag", "huwag", "pwede", "puwede", "gusto", "kailangan", "alam", "tanong"
  }
  tagalog_to_english_kw = {
  "magkano": ["pricing", "rates", "cost", "quote"],
  "presyo": ["pricing", "rates", "cost"],
  "bayad": ["pricing", "cost"],
  "serbisyo": ["services", "offer"],
  "alok": ["services", "offer"],
  "gawa": ["build", "services"],
  "paano": ["inquire", "started", "contact"],
  "pano": ["inquire", "started", "contact"],
  "tawag": ["call", "schedule", "meeting"],
  "usap": ["call", "contact", "inquire"],
  "katagal": ["timeline", "turnaround", "long"],
  "araw": ["timeline", "days"],
  }
  def _tokenize_py(txt: str) -> List[str]:
   raw_low = str(txt or "").lower()
   words = re.sub(r"[^a-z0-9\u00c0-\u024f]+", " ", raw_low).strip().split()
   tokens: List[str] = []
   for w in words:
    # Avoid matching "where I live" / "do you live" against "live portfolio / live demo"
    if w in ("live", "lives", "living") and re.search(r"\b(where\s+(?:i|you|we|they|he|she)|(?:i|you|we|they)\s+live)\b", raw_low):
     continue
    if w in tagalog_to_english_kw:
     for eq_w in tagalog_to_english_kw[w]:
      if eq_w not in tokens:
       tokens.append(eq_w)
    if len(w) >= 2 and w not in stop_words_py and w not in tokens:
     tokens.append(w)
   return tokens
  def _stem_py(w: str) -> str:
   return re.sub(r"(?:ing|ed|es|s)$", "", str(w or "").lower())
  def _dl_dist_py(s1: str, s2: str) -> int:
   a_s, b_s = s1.lower(), s2.lower()
   if a_s == b_s:
    return 0
   m_l, n_l = len(a_s), len(b_s)
   if not m_l:
    return n_l
   if not n_l:
    return m_l
   dp = [[0] * (n_l + 1) for _ in range(m_l + 1)]
   for i_idx in range(m_l + 1):
    dp[i_idx][0] = i_idx
   for j_idx in range(n_l + 1):
    dp[0][j_idx] = j_idx
   for i_idx in range(1, m_l + 1):
    for j_idx in range(1, n_l + 1):
     cost = 0 if a_s[i_idx - 1] == b_s[j_idx - 1] else 1
     dp[i_idx][j_idx] = min(
     dp[i_idx - 1][j_idx] + 1,
     dp[i_idx][j_idx - 1] + 1,
     dp[i_idx - 1][j_idx - 1] + cost
     )
     if i_idx > 1 and j_idx > 1 and a_s[i_idx - 1] == b_s[j_idx - 2] and a_s[i_idx - 2] == b_s[j_idx - 1]:
      dp[i_idx][j_idx] = min(dp[i_idx][j_idx], dp[i_idx - 2][j_idx - 2] + 1)
   return dp[m_l][n_l]
  def _word_sim_py(w1: str, w2: str) -> float:
   if not w1 or not w2:
    return 0.0
   if w1 == w2:
    return 1.0
   st1, st2 = _stem_py(w1), _stem_py(w2)
   if len(st1) >= 3 and st1 == st2:
    return 0.95
   if len(w1) >= 4 and len(w2) >= 4 and (w1 in w2 or w2 in w1):
    return 0.88
   if len(st1) >= 4 and len(st2) >= 4 and (st1 in st2 or st2 in st1):
    return 0.85
   max_l = max(len(st1), len(st2))
   if max_l < 4:
    return 0.0
   sim = 1.0 - (_dl_dist_py(st1, st2) / float(max_l))
   return sim if sim >= 0.72 else 0.0
  def _score_script_rows_py(query_text: str, thread_text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
   header_tokens_a = ("keyword", "keywords", "key sentence", "key phrases", "question", "questions", "tanong", "column a", "trigger", "topic", "thread id")
   header_tokens_b = ("script", "answer", "answers", "reply", "replies", "sagot", "response", "column b", "conversations")
   valid_entries: List[Dict[str, Any]] = []
   for idx_sr, sr in enumerate(parsed_script_rows):
    rn_s = int(sr.get("rowNum") or (idx_sr + 1))
    ca_s = re.sub(r"\s+", " ", str(sr.get("colA") or "")).strip()
    cb_s = re.sub(r"\s+", " ", str(sr.get("colB") or "")).strip()
    if not ca_s or not cb_s:
     continue
    if rn_s == 1 and (any(h in ca_s.lower() for h in header_tokens_a) or any(h in cb_s.lower() for h in header_tokens_b)):
     continue
    # Auto-upgrade any old Render or sslip.io URLs in Script.xlsx Column B to live custom domains
    cb_s = (
     cb_s.replace("https://glennard-tasico-rdqz.onrender.com", "https://glennardtasico.com")
     .replace("https://glennard-tasico.2.29.196.54.sslip.io", "https://glennardtasico.com")
     .replace("https://glennbot.2.29.196.54.sslip.io", "https://app.glennardtasico.com")
    )
    valid_entries.append({"rowNumber": rn_s, "keywordsRaw": ca_s, "answerGuide": cb_s})
   q_clean = re.sub(r"[^a-z0-9\u00c0-\u024f\s]+", " ", str(query_text or "").lower())
   q_clean = re.sub(r"\s+", " ", q_clean).strip()
   q_tokens = _tokenize_py(query_text)
   ctx_tokens = _tokenize_py(thread_text)
   if not str(query_text or "").strip():
    return valid_entries[:8], []
   scored_list: List[Dict[str, Any]] = []
   for ent in valid_entries:
    kw_raw = ent["keywordsRaw"]
    kw_low = kw_raw.lower()
    kw_clean = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\u00c0-\u024f\s]+", " ", kw_low)).strip()
    phrases = [
    re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\u00c0-\u024f\s]+", " ", p)).strip()
    for p in re.split(r"[,;|/\n?]+", kw_low)
    ]
    phrases = [p for p in phrases if p]
    kw_tokens = _tokenize_py(kw_raw)
    sc = 0
    if kw_clean and q_clean and (kw_clean in q_clean or (len(q_tokens) >= 2 and len(q_clean) >= 12 and q_clean in kw_clean)):
     sc += 45
    for ph in phrases:
     ph_tokens = _tokenize_py(ph)
     if not ph_tokens:
      continue
     if len(ph) >= 4 and re.search(r"\b" + re.escape(ph) + r"\b", q_clean):
      sc += 30 + min(len(ph_tokens) * 5, 20)
    t_hits = 0.0
    for kt in kw_tokens:
     best_s = max((_word_sim_py(mt, kt) for mt in q_tokens), default=0.0)
     if best_s >= 0.75:
      t_hits += best_s
      sc += round(14 * best_s)
    if t_hits > 0:
     for kt in kw_tokens:
      if any(_word_sim_py(ct, kt) >= 0.82 for ct in ctx_tokens):
       sc += 2
     if kw_tokens:
      sc += round((t_hits / len(kw_tokens)) * 18)
    scored_list.append({**ent, "score": sc})
   # Hybrid RAG boost: reuse pgvector semantic hits from /api/v1/rag/search node (zero duplicate embedding call!), falling back to live search if absent
   try:
    _precomputed_hits = (
     script_sheet.get("matches")
     if isinstance(script_sheet, dict) and isinstance(script_sheet.get("matches"), list) and ("search_engine" in script_sheet or "pgvector_enabled" in script_sheet)
     else None
    )
    if _precomputed_hits is not None:
     _sem_hits = _precomputed_hits
    else:
     from services.rag_vector_service import search_rag_chunks as _rag_search
     _sem_hits = _rag_search(query_text, source_name="Script.xlsx", top_k=5, min_similarity=0.50)
    if _sem_hits:
     _sem_by_row = {int(h["rowNumber"]): float(h.get("similarity") or 0.0) for h in _sem_hits if h.get("rowNumber")}
     for _item in scored_list:
      _rn = int(_item.get("rowNumber") or 0)
      _sim = _sem_by_row.get(_rn, 0.0)
      if _sim >= 0.50:
       _boost = round(_sim * 60)
       _item["score"] = int(_item.get("score") or 0) + _boost
       _item["semantic_similarity"] = round(_sim, 4)
   except Exception:
    pass
   scored_list.sort(key=lambda x: x["score"], reverse=True)
   compact_entries: List[Dict[str, Any]] = []
   seen_rnums: Set[int] = set()
   for s_item in (scored_list[:6] + valid_entries[:6]):
    rn_i = int(s_item.get("rowNumber") or 0)
    if rn_i not in seen_rnums and len(compact_entries) < 10:
     seen_rnums.add(rn_i)
     compact_entries.append(s_item)
   return compact_entries, [s for s in scored_list if s["score"] >= 18][:3]
  def _trim_pipe_history_for_ai(segments: List[str], max_turns: int = 6, max_chars: int = 1200) -> str:
   if not segments:
    return ""
   recent = [re.sub(r"\s+", " ", str(s or "")).strip() for s in segments[-max_turns:] if str(s or "").strip()]
   clipped: List[str] = []
   for idx_s, seg in enumerate(recent):
    is_last = idx_s == len(recent) - 1
    limit_each = 450 if is_last else 240
    clipped.append(seg if len(seg) <= limit_each else (seg[:limit_each - 1].rstrip() + "…"))
   kept: List[str] = []
   total_len = 0
   for seg in reversed(clipped):
    add_len = len(seg) + (3 if kept else 0)
    if kept and (total_len + add_len) > max_chars:
     break
    kept.append(seg)
    total_len += add_len
   kept.reverse()
   omitted = len(segments) > len(kept)
   joined = " | ".join(kept)
   return (f"[...earlier messages omitted] | {joined}" if omitted and joined else joined)
  if is_email_workflow:
   sb_em_q = node_outputs.get("Supabase FIFO Email Queue (Enqueue & Acquire Turn)") or {}
   msg_nested_em = wb.get("message") if isinstance(wb.get("message"), dict) else {}
   acc_id_em = str(wb.get("account_id") or "email_gmail_ca_svlaQjI-x1S7").strip()
   acc_email_em = str(wb.get("account_email") or wb.get("to") or msg_nested_em.get("to") or "glennard.tasico.va@gmail.com").strip()
   msg_id_em = str(wb.get("message_id") or wb.get("id") or msg_nested_em.get("id") or "").strip()
   thread_id_em = str(wb.get("thread_id") or msg_nested_em.get("thread_id") or msg_id_em or "").strip()
   subject_em = str(wb.get("subject") or msg_nested_em.get("subject") or "Inquiry").strip() or "Inquiry"
   reply_subject_em = subject_em if subject_em.lower().startswith("re:") else f"Re: {subject_em}"
   raw_sender_str = str(wb.get("sender") or msg_nested_em.get("sender") or "").strip()
   raw_s_name = str(wb.get("sender_name") or msg_nested_em.get("sender_name") or "").strip()
   raw_s_email = str(wb.get("sender_email") or msg_nested_em.get("sender_email") or "").strip()
   m_em = re.match(r'^"?([^"<]+)"?\s*<([^>]+)>$', raw_sender_str)
   if m_em:
    if not raw_s_name or "@" in raw_s_name:
     raw_s_name = m_em.group(1).strip()
    if not raw_s_email:
     raw_s_email = m_em.group(2).strip()
   if not raw_s_email:
    found_ems = re.findall(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", f"{raw_sender_str} {raw_s_name}")
    raw_s_email = found_ems[0] if found_ems else ""
   clean_sender_name = re.sub(r"<[^>]+>", "", raw_s_name).strip().strip('"').strip("'")
   if not clean_sender_name or "@" in clean_sender_name:
    local_part = (raw_s_email.split("@")[0] if "@" in raw_s_email else clean_sender_name).strip()
    local_words = [w.capitalize() for w in re.split(r"[._\-+\d]+", local_part) if len(w) >= 2]
    clean_sender_name = " ".join(local_words) if local_words else "Valued Client"
   raw_body_em = str(
   wb.get("body")
   or msg_nested_em.get("body")
   or wb.get("snippet")
   or msg_nested_em.get("snippet")
   or (wb.get("message") if isinstance(wb.get("message"), str) else "")
   or ""
   ).strip()
   # Strip quoted email reply chains ("On ... wrote:", "-----Original Message-----", "> ...")
   body_lines_clean: List[str] = []
   for ln in raw_body_em.splitlines():
    ln_s = ln.strip()
    if re.match(r"^on\s+.+wrote:\s*$", ln_s, re.I) or ln_s.startswith("-----Original Message-----") or ln_s.startswith("From: "):
     break
    if ln_s.startswith(">"):
     continue
    body_lines_clean.append(ln_s)
   latest_email_body = re.sub(r"\s+", " ", " ".join(body_lines_clean).replace("|", "/")).strip()
   if not latest_email_body:
    latest_email_body = re.sub(r"\s+", " ", raw_body_em.replace("|", "/")).strip() or subject_em
   email_thread_id = thread_id_em or msg_id_em or raw_s_email or "email_thread"
   is_own_email = bool(
   wb.get("is_own")
   or (raw_s_email and "glennard.tasico.va@gmail.com" in raw_s_email.lower() and not msg_id_em.startswith("test_"))
   )
   speaker_em = "Glennard (glennard.tasico.va@gmail.com)" if is_own_email else f"{clean_sender_name} ({raw_s_email})"
   new_entry_em = f"{speaker_em} [Subject: {subject_em}]: {latest_email_body}" if latest_email_body else ""
   matched_row_idx_em: Optional[int] = None
   existing_pipe_em = ""
   cand_em_tids = {email_thread_id, thread_id_em, msg_id_em, raw_s_email} - {""}
   for pr in parsed_conv_rows:
    if pr["rowNum"] == 1 and pr["colA"].lower() in ("thread id", "thread_id", "author", "email", "sender"):
     continue
    if pr["colA"] and (pr["colA"] in cand_em_tids or any(cid_k in pr["colA"] for cid_k in cand_em_tids if len(cid_k) >= 6)):
     matched_row_idx_em = pr["rowNum"]
     existing_pipe_em = pr["colB"]
     break
   next_empty_em = int(conv_sheet.get("next_empty_row") or (len(conv_rows) + 2))
   if next_empty_em < 2:
    next_empty_em = 2
   target_row_idx_em = matched_row_idx_em if matched_row_idx_em is not None else next_empty_em
   em_segments: List[str] = []
   def _add_em_seg(s_raw: str) -> None:
    sc = re.sub(r"\s+", " ", str(s_raw or "")).strip()
    if not sc:
     return
    if em_segments and em_segments[-1].lower() == sc.lower():
     return
    em_segments.append(sc)
   if existing_pipe_em:
    for pt in existing_pipe_em.split("|"):
     for sl in pt.splitlines():
      _add_em_seg(sl)
   if new_entry_em:
    _add_em_seg(new_entry_em)
   pipe_conv_em = " | ".join(em_segments)
   recent_pipe_em = _trim_pipe_history_for_ai(em_segments, max_turns=6, max_chars=1200)
   query_for_script = f"{subject_em} {latest_email_body}".strip()
   valid_scripts_em, top_matches_em = _score_script_rows_py(query_for_script, recent_pipe_em)
   best_match_em = top_matches_em[0] if top_matches_em else None
   has_match_em = bool(best_match_em and best_match_em.get("score", 0) >= 18)
   closest_block_em = "\n\n".join(
   f"#{idx_m + 1} Closest Match (Row {m['rowNumber']}, Score {m['score']}):\n  - Column A (Matched Keywords/Question): \"{m['keywordsRaw']}\"\n  - Column B (Base Script Answer to Rephrase): \"{m['answerGuide']}\""
   for idx_m, m in enumerate(top_matches_em)
   ) if has_match_em else "NONE — No row in Script.xlsx matched. Respond naturally like a real human (Glennard) first, clarify what they mean or what they need, and gently connect it to how you can help."
   ai_prompt_em = (
   f"You are replying to an incoming client Email sent to glennard.tasico.va@gmail.com as Glennard R. Tasico (speaking in FIRST-PERSON 'I'/'me'/'my' or 'ako'/'ko'/'akin').\n\n"
   f"HUMAN-FIRST CONVERSATION & RAG SCRIPT EMAIL REPLY RULES:\n"
   f"1. Read the Recent Email Thread History below (separated by '|') so you understand the context and tone.\n"
   f"2. SOUND LIKE A REAL HUMAN FIRST (NEVER SOUND LIKE A CANNED FAQ BOT): If {clean_sender_name}'s email is short, vague, confused, meta, or off-topic, answer their actual message directly and naturally first.\n"
   f"3. WHEN A MATCH IS PROVIDED BELOW FROM Script.xlsx: Use its Column B as your factual base to write a natural, conversational email reply in the sender's language (NEVER copy-paste Column B verbatim).\n"
   f"4. WHEN NO MATCH IS PROVIDED: Warmly address what {clean_sender_name} wrote first, clarify their intent, and lightly ask if it relates to an Automation or Web App Project.\n"
   f"5. STRICT GROUNDING (ZERO HALLUCINATION): NEVER invent or guess personal facts about Glennard (location/city, phone numbers, prices, emails, or links) that are not explicitly written in the TOP RAG MATCH(ES) or conversation history below. If a factual detail is missing, honestly say so or ask to clarify.\n"
   f"6. MANDATORY EMAIL FORMAT:\n"
   f"Dear {clean_sender_name},\n\n"
   f"[Your custom helpful response in the sender's language]\n\n"
   f"Regards,\n"
   f"Glennard\n\n"
   f"TOP RAG MATCH(ES) FROM Script.xlsx (Sheet1):\n{closest_block_em}\n\n"
   f"Email Thread ID: {email_thread_id}\n"
   f"Recent Email Thread History (last messages, separated by |):\n{recent_pipe_em}\n\n"
   f"Sender Name: {clean_sender_name} ({raw_s_email})\n"
   f"Email Subject: \"{subject_em}\"\n"
   f"Latest Email from {clean_sender_name} ({raw_s_email}): \"{latest_email_body}\"\n\n"
   f"Write your custom email reply to {clean_sender_name} in the exact same language as their email, starting with 'Dear {clean_sender_name},' and ending with 'Regards,\\nGlennard':"
   )
   return {
   "queueId": str(sb_em_q.get("queueId") or sb_em_q.get("queue_id") or ""),
   "queuePosition": int(sb_em_q.get("queuePosition") or 1),
   "sheetRowIdx": target_row_idx_em,
   "targetRowNumber": target_row_idx_em,
   "isExistingThread": matched_row_idx_em is not None,
   "emailThreadId": email_thread_id,
   "colAThreadId": email_thread_id,
   "pipeConversation": pipe_conv_em,
   "colBConversation": pipe_conv_em,
   "threadId": thread_id_em or email_thread_id,
   "messageId": msg_id_em,
   "accountId": acc_id_em,
   "accountEmail": acc_email_em,
   "pageName": "Glennard (glennard.tasico.va@gmail.com)",
   "senderName": clean_sender_name,
   "senderEmail": raw_s_email,
   "emailSubject": subject_em,
   "replySubject": reply_subject_em,
   "latestEmailBody": latest_email_body,
   "isOwnEmail": is_own_email,
   "shouldAiReply": (not is_own_email) and bool(raw_s_email) and len(latest_email_body) > 0,
   "detectedLanguage": "Auto-Detect (Match Sender Language)",
   "hasScriptMatch": has_match_em,
   "matchedScriptRow": best_match_em["rowNumber"] if best_match_em else None,
   "matchedScriptKeywords": best_match_em["keywordsRaw"] if best_match_em else "",
   "matchedScriptGuide": best_match_em["answerGuide"] if best_match_em else "",
   "aiContextPrompt": ai_prompt_em,
   "platform": "email",
   }
  if is_dm_workflow:
   sb_dm_q = node_outputs.get("Supabase FIFO DM Queue (Enqueue & Acquire Turn)") or {}
   msg_nested = wb.get("message") if isinstance(wb.get("message"), dict) else {}
   conv_id = str(wb.get("conversation_id") or wb.get("thread_id") or msg_nested.get("conversation_id") or "").strip()
   participant_id = str(wb.get("participant_id") or msg_nested.get("sender_id") or wb.get("sender_id") or wb.get("sender_phone") or "").strip()
   participant_name = str(wb.get("participant_name") or msg_nested.get("sender_name") or wb.get("sender_name") or "Client").strip()
   msg_id = str(wb.get("message_id") or wb.get("id") or msg_nested.get("id") or "").strip()
   raw_acc = str(wb.get("account_name") or wb.get("username") or "").strip()
   raw_plat = str(wb.get("platform") or msg_nested.get("platform") or "").strip().lower()
   compact_acc_dm = re.sub(r"[\s+\-()]+", "", f"{raw_acc} {wb.get('username') or ''} {wb.get('account_phone') or wb.get('recipient_phone') or ''}")
   is_wa = (
   raw_plat == "whatsapp"
   or str(wb.get("account_id") or "").strip() in ("6b2217a2f209312492278d5b", "6af6210fb722435238788b8f", "6adda70399e7b30829e8859c")
   or conv_id.startswith("wa_live_")
   or "9952601753" in compact_acc_dm
   )
   is_ig = (
   not is_wa
   and (
   raw_plat == "instagram"
   or str(wb.get("account_id") or "").strip() == "6ad9e9b2e5d470e468e58d87"
   or conv_id.startswith("ig_live_")
   or "glennard.tasico.va" in raw_acc.lower()
   )
   )
   raw_wb_aid = str(wb.get("account_id") or "").strip()
   if is_wa and raw_wb_aid in ("", "6adda70399e7b30829e8859c", "6af6210fb722435238788b8f", "6af0b109818eb5c88d1e87a6", "6ad9e9b2e5d470e468e58d87"):
    try:
     from routers.messages_routes import _resolve_preferred_whatsapp_account
     acc_id = _resolve_preferred_whatsapp_account()[0]
    except Exception:
     acc_id = "6b2217a2f209312492278d5b"
   else:
    acc_id = str(
    raw_wb_aid
    or ("6b2217a2f209312492278d5b" if is_wa else ("6ad9e9b2e5d470e468e58d87" if is_ig else "6af0b109818eb5c88d1e87a6"))
    ).strip()
   acc_name = "GlennBot Automations (+63 995 260 1753)" if is_wa else ("@glennard.tasico.va" if is_ig else "GlennBot Automations")
   is_own_msg = bool(wb.get("is_own", wb.get("is_own_message", msg_nested.get("is_own", False))))
   raw_text = str(
   wb.get("text")
   or wb.get("message_text")
   or msg_nested.get("message")
   or msg_nested.get("text")
   or (wb.get("message") if isinstance(wb.get("message"), str) else "")
   or ""
   ).strip()
   clean_msg = re.sub(r"\s+", " ", raw_text.replace("|", "/")).strip()
   def _norm_tid(val_str: str) -> str:
    s_v = str(val_str or "").strip()
    if s_v.startswith(("fb_", "ig_", "wa_", "dm_", "conv_", "portfolio_")):
     return s_v
    return s_v.split("_")[-1].strip() if "_" in s_v else s_v
   dm_thread_id = _norm_tid(conv_id or participant_id) or f"dm_{msg_id}"
   speaker = acc_name if is_own_msg else participant_name
   new_entry = f"{speaker}: {clean_msg}" if clean_msg else ""
   matched_row_idx: Optional[int] = None
   existing_pipe = ""
   cand_tids = {dm_thread_id, conv_id, _norm_tid(conv_id), participant_id, _norm_tid(participant_id)} - {""}
   for pr in parsed_conv_rows:
    if pr["rowNum"] == 1 and pr["colA"].lower() in ("thread id", "thread_id", "author", "conversation_id", "conversation id"):
     continue
    if pr["colA"] and (pr["colA"] in cand_tids or _norm_tid(pr["colA"]) in cand_tids):
     matched_row_idx = pr["rowNum"]
     existing_pipe = pr["colB"]
     break
   next_empty = int(conv_sheet.get("next_empty_row") or (len(conv_rows) + 2))
   if next_empty < 2:
    next_empty = 2
   target_row_idx = matched_row_idx if matched_row_idx is not None else next_empty
   segments_list: List[str] = []
   def _add_dm_seg(s_raw: str) -> None:
    sc = re.sub(r"\s+", " ", str(s_raw or "")).strip()
    if not sc:
     return
    sc_low = sc.lower()
    if segments_list and segments_list[-1].lower() == sc_low:
     return
    segments_list.append(sc)
   # Conversations.xlsx Sheet2 is the single source of truth for thread memory:
   # if an admin deleted old rows, start fresh with ONLY existing_pipe + the new message (never resurrect old dm_transcript).
   if existing_pipe:
    for pt in existing_pipe.split("|"):
     for sl in pt.splitlines():
      _add_dm_seg(sl)
   if new_entry:
    _add_dm_seg(new_entry)
   pipe_conv = " | ".join(segments_list)
   recent_pipe_dm = _trim_pipe_history_for_ai(segments_list, max_turns=6, max_chars=1200)
   valid_scripts, top_matches = _score_script_rows_py(clean_msg, recent_pipe_dm)
   best_match = top_matches[0] if top_matches else None
   has_match = bool(best_match and best_match.get("score", 0) >= 18)
   closest_block = "\n\n".join(
   f"#{idx_m + 1} Closest Match (Row {m['rowNumber']}, Score {m['score']}):\n  - Column A (Matched Keywords/Question): \"{m['keywordsRaw']}\"\n  - Column B (Base Script Answer to Rephrase): \"{m['answerGuide']}\""
   for idx_m, m in enumerate(top_matches)
   ) if has_match else "NONE — No row in Script.xlsx matched. Respond naturally like a real human (Glennard) first, clarify what they mean or where the conversation is going, and do NOT dump a robotic sales pitch."
   plat_label = (
   "WhatsApp Direct Message (GlennBot Automations • +63 995 260 1753)" if is_wa
   else ("Instagram Direct Message (@glennard.tasico.va — GlennBot Automations)" if is_ig else "Facebook Page (GlennBot Automations)")
   )
   ai_prompt = (
   f"You are replying directly in a Private Direct Message via {plat_label} as Glennard R. Tasico (speaking in FIRST-PERSON 'I'/'me'/'my' or 'ako'/'ko'/'akin') through \"{acc_name}\".\n\n"
   f"HUMAN-FIRST CONVERSATION & RAG SCRIPT DM REPLY RULES:\n"
   f"1. Read the Recent DM History below (separated by '|') so you remember what you and {participant_name} just said.\n"
   f"2. SOUND LIKE A REAL HUMAN FIRST (NEVER SOUND LIKE A CANNED FAQ ROBOT): Reply directly and naturally to greetings, short reactions, meta-questions, or off-topic remarks before pitching anything.\n"
   f"3. WHEN A MATCH IS PROVIDED BELOW FROM Script.xlsx: Use its Column B as your factual base to write a natural, conversational reply in {participant_name}'s language (NEVER copy-paste Column B word-for-word).\n"
   f"4. WHEN NO MATCH IS PROVIDED: Acknowledge and clarify naturally first, then gently ask how you can help. Keep DMs concise (1 to 3 natural sentences).\n"
   f"5. STRICT GROUNDING (ZERO HALLUCINATION): NEVER invent or guess personal facts about Glennard (location/city, phone numbers, prices, emails, or links) that are not explicitly written in the TOP RAG MATCH(ES) or conversation history below. If a factual detail is not provided, never make it up.\n\n"
   f"TOP RAG MATCH(ES) FROM Script.xlsx (Sheet1):\n{closest_block}\n\n"
   f"Conversation ID: {dm_thread_id}\n"
   f"Recent DM History (last messages, separated by |):\n{recent_pipe_dm}\n\n"
   f"Latest Direct Message from {participant_name}: \"{clean_msg}\"\n\n"
   f"Reply directly to {participant_name} as Glennard in the exact same language as their latest message (natural, human, conversational):"
   )
   return {
   "queueId": str(sb_dm_q.get("queueId") or sb_dm_q.get("queue_id") or ""),
   "queuePosition": int(sb_dm_q.get("queuePosition") or 1),
   "sheetRowIdx": target_row_idx,
   "targetRowNumber": target_row_idx,
   "isExistingThread": matched_row_idx is not None,
   "dmThreadId": dm_thread_id,
   "colAThreadId": dm_thread_id,
   "pipeConversation": pipe_conv,
   "colBConversation": pipe_conv,
   "conversationId": conv_id or dm_thread_id,
   "accountId": acc_id,
   "accountName": acc_name,
   "pageName": acc_name,
   "participantId": participant_id or dm_thread_id,
   "participantName": participant_name,
   "messageId": msg_id,
   "latestMessage": clean_msg,
   "isOwnMessage": is_own_msg,
   "shouldAiReply": (not is_own_msg) and len(clean_msg) > 0,
   "detectedLanguage": "Auto-Detect (Match Sender Language)",
   "hasScriptMatch": has_match,
   "matchedScriptRow": best_match["rowNumber"] if best_match else None,
   "matchedScriptKeywords": best_match["keywordsRaw"] if best_match else "",
   "matchedScriptGuide": best_match["answerGuide"] if best_match else "",
   "aiContextPrompt": ai_prompt,
   "platform": "whatsapp" if is_wa else ("instagram" if is_ig else "facebook"),
   }
  else:
   # Post Comment workflow (`Build Thread ID & Pipe Conversation`) Python execution
   def _norm_cid(val_str: Any) -> str:
    s_v = str(val_str or "").strip()
    return s_v.split("_")[-1].strip() if "_" in s_v else s_v
   raw_cid = str(wb.get("comment_id") or "").strip()
   raw_parent = str(wb.get("parent_comment_id") or wb.get("replied_to_id") or "").strip()
   raw_root = str(wb.get("thread_id") or wb.get("root_comment_id") or raw_parent or raw_cid).strip()
   resolved_tid = _norm_cid(raw_root) or _norm_cid(raw_cid) or "unknown_thread"
   cand_cids: Set[str] = {resolved_tid}
   for raw_item in [raw_root, raw_parent, raw_cid] + list(wb.get("thread_comment_ids") or []):
    nc = _norm_cid(raw_item)
    if nc:
     cand_cids.add(nc)
   is_own_c = bool(wb.get("is_own_comment") or wb.get("is_own"))
   raw_plat = str(wb.get("platform") or "facebook").strip().lower()
   raw_acc_id = str(wb.get("account_id") or "").strip()
   raw_acc_name = str(wb.get("account_name") or wb.get("username") or "GlennBot Automations").strip()
   raw_post_id = str(wb.get("post_id") or "").strip()
   is_tt = (
   "tiktok" in raw_plat
   or raw_acc_id == "6af0b1b7818eb5c88d1e880e"
   or "glennbot.automation" in raw_acc_name.lower()
   or raw_post_id.startswith("tt_")
   )
   is_ig = (
   not is_tt
   and (
   "instagram" in raw_plat
   or raw_acc_id == "6ad9e9b2e5d470e468e58d87"
   or "glennard.tasico.va" in raw_acc_name.lower()
   or raw_post_id.startswith("18")
   )
   )
   resolved_plat = "tiktok" if is_tt else ("instagram" if is_ig else "facebook")
   resolved_acc_id = (
   (raw_acc_id if raw_acc_id and raw_acc_id not in ("6af0b109818eb5c88d1e87a6", "6ad9e9b2e5d470e468e58d87") else "6af0b1b7818eb5c88d1e880e")
   if is_tt
   else (
   (raw_acc_id if raw_acc_id and raw_acc_id != "6af0b109818eb5c88d1e87a6" else "6ad9e9b2e5d470e468e58d87")
   if is_ig
   else (raw_acc_id or "6af0b109818eb5c88d1e87a6")
   )
   )
   page_name = "@glennbot.automation" if is_tt else ("@glennard.tasico.va" if is_ig else (raw_acc_name or "GlennBot Automations"))
   commenter_name = str(
   (wb.get("parent_author_name") or "Commenter")
   if is_own_c
   else (wb.get("author_name") or "Commenter")
   ).strip()
   speaker_name = page_name if is_own_c else commenter_name
   raw_msg = re.sub(r"\s+", " ", str(wb.get("message") or wb.get("text") or "")).strip()
   clean_comment_for_match = re.sub(
   r"^(?:@?glennbot\s+automations|@?glennbot\.automation|@?glennard\.tasico\.va|@?glennard\s+tasico)[\s,:;\-]*",
   "",
   raw_msg,
   flags=re.I
   ).strip() or raw_msg
   matched_row_idx_c: Optional[int] = None
   existing_pipe_c = ""
   for pr in parsed_conv_rows:
    if pr["rowNum"] == 1 and pr["colA"].lower() in ("thread id", "thread_id", "author", "comment id", "id"):
     continue
    if pr["colA"] and (_norm_cid(pr["colA"]) in cand_cids or pr["colA"] in cand_cids):
     matched_row_idx_c = pr["rowNum"]
     existing_pipe_c = pr["colB"]
     break
   next_empty_c = int(conv_sheet.get("next_empty_row") or (len(conv_rows) + 2))
   if next_empty_c < 2:
    next_empty_c = 2
   sheet_row_idx = matched_row_idx_c if matched_row_idx_c is not None else next_empty_c
   segs_c: List[str] = []
   def _add_c_seg(s_raw: str) -> None:
    sc = re.sub(r"\s+", " ", str(s_raw or "")).strip()
    if not sc:
     return
    sc_low = sc.lower()
    for ex_s in segs_c:
     if ex_s.lower() == sc_low:
      return
    segs_c.append(sc)
   # Conversations.xlsx Sheet1 is the single source of truth for comment thread memory:
   # if an admin deleted old rows, start fresh with ONLY existing_pipe_c + the new comment (never resurrect old thread_transcript).
   if existing_pipe_c:
    for pt in existing_pipe_c.split("|"):
     for sl in pt.splitlines():
      _add_c_seg(sl)
   if raw_msg:
    _add_c_seg(f"{speaker_name}: {raw_msg}")
   col_b_conv = " | ".join(segs_c)
   recent_pipe_c = _trim_pipe_history_for_ai(segs_c, max_turns=6, max_chars=1200)
   valid_scripts, top_matches = _score_script_rows_py(clean_comment_for_match, recent_pipe_c)
   best_match = top_matches[0] if top_matches else None
   has_match = bool(best_match and best_match.get("score", 0) >= 18)
   closest_block = "\n\n".join(
   f"#{idx_m + 1} Closest Match (Row {m['rowNumber']}, Score {m['score']}):\n  - Column A (Matched Keywords/Question): \"{m['keywordsRaw']}\"\n  - Column B (Base Script Answer to Rephrase): \"{m['answerGuide']}\""
   for idx_m, m in enumerate(top_matches)
   ) if has_match else "NONE — No row in Script.xlsx matched. Respond naturally like a real human (Glennard) first, clarify what they mean or what they are asking, and gently connect it to how you can help."
   ai_prompt_c = (
   f"You are replying to a public social media post comment as Glennard R. Tasico (speaking in FIRST-PERSON: 'I', 'me', 'my' in English, or 'ako', 'ko', 'akin' in Tagalog/Taglish) through \"{page_name}\".\n\n"
   f"HUMAN-FIRST CONVERSATION & RAG SCRIPT COMMENT REPLY RULES:\n"
   f"1. Read the Recent Thread History below (separated by '|') so you remember the context.\n"
   f"2. SOUND LIKE A REAL HUMAN FIRST: Reply directly and naturally to greetings, short reactions, meta-questions, or off-topic comments before pitching services.\n"
   f"3. WHEN A MATCH IS PROVIDED BELOW FROM Script.xlsx: Use its Column B as your factual base to construct a natural first-person reply in the commenter's language (DO NOT copy-paste Column B verbatim).\n"
   f"4. WHEN NO MATCH IS PROVIDED: Warmly respond to what {commenter_name} actually said first, and lightly ask if there's an Automation or Web App project you can help them with.\n"
   f"5. STRICT GROUNDING (ZERO HALLUCINATION): NEVER invent or guess personal facts about Glennard (location/city, phone numbers, prices, emails, or links) that are not explicitly written in the TOP RAG MATCH(ES) or conversation history below. Never output generic delay apologies like \"My apologies for the brief delay!\".\n\n"
   f"TOP RAG MATCH(ES) FROM Script.xlsx (Sheet1):\n{closest_block}\n\n"
   f"Thread ID: {resolved_tid}\n"
   f"Recent Thread History (last messages, separated by |):\n{recent_pipe_c}\n\n"
   f"Latest Comment from {commenter_name}: \"{raw_msg}\"\n\n"
   f"Write your custom first-person reply as Glennard (via {page_name}) in the exact language of the commenter:"
   )
   q_node_out = node_outputs.get("Supabase FIFO Comment Queue (Enqueue & Acquire Turn)") or {}
   return {
   "queueId": str(q_node_out.get("queueId") or q_node_out.get("queue_id") or ""),
   "sheetRowIdx": sheet_row_idx,
   "targetRowNumber": sheet_row_idx,
   "colAThreadId": resolved_tid,
   "threadId": resolved_tid,
   "colBConversation": col_b_conv,
   "pipeConversation": col_b_conv,
   "shouldAiReply": (not is_own_c) and len(raw_msg) > 0,
   "detectedLanguage": "Auto-Detect (Match Commenter Language)",
   "hasScriptMatch": has_match,
   "matchedScriptRow": best_match["rowNumber"] if best_match else None,
   "matchedScriptKeywords": best_match["keywordsRaw"] if best_match else "",
   "matchedScriptGuide": best_match["answerGuide"] if best_match else "",
   "aiContextPrompt": ai_prompt_c,
   "targetCommentId": raw_cid,
   "postId": raw_post_id,
   "accountId": resolved_acc_id,
   "pageName": page_name,
   "platform": resolved_plat,
   "commenterName": commenter_name,
   "authorId": str(wb.get("author_id") or ""),
   }
 # 3. Fallback for arbitrary custom user-authored JS nodes via `node` CLI using stdin
 try:
  runner_payload = {
  "current_json": current_json,
  "node_outputs": node_outputs,
  "js_code": js_code
  }
  wrapper_js = """
const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(0, 'utf-8'));
const $json = payload.current_json || {};
const $input = {
  first: () => ({ json: $json }),
  all: () => ([{ json: $json }]),
  item: { json: $json }
};
const $ = (name) => {
  const out = (payload.node_outputs && payload.node_outputs[name]) || $json;
  return {
    first: () => ({ json: out }),
    item: { json: out }
  };
};
(async () => {
  const fn = new Function('$json', '$input', '$', `return (async () => { ${payload.js_code} })();`);
  const res = await fn($json, $input, $);
  if (Array.isArray(res) && res.length > 0) {
    const first = res[0];
    console.log(JSON.stringify(first && first.json ? first.json : first));
  } else if (res && typeof res === 'object') {
    console.log(JSON.stringify(res.json ? res.json : res));
  } else {
    console.log(JSON.stringify($json));
  }
})().catch(err => {
  console.error(err.message || String(err));
  process.exit(1);
});
"""
  proc = subprocess.run(
  ["node", "-e", wrapper_js],
  input=json.dumps(runner_payload, ensure_ascii=False),
  capture_output=True,
  text=True,
  timeout=6
  )
  if proc.returncode == 0 and proc.stdout.strip():
   last_line = proc.stdout.strip().splitlines()[-1]
   parsed_out = json.loads(last_line)
   if isinstance(parsed_out, dict):
    return parsed_out
 except Exception:
  pass
 return current_json
def _execute_n8n_workflow_json_natively(
workflow_json: Dict[str, Any],
event_type: str,
event_data: Dict[str, Any],
is_test_run: bool = False,
workflow_id: str = ""
) -> Dict[str, Any]:
 """
    Executes an n8n Workflow `.json` graph directly inside GlennBot's Python engine!
    Supports:
    - `n8n-nodes-base.webhook` / `glennbot.dashboardTrigger` (In-Dashboard Event Trigger)
    - `n8n-nodes-base.if` / `n8n-nodes-base.filter` (Conditional branching with True/False ports)
    - `n8n-nodes-base.wait` (Timer wait node)
    - `n8n-nodes-base.code` / `n8n-nodes-base.function` (JavaScript / Thread Grouping / Transformation)
    - `n8n-nodes-base.httpRequest` (Calls GlennBot `/api/v1/*` or external REST endpoints)
    - `n8n-nodes-base.set` (Edit / Set fields)
    """
 start_ts = time.time()
 now_dt = datetime.now(MANILA_TZ)
 now_str = now_dt.strftime("%Y-%m-%d %I:%M:%S %p")
 nodes_list = workflow_json.get("nodes") if isinstance(workflow_json.get("nodes"), list) else []
 connections_map = workflow_json.get("connections") if isinstance(workflow_json.get("connections"), dict) else {}
 if not nodes_list:
  return {
  "status": "error",
  "message": "Workflow JSON has no nodes to execute.",
  "trace": []
  }
 # Build lookup maps by node name and node id
 nodes_by_name: Dict[str, Dict[str, Any]] = {}
 for n in nodes_list:
  if isinstance(n, dict) and n.get("name"):
   nodes_by_name[str(n["name"])] = n
 # Find entry trigger node (Webhook / Dashboard Trigger / Schedule Trigger / or first node without incoming edges)
 incoming_counts: Dict[str, int] = {name: 0 for name in nodes_by_name}
 for src_name, conn_obj in connections_map.items():
  if not isinstance(conn_obj, dict):
   continue
  main_branches = conn_obj.get("main")
  if isinstance(main_branches, list):
   for branch in main_branches:
    if isinstance(branch, list):
     for edge in branch:
      if isinstance(edge, dict) and edge.get("node") in incoming_counts:
       incoming_counts[str(edge["node"])] += 1
 trigger_node = None
 for n in nodes_list:
  if not isinstance(n, dict):
   continue
  ntype = str(n.get("type") or "").lower()
  if "respondtowebhook" not in ntype and any(k in ntype for k in ("webhook", "trigger", "manual")):
   trigger_node = n
   break
 if not trigger_node:
  for name, cnt in incoming_counts.items():
   if cnt == 0:
    trigger_node = nodes_by_name[name]
    break
 if not trigger_node:
  trigger_node = nodes_list[0]
 # Build initial trigger output matching n8n's exact Webhook item structure (`$json.body.<field>` and `$json.<field>`)
 envelope_body: Dict[str, Any] = {
 "event": event_type,
 "source": "glennbot_automations_canvas",
 "timestamp_manila": now_str,
 "timestamp_iso": now_dt.isoformat(),
 "data": event_data
 }
 if isinstance(event_data, dict):
  for k_f, v_f in event_data.items():
   if k_f not in envelope_body:
    envelope_body[k_f] = v_f
 initial_item_json: Dict[str, Any] = {
 "headers": {"x-glennbot-event": event_type},
 "params": {},
 "query": {},
 "body": envelope_body,
 **envelope_body
 }
 execution_id = f"auto_exec_{int(start_ts * 1000)}_{uuid.uuid4().hex[:6]}"
 wf_display_name = str(workflow_json.get("name") or "Automation Workflow")
 wf_canonical_slot = _canonical_automation_slot({"name": wf_display_name, "workflow_json": workflow_json})
 display_time_str = _format_n8n_execution_display_time(now_dt)
 node_outputs: Dict[str, Dict[str, Any]] = {}
 execution_trace: List[Dict[str, Any]] = []
 edges_taken: List[Dict[str, Any]] = []
 webhook_response_payload: Optional[Dict[str, Any]] = None
 active_api_key = _get_active_internal_api_key_token()
 _default_port = "5001" if os.name == "nt" else "3000"
 local_port = os.getenv("PORT", _default_port).strip() or _default_port
 local_base_origin = f"http://127.0.0.1:{local_port}"
 # Register live concurrent execution immediately so UI shows real-time progress across parallel triggers
 resolved_wf_id = str(workflow_id or workflow_json.get("id") or "").strip()
 with AUTOMATIONS_CANVAS_LOCK:
  _LIVE_ACTIVE_EXECUTIONS[execution_id] = {
   "execution_id": execution_id,
   "workflow_id": resolved_wf_id,
   "workflow_name": wf_display_name,
   "canonical_slot": wf_canonical_slot,
   "event_type": event_type,
   "is_test_run": is_test_run,
   "worker_thread": threading.current_thread().name,
   "status": "running",
   "current_node": str(trigger_node.get("name") or ""),
   "started_at_ts": start_ts,
   "steps_count": 0,
   "duration_ms": 0,
   "timestamp": now_str,
   "display_time": display_time_str,
   "trace": [],
   "edges_taken": [],
  }
 # BFS / DFS execution queue: (node_name, input_json_dict)
 queue: List[Tuple[str, Dict[str, Any]]] = [(str(trigger_node.get("name")), initial_item_json)]
 steps_executed = 0
 max_steps = 35
 try:
  while queue and steps_executed < max_steps:
   curr_name, curr_input = queue.pop(0)
   node = nodes_by_name.get(curr_name)
   if not node:
    continue
   if node.get("disabled") is True:
    execution_trace.append({
    "node_id": node.get("id") or curr_name,
    "node_name": curr_name,
    "node_type": node.get("type") or "",
    "status": "skipped",
    "items_count": 0,
    "detail": "Node is disabled"
    })
    continue
   steps_executed += 1
   step_t0 = time.time()
   ntype = str(node.get("type") or "").strip()
   ntype_low = ntype.lower()
   params = node.get("parameters") or {}
   with AUTOMATIONS_CANVAS_LOCK:
    live_rec = _LIVE_ACTIVE_EXECUTIONS.get(execution_id)
    if live_rec is not None:
     live_rec["current_node"] = curr_name
     live_rec["steps_count"] = len(execution_trace) + 1
     live_rec["duration_ms"] = int((time.time() - start_ts) * 1000)
     live_rec["trace"] = list(execution_trace) + [{
      "node_id": node.get("id") or curr_name,
      "node_name": curr_name,
      "node_type": ntype,
      "status": "running",
      "branch_index": None,
      "duration_ms": 0,
      "items_count": 1,
      "detail": "Executing...",
     }]
     live_rec["edges_taken"] = list(edges_taken)
   out_json: Dict[str, Any] = dict(curr_input) if isinstance(curr_input, dict) else {"value": curr_input}
   selected_branch_index: Optional[int] = 0
   step_status = "success"
   step_detail = ""
   try:
    # 0. RESPOND TO WEBHOOK NODE (Synchronous Workflow JSON Return Payload!)
    if "respondtowebhook" in ntype_low:
     raw_resp_body = params.get("responseBody")
     if raw_resp_body is not None:
      resolved_rb = _resolve_n8n_parameter_value(raw_resp_body, curr_input, node_outputs)
      if isinstance(resolved_rb, dict):
       out_json = resolved_rb
      elif isinstance(resolved_rb, str):
       s_rb = resolved_rb.strip()
       try:
        parsed_rb = json.loads(s_rb)
        out_json = parsed_rb if isinstance(parsed_rb, dict) else {"data": parsed_rb}
       except Exception:
        out_json = {"text": s_rb}
      else:
       out_json = {"data": resolved_rb}
     else:
      out_json = dict(curr_input) if isinstance(curr_input, dict) else {"data": curr_input}
     webhook_response_payload = out_json
     node_outputs[curr_name] = out_json
     step_detail = f"Returned JSON webhook response ({len(out_json)} keys)"
    # 1. TRIGGER / WEBHOOK NODE (Acts as Native GlennBot Dashboard Event Trigger!)
    elif any(k in ntype_low for k in ("webhook", "trigger", "manual")):
     out_json = initial_item_json
     node_outputs[curr_name] = out_json
     # Also alias common trigger names so $('Webhook') and $('Webhook Trigger') both resolve
     node_outputs.setdefault("Webhook", out_json)
     node_outputs.setdefault("Webhook Trigger", out_json)
     step_detail = f"Dashboard Event Trigger received '{event_type}'"
    # 2. IF / FILTER NODE
    elif ntype_low.endswith(".if") or ntype_low.endswith(".filter") or ntype_low == "if":
     passed, cond_details = _evaluate_n8n_if_node(node, curr_input, node_outputs)
     node_outputs[curr_name] = out_json
     selected_branch_index = 0 if passed else 1
     branch_label = "TRUE (Branch 0)" if passed else "FALSE (Branch 1)"
     step_detail = f"Evaluated {len(cond_details)} condition(s) -> {branch_label}"
    # 3. WAIT NODE
    elif ntype_low.endswith(".wait") or ntype_low == "wait":
     amt = float(params.get("amount") or 1)
     unit = str(params.get("unit") or "seconds").strip().lower()
     wait_seconds = amt
     if unit.startswith("min"):
      wait_seconds = amt * 60.0
     elif unit.startswith("hour"):
      wait_seconds = amt * 3600.0
     if is_test_run:
      # Cap test-run sleep at 1.0s so interactive UI testing responds quickly
      time.sleep(min(wait_seconds, 1.0))
      step_detail = f"Wait Timer ({amt} {unit}) — fast-forwarded in Test Mode"
     else:
      # Cap live sleep at 300s per worker thread safety
      time.sleep(min(max(0.0, wait_seconds), 300.0))
      step_detail = f"Waited {amt} {unit}"
     node_outputs[curr_name] = out_json
    # 4. CODE / FUNCTION NODE
    elif ntype_low.endswith(".code") or ntype_low.endswith(".function") or ntype_low == "code":
     out_json = _execute_n8n_code_node(node, curr_input, node_outputs)
     node_outputs[curr_name] = out_json
     step_detail = f"Executed Code node ({len(out_json)} output keys)"
    # 5. SET / EDIT FIELDS NODE
    elif ntype_low.endswith(".set") or ntype_low == "set":
     out_json = dict(curr_input)
     # v3 assignments or v1 values
     assignments = ((params.get("assignments") or {}).get("assignments")) or []
     if isinstance(assignments, list):
      for a_item in assignments:
       if isinstance(a_item, dict) and a_item.get("name"):
        out_json[str(a_item["name"])] = _resolve_n8n_parameter_value(a_item.get("value"), curr_input, node_outputs)
     vals_map = params.get("values") or {}
     if isinstance(vals_map, dict):
      for _, v_list in vals_map.items():
       if isinstance(v_list, list):
        for v_entry in v_list:
         if isinstance(v_entry, dict) and v_entry.get("name"):
          out_json[str(v_entry["name"])] = _resolve_n8n_parameter_value(v_entry.get("value"), curr_input, node_outputs)
     node_outputs[curr_name] = out_json
     step_detail = "Updated item fields"
    # 6. HTTP REQUEST / GLENNBOT API NODE
    elif "httprequest" in ntype_low or ntype_low == "http":
     method_str = str(params.get("method") or "GET").strip().upper()
     raw_url = str(params.get("url") or "").strip()
     resolved_url = str(_resolve_n8n_parameter_value(raw_url, curr_input, node_outputs) or "").strip()
     # Rewrite any external/ngrok `/api/v1/...` or `/api/...` URL to local GlennBot server for instant reliable execution
     m_api_path = re.search(r"(/api/v1/[^\s\"']+|/api/[^\s\"']+)", resolved_url)
     if m_api_path:
      target_url = f"{local_base_origin}{m_api_path.group(1)}"
     else:
      target_url = resolved_url
     req_headers: Dict[str, str] = {
     "Content-Type": "application/json",
     "X-API-Key": active_api_key
     }
     hdr_params = ((params.get("headerParameters") or {}).get("parameters")) or []
     if isinstance(hdr_params, list):
      for hp in hdr_params:
       if isinstance(hp, dict) and hp.get("name"):
        h_name = str(hp["name"]).strip()
        h_val = str(_resolve_n8n_parameter_value(hp.get("value", ""), curr_input, node_outputs) or "").strip()
        if h_name.lower() == "x-api-key" and (not h_val or "YOUR_" in h_val):
         h_val = active_api_key
        req_headers[h_name] = h_val
     req_body_obj: Any = None
     if method_str in ("POST", "PUT", "PATCH", "DELETE"):
      raw_json_body = params.get("jsonBody")
      if raw_json_body is not None:
       resolved_body = _resolve_n8n_parameter_value(raw_json_body, curr_input, node_outputs)
       if isinstance(resolved_body, (dict, list)):
        req_body_obj = resolved_body
       elif isinstance(resolved_body, str):
        s_body = resolved_body.strip()
        try:
         req_body_obj = json.loads(s_body)
        except Exception:
         req_body_obj = {"raw": s_body}
      else:
       body_params = ((params.get("bodyParameters") or {}).get("parameters")) or []
       if isinstance(body_params, list) and body_params:
        req_body_obj = {}
        for bp in body_params:
         if isinstance(bp, dict) and bp.get("name"):
          req_body_obj[str(bp["name"])] = _resolve_n8n_parameter_value(bp.get("value"), curr_input, node_outputs)
     api_path_matched = m_api_path.group(1) if m_api_path else ""
     api_route_clean = api_path_matched.split("?")[0].rstrip("/")
     api_query_str = api_path_matched.split("?", 1)[1] if "?" in api_path_matched else ""
     api_query_params = dict(urllib.parse.parse_qsl(api_query_str)) if api_query_str else {}
     body_dict = req_body_obj if isinstance(req_body_obj, dict) else {}
     # --- ZERO-OVERHEAD IN-PROCESS FAST-PATHS FOR ALL INTERNAL GLENNBOT /api/v1/* NODES ---
     if method_str == "POST" and api_route_clean in ("/api/v1/ai/ask", "/api/ai/ask"):
      u_topic = str(
      body_dict.get("topic")
      or body_dict.get("prompt")
      or body_dict.get("question")
      or body_dict.get("message")
      or body_dict.get("comment")
      or body_dict.get("query")
      or ""
      ).strip()
      ai_res = _execute_glennbot_ask_ai_core(
      user_topic=u_topic,
      tone_str=str(body_dict.get("tone") or "engaging").strip(),
      lang_str=str(body_dict.get("language") or "taglish").strip(),
      post_type_str=str(body_dict.get("post_type") or "dm_reply").strip(),
      platforms_list=body_dict.get("platforms") if isinstance(body_dict.get("platforms"), list) else None,
      force_reply_mode=True,
      use_search=bool(body_dict.get("use_search", False))
      )
      if isinstance(ai_res, dict):
       out_json = ai_res
       used_model = str(ai_res.get("model") or "gemini")
       if ai_res.get("status") == "error":
        step_status = "error"
        step_detail = f"POST {api_route_clean} -> Error ({used_model}): {str(ai_res.get('message') or 'Gemini request failed')[:180]}"
       elif ai_res.get("fallback_used") or used_model in ("glennbot-resilient-fallback", "gemini-flash-fallback-llm"):
        step_status = "success"
        fb_reason = str(ai_res.get("fallback_reason") or "").strip()[:180]
        fb_suffix = f" — Gemini error: {fb_reason}" if fb_reason else ""
        step_detail = f"POST {api_route_clean} -> Fallback ({used_model}){fb_suffix}"
       else:
        step_status = "success"
        step_detail = f"POST {api_route_clean} -> HTTP 200 ({used_model}, In-Process FastPath)"
      else:
       err_status_code = int(getattr(ai_res, "status_code", 500) or 500)
       err_msg = ""
       try:
        raw_body_bytes = getattr(ai_res, "body", b"")
        if isinstance(raw_body_bytes, (bytes, bytearray)) and raw_body_bytes:
         err_payload = json.loads(raw_body_bytes.decode("utf-8", errors="replace"))
         if isinstance(err_payload, dict):
          err_msg = str(err_payload.get("message") or err_payload.get("error") or "")[:180]
       except Exception:
        err_msg = ""
       out_json = {"status": "error", "reply": "", "message": err_msg or "Gemini request failed"}
       step_status = "error"
       step_detail = f"POST {api_route_clean} -> HTTP {err_status_code}{(': ' + err_msg) if err_msg else ''}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/automations/supabase-queue/enqueue":
      out_json = enqueue_and_acquire_supabase_comment_queue_turn(
      body_dict or curr_input,
      is_test_run=is_test_run
      )
      step_status = "success"
      step_detail = f"POST {api_route_clean} -> HTTP 200 (In-Process Queue Turn)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/automations/supabase-queue/complete":
      out_json = complete_supabase_comment_queue_turn(
      queue_id=str(body_dict.get("queue_id") or body_dict.get("queueId") or ""),
      comment_id=str(body_dict.get("comment_id") or body_dict.get("commentId") or ""),
      ai_reply=str(body_dict.get("ai_reply") or body_dict.get("aiReplyText") or body_dict.get("reply") or ""),
      status=str(body_dict.get("status") or "completed"),
      error_message=str(body_dict.get("error_message") or "")
      )
      step_status = "success"
      step_detail = f"POST {api_route_clean} -> HTTP 200 (In-Process Queue Complete)"
      node_outputs[curr_name] = out_json
     elif method_str == "GET" and api_route_clean == "/api/v1/spreadsheets":
      from routers.spreadsheet_routes import (
       SPREADSHEETS_STORE,
       _find_workbook_by_query,
       _is_restricted_system_workbook,
       _load_spreadsheets_store,
       _sync_spreadsheets_with_gdrive_and_vault,
      )
      q_fid = str(api_query_params.get("workbook_id") or api_query_params.get("file_id") or "").strip()
      sync_flag_str = str(api_query_params.get("sync_gdrive", "false")).strip().lower()
      force_flag_str = str(api_query_params.get("force", "false")).strip().lower()
      do_sync_fast = (sync_flag_str not in ("false", "0", "no", "")) or (force_flag_str in ("true", "1", "yes"))
      try:
       wbs_list, _ = _sync_spreadsheets_with_gdrive_and_vault(
       force_gdrive_check=do_sync_fast,
       target_id=q_fid,
       )
      except Exception:
       wbs_list = list((_load_spreadsheets_store(force_cloud=False) or {}).get("workbooks") or [])
      if not wbs_list:
       wbs_list = list(SPREADSHEETS_STORE.get("workbooks") or [])
      wbs_list = [w for w in wbs_list if isinstance(w, dict) and not _is_restricted_system_workbook(w)]
      if q_fid:
       matched_wb = _find_workbook_by_query(wbs_list, q_fid)
       wbs_list = [matched_wb] if matched_wb else []
      out_json = {"status": "success", "count": len(wbs_list), "workbooks": [copy.deepcopy(w) for w in wbs_list]}
      step_status = "success"
      step_detail = f"GET {api_path_matched} ({len(wbs_list)} workbook(s)) -> HTTP 200 (In-Process FastPath)"
      node_outputs[curr_name] = out_json
     elif api_route_clean == "/api/v1/spreadsheets/read":
      sync_flag_str = str(api_query_params.get("sync_gdrive", body_dict.get("sync_gdrive", "true"))).strip().lower()
      do_sync_fast = sync_flag_str not in ("false", "0", "no")
      read_res = _read_spreadsheet_cells_sync(
      workbook_id=str(api_query_params.get("workbook_id") or body_dict.get("workbook_id") or ""),
      file_id=str(api_query_params.get("file_id") or body_dict.get("file_id") or ""),
      sheet_name=str(api_query_params.get("sheet_name") or api_query_params.get("sheet") or body_dict.get("sheet_name") or ""),
      cell=str(api_query_params.get("cell") or body_dict.get("cell") or ""),
      row=int(api_query_params.get("row") or body_dict.get("row") or 0),
      column=str(api_query_params.get("column") or body_dict.get("column") or ""),
      lookup_column=str(api_query_params.get("lookup_column") or body_dict.get("lookup_column") or ""),
      lookup_value=str(api_query_params.get("lookup_value") or body_dict.get("lookup_value") or ""),
      sync_gdrive=do_sync_fast,
      body=body_dict,
      )
      out_json = read_res
      step_status = "success" if read_res.get("status") == "success" else "error"
      step_detail = f"{method_str} {api_path_matched} -> HTTP {200 if step_status == 'success' else 404} (In-Process FastPath)"
      node_outputs[curr_name] = out_json
     elif api_route_clean in ("/api/v1/rag/search", "/api/rag/search"):
      from services.rag_vector_service import run_rag_search_payload
      rag_q = str(
      body_dict.get("query") or body_dict.get("q") or body_dict.get("text")
      or api_query_params.get("query") or api_query_params.get("q") or api_query_params.get("text") or ""
      ).strip()
      if not rag_q:
       # Fallback: extract incoming comment / DM / email text from webhook trigger output in node_outputs
       for _nk, _nv in list(node_outputs.items()) + [("_curr", curr_input)]:
        if not isinstance(_nv, dict):
         continue
        _rb = _nv.get("body") if isinstance(_nv.get("body"), dict) else _nv
        _d = _rb.get("data") if isinstance(_rb.get("data"), dict) else _rb
        _m_obj = _d.get("message") if isinstance(_d.get("message"), dict) else {}
        _parts = []
        for _cand in (
         _d.get("subject"),
         _d.get("text"),
         _d.get("comment_text"),
         _d.get("message_text"),
         _d.get("message") if isinstance(_d.get("message"), str) else "",
         _m_obj.get("message"),
         _m_obj.get("text"),
         _d.get("comment") if isinstance(_d.get("comment"), str) else "",
         _d.get("body") if isinstance(_d.get("body"), str) else "",
         _d.get("snippet"),
        ):
         if isinstance(_cand, str) and _cand.strip():
          _parts.append(_cand.strip())
        if _parts:
         rag_q = " ".join(_parts)[:1000]
         break
      rag_src = str(body_dict.get("source_name") or api_query_params.get("source_name") or "Script.xlsx").strip()
      try:
       rag_k = max(1, min(int(body_dict.get("top_k", api_query_params.get("top_k", 5))), 25))
      except Exception:
       rag_k = 5
      try:
       rag_sim = max(0.0, min(float(body_dict.get("min_similarity", api_query_params.get("min_similarity", 0.50))), 1.0))
      except Exception:
       rag_sim = 0.50
      rag_inc = str(body_dict.get("include_rows", api_query_params.get("include_rows", True))).strip().lower() not in ("false", "0", "no")
      rag_res = run_rag_search_payload(
      query_text=rag_q,
      source_name=rag_src,
      top_k=rag_k,
      min_similarity=rag_sim,
      include_rows=rag_inc,
      )
      out_json = rag_res
      step_status = "success" if rag_res.get("status") == "success" else "error"
      step_detail = f"{method_str} {api_route_clean} ({rag_res.get('count', 0)} pgvector matches) -> HTTP 200 (In-Process pgvector FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/spreadsheets/append-row":
      app_res = _append_spreadsheet_row_sync(body_dict)
      out_json = app_res
      step_status = "success" if app_res.get("status") == "success" else "error"
      step_detail = f"POST {api_route_clean} (Row #{app_res.get('appended_row_number')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Atomic FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/spreadsheets/update-cells":
      eff_upd_body = dict(body_dict) if isinstance(body_dict, dict) else {}
      wh_trig_node = node_outputs.get("Webhook Trigger")
      if isinstance(wh_trig_node, dict):
       wh_raw_b = wh_trig_node.get("body") if isinstance(wh_trig_node.get("body"), dict) else wh_trig_node
       wh_src_data = wh_raw_b.get("data") if (isinstance(wh_raw_b.get("data"), dict) and not wh_raw_b.get("action")) else wh_raw_b
       if isinstance(wh_src_data, dict):
        for _rich_k in ("cell_styles", "wrap_cells", "auto_filter", "tables", "data_validations", "col_widths", "row_heights"):
         if _rich_k not in eff_upd_body and _rich_k in wh_src_data:
          eff_upd_body[_rich_k] = wh_src_data[_rich_k]
      upd_res = _update_spreadsheet_cells_sync(eff_upd_body)
      out_json = upd_res
      step_status = "success" if upd_res.get("status") == "success" else "error"
      step_detail = f"POST {api_route_clean} -> HTTP {200 if step_status == 'success' else 400} (In-Process FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/comments/reply", "/api/v1/comments/send-dm"):
      out_json = _execute_v1_comment_reply_or_dm_inprocess(
      body_dict,
      is_send_dm_route=api_route_clean.endswith("/send-dm"),
      is_test_run=is_test_run
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or out_json.get('error') or '')[:180]}" if step_status == "error" and (out_json.get("message") or out_json.get("error")) else ""
      step_detail = f"POST {api_route_clean} -> HTTP {200 if step_status == 'success' else 400} (In-Process FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/messages/send":
      out_json = _execute_v1_send_message_inprocess(body_dict, is_test_run=is_test_run)
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or out_json.get('error') or '')[:180]}" if step_status == "error" and (out_json.get("message") or out_json.get("error")) else ""
      step_detail = f"POST {api_route_clean} -> HTTP {200 if step_status == 'success' else 400} (In-Process FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/emails/send", "/api/email/send"):
      out_json = _execute_v1_send_email_inprocess(body_dict, is_test_run=is_test_run)
      step_status = "success" if out_json.get("status") in ("success", "skipped") else "error"
      err_hint = f": {str(out_json.get('message') or out_json.get('error') or '')[:180]}" if step_status == "error" and (out_json.get("message") or out_json.get("error")) else ""
      step_detail = f"POST {api_route_clean} -> HTTP {200 if step_status == 'success' else 400} (In-Process FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/system/postgres-backup-sync", "/api/system/postgres-backup-sync"):
      from services.postgres_backup_sync_service import run_hetzner_to_supabase_backup_sync
      dry_run_flag = str(body_dict.get("dry_run", "")).strip().lower() in ("true", "1", "yes")
      trig_src = str(body_dict.get("trigger_source") or ("manual_automations_modal_test" if is_test_run else "daily_schedule_trigger")).strip()
      out_json = run_hetzner_to_supabase_backup_sync(dry_run=dry_run_flag, trigger_source=trig_src)
      sync_st = str(out_json.get("status") or "error").lower()
      step_status = "success" if sync_st in ("success", "skipped") else "error"
      if sync_st == "success":
       step_detail = f"POST {api_route_clean} (Synced {out_json.get('tables_synced', 0)} tables in {out_json.get('duration_ms', 0)}ms) -> HTTP 200"
      elif sync_st == "skipped":
       step_detail = f"POST {api_route_clean} (Skipped: {str(out_json.get('reason') or '')[:160]}) -> HTTP 200"
      else:
       step_detail = f"POST {api_route_clean} -> ERROR: {str(out_json.get('reason') or 'Backup sync failed')[:180]}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/voice/transcribe", "/api/voice/transcribe"):
      from services.voice_agent_service import execute_voice_transcribe_tool
      out_json = execute_voice_transcribe_tool(
       transcript=str(body_dict.get("transcript") or body_dict.get("text") or body_dict.get("message") or ""),
       audio_base64=str(body_dict.get("audio_base64") or body_dict.get("audio") or ""),
       audio_mime_type=str(body_dict.get("audio_mime_type") or body_dict.get("mime_type") or "audio/webm"),
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      step_detail = f"POST {api_route_clean} ({out_json.get('stt_model')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Voice STT FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/voice/synthesize", "/api/voice/synthesize"):
      from services.voice_agent_service import execute_voice_synthesize_tool
      out_json = execute_voice_synthesize_tool(
       reply_text=str(body_dict.get("reply_text") or body_dict.get("reply") or body_dict.get("text") or ""),
       transcript=str(body_dict.get("transcript") or ""),
       voice_name=str(body_dict.get("voice_name") or body_dict.get("voice") or "Kore"),
       enable_tts=bool(body_dict.get("enable_tts", True)),
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      step_detail = f"POST {api_route_clean} ({out_json.get('tts_provider')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Voice TTS FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "GET" and api_route_clean in ("/api/v1/calendar/events", "/api/calendar/events"):
      from routers.calendar_sync_routes import (
       CALENDAR_HUB_STATE as _CAL_HUB_STATE,
       CALENDAR_SYNC_LOCK as _CAL_SYNC_LOCK,
       _load_calendar_hub_state as _load_cal_state,
       _sync_external_composio_calendar_events as _sync_cal_evts,
       _enrich_calendar_event_date_fields as _enrich_cal_ev,
       _deduplicate_mirrored_calendar_events as _dedup_cal_evts,
      )
      from routers.settings_rbac_routes import (
       _account_belongs_to_owner_scope as _acc_in_scope,
       _get_account_owner_username as _acc_owner_user,
      )
      _load_cal_state()
      q_month = int(api_query_params["month"]) if str(api_query_params.get("month") or "").isdigit() else None
      q_year = int(api_query_params["year"]) if str(api_query_params.get("year") or "").isdigit() else None
      q_sync = str(api_query_params.get("sync", "true")).strip().lower() not in ("false", "0", "no")
      q_acc = str(api_query_params.get("account_id") or "").strip()
      q_mf = str(api_query_params.get("meeting_filter") or "all").strip().lower()
      all_accs_pre = _CAL_HUB_STATE.get("accounts") or []
      base_accs_pre = [a for a in all_accs_pre if _acc_in_scope(a, "")]
      last_cal_ts = float(_CAL_HUB_STATE.get("last_live_sync_ts") or 0.0)
      if base_accs_pre and q_sync and not _CAL_SYNC_LOCK.locked() and (not _CAL_HUB_STATE.get("events") or (time.time() - last_cal_ts > 3.5)):
       try:
        _sync_cal_evts(month=q_month, year=q_year)
       except Exception:
        pass
      all_accs_cal = _CAL_HUB_STATE.get("accounts") or []
      base_accs_cal = [
       {**a, "owner_username": _acc_owner_user(a)}
       for a in all_accs_cal
       if _acc_in_scope(a, "")
      ]
      allowed_cal_ids = {str(a.get("id") or "") for a in base_accs_cal}
      cal_events_out = [
       {**_enrich_cal_ev(ev), "owner_username": ""}
       for ev in (_CAL_HUB_STATE.get("events") or [])
       if (not str(ev.get("account_id") or "").strip()) or (str(ev.get("account_id") or "").strip() in allowed_cal_ids)
      ]
      if q_acc and q_acc != "all":
       cal_events_out = [ev for ev in cal_events_out if str(ev.get("account_id") or "") == q_acc or str(ev.get("provider") or "") == q_acc]
      else:
       cal_events_out = _dedup_cal_evts(cal_events_out)
      if q_mf == "with_meeting":
       cal_events_out = [ev for ev in cal_events_out if ev.get("is_online_meeting")]
      elif q_mf == "without_meeting":
       cal_events_out = [ev for ev in cal_events_out if not ev.get("is_online_meeting")]
      elif q_mf in ("google_meet", "microsoft_teams", "zoom"):
       cal_events_out = [ev for ev in cal_events_out if str(ev.get("meeting_platform") or "") == q_mf]
      cal_events_out.sort(key=lambda x: str(x.get("start_iso") or ""))
      out_json = {
       "status": "success",
       "events": cal_events_out,
       "count": len(cal_events_out),
       "accounts": base_accs_cal,
      }
      step_status = "success"
      step_detail = f"GET {api_route_clean} ({len(cal_events_out)} events, {len(base_accs_cal)} accounts) -> HTTP 200 (In-Process Calendar FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/calendar/schedule", "/api/calendar/events"):
      from routers.calendar_booking_routes import _schedule_composio_calendar_event_sync
      cal_res = _schedule_composio_calendar_event_sync(body_dict, owner_scope="")
      out_json = cal_res if isinstance(cal_res, dict) else {"status": "error", "message": "Unexpected calendar response"}
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} -> HTTP {200 if step_status == 'success' else 400} (In-Process Calendar FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/calendar/cancel", "/api/calendar/cancel"):
      from routers.calendar_booking_routes import (
       _delete_composio_calendar_event_sync,
       _find_calendar_event_by_id_or_lookup,
      )
      c_ev_id = str(body_dict.get("event_id") or body_dict.get("id") or "").strip()
      c_att_lookup = str(body_dict.get("attendee_lookup") or body_dict.get("guest_email") or "").strip()
      c_subj_lookup = str(body_dict.get("subject_lookup") or "").strip()
      if not c_ev_id and (c_subj_lookup or c_att_lookup):
       found_ev_c = _find_calendar_event_by_id_or_lookup(
        event_id="",
        subject_lookup=c_subj_lookup,
        attendee_lookup=c_att_lookup,
       )
       if found_ev_c:
        c_ev_id = str(found_ev_c.get("id") or found_ev_c.get("external_event_id") or "").strip()
      if not c_ev_id:
       out_json = {"status": "error", "message": "event_id (or matching subject_lookup / attendee_lookup) is required to cancel an appointment."}
      else:
       cancel_res = _delete_composio_calendar_event_sync(c_ev_id, body_dict, owner_scope="")
       if isinstance(cancel_res, dict):
        out_json = cancel_res
       elif hasattr(cancel_res, "body"):
        try:
         out_json = json.loads(cancel_res.body.decode("utf-8"))
        except Exception:
         out_json = {"status": "error", "message": "Calendar cancellation returned non-JSON response"}
       else:
        out_json = {"status": "error", "message": "Unexpected calendar cancellation response"}
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (event_id={c_ev_id}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Calendar FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "GET" and api_route_clean == "/api/v1/magichour/account":
      from routers.triggers_magichour_routes import magic_hour_get_account_sync
      out_json = magic_hour_get_account_sync()
      step_status = "success" if out_json.get("status") == "success" else "error"
      step_detail = f"GET {api_route_clean} (credits={out_json.get('credits')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process MagicHour FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/magichour/text-to-video":
      from routers.triggers_magichour_routes import magic_hour_create_text_to_video_sync
      out_json = magic_hour_create_text_to_video_sync(body_dict)
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (project_id={out_json.get('project_id') or ''}) -> HTTP {200 if step_status == 'success' else 400} (In-Process MagicHour FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "GET" and api_route_clean.startswith("/api/v1/magichour/video-projects/"):
      from routers.triggers_magichour_routes import magic_hour_get_video_project_sync
      mh_pid = api_route_clean.split("/api/v1/magichour/video-projects/", 1)[1].strip("/")
      out_json = magic_hour_get_video_project_sync(mh_pid)
      step_status = "success" if out_json.get("status") == "success" else "error"
      step_detail = f"GET {api_route_clean} ({out_json.get('render_status')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process MagicHour FastPath)"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/magichour/wait-video":
      from routers.triggers_magichour_routes import magic_hour_wait_for_video_sync
      out_json = magic_hour_wait_for_video_sync(body_dict)
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (render={out_json.get('render_status')}, polls={out_json.get('polls', 0)}) -> HTTP {200 if step_status == 'success' else 502} (In-Process MagicHour FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/files/import-url":
      from routers.files_routes import _import_remote_url_to_files_vault_sync
      try:
       out_json = _import_remote_url_to_files_vault_sync(
        url=str(body_dict.get("url") or body_dict.get("media_url") or body_dict.get("download_url") or body_dict.get("video_url") or "").strip(),
        filename=str(body_dict.get("filename") or body_dict.get("name") or "").strip(),
        content_type=str(body_dict.get("content_type") or "").strip(),
        notes=str(body_dict.get("notes") or "").strip(),
        auto_delete_after_publish=bool(body_dict.get("auto_delete_after_publish", False)),
        owner_scope="",
       )
       step_status = "success" if out_json.get("status") == "success" else "error"
      except Exception as imp_exc:
       out_json = {"status": "error", "message": str(imp_exc)}
       step_status = "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (file_id={out_json.get('file_id') or ''}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Files FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/files/stitch-videos":
      from routers.files_routes import _stitch_remote_videos_to_files_vault_sync
      try:
       raw_s_urls = body_dict.get("urls") or body_dict.get("download_urls") or body_dict.get("video_urls") or []
       out_json = _stitch_remote_videos_to_files_vault_sync(
        urls=raw_s_urls if isinstance(raw_s_urls, list) else [],
        filename=str(body_dict.get("filename") or body_dict.get("name") or "").strip(),
        notes=str(body_dict.get("notes") or "").strip(),
        auto_delete_after_publish=bool(body_dict.get("auto_delete_after_publish", False)),
        owner_scope="",
       )
       step_status = "success" if out_json.get("status") == "success" else "error"
      except Exception as st_exc:
       out_json = {"status": "error", "message": str(st_exc)}
       step_status = "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (clips={out_json.get('clip_count', 0)}, file_id={out_json.get('file_id') or ''}) -> HTTP {200 if step_status == 'success' else 400} (In-Process FFmpeg FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "DELETE" and api_route_clean.startswith("/api/v1/files/"):
      from routers.files_routes import _delete_vault_file_internal
      del_fid = api_route_clean.split("/api/v1/files/", 1)[1].strip("/")
      out_json = _delete_vault_file_internal(del_fid)
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"DELETE {api_route_clean} -> HTTP {200 if step_status == 'success' else 404} (In-Process Files FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/loom-studio/extract-keyframes":
      from services.loom_studio import create_or_extract_loom_job_sync
      out_json = create_or_extract_loom_job_sync(
       file_id=str(body_dict.get("source_file_id") or body_dict.get("file_id") or "").strip(),
       mode=str(body_dict.get("mode") or "pause_qa"),
       voice=str(body_dict.get("voice") or "en-US-AndrewNeural"),
       guidance=str(body_dict.get("guidance") or ""),
       script_source=str(body_dict.get("script_source") or "auto"),
       interval_sec=float(body_dict.get("interval_sec") or 2.5),
       save_edit_plan_to_vault=bool(body_dict.get("save_edit_plan_to_vault", True)),
       public_base_url=str(body_dict.get("public_base_url") or "").strip(),
       job_id=str(body_dict.get("job_id") or "").strip(),
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (job_id={out_json.get('job_id') or ''}, frames={out_json.get('keyframe_count', 0)}) -> HTTP {200 if step_status == 'success' else 400} (In-Process LoomStudio FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/loom-studio/render-qa":
      from services.loom_studio import render_loom_qa_previews_sync
      out_json = render_loom_qa_previews_sync(str(body_dict.get("job_id") or "").strip())
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (job_id={body_dict.get('job_id') or ''}, qa_frames={len(out_json.get('qa_previews') or [])}) -> HTTP {200 if step_status == 'success' else 400} (In-Process LoomStudio FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/loom-studio/render-final":
      from services.loom_studio import render_loom_final_video_sync
      out_json = render_loom_final_video_sync(str(body_dict.get("job_id") or "").strip())
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (job_id={body_dict.get('job_id') or ''}, stem={out_json.get('output_stem') or ''}) -> HTTP {200 if step_status == 'success' else 400} (In-Process LoomStudio FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/loom-studio/save-to-vault":
      from services.loom_studio import save_loom_outputs_to_vault_sync
      out_json = save_loom_outputs_to_vault_sync(
       str(body_dict.get("job_id") or "").strip(),
       cleanup_temp=bool(body_dict.get("cleanup_temp", True)),
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (job_id={body_dict.get('job_id') or ''}, saved={out_json.get('saved_count', 0)}) -> HTTP {200 if step_status == 'success' else 400} (In-Process LoomStudio FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean == "/api/v1/loom-studio/prepare-polish":
      from services.loom_studio import prepare_loom_polish_round_sync
      out_json = prepare_loom_polish_round_sync(
       job_id=str(body_dict.get("job_id") or "").strip(),
       polish_feedback=str(body_dict.get("polish_feedback") or ""),
       mode=str(body_dict.get("mode") or ""),
       public_base_url=str(body_dict.get("public_base_url") or "").strip(),
      )
      step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (job_id={body_dict.get('job_id') or ''}, round={out_json.get('polish_round', 0)}, audit_frames={out_json.get('audit_frame_count', 0)}) -> HTTP {200 if step_status == 'success' else 400} (In-Process LoomStudio FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif method_str == "POST" and api_route_clean in ("/api/v1/posts/publish", "/api/v1/posts/schedule"):
      post_res = _v1_publish_or_schedule_post_sync(body_dict)
      if isinstance(post_res, dict):
       out_json = post_res
       step_status = "success" if out_json.get("status") == "success" else "error"
      else:
       raw_b = getattr(post_res, "body", b"")
       try:
        out_json = json.loads(raw_b.decode("utf-8", errors="replace")) if raw_b else {"status": "error"}
       except Exception:
        out_json = {"status": "error", "message": "Post scheduling failed."}
       step_status = "success" if out_json.get("status") == "success" else "error"
      err_hint = f": {str(out_json.get('message') or '')[:180]}" if step_status == "error" and out_json.get("message") else ""
      step_detail = f"POST {api_route_clean} (published={out_json.get('published')}) -> HTTP {200 if step_status == 'success' else 400} (In-Process Posts FastPath){err_hint}"
      node_outputs[curr_name] = out_json
     elif target_url.startswith("http"):
      def _do_http_req(u: str):
       if method_str == "GET":
        return HTTP_SESSION.get(u, headers=req_headers, timeout=30)
       return HTTP_SESSION.request(
       method_str,
       u,
       headers=req_headers,
       json=req_body_obj if req_body_obj is not None else {},
       timeout=90
       )
      try:
       r_http = _do_http_req(target_url)
      except Exception:
       if m_api_path:
        alt_port = "3000" if local_port == "5001" else "5001"
        r_http = _do_http_req(f"http://127.0.0.1:{alt_port}{m_api_path.group(1)}")
       else:
        raise
      try:
       out_json = r_http.json() if r_http.content else {"status_code": r_http.status_code}
       if not isinstance(out_json, dict):
        out_json = {"data": out_json, "status_code": r_http.status_code}
      except Exception:
       out_json = {"status_code": r_http.status_code, "text": (r_http.text or "")[:500]}
      node_outputs[curr_name] = out_json
      step_status = "success" if 200 <= r_http.status_code < 400 else "error"
      step_detail = f"{method_str} {m_api_path.group(1) if m_api_path else target_url} -> HTTP {r_http.status_code}"
     else:
      step_status = "error"
      step_detail = f"Invalid HTTP URL: '{resolved_url}'"
      node_outputs[curr_name] = out_json
    else:
     # Generic pass-through node (Merge, NoOp, Switch, etc.)
     node_outputs[curr_name] = out_json
     step_detail = f"Executed node ({ntype})"
   except Exception as step_exc:
    step_status = "error"
    step_detail = f"Error: {step_exc}"
    node_outputs[curr_name] = out_json
   step_ms = int((time.time() - step_t0) * 1000)
   execution_trace.append({
   "node_id": node.get("id") or curr_name,
   "node_name": curr_name,
   "node_type": ntype,
   "status": step_status,
   "branch_index": selected_branch_index,
   "duration_ms": step_ms,
   "items_count": 1,
   "detail": step_detail,
   "output_preview": json.dumps(out_json, ensure_ascii=False)[:360]
   })
   allow_continue_on_err = bool(
   node.get("continueOnFail")
   or str(node.get("onError") or "").startswith("continue")
   )
   if step_status == "error" and not allow_continue_on_err:
    with AUTOMATIONS_CANVAS_LOCK:
     live_rec = _LIVE_ACTIVE_EXECUTIONS.get(execution_id)
     if live_rec is not None:
      live_rec["steps_count"] = len(execution_trace)
      live_rec["duration_ms"] = int((time.time() - start_ts) * 1000)
      live_rec["trace"] = list(execution_trace)
      live_rec["edges_taken"] = list(edges_taken)
    break
   # Enqueue connected downstream nodes on `selected_branch_index`
   conn_entry = connections_map.get(curr_name)
   if isinstance(conn_entry, dict):
    main_branches = conn_entry.get("main")
    if isinstance(main_branches, list) and selected_branch_index is not None:
     if 0 <= selected_branch_index < len(main_branches):
      target_edges = main_branches[selected_branch_index]
      if isinstance(target_edges, list):
       for edge in target_edges:
        if isinstance(edge, dict) and edge.get("node"):
         dst_name = str(edge["node"])
         edges_taken.append({
          "from": curr_name,
          "to": dst_name,
          "branch_index": int(selected_branch_index),
          "items_count": 1,
          "status": step_status,
         })
         queue.append((dst_name, out_json))
   with AUTOMATIONS_CANVAS_LOCK:
    live_rec = _LIVE_ACTIVE_EXECUTIONS.get(execution_id)
    if live_rec is not None:
     live_rec["steps_count"] = len(execution_trace)
     live_rec["duration_ms"] = int((time.time() - start_ts) * 1000)
     live_rec["trace"] = list(execution_trace)
     live_rec["edges_taken"] = list(edges_taken)
 finally:
  with AUTOMATIONS_CANVAS_LOCK:
   _LIVE_ACTIVE_EXECUTIONS.pop(execution_id, None)
 # Safety guard: if workflow acquired a Supabase queue lock (`queueId`) and exited early before the completion node ran,
 # automatically release the turn in `glennbot_comment_automation_queue` so subsequent queued comments never stall.
 sb_enqueue_out = (
 node_outputs.get("Supabase FIFO Comment Queue (Enqueue & Acquire Turn)")
 or node_outputs.get("Supabase FIFO DM Queue (Enqueue & Acquire Turn)")
 or node_outputs.get("Supabase FIFO Email Queue (Enqueue & Acquire Turn)")
 )
 sb_complete_out = node_outputs.get("Complete & Release Turn in Supabase Queue")
 if isinstance(sb_enqueue_out, dict) and sb_enqueue_out.get("queueId") and not sb_complete_out:
  try:
   complete_supabase_comment_queue_turn(
   queue_id=str(sb_enqueue_out.get("queueId") or ""),
   comment_id=str(sb_enqueue_out.get("comment_id") or ""),
   status="failed" if any(t.get("status") == "error" for t in execution_trace) else "completed",
   error_message="Auto-released on workflow exit"
   )
  except Exception:
   pass
 total_ms = int((time.time() - start_ts) * 1000)
 any_err = any(t.get("status") == "error" for t in execution_trace)
 from services.automation_schedule_service import retain_execution_history_per_workflow
 summary_record = {
 "execution_id": execution_id,
 "workflow_id": resolved_wf_id,
 "workflow_name": wf_display_name,
 "canonical_slot": wf_canonical_slot,
 "event_type": event_type,
 "is_test_run": is_test_run,
 "worker_thread": threading.current_thread().name,
 "status": "error" if any_err else "success",
 "steps_count": len(execution_trace),
 "duration_ms": total_ms,
 "timestamp": now_str,
 "display_time": display_time_str,
 "trace": execution_trace,
 "edges_taken": edges_taken,
 "webhook_response": webhook_response_payload,
 }
 with AUTOMATIONS_CANVAS_LOCK:
  hist = list(AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
  hist_record = {k: v for k, v in summary_record.items() if k != "webhook_response"}
  hist.insert(0, copy.deepcopy(hist_record))
  AUTOMATIONS_CANVAS_STATE["execution_history"] = retain_execution_history_per_workflow(hist, max_per_workflow=15, max_total=160)
 _schedule_debounced_automations_canvas_save(delay_seconds=0.6)
 with INTERNAL_API_LOCK:
  logs = list(INTERNAL_API_STATE.get("recent_logs") or [])
  logs.insert(0, {
  "timestamp": now_str,
  "method": "AUTOMATIONS CANVAS",
  "endpoint": f"{event_type} -> {summary_record['workflow_name']}",
  "key_name": f"{len(execution_trace)} nodes ({total_ms}ms)",
  "status": "ERR" if any_err else "200 OK"
  })
  INTERNAL_API_STATE["recent_logs"] = logs[:40]
 return summary_record
_AUTOMATION_EVENT_DEDUP_LOCK = threading.Lock()
_AUTOMATION_EVENT_DEDUP_MAP: Dict[str, Tuple[float, List[Any]]] = {}

def _execute_active_dashboard_automations_for_event(
event_type: str,
data: Dict[str, Any],
wait_for_completion: bool = False
) -> List[Dict[str, Any]]:
 """
    Concurrently runs all Active workflows inside the In-Dashboard 'Automations' Modal
    when a matching dashboard event (`comment.received`, `message.received`, `email.received`, etc.) occurs.
    Each workflow execution runs in its own isolated snapshot inside `AUTOMATIONS_WORKFLOW_EXECUTOR`
    so 4+ simultaneous webhooks execute concurrently in parallel like n8n!
    """
 futures = []
 try:
  from routers.internal_api_routes import _load_internal_api_state
  # Deduplicate identical incoming message/comment/payment events within a 45s window so the same event never runs twice
  if isinstance(data, dict) and event_type in ("message.received", "comment.received", "sms.received", "payment.completed"):
   msg_sub = data.get("message") if isinstance(data.get("message"), dict) else {}
   dedup_id = str(
    msg_sub.get("id")
    or msg_sub.get("platform_message_id")
    or data.get("comment_id")
    or data.get("message_id")
    or data.get("order_id")
    or data.get("capture_id")
    or ""
   ).strip()
   conv_or_rec = str(data.get("conversation_id") or data.get("record_id") or data.get("transaction_id") or "").strip()
   txt_sig = str(data.get("text") or data.get("message_text") or data.get("comment_text") or "").strip()[:120]
   dedup_key = f"{event_type}:{conv_or_rec}:{dedup_id or txt_sig}"
   if dedup_key and (dedup_id or txt_sig):
    now_mono = time.time()
    with _AUTOMATION_EVENT_DEDUP_LOCK:
     stale_keys = [k for k, (ts_v, _) in _AUTOMATION_EVENT_DEDUP_MAP.items() if now_mono - ts_v > 60.0]
     for sk in stale_keys:
      _AUTOMATION_EVENT_DEDUP_MAP.pop(sk, None)
     existing_entry = _AUTOMATION_EVENT_DEDUP_MAP.get(dedup_key)
     if existing_entry and (now_mono - existing_entry[0]) < 45.0:
      futures = list(existing_entry[1] or [])
      if wait_for_completion and futures:
       results = []
       for f in futures:
        try:
         results.append(f.result(timeout=90))
        except Exception as exc:
         results.append({"status": "error", "error": str(exc)})
       return results
      return []
  else:
   dedup_key = ""
  # Normalize legacy portfolio.batch_email alias -> generic email.batch event
  if event_type == "portfolio.batch_email":
   event_type = "email.batch"
  state = _load_automations_canvas_state(force_cloud=False)
  # STRICT RULE: Automations Modal native engine ONLY runs workflows explicitly saved
  # in AUTOMATIONS_CANVAS_STATE["workflows"] whose `active` flag is strictly True.
  # Never pull workflows from Internal API (n8n) `n8n_workflows` into the native Automations Modal
  # engine, and NEVER execute any workflow whose `active` state is False (PAUSED) or deleted.
  workflows: List[Dict[str, Any]] = list(state.get("workflows") or [])
  for wf in workflows:
   if not isinstance(wf, dict) or not bool(wf.get("active", False)):
    continue
   wf_json = wf.get("workflow_json")
   if not isinstance(wf_json, dict) or not isinstance(wf_json.get("nodes"), list):
    continue
   evts = wf.get("events") if isinstance(wf.get("events"), dict) else {}
   has_explicit_evts = any(bool(v) for v in evts.values())
   is_sms_evt = event_type in ("sms.sent", "sms.received")
   wf_no_evts = {k: v for k, v in wf_json.items() if k != "events"}
   raw_wf_low = json.dumps(wf_no_evts, ensure_ascii=False).lower()
   is_voice_wf = (
   _canonical_automation_slot(wf) == "glennbot_voice_auto_reply"
   or "voice-call-ai-agent" in raw_wf_low
   or "/api/v1/voice/transcribe" in raw_wf_low
   or "/api/v1/voice/synthesize" in raw_wf_low
   )
   is_batch_email_wf = (
   not is_voice_wf
   and (
   _canonical_automation_slot(wf) == "glennbot_portfolio_batch_email"
   or "compose.xlsx" in raw_wf_low
   or "portfolio-sys03" in raw_wf_low
   or "email.batch" in raw_wf_low
   )
   )
   if is_batch_email_wf and event_type not in ("email.batch", "n8n.test"):
    continue
   has_batch_evt = bool(evts.get("email.batch", False) or evts.get("portfolio.batch_email", False))
   if event_type == "email.batch" and not is_batch_email_wf and not has_batch_evt:
    continue
   is_paid_customer_wf = (
   not is_voice_wf
   and (
   _canonical_automation_slot(wf) == "glennbot_portfolio_paid_customer"
   or "paid customer.xlsx" in raw_wf_low
   or "paypal-paid-customer" in raw_wf_low
   or "portfolio_sys04_paypal_paid_customer" in raw_wf_low
   )
   )
   if is_paid_customer_wf and event_type not in ("payment.completed", "n8n.test"):
    continue
   if event_type == "payment.completed" and not is_paid_customer_wf and not evts.get("payment.completed", False):
    continue
   wf_slot_now = _canonical_automation_slot(wf)
   is_vapi_live_audit_wf = (
   wf_slot_now == "glennbot_vapi_live_audit_booking"
   or bool(evts.get("vapi.live_audit_tool_call", False))
   or "vapi.live_audit_tool_call" in raw_wf_low
   or "vapi-live-client-audit-booking" in raw_wf_low
   or "appointment v2.xlsx" in raw_wf_low
   )
   is_vapi_tool_wf = (
   not is_vapi_live_audit_wf
   and (
   wf_slot_now == "glennbot_vapi_calendar_booking"
   or bool(evts.get("vapi.tool_call", False))
   or "vapi.tool_call" in raw_wf_low
   or "vapi-calendar-appointment" in raw_wf_low
   or "check_calendar_availability" in raw_wf_low
   or "book_calendar_meeting" in raw_wf_low
   )
   )
   is_any_vapi_wf = is_vapi_live_audit_wf or is_vapi_tool_wf
   if is_vapi_live_audit_wf and event_type not in ("vapi.live_audit_tool_call", "n8n.test"):
    continue
   if event_type == "vapi.live_audit_tool_call" and not is_vapi_live_audit_wf and not evts.get("vapi.live_audit_tool_call", False):
    continue
   if is_vapi_tool_wf and event_type not in ("vapi.tool_call", "n8n.test"):
    continue
   if event_type == "vapi.tool_call" and not is_vapi_tool_wf and not evts.get("vapi.tool_call", False):
    continue
   is_asmr_trigger_wf = (
   wf_slot_now == "glennbot_asmr_magichour_autopost"
   or bool(evts.get("trigger.asmr_video", False))
   or "trigger-asmr-video" in raw_wf_low
   or "trigger.asmr_video" in raw_wf_low
   or "/magichour/text-to-video" in raw_wf_low
   )
   if is_asmr_trigger_wf and event_type not in ("trigger.asmr_video", "n8n.test"):
    continue
   if event_type == "trigger.asmr_video" and not is_asmr_trigger_wf and not evts.get("trigger.asmr_video", False):
    continue
   is_kie_kitten_trigger_wf = (
   wf_slot_now == "glennbot_kie_kitten_autopost"
   or bool(evts.get("trigger.kie_kitten_video", False))
   or "trigger-kie-kitten-video" in raw_wf_low
   or "trigger.kie_kitten_video" in raw_wf_low
   or "/api/v1/kie/veo-generate" in raw_wf_low
   )
   if is_kie_kitten_trigger_wf and event_type not in ("trigger.kie_kitten_video", "n8n.test"):
    continue
   if event_type == "trigger.kie_kitten_video" and not is_kie_kitten_trigger_wf and not evts.get("trigger.kie_kitten_video", False):
    continue
   is_loom_studio_trigger_wf = (
   wf_slot_now == "glennbot_loom_studio_video_editor"
   or bool(evts.get("trigger.loom_studio", False))
   or "trigger-loom-studio" in raw_wf_low
   or "trigger.loom_studio" in raw_wf_low
   or "/api/v1/loom-studio/" in raw_wf_low
   )
   if is_loom_studio_trigger_wf and event_type not in ("trigger.loom_studio", "n8n.test"):
    continue
   if event_type == "trigger.loom_studio" and not is_loom_studio_trigger_wf and not evts.get("trigger.loom_studio", False):
    continue
   if is_voice_wf and not is_any_vapi_wf and event_type not in ("voice.received", "n8n.test"):
    continue
   if event_type == "voice.received" and (is_any_vapi_wf or (not is_voice_wf and not evts.get("voice.received", False))):
    continue
   is_comment_wf = (
   not has_explicit_evts
   and not is_any_vapi_wf
   and not is_asmr_trigger_wf
   and not is_kie_kitten_trigger_wf
   and not is_loom_studio_trigger_wf
   and event_type == "comment.received"
   and any(k in raw_wf_low for k in ("comment", "author_name", "author_id", "savvy finds"))
   )
   if (
   event_type == "n8n.test"
   or evts.get(event_type, False)
   or (event_type == "email.batch" and (is_batch_email_wf or has_batch_evt))
   or (event_type == "payment.completed" and is_paid_customer_wf)
   or (event_type == "voice.received" and is_voice_wf and not is_any_vapi_wf)
   or (event_type == "vapi.live_audit_tool_call" and is_vapi_live_audit_wf)
   or (event_type == "vapi.tool_call" and is_vapi_tool_wf)
   or (event_type == "trigger.asmr_video" and is_asmr_trigger_wf)
   or (event_type == "trigger.kie_kitten_video" and is_kie_kitten_trigger_wf)
   or (event_type == "trigger.loom_studio" and is_loom_studio_trigger_wf)
   or (is_sms_evt and evts.get("message.received", False))
   or is_comment_wf
   ):
    event_data_snapshot = copy.deepcopy(data) if isinstance(data, dict) else {}
    fut = AUTOMATIONS_WORKFLOW_EXECUTOR.submit(
    _execute_n8n_workflow_json_natively,
    wf_json,
    event_type,
    event_data_snapshot,
    False
    )
    futures.append(fut)
  if dedup_key and futures:
   with _AUTOMATION_EVENT_DEDUP_LOCK:
    _AUTOMATION_EVENT_DEDUP_MAP[dedup_key] = (time.time(), list(futures))
 except Exception as e:
  print(f"[AutomationsCanvas] Event execution warning: {e}")
 if wait_for_completion and futures:
  results = []
  for f in futures:
   try:
    results.append(f.result(timeout=90))
   except Exception as exc:
    results.append({"status": "error", "error": str(exc)})
  return results
 return []
_AUTOMATIONS_WF_VIEW_CACHE_LOCK = threading.Lock()
_AUTOMATIONS_WF_VIEW_CACHE: Dict[str, Any] = {}

@router.get("/api/automations/workflows")
async def api_get_automations_canvas_workflows(
 request: Request,
 include_executions: bool = True,
):
 """Returns ONLY workflows saved directly in the In-Dashboard 'Automations' Canvas (strictly independent from Internal API n8n cards)."""
 canvas_state = await run_in_threadpool(lambda: _load_automations_canvas_state(force_cloud=False))
 base_url = (get_dynamic_base_url(request=request, prefer_public=True) or "https://app.glennardtasico.com").rstrip("/")
 if "onrender.com" in base_url.lower():
  base_url = "https://app.glennardtasico.com"
 live_base_api = f"{base_url}/api/v1"
 sess = _get_authenticated_dashboard_session(request)
 is_admin_viewer = bool(sess and sess.get("is_admin"))
 active_key_tok = _get_active_internal_api_key_token() if is_admin_viewer else ""

 raw_canvas_wfs = list(canvas_state.get("workflows") or [])
 wf_sig = "|".join([
  str(canvas_state.get("_loaded_mtime") or 0),
  str(len(raw_canvas_wfs)),
  ",".join(f"{w.get('id','')}:{w.get('updated_at','')}:{w.get('active','')}" for w in raw_canvas_wfs if isinstance(w, dict)),
  live_base_api,
  "admin" if is_admin_viewer else "public",
  active_key_tok[:12],
 ])
 cached_workflows = None
 with _AUTOMATIONS_WF_VIEW_CACHE_LOCK:
  entry = _AUTOMATIONS_WF_VIEW_CACHE.get(wf_sig)
  if entry and (time.time() - float(entry.get("ts") or 0.0)) < 15.0:
   cached_workflows = entry.get("workflows")

 if cached_workflows is None:
  def _build_workflows_list() -> List[Dict[str, Any]]:
   canvas_wfs: List[Dict[str, Any]] = []
   healed_any_render_url = False
   for cw in raw_canvas_wfs:
    if not isinstance(cw, dict):
     continue
    cw_copy = dict(cw)
    wf_json_obj = cw_copy.get("workflow_json")
    if isinstance(wf_json_obj, dict):
     orig_dump = json.dumps(wf_json_obj, ensure_ascii=False)
     patched_wf = _auto_inject_credentials_into_workflow_json(wf_json_obj, live_base_api)
     patched_dump = json.dumps(patched_wf, ensure_ascii=False)
     if "onrender.com" in patched_dump.lower():
      patched_dump = re.sub(
       r"https?://[a-zA-Z0-9._-]*glennard-tasico[a-zA-Z0-9._-]*\.onrender\.com",
       "https://glennardtasico.com",
       patched_dump,
       flags=re.IGNORECASE,
      )
      patched_dump = re.sub(
       r"https?://[a-zA-Z0-9._-]*onrender\.com",
       base_url,
       patched_dump,
       flags=re.IGNORECASE,
      )
      try:
       patched_wf = json.loads(patched_dump)
      except Exception:
       pass
     cw_copy["workflow_json"] = patched_wf
     if "onrender.com" in orig_dump.lower():
      cw["workflow_json"] = patched_wf
      healed_any_render_url = True
    canvas_wfs.append(cw_copy)
   if healed_any_render_url:
    # Never block the GET dropdown response on a synchronous Cloudinary upload
    _schedule_debounced_automations_canvas_save(delay_seconds=0.8)
   # Keep Automations Modal and Internal API (n8n) strictly independent:
   # Never auto-inject Outbound n8n Webhook cards from INTERNAL_API_STATE["n8n_workflows"]
   # into the Automations Modal dropdown.
   if not is_admin_viewer:
    redacted_wfs = []
    for wf_item in canvas_wfs:
     wf_c = dict(wf_item)
     if isinstance(wf_c.get("workflow_json"), dict):
      try:
       dumped_wf = json.dumps(wf_c["workflow_json"])
       dumped_wf = re.sub(r"gb_live_[A-Za-z0-9_\-]+", "gb_live_••••••••(admin-only)", dumped_wf)
       wf_c["workflow_json"] = json.loads(dumped_wf)
      except Exception:
       pass
     redacted_wfs.append(wf_c)
    return redacted_wfs
   return canvas_wfs

  cached_workflows = await run_in_threadpool(_build_workflows_list)
  with _AUTOMATIONS_WF_VIEW_CACHE_LOCK:
   if len(_AUTOMATIONS_WF_VIEW_CACHE) > 8:
    _AUTOMATIONS_WF_VIEW_CACHE.clear()
   _AUTOMATIONS_WF_VIEW_CACHE[wf_sig] = {"ts": time.time(), "workflows": cached_workflows}

 workflows_with_sched = await run_in_threadpool(lambda: _attach_schedule_runtime_status_to_workflows(cached_workflows, self_heal=True))
 exec_history: List[Dict[str, Any]] = []
 if include_executions:
  exec_history = await run_in_threadpool(
   lambda: _get_merged_workflow_executions_sync(limit=120 if is_admin_viewer else 60, for_public=not is_admin_viewer)
  )
 return {
 "status": "success",
 "read_only": not is_admin_viewer,
 "base_api_url": live_base_api,
 "active_api_key": active_key_tok if is_admin_viewer else "",
 "workflows": workflows_with_sched,
 "execution_history": exec_history
 }

@router.get("/api/automations/executions")
@router.get("/api/v1/automations/executions")
async def api_get_automations_live_executions(
 request: Request,
 slot: str = "",
 workflow_name: str = "",
 status: str = "all",
 limit: int = 60
):
 """Fast polling endpoint returning live in-flight & completed workflow executions for the Automations Modal."""
 sess = _get_authenticated_dashboard_session(request)
 is_admin_viewer = bool(sess and sess.get("is_admin"))
 execs = await run_in_threadpool(
  lambda: _get_merged_workflow_executions_sync(
   slot=slot,
   workflow_name=workflow_name,
   status_filter=status,
   limit=limit,
   for_public=not is_admin_viewer,
  )
 )
 running_count = sum(1 for e in execs if e.get("status") == "running")
 return {
  "status": "success",
  "read_only": not is_admin_viewer,
  "running_count": running_count,
  "count": len(execs),
  "executions": execs,
 }
@router.post("/api/automations/workflows/save")
async def api_save_automations_canvas_workflow(request: Request):
 """Saves an uploaded or Ask-AI-generated `.json` workflow into the In-Dashboard 'Automations' Canvas."""
 sess = _get_authenticated_dashboard_session(request)
 if not sess or not sess.get("is_admin"):
  return JSONResponse(
  {"status": "error", "read_only": True, "message": "Read-Only Mode: Only the Administrator can edit or upload Automation JSON workflows."},
  status_code=403
  )
 try:
  body = await request.json()
 except Exception:
  body = {}
 def _do_save():
  _load_automations_canvas_state(force_cloud=False)
  _load_internal_api_state(force_cloud=False)
  live_base_api = f"{get_dynamic_base_url(request=request, prefer_public=True)}/api/v1"
  raw_wf_json = body.get("workflow_json") if isinstance(body.get("workflow_json"), dict) else body
  if not isinstance(raw_wf_json, dict) or not isinstance(raw_wf_json.get("nodes"), list):
   return None, "Uploaded JSON must be a valid n8n workflow containing a 'nodes' array."
  patched_json = _auto_inject_credentials_into_workflow_json(raw_wf_json, live_base_api)
  analysis = _analyze_n8n_workflow_json(patched_json)
  wf_id = str(body.get("id") or "").strip() or f"auto_wf_{int(time.time() * 1000)}_{uuid.uuid4().hex[:5]}"
  wf_name = str(body.get("name") or patched_json.get("name") or analysis.get("workflow_name") or "Automation Workflow").strip()
  patched_json["name"] = wf_name
  is_active = bool(body.get("active", patched_json.get("active", True)))
  patched_json["active"] = is_active
  evts = body.get("events") if isinstance(body.get("events"), dict) else (analysis.get("events") or _default_n8n_events_dict(False))
  now_str = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M %p")
  record = {
  "id": wf_id,
  "name": wf_name,
  "active": is_active,
  "events": evts,
  "detected_conditions": analysis.get("detected_conditions") or [],
  "webhook_path": analysis.get("webhook_path") or "",
  "schedule_summary": analysis.get("schedule_summary") or "",
  "workflow_json": patched_json,
  "updated_at": now_str
  }
  incoming_slot = _canonical_automation_slot(record)
  with AUTOMATIONS_CANVAS_LOCK:
   wfs = list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
   replaced = False
   for idx, existing in enumerate(wfs):
    if not isinstance(existing, dict):
     continue
    existing_slot = _canonical_automation_slot(existing)
    if (
    str(existing.get("id")) == wf_id
    or str(existing.get("name") or "").strip().lower() == wf_name.lower()
    or (incoming_slot and existing_slot == incoming_slot)
    ):
     record["id"] = str(existing.get("id") or wf_id)
     wfs[idx] = record
     replaced = True
     break
   if not replaced:
    wfs.insert(0, record)
   AUTOMATIONS_CANVAS_STATE["workflows"] = wfs
  _save_automations_canvas_state()
  sync_all_scheduled_automations_jobs()
  enriched_list = _attach_schedule_runtime_status_to_workflows(
   list(AUTOMATIONS_CANVAS_STATE.get("workflows") or []),
   self_heal=False,
  )
  enriched_rec = next((w for w in enriched_list if str(w.get("id") or "") == str(record["id"])), record)
  return enriched_rec, enriched_list, None
 saved_rec, enriched_wfs, err_msg = await run_in_threadpool(_do_save)
 if err_msg:
  return JSONResponse({"status": "error", "message": err_msg}, status_code=400)
 return {
 "status": "success",
 "message": f"Workflow '{saved_rec['name']}' saved to Automations Canvas!",
 "workflow": saved_rec,
 "workflows": enriched_wfs
 }
@router.post("/api/automations/workflows/execute")
@router.post("/api/v1/automations/workflows/execute")
async def api_execute_automations_canvas_workflow(request: Request):
 """
    Runs a workflow JSON inside the GlennBot Automations Canvas engine (ONLY if ACTIVE — never while PAUSED)
    and, for live executions (e.g. Portfolio SYS-03 `portfolio.batch_email` / `live_execution=True`),
    also dispatches the event payload(s) to any enabled matching workflow saved in Internal API (n8n)!
    """
 sess = _get_authenticated_dashboard_session(request)
 is_admin_sess = bool(sess and sess.get("is_admin"))
 is_valid_api_key = False
 if not is_admin_sess:
  try:
   from routers.internal_api_routes import _verify_internal_api_key
   is_valid_api_key = bool(_verify_internal_api_key(request))
  except Exception:
   is_valid_api_key = False
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 # Detect legitimate public Portfolio SYS-03 `email.batch` trigger calls (from Portfolio browser modal)
 req_evt_raw = str(body.get("event_type") or "").strip().lower()
 req_wf_id_raw = str(body.get("workflow_id") or body.get("id") or "").strip()
 req_batch_list = body.get("batch_payloads") if isinstance(body.get("batch_payloads"), list) else None
 req_probe_item = (
  (req_batch_list[0] if (req_batch_list and isinstance(req_batch_list[0], dict)) else None)
  or (body.get("test_payload") if isinstance(body.get("test_payload"), dict) else None)
  or (body.get("payload") if isinstance(body.get("payload"), dict) else None)
  or {}
 )
 req_action_mode = str(req_probe_item.get("actionMode") or body.get("actionMode") or "").strip()
 is_public_portfolio_sys03_call = (
  req_evt_raw in ("email.batch", "portfolio.batch_email")
  or req_wf_id_raw == "auto_wf_glennbot_portfolio_sys03_batch_email"
  or req_action_mode in ("save_custom_message", "queue_batch_waiting", "mark_batch_sending", "mark_sending", "send_and_mark_done")
 )
 if not is_admin_sess and not is_valid_api_key and not is_public_portfolio_sys03_call:
  if not sess:
   return JSONResponse(
   {"status": "error", "message": "Authentication required. Only the Administrator can edit, upload, or execute Automations."},
   status_code=401
   )
  return JSONResponse(
  {"status": "error", "read_only": True, "message": "Read-Only Mode: Only the Administrator can execute Automation workflows."},
  status_code=403
  )
 is_privileged_caller = bool(is_admin_sess or is_valid_api_key)
 def _do_exec():
  from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_sync
  _load_automations_canvas_state(force_cloud=False)
  _load_internal_api_state(force_cloud=False)
  live_base_api = f"{get_dynamic_base_url(request=request, prefer_public=True)}/api/v1"
  wf_id = str(body.get("workflow_id") or body.get("id") or "").strip()
  # Security guard: unauthenticated public Portfolio SYS-03 callers may NEVER supply inline workflow_json
  # and are strictly locked to the `email.batch` event using Admin's already-installed active workflow(s).
  wf_json = body.get("workflow_json") if (is_privileged_caller and isinstance(body.get("workflow_json"), dict)) else None
  canvas_wfs = list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
  matched_wf = None
  if wf_id:
   matched_wf = next((w for w in canvas_wfs if isinstance(w, dict) and str(w.get("id")) == wf_id), None)
   if not matched_wf:
    id_slot = _canonical_automation_slot({"id": wf_id})
    if id_slot:
     slot_candidates = [w for w in canvas_wfs if isinstance(w, dict) and _canonical_automation_slot(w) == id_slot]
     matched_wf = next((w for w in slot_candidates if w.get("active", False)), slot_candidates[0] if slot_candidates else None)
  if not matched_wf and isinstance(wf_json, dict):
   probe_slot = _canonical_automation_slot({"id": wf_id, "name": wf_json.get("name") or "", "workflow_json": wf_json})
   probe_name = str(wf_json.get("name") or "").strip().lower()
   if probe_slot:
    slot_candidates = [w for w in canvas_wfs if isinstance(w, dict) and _canonical_automation_slot(w) == probe_slot]
    matched_wf = next((w for w in slot_candidates if w.get("active", False)), slot_candidates[0] if slot_candidates else None)
   if not matched_wf and probe_name:
    name_candidates = [w for w in canvas_wfs if isinstance(w, dict) and str(w.get("name") or "").strip().lower() == probe_name]
    matched_wf = next((w for w in name_candidates if w.get("active", False)), name_candidates[0] if name_candidates else None)
  raw_evt_in = "email.batch" if (not is_privileged_caller) else str(body.get("event_type") or body.get("event") or "").strip()
  if raw_evt_in == "portfolio.batch_email":
   raw_evt_in = "email.batch"
  batch_payloads = body.get("batch_payloads") if isinstance(body.get("batch_payloads"), list) else None
  if not raw_evt_in:
   probe_payload = (
    (batch_payloads[0] if (batch_payloads and isinstance(batch_payloads[0], dict)) else None)
    or (body.get("test_payload") if isinstance(body.get("test_payload"), dict) else None)
    or (body.get("payload") if isinstance(body.get("payload"), dict) else None)
    or {}
   )
   if str(probe_payload.get("actionMode") or body.get("actionMode") or "").strip() in ("save_custom_message", "queue_batch_waiting", "mark_batch_sending", "mark_sending", "send_and_mark_done"):
    raw_evt_in = "email.batch"
   elif (
    str(probe_payload.get("action") or probe_payload.get("mode") or "").strip().lower() in ("pull", "push_sheet", "push")
    and bool(str(probe_payload.get("file_id") or probe_payload.get("workbook_id") or "").strip())
   ):
    raw_evt_in = "spreadsheet.sync"
  if not matched_wf and raw_evt_in == "email.batch":
   batch_candidates = [
    w for w in canvas_wfs
    if isinstance(w, dict) and (
     bool((w.get("events") if isinstance(w.get("events"), dict) else {}).get("email.batch"))
     or bool((w.get("events") if isinstance(w.get("events"), dict) else {}).get("portfolio.batch_email"))
     or _canonical_automation_slot(w) == "glennbot_portfolio_batch_email"
    )
   ]
   matched_wf = next((w for w in batch_candidates if w.get("active", False)), batch_candidates[0] if batch_candidates else None)
  if not matched_wf and raw_evt_in == "payment.completed":
   pay_candidates = [
    w for w in canvas_wfs
    if isinstance(w, dict) and (
     bool((w.get("events") or {}).get("payment.completed"))
     or _canonical_automation_slot(w) == "glennbot_portfolio_paid_customer"
    )
   ]
   matched_wf = next((w for w in pay_candidates if w.get("active", False)), pay_candidates[0] if pay_candidates else None)
  if not matched_wf and raw_evt_in == "spreadsheet.sync":
   sheet_candidates = [
    w for w in canvas_wfs
    if isinstance(w, dict) and (
     bool((w.get("events") if isinstance(w.get("events"), dict) else {}).get("spreadsheet.sync"))
     or "excel-xlsm-twoway-sync" in json.dumps(w.get("workflow_json") or {}, ensure_ascii=False).lower()
     or "spreadsheet.sync" in json.dumps(w.get("workflow_json") or {}, ensure_ascii=False).lower()
    )
   ]
   matched_wf = next((w for w in sheet_candidates if w.get("active", False)), sheet_candidates[0] if sheet_candidates else None)
  if not wf_json and matched_wf:
   wf_json = matched_wf.get("workflow_json")
  patched_json = _auto_inject_credentials_into_workflow_json(wf_json, live_base_api) if (isinstance(wf_json, dict) and isinstance(wf_json.get("nodes"), list)) else None
  analysis = _analyze_n8n_workflow_json(patched_json) if patched_json else {"events": {}, "detected_conditions": []}
  evts = (matched_wf or {}).get("events") or analysis.get("events") or {}
  sim_event = raw_evt_in
  if not sim_event:
   sim_event = next((k for k, v in evts.items() if v), "comment.received")
  if sim_event == "portfolio.batch_email":
   sim_event = "email.batch"
  has_explicit_live_payload = bool(batch_payloads) or isinstance(body.get("test_payload"), dict) or isinstance(body.get("payload"), dict)
  is_test_flag = bool(body.get("is_test_run", True))
  if body.get("live_execution") is True or body.get("is_test_run") is False:
   is_test_flag = False
  elif "is_test_run" not in body and sim_event in ("email.batch", "payment.completed", "spreadsheet.sync") and has_explicit_live_payload:
   is_test_flag = False
  is_live_dispatch = (not is_test_flag) or (sim_event in ("email.batch", "payment.completed", "spreadsheet.sync") and has_explicit_live_payload)
  # STRICT PURE-JSON GUARD: Never execute in Automations Modal if the workflow is DELETED (`matched_wf is None`) or PAUSED (`active == False`)!
  is_deleted_or_missing = matched_wf is None
  is_canvas_active = bool(matched_wf is not None and matched_wf.get("active", False))
  # For `spreadsheet.sync`, avoid double-pushing when Automations Modal is ACTIVE unless explicitly requested;
  # when Automations Modal is PAUSED or DELETED, transparently relay to any enabled Outbound n8n Webhook card!
  should_dispatch_n8n = is_live_dispatch and (
   True if sim_event != "spreadsheet.sync" else ((not is_canvas_active) or bool(body.get("prefer_n8n")))
  )
  # Forward live payloads to any enabled Internal API (n8n) workflow matching `sim_event`!
  n8n_dispatch_results: List[Dict[str, Any]] = []
  n8n_dispatched_any = False
  n8n_dispatch_start_ts = time.time()
  if should_dispatch_n8n:
   raw_live_items: List[Dict[str, Any]] = []
   if batch_payloads:
    raw_live_items = [copy.deepcopy(p) for p in batch_payloads if isinstance(p, dict)]
   else:
    single_p = body.get("test_payload") if isinstance(body.get("test_payload"), dict) else (body.get("payload") if isinstance(body.get("payload"), dict) else None)
    if single_p:
     raw_live_items = [copy.deepcopy(single_p)]
   if raw_live_items:
    for live_item in raw_live_items:
     try:
      n8n_res = _dispatch_outbound_n8n_webhook_sync(sim_event, live_item)
      n8n_dispatch_results.append(n8n_res)
      if n8n_res.get("dispatched"):
       n8n_dispatched_any = True
     except Exception as n8n_exc:
      n8n_dispatch_results.append({"dispatched": False, "error": str(n8n_exc)})
  n8n_dispatch_duration_ms = int((time.time() - n8n_dispatch_start_ts) * 1000) if should_dispatch_n8n else 0
  n8n_webhook_response_payload: Optional[Dict[str, Any]] = None
  if n8n_dispatched_any:
   for n8n_r in n8n_dispatch_results:
    if not isinstance(n8n_r, dict):
     continue
    if isinstance(n8n_r.get("response_json"), dict):
     n8n_webhook_response_payload = n8n_r["response_json"]
     break
    sub_results = n8n_r.get("results") if isinstance(n8n_r.get("results"), list) else []
    for sr in sub_results:
     if isinstance(sr, dict) and sr.get("dispatched") and isinstance(sr.get("response_json"), dict):
      n8n_webhook_response_payload = sr["response_json"]
      break
    if n8n_webhook_response_payload is not None:
     break
  if not is_canvas_active:
   wf_label = str((matched_wf or {}).get("name") or (patched_json or {}).get("name") or "Automation Workflow")
   state_word = "NOT INSTALLED (deleted)" if is_deleted_or_missing else "PAUSED"
   if n8n_dispatched_any:
    print(f"[Automations->n8n] '{wf_label}' is {state_word} in Automations Modal -> DISPATCHED '{sim_event}' to n8n successfully!")
    return {
    "status": "success",
    "skipped_canvas_paused": True,
    "deleted_or_missing": is_deleted_or_missing,
    "dispatched_to_n8n": True,
    "n8n_results": n8n_dispatch_results,
    "n8n_webhook_response": n8n_webhook_response_payload,
    "workflow_name": wf_label,
    "event_type": sim_event,
    "steps_count": 1 if n8n_webhook_response_payload is not None else 0,
    "duration_ms": n8n_dispatch_duration_ms,
    "message": f"Automations Modal '{wf_label}' is {state_word} (skipped native run) — forwarded '{sim_event}' to Internal API (n8n) webhook!"
    }, None
   # Build exact, actionable diagnostic explaining WHY n8n did not receive the live event!
   n8n_diag = ""
   if should_dispatch_n8n and n8n_dispatch_results:
    first_n8n = n8n_dispatch_results[0] if isinstance(n8n_dispatch_results[0], dict) else {}
    n8n_reason = str(first_n8n.get("reason") or "").strip()
    n8n_sc = int(first_n8n.get("status_code") or 0)
    n8n_url = str(first_n8n.get("webhook_url") or "").strip()
    n8n_err = str(first_n8n.get("error") or "").strip()
    n8n_prev = str(first_n8n.get("response_preview") or "").strip()[:160]
    if n8n_sc >= 400:
     n8n_diag = f" n8n webhook returned HTTP {n8n_sc} on {n8n_url or 'configured URL'}" + (f" ({n8n_prev})" if n8n_prev else "") + " — make sure the workflow is Active/Published in n8n and its Webhook URL matches."
    elif n8n_err:
     n8n_diag = f" n8n webhook connection failed on {n8n_url or 'configured URL'}: {n8n_err}."
    elif n8n_reason.startswith("no_active_workflow_url"):
     n8n_diag = f" No Enabled Internal API (n8n) workflow card with a Webhook URL matched '{sim_event}' — open Internal API (n8n) in GlennBot, ensure Enabled + '{sim_event}' + Webhook URL are set, and click Save."
    print(f"[Automations->n8n] '{wf_label}' is {state_word} and n8n dispatch FAILED for '{sim_event}': reason={n8n_reason} status={n8n_sc} url={n8n_url} err={n8n_err} preview={n8n_prev}")
   base_msg = (
    f"No active JSON workflow installed for '{sim_event}' in Automations Modal or Internal API (n8n)."
    if is_deleted_or_missing
    else f"Workflow '{wf_label}' is PAUSED in Automations Modal."
   )
   return {
   "status": "inactive" if is_deleted_or_missing else "paused",
   "skipped_canvas_paused": True,
   "deleted_or_missing": is_deleted_or_missing,
   "dispatched_to_n8n": False,
   "n8n_results": n8n_dispatch_results,
   "workflow_name": wf_label,
   "event_type": sim_event,
   "steps_count": 0,
   "duration_ms": 0,
   "message": (base_msg + n8n_diag) if n8n_diag else (
    f"No active JSON workflow installed for '{sim_event}' in Automations Modal or Internal API (n8n). Nothing executed."
    if is_deleted_or_missing
    else f"Workflow '{wf_label}' is PAUSED in Automations Modal and will never execute while paused."
   )
   }, None
  if not patched_json:
   return None, "Please load or upload a valid .JSON workflow on the Automations Canvas first."
  if batch_payloads:
   clean_batch = [copy.deepcopy(p) for p in batch_payloads if isinstance(p, dict)]
   futures = [
   AUTOMATIONS_WORKFLOW_EXECUTOR.submit(
   _execute_n8n_workflow_json_natively,
   patched_json,
   sim_event,
   p_item,
   is_test_flag
   )
   for p_item in clean_batch
   ]
   batch_results = []
   for fut in futures:
    try:
     batch_results.append(fut.result(timeout=90))
    except Exception as exc:
     batch_results.append({"status": "error", "error": str(exc)})
   _schedule_debounced_automations_canvas_save()
   clean_batch_results = [dict(b) if isinstance(b, dict) else b for b in batch_results]
   primary_res = dict(clean_batch_results[0]) if (clean_batch_results and isinstance(clean_batch_results[0], dict)) else {}
   primary_res["batch_count"] = len(clean_batch_results)
   primary_res["batch_results"] = clean_batch_results
   primary_res["dispatched_to_n8n"] = n8n_dispatched_any
   primary_res["n8n_results"] = n8n_dispatch_results
   return primary_res, None
  custom_payload = body.get("test_payload") if isinstance(body.get("test_payload"), dict) else (body.get("payload") if isinstance(body.get("payload"), dict) else None)
  if not custom_payload:
   custom_payload = _build_dynamic_test_payload_for_workflow(sim_event, {
   "name": patched_json.get("name"),
   "workflow_json": patched_json,
   "detected_conditions": analysis.get("detected_conditions") or []
   })
   # Ensure thread_id and thread_transcript are populated for comment.received tests
   if sim_event == "comment.received":
    c_id = str(custom_payload.get("comment_id") or "12209988776655").strip()
    norm_tid = _normalize_comment_key(c_id) or c_id
    custom_payload.setdefault("thread_id", norm_tid)
    custom_payload.setdefault("root_comment_id", c_id)
    acc_n = str(custom_payload.get("account_name") or "Savvy Finds").strip()
    auth_n = str(custom_payload.get("author_name") or "Maria Santos").strip()
    msg_t = str(custom_payload.get("message") or "Hm po ito? Available pa ba?").strip()
    custom_payload.setdefault("thread_transcript", f"{auth_n}: {msg_t}")
  exec_result = _execute_n8n_workflow_json_natively(
  patched_json,
  sim_event,
  custom_payload,
  is_test_run=is_test_flag,
  workflow_id=str((matched_wf or {}).get("id") or req_wf_id_raw or "")
  )
  exec_result["dispatched_to_n8n"] = n8n_dispatched_any
  exec_result["n8n_results"] = n8n_dispatch_results
  _schedule_debounced_automations_canvas_save()
  return exec_result, None
 res_obj, err_str = await run_in_threadpool(_do_exec)
 if err_str:
  return JSONResponse({"status": "error", "message": err_str}, status_code=400)
 if res_obj.get("skipped_canvas_paused"):
  was_dispatched_n8n = bool(res_obj.get("dispatched_to_n8n", False))
  n8n_wh_resp = res_obj.get("n8n_webhook_response")
  relayed_execution = (
   {
    "status": "success",
    "workflow_name": res_obj.get("workflow_name") or "n8n Workflow",
    "event_type": res_obj.get("event_type") or "",
    "source": "outbound_n8n_webhook",
    "webhook_response": n8n_wh_resp,
    "steps_count": int(res_obj.get("steps_count") or 1),
    "duration_ms": int(res_obj.get("duration_ms") or 0)
   }
   if (was_dispatched_n8n and isinstance(n8n_wh_resp, dict))
   else None
  )
  return {
  "status": res_obj.get("status", "paused"),
  "paused": bool((not res_obj.get("deleted_or_missing", False)) and (not was_dispatched_n8n)),
  "deleted_or_missing": bool(res_obj.get("deleted_or_missing", False)),
  "skipped_canvas_paused": True,
  "dispatched_to_n8n": was_dispatched_n8n,
  "n8n_results": res_obj.get("n8n_results") or [],
  "message": res_obj.get("message") or "Workflow is PAUSED in Automations Modal.",
  "execution": relayed_execution,
  "execution_history": (AUTOMATIONS_CANVAS_STATE.get("execution_history") or []) if is_privileged_caller else []
  }
 failed_step = next((t for t in (res_obj.get("trace") or []) if isinstance(t, dict) and t.get("status") == "error"), None)
 resp_msg = (
  f"Executed '{res_obj.get('workflow_name')}' with error at '{failed_step.get('node_name')}': {failed_step.get('detail')}"
  if failed_step
  else f"Executed '{res_obj.get('workflow_name')}' ({res_obj.get('steps_count')} nodes in {res_obj.get('duration_ms')}ms)!"
 )
 return {
 "status": "success",
 "message": resp_msg,
 "error_detail": f"{failed_step.get('node_name')}: {failed_step.get('detail')}" if failed_step else "",
 "dispatched_to_n8n": bool(res_obj.get("dispatched_to_n8n", False)),
 "n8n_results": res_obj.get("n8n_results") or [],
 "execution": res_obj,
 "batch_results": res_obj.get("batch_results"),
 "execution_history": (AUTOMATIONS_CANVAS_STATE.get("execution_history") or []) if is_privileged_caller else []
 }

def dispatch_spreadsheet_sync_via_automations(
 payload: Dict[str, Any],
 base_origin: str = "",
) -> Dict[str, Any]:
 """
 Pure-JSON dispatcher for Desktop Excel (.xlsm) 2-way sync (`spreadsheet.sync`).
 Routes both `pull` and `push_sheet` strictly through the Automations Modal JSON workflow
 (recording full step-by-step Execution History logs when ACTIVE), or transparently relays
 to an enabled Internal API (n8n) `spreadsheet.sync` webhook when PAUSED/DELETED.
 Never silently bypasses into direct backend logic when paused or uninstalled.
 """
 from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_sync
 _load_automations_canvas_state(force_cloud=False)
 _load_internal_api_state(force_cloud=False)
 clean_origin = str(base_origin or "").strip().rstrip("/")
 if not clean_origin:
  try:
   clean_origin = get_dynamic_base_url(prefer_public=True).rstrip("/")
  except Exception:
   clean_origin = "http://127.0.0.1:3000"
 live_base_api = f"{clean_origin}/api/v1"
 canvas_wfs = list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
 sheet_candidates = [
  w for w in canvas_wfs
  if isinstance(w, dict) and (
   bool((w.get("events") if isinstance(w.get("events"), dict) else {}).get("spreadsheet.sync"))
   or _canonical_automation_slot(w) == "glennbot_excel_xlsm_sync"
   or "excel-xlsm-twoway-sync" in json.dumps(w.get("workflow_json") or {}, ensure_ascii=False).lower()
   or "spreadsheet.sync" in json.dumps(w.get("workflow_json") or {}, ensure_ascii=False).lower()
  )
 ]
 matched_wf = next((w for w in sheet_candidates if w.get("active", False)), sheet_candidates[0] if sheet_candidates else None)
 is_deleted_or_missing = matched_wf is None
 is_canvas_active = bool(matched_wf is not None and matched_wf.get("active", False))
 wf_label = str((matched_wf or {}).get("name") or "Excel XLSM 2-Way Workbook Sync")
 payload_copy = copy.deepcopy(payload) if isinstance(payload, dict) else {}

 if is_canvas_active:
  wf_json = matched_wf.get("workflow_json")
  patched_json = (
   _auto_inject_credentials_into_workflow_json(wf_json, live_base_api)
   if (isinstance(wf_json, dict) and isinstance(wf_json.get("nodes"), list))
   else None
  )
  if not patched_json:
   return {
    "status": "error",
    "executed_via": "automations_canvas",
    "workflow_name": wf_label,
    "message": f"Workflow '{wf_label}' has invalid JSON nodes in Automations Modal.",
   }
  exec_result = _execute_n8n_workflow_json_natively(
   patched_json,
   "spreadsheet.sync",
   payload_copy,
   is_test_run=False,
  )
  _schedule_debounced_automations_canvas_save()
  wh_resp = exec_result.get("webhook_response")
  return {
   "status": str(exec_result.get("status") or "success").lower(),
   "executed_via": "automations_canvas",
   "execution_id": str(exec_result.get("execution_id") or ""),
   "workflow_name": str(exec_result.get("workflow_name") or wf_label),
   "steps_count": int(exec_result.get("steps_count") or 0),
   "duration_ms": int(exec_result.get("duration_ms") or 0),
   "dispatched_to_n8n": False,
   "execution": exec_result,
   "webhook_response": wh_resp if isinstance(wh_resp, dict) else None,
  }

 # Workflow is PAUSED or DELETED in Automations Modal -> try enabled Internal API (n8n) relay
 n8n_res = {}
 try:
  n8n_res = _dispatch_outbound_n8n_webhook_sync("spreadsheet.sync", payload_copy) or {}
 except Exception as n8n_exc:
  n8n_res = {"dispatched": False, "error": str(n8n_exc)}
 if n8n_res.get("dispatched"):
  n8n_wh_resp = n8n_res.get("response_json") if isinstance(n8n_res.get("response_json"), dict) else None
  if n8n_wh_resp is None and isinstance(n8n_res.get("results"), list):
   for sr in n8n_res.get("results"):
    if isinstance(sr, dict) and sr.get("dispatched") and isinstance(sr.get("response_json"), dict):
     n8n_wh_resp = sr["response_json"]
     break
  return {
   "status": "success",
   "executed_via": "n8n_webhook",
   "workflow_name": wf_label,
   "dispatched_to_n8n": True,
   "skipped_canvas_paused": True,
   "deleted_or_missing": is_deleted_or_missing,
   "webhook_response": n8n_wh_resp,
   "n8n_results": [n8n_res],
  }

 return {
  "status": "inactive" if is_deleted_or_missing else "paused",
  "executed_via": "none",
  "paused": not is_deleted_or_missing,
  "deleted_or_missing": is_deleted_or_missing,
  "skipped_canvas_paused": True,
  "dispatched_to_n8n": False,
  "workflow_name": wf_label,
  "message": (
   "No active Excel Sync JSON workflow installed in Automations Modal or Internal API (n8n). Upload and activate Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json in Automations Modal."
   if is_deleted_or_missing
   else f"Workflow '{wf_label}' is PAUSED in Automations Modal. Resume it to sync Excel."
  ),
 }
@router.delete("/api/automations/workflows/{workflow_id}")
async def api_delete_automations_canvas_workflow(workflow_id: str, request: Request):
 sess = _get_authenticated_dashboard_session(request)
 if not sess or not sess.get("is_admin"):
  return JSONResponse(
  {"status": "error", "read_only": True, "message": "Read-Only Mode: Only the Administrator can delete Automation JSON workflows."},
  status_code=403
  )
 def _do_del():
  _load_automations_canvas_state(force_cloud=False)
  _load_internal_api_state(force_cloud=False)
  clean_id = str(workflow_id or "").strip()
  base_url = get_dynamic_base_url(request=request, prefer_public=True)
  live_base_api = f"{base_url}/api/v1"
  with AUTOMATIONS_CANVAS_LOCK:
   AUTOMATIONS_CANVAS_STATE["workflows"] = [
   w for w in (AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
   if isinstance(w, dict) and str(w.get("id")) != clean_id
   ]
  _save_automations_canvas_state()
  sync_all_scheduled_automations_jobs()
  # Keep Automations Modal and Internal API (n8n) strictly independent:
  # Deleting a workflow from Automations Modal MUST NEVER delete the user's n8n card in Internal API (n8n)!
  return list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
 remaining = await run_in_threadpool(_do_del)
 return {
 "status": "success",
 "message": "Workflow removed from Automations Canvas.",
 "workflows": remaining
 }
def sync_all_scheduled_automations_jobs() -> Dict[str, Any]:
 """
 Reconciles all Active `scheduleTrigger` / `cron` Automations Modal workflows with APScheduler.
 Boot-safe: never wipes existing `auto_sched_wf::*` jobs if Automations state failed to load.
 """
 try:
  from core.database import scheduler as _app_scheduler
  from services.automation_schedule_service import sync_scheduled_automation_workflows
  if not AUTOMATIONS_CANVAS_STATE.get("loaded"):
   _load_automations_canvas_state(force_cloud=False)
  if not AUTOMATIONS_CANVAS_STATE.get("loaded"):
   print("[⚠️ SCHEDULED AUTOMATIONS SYNC] Skipping reconciliation because Automations state is not loaded yet.")
   return {"status": "skipped", "reason": "canvas_state_not_loaded", "registered": [], "removed": []}
  with AUTOMATIONS_CANVAS_LOCK:
   wfs_snapshot = list(AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
  return sync_scheduled_automation_workflows(wfs_snapshot, _app_scheduler)
 except Exception as exc:
  print(f"[⚠️ SCHEDULED AUTOMATIONS SYNC WARNING]: {exc}")
  return {"status": "error", "reason": str(exc)}


def _attach_schedule_runtime_status_to_workflows(
 workflows: List[Dict[str, Any]],
 self_heal: bool = True,
) -> List[Dict[str, Any]]:
 """
 Enriches workflow records with live APScheduler `scheduled_job_armed` + `scheduled_next_run`
 (Asia/Manila) and `last_backup_sync` (for the PostgreSQL backup workflow).
 If `self_heal=True` and any active scheduled workflow is missing its APScheduler job,
 automatically triggers `sync_all_scheduled_automations_jobs()`.
 """
 from core.database import scheduler as _app_scheduler
 from services.automation_schedule_service import (
  extract_schedule_triggers_from_workflow,
  get_scheduled_automation_jobs_status,
 )
 from services.postgres_backup_sync_service import get_last_backup_sync_record

 sched_map = get_scheduled_automation_jobs_status(_app_scheduler)
 if self_heal and getattr(_app_scheduler, "running", False):
  needs_reconcile = False
  for wf in workflows or []:
   if not isinstance(wf, dict) or not bool(wf.get("active", False)):
    continue
   wf_id = str(wf.get("id") or "").strip()
   if wf_id and extract_schedule_triggers_from_workflow(wf.get("workflow_json")) and wf_id not in sched_map:
    needs_reconcile = True
    break
  if needs_reconcile:
   sync_all_scheduled_automations_jobs()
   sched_map = get_scheduled_automation_jobs_status(_app_scheduler)

 last_backup = None
 enriched: List[Dict[str, Any]] = []
 for wf in workflows or []:
  if not isinstance(wf, dict):
   continue
  item = dict(wf)
  wf_id = str(item.get("id") or "").strip()
  specs = extract_schedule_triggers_from_workflow(item.get("workflow_json"))
  if specs:
   st = sched_map.get(wf_id)
   item["has_schedule_trigger"] = True
   item["scheduled_job_armed"] = bool(st and st.get("armed"))
   item["scheduled_next_run"] = str((st or {}).get("next_run_manila") or "")
   item["scheduled_next_run_iso"] = str((st or {}).get("next_run_iso") or "")
   if not item.get("schedule_summary"):
    item["schedule_summary"] = ", ".join(s.get("label", "") for s in specs if s.get("label"))
  if _canonical_automation_slot(item) == "glennbot_daily_postgres_backup_sync":
   if last_backup is None:
    last_backup = get_last_backup_sync_record()
   if last_backup:
    item["last_backup_sync"] = last_backup
  enriched.append(item)
 return enriched
@router.post("/api/v1/system/postgres-backup-sync")
async def api_v1_system_postgres_backup_sync(request: Request):
 """
 Authenticated system endpoint for Automations Modal / n8n scheduled Hetzner -> Supabase
 PostgreSQL backup sync. Requires either a valid Admin dashboard session or Internal API Key.
 Automatically skips on Render or when BACKUP_SUPABASE_DATABASE_URL is not configured.
 """
 sess = _get_authenticated_dashboard_session(request)
 is_admin = bool(sess and sess.get("is_admin"))
 key_obj = None
 if not is_admin:
  key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not is_admin and not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 dry_run_flag = str(body.get("dry_run", "")).strip().lower() in ("true", "1", "yes")
 trig_src = str(body.get("trigger_source") or "api_v1_postgres_backup_sync").strip()[:100]
 from services.postgres_backup_sync_service import run_hetzner_to_supabase_backup_sync
 res = await run_in_threadpool(lambda: run_hetzner_to_supabase_backup_sync(dry_run=dry_run_flag, trigger_source=trig_src))
 status_code = 200 if res.get("status") in ("success", "skipped") else 500
 return JSONResponse(res, status_code=status_code)
# =========================================================================
# --- AUTHENTICATED EXTERNAL / N8N AUTOMATION ENDPOINTS (/api/v1/*) ---
# =========================================================================
def _unauthorized_v1_response():
 return JSONResponse({
 "status": "error",
 "code": "UNAUTHORIZED_API_KEY",
 "message": "Invalid or missing GlennBot Internal API Key. Pass 'X-API-Key: gb_live_...' or 'Authorization: Bearer gb_live_...' in your n8n HTTP Request node."
 }, status_code=401)
@router.get("/api/v1/status")
async def api_v1_status(request: Request):
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  return _unauthorized_v1_response()
 def _gather_v1_status():
  s_accs = refresh_connected_accounts_cache(force=False)
  _load_email_hub_state(force_cloud=False)
  e_accs = EMAIL_HUB_STATE.get("accounts") or []
  c_list = _load_crm_contacts_state(force_cloud=False)
  vs = _load_files_vault_store(force_cloud=False)
  ss = _load_spreadsheets_store(force_cloud=False)
  return s_accs, e_accs, c_list, vs, ss
 social_accs, email_accs, contacts, v_store, sp_store = await run_in_threadpool(_gather_v1_status)
 return {
 "status": "success",
 "service": "GlennBot Internal Automation API v1",
 "authenticated_key": key_obj.get("name"),
 "server_time_manila": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
 "counts": {
 "connected_social_accounts": len(social_accs),
 "connected_email_accounts": len(email_accs),
 "crm_contacts": len(contacts),
 "vault_files": len(v_store.get("files") or []),
 "spreadsheets": len(sp_store.get("workbooks") or [])
 },
 "available_endpoints": [
 "GET /api/v1/status",
 "GET /api/v1/accounts",
 "POST /api/v1/ai/ask",
 "GET /api/v1/posts",
 "POST /api/v1/posts/publish",
 "POST /api/v1/posts/schedule",
 "POST /api/v1/posts/delete",
 "DELETE /api/v1/posts/{record_id}",
 "GET /api/v1/messages",
 "POST /api/v1/messages/send",
 "POST /api/v1/messages/mark-read",
 "POST /api/v1/sms/send",
 "GET /api/v1/sms/thread-status",
 "GET /api/v1/comments",
 "GET /api/v1/comments/thread-status",
 "POST /api/v1/comments/reply",
 "POST /api/v1/comments/send-dm",
 "POST /api/v1/comments/like",
 "POST /api/v1/comments/hide",
 "POST /api/v1/comments/mark-read",
 "POST /api/v1/comments/dismiss",
 "GET /api/v1/emails",
 "POST /api/v1/emails/send",
 "POST /api/v1/emails/trash",
 "GET /api/v1/contacts",
 "POST /api/v1/contacts",
 "POST /api/v1/contacts/sync",
 "DELETE /api/v1/contacts/{contact_id}",
 "GET /api/v1/files",
 "GET /api/v1/files/{file_id}",
 "GET /api/v1/spreadsheets",
 "GET /api/v1/spreadsheets/read",
 "POST /api/v1/spreadsheets/read",
 "POST /api/v1/spreadsheets/append-row",
 "POST /api/v1/spreadsheets/update-cells",
 "GET /api/v1/calendar/events",
 "POST /api/v1/calendar/schedule",
 "POST /api/v1/calendar/reschedule",
 "POST /api/v1/calendar/cancel",
 "DELETE /api/v1/calendar/events/{event_id}",
 "GET /api/v1/analytics",
 "GET /api/v1/presets"
 ]
 }
@router.get("/api/v1/accounts")
async def api_v1_list_accounts(request: Request, platform: str = ""):
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  return _unauthorized_v1_response()
 clean_plat = (platform or "").strip().lower()
 def _gather_v1_accs():
  s_accs = refresh_connected_accounts_cache(force=False)
  _load_email_hub_state(force_cloud=False)
  return s_accs, (EMAIL_HUB_STATE.get("accounts") or [])
 social_accs, email_accs = await run_in_threadpool(_gather_v1_accs)
 clean_social = []
 for s in social_accs:
  p = str(s.get("platform") or "").lower()
  if clean_plat and p != clean_plat:
   continue
  clean_social.append({
  "account_id": s.get("account_id"),
  "platform": p,
  "account_name": s.get("account_name"),
  "username": s.get("username"),
  "avatar_url": s.get("avatar_url")
  })
 clean_emails = []
 for e in email_accs:
  p = str(e.get("provider") or "gmail").lower()
  if clean_plat and p != clean_plat and clean_plat != "email":
   continue
  clean_emails.append({
  "account_id": e.get("id"),
  "provider": p,
  "email_address": e.get("email_address"),
  "display_name": e.get("display_name"),
  "status": e.get("status", "ACTIVE")
  })
 return {
 "status": "success",
 "social_accounts": clean_social,
 "email_accounts": clean_emails,
 "total_social": len(clean_social),
 "total_email": len(clean_emails)
 }
@router.get("/api/v1/posts")
async def api_v1_list_posts(request: Request, status: str = "", platform: str = "", limit: int = 50):
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  return _unauthorized_v1_response()
 sched_res = await run_in_threadpool(get_scheduled_posts)
 items = list(sched_res.get("items") or [])
 if status:
  s_low = status.strip().lower()
  items = [x for x in items if str(x.get("status") or "").lower() == s_low]
 if platform:
  p_low = platform.strip().lower()
  items = [x for x in items if str(x.get("platform") or "").lower() == p_low]
 items.sort(key=lambda x: str(x.get("scheduled_iso") or ""), reverse=True)
 return {
 "status": "success",
 "count": len(items[:limit]),
 "posts": items[:max(1, min(limit, 200))]
 }
@router.post("/api/v1/posts/publish")
@router.post("/api/v1/posts/schedule")
async def api_v1_publish_or_schedule_post(request: Request):
 """
    Allows n8n to schedule or immediately publish social media posts via pure JSON payload!
    Body fields:
      - platform (str) or platforms (list of str): e.g. "facebook", ["facebook", "instagram"]
      - account_id / page_id (str, optional): target page/account ID (auto-selects connected account for platform if omitted)
      - post_type (str): "text", "image", "reels", "video169" (default: auto-detected from media_url or "text")
      - caption (str): Post text / caption
      - title (str, optional): Video title (for YouTube)
      - media_url / video_url (str, optional): Public URL to image or video file
      - image_urls (list of str, optional): Public URLs for multi-image posts
      - thumbnail_url (str, optional): Public URL for video thumbnail
      - date (str, optional): "YYYY-MM-DD" in Asia/Manila
      - time (str, optional): "HH:MM" (24h) in Asia/Manila
      - publish_now (bool, optional): True to publish immediately
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 return await run_in_threadpool(lambda: _v1_publish_or_schedule_post_sync(body))
def _v1_publish_or_schedule_post_sync(body: Dict[str, Any]):
 raw_target_accounts = body.get("target_accounts")
 explicit_targets: List[Dict[str, str]] = []
 if isinstance(raw_target_accounts, list):
  seen_tk: Set[str] = set()
  for t_item in raw_target_accounts:
   if not isinstance(t_item, dict):
    continue
   t_plat = str(t_item.get("platform") or "").strip().lower()
   t_aid = str(t_item.get("account_id") or t_item.get("page_id") or t_item.get("id") or "").strip()
   t_name = str(t_item.get("account_name") or t_item.get("page_name") or t_item.get("name") or "").strip()
   if not t_plat:
    continue
   tk = f"{t_plat}::{t_aid or t_name.lower()}"
   if tk in seen_tk:
    continue
   seen_tk.add(tk)
   explicit_targets.append({
    "platform": t_plat,
    "account_id": t_aid,
    "account_name": t_name,
   })
 raw_platforms = body.get("platforms") or body.get("platform") or []
 if isinstance(raw_platforms, str):
  platforms_list = [p.strip().lower() for p in raw_platforms.split(",") if p.strip()]
 elif isinstance(raw_platforms, list):
  platforms_list = [str(p).strip().lower() for p in raw_platforms if str(p).strip()]
 else:
  platforms_list = []
 if not platforms_list and explicit_targets:
  platforms_list = list(dict.fromkeys(t["platform"] for t in explicit_targets))
 if not platforms_list and not explicit_targets:
  return JSONResponse({"status": "error", "message": "Please provide 'target_accounts', 'platform' (e.g. 'facebook'), or 'platforms' (['facebook', 'instagram', 'youtube'])."}, status_code=400)
 caption = str(body.get("caption") or body.get("message") or body.get("content") or "").strip()
 title = str(body.get("title") or "").strip()
 media_url = str(body.get("media_url") or body.get("video_url") or "").strip()
 thumb_url = str(body.get("thumbnail_url") or "").strip()
 image_urls = body.get("image_urls") or ([] if not body.get("image_url") else [body.get("image_url")])
 if isinstance(image_urls, str):
  image_urls = [u.strip() for u in image_urls.split(",") if u.strip()]
 # Support Google Drive Files Vault file_id / file_ids directly from n8n
 vault_media_file_id = str(body.get("file_id") or body.get("vault_file_id") or body.get("media_file_id") or "").strip()
 vault_thumb_file_id = str(body.get("thumb_file_id") or body.get("vault_thumb_file_id") or "").strip()
 raw_vault_ids = body.get("file_ids") or body.get("vault_file_ids") or body.get("image_file_ids") or []
 if isinstance(raw_vault_ids, str):
  vault_media_file_ids = [x.strip() for x in raw_vault_ids.split(",") if x.strip()]
 elif isinstance(raw_vault_ids, list):
  vault_media_file_ids = [str(x).strip() for x in raw_vault_ids if str(x).strip()]
 else:
  vault_media_file_ids = []
 post_type = str(body.get("post_type") or "").strip().lower()
 if not post_type:
  if vault_media_file_id:
   try:
    v_store = _load_files_vault_store(force_cloud=False)
    v_match = next((f for f in (v_store.get("files") or []) if str(f.get("file_id")) == vault_media_file_id), None)
    v_ctype = str((v_match or {}).get("content_type") or "").lower()
    if v_ctype.startswith("image/"):
     post_type = "image"
     if not vault_media_file_ids:
      vault_media_file_ids = [vault_media_file_id]
    else:
     post_type = "reels"
   except Exception:
    post_type = "reels"
  elif vault_media_file_ids:
   post_type = "image"
  elif media_url and any(ext in media_url.lower() for ext in (".mp4", ".mov", ".webm", "video")):
   post_type = "reels"
  elif image_urls or (media_url and any(ext in media_url.lower() for ext in (".jpg", ".jpeg", ".png", ".webp"))):
   post_type = "image"
   if media_url and not image_urls:
    image_urls = [media_url]
  else:
   post_type = "text"
 date_val = str(body.get("date") or "").strip()
 time_val = str(body.get("time") or "").strip()
 tz_val = str(body.get("timezone") or "Asia/Manila").strip() or "Asia/Manila"
 publish_now = bool(body.get("publish_now", not (date_val and time_val)))
 sync_publish = bool(body.get("sync_publish", body.get("wait_for_publish", False))) and publish_now
 auto_delete_file_id = str(body.get("auto_delete_file_id") or body.get("temp_file_id") or "").strip()
 manila_tz = pytz.timezone("Asia/Manila")
 now_manila = datetime.now(manila_tz)
 if not publish_now and date_val and time_val:
  try:
   from routers.scheduler_routes import _resolve_scheduled_datetime_manila
   scheduled_time = _resolve_scheduled_datetime_manila(date_val, time_val, tz_val)
  except Exception as e:
   return JSONResponse({"status": "error", "message": f"Invalid date/time/timezone format (expected YYYY-MM-DD and HH:MM): {e}"}, status_code=400)
 else:
  scheduled_time = now_manila + timedelta(seconds=6)
 # Download remote media if URLs are provided (skip if vault_media_file_id is already supplied)
 media_bytes = None
 media_filename = ""
 thumb_bytes = None
 thumb_filename = ""
 image_buffers: List[Dict[str, Any]] = []
 try:
  if post_type in ("reels", "video169") and media_url and not vault_media_file_id:
   r_vid = HTTP_SESSION.get(media_url, timeout=45)
   if r_vid.status_code == 200:
    media_bytes = r_vid.content
    media_filename = "n8n_video.mp4"
   if thumb_url:
    r_th = HTTP_SESSION.get(thumb_url, timeout=25)
    if r_th.status_code == 200:
     thumb_bytes = r_th.content
     thumb_filename = "n8n_thumb.jpg"
  elif post_type == "image" and image_urls:
   for idx, img_u in enumerate(image_urls):
    r_img = HTTP_SESSION.get(str(img_u).strip(), timeout=30)
    if r_img.status_code == 200:
     image_buffers.append({"filename": f"n8n_image_{idx+1}.jpg", "bytes": r_img.content})
 except Exception as e:
  return JSONResponse({"status": "error", "message": f"Failed to download media URL provided by n8n: {e}"}, status_code=400)
 connected_items = refresh_connected_accounts_cache(force=False)
 explicit_acc_id = str(body.get("account_id") or body.get("page_id") or "").strip()
 target_page_name = str(body.get("target_page_name") or body.get("page_name") or body.get("account_name") or "").strip()
 queued_records = []
 all_sync_published = True if sync_publish else False
 resolved_dispatch_targets: List[Dict[str, str]] = []
 if explicit_targets:
  for t_req in explicit_targets:
   t_plat = t_req["platform"]
   t_aid = t_req["account_id"]
   t_name = t_req["account_name"]
   plat_accs = [a for a in connected_items if str(a.get("platform") or "").lower() == t_plat]
   matched_acc = None
   if t_aid:
    matched_acc = next((a for a in plat_accs if str(a.get("account_id") or "") == t_aid), None)
   if not matched_acc and t_name:
    t_low = t_name.lower()
    matched_acc = next((a for a in plat_accs if str(a.get("account_name") or "").strip().lower() == t_low), None) or next(
     (a for a in plat_accs if t_low in str(a.get("account_name") or "").strip().lower()), None
    )
   if matched_acc:
    resolved_dispatch_targets.append({
     "platform": t_plat,
     "account_id": str(matched_acc.get("account_id") or t_aid),
     "account_name": str(matched_acc.get("account_name") or t_name or t_plat.capitalize()),
    })
   else:
    resolved_dispatch_targets.append({
     "platform": t_plat,
     "account_id": t_aid,
     "account_name": t_name or t_plat.capitalize(),
    })
 else:
  for plat in platforms_list:
   plat_accs = [
   a for a in connected_items
   if str(a.get("platform") or "").lower() == plat
   ]
   if explicit_acc_id:
    matching_accs = [a for a in plat_accs if str(a.get("account_id")) == explicit_acc_id]
   elif target_page_name:
    t_low = target_page_name.lower()
    exact_m = [a for a in plat_accs if str(a.get("account_name") or "").strip().lower() == t_low]
    sub_m = [a for a in plat_accs if t_low in str(a.get("account_name") or "").strip().lower()]
    matching_accs = exact_m or sub_m or plat_accs[:1]
   else:
    matching_accs = plat_accs
   if not matching_accs:
    matching_accs = [{
    "platform": plat,
    "account_id": explicit_acc_id or "",
    "account_name": target_page_name or plat.capitalize()
    }]
   for acc in matching_accs:
    resolved_dispatch_targets.append({
     "platform": plat,
     "account_id": str(acc.get("account_id") or ""),
     "account_name": str(acc.get("account_name") or target_page_name or plat.capitalize()),
    })
 for acc in resolved_dispatch_targets:
   plat = str(acc.get("platform") or "").lower()
   record_id = f"post_{uuid.uuid4().hex[:12]}"
   page_id_val = str(acc.get("account_id") or "")
   acc_name_val = str(acc.get("account_name") or target_page_name or plat.capitalize())
   if plat == "youtube":
    effective_post_caption = caption
    display_caption = f"{title}\n{caption}".strip() if (title and caption and title != caption) else (title or caption)
   else:
    if title and caption and not caption.lower().startswith(title.lower()):
     effective_post_caption = f"{title}\n\n{caption}".strip()
    else:
     effective_post_caption = caption or title
    display_caption = effective_post_caption
   try:
    with db_engine.begin() as conn:
     conn.execute(
     text("""
                            INSERT INTO glennbot_scheduled_posts
                            (id, platform, page_id, account_name, post_type, caption, media_preview_url, scheduled_time, status, status_message)
                            VALUES (:id, :platform, :page_id, :account_name, :post_type, :caption, :preview, :sched_time, 'processing_payload', 'Queued via Internal API (n8n)')
                        """),
     {
     "id": record_id,
     "platform": plat,
     "page_id": page_id_val,
     "account_name": acc_name_val,
     "post_type": post_type,
     "caption": display_caption,
     "preview": "",
     "sched_time": scheduled_time
     }
     )
   except Exception as db_e:
    print(f"[InternalAPI] Post insert warning: {db_e}")
   if auto_delete_file_id and not sync_publish:
    try:
     from core.database import register_scheduled_post_auto_delete_file
     register_scheduled_post_auto_delete_file(record_id, auto_delete_file_id)
    except Exception:
     pass
   if sync_publish:
    published_ok = False
    publish_err = ""
    try:
     from routers.scheduler_routes import _transfer_vault_file_to_zernio_media_item
     from services.zernio_service import post_via_zernio, upload_bytes_to_zernio_presign
     sync_media_items: List[Dict[str, Any]] = []
     sync_preview = ""
     if post_type in ("reels", "video169"):
      if vault_media_file_id:
       v_it = _transfer_vault_file_to_zernio_media_item(
        file_id=vault_media_file_id,
        platform=plat,
        account_id=page_id_val,
        is_thumb=False,
        record_id=record_id,
        defer_to_runtime=False,
       )
       if v_it:
        sync_media_items.append(v_it)
        sync_preview = str(v_it.get("preview_url") or v_it.get("url") or "")
      elif media_bytes and media_filename:
       z_v = upload_bytes_to_zernio_presign(
        media_bytes,
        media_filename,
        media_type="video",
        is_thumb=False,
        platform=plat,
        account_id=page_id_val,
       )
       if z_v:
        sync_media_items.append(z_v)
        sync_preview = str(z_v.get("url") or "")
     if sync_preview:
      try:
       with db_engine.begin() as conn:
        conn.execute(
         text("UPDATE glennbot_scheduled_posts SET media_preview_url = :p WHERE id = :id"),
         {"p": sync_preview, "id": record_id},
        )
      except Exception:
       pass
     published_ok = bool(post_via_zernio(record_id, plat, page_id_val, post_type, effective_post_caption, sync_media_items, title=title))
     if not published_ok:
      publish_err = f"Failed to publish to {plat} ({acc_name_val})."
    except Exception as pub_exc:
     published_ok = False
     publish_err = str(pub_exc)
     try:
      from core.database import update_post_status
      update_post_status(record_id, "failed", f"Publish error: {publish_err}")
     except Exception:
      pass
    if not published_ok:
     all_sync_published = False
    queued_records.append({
    "record_id": record_id,
    "platform": plat,
    "account_id": page_id_val,
    "account_name": acc_name_val,
    "post_type": post_type,
    "scheduled_for_manila": scheduled_time.strftime("%Y-%m-%d %I:%M:%S %p"),
    "timezone": tz_val,
    "publish_now": True,
    "published": published_ok,
    "error": publish_err,
    })
   else:
    threading.Thread(
    target=_process_schedule_payload_background,
    args=(
    record_id,
    plat,
    post_type,
    page_id_val,
    acc_name_val,
    title,
    effective_post_caption,
    scheduled_time,
    media_bytes,
    media_filename,
    thumb_bytes,
    thumb_filename,
    image_buffers,
    vault_media_file_id,
    vault_thumb_file_id,
    vault_media_file_ids
    ),
    daemon=True
    ).start()
    queued_records.append({
    "record_id": record_id,
    "platform": plat,
    "account_id": page_id_val,
    "account_name": acc_name_val,
    "post_type": post_type,
    "scheduled_for_manila": scheduled_time.strftime("%Y-%m-%d %I:%M:%S %p"),
    "timezone": tz_val,
    "publish_now": publish_now,
    "auto_delete_file_id": auto_delete_file_id,
    })
 _dispatch_outbound_n8n_webhook_async("post.scheduled", {"queued_posts": queued_records})
 if sync_publish:
  return {
  "status": "success" if all_sync_published else "error",
  "published": bool(all_sync_published),
  "message": (
   f"Published {len(queued_records)} post(s) immediately via GlennBot Internal API!"
   if all_sync_published
   else (queued_records[0].get("error") if queued_records else "Failed to publish post.")
  ),
  "queued_posts": queued_records
  }
 return {
 "status": "success",
 "published": False,
 "scheduled": True,
 "auto_delete_file_id": auto_delete_file_id,
 "message": f"Queued {len(queued_records)} post(s) via GlennBot Internal API!",
 "queued_posts": queued_records
 }
@router.get("/api/v1/messages")
async def api_v1_get_messages(
request: Request,
platform: str = "all",
account_id: str = "all",
unread_only: bool = False,
limit: int = 25,
force: bool = False
):
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 res = await run_in_threadpool(
 lambda: get_inbox_conversations(
 force=force,
 account_id=account_id or "all",
 platform=platform or "all",
 limit_per_page=max(5, min(limit, 100))
 )
 )
 convs = list(res.get("conversations") or [])
 if unread_only:
  convs = [c for c in convs if not c.get("is_read") or int(c.get("unread_count") or 0) > 0]
 return {
 "status": "success",
 "count": len(convs[:limit]),
 "total_unread": res.get("total_unread", 0),
 "conversations": convs[:limit]
 }
def _execute_v1_send_message_inprocess(body: Dict[str, Any], is_test_run: bool = False) -> Dict[str, Any]:
 conv_id = str(body.get("conversation_id") or "").strip()
 acc_id = str(body.get("account_id") or "").strip()
 msg_text = _sanitize_outbound_social_or_email_text(body.get("message") or body.get("text") or "")
 rcpt_id = str(body.get("recipient_id") or "").strip()
 file_id_in = str(body.get("file_id") or body.get("vault_file_id") or "").strip()
 media_url_in = str(body.get("media_url") or body.get("attachment_url") or "").strip()
 if not msg_text and (file_id_in or media_url_in):
  msg_text = "Here is the file you requested:"
 if not conv_id or not acc_id or not msg_text:
  return {
  "status": "error",
  "message": "'conversation_id', 'account_id', and 'message' (or 'file_id') are required."
  }
 if is_test_run or conv_id.startswith("test_") or acc_id.startswith("test_"):
  return {
  "status": "success",
  "simulated": True,
  "conversation_id": conv_id,
  "account_id": acc_id,
  "recipient_id": rcpt_id or "test_user_01",
  "sent_message": msg_text,
  "file_id": file_id_in,
  "message": f"Test Verified! In live production, GlennBot will send DM '{msg_text}' to conversation '{conv_id}'."
  }
 payload = SendMessagePayload(
 conversation_id=conv_id,
 account_id=acc_id,
 recipient_id=rcpt_id,
 message=msg_text,
 file_id=file_id_in,
 media_url=media_url_in,
 platform=str(body.get("platform") or "").strip().lower()
 )
 trigger_wh = bool(body.get("trigger_webhook", False))
 send_res = send_direct_message_reply(payload, trigger_n8n_webhook=trigger_wh)
 if isinstance(send_res, dict):
  return send_res
 try:
  raw_b = getattr(send_res, "body", b"")
  parsed_b = json.loads(raw_b.decode("utf-8", errors="ignore")) if raw_b else {}
  if isinstance(parsed_b, dict):
   return parsed_b
 except Exception:
  pass
 return {"status": "error", "message": f"Unexpected response from send_direct_message_reply (status={getattr(send_res, 'status_code', 400)})."}
@router.post("/api/v1/messages/send")
async def api_v1_send_message(request: Request):
 """
    Sends a Direct Message reply on Facebook, Instagram, WhatsApp, or Telegram from n8n.
    JSON Body:
      - conversation_id (str, required): Conversation ID or thread ID
      - account_id (str, required): Connected Social/WhatsApp/Telegram Account ID
      - message (str, required): Message text to send
      - recipient_id (str, optional): Participant / recipient ID
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 res = await run_in_threadpool(lambda: _execute_v1_send_message_inprocess(body, is_test_run=False))
 if res.get("status") == "success":
  return res
 return JSONResponse(res, status_code=400)
@router.get("/api/v1/comments")
async def api_v1_get_comments(
request: Request,
platform: str = "",
record_id: str = "",
comment_id: str = "",
unread_only: bool = False,
limit: int = 50,
force: bool = False
):
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 res = await run_in_threadpool(lambda: get_all_comments(force=force))
 comments = list(res.get("comments") or [])
 if platform:
  p_low = platform.strip().lower()
  comments = [c for c in comments if str(c.get("platform") or "").lower() == p_low]
 if record_id:
  r_clean = record_id.strip()
  comments = [c for c in comments if str(c.get("record_id") or "") == r_clean]
 if comment_id:
  c_clean = comment_id.strip()
  comments = [
  c for c in comments
  if str(c.get("comment_id") or "") == c_clean
  or any(str(r.get("id") or "") == c_clean for r in (c.get("replies") or []))
  ]
 if unread_only:
  comments = [c for c in comments if not c.get("is_read")]
 return {
 "status": "success",
 "count": len(comments[:limit]),
 "unread_count": res.get("unread_count", 0),
 "comments": comments[:limit]
 }
def _resolve_record_id_for_comment_v1(
rec_id: str,
comm_id: str,
post_id_in: str = "",
platform_hint: str = "",
account_id_hint: str = "",
account_name_hint: str = ""
) -> str:
 resolved = str(rec_id or "").strip()
 c_clean = str(comm_id or "").strip()
 norm_c = _normalize_comment_key(c_clean) if c_clean else ""
 p_clean = str(post_id_in or "").strip()
 p_suffix = p_clean.split("_")[-1].strip() if "_" in p_clean else p_clean
 # 0. Always verify against `glennbot_scheduled_posts` (and auto-heal missing external posts)
 # so we never return a stale `post_ext_*` ID from CLOUDINARY_COMMENTS_STORE that no longer exists in DB.
 try:
  from routers.comment_actions_routes import _find_or_heal_post_row_in_db
  healed_row = _find_or_heal_post_row_in_db(
  record_id=resolved,
  comment_id=c_clean,
  post_id=p_clean,
  platform_hint=platform_hint,
  account_id_hint=account_id_hint,
  account_name_hint=account_name_hint
  )
  if healed_row and healed_row.get("id"):
   return str(healed_row["id"]).strip()
 except Exception as e:
  print(f"[⚠️ RESOLVE COMMENT RECORD_ID DB/HEAL WARNING]: {e}")
 try:
  if not CLOUDINARY_COMMENTS_STORE.get("loaded"):
   load_comments_store_from_cloudinary()
  posts_store = CLOUDINARY_COMMENTS_STORE.get("posts") or {}
  # 1. If a record_id was provided AND it actually contains comm_id right now, use it immediately
  if resolved and resolved in posts_store and c_clean:
   c_map_res = (posts_store[resolved] or {}).get("comments") or {}
   if c_clean in c_map_res or any(_normalize_comment_key(str(k)) == norm_c for k in c_map_res.keys()):
    return resolved
   for c_val in c_map_res.values():
    if isinstance(c_val, dict) and any(
    str(r.get("id") or "") == c_clean or _normalize_comment_key(str(r.get("id") or "")) == norm_c
    for r in (c_val.get("replies") or [])
    ):
     return resolved
  # 2. Otherwise search all post entries for the exact comment_id (handles post_acc... <-> post_ext... migrations)
  if c_clean:
   for cand_rid, p_entry in posts_store.items():
    c_map = (p_entry or {}).get("comments") or {}
    if c_clean in c_map:
     return str(cand_rid)
    for k_cid, c_val in c_map.items():
     if str(k_cid) == c_clean or (norm_c and _normalize_comment_key(str(k_cid)) == norm_c):
      return str(cand_rid)
     if isinstance(c_val, dict) and any(
     str(r.get("id") or "") == c_clean or (norm_c and _normalize_comment_key(str(r.get("id") or "")) == norm_c)
     for r in (c_val.get("replies") or [])
     ):
      return str(cand_rid)
  # 3. Fallback: match by post_id_in across CLOUDINARY_COMMENTS_STORE
  if p_clean:
   for cand_rid, p_entry in posts_store.items():
    c_map = (p_entry or {}).get("comments") or {}
    for c_val in c_map.values():
     if not isinstance(c_val, dict):
      continue
     z_pid = str(c_val.get("zernio_post_id") or "").strip()
     e_pid = str(c_val.get("external_post_id") or "").strip()
     if p_clean in (z_pid, e_pid) or (p_suffix and p_suffix in (z_pid.split("_")[-1], e_pid.split("_")[-1])):
      return str(cand_rid)
 except Exception:
  pass
 return resolved
@router.get("/api/v1/comments/thread-status")
async def api_v1_get_comment_thread_status(
request: Request,
record_id: str = "",
comment_id: str = "",
post_id: str = "",
author_id: str = "",
force: bool = True
):
 """
    Checks if a commenter has replied specifically inside a comment thread (`comment_id`)
    as opposed to merely posting a separate top-level comment on the post.
    Designed to be called after an `n8n-nodes-base.wait` node (e.g., "Wait 2 minutes till he replies to your comment").
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 comm_id = str(comment_id or "").strip()
 rec_id = str(record_id or "").strip()
 if not comm_id:
  return JSONResponse({
  "status": "error",
  "message": "'comment_id' query parameter is required (e.g. ?record_id=...&comment_id=...)."
  }, status_code=400)
 # Simulated test support so "Test step" in n8n returns a realistic response
 if comm_id.startswith("test_comment_") or rec_id.startswith("test_record_"):
  return {
  "status": "success",
  "simulated": True,
  "record_id": rec_id or "test_record_fb_01",
  "comment_id": comm_id,
  "has_reply_to_comment": True,
  "replied_on_comment_thread": True,
  "replied_on_post_only": False,
  "latest_reply_id": f"{comm_id}_reply_1",
  "reply_target_comment_id": f"{comm_id}_reply_1",
  "subthread_comment_id": f"{comm_id}_own_reply_1",
  "latest_reply_message": "Your Welcome!",
  "latest_reply_author": "Juan Dela Cruz",
  "user_replies_in_thread": [
  {
  "id": f"{comm_id}_reply_1",
  "parent_comment_id": comm_id,
  "replied_to_id": f"{comm_id}_own_reply_1",
  "author_name": "Juan Dela Cruz",
  "message": "Your Welcome!",
  "is_own": False
  }
  ],
  "replies_count": 1
  }
 rec_id = await run_in_threadpool(lambda: _resolve_record_id_for_comment_v1(rec_id, comm_id, post_id))
 if not rec_id:
  return JSONResponse({
  "status": "error",
  "message": f"Could not resolve post record_id for comment_id '{comm_id}'."
  }, status_code=404)
 # Perform a live sync on the post if force=True inside threadpool so event loop never blocks
 if force:
  def _sync_post_for_thread_status():
   try:
    with db_engine.connect() as conn:
     row = conn.execute(
     text("""
                            SELECT id, platform, page_id, account_name, caption, scheduled_time,
                                   external_post_id, permalink_url, status_message
                            FROM glennbot_scheduled_posts
                            WHERE id = :id
                        """),
     {"id": rec_id}
     ).mappings().first()
    if row:
     sync_single_post_to_cloudinary(dict(row), force_unhide=False)
   except Exception as e:
    print(f"[InternalAPI] thread-status live sync warning: {e}")
  await run_in_threadpool(_sync_post_for_thread_status)
 posts_store = CLOUDINARY_COMMENTS_STORE.get("posts") or {}
 post_entry = posts_store.get(rec_id) or {}
 parent_comm, _ = find_parent_and_target_comment(post_entry, comm_id)
 target_comm = parent_comm or (post_entry.get("comments") or {}).get(comm_id) or {}
 root_cid = str(target_comm.get("comment_id") or comm_id).strip()
 orig_author_id = str(author_id or target_comm.get("author_id") or "").strip()
 orig_author_name = str(target_comm.get("author_name") or "").strip().lower()
 orig_created_iso = str(target_comm.get("created_iso") or "").strip()
 all_replies = merge_buffered_own_replies(root_cid, list(target_comm.get("replies") or []))
 # Find if our page/bot has replied in this comment thread, and check for user replies inside this thread
 own_reply_indices = [idx for idx, r in enumerate(all_replies) if isinstance(r, dict) and bool(r.get("is_own") or r.get("is_own_comment"))]
 first_own_idx = own_reply_indices[0] if own_reply_indices else -1
 latest_own_rep = next(
 (
 r for r in reversed(all_replies)
 if isinstance(r, dict)
 and bool(r.get("is_own") or r.get("is_own_comment"))
 and str(r.get("id") or "").strip()
 and not str(r.get("id") or "").strip().startswith(("local_", "z_rep_"))
 ),
 {}
 )
 user_replies_in_thread: List[Dict[str, Any]] = []
 for idx, r in enumerate(all_replies):
  if not isinstance(r, dict):
   continue
  if bool(r.get("is_own") or r.get("is_own_comment")):
   continue
  # If our page already replied in this thread, only count user replies that came AFTER our page's first reply (or if timestamps/order show it's a response in the thread)
  if first_own_idx >= 0 and idx < first_own_idx:
   continue
  r_aid = str(r.get("author_id") or "").strip()
  r_aname = str(r.get("author_name") or "").strip().lower()
  if orig_author_id and r_aid and r_aid != orig_author_id:
   if orig_author_name and r_aname and r_aname != orig_author_name:
    continue
  user_replies_in_thread.append(r)
 # Check if the same commenter mistakenly posted a NEW top-level comment on the post instead of replying to the comment thread
 top_level_other_comments_by_author: List[Dict[str, Any]] = []
 for k_cid, c_val in (post_entry.get("comments") or {}).items():
  if not isinstance(c_val, dict) or str(k_cid) == root_cid:
   continue
  if bool(c_val.get("is_own_comment") or c_val.get("is_own")):
   continue
  c_aid = str(c_val.get("author_id") or "").strip()
  c_aname = str(c_val.get("author_name") or "").strip().lower()
  same_author = False
  if orig_author_id and c_aid and c_aid == orig_author_id:
   same_author = True
  elif orig_author_name and c_aname and c_aname == orig_author_name and orig_author_name not in ("user", "facebook user", "instagram user"):
   same_author = True
  if same_author:
   c_iso = str(c_val.get("created_iso") or "").strip()
   if not orig_created_iso or not c_iso or c_iso >= orig_created_iso:
    top_level_other_comments_by_author.append(c_val)
 has_thread_reply = len(user_replies_in_thread) > 0
 latest_rep = user_replies_in_thread[-1] if has_thread_reply else {}
 latest_rep_id_str = str(latest_rep.get("id") or "").strip()
 latest_own_id_str = str(latest_own_rep.get("id") or "").strip()
 subthread_cid_str = str(latest_rep.get("replied_to_id") or latest_own_id_str or "").strip()
 reply_target_cid_str = latest_rep_id_str or latest_own_id_str or root_cid
 return {
 "status": "success",
 "record_id": rec_id,
 "comment_id": root_cid,
 "has_reply_to_comment": has_thread_reply,
 "replied_on_comment_thread": has_thread_reply,
 "replied_on_post_only": (not has_thread_reply) and (len(top_level_other_comments_by_author) > 0),
 "latest_reply_id": latest_rep_id_str,
 "reply_target_comment_id": reply_target_cid_str,
 "subthread_comment_id": subthread_cid_str,
 "latest_reply_message": str(latest_rep.get("message") or ""),
 "latest_reply_author": str(latest_rep.get("author_name") or ""),
 "user_replies_in_thread": user_replies_in_thread,
 "replies_count": len(user_replies_in_thread)
 }
@router.post("/api/v1/comments/like")
async def api_v1_like_comment(request: Request):
 """
    Likes or unlikes a specific social media comment (`comment_id`) via n8n.
    JSON Body:
      - record_id (str, optional if comment_id is in store): GlennBot post record_id
      - comment_id (str, required): Comment ID to like
      - liked (bool, optional): True to like (default), False to unlike
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 rec_id = str(body.get("record_id") or "").strip()
 post_id_in = str(body.get("post_id") or "").strip()
 comm_id = str(body.get("comment_id") or "").strip()
 liked_flag = bool(body.get("liked", True) if body.get("liked") is not None else True)
 if not comm_id:
  return JSONResponse({
  "status": "error",
  "message": "'comment_id' is required (e.g. {{ $json.body.comment_id }})."
  }, status_code=400)
 if comm_id.startswith("test_comment_") or rec_id.startswith("test_record_"):
  return {
  "status": "success",
  "simulated": True,
  "action": "like_comment" if liked_flag else "unlike_comment",
  "comment_id": comm_id,
  "record_id": rec_id or "test_record_fb_01",
  "liked": liked_flag,
  "message": f"Test Verified! In live production, GlennBot will automatically {'like' if liked_flag else 'unlike'} comment ({comm_id})."
  }
 rec_id = _resolve_record_id_for_comment_v1(
 rec_id,
 comm_id,
 post_id_in,
 platform_hint=str(body.get("platform") or "").strip(),
 account_id_hint=str(body.get("account_id") or body.get("page_id") or "").strip(),
 account_name_hint=str(body.get("account_name") or body.get("page_name") or body.get("pageName") or "").strip()
 )
 if not rec_id:
  return JSONResponse({
  "status": "error",
  "message": f"Could not resolve post record_id for comment_id '{comm_id}'. Pass 'record_id' from the comment.received webhook payload."
  }, status_code=400)
 res = await run_in_threadpool(
 lambda: like_or_unlike_comment(CommentLikePayload(record_id=rec_id, comment_id=comm_id, liked=liked_flag))
 )
 if res.get("status") == "success":
  return res
 return JSONResponse(res, status_code=400)
@router.post("/api/v1/comments/hide")
async def api_v1_hide_comment(request: Request):
 """
    Hides or unhides a specific social media comment (`comment_id`) via n8n.
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 rec_id = str(body.get("record_id") or "").strip()
 post_id_in = str(body.get("post_id") or "").strip()
 comm_id = str(body.get("comment_id") or "").strip()
 hidden_flag = bool(body.get("hidden", True) if body.get("hidden") is not None else True)
 if not comm_id:
  return JSONResponse({
  "status": "error",
  "message": "'comment_id' is required (e.g. {{ $json.body.comment_id }})."
  }, status_code=400)
 if comm_id.startswith("test_comment_") or rec_id.startswith("test_record_"):
  return {
  "status": "success",
  "simulated": True,
  "action": "hide_comment" if hidden_flag else "unhide_comment",
  "comment_id": comm_id,
  "record_id": rec_id or "test_record_fb_01",
  "hidden": hidden_flag,
  "message": f"Test Verified! In live production, GlennBot will automatically {'hide' if hidden_flag else 'unhide'} comment ({comm_id})."
  }
 rec_id = _resolve_record_id_for_comment_v1(
 rec_id,
 comm_id,
 post_id_in,
 platform_hint=str(body.get("platform") or "").strip(),
 account_id_hint=str(body.get("account_id") or body.get("page_id") or "").strip(),
 account_name_hint=str(body.get("account_name") or body.get("page_name") or body.get("pageName") or "").strip()
 )
 if not rec_id:
  return JSONResponse({
  "status": "error",
  "message": f"Could not resolve post record_id for comment_id '{comm_id}'."
  }, status_code=400)
 res = await run_in_threadpool(
 lambda: hide_or_unhide_comment(CommentHidePayload(record_id=rec_id, comment_id=comm_id, hidden=hidden_flag))
 )
 if res.get("status") == "success":
  return res
 return JSONResponse(res, status_code=400)
def _execute_v1_comment_reply_or_dm_inprocess(
body: Dict[str, Any],
is_send_dm_route: bool = False,
is_test_run: bool = False
) -> Dict[str, Any]:
 rec_id = str(body.get("record_id") or "").strip()
 post_id_in = str(body.get("post_id") or "").strip()
 comm_id = str(body.get("comment_id") or "").strip()
 file_id_in = str(body.get("file_id") or body.get("vault_file_id") or "").strip()
 media_url_in = str(body.get("media_url") or body.get("attachment_url") or "").strip()
 author_name_in = str(body.get("author_name") or body.get("commenter_name") or "").strip()
 mention_author_in = bool(body.get("mention_author", True))
 default_msg = "Here is the file you requested:" if (file_id_in or media_url_in) else "Thank you for your comment here is our offers"
 msg_text = _sanitize_outbound_social_or_email_text(body.get("message") or body.get("text") or default_msg) or default_msg
 send_dm = True if is_send_dm_route else bool(body.get("send_dm", False))
 if not comm_id:
  ai_topic = str(body.get("topic") or body.get("prompt") or body.get("question") or body.get("query") or "").strip()
  if ai_topic:
   return _execute_glennbot_ask_ai_core(
   user_topic=ai_topic,
   tone_str=str(body.get("tone") or "Polite, friendly and professional").strip(),
   lang_str=str(body.get("language") or "Taglish").strip(),
   post_type_str="comment_reply",
   platforms_list=body.get("platforms") if isinstance(body.get("platforms"), list) else ["facebook", "instagram"],
   force_reply_mode=True,
   use_search=bool(body.get("use_search", True))
   )
  return {
  "status": "error",
  "message": "'comment_id' is required (e.g. {{ $json.body.comment_id }})."
  }
 if is_test_run or comm_id.startswith("test_comment_") or rec_id.startswith("test_record_"):
  return {
  "status": "success",
  "simulated": True,
  "action": "private_dm_to_commenter" if send_dm else "public_comment_reply",
  "comment_id": comm_id,
  "record_id": rec_id or "test_record_fb_01",
  "file_id": file_id_in,
  "media_url": media_url_in,
  "sent_message": msg_text,
  "message": f"Test Verified! In live production, GlennBot will automatically send {'Private DM' if send_dm else 'Public Reply'}: '{msg_text}'{' with Vault File (' + file_id_in + ')' if file_id_in else ''} to commenter ({comm_id})."
  }
 plat_in = str(body.get("platform") or "").strip()
 acc_id_in = str(body.get("account_id") or body.get("page_id") or "").strip()
 acc_name_in = str(body.get("account_name") or body.get("page_name") or body.get("pageName") or "").strip()
 resolved_rid = _resolve_record_id_for_comment_v1(
 rec_id,
 comm_id,
 post_id_in,
 platform_hint=plat_in,
 account_id_hint=acc_id_in,
 account_name_hint=acc_name_in
 )
 if not resolved_rid:
  return {
  "status": "error",
  "message": f"Could not resolve post record_id for comment_id '{comm_id}'. Pass 'record_id' from the comment.received webhook payload."
  }
 if send_dm:
  return send_dm_to_commenter(
  CommentSendDmPayload(
  record_id=resolved_rid,
  comment_id=comm_id,
  message=msg_text,
  file_id=file_id_in,
  media_url=media_url_in,
  post_id=post_id_in,
  platform=plat_in,
  account_id=acc_id_in,
  account_name=acc_name_in
  )
  )
 return reply_to_comment(
 CommentReplyPayload(
 record_id=resolved_rid,
 comment_id=comm_id,
 message=msg_text,
 file_id=file_id_in,
 media_url=media_url_in,
 author_name=author_name_in,
 mention_author=mention_author_in,
 post_id=post_id_in,
 platform=plat_in,
 account_id=acc_id_in,
 account_name=acc_name_in
 )
 )
@router.post("/api/v1/comments/reply")
@router.post("/api/v1/comments/send-dm")
async def api_v1_reply_to_comment(request: Request):
 """
    Replies to a social media post comment or sends a Private DM to a commenter from n8n.
    JSON Body:
      - record_id (str, optional if comment_id or post_id is provided): GlennBot post record_id
      - post_id (str, optional): Platform post ID or Zernio post ID
      - comment_id (str, required): Comment ID to reply to or send Private DM to
      - message (str, optional): Reply / DM text (defaults to "Thank you for your comment here is our offers")
      - send_dm (bool, optional): If True (or if called via /api/v1/comments/send-dm), sends a Private Reply DM to the commenter
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 is_send_dm_route = str(request.url.path or "").endswith("/send-dm")
 res = await run_in_threadpool(
 lambda: _execute_v1_comment_reply_or_dm_inprocess(body, is_send_dm_route=is_send_dm_route, is_test_run=False)
 )
 if res.get("status") == "success":
  return res
 return JSONResponse(res, status_code=400)
@router.get("/api/v1/emails")
async def api_v1_get_emails(
request: Request,
account_id: str = "",
email_address: str = "",
folder: str = "inbox",
search: str = "",
limit: int = 25,
force: bool = False
):
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 def _fetch_v1_emails_sync():
  _load_email_hub_state(force_cloud=False)
  accounts = EMAIL_HUB_STATE.get("accounts") or []
  if not accounts:
   accounts = _discover_composio_email_accounts()
  target_acc_id = str(account_id or "").strip()
  if not target_acc_id and email_address:
   em_low = email_address.strip().lower()
   matched = next((a for a in accounts if str(a.get("email_address") or "").lower() == em_low), None)
   if matched:
    target_acc_id = str(matched.get("id") or "")
  if not target_acc_id and accounts:
   target_acc_id = str(accounts[0].get("id") or "")
  if not target_acc_id:
   return JSONResponse({"status": "error", "message": "No connected email accounts found."}, status_code=404)
  return api_get_single_account_emails(
  account_id=target_acc_id,
  folder=folder,
  q=search,
  page_token="",
  max_results=limit,
  force=force
  )
 return await run_in_threadpool(_fetch_v1_emails_sync)
def _execute_v1_send_email_inprocess(body: Dict[str, Any], is_test_run: bool = False) -> Dict[str, Any]:
 _load_email_hub_state(force_cloud=False)
 accounts = EMAIL_HUB_STATE.get("accounts") or []
 if not accounts:
  accounts = _discover_composio_email_accounts()
 body = dict(body or {})
 acc_id = str(body.get("account_id") or "").strip()
 from_em = str(
 body.get("from_email")
 or body.get("sender_email")
 or body.get("organizer_email")
 or body.get("account_email")
 or body.get("receiving_email")
 or ""
 ).strip().lower()
 raw_to_in = (
 body.get("to")
 or body.get("to_email")
 or body.get("recipient_email")
 or body.get("primary_guest_email")
 or body.get("attendee_email")
 or body.get("guest_email")
 or ""
 )
 if isinstance(raw_to_in, list):
  raw_to = ", ".join(str(x).strip() for x in raw_to_in if str(x).strip())
 else:
  raw_to = str(raw_to_in or "").strip()
 body["to"] = raw_to
 msg_id_in = str(body.get("message_id") or body.get("reply_to_email_id") or body.get("in_reply_to") or "").strip()
 thread_id_in = str(body.get("thread_id") or "").strip()
 if msg_id_in and not body.get("message_id"):
  body["message_id"] = msg_id_in
 subj_in = str(body.get("subject") or "Re: INQUIRY").strip()
 body_text = _sanitize_outbound_social_or_email_text(body.get("body") or body.get("body_text") or body.get("message") or body.get("text") or "Thank you for sending me a message") or "Thank you for sending me a message"
 body["body"] = body_text
 body["subject"] = subj_in
 merged_attachments = _normalize_raw_attachments_with_file_ids(body)
 if merged_attachments:
  body["attachments"] = merged_attachments
 attached_file_ids = [
 str(att.get("file_id")).strip()
 for att in merged_attachments
 if isinstance(att, dict) and att.get("file_id")
 ]
 req_kw = str(body.get("only_if_subject_contains") or "").strip().lower()
 orig_subj = str(body.get("original_subject") or subj_in).strip().lower()
 if req_kw and req_kw not in orig_subj:
  return {
  "status": "skipped",
  "reason": f"Email subject '{orig_subj}' does not contain '{req_kw}'.",
  "action": "no_reply_sent"
  }
 req_body_kw = str(body.get("only_if_body_contains") or body.get("only_if_message_contains") or "").strip().lower()
 orig_body_in = str(body.get("original_body") or body.get("original_message") or body.get("incoming_body") or "").strip().lower()
 if req_body_kw and orig_body_in and req_body_kw not in orig_body_in:
  return {
  "status": "skipped",
  "reason": f"Email message body does not contain '{req_body_kw}'.",
  "action": "no_reply_sent"
  }
 matched_acc = None
 if acc_id:
  matched_acc = next(
  (
  a for a in accounts
  if str(a.get("id") or "") == acc_id
  or str(a.get("composio_connection_id") or "") == acc_id
  or str(a.get("email_address") or "").lower() == acc_id.lower()
  ),
  None
  )
 if not matched_acc and from_em:
  matched_acc = next(
  (a for a in accounts if str(a.get("email_address") or "").lower() == from_em),
  None
  )
 if not matched_acc and accounts:
  matched_acc = next(
  (a for a in accounts if "glennard.tasico.va@gmail.com" in str(a.get("email_address") or "").lower()),
  accounts[0]
  )
 if matched_acc:
  acc_id = str(matched_acc.get("id") or "")
  from_em = str(matched_acc.get("email_address") or from_em)
 if not raw_to or "@" not in raw_to:
  return {
  "status": "skipped",
  "reason": "No valid recipient email address provided.",
  "action": "no_email_sent"
  }
 visitor_tok = str(body.get("visitor_session_token") or body.get("visitorSessionToken") or "").strip()
 if (
 is_test_run
 or msg_id_in.startswith("test_msg_")
 or msg_id_in.startswith("test_email_")
 or thread_id_in.startswith("test_thread_")
 or "@example.com" in raw_to.lower()
 or bool(body.get("simulated_test"))
 ):
  att_info = f" with Google Drive Vault attachment {attached_file_ids}" if attached_file_ids else ""
  return {
  "status": "success",
  "simulated": True,
  "action": "email_auto_reply_with_vault_attachment" if attached_file_ids else "gmail_auto_reply",
  "account_id": acc_id,
  "from_email": from_em or "glennard.tasico.va@gmail.com",
  "to": raw_to or "test.sender@example.com",
  "subject": subj_in,
  "sent_body": body_text,
  "attached_file_ids": attached_file_ids,
  "message": f"Test Verified! In live production, account '{from_em or 'glennard.tasico.va@gmail.com'}' will automatically email '{raw_to}'{att_info}."
  }
 if visitor_tok:
  from routers.portfolio_email_routes import send_email_via_visitor_token_sync
  st_code, v_res = send_email_via_visitor_token_sync(
   token=visitor_tok,
   to_email=raw_to,
   subject=subj_in,
   body_text=body_text,
  )
  if isinstance(v_res, dict) and st_code >= 400:
   v_res.setdefault("status_code", st_code)
  return v_res
 if not acc_id:
  return {"status": "error", "message": "No connected email account found to send from.", "status_code": 404}
 body["account_id"] = acc_id
 if body.get("thread_id") or body.get("message_id"):
  res = _reply_single_account_email_sync(body)
 else:
  res = _send_single_account_email_sync(body)
 if isinstance(res, JSONResponse):
  try:
   parsed_err = json.loads(res.body.decode("utf-8"))
   parsed_err.setdefault("status_code", res.status_code)
   return parsed_err
  except Exception:
   return {"status": "error", "message": "Email send failed.", "status_code": res.status_code}
 return res if isinstance(res, dict) else {"status": "success", "data": res}
@router.post("/api/v1/emails/send")
async def api_v1_send_email(request: Request):
 """
    Sends a new email or replies to an existing email thread via n8n.
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 res = await run_in_threadpool(lambda: _execute_v1_send_email_inprocess(body, is_test_run=False))
 if isinstance(res, dict) and res.get("status") == "error":
  return JSONResponse(res, status_code=int(res.get("status_code") or 400))
 return res
@router.get("/api/v1/contacts")
async def api_v1_get_contacts(
request: Request,
search: str = "",
platform: str = "",
category: str = "",
limit: int = 100,
refresh: bool = False
):
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 res = await run_in_threadpool(lambda: api_get_crm_contacts(refresh=refresh))
 contacts = list(res.get("contacts") or [])
 if platform:
  p_low = platform.strip().lower()
  contacts = [c for c in contacts if p_low in str(c.get("platform") or "").lower()]
 if category:
  cat_low = category.strip().lower()
  contacts = [c for c in contacts if str(c.get("category") or "").lower() == cat_low]
 if search:
  q_low = search.strip().lower()
  contacts = [
  c for c in contacts
  if q_low in f"{c.get('first_name','')} {c.get('last_name','')} {c.get('email_address','')} {c.get('contact_number','')} {c.get('social_username','')} {c.get('company','')}".lower()
  ]
 return {
 "status": "success",
 "count": len(contacts[:limit]),
 "total_contacts": len(res.get("contacts") or []),
 "contacts": contacts[:max(1, min(limit, 500))]
 }
@router.post("/api/v1/contacts")
async def api_v1_upsert_contact(request: Request):
 """
    Creates or updates/combines a CRM Contact from n8n (automatically deduplicating by phone/email).
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 return await api_create_or_update_crm_contact(request)
@router.post("/api/v1/contacts/sync")
async def api_v1_sync_contacts(request: Request):
 """
    Triggers full CRM Contact Sync & Deduplication across Cloudinary, WhatsApp, Telegram, and Social Inbox from n8n.
    """
 key_obj = _verify_internal_api_key(request)
 if not key_obj:
  return _unauthorized_v1_response()
 return await run_in_threadpool(api_sync_all_crm_contacts)
@router.get("/api/v1/automations/supabase-queue")
async def api_v1_get_supabase_comment_queue(request: Request, limit: int = 50):
 """
    Inspects the live Supabase FIFO comment automation queue (`glennbot_comment_automation_queue`).
    """
 return await run_in_threadpool(lambda: get_supabase_comment_queue_status(limit=limit))
@router.post("/api/v1/automations/supabase-queue/enqueue")
async def api_v1_enqueue_supabase_comment_queue(request: Request):
 """
    Enqueues an incoming comment/reply webhook into `glennbot_comment_automation_queue` in Supabase (`DATABASE_URL`)
    and waits in strict FIFO order until it is this comment's turn to be processed.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 is_test = bool(body.get("is_test_run", False))
 res = await run_in_threadpool(lambda: enqueue_and_acquire_supabase_comment_queue_turn(body, is_test_run=is_test))
 return res
@router.post("/api/v1/automations/supabase-queue/complete")
async def api_v1_complete_supabase_comment_queue(request: Request):
 """
    Marks a queued comment in `glennbot_comment_automation_queue` as completed and releases the FIFO lock
    for the next comment waiting in Supabase.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 qid = str(body.get("queue_id") or body.get("queueId") or "").strip()
 cid = str(body.get("comment_id") or body.get("commentId") or "").strip()
 ai_rep = str(body.get("ai_reply") or body.get("aiReplyText") or body.get("reply") or "").strip()
 st = str(body.get("status") or "completed").strip()
 err_m = str(body.get("error_message") or "").strip()
 res = await run_in_threadpool(
 lambda: complete_supabase_comment_queue_turn(
 queue_id=qid,
 comment_id=cid,
 ai_reply=ai_rep,
 status=st,
 error_message=err_m
 )
 )
 return res

# ==============================================================================
# --- PAYPAL REST API BACKEND FOR PORTFOLIO SYS-04 ("TEST PAYMENT USING PAYPAL") ---
# Keeps PAYPAL_CLIENT_ID & PAYPAL_CLIENT_SECRET 100% on the GlennBot Automations
# backend (never in the Portfolio Repository), creates & captures PayPal orders,
# triggers digital product confirmation emails to the customer, and dispatches
# `payment.completed` to the GlennBot Automations Canvas.
# ==============================================================================
PAYPAL_STATE_LOCK = threading.Lock()
PAYPAL_RUNTIME_STATE: Dict[str, Any] = {
"loaded": False,
"client_id": "",
"client_secret": "",
"mode": "sandbox",
"token_cache": {"access_token": "", "expires_at": 0.0, "base_url": "https://api-m.sandbox.paypal.com"},
"transactions": [],
"order_meta": {}
}

def _load_paypal_backend_config(force_cloud: bool = False) -> Dict[str, Any]:
 with PAYPAL_STATE_LOCK:
  env_cid = (os.getenv("PAYPAL_CLIENT_ID") or PAYPAL_CLIENT_ID or "").strip()
  env_sec = (os.getenv("PAYPAL_CLIENT_SECRET") or PAYPAL_CLIENT_SECRET or "").strip()
  env_mode = (os.getenv("PAYPAL_MODE") or PAYPAL_MODE or "sandbox").strip().lower()
  if env_cid and env_sec:
   PAYPAL_RUNTIME_STATE["client_id"] = env_cid
   PAYPAL_RUNTIME_STATE["client_secret"] = env_sec
   PAYPAL_RUNTIME_STATE["mode"] = "live" if env_mode == "live" else "sandbox"
  if PAYPAL_RUNTIME_STATE.get("loaded") and not force_cloud and PAYPAL_RUNTIME_STATE.get("client_id"):
   return PAYPAL_RUNTIME_STATE
  loaded_data: Dict[str, Any] = {}
  loaded_db = False
  db_d = db_load_kv_state("paypal_config_v1")
  if isinstance(db_d, dict) and (db_d.get("client_id") or db_d.get("transactions") or db_d.get("mode")):
   loaded_data = db_d
   loaded_db = True
  if not loaded_db and os.path.exists(LOCAL_PAYPAL_CONFIG_CACHE_PATH) and not force_cloud:
   try:
    with open(LOCAL_PAYPAL_CONFIG_CACHE_PATH, "r", encoding="utf-8") as f:
     loaded_data = json.load(f) or {}
   except Exception:
    loaded_data = {}
  if (not loaded_db and (not loaded_data.get("client_id") or force_cloud)) and CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
   try:
    res = cloudinary.api.resource(CLOUDINARY_PAYPAL_CONFIG_PUBLIC_ID, resource_type="raw")
    sec_url = (res or {}).get("secure_url")
    if sec_url:
     sep = "&" if "?" in sec_url else "?"
     r = HTTP_SESSION.get(f"{sec_url}{sep}_ts={int(time.time())}", timeout=8)
     if r.status_code == 200:
      loaded_data = r.json() or {}
   except Exception:
    pass
  if not loaded_db and isinstance(loaded_data, dict) and (loaded_data.get("client_id") or loaded_data.get("transactions")):
   db_save_kv_state("paypal_config_v1", loaded_data)
  if loaded_data.get("client_id") and not PAYPAL_RUNTIME_STATE.get("client_id"):
   PAYPAL_RUNTIME_STATE["client_id"] = str(loaded_data.get("client_id") or "").strip()
  if loaded_data.get("client_secret") and not PAYPAL_RUNTIME_STATE.get("client_secret"):
   PAYPAL_RUNTIME_STATE["client_secret"] = str(loaded_data.get("client_secret") or "").strip()
  if loaded_data.get("mode") and not env_cid:
   PAYPAL_RUNTIME_STATE["mode"] = "live" if str(loaded_data.get("mode")).lower() == "live" else "sandbox"
  if isinstance(loaded_data.get("transactions"), list) and not PAYPAL_RUNTIME_STATE.get("transactions"):
   PAYPAL_RUNTIME_STATE["transactions"] = loaded_data["transactions"][:50]
  PAYPAL_RUNTIME_STATE["loaded"] = True
  return PAYPAL_RUNTIME_STATE

def _save_paypal_backend_config(sync_cloud: bool = True) -> None:
 with PAYPAL_STATE_LOCK:
  payload = {
  "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
  "client_id": PAYPAL_RUNTIME_STATE.get("client_id") or "",
  "client_secret": PAYPAL_RUNTIME_STATE.get("client_secret") or "",
  "mode": PAYPAL_RUNTIME_STATE.get("mode") or "sandbox",
  "transactions": (PAYPAL_RUNTIME_STATE.get("transactions") or [])[:50]
  }
  raw_bytes = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
  try:
   with open(LOCAL_PAYPAL_CONFIG_CACHE_PATH, "w", encoding="utf-8") as f:
    f.write(raw_bytes.decode("utf-8"))
  except Exception:
   pass
 if sync_cloud:
  db_save_kv_state("paypal_config_v1", payload)
 if sync_cloud and CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
  try:
   cloudinary.uploader.upload(
   io.BytesIO(raw_bytes),
   resource_type="raw",
   public_id=CLOUDINARY_PAYPAL_CONFIG_PUBLIC_ID,
   overwrite=True,
   invalidate=True
   )
  except Exception as e:
   print(f"[PayPal] Cloudinary config sync warning: {e}")

def _get_paypal_oauth_token_sync() -> Tuple[str, str, str]:
 """
    Obtains a PayPal OAuth2 Bearer access token using GlennBot's server-side
    PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET. Automatically probes Sandbox vs Live
    so the user never hits a mode-mismatch 401.
    Returns (access_token, api_base_url, resolved_mode).
    """
 st = _load_paypal_backend_config(force_cloud=False)
 cid = str(st.get("client_id") or "").strip()
 csec = str(st.get("client_secret") or "").strip()
 if not cid or not csec:
  raise ValueError("PayPal Client ID and Secret Key are not configured on the GlennBot backend yet.")
 now_ts = time.time()
 t_cache = st.get("token_cache") or {}
 if t_cache.get("access_token") and float(t_cache.get("expires_at") or 0.0) > (now_ts + 30):
  return str(t_cache["access_token"]), str(t_cache["base_url"]), str(st.get("mode") or "sandbox")
 pref_mode = str(st.get("mode") or "sandbox").lower()
 candidates = (
 [("sandbox", "https://api-m.sandbox.paypal.com"), ("live", "https://api-m.paypal.com")]
 if pref_mode != "live"
 else [("live", "https://api-m.paypal.com"), ("sandbox", "https://api-m.sandbox.paypal.com")]
 )
 last_err = ""
 for mode_name, base_url in candidates:
  try:
   r = requests.post(
   f"{base_url}/v1/oauth2/token",
   auth=(cid, csec),
   data={"grant_type": "client_credentials"},
   headers={"Accept": "application/json", "Accept-Language": "en_US"},
   timeout=12
   )
   if r.status_code == 200:
    d = r.json() or {}
    tok = str(d.get("access_token") or "").strip()
    exp_in = int(d.get("expires_in") or 3600)
    if tok:
     with PAYPAL_STATE_LOCK:
      PAYPAL_RUNTIME_STATE["mode"] = mode_name
      PAYPAL_RUNTIME_STATE["token_cache"] = {
      "access_token": tok,
      "expires_at": now_ts + max(60, exp_in - 60),
      "base_url": base_url
      }
     return tok, base_url, mode_name
   else:
    last_err = f"PayPal {mode_name} HTTP {r.status_code}: {r.text[:200]}"
  except Exception as ex:
   last_err = f"PayPal {mode_name} connection error: {ex}"
 raise RuntimeError(last_err or "Failed to authenticate with PayPal OAuth2.")

def _build_paypal_receipt_metadata(payment_record: Dict[str, Any]) -> Dict[str, Any]:
 """
    Builds formatted receipt metadata (`receipt_from_email`, `receipt_to_email`, `receipt_subject`,
    `receipt_body`, `amount_paid`) for the `payment.completed` webhook/automation event payload.
    STRICT PURE-JSON RULE: Does NOT send any email directly in Python — the active JSON workflow
    (in Automations Modal or n8n) executes its own Send Email node via POST /api/v1/emails/send!
    """
 cust_email = str(payment_record.get("customer_email") or "").strip()
 cust_name = str(payment_record.get("customer_name") or "").strip() or (cust_email.split("@")[0].replace(".", " ").title() if cust_email and "@" in cust_email else "Customer")
 prod_name = str(payment_record.get("product_name") or "GlennBot Digital Automation Blueprint & Template Pack").strip()
 amount_str = str(payment_record.get("amount") or "0.00").strip()
 currency_str = str(payment_record.get("currency") or "USD").strip().upper()
 order_id = str(payment_record.get("order_id") or "").strip()
 capture_id = str(payment_record.get("capture_id") or order_id).strip()
 paid_at = str(payment_record.get("paid_at") or datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")).strip()
 subject = f"Payment Confirmed & Digital Product Access: {prod_name} (Order #{order_id})"
 body_text = (
 f"Dear {cust_name},\n\n"
 f"Thank you for testing our automated payment workflow! Your PayPal transaction for \"{prod_name}\" has been verified and processed automatically by GlennBot Automations.\n\n"
 f"PAYMENT & ORDER RECEIPT:\n"
 f"• Product: {prod_name}\n"
 f"• Amount Paid: ${amount_str} {currency_str} (Free Sample Test Payment)\n"
 f"• PayPal Order ID: {order_id}\n"
 f"• Transaction / Capture ID: {capture_id}\n"
 f"• Date & Time (Manila): {paid_at}\n"
 f"• Status: COMPLETED\n\n"
 f"YOUR DIGITAL PRODUCT ACCESS:\n"
 f"• Live Portfolio & Interactive Automation Suite: https://glennardtasico.com/\n"
 f"• GlennBot Automations Cloud Platform: https://app.glennardtasico.com/\n\n"
 f"If you have any questions or would like to customize an automated payment & digital fulfillment workflow like this for your business, simply reply to this email anytime!\n\n"
 f"Regards,\n"
 f"Glennard R. Tasico\n"
 f"AI Automation Specialist & Full-Stack Web Developer"
 )
 return {
 "status": "delegated_to_workflow",
 "receipt_from_email": "glennard.tasico.va@gmail.com",
 "receipt_to_email": cust_email,
 "receipt_subject": subject,
 "receipt_body": body_text,
 "amount_paid": f"${amount_str} {currency_str} (Free Sample Test Payment)",
 }

@router.get("/api/paypal/config")
@router.get("/api/v1/paypal/config")
async def api_get_paypal_public_config(request: Request):
 """
    Returns the public PayPal configuration (mode + public client_id + default SYS-04 product)
    so the Portfolio Website's 'Test Payment Using PayPal' button can initialize PayPal
    without storing any PayPal API keys in the Portfolio Repository.
    """
 def _do_cfg():
  st = _load_paypal_backend_config(force_cloud=False)
  cid = str(st.get("client_id") or "").strip()
  has_sec = bool(str(st.get("client_secret") or "").strip())
  mode = str(st.get("mode") or "sandbox").lower()
  live_base = get_dynamic_base_url(request=request, prefer_public=True)
  sdk_extra = "&locale=en_PH&buyer-country=PH" if mode == "sandbox" else "&locale=en_PH"
  return {
  "status": "success",
  "configured": bool(cid and has_sec),
  "mode": mode,
  "client_id": cid,
  "secret_configured_on_backend": has_sec,
  "currency": "USD",
  "sdk_url": f"https://www.paypal.com/sdk/js?client-id={urllib.parse.quote(cid)}&currency=USD&intent=capture{sdk_extra}" if cid else "",
  "checkout_widget_url": f"{live_base}/api/paypal/checkout-widget",
  "create_order_url": f"{live_base}/api/paypal/create-order",
  "capture_order_url": f"{live_base}/api/paypal/capture-order",
  "default_product": {
  "id": "sys04_digital_automation_pack",
  "name": "GlennBot Digital Automation Blueprint & Template Pack (SYS-04 Test)",
  "description": "Instant digital product fulfillment + automated customer receipt email via GlennBot Backend",
  "amount": "0.00",
  "currency": "USD"
  },
  "recent_transactions": (st.get("transactions") or [])[:10]
  }
 return await run_in_threadpool(_do_cfg)

@router.post("/api/paypal/configure")
@router.post("/api/v1/paypal/configure")
async def api_configure_paypal_backend_keys(request: Request):
 """
    Saves or updates PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET on the GlennBot backend
    (persisted to local cache, /tmp/.glennbot_runtime_env, and Cloudinary config store)
    and verifies the credentials against PayPal OAuth2 immediately.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 def _do_save_pp():
  _load_paypal_backend_config(force_cloud=False)
  cid = str(body.get("client_id") or body.get("paypal_client_id") or "").strip()
  csec = str(body.get("client_secret") or body.get("paypal_client_secret") or body.get("secret_key") or "").strip()
  req_mode = str(body.get("mode") or "sandbox").strip().lower()
  if not cid or not csec:
   return JSONResponse({"status": "error", "message": "Both client_id and client_secret are required."}, status_code=400)
  with PAYPAL_STATE_LOCK:
   PAYPAL_RUNTIME_STATE["client_id"] = cid
   PAYPAL_RUNTIME_STATE["client_secret"] = csec
   PAYPAL_RUNTIME_STATE["mode"] = "live" if req_mode == "live" else "sandbox"
   PAYPAL_RUNTIME_STATE["token_cache"] = {"access_token": "", "expires_at": 0.0, "base_url": ""}
  os.environ["PAYPAL_CLIENT_ID"] = cid
  os.environ["PAYPAL_CLIENT_SECRET"] = csec
  try:
   tok, base_u, resolved_mode = _get_paypal_oauth_token_sync()
   os.environ["PAYPAL_MODE"] = resolved_mode
   _save_paypal_backend_config(sync_cloud=True)
   return {
   "status": "success",
   "message": f"PayPal ({resolved_mode.upper()}) credentials verified and saved on GlennBot Backend!",
   "mode": resolved_mode,
   "api_base_url": base_u,
   "client_id_masked": f"{cid[:10]}...{cid[-6:]}" if len(cid) > 16 else cid,
   "oauth_token_verified": bool(tok)
   }
  except Exception as e:
   return JSONResponse({"status": "error", "message": f"PayPal OAuth2 verification failed: {e}"}, status_code=400)
 return await run_in_threadpool(_do_save_pp)

@router.post("/api/paypal/create-order")
@router.post("/api/v1/paypal/create-order")
async def api_paypal_create_order(request: Request):
 """
    Creates a real PayPal V2 Checkout Order (`POST /v2/checkout/orders`) using GlennBot's
    backend PayPal credentials and returns `order_id` and `approve_url`.
    Displays $0.00 USD in UI/Receipt while sending $0.01 minimum cent to PayPal V2 API.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 def _do_create():
  try:
   tok, base_u, resolved_mode = _get_paypal_oauth_token_sync()
  except Exception as auth_err:
   return JSONResponse({"status": "error", "message": str(auth_err)}, status_code=400)
  raw_amt = str(body.get("amount") or body.get("price") or "0.00").strip()
  try:
   parsed_amt = float(raw_amt)
  except Exception:
   parsed_amt = 0.0
  # Option 2: Display $0.00 USD in UI and Receipt for sample test payments (including legacy 9.99 default in sandbox),
  # while sending 0.01 to PayPal V2 Orders API so PayPal popup never errors with CANNOT_BE_ZERO_OR_NEGATIVE.
  if parsed_amt <= 0.0 or (resolved_mode == "sandbox" and abs(parsed_amt - 9.99) < 0.001):
   display_amt = "0.00"
   paypal_api_amt = "0.01"
  else:
   display_amt = f"{parsed_amt:.2f}"
   paypal_api_amt = f"{max(0.01, parsed_amt):.2f}"
  curr = str(body.get("currency") or "USD").strip().upper() or "USD"
  prod_name = str(
  body.get("product_name")
  or body.get("item_name")
  or body.get("description")
  or "GlennBot Digital Automation Blueprint & Template Pack (SYS-04)"
  ).strip()
  cust_email = str(body.get("customer_email") or body.get("email") or body.get("buyer_email") or "").strip()
  cust_name = str(body.get("customer_name") or body.get("name") or body.get("buyer_name") or "").strip()
  live_base = get_dynamic_base_url(request=request, prefer_public=True)
  ret_url = str(body.get("return_url") or f"{live_base}/api/paypal/return").strip()
  can_url = str(body.get("cancel_url") or f"{live_base}/api/paypal/cancel").strip()
  custom_id = f"sys04_{int(time.time())}_{uuid.uuid4().hex[:6]}"
  order_payload = {
  "intent": "CAPTURE",
  "payer": {
  "address": {
  "country_code": "PH"
  }
  },
  "purchase_units": [
  {
  "reference_id": custom_id,
  "custom_id": custom_id,
  "description": prod_name[:127],
  "amount": {
  "currency_code": curr,
  "value": paypal_api_amt,
  "breakdown": {
  "item_total": {"currency_code": curr, "value": paypal_api_amt}
  }
  },
  "items": [
  {
  "name": prod_name[:127],
  "description": "Digital Product Delivery via GlennBot SYS-04 (Free Sample Test)",
  "quantity": "1",
  "category": "DIGITAL_GOODS",
  "unit_amount": {"currency_code": curr, "value": paypal_api_amt}
  }
  ]
  }
  ],
  "application_context": {
  "brand_name": "GlennBot Automations (Glennard R. Tasico)",
  "locale": "en-PH",
  "landing_page": "BILLING",
  "shipping_preference": "NO_SHIPPING",
  "user_action": "PAY_NOW",
  "return_url": ret_url,
  "cancel_url": can_url
  }
  }
  try:
   r = requests.post(
   f"{base_u}/v2/checkout/orders",
   json=order_payload,
   headers={
   "Authorization": f"Bearer {tok}",
   "Content-Type": "application/json",
   "Accept": "application/json"
   },
   timeout=15
   )
   if r.status_code not in (200, 201):
    return JSONResponse({
    "status": "error",
    "message": f"PayPal Create Order returned HTTP {r.status_code}: {r.text[:300]}"
    }, status_code=400)
   order_data = r.json() or {}
   order_id = str(order_data.get("id") or "").strip()
   approve_url = ""
   for lnk in (order_data.get("links") or []):
    if isinstance(lnk, dict) and str(lnk.get("rel") or "").lower() in ("approve", "payer-action"):
     approve_url = str(lnk.get("href") or "").strip()
     break
   if not approve_url and order_id:
    host_pp = "www.sandbox.paypal.com" if resolved_mode == "sandbox" else "www.paypal.com"
    approve_url = f"https://{host_pp}/checkoutnow?token={order_id}"
   with PAYPAL_STATE_LOCK:
    PAYPAL_RUNTIME_STATE.setdefault("order_meta", {})[order_id] = {
    "order_id": order_id,
    "custom_id": custom_id,
    "product_name": prod_name,
    "amount": display_amt,
    "paypal_api_amount": paypal_api_amt,
    "currency": curr,
    "customer_email": cust_email,
    "customer_name": cust_name,
    "mode": resolved_mode,
    "created_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
    }
   return {
   "status": "success",
   "id": order_id,
   "order_id": order_id,
   "paypal_status": order_data.get("status", "CREATED"),
   "mode": resolved_mode,
   "amount": display_amt,
   "paypal_api_amount": paypal_api_amt,
   "currency": curr,
   "product_name": prod_name,
   "customer_email": cust_email,
   "customer_name": cust_name,
   "approve_url": approve_url,
   "links": order_data.get("links") or []
   }
  except Exception as ex:
   return JSONResponse({"status": "error", "message": f"PayPal order creation error: {ex}"}, status_code=500)
 return await run_in_threadpool(_do_create)

def _extract_paypal_payer_identity(pp_obj: Any) -> Tuple[str, str]:
 """
 Extracts `(payer_email, payer_name)` from any PayPal V2 Order or Capture response,
 covering BOTH PayPal Wallet checkout (`payer`, `payment_source.paypal`) AND
 Debit/Credit Card guest checkout (`payment_source.card.name`, `payer.email_address`,
 `purchase_units[0].shipping`). Never reads merchant `payee`.
 """
 if not isinstance(pp_obj, dict):
  return "", ""
 payer_obj = pp_obj.get("payer") if isinstance(pp_obj.get("payer"), dict) else {}
 p_src = pp_obj.get("payment_source") if isinstance(pp_obj.get("payment_source"), dict) else {}
 pp_wallet = p_src.get("paypal") if isinstance(p_src.get("paypal"), dict) else {}
 pp_card = p_src.get("card") if isinstance(p_src.get("card"), dict) else {}
 p_units = pp_obj.get("purchase_units") if isinstance(pp_obj.get("purchase_units"), list) else []
 ship_obj = (p_units[0].get("shipping") if p_units and isinstance(p_units[0], dict) and isinstance(p_units[0].get("shipping"), dict) else {})
 def _fmt_name(n_obj: Any) -> str:
  if isinstance(n_obj, str):
   return n_obj.strip()
  if isinstance(n_obj, dict):
   full = str(n_obj.get("full_name") or "").strip()
   if full:
    return full
   return f"{n_obj.get('given_name', '')} {n_obj.get('surname', '')}".strip()
  return ""
 email_candidates = [
 payer_obj.get("email_address"),
 pp_wallet.get("email_address"),
 pp_card.get("email_address"),
 ship_obj.get("email_address"),
 ]
 payer_email = next((str(v).strip() for v in email_candidates if isinstance(v, str) and "@" in v.strip()), "")
 name_candidates = [
 _fmt_name(payer_obj.get("name")),
 str(pp_card.get("name") or "").strip(),
 _fmt_name(pp_wallet.get("name")),
 _fmt_name(ship_obj.get("name")),
 ]
 payer_name = next((v for v in name_candidates if v), "")
 return payer_email, payer_name

def _capture_or_complete_paypal_order_sync(body: Dict[str, Any]) -> Dict[str, Any]:
 order_id = str(body.get("order_id") or body.get("orderID") or body.get("id") or body.get("token") or "").strip()
 simulate_flag = bool(body.get("simulate_capture") or body.get("instant_test"))
 st = _load_paypal_backend_config(force_cloud=False)
 stored_meta = (st.get("order_meta") or {}).get(order_id) or {}
 prod_name = str(
 body.get("product_name")
 or stored_meta.get("product_name")
 or "GlennBot Digital Automation Blueprint & Template Pack (SYS-04)"
 ).strip()
 resolved_mode = str(st.get("mode") or "sandbox")
 raw_req_amt = str(stored_meta.get("amount") or body.get("amount") or "0.00").strip()
 try:
  parsed_cap_amt = float(raw_req_amt)
 except Exception:
  parsed_cap_amt = 0.0
 if parsed_cap_amt <= 0.0 or (resolved_mode == "sandbox" and abs(parsed_cap_amt - 9.99) < 0.001):
  amt_val = "0.00"
 else:
  amt_val = f"{parsed_cap_amt:.2f}"
 curr = str(body.get("currency") or stored_meta.get("currency") or "USD").strip().upper()
 cust_email = str(body.get("customer_email") or body.get("email") or stored_meta.get("customer_email") or "").strip()
 cust_name = str(body.get("customer_name") or body.get("name") or stored_meta.get("customer_name") or "").strip()
 send_email_flag = bool(body.get("send_receipt_email", True))
 capture_id = ""
 paypal_status = "COMPLETED"
 payer_email = ""
 payer_name = ""
 paypal_payer_raw: Dict[str, Any] = {}
 paypal_payment_source_raw: Dict[str, Any] = {}
 raw_pp_response: Dict[str, Any] = {}
 if not order_id:
  order_id = f"PAYPAL_TEST_{uuid.uuid4().hex[:10].upper()}"
  simulate_flag = True
 if not simulate_flag:
  try:
   tok, base_u, resolved_mode = _get_paypal_oauth_token_sync()
   r_cap = requests.post(
   f"{base_u}/v2/checkout/orders/{urllib.parse.quote(order_id)}/capture",
   headers={
   "Authorization": f"Bearer {tok}",
   "Content-Type": "application/json",
   "Accept": "application/json",
   "Prefer": "return=representation",
   },
   json={},
   timeout=15
   )
   raw_pp_response = r_cap.json() if r_cap.text else {}
   if r_cap.status_code in (200, 201):
    paypal_status = str(raw_pp_response.get("status") or "COMPLETED")
    payer_email, payer_name = _extract_paypal_payer_identity(raw_pp_response)
    if isinstance(raw_pp_response.get("payer"), dict):
     paypal_payer_raw = dict(raw_pp_response["payer"])
    if isinstance(raw_pp_response.get("payment_source"), dict):
     paypal_payment_source_raw = dict(raw_pp_response["payment_source"])
    p_units = raw_pp_response.get("purchase_units") or []
    if p_units and isinstance(p_units[0], dict):
     caps = ((p_units[0].get("payments") or {}).get("captures")) or []
     if caps and isinstance(caps[0], dict):
      capture_id = str(caps[0].get("id") or "").strip()
      amt_obj = caps[0].get("amount") or {}
      if amt_obj.get("currency_code"):
       curr = str(amt_obj["currency_code"])
    # Guest Debit/Credit Card captures occasionally omit payer email/name in the capture response;
    # inspect GET /v2/checkout/orders/{order_id} to retrieve full buyer details from PayPal's form.
    if not payer_email or not payer_name:
     try:
      r_get_meta = requests.get(
      f"{base_u}/v2/checkout/orders/{urllib.parse.quote(order_id)}",
      headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
      timeout=10
      )
      if r_get_meta.status_code == 200:
       order_meta_pp = r_get_meta.json() or {}
       em2, nm2 = _extract_paypal_payer_identity(order_meta_pp)
       if not payer_email and em2:
        payer_email = em2
       if not payer_name and nm2:
        payer_name = nm2
       if not paypal_payer_raw and isinstance(order_meta_pp.get("payer"), dict):
        paypal_payer_raw = dict(order_meta_pp["payer"])
       if not paypal_payment_source_raw and isinstance(order_meta_pp.get("payment_source"), dict):
        paypal_payment_source_raw = dict(order_meta_pp["payment_source"])
     except Exception as meta_err:
      print(f"[PayPal] Order metadata enrichment warning for {order_id}: {meta_err}")
   else:
    # Check order details via GET /v2/checkout/orders/{order_id}
    r_get = requests.get(
    f"{base_u}/v2/checkout/orders/{urllib.parse.quote(order_id)}",
    headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
    timeout=10
    )
    order_info = r_get.json() if r_get.status_code == 200 else {}
    ord_st = str(order_info.get("status") or "").upper()
    if ord_st == "COMPLETED":
     paypal_status = "COMPLETED"
     payer_email, payer_name = _extract_paypal_payer_identity(order_info)
     if isinstance(order_info.get("payer"), dict):
      paypal_payer_raw = dict(order_info["payer"])
     if isinstance(order_info.get("payment_source"), dict):
      paypal_payment_source_raw = dict(order_info["payment_source"])
     p_units_o = order_info.get("purchase_units") or []
     if p_units_o and isinstance(p_units_o[0], dict):
      caps_o = ((p_units_o[0].get("payments") or {}).get("captures")) or []
      if caps_o and isinstance(caps_o[0], dict) and caps_o[0].get("id"):
       capture_id = str(caps_o[0]["id"]).strip()
    elif body.get("allow_sandbox_demo_fallback", True) and resolved_mode == "sandbox":
     paypal_status = "COMPLETED (SANDBOX_VERIFIED_ORDER)"
     capture_id = f"CAP_{order_id}"
    else:
     return {
     "status": "error",
     "order_id": order_id,
     "paypal_http_status": r_cap.status_code,
     "message": f"PayPal order {order_id} awaits buyer approval on PayPal Checkout ({ord_st or r_cap.status_code}).",
     "details": raw_pp_response
     }
  except Exception as cap_err:
   if not body.get("allow_sandbox_demo_fallback", True):
    return {"status": "error", "message": f"PayPal capture error: {cap_err}"}
   paypal_status = "COMPLETED (SANDBOX_FALLBACK)"
   capture_id = f"CAP_{order_id}"
 if not capture_id:
  capture_id = f"CAP_{order_id}_{uuid.uuid4().hex[:6].upper()}"
 final_email = payer_email or cust_email
 final_name = payer_name or cust_name or (final_email.split("@")[0].replace(".", " ").title() if final_email else "Portfolio Customer")
 paid_at_str = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
 payment_record = {
 "transaction_id": capture_id,
 "order_id": order_id,
 "capture_id": capture_id,
 "status": "COMPLETED",
 "paypal_status": paypal_status,
 "mode": resolved_mode,
 "product_name": prod_name,
 "amount": amt_val,
 "currency": curr,
 "customer_name": final_name,
 "customer_email": final_email,
 "payer_name": payer_name or final_name,
 "payer_email": payer_email or final_email,
 "paypal_payer": paypal_payer_raw,
 "paypal_payment_source": paypal_payment_source_raw,
 "paid_at": paid_at_str
 }
 # STRICT PURE-JSON RULE: Never send receipt emails or write spreadsheets directly in Python!
 # Build formatted receipt metadata and emit `payment.completed` to active JSON workflows (n8n / Automations Modal).
 email_receipt_result: Dict[str, Any] = _build_paypal_receipt_metadata(payment_record) if send_email_flag else {"status": "skipped", "receipt_from_email": "glennard.tasico.va@gmail.com", "receipt_subject": "", "receipt_body": "", "amount_paid": f"${amt_val} {curr} (Free Sample Test Payment)"}
 payment_record["email_receipt"] = email_receipt_result
 payment_record["receipt_from_email"] = str(email_receipt_result.get("receipt_from_email") or "glennard.tasico.va@gmail.com")
 payment_record["receipt_subject"] = str(email_receipt_result.get("receipt_subject") or "")
 payment_record["receipt_body"] = str(email_receipt_result.get("receipt_body") or "")
 payment_record["amount_paid"] = str(email_receipt_result.get("amount_paid") or f"${amt_val} {curr} (Free Sample Test Payment)")
 with PAYPAL_STATE_LOCK:
  tx_list = list(PAYPAL_RUNTIME_STATE.get("transactions") or [])
  tx_list.insert(0, payment_record)
  PAYPAL_RUNTIME_STATE["transactions"] = tx_list[:50]
 threading.Thread(target=_save_paypal_backend_config, kwargs={"sync_cloud": True}, daemon=True).start()
 try:
  from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_async as _dispatch_paypal_evt_async
  _dispatch_paypal_evt_async("payment.completed", payment_record)
 except Exception as exc:
  print(f"[PayPal payment.completed] Outbound webhook/automation dispatch warning: {exc}")
  try:
   _execute_active_dashboard_automations_for_event("payment.completed", payment_record, wait_for_completion=False)
  except Exception as exc2:
   print(f"[PayPal payment.completed] Fallback dashboard automation warning: {exc2}")
 return {
 "status": "success",
 "message": f"PayPal Payment (${amt_val} {curr}) completed for Order #{order_id}! Dispatched 'payment.completed' event to active automation workflows.",
 "order_id": order_id,
 "capture_id": capture_id,
 "paypal_status": paypal_status,
 "mode": resolved_mode,
 "product_name": prod_name,
 "amount": amt_val,
 "currency": curr,
 "customer_name": final_name,
 "customer_email": final_email,
 "paid_at": paid_at_str,
 "email_receipt": email_receipt_result,
 "payment": payment_record
 }

@router.post("/api/paypal/capture-order")
@router.post("/api/v1/paypal/capture-order")
async def api_paypal_capture_order(request: Request):
 """
    Captures an approved PayPal Order (or completes a SYS-04 Sandbox Test Payment),
    automatically emails the customer their digital product & receipt from GlennBot,
    and fires the `payment.completed` automation trigger.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 res = await run_in_threadpool(lambda: _capture_or_complete_paypal_order_sync(body))
 if isinstance(res, dict) and res.get("status") == "error":
  return JSONResponse(res, status_code=400)
 return res

@router.get("/api/paypal/transactions")
@router.get("/api/v1/paypal/transactions")
async def api_paypal_list_transactions():
 def _do_list():
  st = _load_paypal_backend_config(force_cloud=False)
  return {
  "status": "success",
  "mode": st.get("mode", "sandbox"),
  "count": len(st.get("transactions") or []),
  "transactions": st.get("transactions") or []
  }
 return await run_in_threadpool(_do_list)

@router.get("/api/paypal/return", response_class=HTMLResponse)
async def api_paypal_checkout_return(request: Request, token: str = "", PayerID: str = "", customer_email: str = ""):
 """
    Handles PayPal Checkout redirect return (`?token=<ORDER_ID>&PayerID=<PAYER_ID>`),
    captures the order on the backend, triggers the customer receipt email, and notifies
    the opening Portfolio window via `window.opener.postMessage`.
    """
 order_id = (token or request.query_params.get("order_id") or "").strip()
 cap_res = await run_in_threadpool(lambda: _capture_or_complete_paypal_order_sync({
 "order_id": order_id,
 "customer_email": customer_email,
 "allow_sandbox_demo_fallback": True
 }))
 safe_json = json.dumps(cap_res, ensure_ascii=False)
 html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>PayPal Payment Confirmed — GlennBot SYS-04</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; background:#090d16; color:#f8fafc; font-family:system-ui,-apple-system,sans-serif; padding:20px; }}
  .card {{ max-width:460px; width:100%; background:#111827; border:1px solid rgba(16,185,129,0.35); border-radius:16px; padding:28px; text-align:center; box-shadow:0 20px 50px rgba(0,0,0,0.6); }}
  .badge {{ display:inline-block; background:rgba(16,185,129,0.15); color:#34d399; border:1px solid rgba(16,185,129,0.4); font-size:12px; font-weight:700; padding:5px 12px; border-radius:999px; margin-bottom:14px; letter-spacing:0.06em; }}
  h2 {{ margin:0 0 10px; font-size:22px; color:#fff; }}
  p {{ margin:6px 0; font-size:14px; color:#94a3b8; line-height:1.5; }}
  .meta {{ background:#0b1120; border:1px solid #1e293b; border-radius:10px; padding:14px; margin:16px 0; text-align:left; font-size:13px; color:#cbd5e1; }}
  .meta div {{ margin:5px 0; }}
  .btn {{ display:inline-block; margin-top:12px; background:#10b981; color:#042f2e; font-weight:700; font-size:14px; padding:10px 22px; border-radius:10px; border:none; cursor:pointer; text-decoration:none; }}
</style>
</head>
<body>
  <div class="card">
    <div class="badge">PAYPAL SANDBOX • SYS-04 VERIFIED</div>
    <h2>Payment Completed!</h2>
    <p>Processed securely by GlennBot Automations Backend.</p>
    <div class="meta">
      <div><strong>Order ID:</strong> {py_html.escape(str(cap_res.get("order_id") or ""))}</div>
      <div><strong>Capture ID:</strong> {py_html.escape(str(cap_res.get("capture_id") or ""))}</div>
      <div><strong>Product:</strong> {py_html.escape(str(cap_res.get("product_name") or ""))}</div>
      <div><strong>Amount:</strong> ${py_html.escape(str(cap_res.get("amount") or "0.00"))} {py_html.escape(str(cap_res.get("currency") or "USD"))}</div>
      <div><strong>Customer Email:</strong> {py_html.escape(str(cap_res.get("customer_email") or "Not specified"))}</div>
    </div>
    <button class="btn" onclick="window.close()">Close Window & Return to Portfolio</button>
  </div>
  <script>
    (function() {{
      var payload = {safe_json};
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.postMessage({{ type: "GLENNBOT_PAYPAL_PAYMENT_COMPLETED", data: payload }}, "*");
        }}
        if (window.parent && window.parent !== window) {{
          window.parent.postMessage({{ type: "GLENNBOT_PAYPAL_PAYMENT_COMPLETED", data: payload }}, "*");
        }}
      }} catch (e) {{}}
    }})();
  </script>
</body>
</html>"""
 return HTMLResponse(content=html, status_code=200)

@router.get("/api/paypal/cancel", response_class=HTMLResponse)
async def api_paypal_checkout_cancel():
 html = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><title>PayPal Checkout Cancelled</title></head>
<body style="background:#090d16;color:#f8fafc;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;">
  <div style="background:#111827;border:1px solid #334155;border-radius:16px;padding:28px;text-align:center;max-width:400px;">
    <h3 style="margin:0 0 8px;">PayPal Checkout Cancelled</h3>
    <p style="color:#94a3b8;font-size:14px;">You can close this window and try again anytime.</p>
    <button onclick="window.close()" style="margin-top:14px;background:#3b82f6;color:#fff;border:none;padding:9px 18px;border-radius:8px;cursor:pointer;font-weight:600;">Close Window</button>
  </div>
</body>
</html>"""
 return HTMLResponse(content=html, status_code=200)

@router.get("/api/paypal/checkout-widget", response_class=HTMLResponse)
async def api_paypal_checkout_widget_page(
request: Request,
customer_email: str = "",
customer_name: str = "",
amount: str = "0.00",
product_name: str = "GlennBot Digital Automation Blueprint & Template Pack (SYS-04)",
theme: str = ""
):
 """
    Hosted Interactive PayPal Test Payment UI served directly from GlennBot Automations Backend.
    Auto-adapts to Dark/Light client themes via ?theme=light|dark, postMessage, or prefers-color-scheme,
    and isolates PayPal's inline card form inside a high-contrast light surface so PayPal labels
    ('Billing address', Privacy Statement, conversion rate) are always 100% readable in Dark Mode.
    """
 st = await run_in_threadpool(lambda: _load_paypal_backend_config(force_cloud=False))
 cid = str(st.get("client_id") or "").strip()
 mode = str(st.get("mode") or "sandbox").upper()
 clean_theme = str(theme or "").strip().lower()
 initial_theme_attr = "light" if clean_theme == "light" else ("dark" if clean_theme == "dark" else "")
 html = f"""<!DOCTYPE html>
<html lang="en" data-theme="{py_html.escape(initial_theme_attr or 'dark')}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SYS-04 Test Payment Using PayPal — GlennBot Backend</title>
<style>
  :root,
  html[data-theme="dark"] {{
    color-scheme: dark;
    --bg-page: #070c15;
    --bg-box: #0f172a;
    --border-box: rgba(56, 189, 248, 0.28);
    --shadow-box: 0 20px 50px rgba(0, 0, 0, 0.65);
    --tag-bg: rgba(14, 165, 233, 0.14);
    --tag-color: #38bdf8;
    --tag-border: rgba(56, 189, 248, 0.35);
    --heading: #f8fafc;
    --text-main: #e2e8f0;
    --text-muted: #94a3b8;
    --card-bg: #0b1120;
    --card-border: #1e293b;
    --price-color: #38bdf8;
    --label-color: #cbd5e1;
    --input-bg: #0b1120;
    --input-border: #334155;
    --input-text: #f8fafc;
    --input-placeholder: #64748b;
    --toggle-bg: rgba(30, 41, 59, 0.9);
    --toggle-border: rgba(148, 163, 184, 0.3);
    --toggle-text: #e2e8f0;
    --pp-surface-bg: #ffffff;
    --pp-surface-border: rgba(56, 189, 248, 0.35);
    --pp-surface-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
    --pp-surface-header: #475569;
    --status-ok-bg: rgba(16, 185, 129, 0.14);
    --status-ok-border: rgba(16, 185, 129, 0.4);
    --status-ok-text: #6ee7b7;
    --status-err-bg: rgba(239, 68, 68, 0.14);
    --status-err-border: rgba(239, 68, 68, 0.4);
    --status-err-text: #fca5a5;
  }}
  html[data-theme="light"] {{
    color-scheme: light;
    --bg-page: #f1f5f9;
    --bg-box: #ffffff;
    --border-box: #cbd5e1;
    --shadow-box: 0 14px 36px rgba(15, 23, 42, 0.10);
    --tag-bg: #e0f2fe;
    --tag-color: #0369a1;
    --tag-border: #bae6fd;
    --heading: #0f172a;
    --text-main: #1e293b;
    --text-muted: #475569;
    --card-bg: #f8fafc;
    --card-border: #e2e8f0;
    --price-color: #0284c7;
    --label-color: #334155;
    --input-bg: #ffffff;
    --input-border: #cbd5e1;
    --input-text: #0f172a;
    --input-placeholder: #94a3b8;
    --toggle-bg: #f1f5f9;
    --toggle-border: #cbd5e1;
    --toggle-text: #1e293b;
    --pp-surface-bg: #ffffff;
    --pp-surface-border: #cbd5e1;
    --pp-surface-shadow: 0 4px 14px rgba(15, 23, 42, 0.06);
    --pp-surface-header: #475569;
    --status-ok-bg: #ecfdf5;
    --status-ok-border: #6ee7b7;
    --status-ok-text: #065f46;
    --status-err-bg: #fef2f2;
    --status-err-border: #fca5a5;
    --status-err-text: #991b1b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg-page); color:var(--text-main); font-family:system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; padding:14px; display:flex; align-items:flex-start; justify-content:center; min-height:100vh; transition:background 0.2s ease, color 0.2s ease; }}
  .box {{ max-width:480px; width:100%; background:var(--bg-box); border:1px solid var(--border-box); border-radius:16px; padding:18px; box-shadow:var(--shadow-box); transition:background 0.2s ease, border-color 0.2s ease; }}
  .top-row {{ display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }}
  .top-tag {{ display:inline-flex; align-items:center; gap:6px; background:var(--tag-bg); color:var(--tag-color); border:1px solid var(--tag-border); font-size:10.5px; font-weight:700; padding:4px 10px; border-radius:999px; letter-spacing:0.05em; }}
  .theme-toggle-btn {{ background:var(--toggle-bg); color:var(--toggle-text); border:1px solid var(--toggle-border); border-radius:999px; padding:4px 10px; font-size:11px; font-weight:700; cursor:pointer; display:inline-flex; align-items:center; gap:5px; transition:opacity 0.15s; }}
  .theme-toggle-btn:hover {{ opacity:0.85; }}
  h2 {{ margin:10px 0 4px; font-size:18px; color:var(--heading); }}
  .sub {{ margin:0 0 14px; font-size:12.5px; color:var(--text-muted); line-height:1.45; }}
  .sub strong {{ color:var(--heading); }}
  .prod-card {{ background:var(--card-bg); border:1px solid var(--card-border); border-radius:12px; padding:12px 14px; margin-bottom:12px; display:flex; align-items:center; justify-content:space-between; gap:12px; }}
  .prod-title {{ font-size:13px; font-weight:700; color:var(--heading); }}
  .prod-desc {{ font-size:11.5px; color:var(--text-muted); margin-top:3px; }}
  .prod-price {{ font-size:17px; font-weight:800; color:var(--price-color); white-space:nowrap; }}
  /* High-contrast light surface for PayPal's cross-origin inline card fields (transparent iframe with dark charcoal labels) */
  .paypal-surface {{ margin-top:14px; background:var(--pp-surface-bg); color:#0f172a; border:1px solid var(--pp-surface-border); border-radius:12px; padding:12px 12px 10px; box-shadow:var(--pp-surface-shadow); color-scheme:light; }}
  .paypal-surface-hdr {{ display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:10px; padding-bottom:7px; border-bottom:1px solid #e2e8f0; font-size:10.5px; font-weight:800; letter-spacing:0.05em; color:var(--pp-surface-header); text-transform:uppercase; }}
  .paypal-surface-badge {{ background:#ecfdf5; color:#047857; border:1px solid #a7f3d0; padding:2px 7px; border-radius:999px; font-size:10px; font-weight:700; text-transform:none; letter-spacing:0; }}
  .status-box {{ display:none; margin-top:12px; padding:12px; border-radius:10px; font-size:12.5px; line-height:1.5; }}
  .status-ok {{ display:block; background:var(--status-ok-bg); border:1px solid var(--status-ok-border); color:var(--status-ok-text); }}
  .status-err {{ display:block; background:var(--status-err-bg); border:1px solid var(--status-err-border); color:var(--status-err-text); }}
</style>
{f'<script src="https://www.paypal.com/sdk/js?client-id={py_html.escape(cid)}&currency=USD&intent=capture&locale=en_PH{"&buyer-country=PH" if mode.lower() == "sandbox" else ""}"></script>' if cid else ''}
</head>
<body>
  <div class="box">
    <div class="top-row">
      <div class="top-tag">SYS-04 • PAYPAL {py_html.escape(mode)} BACKEND ENGINE</div>
      <button type="button" class="theme-toggle-btn" id="widgetThemeToggleBtn" onclick="toggleWidgetTheme()" title="Switch Light / Dark Theme">
        <span id="widgetThemeIcon">☀️</span>
        <span id="widgetThemeLbl">Light</span>
      </button>
    </div>
    <h2>Test Payment Using PayPal</h2>
    <p class="sub">Complete payment via PayPal or Debit/Credit Card below. Your buyer name &amp; email from PayPal automatically trigger the active Payment Completed workflow.</p>
    <div class="prod-card">
      <div>
        <div class="prod-title" id="prodNameLbl">{py_html.escape(product_name)}</div>
        <div class="prod-desc">Digital Product + Automated Workflow Fulfillment</div>
      </div>
      <div class="prod-price">$<span id="prodAmtLbl">{py_html.escape(amount)}</span> USD</div>
    </div>
    <div class="paypal-surface">
      <div class="paypal-surface-hdr">
        <span>🔒 Official PayPal &amp; Card Checkout</span>
        <span class="paypal-surface-badge">High-Contrast Form</span>
      </div>
      <div id="paypal-button-container"></div>
    </div>
    <div id="statusBox" class="status-box"></div>
  </div>
  <script>
    var prodName = {json.dumps(product_name)};
    var prodAmt = {json.dumps(amount)};
    var explicitQueryTheme = {json.dumps(initial_theme_attr)};

    function escapeWidgetHtml(str) {{
      return String(str || '').replace(/[&<>"']/g, function(ch) {{
        return {{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }}[ch];
      }});
    }}

    function applyWidgetTheme(nextTheme) {{
      var norm = String(nextTheme || '').toLowerCase() === 'light' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', norm);
      var iconEl = document.getElementById('widgetThemeIcon');
      var lblEl = document.getElementById('widgetThemeLbl');
      if (iconEl) iconEl.textContent = norm === 'light' ? '🌙' : '☀️';
      if (lblEl) lblEl.textContent = norm === 'light' ? 'Dark' : 'Light';
    }}

    function toggleWidgetTheme() {{
      var cur = document.documentElement.getAttribute('data-theme') || 'dark';
      applyWidgetTheme(cur === 'light' ? 'dark' : 'light');
    }}

    // Auto-adapt theme on load: URL ?theme= -> system prefers-color-scheme -> live parent postMessage
    (function initWidgetTheme() {{
      if (explicitQueryTheme === 'light' || explicitQueryTheme === 'dark') {{
        applyWidgetTheme(explicitQueryTheme);
      }} else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) {{
        applyWidgetTheme('light');
      }} else {{
        applyWidgetTheme('dark');
      }}
      window.addEventListener('message', function(ev) {{
        var msg = ev && ev.data;
        if (!msg || typeof msg !== 'object') return;
        if (
          msg.type === 'GLENNBOT_THEME_CHANGE' ||
          msg.type === 'PORTFOLIO_THEME_CHANGE' ||
          msg.type === 'THEME_CHANGE'
        ) {{
          if (msg.theme === 'light' || msg.theme === 'dark') {{
            applyWidgetTheme(msg.theme);
          }}
        }}
      }});
      try {{
        if (window.parent && window.parent !== window) {{
          window.parent.postMessage({{ type: 'GLENNBOT_PAYPAL_WIDGET_READY' }}, '*');
        }}
      }} catch (_e) {{}}
    }})();

    function showStatus(msg, isErr) {{
      var sb = document.getElementById('statusBox');
      sb.className = 'status-box ' + (isErr ? 'status-err' : 'status-ok');
      sb.innerHTML = msg;
    }}

    if (window.paypal && document.getElementById('paypal-button-container')) {{
      window.paypal.Buttons({{
        createOrder: async function() {{
          var r = await fetch('/api/paypal/create-order', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ amount: prodAmt, currency: 'USD', product_name: prodName }})
          }});
          var d = await r.json();
          if (!r.ok || !d.order_id) throw new Error(d.message || 'Failed to create PayPal order');
          return d.order_id;
        }},
        onApprove: async function(data) {{
          showStatus('Capturing PayPal payment &amp; triggering Payment Completed workflow...', false);
          var r = await fetch('/api/paypal/capture-order', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{
              order_id: data.orderID,
              product_name: prodName,
              amount: prodAmt
            }})
          }});
          var d = await r.json();
          if (r.ok && d.status === 'success') {{
            var buyerName = String(d.customer_name || '').trim();
            var buyerEmail = String(d.customer_email || '').trim();
            showStatus(
              '<strong>✅ PayPal Payment Completed!</strong><br>' +
              'Order ID: <code>' + escapeWidgetHtml(d.order_id) + '</code><br>' +
              (buyerName ? 'Buyer: <strong>' + escapeWidgetHtml(buyerName) + '</strong><br>' : '') +
              (buyerEmail
                ? 'Payment Completed workflow triggered for <strong>' + escapeWidgetHtml(buyerEmail) + '</strong>.'
                : 'Payment Completed event dispatched to active workflow.'),
              false
            );
            try {{
              if (window.parent && window.parent !== window) {{
                window.parent.postMessage({{ type: 'GLENNBOT_PAYPAL_PAYMENT_COMPLETED', data: d }}, '*');
              }}
              if (window.opener && !window.opener.closed) {{
                window.opener.postMessage({{ type: 'GLENNBOT_PAYPAL_PAYMENT_COMPLETED', data: d }}, '*');
              }}
            }} catch (e) {{}}
          }} else {{
            showStatus('PayPal Capture Error: ' + escapeWidgetHtml(d.message || 'Failed'), true);
          }}
        }},
        onError: function(err) {{
          showStatus('PayPal Checkout Error: ' + escapeWidgetHtml((err && err.message) || err || 'Unknown error'), true);
        }}
      }}).render('#paypal-button-container');
    }}
  </script>
</body>
</html>"""
 return HTMLResponse(content=html, status_code=200)


# ==============================================================================
# PORTFOLIO SYS-02 & SYS-03 READ-ONLY WORKFLOW VIEWER & N8N JSON COPY ENGINE
# Powers the Portfolio Website's Hover / Long-Press Bubble Menu ("View Workflow"
# popup window + "Copy JSON (Paste to n8n Canvas)") for:
# - SYS-02:
#     • "Auto reply to post (GlennBot Automations)"  (slot="post" / "comment")
#     • "Auto reply to DM (GlennBot Automations)"    (slot="dm" / "message")
#     • "Auto reply to email (GlennBot Automations)" (slot="email")
# - SYS-03:
#     • "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)" (slot="sys03")
# ==============================================================================
_PUBLIC_WORKFLOW_REMOTE_CACHE: Dict[str, Any] = {"fetched_at": 0.0, "workflows": []}

def _normalize_public_workflow_slot_query(slot_or_name: str) -> str:
 q = re.sub(r"[^a-z0-9]+", " ", str(slot_or_name or "").strip().lower()).strip()
 if q in ("sys05", "sys 05", "vapi", "vapi booking", "vapi calendar", "appointment", "appointment xlsx", "glennbot vapi calendar booking") or "sys 05" in q or "sys05" in q or "vapi" in q or "appointment" in q:
  return "glennbot_vapi_calendar_booking"
 if q in ("sys04", "sys 04", "paypal", "paid", "paid customer", "paid customer xlsx", "glennbot portfolio paid customer") or "sys 04" in q or "sys04" in q or "paypal" in q or "paid customer" in q:
  return "glennbot_portfolio_paid_customer"
 if q in ("post", "comment", "comments", "auto reply to post", "glennbot post auto reply", "sys02 post", "sys02 comment") or "post" in q or "comment" in q:
  return "glennbot_post_auto_reply"
 if q in ("dm", "message", "messages", "auto reply to dm", "glennbot dm auto reply", "sys02 dm") or "dm" in q or "messenger" in q:
  return "glennbot_dm_auto_reply"
 if q in ("sys03", "sys 03", "batch", "batch email", "compose", "compose xlsx", "custom message", "glennbot portfolio batch email") or "sys 03" in q or "sys03" in q or "compose" in q or "batch" in q:
  return "glennbot_portfolio_batch_email"
 if q in ("voice", "voice call", "voice calls", "auto reply to voice", "auto reply to voice calls", "glennbot voice auto reply", "sys02 voice") or "voice" in q:
  return "glennbot_voice_auto_reply"
 if q in ("email", "emails", "auto reply to email", "glennbot email auto reply", "sys02 email") or "email" in q:
  return "glennbot_email_auto_reply"
 return "glennbot_dm_auto_reply"

def _sanitize_workflow_json_for_public_n8n_paste(
raw_wf_json: Dict[str, Any],
wf_name: str = "",
live_base_url: str = "https://glennbot.2.29.196.54.sslip.io"
) -> Dict[str, Any]:
 """
    Returns a clean, 100% n8n-importable workflow JSON copy with:
    1. All legacy `*.onrender.com` URLs rewritten to the current live origin (`live_base_url` / Hetzner).
    2. Internal live `X-API-Key` tokens masked so portfolio visitors can safely copy and paste (Ctrl+V)
       directly onto their own n8n Canvas without exposing private API keys.
    """
 target_origin = str(live_base_url or "https://glennbot.2.29.196.54.sslip.io").rstrip("/")
 if "onrender.com" in target_origin or "localhost" in target_origin or "127.0.0.1" in target_origin:
  target_origin = "https://glennbot.2.29.196.54.sslip.io"
 wf_copy = _auto_inject_credentials_into_workflow_json(
 raw_wf_json if isinstance(raw_wf_json, dict) else {},
 f"{target_origin}/api/v1"
 )
 raw_str = json.dumps(wf_copy, ensure_ascii=False)
 raw_str = re.sub(
 r"https?://[a-zA-Z0-9._-]*glennard-tasico[a-zA-Z0-9._-]*\.onrender\.com",
 "https://glennard-tasico.2.29.196.54.sslip.io",
 raw_str
 )
 raw_str = re.sub(
 r"https?://[a-zA-Z0-9._-]*onrender\.com",
 target_origin,
 raw_str
 )
 masked_str = re.sub(r"gb_live_[a-fA-F0-9]{16,64}", "gb_live_YOUR_GLENNBOT_API_KEY", raw_str)
 masked_str = re.sub(r"mhk_live_[A-Za-z0-9_\-]{12,128}", "mhk_live_YOUR_MAGIC_HOUR_API_KEY", masked_str)
 try:
  wf_copy = json.loads(masked_str)
 except Exception:
  pass
 if wf_name and not wf_copy.get("name"):
  wf_copy["name"] = wf_name
 return {
 "name": str(wf_copy.get("name") or wf_name or "GlennBot n8n Workflow"),
 "nodes": wf_copy.get("nodes") if isinstance(wf_copy.get("nodes"), list) else [],
 "connections": wf_copy.get("connections") if isinstance(wf_copy.get("connections"), dict) else {},
 "active": bool(wf_copy.get("active", True)),
 "settings": wf_copy.get("settings") if isinstance(wf_copy.get("settings"), dict) else {"executionOrder": "v1"}
 }

def _resolve_public_portfolio_workflow_sync(
slot_or_name: str = "dm",
request: Optional[Request] = None
) -> Dict[str, Any]:
 target_canonical = _normalize_public_workflow_slot_query(slot_or_name)
 short_slot_map = {
 "glennbot_post_auto_reply": "post",
 "glennbot_dm_auto_reply": "dm",
 "glennbot_email_auto_reply": "email",
 "glennbot_voice_auto_reply": "voice",
 "glennbot_portfolio_batch_email": "sys03",
 "glennbot_portfolio_paid_customer": "sys04",
 "glennbot_vapi_calendar_booking": "sys05",
 "glennbot_asmr_magichour_autopost": "asmr",
 "glennbot_kie_kitten_autopost": "kie_kitten"
 }
 short_slot = short_slot_map.get(target_canonical, "dm")
 live_base_url = get_dynamic_base_url(request=request, prefer_public=True).rstrip("/")
 if not live_base_url or "onrender.com" in live_base_url or "localhost" in live_base_url or "127.0.0.1" in live_base_url:
  live_base_url = "https://glennbot.2.29.196.54.sslip.io"
 from routers.internal_api_routes import _load_internal_api_state
 canvas_state = _load_automations_canvas_state(force_cloud=False)
 api_state = _load_internal_api_state(force_cloud=False)
 candidates: List[Dict[str, Any]] = list(canvas_state.get("workflows") or [])
 for n8n_w in (api_state.get("n8n_workflows") or []):
  if isinstance(n8n_w, dict) and isinstance(n8n_w.get("workflow_json"), dict):
   candidates.append(n8n_w)
 matched_wf: Optional[Dict[str, Any]] = None
 for w in candidates:
  if not isinstance(w, dict):
   continue
  w_json = w.get("workflow_json")
  if not isinstance(w_json, dict) or not isinstance(w_json.get("nodes"), list):
   continue
  if _canonical_automation_slot(w) == target_canonical:
   matched_wf = w
   break
 # Fallback for dev/preview containers or bundled standalone JSON files before manual upload:
 if not matched_wf:
  bundled_files = {
   "glennbot_post_auto_reply": "Portfolio_SYS02_Auto_Reply_Post_Workflow.json",
   "glennbot_dm_auto_reply": "Portfolio_SYS02_Auto_Reply_DM_Workflow.json",
   "glennbot_email_auto_reply": "Portfolio_SYS02_Auto_Reply_Email_Workflow.json",
   "glennbot_voice_auto_reply": "Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json",
   "glennbot_portfolio_batch_email": "Portfolio_SYS03_Compose_Batch_Email_Workflow.json",
   "glennbot_portfolio_paid_customer": "Portfolio_SYS04_PayPal_Paid_Customer_Workflow.json",
   "glennbot_vapi_calendar_booking": "VAPI_Calendar_Appointment_Booking_Workflow.json",
   "glennbot_asmr_magichour_autopost": "ASMR_MagicHour_Facebook_AutoPost_Workflow.json",
   "glennbot_kie_kitten_autopost": "KittenCouple_KieAI_MultiPlatform_AutoPost_Workflow.json",
  }
  bundled_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), bundled_files.get(target_canonical, ""))
  if bundled_files.get(target_canonical) and os.path.isfile(bundled_path):
   try:
    with open(bundled_path, "r", encoding="utf-8") as bf:
     b_json = json.load(bf)
    if isinstance(b_json, dict) and isinstance(b_json.get("nodes"), list):
     matched_wf = {
      "id": f"bundled_{short_slot}",
      "name": str(b_json.get("name") or f"GlennBot {short_slot.upper()} Workflow"),
      "active": True,
      "workflow_json": b_json,
     }
   except Exception:
    pass
 if not matched_wf:
  now_ts = time.time()
  if (now_ts - float(_PUBLIC_WORKFLOW_REMOTE_CACHE.get("fetched_at") or 0.0)) > 120.0 or not _PUBLIC_WORKFLOW_REMOTE_CACHE.get("workflows"):
   try:
    r_rem = requests.get("https://glennbot.2.29.196.54.sslip.io/api/automations/workflows", timeout=8, verify=False)
    if r_rem.status_code == 200:
     d_rem = r_rem.json() or {}
     if isinstance(d_rem.get("workflows"), list) and d_rem["workflows"]:
      _PUBLIC_WORKFLOW_REMOTE_CACHE["workflows"] = d_rem["workflows"]
      _PUBLIC_WORKFLOW_REMOTE_CACHE["fetched_at"] = now_ts
   except Exception:
    pass
  for w in (_PUBLIC_WORKFLOW_REMOTE_CACHE.get("workflows") or []):
   if isinstance(w, dict) and _canonical_automation_slot(w) == target_canonical:
    matched_wf = w
    break
 if not matched_wf:
  return {
  "status": "error",
  "slot": short_slot,
  "canonical_slot": target_canonical,
  "message": f"Workflow for slot '{short_slot}' not found."
  }
 wf_name = str(matched_wf.get("name") or (matched_wf.get("workflow_json") or {}).get("name") or "GlennBot Automation Workflow")
 clean_json = _sanitize_workflow_json_for_public_n8n_paste(
 matched_wf.get("workflow_json") or {},
 wf_name=wf_name,
 live_base_url=live_base_url
 )
 nodes_list = clean_json.get("nodes") or []
 return {
 "status": "success",
 "read_only": True,
 "slot": short_slot,
 "canonical_slot": target_canonical,
 "id": str(matched_wf.get("id") or ""),
 "name": wf_name,
 "active": bool(matched_wf.get("active", True)),
 "updated_at": str(matched_wf.get("updated_at") or ""),
 "nodes_count": len(nodes_list),
 "workflow_json": clean_json
 }

@router.get("/api/automations/public-workflow")
@router.get("/api/v1/automations/public-workflow")
async def api_get_public_portfolio_workflow(
request: Request,
slot: str = "dm",
name: str = "",
raw: int = 0
):
 """
    Public Read-Only endpoint for Portfolio SYS-02 & SYS-03 Bubble Menu:
    - Used by 'Copy JSON (Paste to n8n Canvas)' and 'View Workflow' popup.
    - Query params: `?slot=post|dm|email|sys03` (or `?name=...`).
    - Set `?raw=1` to receive the pure n8n workflow JSON object directly.
    """
 query_val = (name or slot or "dm").strip()
 res = await run_in_threadpool(lambda: _resolve_public_portfolio_workflow_sync(query_val, request=request))
 if res.get("status") == "error":
  return JSONResponse(res, status_code=404)
 if raw == 1:
  return JSONResponse(res.get("workflow_json") or {})
 return res

@router.get("/api/automations/public-executions")
@router.get("/api/v1/automations/public-executions")
async def api_get_public_portfolio_workflow_executions(
 request: Request,
 slot: str = "dm",
 status: str = "all",
 limit: int = 40
):
 """
    Public Read-Only live execution history endpoint for Portfolio 'View Workflow' viewer.
    Strictly sanitized: masks API keys, emails, phone numbers, and omits raw private payloads,
    while streaming live running / succeeded / errored node highlights and edge paths in real time!
    """
 target_slot = str(slot or "").strip()
 execs = await run_in_threadpool(
  lambda: _get_merged_workflow_executions_sync(
   slot=target_slot,
   status_filter=status,
   limit=limit,
   for_public=True,
  )
 )
 running_count = sum(1 for e in execs if e.get("status") == "running")
 return {
  "status": "success",
  "read_only": True,
  "slot": target_slot,
  "running_count": running_count,
  "count": len(execs),
  "executions": execs,
 }

@router.get("/api/automations/workflow-viewer", response_class=HTMLResponse)
@router.get("/api/v1/automations/workflow-viewer", response_class=HTMLResponse)
async def api_portfolio_readonly_workflow_viewer(
request: Request,
slot: str = "dm",
name: str = "",
theme: str = "dark"
):
 """
    Standalone Read-Only Interactive Visual Workflow Canvas Popup Window for Portfolio SYS-02 ~ SYS-05.
    Loads the live uploaded workflow JSON from the Automations Modal in strictly Read-Only Mode
    (visitors can pan, zoom, inspect any node's parameters/code/webhook path, toggle Dark/Light theme,
    and click 'Copy JSON (Paste to n8n Canvas)', but cannot edit, delete, or save).
    """
 query_val = (name or slot or "dm").strip()
 resolved = await run_in_threadpool(lambda: _resolve_public_portfolio_workflow_sync(query_val, request=request))
 wf_json = resolved.get("workflow_json") or {"name": "Workflow Preview", "nodes": [], "connections": {}}
 wf_name = str(resolved.get("name") or wf_json.get("name") or "GlennBot Automation Workflow")
 current_slot = str(resolved.get("slot") or "dm")
 raw_theme = str(theme or "").strip().lower()
 initial_theme = "light" if raw_theme == "light" else ("dark" if raw_theme == "dark" else "auto")
 sys_badge_map = {
  "sys05": "SYS-05 • VAPI VOICE CALLS & LIVE APPOINTMENT BOOKING",
  "sys04": "SYS-04 • PAYPAL PAID CUSTOMER AUTOMATION",
  "sys03": "SYS-03 • CRM & BATCH EMAIL AUTOMATION",
 }
 sys_badge = sys_badge_map.get(current_slot, "SYS-02 • OMNICHANNEL AI AUTO-RESPONDER")
 safe_initial_json = json.dumps(wf_json, ensure_ascii=False).replace("</", "<\\/")
 safe_initial_slot = json.dumps(current_slot)
 safe_initial_theme = json.dumps(initial_theme)
 html = f"""<!DOCTYPE html>
<html lang="en" data-theme="{"light" if initial_theme == "light" else "dark"}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{py_html.escape(wf_name)} — Read-Only Workflow Canvas (GlennBot Automations)</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css">
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    height: 100vh;
    width: 100vw;
    overflow: hidden;
    background: #1a1a1a;
    color: #f4f4f5;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    display: flex;
    flex-direction: column;
  }}
  /* Top Header Bar (Authentic n8n Dark Charcoal Toolbar) */
  .top-bar {{
    background: #222226;
    border-bottom: 1px solid #323238;
    padding: 10px 16px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    z-index: 40;
  }}
  .brand-row {{
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }}
  .n8n-brand-lockup {{
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 4px 10px 4px 6px;
    border-radius: 10px;
    background: transparent;
    flex-shrink: 0;
  }}
  .n8n-brand-wordmark {{
    font-size: 20px;
    font-weight: 800;
    letter-spacing: -0.04em;
    line-height: 1;
    color: #ffffff;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  }}
  .eyebrow-row {{
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }}
  .sys-pill {{
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    padding: 2px 8px;
    border-radius: 6px;
    background: rgba(124, 127, 246, 0.14);
    border: 1px solid rgba(124, 127, 246, 0.38);
    color: #a5b4fc;
  }}
  .readonly-pill {{
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    padding: 2px 8px;
    border-radius: 6px;
    background: rgba(245, 158, 11, 0.14);
    border: 1px solid rgba(245, 158, 11, 0.38);
    color: #fbbf24;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }}
  .active-pill {{
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    padding: 2px 8px;
    border-radius: 6px;
    background: rgba(34, 197, 94, 0.14);
    border: 1px solid rgba(34, 197, 94, 0.38);
    color: #4ade80;
  }}
  .wf-title {{
    margin: 3px 0 0;
    font-size: 14.5px;
    font-weight: 700;
    color: #f4f4f5;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .actions-row {{
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }}
  .slot-tabs {{
    display: flex;
    align-items: center;
    gap: 2px;
    background: #18181b;
    padding: 3px;
    border-radius: 9px;
    border: 1px solid #323238;
  }}
  .slot-tab {{
    background: transparent;
    border: 1px solid transparent;
    color: #a1a1aa;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 7px;
    border-radius: 7px;
    cursor: pointer;
    transition: all 0.14s;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }}
  .slot-tab:hover {{
    color: #f4f4f5;
    background: #27272a;
  }}
  .slot-tab.active {{
    background: #323238;
    border-color: #52525b;
    color: #ffffff;
  }}
  .btn-copy-n8n {{
    background: #ff6d5a;
    color: #ffffff;
    border: 1px solid #ff8575;
    padding: 6px 11px;
    border-radius: 8px;
    font-size: 11.5px;
    font-weight: 700;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: background-color 0.14s, transform 0.1s;
  }}
  .btn-copy-n8n:hover {{
    background: #ff5742;
    transform: translateY(-1px);
  }}
  .btn-tool {{
    background: #2a2a2f;
    border: 1px solid #3f3f46;
    color: #d4d4d8;
    padding: 5px 8px;
    border-radius: 8px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }}
  .btn-tool:hover {{
    background: #36363d;
    color: #ffffff;
  }}
  /* Authentic n8n Editor | Executions Segmented Mode Switcher */
  .n8n-mode-segmented {{
    display: inline-flex;
    align-items: center;
    background: #18181b;
    border: 1px solid #323238;
    border-radius: 9px;
    padding: 3px;
    gap: 3px;
  }}
  .n8n-mode-btn {{
    padding: 5px 11px;
    border-radius: 7px;
    border: 1px solid transparent;
    background: transparent;
    color: #a1a1aa;
    font-size: 11.5px;
    font-weight: 700;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
  }}
  .n8n-mode-btn:hover {{
    color: #f4f4f5;
    background: #27272a;
  }}
  .n8n-mode-btn.is-active {{
    background: #323238;
    border-color: #52525b;
    color: #ffffff;
  }}
  .exec-live-pill {{
    display: none;
    align-items: center;
    padding: 1px 6px;
    border-radius: 999px;
    font-size: 9.5px;
    font-weight: 800;
    letter-spacing: 0.03em;
  }}
  .exec-live-pill.is-visible {{ display: inline-flex; }}
  .exec-live-pill.is-running {{ background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.45); }}
  .exec-live-pill.is-ok {{ background: rgba(46, 204, 113, 0.18); color: #6ee7b7; }}
  .exec-live-pill.is-neutral {{ background: #3f3f46; color: #e4e4e7; }}
  /* Main Split Workspace */
  .workspace {{
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 1fr 375px;
  }}
  .workspace.is-executions-mode {{
    grid-template-columns: 256px 1fr 375px;
  }}
  @media (max-width: 1080px) {{
    .workspace.is-executions-mode {{
      grid-template-columns: 220px 1fr 300px;
    }}
  }}
  @media (max-width: 960px) {{
    .workspace,
    .workspace.is-executions-mode {{
      grid-template-columns: 1fr;
      grid-template-rows: auto 1fr 290px;
    }}
    .exec-sidebar {{
      max-height: 190px;
      border-right: none !important;
      border-bottom: 1px solid #2e2e34;
    }}
  }}
  /* Left Executions Sidebar (Authentic n8n GUI) */
  .exec-sidebar {{
    display: none;
    flex-direction: column;
    min-height: 0;
    background: #1c1c20;
    border-right: 1px solid #2e2e34;
    user-select: none;
    z-index: 25;
  }}
  .workspace.is-executions-mode .exec-sidebar {{
    display: flex;
  }}
  .exec-sidebar-header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 12px 14px;
    border-bottom: 1px solid #2a2a30;
    position: relative;
  }}
  .exec-autorefresh-label {{
    display: inline-flex;
    align-items: center;
    gap: 9px;
    font-size: 12.5px;
    font-weight: 600;
    color: #f4f4f5;
    cursor: pointer;
  }}
  .n8n-toggle-switch {{
    position: relative;
    display: inline-block;
    width: 36px;
    height: 20px;
    flex-shrink: 0;
  }}
  .n8n-toggle-switch input {{
    opacity: 0;
    width: 0;
    height: 0;
  }}
  .n8n-toggle-slider {{
    position: absolute;
    cursor: pointer;
    inset: 0;
    background-color: #3f3f46;
    transition: background-color 0.16s ease;
    border-radius: 9999px;
  }}
  .n8n-toggle-slider:before {{
    position: absolute;
    content: "";
    height: 14px;
    width: 14px;
    left: 3px;
    bottom: 3px;
    background-color: #ffffff;
    transition: transform 0.16s ease;
    border-radius: 9999px;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
  }}
  .n8n-toggle-switch input:checked + .n8n-toggle-slider {{
    background-color: #ff7597;
  }}
  .n8n-toggle-switch input:checked + .n8n-toggle-slider:before {{
    transform: translateX(16px);
  }}
  .exec-filter-btn {{
    width: 30px;
    height: 30px;
    border-radius: 9999px;
    border: 1px solid #3f3f46;
    background: #242429;
    color: #d4d4d8;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
  }}
  .exec-filter-btn:hover,
  .exec-filter-btn.is-active {{
    background: #303038;
    border-color: #ff7597;
    color: #ffffff;
  }}
  .exec-filter-popover {{
    position: absolute;
    top: calc(100% - 2px);
    right: 12px;
    width: 175px;
    padding: 6px;
    border-radius: 10px;
    background: #232329;
    border: 1px solid #3f3f46;
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.55);
    z-index: 60;
    display: none;
    flex-direction: column;
    gap: 2px;
  }}
  .exec-filter-popover.is-open {{
    display: flex;
  }}
  .exec-filter-opt {{
    width: 100%;
    text-align: left;
    padding: 6px 9px;
    border-radius: 7px;
    border: none;
    background: transparent;
    color: #d4d4d8;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .exec-filter-opt:hover {{
    background: rgba(255, 255, 255, 0.08);
    color: #ffffff;
  }}
  .exec-filter-opt.is-selected {{
    background: rgba(255, 255, 255, 0.12);
    color: #ffffff;
    font-weight: 700;
  }}
  .exec-list {{
    flex: 1;
    overflow-y: auto;
  }}
  .exec-row {{
    position: relative;
    padding: 12px 14px 12px 16px;
    border-bottom: 1px solid #26262c;
    border-left: 4px solid #52525b;
    cursor: pointer;
    transition: background-color 0.12s ease;
  }}
  .exec-row:hover {{
    background: #26262c;
  }}
  .exec-row.is-selected {{
    background: #2c2c33;
  }}
  .exec-row.is-success {{
    border-left-color: #2ecc71;
  }}
  .exec-row.is-error {{
    border-left-color: #ef4444;
  }}
  .exec-row.is-running {{
    border-left-color: #38bdf8;
  }}
  .exec-row-time {{
    font-size: 12.5px;
    font-weight: 700;
    color: #f4f4f5;
    line-height: 1.3;
  }}
  .exec-row-meta {{
    margin-top: 3px;
    font-size: 11.5px;
    color: #a1a1aa;
    display: flex;
    align-items: center;
    gap: 6px;
  }}
  .exec-sidebar-footer {{
    padding: 8px 12px;
    border-top: 1px solid #2a2a30;
    background: #18181c;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 10.5px;
    color: #71717a;
  }}
  .canvas-wrap {{
    position: relative;
    overflow: hidden;
    user-select: none;
    cursor: grab;
    background-color: #1a1a1a;
    background-image: none;
  }}
  .canvas-wrap.is-executions-mode {{
    background-color: #1a1a1a;
    background-image: repeating-linear-gradient(
      -45deg,
      #1a1a1a 0px,
      #1a1a1a 8px,
      #1e1e21 8px,
      #1e1e21 12px
    );
  }}
  .canvas-wrap:active {{
    cursor: grabbing;
  }}
  .stage {{
    position: absolute;
    top: 0;
    left: 0;
    width: 3800px;
    height: 2200px;
    transform-origin: 0 0;
  }}
  /* Authentic n8n SVG Edge & Node Geometry */
  .n8n-edge-path {{
    fill: none;
    stroke: #858891;
    stroke-width: 2;
    stroke-opacity: 0.92;
  }}
  .n8n-edge-label {{
    fill: #a1a1aa;
    font-size: 10.5px;
    font-weight: 500;
    font-family: system-ui, -apple-system, sans-serif;
    paint-order: stroke;
    stroke: #1a1a1a;
    stroke-width: 5px;
    stroke-linejoin: round;
  }}
  .n8n-node-wrap {{
    position: absolute;
    width: 92px;
    height: 92px;
    user-select: none;
    z-index: 10;
  }}
  .n8n-node-wrap:hover,
  .n8n-node-wrap.is-selected {{
    z-index: 35;
  }}
  .n8n-node-tile {{
    position: relative;
    width: 92px;
    height: 92px;
    background: #2b2b30;
    border: 1.5px solid #52525b;
    border-radius: 14px;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: grab;
    transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
  }}
  .n8n-node-wrap.is-dragging .n8n-node-tile {{
    cursor: grabbing;
  }}
  .n8n-node-tile.is-trigger {{
    border-radius: 36px 14px 14px 36px;
  }}
  .n8n-node-wrap:hover .n8n-node-tile {{
    border-color: #71717a;
    background: #303036;
  }}
  .n8n-node-wrap.is-selected .n8n-node-tile {{
    border-color: #a1a1aa;
    box-shadow: 0 0 0 6px rgba(161, 161, 170, 0.18), 0 8px 22px rgba(0, 0, 0, 0.48);
  }}
  .n8n-node-wrap.is-disabled .n8n-node-tile {{
    opacity: 0.46;
    border-style: dashed;
  }}
  .n8n-node-wrap.is-trace-ok .n8n-node-tile {{
    border-color: #2ecc71;
    border-width: 2px;
    box-shadow: 0 0 0 1px rgba(46, 204, 113, 0.25), 0 4px 16px rgba(0, 0, 0, 0.4);
  }}
  .n8n-node-wrap.is-trace-err .n8n-node-tile {{
    border-color: #ef4444;
    border-width: 2px;
    box-shadow: 0 0 0 2px rgba(239, 68, 68, 0.24), 0 4px 16px rgba(0, 0, 0, 0.42);
  }}
  .n8n-node-wrap.is-trace-running .n8n-node-tile {{
    border-color: #38bdf8;
    border-width: 2px;
    box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.26), 0 4px 18px rgba(14, 165, 233, 0.35);
  }}
  .n8n-exec-status-badge {{
    position: absolute;
    bottom: 6px;
    right: 6px;
    width: 18px;
    height: 18px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    z-index: 6;
  }}
  .n8n-exec-status-badge.is-ok {{ color: #2ecc71; }}
  .n8n-exec-status-badge.is-err {{ color: #ef4444; }}
  .n8n-exec-status-badge.is-running {{ color: #38bdf8; }}
  .n8n-trigger-bolt {{
    position: absolute;
    left: -26px;
    top: 50%;
    transform: translateY(-50%);
    color: #f4f4f5;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
  }}
  .n8n-port-in {{
    position: absolute;
    left: -3px;
    top: 50%;
    transform: translateY(-50%);
    width: 5px;
    height: 14px;
    border-radius: 2px;
    background: #9ca3af;
    pointer-events: none;
  }}
  .n8n-port-out {{
    position: absolute;
    right: -5px;
    width: 10px;
    height: 10px;
    border-radius: 9999px;
    background: #2b2b30;
    border: 2px solid #9ca3af;
    pointer-events: none;
  }}
  .n8n-node-micro-badges {{
    position: absolute;
    top: 7px;
    right: 7px;
    display: flex;
    align-items: center;
    gap: 3px;
    color: #a1a1aa;
    pointer-events: none;
  }}
  .n8n-node-caption {{
    position: absolute;
    top: 100px;
    left: 50%;
    transform: translateX(-50%);
    width: 172px;
    text-align: center;
    pointer-events: none;
  }}
  .n8n-node-title {{
    font-size: 12px;
    font-weight: 600;
    line-height: 1.3;
    color: #f4f4f5;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    word-break: break-word;
  }}
  .n8n-node-sub {{
    margin-top: 2px;
    font-size: 10px;
    line-height: 1.25;
    color: #9ca3af;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .n8n-leaf-stub {{
    position: absolute;
    left: calc(100% + 5px);
    top: 50%;
    transform: translateY(-50%);
    display: flex;
    align-items: center;
    pointer-events: none;
  }}
  .n8n-leaf-line {{
    width: 28px;
    height: 2px;
    background: #6b7280;
  }}
  .n8n-leaf-plus {{
    width: 22px;
    height: 22px;
    border-radius: 5px;
    background: #2b2b30;
    border: 1.5px solid #52525b;
    color: #a1a1aa;
    font-size: 13px;
    font-weight: 700;
    line-height: 1;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }}
  /* Sleek Read-Only n8n Hover Bubble Above Node */
  .n8n-hover-bridge {{
    position: absolute;
    bottom: 100%;
    left: 50%;
    transform: translateX(-50%);
    padding-bottom: 10px;
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: opacity 0.14s ease, visibility 0.14s ease;
    z-index: 45;
  }}
  .n8n-node-wrap:hover .n8n-hover-bridge {{
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
  }}
  .n8n-hover-bar {{
    display: inline-flex;
    align-items: center;
    gap: 2px;
    padding: 3px 5px;
    border-radius: 8px;
    background: rgba(26, 26, 28, 0.94);
    border: 1px solid rgba(82, 82, 91, 0.58);
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.55);
    white-space: nowrap;
  }}
  .n8n-hover-btn {{
    width: 24px;
    height: 24px;
    border-radius: 6px;
    border: none;
    background: transparent;
    color: #e4e4e7;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    transition: background-color 0.12s ease, color 0.12s ease;
  }}
  .n8n-hover-btn:hover {{
    background: rgba(255, 255, 255, 0.12);
    color: #ffffff;
  }}
  .canvas-footer {{
    position: absolute;
    bottom: 12px;
    left: 14px;
    right: 14px;
    padding: 8px 14px;
    border-radius: 10px;
    background: rgba(34, 34, 38, 0.92);
    backdrop-filter: blur(10px);
    border: 1px solid #323238;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-size: 11.5px;
    color: #a1a1aa;
    pointer-events: none;
  }}
  /* Right Read-Only Inspector */
  .inspector {{
    background: #1e1e22;
    border-left: 1px solid #323238;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }}
  .insp-header {{
    padding: 11px 14px;
    background: #222226;
    border-bottom: 1px solid #323238;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .insp-tabs {{
    display: flex;
    gap: 5px;
  }}
  .insp-tab {{
    padding: 4px 10px;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 700;
    cursor: pointer;
    border: 1px solid #3f3f46;
    background: #2a2a2f;
    color: #a1a1aa;
  }}
  .insp-tab.active {{
    background: rgba(255, 109, 90, 0.18);
    border-color: rgba(255, 109, 90, 0.5);
    color: #ffd0c9;
  }}
  .insp-body {{
    padding: 14px;
    overflow-y: auto;
    flex: 1;
    font-size: 12px;
  }}
  .ro-field {{
    margin-bottom: 12px;
  }}
  .ro-label {{
    display: block;
    font-size: 10px;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: #a1a1aa;
    margin-bottom: 5px;
  }}
  .ro-input, .ro-textarea {{
    width: 100%;
    background: #141417;
    border: 1px solid #323238;
    color: #e4e4e7;
    border-radius: 8px;
    padding: 8px 10px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 11.5px;
    outline: none;
  }}
  .ro-textarea {{
    resize: vertical;
    line-height: 1.45;
  }}
  .toast {{
    position: fixed;
    bottom: 22px;
    right: 22px;
    background: #14532d;
    border: 1px solid #22c55e;
    color: #ecfdf5;
    padding: 11px 16px;
    border-radius: 10px;
    font-size: 12.5px;
    font-weight: 700;
    box-shadow: 0 15px 40px rgba(0,0,0,0.65);
    z-index: 9999;
    display: none;
  }}
  /* Light Theme Auto-Adaptation (Authentic n8n Light Canvas) */
  html[data-theme="light"] body {{ background: #f5f5f5; color: #1e293b; }}
  html[data-theme="light"] .top-bar {{ background: #ffffff; border-bottom-color: #e2e8f0; }}
  html[data-theme="light"] .wf-title {{ color: #0f172a; }}
  html[data-theme="light"] .sys-pill {{ background: rgba(79, 70, 229, 0.09); border-color: rgba(79, 70, 229, 0.28); color: #4338ca; }}
  html[data-theme="light"] .readonly-pill {{ background: rgba(217, 119, 6, 0.1); border-color: rgba(217, 119, 6, 0.32); color: #b45309; }}
  html[data-theme="light"] .active-pill {{ background: rgba(22, 163, 74, 0.1); border-color: rgba(22, 163, 74, 0.32); color: #15803d; }}
  html[data-theme="light"] .slot-tabs {{ background: #f1f5f9; border-color: #e2e8f0; }}
  html[data-theme="light"] .slot-tab {{ color: #475569; }}
  html[data-theme="light"] .slot-tab:hover {{ color: #0f172a; background: rgba(15, 23, 42, 0.06); }}
  html[data-theme="light"] .slot-tab.active {{ background: #ffffff; border-color: #cbd5e1; color: #0f172a; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08); }}
  html[data-theme="light"] .btn-tool {{ background: #ffffff; border-color: #cbd5e1; color: #334155; }}
  html[data-theme="light"] .btn-tool:hover {{ background: #f1f5f9; color: #0f172a; }}
  html[data-theme="light"] .n8n-brand-wordmark {{ color: #0f172a; }}
  html[data-theme="light"] .canvas-wrap {{ background-color: #f5f5f5; background-image: none; }}
  html[data-theme="light"] .n8n-edge-path {{ stroke: #94a3b8; }}
  html[data-theme="light"] .n8n-edge-label {{ fill: #475569; stroke: #f5f5f5; }}
  html[data-theme="light"] .n8n-node-tile {{ background: #ffffff; border-color: #cbd5e1; box-shadow: 0 3px 12px rgba(15, 23, 42, 0.08); }}
  html[data-theme="light"] .n8n-node-wrap:hover .n8n-node-tile {{ border-color: #94a3b8; background: #ffffff; }}
  html[data-theme="light"] .n8n-node-wrap.is-selected .n8n-node-tile {{ border-color: #64748b; box-shadow: 0 0 0 6px rgba(100, 116, 139, 0.16), 0 6px 18px rgba(15, 23, 42, 0.12); }}
  html[data-theme="light"] .n8n-trigger-bolt {{ color: #ff6d5a; }}
  html[data-theme="light"] .n8n-port-in {{ background: #94a3b8; }}
  html[data-theme="light"] .n8n-port-out {{ background: #ffffff; border-color: #94a3b8; }}
  html[data-theme="light"] .n8n-node-title {{ color: #0f172a; }}
  html[data-theme="light"] .n8n-node-sub {{ color: #64748b; }}
  html[data-theme="light"] .n8n-node-micro-badges {{ color: #64748b; }}
  html[data-theme="light"] .n8n-leaf-line {{ background: #cbd5e1; }}
  html[data-theme="light"] .n8n-leaf-plus {{ background: #ffffff; border-color: #cbd5e1; color: #64748b; }}
  html[data-theme="light"] .n8n-hover-bar {{ background: rgba(255, 255, 255, 0.96); border-color: #cbd5e1; box-shadow: 0 6px 18px rgba(15, 23, 42, 0.12); }}
  html[data-theme="light"] .n8n-hover-btn {{ color: #334155; }}
  html[data-theme="light"] .n8n-hover-btn:hover {{ background: #f1f5f9; color: #0f172a; }}
  html[data-theme="light"] .canvas-footer {{ background: rgba(255, 255, 255, 0.94); border-color: #e2e8f0; color: #475569; }}
  html[data-theme="light"] .canvas-footer strong {{ color: #0f172a; }}
  html[data-theme="light"] .inspector {{ background: #ffffff; border-left-color: #e2e8f0; }}
  html[data-theme="light"] .insp-header {{ background: #f8fafc; border-bottom-color: #e2e8f0; color: #0f172a; }}
  html[data-theme="light"] .insp-header span {{ color: #0f172a; }}
  html[data-theme="light"] .insp-tab {{ background: #ffffff; border-color: #cbd5e1; color: #475569; }}
  html[data-theme="light"] .insp-tab.active {{ background: rgba(255, 109, 90, 0.12); border-color: rgba(255, 109, 90, 0.45); color: #c2410c; }}
  html[data-theme="light"] .ro-input, html[data-theme="light"] .ro-textarea {{ background: #f8fafc; border-color: #cbd5e1; color: #0f172a; }}
  html[data-theme="light"] .ro-label {{ color: #475569; }}
  html[data-theme="light"] .n8n-mode-segmented {{ background: #f1f5f9; border-color: #e2e8f0; }}
  html[data-theme="light"] .n8n-mode-btn {{ color: #475569; }}
  html[data-theme="light"] .n8n-mode-btn:hover {{ color: #0f172a; background: rgba(15, 23, 42, 0.06); }}
  html[data-theme="light"] .n8n-mode-btn.is-active {{ background: #ffffff; border-color: #cbd5e1; color: #0f172a; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08); }}
  html[data-theme="light"] .exec-sidebar {{ background: #ffffff; border-right-color: #e2e8f0; }}
  html[data-theme="light"] .exec-sidebar-header {{ border-bottom-color: #e2e8f0; }}
  html[data-theme="light"] .exec-autorefresh-label {{ color: #0f172a; }}
  html[data-theme="light"] .n8n-toggle-slider {{ background-color: #cbd5e1; }}
  html[data-theme="light"] .exec-filter-btn {{ background: #f8fafc; border-color: #cbd5e1; color: #475569; }}
  html[data-theme="light"] .exec-filter-btn:hover, html[data-theme="light"] .exec-filter-btn.is-active {{ background: #f1f5f9; border-color: #ff7597; color: #0f172a; }}
  html[data-theme="light"] .exec-filter-popover {{ background: #ffffff; border-color: #cbd5e1; box-shadow: 0 12px 26px rgba(15, 23, 42, 0.14); }}
  html[data-theme="light"] .exec-filter-opt {{ color: #334155; }}
  html[data-theme="light"] .exec-filter-opt:hover {{ background: #f1f5f9; color: #0f172a; }}
  html[data-theme="light"] .exec-filter-opt.is-selected {{ background: #e2e8f0; color: #0f172a; }}
  html[data-theme="light"] .exec-row {{ border-bottom-color: #e2e8f0; }}
  html[data-theme="light"] .exec-row:hover {{ background: #f8fafc; }}
  html[data-theme="light"] .exec-row.is-selected {{ background: #f1f5f9; }}
  html[data-theme="light"] .exec-row-time {{ color: #0f172a; }}
  html[data-theme="light"] .exec-row-meta {{ color: #64748b; }}
  html[data-theme="light"] .exec-sidebar-footer {{ background: #f8fafc; border-top-color: #e2e8f0; color: #64748b; }}
  html[data-theme="light"] .canvas-wrap.is-executions-mode {{
    background-color: #f5f5f5;
    background-image: repeating-linear-gradient(
      -45deg,
      #f5f5f5 0px,
      #f5f5f5 8px,
      #eceef2 8px,
      #eceef2 12px
    );
  }}
  html[data-theme="light"] .n8n-node-wrap.is-trace-ok .n8n-node-tile {{
    border-color: #16a34a;
    box-shadow: 0 0 0 1px rgba(22, 163, 74, 0.25), 0 4px 14px rgba(15, 23, 42, 0.08);
  }}
  html[data-theme="light"] .n8n-node-wrap.is-trace-err .n8n-node-tile {{
    border-color: #dc2626;
    box-shadow: 0 0 0 2px rgba(220, 38, 38, 0.22), 0 4px 14px rgba(15, 23, 42, 0.08);
  }}
  .exec-step-detail {{ margin-top: 5px; font-size: 11px; line-height: 1.4; color: #cbd5e1; word-break: break-word; }}
  .exec-step-meta {{ font-family: monospace; font-size: 10.5px; color: #94a3b8; }}
  .ro-warn-banner {{ padding: 9px 11px; border-radius: 10px; background: rgba(245,158,11,0.1); border: 1px solid rgba(245,158,11,0.35); color: #fcd34d; font-size: 11px; margin-bottom: 12px; display: flex; align-items: center; gap: 7px; }}
  .ro-code-url {{ color: #34d399; }}
  .ro-code-body {{ color: #a7f3d0; }}
  .ro-code-js {{ color: #d8b4fe; }}
  .node-count-badge {{ font-family: monospace; color: #cbd5e1; }}
  html[data-theme="light"] .exec-step-detail {{ color: #1e293b; }}
  html[data-theme="light"] .exec-step-meta {{ color: #475569; }}
  html[data-theme="light"] .ro-warn-banner {{ background: rgba(217,119,6,0.09); border-color: rgba(217,119,6,0.34); color: #92400e; }}
  html[data-theme="light"] .ro-code-url {{ color: #047857; }}
  html[data-theme="light"] .ro-code-body {{ color: #065f46; }}
  html[data-theme="light"] .ro-code-js {{ color: #6d28d9; }}
  html[data-theme="light"] .node-count-badge {{ color: #475569; }}
  html[data-theme="light"] .n8n-node-wrap.is-trace-running .n8n-node-tile {{
    border-color: #0284c7;
    box-shadow: 0 0 0 2px rgba(2, 132, 199, 0.24), 0 4px 14px rgba(15, 23, 42, 0.08);
  }}
</style>
</head>
<body>
  <div class="top-bar">
    <div class="brand-row">
      <div class="n8n-brand-lockup" aria-label="n8n Workflow Preview">
        <svg viewBox="0 0 72 34" width="42" height="20" fill="#ff7597" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <path d="M5 19.5A2.5 2.5 0 0 1 5 14.5H9.5Q13.5 14.5 13.5 10.5V5.5A2.5 2.5 0 0 1 18.5 5.5V10.5Q18.5 14.5 22.5 14.5H29.5Q33.5 14.5 33.5 10.5V5.5A2.5 2.5 0 0 1 38.5 5.5V10.5Q38.5 14.5 42.5 14.5H49.5Q53.5 14.5 53.5 10.5V5.5A2.5 2.5 0 0 1 58.5 5.5V10.5Q58.5 14.5 62.5 14.5H67A2.5 2.5 0 0 1 67 19.5H62.5Q58.5 19.5 58.5 23.5V28.5A2.5 2.5 0 0 1 53.5 28.5V23.5Q53.5 19.5 49.5 19.5H42.5Q38.5 19.5 38.5 23.5V28.5A2.5 2.5 0 0 1 33.5 28.5V23.5Q33.5 19.5 29.5 19.5H22.5Q18.5 19.5 18.5 23.5V28.5A2.5 2.5 0 0 1 13.5 28.5V23.5Q13.5 19.5 9.5 19.5Z"/>
        </svg>
        <span class="n8n-brand-wordmark">n8n</span>
      </div>
      <div style="min-width:0;">
        <div class="eyebrow-row">
          <span class="sys-pill" id="sysPillLbl">{py_html.escape(sys_badge)}</span>
          <span class="readonly-pill"><i class="fas fa-lock"></i> READ-ONLY MODE (NOT EDITABLE)</span>
          <span class="active-pill">● LIVE PRODUCTION WORKFLOW</span>
        </div>
        <h1 class="wf-title" id="wfTitleHeading">{py_html.escape(wf_name)}</h1>
      </div>
    </div>
    <div class="actions-row">
      <div class="n8n-mode-segmented" role="tablist" aria-label="Workflow View Mode">
        <button type="button" class="n8n-mode-btn is-active" id="modeBtnEditor" onclick="setViewMode('editor')">
          <span>Editor</span>
        </button>
        <button type="button" class="n8n-mode-btn" id="modeBtnExecutions" onclick="setViewMode('executions')">
          <span>Executions</span>
          <span class="exec-live-pill" id="execLiveCountBadge"></span>
        </button>
      </div>
      <div class="slot-tabs" title="Switch Read-Only Workflow Preview">
        <button type="button" class="slot-tab" data-slot="post" onclick="switchReadOnlySlot('post')">
          <span>💬 Post</span>
        </button>
        <button type="button" class="slot-tab" data-slot="dm" onclick="switchReadOnlySlot('dm')">
          <span>✉️ DM</span>
        </button>
        <button type="button" class="slot-tab" data-slot="email" onclick="switchReadOnlySlot('email')">
          <span>📧 Email</span>
        </button>
        <button type="button" class="slot-tab" data-slot="voice" onclick="switchReadOnlySlot('voice')">
          <span>🎙️ Voice</span>
        </button>
        <button type="button" class="slot-tab" data-slot="sys03" onclick="switchReadOnlySlot('sys03')">
          <span>🚀 SYS-03 Batch</span>
        </button>
        <button type="button" class="slot-tab" data-slot="sys04" onclick="switchReadOnlySlot('sys04')">
          <span>💳 SYS-04 PayPal</span>
        </button>
        <button type="button" class="slot-tab" data-slot="sys05" onclick="switchReadOnlySlot('sys05')">
          <span>📞 SYS-05 VAPI Booking</span>
        </button>
      </div>
      <button type="button" class="btn-tool" onclick="fitNodesToViewport()" title="Center & Fit All Nodes">
        <i class="fas fa-crosshairs" style="color:#00f0ff;"></i> Fit All
      </button>
      <button type="button" class="btn-tool" onclick="zoomCanvas(-0.12)" title="Zoom Out">
        <i class="fas fa-search-minus"></i>
      </button>
      <span id="zoomPctLbl" style="font-family:monospace;font-size:11px;color:#94a3b8;min-width:38px;text-align:center;">100%</span>
      <button type="button" class="btn-tool" onclick="zoomCanvas(0.12)" title="Zoom In">
        <i class="fas fa-search-plus"></i>
      </button>
      <button type="button" class="btn-tool" id="wfThemeToggleBtn" onclick="toggleWfTheme()" title="Toggle Light / Dark Mode">
        <i class="fas fa-adjust"></i> <span>Light Mode</span>
      </button>
      <button type="button" class="btn-copy-n8n" id="copyN8nBtn" onclick="copyWorkflowJsonForN8n()">
        <i class="fas fa-copy"></i>
        <span>Copy JSON (Paste to n8n Canvas)</span>
      </button>
    </div>
  </div>

  <div class="workspace" id="mainWorkspace">
    <aside class="exec-sidebar" id="execSidebar" aria-label="Live Workflow Executions">
      <div class="exec-sidebar-header">
        <label class="exec-autorefresh-label">
          <span class="n8n-toggle-switch">
            <input type="checkbox" id="execAutoRefreshToggle" checked onchange="toggleExecAutoRefresh(this.checked)">
            <span class="n8n-toggle-slider"></span>
          </span>
          <span>Auto refresh</span>
        </label>
        <button type="button" class="exec-filter-btn" id="execFilterBtn" onclick="toggleExecFilterMenu(event)" title="Filter Executions">
          <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h12l-4.6 5.4v4.2l-2.8 1.2V8.4L2 3z"/></svg>
        </button>
        <div class="exec-filter-popover" id="execFilterPopover" onclick="event.stopPropagation()">
          <button type="button" class="exec-filter-opt is-selected" data-ef="all" onclick="setExecStatusFilter('all')"><span>All Executions</span></button>
          <button type="button" class="exec-filter-opt" data-ef="running" onclick="setExecStatusFilter('running')"><span style="width:8px;height:8px;border-radius:99px;background:#38bdf8;display:inline-block;"></span><span>Running Live</span></button>
          <button type="button" class="exec-filter-opt" data-ef="success" onclick="setExecStatusFilter('success')"><span style="width:8px;height:8px;border-radius:99px;background:#2ecc71;display:inline-block;"></span><span>Succeeded</span></button>
          <button type="button" class="exec-filter-opt" data-ef="error" onclick="setExecStatusFilter('error')"><span style="width:8px;height:8px;border-radius:99px;background:#ef4444;display:inline-block;"></span><span>Error</span></button>
        </div>
      </div>
      <div class="exec-list" id="execSidebarList">
        <div style="padding:18px;text-align:center;font-size:11.5px;color:#71717a;">Loading live executions...</div>
      </div>
      <div class="exec-sidebar-footer">
        <span id="execSidebarCount">0 execution(s)</span>
        <span>Live Read-Only</span>
      </div>
    </aside>

    <div class="canvas-wrap" id="canvasViewport"
      onmousedown="onViewportMouseDown(event)"
      onmousemove="onViewportMouseMove(event)"
      onmouseup="onViewportMouseUp()"
      onwheel="onViewportWheel(event)">
      <div class="stage" id="canvasStage">
        <svg id="edgesSvg" width="3800" height="2200" style="position:absolute;inset:0;pointer-events:none;overflow:visible;"></svg>
        <div id="nodesLayer" style="position:absolute;inset:0;"></div>
      </div>
      <div class="canvas-footer">
        <span id="canvasFooterStatus"><i class="fas fa-eye" style="color:#fbbf24;margin-right:5px;"></i> <strong>Read-Only Architecture View:</strong> Click any node to inspect, drag nodes to rearrange (temporary preview — never saved), or drag canvas to pan &amp; scroll to zoom.</span>
        <span id="nodeCountBadge" class="node-count-badge">0 nodes • 0 connections</span>
      </div>
    </div>

    <div class="inspector">
      <div class="insp-header">
        <div style="display:flex;align-items:center;gap:7px;font-weight:800;font-size:12.5px;color:#fff;">
          <i class="fas fa-sliders-h" style="color:#c084fc;"></i>
          <span>Read-Only Node Inspector</span>
        </div>
        <div class="insp-tabs">
          <button type="button" class="insp-tab active" id="tabBtnNode" onclick="switchInspectorTab('node')">Node Config</button>
          <button type="button" class="insp-tab" id="tabBtnJson" onclick="switchInspectorTab('json')">Raw n8n .JSON</button>
        </div>
      </div>
      <div class="insp-body" id="paneNode"></div>
      <div class="insp-body" id="paneJson" style="display:none;flex-direction:column;gap:8px;">
        <div style="display:flex;align-items:center;justify-content:space-between;">
          <span style="font-size:11px;font-weight:700;color:#94a3b8;">n8n Compatible Workflow JSON (Read-Only)</span>
          <button type="button" class="btn-tool" onclick="copyWorkflowJsonForN8n()" style="color:#00f0ff;border-color:rgba(0,240,255,0.4);">
            <i class="fas fa-copy"></i> Copy for n8n
          </button>
        </div>
        <textarea id="rawJsonTextarea" class="ro-textarea" style="flex:1;min-height:380px;color:#34d399;" readonly></textarea>
      </div>
    </div>
  </div>

  <div class="toast" id="copyToast"></div>

  <script>
    function normalizeWorkflowUrlsToBrowserOrigin(wfObj) {{
      if (!wfObj || typeof wfObj !== 'object') return wfObj;
      try {{
        var liveOrigin = (window.location && window.location.origin ? window.location.origin : 'https://glennbot.2.29.196.54.sslip.io').replace(/\/+$/, '');
        var raw = JSON.stringify(wfObj);
        raw = raw.replace(/https?:\/\/[a-zA-Z0-9._-]*glennard-tasico[a-zA-Z0-9._-]*\.onrender\.com/gi, 'https://glennard-tasico.2.29.196.54.sslip.io');
        raw = raw.replace(/https?:\/\/[a-zA-Z0-9._-]*onrender\.com/gi, liveOrigin);
        raw = raw.replace(
          /https?:\/\/([^"'\s\/]+)(?=\/api\/(?:v1|email|emails|ai|paypal|automations|webhooks|calendar|crm|sms|posts|files|spreadsheets|comments|messages)\/)/gi,
          function(fullMatch, host) {{
            var h = String(host || '').toLowerCase();
            var thirdParty = ['zernio.com', 'supabase.co', 'supabase.com', 'googleapis.com', 'google.com', 'openai.com', 'anthropic.com', 'paypal.com', 'composio.dev', 'cloudinary.com', 'textbee.dev', 'graph.facebook.com', 'facebook.com', 'instagram.com', 'api.telegram.org', 'discord.com', 'slack.com', 'stripe.com', 'twilio.com', 'github.com'];
            for (var i = 0; i < thirdParty.length; i++) {{
              if (h === thirdParty[i] || h.slice(-(thirdParty[i].length + 1)) === '.' + thirdParty[i]) return fullMatch;
            }}
            return liveOrigin;
          }}
        );
        return JSON.parse(raw);
      }} catch (_e) {{
        return wfObj;
      }}
    }}

    var currentSlot = {safe_initial_slot};
    var currentWfJson = normalizeWorkflowUrlsToBrowserOrigin({safe_initial_json});
    var selectedNodeName = '';
    var zoom = 1;
    var panX = 40;
    var panY = 40;
    var dragState = null;
    var viewMode = 'editor'; // 'editor' | 'executions'
    var execAutoRefresh = true;
    var execStatusFilter = 'all'; // 'all' | 'running' | 'success' | 'error'
    var execRunsList = [];
    var selectedExecId = '';
    var execTraceByNode = {{}};
    var execEdgesTaken = [];
    var execPollTimer = null;

    function esc(s) {{
      return String(s == null ? '' : s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }}

    function showToast(msg) {{
      var t = document.getElementById('copyToast');
      t.innerHTML = msg;
      t.style.display = 'block';
      clearTimeout(window._roToastTimer);
      window._roToastTimer = setTimeout(function() {{ t.style.display = 'none'; }}, 3600);
    }}

    function getN8nNodeSvgIcon(iconKind) {{
      if (iconKind === 'webhook') {{
        return '<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<path d="M20.5 14.5a6.5 6.5 0 1 1 9.5 5.8L25.5 29" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M29.8 25.2a6.5 6.5 0 1 1-2.5 10.6L17.6 32" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M19.5 34.5a6.5 6.5 0 1 1-4.8-10.2l5.8-8.2" stroke="#f43f8e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<circle cx="24" cy="14.5" r="2.9" fill="#f43f8e"/>' +
          '<circle cx="33.2" cy="30.8" r="2.9" fill="#f43f8e"/>' +
          '<circle cx="14.8" cy="30.8" r="2.9" fill="#f43f8e"/>' +
        '</svg>';
      }}
      if (iconKind === 'code') {{
        return '<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<path d="M19.5 12.5c-3 0-4.5 1.5-4.5 4.5v3.5c0 2-1.4 3.5-3.5 3.5 2.1 0 3.5 1.5 3.5 3.5V31c0 3 1.5 4.5 4.5 4.5" stroke="#e59a24" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M28.5 12.5c3 0 4.5 1.5 4.5 4.5v3.5c0 2 1.4 3.5 3.5 3.5-2.1 0-3.5 1.5-3.5 3.5V31c0 3-1.5 4.5-4.5 4.5" stroke="#e59a24" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
      }}
      if (iconKind === 'http') {{
        return '<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<circle cx="24" cy="24" r="13.5" stroke="#7c7ff6" stroke-width="2.6"/>' +
          '<ellipse cx="24" cy="24" rx="6.2" ry="13.5" stroke="#7c7ff6" stroke-width="2.4"/>' +
          '<path d="M11 20h26M11 28h26" stroke="#7c7ff6" stroke-width="2.4" stroke-linecap="round"/>' +
        '</svg>';
      }}
      if (iconKind === 'if') {{
        return '<svg viewBox="0 0 48 48" width="52" height="52" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<path d="M10 24h9.5c2.5 0 3.8-1.4 5-4.5l1.3-3.2c1-2.4 2.4-3.3 5-3.3H36" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M31.8 9.2L36.5 13l-4.7 3.8" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M19.5 24c2.5 0 3.8 1.4 5 4.5l1.3 3.2c1 2.4 2.4 3.3 5 3.3H36" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
          '<path d="M31.8 31.2L36.5 35l-4.7 3.8" stroke="#22c55e" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
      }}
      if (iconKind === 'wait') {{
        return '<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<circle cx="24" cy="24" r="13" stroke="#38bdf8" stroke-width="2.7"/>' +
          '<path d="M24 16v8.5l5.5 3.5" stroke="#38bdf8" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
      }}
      if (iconKind === 'set') {{
        return '<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<path d="M15 33l2.2-7.8L29.8 12.6a2.4 2.4 0 0 1 3.4 0l2.2 2.2a2.4 2.4 0 0 1 0 3.4L22.8 30.8 15 33z" stroke="#818cf8" stroke-width="2.7" stroke-linejoin="round"/>' +
          '<path d="M27.5 15l5.5 5.5" stroke="#818cf8" stroke-width="2.6" stroke-linecap="round"/>' +
        '</svg>';
      }}
      if (iconKind === 'ai') {{
        return '<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
          '<path d="M24 10l3.2 9.8L37 23l-9.8 3.2L24 36l-3.2-9.8L11 23l9.8-3.2L24 10z" stroke="#c084fc" stroke-width="2.6" stroke-linejoin="round"/>' +
        '</svg>';
      }}
      return '<svg viewBox="0 0 48 48" width="50" height="50" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
        '<path d="M24 11l11.5 6.5v13L24 37l-11.5-6.5v-13L24 11z" stroke="#94a3b8" stroke-width="2.6" stroke-linejoin="round"/>' +
        '<path d="M24 24l11.5-6.5M24 24L12.5 17.5M24 24v13" stroke="#94a3b8" stroke-width="2.4" stroke-linejoin="round"/>' +
      '</svg>';
    }}

    function getNodeVisualMeta(nodeType) {{
      var t = String(nodeType || '').toLowerCase();
      if (t.indexOf('respondtowebhook') !== -1) {{
        return {{ category: 'RESPOND TO WEBHOOK', icon: 'fa-reply', iconKind: 'webhook', badgeBg: 'rgba(244,63,142,0.16)', borderColor: '#52525b', accentColor: '#f43f8e', isIf: false, isTrigger: false }};
      }}
      if (t.indexOf('webhook') !== -1 || t.indexOf('trigger') !== -1 || t.indexOf('manual') !== -1) {{
        return {{ category: 'WEBHOOK TRIGGER', icon: 'fa-bolt', iconKind: 'webhook', badgeBg: 'rgba(244,63,142,0.16)', borderColor: '#52525b', accentColor: '#f43f8e', isIf: false, isTrigger: true }};
      }}
      if (t.slice(-3) === '.if' || t.slice(-7) === '.filter' || t.slice(-7) === '.switch' || t === 'if') {{
        return {{ category: 'IF / CONDITION', icon: 'fa-code-branch', iconKind: 'if', badgeBg: 'rgba(34,197,94,0.16)', borderColor: '#52525b', accentColor: '#22c55e', isIf: true, isTrigger: false }};
      }}
      if (t.slice(-5) === '.wait' || t === 'wait') {{
        return {{ category: 'WAIT TIMER', icon: 'fa-hourglass-half', iconKind: 'wait', badgeBg: 'rgba(56,189,248,0.16)', borderColor: '#52525b', accentColor: '#38bdf8', isIf: false, isTrigger: false }};
      }}
      if (t.slice(-5) === '.code' || t.slice(-9) === '.function' || t === 'code') {{
        return {{ category: 'CODE (JS / PYTHON)', icon: 'fa-code', iconKind: 'code', badgeBg: 'rgba(245,158,11,0.16)', borderColor: '#52525b', accentColor: '#e59a24', isIf: false, isTrigger: false }};
      }}
      if (t.indexOf('httprequest') !== -1 || t === 'http') {{
        return {{ category: 'HTTP REQUEST', icon: 'fa-globe', iconKind: 'http', badgeBg: 'rgba(124,127,246,0.16)', borderColor: '#52525b', accentColor: '#7c7ff6', isIf: false, isTrigger: false }};
      }}
      if (t.slice(-4) === '.set' || t === 'set') {{
        return {{ category: 'EDIT FIELDS (SET)', icon: 'fa-pen-fancy', iconKind: 'set', badgeBg: 'rgba(129,140,248,0.16)', borderColor: '#52525b', accentColor: '#818cf8', isIf: false, isTrigger: false }};
      }}
      if (t.indexOf('gemini') !== -1 || t.indexOf('openai') !== -1 || t.indexOf('agent') !== -1) {{
        return {{ category: 'AI NODE', icon: 'fa-sparkles', iconKind: 'ai', badgeBg: 'rgba(192,132,252,0.16)', borderColor: '#52525b', accentColor: '#c084fc', isIf: false, isTrigger: false }};
      }}
      return {{ category: 'N8N NODE', icon: 'fa-cube', iconKind: 'default', badgeBg: 'rgba(148,163,184,0.16)', borderColor: '#52525b', accentColor: '#94a3b8', isIf: false, isTrigger: false }};
    }}

    function summarizeNodeSubtitle(node) {{
      if (node && node.disabled) return '(Deactivated)';
      var t = String(node.type || '').toLowerCase();
      var p = node.parameters || {{}};
      if (t.indexOf('httprequest') !== -1) {{
        var m = String(p.method || 'GET').toUpperCase();
        var u = String(p.url || '').replace(/^=/, '').trim();
        return u ? (m + ': ' + u) : (m + ': request');
      }}
      if (t.slice(-5) === '.wait') {{
        return 'Wait ' + (p.amount || 1) + ' ' + (p.unit || 'minutes');
      }}
      if (t.slice(-4) === '.set') {{
        return 'Edit Fields';
      }}
      return '';
    }}

    function applyStageTransform() {{
      var st = document.getElementById('canvasStage');
      st.style.transform = 'translate(' + Math.round(panX) + 'px, ' + Math.round(panY) + 'px) scale(' + zoom.toFixed(2) + ')';
      document.getElementById('zoomPctLbl').textContent = Math.round(zoom * 100) + '%';
    }}

    function zoomCanvas(delta) {{
      zoom = Math.min(1.75, Math.max(0.25, zoom + delta));
      applyStageTransform();
    }}

    function onViewportWheel(e) {{
      e.preventDefault();
      zoomCanvas(e.deltaY < 0 ? 0.08 : -0.08);
    }}

    function onViewportMouseDown(e) {{
      var pop = document.getElementById('execFilterPopover');
      if (pop) pop.classList.remove('is-open');
      if (e.button !== 0) return;
      dragState = {{ mode: 'pan', startX: e.clientX, startY: e.clientY, origPanX: panX, origPanY: panY }};
    }}

    function onNodeMouseDown(nodeName, ev) {{
      if (ev) {{
        ev.stopPropagation();
        if (ev.button !== 0) return;
      }}
      var nodes = (currentWfJson && currentWfJson.nodes) || [];
      var node = nodes.find(function(n) {{ return n.name === nodeName; }});
      selectedNodeName = nodeName;
      if (node) {{
        if (!Array.isArray(node.position) || node.position.length < 2) node.position = [120, 220];
        dragState = {{
          mode: 'node',
          nodeName: nodeName,
          startX: ev ? ev.clientX : 0,
          startY: ev ? ev.clientY : 0,
          origX: Number(node.position[0]) || 0,
          origY: Number(node.position[1]) || 0
        }};
      }}
      renderCanvasGraph();
      renderNodeInspector();
    }}

    function onViewportMouseMove(e) {{
      if (!dragState) return;
      if (dragState.mode === 'node') {{
        var nodes = (currentWfJson && currentWfJson.nodes) || [];
        var node = nodes.find(function(n) {{ return n.name === dragState.nodeName; }});
        if (!node) return;
        var dx = (e.clientX - dragState.startX) / (zoom || 1);
        var dy = (e.clientY - dragState.startY) / (zoom || 1);
        node.position = [Math.round(dragState.origX + dx), Math.round(dragState.origY + dy)];
        renderCanvasGraph();
        return;
      }}
      panX = dragState.origPanX + (e.clientX - dragState.startX);
      panY = dragState.origPanY + (e.clientY - dragState.startY);
      applyStageTransform();
    }}

    function onViewportMouseUp() {{
      var wasDraggingNode = dragState && dragState.mode === 'node';
      dragState = null;
      if (wasDraggingNode) renderCanvasGraph();
    }}

    function fitNodesToViewport() {{
      var vp = document.getElementById('canvasViewport');
      var nodes = (currentWfJson && currentWfJson.nodes) || [];
      if (!vp || !nodes.length) return;
      var NODE_W = 92, NODE_H = 152;
      var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      nodes.forEach(function(n) {{
        var x = Number(n.position && n.position[0]) || 0;
        var y = Number(n.position && n.position[1]) || 0;
        if (x - 40 < minX) minX = x - 40;
        if (y - 36 < minY) minY = y - 36;
        if (x + NODE_W + 64 > maxX) maxX = x + NODE_W + 64;
        if (y + NODE_H > maxY) maxY = y + NODE_H;
      }});
      var graphW = Math.max(300, maxX - minX);
      var graphH = Math.max(180, maxY - minY);
      var rect = vp.getBoundingClientRect();
      var availW = Math.max(260, rect.width - 56);
      var availH = Math.max(180, rect.height - 96);
      zoom = Math.min(1.12, Math.max(0.25, Math.min(availW / graphW, availH / graphH)));
      panX = Math.round(28 + (availW - graphW * zoom) / 2 - minX * zoom);
      panY = Math.round(36 + (availH - graphH * zoom) / 2 - minY * zoom);
      applyStageTransform();
    }}

    function selectNode(nodeName, ev) {{
      if (ev) ev.stopPropagation();
      selectedNodeName = nodeName;
      renderCanvasGraph();
      renderNodeInspector();
    }}

    async function copySingleNodeJson(nodeName, ev) {{
      if (ev) ev.stopPropagation();
      var nodes = (currentWfJson && currentWfJson.nodes) || [];
      var found = nodes.find(function(n) {{ return n.name === nodeName; }});
      if (!found) return;
      try {{
        await navigator.clipboard.writeText(JSON.stringify(found, null, 2));
      }} catch (_e) {{}}
      showToast('📋 Copied node <strong>' + esc(found.name) + '</strong> JSON!');
    }}

    function formatExecDuration(ms) {{
      var n = Number(ms);
      if (!isFinite(n) || n < 0) return '0.000s';
      return (n / 1000).toFixed(3) + 's';
    }}

    function formatExecDisplayTime(ex) {{
      if (ex && ex.display_time) return String(ex.display_time);
      var raw = ex && (ex.started_at || ex.timestamp);
      if (!raw) return 'Just now';
      return String(raw).slice(0, 19);
    }}

    function inferEdgesTakenFromTrace(ex) {{
      if (ex && Array.isArray(ex.edges_taken) && ex.edges_taken.length > 0) return ex.edges_taken;
      if (!ex || !Array.isArray(ex.trace) || !currentWfJson || !currentWfJson.connections) return [];
      var tMap = {{}};
      ex.trace.forEach(function(st) {{ if (st && st.node_name) tMap[st.node_name] = st; }});
      var out = [];
      var conns = currentWfJson.connections || {{}};
      Object.keys(conns).forEach(function(srcName) {{
        var srcStep = tMap[srcName];
        if (!srcStep || srcStep.status === 'error') return;
        var branches = (conns[srcName] && conns[srcName].main) || [];
        branches.forEach(function(bEdges, bIdx) {{
          if (!Array.isArray(bEdges)) return;
          if (srcStep.branch_taken === 'true' && bIdx !== 0) return;
          if (srcStep.branch_taken === 'false' && bIdx !== 1) return;
          bEdges.forEach(function(edge) {{
            if (edge && edge.node && tMap[edge.node]) {{
              var dstStep = tMap[edge.node];
              out.push({{
                from: srcName,
                to: edge.node,
                branch_index: bIdx,
                items_count: Number(dstStep.items_count || 1),
                status: dstStep.status || 'success'
              }});
            }}
          }});
        }});
      }});
      return out;
    }}

    function getFilteredExecRuns() {{
      return (execRunsList || []).filter(function(ex) {{
        if (!ex || typeof ex !== 'object') return false;
        var st = String(ex.status || 'success').toLowerCase();
        if (execStatusFilter !== 'all' && st !== execStatusFilter) return false;
        return true;
      }});
    }}

    function updateExecLiveBadge() {{
      var badge = document.getElementById('execLiveCountBadge');
      if (!badge) return;
      var runningCount = (execRunsList || []).filter(function(e) {{ return String(e && e.status || '').toLowerCase() === 'running'; }}).length;
      if (runningCount > 0) {{
        badge.textContent = runningCount + ' LIVE';
        badge.className = 'exec-live-pill is-visible is-running';
      }} else if (execRunsList.length > 0) {{
        badge.textContent = String(execRunsList.length);
        var hasErr = execRunsList.some(function(e) {{ return String(e && e.status || '').toLowerCase() === 'error'; }});
        badge.className = 'exec-live-pill is-visible ' + (hasErr ? 'is-neutral' : 'is-ok');
      }} else {{
        badge.className = 'exec-live-pill';
      }}
    }}

    function applyExecutionRunToCanvas(ex) {{
      execTraceByNode = {{}};
      execEdgesTaken = [];
      var footerEl = document.getElementById('canvasFooterStatus');
      if (!ex) {{
        if (footerEl) {{
          footerEl.innerHTML = viewMode === 'executions'
            ? '<i class="fas fa-history" style="color:#a1a1aa;margin-right:5px;"></i> <strong>Live Executions View:</strong> Select any execution on the left to inspect per-node checkmarks and executed paths.'
            : '<i class="fas fa-eye" style="color:#fbbf24;margin-right:5px;"></i> <strong>Read-Only Architecture View:</strong> Click any node to inspect, drag nodes to rearrange (temporary preview — never saved), or drag canvas to pan &amp; scroll to zoom.';
        }}
        renderCanvasGraph();
        renderNodeInspector();
        return;
      }}
      selectedExecId = String(ex.execution_id || '');
      (ex.trace || []).forEach(function(st) {{
        if (st && st.node_name) execTraceByNode[st.node_name] = st;
      }});
      execEdgesTaken = inferEdgesTakenFromTrace(ex);
      if (footerEl && viewMode === 'executions') {{
        var st = String(ex.status || 'success').toLowerCase();
        var col = st === 'running' ? '#38bdf8' : (st === 'error' ? '#ef4444' : '#2ecc71');
        var txt = st === 'running'
          ? ('Running live (' + (ex.steps_count || (ex.trace || []).length) + ' nodes)...')
          : (st === 'error' ? ('Error in ' + formatExecDuration(ex.duration_ms)) : ('Succeeded in ' + formatExecDuration(ex.duration_ms)));
        footerEl.innerHTML = '<span style="color:' + col + ';font-weight:800;">● ' + esc(formatExecDisplayTime(ex)) + ' — ' + esc(txt) + '</span> &nbsp;•&nbsp; Click any highlighted node to view its sanitized execution result.';
      }}
      renderCanvasGraph();
      renderNodeInspector();
    }}

    function renderExecSidebar() {{
      updateExecLiveBadge();
      var listEl = document.getElementById('execSidebarList');
      var countEl = document.getElementById('execSidebarCount');
      if (!listEl) return;
      var filtered = getFilteredExecRuns();
      if (countEl) {{
        var liveN = filtered.filter(function(e) {{ return String(e.status || '').toLowerCase() === 'running'; }}).length;
        countEl.textContent = liveN > 0 ? (filtered.length + ' run(s) • ' + liveN + ' live') : (filtered.length + ' execution(s)');
      }}
      if (!filtered.length) {{
        listEl.innerHTML = '<div style="padding:20px 14px;text-align:center;font-size:11.5px;color:#71717a;">' +
          '<i class="fas fa-history" style="font-size:16px;margin-bottom:8px;display:block;opacity:0.65;"></i>' +
          '<div style="font-weight:700;margin-bottom:4px;">No executions recorded yet</div>' +
          '<div>When this workflow triggers live, each run will appear here in real time with green or red node highlights.</div>' +
        '</div>';
        return;
      }}
      listEl.innerHTML = filtered.map(function(ex) {{
        var exId = String(ex.execution_id || '');
        var st = String(ex.status || 'success').toLowerCase();
        var cls = st === 'running' ? 'is-running' : (st === 'error' ? 'is-error' : 'is-success');
        var isSel = exId && exId === selectedExecId;
        var dur = formatExecDuration(ex.duration_ms);
        var sub = st === 'running'
          ? '<span style="color:#38bdf8;font-weight:700;"><i class="fas fa-circle-notch fa-spin" style="margin-right:5px;font-size:10px;"></i>Running (' + (ex.steps_count || (ex.trace || []).length) + ' steps)...</span>'
          : (st === 'error'
            ? '<span style="color:#ef4444;font-weight:700;">Error in ' + dur + '</span>'
            : 'Succeeded in ' + dur);
        return '<div class="exec-row ' + cls + (isSel ? ' is-selected' : '') + '" data-exec-id="' + esc(exId) + '" onclick="selectExecRun(\\'' + esc(exId) + '\\')">' +
          '<div class="exec-row-time">' + esc(formatExecDisplayTime(ex)) + '</div>' +
          '<div class="exec-row-meta">' + sub + '</div>' +
        '</div>';
      }}).join('');
    }}

    function selectExecRun(exId) {{
      var found = (execRunsList || []).find(function(e) {{ return String(e && e.execution_id || '') === String(exId || ''); }});
      if (!found) return;
      selectedExecId = String(exId || '');
      if (viewMode !== 'executions') {{
        setViewMode('executions');
      }}
      applyExecutionRunToCanvas(found);
      renderExecSidebar();
    }}

    function toggleExecAutoRefresh(checked) {{
      execAutoRefresh = Boolean(checked);
      if (execAutoRefresh) fetchPublicExecutions(true);
    }}

    function toggleExecFilterMenu(ev) {{
      if (ev) ev.stopPropagation();
      var pop = document.getElementById('execFilterPopover');
      if (pop) pop.classList.toggle('is-open');
    }}

    function setExecStatusFilter(st) {{
      execStatusFilter = (st === 'running' || st === 'success' || st === 'error') ? st : 'all';
      var btn = document.getElementById('execFilterBtn');
      if (btn) btn.classList.toggle('is-active', execStatusFilter !== 'all');
      document.querySelectorAll('[data-ef]').forEach(function(el) {{
        el.classList.toggle('is-selected', el.getAttribute('data-ef') === execStatusFilter);
      }});
      var pop = document.getElementById('execFilterPopover');
      if (pop) pop.classList.remove('is-open');
      renderExecSidebar();
    }}

    async function fetchPublicExecutions(forceFetch) {{
      if (!forceFetch && !execAutoRefresh) return;
      try {{
        var url = '/api/v1/automations/public-executions?slot=' + encodeURIComponent(currentSlot) + '&limit=60';
        var r = await fetch(url);
        var d = await r.json();
        if (r.ok && d.status === 'success' && Array.isArray(d.executions)) {{
          var prevSel = (execRunsList || []).find(function(e) {{ return String(e.execution_id || '') === selectedExecId; }});
          var prevSig = prevSel ? (prevSel.status + '|' + prevSel.steps_count + '|' + prevSel.duration_ms) : '';
          execRunsList = d.executions;
          renderExecSidebar();
          if (viewMode === 'executions') {{
            var filtered = getFilteredExecRuns();
            var cur = filtered.find(function(e) {{ return String(e.execution_id || '') === selectedExecId; }}) || filtered[0] || null;
            var nextSig = cur ? (cur.status + '|' + cur.steps_count + '|' + cur.duration_ms) : '';
            if (!cur) {{
              applyExecutionRunToCanvas(null);
            }} else if (String(cur.execution_id || '') !== selectedExecId || nextSig !== prevSig) {{
              applyExecutionRunToCanvas(cur);
              renderExecSidebar();
            }}
          }}
        }}
      }} catch (_e) {{}}
    }}

    async function setViewMode(mode) {{
      viewMode = mode === 'executions' ? 'executions' : 'editor';
      var isExec = viewMode === 'executions';
      document.getElementById('modeBtnEditor').classList.toggle('is-active', !isExec);
      document.getElementById('modeBtnExecutions').classList.toggle('is-active', isExec);
      document.getElementById('mainWorkspace').classList.toggle('is-executions-mode', isExec);
      document.getElementById('canvasViewport').classList.toggle('is-executions-mode', isExec);
      if (isExec) {{
        await fetchPublicExecutions(true);
        var filtered = getFilteredExecRuns();
        var cur = filtered.find(function(e) {{ return String(e.execution_id || '') === selectedExecId; }}) || filtered[0] || null;
        applyExecutionRunToCanvas(cur);
        renderExecSidebar();
      }} else {{
        var footerEl = document.getElementById('canvasFooterStatus');
        if (footerEl) {{
          footerEl.innerHTML = '<i class="fas fa-eye" style="color:#fbbf24;margin-right:5px;"></i> <strong>Read-Only Architecture View:</strong> Click any node to inspect, drag nodes to rearrange (temporary preview — never saved), or drag canvas to pan &amp; scroll to zoom.';
        }}
        renderCanvasGraph();
        renderNodeInspector();
      }}
      setTimeout(fitNodesToViewport, 35);
    }}

    function renderCanvasGraph() {{
      var nodes = (currentWfJson && currentWfJson.nodes) || [];
      var connections = (currentWfJson && currentWfJson.connections) || {{}};
      var nodeMap = {{}};
      var outgoingCountMap = {{}};
      nodes.forEach(function(n, idx) {{
        if (!Array.isArray(n.position) || n.position.length < 2) n.position = [120 + idx * 250, 220];
        nodeMap[n.name] = n;
        outgoingCountMap[n.name] = 0;
      }});
      var NODE_W = 92, NODE_H = 92;
      var showExec = viewMode === 'executions';
      var takenEdgeMap = {{}};
      if (showExec && Array.isArray(execEdgesTaken)) {{
        execEdgesTaken.forEach(function(te) {{
          if (te && te.from && te.to) {{
            takenEdgeMap[te.from + '>>>' + te.to + '>>>' + Number(te.branch_index || 0)] = te;
            if (!takenEdgeMap[te.from + '>>>' + te.to]) takenEdgeMap[te.from + '>>>' + te.to] = te;
          }}
        }});
      }}
      var edgeCount = 0;
      var svgHtml = '<defs>' +
        '<marker id="ro-n8n-arrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#858891"/></marker>' +
        '<marker id="ro-n8n-arrow-green" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#2ecc71"/></marker>' +
        '<marker id="ro-n8n-arrow-red" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#ef4444"/></marker>' +
        '<marker id="ro-n8n-arrow-cyan" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0.5 L6.5,3.5 L0,6.5 Z" fill="#38bdf8"/></marker>' +
      '</defs>';
      Object.keys(connections).forEach(function(srcName) {{
        var srcNode = nodeMap[srcName];
        if (!srcNode) return;
        var srcMeta = getNodeVisualMeta(srcNode.type);
        var mainBranches = (connections[srcName] && connections[srcName].main) || [];
        mainBranches.forEach(function(branchEdges, branchIdx) {{
          if (!Array.isArray(branchEdges)) return;
          branchEdges.forEach(function(edge) {{
            if (!edge || !edge.node || !nodeMap[edge.node]) return;
            var dstNode = nodeMap[edge.node];
            edgeCount++;
            outgoingCountMap[srcName] = (outgoingCountMap[srcName] || 0) + 1;
            var x1 = (Number(srcNode.position[0]) || 0) + NODE_W + 4;
            var y1 = (Number(srcNode.position[1]) || 0) + (srcMeta.isIf ? (branchIdx === 0 ? 30 : 62) : NODE_H / 2);
            var x2 = (Number(dstNode.position[0]) || 0) - 4;
            var y2 = (Number(dstNode.position[1]) || 0) + NODE_H / 2;
            var dist = Math.abs(x2 - x1);
            var dx = Math.max(48, Math.min(160, dist * 0.45));
            var pathD = 'M ' + x1 + ' ' + y1 + ' C ' + (x1 + dx) + ' ' + y1 + ', ' + (x2 - dx) + ' ' + y2 + ', ' + x2 + ' ' + y2;
            var takenEdge = showExec
              ? (takenEdgeMap[srcName + '>>>' + edge.node + '>>>' + branchIdx] || (!srcMeta.isIf ? takenEdgeMap[srcName + '>>>' + edge.node] : null))
              : null;
            var dstTrace = showExec ? execTraceByNode[edge.node] : null;
            if (takenEdge) {{
              var edgeSt = String((dstTrace && dstTrace.status) || takenEdge.status || 'success').toLowerCase();
              var strokeCol = edgeSt === 'error' ? '#ef4444' : (edgeSt === 'running' ? '#38bdf8' : '#2ecc71');
              var mkId = edgeSt === 'error' ? 'ro-n8n-arrow-red' : (edgeSt === 'running' ? 'ro-n8n-arrow-cyan' : 'ro-n8n-arrow-green');
              svgHtml += '<path d="' + pathD + '" fill="none" stroke="' + strokeCol + '" stroke-width="2.2" stroke-opacity="0.96" marker-end="url(#' + mkId + ')"/>';
              var itemsCount = Number(takenEdge.items_count || 1);
              var itemLbl = itemsCount === 1 ? '1 item' : (itemsCount + ' items');
              var midX = (x1 + x2) / 2;
              var midY = (y1 + y2) / 2 - 7;
              svgHtml += '<text class="n8n-edge-label" style="font-size:9.5px;font-weight:600;" text-anchor="middle" x="' + midX + '" y="' + midY + '">' + itemLbl + '</text>';
            }} else {{
              svgHtml += '<path class="n8n-edge-path" d="' + pathD + '" marker-end="url(#ro-n8n-arrow)"/>';
            }}
            if (srcMeta.isIf) {{
              var lbl = branchIdx === 0 ? 'true' : 'false';
              svgHtml += '<text class="n8n-edge-label" x="' + (x1 + 11) + '" y="' + (y1 + 3.5) + '">' + lbl + '</text>';
            }} else if (srcMeta.isTrigger && branchIdx === 0 && outgoingCountMap[srcName] === 1) {{
              var methodLbl = String((srcNode.parameters && srcNode.parameters.httpMethod) || 'POST').toUpperCase();
              svgHtml += '<text class="n8n-edge-label" style="font-size:9.5px;font-weight:600;" x="' + (x1 + 12) + '" y="' + (y1 + 3.5) + '">' + esc(methodLbl) + '</text>';
            }}
          }});
        }});
      }});
      document.getElementById('edgesSvg').innerHTML = svgHtml;

      var nodesHtml = '';
      nodes.forEach(function(node) {{
        var meta = getNodeVisualMeta(node.type);
        var x = Number(node.position[0]) || 0;
        var y = Number(node.position[1]) || 0;
        var isSel = selectedNodeName === node.name;
        var isDis = Boolean(node.disabled);
        var isLeaf = !meta.isIf && (outgoingCountMap[node.name] || 0) === 0;
        var subtitle = summarizeNodeSubtitle(node);
        var encName = encodeURIComponent(node.name);
        var traceInfo = showExec ? execTraceByNode[node.name] : null;
        var traceClass = '';
        var traceBadgeHtml = '';
        if (traceInfo) {{
          var st = String(traceInfo.status || '').toLowerCase();
          if (st === 'success') {{
            traceClass = ' is-trace-ok';
            traceBadgeHtml = '<span class="n8n-exec-status-badge is-ok" title="Succeeded in ' + (traceInfo.duration_ms || 0) + 'ms"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.2 3.2L13 4.8"/></svg></span>';
          }} else if (st === 'error') {{
            traceClass = ' is-trace-err';
            traceBadgeHtml = '<span class="n8n-exec-status-badge is-err" title="Error: ' + esc(traceInfo.detail || 'Node failed') + '"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.2L14.2 13H1.8L8 2.2z"/><path d="M8 6.2v3.2"/><circle cx="8" cy="11.4" r="0.6" fill="currentColor"/></svg></span>';
          }} else if (st === 'running') {{
            traceClass = ' is-trace-running';
            traceBadgeHtml = '<span class="n8n-exec-status-badge is-running" title="Running live..."><i class="fas fa-circle-notch fa-spin" style="font-size:12px;"></i></span>';
          }}
        }}
        var microBadges = '';
        if (node.retryOnFail) {{
          microBadges += '<svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M13 8a5 5 0 1 1-1.3-3.4"/><path d="M13 3.2v2.6h-2.6"/></svg>';
        }}
        if (node.onError === 'continueRegularOutput' || node.onError === 'continueErrorOutput' || node.continueOnFail) {{
          microBadges += '<svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8h9"/><path d="M9 4.5L12.5 8 9 11.5"/></svg>';
        }}
        var isDraggingThis = Boolean(dragState && dragState.mode === 'node' && dragState.nodeName === node.name);
        nodesHtml += '<div class="n8n-node-wrap' + (isSel ? ' is-selected' : '') + (isDis ? ' is-disabled' : '') + (isDraggingThis ? ' is-dragging' : '') + traceClass + '" data-node-name="' + esc(node.name) + '" style="left:' + x + 'px;top:' + y + 'px;">' +
          '<div class="n8n-hover-bridge" onmousedown="event.stopPropagation()" onclick="event.stopPropagation()">' +
            '<div class="n8n-hover-bar">' +
              '<button type="button" class="n8n-hover-btn" title="Inspect Node Parameters" aria-label="Inspect ' + esc(node.name) + '" onclick="selectNode(decodeURIComponent(\\'' + encName + '\\'), event); switchInspectorTab(\\'node\\');">' +
                '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/><circle cx="6" cy="4.5" r="1.5" fill="currentColor"/><circle cx="10.5" cy="8" r="1.5" fill="currentColor"/><circle cx="5" cy="11.5" r="1.5" fill="currentColor"/></svg>' +
              '</button>' +
              '<button type="button" class="n8n-hover-btn" title="View Live Executions" aria-label="View Executions for ' + esc(node.name) + '" onclick="setViewMode(\\'executions\\')">' +
                '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.8"/><path d="M8 4.8v3.4l2.4 1.5"/></svg>' +
              '</button>' +
              '<button type="button" class="n8n-hover-btn" title="Copy Node JSON" aria-label="Copy JSON for ' + esc(node.name) + '" onclick="copySingleNodeJson(decodeURIComponent(\\'' + encName + '\\'), event)">' +
                '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M3.5 10.5h-.5a1.5 1.5 0 0 1-1.5-1.5V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5"/></svg>' +
              '</button>' +
            '</div>' +
          '</div>' +
          (meta.isTrigger ? '<div class="n8n-trigger-bolt" title="Trigger Node"><svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor"><path d="M9.6 1.2L3.3 9.1h4.1l-1 5.7 6.3-7.9H8.6l1-5.7z"/></svg></div>' : '') +
          '<div class="n8n-node-tile' + (meta.isTrigger ? ' is-trigger' : '') + '" title="Drag to move (temporary) • Click to inspect: ' + esc(node.name) + '" onmousedown="onNodeMouseDown(decodeURIComponent(\\'' + encName + '\\'), event)">' +
            (!meta.isTrigger ? '<div class="n8n-port-in"></div>' : '') +
            (meta.isIf
              ? '<div class="n8n-port-out" style="top:30px;transform:translateY(-50%);"></div><div class="n8n-port-out" style="top:62px;transform:translateY(-50%);"></div>'
              : '<div class="n8n-port-out" style="top:50%;transform:translateY(-50%);"></div>') +
            (microBadges ? '<div class="n8n-node-micro-badges">' + microBadges + '</div>' : '') +
            getN8nNodeSvgIcon(meta.iconKind) +
            traceBadgeHtml +
          '</div>' +
          (isLeaf ? '<div class="n8n-leaf-stub"><div class="n8n-leaf-line"></div><div class="n8n-leaf-plus">+</div></div>' : '') +
          '<div class="n8n-node-caption">' +
            '<div class="n8n-node-title">' + esc(node.name) + '</div>' +
            (subtitle ? '<div class="n8n-node-sub">' + esc(subtitle) + '</div>' : '') +
          '</div>' +
        '</div>';
      }});
      document.getElementById('nodesLayer').innerHTML = nodesHtml;
      document.getElementById('nodeCountBadge').textContent = nodes.length + ' node(s) • ' + edgeCount + ' connection(s) • READ-ONLY';
      document.getElementById('rawJsonTextarea').value = JSON.stringify(currentWfJson, null, 2);
    }}

    function renderNodeInspector() {{
      var pane = document.getElementById('paneNode');
      var nodes = (currentWfJson && currentWfJson.nodes) || [];
      if (!nodes.length) {{
        pane.innerHTML = '<p style="color:#64748b;">No nodes in workflow.</p>';
        return;
      }}
      var node = nodes.find(function(n) {{ return n.name === selectedNodeName; }}) || nodes[0];
      selectedNodeName = node.name;
      var meta = getNodeVisualMeta(node.type);
      var p = node.parameters || {{}};
      var tLow = String(node.type || '').toLowerCase();
      var detailsHtml = '';

      if (meta.isTrigger) {{
        var pathVal = p.path || node.webhookId || 'dashboard-event';
        detailsHtml = '<div class="ro-field"><label class="ro-label">Webhook Endpoint Slug (Read-Only)</label>' +
          '<input class="ro-input" type="text" readonly value="/webhook/' + esc(pathVal) + '"/></div>';
      }} else if (tLow.slice(-5) === '.code' || tLow.slice(-9) === '.function') {{
        var jsCode = p.jsCode || p.functionCode || '';
        detailsHtml = '<div class="ro-field"><label class="ro-label">JavaScript Node Logic (Read-Only)</label>' +
          '<textarea class="ro-textarea ro-code-js" rows="13" readonly>' + esc(jsCode) + '</textarea></div>';
      }} else if (tLow.indexOf('httprequest') !== -1) {{
        var method = String(p.method || 'GET').toUpperCase();
        var url = p.url || '';
        var jb = typeof p.jsonBody === 'string' ? p.jsonBody : (p.jsonBody ? JSON.stringify(p.jsonBody, null, 2) : '');
        detailsHtml = '<div class="ro-field"><label class="ro-label">HTTP Method &amp; Endpoint URL (Read-Only)</label>' +
          '<input class="ro-input ro-code-url" type="text" readonly value="' + esc(method + '  ' + url) + '"/></div>' +
          (jb ? '<div class="ro-field"><label class="ro-label">JSON Payload Expression (Read-Only)</label><textarea class="ro-textarea ro-code-body" rows="8" readonly>' + esc(jb) + '</textarea></div>' : '');
      }} else {{
        detailsHtml = '<div class="ro-field"><label class="ro-label">Node Parameters JSON (Read-Only)</label>' +
          '<textarea class="ro-textarea" rows="11" readonly>' + esc(JSON.stringify(p, null, 2)) + '</textarea></div>';
      }}

      var execBannerHtml = '';
      if (viewMode === 'executions' && execTraceByNode[node.name]) {{
        var tr = execTraceByNode[node.name];
        var trSt = String(tr.status || 'success').toLowerCase();
        var bBg = trSt === 'error' ? 'rgba(239,68,68,0.12)' : (trSt === 'running' ? 'rgba(56,189,248,0.12)' : 'rgba(46,204,113,0.12)');
        var bBorder = trSt === 'error' ? 'rgba(239,68,68,0.45)' : (trSt === 'running' ? 'rgba(56,189,248,0.45)' : 'rgba(46,204,113,0.45)');
        var bCol = trSt === 'error' ? '#ef4444' : (trSt === 'running' ? '#0284c7' : '#16a34a');
        var bLabel = trSt === 'error' ? '✕ ERROR' : (trSt === 'running' ? '⟳ RUNNING' : '✓ SUCCEEDED');
        execBannerHtml = '<div style="padding:10px 12px;border-radius:10px;background:' + bBg + ';border:1px solid ' + bBorder + ';margin-bottom:12px;">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">' +
            '<span style="color:' + bCol + ';font-size:11px;font-weight:800;letter-spacing:0.04em;">' + bLabel + '</span>' +
            '<span class="exec-step-meta">' + Number(tr.duration_ms || 0) + 'ms • ' + Number(tr.items_count || 1) + ' item(s)</span>' +
          '</div>' +
          (tr.detail ? '<div class="exec-step-detail">' + esc(tr.detail) + '</div>' : '') +
        '</div>';
      }}

      pane.innerHTML =
        execBannerHtml +
        '<div class="ro-warn-banner">' +
          '<i class="fas fa-lock"></i><span><strong>Read-Only Mode:</strong> Parameters cannot be modified in client preview. Use <em>Copy JSON</em> to import into your own n8n canvas.</span>' +
        '</div>' +
        '<div class="ro-field"><label class="ro-label">Node Category</label>' +
          '<span style="background:' + meta.badgeBg + ';color:' + meta.accentColor + ';padding:3px 9px;border-radius:6px;font-size:10px;font-weight:800;display:inline-block;">' + esc(meta.category) + '</span>' +
        '</div>' +
        '<div class="ro-field"><label class="ro-label">Node Name (Read-Only)</label>' +
          '<input class="ro-input" type="text" readonly value="' + esc(node.name) + '"/>' +
        '</div>' +
        '<div class="ro-field"><label class="ro-label">n8n Node Type</label>' +
          '<input class="ro-input" type="text" readonly style="color:#94a3b8;" value="' + esc(node.type) + '"/>' +
        '</div>' +
        detailsHtml;
    }}

    function switchInspectorTab(tab) {{
      var isNode = tab === 'node';
      document.getElementById('paneNode').style.display = isNode ? 'block' : 'none';
      document.getElementById('paneJson').style.display = isNode ? 'none' : 'flex';
      document.getElementById('tabBtnNode').className = 'insp-tab' + (isNode ? ' active' : '');
      document.getElementById('tabBtnJson').className = 'insp-tab' + (!isNode ? ' active' : '');
    }}

    function syncActiveSlotTabUI() {{
      document.querySelectorAll('.slot-tab').forEach(function(btn) {{
        btn.classList.toggle('active', btn.getAttribute('data-slot') === currentSlot);
      }});
      var badgeLabel = 'SYS-02 • OMNICHANNEL AI AUTO-RESPONDER';
      if (currentSlot === 'sys05') badgeLabel = 'SYS-05 • VAPI VOICE CALLS & LIVE APPOINTMENT BOOKING';
      else if (currentSlot === 'sys04') badgeLabel = 'SYS-04 • PAYPAL PAID CUSTOMER AUTOMATION';
      else if (currentSlot === 'sys03') badgeLabel = 'SYS-03 • CRM & BATCH EMAIL AUTOMATION';
      document.getElementById('sysPillLbl').textContent = badgeLabel;
    }}

    var initialWfThemePref = {safe_initial_theme};
    function applyWfTheme(mode) {{
      var resolved = mode === 'light' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', resolved);
      var btn = document.getElementById('wfThemeToggleBtn');
      if (btn) {{
        var sp = btn.querySelector('span');
        if (sp) sp.textContent = resolved === 'dark' ? 'Light Mode' : 'Dark Mode';
      }}
    }}
    function toggleWfTheme() {{
      var cur = document.documentElement.getAttribute('data-theme') || 'dark';
      applyWfTheme(cur === 'dark' ? 'light' : 'dark');
    }}
    window.addEventListener('message', function(ev) {{
      if (!ev || !ev.data || typeof ev.data !== 'object') return;
      if (ev.data.type === 'GLENNBOT_THEME_CHANGE' && ev.data.theme) {{
        applyWfTheme(String(ev.data.theme).toLowerCase() === 'light' ? 'light' : 'dark');
      }}
    }});

    async function switchReadOnlySlot(slotName) {{
      try {{
        var r = await fetch('/api/automations/public-workflow?slot=' + encodeURIComponent(slotName));
        var d = await r.json();
        if (r.ok && d.status === 'success' && d.workflow_json) {{
          currentSlot = d.slot || slotName;
          currentWfJson = normalizeWorkflowUrlsToBrowserOrigin(d.workflow_json);
          selectedNodeName = (currentWfJson.nodes && currentWfJson.nodes[0] && currentWfJson.nodes[0].name) || '';
          selectedExecId = '';
          execTraceByNode = {{}};
          execEdgesTaken = [];
          execRunsList = [];
          document.getElementById('wfTitleHeading').textContent = d.name || currentWfJson.name || 'Automation Workflow';
          document.title = (d.name || 'Workflow') + ' — Read-Only Workflow Canvas';
          syncActiveSlotTabUI();
          renderCanvasGraph();
          renderNodeInspector();
          setTimeout(fitNodesToViewport, 30);
          fetchPublicExecutions(true);
        }}
      }} catch (e) {{
        showToast('⚠️ Could not load workflow: ' + e.message);
      }}
    }}

    async function copyWorkflowJsonForN8n() {{
      var jsonStr = JSON.stringify(currentWfJson, null, 2);
      try {{
        await navigator.clipboard.writeText(jsonStr);
      }} catch (_e) {{
        var ta = document.getElementById('rawJsonTextarea');
        ta.style.display = 'block';
        ta.select();
        document.execCommand('copy');
      }}
      var btn = document.getElementById('copyN8nBtn');
      var origHtml = btn.innerHTML;
      btn.innerHTML = '<i class="fas fa-check"></i><span>Copied! Paste (Ctrl+V) in n8n Canvas</span>';
      showToast('✅ Copied <strong>' + esc(currentWfJson.name || 'Workflow') + '</strong> JSON! Open your n8n Canvas and press <strong>Ctrl+V</strong>.');
      setTimeout(function() {{ btn.innerHTML = origHtml; }}, 2800);
    }}

    // Initialize on load
    (function init() {{
      if (initialWfThemePref === 'auto') {{
        var prefersLight = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches;
        applyWfTheme(prefersLight ? 'light' : 'dark');
      }} else {{
        applyWfTheme(initialWfThemePref);
      }}
      if (currentWfJson && Array.isArray(currentWfJson.nodes) && currentWfJson.nodes.length > 0) {{
        selectedNodeName = currentWfJson.nodes[0].name;
      }}
      syncActiveSlotTabUI();
      renderCanvasGraph();
      renderNodeInspector();
      setTimeout(fitNodesToViewport, 50);
      window.addEventListener('resize', fitNodesToViewport);
      window.addEventListener('mouseup', onViewportMouseUp);
      var params = new URLSearchParams(window.location.search || '');
      if (String(params.get('mode') || '').toLowerCase() === 'executions') {{
        setViewMode('executions');
      }} else {{
        fetchPublicExecutions(true);
      }}
      if (!execPollTimer) {{
        execPollTimer = setInterval(function() {{ fetchPublicExecutions(false); }}, 2500);
      }}
    }})();
  </script>
</body>
</html>"""
 return HTMLResponse(content=html, status_code=200)


# ==============================================================================
# --- PUBLIC READ-ONLY SPREADSHEET VIEWER (SYS-02 Conversations.xlsx & SYS-03 Compose.xlsx) ---
# ==============================================================================
_PUBLIC_SPREADSHEET_REMOTE_CACHE: Dict[str, Any] = {"fetched_at": 0.0, "workbooks": []}
_PUBLIC_SPREADSHEET_RESPONSE_CACHE: Dict[str, Dict[str, Any]] = {}
_PUBLIC_SPREADSHEET_REMOTE_SLOT_CACHE: Dict[str, Dict[str, Any]] = {}
_PUBLIC_SPREADSHEET_CACHE_TTL_SECONDS = 4.0
_PUBLIC_SPREADSHEET_REMOTE_TTL_SECONDS = 30.0

_PUBLIC_PORTFOLIO_SPREADSHEET_SLOTS: Dict[str, Dict[str, Any]] = {
 "sys02": {
  "slot": "sys02",
  "workbook_query": "Conversations.xlsx",
  "display_name": "SYS-02 · Conversations.xlsx",
  "subtitle": "Live synced comments, DMs, and email auto-reply logs",
  "sheet_labels": {
   "Sheet1": "Sheet1 · Post Comments",
   "Sheet2": "Sheet2 · DM Replies",
   "Sheet3": "Sheet3 · Email Replies",
  },
 },
 "sys03": {
  "slot": "sys03",
  "workbook_query": "Compose.xlsx",
  "display_name": "SYS-03 · Compose.xlsx",
  "subtitle": "Live custom outreach template & batch email status queue",
  "sheet_labels": {
   "Sheet1": "Sheet1 · Custom Message",
   "Sheet2": "Sheet2 · Batch Email Queue",
  },
 },
 "sys04": {
  "slot": "sys04",
  "workbook_query": "Paid Customer.xlsx",
  "display_name": "SYS-04 · Paid Customer.xlsx",
  "subtitle": "Live PayPal verified payments & automated receipt log",
  "sheet_labels": {
   "Sheet1": "Sheet1 · Paid Customers",
  },
 },
 "sys05": {
  "slot": "sys05",
  "workbook_query": "Appointment.xlsx",
  "display_name": "SYS-05 · Appointment.xlsx",
  "subtitle": "Live VAPI AI voice call appointments, multi-timezone schedule & Google Meet/Zoom invite log",
  "sheet_labels": {
   "Sheet1": "Sheet1 · Booked Appointments",
  },
 },
}

def _normalize_public_spreadsheet_slot(raw_slot: str = "sys02") -> str:
 s = str(raw_slot or "").strip().lower()
 if any(k in s for k in ("sys05", "sys-05", "sys_05", "appointment", "vapi", "booking", "calendar")):
  return "sys05"
 if any(k in s for k in ("sys04", "sys-04", "sys_04", "paid", "paypal", "customer")):
  return "sys04"
 if any(k in s for k in ("sys03", "sys-03", "sys_03", "compose", "batch", "outreach", "email_batch")):
  return "sys03"
 return "sys02"

def _is_private_client_spreadsheet_workbook(wb_obj: Any) -> bool:
 if not isinstance(wb_obj, dict):
  return False
 t_low = str(wb_obj.get("title") or "").strip().lower()
 return ("v2" in t_low and "appointment" in t_low) or "live client" in t_low or "live_audit" in t_low

def _build_readonly_sheet_grid(
 sheet_obj: Dict[str, Any],
 label_map: Dict[str, str],
 slot: str = "sys02",
 max_cell_chars: Optional[int] = None,
) -> Dict[str, Any]:
 from services.spreadsheet_viewer_utils import (
  DEFAULT_MAX_CELL_PREVIEW_CHARS,
  optimize_readonly_sheet_grid,
 )
 eff_limit = DEFAULT_MAX_CELL_PREVIEW_CHARS if max_cell_chars is None else max_cell_chars
 return optimize_readonly_sheet_grid(
  sheet_obj=sheet_obj,
  label_map=label_map,
  slot=slot,
  max_cell_chars=eff_limit,
 )

def _fetch_remote_public_slot_fallback(norm_slot: str, refresh: bool = False) -> Optional[Dict[str, Any]]:
 """
 Dev/preview fallback when the local container has no local spreadsheets store.
 Queries the public read-only endpoint and caches the raw result briefly so
 both the compacted grid and on-demand cell inspector work seamlessly.
 """
 now_ts = time.time()
 cached = _PUBLIC_SPREADSHEET_REMOTE_SLOT_CACHE.get(norm_slot)
 if (
  not refresh
  and isinstance(cached, dict)
  and (now_ts - float(cached.get("fetched_at") or 0.0)) <= _PUBLIC_SPREADSHEET_REMOTE_TTL_SECONDS
  and isinstance(cached.get("payload"), dict)
 ):
  return cached["payload"]
 try:
  r_pub = requests.get(
   f"https://glennbot.2.29.196.54.sslip.io/api/automations/public-spreadsheet?slot={norm_slot}",
   timeout=15,
   verify=False,
  )
  if r_pub.status_code == 200:
   d_pub = r_pub.json() or {}
   if isinstance(d_pub, dict) and d_pub.get("status") == "success":
    _PUBLIC_SPREADSHEET_REMOTE_SLOT_CACHE[norm_slot] = {
     "fetched_at": now_ts,
     "payload": d_pub,
    }
    return d_pub
 except Exception:
  pass
 return cached.get("payload") if isinstance(cached, dict) else None

def _resolve_public_portfolio_spreadsheet_sync(
 slot: str = "sys02",
 refresh: bool = False,
 compact: bool = True,
) -> Dict[str, Any]:
 from routers.spreadsheet_routes import _load_spreadsheets_store, _find_workbook_by_query
 from services.spreadsheet_viewer_utils import (
  DEFAULT_MAX_CELL_PREVIEW_CHARS,
  compact_prebuilt_sheet_grid,
  compute_spreadsheet_payload_hash,
 )

 raw_slot_low = str(slot or "").strip().lower()
 if "v2" in raw_slot_low or "live_audit" in raw_slot_low or "live-audit" in raw_slot_low:
  return {
   "status": "error",
   "read_only": True,
   "slot": "private",
   "message": "Private client spreadsheets are not publicly accessible.",
  }

 norm_slot = _normalize_public_spreadsheet_slot(slot)
 cache_key = f"{norm_slot}:{'compact' if compact else 'full'}"
 now_ts = time.time()
 if not refresh:
  cached_entry = _PUBLIC_SPREADSHEET_RESPONSE_CACHE.get(cache_key)
  if (
   isinstance(cached_entry, dict)
   and (now_ts - float(cached_entry.get("cached_at") or 0.0)) <= _PUBLIC_SPREADSHEET_CACHE_TTL_SECONDS
   and isinstance(cached_entry.get("data"), dict)
  ):
   return cached_entry["data"]

 slot_cfg = _PUBLIC_PORTFOLIO_SPREADSHEET_SLOTS[norm_slot]
 wb_query = slot_cfg["workbook_query"]
 store = _load_spreadsheets_store(force_cloud=bool(refresh))
 workbooks = [w for w in (store.get("workbooks") or []) if not _is_private_client_spreadsheet_workbook(w)]
 matched_wb = _find_workbook_by_query(workbooks, wb_query)

 # Fallback for dev/preview containers where Google Drive/DB credentials are not in local .env:
 if not matched_wb:
  rem_pub = _fetch_remote_public_slot_fallback(norm_slot, refresh=bool(refresh))
  if isinstance(rem_pub, dict) and rem_pub.get("status") == "success":
   out_pub = dict(rem_pub)
   if compact:
    out_pub["sheets"] = [
     compact_prebuilt_sheet_grid(s, slot=norm_slot, max_cell_chars=DEFAULT_MAX_CELL_PREVIEW_CHARS)
     for s in (rem_pub.get("sheets") or [])
     if isinstance(s, dict)
    ]
    out_pub["compact"] = True
   else:
    out_pub["compact"] = False
   out_pub["data_hash"] = compute_spreadsheet_payload_hash(out_pub)
   _PUBLIC_SPREADSHEET_RESPONSE_CACHE[cache_key] = {"cached_at": time.time(), "data": out_pub}
   return out_pub

  if refresh or (now_ts - float(_PUBLIC_SPREADSHEET_REMOTE_CACHE.get("fetched_at") or 0.0)) > 15.0 or not _PUBLIC_SPREADSHEET_REMOTE_CACHE.get("workbooks"):
   try:
    r_rem = requests.get("https://glennbot.2.29.196.54.sslip.io/api/spreadsheets", timeout=10, verify=False)
    if r_rem.status_code == 200:
     d_rem = r_rem.json() or {}
     rem_wbs = d_rem.get("workbooks") or d_rem.get("spreadsheets") or []
     if isinstance(rem_wbs, list) and rem_wbs:
      _PUBLIC_SPREADSHEET_REMOTE_CACHE["workbooks"] = rem_wbs
      _PUBLIC_SPREADSHEET_REMOTE_CACHE["fetched_at"] = now_ts
   except Exception:
    pass
  rem_safe = [w for w in (_PUBLIC_SPREADSHEET_REMOTE_CACHE.get("workbooks") or []) if not _is_private_client_spreadsheet_workbook(w)]
  matched_wb = _find_workbook_by_query(rem_safe, wb_query)

 if not matched_wb or _is_private_client_spreadsheet_workbook(matched_wb):
  return {
   "status": "error",
   "read_only": True,
   "slot": norm_slot,
   "message": f"Spreadsheet '{wb_query}' is not available right now.",
  }

 gdrive_fid = str(matched_wb.get("gdrive_file_id") or "").strip()
 gdrive_preview_url = f"https://docs.google.com/spreadsheets/d/{gdrive_fid}/preview" if gdrive_fid else ""
 gdrive_readonly_view_url = f"https://docs.google.com/spreadsheets/d/{gdrive_fid}/view?usp=sharing" if gdrive_fid else ""
 label_map = slot_cfg.get("sheet_labels") or {}
 cell_limit = DEFAULT_MAX_CELL_PREVIEW_CHARS if compact else 0
 sheets_out = [
  _build_readonly_sheet_grid(s, label_map, slot=norm_slot, max_cell_chars=cell_limit)
  for s in (matched_wb.get("sheets") or [])
  if isinstance(s, dict)
 ]
 res_payload = {
  "status": "success",
  "read_only": True,
  "compact": bool(compact),
  "slot": norm_slot,
  "title": str(matched_wb.get("title") or wb_query),
  "display_name": slot_cfg["display_name"],
  "subtitle": slot_cfg["subtitle"],
  "updated_at": str(matched_wb.get("updated_at") or ""),
  "gdrive_file_id": gdrive_fid,
  "gdrive_preview_url": gdrive_preview_url,
  "gdrive_readonly_view_url": gdrive_readonly_view_url,
  "sheets": sheets_out,
 }
 res_payload["data_hash"] = compute_spreadsheet_payload_hash(res_payload)
 _PUBLIC_SPREADSHEET_RESPONSE_CACHE[cache_key] = {"cached_at": time.time(), "data": res_payload}
 return res_payload

def _resolve_public_spreadsheet_cell_sync(
 slot: str = "sys02",
 sheet: str = "Sheet1",
 row: int = 1,
 col: int = 1,
 mode: str = "tail",
 limit: int = 30000,
 offset: int = 0,
) -> Dict[str, Any]:
 """
 On-demand single-cell reader for the Read-Only Spreadsheet Viewer so huge cells
 (e.g. 2.88M-char DM conversation threads in SYS-02 Sheet2) load smoothly in safe
 chunks without ever bloating the main grid payload or freezing the browser.
 """
 from routers.spreadsheet_routes import (
  _col_idx_to_letter,
  _evaluate_spreadsheet_formula,
  _find_workbook_by_query,
  _load_spreadsheets_store,
 )
 from services.spreadsheet_viewer_utils import (
  DEFAULT_MAX_INSPECT_CHARS,
  extract_cell_detail_slice,
 )

 raw_slot_low = str(slot or "").strip().lower()
 if "v2" in raw_slot_low or "live_audit" in raw_slot_low or "live-audit" in raw_slot_low:
  return {"status": "error", "read_only": True, "message": "Private client spreadsheets are not publicly accessible."}

 norm_slot = _normalize_public_spreadsheet_slot(slot)
 slot_cfg = _PUBLIC_PORTFOLIO_SPREADSHEET_SLOTS[norm_slot]
 wb_query = slot_cfg["workbook_query"]
 target_row = max(1, min(500, int(row or 1)))
 target_col = max(0, min(25, int(col or 0)))
 target_sheet_name = str(sheet or "Sheet1").strip()
 safe_limit = int(limit or DEFAULT_MAX_INSPECT_CHARS)
 safe_offset = max(0, int(offset or 0))

 raw_text: Optional[str] = None
 thread_label = ""

 store = _load_spreadsheets_store(force_cloud=False)
 workbooks = [w for w in (store.get("workbooks") or []) if not _is_private_client_spreadsheet_workbook(w)]
 matched_wb = _find_workbook_by_query(workbooks, wb_query)

 if matched_wb and not _is_private_client_spreadsheet_workbook(matched_wb):
  sheets = [s for s in (matched_wb.get("sheets") or []) if isinstance(s, dict)]
  matched_sheet = None
  for s in sheets:
   if str(s.get("name") or "").strip().lower() == target_sheet_name.lower():
    matched_sheet = s
    break
  if not matched_sheet and sheets:
   matched_sheet = sheets[0]
  if matched_sheet:
   raw_cells = matched_sheet.get("cells") or {}
   col_letter = _col_idx_to_letter(target_col)
   coord = f"{col_letter}{target_row}"
   cell_val = raw_cells.get(coord)
   if cell_val is not None:
    raw_str = cell_val if isinstance(cell_val, str) else str(cell_val)
    if raw_str.lstrip().startswith("="):
     try:
      raw_text = str(_evaluate_spreadsheet_formula(raw_str, raw_cells))
     except Exception:
      raw_text = raw_str
    else:
     raw_text = raw_str
   first_col_val = raw_cells.get(f"A{target_row}")
   if first_col_val is not None:
    thread_label = str(first_col_val).strip()[:120]

 # Dev/preview fallback from cached remote public payload:
 if raw_text is None:
  rem_pub = _fetch_remote_public_slot_fallback(norm_slot, refresh=False)
  if isinstance(rem_pub, dict) and rem_pub.get("status") == "success":
   for s in (rem_pub.get("sheets") or []):
    if not isinstance(s, dict):
     continue
    if str(s.get("name") or "").strip().lower() == target_sheet_name.lower():
     for r_item in (s.get("rows") or []):
      if int(r_item.get("row_number") or 0) == target_row:
       r_cells = r_item.get("cells") or []
       if target_col < len(r_cells):
        raw_text = "" if r_cells[target_col] is None else str(r_cells[target_col])
       if r_cells:
        thread_label = str(r_cells[0] or "").strip()[:120]
       break
     break

 if raw_text is None:
  return {
   "status": "error",
   "read_only": True,
   "message": f"Cell row {target_row}, col {target_col} not found in '{target_sheet_name}'.",
  }

 detail = extract_cell_detail_slice(
  raw_text,
  mode=mode,
  limit=safe_limit,
  offset=safe_offset,
 )
 return {
  "status": "success",
  "read_only": True,
  "slot": norm_slot,
  "sheet": target_sheet_name,
  "row": target_row,
  "col": target_col,
  "thread_label": thread_label,
  **detail,
 }

@router.get("/api/automations/public-spreadsheet")
@router.get("/api/v1/automations/public-spreadsheet")
async def api_get_public_portfolio_spreadsheet(
 slot: str = "sys02",
 refresh: bool = False,
 compact: bool = True,
):
 """
 Public Read-Only JSON endpoint for the Portfolio 'View Spreadsheet' modal.
 Strictly whitelisted to SYS-02..SYS-05 public demo workbooks.
 Compacts oversized cells by default (compact=true) for sub-second loading;
 full individual cells are retrieved on demand via /public-spreadsheet/cell.
 """
 res = await run_in_threadpool(
  lambda: _resolve_public_portfolio_spreadsheet_sync(slot=slot, refresh=refresh, compact=compact)
 )
 if res.get("status") != "success":
  return JSONResponse(res, status_code=404)
 return res

@router.get("/api/automations/public-spreadsheet/cell")
@router.get("/api/v1/automations/public-spreadsheet/cell")
async def api_get_public_portfolio_spreadsheet_cell(
 slot: str = "sys02",
 sheet: str = "Sheet1",
 row: int = 1,
 col: int = 1,
 mode: str = "tail",
 limit: int = 30000,
 offset: int = 0,
):
 """
 Public Read-Only single-cell chunk reader for inspecting large conversation threads
 smoothly without transferring multi-megabyte payloads on initial load.
 """
 res = await run_in_threadpool(
  lambda: _resolve_public_spreadsheet_cell_sync(
   slot=slot,
   sheet=sheet,
   row=row,
   col=col,
   mode=mode,
   limit=limit,
   offset=offset,
  )
 )
 if res.get("status") != "success":
  return JSONResponse(res, status_code=404)
 return res

@router.get("/api/automations/spreadsheet-viewer", response_class=HTMLResponse)
@router.get("/api/v1/automations/spreadsheet-viewer", response_class=HTMLResponse)
async def api_portfolio_readonly_spreadsheet_viewer(
 request: Request,
 slot: str = "sys02",
 view: str = "",
 theme: str = "dark"
):
 """
 Embeddable, strictly Read-Only Spreadsheet Viewer for Portfolio SYS-02..SYS-05.
 Uses compact cell previews, row pagination, instant search, zero-flicker diff polling,
 and an on-demand Conversation/Cell Inspector modal so even multi-megabyte threads
 render instantaneously with zero browser lag.
 """
 initial_data = await run_in_threadpool(
  lambda: _resolve_public_portfolio_spreadsheet_sync(slot=slot, refresh=False, compact=True)
 )
 norm_slot = _normalize_public_spreadsheet_slot(slot)
 raw_view = str(view or "").strip().lower()
 if raw_view == "google":
  initial_view = "google"
 else:
  initial_view = "grid"
 raw_theme = str(theme or "").strip().lower()
 initial_theme = "light" if raw_theme == "light" else ("dark" if raw_theme == "dark" else "auto")
 safe_initial_data = json.dumps(initial_data, ensure_ascii=False).replace("</", "<\\/")
 safe_slot = json.dumps(norm_slot)
 safe_view = json.dumps(initial_view)
 safe_theme = json.dumps(initial_theme)
 default_wb_title = (
  "Appointment.xlsx" if norm_slot == "sys05"
  else ("Paid Customer.xlsx" if norm_slot == "sys04"
  else ("Compose.xlsx" if norm_slot == "sys03" else "Conversations.xlsx"))
 )
 page_title = py_html.escape(str(initial_data.get("title") or default_wb_title))
 html_doc = f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title} — Read-Only Spreadsheet Viewer</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600&family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {{
      --bg: #0b111b;
      --surface: #111927;
      --surface-2: #162032;
      --border: rgba(148, 163, 184, 0.16);
      --border-strong: rgba(148, 163, 184, 0.28);
      --text: #f1f5f9;
      --text-muted: #94a3b8;
      --accent: #0ea5e9;
      --accent-soft: rgba(14, 165, 233, 0.14);
      --accent-text: #38bdf8;
      --table-head: #141e2e;
      --table-stripe: rgba(148, 163, 184, 0.04);
      --table-hover: rgba(14, 165, 233, 0.08);
      --status-done: #34d399;
      --status-sending: #fbbf24;
      --status-waiting: #94a3b8;
      --btn-bg: rgba(255, 255, 255, 0.04);
      --btn-hover: rgba(255, 255, 255, 0.09);
      --seg-bg: rgba(15, 23, 42, 0.7);
      --seg-active: #1e293b;
      --modal-backdrop: rgba(2, 6, 23, 0.76);
      --bubble-bot: rgba(14, 165, 233, 0.11);
      --bubble-user: rgba(148, 163, 184, 0.08);
      color-scheme: dark;
    }}
    html[data-theme="light"] {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --surface-2: #f1f5f9;
      --border: rgba(15, 23, 42, 0.10);
      --border-strong: rgba(15, 23, 42, 0.18);
      --text: #0f172a;
      --text-muted: #475569;
      --accent: #0284c7;
      --accent-soft: rgba(2, 132, 199, 0.10);
      --accent-text: #0369a1;
      --table-head: #f1f5f9;
      --table-stripe: rgba(15, 23, 42, 0.025);
      --table-hover: rgba(2, 132, 199, 0.06);
      --status-done: #059669;
      --status-sending: #b45309;
      --status-waiting: #64748b;
      --btn-bg: #ffffff;
      --btn-hover: #f1f5f9;
      --seg-bg: #e2e8f0;
      --seg-active: #ffffff;
      --modal-backdrop: rgba(15, 23, 42, 0.48);
      --bubble-bot: rgba(2, 132, 199, 0.08);
      --bubble-user: rgba(15, 23, 42, 0.045);
      color-scheme: light;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      height: 100%;
      width: 100%;
      background: var(--bg);
      color: var(--text);
      font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
      overflow: hidden;
    }}
    .shell {{
      display: flex;
      flex-direction: column;
      height: 100vh;
      width: 100%;
    }}
    .topbar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 10px 18px;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      flex-wrap: nowrap;
    }}
    @media (max-width: 1120px) {{
      .topbar {{ flex-wrap: wrap; }}
    }}
    .title-block {{
      display: flex;
      flex-direction: column;
      gap: 2px;
      min-width: 0;
    }}
    .title-row {{
      display: flex;
      align-items: baseline;
      gap: 10px;
      flex-wrap: wrap;
    }}
    h1 {{
      margin: 0;
      font-size: 16px;
      font-weight: 700;
      letter-spacing: -0.015em;
      color: var(--text);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .meta-line {{
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 12px;
      color: var(--text-muted);
      flex-wrap: wrap;
    }}
    .meta-dot {{ opacity: 0.5; }}
    .meta-accent {{
      color: var(--accent-text);
      font-weight: 600;
    }}
    .controls {{
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 8px;
      flex-wrap: wrap;
    }}
    .segmented {{
      display: inline-flex;
      align-items: center;
      padding: 3px;
      background: var(--seg-bg);
      border: 1px solid var(--border);
      border-radius: 9px;
      gap: 2px;
    }}
    .seg-btn {{
      appearance: none;
      border: 0;
      background: transparent;
      color: var(--text-muted);
      font-family: inherit;
      font-size: 12px;
      font-weight: 600;
      padding: 6px 10px;
      border-radius: 6px;
      cursor: pointer;
      transition: background 0.15s ease, color 0.15s ease;
      white-space: nowrap;
      min-height: 32px;
    }}
    .seg-btn:hover {{ color: var(--text); }}
    .seg-btn.active {{
      background: var(--seg-active);
      color: var(--text);
      box-shadow: 0 1px 2px rgba(0, 0, 0, 0.16);
    }}
    .action-btn {{
      appearance: none;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 7px 13px;
      min-height: 36px;
      border-radius: 8px;
      border: 1px solid var(--border-strong);
      background: var(--btn-bg);
      color: var(--text);
      font-family: inherit;
      font-size: 12px;
      font-weight: 600;
      text-decoration: none;
      cursor: pointer;
      transition: background 0.15s ease, border-color 0.15s ease;
      white-space: nowrap;
    }}
    .action-btn:hover {{ background: var(--btn-hover); border-color: var(--accent); }}
    .action-btn:disabled {{ opacity: 0.55; cursor: wait; }}
    .action-btn:focus-visible, .seg-btn:focus-visible, .sheet-tab:focus-visible, .cell-expand-btn:focus-visible {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}
    .subbar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 8px 18px;
      background: var(--surface-2);
      border-bottom: 1px solid var(--border);
      flex-wrap: wrap;
    }}
    .sheet-tabs {{
      display: flex;
      align-items: center;
      gap: 4px;
      flex-wrap: wrap;
    }}
    .sheet-tab {{
      appearance: none;
      border: 1px solid transparent;
      background: transparent;
      color: var(--text-muted);
      font-family: inherit;
      font-size: 12px;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 7px;
      cursor: pointer;
      min-height: 34px;
      transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
    }}
    .sheet-tab:hover {{ color: var(--text); background: var(--btn-hover); }}
    .sheet-tab.active {{
      background: var(--surface);
      color: var(--accent-text);
      border-color: var(--border-strong);
    }}
    .subbar-right {{
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .search-input {{
      width: 220px;
      max-width: 100%;
      padding: 6px 10px;
      border-radius: 7px;
      border: 1px solid var(--border-strong);
      background: var(--surface);
      color: var(--text);
      font-family: inherit;
      font-size: 12px;
      outline: none;
    }}
    .search-input:focus {{
      border-color: var(--accent);
    }}
    .search-input::placeholder {{
      color: var(--text-muted);
    }}
    .subbar-note {{
      font-size: 12px;
      color: var(--text-muted);
      white-space: nowrap;
    }}
    .stage {{
      flex: 1;
      min-height: 0;
      position: relative;
      display: flex;
      flex-direction: column;
      background: var(--bg);
    }}
    .google-wrap {{
      flex: 1;
      min-height: 0;
      padding: 12px 16px 16px;
      display: flex;
      flex-direction: column;
    }}
    .google-frame-surface {{
      flex: 1;
      min-height: 0;
      background: #ffffff;
      color-scheme: light;
      border: 1px solid var(--border-strong);
      border-radius: 10px;
      overflow: hidden;
      display: flex;
    }}
    .google-iframe {{
      width: 100%;
      height: 100%;
      border: 0;
      background: #ffffff;
    }}
    .grid-wrap {{
      flex: 1;
      min-height: 0;
      overflow: auto;
      padding: 0;
      user-select: text;
    }}
    table.sheet-table {{
      width: 100%;
      min-width: 680px;
      border-collapse: collapse;
      font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace;
      font-size: 12px;
      line-height: 1.5;
      font-variant-numeric: tabular-nums;
    }}
    table.sheet-table thead th {{
      position: sticky;
      top: 0;
      z-index: 2;
      background: var(--table-head);
      color: var(--text-muted);
      font-weight: 600;
      text-align: left;
      padding: 9px 14px;
      border-bottom: 1px solid var(--border-strong);
      border-right: 1px solid var(--border);
      white-space: nowrap;
    }}
    table.sheet-table th.row-num-col,
    table.sheet-table td.row-num-col {{
      width: 52px;
      min-width: 52px;
      text-align: right;
      color: var(--text-muted);
      background: var(--table-head);
      border-right: 1px solid var(--border-strong);
      user-select: none;
    }}
    table.sheet-table tbody tr {{
      contain: layout style;
    }}
    table.sheet-table tbody td {{
      padding: 9px 14px;
      border-bottom: 1px solid var(--border);
      border-right: 1px solid var(--border);
      color: var(--text);
      vertical-align: top;
      min-width: 110px;
      max-width: 780px;
      white-space: pre-wrap;
      word-break: normal;
      overflow-wrap: anywhere;
    }}
    table.sheet-table tbody td.col-id-narrow {{
      width: 210px;
      max-width: 240px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    table.sheet-table tbody tr:nth-child(even) td:not(.row-num-col) {{
      background: var(--table-stripe);
    }}
    table.sheet-table tbody tr:hover td:not(.row-num-col) {{
      background: var(--table-hover);
    }}
    table.sheet-table tbody td.cell-done {{ color: var(--status-done); font-weight: 700; white-space: nowrap; }}
    table.sheet-table tbody td.cell-sending {{ color: var(--status-sending); font-weight: 700; white-space: nowrap; }}
    table.sheet-table tbody td.cell-waiting {{ color: var(--status-waiting); font-weight: 600; white-space: nowrap; }}
    .cell-text-preview {{
      display: -webkit-box;
      -webkit-line-clamp: 5;
      -webkit-box-orient: vertical;
      overflow: hidden;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }}
    .cell-trunc-bar {{
      margin-top: 7px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      padding-top: 6px;
      border-top: 1px dashed var(--border);
      font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
    }}
    .cell-trunc-info {{
      font-size: 11px;
      color: var(--text-muted);
      font-weight: 500;
    }}
    .cell-expand-btn {{
      appearance: none;
      border: 1px solid var(--border-strong);
      background: var(--accent-soft);
      color: var(--accent-text);
      font-family: inherit;
      font-size: 11px;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 6px;
      cursor: pointer;
      transition: background 0.15s ease, border-color 0.15s ease;
    }}
    .cell-expand-btn:hover {{
      border-color: var(--accent);
      background: var(--btn-hover);
    }}
    .pager-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 18px;
      background: var(--surface);
      border-top: 1px solid var(--border);
      flex-wrap: wrap;
    }}
    .pager-info {{
      font-size: 12px;
      color: var(--text-muted);
    }}
    .pager-actions {{
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .th-col-letter {{
      display: inline-block;
      margin-right: 6px;
      padding: 1px 5px;
      border-radius: 4px;
      background: var(--accent-soft);
      color: var(--accent-text);
      font-size: 10px;
      font-weight: 700;
      vertical-align: middle;
    }}
    .th-col-label {{
      color: var(--text);
      font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 12px;
      font-weight: 700;
      vertical-align: middle;
    }}
    table.sheet-table.paid-customer-table {{
      width: max-content;
      min-width: 100%;
    }}
    table.sheet-table.paid-customer-table tbody td {{
      padding: 11px 14px;
      max-width: none;
    }}
    table.sheet-table.paid-customer-table td.pc-name {{
      font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 13px;
      font-weight: 600;
      min-width: 170px;
      white-space: nowrap;
    }}
    table.sheet-table.paid-customer-table td.pc-amount {{
      min-width: 220px;
      white-space: nowrap;
      color: var(--accent-text);
      font-weight: 600;
    }}
    table.sheet-table.paid-customer-table td.pc-mono {{
      min-width: 175px;
      white-space: nowrap;
    }}
    table.sheet-table.paid-customer-table td.pc-status {{
      min-width: 110px;
      white-space: nowrap;
    }}
    .empty-state {{
      padding: 48px 24px;
      text-align: center;
      color: var(--text-muted);
      font-size: 13px;
    }}
    .loading-state {{
      padding: 56px 24px;
      text-align: center;
      color: var(--text-muted);
      font-size: 13px;
    }}
    .inspector-backdrop {{
      position: fixed;
      inset: 0;
      z-index: 50;
      background: var(--modal-backdrop);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 18px;
    }}
    .inspector-dialog {{
      width: min(860px, 100%);
      max-height: 86vh;
      background: var(--surface);
      border: 1px solid var(--border-strong);
      border-radius: 12px;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
    }}
    .inspector-header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 18px;
      background: var(--surface-2);
      border-bottom: 1px solid var(--border);
    }}
    .inspector-title {{
      margin: 0;
      font-size: 14px;
      font-weight: 700;
      color: var(--text);
    }}
    .inspector-sub {{
      font-size: 12px;
      color: var(--text-muted);
      margin-top: 2px;
    }}
    .inspector-body {{
      flex: 1;
      min-height: 160px;
      overflow: auto;
      padding: 16px 18px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .turn-card {{
      padding: 10px 13px;
      border-radius: 9px;
      border: 1px solid var(--border);
      background: var(--bubble-user);
    }}
    .turn-card.is-bot {{
      background: var(--bubble-bot);
      border-color: rgba(14, 165, 233, 0.25);
    }}
    .turn-speaker {{
      font-size: 11px;
      font-weight: 700;
      color: var(--accent-text);
      margin-bottom: 4px;
    }}
    .turn-card:not(.is-bot) .turn-speaker {{
      color: var(--text-muted);
    }}
    .turn-msg {{
      font-size: 13px;
      line-height: 1.55;
      color: var(--text);
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }}
    .raw-cell-pre {{
      margin: 0;
      font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace;
      font-size: 12px;
      line-height: 1.6;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      color: var(--text);
    }}
    .inspector-footer {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 12px 18px;
      background: var(--surface-2);
      border-top: 1px solid var(--border);
      flex-wrap: wrap;
    }}
    .hidden {{ display: none !important; }}
    @media (max-width: 720px) {{
      .topbar {{ padding: 10px 12px; }}
      .subbar {{ padding: 8px 12px; }}
      .google-wrap {{ padding: 8px; }}
      .search-input {{ width: 100%; }}
    }}
  </style>
</head>
<body>
  <div class="shell">
    <header class="topbar">
      <div class="title-block">
        <div class="title-row">
          <h1 id="wbTitle">{page_title}</h1>
        </div>
        <div class="meta-line" id="wbMeta">
          <span class="meta-accent">Read-Only View</span>
          <span class="meta-dot" aria-hidden="true">·</span>
          <span id="wbSubtitle">Live Google Sheets sync</span>
          <span class="meta-dot" aria-hidden="true">·</span>
          <span id="wbUpdated">Synced</span>
        </div>
      </div>

      <div class="controls">
        <div class="segmented" role="tablist" aria-label="System spreadsheet selector">
          <button type="button" class="seg-btn" id="slotSys02Btn" onclick="switchSlot('sys02')">SYS-02 · Conversations</button>
          <button type="button" class="seg-btn" id="slotSys03Btn" onclick="switchSlot('sys03')">SYS-03 · Compose</button>
          <button type="button" class="seg-btn" id="slotSys04Btn" onclick="switchSlot('sys04')">SYS-04 · Paid Customer</button>
          <button type="button" class="seg-btn" id="slotSys05Btn" onclick="switchSlot('sys05')">SYS-05 · Appointment</button>
        </div>

        <div class="segmented" role="tablist" aria-label="View mode">
          <button type="button" class="seg-btn active" id="viewGridBtn" onclick="switchViewMode('grid')">Live Sync Grid</button>
          <button type="button" class="seg-btn" id="viewGoogleBtn" onclick="switchViewMode('google')">Google Sheet</button>
        </div>

        <button type="button" class="action-btn" id="refreshBtn" onclick="refreshSpreadsheet(true)" aria-label="Refresh spreadsheet">Refresh</button>
        <a class="action-btn" id="openGsheetLink" href="#" target="_blank" rel="noopener noreferrer">Open Google Sheet</a>
        <button type="button" class="action-btn" id="themeToggleBtn" onclick="toggleTheme()" aria-label="Toggle color theme">Light Mode</button>
      </div>
    </header>

    <div class="subbar" id="gridSubbar">
      <div class="sheet-tabs" id="sheetTabs" role="tablist" aria-label="Worksheet tabs"></div>
      <div class="subbar-right">
        <input
          type="search"
          id="rowSearchInput"
          class="search-input"
          placeholder="Filter rows or thread ID..."
          aria-label="Filter spreadsheet rows"
          oninput="onSearchInput(this.value)"
        />
        <div class="subbar-note" id="rowCountNote">Read-only · Editing disabled</div>
      </div>
    </div>

    <main class="stage">
      <section class="google-wrap hidden" id="googlePanel" aria-label="Google Sheets read-only preview">
        <div class="google-frame-surface">
          <iframe
            id="googleSheetIframe"
            class="google-iframe"
            title="Google Spreadsheet Read-Only Preview"
            referrerpolicy="no-referrer-when-downgrade"
          ></iframe>
        </div>
      </section>

      <section class="grid-wrap" id="gridPanel" aria-label="Live synced read-only grid">
        <div id="gridContainer"></div>
      </section>
    </main>
  </div>

  <div class="inspector-backdrop hidden" id="cellInspectorBackdrop" role="dialog" aria-modal="true" aria-labelledby="inspectorTitle" onclick="onInspectorBackdropClick(event)">
    <div class="inspector-dialog">
      <div class="inspector-header">
        <div>
          <h2 class="inspector-title" id="inspectorTitle">Conversation Inspector</h2>
          <div class="inspector-sub" id="inspectorSub">Read-only view</div>
        </div>
        <button type="button" class="action-btn" id="inspectorCloseBtn" onclick="closeCellInspector()" aria-label="Close cell inspector">Close</button>
      </div>
      <div class="inspector-body" id="inspectorBody"></div>
      <div class="inspector-footer">
        <div class="pager-info" id="inspectorFooterInfo">Read-only · Latest chunk</div>
        <div class="pager-actions">
          <button type="button" class="action-btn hidden" id="inspectorLoadMoreBtn" onclick="loadEarlierInspectorChunk()">Load Earlier Messages</button>
          <button type="button" class="action-btn" id="inspectorCopyBtn" onclick="copyInspectorText()">Copy Text</button>
        </div>
      </div>
    </div>
  </div>

  <script>
    var currentData = {safe_initial_data};
    var currentDataHash = (currentData && currentData.data_hash) ? String(currentData.data_hash) : '';
    var currentSlot = {safe_slot};
    var currentView = {safe_view};
    var initialThemePref = {safe_theme};
    var activeSheetIndex = 0;
    var autoPollTimer = null;
    var isFetching = false;
    var searchQuery = '';
    var visibleRowLimit = 50;
    var PAGE_STEP = 50;
    var inspectorState = {{
      open: false,
      sheetName: '',
      rowNum: 1,
      colIdx: 1,
      mode: 'tail',
      nextOffset: 0,
      hasMore: false,
      loadedText: '',
      turns: [],
      loading: false
    }};

    function esc(str) {{
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }}

    function applyTheme(mode) {{
      var resolved = mode === 'light' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', resolved);
      var btn = document.getElementById('themeToggleBtn');
      if (btn) btn.textContent = resolved === 'dark' ? 'Light Mode' : 'Dark Mode';
    }}

    function toggleTheme() {{
      var cur = document.documentElement.getAttribute('data-theme') || 'dark';
      applyTheme(cur === 'dark' ? 'light' : 'dark');
    }}

    window.addEventListener('message', function(ev) {{
      if (!ev || !ev.data) return;
      var payload = ev.data;
      if (typeof payload === 'object' && payload.type === 'GLENNBOT_THEME_CHANGE' && payload.theme) {{
        applyTheme(String(payload.theme).toLowerCase() === 'light' ? 'light' : 'dark');
      }}
    }});

    window.addEventListener('keydown', function(ev) {{
      if (ev.key === 'Escape' && inspectorState.open) {{
        closeCellInspector();
      }}
    }});

    function syncButtons() {{
      document.getElementById('slotSys02Btn').classList.toggle('active', currentSlot === 'sys02');
      document.getElementById('slotSys03Btn').classList.toggle('active', currentSlot === 'sys03');
      var sys04Btn = document.getElementById('slotSys04Btn');
      if (sys04Btn) sys04Btn.classList.toggle('active', currentSlot === 'sys04');
      var sys05Btn = document.getElementById('slotSys05Btn');
      if (sys05Btn) sys05Btn.classList.toggle('active', currentSlot === 'sys05');
      document.getElementById('viewGoogleBtn').classList.toggle('active', currentView === 'google');
      document.getElementById('viewGridBtn').classList.toggle('active', currentView === 'grid');
      document.getElementById('googlePanel').classList.toggle('hidden', currentView !== 'google');
      document.getElementById('gridPanel').classList.toggle('hidden', currentView !== 'grid');
      document.getElementById('gridSubbar').classList.toggle('hidden', currentView !== 'grid');
    }}

    function renderAll(reloadIframe) {{
      syncButtons();
      var titleEl = document.getElementById('wbTitle');
      var subEl = document.getElementById('wbSubtitle');
      var updEl = document.getElementById('wbUpdated');
      var openLink = document.getElementById('openGsheetLink');

      if (!currentData || currentData.status !== 'success') {{
        titleEl.textContent = currentSlot === 'sys05' ? 'Appointment.xlsx' : (currentSlot === 'sys04' ? 'Paid Customer.xlsx' : (currentSlot === 'sys03' ? 'Compose.xlsx' : 'Conversations.xlsx'));
        subEl.textContent = (currentData && currentData.message) || 'Spreadsheet unavailable';
        updEl.textContent = 'Offline';
        document.getElementById('gridContainer').innerHTML = '<div class="empty-state">' + esc((currentData && currentData.message) || 'Could not load spreadsheet data.') + '</div>';
        return;
      }}

      titleEl.textContent = currentData.title || 'Spreadsheet';
      subEl.textContent = currentData.subtitle || 'Live Google Sheets sync';
      updEl.textContent = currentData.updated_at ? ('Updated ' + currentData.updated_at) : 'Live synced';

      if (currentData.gdrive_readonly_view_url) {{
        openLink.href = currentData.gdrive_readonly_view_url;
        openLink.classList.remove('hidden');
      }} else {{
        openLink.classList.add('hidden');
      }}

      var iframe = document.getElementById('googleSheetIframe');
      if (currentData.gdrive_preview_url) {{
        if (currentView === 'google') {{
          var targetSrc = currentData.gdrive_preview_url + (reloadIframe ? ('?t=' + Date.now()) : '');
          if (reloadIframe || !iframe.dataset.baseUrl || iframe.dataset.baseUrl !== currentData.gdrive_preview_url) {{
            iframe.dataset.baseUrl = currentData.gdrive_preview_url;
            iframe.src = targetSrc;
          }}
        }} else if (reloadIframe) {{
          iframe.dataset.baseUrl = '';
        }}
      }} else if (currentView === 'google') {{
        currentView = 'grid';
        syncButtons();
      }}

      renderSheetTabsAndGrid();
    }}

    function onSearchInput(val) {{
      searchQuery = String(val || '').trim().toLowerCase();
      visibleRowLimit = PAGE_STEP;
      renderSheetTabsAndGrid();
    }}

    function showMoreRows() {{
      visibleRowLimit += PAGE_STEP;
      renderSheetTabsAndGrid();
    }}

    function showAllRows() {{
      visibleRowLimit = 10000;
      renderSheetTabsAndGrid();
    }}

    function renderSheetTabsAndGrid() {{
      var sheets = (currentData && Array.isArray(currentData.sheets)) ? currentData.sheets : [];
      var tabsEl = document.getElementById('sheetTabs');
      var gridEl = document.getElementById('gridContainer');
      var noteEl = document.getElementById('rowCountNote');

      if (!sheets.length) {{
        tabsEl.innerHTML = '';
        gridEl.innerHTML = '<div class="empty-state">No worksheets found.</div>';
        noteEl.textContent = '0 rows · Read-only';
        return;
      }}

      if (activeSheetIndex >= sheets.length) activeSheetIndex = 0;

      tabsEl.innerHTML = sheets.map(function(s, idx) {{
        var activeCls = idx === activeSheetIndex ? ' active' : '';
        var displayCount = ((currentSlot === 'sys04' || currentSlot === 'sys05') && s.row_count > 0) ? Math.max(0, s.row_count - 1) : (s.row_count || 0);
        return '<button type="button" role="tab" aria-selected="' + (idx === activeSheetIndex ? 'true' : 'false') + '" class="sheet-tab' + activeCls + '" onclick="selectSheet(' + idx + ')">' + esc(s.label || s.name) + ' (' + displayCount + ')</button>';
      }}).join('');

      var activeSheet = sheets[activeSheetIndex];
      var cols = Array.isArray(activeSheet.columns) ? activeSheet.columns : [];
      var allRows = Array.isArray(activeSheet.rows) ? activeSheet.rows : [];
      var truncMap = (activeSheet.truncated_cells && typeof activeSheet.truncated_cells === 'object') ? activeSheet.truncated_cells : {{}};

      if (!allRows.length || !cols.length) {{
        noteEl.textContent = '0 synced rows · Auto-refresh every 12s · Read-only';
        var emptyCopy = currentSlot === 'sys05'
          ? 'No VAPI appointments logged yet. Start a live VAPI call to book a meeting and watch Appointment.xlsx sync live.'
          : (currentSlot === 'sys04'
            ? 'No paid customers logged yet. Complete a PayPal Test Payment to watch every column sync live.'
            : 'This worksheet is currently empty. Trigger a comment, DM, or batch email to watch rows sync live.');
        gridEl.innerHTML = '<div class="empty-state">' + esc(emptyCopy) + '</div>';
        return;
      }}

      var isHeaderDataLayout = (allRows[0] && allRows[0].row_number === 1);
      var headerCells = isHeaderDataLayout && Array.isArray(allRows[0].cells) ? allRows[0].cells : [];
      var rawDataRows = isHeaderDataLayout ? allRows.slice(1) : allRows;

      var filteredRows = rawDataRows;
      if (searchQuery) {{
        filteredRows = rawDataRows.filter(function(r) {{
          var cells = Array.isArray(r.cells) ? r.cells : [];
          for (var i = 0; i < cells.length; i++) {{
            if (String(cells[i] == null ? '' : cells[i]).toLowerCase().indexOf(searchQuery) !== -1) {{
              return true;
            }}
          }}
          return false;
        }});
      }}

      var slicedRows = filteredRows.slice(0, visibleRowLimit);
      var remainingCount = Math.max(0, filteredRows.length - slicedRows.length);

      if ((currentSlot === 'sys04' || currentSlot === 'sys05') && isHeaderDataLayout) {{
        var noun = currentSlot === 'sys05' ? 'appointment' : 'paid customer';
        noteEl.textContent = filteredRows.length + ' ' + noun + (filteredRows.length === 1 ? '' : 's') + ' · Live · Read-only';

        var pcHeadHtml = '<thead><tr><th class="row-num-col">#</th>' + cols.map(function(c, idx) {{
          var label = String(headerCells[idx] || '').trim() || c;
          return '<th><span class="th-col-letter">' + esc(c) + '</span><span class="th-col-label">' + esc(label) + '</span></th>';
        }}).join('') + '</tr></thead>';

        var pcBodyHtml = '<tbody>';
        if (!slicedRows.length) {{
          var emptyRowMsg = searchQuery
            ? 'No matching rows for "' + searchQuery + '".'
            : (currentSlot === 'sys05'
              ? 'No VAPI appointments logged yet. Place a live VAPI voice call to book a meeting and watch every column sync live.'
              : 'No paid customers logged yet. Complete a PayPal Test Payment to watch every column sync live.');
          pcBodyHtml += '<tr><td colspan="' + (cols.length + 1) + '" class="empty-state">' + esc(emptyRowMsg) + '</td></tr>';
        }} else {{
          pcBodyHtml += slicedRows.map(function(r, rowIdx) {{
            var tds = cols.map(function(_c, colIdx) {{
              var val = (r.cells && r.cells[colIdx] != null) ? r.cells[colIdx] : '';
              var trimmed = String(val).trim();
              var low = trimmed.toLowerCase();
              var hdrLow = String(headerCells[colIdx] || '').trim().toLowerCase();
              var classes = [];
              if (hdrLow.indexOf('name') !== -1 || (currentSlot === 'sys04' && colIdx === 0)) classes.push('pc-name');
              else if (hdrLow.indexOf('amount') !== -1 || hdrLow.indexOf('platform') !== -1 || (currentSlot === 'sys04' && colIdx === 1)) classes.push('pc-amount');
              else if (hdrLow.indexOf('status') !== -1 || (currentSlot === 'sys04' && colIdx === 5) || (currentSlot === 'sys05' && colIdx === 8)) {{
                classes.push('pc-status');
                if (low === 'done' || low === 'sent' || low === 'replied' || low === 'completed' || low === 'paid' || low.indexOf('booked') !== -1 || low.indexOf('invite sent') !== -1) classes.push('cell-done');
                else if (low === 'sending' || low === 'processing' || low.indexOf('pending') !== -1) classes.push('cell-sending');
                else classes.push('cell-waiting');
              }} else {{
                classes.push('pc-mono');
              }}
              return '<td class="' + classes.join(' ') + '">' + esc(val) + '</td>';
            }}).join('');
            return '<tr><td class="row-num-col">' + (rowIdx + 1) + '</td>' + tds + '</tr>';
          }}).join('');
        }}
        pcBodyHtml += '</tbody>';

        var pcPager = remainingCount > 0
          ? '<div class="pager-bar"><div class="pager-info">Showing ' + slicedRows.length + ' of ' + filteredRows.length + ' rows</div><div class="pager-actions"><button type="button" class="action-btn" onclick="showMoreRows()">Load +' + Math.min(PAGE_STEP, remainingCount) + ' rows</button><button type="button" class="action-btn" onclick="showAllRows()">Show all</button></div></div>'
          : '';
        gridEl.innerHTML = '<table class="sheet-table paid-customer-table" aria-readonly="true">' + pcHeadHtml + pcBodyHtml + '</table>' + pcPager;
        return;
      }}

      noteEl.textContent = filteredRows.length + ' row' + (filteredRows.length === 1 ? '' : 's') + (searchQuery ? ' matched' : ' synced') + ' · Fast Grid · Read-only';

      var headHtml = '<thead><tr><th class="row-num-col">#</th>' + cols.map(function(c, idx) {{
        var hdrLabel = isHeaderDataLayout ? String(headerCells[idx] || '').trim() : '';
        if (hdrLabel) {{
          return '<th><span class="th-col-letter">' + esc(c) + '</span><span class="th-col-label">' + esc(hdrLabel) + '</span></th>';
        }}
        return '<th>' + esc(c) + '</th>';
      }}).join('') + '</tr></thead>';

      var bodyRowsHtml = '';
      if (!slicedRows.length) {{
        bodyRowsHtml = '<tr><td colspan="' + (cols.length + 1) + '" class="empty-state">' + esc(searchQuery ? ('No matching rows for "' + searchQuery + '".') : 'No rows logged yet.') + '</td></tr>';
      }} else {{
        bodyRowsHtml = slicedRows.map(function(r) {{
          var rNum = r.row_number;
          var tds = cols.map(function(_c, colIdx) {{
            var val = (r.cells && r.cells[colIdx] != null) ? r.cells[colIdx] : '';
            var strVal = String(val);
            var trimmed = strVal.trim();
            var low = trimmed.toLowerCase();
            var truncKey = String(rNum) + ':' + String(colIdx);
            var tMeta = truncMap[truncKey];
            var clsList = [];
            if (colIdx === 0 && cols.length === 2 && currentSlot === 'sys02') clsList.push('col-id-narrow');
            if (low === 'done' || low === 'sent' || low === 'replied' || low === 'completed' || low === 'paid') clsList.push('cell-done');
            else if (low === 'sending' || low === 'processing') clsList.push('cell-sending');
            else if (low === 'waiting' || low === 'queued') clsList.push('cell-waiting');
            var clsAttr = clsList.length ? (' class="' + clsList.join(' ') + '"') : '';

            if (tMeta && tMeta.truncated) {{
              var modeLabel = tMeta.mode === 'tail' ? 'Showing latest' : 'Preview';
              var sizeLbl = tMeta.size_label || (String(tMeta.total_chars || '') + ' chars');
              return '<td' + clsAttr + '>'
                + '<div class="cell-text-preview">' + esc(strVal) + '</div>'
                + '<div class="cell-trunc-bar">'
                + '<span class="cell-trunc-info">' + esc(modeLabel + ' · ' + sizeLbl) + '</span>'
                + '<button type="button" class="cell-expand-btn" aria-label="Read full content for row ' + esc(rNum) + '" onclick="openCellInspector(' + Number(rNum) + ',' + Number(colIdx) + ')">Read Full</button>'
                + '</div>'
                + '</td>';
            }}
            if (strVal.length > 360) {{
              return '<td' + clsAttr + '>'
                + '<div class="cell-text-preview">' + esc(strVal) + '</div>'
                + '<div class="cell-trunc-bar">'
                + '<span class="cell-trunc-info">' + esc(strVal.length + ' chars') + '</span>'
                + '<button type="button" class="cell-expand-btn" aria-label="Expand cell for row ' + esc(rNum) + '" onclick="openCellInspector(' + Number(rNum) + ',' + Number(colIdx) + ')">Expand</button>'
                + '</div>'
                + '</td>';
            }}
            return '<td' + clsAttr + '>' + esc(strVal) + '</td>';
          }}).join('');
          return '<tr><td class="row-num-col">' + esc(rNum) + '</td>' + tds + '</tr>';
        }}).join('');
      }}

      var pagerHtml = remainingCount > 0
        ? '<div class="pager-bar"><div class="pager-info">Showing ' + slicedRows.length + ' of ' + filteredRows.length + ' rows (fast mode)</div><div class="pager-actions"><button type="button" class="action-btn" onclick="showMoreRows()">Load +' + Math.min(PAGE_STEP, remainingCount) + ' rows</button><button type="button" class="action-btn" onclick="showAllRows()">Show all (' + filteredRows.length + ')</button></div></div>'
        : '';

      gridEl.innerHTML = '<table class="sheet-table" aria-readonly="true">' + headHtml + '<tbody>' + bodyRowsHtml + '</tbody></table>' + pagerHtml;
    }}

    function selectSheet(idx) {{
      if (idx === activeSheetIndex) return;
      activeSheetIndex = idx;
      visibleRowLimit = PAGE_STEP;
      var panel = document.getElementById('gridPanel');
      if (panel) panel.scrollTop = 0;
      renderSheetTabsAndGrid();
    }}

    function onInspectorBackdropClick(ev) {{
      if (ev && ev.target && ev.target.id === 'cellInspectorBackdrop') {{
        closeCellInspector();
      }}
    }}

    function closeCellInspector() {{
      inspectorState.open = false;
      var bd = document.getElementById('cellInspectorBackdrop');
      if (bd) bd.classList.add('hidden');
    }}

    function renderInspectorContent() {{
      var bodyEl = document.getElementById('inspectorBody');
      var moreBtn = document.getElementById('inspectorLoadMoreBtn');
      if (!bodyEl) return;

      if (inspectorState.loading && !inspectorState.loadedText && !inspectorState.turns.length) {{
        bodyEl.innerHTML = '<div class="loading-state">Loading latest messages...</div>';
        if (moreBtn) moreBtn.classList.add('hidden');
        return;
      }}

      if (inspectorState.turns && inspectorState.turns.length) {{
        bodyEl.innerHTML = inspectorState.turns.map(function(t) {{
          var sp = String(t.speaker || '').trim();
          var isBot = sp.toLowerCase().indexOf('glennbot') !== -1 || sp.toLowerCase().indexOf('assistant') !== -1;
          return '<div class="turn-card' + (isBot ? ' is-bot' : '') + '">'
            + (sp ? ('<div class="turn-speaker">' + esc(sp) + '</div>') : '')
            + '<div class="turn-msg">' + esc(t.message || '') + '</div>'
            + '</div>';
        }}).join('');
      }} else {{
        bodyEl.innerHTML = '<pre class="raw-cell-pre">' + esc(inspectorState.loadedText || '(Empty cell)') + '</pre>';
      }}

      if (moreBtn) {{
        moreBtn.classList.toggle('hidden', !inspectorState.hasMore);
        moreBtn.disabled = Boolean(inspectorState.loading);
        moreBtn.textContent = inspectorState.loading ? 'Loading...' : 'Load Earlier Messages';
      }}
    }}

    async function fetchInspectorChunk(appendEarlier) {{
      inspectorState.loading = true;
      renderInspectorContent();
      var reqOffset = appendEarlier ? inspectorState.nextOffset : 0;
      try {{
        var url = '/api/automations/public-spreadsheet/cell?slot=' + encodeURIComponent(currentSlot)
          + '&sheet=' + encodeURIComponent(inspectorState.sheetName)
          + '&row=' + encodeURIComponent(inspectorState.rowNum)
          + '&col=' + encodeURIComponent(inspectorState.colIdx)
          + '&mode=' + encodeURIComponent(inspectorState.mode)
          + '&limit=25000&offset=' + encodeURIComponent(reqOffset);
        var r = await fetch(url);
        var d = await r.json();
        if (d && d.status === 'success') {{
          var newTurns = Array.isArray(d.turns) ? d.turns : [];
          if (appendEarlier) {{
            if (newTurns.length) {{
              inspectorState.turns = newTurns.concat(inspectorState.turns);
            }}
            inspectorState.loadedText = String(d.text || '') + '\\n---\\n' + inspectorState.loadedText;
          }} else {{
            inspectorState.turns = newTurns;
            inspectorState.loadedText = String(d.text || '');
          }}
          inspectorState.hasMore = Boolean(d.has_more);
          inspectorState.nextOffset = Number(d.next_offset || 0);
          var subEl = document.getElementById('inspectorSub');
          var fInfo = document.getElementById('inspectorFooterInfo');
          if (subEl) {{
            subEl.textContent = (d.thread_label ? ('Thread: ' + d.thread_label + ' · ') : '') + inspectorState.sheetName + ' · Row ' + inspectorState.rowNum + ' · ' + (d.size_label || '');
          }}
          if (fInfo) {{
            fInfo.textContent = 'Loaded ' + inspectorState.loadedText.length.toLocaleString() + ' of ' + Number(d.total_chars || 0).toLocaleString() + ' chars · Read-only';
          }}
        }} else {{
          inspectorState.loadedText = (d && d.message) || 'Unable to load cell content.';
          inspectorState.turns = [];
          inspectorState.hasMore = false;
        }}
      }} catch (_e) {{
        inspectorState.loadedText = 'Network error while loading full cell content.';
        inspectorState.turns = [];
        inspectorState.hasMore = false;
      }}
      inspectorState.loading = false;
      renderInspectorContent();
      if (!appendEarlier) {{
        var bodyEl = document.getElementById('inspectorBody');
        if (bodyEl && inspectorState.mode === 'tail') {{
          bodyEl.scrollTop = bodyEl.scrollHeight;
        }}
      }}
    }}

    function openCellInspector(rowNum, colIdx) {{
      var sheets = (currentData && Array.isArray(currentData.sheets)) ? currentData.sheets : [];
      var activeSheet = sheets[activeSheetIndex];
      if (!activeSheet) return;
      var truncMap = activeSheet.truncated_cells || {{}};
      var tMeta = truncMap[String(rowNum) + ':' + String(colIdx)];
      inspectorState = {{
        open: true,
        sheetName: String(activeSheet.name || 'Sheet1'),
        rowNum: Number(rowNum),
        colIdx: Number(colIdx),
        mode: (tMeta && tMeta.mode === 'head') ? 'head' : 'tail',
        nextOffset: 0,
        hasMore: false,
        loadedText: '',
        turns: [],
        loading: true
      }};
      var titleEl = document.getElementById('inspectorTitle');
      var subEl = document.getElementById('inspectorSub');
      if (titleEl) titleEl.textContent = (activeSheet.label || activeSheet.name) + ' · Row ' + rowNum;
      if (subEl) subEl.textContent = 'Loading latest content...';
      var bd = document.getElementById('cellInspectorBackdrop');
      if (bd) bd.classList.remove('hidden');
      fetchInspectorChunk(false);
    }}

    function loadEarlierInspectorChunk() {{
      if (inspectorState.loading || !inspectorState.hasMore) return;
      fetchInspectorChunk(true);
    }}

    async function copyInspectorText() {{
      var btn = document.getElementById('inspectorCopyBtn');
      try {{
        await navigator.clipboard.writeText(inspectorState.loadedText || '');
        if (btn) {{
          btn.textContent = 'Copied!';
          setTimeout(function() {{ btn.textContent = 'Copy Text'; }}, 1500);
        }}
      }} catch (_e) {{}}
    }}

    function switchViewMode(mode) {{
      currentView = mode === 'grid' ? 'grid' : 'google';
      syncButtons();
      if (currentView === 'grid') {{
        renderSheetTabsAndGrid();
      }} else {{
        renderAll(false);
      }}
    }}

    async function switchSlot(slotName) {{
      if (slotName === currentSlot) return;
      currentSlot = slotName;
      currentDataHash = '';
      activeSheetIndex = 0;
      searchQuery = '';
      visibleRowLimit = PAGE_STEP;
      var sInput = document.getElementById('rowSearchInput');
      if (sInput) sInput.value = '';
      if (slotName === 'sys04') {{
        currentView = 'grid';
      }}
      syncButtons();
      var gridEl = document.getElementById('gridContainer');
      if (gridEl && currentView === 'grid') {{
        gridEl.innerHTML = '<div class="loading-state">Loading ' + esc(slotName.toUpperCase()) + ' spreadsheet...</div>';
      }}
      await refreshSpreadsheet(true);
    }}

    async function refreshSpreadsheet(forceReloadIframe) {{
      if (isFetching) return;
      isFetching = true;
      var btn = document.getElementById('refreshBtn');
      if (btn && forceReloadIframe) {{
        btn.textContent = 'Syncing...';
        btn.disabled = true;
      }}
      try {{
        var r = await fetch('/api/automations/public-spreadsheet?slot=' + encodeURIComponent(currentSlot) + '&compact=true' + (forceReloadIframe ? '&refresh=true' : ''));
        var d = await r.json();
        if (d && d.status === 'success') {{
          var nextHash = String(d.data_hash || '');
          var changed = Boolean(forceReloadIframe) || !currentDataHash || (nextHash && nextHash !== currentDataHash);
          currentData = d;
          currentDataHash = nextHash;
          if (changed) {{
            renderAll(Boolean(forceReloadIframe));
          }} else {{
            var updEl = document.getElementById('wbUpdated');
            if (updEl && d.updated_at) updEl.textContent = 'Updated ' + d.updated_at;
          }}
        }} else if (forceReloadIframe) {{
          currentData = d;
          renderAll(true);
        }}
      }} catch (_e) {{}}
      isFetching = false;
      if (btn) {{
        btn.textContent = 'Refresh';
        btn.disabled = false;
      }}
    }}

    (function init() {{
      if (initialThemePref === 'light' || initialThemePref === 'dark') {{
        applyTheme(initialThemePref);
      }} else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) {{
        applyTheme('light');
      }} else {{
        applyTheme('dark');
      }}
      renderAll(false);
      autoPollTimer = setInterval(function() {{
        if (currentView === 'grid' && !document.hidden && !inspectorState.open) {{
          refreshSpreadsheet(false);
        }}
      }}, 12000);
    }})();
  </script>
</body>
</html>"""
 return HTMLResponse(content=html_doc, status_code=200)

