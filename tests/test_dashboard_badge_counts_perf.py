import asyncio
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from main import app
from routers.health import append_python_runtime_log, _PYTHON_LOG_BUFFER
from routers.settings_rbac_routes import _compute_dashboard_badge_counts_snapshot
import routers.email_accounts_routes
import routers.contacts_routes
import routers.files_routes
import routers.spreadsheet_routes


def _asgi_get(path_with_query: str, headers: dict = None):
    path, _, query = path_with_query.partition("?")
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query.encode("latin-1"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 50001),
        "server": ("localhost", 3000),
    }

    async def _run():
        status_holder = [500]
        body_chunks = []
        sent_request = False

        async def receive():
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(3600)
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status_holder[0] = message["status"]
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))

        await app(scope, receive, send)
        return status_holder[0], b"".join(body_chunks)

    return asyncio.run(_run())


class _DummyRequest:
    def __init__(self, headers=None, cookies=None):
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.query_params = {}


class TestDashboardBadgeCountsAndLazyPerf(unittest.TestCase):
    def test_badge_counts_requires_authentication(self):
        status, body = _asgi_get("/api/dashboard/badge-counts")
        self.assertEqual(status, 401)
        payload = json.loads(body.decode("utf-8"))
        self.assertFalse(payload.get("authenticated", True))

    def test_badge_counts_isolates_registered_user_without_own_zernio_key(self):
        fake_user = {
            "user_id": "tenant_user_123",
            "username": "tenant@example.com",
            "email": "tenant@example.com",
            "role": "registered",
            "is_admin": False,
        }
        fake_email_state = {
            "accounts": [
                {"id": "acc_admin", "owner_scope": "admin"},
                {"id": "acc_tenant", "owner_scope": "user:tenant_user_123"},
            ],
            "messages_cache": {
                "acc_tenant::inbox": {
                    "messages": [
                        {"id": "m1", "is_unread": True},
                        {"id": "m2", "is_unread": False},
                        {"id": "m3", "is_unread": True},
                    ]
                }
            },
            "realtime_seq": 42,
            "realtime_events": [
                {"seq": 41, "account_id": "acc_admin", "subject": "Admin Secret"},
                {"seq": 42, "account_id": "acc_tenant", "subject": "Tenant Email"},
            ],
        }
        fake_contacts = [
            {"id": "c1", "owner_scope": "admin"},
            {"id": "c2", "owner_scope": "user:tenant_user_123"},
            {"id": "c3", "owner_scope": "user:tenant_user_123"},
        ]
        fake_files = {
            "files": [
                {"id": "f1", "owner_scope": "admin"},
                {"id": "f2", "owner_scope": "user:tenant_user_123"},
            ]
        }
        fake_sheets = {
            "workbooks": [
                {"workbook_id": "wb1", "owner_scope": "admin"},
                {"workbook_id": "wb2", "owner_scope": "user:tenant_user_123"},
                {"workbook_id": "wb3", "owner_scope": "user:tenant_user_123"},
            ]
        }

        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value=fake_user), \
             patch("routers.settings_rbac_routes._resolve_composio_owner_scope", return_value="user:tenant_user_123"), \
             patch("routers.settings_rbac_routes.EMAIL_HUB_STATE", fake_email_state), \
             patch("routers.email_accounts_routes._load_email_hub_state", return_value=None), \
             patch("routers.settings_rbac_routes._account_belongs_to_owner_scope", side_effect=lambda acc, scope: acc.get("owner_scope") == scope), \
             patch("routers.contacts_routes._load_crm_contacts_state", return_value=fake_contacts), \
             patch("routers.contacts_routes._contact_matches_caller_scope", side_effect=lambda c, scope: c.get("owner_scope") == scope), \
             patch("routers.files_routes._resolve_drive_owner_scope", return_value=("user:tenant_user_123", False)), \
             patch("routers.files_routes._load_files_vault_store", return_value=fake_files), \
             patch("routers.files_routes._record_owner_scope", side_effect=lambda rec: rec.get("owner_scope")), \
             patch("routers.spreadsheet_routes._load_spreadsheets_store", return_value=fake_sheets):
            snap = _compute_dashboard_badge_counts_snapshot(
                _DummyRequest(),
                since_email_seq=40,
                active_email_account_id="acc_tenant",
            )

        self.assertEqual(snap["status"], "success")
        self.assertTrue(snap["isolated"])
        # Social/queue/comments/messages must be zeroed for isolated non-admin tenant
        self.assertEqual(snap["queue_count"], 0)
        self.assertEqual(snap["comments_unread"], 0)
        self.assertEqual(snap["comments_total"], 0)
        self.assertEqual(snap["messages_unread"], 0)
        self.assertEqual(snap["messages_total"], 0)
        self.assertEqual(snap["social_accounts_count"], 0)
        # Tenant's own modules must stay 100% live and strictly scoped
        self.assertEqual(snap["email_accounts_count"], 1)
        self.assertEqual(snap["email_unread"], 2)
        self.assertEqual(snap["email_latest_seq"], 42)
        self.assertEqual(len(snap["email_events"]), 1)
        self.assertEqual(snap["email_events"][0]["account_id"], "acc_tenant")
        self.assertEqual(snap["contacts_count"], 2)
        self.assertEqual(snap["files_count"], 1)
        self.assertEqual(snap["spreadsheets_count"], 2)

    def test_runtime_log_filter_skips_badge_counts_polling(self):
        before = len(_PYTHON_LOG_BUFFER)
        append_python_runtime_log('GET /api/dashboard/badge-counts HTTP/1.1 200', source="uvicorn")
        self.assertEqual(len(_PYTHON_LOG_BUFFER), before)

    def test_frontend_lazy_loading_and_gpu_css_optimizations_present(self):
        with open(os.path.join(ROOT_DIR, "static/js/app_files_sheets_sms.js"), "r", encoding="utf-8") as f:
            js_main = f.read()
        with open(os.path.join(ROOT_DIR, "static/js/app_automations.js"), "r", encoding="utf-8") as f:
            js_auto = f.read()
        with open(os.path.join(ROOT_DIR, "static/css/style.css"), "r", encoding="utf-8") as f:
            css_text = f.read()

        # Lazy badge counts endpoint wired
        self.assertIn("/api/dashboard/badge-counts", js_main)
        self.assertIn("pollDashboardBadgeCounts(true)", js_main)
        # Spreadsheet poller guarded against hidden tabs / non-spreadsheet tabs
        self.assertIn("function _isSpreadsheetTabVisibleForAutoSync()", js_main)
        self.assertIn("if (!_isSpreadsheetTabVisibleForAutoSync()) return;", js_main)
        # Old 650ms busy poller removed
        self.assertNotIn("}, 650);", js_main)
        # Visibility guards present on pollers
        self.assertIn("if (document.hidden || !window.gbCurrentAuthUser) return;", js_main)
        self.assertIn("if (!forceFetch && document.hidden) return;", js_auto)
        # Heavy GPU compositing removed from persistent panels and fixed body bg
        self.assertNotIn("background-attachment: fixed;", css_text)
        self.assertNotIn(".glass-panel { background: rgba(15, 23, 42, 0.75); backdrop-filter: blur(16px);", css_text)
        self.assertIn(".gb-modal-box.glass-panel", css_text)

    def test_idle_tab_5min_cache_eviction_wired_and_guarded(self):
        with open(os.path.join(ROOT_DIR, "static/js/app_core.js"), "r", encoding="utf-8") as f:
            js_core = f.read()
        with open(os.path.join(ROOT_DIR, "static/js/app_files_sheets_sms.js"), "r", encoding="utf-8") as f:
            js_main = f.read()

        # switchTab notifies idle eviction manager when navigating away
        self.assertIn("recordTabSwitchedForIdleEviction(prevTab, tabName)", js_core)
        # 5-minute default TTL + periodic 30s sweeper + visibilitychange sweep
        self.assertIn("ttlMs: 5 * 60 * 1000", js_main)
        self.assertIn("window.GlennBotIdleEviction =", js_main)
        self.assertIn("function evictInactiveTabCache(tabName)", js_main)
        self.assertIn("function sweepExpiredIdleTabs(", js_main)
        # Never evicts scheduler (Create Post drafts)
        self.assertNotIn("'scheduler'", js_main[js_main.index("_GB_IDLE_EVICTABLE_TABS"):js_main.index("_GB_IDLE_EVICTABLE_TABS") + 260])
        # Safety guards for in-flight edits/uploads/popouts
        self.assertIn("_gbIsTabProtectedByPopout(t)", js_main)
        self.assertIn("if (typeof ssAutoSyncPushTimer !== 'undefined' && ssAutoSyncPushTimer) return false;", js_main)
        self.assertIn("pendingVaultFilesSelection.length > 0", js_main)


if __name__ == "__main__":
    unittest.main()
