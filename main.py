import os
import re
import sys
import threading
sys.dont_write_bytecode = True
# Ensure UTF-8 console output on Windows PowerShell / CMD so emoji logs never raise UnicodeEncodeError
try:
 sys.stdout.reconfigure(encoding="utf-8", errors="replace")
 sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
 pass
# Pre-bind the listening socket within the first 5ms when launched as `python3 main.py`
# so container process supervisors that probe the port within 1.5s immediately detect the bound port.
_EARLY_SERVER_SOCKET = None
_EXTRA_SERVER_SOCKETS = []
_BOOT_HEALTH_ACTIVE = False
_BOOT_HEALTH_THREAD = None
_BOOTSTRAP_PIP_ONLY = ("--bootstrap-pip" in sys.argv)


def _start_early_http_health_responder():
 global _BOOT_HEALTH_ACTIVE, _BOOT_HEALTH_THREAD
 _socks = [s for s in ([_EARLY_SERVER_SOCKET] + _EXTRA_SERVER_SOCKETS) if s is not None]
 if not _socks or _BOOT_HEALTH_THREAD is not None:
  return
 import select as _select
 _BOOT_HEALTH_ACTIVE = True
 _html_body = (
  b"<!doctype html><html><head><meta charset=\"utf-8\">"
  b"<meta http-equiv=\"refresh\" content=\"2\">"
  b"<title>GlennBot Starting...</title></head>"
  b"<body style=\"margin:0;background:#0a0f1d;color:#e2e8f0;font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;\">"
  b"<div>GlennBot starting up...</div></body></html>"
 )
 _html_headers = (
  b"HTTP/1.1 200 OK\r\n"
  b"Content-Type: text/html; charset=utf-8\r\n"
  b"Cache-Control: no-store, no-cache, must-revalidate\r\n"
  b"Content-Length: " + str(len(_html_body)).encode("ascii") + b"\r\n"
  b"Connection: close\r\n\r\n"
 )
 _json_body = b'{"status":"ok","starting":true,"service":"glennbot-scheduler"}'
 _json_headers = (
  b"HTTP/1.1 200 OK\r\n"
  b"Content-Type: application/json\r\n"
  b"Cache-Control: no-store\r\n"
  b"Content-Length: " + str(len(_json_body)).encode("ascii") + b"\r\n"
  b"Connection: close\r\n\r\n"
 )
 _resp_get_html = _html_headers + _html_body
 _resp_head_html = _html_headers
 _resp_get_json = _json_headers + _json_body

 def _loop():
  while _BOOT_HEALTH_ACTIVE:
   try:
    r_ready, _, _ = _select.select(_socks, [], [], 0.03)
    for r_sock in r_ready:
     if not _BOOT_HEALTH_ACTIVE:
      break
     try:
      conn, _ = r_sock.accept()
      conn.settimeout(0.15)
      _req_head = b""
      try:
       _req_head = conn.recv(1024)
      except Exception:
       pass
      if _req_head.startswith(b"HEAD "):
       conn.sendall(_resp_head_html)
      elif b" /health" in _req_head[:64]:
       conn.sendall(_resp_get_json)
      else:
       conn.sendall(_resp_get_html)
      conn.close()
     except Exception:
      pass
   except Exception:
    pass

 _BOOT_HEALTH_THREAD = threading.Thread(target=_loop, daemon=True)
 _BOOT_HEALTH_THREAD.start()


def _stop_early_http_health_responder():
 global _BOOT_HEALTH_ACTIVE, _BOOT_HEALTH_THREAD
 _BOOT_HEALTH_ACTIVE = False
 if _BOOT_HEALTH_THREAD is not None:
  try:
   _BOOT_HEALTH_THREAD.join(timeout=0.3)
  except Exception:
   pass
  _BOOT_HEALTH_THREAD = None


if __name__ == "__main__" and not _BOOTSTRAP_PIP_ONLY:
 try:
  from dotenv import load_dotenv as _early_load_dotenv
  _early_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), override=True)
 except Exception:
  pass
 try:
  import socket as _socket
  _default_port = 5001 if os.name == "nt" else 3000
  _early_port = int(os.getenv("PORT", _default_port))
  _s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
  _s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
  _s.bind(("0.0.0.0", _early_port))
  _s.listen(2048)
  _s.setblocking(False)
  _EARLY_SERVER_SOCKET = _s
  for _alt_p in (5001, 3000):
   if _alt_p != _early_port:
    try:
     _s_alt = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
     _s_alt.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
     _s_alt.bind(("0.0.0.0", _alt_p))
     _s_alt.listen(2048)
     _s_alt.setblocking(False)
     _EXTRA_SERVER_SOCKETS.append(_s_alt)
    except Exception:
     pass
  _start_early_http_health_responder()
 except Exception:
  _EARLY_SERVER_SOCKET = None
try:
 import uvicorn
 import fastapi
 import cloudinary
 import sqlalchemy
 import apscheduler
 import dotenv
 import jinja2
 import requests
 import pytz
 import openpyxl
 import xlrd
except ImportError:
 import glob
 import shutil
 import subprocess
 import time as _boot_time
 import urllib.request
 os.environ["PIP_BREAK_SYSTEM_PACKAGES"] = "1"
 os.environ["PIP_ROOT_USER_ACTION"] = "ignore"
 for _em_file in glob.glob("/usr/lib/python*/EXTERNALLY-MANAGED"):
  try:
   os.remove(_em_file)
  except Exception:
   pass
 _has_pip = False
 try:
  import pip as _pip_mod
  _has_pip = True
 except ImportError:
  _has_pip = False
 if not _has_pip or not shutil.which("pip3"):
  _get_pip_ok = False
  for _attempt in range(3):
   try:
    with urllib.request.urlopen("https://bootstrap.pypa.io/get-pip.py", timeout=20) as _resp:
     with open("/tmp/get-pip.py", "wb") as _gp_f:
      _gp_f.write(_resp.read())
    _get_pip_ok = True
    break
   except Exception:
    _boot_time.sleep(2 * (_attempt + 1))
  if _get_pip_ok:
   subprocess.run(
   [sys.executable, "/tmp/get-pip.py", "-q", "--no-cache-dir", "--root-user-action=ignore", "--break-system-packages"],
   stdout=subprocess.DEVNULL,
   stderr=subprocess.DEVNULL,
   check=False
   )
  for _pip_bin in ("/usr/bin/pip3", "/usr/bin/pip", "/usr/local/bin/pip3", "/usr/local/bin/pip"):
   try:
    with open(_pip_bin, "w", encoding="utf-8") as _pf:
     _pf.write('#!/bin/sh\nPIP_BREAK_SYSTEM_PACKAGES=1 PIP_ROOT_USER_ACTION=ignore PIP_QUIET=1 exec python3 -m pip "$@"\n')
    os.chmod(_pip_bin, 0o755)
   except Exception:
    pass
 _req_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
 if not os.path.exists(_req_path):
  _req_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core", "requirements.txt")
 if os.path.exists(_req_path):
  subprocess.run(
  [sys.executable, "-m", "pip", "install", "-q", "--no-cache-dir", "--prefer-binary", "--root-user-action=ignore", "--break-system-packages", "-r", _req_path],
  stdout=subprocess.DEVNULL,
  stderr=subprocess.DEVNULL,
  check=False
  )
 else:
  subprocess.run(
  [
  sys.executable, "-m", "pip", "install", "-q", "--no-cache-dir", "--prefer-binary", "--root-user-action=ignore", "--break-system-packages",
  "fastapi>=0.110.0", "uvicorn[standard]>=0.29.0", "jinja2>=3.1.3", "aiofiles>=23.2.1",
  "python-multipart>=0.0.9", "pydantic>=2.6.0", "python-dotenv>=1.0.1", "apscheduler>=3.10.4",
  "sqlalchemy>=2.0.28", "psycopg[binary]>=3.1.18", "cloudinary>=1.39.1", "requests>=2.31.0",
  "urllib3>=2.2.1", "pytz>=2024.1", "anyio>=4.3.0", "openpyxl>=3.1.2", "xlrd>=2.0.1"
  ],
  stdout=subprocess.DEVNULL,
  stderr=subprocess.DEVNULL,
  check=False
  )
 import uvicorn
if _BOOTSTRAP_PIP_ONLY:
 sys.exit(0)
import cloudinary
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
# --- APSCHEDULER SQLALCHEMY JOBSTORE COMPATIBILITY ---
# Ensures jobs persisted in PostgreSQL/Supabase under "main:post_to_*" or "main:cleanup_*"
# always resolve cleanly to this module even when launched as "uvicorn main:app".
sys.modules.setdefault("main", sys.modules[__name__])
from core.config import (
BASE_DIR,
DEFAULT_LOCAL_PORT,
LOCAL_DEVICE_URL,
PUBLIC_APP_URL,
NGROK_PUBLIC_URL,
WEBHOOK_VERIFY_TOKEN,
CLOUDINARY_CLOUD_NAME,
CLOUDINARY_API_KEY,
CLOUDINARY_API_SECRET,
HTTP_SESSION,
BG_SYNC_EXECUTOR,
get_dynamic_base_url,
_is_localhost_origin,
)
from core.database import (
db_engine,
init_records_db,
scheduler,
cleanup_old_records,
)
from services.gdrive_service import (
is_gdrive_authorized,
gdrive_get_access_token,
upload_media_to_gdrive,
delete_media_from_gdrive,
)
from services.cloudinary_service import (
CLOUDINARY_COMMENTS_STORE,
CLOUDINARY_MESSAGES_STORE,
load_external_keys_from_cloudinary,
sync_external_keys_to_cloudinary,
load_comments_store_from_cloudinary,
save_comments_store_to_cloudinary,
save_comments_store_async,
load_messages_store_from_cloudinary,
save_messages_store_to_cloudinary,
save_messages_store_async,
cleanup_cloudinary,
)
from services.zernio_service import (
post_via_zernio,
post_to_facebook,
post_to_instagram,
post_to_tiktok,
post_to_youtube,
)
from services.ai_service import (
AskAIRequest,
_perform_free_web_search_for_ai,
_sanitize_outbound_social_or_email_text,
_execute_glennbot_ask_ai_core,
)
from routers.health import router as health_router
from routers.auth_and_keys import router as auth_and_keys_router
from routers.scheduler_routes import (
router as scheduler_router,
_trigger_background_analytics_sync,
_internal_api_admin_rbac_middleware,
_startup_recover_recent_activity,
)
from routers.comments_routes import router as comments_router
from routers.messages_routes import router as messages_router
from routers.sms_routes import router as sms_router
from routers.webhooks_routes import router as webhooks_router
from routers.comment_actions_routes import router as comment_actions_router
from routers.analytics_routes import router as analytics_router
from routers.email_accounts_routes import router as email_accounts_router
from routers.email_send_webhooks_routes import router as email_send_webhooks_router
from routers.contacts_routes import router as contacts_router
from routers.internal_api_routes import router as internal_api_router
from routers.settings_rbac_routes import (
router as settings_rbac_router,
_get_authenticated_dashboard_session,
)
from routers.automations_routes import router as automations_router
from routers.files_routes import router as files_router
from routers.spreadsheet_routes import router as spreadsheet_router
from routers.calendar_sync_routes import router as calendar_sync_router
from routers.calendar_booking_routes import router as calendar_booking_router
from routers.ai_routes import router as ai_router
from routers.portfolio_email_routes import router as portfolio_email_router
from routers.vapi_routes import router as vapi_router
from routers.triggers_magichour_routes import router as triggers_magichour_router
from routers.excel_portal_routes import router as excel_portal_router
from routers.loom_studio_routes import router as loom_studio_router
# Re-export APScheduler target callables explicitly on module `main`
__all__ = [
"app",
"scheduler",
"db_engine",
"post_to_facebook",
"post_to_instagram",
"post_to_tiktok",
"post_to_youtube",
"cleanup_cloudinary",
"cleanup_old_records",
"save_comments_store_async",
"_trigger_background_analytics_sync",
]
# Configure Cloudinary
cloudinary.config(
cloud_name=CLOUDINARY_CLOUD_NAME,
api_key=CLOUDINARY_API_KEY,
api_secret=CLOUDINARY_API_SECRET,
secure=True
)
# Ensure static and templates directories exist before mounting
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
os.makedirs(os.path.join(STATIC_DIR, "css"), exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, "js"), exist_ok=True)
os.makedirs(os.path.join(TEMPLATES_DIR, "partials"), exist_ok=True)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
app = FastAPI()
app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=5)
app.add_middleware(
CORSMiddleware,
allow_origins=["*"],
allow_credentials=False,
allow_methods=["*"],
allow_headers=["*"],
)
# Mount /static and initialize Jinja2Templates
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
from routers import bind_all_router_globals
bind_all_router_globals(app_instance=app, templates_instance=templates)
@app.on_event("startup")
async def _configure_high_concurrency_threadpool_limiter():
 """
    Configures the AnyIO/Starlette threadpool capacity to 48 concurrent worker threads
    so simultaneous n8n workflows, Gemini AI calls, and dashboard polling never block
    while staying safely within Render's 512MB RAM container limit.
    """
 try:
  import anyio
  limiter = anyio.to_thread.current_default_thread_limiter()
  limiter.total_tokens = 48
 except Exception:
  pass
@app.middleware("http")
async def _dynamic_origin_auto_detect_middleware(request: Request, call_next):
 """
    Automatically tracks the live URL being used to access GlennBot (Localhost, Ngrok, Render, or any host)
    so webhooks, Internal API URLs, and n8n workflows always adapt dynamically without hardcoding.
    Also attaches strong browser Cache-Control headers to versioned /static/* assets so popout windows
    reuse cached JS/CSS instantly.
    """
 try:
  get_dynamic_base_url(request=request, prefer_public=True)
 except Exception:
  pass
 response = await call_next(request)
 if request.url.path.startswith("/static/") and response.status_code == 200:
  v_param = str(request.query_params.get("v") or "")
  if "_hr_" in v_param:
   response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
  elif v_param:
   response.headers.setdefault("Cache-Control", "public, max-age=604800")
  else:
   response.headers.setdefault("Cache-Control", "public, max-age=3600")
 return response
@app.middleware("http")
async def _admin_rbac_middleware_entry(request: Request, call_next):
 """
    Strictly restricts all '/api/internal-api/*' GUI & AI Workflow Architect routes
    to the Administrator account (glennardtasico@gmail.com).
    """
 return await _internal_api_admin_rbac_middleware(request, call_next)
# --- HOME PAGE (JINJA2 TEMPLATES) & STATIC ROOT ASSETS ---
_INDEX_HTML_CACHE = {"mtime": 0.0, "content": ""}
_ALL_DASHBOARD_VIEWS = [
 "scheduler", "calendar", "queue", "messages", "comments", "analytics",
 "email", "calls", "contacts", "files", "spreadsheet", "automations",
 "triggers", "postgresql", "logs",
]
_ALL_DASHBOARD_MODALS = [
 "auth_api_n8n", "post_social_calendar", "meetings_email_crm_sms",
]
_ALL_DASHBOARD_SCRIPTS = [
 "timezone_utils", "app_core", "app_calendar_queue", "app_comments_inbox",
 "app_post_media", "app_accounts_analytics", "app_email", "app_contacts_crm",
 "app_internal_api_n8n", "app_spreadsheet_formulas", "app_files_sheets_sms",
 "app_automations", "app_vapi_calls", "app_triggers",
]


def _resolve_popout_render_profile(popout_mode: str, tab: str = "") -> dict:
 """
    Returns the full set of HTML view partials, modal partials, and JS bundles so reverse
    proxies that cache a single popout HTML shell across tabs (e.g., Portfolio /glennbot-popout)
    always have every view/modal/script available. Performance gains come safely from
    GZipMiddleware compression, versioned static Cache-Control headers, and non-blocking
    popout auth/settings boot.
    """
 return {
  "lean": False,
  "views": list(_ALL_DASHBOARD_VIEWS),
  "modals": list(_ALL_DASHBOARD_MODALS),
  "scripts": list(_ALL_DASHBOARD_SCRIPTS),
  "include_messages_delete_modal": False,
 }


def _build_home_auth_template_context(request: Request) -> dict:
 """
    Inspects the incoming request's signed session cookie/header on the server
    so already-authenticated tabs and Expanded Views (?popout_mode=...) render
    with the login gate hidden on first paint without exposing any secret tokens.
    """
 sess = None
 try:
  sess = _get_authenticated_dashboard_session(request)
 except Exception:
  sess = None
 popout_mode = str(request.query_params.get("popout_mode") or "").strip()
 popout_tab = str(request.query_params.get("tab") or "").strip()
 is_popout = bool(popout_mode)
 popout_profile = _resolve_popout_render_profile(popout_mode, popout_tab)
 safe_user = None
 if isinstance(sess, dict):
  is_adm = bool(sess.get("is_admin"))
  role_val = str(sess.get("role") or "client")
  safe_user = {
  "role": role_val,
  "is_admin": is_adm,
  "is_registered_user": bool(sess.get("is_registered_user") or role_val == "registered"),
  "can_access_internal_api": bool(sess.get("can_access_internal_api") if "can_access_internal_api" in sess else is_adm),
  "can_access_logs": bool(sess.get("can_access_logs") if "can_access_logs" in sess else is_adm),
  "can_edit_automations": bool(sess.get("can_edit_automations") if "can_edit_automations" in sess else is_adm),
  "drive_subfolder": str(sess.get("drive_subfolder") or ""),
  "user_id": str(sess.get("user_id") or ""),
  "email": str(sess.get("email") or ""),
  "first_name": str(sess.get("first_name") or ""),
  "last_name": str(sess.get("last_name") or ""),
  "display_name": str(sess.get("display_name") or ""),
  }
 raw_hard_reload = str(request.query_params.get("_hard_reload") or "").strip()
 clean_hard_reload = re.sub(r"[^0-9A-Za-z]", "", raw_hard_reload)[:24]
 hard_reload_bust = f"_hr_{clean_hard_reload}" if clean_hard_reload else ""
 return {
 "request": request,
 "initial_auth_authenticated": bool(safe_user),
 "initial_is_popout": is_popout,
 "initial_auth_user": safe_user,
 "hard_reload_bust": hard_reload_bust,
 "popout_lean_mode": popout_profile["lean"],
 "popout_views": popout_profile["views"],
 "popout_modals": popout_profile["modals"],
 "popout_scripts": popout_profile["scripts"],
 "popout_include_messages_delete_modal": popout_profile["include_messages_delete_modal"],
 }
@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def home(request: Request):
 if request.method == "HEAD":
  return HTMLResponse(content="", status_code=200)
 template_index_path = os.path.join(TEMPLATES_DIR, "index.html")
 if os.path.exists(template_index_path):
  ctx = _build_home_auth_template_context(request)
  try:
   resp = templates.TemplateResponse(
   request=request,
   name="index.html",
   context=ctx
   )
  except TypeError:
   resp = templates.TemplateResponse("index.html", ctx)
  resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
  resp.headers["Pragma"] = "no-cache"
  resp.headers["Expires"] = "0"
  return resp
 # Fallback to root index.html if templates/index.html is not yet generated
 html_path = os.path.join(BASE_DIR, "index.html")
 try:
  mtime = os.path.getmtime(html_path)
  if not _INDEX_HTML_CACHE["content"] or mtime != _INDEX_HTML_CACHE["mtime"]:
   with open(html_path, "r", encoding="utf-8") as f:
    _INDEX_HTML_CACHE["content"] = f.read()
   _INDEX_HTML_CACHE["mtime"] = mtime
  return HTMLResponse(content=_INDEX_HTML_CACHE["content"])
 except Exception:
  return HTMLResponse(content="<h1>GlennBot Automations</h1>", status_code=200)
@app.get("/Profile Picture.jfif")
def get_logo():
 logo_path = os.path.join(BASE_DIR, "Profile Picture.jfif")
 return FileResponse(logo_path) if os.path.exists(logo_path) else {"error": "No Logo"}
@app.get("/coin.mp3")
@app.get("/api/sound/coin.mp3")
def get_notification_sound():
 for candidate in ("coin.mp3", "Coin.mp3", "COIN.MP3", "assets/coin.mp3", "static/coin.mp3"):
  sound_path = os.path.join(BASE_DIR, candidate)
  if os.path.exists(sound_path):
   return FileResponse(
   sound_path,
   media_type="audio/mpeg",
   headers={"Cache-Control": "public, max-age=3600", "Accept-Ranges": "bytes"}
   )
 return PlainTextResponse("coin.mp3 not found in repository root", status_code=404)
# --- MOUNT ALL MODULAR FASTAPI ROUTERS ---
app.include_router(health_router)
app.include_router(auth_and_keys_router)
app.include_router(scheduler_router)
app.include_router(comments_router)
app.include_router(messages_router)
app.include_router(sms_router)
app.include_router(webhooks_router)
app.include_router(comment_actions_router)
app.include_router(analytics_router)
app.include_router(email_accounts_router)
app.include_router(email_send_webhooks_router)
app.include_router(contacts_router)
app.include_router(internal_api_router)
app.include_router(settings_rbac_router)
app.include_router(automations_router)
app.include_router(files_router)
app.include_router(spreadsheet_router)
app.include_router(calendar_sync_router)
app.include_router(calendar_booking_router)
app.include_router(ai_router)
app.include_router(portfolio_email_router)
app.include_router(vapi_router)
app.include_router(triggers_magichour_router)
app.include_router(excel_portal_router)
app.include_router(loom_studio_router)
# Ensure APScheduler and continuous background poller start non-blockingly once server binds
def _backfill_all_kv_states_to_db_once() -> None:
 """
 Ensures all 11 legacy Cloudinary JSON config/state stores are backfilled into
 PostgreSQL (`glennbot_kv_state`) on startup so a subsequent `pg_dump` captures
 100% of app configuration and state without requiring every modal to be opened.
 """
 if not (CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET):
  return
 try:
  from core.database import db_list_kv_state_keys
  existing_keys = set(db_list_kv_state_keys())
 except Exception:
  existing_keys = set()
 from services.cloudinary_service import (
  load_registered_user_ext_keys_store,
  load_external_keys_from_cloudinary,
  load_comments_store_from_cloudinary,
  load_messages_store_from_cloudinary,
 )
 from services.gdrive_service import _load_gdrive_auth_store
 from routers.sms_routes import _load_textbee_config_from_cloudinary
 from routers.settings_rbac_routes import _load_user_settings_profiles_store
 from routers.files_routes import _load_files_vault_store
 from routers.spreadsheet_routes import _load_spreadsheets_store
 from routers.automations_routes import (
  _load_automations_canvas_state,
  _load_paypal_backend_config,
 )
 from routers.email_accounts_routes import _load_email_hub_state
 from routers.internal_api_routes import _load_internal_api_state
 loaders = [
  ("automations_canvas_workflows_v1", _load_automations_canvas_state),
  ("paypal_config_v1", _load_paypal_backend_config),
  ("user_settings_profiles_v1", _load_user_settings_profiles_store),
  ("files_vault_v1", _load_files_vault_store),
  ("spreadsheets_store_v1", _load_spreadsheets_store),
  ("textbee_sms_config_v1", _load_textbee_config_from_cloudinary),
  ("google_drive_oauth_token_v1", _load_gdrive_auth_store),
  ("zernio_api_keys_v1", load_external_keys_from_cloudinary),
  ("registered_user_external_keys_v1", load_registered_user_ext_keys_store),
  ("comments_notifications_v1", load_comments_store_from_cloudinary),
  ("messages_inbox_v1", load_messages_store_from_cloudinary),
  ("email_hub_meta_v1", _load_email_hub_state),
  ("internal_api_meta_v1", _load_internal_api_state),
 ]
 backfilled = 0
 for state_key, loader_fn in loaders:
  if state_key in existing_keys:
   continue
  try:
   loader_fn()
   backfilled += 1
  except Exception:
   pass
 if backfilled:
  print(f"[DB KV State] Startup backfill checked {backfilled} missing state store(s) into PostgreSQL.")
def _start_scheduler_and_recovery_bg():
 try:
  init_records_db()
 except Exception:
  pass
 try:
  _backfill_all_kv_states_to_db_once()
 except Exception:
  pass
 try:
  from routers.spreadsheet_routes import _load_spreadsheets_store
  from services.rag_vector_service import schedule_sync_script_workbook_to_rag
  _wbs_boot = (_load_spreadsheets_store() or {}).get("workbooks") or []
  for _wb_b in _wbs_boot:
   _wb_b_nm = str((_wb_b or {}).get("name") or (_wb_b or {}).get("title") or "").strip().lower()
   if _wb_b_nm == "script.xlsx" or _wb_b_nm.startswith("script."):
    schedule_sync_script_workbook_to_rag(_wb_b, delay_seconds=3.0)
    break
 except Exception:
  pass
 try:
  from routers.automations_routes import _load_automations_canvas_state
  from routers.internal_api_routes import _load_internal_api_state
  _load_automations_canvas_state(force_cloud=False)
  _load_internal_api_state(force_cloud=False)
 except Exception as _boot_load_exc:
  print(f"[⚠️ BOOT AUTOMATIONS STATE LOAD WARNING]: {_boot_load_exc}")
 if not scheduler.running:
  try:
   scheduler.start()
  except Exception as _sched_start_exc:
   print(f"[⚠️ APSCHEDULER START WARNING]: {_sched_start_exc}")
 try:
  from routers.automations_routes import sync_all_scheduled_automations_jobs
  sync_all_scheduled_automations_jobs()
 except Exception as _sched_sync_exc:
  print(f"[⚠️ BOOT SCHEDULED AUTOMATIONS SYNC WARNING]: {_sched_sync_exc}")
 _startup_recover_recent_activity()
threading.Thread(target=_start_scheduler_and_recovery_bg, daemon=True).start()
if __name__ == "__main__":
 _default_port = 5001 if os.name == "nt" else 3000
 port = int(os.getenv("PORT", _default_port))
 detected_pub = get_dynamic_base_url(prefer_public=True)
 print("\n" + "=" * 68)
 print("🚀 GLENNBOT AUTOMATIONS SERVER STARTING...")
 if detected_pub and not _is_localhost_origin(detected_pub):
  print(f"   • Primary Browser URL     : {detected_pub}")
  print(f"   • Active Webhook Endpoint : {detected_pub}/api/webhooks/zernio")
  print(f"   • Active Internal API v1  : {detected_pub}/api/v1")
  print(f"   • Local Port Forwarding   : http://localhost:{port}")
 else:
  print(f"   • Local Device Access URL : http://localhost:{port}")
  print(f"   • Active Base API v1      : http://localhost:{port}/api/v1")
 print("=" * 68 + "\n", flush=True)
 _stop_early_http_health_responder()
 if _EARLY_SERVER_SOCKET is not None:
  _uv_config = uvicorn.Config(app, host="0.0.0.0", port=port)
  _uv_server = uvicorn.Server(_uv_config)
  _uv_server.run(sockets=[_EARLY_SERVER_SOCKET] + _EXTRA_SERVER_SOCKETS)
 else:
  uvicorn.run(app, host="0.0.0.0", port=port)
