import os
import sys
import copy
import unittest
from unittest.mock import patch

# CRITICAL: Never sync or mutate live Google Drive Accounts.xlsx during tests
os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import asyncio
import json as _json
import urllib.parse


class _MiniResponse:
    def __init__(self, status_code: int, body: bytes, headers: dict):
        self.status_code = status_code
        self.content = body
        self.headers = headers

    def json(self):
        return _json.loads(self.content.decode("utf-8"))

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


class MiniASGIClient:
    def __init__(self, app):
        self.app = app

    def request(self, method: str, url: str, headers=None, json=None):
        parsed = urllib.parse.urlsplit(url)
        body_bytes = b""
        hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        if json is not None:
            body_bytes = _json.dumps(json).encode("utf-8")
            hdrs.setdefault("content-type", "application/json")
        hdrs.setdefault("host", "testserver")
        hdrs["content-length"] = str(len(body_bytes))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": urllib.parse.unquote(parsed.path),
            "raw_path": parsed.path.encode("latin-1"),
            "query_string": parsed.query.encode("latin-1"),
            "headers": [(k.encode("latin-1"), str(v).encode("latin-1")) for k, v in hdrs.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

        async def _run():
            sent_body = False
            status_code = 500
            resp_headers = {}
            chunks = []

            async def receive():
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": body_bytes, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message):
                nonlocal status_code, resp_headers
                if message["type"] == "http.response.start":
                    status_code = int(message["status"])
                    resp_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in (message.get("headers") or [])}
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body") or b"")

            await self.app(scope, receive, send)
            return _MiniResponse(status_code, b"".join(chunks), resp_headers)

        return asyncio.run(_run())

    def get(self, url, headers=None):
        return self.request("GET", url, headers=headers)

    def post(self, url, json=None, headers=None):
        return self.request("POST", url, headers=headers, json=json)

    def put(self, url, json=None, headers=None):
        return self.request("PUT", url, headers=headers, json=json)

    def delete(self, url, headers=None):
        return self.request("DELETE", url, headers=headers)


import main as app_main
import services.cloudinary_service as cloud_svc
import services.zernio_service as zernio_svc
import services.gdrive_service as gdrive_svc
import routers.settings_rbac_routes as rbac_routes
import routers.auth_and_keys as auth_keys_routes
import routers.comments_routes as comments_routes
import routers.comment_actions_routes as comment_actions_routes
import routers.email_accounts_routes as email_accounts_routes
import routers.calendar_sync_routes as cal_sync_routes
import routers.contacts_routes as contacts_routes
import routers.files_routes as files_routes
import routers.spreadsheet_routes as spreadsheet_routes
import routers.sms_routes as sms_routes
import routers.internal_api_routes as internal_api_routes
import routers.automations_routes as automations_routes


class TestThreeTierRBACIsolation(unittest.TestCase):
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
        cls.alice_tok = rbac_routes._create_dashboard_session_token(
            role="registered", user_id="alice_test", email="alice@example.com", display_name="Alice"
        )
        cls.bob_tok = rbac_routes._create_dashboard_session_token(
            role="registered", user_id="bob_test", email="bob@example.com", display_name="Bob"
        )

        cls.hdr_admin = {"X-GlennBot-Session": cls.admin_tok}
        cls.hdr_client = {"X-GlennBot-Session": cls.client_tok}
        cls.hdr_alice = {"X-GlennBot-Session": cls.alice_tok}
        cls.hdr_bob = {"X-GlennBot-Session": cls.bob_tok}

    def setUp(self):
        # Snapshot all in-memory stores so tests leave zero residual state
        self._snap_keys = copy.deepcopy(cloud_svc.EXTERNAL_KEYS_STATE)
        self._snap_user_keys = copy.deepcopy(cloud_svc.USER_EXT_KEYS_STORE)
        self._snap_comments = copy.deepcopy(cloud_svc.CLOUDINARY_COMMENTS_STORE)
        self._snap_email = copy.deepcopy(email_accounts_routes.EMAIL_HUB_STATE)
        self._snap_cal = copy.deepcopy(cal_sync_routes.CALENDAR_HUB_STATE)
        self._snap_crm = copy.deepcopy(contacts_routes.CONTACTS_CRM_STATE)
        self._snap_files = copy.deepcopy(files_routes.FILES_VAULT_STORE)
        self._snap_sheets = copy.deepcopy(spreadsheet_routes.SPREADSHEETS_STORE)
        self._snap_live_cache = copy.deepcopy(comment_actions_routes.LIVE_DETAILS_CACHE)
        self._snap_v1 = copy.deepcopy(internal_api_routes.INTERNAL_API_STATE)

    def tearDown(self):
        cloud_svc.EXTERNAL_KEYS_STATE.clear()
        cloud_svc.EXTERNAL_KEYS_STATE.update(self._snap_keys)
        cloud_svc.USER_EXT_KEYS_STORE.clear()
        cloud_svc.USER_EXT_KEYS_STORE.update(self._snap_user_keys)
        cloud_svc.CLOUDINARY_COMMENTS_STORE.clear()
        cloud_svc.CLOUDINARY_COMMENTS_STORE.update(self._snap_comments)
        email_accounts_routes.EMAIL_HUB_STATE.clear()
        email_accounts_routes.EMAIL_HUB_STATE.update(self._snap_email)
        cal_sync_routes.CALENDAR_HUB_STATE.clear()
        cal_sync_routes.CALENDAR_HUB_STATE.update(self._snap_cal)
        contacts_routes.CONTACTS_CRM_STATE.clear()
        contacts_routes.CONTACTS_CRM_STATE.update(self._snap_crm)
        files_routes.FILES_VAULT_STORE.clear()
        files_routes.FILES_VAULT_STORE.update(self._snap_files)
        spreadsheet_routes.SPREADSHEETS_STORE.clear()
        spreadsheet_routes.SPREADSHEETS_STORE.update(self._snap_sheets)
        comment_actions_routes.LIVE_DETAILS_CACHE.clear()
        comment_actions_routes.LIVE_DETAILS_CACHE.update(self._snap_live_cache)
        internal_api_routes.INTERNAL_API_STATE.clear()
        internal_api_routes.INTERNAL_API_STATE.update(self._snap_v1)

    def test_01_manage_api_keys_3_tier_isolation(self):
        base_key = "sk_base_orig_1111111111111111"
        alice_key = "sk_alice_user_2222222222222222"
        bob_key = "sk_bob_user_3333333333333333"
        base_kid = cloud_svc._make_key_id(base_key)
        alice_kid = cloud_svc._make_key_id(alice_key)
        bob_kid = cloud_svc._make_key_id(bob_key)

        cloud_svc.EXTERNAL_KEYS_STATE.clear()
        cloud_svc.EXTERNAL_KEYS_STATE.update({
            "loaded_from_cloudinary": True,
            "preferred_active_key": base_key,
            "cloudinary_entries": [{"id": base_kid, "api_key": base_key, "added_at": "test"}],
        })
        cloud_svc.USER_EXT_KEYS_STORE.clear()
        cloud_svc.USER_EXT_KEYS_STORE.update({
            "loaded": True,
            "by_user": {
                "alice_test": {
                    "preferred_active_key": alice_key,
                    "entries": [{"id": alice_kid, "api_key": alice_key, "added_at": "test"}],
                },
                "bob_test": {
                    "preferred_active_key": bob_key,
                    "entries": [{"id": bob_kid, "api_key": bob_key, "added_at": "test"}],
                },
            },
        })

        with (
            patch.object(cloud_svc, "load_external_keys_from_cloudinary", return_value=cloud_svc.EXTERNAL_KEYS_STATE),
            patch.object(auth_keys_routes, "load_external_keys_from_cloudinary", return_value=cloud_svc.EXTERNAL_KEYS_STATE),
            patch.object(cloud_svc, "load_registered_user_ext_keys_store", return_value=cloud_svc.USER_EXT_KEYS_STORE),
            patch.object(auth_keys_routes, "load_registered_user_ext_keys_store", return_value=cloud_svc.USER_EXT_KEYS_STORE),
            patch.object(cloud_svc, "sync_external_keys_to_cloudinary", return_value=True),
            patch.object(auth_keys_routes, "sync_external_keys_to_cloudinary", return_value=True),
            patch.object(cloud_svc, "save_registered_user_ext_keys_store", return_value=True),
            patch.object(auth_keys_routes, "save_registered_user_ext_keys_store", return_value=True),
            patch.object(zernio_svc, "fetch_zernio_connected_accounts", return_value=[]),
        ):
            # Alice sees ONLY Alice's key
            r_a = self.client.get("/api/external_api/keys", headers=self.hdr_alice)
            self.assertEqual(r_a.status_code, 200)
            a_ids = [k["id"] for k in r_a.json().get("keys", [])]
            self.assertEqual(a_ids, [alice_kid])

            # Bob sees ONLY Bob's key
            r_b = self.client.get("/api/external_api/keys", headers=self.hdr_bob)
            self.assertEqual(r_b.status_code, 200)
            b_ids = [k["id"] for k in r_b.json().get("keys", [])]
            self.assertEqual(b_ids, [bob_kid])

            # Base Client sees ONLY base key(s) (ZERO user keys!)
            r_c = self.client.get("/api/external_api/keys", headers=self.hdr_client)
            self.assertEqual(r_c.status_code, 200)
            c_ids = [k["id"] for k in r_c.json().get("keys", [])]
            self.assertIn(base_kid, c_ids)
            self.assertNotIn(alice_kid, c_ids)
            self.assertNotIn(bob_kid, c_ids)

            # Master Admin sees ALL keys (base + Alice + Bob) with owner badges
            r_adm = self.client.get("/api/external_api/keys", headers=self.hdr_admin)
            self.assertEqual(r_adm.status_code, 200)
            adm_keys = r_adm.json().get("keys", [])
            adm_ids = [k["id"] for k in adm_keys]
            self.assertIn(base_kid, adm_ids)
            self.assertIn(alice_kid, adm_ids)
            self.assertIn(bob_kid, adm_ids)
            alice_entry = next(k for k in adm_keys if k["id"] == alice_kid)
            self.assertTrue(alice_entry.get("is_user_key"))
            self.assertEqual(alice_entry.get("owner_username"), "alice_test")

            # Bob cannot delete Alice's key
            r_del_cross = self.client.delete(f"/api/external_api/keys/{alice_kid}", headers=self.hdr_bob)
            self.assertIn(r_del_cross.status_code, (403, 404))
            self.assertEqual(len(cloud_svc.USER_EXT_KEYS_STORE["by_user"]["alice_test"]["entries"]), 1)

            # Client cannot delete Alice's key
            r_del_cli = self.client.delete(f"/api/external_api/keys/{alice_kid}", headers=self.hdr_client)
            self.assertIn(r_del_cli.status_code, (403, 404))
            self.assertEqual(len(cloud_svc.USER_EXT_KEYS_STORE["by_user"]["alice_test"]["entries"]), 1)

    def test_02_comment_actions_cross_tenant_403(self):
        cloud_svc.CLOUDINARY_COMMENTS_STORE.clear()
        cloud_svc.CLOUDINARY_COMMENTS_STORE.update({
            "loaded": True,
            "updated_at": "test",
            "posts": {
                "rec_base_1": {
                    "record_id": "rec_base_1",
                    "platform": "facebook",
                    "page_id": "acc_base_fb",
                    "page_name": "Base Official Page",
                    "zernio_post_id": "zp_base_1",
                    "account_id": "acc_base_fb",
                    "comments": {
                        "c_base_1": {"id": "c_base_1", "message": "Hello base", "replies": []},
                    },
                },
                "rec_alice_1": {
                    "record_id": "rec_alice_1",
                    "platform": "facebook",
                    "page_id": "acc_alice_fb",
                    "page_name": "Alice Bakery Page",
                    "zernio_post_id": "zp_alice_1",
                    "account_id": "acc_alice_fb",
                    "comments": {
                        "c_alice_1": {
                            "id": "c_alice_1",
                            "message": "Hello alice",
                            "replies": [{"id": "local_rep_alice_1", "message": "Local reply"}],
                        },
                    },
                },
            },
        })

        # Give Bob his own Zernio key so requests pass middleware and hit route-level 403 ownership guards
        bob_key = "sk_bob_comment_test_4444444444"
        cloud_svc.USER_EXT_KEYS_STORE.clear()
        cloud_svc.USER_EXT_KEYS_STORE.update({
            "loaded": True,
            "by_user": {
                "bob_test": {
                    "preferred_active_key": bob_key,
                    "entries": [{"id": cloud_svc._make_key_id(bob_key), "api_key": bob_key, "added_at": "test"}],
                },
            },
        })

        fake_db_rows = {
            "rec_alice_1": {
                "id": "rec_alice_1",
                "platform": "facebook",
                "page_id": "acc_alice_fb",
                "account_id": "acc_alice_fb",
                "account_name": "Alice Bakery Page",
                "post_type": "post",
                "caption": "Alice post",
                "media_preview_url": "",
                "scheduled_time": "2026-12-15 10:00",
                "status": "POSTED",
                "status_message": "",
                "external_post_id": "zp_alice_1",
                "permalink_url": "",
                "created_at": "2026-12-15 09:00",
            }
        }

        class _FakeMappingResult:
            def __init__(self, row):
                self._row = row
            def first(self):
                return self._row

        class _FakeExecResult:
            def __init__(self, row):
                self._row = row
            def mappings(self):
                return _FakeMappingResult(self._row)

        class _FakeConn:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, stmt, params=None):
                rid = (params or {}).get("id")
                return _FakeExecResult(fake_db_rows.get(rid))

        class _FakeEngine:
            def connect(self):
                return _FakeConn()
            def begin(self):
                return _FakeConn()

        def _fake_connected(record_dict, connected_accounts=None, connected_items=None):
            sc = cloud_svc.get_current_zernio_scope()
            aid = str(record_dict.get("account_id") or record_dict.get("page_id") or "")
            if sc == cloud_svc.ZERNIO_SCOPE_ADMIN_ALL:
                return True
            if sc == "":
                return aid == "acc_base_fb"
            if sc == "alice_test":
                return aid == "acc_alice_fb"
            if sc == "bob_test":
                return aid == "acc_bob_fb"
            return False

        with (
            patch.object(cloud_svc, "load_registered_user_ext_keys_store", return_value=cloud_svc.USER_EXT_KEYS_STORE),
            patch.object(comment_actions_routes, "db_engine", _FakeEngine()),
            patch.object(comments_routes, "db_engine", _FakeEngine()),
            patch.object(comments_routes, "refresh_connected_accounts_cache", return_value=[]),
            patch.object(comment_actions_routes, "is_post_account_connected", side_effect=_fake_connected),
            patch.object(comments_routes, "is_post_account_connected", side_effect=_fake_connected),
            patch.object(comment_actions_routes, "load_comments_store_from_cloudinary", return_value=cloud_svc.CLOUDINARY_COMMENTS_STORE),
            patch.object(comments_routes, "load_comments_store_from_cloudinary", return_value=cloud_svc.CLOUDINARY_COMMENTS_STORE),
            patch.object(comment_actions_routes, "save_comments_store_to_cloudinary", return_value=True),
            patch.object(comments_routes, "save_comments_store_to_cloudinary", return_value=True),
            patch.object(comments_routes, "save_comments_store_async", return_value=None),
        ):
            self.assertEqual(self.client.get("/api/posts/rec_alice_1/live_details", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.get("/api/posts/rec_alice_1/live_details", headers=self.hdr_client).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/mark_read", json={"record_id": "rec_alice_1", "comment_ids": ["c_alice_1"]}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/reply", json={"record_id": "rec_alice_1", "comment_id": "c_alice_1", "message": "intrusion"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/send_dm", json={"record_id": "rec_alice_1", "comment_id": "c_alice_1", "message": "intrusion"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/like", json={"record_id": "rec_alice_1", "comment_id": "c_alice_1", "action": "like"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/hide", json={"record_id": "rec_alice_1", "comment_id": "c_alice_1", "action": "hide"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/delete_reply", json={"record_id": "rec_alice_1", "parent_comment_id": "c_alice_1", "reply_id": "local_rep_alice_1"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/comments/dismiss", json={"record_id": "rec_alice_1", "comment_ids": ["c_alice_1"]}, headers=self.hdr_bob).status_code, 403)

            # Verify Alice's local reply was NOT deleted by Bob
            self.assertEqual(len(cloud_svc.CLOUDINARY_COMMENTS_STORE["posts"]["rec_alice_1"]["comments"]["c_alice_1"]["replies"]), 1)

            # Master Admin CAN delete Alice's local reply cleanly (200)
            r_adm_del = self.client.post("/api/comments/delete_reply", json={"record_id": "rec_alice_1", "parent_comment_id": "c_alice_1", "reply_id": "local_rep_alice_1"}, headers=self.hdr_admin)
            self.assertEqual(r_adm_del.status_code, 200)
            self.assertEqual(r_adm_del.json().get("status"), "success")

    def test_03_composio_email_calendar_contacts_3_tier(self):
        email_accounts_routes.EMAIL_HUB_STATE.clear()
        email_accounts_routes.EMAIL_HUB_STATE.update({
            "table_initialized": True,
            "loaded_from_cloud": True,
            "auth_config_ids": {},
            "inbox_snapshots": {},
            "accounts": [
                {"id": "em_base", "provider": "gmail", "email_address": "base@glennbot.test", "composio_entity_id": "glennbot_gmail_1", "owner_scope": "", "status": "connected"},
                {"id": "em_alice", "provider": "gmail", "email_address": "alice@gmail.test", "composio_entity_id": "gbuser_alice_test__gmail_1", "owner_scope": "alice_test", "status": "connected"},
                {"id": "em_bob", "provider": "gmail", "email_address": "bob@gmail.test", "composio_entity_id": "gbuser_bob_test__gmail_1", "owner_scope": "bob_test", "status": "connected"},
            ],
        })
        cal_sync_routes.CALENDAR_HUB_STATE.clear()
        cal_sync_routes.CALENDAR_HUB_STATE.update({
            "table_initialized": True,
            "loaded_from_cloud": True,
            "auth_config_ids": {},
            "accounts": [
                {"id": "cal_base", "provider": "google_calendar", "email_address": "basecal@glennbot.test", "composio_entity_id": "glennbot_cal_1", "owner_scope": ""},
                {"id": "cal_alice", "provider": "google_calendar", "email_address": "alicecal@gmail.test", "composio_entity_id": "gbuser_alice_test__cal_1", "owner_scope": "alice_test"},
                {"id": "cal_bob", "provider": "google_calendar", "email_address": "bobcal@gmail.test", "composio_entity_id": "gbuser_bob_test__cal_1", "owner_scope": "bob_test"},
            ],
            "events": [
                {"id": "ev_base", "account_id": "cal_base", "provider": "google_calendar", "subject": "Base Meeting", "start_iso": "2026-12-15T10:00:00+08:00"},
                {"id": "ev_alice", "account_id": "cal_alice", "provider": "google_calendar", "subject": "Alice Meeting", "start_iso": "2026-12-15T11:00:00+08:00"},
                {"id": "ev_bob", "account_id": "cal_bob", "provider": "google_calendar", "subject": "Bob Meeting", "start_iso": "2026-12-15T12:00:00+08:00"},
            ],
        })
        contacts_routes.CONTACTS_CRM_STATE.clear()
        contacts_routes.CONTACTS_CRM_STATE.update({
            "table_initialized": True,
            "loaded_from_cloud": True,
            "contacts": [
                {"id": "ct_base", "first_name": "Base", "last_name": "Lead", "email_address": "baselead@test.com", "owner_scope": ""},
                {"id": "ct_alice", "first_name": "Alice", "last_name": "VIP", "email_address": "alicevip@test.com", "owner_scope": "alice_test"},
                {"id": "ct_bob", "first_name": "Bob", "last_name": "VIP", "email_address": "bobvip@test.com", "owner_scope": "bob_test"},
            ],
        })

        def _mem_upsert_contact(contact, sync_cloud=True):
            c_list = contacts_routes.CONTACTS_CRM_STATE["contacts"]
            cid = str(contact.get("id") or "")
            saved_obj = dict(contact)
            for i, existing in enumerate(c_list):
                if str(existing.get("id") or "") == cid:
                    c_list[i] = saved_obj
                    return saved_obj
            c_list.insert(0, saved_obj)
            return saved_obj

        with (
            patch.object(email_accounts_routes, "_load_email_hub_state", return_value=email_accounts_routes.EMAIL_HUB_STATE),
            patch.object(email_accounts_routes, "_save_email_hub_to_cloudinary", return_value=None),
            patch.object(email_accounts_routes, "_discover_composio_email_accounts", return_value=[]),
            patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=cal_sync_routes.CALENDAR_HUB_STATE),
            patch.object(cal_sync_routes, "_save_calendar_hub_to_cloudinary", return_value=None),
            patch.object(contacts_routes, "_load_crm_contacts_state", side_effect=lambda *a, **kw: list(contacts_routes.CONTACTS_CRM_STATE["contacts"])),
            patch.object(contacts_routes, "_save_crm_contacts_to_cloudinary", return_value=None),
            patch.object(contacts_routes, "_upsert_crm_contact_in_db", side_effect=_mem_upsert_contact),
        ):
            # --- EMAIL ---
            self.assertEqual([a["id"] for a in self.client.get("/api/email/accounts", headers=self.hdr_alice).json()["accounts"]], ["em_alice"])
            self.assertEqual([a["id"] for a in self.client.get("/api/email/accounts", headers=self.hdr_bob).json()["accounts"]], ["em_bob"])
            self.assertEqual([a["id"] for a in self.client.get("/api/email/accounts", headers=self.hdr_client).json()["accounts"]], ["em_base"])
            adm_em = self.client.get("/api/email/accounts", headers=self.hdr_admin).json()["accounts"]
            self.assertEqual({a["id"] for a in adm_em}, {"em_base", "em_alice", "em_bob"})
            self.assertEqual(next(a for a in adm_em if a["id"] == "em_alice")["owner_username"], "alice_test")
            self.assertEqual(next(a for a in adm_em if a["id"] == "em_base")["owner_username"], "")
            self.assertEqual(self.client.delete("/api/email/accounts/em_alice", headers=self.hdr_bob).status_code, 403)

            # --- CALENDAR ---
            self.assertEqual([a["id"] for a in self.client.get("/api/calendar/accounts", headers=self.hdr_alice).json()["accounts"]], ["cal_alice"])
            self.assertEqual([a["id"] for a in self.client.get("/api/calendar/accounts", headers=self.hdr_client).json()["accounts"]], ["cal_base"])
            adm_cal = self.client.get("/api/calendar/accounts", headers=self.hdr_admin).json()["accounts"]
            self.assertEqual({a["id"] for a in adm_cal}, {"cal_base", "cal_alice", "cal_bob"})
            self.assertEqual(next(a for a in adm_cal if a["id"] == "cal_alice")["owner_username"], "alice_test")

            self.assertEqual([e["id"] for e in self.client.get("/api/calendar/events?sync_external=false", headers=self.hdr_alice).json()["events"]], ["ev_alice"])
            self.assertEqual([e["id"] for e in self.client.get("/api/calendar/events?sync_external=false", headers=self.hdr_client).json()["events"]], ["ev_base"])
            adm_ev = self.client.get("/api/calendar/events?sync_external=false", headers=self.hdr_admin).json()["events"]
            self.assertEqual({e["id"] for e in adm_ev}, {"ev_base", "ev_alice", "ev_bob"})
            self.assertEqual(next(e for e in adm_ev if e["id"] == "ev_bob")["owner_username"], "bob_test")

            # --- CRM CONTACTS ---
            self.assertEqual([c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_alice).json()["contacts"]], ["ct_alice"])
            self.assertEqual([c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_bob).json()["contacts"]], ["ct_bob"])
            self.assertEqual([c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_client).json()["contacts"]], ["ct_base"])
            adm_cts = self.client.get("/api/contacts", headers=self.hdr_admin).json()["contacts"]
            self.assertEqual({c["id"] for c in adm_cts}, {"ct_base", "ct_alice", "ct_bob"})
            self.assertEqual(next(c for c in adm_cts if c["id"] == "ct_alice")["owner_username"], "alice_test")

            # Cross-tenant update/delete/open-chat blocked with 403
            self.assertEqual(self.client.put("/api/contacts/ct_alice", json={"first_name": "Hacked"}, headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.delete("/api/contacts/ct_alice", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.post("/api/contacts/open-chat", json={"contact_id": "ct_alice", "platform": "whatsapp"}, headers=self.hdr_bob).status_code, 403)

            # Admin edits Alice's contact -> preserves Alice's owner_scope so Client still does NOT see it!
            r_adm_edit = self.client.put("/api/contacts/ct_alice", json={"first_name": "AliceEdited"}, headers=self.hdr_admin)
            self.assertEqual(r_adm_edit.status_code, 200)
            self.assertEqual(r_adm_edit.json()["contact"]["owner_username"], "alice_test")
            self.assertEqual([c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_client).json()["contacts"]], ["ct_base"])

            # Admin creates a brand new contact -> base "" scope (synced with Client, NOT leaked to Alice/Bob)
            r_adm_new = self.client.post("/api/contacts", json={"first_name": "AdminNew", "last_name": "Contact", "email_address": "adminnew@test.com"}, headers=self.hdr_admin)
            self.assertEqual(r_adm_new.status_code, 200)
            new_cid = r_adm_new.json()["contact"]["id"]
            self.assertEqual(r_adm_new.json()["contact"]["owner_username"], "")
            self.assertIn(new_cid, [c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_client).json()["contacts"]])
            self.assertNotIn(new_cid, [c["id"] for c in self.client.get("/api/contacts", headers=self.hdr_alice).json()["contacts"]])

    def test_04_drive_files_and_spreadsheets_3_tier(self):
        files_routes.FILES_VAULT_STORE.clear()
        files_routes.FILES_VAULT_STORE.update({
            "loaded": True,
            "updated_at": "test",
            "files": [
                {"file_id": "file_root_1", "owner_scope": "", "filename": "RootDeck.pdf", "content_type": "application/pdf", "gdrive_file_id": "gd_root_1"},
                {"file_id": "file_client_1", "owner_scope": self.client_uid, "filename": "ClientDoc.pdf", "content_type": "application/pdf", "gdrive_file_id": "gd_client_1"},
                {"file_id": "file_alice_1", "owner_scope": "alice_test", "filename": "AliceSheet.xlsx", "content_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "gdrive_file_id": "gd_alice_1"},
                {"file_id": "file_bob_1", "owner_scope": "bob_test", "filename": "BobNotes.pdf", "content_type": "application/pdf", "gdrive_file_id": "gd_bob_1"},
            ],
        })
        spreadsheet_routes.SPREADSHEETS_STORE.clear()
        spreadsheet_routes.SPREADSHEETS_STORE.update({
            "loaded": True,
            "last_gdrive_sync_ts": 0.0,
            "workbooks": [
                {"workbook_id": "wb_root_1", "file_id": "file_root_wb", "owner_scope": "", "title": "RootBook.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "Root"}}]},
                {"workbook_id": "wb_client_1", "file_id": "file_client_wb", "owner_scope": self.client_uid, "title": "ClientBook.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "Client"}}]},
                {"workbook_id": "wb_alice_1", "file_id": "file_alice_1", "owner_scope": "alice_test", "title": "AliceSheet.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "Alice"}}]},
                {"workbook_id": "wb_bob_1", "file_id": "file_bob_wb", "owner_scope": "bob_test", "title": "BobBook.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "Bob"}}]},
            ],
        })
        internal_api_routes.INTERNAL_API_STATE.clear()
        internal_api_routes.INTERNAL_API_STATE.update({
            "table_initialized": True,
            "loaded_from_cloud": True,
            "keys": [{"id": "v1_k1", "api_key": "gb_v1_test_secret_key", "name": "TestV1", "status": "ACTIVE"}],
            "n8n_webhook_url": "",
            "n8n_webhook_secret": "test",
            "n8n_events": {},
        })

        with (
            patch.object(files_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
            patch.object(files_routes, "_save_files_vault_store", return_value=True),
            patch.object(files_routes, "is_gdrive_authorized", return_value=False),
            patch.object(spreadsheet_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
            patch.object(spreadsheet_routes, "_save_files_vault_store", return_value=True),
            patch.object(spreadsheet_routes, "_load_spreadsheets_store", return_value=spreadsheet_routes.SPREADSHEETS_STORE),
            patch.object(spreadsheet_routes, "_save_spreadsheets_store", return_value=True),
            patch.object(spreadsheet_routes, "is_gdrive_authorized", return_value=False),
            patch.object(gdrive_svc, "is_gdrive_authorized", return_value=False),
            patch.object(internal_api_routes, "_load_internal_api_state", return_value=internal_api_routes.INTERNAL_API_STATE),
        ):
            # Files Vault isolation
            self.assertEqual([f["file_id"] for f in self.client.get("/api/files", headers=self.hdr_alice).json()["files"]], ["file_alice_1"])
            self.assertEqual([f["file_id"] for f in self.client.get("/api/files", headers=self.hdr_bob).json()["files"]], ["file_bob_1"])
            self.assertEqual([f["file_id"] for f in self.client.get("/api/files", headers=self.hdr_client).json()["files"]], ["file_client_1"])

            # /api/v1/files strictly returns base/Root files only!
            r_v1 = self.client.get("/api/v1/files", headers={"X-API-Key": "gb_v1_test_secret_key"})
            self.assertEqual(r_v1.status_code, 200)
            self.assertEqual([f["file_id"] for f in r_v1.json()["files"]], ["file_root_1"])
            self.assertEqual(self.client.get("/api/v1/files/file_alice_1", headers={"X-API-Key": "gb_v1_test_secret_key"}).status_code, 404)

            # Master Admin sees Root + ALL user subfolders + folder filter metadata
            r_adm_f = self.client.get("/api/files", headers=self.hdr_admin).json()
            self.assertTrue(r_adm_f["is_admin"])
            self.assertEqual({f["file_id"] for f in r_adm_f["files"]}, {"file_root_1", "file_client_1", "file_alice_1", "file_bob_1"})
            folder_scopes = [x["scope"] for x in r_adm_f["folders"]]
            self.assertIn("", folder_scopes)
            self.assertIn("alice_test", folder_scopes)
            self.assertIn("bob_test", folder_scopes)

            # Master Admin folder query filter
            r_adm_root = self.client.get("/api/files?folder=root", headers=self.hdr_admin).json()
            self.assertEqual([f["file_id"] for f in r_adm_root["files"]], ["file_root_1"])
            r_adm_alice = self.client.get("/api/files?folder=alice_test", headers=self.hdr_admin).json()
            self.assertEqual([f["file_id"] for f in r_adm_alice["files"]], ["file_alice_1"])

            # Cross-tenant stream / gdrive-media / download / delete -> 403
            self.assertEqual(self.client.get("/api/files/file_alice_1/stream", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.get("/api/gdrive-media/gd_alice_1", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.get("/api/files/file_alice_1/download", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.delete("/api/files/file_alice_1", headers=self.hdr_bob).status_code, 403)

            # Spreadsheets isolation
            self.assertEqual([w["workbook_id"] for w in self.client.get("/api/spreadsheets?sync_gdrive=false", headers=self.hdr_alice).json()["workbooks"]], ["wb_alice_1"])
            self.assertEqual([w["workbook_id"] for w in self.client.get("/api/spreadsheets?sync_gdrive=false", headers=self.hdr_bob).json()["workbooks"]], ["wb_bob_1"])
            self.assertEqual([w["workbook_id"] for w in self.client.get("/api/spreadsheets?sync_gdrive=false", headers=self.hdr_client).json()["workbooks"]], ["wb_client_1"])

            adm_wbs = self.client.get("/api/spreadsheets?sync_gdrive=false", headers=self.hdr_admin).json()["workbooks"]
            self.assertEqual({w["workbook_id"] for w in adm_wbs}, {"wb_root_1", "wb_client_1", "wb_alice_1", "wb_bob_1"})
            self.assertEqual(next(w for w in adm_wbs if w["workbook_id"] == "wb_alice_1")["folder_name"], "alice_test")
            self.assertEqual(next(w for w in adm_wbs if w["workbook_id"] == "wb_root_1")["folder_name"], "Root")

            # Cross-tenant spreadsheet download/delete -> 403
            self.assertEqual(self.client.get("/api/spreadsheets/wb_alice_1/download", headers=self.hdr_bob).status_code, 403)
            self.assertEqual(self.client.delete("/api/spreadsheets/wb_alice_1", headers=self.hdr_bob).status_code, 403)

            # Admin saving an existing Alice spreadsheet preserves owner_scope == "alice_test"
            fake_gd = {"gdrive_file_id": "gd_alice_1", "gdrive_file_name": "AliceSheet.xlsx", "web_view_link": ""}
            with (
                patch.object(spreadsheet_routes, "is_gdrive_authorized", return_value=True),
                patch.object(spreadsheet_routes, "_ensure_drive_folder_for_scope", return_value="folder_alice"),
                patch.object(spreadsheet_routes, "_upload_or_update_spreadsheet_on_gdrive", return_value=fake_gd),
                patch.object(spreadsheet_routes, "_register_or_update_spreadsheet_in_files_vault", side_effect=lambda **kw: {"file_id": kw["py_file_id"], "owner_scope": kw.get("owner_scope", ""), "filename": kw["filename"]}),
            ):
                r_save = self.client.post(
                    "/api/spreadsheets/save",
                    json={
                        "workbook_id": "wb_alice_1",
                        "title": "AliceSheet.xlsx",
                        "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "UpdatedByAdmin"}}],
                    },
                    headers=self.hdr_admin,
                )
                self.assertEqual(r_save.status_code, 200)
                self.assertEqual(r_save.json()["workbook"]["owner_scope"], "alice_test")
                self.assertEqual(len(r_save.json()["workbooks"]), 4)

    def test_05_sms_logs_internal_api_automations_rbac(self):
        # Logs & Internal API strictly Admin-only
        self.assertEqual(self.client.get("/api/python-logs", headers=self.hdr_alice).status_code, 403)
        self.assertEqual(self.client.get("/api/python-logs", headers=self.hdr_client).status_code, 403)
        self.assertEqual(self.client.get("/api/python-logs", headers=self.hdr_admin).status_code, 200)

        self.assertEqual(self.client.get("/api/internal-api/config", headers=self.hdr_alice).status_code, 403)
        self.assertEqual(self.client.get("/api/internal-api/config", headers=self.hdr_client).status_code, 403)
        self.assertEqual(self.client.get("/api/internal-api/config", headers=self.hdr_admin).status_code, 200)

        # TextBee SMS strictly isolated for Registered Users: GET returns sanitized empty payload (zero API key leak), POST returns 403
        r_sms_status = self.client.get("/api/sms/textbee/status", headers=self.hdr_alice)
        self.assertEqual(r_sms_status.status_code, 200)
        sms_data = r_sms_status.json()
        self.assertTrue(sms_data.get("isolated"))
        self.assertFalse(sms_data.get("configured"))
        self.assertEqual(sms_data.get("api_key", ""), "")
        self.assertEqual(self.client.post("/api/sms/textbee/send", json={"phone": "+639171234567", "message": "hi"}, headers=self.hdr_alice).status_code, 403)
        self.assertEqual(self.client.post("/api/sms/textbee/config", json={"api_key": "fake"}, headers=self.hdr_alice).status_code, 403)

        # Automations read-only for Client & Registered Users (write blocked 403)
        self.assertEqual(self.client.post("/api/automations/workflows/save", json={"name": "Blocked"}, headers=self.hdr_alice).status_code, 403)
        self.assertEqual(self.client.post("/api/automations/workflows/save", json={"name": "Blocked"}, headers=self.hdr_client).status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
