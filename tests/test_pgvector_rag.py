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


if __name__ == "__main__":
    unittest.main()
