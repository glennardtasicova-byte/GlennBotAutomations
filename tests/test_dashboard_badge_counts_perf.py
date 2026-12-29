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

    def test_comments_and_messages_badge_counts_match_authoritative_endpoints(self):
        import routers.comment_actions_routes as car
        import routers.messages_routes as mr

        connected_items = [
            {"account_id": "acc_fb_1", "platform": "facebook", "account_name": "GlennBot Page", "page_id": "acc_fb_1"},
            {"account_id": "acc_ig_1", "platform": "instagram", "account_name": "GlennBot IG", "page_id": "acc_ig_1"},
        ]

        # Comments store with read comments, own comment, deleted comment, hidden post, and disconnected post
        fake_comments_store = {
            "loaded": True,
            "posts": {
                "post_ext_1": {
                    "platform": "facebook",
                    "page_id": "acc_fb_1",
                    "account_name": "GlennBot Page",
                    "deleted_comment_ids": ["c_deleted"],
                    "comments": {
                        "c_read_1": {
                            "comment_id": "c_read_1",
                            "created_iso": "2026-12-28T10:00:00+00:00",
                            "is_read": False,  # Read ONLY via seen_comment_ids table (tests the _get_cached_seen_comment_ids fix!)
                            "replies": [],
                        },
                        "c_own_1": {
                            "comment_id": "c_own_1",
                            "created_iso": "2026-12-28T10:01:00+00:00",
                            "is_own_comment": True,
                            "is_read": False,
                            "replies": [],
                        },
                        "c_deleted": {
                            "comment_id": "c_deleted",
                            "created_iso": "2026-12-28T10:02:00+00:00",
                            "is_read": False,
                            "replies": [],
                        },
                    },
                },
                "post_ext_hidden": {
                    "platform": "facebook",
                    "page_id": "acc_fb_1",
                    "account_name": "GlennBot Page",
                    "notification_hidden": True,
                    "comments": {
                        "c_hidden_read": {
                            "comment_id": "c_hidden_read",
                            "created_iso": "2026-12-28T09:00:00+00:00",
                            "is_read": False,
                            "replies": [],
                        }
                    },
                },
                "post_ext_disconnected": {
                    "platform": "tiktok",
                    "page_id": "acc_disconnected_999",
                    "account_name": "Old Disconnected Page",
                    "comments": {
                        "c_disconn": {
                            "comment_id": "c_disconn",
                            "created_iso": "2026-12-28T08:00:00+00:00",
                            "is_read": False,
                            "replies": [],
                        }
                    },
                },
            },
        }
        seen_comment_ids = {"c_read_1", "c_hidden_read"}

        # Messages store: 3 unread conversations (with multi-message unread_count > 1), 2 read conversations, 1 hidden, 1 disconnected
        fake_messages_store = {
            "loaded": True,
            "last_synced": 9999999999.0,
            "conversations": {
                "acc_fb_1_conv1": {
                    "conv_key": "acc_fb_1_conv1",
                    "conversation_id": "conv1",
                    "account_id": "acc_fb_1",
                    "platform": "facebook",
                    "updated_iso": "2026-12-28T12:00:00+00:00",
                    "is_read": False,
                    "unread_count": 7,  # Must count as 1 unread conversation, NOT 7!
                    "messages": [],
                },
                "acc_fb_1_conv2": {
                    "conv_key": "acc_fb_1_conv2",
                    "conversation_id": "conv2",
                    "account_id": "acc_fb_1",
                    "platform": "facebook",
                    "updated_iso": "2026-12-28T11:50:00+00:00",
                    "is_read": False,
                    "unread_count": 3,  # Must count as 1 unread conversation, NOT 3!
                    "messages": [],
                },
                "acc_ig_1_conv3": {
                    "conv_key": "acc_ig_1_conv3",
                    "conversation_id": "conv3",
                    "account_id": "acc_ig_1",
                    "platform": "instagram",
                    "updated_iso": "2026-12-28T11:40:00+00:00",
                    "is_read": False,
                    "unread_count": 1,
                    "messages": [],
                },
                "acc_ig_1_conv4_seen": {
                    "conv_key": "acc_ig_1_conv4_seen",
                    "conversation_id": "conv4",
                    "account_id": "acc_ig_1",
                    "platform": "instagram",
                    "updated_iso": "2026-12-28T10:00:00+00:00",
                    "is_read": False,  # Read via seen_conv_map!
                    "unread_count": 2,
                    "messages": [],
                },
                "acc_fb_1_conv5_read": {
                    "conv_key": "acc_fb_1_conv5_read",
                    "conversation_id": "conv5",
                    "account_id": "acc_fb_1",
                    "platform": "facebook",
                    "updated_iso": "2026-12-28T09:00:00+00:00",
                    "is_read": True,
                    "unread_count": 0,
                    "messages": [],
                },
                "acc_fb_1_conv_hidden": {
                    "conv_key": "acc_fb_1_conv_hidden",
                    "conversation_id": "conv_hidden",
                    "account_id": "acc_fb_1",
                    "platform": "facebook",
                    "hidden": True,
                    "updated_iso": "2026-12-28T08:00:00+00:00",
                    "is_read": False,
                    "unread_count": 4,
                    "messages": [],
                },
                "acc_old_conv_disconn": {
                    "conv_key": "acc_old_conv_disconn",
                    "conversation_id": "conv_disconn",
                    "account_id": "acc_disconnected_999",
                    "platform": "facebook",
                    "updated_iso": "2026-12-28T07:00:00+00:00",
                    "is_read": False,
                    "unread_count": 5,
                    "messages": [],
                },
            },
        }
        seen_msg_map = {"acc_ig_1_conv4_seen": "2026-12-28T10:05:00+00:00"}

        with patch("routers.auth_and_keys.get_all_zernio_keys", return_value=["test_zernio_key_1"]), \
             patch.object(car, "CLOUDINARY_COMMENTS_STORE", fake_comments_store), \
             patch.object(car, "_get_cached_seen_comment_ids", return_value=seen_comment_ids), \
             patch.object(car, "_get_cached_published_posts", return_value=[]), \
             patch.object(car, "refresh_connected_accounts_cache", return_value=connected_items), \
             patch.object(car, "trigger_auto_youtube_and_active_sync", return_value=None), \
             patch.object(car, "save_comments_store_async", return_value=None), \
             patch.object(mr, "CLOUDINARY_MESSAGES_STORE", fake_messages_store), \
             patch.object(mr, "_get_cached_seen_messages_map", return_value=seen_msg_map), \
             patch.object(mr, "refresh_connected_accounts_cache", return_value=connected_items), \
             patch.object(mr, "deduplicate_and_merge_conversations_store", return_value=False):
            # Comments parity
            ro_c_unread, ro_c_total = car.compute_visible_comments_counts_readonly(connected_items=connected_items)
            api_comments = car.get_all_comments(force=False)
            self.assertEqual(ro_c_unread, 0)
            self.assertEqual(ro_c_total, 1)
            self.assertEqual(ro_c_unread, api_comments["unread_count"])
            self.assertEqual(ro_c_total, api_comments["total_count"])

            # Messages parity (even when paginated limit_per_page=1 and filtered by platform='instagram')
            ro_m_unread, ro_m_total = mr.compute_visible_messages_counts_readonly(connected_items=connected_items)
            api_msgs_all = mr.get_inbox_conversations(force=False, limit_per_page=1)
            api_msgs_filtered = mr.get_inbox_conversations(force=False, platform="instagram", limit_per_page=1)
            self.assertEqual(ro_m_unread, 3)
            self.assertEqual(ro_m_total, 5)
            self.assertEqual(api_msgs_all["total_unread"], 3)
            self.assertEqual(api_msgs_all["global_total_unread"], 3)
            self.assertEqual(api_msgs_all["global_total_conversations"], 5)
            # Even when filtered to instagram only, global_total_* stays 3 unread / 5 total so sidebar badge never flickers!
            self.assertEqual(api_msgs_filtered["global_total_unread"], 3)
            self.assertEqual(api_msgs_filtered["global_total_conversations"], 5)

    def test_sidebar_badge_pills_prevent_vertical_wrapping_and_guard_stale_polls(self):
        with open(os.path.join(ROOT_DIR, "templates/partials/header_nav.html"), "r", encoding="utf-8") as f:
            nav_html = f.read()
        with open(os.path.join(ROOT_DIR, "static/js/app_comments_inbox.js"), "r", encoding="utf-8") as f:
            js_inbox = f.read()
        with open(os.path.join(ROOT_DIR, "static/js/app_files_sheets_sms.js"), "r", encoding="utf-8") as f:
            js_main = f.read()
        with open(os.path.join(ROOT_DIR, "routers/settings_rbac_routes.py"), "r", encoding="utf-8") as f:
            rbac_py = f.read()

        # Badge pills never wrap onto two vertical lines
        self.assertIn('id="comments-unread-badge"', nav_html)
        self.assertIn("whitespace-nowrap shrink-0 tabular-nums", nav_html)
        # Typo _get_cached_seen_comments_ids is permanently gone; unified helpers are wired
        self.assertNotIn("_get_cached_seen_comments_ids", rbac_py)
        self.assertIn("compute_visible_comments_counts_readonly", rbac_py)
        self.assertIn("compute_visible_messages_counts_readonly", rbac_py)
        self.assertIn("status IN ('waiting', 'processing', 'processing_payload')", rbac_py)
        # Frontend uses 1 per unread conversation & monotonic mutation timestamps
        self.assertIn("data.global_total_unread", js_inbox)
        self.assertIn("data.global_total_conversations", js_inbox)
        self.assertIn("window._gbBadgeMutationTs.messages = Date.now();", js_inbox)
        self.assertIn("const pollStartedAt = Date.now();", js_main)

    def test_spreadsheet_fast_path_skips_blocking_gdrive_and_enforces_rbac(self):
        import routers.spreadsheet_routes as sr

        fake_store = {
            "loaded": True,
            "workbooks": [
                {"workbook_id": "wb_admin", "title": "Script.xlsx", "owner_scope": "", "sheets": [{"name": "Sheet1", "cells": {}}]},
                {"workbook_id": "wb_tenant", "title": "Tenant.xlsx", "owner_scope": "tenant_a", "sheets": [{"name": "Sheet1", "cells": {}}]},
            ],
        }
        with patch.object(sr, "_resolve_drive_owner_scope", return_value=("", True)), \
             patch.object(sr, "_load_spreadsheets_store", return_value=fake_store), \
             patch.object(sr, "_trigger_background_spreadsheets_gdrive_sync", return_value=True) as mock_bg, \
             patch.object(sr, "_discover_all_admin_drive_scopes", side_effect=AssertionError("Must NOT block on Drive folder discovery!")) as _, \
             patch.object(sr, "_sync_spreadsheets_with_gdrive_and_vault", side_effect=AssertionError("Must NOT block on Drive sync!")) as _:
            res_admin = asyncio.run(sr.api_list_spreadsheets(_DummyRequest(), force=False, sync_gdrive=False))
        self.assertEqual(res_admin["status"], "success")
        self.assertTrue(res_admin["cached_fast"])
        self.assertTrue(res_admin["bg_sync_started"])
        self.assertEqual(res_admin["count"], 2)
        mock_bg.assert_called_once()

        # Non-admin tenant must only see their own workbook on fast path
        with patch.object(sr, "_resolve_drive_owner_scope", return_value=("tenant_a", False)), \
             patch.object(sr, "_load_spreadsheets_store", return_value=fake_store), \
             patch.object(sr, "_trigger_background_spreadsheets_gdrive_sync", return_value=False):
            res_tenant = asyncio.run(sr.api_list_spreadsheets(_DummyRequest(), force=False, sync_gdrive=False))
        self.assertEqual(res_tenant["status"], "success")
        self.assertEqual(res_tenant["count"], 1)
        self.assertEqual(res_tenant["workbooks"][0]["workbook_id"], "wb_tenant")

    def test_automations_workflows_fast_path_skips_executions_and_redacts_for_non_admin(self):
        import routers.automations_routes as ar
        import routers.internal_api_routes as iar

        fake_canvas = {
            "loaded": True,
            "_loaded_mtime": 1700000001.0,
            "workflows": [
                {
                    "id": "wf_fast_1",
                    "name": "Demo Fast Workflow",
                    "active": True,
                    "updated_at": "2026-12-29",
                    "workflow_json": {
                        "name": "Demo Fast Workflow",
                        "nodes": [{"name": "HTTP", "type": "n8n-nodes-base.httpRequest", "parameters": {"url": "https://app.glennardtasico.com/api/v1/test", "headerParameters": {"parameters": [{"name": "X-API-Key", "value": "gb_live_secret_token_123"}]}}}],
                        "connections": {},
                    },
                }
            ],
        }
        with patch.object(ar, "_load_automations_canvas_state", return_value=fake_canvas), \
             patch.object(iar, "_load_internal_api_state", return_value={"n8n_workflows": []}), \
             patch.object(ar, "_get_authenticated_dashboard_session", return_value={"is_admin": False}), \
             patch.object(ar, "_get_merged_workflow_executions_sync", side_effect=AssertionError("Must NOT load execution traces when include_executions=False!")):
            res = asyncio.run(ar.api_get_automations_canvas_workflows(_DummyRequest(), include_executions=False))
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["read_only"])
        self.assertEqual(res["execution_history"], [])
        self.assertEqual(len(res["workflows"]), 1)
        self.assertNotIn("gb_live_secret_token_123", json.dumps(res["workflows"]))

        # Verify frontend calls fast paths with loading indicators
        with open(os.path.join(ROOT_DIR, "static/js/app_files_sheets_sms.js"), "r", encoding="utf-8") as f:
            js_main = f.read()
        with open(os.path.join(ROOT_DIR, "static/js/app_automations.js"), "r", encoding="utf-8") as f:
            js_auto = f.read()
        self.assertIn("fetchSavedSpreadsheets(false, { syncGdrive: false })", js_main)
        self.assertIn("⏳ Loading Spreadsheets...", js_main)
        self.assertIn("/api/automations/workflows?include_executions=false", js_auto)
        self.assertIn("⏳ Loading Workflows...", js_auto)

    def test_skeleton_handoff_system_css_engine_and_wiring(self):
        with open(os.path.join(ROOT_DIR, "static/css/style.css"), "r", encoding="utf-8") as f:
            css = f.read()
        # 3-theme tokens + compositor-only shimmer + 180ms handoff + reduced-motion guard
        for token in (
            "--gb-skel-bg:",
            "--gb-skel-sweep:",
            "body.gb-theme-dark",
            "body.gb-theme-light",
            "@keyframes gbSkeletonSweep",
            "transform: translateX(-100%)",
            "@keyframes gbHandoffReveal",
            ".gb-skel-badge",
            ".gb-handoff-enter",
            "@media (prefers-reduced-motion: reduce)",
            "body.gb-no-fade .gb-skel::after",
        ):
            self.assertIn(token, css)

        with open(os.path.join(ROOT_DIR, "static/js/app_core.js"), "r", encoding="utf-8") as f:
            js_core = f.read()
        for sym in (
            "window.GlennBotSkeleton",
            "listRows",
            "tableRows",
            "chatThread",
            "commentThread",
            "emailReader",
            "cardGrid",
            "calendarGrid",
            "spreadsheetMatrix",
            "forTab",
            "markHandoff",
            "handoff",
            "setSidebarBadgesLoading",
        ):
            self.assertIn(sym, js_core)

        # Verify key modal, detail pane, popup, sidebar boot, and idle eviction wiring
        checks = {
            "static/js/app_comments_inbox.js": ["GlennBotSkeleton.listRows", "GlennBotSkeleton.commentThread", "GlennBotSkeleton.chatThread", "GlennBotSkeleton.markHandoff"],
            "static/js/app_email.js": ["GlennBotSkeleton.listRows", "GlennBotSkeleton.emailReader", "GlennBotSkeleton.markHandoff"],
            "static/js/app_contacts_crm.js": ["GlennBotSkeleton.tableRows", "GlennBotSkeleton.markHandoff"],
            "static/js/app_calendar_queue.js": ["GlennBotSkeleton.tableRows", "GlennBotSkeleton.calendarGrid", "GlennBotSkeleton.markHandoff"],
            "static/js/app_accounts_analytics.js": ["GlennBotSkeleton.cardGrid", "GlennBotSkeleton.listRows", "GlennBotSkeleton.markHandoff"],
            "static/js/app_files_sheets_sms.js": ["GlennBotSkeleton.tableRows", "GlennBotSkeleton.spreadsheetMatrix", "GlennBotSkeleton.setSidebarBadgesLoading(true)", "GlennBotSkeleton.setSidebarBadgesLoading(false)", "GlennBotSkeleton.forTab"],
            "static/js/app_automations.js": ["GlennBotSkeleton.listRows", "GlennBotSkeleton.markHandoff"],
            "static/js/app_vapi_calls.js": ["GlennBotSkeleton.tableRows", "GlennBotSkeleton.markHandoff"],
            "static/js/app_post_media.js": ["GlennBotSkeleton.listRows", "GlennBotSkeleton.markHandoff"],
        }
        for rel_path, expected in checks.items():
            with open(os.path.join(ROOT_DIR, rel_path), "r", encoding="utf-8") as f:
                content = f.read()
            for needle in expected:
                self.assertIn(needle, content, f"Missing {needle} in {rel_path}")


if __name__ == "__main__":
    unittest.main()

