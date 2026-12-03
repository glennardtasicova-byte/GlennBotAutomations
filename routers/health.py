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
# Avoid logging noisy polling requests to /api/python-logs itself
 filtered_lines = [ln for ln in lines if "/api/python-logs" not in ln and "/api/v1/python-logs" not in ln]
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
