import asyncio
import base64
import json
import os
import unittest
from unittest.mock import patch

from starlette.requests import Request

import routers.ai_routes as ai_routes
from services.voice_agent_service import (
    detect_booking_intent,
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
        # Verify .env GEMINI_MODEL was tried first for reasoning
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

        # Non-admin registered session blocked with 403
        with patch(
            "routers.settings_rbac_routes._get_authenticated_dashboard_session",
            return_value={"role": "registered", "is_admin": False, "username": "alice"},
        ):
            r_forbid = asyncio.run(ai_routes.api_voice_status(_make_request("/api/v1/voice/status")))
            self.assertEqual(r_forbid.status_code, 403)

        # Valid Internal API Key succeeds
        with patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1", "name": "Portfolio"}):
            body = asyncio.run(
                ai_routes.api_voice_status(_make_request("/api/v1/voice/status", headers={"X-API-Key": "gb_live_test"}))
            )
            self.assertEqual(body.get("status"), "success")
            self.assertIn("Kore", body.get("available_voices", []))

            # Empty body returns clean 400 JSONResponse
            r_empty = asyncio.run(
                ai_routes.api_voice_turn(
                    _make_request("/api/v1/voice/turn", "POST", {}, headers={"X-API-Key": "gb_live_test"})
                )
            )
            self.assertEqual(r_empty.status_code, 400)


if __name__ == "__main__":
    unittest.main()
