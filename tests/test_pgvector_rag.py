import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from starlette.requests import Request
from sqlalchemy import create_engine

import core.database as db_mod
import routers.ai_routes as ai_routes
import services.rag_vector_service as rag_svc


def _make_request(path: str, method: str = "GET", body_dict=None) -> Request:
    raw_body = json.dumps(body_dict).encode("utf-8") if body_dict is not None else b""
    sent = {"done": False}

    async def _receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, _receive)


def _deterministic_embed(text_input: str, task_type: str = "RETRIEVAL_DOCUMENT"):
    """Deterministic semantic vector mock mapping topics onto orthogonal dimensions."""
    low = str(text_input or "").lower()
    vec = [0.0] * rag_svc.RAG_EMBEDDING_DIM
    if any(w in low for w in ("price", "pricing", "cost", "magkano", "budget", "quote", "fee")):
        vec[0] = 1.0
    if any(w in low for w in ("n8n", "automation", "workflow", "chatbot", "agent")):
        vec[1] = 1.0
    if any(w in low for w in ("call", "meeting", "schedule", "book", "zoom", "calendly")):
        vec[2] = 1.0
    if any(w in low for w in ("portfolio", "projects", "demo", "samples", "website")):
        vec[3] = 1.0
    if sum(vec) == 0.0:
        vec[4] = 1.0
    return rag_svc.l2_normalize_vector(vec)


class TestPgvectorHybridRAG(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmp_dir.name, "test_rag.db")
        self._orig_engine = db_mod.db_engine
        self._orig_rag_ready = db_mod._RAG_TABLE_READY
        self._orig_pgvec = db_mod._PGVECTOR_ENABLED
        db_mod.db_engine = create_engine(
            f"sqlite:///{self._db_path}",
            connect_args={"check_same_thread": False},
        )
        db_mod._RAG_TABLE_READY = False
        db_mod._PGVECTOR_ENABLED = False
        db_mod.ensure_rag_chunks_table()

    def tearDown(self):
        db_mod.db_engine.dispose()
        db_mod.db_engine = self._orig_engine
        db_mod._RAG_TABLE_READY = self._orig_rag_ready
        db_mod._PGVECTOR_ENABLED = self._orig_pgvec
        self._tmp_dir.cleanup()

    def test_01_extract_sync_dedupe_update_prune_and_semantic_search(self):
        sample_wb = {
            "name": "Script.xlsx",
            "sheets": [{
                "name": "Sheet1",
                "cells": {
                    "A1": "Keywords / Possible Questions",
                    "B1": "Reference Script / Core Answer",
                    "A2": "pricing, rates, cost",
                    "B2": "Custom project packages start at $500 depending on scope.",
                    "A3": "n8n workflow, ai agent",
                    "B3": "We build custom n8n automations and AI voice/chat agents.",
                    "A4": "book a call, schedule meeting",
                    "B4": "You can book a discovery call directly on our calendar link.",
                },
            }],
        }

        embed_calls = []

        def _spy_embed(txt, tt):
            embed_calls.append((tt, txt[:40]))
            return _deterministic_embed(txt, tt)

        # 1. Initial sync embeds all 3 data rows (skipping row 1 header)
        r1 = rag_svc.sync_script_workbook_to_rag(sample_wb, embed_fn=_spy_embed)
        self.assertEqual(r1["status"], "success")
        self.assertEqual(r1["indexed"], 3)
        self.assertEqual(r1["skipped"], 0)
        self.assertEqual(r1["deleted"], 0)
        self.assertEqual(len(embed_calls), 3)

        # 2. Re-syncing unchanged Script.xlsx skips all 3 rows (0 embedding API calls!)
        embed_calls.clear()
        r2 = rag_svc.sync_script_workbook_to_rag(sample_wb, embed_fn=_spy_embed)
        self.assertEqual(r2["indexed"], 0)
        self.assertEqual(r2["skipped"], 3)
        self.assertEqual(len(embed_calls), 0)

        # 3. Semantic query using completely different phrasing ("budget quote") matches Row 2!
        hits = rag_svc.search_rag_chunks(
            "What is the typical budget or fee for a quote?",
            source_name="Script.xlsx",
            top_k=3,
            min_similarity=0.75,
            embed_fn=_deterministic_embed,
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rowNumber"], 2)
        self.assertGreaterEqual(hits[0]["similarity"], 0.99)

        # 4. Deleting row 4 from Script.xlsx prunes its stale chunk automatically
        del sample_wb["sheets"][0]["cells"]["A4"]
        del sample_wb["sheets"][0]["cells"]["B4"]
        sample_wb["sheets"][0]["cells"]["B2"] = "Updated pricing starts at $650."
        r3 = rag_svc.sync_script_workbook_to_rag(sample_wb, embed_fn=_spy_embed)
        self.assertEqual(r3["indexed"], 1)   # Only row 2 re-embedded!
        self.assertEqual(r3["skipped"], 1)   # Row 3 unchanged!
        self.assertEqual(r3["deleted"], 1)   # Row 4 pruned!

        status = rag_svc.get_rag_vector_status()
        self.assertEqual(status["indexed_chunks"], 2)
        self.assertEqual(status["sources"].get("Script.xlsx"), 2)

    def test_02_pgvector_literal_formatting_and_l2_normalization(self):
        v = rag_svc.l2_normalize_vector([3.0, 4.0], target_dim=4)
        self.assertEqual(len(v), 4)
        self.assertAlmostEqual(v[0], 0.6, places=5)
        self.assertAlmostEqual(v[1], 0.8, places=5)
        lit = rag_svc.format_pgvector_literal(v)
        self.assertEqual(lit, "[0.600000,0.800000,0.000000,0.000000]")

    def test_03_rag_api_routes_enforce_admin_or_api_key_auth(self):
        # Unauthenticated requests must be rejected with 401
        r_unauth = asyncio.run(ai_routes.api_rag_status(_make_request("/api/rag/status")))
        self.assertEqual(r_unauth.status_code, 401)
        r_unauth_search = asyncio.run(
            ai_routes.api_rag_search(_make_request("/api/v1/rag/search", "POST", {"query": "pricing"}))
        )
        self.assertEqual(r_unauth_search.status_code, 401)

        # Non-admin registered session must be rejected with 403
        with patch(
            "routers.settings_rbac_routes._get_authenticated_dashboard_session",
            return_value={"role": "registered", "is_admin": False, "username": "alice"},
        ):
            r_forbid = asyncio.run(ai_routes.api_rag_status(_make_request("/api/rag/status")))
            self.assertEqual(r_forbid.status_code, 403)

        # Valid Internal API Key succeeds
        with patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1", "name": "n8n"}):
            body = asyncio.run(ai_routes.api_rag_status(_make_request("/api/v1/rag/status")))
            self.assertEqual(body["status"], "success")
            self.assertIn("pgvector_enabled", body)

    def test_04_rag_search_payload_returns_matches_and_postgres_rows_for_post_and_get(self):
        sample_wb = {
            "name": "Script.xlsx",
            "sheets": [{
                "name": "Sheet1",
                "cells": {
                    "A1": "Keywords / Possible Questions",
                    "B1": "Reference Script / Core Answer",
                    "A2": "pricing, rates, cost",
                    "B2": "Packages start at $500 depending on scope.",
                    "A3": "n8n workflow, ai agent",
                    "B3": "We build custom n8n automations and AI agents.",
                },
            }],
        }
        rag_svc.sync_script_workbook_to_rag(sample_wb, embed_fn=_deterministic_embed)

        # Direct helper returns matches + rows + cells purely from SQL/PostgreSQL chunks table
        payload = rag_svc.run_rag_search_payload(
            query_text="What is the quote or budget fee?",
            source_name="Script.xlsx",
            top_k=5,
            min_similarity=0.55,
            include_rows=True,
            embed_fn=_deterministic_embed,
        )
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["workbook_title"], "Script.xlsx")
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["matches"][0]["rowNumber"], 2)
        self.assertEqual(len(payload["rows"]), 2)
        self.assertEqual(payload["cells"]["A2"], "pricing, rates, cost")
        self.assertEqual(payload["cells"]["B3"], "We build custom n8n automations and AI agents.")

        # Verify POST /api/v1/rag/search route returns full payload
        with (
            patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1", "name": "n8n"}),
            patch("services.rag_vector_service.embed_text_via_gemini", side_effect=_deterministic_embed),
        ):
            res_post = asyncio.run(
                ai_routes.api_rag_search(
                    _make_request(
                        "/api/v1/rag/search",
                        "POST",
                        {"query": "custom n8n chatbot", "source_name": "Script.xlsx", "include_rows": True},
                    )
                )
            )
            self.assertEqual(res_post["status"], "success")
            self.assertEqual(res_post["count"], 1)
            self.assertEqual(res_post["matches"][0]["rowNumber"], 3)
            self.assertEqual(len(res_post["rows"]), 2)

            # Verify GET /api/v1/rag/search?query=... also works cleanly
            req_get = _make_request("/api/v1/rag/search", "GET")
            req_get.scope["query_string"] = b"query=pricing&source_name=Script.xlsx&include_rows=true"
            res_get = asyncio.run(ai_routes.api_rag_search(req_get))
            self.assertEqual(res_get["status"], "success")
            self.assertEqual(res_get["count"], 1)
            self.assertEqual(res_get["matches"][0]["rowNumber"], 2)
            self.assertEqual(len(res_get["rows"]), 2)

    def test_05_auto_inject_upgrades_post_dm_email_workflows_to_pgvector_and_no_gdrive_sync(self):
        import routers.internal_api_routes as internal_routes

        legacy_wf = {
            "name": "Auto reply to post (GlennBot Automations)",
            "nodes": [
                {
                    "id": "wh-1",
                    "name": "Webhook Trigger",
                    "type": "n8n-nodes-base.webhook",
                    "parameters": {"httpMethod": "POST", "path": "comment-ai"},
                },
                {
                    "id": "conv-1",
                    "name": "Read Conversations.xlsx Sheet1",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "GET",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/spreadsheets/read?workbook_id=Conversations.xlsx&sheet_name=Sheet1&sync_gdrive=true",
                        "sendHeaders": True,
                        "headerParameters": {"parameters": [{"name": "X-API-Key", "value": "YOUR_KEY"}]},
                    },
                },
                {
                    "id": "scr-1",
                    "name": "Read Script.xlsx Sheet1",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "GET",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/spreadsheets/read?workbook_id=Script.xlsx&sheet_name=Sheet1&sync_gdrive=true",
                        "sendHeaders": True,
                        "headerParameters": {"parameters": [{"name": "X-API-Key", "value": "YOUR_KEY"}]},
                    },
                },
            ],
            "connections": {},
        }

        with patch.object(internal_routes, "_get_active_internal_api_key_token", return_value="gb_live_test_token_123"):
            patched = internal_routes._auto_inject_credentials_into_workflow_json(
                legacy_wf,
                base_api_url="https://glennbot.2.29.196.54.sslip.io/api/v1",
            )

        conv_node = next(n for n in patched["nodes"] if n["id"] == "conv-1")
        scr_node = next(n for n in patched["nodes"] if n["id"] == "scr-1")

        # Conversations.xlsx upgraded to sync_gdrive=false
        self.assertIn("sync_gdrive=false", conv_node["parameters"]["url"])
        self.assertNotIn("sync_gdrive=true", conv_node["parameters"]["url"])

        # Script.xlsx upgraded to POST /api/v1/rag/search while preserving node name for downstream references
        self.assertEqual(scr_node["name"], "Read Script.xlsx Sheet1")
        self.assertEqual(scr_node["parameters"]["method"], "POST")
        self.assertTrue(scr_node["parameters"]["url"].endswith("/api/v1/rag/search"))
        self.assertTrue(scr_node["parameters"]["sendBody"])
        self.assertIn("source_name: 'Script.xlsx'", scr_node["parameters"]["jsonBody"])
        self.assertIn("include_rows: true", scr_node["parameters"]["jsonBody"])
        hdrs = {h["name"]: h["value"] for h in scr_node["parameters"]["headerParameters"]["parameters"]}
        self.assertEqual(hdrs.get("X-API-Key"), "gb_live_test_token_123")
        self.assertEqual(hdrs.get("Content-Type"), "application/json")

    def test_06_standalone_dm_and_email_workflow_jsons_use_pgvector_rag_and_no_gdrive_sync(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fname in (
            "Portfolio_SYS02_Auto_Reply_DM_Workflow.json",
            "Portfolio_SYS02_Auto_Reply_Email_Workflow.json",
        ):
            fpath = os.path.join(repo_root, fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                raw_text = fh.read()
            self.assertNotIn("sync_gdrive=true", raw_text, f"{fname} must not force sync_gdrive=true")
            wf = json.loads(raw_text)
            nodes_by_name = {n["name"]: n for n in wf["nodes"]}

            script_node = nodes_by_name["Read Script.xlsx Sheet1"]
            self.assertEqual(script_node["parameters"]["method"], "POST")
            self.assertIn("/api/v1/rag/search", script_node["parameters"]["url"])
            self.assertIn("include_rows: true", script_node["parameters"]["jsonBody"])
            self.assertNotIn("gb_live_YOUR_GLENNBOT_API_KEY" + "real", raw_text)

            # Verify downstream JS code node consumes scriptResp.matches for pgvector semantic fusion
            code_nodes = [n for n in wf["nodes"] if "Build" in n["name"] and n["type"].endswith(".code")]
            self.assertEqual(len(code_nodes), 1)
            self.assertIn("scriptResp.matches", code_nodes[0]["parameters"]["jsCode"])

    def test_07_vertex_ai_express_aq_key_and_ai_studio_key_routing(self):
        import services.ai_service as ai_svc

        # 1. Default behavior: BOTH AQ. and AIza... keys route to generativelanguage.googleapis.com (Google AI Studio)
        self.assertFalse(ai_svc.is_vertex_express_api_key("AQ.test_studio_aq_key"))
        aq_url, aq_hdrs, aq_payload = ai_svc.build_gemini_generate_content_request(
            model_name="gemini-2.5-flash",
            api_key="AQ.test_studio_aq_key",
            parts=[{"text": "hello"}],
            generation_config={"temperature": 0.4},
        )
        self.assertEqual(
            aq_url,
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=AQ.test_studio_aq_key",
        )
        self.assertNotIn("x-goog-api-key", aq_hdrs)
        self.assertEqual(aq_payload["contents"][0]["role"], "user")

        # 2. Explicit GEMINI_API_MODE=vertex routes to Vertex AI Express Mode (aiplatform.googleapis.com)
        with patch.dict(os.environ, {"GEMINI_API_MODE": "vertex"}):
            self.assertTrue(ai_svc.is_vertex_express_api_key("AQ.test_vertex_express_key"))
            v_url, v_hdrs, _ = ai_svc.build_gemini_generate_content_request(
                model_name="gemini-2.5-flash",
                api_key="AQ.test_vertex_express_key",
                parts=[{"text": "hello"}],
                generation_config={"temperature": 0.4},
            )
            self.assertEqual(
                v_url,
                "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent",
            )
            self.assertEqual(v_hdrs.get("x-goog-api-key"), "AQ.test_vertex_express_key")

        # 3. Default embeddings with AQ. key hit generativelanguage.googleapis.com :embedContent
        captured_calls = []

        class _FakeResp:
            status_code = 200

            def json(self):
                return {"embedding": {"values": [1.0] + [0.0] * 31}}

        def _fake_post(url, **kwargs):
            captured_calls.append((url, kwargs))
            return _FakeResp()

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "AQ.test_studio_embed_key"}, clear=False),
            patch.object(rag_svc.HTTP_SESSION, "post", side_effect=_fake_post),
        ):
            vec = rag_svc.embed_text_via_gemini("how much is an automation?", task_type="RETRIEVAL_DOCUMENT")
            self.assertIsNotNone(vec)
            self.assertEqual(len(vec), rag_svc.RAG_EMBEDDING_DIM)
            self.assertAlmostEqual(vec[0], 1.0, places=5)
            self.assertEqual(len(captured_calls), 1)
            self.assertIn("generativelanguage.googleapis.com/v1beta/models/", captured_calls[0][0])
            self.assertTrue(captured_calls[0][0].endswith(":embedContent"))

        # 4. Single .env GEMINI_API_KEY is returned cleanly (no backup key pool)
        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": ' "AQ.primary_key_w59Q" ',
                "GEMINI_BACKUP_API_KEYS": "AQ.ignored_backup_key",
            },
            clear=False,
        ):
            self.assertEqual(ai_svc.get_gemini_api_key(), "AQ.primary_key_w59Q")

    def test_08_env_gemini_model_honored_first_with_30s_timeout_and_model_failover(self):
        import services.ai_service as ai_svc

        calls = []

        class _MockResp:
            def __init__(self, status_code, body_dict=None, text=""):
                self.status_code = status_code
                self._body = body_dict or {}
                self.text = text

            def json(self):
                return self._body

        def _mock_post(url, headers=None, json=None, timeout=None):
            calls.append((url, timeout))
            # Retry on same key/model succeeds on 2nd attempt
            if len(calls) == 1:
                return _MockResp(429, text='{"error":{"code":429,"message":"quota"}}')
            return _MockResp(
                200,
                body_dict={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": '{"reply": "Hello from Gemini 3.5 Flash!", "title": "Test", "caption": "Hello from Gemini 3.5 Flash!"}'}
                                ]
                            }
                        }
                    ]
                },
            )

        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_MODEL": "gemini-3.5-flash",
                    "GEMINI_API_KEY": "AQ.single_key_one",
                },
                clear=False,
            ),
            patch.object(ai_svc.requests, "post", side_effect=_mock_post),
            patch.object(ai_svc.time, "sleep", return_value=None),
        ):
            res = ai_svc._execute_glennbot_ask_ai_core(
                user_topic="Write a quick hello caption",
                use_search=False,
            )
            self.assertEqual(res.get("status"), "success")
            self.assertEqual(res.get("model"), "gemini-3.5-flash")
            self.assertEqual(len(calls), 2)
            for called_url, called_timeout in calls:
                self.assertIn("/models/gemini-3.5-flash:generateContent", called_url)
                self.assertIn("AQ.single_key_one", called_url)
                self.assertGreaterEqual(called_timeout, 30)

        # Verify timeout on gemini-3.5-flash immediately fails over to gemini-3.5-flash-lite (only 1 attempt, not 2!)
        timeout_calls = []

        def _mock_timeout_then_lite(url, headers=None, json=None, timeout=None):
            timeout_calls.append(url)
            if "/models/gemini-3.5-flash:" in url:
                raise ai_svc.requests.exceptions.ReadTimeout("simulated 3.5-flash hang")
            return _MockResp(
                200,
                body_dict={
                    "candidates": [
                        {"content": {"parts": [{"text": '{"reply": "Oo naman, taga-Malvar, Batangas ako!"}'}]}}
                    ]
                },
            )

        with (
            patch.dict(
                os.environ,
                {"GEMINI_MODEL": "gemini-3.5-flash", "GEMINI_API_KEY": "AQ.single_key"},
                clear=False,
            ),
            patch.object(ai_svc.requests, "post", side_effect=_mock_timeout_then_lite),
        ):
            res2 = ai_svc._execute_glennbot_ask_ai_core(
                user_topic='Latest Direct Message from Glennard: "so saan ka nga nakatira?"',
                post_type_str="dm_reply",
                force_reply_mode=True,
                use_search=False,
            )
            self.assertEqual(res2.get("status"), "success")
            self.assertEqual(res2.get("model"), "gemini-3.5-flash-lite")
            self.assertEqual(len(timeout_calls), 2)
            self.assertIn("/models/gemini-3.5-flash:", timeout_calls[0])
            self.assertIn("/models/gemini-3.5-flash-lite:", timeout_calls[1])

    def test_09_empty_rag_skips_embedding_and_thought_parts_and_cooldown_work(self):
        import services.ai_service as ai_svc

        # 1. Empty RAG table must NOT call embed_fn (saves 100% of Gemini API quota)
        embed_called = []
        empty_hits = rag_svc.search_rag_chunks(
            query_text="saan ka nakatira?",
            source_name="NonExistentScript.xlsx",
            embed_fn=lambda txt, tt: (embed_called.append((txt, tt)) or [1.0] * rag_svc.RAG_EMBEDDING_DIM),
        )
        self.assertEqual(empty_hits, [])
        self.assertEqual(len(embed_called), 0)

        # 2. list_rag_chunks_as_script_rows falls back cleanly to spreadsheets_store_v1 without NameError
        fake_store = {
            "workbooks": [
                {
                    "name": "ScriptFallbackTest.xlsx",
                    "sheets": [
                        {
                            "name": "Sheet1",
                            "cells": {
                                "A1": "Keywords",
                                "B1": "Answer",
                                "A2": "location / where are you based",
                                "B2": "Malvar, Batangas, Philippines",
                            },
                        }
                    ],
                }
            ]
        }
        with patch.object(rag_svc.db_mod, "db_load_kv_state", return_value=fake_store):
            bundle = rag_svc.list_rag_chunks_as_script_rows("ScriptFallbackTest.xlsx")
            self.assertEqual(len(bundle["rows"]), 1)
            self.assertEqual(bundle["cells"].get("B2"), "Malvar, Batangas, Philippines")

        # 3. Gemini 3.5 Flash thought parts are stripped so JSON parsing never breaks
        extracted = ai_svc._extract_gemini_non_thought_text([
            {"thought": True, "text": "Let me think about the user's Tagalog question..."},
            {"text": '{"reply": "Taga-Malvar, Batangas ako!"}'},
        ])
        self.assertEqual(extracted, '{"reply": "Taga-Malvar, Batangas ako!"}')

    def test_10_iife_json_body_eval_no_duplicate_rag_embed_and_automations_trace_visibility(self):
        import routers.automations_routes as auto_routes
        import services.ai_service as ai_svc

        # 1. Inline IIFE expression (used by Read Script.xlsx Sheet1 POST /api/v1/rag/search) evaluates cleanly via Node.js
        iife_expr = (
            "(() => { const q = ($json.message && $json.message.text) || 'pricing'; "
            "return JSON.stringify({ query: q, source_name: 'Script.xlsx', top_k: 5, include_rows: true }); })()"
        )
        eval_res = auto_routes._eval_single_n8n_js_token(
            iife_expr,
            {"message": {"text": "Magkano automation package?"}},
            {},
        )
        parsed_eval = json.loads(eval_res)
        self.assertEqual(parsed_eval["query"], "Magkano automation package?")
        self.assertEqual(parsed_eval["source_name"], "Script.xlsx")
        self.assertTrue(parsed_eval["include_rows"])

        # 2. Full native execution of Read Script.xlsx Sheet1 (/api/v1/rag/search) -> Build DM Thread ID & Pipe Conversation
        #    reuses precomputed pgvector matches without triggering a 2nd embed/search call!
        dm_rag_wf = {
            "name": "Auto reply to DM Test",
            "nodes": [
                {"id": "wh", "name": "Webhook Trigger", "type": "n8n-nodes-base.webhook", "parameters": {"path": "dm"}},
                {
                    "id": "conv",
                    "name": "Read Conversations.xlsx Sheet2",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "GET",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/spreadsheets/read?workbook_id=Conversations.xlsx&sheet_name=Sheet2&sync_gdrive=false",
                    },
                },
                {
                    "id": "scr",
                    "name": "Read Script.xlsx Sheet1",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "POST",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/rag/search",
                        "sendBody": True,
                        "jsonBody": "={{ (() => { const q = ($json.message && $json.message.text) || ''; return JSON.stringify({ query: q, source_name: 'Script.xlsx', include_rows: true }); })() }}",
                    },
                },
                {
                    "id": "bld",
                    "name": "Build DM Thread ID & Pipe Conversation",
                    "type": "n8n-nodes-base.code",
                    "parameters": {"jsCode": "// dmThreadId colAThreadId colBConversation Read Conversations.xlsx Sheet2 shouldAiReply"},
                },
                {
                    "id": "gdm",
                    "name": "Ask Gemini DM",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "POST",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/ai/ask",
                        "jsonBody": "={{ JSON.stringify({ topic: $json.aiContextPrompt, post_type: 'dm_reply', language: 'taglish' }) }}",
                    },
                },
            ],
            "connections": {
                "Webhook Trigger": {"main": [[{"node": "Read Conversations.xlsx Sheet2", "type": "main", "index": 0}]]},
                "Read Conversations.xlsx Sheet2": {"main": [[{"node": "Read Script.xlsx Sheet1", "type": "main", "index": 0}]]},
                "Read Script.xlsx Sheet1": {"main": [[{"node": "Build DM Thread ID & Pipe Conversation", "type": "main", "index": 0}]]},
                "Build DM Thread ID & Pipe Conversation": {"main": [[{"node": "Ask Gemini DM", "type": "main", "index": 0}]]},
            },
        }
        seen_rag_queries = []
        seen_ai_prompts = []

        def _fake_rag_payload(query_text, source_name="Script.xlsx", top_k=5, min_similarity=0.55, include_rows=True, **kw):
            seen_rag_queries.append(query_text)
            return {
                "status": "success",
                "count": 1,
                "search_engine": "pgvector_hybrid_rag",
                "pgvector_enabled": True,
                "matches": [
                    {
                        "rowNumber": 2,
                        "keywordsRaw": "pricing, magkano, automation",
                        "answerGuide": "Custom packages start at $500.",
                        "similarity": 0.91,
                    }
                ],
                "rows": [
                    {"row_number": 1, "A": "Keywords", "B": "Answer"},
                    {"row_number": 2, "A": "pricing, magkano, automation", "B": "Custom packages start at $500."},
                ],
            }

        class _FakeDmGeminiOk:
            status_code = 200
            text = ""

            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": '{"reply":"Nagsisimula po sa $500 ang custom packages!"}'}]}}]}

        def _capture_ai_post(url, headers=None, json=None, timeout=None):
            seen_ai_prompts.append(str(json))
            return _FakeDmGeminiOk()

        with (
            patch.dict(os.environ, {"GEMINI_MODEL": "gemini-3.5-flash", "GEMINI_API_KEY": "AQ.dm_rag_key"}, clear=False),
            patch.object(auto_routes, "_read_spreadsheet_cells_sync", return_value={"status": "success", "rows": []}),
            patch.object(auto_routes, "_schedule_debounced_automations_canvas_save", return_value=None),
            patch.object(rag_svc, "run_rag_search_payload", side_effect=_fake_rag_payload),
            patch.object(rag_svc, "search_rag_chunks", side_effect=AssertionError("Must not call search_rag_chunks twice")),
            patch.object(ai_svc.requests, "post", side_effect=_capture_ai_post),
        ):
            dm_exec = auto_routes._execute_n8n_workflow_json_natively(
                dm_rag_wf,
                "message.received",
                {
                    "platform": "facebook",
                    "account_name": "GlennBot Automations",
                    "conversation_id": "conv_rag_1",
                    "participant_name": "Client",
                    "message": {"id": "m1", "text": "Magkano automation package?", "is_own": False},
                },
                is_test_run=True,
            )
        self.assertEqual(seen_rag_queries, ["Magkano automation package?"])
        bld_step = next(s for s in dm_exec["trace"] if s["node_name"] == "Build DM Thread ID & Pipe Conversation")
        self.assertEqual(bld_step["status"], "success")
        ask_dm_step = next(s for s in dm_exec["trace"] if s["node_name"] == "Ask Gemini DM")
        self.assertIn("gemini-3.5-flash", ask_dm_step["detail"])
        self.assertTrue(any("Custom packages start at $500." in p for p in seen_ai_prompts))

        # 3. Automations Modal FastPath uses timeout >= 30s and surfaces real model vs Fallback error reason in trace
        minimal_ai_wf = {
            "name": "Minimal AI Trace Test",
            "nodes": [
                {"id": "wh", "name": "Webhook", "type": "n8n-nodes-base.webhook", "parameters": {"path": "test-ai"}},
                {
                    "id": "ai",
                    "name": "Ask Gemini",
                    "type": "n8n-nodes-base.httpRequest",
                    "parameters": {
                        "method": "POST",
                        "url": "https://glennbot.2.29.196.54.sslip.io/api/v1/ai/ask",
                        "jsonBody": '{"topic":"Hello!","post_type":"dm_reply","language":"taglish"}',
                    },
                },
            ],
            "connections": {"Webhook": {"main": [[{"node": "Ask Gemini", "type": "main", "index": 0}]]}},
        }

        class _OkResp:
            status_code = 200
            text = ""

            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": '{"reply":"Hi! Ready to help!"}'}]}}]}

        seen_timeouts = []

        def _post_ok(url, headers=None, json=None, timeout=None):
            seen_timeouts.append(timeout)
            return _OkResp()

        with (
            patch.dict(os.environ, {"GEMINI_MODEL": "gemini-3.5-flash", "GEMINI_API_KEY": "AQ.trace_ok_key"}, clear=False),
            patch.object(auto_routes, "_schedule_debounced_automations_canvas_save", return_value=None),
            patch.object(ai_svc.requests, "post", side_effect=_post_ok),
        ):
            res_ok = auto_routes._execute_n8n_workflow_json_natively(
                minimal_ai_wf,
                "message.received",
                {"text": "Hello"},
                is_test_run=True,
            )
        self.assertGreaterEqual(seen_timeouts[0], 30)
        ai_step_ok = next(s for s in res_ok["trace"] if s["node_name"] == "Ask Gemini")
        self.assertIn("gemini-3.5-flash", ai_step_ok["detail"])
        self.assertNotIn("Fallback", ai_step_ok["detail"])

        class _Err429Resp:
            status_code = 429
            text = '{"error":{"code":429,"message":"quota exceeded"}}'

            def json(self):
                return {"error": {"code": 429, "message": "quota exceeded"}}

        with (
            patch.dict(os.environ, {"GEMINI_MODEL": "gemini-3.5-flash", "GEMINI_API_KEY": "AQ.trace_fail_key"}, clear=False),
            patch.object(auto_routes, "_schedule_debounced_automations_canvas_save", return_value=None),
            patch.object(ai_svc.requests, "post", side_effect=lambda *a, **kw: _Err429Resp()),
            patch.object(ai_svc.time, "sleep", return_value=None),
        ):
            res_fb = auto_routes._execute_n8n_workflow_json_natively(
                minimal_ai_wf,
                "message.received",
                {"text": "Hello"},
                is_test_run=True,
            )
        ai_step_fb = next(s for s in res_fb["trace"] if s["node_name"] == "Ask Gemini")
        self.assertIn("Fallback (glennbot-resilient-fallback)", ai_step_fb["detail"])
        self.assertIn("Gemini error:", ai_step_fb["detail"])

    def test_11_rag_embed_uses_single_env_gemini_api_key_cleanly(self):
        called_keys = []
        called_urls = []

        class _EmbedResp:
            def __init__(self, status_code, body=None, text=""):
                self.status_code = status_code
                self._body = body or {}
                self.text = text

            def json(self):
                return self._body

        def _fake_embed_post(url, params=None, headers=None, json=None, timeout=None):
            k = (params or {}).get("key") or (headers or {}).get("x-goog-api-key") or ""
            called_keys.append(k)
            called_urls.append(url)
            if "gemini-embedding-001" in url:
                return _EmbedResp(404, text='{"error":{"code":404,"message":"not found"}}')
            return _EmbedResp(200, body={"embedding": {"values": [0.8, 0.6] + [0.0] * 30}})

        with (
            patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "AQ.single_rag_key"},
                clear=False,
            ),
            patch.object(rag_svc.HTTP_SESSION, "post", side_effect=_fake_embed_post),
        ):
            vec = rag_svc.embed_text_via_gemini("unique single key embed query", task_type="RETRIEVAL_QUERY")
            self.assertIsNotNone(vec)
            self.assertEqual(called_keys, ["AQ.single_rag_key", "AQ.single_rag_key"])
            self.assertIn("text-embedding-005", called_urls[1])

    def test_12_auto_reply_dm_email_audit_invariants_and_dynamic_test_payloads(self):
        import routers.internal_api_routes as internal_routes

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dm_path = os.path.join(repo_root, "Portfolio_SYS02_Auto_Reply_DM_Workflow.json")
        email_path = os.path.join(repo_root, "Portfolio_SYS02_Auto_Reply_Email_Workflow.json")

        with open(dm_path, "r", encoding="utf-8") as f_dm:
            dm_wf = json.load(f_dm)
        dm_code = next(n for n in dm_wf["nodes"] if "Build DM Thread ID" in n["name"])
        self.assertIn("score >= 18", dm_code["parameters"]["jsCode"])
        self.assertNotIn("score >= 8", dm_code["parameters"]["jsCode"])

        with open(email_path, "r", encoding="utf-8") as f_em:
            email_raw = f_em.read()
        email_wf = json.loads(email_raw)
        email_nodes = {n["name"]: n for n in email_wf["nodes"]}

        self.assertNotIn("YOUR_KEY_HERE", email_raw)
        self.assertIn("gb_live_YOUR_GLENNBOT_API_KEY", email_raw)
        ai_node = email_nodes["Ask Gemini 3.5 Flash AI Agent"]
        self.assertTrue(ai_node.get("retryOnFail"))
        self.assertEqual(ai_node.get("onError"), "continueRegularOutput")
        build_email_js = email_nodes["Build Email Thread ID & Pipe Conversation"]["parameters"]["jsCode"]
        self.assertIn("wordSimilarity", build_email_js)
        self.assertIn("matchedScriptGuide", build_email_js)
        format_email_js = email_nodes["Format Email Reply & Update Sheet3 Pipe History"]["parameters"]["jsCode"]
        self.assertIn("apologies for the brief delay", format_email_js)
        self.assertIn("matchedScriptGuide", format_email_js)
        self.assertIn(
            "/api/v1/automations/supabase-queue/enqueue",
            email_nodes["Supabase FIFO Email Queue (Enqueue & Acquire Turn)"]["parameters"]["jsCode"],
        )
        self.assertIn(
            "/api/v1/automations/supabase-queue/complete",
            email_nodes["Complete & Release Turn in Supabase Queue"]["parameters"]["jsCode"],
        )

        # Dynamic test payloads match GlennBot Automations (DM) and glennard.tasico.va@gmail.com (Email)
        dm_payload = internal_routes._build_dynamic_test_payload_for_workflow("message.received", {"workflow_json": dm_wf})
        self.assertEqual(dm_payload["account_name"], "GlennBot Automations")

        with patch.dict(internal_routes.EMAIL_HUB_STATE, {"accounts": []}, clear=False):
            email_payload = internal_routes._build_dynamic_test_payload_for_workflow("email.received", {"workflow_json": email_wf})
        self.assertEqual(email_payload["account_email"], "glennard.tasico.va@gmail.com")

    def test_13_sliding_window_history_and_rag_only_compact_prompts(self):
        import routers.automations_routes as auto_routes

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fname in (
            "Portfolio_SYS02_Auto_Reply_Post_Workflow.json",
            "Portfolio_SYS02_Auto_Reply_DM_Workflow.json",
            "Portfolio_SYS02_Auto_Reply_Email_Workflow.json",
        ):
            with open(os.path.join(repo_root, fname), "r", encoding="utf-8") as fh:
                wf = json.load(fh)
            build_node = next(n for n in wf["nodes"] if "Build " in n["name"] and n["type"].endswith(".code"))
            js = build_node["parameters"]["jsCode"]
            self.assertIn("trimPipeHistoryForAi", js, f"{fname} must trim history for AI")
            self.assertNotIn("COMPLETE Script.xlsx (Sheet1) KNOWLEDGE BASE", js, f"{fname} must not dump full Script.xlsx")

        # Verify Python fast-path preserves full 40-turn history in colBConversation while capping aiContextPrompt
        with open(os.path.join(repo_root, "Portfolio_SYS02_Auto_Reply_DM_Workflow.json"), "r", encoding="utf-8") as fh:
            dm_wf = json.load(fh)
        dm_build_node = next(n for n in dm_wf["nodes"] if "Build DM Thread ID" in n["name"])

        long_turns = [f"Client: ancient turn #{i} " + ("x" * 120) for i in range(1, 41)]
        long_pipe = " | ".join(long_turns)
        script_rows = [
            {"row_number": r, "values": {"A": f"topic_{r}, kw_{r}", "B": f"Long script answer #{r} " + ("y" * 200)}}
            for r in range(2, 33)
        ]
        wh = {
            "body": {
                "conversation_id": "fb_long_thread",
                "participant_id": "user_long",
                "participant_name": "Darren",
                "account_id": "6af0b109818eb5c88d1e87a6",
                "account_name": "GlennBot Automations",
                "platform": "facebook",
                "message": "good morning ngani!",
                "is_own": False,
            }
        }
        node_outputs = {
            "Webhook Trigger": wh,
            "Supabase FIFO DM Queue (Enqueue & Acquire Turn)": {"queueId": "q_long", "queuePosition": 1},
            "Read Conversations.xlsx Sheet2": {"rows": [{"row_number": 12, "values": {"A": "fb_long_thread", "B": long_pipe}}]},
            "Read Script.xlsx Sheet1": {"rows": script_rows, "matches": [], "pgvector_enabled": True, "search_engine": "pgvector_hnsw"},
        }
        out = auto_routes._execute_n8n_code_node(dm_build_node, node_outputs["Read Script.xlsx Sheet1"], node_outputs)
        # Full history preserved for Conversations.xlsx save
        self.assertIn("ancient turn #1 ", out["colBConversation"])
        self.assertIn("good morning ngani!", out["colBConversation"])
        # AI prompt strictly bounded (sliding window + RAG-only)
        prompt = out["aiContextPrompt"]
        self.assertNotIn("ancient turn #1 ", prompt)
        self.assertNotIn("COMPLETE Script.xlsx", prompt)
        self.assertIn("good morning ngani!", prompt)
        self.assertLess(len(prompt), 3500)

    def test_14_multilingual_cross_lingual_pgvector_boost_and_anti_hallucination_grounding(self):
        import routers.automations_routes as auto_routes
        import routers.internal_api_routes as internal_routes
        import services.ai_service as ai_svc

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "Portfolio_SYS02_Auto_Reply_DM_Workflow.json"), "r", encoding="utf-8") as fh:
            dm_wf = json.load(fh)
        dm_build_node = next(n for n in dm_wf["nodes"] if "Build DM Thread ID" in n["name"])

        # Pure non-English queries (0 English keyword overlap with Row 25 English keywords)
        # Previously: sim=0.62 produced round((0.62-0.50)*70) = 8 < 18 -> SILENTLY DROPPED (causing "Davao" hallucination!)
        # Now: sim=0.62 produces round(0.62*60) = 37 >= 18 -> matches Row 25 in ANY language!
        script_rows = [
            {
                "row_number": 25,
                "values": {
                    "A": "where are you located / where are you based / what is your timezone",
                    "B": "I am based in Malvar, Batangas, Philippines (GMT+8), and I work remotely with clients worldwide.",
                },
            }
        ]
        pg_matches = [
            {
                "rowNumber": 25,
                "keywordsRaw": "where are you located / where are you based / what is your timezone",
                "answerGuide": "I am based in Malvar, Batangas, Philippines (GMT+8), and I work remotely with clients worldwide.",
                "similarity": 0.62,
            }
        ]

        for query_msg in ("taga saan ka nga ulit??", "どこに住んでいますか？", "¿de dónde eres?"):
            wh = {
                "body": {
                    "conversation_id": "fb_multilang_thread",
                    "participant_id": "user_ml",
                    "participant_name": "Client",
                    "account_id": "6af0b109818eb5c88d1e87a6",
                    "account_name": "GlennBot Automations",
                    "platform": "facebook",
                    "message": query_msg,
                    "is_own": False,
                }
            }
            node_outputs = {
                "Webhook Trigger": wh,
                "Supabase FIFO DM Queue (Enqueue & Acquire Turn)": {"queueId": "q_ml", "queuePosition": 1},
                "Read Conversations.xlsx Sheet2": {"rows": []},
                "Read Script.xlsx Sheet1": {
                    "rows": script_rows,
                    "matches": pg_matches,
                    "pgvector_enabled": True,
                    "search_engine": "pgvector_hnsw",
                },
            }
            out = auto_routes._execute_n8n_code_node(dm_build_node, node_outputs["Read Script.xlsx Sheet1"], node_outputs)
            self.assertTrue(out["hasScriptMatch"], f"Cross-lingual pgvector match must survive for query: {query_msg}")
            self.assertEqual(out["matchedScriptRow"], 25)
            self.assertIn("Malvar, Batangas", out["aiContextPrompt"])
            self.assertIn("STRICT GROUNDING (ZERO HALLUCINATION)", out["aiContextPrompt"])

        # Verify all 3 SYS-02 JSON workflows have min_similarity: 0.50 and strict grounding rule
        for fname in (
            "Portfolio_SYS02_Auto_Reply_Post_Workflow.json",
            "Portfolio_SYS02_Auto_Reply_DM_Workflow.json",
            "Portfolio_SYS02_Auto_Reply_Email_Workflow.json",
        ):
            with open(os.path.join(repo_root, fname), "r", encoding="utf-8") as fh:
                wf = json.load(fh)
            rag_node = next(n for n in wf["nodes"] if n["name"] == "Read Script.xlsx Sheet1")
            self.assertIn("min_similarity: 0.50", rag_node["parameters"]["jsonBody"], f"{fname} must use min_similarity: 0.50")
            build_node = next(n for n in wf["nodes"] if "Build " in n["name"] and n["type"].endswith(".code"))
            self.assertIn("STRICT GROUNDING (ZERO HALLUCINATION)", build_node["parameters"]["jsCode"], f"{fname} must enforce strict grounding")

        # Verify auto-inject also sets min_similarity: 0.50
        with open(os.path.join(repo_root, "routers", "internal_api_routes.py"), "r", encoding="utf-8") as fh:
            internal_src = fh.read()
        self.assertIn("min_similarity: 0.50", internal_src)
        self.assertIsNotNone(internal_routes)

        # Verify ai_service.py system instructions include strict anti-hallucination rule
        with open(os.path.join(repo_root, "services", "ai_service.py"), "r", encoding="utf-8") as fh:
            ai_src = fh.read()
        self.assertIn("STRICT GROUNDING (ZERO HALLUCINATION)", ai_src)
        self.assertIsNotNone(ai_svc)


if __name__ == "__main__":
    unittest.main()
