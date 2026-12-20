import os
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import main as app_main
import routers.settings_rbac_routes as rbac_routes
import routers.vapi_routes as vapi_routes
from tests.test_rbac_3tier_isolation import MiniASGIClient


def _mock_http_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.json.return_value = payload if payload is not None else {}
    return resp


class TestVapiCallsHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MiniASGIClient(app_main.app)
        cfg = rbac_routes._get_live_env_auth_config()
        cls.admin_email = cfg["admin_email"]
        cls.client_uid = cfg["user_id"] or "glennbot_client"

        cls.admin_tok = rbac_routes._create_dashboard_session_token(
            role="admin", user_id=cls.admin_email, email=cls.admin_email, display_name="Master Admin"
        )
        cls.client_tok = rbac_routes._create_dashboard_session_token(
            role="client", user_id=cls.client_uid, email="", display_name="Base Client"
        )
        cls.user_tok = rbac_routes._create_dashboard_session_token(
            role="registered", user_id="vapi_test_user", email="user@example.com", display_name="Test User"
        )

        cls.hdr_admin = {"X-GlennBot-Session": cls.admin_tok}
        cls.hdr_client = {"X-GlennBot-Session": cls.client_tok}
        cls.hdr_user = {"X-GlennBot-Session": cls.user_tok}

    def setUp(self):
        vapi_routes._VAPI_ASSISTANT_CACHE.update({"assistant_id": "", "fetched_at": 0.0, "data": None})

    def test_01_rbac_strictly_admin_only(self):
        for url in ("/api/vapi/config", "/api/vapi/calls", "/api/vapi/calls/call_abc12345"):
            self.assertEqual(self.client.get(url).status_code, 401, f"Unauth must be 401 for {url}")
            self.assertEqual(self.client.get(url, headers=self.hdr_client).status_code, 403, f"Client must be 403 for {url}")
            self.assertEqual(self.client.get(url, headers=self.hdr_user).status_code, 403, f"Registered user must be 403 for {url}")

    def test_02_config_never_exposes_private_key(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_super_secret_should_never_leak",
            "VAPI_PUBLIC_KEY": "pub_safe_browser_key_123",
            "VAPI_ASSISTANT_ID": "asst_1234567890",
        }
        fake_assistant = {
            "id": "asst_1234567890",
            "name": "GlennBot Receptionist",
            "firstMessage": "Hello! Thanks for calling GlennBot Automations.",
            "model": {"provider": "openai", "model": "gpt-4o-mini"},
            "voice": {"provider": "11labs", "voiceId": "rachel"},
        }
        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, fake_assistant)) as mock_get,
        ):
            r = self.client.get("/api/vapi/config?refresh=true", headers=self.hdr_admin)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("priv_super_secret_should_never_leak", r.text)
            body = r.json()
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["public_key"], "pub_safe_browser_key_123")
            self.assertEqual(body["assistant_id"], "asst_1234567890")
            self.assertTrue(body["configured"]["can_fetch_logs"])
            self.assertTrue(body["configured"]["can_start_web_call"])
            self.assertEqual(body["assistant"]["name"], "GlennBot Receptionist")
            self.assertEqual(body["assistant"]["model_name"], "gpt-4o-mini")
            # Confirm private key was sent ONLY server-side in Authorization header
            called_headers = mock_get.call_args.kwargs.get("headers") or {}
            self.assertEqual(called_headers.get("Authorization"), "Bearer priv_super_secret_should_never_leak")

    def test_03_calls_list_normalization_filtering_and_metrics(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_secret_list_test",
            "VAPI_PUBLIC_KEY": "pub_key_test",
            "VAPI_ASSISTANT_ID": "asst_test_1234",
        }
        sample_calls = [
            {
                "id": "call_001_web",
                "type": "webCall",
                "status": "ended",
                "endedReason": "customer-ended-call",
                "startedAt": "2026-12-20T06:00:00Z",
                "endedAt": "2026-12-20T06:01:30Z",
                "cost": 0.045,
                "assistantId": "asst_test_1234",
                "analysis": {"summary": "Asked about automation pricing"},
                "artifact": {
                    "recordingUrl": "https://storage.vapi.ai/recordings/call_001.wav",
                    "transcript": "AI: Hi!\nUser: How much is automation?",
                },
            },
            {
                "id": "call_002_fail",
                "type": "inboundPhoneCall",
                "status": "ended",
                "endedReason": "pipeline-error-openai",
                "startedAt": "2026-12-20T05:00:00Z",
                "endedAt": "2026-12-20T05:00:10Z",
                "cost": 0.005,
                "customer": {"number": "+639171234567", "name": "Juan"},
                "artifact": {
                    "recordingUrl": "javascript:alert(1)",
                },
            },
        ]
        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, sample_calls)),
        ):
            r_all = self.client.get("/api/vapi/calls?limit=25", headers=self.hdr_admin)
            self.assertEqual(r_all.status_code, 200)
            self.assertNotIn("priv_secret_list_test", r_all.text)
            data = r_all.json()
            self.assertEqual(data["total"], 2)
            self.assertEqual(data["calls"][0]["duration_seconds"], 90)
            self.assertEqual(data["calls"][0]["recording_url"], "https://storage.vapi.ai/recordings/call_001.wav")
            # Unsafe javascript: recordingUrl MUST be stripped
            self.assertEqual(data["calls"][1]["recording_url"], "")
            self.assertFalse(data["calls"][1]["has_recording"])
            # Summary metrics
            metrics = data["summary_metrics"]
            self.assertEqual(metrics["total_calls"], 2)
            self.assertEqual(metrics["completed_calls"], 1)
            self.assertEqual(metrics["failed_calls"], 1)
            self.assertEqual(metrics["avg_duration_seconds"], 50)
            self.assertAlmostEqual(metrics["total_cost"], 0.05, places=4)

            # Filter failed only
            r_fail = self.client.get("/api/vapi/calls?status=failed", headers=self.hdr_admin)
            self.assertEqual([c["id"] for c in r_fail.json()["calls"]], ["call_002_fail"])

            # Search filter
            r_search = self.client.get("/api/vapi/calls?search=pricing", headers=self.hdr_admin)
            self.assertEqual([c["id"] for c in r_search.json()["calls"]], ["call_001_web"])

    def test_04_call_detail_validation_and_message_normalization(self):
        fake_env = {"VAPI_PRIVATE_KEY": "priv_secret_detail_test"}
        with patch.dict(os.environ, fake_env, clear=False):
            # Reject invalid/traversal call IDs
            for bad_id in ("ab", "bad..id", "call$inject", "bad%20id"):
                r_bad = self.client.get(f"/api/vapi/calls/{bad_id}", headers=self.hdr_admin)
                self.assertEqual(r_bad.status_code, 400, f"Expected 400 for {bad_id}")

        raw_detail = {
            "id": "call_detail_99",
            "type": "webCall",
            "status": "ended",
            "endedReason": "assistant-ended-call",
            "startedAt": "2026-12-20T06:10:00Z",
            "endedAt": "2026-12-20T06:10:45Z",
            "cost": 0.031,
            "costBreakdown": {"stt": 0.005, "llm": 0.011, "tts": 0.01, "vapi": 0.005, "total": 0.031},
            "analysis": {"summary": "Booked a demo call."},
            "artifact": {
                "recordingUrl": "http://127.0.0.1:8080/internal",
                "stereoRecordingUrl": "https://storage.vapi.ai/stereo/call_detail_99.wav",
                "messages": [
                    {"role": "system", "message": "Secret system prompt must be filtered out"},
                    {"role": "bot", "message": "Hello, how can I help?", "secondsFromStart": 1.2},
                    {"role": "user", "message": "I want a demo.", "secondsFromStart": 4.5},
                ],
            },
        }
        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, raw_detail)),
        ):
            r = self.client.get("/api/vapi/calls/call_detail_99", headers=self.hdr_admin)
            self.assertEqual(r.status_code, 200)
            call = r.json()["call"]
            self.assertEqual(call["duration_seconds"], 45)
            # Localhost HTTP URL stripped, valid HTTPS stereo URL preserved
            self.assertEqual(call["recording_url"], "")
            self.assertEqual(call["stereo_recording_url"], "https://storage.vapi.ai/stereo/call_detail_99.wav")
            # System prompt excluded from messages
            self.assertEqual(len(call["messages"]), 2)
            self.assertEqual(call["messages"][0]["role"], "assistant")
            self.assertEqual(call["messages"][1]["role"], "user")
            self.assertNotIn("Secret system prompt", r.text)

    def test_05_unconfigured_env_returns_clean_status(self):
        with patch.dict(os.environ, {"VAPI_PRIVATE_KEY": "", "VAPI_PUBLIC_KEY": "", "VAPI_ASSISTANT_ID": ""}, clear=False):
            r = self.client.get("/api/vapi/calls", headers=self.hdr_admin)
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(body["status"], "unconfigured")
            self.assertEqual(body["calls"], [])

    def test_06_templates_and_frontend_wiring_present_with_zero_hardcoded_secrets(self):
        with open(os.path.join(ROOT_DIR, "templates", "partials", "header_nav.html"), "r", encoding="utf-8") as f:
            nav_html = f.read()
        with open(os.path.join(ROOT_DIR, "templates", "partials", "view_calls.html"), "r", encoding="utf-8") as f:
            view_html = f.read()
        with open(os.path.join(ROOT_DIR, "templates", "index.html"), "r", encoding="utf-8") as f:
            index_html = f.read()
        with open(os.path.join(ROOT_DIR, "static", "js", "app_vapi_calls.js"), "r", encoding="utf-8") as f:
            js_src = f.read()

        self.assertIn('id="tab-btn-calls"', nav_html)
        self.assertIn("switchTab('calls')", nav_html)
        self.assertIn('id="view-calls"', view_html)
        self.assertIn('id="calls-provider-tab-vapi"', view_html)
        self.assertIn('id="vapi-call-start-btn"', view_html)
        self.assertIn('id="vapi-calls-tbody"', view_html)
        self.assertIn('id="vapi-subtab-prompt"', view_html)
        self.assertIn('id="vapi-prompt-system"', view_html)
        self.assertIn('id="vapi-sync-script-merge-btn"', view_html)
        self.assertIn('id="vapi-prompt-save-btn"', view_html)
        self.assertIn("partials/view_calls.html", index_html)
        self.assertIn("/static/js/app_vapi_calls.js", index_html)
        self.assertIn("@vapi-ai/web", js_src)
        self.assertIn("syncScriptXlsxIntoVapiPrompt", js_src)
        self.assertIn("saveVapiAssistantPrompt", js_src)

        # Verify no hardcoded VAPI keys exist in source files
        for rel_path in (
            "routers/vapi_routes.py",
            "static/js/app_vapi_calls.js",
            "templates/partials/view_calls.html",
            ".env.example",
        ):
            with open(os.path.join(ROOT_DIR, rel_path), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("9c62a40e-baa9-4032-aa2d-c57125ee8ea3", content)
            self.assertNotIn("b6989bbc-97dc-48eb-9bcd-0b711157e739", content)
            self.assertNotIn("0047607f-bdec-42f6-a14a-303adfdeb8ce", content)

    def test_07_prompt_and_script_endpoints_admin_only_rbac(self):
        for url in ("/api/vapi/assistant", "/api/vapi/script-prompt"):
            self.assertEqual(self.client.get(url).status_code, 401, f"Unauth GET must be 401 for {url}")
            self.assertEqual(self.client.get(url, headers=self.hdr_client).status_code, 403, f"Client GET must be 403 for {url}")
            self.assertEqual(self.client.get(url, headers=self.hdr_user).status_code, 403, f"User GET must be 403 for {url}")

        payload = {"system_prompt": "Test prompt"}
        self.assertEqual(self.client.request("PATCH", "/api/vapi/assistant", json=payload).status_code, 401)
        self.assertEqual(self.client.request("PATCH", "/api/vapi/assistant", headers=self.hdr_client, json=payload).status_code, 403)
        self.assertEqual(self.client.request("PATCH", "/api/vapi/assistant", headers=self.hdr_user, json=payload).status_code, 403)

    def test_08_get_assistant_prompt_and_script_xlsx_block(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_prompt_secret_never_leak",
            "VAPI_PUBLIC_KEY": "pub_key_prompt_test",
            "VAPI_ASSISTANT_ID": "asst_prompt_9999",
        }
        fake_assistant = {
            "id": "asst_prompt_9999",
            "name": "GlennBot Voice Agent",
            "firstMessage": "Kumusta! Welcome to GlennBot Automations.",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "temperature": 0.4,
                "messages": [
                    {"role": "system", "content": "You are GlennBot Voice Agent. Be concise."},
                ],
            },
            "voice": {"provider": "11labs", "voiceId": "rachel"},
        }
        sample_rows = [
            {"keywords": "pricing, packages", "answer": "Starter automation starts at PHP 15,000."},
            {"keywords": "hours, availability", "answer": "Monday to Saturday, 9 AM to 6 PM PHT."},
        ]

        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, fake_assistant)),
            patch.object(vapi_routes, "_load_live_script_xlsx_rows", return_value=sample_rows),
        ):
            r_asst = self.client.get("/api/vapi/assistant", headers=self.hdr_admin)
            self.assertEqual(r_asst.status_code, 200)
            self.assertNotIn("priv_prompt_secret_never_leak", r_asst.text)
            body = r_asst.json()
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["assistant"]["first_message"], "Kumusta! Welcome to GlennBot Automations.")
            self.assertEqual(body["assistant"]["system_prompt"], "You are GlennBot Voice Agent. Be concise.")
            self.assertEqual(body["script_rows_count"], 2)

            r_script = self.client.get("/api/vapi/script-prompt", headers=self.hdr_admin)
            self.assertEqual(r_script.status_code, 200)
            sbody = r_script.json()
            self.assertEqual(sbody["status"], "success")
            self.assertEqual(sbody["rows_count"], 2)
            self.assertIn(vapi_routes._SCRIPT_BLOCK_START, sbody["knowledge_block"])
            self.assertIn(vapi_routes._SCRIPT_BLOCK_END, sbody["knowledge_block"])
            self.assertIn("Starter automation starts at PHP 15,000.", sbody["knowledge_block"])
            self.assertIn("Voice Call Rules:", sbody["template_prompt"])

    def test_09_merge_script_block_hybrid_preserves_custom_rules(self):
        block_v1 = vapi_routes._format_script_xlsx_knowledge_block([
            {"keywords": "pricing", "answer": "Old price 10k"},
        ])
        block_v2 = vapi_routes._format_script_xlsx_knowledge_block([
            {"keywords": "pricing", "answer": "New price 15k"},
        ])

        # 1. Append when markers are not present
        custom_intro = "Custom Persona: Always greet warmly in Taglish."
        merged_1 = vapi_routes._merge_script_block_into_prompt(custom_intro, block_v1, mode="merge")
        self.assertTrue(merged_1.startswith(custom_intro))
        self.assertIn("Old price 10k", merged_1)

        # 2. In-place replace when markers exist without duplicating or losing custom suffix
        with_suffix = f"{merged_1}\n\nClosing Rule: Always ask for the caller's name."
        merged_2 = vapi_routes._merge_script_block_into_prompt(with_suffix, block_v2, mode="merge")
        self.assertIn(custom_intro, merged_2)
        self.assertIn("New price 15k", merged_2)
        self.assertNotIn("Old price 10k", merged_2)
        self.assertIn("Closing Rule: Always ask for the caller's name.", merged_2)
        self.assertEqual(merged_2.count(vapi_routes._SCRIPT_BLOCK_START), 1)
        self.assertEqual(merged_2.count(vapi_routes._SCRIPT_BLOCK_END), 1)

        # 3. Template mode builds clean default voice persona + block
        tmpl = vapi_routes._merge_script_block_into_prompt(with_suffix, block_v2, mode="template")
        self.assertIn("Voice Call Rules:", tmpl)
        self.assertIn("New price 15k", tmpl)
        self.assertNotIn("Custom Persona:", tmpl)

    def test_10_patch_assistant_preserves_model_config_and_validates_limits(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_patch_secret_key",
            "VAPI_ASSISTANT_ID": "asst_patch_5555",
        }
        existing_assistant = {
            "id": "asst_patch_5555",
            "name": "GlennBot Voice",
            "firstMessage": "Old greeting",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "temperature": 0.35,
                "maxTokens": 400,
                "toolIds": ["tool_calendar_1"],
                "messages": [
                    {"role": "system", "content": "Old system prompt"},
                    {"role": "user", "content": "Example preserved user turn"},
                ],
            },
            "voice": {"provider": "11labs", "voiceId": "rachel"},
        }
        patched_response = {
            "id": "asst_patch_5555",
            "name": "GlennBot Voice",
            "firstMessage": "Hi! This is GlennBot Voice.",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "temperature": 0.35,
                "maxTokens": 400,
                "toolIds": ["tool_calendar_1"],
                "messages": [
                    {"role": "system", "content": "Updated voice prompt with Script.xlsx"},
                    {"role": "user", "content": "Example preserved user turn"},
                ],
            },
            "voice": {"provider": "11labs", "voiceId": "rachel"},
        }

        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, existing_assistant)),
            patch.object(vapi_routes.HTTP_SESSION, "patch", return_value=_mock_http_response(200, patched_response)) as mock_patch,
        ):
            # Validation: empty body -> 400
            r_empty = self.client.request("PATCH", "/api/vapi/assistant", headers=self.hdr_admin, json={})
            self.assertEqual(r_empty.status_code, 400)

            # Validation: oversized prompt -> 400
            r_big = self.client.request(
                "PATCH",
                "/api/vapi/assistant",
                headers=self.hdr_admin,
                json={"system_prompt": "x" * 60001},
            )
            self.assertEqual(r_big.status_code, 400)

            # Valid update preserves provider, model, temperature, maxTokens, toolIds, and non-system messages
            r_ok = self.client.request(
                "PATCH",
                "/api/vapi/assistant",
                headers=self.hdr_admin,
                json={
                    "first_message": "Hi! This is GlennBot Voice.",
                    "system_prompt": "Updated voice prompt with Script.xlsx",
                },
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertNotIn("priv_patch_secret_key", r_ok.text)
            body = r_ok.json()
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["assistant"]["system_prompt"], "Updated voice prompt with Script.xlsx")
            self.assertEqual(body["assistant"]["first_message"], "Hi! This is GlennBot Voice.")

            sent_json = mock_patch.call_args.kwargs.get("json") or {}
            self.assertEqual(sent_json["firstMessage"], "Hi! This is GlennBot Voice.")
            sent_model = sent_json["model"]
            self.assertEqual(sent_model["provider"], "openai")
            self.assertEqual(sent_model["model"], "gpt-4o-mini")
            self.assertEqual(sent_model["temperature"], 0.35)
            self.assertEqual(sent_model["maxTokens"], 400)
            self.assertEqual(sent_model["toolIds"], ["tool_calendar_1"])
            self.assertEqual(sent_model["messages"][0], {"role": "system", "content": "Updated voice prompt with Script.xlsx"})
            self.assertEqual(sent_model["messages"][1], {"role": "user", "content": "Example preserved user turn"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
