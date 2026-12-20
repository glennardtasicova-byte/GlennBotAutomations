import asyncio
import base64
import json
import os
import unittest
from unittest.mock import patch

from starlette.requests import Request

import routers.ai_routes as ai_routes
import routers.automations_routes as auto_routes
import routers.internal_api_routes as internal_routes
from services.voice_agent_service import (
    detect_booking_intent,
    dispatch_voice_turn_via_workflow,
    execute_voice_agent_turn,
    normalize_voice_name,
    strip_markdown_for_speech,
    wrap_pcm16_to_wav_base64,
)


def _make_request(path: str, method: str = "GET", body_dict=None, headers=None) -> Request:
    raw_body = json.dumps(body_dict).encode("utf-8") if body_dict is not None else b""
    sent = {"done": False}

    async def _receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    raw_headers = [(b"content-type", b"application/json")]
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("utf-8"), str(v).encode("utf-8")))

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, _receive)


class _FakeResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class TestVoiceAgentServiceAndRoutes(unittest.TestCase):
    def test_01_speech_cleaning_booking_intent_and_wav_wrapping(self):
        cleaned = strip_markdown_for_speech(
            "**Hello!** Check https://glennard-tasico.example.com and `n8n`:\n- FastAPI\n- *pgvector*"
        )
        self.assertNotIn("**", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertIn("our live portfolio page", cleaned)
        self.assertIn("FastAPI", cleaned)

        self.assertTrue(detect_booking_intent("Can I book a demo call tomorrow?"))
        self.assertTrue(detect_booking_intent("Gusto ko mag pa-schedule ng meeting"))
        self.assertFalse(detect_booking_intent("What is your tech stack?"))

        self.assertEqual(normalize_voice_name("puck"), "Puck")
        self.assertEqual(normalize_voice_name("unknown_voice"), "Kore")

        # Raw PCM16 -> valid 44-byte RIFF WAVE header
        pcm = b"\x00\x01" * 100
        wav_b64 = wrap_pcm16_to_wav_base64(pcm, sample_rate=24000)
        wav_bytes = base64.b64decode(wav_b64)
        self.assertEqual(wav_bytes[:4], b"RIFF")
        self.assertEqual(wav_bytes[8:12], b"WAVE")
        self.assertEqual(len(wav_bytes), 44 + len(pcm))

        # Already-RIFF WAV bytes must NOT be double-wrapped
        wav_b64_second = wrap_pcm16_to_wav_base64(wav_bytes)
        self.assertEqual(base64.b64decode(wav_b64_second), wav_bytes)

    def test_02_full_voice_turn_audio_stt_rag_reply_tts_and_logging(self):
        calls = []
        fake_wav_bytes = b"RIFF" + (b"\x00" * 4) + b"WAVE" + (b"\x00" * 40)
        fake_wav_b64 = base64.b64encode(fake_wav_bytes).decode("ascii")

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, (json or {}).get("model")))
            if "/interactions" in url and (json or {}).get("model") == "gemini-3.5-transcribe":
                return _FakeResp(200, {"output_text": "Hi, can I book a call to discuss n8n automation?"})
            if ":generateContent" in url:
                return _FakeResp(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": (
                                                "Hi! I would love to help with your **n8n automation** project. "
                                                "You can book a quick discovery slot right on our calendar anytime."
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                )
            if "/interactions" in url and (json or {}).get("model") == "gemini-3.8-flash-lite-tts":
                return _FakeResp(200, {"output_audio": {"data": fake_wav_b64, "mime_type": "audio/wav"}})
            return _FakeResp(404, {"error": {"message": "not found"}})

        logged_rows = []

        def fake_log(sess, caller, user_txt, ai_txt):
            logged_rows.append((sess, caller, user_txt, ai_txt))
            return True

        def fake_rag(query, top_k):
            return (
                [
                    {
                        "row_number": 7,
                        "keywords": "tech stack, n8n, FastAPI",
                        "answer": "Self-Hosted PostgreSQL + pgvector, Python FastAPI, n8n, Gemini AI.",
                        "similarity": 0.91,
                    }
                ],
                "pgvector_hnsw",
            )

        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-3.5-flash", "GEMINI_API_MODE": ""}, clear=False):
            res = execute_voice_agent_turn(
                audio_base64=base64.b64encode(b"fake-webm-bytes").decode("ascii"),
                audio_mime_type="audio/webm",
                session_id="test_call_01",
                caller_name="Alex Client",
                voice_name="Kore",
                enable_tts=True,
                log_to_conversations=True,
                async_log=False,
                api_key="AIzaFakeTestKey1234567890",
                post_fn=fake_post,
                rag_search_fn=fake_rag,
                log_fn=fake_log,
            )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["stt_model"], "gemini-3.5-transcribe")
        self.assertEqual(res["model_used"], "gemini-3.5-flash")
        self.assertEqual(res["tts_provider"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(res["audio_base64"], fake_wav_b64)
        self.assertNotIn("**", res["reply_text"])
        self.assertTrue(res["wants_booking"])
        self.assertTrue(res["logged_to_conversations"])
        self.assertEqual(len(logged_rows), 1)
        self.assertEqual(logged_rows[0][0], "test_call_01")
        gen_urls = [u for (u, _m) in calls if ":generateContent" in u]
        self.assertTrue(gen_urls and "gemini-3.5-flash:generateContent" in gen_urls[0])

    def test_03_tts_failure_falls_back_gracefully_to_browser_speech(self):
        def fake_post(url, headers=None, json=None, timeout=None):
            if ":generateContent" in url and "tts" not in url:
                return _FakeResp(
                    200,
                    {"candidates": [{"content": {"parts": [{"text": "Yes, I build n8n and FastAPI workflows."}]}}]},
                )
            return _FakeResp(429, {"error": {"message": "tts quota exceeded"}})

        res = execute_voice_agent_turn(
            transcript="Do you build n8n workflows?",
            enable_tts=True,
            log_to_conversations=False,
            api_key="AIzaFakeTestKey1234567890",
            post_fn=fake_post,
            rag_search_fn=lambda q, k: ([], "pgvector_hnsw"),
        )
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["tts_provider"], "browser_fallback")
        self.assertIsNone(res["audio_base64"])
        self.assertIn("n8n", res["reply_text"])

    def test_04_voice_api_routes_enforce_admin_or_api_key_auth(self):
        # Unauthenticated requests blocked with 401
        r_status_unauth = asyncio.run(ai_routes.api_voice_status(_make_request("/api/v1/voice/status")))
        self.assertEqual(r_status_unauth.status_code, 401)

        r_turn_unauth = asyncio.run(
            ai_routes.api_voice_turn(_make_request("/api/v1/voice/turn", "POST", {"transcript": "hello"}))
        )
        self.assertEqual(r_turn_unauth.status_code, 401)

        r_stt_unauth = asyncio.run(
            ai_routes.api_voice_transcribe(_make_request("/api/v1/voice/transcribe", "POST", {"transcript": "hi"}))
        )
        self.assertEqual(r_stt_unauth.status_code, 401)

        r_tts_unauth = asyncio.run(
            ai_routes.api_voice_synthesize(_make_request("/api/v1/voice/synthesize", "POST", {"reply_text": "hi"}))
        )
        self.assertEqual(r_tts_unauth.status_code, 401)

        # Non-admin registered session blocked with 403
        with patch(
            "routers.settings_rbac_routes._get_authenticated_dashboard_session",
            return_value={"role": "registered", "is_admin": False, "username": "alice"},
        ):
            r_forbid = asyncio.run(ai_routes.api_voice_status(_make_request("/api/v1/voice/status")))
            self.assertEqual(r_forbid.status_code, 403)

        # Valid Internal API Key succeeds on status + atomic transcribe pass-through; empty turn -> 400
        with patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1", "name": "Portfolio"}):
            body = asyncio.run(
                ai_routes.api_voice_status(_make_request("/api/v1/voice/status", headers={"X-API-Key": "gb_live_test"}))
            )
            self.assertEqual(body.get("status"), "success")
            self.assertEqual(body.get("event_type"), "voice.received")
            self.assertIn("Kore", body.get("available_voices", []))

            stt_ok = asyncio.run(
                ai_routes.api_voice_transcribe(
                    _make_request("/api/v1/voice/transcribe", "POST", {"transcript": "Hello voice!"}, headers={"X-API-Key": "gb_live_test"})
                )
            )
            self.assertEqual(stt_ok.get("status"), "success")
            self.assertEqual(stt_ok.get("transcript"), "Hello voice!")

            r_empty = asyncio.run(
                ai_routes.api_voice_turn(
                    _make_request("/api/v1/voice/turn", "POST", {}, headers={"X-API-Key": "gb_live_test"})
                )
            )
            self.assertEqual(r_empty.status_code, 400)

    def test_05_voice_workflow_json_detection_slot_and_native_automations_modal_execution(self):
        wf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json",
        )
        self.assertTrue(os.path.isfile(wf_path), "Standalone Voice Call workflow JSON must exist at repo root.")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        # 1. Verify analyzer detects strictly voice.received (never email/message/comment/batch/payment)
        analysis = internal_routes._analyze_n8n_workflow_json(wf_json)
        self.assertEqual(analysis["webhook_path"], "glennbot-automations-voice-call-ai-agent")
        self.assertTrue(analysis["events"].get("voice.received"))
        self.assertFalse(analysis["events"].get("email.received"))
        self.assertFalse(analysis["events"].get("message.received"))
        self.assertFalse(analysis["events"].get("comment.received"))
        self.assertFalse(analysis["events"].get("email.batch"))
        self.assertFalse(analysis["events"].get("payment.completed"))

        # 2. Verify canonical slot & Read-Only Viewer resolution
        self.assertEqual(auto_routes._canonical_automation_slot(wf_json), "glennbot_voice_auto_reply")
        resolved_public = auto_routes._resolve_public_portfolio_workflow_sync("voice")
        self.assertEqual(resolved_public.get("status"), "success")
        self.assertEqual(resolved_public.get("slot"), "voice")
        self.assertEqual(resolved_public.get("nodes_count"), 11)

        # 3. Execute ALL 11 nodes natively via GlennBot Automations Modal engine!
        fake_wav_b64 = base64.b64encode(b"RIFF" + (b"\x00" * 4) + b"WAVE" + (b"\x00" * 32)).decode("ascii")
        appended_rows = []

        def fake_read_sheet(**kwargs):
            return {"status": "success", "rows": [], "cells": {}, "next_empty_row": 2}

        def fake_append_row(body):
            appended_rows.append(body)
            return {"status": "success", "appended_row_number": body.get("row_number") or 2}

        def fake_rag_payload(**kwargs):
            return {
                "status": "success",
                "count": 1,
                "matches": [
                    {
                        "rowNumber": 7,
                        "keywordsRaw": "tech stack, n8n, FastAPI",
                        "answerGuide": "GlennBot uses Python FastAPI, PostgreSQL pgvector, n8n, and Gemini AI.",
                        "similarity": 0.92,
                    }
                ],
                "rows": [],
            }

        def fake_ask_ai(**kwargs):
            return {
                "status": "success",
                "reply": "Hi Alex! I build **n8n**, FastAPI, and pgvector automations, and you can book a demo call right on my portfolio.",
                "model": "gemini-3.5-flash",
            }

        def fake_synth(**kwargs):
            return {
                "status": "success",
                "reply_text": "Hi Alex! I build n8n, FastAPI, and pgvector automations, and you can book a demo call right on my portfolio.",
                "audio_base64": fake_wav_b64,
                "audio_mime_type": "audio/wav",
                "tts_provider": "gemini-3.8-flash-lite-tts",
                "voice_name": kwargs.get("voice_name") or "Kore",
                "wants_booking": True,
            }

        with (
            patch("routers.automations_routes._read_spreadsheet_cells_sync", side_effect=fake_read_sheet),
            patch("routers.automations_routes._append_spreadsheet_row_sync", side_effect=fake_append_row),
            patch("services.rag_vector_service.run_rag_search_payload", side_effect=fake_rag_payload),
            patch("routers.automations_routes._execute_glennbot_ask_ai_core", side_effect=fake_ask_ai),
            patch("services.voice_agent_service.execute_voice_synthesize_tool", side_effect=fake_synth),
        ):
            summary = auto_routes._execute_n8n_workflow_json_natively(
                wf_json,
                event_type="voice.received",
                event_data={
                    "session_id": "call_native_01",
                    "caller_name": "Alex Client",
                    "voice_name": "Kore",
                    "transcript": "What tech stack do you use and can I book a call?",
                    "enable_tts": True,
                    "log_to_conversations": True,
                },
                is_test_run=False,
            )

        self.assertEqual(summary["status"], "success", f"Trace: {summary.get('trace')}")
        self.assertEqual(summary["steps_count"], 11)
        self.assertEqual(len(appended_rows), 2)
        wh_resp = summary.get("webhook_response")
        self.assertIsInstance(wh_resp, dict)
        self.assertEqual(wh_resp.get("status"), "success")
        self.assertEqual(wh_resp.get("session_id"), "call_native_01")
        self.assertEqual(wh_resp.get("audio_base64"), fake_wav_b64)
        self.assertEqual(wh_resp.get("tts_provider"), "gemini-3.8-flash-lite-tts")
        self.assertTrue(wh_resp.get("wants_booking"))
        self.assertEqual(wh_resp.get("rag_match_count"), 1)

    def test_06_pure_json_orchestration_switches_between_automations_modal_n8n_and_paused(self):
        # Case A: Active in Automations Modal
        code_a, body_a = dispatch_voice_turn_via_workflow(
            {"transcript": "Hello", "session_id": "s_auto"},
            automations_exec_fn=lambda evt, data, wait_for_completion=True: [
                {
                    "status": "success",
                    "workflow_name": "Auto reply to Voice Calls (GlennBot Automations)",
                    "execution_id": "exec_1",
                    "webhook_response": {
                        "status": "success",
                        "reply_text": "Answered via Automations Modal!",
                        "tts_provider": "browser_fallback",
                        "wants_booking": False,
                    },
                }
            ],
            n8n_dispatch_fn=lambda evt, data: {"dispatched": False},
        )
        self.assertEqual(code_a, 200)
        self.assertEqual(body_a["orchestrator"], "automations_modal")
        self.assertIn("Automations Modal", body_a["reply_text"])

        # Case B: Paused in Automations Modal -> falls over cleanly to Enabled external n8n webhook!
        code_b, body_b = dispatch_voice_turn_via_workflow(
            {"transcript": "Hello n8n", "session_id": "s_n8n"},
            automations_exec_fn=lambda evt, data, wait_for_completion=True: [],
            n8n_dispatch_fn=lambda evt, data: {
                "dispatched": True,
                "webhook_url": "https://n8n.example.com/webhook/glennbot-automations-voice-call-ai-agent",
                "response_json": {
                    "status": "success",
                    "reply_text": "Answered via external n8n Respond to Webhook!",
                    "tts_provider": "gemini-3.8-flash-lite-tts",
                    "wants_booking": True,
                },
            },
        )
        self.assertEqual(code_b, 200)
        self.assertEqual(body_b["orchestrator"], "n8n")
        self.assertTrue(body_b["wants_booking"])

        # Case C: Paused in BOTH Automations Modal and n8n -> strictly returns 503 workflow_inactive
        code_c, body_c = dispatch_voice_turn_via_workflow(
            {"transcript": "Anyone there?"},
            automations_exec_fn=lambda evt, data, wait_for_completion=True: [],
            n8n_dispatch_fn=lambda evt, data: {"dispatched": False, "reason": "no_active_workflow_url_for_voice.received"},
        )
        self.assertEqual(code_c, 503)
        self.assertEqual(body_c["status"], "workflow_inactive")
        self.assertEqual(body_c["orchestrator"], "none")

    def test_07_real_dispatch_ignores_false_email_batch_key_in_voice_workflow_events(self):
        wf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json",
        )
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        # Simulate the exact DB-saved JSON that had `"email.batch": false` inside workflow_json["events"]
        wf_with_false_batch = json.loads(json.dumps(wf_json))
        wf_with_false_batch["events"]["email.batch"] = False
        wf_with_false_batch["events"]["payment.completed"] = False

        saved_canvas_state = {
            "loaded": True,
            "workflows": [
                {
                    "id": "auto_wf_voice_live_01",
                    "name": "Auto reply to Voice Calls (GlennBot Automations)",
                    "active": True,
                    "events": {"voice.received": True, "email.batch": False},
                    "workflow_json": wf_with_false_batch,
                }
            ],
            "execution_history": [],
        }

        fake_wav_b64 = base64.b64encode(b"RIFF" + (b"\x00" * 4) + b"WAVE" + (b"\x00" * 32)).decode("ascii")

        with (
            patch("routers.automations_routes._load_automations_canvas_state", return_value=saved_canvas_state),
            patch("routers.automations_routes._read_spreadsheet_cells_sync", return_value={"status": "success", "rows": [], "cells": {}, "next_empty_row": 2}),
            patch("routers.automations_routes._append_spreadsheet_row_sync", return_value={"status": "success", "appended_row_number": 2}),
            patch("services.rag_vector_service.run_rag_search_payload", return_value={"status": "success", "count": 1, "matches": [{"rowNumber": 2, "keywordsRaw": "n8n", "answerGuide": "We build n8n workflows.", "similarity": 0.9}], "rows": []}),
            patch("routers.automations_routes._execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": "Hi! I build custom n8n workflows.", "model": "gemini-3.5-flash"}),
            patch("services.voice_agent_service.execute_voice_synthesize_tool", return_value={"status": "success", "reply_text": "Hi! I build custom n8n workflows.", "audio_base64": fake_wav_b64, "audio_mime_type": "audio/wav", "tts_provider": "gemini-3.8-flash-lite-tts", "voice_name": "Kore", "wants_booking": False}),
        ):
            status_code, out = dispatch_voice_turn_via_workflow(
                {"transcript": "What do you build?", "session_id": "real_e2e_01", "caller_name": "Glenn"}
            )
        self.assertEqual(status_code, 200, f"Expected 200 from real Automations Modal dispatch, got {status_code}: {out}")
        self.assertEqual(out.get("orchestrator"), "automations_modal")
        self.assertEqual(out.get("session_id"), "real_e2e_01")
        self.assertEqual(out.get("audio_base64"), fake_wav_b64)

        # Also verify real n8n dispatcher fires on voice.received even when workflow_json.events has email.batch: False!
        class _MockN8nResp:
            status_code = 200
            text = '{"status":"success","reply_text":"Hi from n8n!","wants_booking":false}'

            def json(self):
                return json.loads(self.text)

        orig_n8n_wfs = list(internal_routes.INTERNAL_API_STATE.get("n8n_workflows") or [])
        try:
            internal_routes.INTERNAL_API_STATE["n8n_workflows"] = [
                {
                    "id": "n8n_voice_01",
                    "name": "Auto reply to Voice Calls (GlennBot Automations)",
                    "enabled": True,
                    "webhook_url": "https://n8n.example.test/webhook/glennbot-automations-voice-call-ai-agent",
                    "webhook_path": "glennbot-automations-voice-call-ai-agent",
                    "events": {"voice.received": True, "email.batch": False},
                    "workflow_json": wf_with_false_batch,
                }
            ]
            with (
                patch("routers.internal_api_routes._load_internal_api_state", return_value=internal_routes.INTERNAL_API_STATE),
                patch("routers.internal_api_routes.N8N_HTTP_SESSION.post", return_value=_MockN8nResp()),
                patch("routers.automations_routes._load_automations_canvas_state", return_value={"loaded": True, "workflows": [], "execution_history": []}),
            ):
                code_n8n, out_n8n = dispatch_voice_turn_via_workflow(
                    {"transcript": "Test n8n voice!", "session_id": "real_n8n_01"}
                )
            self.assertEqual(code_n8n, 200, f"Expected 200 from real n8n dispatch, got {code_n8n}: {out_n8n}")
            self.assertEqual(out_n8n.get("orchestrator"), "n8n")
            self.assertEqual(out_n8n.get("reply_text"), "Hi from n8n!")
        finally:
            internal_routes.INTERNAL_API_STATE["n8n_workflows"] = orig_n8n_wfs

    def test_08_auto_injector_preserves_and_auto_heals_voice_stt_and_tts_urls(self):
        wf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json",
        )
        with open(wf_path, "r", encoding="utf-8") as f:
            fresh_wf = json.load(f)

        base_v1 = "https://glennbot.2.29.196.54.sslip.io/api/v1"

        # 1. Fresh workflow injection must keep /voice/transcribe, /voice/synthesize, and /ai/ask distinct
        injected = internal_routes._auto_inject_credentials_into_workflow_json(fresh_wf, base_v1)
        by_name = {n["name"]: (n.get("parameters") or {}).get("url") for n in injected.get("nodes", [])}
        self.assertEqual(by_name["Transcribe Voice Audio (Gemini STT)"], f"{base_v1}/voice/transcribe")
        self.assertEqual(by_name["Synthesize Neural Voice Audio (Gemini TTS)"], f"{base_v1}/voice/synthesize")
        self.assertEqual(by_name["Generate Spoken AI Reply (Gemini)"], f"{base_v1}/ai/ask")

        # 2. Simulate an already-corrupted DB copy where STT & TTS URLs were overwritten to /api/v1/ai/ask
        corrupted = json.loads(json.dumps(fresh_wf))
        for n in corrupted.get("nodes", []):
            if n["name"] in ("Transcribe Voice Audio (Gemini STT)", "Synthesize Neural Voice Audio (Gemini TTS)"):
                n["parameters"]["url"] = f"{base_v1}/ai/ask"

        healed = internal_routes._auto_inject_credentials_into_workflow_json(corrupted, base_v1)
        healed_by_name = {n["name"]: (n.get("parameters") or {}).get("url") for n in healed.get("nodes", [])}
        self.assertEqual(healed_by_name["Transcribe Voice Audio (Gemini STT)"], f"{base_v1}/voice/transcribe")
        self.assertEqual(healed_by_name["Synthesize Neural Voice Audio (Gemini TTS)"], f"{base_v1}/voice/synthesize")
        self.assertEqual(healed_by_name["Generate Spoken AI Reply (Gemini)"], f"{base_v1}/ai/ask")

    def test_09_auto_language_detection_tts_quota_visibility_and_workflow_enrichment(self):
        from services.voice_agent_service import (
            clean_stt_transcript,
            detect_speech_language,
            execute_voice_synthesize_tool,
            get_voice_agent_status,
        )

        # 1. Auto language detection across Tagalog/Taglish, English, Spanish, Japanese + VTT cleanup
        self.assertEqual(detect_speech_language("Hello! Maayos naman ako, salamat sa pagtanong."), ("fil-PH", "Tagalog / Taglish"))
        self.assertEqual(detect_speech_language("Hi! I build custom n8n and FastAPI automations."), ("en-US", "English"))
        self.assertEqual(detect_speech_language("Hola, gracias por preguntar sobre automatizacion!"), ("es-ES", "Spanish"))
        self.assertEqual(detect_speech_language("こんにちは、お手伝いします。"), ("ja-JP", "Japanese"))
        self.assertEqual(clean_stt_transcript("0:01.385 --> 0:02.135 Hello."), "Hello.")

        # 2. Gemini TTS HTTP 429 -> explicit quota exhausted flag, fil-PH speech_lang, and status visibility
        def fake_429_post(url, headers=None, json=None, timeout=None):
            return _FakeResp(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}})

        synth = execute_voice_synthesize_tool(
            reply_text="Hello! Maayos naman ako, salamat sa pagtanong.",
            transcript="Kamusta ka?",
            voice_name="Kore",
            enable_tts=True,
            api_key="AIzaFakeTestKey1234567890",
            post_fn=fake_429_post,
        )
        self.assertEqual(synth["status"], "success")
        self.assertEqual(synth["tts_provider"], "browser_fallback")
        self.assertEqual(synth["speech_lang"], "fil-PH")
        self.assertEqual(synth["detected_language"], "Tagalog / Taglish")
        self.assertTrue(synth["tts_quota_exhausted"])
        self.assertEqual(synth["tts_fallback_reason"], "gemini_tts_quota_exhausted")
        self.assertIn("quota", synth["tts_status_message"].lower())

        # /api/v1/voice/status also surfaces the active quota warning
        st = get_voice_agent_status()
        self.assertTrue(st.get("tts_quota_exhausted"))
        self.assertEqual(st.get("tts_fallback_reason"), "gemini_tts_quota_exhausted")

        # 3. Even if an older already-uploaded JSON doesn't return speech_lang / tts_quota_exhausted,
        #    dispatch_voice_turn_via_workflow auto-enriches them automatically!
        code, enriched = dispatch_voice_turn_via_workflow(
            {"transcript": "Kamusta ka?", "session_id": "s_old_json"},
            automations_exec_fn=lambda evt, data, wait_for_completion=True: [
                {
                    "status": "success",
                    "workflow_name": "Auto reply to Voice Calls (GlennBot Automations)",
                    "execution_id": "exec_old",
                    "webhook_response": {
                        "status": "success",
                        "reply_text": "Maayos naman ako, salamat po!",
                        "tts_provider": "browser_fallback",
                        "audio_base64": None,
                        "wants_booking": False,
                    },
                }
            ],
            n8n_dispatch_fn=lambda evt, data: {"dispatched": False},
        )
        self.assertEqual(code, 200)
        self.assertEqual(enriched["speech_lang"], "fil-PH")
        self.assertEqual(enriched["detected_language"], "Tagalog / Taglish")
        self.assertTrue(enriched["tts_quota_exhausted"])
        self.assertEqual(enriched["tts_fallback_reason"], "gemini_tts_quota_exhausted")


if __name__ == "__main__":
    unittest.main()
