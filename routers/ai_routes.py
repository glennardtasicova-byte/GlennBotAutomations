from typing import Any, Dict
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from services.ai_service import AskAIRequest, _execute_glennbot_ask_ai_core
router = APIRouter()
@router.post("/api/ai/ask")
@router.post("/api/v1/ai/ask")
async def api_ask_ai(request: Request):
 """
    Generate viral social media titles/captions OR answer user questions/comments politely with live internet search using Gemini 3.5 Flash.
    Supports both Create Post GUI (`/api/ai/ask`) and n8n HTTP Request nodes (`/api/v1/ai/ask`).
    Strictly reads GEMINI_API_KEY from .env; never exposes the key to client/GUI.
    """
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 user_topic = str(
 body.get("topic")
 or body.get("prompt")
 or body.get("question")
 or body.get("message")
 or body.get("comment")
 or body.get("query")
 or ""
 ).strip()
 tone_str = str(body.get("tone") or "engaging").strip()
 lang_str = str(body.get("language") or "taglish").strip()
 post_type_str = str(body.get("post_type") or "reels").strip()
 platforms_list = body.get("platforms") if isinstance(body.get("platforms"), list) else None
 use_search = bool(body.get("use_search", True))
 is_v1_route = "/api/v1/" in str(request.url.path or "")
 return await run_in_threadpool(
 lambda: _execute_glennbot_ask_ai_core(
 user_topic=user_topic,
 tone_str=tone_str,
 lang_str=lang_str,
 post_type_str=post_type_str,
 platforms_list=platforms_list,
 force_reply_mode=is_v1_route,
 use_search=use_search
 )
 )


def _require_rag_admin_or_api_key(request: Request):
 """Allows either Master Admin dashboard session or a valid Internal API Key."""
 from fastapi.responses import JSONResponse
 from routers.internal_api_routes import _verify_internal_api_key
 from routers.settings_rbac_routes import _get_authenticated_dashboard_session

 if _verify_internal_api_key(request):
  return None
 sess = _get_authenticated_dashboard_session(request)
 if not sess:
  return JSONResponse(
   status_code=401,
   content={"status": "error", "message": "Authentication required. Sign in as Administrator or supply a valid X-API-Key."},
  )
 if not sess.get("is_admin"):
  return JSONResponse(
   status_code=403,
   content={"status": "error", "message": "Administrator access or Internal API Key required for pgvector RAG management."},
  )
 return None


@router.get("/api/rag/status")
@router.get("/api/v1/rag/status")
async def api_rag_status(request: Request):
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 from services.rag_vector_service import get_rag_vector_status
 return await run_in_threadpool(get_rag_vector_status)


@router.post("/api/rag/sync")
@router.post("/api/v1/rag/sync")
async def api_rag_sync(request: Request):
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 force_reindex = bool(body.get("force_reindex", False))
 sync_gdrive = bool(body.get("sync_gdrive", True))

 def _run_sync_script():
  from routers.spreadsheet_routes import _load_spreadsheets_store, _sync_spreadsheets_with_gdrive_and_vault
  from services.rag_vector_service import sync_script_workbook_to_rag
  if sync_gdrive:
   try:
    wbs, _ = _sync_spreadsheets_with_gdrive_and_vault(force_gdrive_check=True, target_id="Script.xlsx")
   except Exception:
    wbs = (_load_spreadsheets_store() or {}).get("workbooks") or []
  else:
   wbs = (_load_spreadsheets_store() or {}).get("workbooks") or []
  target_wb = None
  for wb in (wbs or []):
   nm = str((wb or {}).get("name") or (wb or {}).get("title") or "").strip().lower()
   if nm == "script.xlsx" or nm.startswith("script."):
    target_wb = wb
    break
  if not target_wb:
   return {"status": "error", "message": "Script.xlsx workbook not found in Spreadsheets store."}
  return sync_script_workbook_to_rag(target_wb, force_reindex=force_reindex)

 return await run_in_threadpool(_run_sync_script)


@router.api_route("/api/v1/rag/search", methods=["POST", "GET"])
@router.api_route("/api/rag/search", methods=["POST", "GET"])
async def api_rag_search(request: Request):
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 body: Dict[str, Any] = {}
 if request.method.upper() != "GET":
  try:
   parsed = await request.json()
   if isinstance(parsed, dict):
    body = parsed
  except Exception:
   body = {}
 qp = request.query_params
 query_text = str(
  body.get("query") or body.get("q") or body.get("text")
  or qp.get("query") or qp.get("q") or qp.get("text") or ""
 ).strip()
 source_name = str(body.get("source_name") or qp.get("source_name") or "Script.xlsx").strip()
 try:
  top_k = max(1, min(int(body.get("top_k", qp.get("top_k", 5))), 25))
 except Exception:
  top_k = 5
 try:
  min_sim = max(0.0, min(float(body.get("min_similarity", qp.get("min_similarity", 0.50))), 1.0))
 except Exception:
  min_sim = 0.50
 raw_inc = body.get("include_rows", qp.get("include_rows", True))
 include_rows = str(raw_inc).strip().lower() not in ("false", "0", "no")
 from services.rag_vector_service import run_rag_search_payload
 return await run_in_threadpool(
  lambda: run_rag_search_payload(
   query_text=query_text,
   source_name=source_name,
   top_k=top_k,
   min_similarity=min_sim,
   include_rows=include_rows,
  )
 )


@router.get("/api/voice/status")
@router.get("/api/v1/voice/status")
async def api_voice_status(request: Request):
 """Returns SYS-02 Live Voice AI Receptionist readiness, RAG status, and available Gemini neural voices."""
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 from services.voice_agent_service import get_voice_agent_status
 return await run_in_threadpool(get_voice_agent_status)


@router.post("/api/voice/transcribe")
@router.post("/api/v1/voice/transcribe")
async def api_voice_transcribe(request: Request):
 """Atomic Voice STT tool endpoint called by Auto Reply to Voice Calls workflow JSON (Automations Modal or n8n)."""
 from fastapi.responses import JSONResponse
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 transcript = str(body.get("transcript") or body.get("text") or body.get("message") or "").strip()
 audio_base64 = str(body.get("audio_base64") or body.get("audio") or "").strip()
 audio_mime_type = str(body.get("audio_mime_type") or body.get("mime_type") or "audio/webm").strip()
 from services.voice_agent_service import execute_voice_transcribe_tool
 try:
  res = await run_in_threadpool(
   lambda: execute_voice_transcribe_tool(
    transcript=transcript,
    audio_base64=audio_base64,
    audio_mime_type=audio_mime_type,
   )
  )
 except ValueError as exc:
  return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
 except Exception as exc:
  return JSONResponse(status_code=502, content={"status": "error", "message": str(exc)})
 if res.get("status") != "success":
  return JSONResponse(status_code=400, content=res)
 return res


@router.post("/api/voice/synthesize")
@router.post("/api/v1/voice/synthesize")
async def api_voice_synthesize(request: Request):
 """Atomic Voice TTS + speech cleanup tool endpoint called by Auto Reply to Voice Calls workflow JSON (Automations Modal or n8n)."""
 from fastapi.responses import JSONResponse
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}
 reply_text = str(body.get("reply_text") or body.get("reply") or body.get("text") or "").strip()
 transcript = str(body.get("transcript") or "").strip()
 voice_name = str(body.get("voice_name") or body.get("voice") or "Kore").strip()
 enable_tts = bool(body.get("enable_tts", True))
 from services.voice_agent_service import execute_voice_synthesize_tool
 try:
  res = await run_in_threadpool(
   lambda: execute_voice_synthesize_tool(
    reply_text=reply_text,
    transcript=transcript,
    voice_name=voice_name,
    enable_tts=enable_tts,
   )
  )
 except ValueError as exc:
  return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
 except Exception as exc:
  return JSONResponse(status_code=502, content={"status": "error", "message": str(exc)})
 if res.get("status") != "success":
  return JSONResponse(status_code=400, content=res)
 return res


@router.post("/api/voice/turn")
@router.post("/api/v1/voice/turn")
async def api_voice_turn(request: Request):
 """Dispatches a `voice.received` event through the active JSON workflow in GlennBot Automations Modal OR external n8n."""
 from fastapi.responses import JSONResponse
 deny = _require_rag_admin_or_api_key(request)
 if deny is not None:
  return deny
 try:
  body = await request.json()
 except Exception:
  body = {}
 if not isinstance(body, dict):
  body = {}

 transcript = str(
  body.get("transcript")
  or body.get("message")
  or body.get("text")
  or body.get("query")
  or ""
 ).strip()
 audio_base64 = str(body.get("audio_base64") or body.get("audio") or "").strip()
 audio_mime_type = str(body.get("audio_mime_type") or body.get("mime_type") or "audio/webm").strip()
 session_id = str(body.get("session_id") or body.get("call_id") or "").strip()
 caller_name = str(body.get("caller_name") or body.get("visitor_name") or "Portfolio Visitor").strip()
 history = body.get("history") if isinstance(body.get("history"), list) else []
 voice_name = str(body.get("voice_name") or body.get("voice") or "Kore").strip()
 enable_tts = bool(body.get("enable_tts", True))
 log_to_conversations = bool(body.get("log_to_conversations", True))

 if not transcript and not audio_base64:
  return JSONResponse(
   status_code=400,
   content={"status": "error", "message": "Provide either 'audio_base64' or 'transcript' for the voice turn."},
  )

 event_payload = {
  "transcript": transcript,
  "audio_base64": audio_base64,
  "audio_mime_type": audio_mime_type,
  "session_id": session_id,
  "caller_name": caller_name,
  "history": history,
  "voice_name": voice_name,
  "enable_tts": enable_tts,
  "log_to_conversations": log_to_conversations,
 }

 from services.voice_agent_service import dispatch_voice_turn_via_workflow
 try:
  status_code, result = await run_in_threadpool(lambda: dispatch_voice_turn_via_workflow(event_payload))
 except Exception as exc:
  return JSONResponse(status_code=502, content={"status": "error", "message": str(exc)})

 if status_code != 200:
  return JSONResponse(status_code=status_code, content=result)
 return result




