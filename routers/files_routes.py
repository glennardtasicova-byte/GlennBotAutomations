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
from core.config import *
from core.config import (
_invalidate_fast_db_cache,
_normalize_origin_url,
_is_localhost_origin,
_detect_cloud_hosting_url_from_env,
_detect_local_ngrok_tunnel_url,
_extract_origin_from_request,
_RUNTIME_URL_STATE,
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
# --- "FILES" MODAL: GOOGLE DRIVE FILE VAULT WITH PYTHON-GENERATED FILE IDs ---
# ==============================================================================
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from fastapi.responses import Response
MANILA_TZ = pytz.timezone("Asia/Manila")
manila_tz = MANILA_TZ
CLOUDINARY_FILES_VAULT_PUBLIC_ID = "glennbot_config/files_vault_v1.json"
LOCAL_FILES_VAULT_CACHE_PATH = os.path.join(BASE_DIR, "files_vault_cache.json")
FILES_VAULT_LOCK = threading.Lock()
FILES_VAULT_STORE: Dict[str, Any] = {
"loaded": False,
"updated_at": "",
"files": []  # Strictly files uploaded from the "Files" modal with Python-generated file_id
}
def _format_file_size_human(size_bytes: int) -> str:
 b = max(0, int(size_bytes or 0))
 if b < 1024:
  return f"{b} B"
 if b < 1024 * 1024:
  return f"{b / 1024:.1f} KB"
 if b < 1024 * 1024 * 1024:
  return f"{b / (1024 * 1024):.2f} MB"
 return f"{b / (1024 * 1024 * 1024):.2f} GB"
def _generate_python_automation_file_id(existing_ids: Optional[set] = None) -> str:
 """
    Python-generated unique File ID for automation purposes (e.g. file_9f8a7b6c5d4e).
    """
 seen = existing_ids or set()
 for _ in range(20):
  candidate = f"file_{uuid.uuid4().hex[:12]}"
  if candidate not in seen:
   return candidate
 return f"file_{int(time.time())}_{uuid.uuid4().hex[:8]}"
def _load_files_vault_store(force_cloud: bool = False) -> Dict[str, Any]:
 with FILES_VAULT_LOCK:
  if FILES_VAULT_STORE.get("loaded") and not force_cloud:
   return FILES_VAULT_STORE
  loaded_files: List[Dict[str, Any]] = []
  loaded_from_db = False
  loaded_from_cloud = False
  # 1. Try loading from PostgreSQL (`glennbot_kv_state`) first
  db_data = db_load_kv_state("files_vault_v1")
  if isinstance(db_data, dict) and isinstance(db_data.get("files"), list):
   loaded_files = db_data["files"]
   loaded_from_db = True
  # 2. Fallback / auto-backfill from Cloudinary JSON store
  if not loaded_from_db and CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
   try:
    res = cloudinary.api.resource(
    CLOUDINARY_FILES_VAULT_PUBLIC_ID,
    resource_type="raw"
    )
    sec_url = (res or {}).get("secure_url")
    if sec_url:
     sep = "&" if "?" in sec_url else "?"
     r = HTTP_SESSION.get(f"{sec_url}{sep}_ts={int(time.time())}", timeout=15)
     if r.status_code == 200:
      data = r.json() or {}
      if isinstance(data.get("files"), list):
       loaded_files = data["files"]
       loaded_from_cloud = True
       db_save_kv_state("files_vault_v1", data)
   except Exception:
    pass
  # 3. Fallback to local disk cache if neither DB nor Cloudinary has the index yet
  if not loaded_from_db and not loaded_from_cloud and os.path.exists(LOCAL_FILES_VAULT_CACHE_PATH):
   try:
    with open(LOCAL_FILES_VAULT_CACHE_PATH, "r", encoding="utf-8") as f:
     data = json.load(f) or {}
     if isinstance(data.get("files"), list):
      loaded_files = data["files"]
      if loaded_files:
       db_save_kv_state("files_vault_v1", data)
   except Exception:
    pass
  FILES_VAULT_STORE["files"] = loaded_files
  FILES_VAULT_STORE["loaded"] = True
  FILES_VAULT_STORE["updated_at"] = datetime.now(manila_tz).strftime("%Y-%m-%d %I:%M:%S %p")
  return FILES_VAULT_STORE
def _save_files_vault_store() -> bool:
 with FILES_VAULT_LOCK:
  payload = {
  "version": 1,
  "updated_at": datetime.now(manila_tz).strftime("%Y-%m-%d %I:%M:%S %p"),
  "files": FILES_VAULT_STORE.get("files") or []
  }
  raw_bytes = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
  try:
   with open(LOCAL_FILES_VAULT_CACHE_PATH, "w", encoding="utf-8") as f:
    f.write(raw_bytes.decode("utf-8"))
  except Exception:
   pass
 db_save_kv_state("files_vault_v1", payload)
 if CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
  def _bg_upload_vault_cloud():
   try:
    cloudinary.uploader.upload(
    io.BytesIO(raw_bytes),
    resource_type="raw",
    public_id=CLOUDINARY_FILES_VAULT_PUBLIC_ID,
    overwrite=True,
    invalidate=True
    )
   except Exception as e:
    print(f"[⚠️ FILES VAULT CLOUDINARY SAVE WARNING]: {e}")
  threading.Thread(target=_bg_upload_vault_cloud, daemon=True).start()
  return True
 return True
def _refresh_vault_file_entry_urls(entry: Dict[str, Any]) -> Dict[str, Any]:
 out = dict(entry)
 fid = str(out.get("file_id") or "").strip()
 clean_fname = re.sub(r"^file_[a-fA-F0-9]{8,16}_+", "", str(out.get("filename") or out.get("gdrive_file_name") or "").strip())
 if clean_fname:
  out["filename"] = clean_fname
  out["gdrive_file_name"] = clean_fname
 gdrive_fid = str(out.get("gdrive_file_id") or "").strip()
 if "/" in gdrive_fid:
  gdrive_fid = ""
 dl_url = str(out.get("download_url") or "").strip()
 # Never expose or rely on a 7-day expiring Zernio URL in the Files Vault;
 # all Files Vault & Create Post previews use permanent Google Drive streaming!
 out["zernio_media_url"] = ""
 out["zernio_media_ts"] = 0.0
 stream_route = f"/api/files/{urllib.parse.quote(fid, safe='')}/stream" if fid else ""
 if gdrive_fid:
  out["gdrive_file_id"] = gdrive_fid
  out["web_view_link"] = out.get("web_view_link") or f"https://drive.google.com/file/d/{gdrive_fid}/view"
  out["gdrive_stream_url"] = f"/api/gdrive-media/{urllib.parse.quote(gdrive_fid, safe='')}"
  out["preview_url"] = stream_route or out["gdrive_stream_url"]
  out["download_url"] = stream_route or out["gdrive_stream_url"]
 elif dl_url and "media.zernio.com" not in dl_url:
  out["preview_url"] = dl_url
  out["download_url"] = dl_url
 else:
  out["preview_url"] = stream_route or dl_url
  out["download_url"] = stream_route or dl_url
 out["storage_provider"] = "google_drive"
 owner_scope = _record_owner_scope(out)
 out["owner_scope"] = owner_scope
 out["folder_name"] = owner_scope if owner_scope else "Root"
 out["bucket_name"] = _get_folder_label_for_scope(owner_scope)
 return out
# ==============================================================================
# --- GOOGLE DRIVE OAUTH 2.0 ENDPOINTS & LIVE MEDIA STREAM PROXY ---
# ==============================================================================
def _exchange_gdrive_oauth_code_and_persist(raw_code_or_url: str, redirect_uri: str = "http://localhost") -> Dict[str, Any]:
 val = (raw_code_or_url or "").strip()
 if not val:
  raise ValueError("Authorization code or callback URL is empty.")
 actual_code = val
 eff_redirect_uri = (redirect_uri or "http://localhost").strip()
 if val.startswith("http://") or val.startswith("https://") or "code=" in val:
  parsed = urllib.parse.urlparse(val if "://" in val else f"http://localhost/?{val.lstrip('?')}")
  qs = urllib.parse.parse_qs(parsed.query)
  if qs.get("code"):
   actual_code = str(qs["code"][0]).strip()
  if parsed.scheme and parsed.netloc:
   eff_redirect_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
   if eff_redirect_uri == "http://localhost":
    eff_redirect_uri = "http://localhost"
 resp = HTTP_SESSION.post(
 "https://oauth2.googleapis.com/token",
 data={
 "code": actual_code,
 "client_id": GOOGLE_DRIVE_CLIENT_ID,
 "client_secret": GOOGLE_DRIVE_CLIENT_SECRET,
 "redirect_uri": eff_redirect_uri,
 "grant_type": "authorization_code"
 },
 timeout=25
 )
 if resp.status_code != 200 and eff_redirect_uri != "http://localhost":
  resp = HTTP_SESSION.post(
  "https://oauth2.googleapis.com/token",
  data={
  "code": actual_code,
  "client_id": GOOGLE_DRIVE_CLIENT_ID,
  "client_secret": GOOGLE_DRIVE_CLIENT_SECRET,
  "redirect_uri": "http://localhost",
  "grant_type": "authorization_code"
  },
  timeout=25
  )
 if resp.status_code != 200:
  raise RuntimeError(f"Google OAuth token exchange failed ({resp.status_code}): {resp.text[:300]}")
 tok_data = resp.json() or {}
 acc_tok = str(tok_data.get("access_token") or "").strip()
 ref_tok = str(tok_data.get("refresh_token") or "").strip()
 expires_in = int(tok_data.get("expires_in") or 3500)
 if acc_tok:
  with GDRIVE_AUTH_LOCK:
   GDRIVE_AUTH_CACHE["access_token"] = acc_tok
   GDRIVE_AUTH_CACHE["expires_at"] = time.time() + expires_in
 user_email = ""
 if acc_tok:
  try:
   ab_resp = HTTP_SESSION.get(
   "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName),storageQuota",
   headers={"Authorization": f"Bearer {acc_tok}"},
   timeout=15
   )
   if ab_resp.status_code == 200:
    u_info = (ab_resp.json() or {}).get("user") or {}
    user_email = str(u_info.get("emailAddress") or u_info.get("displayName") or "").strip()
  except Exception:
   pass
 if ref_tok:
  _save_gdrive_auth_store(refresh_token=ref_tok, connected_email=user_email)
 elif user_email:
  _save_gdrive_auth_store(connected_email=user_email)
 folder_id = ""
 try:
  folder_id = gdrive_ensure_vault_folder()
 except Exception:
  pass
 return {
 "status": "success",
 "authorized": is_gdrive_authorized(),
 "connected_email": user_email,
 "folder_name": GOOGLE_DRIVE_FOLDER_NAME,
 "folder_id": folder_id
 }
@router.get("/api/gdrive/status")
def api_gdrive_status():
 state = _load_gdrive_auth_store(force_cloud=False)
 return {
 "status": "success",
 "configured": is_gdrive_media_configured(),
 "authorized": bool(state.get("refresh_token")),
 "client_id": GOOGLE_DRIVE_CLIENT_ID,
 "project_id": GOOGLE_DRIVE_PROJECT_ID,
 "folder_name": GOOGLE_DRIVE_FOLDER_NAME,
 "folder_id": state.get("folder_id") or "",
 "connected_email": state.get("connected_email") or ""
 }
@router.get("/api/gdrive/auth-url")
def api_gdrive_auth_url(request: Request):
 host_hdr = str(request.headers.get("host") or "").strip().lower()
 if host_hdr.startswith("localhost") or host_hdr.startswith("127.0.0.1"):
  port_part = f":{host_hdr.split(':', 1)[1]}" if ":" in host_hdr else ""
  redirect_uri = f"http://localhost{port_part}/api/gdrive/oauth/callback"
  is_local = True
 else:
  redirect_uri = "http://localhost"
  is_local = False
 params = {
 "client_id": GOOGLE_DRIVE_CLIENT_ID,
 "redirect_uri": redirect_uri,
 "response_type": "code",
 "scope": "https://www.googleapis.com/auth/drive",
 "access_type": "offline",
 "prompt": "consent"
 }
 auth_url = f"https://accounts.google.com/o/oauth2/auth?{urllib.parse.urlencode(params)}"
 return {
 "status": "success",
 "auth_url": auth_url,
 "redirect_uri": redirect_uri,
 "is_local_callback": is_local
 }
@router.get("/api/gdrive/oauth/callback")
def api_gdrive_oauth_callback(request: Request, code: str = "", error: str = ""):
 if error:
  return HTMLResponse(f"<html><body style='background:#020617;color:#f43f5e;font-family:sans-serif;padding:40px;text-align:center;'><h2>Google Drive Authorization Error</h2><p>{error}</p></body></html>")
 host_hdr = str(request.headers.get("host") or "localhost").strip()
 port_part = f":{host_hdr.split(':', 1)[1]}" if ":" in host_hdr else ""
 redirect_uri = f"http://localhost{port_part}/api/gdrive/oauth/callback"
 try:
  res = _exchange_gdrive_oauth_code_and_persist(code, redirect_uri=redirect_uri)
  email_txt = res.get("connected_email") or "Google Account"
  return HTMLResponse(
  f"""<html><body style="background:#020617;color:#10b981;font-family:sans-serif;padding:40px;text-align:center;">
            <h2>✅ Google Drive Connected! ({email_txt})</h2>
            <p style="color:#94a3b8;">Folder: <b>{GOOGLE_DRIVE_FOLDER_NAME}</b> — Refresh Token saved to .env &amp; Cloud Config.</p>
            <script>
                if (window.opener) {{
                    window.opener.postMessage({{ type: 'GDRIVE_AUTH_SUCCESS', email: '{email_txt}' }}, '*');
                    setTimeout(() => window.close(), 1200);
                }}
            </script>
            </body></html>"""
  )
 except Exception as e:
  return HTMLResponse(f"<html><body style='background:#020617;color:#f43f5e;font-family:sans-serif;padding:40px;text-align:center;'><h2>Google Drive Exchange Failed</h2><p>{e}</p></body></html>")
@router.post("/api/gdrive/exchange-code")
def api_gdrive_exchange_code(
code_or_url: str = Form(""),
refresh_token_direct: str = Form("")
):
 try:
  if refresh_token_direct and refresh_token_direct.strip():
   _save_gdrive_auth_store(refresh_token=refresh_token_direct.strip())
   fid = ""
   try:
    fid = gdrive_ensure_vault_folder()
   except Exception:
    pass
   return {
   "status": "success",
   "authorized": is_gdrive_authorized(),
   "folder_name": GOOGLE_DRIVE_FOLDER_NAME,
   "folder_id": fid,
   "message": "Google Drive Refresh Token saved!"
   }
  res = _exchange_gdrive_oauth_code_and_persist(code_or_url, redirect_uri="http://localhost")
  return res
 except Exception as e:
  return JSONResponse({"status": "error", "message": str(e)}, status_code=400)
@router.get("/api/gdrive-media/{gdrive_file_id:path}")
def api_stream_gdrive_media(gdrive_file_id: str, request: Request):
 """
    Live HTTP Range-Capable Media Streamer for Google Drive files so <video controls>
    and <img> previews in Create Post and the Files modal play and seek smoothly!
    """
 clean_id = (gdrive_file_id or "").strip().strip("/")
 if not clean_id:
  return JSONResponse({"status": "error", "message": "Missing Google Drive file ID."}, status_code=400)
 store = _load_files_vault_store(force_cloud=False)
 vault_match = next(
 (
 f for f in (store.get("files") or [])
 if str(f.get("gdrive_file_id") or "") == clean_id
 or str(f.get("file_id") or "") == clean_id
 ),
 None
 )
 if vault_match:
  target_scope = _record_owner_scope(vault_match)
  req_scope, is_admin = _resolve_drive_owner_scope(request)
  if req_scope == "__unauthenticated__":
   has_v1_key = False
   try:
    has_v1_key = bool(_verify_internal_api_key(request))
   except Exception:
    has_v1_key = False
   if not has_v1_key:
    ct_low = str(vault_match.get("content_type") or "").lower()
    is_public_media = ct_low.startswith(("image/", "video/", "audio/"))
    if target_scope or not is_public_media:
     return JSONResponse({"status": "error", "message": "Authentication required to access this file."}, status_code=401)
  elif not is_admin and target_scope != req_scope:
   return JSONResponse({"status": "error", "message": "Access denied: This file belongs to another user folder."}, status_code=403)
  if vault_match.get("gdrive_file_id"):
   cand_id = str(vault_match.get("gdrive_file_id") or "").strip()
   if cand_id and "/" not in cand_id:
    clean_id = cand_id
 if not is_gdrive_authorized():
  return RedirectResponse(f"https://drive.google.com/uc?export=download&id={urllib.parse.quote(clean_id, safe='')}")
 try:
  acc_tok = gdrive_get_access_token(force_refresh=False)
  req_headers = {"Authorization": f"Bearer {acc_tok}"}
  range_hdr = request.headers.get("range") or request.headers.get("Range")
  if range_hdr:
   req_headers["Range"] = range_hdr
  g_url = f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(clean_id, safe='')}?alt=media"
  upstream = requests.get(g_url, headers=req_headers, stream=True, timeout=60)
  if upstream.status_code not in (200, 206):
   upstream.close()
   return RedirectResponse(f"https://drive.google.com/uc?export=download&id={urllib.parse.quote(clean_id, safe='')}")
  resp_headers: Dict[str, str] = {
  "Accept-Ranges": "bytes",
  "Cache-Control": "public, max-age=3600"
  }
  for h_name in ("Content-Length", "Content-Range", "Content-Type"):
   if upstream.headers.get(h_name):
    resp_headers[h_name] = upstream.headers[h_name]
  media_ct = resp_headers.get("Content-Type") or (vault_match.get("content_type") if vault_match else None) or "application/octet-stream"
  def _iter_stream():
   try:
    for chunk in upstream.iter_content(chunk_size=256 * 1024):
     if chunk:
      yield chunk
   finally:
    try:
     upstream.close()
    except Exception:
     pass
  return StreamingResponse(
  _iter_stream(),
  status_code=upstream.status_code,
  media_type=media_ct,
  headers=resp_headers
  )
 except Exception as e:
  print(f"[⚠️ GDRIVE MEDIA STREAM WARNING] ({clean_id}): {e}")
  return RedirectResponse(f"https://drive.google.com/uc?export=download&id={urllib.parse.quote(clean_id, safe='')}")
LOCAL_VAULT_FILES_RAW_DIR = os.path.join(
 os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
 "vault_files_storage"
)

def _save_local_vault_file_bytes(file_id: str, file_bytes: bytes) -> str:
 clean_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(file_id or "").strip())
 if not clean_id or not file_bytes:
  return ""
 try:
  os.makedirs(LOCAL_VAULT_FILES_RAW_DIR, exist_ok=True)
  path = os.path.join(LOCAL_VAULT_FILES_RAW_DIR, f"{clean_id}.bin")
  with open(path, "wb") as f:
   f.write(file_bytes)
  return path
 except Exception as e:
  print(f"[⚠️ LOCAL VAULT BYTES SAVE WARNING] ({clean_id}): {e}")
  return ""

def _read_local_vault_file_bytes(file_id: str) -> Optional[bytes]:
 clean_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(file_id or "").strip())
 if not clean_id:
  return None
 path = os.path.join(LOCAL_VAULT_FILES_RAW_DIR, f"{clean_id}.bin")
 if os.path.exists(path):
  try:
   with open(path, "rb") as f:
    return f.read()
  except Exception as e:
   print(f"[⚠️ LOCAL VAULT BYTES READ WARNING] ({clean_id}): {e}")
 return None

def _delete_local_vault_file_bytes(file_id: str) -> None:
 clean_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(file_id or "").strip())
 if not clean_id:
  return
 path = os.path.join(LOCAL_VAULT_FILES_RAW_DIR, f"{clean_id}.bin")
 if os.path.exists(path):
  try:
   os.remove(path)
  except Exception:
   pass

def _record_owner_scope(rec: Optional[Dict[str, Any]]) -> str:
 if not isinstance(rec, dict):
  return ""
 return str(rec.get("owner_scope") or "").strip()

def _get_folder_label_for_scope(owner_scope: str = "") -> str:
 clean_s = str(owner_scope or "").strip()
 return f"{GOOGLE_DRIVE_FOLDER_NAME}/{clean_s}" if clean_s else GOOGLE_DRIVE_FOLDER_NAME

def _ensure_drive_folder_for_scope(owner_scope: str = "") -> str:
 clean_s = str(owner_scope or "").strip()
 if clean_s == "__unauthenticated__":
  return ""
 if not clean_s:
  return gdrive_ensure_vault_folder()
 return gdrive_ensure_user_subfolder(clean_s)

def _resolve_drive_owner_scope(request: Optional[Request]) -> Tuple[str, bool]:
 """
 Resolves (owner_scope, is_admin) for Files & Spreadsheets isolation:
 - Internal calls (request is None) or Admin session -> ("", True) [Root GOOGLE_DRIVE_FOLDER_NAME]
 - DASHBOARD_USER ('client') or Registered User ('registered') -> (<sanitized_username>, False)
 - Unauthenticated -> ("__unauthenticated__", False)
 """
 if request is None:
  return "", True
 try:
  from routers.settings_rbac_routes import _get_authenticated_dashboard_session
  sess = _get_authenticated_dashboard_session(request)
 except Exception:
  sess = None
 if not sess:
  return "__unauthenticated__", False
 if bool(sess.get("is_admin")):
  return "", True
 raw_sub = str(sess.get("drive_subfolder") or sess.get("user_id") or "").strip()
 safe_sub = sanitize_user_drive_folder_name(raw_sub)
 if not safe_sub:
  return "__unauthenticated__", False
 return safe_sub, False

@router.get("/api/files/{file_id}/stream")
def api_stream_vault_file_by_id(file_id: str, request: Request):
 clean_id = (file_id or "").strip()
 store = _load_files_vault_store(force_cloud=False)
 target = next((f for f in (store.get("files") or []) if str(f.get("file_id") or "") == clean_id), None)
 if not target:
  return JSONResponse({"status": "error", "message": f"File ID '{clean_id}' not found."}, status_code=404)
 target_scope = _record_owner_scope(target)
 owner_scope, is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  # Allow external API key holders, or public social media assets (image/video/audio) in Admin root only.
  # Strictly block unauthenticated access to spreadsheets/documents or private user folders.
  has_v1_key = False
  try:
   has_v1_key = bool(_verify_internal_api_key(request))
  except Exception:
   has_v1_key = False
  if not has_v1_key:
   ct_low = str(target.get("content_type") or "").lower()
   is_public_media = ct_low.startswith(("image/", "video/", "audio/"))
   if target_scope or not is_public_media:
    return JSONResponse({"status": "error", "message": "Authentication required to access this file."}, status_code=401)
 elif not is_admin and target_scope != owner_scope:
  return JSONResponse({"status": "error", "message": "Access denied: This file belongs to another user folder."}, status_code=403)
 local_bytes = _read_local_vault_file_bytes(clean_id)
 if local_bytes is not None:
  media_ct = str(target.get("content_type") or "application/octet-stream").strip()
  fname = str(target.get("filename") or f"{clean_id}.bin").replace('"', '')
  return Response(
   content=local_bytes,
   media_type=media_ct,
   headers={
    "Content-Disposition": f'inline; filename="{fname}"',
    "Cache-Control": "private, max-age=3600"
   }
  )
 gdrive_fid = str(target.get("gdrive_file_id") or "").strip()
 if gdrive_fid and "/" not in gdrive_fid:
  return api_stream_gdrive_media(gdrive_fid, request)
 dl_url = str(target.get("download_url") or "").strip()
 if dl_url.startswith("http") and "media.zernio.com" not in dl_url:
  return RedirectResponse(dl_url)
 return JSONResponse({"status": "error", "message": "Google Drive stream source unavailable for this file."}, status_code=404)

def _sync_files_vault_with_gdrive(force: bool = False, owner_scope: str = "") -> List[Dict[str, Any]]:
 """
    Two-Way Sync between Google Drive ('GlennBot_Media_Vault' or per-user subfolder '<root>/<username>')
    and Cloudinary ('glennbot_config/files_vault_v1.json'):
    - Strictly preserves entries belonging to OTHER owner_scope values.
    - Stores Python-generated `file_id` mappings in Cloudinary while keeping Google Drive filenames clean.
    """
 clean_scope = str(owner_scope or "").strip()
 if clean_scope == "__unauthenticated__":
  return []
 store = _load_files_vault_store(force_cloud=force)
 all_existing_files: List[Dict[str, Any]] = [e for e in list(store.get("files") or []) if isinstance(e, dict)]
 other_scope_files: List[Dict[str, Any]] = [e for e in all_existing_files if _record_owner_scope(e) != clean_scope]
 existing_files: List[Dict[str, Any]] = [e for e in all_existing_files if _record_owner_scope(e) == clean_scope]
 folder_label = _get_folder_label_for_scope(clean_scope)
 if not is_gdrive_authorized():
  return [_refresh_vault_file_entry_urls(f) for f in existing_files]
 try:
  folder_id = _ensure_drive_folder_for_scope(clean_scope)
  if not folder_id:
   return [_refresh_vault_file_entry_urls(f) for f in existing_files]
  acc_tok = gdrive_get_access_token(force_refresh=False)
  headers = {"Authorization": f"Bearer {acc_tok}"}
  q_str = f"'{folder_id}' in parents and trashed=false and mimeType != 'application/vnd.google-apps.folder'"
  resp = HTTP_SESSION.get(
  "https://www.googleapis.com/drive/v3/files",
  headers=headers,
  params={
  "q": q_str,
  "fields": "files(id,name,size,mimeType,createdTime,modifiedTime,md5Checksum,webViewLink,appProperties)",
  "pageSize": 500,
  "orderBy": "createdTime desc"
  },
  timeout=25
  )
  if resp.status_code != 200:
   return [_refresh_vault_file_entry_urls(f) for f in existing_files]
  drive_items = (resp.json() or {}).get("files") or []
 except Exception as e:
  print(f"[⚠️ FILES VAULT GDRIVE SYNC WARNING]: {e}")
  return [_refresh_vault_file_entry_urls(f) for f in existing_files]
 by_gdrive_id: Dict[str, Dict[str, Any]] = {}
 by_file_id: Dict[str, Dict[str, Any]] = {}
 existing_ids: set = {str(e.get("file_id") or "").strip() for e in all_existing_files if str(e.get("file_id") or "").strip()}
 local_only_entries: List[Dict[str, Any]] = []
 for entry in existing_files:
  fid = str(entry.get("file_id") or "").strip()
  gd_id = str(entry.get("gdrive_file_id") or "").strip()
  if fid:
   existing_ids.add(fid)
   by_file_id[fid] = entry
  if gd_id:
   by_gdrive_id[gd_id] = entry
  elif fid:
   local_only_entries.append(entry)
 synced_files: List[Dict[str, Any]] = []
 vault_changed = False
 active_gdrive_ids: set = set()
 renamed_by_gdrive_id: Dict[str, str] = {}
 for ditem in drive_items:
  if not isinstance(ditem, dict) or not ditem.get("id"):
   continue
  gd_id = str(ditem["id"]).strip()
  active_gdrive_ids.add(gd_id)
  raw_name = str(ditem.get("name") or "uploaded_file").strip()
  clean_name = re.sub(r"^file_[a-fA-F0-9]{8,16}_+", "", raw_name) or raw_name
  mime_type = str(ditem.get("mimeType") or "application/octet-stream").strip()
  size_bytes = int(ditem.get("size") or 0)
  web_link = str(ditem.get("webViewLink") or f"https://drive.google.com/file/d/{gd_id}/view").strip()
  app_props = ditem.get("appProperties") if isinstance(ditem.get("appProperties"), dict) else {}
  prop_fid = str(app_props.get("glennbot_file_id") or "").strip()
  matched = by_gdrive_id.get(gd_id) or (by_file_id.get(prop_fid) if prop_fid else None)
  if matched:
   fid = str(matched.get("file_id") or prop_fid or _generate_python_automation_file_id(existing_ids)).strip()
   existing_ids.add(fid)
   old_fname = str(matched.get("filename") or "").strip()
   if old_fname != clean_name or str(matched.get("gdrive_file_id") or "") != gd_id or int(matched.get("size_bytes") or 0) != size_bytes or str(matched.get("bucket_name") or "") != folder_label:
    vault_changed = True
    if old_fname != clean_name:
     renamed_by_gdrive_id[gd_id] = clean_name
   rec = dict(matched)
   rec.update({
   "file_id": fid,
   "owner_scope": clean_scope,
   "bucket_name": folder_label,
   "filename": clean_name,
   "gdrive_file_name": clean_name,
   "gdrive_file_id": gd_id,
   "content_type": mime_type,
   "size_bytes": size_bytes,
   "size_formatted": _format_file_size_human(size_bytes),
   "web_view_link": web_link,
   "download_url": f"/api/files/{fid}/stream",
   "preview_url": f"/api/files/{fid}/stream"
   })
   synced_files.append(rec)
  else:
   fid = prop_fid if (prop_fid and prop_fid.startswith("file_") and prop_fid not in existing_ids) else _generate_python_automation_file_id(existing_ids)
   existing_ids.add(fid)
   now_manila = datetime.now(manila_tz)
   rec = {
   "file_id": fid,
   "owner_scope": clean_scope,
   "filename": clean_name,
   "content_type": mime_type,
   "size_bytes": size_bytes,
   "size_formatted": _format_file_size_human(size_bytes),
   "storage_provider": "google_drive",
   "bucket_name": folder_label,
   "gdrive_file_id": gd_id,
   "gdrive_file_name": clean_name,
   "web_view_link": web_link,
   "download_url": f"/api/files/{fid}/stream",
   "preview_url": f"/api/files/{fid}/stream",
   "zernio_media_url": "",
   "zernio_media_ts": 0.0,
   "notes": "",
   "uploaded_at": now_manila.strftime("%b %d, %Y %I:%M %p"),
   "uploaded_iso": now_manila.isoformat()
   }
   synced_files.append(rec)
   vault_changed = True
 synced_fids = {str(x.get("file_id") or "") for x in synced_files}
 for l_entry in local_only_entries:
  lfid = str(l_entry.get("file_id") or "")
  if lfid and lfid not in synced_fids:
   synced_files.insert(0, l_entry)
   synced_fids.add(lfid)
 # Reconcile duplicate same-scope spreadsheet filenames (e.g. an orphaned older Conversations.xlsx copy
 # alongside the live active Conversations.xlsx tracked by Spread Sheet Modal) so Files Modal and
 # Spread Sheet Modal ALWAYS point to the exact same Google Drive file!
 try:
  sp_store_canon = _load_spreadsheets_store(force_cloud=False)
  canon_wb_by_name: Dict[str, Dict[str, Any]] = {}
  for wb_c in (sp_store_canon.get("workbooks") or []):
   if not isinstance(wb_c, dict) or _record_owner_scope(wb_c) != clean_scope:
    continue
   wb_title_low = str(wb_c.get("title") or "").strip().lower()
   wb_gd_c = str(wb_c.get("gdrive_file_id") or "").strip()
   if wb_title_low.endswith((".xlsx", ".xls")) and wb_gd_c:
    wb_cells_c = sum(len((s or {}).get("cells") or {}) for s in (wb_c.get("sheets") or []) if isinstance(s, dict))
    prev_c = canon_wb_by_name.get(wb_title_low)
    prev_cells_c = (
    sum(len((s or {}).get("cells") or {}) for s in (prev_c.get("sheets") or []) if isinstance(s, dict))
    if isinstance(prev_c, dict) else -1
    )
    if prev_c is None or wb_cells_c > prev_cells_c:
     canon_wb_by_name[wb_title_low] = wb_c
  drive_mod_by_id: Dict[str, str] = {
  str(d.get("id") or "").strip(): str(d.get("modifiedTime") or "")
  for d in drive_items if isinstance(d, dict) and d.get("id")
  }
  sheet_groups: Dict[str, List[Dict[str, Any]]] = {}
  for sf in synced_files:
   sf_name_low = str(sf.get("filename") or "").strip().lower()
   if sf_name_low.endswith((".xlsx", ".xls")):
    sheet_groups.setdefault(sf_name_low, []).append(sf)
  stale_dup_gd_ids: set = set()
  for sf_name_low, grp in sheet_groups.items():
   c_wb = canon_wb_by_name.get(sf_name_low)
   canon_gd_id = str(c_wb.get("gdrive_file_id") or "").strip() if isinstance(c_wb, dict) else ""
   if len(grp) <= 1:
    if c_wb and len(grp) == 1:
     only_item = grp[0]
     only_gd = str(only_item.get("gdrive_file_id") or "").strip()
     if only_gd == canon_gd_id:
      if c_wb.get("workbook_id") and not only_item.get("workbook_id"):
       only_item["workbook_id"] = str(c_wb.get("workbook_id"))
       vault_changed = True
      if c_wb.get("file_id") and str(only_item.get("file_id") or "") != str(c_wb.get("file_id")):
       only_item["file_id"] = str(c_wb.get("file_id"))
       only_item["download_url"] = f"/api/files/{only_item['file_id']}/stream"
       only_item["preview_url"] = f"/api/files/{only_item['file_id']}/stream"
       vault_changed = True
     elif canon_gd_id and "/" not in canon_gd_id:
      # Files Modal folder had a stale copy with a DIFFERENT gdrive_file_id than the live Spread Sheet Modal workbook!
      # Verify the canonical workbook is alive on Google Drive; if so, repoint Files Modal to it!
      try:
       c_meta_r = HTTP_SESSION.get(
       f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(canon_gd_id, safe='')}",
       headers=headers,
       params={"fields": "id,name,size,mimeType,modifiedTime,webViewLink,trashed"},
       timeout=12
       )
       if c_meta_r.status_code == 200:
        cm = c_meta_r.json() or {}
        if not cm.get("trashed"):
         active_gdrive_ids.add(canon_gd_id)
         c_size = int(cm.get("size") or c_wb.get("size_bytes") or only_item.get("size_bytes") or 0)
         c_link = str(cm.get("webViewLink") or c_wb.get("web_view_link") or f"https://drive.google.com/file/d/{canon_gd_id}/view")
         c_fid = str(c_wb.get("file_id") or only_item.get("file_id") or "").strip()
         only_item.update({
         "file_id": c_fid or only_item.get("file_id"),
         "workbook_id": str(c_wb.get("workbook_id") or ""),
         "gdrive_file_id": canon_gd_id,
         "gdrive_file_name": str(cm.get("name") or c_wb.get("title") or only_item.get("filename")),
         "size_bytes": c_size,
         "size_formatted": _format_file_size_human(c_size),
         "web_view_link": c_link,
         "download_url": f"/api/files/{c_fid or only_item.get('file_id')}/stream",
         "preview_url": f"/api/files/{c_fid or only_item.get('file_id')}/stream"
         })
         vault_changed = True
         if only_gd and only_gd != canon_gd_id:
          # Soft-trash the stale duplicate sitting in the Drive folder so both modals stay 100% identical
          stale_dup_gd_ids.add(only_gd)
      except Exception:
       pass
    continue
   winner = None
   if canon_gd_id:
    winner = next((g for g in grp if str(g.get("gdrive_file_id") or "").strip() == canon_gd_id), None)
   if winner is None:
    grp_sorted = sorted(
    grp,
    key=lambda g: (
    drive_mod_by_id.get(str(g.get("gdrive_file_id") or "").strip(), ""),
    int(g.get("size_bytes") or 0)
    ),
    reverse=True
    )
    winner = grp_sorted[0]
   winner_gd = str(winner.get("gdrive_file_id") or "").strip()
   if isinstance(c_wb, dict) and winner_gd == canon_gd_id:
    if c_wb.get("workbook_id"):
     winner["workbook_id"] = str(c_wb.get("workbook_id"))
    if c_wb.get("file_id") and str(winner.get("file_id") or "") != str(c_wb.get("file_id")):
     winner["file_id"] = str(c_wb.get("file_id"))
     winner["download_url"] = f"/api/files/{winner['file_id']}/stream"
     winner["preview_url"] = f"/api/files/{winner['file_id']}/stream"
   for g in grp:
    g_gd = str(g.get("gdrive_file_id") or "").strip()
    if g is winner or (winner_gd and g_gd == winner_gd):
     continue
    if g_gd:
     stale_dup_gd_ids.add(g_gd)
  if stale_dup_gd_ids:
   synced_files = [
   sf for sf in synced_files
   if str(sf.get("gdrive_file_id") or "").strip() not in stale_dup_gd_ids
   ]
   vault_changed = True
   # Safely soft-trash confirmed orphaned older duplicate .xlsx copies in Google Drive (recoverable in Drive Trash)
   def _soft_trash_stale_dups(dup_ids: List[str], tok: str):
    for did in dup_ids:
     try:
      HTTP_SESSION.patch(
      f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(did, safe='')}",
      headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
      json={"trashed": True},
      timeout=15
      )
      print(f"[🧹 AUTO-DEDUPED STALE SPREADSHEET COPY IN DRIVE TRASH] gdrive_file_id={did}")
     except Exception as tr_err:
      print(f"[⚠️ STALE SPREADSHEET TRASH WARNING] ({did}): {tr_err}")
   threading.Thread(
   target=_soft_trash_stale_dups,
   args=(sorted(stale_dup_gd_ids), acc_tok),
   daemon=True
   ).start()
 except Exception as dedup_err:
  print(f"[⚠️ SPREADSHEET VAULT DEDUP WARNING]: {dedup_err}")
 if len(synced_files) != len(existing_files):
  vault_changed = True
 if vault_changed:
  with FILES_VAULT_LOCK:
   FILES_VAULT_STORE["files"] = synced_files + other_scope_files
  _save_files_vault_store()
  # Sync SPREADSHEETS_STORE ONLY for workbooks within the SAME owner_scope
  try:
   sp_store = _load_spreadsheets_store(force_cloud=False)
   wb_list = list(sp_store.get("workbooks") or [])
   new_wb_list = []
   sp_changed = False
   for wb in wb_list:
    if _record_owner_scope(wb) != clean_scope:
     new_wb_list.append(wb)
     continue
    wb_gd_id = str(wb.get("gdrive_file_id") or "").strip()
    if wb_gd_id and wb_gd_id not in active_gdrive_ids:
     sp_changed = True
     continue
    if wb_gd_id and wb_gd_id in renamed_by_gdrive_id:
     wb["title"] = renamed_by_gdrive_id[wb_gd_id]
     wb["gdrive_file_name"] = renamed_by_gdrive_id[wb_gd_id]
     sp_changed = True
    new_wb_list.append(wb)
   if sp_changed:
    with SPREADSHEETS_LOCK:
     SPREADSHEETS_STORE["workbooks"] = new_wb_list
    _save_spreadsheets_store()
  except Exception:
   pass
 return [_refresh_vault_file_entry_urls(f) for f in synced_files]

def _discover_all_admin_drive_scopes(include_gdrive: bool = True) -> List[str]:
 """
 Discovers all Drive scopes visible to Master Admin: Root ('') plus every known `<username>` subfolder
 from live Google Drive and existing Files Vault / Spreadsheets stores.
 """
 seen_lower: Dict[str, str] = {}
 if include_gdrive and is_gdrive_authorized():
  try:
   for sub in (gdrive_list_subfolders_in_vault() or []):
    sname = sanitize_user_drive_folder_name(sub.get("name") or "")
    if sname and sname.lower() not in seen_lower:
     seen_lower[sname.lower()] = sname
  except Exception:
   pass
 try:
  v_store = _load_files_vault_store(force_cloud=False)
  for f_item in (v_store.get("files") or []):
   if isinstance(f_item, dict):
    sc = sanitize_user_drive_folder_name(_record_owner_scope(f_item))
    if sc and sc.lower() not in seen_lower:
     seen_lower[sc.lower()] = sc
 except Exception:
  pass
 try:
  sp_store = _load_spreadsheets_store(force_cloud=False)
  for wb_item in (sp_store.get("workbooks") or []):
   if isinstance(wb_item, dict):
    sc = sanitize_user_drive_folder_name(_record_owner_scope(wb_item))
    if sc and sc.lower() not in seen_lower:
     seen_lower[sc.lower()] = sc
 except Exception:
  pass
 sorted_subs = sorted(seen_lower.values(), key=lambda x: x.lower())
 return [""] + sorted_subs

def _build_admin_drive_folders_meta(files_list: List[Dict[str, Any]], all_scopes: List[str]) -> List[Dict[str, Any]]:
 counts: Dict[str, int] = {sc: 0 for sc in all_scopes}
 for f_item in files_list:
  sc = _record_owner_scope(f_item)
  counts[sc] = counts.get(sc, 0) + 1
 folders: List[Dict[str, Any]] = []
 for sc in all_scopes:
  folders.append({
  "scope": sc,
  "label": "Root" if not sc else sc,
  "full_label": _get_folder_label_for_scope(sc),
  "count": counts.get(sc, 0)
  })
 return folders

@router.get("/api/files")
def api_list_vault_files(request: Request, force: bool = False, folder: str = "all"):
 """
    Lists files in the 'Files' modal synced with Google Drive.
    - Master Admin sees root 'GOOGLE_DRIVE_FOLDER_NAME' PLUS all user subfolders ('<root>/<username>'),
      with optional `folder` filter ('all', 'root', or '<username>').
    - Client & Registered users see ONLY their own private subfolder '<root>/<username>'.
    """
 owner_scope, is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 gdrive_state = _load_gdrive_auth_store(force_cloud=False)
 if is_admin:
  if force:
   _load_files_vault_store(force_cloud=True)
  all_scopes = _discover_all_admin_drive_scopes(include_gdrive=True)
  all_files_combined: List[Dict[str, Any]] = []
  seen_fids: Set[str] = set()
  for sc in all_scopes:
   sc_files = _sync_files_vault_with_gdrive(force=False, owner_scope=sc)
   for item in sc_files:
    fid = str(item.get("file_id") or "")
    if fid and fid in seen_fids:
     continue
    if fid:
     seen_fids.add(fid)
    all_files_combined.append(item)
  folders_meta = _build_admin_drive_folders_meta(all_files_combined, all_scopes)
  req_folder = str(folder or "all").strip()
  req_folder_low = req_folder.lower()
  if req_folder_low in ("", "all"):
   active_folder = "all"
   files_list = all_files_combined
  elif req_folder_low == "root":
   active_folder = "root"
   files_list = [f for f in all_files_combined if _record_owner_scope(f) == ""]
  else:
   active_folder = req_folder
   files_list = [f for f in all_files_combined if _record_owner_scope(f).lower() == req_folder_low]
  return {
  "status": "success",
  "count": len(files_list),
  "total_count": len(all_files_combined),
  "gdrive_configured": is_gdrive_media_configured(),
  "gdrive_authorized": bool(gdrive_state.get("refresh_token")),
  "gdrive_connected_email": gdrive_state.get("connected_email") or "",
  "gdrive_folder_name": GOOGLE_DRIVE_FOLDER_NAME if active_folder in ("all", "root") else _get_folder_label_for_scope(active_folder),
  "drive_subfolder": "" if active_folder in ("all", "root") else active_folder,
  "active_folder": active_folder,
  "folders": folders_meta,
  "is_admin": True,
  "files": files_list
  }
 files_list = _sync_files_vault_with_gdrive(force=force, owner_scope=owner_scope)
 return {
 "status": "success",
 "count": len(files_list),
 "total_count": len(files_list),
 "gdrive_configured": is_gdrive_media_configured(),
 "gdrive_authorized": bool(gdrive_state.get("refresh_token")),
 "gdrive_connected_email": "",
 "gdrive_folder_name": _get_folder_label_for_scope(owner_scope),
 "drive_subfolder": owner_scope,
 "active_folder": owner_scope,
 "folders": [],
 "is_admin": False,
 "files": files_list
 }

def _upload_vault_file_bytes_with_fallback(
file_bytes: bytes,
orig_name: str,
py_file_id: str,
mime_type: str = "application/octet-stream",
allow_local_fallback: bool = True,
owner_scope: str = "",
parent_folder_id: str = ""
) -> Dict[str, Any]:
 """
    Uploads a 'Files' modal file to Google Drive (root for Admin, or private subfolder for non-admin users)
    and caches raw bytes locally.
    """
 clean_scope = str(owner_scope or "").strip()
 folder_label = _get_folder_label_for_scope(clean_scope)
 _save_local_vault_file_bytes(py_file_id, file_bytes)
 stream_u = f"/api/files/{py_file_id}/stream"
 if is_gdrive_authorized():
  try:
   target_parent = (parent_folder_id or "").strip() or (_ensure_drive_folder_for_scope(clean_scope) if clean_scope else "")
   g_res = upload_media_to_gdrive(
   file_bytes=file_bytes,
   original_filename=orig_name,
   media_type="file",
   is_thumb=False,
   custom_subfolder="files_vault",
   custom_file_prefix=py_file_id,
   parent_folder_id=target_parent
   )
   g_fid = str(g_res.get("gdrive_file_id") or "")
   return {
   "gdrive_file_id": g_fid,
   "gdrive_file_name": str(g_res.get("gdrive_file_name") or orig_name),
   "web_view_link": str(g_res.get("web_view_link") or (f"https://drive.google.com/file/d/{g_fid}/view" if g_fid else "")),
   "download_url": stream_u,
   "preview_url": stream_u,
   "zernio_media_url": "",
   "zernio_media_ts": 0.0,
   "storage_provider": "google_drive",
   "bucket_name": folder_label
   }
  except Exception as gd_err:
   print(f"[⚠️ GDRIVE UPLOAD FALLBACK TO VAULT CACHE] ({orig_name}): {gd_err}")
   if not allow_local_fallback:
    raise
 if not allow_local_fallback:
  raise RuntimeError("Google Drive is not connected yet. Please click 'Connect Google Drive' in the Files modal first.")
 return {
 "gdrive_file_id": "",
 "gdrive_file_name": orig_name,
 "web_view_link": "",
 "download_url": stream_u,
 "preview_url": stream_u,
 "zernio_media_url": "",
 "zernio_media_ts": 0.0,
 "storage_provider": "files_vault",
 "bucket_name": folder_label
 }

def save_uploaded_bytes_to_files_vault(
 file_bytes: bytes,
 filename: str,
 content_type: str = "text/csv",
 notes: str = "",
 async_gdrive: bool = False,
 owner_scope: str = ""
) -> Dict[str, Any]:
 """
 Saves an uploaded file (such as an Apollo CSV from Local Device) directly into the 'Files' Modal
 with a Python-generated file_id, persisting to Files Vault + Google Drive (if connected).
 """
 clean_scope = str(owner_scope or "").strip()
 folder_label = _get_folder_label_for_scope(clean_scope)
 orig_name = os.path.basename(filename or "apollo-contacts-export.csv").strip()
 orig_name = re.sub(r"^file_[a-fA-F0-9]{8,16}_+", "", orig_name) or "apollo-contacts-export.csv"
 guessed_mime, _ = mimetypes.guess_type(orig_name)
 mime_type = content_type or guessed_mime or "text/csv"
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 existing_ids = {str(x.get("file_id") or "") for x in existing_files}
 py_file_id = _generate_python_automation_file_id(existing_ids)
 existing_ids.add(py_file_id)
 size_bytes = len(file_bytes or b"")
 if async_gdrive:
  _save_local_vault_file_bytes(py_file_id, file_bytes)
  stream_u = f"/api/files/{py_file_id}/stream"
  up_info = {
   "gdrive_file_id": "",
   "gdrive_file_name": orig_name,
   "web_view_link": "",
   "download_url": stream_u,
   "preview_url": stream_u,
   "zernio_media_url": "",
   "zernio_media_ts": 0.0,
   "storage_provider": "google_drive" if is_gdrive_authorized() else "files_vault",
   "bucket_name": folder_label
  }
 else:
  up_info = _upload_vault_file_bytes_with_fallback(
   file_bytes=file_bytes,
   orig_name=orig_name,
   py_file_id=py_file_id,
   mime_type=mime_type,
   allow_local_fallback=True,
   owner_scope=clean_scope
  )
 now_manila = datetime.now(manila_tz)
 record = {
  "file_id": py_file_id,
  "owner_scope": clean_scope,
  "filename": orig_name,
  "content_type": mime_type,
  "size_bytes": size_bytes,
  "size_formatted": _format_file_size_human(size_bytes),
  "storage_provider": up_info["storage_provider"],
  "bucket_name": up_info["bucket_name"],
  "gdrive_file_id": up_info.get("gdrive_file_id") or "",
  "gdrive_file_name": up_info.get("gdrive_file_name") or orig_name,
  "web_view_link": up_info.get("web_view_link") or "",
  "download_url": up_info["download_url"],
  "preview_url": up_info.get("preview_url") or up_info["download_url"],
  "zernio_media_url": "",
  "zernio_media_ts": 0.0,
  "notes": (notes or "").strip(),
  "uploaded_at": now_manila.strftime("%b %d, %Y %I:%M %p"),
  "uploaded_iso": now_manila.isoformat()
 }
 existing_files.insert(0, record)
 with FILES_VAULT_LOCK:
  FILES_VAULT_STORE["files"] = existing_files
 _save_files_vault_store()
 if async_gdrive and is_gdrive_authorized():
  def _bg_sync_csv_to_gdrive():
   try:
    target_parent = _ensure_drive_folder_for_scope(clean_scope) if clean_scope else ""
    g_res = upload_media_to_gdrive(
     file_bytes=file_bytes,
     original_filename=orig_name,
     media_type="file",
     is_thumb=False,
     custom_subfolder="files_vault",
     custom_file_prefix=py_file_id,
     parent_folder_id=target_parent
    )
    g_fid = str(g_res.get("gdrive_file_id") or "").strip()
    if g_fid:
     with FILES_VAULT_LOCK:
      for f_item in (FILES_VAULT_STORE.get("files") or []):
       if str(f_item.get("file_id") or "") == py_file_id:
        f_item["gdrive_file_id"] = g_fid
        f_item["gdrive_file_name"] = str(g_res.get("gdrive_file_name") or orig_name)
        f_item["web_view_link"] = str(g_res.get("web_view_link") or f"https://drive.google.com/file/d/{g_fid}/view")
        f_item["storage_provider"] = "google_drive"
        break
     _save_files_vault_store()
   except Exception as bg_err:
    print(f"[⚠️ BG GDRIVE CSV SYNC WARNING] ({orig_name}): {bg_err}")
  threading.Thread(target=_bg_sync_csv_to_gdrive, daemon=True).start()
 return {
  "record": _refresh_vault_file_entry_urls(record),
  "files": [_refresh_vault_file_entry_urls(f) for f in existing_files if _record_owner_scope(f) == clean_scope]
 }

def read_vault_file_bytes_by_id(file_id: str) -> Tuple[Optional[bytes], Optional[Dict[str, Any]]]:
 """
 Reads the raw bytes and metadata record of a file stored in the 'Files' Modal by its file_id.
 Checks local vault cache first, then Google Drive API v3 if gdrive_file_id is present.
 """
 clean_id = (file_id or "").strip()
 if not clean_id:
  return None, None
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 target = next((f for f in existing_files if str(f.get("file_id") or "") == clean_id), None)
 if not target:
  return None, None
 local_bytes = _read_local_vault_file_bytes(clean_id)
 if local_bytes is not None:
  return local_bytes, target
 gdrive_fid = str(target.get("gdrive_file_id") or "").strip()
 if gdrive_fid and is_gdrive_authorized():
  try:
   acc_tok = gdrive_get_access_token(force_refresh=False)
   g_url = f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(gdrive_fid, safe='')}?alt=media"
   resp = HTTP_SESSION.get(g_url, headers={"Authorization": f"Bearer {acc_tok}"}, timeout=45)
   if resp.status_code == 200 and resp.content:
    _save_local_vault_file_bytes(clean_id, resp.content)
    return resp.content, target
  except Exception as e:
   print(f"[⚠️ VAULT READ GDRIVE BYTES WARNING] ({clean_id}): {e}")
 return None, target
@router.post("/api/files/upload")
async def api_upload_vault_files(
request: Request,
files: List[UploadFile] = File(None),
file: Optional[UploadFile] = File(None),
notes: str = Form("")
):
 """
    Uploads one or more files from the 'Files' modal to Google Drive (Admin root or user's private subfolder).
    Python automatically generates a unique 'file_id' (e.g. file_9f8a7b6c5d4e) per uploaded file.
    """
 owner_scope, _is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 upload_list: List[UploadFile] = []
 if files:
  upload_list.extend([f for f in files if f and f.filename])
 if file and file.filename and file not in upload_list:
  upload_list.append(file)
 if not upload_list:
  return JSONResponse({"status": "error", "message": "No file selected for upload."}, status_code=400)
 file_payloads: List[Tuple[str, str, bytes]] = []
 for up_file in upload_list:
  orig_name = os.path.basename(up_file.filename or "uploaded_file")
  f_bytes = await up_file.read()
  if f_bytes:
   guessed_mime, _ = mimetypes.guess_type(orig_name)
   m_type = up_file.content_type or guessed_mime or "application/octet-stream"
   file_payloads.append((orig_name, m_type, f_bytes))
 if not file_payloads:
  return JSONResponse({"status": "error", "message": "Uploaded file is empty."}, status_code=400)
 def _sync_do_upload():
  store = _load_files_vault_store(force_cloud=False)
  existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
  existing_ids = {str(x.get("file_id") or "") for x in existing_files}
  folder_label = _get_folder_label_for_scope(owner_scope)
  parent_folder_id = _ensure_drive_folder_for_scope(owner_scope) if (owner_scope and is_gdrive_authorized()) else ""
  uploaded_records: List[Dict[str, Any]] = []
  for orig_name, mime_type, file_bytes in file_payloads:
   py_file_id = _generate_python_automation_file_id(existing_ids)
   existing_ids.add(py_file_id)
   size_bytes = len(file_bytes)
   up_info = _upload_vault_file_bytes_with_fallback(
   file_bytes=file_bytes,
   orig_name=orig_name,
   py_file_id=py_file_id,
   mime_type=mime_type,
   owner_scope=owner_scope,
   parent_folder_id=parent_folder_id
   )
   now_manila = datetime.now(manila_tz)
   record = {
   "file_id": py_file_id,
   "owner_scope": owner_scope,
   "filename": orig_name,
   "content_type": mime_type,
   "size_bytes": size_bytes,
   "size_formatted": _format_file_size_human(size_bytes),
   "storage_provider": up_info["storage_provider"],
   "bucket_name": up_info["bucket_name"],
   "gdrive_file_id": up_info.get("gdrive_file_id") or "",
   "gdrive_file_name": up_info.get("gdrive_file_name") or orig_name,
   "web_view_link": up_info.get("web_view_link") or "",
   "download_url": up_info["download_url"],
   "preview_url": up_info.get("preview_url") or up_info["download_url"],
   "zernio_media_url": up_info.get("zernio_media_url") or "",
   "zernio_media_ts": up_info.get("zernio_media_ts") or 0.0,
   "notes": (notes or "").strip(),
   "uploaded_at": now_manila.strftime("%b %d, %Y %I:%M %p"),
   "uploaded_iso": now_manila.isoformat()
   }
   existing_files.insert(0, record)
   uploaded_records.append(record)
  with FILES_VAULT_LOCK:
   FILES_VAULT_STORE["files"] = existing_files
  _save_files_vault_store()
  if _is_admin:
   scoped_files = [_refresh_vault_file_entry_urls(f) for f in existing_files]
   all_scopes = _discover_all_admin_drive_scopes(include_gdrive=False)
   folders_meta = _build_admin_drive_folders_meta(scoped_files, all_scopes)
  else:
   scoped_files = [_refresh_vault_file_entry_urls(f) for f in existing_files if _record_owner_scope(f) == owner_scope]
   folders_meta = []
  return {
  "status": "success",
  "message": f"Uploaded {len(uploaded_records)} file(s) to Google Drive ({folder_label}) with Python-generated File ID(s)!",
  "uploaded": [_refresh_vault_file_entry_urls(u) for u in uploaded_records],
  "is_admin": _is_admin,
  "folders": folders_meta,
  "files": scoped_files
  }
 try:
  return await run_in_threadpool(_sync_do_upload)
 except Exception as e:
  return JSONResponse({"status": "error", "message": str(e)}, status_code=500)
CHUNKED_VAULT_SESSIONS: Dict[str, Dict[str, Any]] = {}
CHUNKED_VAULT_LOCK = threading.Lock()
@router.post("/api/files/chunked/init")
def api_vault_chunked_init(
request: Request,
filename: str = Form(...),
content_type: str = Form("application/octet-stream"),
total_size: int = Form(0),
total_parts: int = Form(1),
notes: str = Form("")
):
 owner_scope, _is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 existing_ids = {str(x.get("file_id") or "") for x in existing_files}
 py_file_id = _generate_python_automation_file_id(existing_ids)
 orig_name = os.path.basename(filename or "uploaded_file").strip()
 orig_name = re.sub(r"^file_[a-fA-F0-9]{8,16}_+", "", orig_name) or "uploaded_file"
 guessed_mime, _ = mimetypes.guess_type(orig_name)
 mime_type = content_type or guessed_mime or "application/octet-stream"
 gdrive_file_name = orig_name
 if not is_gdrive_authorized():
  return JSONResponse(
  {
  "status": "error",
  "needs_oauth": True,
  "message": "Google Drive is not authorized yet. Click 'Connect Google Drive' in the Files modal first."
  },
  status_code=400
  )
 parent_folder_id = _ensure_drive_folder_for_scope(owner_scope)
 gdrive_resumable_url = ""
 try:
  origin_hdr = str(request.headers.get("origin") or "").strip()
  gdrive_resumable_url = gdrive_init_resumable_upload(
  filename=gdrive_file_name,
  content_type=mime_type,
  total_size=int(total_size or 0),
  origin=origin_hdr,
  vault_file_id=py_file_id,
  parent_folder_id=parent_folder_id
  )
 except Exception as gd_err:
  print(f"[⚠️ GDRIVE VAULT RESUMABLE INIT WARNING]: {gd_err}")
 mode = "gdrive_resumable" if gdrive_resumable_url else "gdrive_chunked"
 with CHUNKED_VAULT_LOCK:
  CHUNKED_VAULT_SESSIONS[py_file_id] = {
  "file_id": py_file_id,
  "owner_scope": owner_scope,
  "parent_folder_id": parent_folder_id,
  "filename": orig_name,
  "content_type": mime_type,
  "total_size": int(total_size or 0),
  "total_parts": max(1, int(total_parts or 1)),
  "notes": (notes or "").strip(),
  "mode": mode,
  "gdrive_file_name": gdrive_file_name,
  "gdrive_resumable_url": gdrive_resumable_url,
  "part_sha1_map": {},
  "fallback_buffer": bytearray(),
  "single_item": None,
  "zernio_public_url": ""
  }
 return {
 "status": "success",
 "file_id": py_file_id,
 "mode": mode,
 "gdrive_file_name": gdrive_file_name,
 "content_type": mime_type,
 "upload_url": "",
 "upload_auth_token": "",
 "cors_ready": False,
 "gdrive_resumable_url": gdrive_resumable_url,
 "gdrive_authorized": is_gdrive_authorized()
 }
@router.post("/api/files/chunked/part-url")
def api_vault_chunked_part_url(
file_id: str = Form(...),
mode: str = Form("gdrive_chunked")
):
 return {
 "status": "success",
 "file_id": file_id,
 "upload_url": "",
 "upload_auth_token": ""
 }
@router.post("/api/files/chunked/part-confirm")
def api_vault_chunked_part_confirm(
file_id: str = Form(...),
part_number: int = Form(...),
total_parts: int = Form(1),
sha1: str = Form("")
):
 p_num = int(part_number)
 tot_parts = max(1, int(total_parts or 1))
 pct = min(99, max(1, int(round((p_num / float(tot_parts)) * 100))))
 return {"status": "success", "file_id": file_id, "part_number": p_num, "percent": pct}
@router.post("/api/files/chunked/part")
async def api_vault_chunked_part(
request: Request,
file_id: str = Form(...),
part_number: int = Form(...),
total_parts: int = Form(1),
chunk: UploadFile = File(...)
):
 owner_scope, is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 with CHUNKED_VAULT_LOCK:
  session = CHUNKED_VAULT_SESSIONS.get(file_id)
 if not session:
  return JSONResponse({"status": "error", "message": f"Vault upload session '{file_id}' not found."}, status_code=404)
 sess_scope = str(session.get("owner_scope") or "").strip()
 if not is_admin and sess_scope != owner_scope:
  return JSONResponse({"status": "error", "message": "Access denied to upload session."}, status_code=403)
 chunk_bytes = await chunk.read()
 if not chunk_bytes:
  return JSONResponse({"status": "error", "message": f"Empty chunk for part #{part_number}."}, status_code=400)
 def _sync_vault_part():
  p_num = int(part_number)
  tot_parts = max(1, int(total_parts or session.get("total_parts") or 1))
  parent_fid = str(session.get("parent_folder_id") or "").strip()
  if tot_parts == 1:
   up_info = _upload_vault_file_bytes_with_fallback(
   file_bytes=chunk_bytes,
   orig_name=session["filename"],
   py_file_id=file_id,
   mime_type=session.get("content_type") or "application/octet-stream",
   owner_scope=sess_scope,
   parent_folder_id=parent_fid
   )
   with CHUNKED_VAULT_LOCK:
    session["single_item"] = {
    "url": up_info["download_url"],
    "preview_url": up_info.get("preview_url") or up_info["download_url"],
    "zernio_media_url": up_info.get("zernio_media_url") or "",
    "web_view_link": up_info.get("web_view_link") or "",
    "public_id": up_info.get("gdrive_file_id") or up_info.get("gdrive_file_name") or "",
    "gdrive_file_id": up_info.get("gdrive_file_id") or "",
    "gdrive_file_name": up_info.get("gdrive_file_name") or "",
    "storage": up_info["storage_provider"],
    "bucket_name": up_info["bucket_name"],
    "type": "file",
    "is_thumb": False
    }
  else:
   resumable_url = str(session.get("gdrive_resumable_url") or "").strip()
   if not resumable_url:
    resumable_url = gdrive_init_resumable_upload(
    filename=session.get("gdrive_file_name") or session["filename"],
    content_type=session.get("content_type") or "application/octet-stream",
    total_size=int(session.get("total_size") or 0),
    vault_file_id=file_id,
    parent_folder_id=parent_fid
    )
    with CHUNKED_VAULT_LOCK:
     session["gdrive_resumable_url"] = resumable_url
     session["uploaded_offset"] = 0
   start_byte = int(session.get("uploaded_offset") or 0)
   end_byte = start_byte + len(chunk_bytes) - 1
   total_sz = int(session.get("total_size") or 0)
   if p_num >= tot_parts or (total_sz > 0 and (end_byte + 1) >= total_sz):
    total_sz_hdr = str(end_byte + 1)
   else:
    total_sz_hdr = str(total_sz) if total_sz > 0 else "*"
   put_resp = requests.put(
   resumable_url,
   headers={
   "Content-Type": session.get("content_type") or "application/octet-stream",
   "Content-Length": str(len(chunk_bytes)),
   "Content-Range": f"bytes {start_byte}-{end_byte}/{total_sz_hdr}"
   },
   data=chunk_bytes,
   timeout=300
   )
   if put_resp.status_code not in (200, 201, 308):
    raise RuntimeError(f"Google Drive chunk #{p_num}/{tot_parts} upload failed ({put_resp.status_code}): {put_resp.text[:250]}")
   with CHUNKED_VAULT_LOCK:
    session["uploaded_offset"] = end_byte + 1
   if put_resp.status_code in (200, 201):
    res_json = put_resp.json() if put_resp.text else {}
    gdrive_fid = str(res_json.get("id") or "").strip()
    if gdrive_fid:
     gdrive_set_file_public_reader(gdrive_fid)
    stream_url = f"/api/files/{file_id}/stream"
    with CHUNKED_VAULT_LOCK:
     session["single_item"] = {
     "url": stream_url,
     "preview_url": stream_url,
     "zernio_media_url": "",
     "web_view_link": str(res_json.get("webViewLink") or (f"https://drive.google.com/file/d/{gdrive_fid}/view" if gdrive_fid else "")),
     "public_id": gdrive_fid,
     "gdrive_file_id": gdrive_fid,
     "gdrive_file_name": session.get("gdrive_file_name") or session["filename"],
     "storage": "google_drive",
     "bucket_name": _get_folder_label_for_scope(sess_scope),
     "type": "file",
     "is_thumb": False
     }
  pct = min(99, max(1, int(round((p_num / float(tot_parts)) * 100))))
  return {"status": "success", "file_id": file_id, "part_number": p_num, "percent": pct}
 try:
  return await run_in_threadpool(_sync_vault_part)
 except Exception as e:
  return JSONResponse({"status": "error", "message": str(e)}, status_code=500)
@router.post("/api/files/chunked/complete")
def api_vault_chunked_complete(
request: Request,
file_id: str = Form(...),
filename: str = Form(""),
content_type: str = Form(""),
total_size: int = Form(0),
notes: str = Form(""),
part_sha1_json: str = Form(""),
zernio_public_url: str = Form(""),
gdrive_file_id: str = Form("")
):
 req_scope, is_admin = _resolve_drive_owner_scope(request)
 if req_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 with CHUNKED_VAULT_LOCK:
  session = CHUNKED_VAULT_SESSIONS.pop(file_id, None)
 if not session:
  session = {
  "file_id": file_id,
  "owner_scope": req_scope,
  "filename": filename or "uploaded_file",
  "content_type": content_type or "application/octet-stream",
  "total_size": int(total_size or 0),
  "total_parts": 1,
  "notes": (notes or "").strip(),
  "mode": "gdrive_chunked",
  "gdrive_file_name": filename or "uploaded_file",
  "part_sha1_map": {},
  "single_item": None
  }
 final_scope = str(session.get("owner_scope") or req_scope or "").strip()
 if not is_admin and final_scope != req_scope:
  return JSONResponse({"status": "error", "message": "Access denied."}, status_code=403)
 resolved_gdrive_id = (gdrive_file_id or "").strip()
 gd_fname = (session.get("gdrive_file_name") or filename or "").strip()
 storage_provider = "google_drive"
 bucket_name_used = _get_folder_label_for_scope(final_scope)
 web_view_link = ""
 if session.get("single_item"):
  s_item = session["single_item"]
  resolved_gdrive_id = str(s_item.get("gdrive_file_id") or resolved_gdrive_id)
  gd_fname = str(s_item.get("gdrive_file_name") or gd_fname)
  web_view_link = str(s_item.get("web_view_link") or "")
 elif resolved_gdrive_id:
  gdrive_set_file_public_reader(resolved_gdrive_id)
  web_view_link = f"https://drive.google.com/file/d/{resolved_gdrive_id}/view"
 stream_url = f"/api/files/{file_id}/stream"
 download_url = stream_url
 preview_url = stream_url
 manila_tz = pytz.timezone("Asia/Manila")
 now_manila = datetime.now(manila_tz)
 size_bytes = int(session.get("total_size") or total_size or 0)
 record = {
 "file_id": file_id,
 "owner_scope": final_scope,
 "filename": session["filename"],
 "content_type": session["content_type"],
 "size_bytes": size_bytes,
 "size_formatted": _format_file_size_human(size_bytes),
 "storage_provider": storage_provider,
 "bucket_name": bucket_name_used,
 "gdrive_file_id": resolved_gdrive_id,
 "gdrive_file_name": gd_fname,
 "web_view_link": web_view_link or (f"https://drive.google.com/file/d/{resolved_gdrive_id}/view" if resolved_gdrive_id else ""),
 "download_url": download_url,
 "preview_url": preview_url,
 "zernio_media_url": "",
 "zernio_media_ts": 0.0,
 "notes": session.get("notes") or "",
 "uploaded_at": now_manila.strftime("%b %d, %Y %I:%M %p"),
 "uploaded_iso": now_manila.isoformat()
 }
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 existing_files.insert(0, record)
 with FILES_VAULT_LOCK:
  FILES_VAULT_STORE["files"] = existing_files
 _save_files_vault_store()
 if is_admin:
  scoped_files = [_refresh_vault_file_entry_urls(f) for f in existing_files]
  all_scopes = _discover_all_admin_drive_scopes(include_gdrive=False)
  folders_meta = _build_admin_drive_folders_meta(scoped_files, all_scopes)
 else:
  scoped_files = [_refresh_vault_file_entry_urls(f) for f in existing_files if _record_owner_scope(f) == final_scope]
  folders_meta = []
 return {
 "status": "success",
 "uploaded": [_refresh_vault_file_entry_urls(record)],
 "is_admin": is_admin,
 "folders": folders_meta,
 "files": scoped_files
 }
@router.delete("/api/files/{file_id}")
def api_delete_vault_file(file_id: str, request: Request):
 """
    Deletes a file uploaded via the 'Files' modal from Google Drive and removes its File ID record.
    Non-admin users can only delete files within their own private Drive subfolder.
    """
 owner_scope, is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 clean_id = (file_id or "").strip()
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 target = next((f for f in existing_files if str(f.get("file_id") or "") == clean_id), None)
 if not target:
  return JSONResponse({"status": "error", "message": f"File ID '{clean_id}' not found."}, status_code=404)
 target_scope = _record_owner_scope(target)
 if not is_admin and target_scope != owner_scope:
  return JSONResponse({"status": "error", "message": "Access denied: You can only delete files in your own folder."}, status_code=403)
 gdrive_fid = str(target.get("gdrive_file_id") or "").strip()
 gd_fname = str(target.get("gdrive_file_name") or target.get("filename") or "").strip()
 if gdrive_fid:
  try:
   delete_media_from_gdrive(gdrive_fid, gd_fname)
  except Exception as e:
   print(f"[⚠️ FILES VAULT GDRIVE DELETE WARNING]: {e}")
 _delete_local_vault_file_bytes(clean_id)
 remaining = [f for f in existing_files if str(f.get("file_id") or "") != clean_id]
 with FILES_VAULT_LOCK:
  FILES_VAULT_STORE["files"] = remaining
 _save_files_vault_store()
 try:
  sp_store = _load_spreadsheets_store(force_cloud=False)
  wb_list = list(sp_store.get("workbooks") or [])
  filtered_wbs = [
  w for w in wb_list
  if str(w.get("file_id") or "") != clean_id
  and (not gdrive_fid or str(w.get("gdrive_file_id") or "") != gdrive_fid)
  ]
  if len(filtered_wbs) != len(wb_list):
   with SPREADSHEETS_LOCK:
    SPREADSHEETS_STORE["workbooks"] = filtered_wbs
   _save_spreadsheets_store()
 except Exception:
  pass
 if is_admin:
  scoped_remaining = [_refresh_vault_file_entry_urls(f) for f in remaining]
  all_scopes = _discover_all_admin_drive_scopes(include_gdrive=False)
  folders_meta = _build_admin_drive_folders_meta(scoped_remaining, all_scopes)
 else:
  scoped_remaining = [_refresh_vault_file_entry_urls(f) for f in remaining if _record_owner_scope(f) == owner_scope]
  folders_meta = []
 return {
 "status": "success",
 "deleted_file_id": clean_id,
 "message": f"Deleted '{target.get('filename')}' ({clean_id}) from Google Drive ({_get_folder_label_for_scope(target_scope)})!",
 "is_admin": is_admin,
 "folders": folders_meta,
 "files": scoped_remaining
 }
@router.get("/api/files/{file_id}/download")
def api_download_vault_file_by_id(file_id: str, request: Request, redirect: bool = True):
 owner_scope, is_admin = _resolve_drive_owner_scope(request)
 if owner_scope == "__unauthenticated__":
  return JSONResponse({"status": "error", "message": "Authentication required."}, status_code=401)
 clean_id = (file_id or "").strip()
 store = _load_files_vault_store(force_cloud=False)
 target = next((f for f in (store.get("files") or []) if str(f.get("file_id") or "") == clean_id), None)
 if not target:
  return JSONResponse({"status": "error", "message": f"File ID '{clean_id}' not found."}, status_code=404)
 if not is_admin and _record_owner_scope(target) != owner_scope:
  return JSONResponse({"status": "error", "message": "Access denied: This file belongs to another user folder."}, status_code=403)
 refreshed = _refresh_vault_file_entry_urls(target)
 dl_url = str(refreshed.get("download_url") or "").strip()
 if redirect and dl_url.startswith("http"):
  return RedirectResponse(dl_url)
 return {"status": "success", "file": refreshed}
@router.get("/api/v1/files")
async def api_v1_list_files(request: Request):
 """
    Internal API v1 endpoint for n8n / automations to list all files in the Google Drive File Vault by File ID.
    """
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  return _unauthorized_v1_response()
 def _list_vault_sync():
  store = _load_files_vault_store(force_cloud=False)
  return [_refresh_vault_file_entry_urls(f) for f in (store.get("files") or []) if _record_owner_scope(f) == ""]
 files_list = await run_in_threadpool(_list_vault_sync)
 return {
 "status": "success",
 "count": len(files_list),
 "files": files_list
 }
@router.get("/api/v1/files/{file_id}")
async def api_v1_get_file_by_id(file_id: str, request: Request):
 """
    Internal API v1 endpoint for n8n / automations to fetch a specific file and its Google Drive stream URL using its Python-generated File ID.
    """
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  return _unauthorized_v1_response()
 clean_id = (file_id or "").strip()
 def _get_vault_file_sync():
  store = _load_files_vault_store(force_cloud=False)
  target = next(
  (
  f for f in (store.get("files") or [])
  if str(f.get("file_id") or "") == clean_id and _record_owner_scope(f) == ""
  ),
  None
  )
  return _refresh_vault_file_entry_urls(target) if target else None
 refreshed = await run_in_threadpool(_get_vault_file_sync)
 if not refreshed:
  return JSONResponse({"status": "error", "message": f"File ID '{clean_id}' not found in Files Vault."}, status_code=404)
 return {
 "status": "success",
 "file": refreshed
 }


def _validate_safe_remote_media_url(raw_url: str) -> str:
 """Validates a remote media URL against SSRF (requires https, blocks localhost/private/link-local/metadata IPs)."""
 import ipaddress
 import socket
 clean_u = str(raw_url or "").strip()
 if not clean_u:
  raise ValueError("Missing required 'url' for file import.")
 parsed = urllib.parse.urlparse(clean_u)
 scheme = (parsed.scheme or "").lower()
 if scheme != "https":
  raise ValueError("Only HTTPS URLs are permitted for remote file import.")
 host = (parsed.hostname or "").strip().lower()
 if not host:
  raise ValueError("Invalid URL hostname.")
 if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "metadata.google.internal", "169.254.169.254") or host.endswith(".local") or host.endswith(".internal"):
  raise ValueError("Blocked non-public hostname.")
 try:
  addr_info = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
 except Exception as exc:
  raise ValueError(f"Could not resolve media host '{host}': {exc}")
 for item in addr_info:
  ip_str = item[4][0]
  try:
   ip_obj = ipaddress.ip_address(ip_str)
   if (
    ip_obj.is_private
    or ip_obj.is_loopback
    or ip_obj.is_link_local
    or ip_obj.is_multicast
    or ip_obj.is_reserved
    or ip_obj.is_unspecified
   ):
    raise ValueError(f"Blocked non-public IP destination for host '{host}'.")
  except ValueError as ve:
   if "Blocked" in str(ve):
    raise
 return clean_u


def _import_remote_url_to_files_vault_sync(
 url: str,
 filename: str = "",
 content_type: str = "",
 notes: str = "",
 auto_delete_after_publish: bool = False,
 owner_scope: str = "",
 max_bytes: int = 250 * 1024 * 1024,
) -> Dict[str, Any]:
 """
 Downloads a remote media file (e.g., Magic Hour pre-signed MP4 URL — strictly WITHOUT forwarding any
 third-party Authorization header) and saves it into the GlennBot Files Modal (Google Drive + local vault).
 """
 safe_url = _validate_safe_remote_media_url(url)
 resp = HTTP_SESSION.get(
  safe_url,
  headers={"User-Agent": "GlennBot-Media-Importer/1.0"},
  stream=True,
  timeout=(15, 180),
  allow_redirects=True,
 )
 if resp.status_code != 200:
  raise RuntimeError(f"Failed to download remote media URL (HTTP {resp.status_code}).")
 final_url = str(getattr(resp, "url", "") or safe_url)
 if final_url and final_url != safe_url:
  _validate_safe_remote_media_url(final_url)
 chunks: List[bytes] = []
 total_read = 0
 for chunk in resp.iter_content(chunk_size=512 * 1024):
  if not chunk:
   continue
  total_read += len(chunk)
  if total_read > max_bytes:
   raise ValueError(f"Remote media exceeds max allowed size ({max_bytes // (1024 * 1024)} MB).")
  chunks.append(chunk)
 file_bytes = b"".join(chunks)
 if not file_bytes:
  raise ValueError("Downloaded remote file was empty (0 bytes).")
 resp_ct = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
 resolved_ct = (content_type or resp_ct or "video/mp4").strip().lower()
 clean_fname = os.path.basename(str(filename or "").strip())
 if not clean_fname:
  path_part = urllib.parse.urlparse(safe_url).path or ""
  clean_fname = os.path.basename(path_part) or ""
 if not clean_fname or "." not in clean_fname:
  ext_guess = ".mp4" if "mp4" in resolved_ct or "video" in resolved_ct else (mimetypes.guess_extension(resolved_ct) or ".mp4")
  clean_fname = f"asmr_magichour_{datetime.now(manila_tz).strftime('%Y%m%d_%H%M%S')}{ext_guess}"
 clean_fname = re.sub(r"[^A-Za-z0-9._-]+", "_", clean_fname).strip("_") or f"asmr_video_{uuid.uuid4().hex[:8]}.mp4"
 tag_note = str(notes or "").strip()
 if auto_delete_after_publish and "auto-delete" not in tag_note.lower():
  tag_note = (f"{tag_note} | " if tag_note else "") + "Temporary ASMR Video (Auto-delete after Facebook publish)"
 saved_res = save_uploaded_bytes_to_files_vault(
  file_bytes=file_bytes,
  filename=clean_fname,
  content_type=resolved_ct,
  notes=tag_note,
  async_gdrive=False,
  owner_scope=str(owner_scope or "").strip(),
 )
 record = saved_res.get("record") if isinstance(saved_res, dict) and isinstance(saved_res.get("record"), dict) else (saved_res if isinstance(saved_res, dict) else {})
 if auto_delete_after_publish and isinstance(record, dict):
  fid = str(record.get("file_id") or "")
  with FILES_VAULT_LOCK:
   for item in (FILES_VAULT_STORE.get("files") or []):
    if str(item.get("file_id") or "") == fid:
     item["auto_delete_after_publish"] = True
     break
  _save_files_vault_store()
  record["auto_delete_after_publish"] = True
 refreshed = _refresh_vault_file_entry_urls(record)
 base_origin = get_dynamic_base_url(prefer_public=True).rstrip("/")
 rel_stream = str(refreshed.get("download_url") or f"/api/files/{refreshed.get('file_id')}/stream")
 public_stream_url = rel_stream if rel_stream.startswith("http") else f"{base_origin}{rel_stream}"
 return {
  "status": "success",
  "file_id": refreshed.get("file_id"),
  "filename": refreshed.get("filename"),
  "content_type": refreshed.get("content_type"),
  "size_bytes": refreshed.get("size_bytes"),
  "size_formatted": refreshed.get("size_formatted"),
  "storage_provider": refreshed.get("storage_provider"),
  "media_url": public_stream_url,
  "download_url": refreshed.get("download_url"),
  "auto_delete_after_publish": bool(auto_delete_after_publish),
  "file": refreshed,
 }


def _delete_vault_file_internal(file_id: str) -> Dict[str, Any]:
 """Internal helper used by DELETE /api/v1/files/{file_id} and post-publish scheduled auto-cleanup."""
 clean_id = str(file_id or "").strip()
 if not clean_id:
  return {"status": "error", "message": "Missing file_id."}
 store = _load_files_vault_store(force_cloud=False)
 existing_files: List[Dict[str, Any]] = list(store.get("files") or [])
 target = next((f for f in existing_files if str(f.get("file_id") or "") == clean_id), None)
 if not target:
  return {"status": "not_found", "deleted": False, "file_id": clean_id, "message": f"File ID '{clean_id}' not found in Files Vault."}
 gdrive_fid = str(target.get("gdrive_file_id") or "").strip()
 gd_fname = str(target.get("gdrive_file_name") or target.get("filename") or "").strip()
 if gdrive_fid:
  try:
   delete_media_from_gdrive(gdrive_fid, gd_fname)
  except Exception as e:
   print(f"[⚠️ FILES VAULT INTERNAL GDRIVE DELETE WARNING]: {e}")
 _delete_local_vault_file_bytes(clean_id)
 remaining = [f for f in existing_files if str(f.get("file_id") or "") != clean_id]
 with FILES_VAULT_LOCK:
  FILES_VAULT_STORE["files"] = remaining
 _save_files_vault_store()
 return {
  "status": "success",
  "deleted": True,
  "deleted_file_id": clean_id,
  "filename": str(target.get("filename") or ""),
  "message": f"Deleted '{target.get('filename')}' ({clean_id}) from Files Modal.",
 }


@router.post("/api/v1/files/import-url")
async def api_v1_import_file_from_url(request: Request):
 """
 Internal API v1 endpoint for n8n / Automations workflows to download a remote HTTPS media file
 (such as a Magic Hour AI generated ASMR MP4) and save it temporarily into the Files Modal.
 """
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  sess = _get_authenticated_dashboard_session(request)
  if not (sess and sess.get("is_admin")):
   return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 if not isinstance(body, dict):
  return JSONResponse({"status": "error", "message": "JSON object expected."}, status_code=400)
 url_val = str(body.get("url") or body.get("media_url") or body.get("download_url") or body.get("video_url") or "").strip()
 fname_val = str(body.get("filename") or body.get("name") or "").strip()
 ct_val = str(body.get("content_type") or "").strip()
 notes_val = str(body.get("notes") or "").strip()
 auto_del = bool(body.get("auto_delete_after_publish", False))
 try:
  result = await run_in_threadpool(
   lambda: _import_remote_url_to_files_vault_sync(
    url=url_val,
    filename=fname_val,
    content_type=ct_val,
    notes=notes_val,
    auto_delete_after_publish=auto_del,
    owner_scope="",
   )
  )
  return result
 except ValueError as ve:
  return JSONResponse({"status": "error", "message": str(ve)}, status_code=400)
 except Exception as exc:
  return JSONResponse({"status": "error", "message": str(exc)}, status_code=502)


def _probe_video_clip_metadata(file_path: str) -> Dict[str, Any]:
 """Probes a local video clip with ffprobe to inspect width, height, duration, and audio presence."""
 ffprobe_bin = shutil.which("ffprobe")
 meta: Dict[str, Any] = {"width": 480, "height": 854, "duration": 3.0, "has_audio": False}
 if not ffprobe_bin:
  return meta
 try:
  proc = subprocess.run(
   [
    ffprobe_bin,
    "-v", "error",
    "-print_format", "json",
    "-show_streams",
    "-show_format",
    file_path,
   ],
   shell=False,
   capture_output=True,
   text=True,
   timeout=20,
  )
  if proc.returncode != 0 or not proc.stdout:
   return meta
  parsed = json.loads(proc.stdout)
  streams = parsed.get("streams") if isinstance(parsed.get("streams"), list) else []
  for st in streams:
   if not isinstance(st, dict):
    continue
   ctype = str(st.get("codec_type") or "").lower()
   if ctype == "video":
    w = int(st.get("width") or 0)
    h = int(st.get("height") or 0)
    if w > 0 and h > 0:
     meta["width"] = w
     meta["height"] = h
   elif ctype == "audio":
    meta["has_audio"] = True
  fmt = parsed.get("format") if isinstance(parsed.get("format"), dict) else {}
  try:
   dur = float(fmt.get("duration") or 0.0)
   if dur > 0.1:
    meta["duration"] = dur
  except Exception:
   pass
 except Exception:
  pass
 return meta


def _stitch_remote_videos_to_files_vault_sync(
 urls: List[str],
 filename: str = "",
 notes: str = "",
 auto_delete_after_publish: bool = False,
 owner_scope: str = "",
 max_per_clip_bytes: int = 120 * 1024 * 1024,
 max_total_bytes: int = 300 * 1024 * 1024,
) -> Dict[str, Any]:
 """
 Downloads 2..6 remote HTTPS video clips (strict SSRF guard, zero forwarded Authorization headers),
 stitches them sequentially using FFmpeg into one crisp 9:16 MP4 with synchronized audio,
 saves ONLY the final stitched MP4 into the Files Modal, and cleans up all temp disk files.
 Strictly requires >= 2 clips (single-clip runs bypass FFmpeg completely).
 """
 clean_urls = [str(u or "").strip() for u in (urls or []) if str(u or "").strip()]
 if len(clean_urls) < 2:
  raise ValueError("At least 2 video URLs are required for FFmpeg stitching; single-clip videos bypass FFmpeg via /api/v1/files/import-url.")
 if len(clean_urls) > 6:
  raise ValueError("Maximum 6 video clips allowed per FFmpeg stitch request.")

 ffmpeg_bin = shutil.which("ffmpeg")
 if not ffmpeg_bin:
  raise RuntimeError(
   "FFmpeg is not installed on this server yet. Install it with 'sudo apt update && sudo apt install -y ffmpeg' "
   "or set Video Clips to 1 (no FFmpeg needed)."
  )

 validated_urls = [_validate_safe_remote_media_url(u) for u in clean_urls]
 tmp_dir = tempfile.mkdtemp(prefix="glennbot_ffmpeg_stitch_")
 try:
  clip_paths: List[str] = []
  total_downloaded = 0
  for idx, safe_u in enumerate(validated_urls):
   resp = HTTP_SESSION.get(
    safe_u,
    headers={"User-Agent": "GlennBot-Media-Stitcher/1.0"},
    stream=True,
    timeout=(15, 180),
    allow_redirects=True,
   )
   if resp.status_code != 200:
    raise RuntimeError(f"Failed to download clip #{idx + 1} (HTTP {resp.status_code}).")
   final_u = str(getattr(resp, "url", "") or safe_u)
   if final_u and final_u != safe_u:
    _validate_safe_remote_media_url(final_u)
   clip_path = os.path.join(tmp_dir, f"clip_{idx:02d}.mp4")
   clip_bytes = 0
   with open(clip_path, "wb") as cf:
    for chunk in resp.iter_content(chunk_size=512 * 1024):
     if not chunk:
      continue
     clip_bytes += len(chunk)
     total_downloaded += len(chunk)
     if clip_bytes > max_per_clip_bytes:
      raise ValueError(f"Clip #{idx + 1} exceeds max allowed size ({max_per_clip_bytes // (1024 * 1024)} MB).")
     if total_downloaded > max_total_bytes:
      raise ValueError(f"Combined clips exceed max allowed total size ({max_total_bytes // (1024 * 1024)} MB).")
     cf.write(chunk)
   if clip_bytes <= 0:
    raise ValueError(f"Downloaded clip #{idx + 1} was empty (0 bytes).")
   clip_paths.append(clip_path)

  metas = [_probe_video_clip_metadata(p) for p in clip_paths]
  target_w = max(240, min(int(metas[0].get("width") or 480), 1920))
  target_h = max(240, min(int(metas[0].get("height") or 854), 1920))
  # libx264 + yuv420p require even dimensions
  target_w -= target_w % 2
  target_h -= target_h % 2

  any_audio = any(bool(m.get("has_audio")) for m in metas)
  out_path = os.path.join(tmp_dir, "stitched_output.mp4")

  cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
  for cp in clip_paths:
   cmd.extend(["-i", cp])

  filter_parts: List[str] = []
  concat_inputs: List[str] = []
  for idx, meta in enumerate(metas):
   filter_parts.append(
    f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30,format=yuv420p[v{idx}]"
   )
   if any_audio:
    if meta.get("has_audio"):
     filter_parts.append(
      f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]"
     )
    else:
     clip_dur = max(0.5, float(meta.get("duration") or 3.0))
     filter_parts.append(
      f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=0:{clip_dur:.3f},asetpts=PTS-STARTPTS[a{idx}]"
     )
    concat_inputs.append(f"[v{idx}][a{idx}]")
   else:
    concat_inputs.append(f"[v{idx}]")

  n_clips = len(clip_paths)
  if any_audio:
   filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_clips}:v=1:a=1[vout][aout]")
   cmd.extend([
    "-filter_complex", ";".join(filter_parts),
    "-map", "[vout]",
    "-map", "[aout]",
    "-c:v", "libx264",
    "-preset", "fast",
    "-crf", "20",
    "-pix_fmt", "yuv420p",
    "-c:a", "aac",
    "-b:a", "192k",
    "-movflags", "+faststart",
    out_path,
   ])
  else:
   filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_clips}:v=1:a=0[vout]")
   cmd.extend([
    "-filter_complex", ";".join(filter_parts),
    "-map", "[vout]",
    "-c:v", "libx264",
    "-preset", "fast",
    "-crf", "20",
    "-pix_fmt", "yuv420p",
    "-movflags", "+faststart",
    out_path,
   ])

  proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=240)
  if proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
   err_tail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()[-400:]
   raise RuntimeError(f"FFmpeg video stitch failed: {err_tail}")

  with open(out_path, "rb") as outf:
   stitched_bytes = outf.read()
  stitched_meta = _probe_video_clip_metadata(out_path)

  clean_fname = os.path.basename(str(filename or "").strip())
  if not clean_fname or not clean_fname.lower().endswith(".mp4"):
   base_slug = re.sub(r"\.[^.]+$", "", clean_fname) if clean_fname else f"asmr_stitched_{n_clips}clips_{datetime.now(manila_tz).strftime('%Y%m%d_%H%M%S')}"
   clean_fname = f"{base_slug}.mp4"
  clean_fname = re.sub(r"[^A-Za-z0-9._-]+", "_", clean_fname).strip("_") or f"asmr_stitched_{uuid.uuid4().hex[:8]}.mp4"

  tag_note = str(notes or "").strip()
  if "ffmpeg" not in tag_note.lower():
   tag_note = (f"{tag_note} | " if tag_note else "") + f"FFmpeg Stitched ({n_clips} clips)"
  if auto_delete_after_publish and "auto-delete" not in tag_note.lower():
   tag_note = f"{tag_note} | Temporary ASMR Video (Auto-delete after publish)"

  saved_res = save_uploaded_bytes_to_files_vault(
   file_bytes=stitched_bytes,
   filename=clean_fname,
   content_type="video/mp4",
   notes=tag_note,
   async_gdrive=False,
   owner_scope=str(owner_scope or "").strip(),
  )
  record = saved_res.get("record") if isinstance(saved_res, dict) and isinstance(saved_res.get("record"), dict) else (saved_res if isinstance(saved_res, dict) else {})
  if auto_delete_after_publish and isinstance(record, dict):
   fid = str(record.get("file_id") or "")
   with FILES_VAULT_LOCK:
    for item in (FILES_VAULT_STORE.get("files") or []):
     if str(item.get("file_id") or "") == fid:
      item["auto_delete_after_publish"] = True
      break
   _save_files_vault_store()
   record["auto_delete_after_publish"] = True
  refreshed = _refresh_vault_file_entry_urls(record)
  base_origin = get_dynamic_base_url(prefer_public=True).rstrip("/")
  rel_stream = str(refreshed.get("download_url") or f"/api/files/{refreshed.get('file_id')}/stream")
  public_stream_url = rel_stream if rel_stream.startswith("http") else f"{base_origin}{rel_stream}"
  return {
   "status": "success",
   "stitched": True,
   "ffmpeg_used": True,
   "clip_count": n_clips,
   "duration_seconds": round(float(stitched_meta.get("duration") or 0.0), 2),
   "width": target_w,
   "height": target_h,
   "has_audio": bool(any_audio),
   "file_id": refreshed.get("file_id"),
   "filename": refreshed.get("filename"),
   "content_type": refreshed.get("content_type"),
   "size_bytes": refreshed.get("size_bytes"),
   "size_formatted": refreshed.get("size_formatted"),
   "storage_provider": refreshed.get("storage_provider"),
   "media_url": public_stream_url,
   "download_url": refreshed.get("download_url"),
   "auto_delete_after_publish": bool(auto_delete_after_publish),
   "file": refreshed,
  }
 finally:
  shutil.rmtree(tmp_dir, ignore_errors=True)


@router.post("/api/v1/files/stitch-videos")
async def api_v1_stitch_videos_from_urls(request: Request):
 """
 Internal API v1 endpoint for n8n / Automations workflows to download 2..6 remote HTTPS clips,
 stitch them sequentially via FFmpeg into one MP4, and store the result temporarily in Files Modal.
 """
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  sess = _get_authenticated_dashboard_session(request)
  if not (sess and sess.get("is_admin")):
   return _unauthorized_v1_response()
 try:
  body = await request.json()
 except Exception:
  return JSONResponse({"status": "error", "message": "Invalid JSON body."}, status_code=400)
 if not isinstance(body, dict):
  return JSONResponse({"status": "error", "message": "JSON object expected."}, status_code=400)
 raw_urls = body.get("urls") or body.get("download_urls") or body.get("video_urls") or []
 if not isinstance(raw_urls, list):
  return JSONResponse({"status": "error", "message": "'urls' must be a JSON array of 2 to 6 HTTPS video URLs."}, status_code=400)
 fname_val = str(body.get("filename") or body.get("name") or "").strip()
 notes_val = str(body.get("notes") or "").strip()
 auto_del = bool(body.get("auto_delete_after_publish", False))
 try:
  result = await run_in_threadpool(
   lambda: _stitch_remote_videos_to_files_vault_sync(
    urls=raw_urls,
    filename=fname_val,
    notes=notes_val,
    auto_delete_after_publish=auto_del,
    owner_scope="",
   )
  )
  return result
 except ValueError as ve:
  return JSONResponse({"status": "error", "message": str(ve)}, status_code=400)
 except Exception as exc:
  return JSONResponse({"status": "error", "message": str(exc)}, status_code=502)


@router.delete("/api/v1/files/{file_id}")
async def api_v1_delete_file_by_id(file_id: str, request: Request):
 """
 Internal API v1 endpoint for n8n / Automations workflows to delete a temporary file
 from the Files Modal (and Google Drive) once it has been published.
 """
 key_obj = await run_in_threadpool(lambda: _verify_internal_api_key(request))
 if not key_obj:
  sess = _get_authenticated_dashboard_session(request)
  if not (sess and sess.get("is_admin")):
   return _unauthorized_v1_response()
 res = await run_in_threadpool(lambda: _delete_vault_file_internal(file_id))
 if res.get("status") == "not_found":
  return JSONResponse(res, status_code=404)
 if res.get("status") != "success":
  return JSONResponse(res, status_code=400)
 return res

