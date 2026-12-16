import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, text
from starlette.requests import Request

import core.database as db_mod
import routers.health as health_routes
import routers.settings_rbac_routes as rbac_routes


def _make_req(path: str = "/api/admin/postgresql/inspect") -> Request:
    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, _receive)


class TestPostgreSqlAdminModal(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmp_dir.name, "test_pg_modal.db")
        self._orig_engine = db_mod.db_engine
        db_mod.db_engine = create_engine(
            f"sqlite:///{self._db_path}",
            connect_args={"check_same_thread": False},
        )
        with db_mod.db_engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE glennbot_connected_accounts (
                    id VARCHAR(128) PRIMARY KEY,
                    platform VARCHAR(32) NOT NULL,
                    account_id VARCHAR(128) NOT NULL,
                    account_name VARCHAR(255) NOT NULL,
                    username VARCHAR(255),
                    avatar_url TEXT,
                    access_token TEXT NOT NULL,
                    connected_by VARCHAR(128)
                )
            """))
            conn.execute(text("""
                CREATE TABLE glennbot_rag_chunks (
                    chunk_id VARCHAR(128) PRIMARY KEY,
                    source_name VARCHAR(128) NOT NULL,
                    row_number INTEGER NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE glennbot_kv_state (
                    state_key VARCHAR(128) PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT
                )
            """))
            conn.execute(text("""
                INSERT INTO glennbot_connected_accounts
                (id, platform, account_id, account_name, username, avatar_url, access_token, connected_by)
                VALUES ('wa_1', 'whatsapp', '6b2217a2f209312492278d5b', 'GlennBot Automations', 'glennbot', '', 'SUPER_SECRET_TOKEN_NEVER_LEAK', 'External API')
            """))
            conn.execute(text("""
                INSERT INTO glennbot_rag_chunks (chunk_id, source_name, row_number)
                VALUES ('c1', 'Script.xlsx', 2), ('c2', 'Script.xlsx', 3)
            """))
            conn.execute(text("""
                INSERT INTO glennbot_kv_state (state_key, payload_json, updated_at)
                VALUES ('external_api_keys_v1', '{"secret_key":"DO_NOT_EXPOSED_VALUE"}', '2026-12-16T08:00:00+08:00')
            """))

    def tearDown(self):
        db_mod.db_engine.dispose()
        db_mod.db_engine = self._orig_engine
        self._tmp_dir.cleanup()

    def test_01_rbac_strictly_blocks_unauth_client_and_registered_users(self):
        req = _make_req()

        # Unauthenticated -> 401
        with patch.object(rbac_routes, "_get_authenticated_dashboard_session", return_value=None):
            res_unauth = asyncio.run(health_routes.api_get_postgresql_snapshot(req))
            self.assertEqual(res_unauth.status_code, 401)

        # DASHBOARD_USER (client) -> 403
        with patch.object(
            rbac_routes,
            "_get_authenticated_dashboard_session",
            return_value={"role": "client", "is_admin": False, "user_id": "glennbot_client"},
        ):
            res_client = asyncio.run(health_routes.api_get_postgresql_snapshot(req))
            self.assertEqual(res_client.status_code, 403)

        # Registered user -> 403
        with patch.object(
            rbac_routes,
            "_get_authenticated_dashboard_session",
            return_value={"role": "registered", "is_admin": False, "user_id": "alice"},
        ):
            res_reg = asyncio.run(health_routes.api_get_postgresql_snapshot(req))
            self.assertEqual(res_reg.status_code, 403)

    def test_02_master_admin_gets_complete_secret_free_snapshot_and_psql_output(self):
        req = _make_req()
        with patch.object(
            rbac_routes,
            "_get_authenticated_dashboard_session",
            return_value={"role": "admin", "is_admin": True, "email": "glennardtasico@gmail.com"},
        ):
            data = asyncio.run(health_routes.api_get_postgresql_snapshot(req))

        self.assertEqual(data["status"], "success")
        self.assertEqual(data["summary"]["table_count"], 3)
        self.assertEqual(data["summary"]["connected_accounts_count"], 1)
        self.assertEqual(data["summary"]["rag_chunks_count"], 2)
        self.assertEqual(data["summary"]["kv_keys_count"], 1)

        self.assertEqual(data["connected_accounts"][0]["account_id"], "6b2217a2f209312492278d5b")
        self.assertEqual(data["rag_chunks"][0], {"source_name": "Script.xlsx", "rag_rows": 2})
        self.assertEqual(data["kv_state"][0]["state_key"], "external_api_keys_v1")
        self.assertGreater(data["kv_state"][0]["bytes"], 0)

        serialized = json.dumps(data)
        self.assertNotIn("SUPER_SECRET_TOKEN_NEVER_LEAK", serialized)
        self.assertNotIn("DO_NOT_EXPOSED_VALUE", serialized)
        self.assertIn("Script.xlsx", data["terminal_output"])
        self.assertIn("6b2217a2f209312492278d5b", data["terminal_output"])

    def test_03_sidebar_places_postgresql_below_automations_and_above_logs_hidden_by_default(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        nav_path = os.path.join(repo_root, "templates", "partials", "header_nav.html")
        with open(nav_path, "r", encoding="utf-8") as fh:
            nav_html = fh.read()
        pos_auto = nav_html.find('id="tab-btn-automations"')
        pos_pg = nav_html.find('id="tab-btn-postgresql"')
        pos_logs = nav_html.find('id="tab-btn-logs"')
        self.assertGreater(pos_auto, 0)
        self.assertGreater(pos_pg, pos_auto)
        self.assertGreater(pos_logs, pos_pg)
        self.assertIn('id="tab-btn-postgresql" class="tab-btn hidden', nav_html)


if __name__ == "__main__":
    unittest.main()
