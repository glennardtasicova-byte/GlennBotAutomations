import os
import sys
import re
import time
import logging
import platform
import threading
import subprocess
from collections import deque
from datetime import datetime
from typing import Dict, Any, List, Optional
from fastapi import APIRouter, Request
from core.config import LOCAL_DEVICE_URL, MANILA_TZ, get_dynamic_base_url

router = APIRouter()

# ==============================================================================
# --- LIVE PYTHON RUNTIME LOGS RING BUFFER (STDOUT / STDERR / LOGGING / SYSTEMD) ---
# ==============================================================================
_PYTHON_LOG_RING_MAX = 1500
_PYTHON_LOG_LOCK = threading.RLock()
_PYTHON_LOG_BUFFER: deque = deque(maxlen=_PYTHON_LOG_RING_MAX)
_PYTHON_LOG_SEQ = 0
_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def _classify_python_log_line(msg: str, default_stream: str = "STDOUT") -> str:
 low = msg.lower()
 if any(k in low for k in ("traceback", "exception", "error:", "[error]", "failed", "critical", "fatal", " 500 ")):
  return "ERROR"
 if any(k in low for k in ("warning", "[warn]", "warn:", "deprecated", "timeout", "retry", " 404 ", " 401 ", " 403 ")):
  return "WARN"
 if any(k in low for k in ("webhook", "n8n", "zernio", "composio", "paypal", "automationscanvas", "payment.completed", "comment.received", "message.received", "email.received")):
  return "WEBHOOK"
 if default_stream == "STDERR" and "info:" not in low:
  return "WARN"
 return "INFO"


def append_python_runtime_log(raw_text: str, source: str = "STDOUT", level_override: str = "") -> None:
 global _PYTHON_LOG_SEQ
 if not raw_text:
  return
 clean = _ANSI_ESCAPE_RE.sub("", str(raw_text)).replace("\r\n", "\n").replace("\r", "\n")
 lines = [ln for ln in clean.split("\n") if ln.strip()]
 if not lines:
  return
# Avoid logging noisy polling requests to /api/python-logs or /api/dashboard/badge-counts itself
 filtered_lines = [ln for ln in lines if "/api/python-logs" not in ln and "/api/v1/python-logs" not in ln and "/api/dashboard/badge-counts" not in ln]
 if not filtered_lines:
  return
 ts_str = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
 with _PYTHON_LOG_LOCK:
  for ln in filtered_lines:
   _PYTHON_LOG_SEQ += 1
   lvl = level_override or _classify_python_log_line(ln, source)
   _PYTHON_LOG_BUFFER.append({
    "id": _PYTHON_LOG_SEQ,
    "timestamp": ts_str,
    "level": lvl,
    "source": source,
    "message": ln[:2000],
   })


class _PythonStreamTee:
 """Intercepts sys.stdout / sys.stderr writes without breaking uvicorn or console output."""
 def __init__(self, orig_stream, stream_name: str):
  self._orig = orig_stream
  self._name = stream_name
  self._partial = ""

 def write(self, data: str):
  res = 0
  try:
   if self._orig is not None:
    res = self._orig.write(data)
  except Exception:
   pass
  try:
   if data:
    combined = self._partial + str(data)
    if "\n" in combined:
     parts = combined.split("\n")
     self._partial = parts[-1]
     completed = "\n".join(parts[:-1])
     if completed.strip():
      append_python_runtime_log(completed, source=self._name)
    else:
     self._partial = combined
     if len(self._partial) > 1200:
      append_python_runtime_log(self._partial, source=self._name)
      self._partial = ""
  except Exception:
   pass
  return res

 def flush(self):
  try:
   if self._orig is not None:
    self._orig.flush()
  except Exception:
   pass

 def isatty(self):
  try:
   return bool(self._orig and self._orig.isatty())
  except Exception:
   return False

 def __getattr__(self, attr):
  return getattr(self._orig, attr)


class _PythonLoggingHandler(logging.Handler):
 def emit(self, record: logging.LogRecord) -> None:
  try:
   msg = self.format(record)
   if not msg or "/api/python-logs" in msg:
    return
   lvl_name = str(record.levelname or "INFO").upper()
   if lvl_name in ("CRITICAL", "FATAL", "ERROR"):
    lvl = "ERROR"
   elif lvl_name in ("WARNING", "WARN"):
    lvl = "WARN"
   else:
    lvl = _classify_python_log_line(msg, "LOGGING")
   append_python_runtime_log(msg, source=record.name or "python", level_override=lvl)
  except Exception:
   pass


def _install_python_runtime_log_capture() -> None:
 if getattr(sys, "_glennbot_log_tee_installed", False):
  return
 sys._glennbot_log_tee_installed = True
 try:
  if not isinstance(sys.stdout, _PythonStreamTee):
   sys.stdout = _PythonStreamTee(sys.stdout, "STDOUT")
  if not isinstance(sys.stderr, _PythonStreamTee):
   sys.stderr = _PythonStreamTee(sys.stderr, "STDERR")
 except Exception:
  pass
 try:
  handler = _PythonLoggingHandler()
  handler.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
  root_logger = logging.getLogger()
  root_logger.addHandler(handler)
  for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi", "apscheduler"):
   lg = logging.getLogger(logger_name)
   lg.addHandler(handler)
 except Exception:
  pass
 append_python_runtime_log(
  f"🚀 GlennBot Python Runtime Logger attached (Python {platform.python_version()} on {platform.system()} {platform.release()})",
  source="SYSTEM",
  level_override="INFO"
 )


_install_python_runtime_log_capture()


def _read_systemd_journal_lines(max_lines: int = 120) -> List[Dict[str, Any]]:
 """On Hetzner VPS (Linux systemd), reads recent journalctl lines for glennbot.service if available."""
 if os.name == "nt":
  return []
 out_items: List[Dict[str, Any]] = []
 try:
  proc = subprocess.run(
   ["journalctl", "-u", "glennbot.service", "-n", str(max(20, min(max_lines, 300))), "--no-pager", "-o", "short-iso"],
   capture_output=True,
   text=True,
   timeout=1.8,
   check=False
  )
  raw_out = (proc.stdout or "").strip()
  if not raw_out or "No entries" in raw_out:
   return []
  for idx, line in enumerate(raw_out.splitlines()):
   ln = _ANSI_ESCAPE_RE.sub("", line).strip()
   if not ln or "/api/python-logs" in ln:
    continue
   parts = ln.split(" ", 3)
   ts_part = parts[0] if parts else ""
   msg_part = parts[3] if len(parts) >= 4 else ln
   out_items.append({
    "id": f"sysd_{idx + 1}",
    "timestamp": ts_part[:19].replace("T", " "),
    "level": _classify_python_log_line(msg_part, "SYSTEMD"),
    "source": "systemd",
    "message": msg_part[:2000],
   })
 except Exception:
  return []
 return out_items


@router.get("/api/python-logs")
@router.get("/api/v1/python-logs")
async def api_get_python_runtime_logs(
 limit: int = 400,
 include_journal: bool = True
):
 safe_limit = max(20, min(int(limit or 400), 1500))
 with _PYTHON_LOG_LOCK:
  mem_logs = list(_PYTHON_LOG_BUFFER)
 combined: List[Dict[str, Any]] = []
 if include_journal:
  journal_logs = _read_systemd_journal_lines(max_lines=min(200, safe_limit))
  if journal_logs:
   seen_msgs = {str(item.get("message") or "").strip() for item in mem_logs}
   for j_item in journal_logs:
    m_txt = str(j_item.get("message") or "").strip()
    if m_txt and m_txt not in seen_msgs:
     combined.append(j_item)
 combined.extend(mem_logs)
 sliced = combined[-safe_limit:]
 counts = {"ALL": len(sliced), "INFO": 0, "WARN": 0, "ERROR": 0, "WEBHOOK": 0}
 for entry in sliced:
  lvl = str(entry.get("level") or "INFO").upper()
  if lvl in counts:
   counts[lvl] += 1
  if lvl != "WEBHOOK" and _classify_python_log_line(str(entry.get("message") or ""), "") == "WEBHOOK":
   counts["WEBHOOK"] += 1
 return {
  "status": "success",
  "python_version": platform.python_version(),
  "platform": f"{platform.system()} {platform.release()}",
  "pid": os.getpid(),
  "total_buffered": len(sliced),
  "counts": counts,
  "synced_at": datetime.now(MANILA_TZ).strftime("%I:%M:%S %p"),
  "logs": sliced,
 }


@router.post("/api/python-logs/clear")
@router.post("/api/v1/python-logs/clear")
async def api_clear_python_runtime_logs():
 with _PYTHON_LOG_LOCK:
  _PYTHON_LOG_BUFFER.clear()
 append_python_runtime_log("🧹 Python runtime log buffer cleared by user.", source="SYSTEM", level_override="INFO")
 return {"status": "success", "message": "Python runtime logs cleared."}


@router.api_route("/health", methods=["GET", "HEAD"])
@router.api_route("/ping", methods=["GET", "HEAD"])
@router.api_route("/api/health", methods=["GET", "HEAD"])
async def health_check(request: Request):
 live_base = get_dynamic_base_url(request=request, prefer_public=True)
 return {
 "status": "ok",
 "service": "glennbot-scheduler",
 "public_url": live_base,
 "local_url": LOCAL_DEVICE_URL,
 "webhook_endpoint": f"{live_base}/api/webhooks/zernio"
 }


def _format_psql_ascii_table(headers: List[str], rows: List[List[Any]]) -> str:
 """Formats rows like PostgreSQL's psql CLI output (clean read-only snapshot)."""
 str_headers = [str(h) for h in headers]
 str_rows = [["" if v is None else str(v) for v in r] for r in rows]
 widths = [len(h) for h in str_headers]
 for r in str_rows:
  for idx, val in enumerate(r):
   if idx < len(widths) and len(val) > widths[idx]:
    widths[idx] = len(val)
 header_line = " " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(str_headers))
 sep_line = "-" + "-+-".join("-" * widths[i] for i in range(len(str_headers))) + "-"
 body_lines = [
  " " + " | ".join(
   (r[i].rjust(widths[i]) if r[i].lstrip("-").isdigit() else r[i].ljust(widths[i]))
   for i in range(len(str_headers))
  )
  for r in str_rows
 ]
 count_label = f"({len(str_rows)} {'row' if len(str_rows) == 1 else 'rows'})"
 return "\n".join([header_line, sep_line, *body_lines, count_label])


def _collect_postgresql_readonly_snapshot() -> Dict[str, Any]:
 """
 Collects a strictly read-only, secret-free snapshot of the active GlennBot database
 (Hetzner PostgreSQL in production, SQLite fallback in local dev).
 Never selects access_token, API keys, passwords, raw payload_json contents, or DB credentials.
 """
 from sqlalchemy import text as _sa_text
 import core.database as _db_mod

 engine = _db_mod.db_engine
 dialect_name = str(getattr(engine.dialect, "name", "unknown") or "unknown").lower()
 is_pg = dialect_name.startswith("postgres")

 tables_rows: List[Dict[str, Any]] = []
 connected_rows: List[Dict[str, Any]] = []
 rag_rows: List[Dict[str, Any]] = []
 kv_rows: List[Dict[str, Any]] = []
 db_version = ""
 db_name = ""
 pgvector_enabled = bool(getattr(_db_mod, "_PGVECTOR_ENABLED", False))

 with engine.connect() as conn:
  if is_pg:
   try:
    ver_row = conn.execute(_sa_text("SELECT version(), current_database()")).first()
    if ver_row:
     db_version = str(ver_row[0] or "").split(",")[0].strip()
     db_name = str(ver_row[1] or "").strip()
   except Exception:
    pass
   try:
    ext_row = conn.execute(_sa_text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first()
    if ext_row:
     pgvector_enabled = True
   except Exception:
    pass
   try:
    res = conn.execute(
     _sa_text(
      "SELECT relname AS table_name, n_live_tup AS approx_rows "
      "FROM pg_stat_user_tables ORDER BY relname"
     )
    ).mappings().all()
    for r in res:
     tables_rows.append({
      "table_name": str(r.get("table_name") or ""),
      "approx_rows": int(r.get("approx_rows") or 0),
     })
   except Exception:
    pass
  else:
   db_version = f"SQLite ({dialect_name})"
   db_name = "local_sqlite"
   try:
    tbl_names = [
     str(r[0])
     for r in conn.execute(
      _sa_text(
       "SELECT name FROM sqlite_master WHERE type='table' "
       "AND name NOT LIKE 'sqlite_%' ORDER BY name"
      )
     ).fetchall()
    ]
    for tname in tbl_names:
     # Validate strict identifier pattern before counting rows
     if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tname):
      continue
     try:
      cnt = conn.execute(_sa_text(f'SELECT COUNT(*) FROM "{tname}"')).scalar() or 0
     except Exception:
      cnt = 0
     tables_rows.append({"table_name": tname, "approx_rows": int(cnt)})
   except Exception:
    pass

  # Connected Accounts (strictly non-secret columns: platform, account_name, account_id)
  try:
   res_acc = conn.execute(
    _sa_text(
     "SELECT platform, account_name, account_id "
     "FROM glennbot_connected_accounts ORDER BY platform, account_name"
    )
   ).mappings().all()
   for r in res_acc:
    connected_rows.append({
     "platform": str(r.get("platform") or ""),
     "account_name": str(r.get("account_name") or ""),
     "account_id": str(r.get("account_id") or ""),
    })
  except Exception:
   pass

  # RAG Chunks count per source_name
  try:
   res_rag = conn.execute(
    _sa_text(
     "SELECT source_name, COUNT(*) AS rag_rows "
     "FROM glennbot_rag_chunks GROUP BY source_name ORDER BY source_name"
    )
   ).mappings().all()
   for r in res_rag:
    rag_rows.append({
     "source_name": str(r.get("source_name") or ""),
     "rag_rows": int(r.get("rag_rows") or 0),
    })
  except Exception:
   pass

  # KV State Store (key, payload byte length, updated_at — never raw payload_json contents)
  try:
   res_kv = conn.execute(
    _sa_text(
     "SELECT state_key, LENGTH(payload_json) AS bytes, updated_at "
     "FROM glennbot_kv_state ORDER BY state_key"
    )
   ).mappings().all()
   for r in res_kv:
    upd = r.get("updated_at")
    upd_str = upd.isoformat() if hasattr(upd, "isoformat") else str(upd or "")
    kv_rows.append({
     "state_key": str(r.get("state_key") or ""),
     "bytes": int(r.get("bytes") or 0),
     "updated_at": upd_str,
    })
  except Exception:
   pass

 terminal_sections = [
  _format_psql_ascii_table(
   ["table_name", "approx_rows"],
   [[r["table_name"], r["approx_rows"]] for r in tables_rows],
  ),
  _format_psql_ascii_table(
   ["platform", "account_name", "account_id"],
   [[r["platform"], r["account_name"], r["account_id"]] for r in connected_rows],
  ),
  _format_psql_ascii_table(
   ["source_name", "rag_rows"],
   [[r["source_name"], r["rag_rows"]] for r in rag_rows],
  ),
  _format_psql_ascii_table(
   ["state_key", "bytes", "updated_at"],
   [[r["state_key"], r["bytes"], r["updated_at"]] for r in kv_rows],
  ),
 ]

 total_rag_chunks = sum(int(r.get("rag_rows") or 0) for r in rag_rows)
 total_kv_bytes = sum(int(r.get("bytes") or 0) for r in kv_rows)
 synced_at = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p PHT")

 return {
  "status": "success",
  "engine": "PostgreSQL" if is_pg else "SQLite (Local Dev)",
  "dialect": dialect_name,
  "db_version": db_version,
  "database_name": db_name,
  "pgvector_enabled": pgvector_enabled,
  "synced_at": synced_at,
  "summary": {
   "table_count": len(tables_rows),
   "connected_accounts_count": len(connected_rows),
   "rag_chunks_count": total_rag_chunks,
   "kv_keys_count": len(kv_rows),
   "kv_total_bytes": total_kv_bytes,
  },
  "tables": tables_rows,
  "connected_accounts": connected_rows,
  "rag_chunks": rag_rows,
  "kv_state": kv_rows,
  "terminal_output": "\n\n".join(terminal_sections),
 }


@router.get("/api/admin/postgresql/inspect")
async def api_get_postgresql_snapshot(request: Request):
 from fastapi.responses import JSONResponse
 from routers.settings_rbac_routes import _get_authenticated_dashboard_session

 sess = _get_authenticated_dashboard_session(request)
 if not sess:
  return JSONResponse(
   status_code=401,
   content={"status": "error", "message": "Authentication required. PostgreSQL Inspector is strictly reserved for the Administrator."},
  )
 if not sess.get("is_admin"):
  return JSONResponse(
   status_code=403,
   content={"status": "error", "message": "Restricted Access: PostgreSQL Inspector is strictly reserved for the Administrator (glennardtasico@gmail.com)."},
  )
 try:
  return _collect_postgresql_readonly_snapshot()
 except Exception as exc:
  return JSONResponse(
   status_code=500,
   content={"status": "error", "message": f"Failed to inspect PostgreSQL database: {exc}"},
  )

