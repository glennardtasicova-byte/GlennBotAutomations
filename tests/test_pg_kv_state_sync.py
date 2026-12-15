import copy
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, text

import core.database as db_mod
import services.cloudinary_service as cloud_svc
import services.gdrive_service as gdrive_svc
import routers.sms_routes as sms_routes
import routers.settings_rbac_routes as settings_routes
import routers.files_routes as files_routes
import routers.spreadsheet_routes as sheet_routes
import routers.automations_routes as auto_routes


class TestPostgreSQLKVStateSync(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmp_dir.name, "test_kv_state.db")
        self._orig_engine = db_mod.db_engine
        self._orig_ready = db_mod._KV_STATE_TABLE_READY
        db_mod.db_engine = create_engine(
            f"sqlite:///{self._db_path}",
            connect_args={"check_same_thread": False},
        )
        db_mod._KV_STATE_TABLE_READY = False
        db_mod._ensure_kv_state_table()

        # Snapshot in-memory module caches so tests never leak state
        self._snap_user_ext = copy.deepcopy(cloud_svc.USER_EXT_KEYS_STORE)
        self._snap_ext_keys = copy.deepcopy(cloud_svc.EXTERNAL_KEYS_STATE)
        self._snap_comments = copy.deepcopy(cloud_svc.CLOUDINARY_COMMENTS_STORE)
        self._snap_messages = copy.deepcopy(cloud_svc.CLOUDINARY_MESSAGES_STORE)
        self._snap_gdrive = copy.deepcopy(gdrive_svc.GDRIVE_AUTH_CACHE)
        self._snap_textbee = copy.deepcopy(sms_routes.TEXTBEE_RUNTIME_CONFIG)
        self._snap_settings = copy.deepcopy(settings_routes.USER_SETTINGS_PROFILES_STORE)
        self._snap_files = copy.deepcopy(files_routes.FILES_VAULT_STORE)
        self._snap_sheets = copy.deepcopy(sheet_routes.SPREADSHEETS_STORE)
        self._snap_auto = copy.deepcopy(auto_routes.AUTOMATIONS_CANVAS_STATE)
        self._snap_paypal = copy.deepcopy(auto_routes.PAYPAL_RUNTIME_STATE)

    def tearDown(self):
        db_mod.db_engine.dispose()
        db_mod.db_engine = self._orig_engine
        db_mod._KV_STATE_TABLE_READY = self._orig_ready

        cloud_svc.USER_EXT_KEYS_STORE.clear()
        cloud_svc.USER_EXT_KEYS_STORE.update(self._snap_user_ext)
        cloud_svc.EXTERNAL_KEYS_STATE.clear()
        cloud_svc.EXTERNAL_KEYS_STATE.update(self._snap_ext_keys)
        cloud_svc.CLOUDINARY_COMMENTS_STORE.clear()
        cloud_svc.CLOUDINARY_COMMENTS_STORE.update(self._snap_comments)
        cloud_svc.CLOUDINARY_MESSAGES_STORE.clear()
        cloud_svc.CLOUDINARY_MESSAGES_STORE.update(self._snap_messages)
        gdrive_svc.GDRIVE_AUTH_CACHE.clear()
        gdrive_svc.GDRIVE_AUTH_CACHE.update(self._snap_gdrive)
        sms_routes.TEXTBEE_RUNTIME_CONFIG.clear()
        sms_routes.TEXTBEE_RUNTIME_CONFIG.update(self._snap_textbee)
        settings_routes.USER_SETTINGS_PROFILES_STORE.clear()
        settings_routes.USER_SETTINGS_PROFILES_STORE.update(self._snap_settings)
        files_routes.FILES_VAULT_STORE.clear()
        files_routes.FILES_VAULT_STORE.update(self._snap_files)
        sheet_routes.SPREADSHEETS_STORE.clear()
        sheet_routes.SPREADSHEETS_STORE.update(self._snap_sheets)
        auto_routes.AUTOMATIONS_CANVAS_STATE.clear()
        auto_routes.AUTOMATIONS_CANVAS_STATE.update(self._snap_auto)
        auto_routes.PAYPAL_RUNTIME_STATE.clear()
        auto_routes.PAYPAL_RUNTIME_STATE.update(self._snap_paypal)
        self._tmp_dir.cleanup()

    def test_01_kv_table_crud_and_upsert(self):
        self.assertIsNone(db_mod.db_load_kv_state("missing_key"))
        self.assertFalse(db_mod.db_save_kv_state("", {"a": 1}))

        ok1 = db_mod.db_save_kv_state("sample_state", {"v": 1, "items": ["x"]})
        self.assertTrue(ok1)
        self.assertEqual(db_mod.db_load_kv_state("sample_state"), {"v": 1, "items": ["x"]})

        ok2 = db_mod.db_save_kv_state("sample_state", {"v": 2, "items": ["x", "y"]})
        self.assertTrue(ok2)
        self.assertEqual(db_mod.db_load_kv_state("sample_state"), {"v": 2, "items": ["x", "y"]})
        self.assertEqual(db_mod.db_list_kv_state_keys(), ["sample_state"])

    def test_02_cloudinary_auto_backfills_into_db_and_db_wins_on_next_read(self):
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "version": 1,
            "profiles": {"admin:test@example.com": {"theme": "dark", "soundVolume": 50}},
        }
        settings_routes.USER_SETTINGS_PROFILES_STORE["loaded"] = False
        settings_routes.USER_SETTINGS_PROFILES_STORE["profiles"] = {}

        with (
            patch.object(settings_routes, "CLOUDINARY_CLOUD_NAME", "demo"),
            patch.object(settings_routes, "CLOUDINARY_API_KEY", "k"),
            patch.object(settings_routes, "CLOUDINARY_API_SECRET", "s"),
            patch.object(settings_routes, "LOCAL_USER_SETTINGS_CACHE_PATH", os.path.join(self._tmp_dir.name, "no_local.json")),
            patch.object(settings_routes.cloudinary.api, "resource", return_value={"secure_url": "https://cdn.example/settings.json"}) as mock_res,
            patch.object(settings_routes.HTTP_SESSION, "get", return_value=fake_resp),
        ):
            st = settings_routes._load_user_settings_profiles_store(force_cloud=True)
            self.assertEqual(st["profiles"]["admin:test@example.com"]["theme"], "dark")
            self.assertEqual(mock_res.call_count, 1)

            # Verify automatic backfill into glennbot_kv_state
            persisted = db_mod.db_load_kv_state("user_settings_profiles_v1")
            self.assertIsNotNone(persisted)
            self.assertEqual(persisted["profiles"]["admin:test@example.com"]["theme"], "dark")

            # Reset in-memory cache and reload: must read from PostgreSQL WITHOUT touching Cloudinary!
            settings_routes.USER_SETTINGS_PROFILES_STORE["loaded"] = False
            settings_routes.USER_SETTINGS_PROFILES_STORE["profiles"] = {}
            st2 = settings_routes._load_user_settings_profiles_store(force_cloud=True)
            self.assertEqual(st2["profiles"]["admin:test@example.com"]["theme"], "dark")
            self.assertEqual(mock_res.call_count, 1)

    def test_03_all_11_stores_persist_and_reload_purely_via_db_without_cloudinary(self):
        no_cache = lambda name: os.path.join(self._tmp_dir.name, f"{name}.json")

        # 1. registered_user_external_keys_v1
        with (
            patch.object(cloud_svc, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(cloud_svc, "USER_EXT_KEYS_CACHE_PATH", no_cache("user_ext")),
        ):
            cloud_svc.USER_EXT_KEYS_STORE["by_user"] = {"alice": {"entries": [{"api_key": "zk_alice_1"}]}}
            cloud_svc.USER_EXT_KEYS_STORE["loaded"] = True
            self.assertTrue(cloud_svc.save_registered_user_ext_keys_store())
            os.remove(no_cache("user_ext"))
            cloud_svc.USER_EXT_KEYS_STORE["by_user"] = {}
            cloud_svc.USER_EXT_KEYS_STORE["loaded"] = False
            reloaded = cloud_svc.load_registered_user_ext_keys_store(force_cloud=True)
            self.assertEqual(reloaded["by_user"]["alice"]["entries"][0]["api_key"], "zk_alice_1")

        # 2. zernio_api_keys_v1
        with patch.object(cloud_svc, "CLOUDINARY_CLOUD_NAME", ""):
            cloud_svc.EXTERNAL_KEYS_STATE["cloudinary_entries"] = [{"id": "k1", "api_key": "zk_base_99", "forced_in_use": True}]
            cloud_svc.EXTERNAL_KEYS_STATE["preferred_active_key"] = "zk_base_99"
            self.assertTrue(cloud_svc.sync_external_keys_to_cloudinary())
            cloud_svc.EXTERNAL_KEYS_STATE["cloudinary_entries"] = []
            cloud_svc.EXTERNAL_KEYS_STATE["preferred_active_key"] = ""
            cloud_svc.load_external_keys_from_cloudinary()
            self.assertEqual(cloud_svc.EXTERNAL_KEYS_STATE["preferred_active_key"], "zk_base_99")
            self.assertEqual(cloud_svc.EXTERNAL_KEYS_STATE["cloudinary_entries"][0]["api_key"], "zk_base_99")

        # 3. comments_notifications_v1
        with patch.object(cloud_svc, "CLOUDINARY_CLOUD_NAME", ""):
            cloud_svc.CLOUDINARY_COMMENTS_STORE["posts"] = {"post_1": {"comments": {"c1": {"text": "Hello"}}}}
            cloud_svc.CLOUDINARY_COMMENTS_STORE["authors"] = {"a1": {"name": "Juan"}}
            self.assertTrue(cloud_svc.save_comments_store_to_cloudinary())
            cloud_svc.CLOUDINARY_COMMENTS_STORE["posts"] = {}
            cloud_svc.CLOUDINARY_COMMENTS_STORE["authors"] = {}
            cloud_svc.load_comments_store_from_cloudinary()
            self.assertIn("post_1", cloud_svc.CLOUDINARY_COMMENTS_STORE["posts"])

        # 4. messages_inbox_v1
        with patch.object(cloud_svc, "CLOUDINARY_CLOUD_NAME", ""):
            cloud_svc.CLOUDINARY_MESSAGES_STORE["conversations"] = {"conv_1": {"messages": [{"id": "m1"}]}}
            cloud_svc.CLOUDINARY_MESSAGES_STORE["deleted_message_ids"] = ["m_old"]
            self.assertTrue(cloud_svc.save_messages_store_to_cloudinary())
            cloud_svc.CLOUDINARY_MESSAGES_STORE["conversations"] = {}
            cloud_svc.CLOUDINARY_MESSAGES_STORE["deleted_message_ids"] = []
            cloud_svc.load_messages_store_from_cloudinary()
            self.assertIn("conv_1", cloud_svc.CLOUDINARY_MESSAGES_STORE["conversations"])
            self.assertEqual(cloud_svc.CLOUDINARY_MESSAGES_STORE["deleted_message_ids"], ["m_old"])

        # 5. google_drive_oauth_token_v1
        with (
            patch.object(gdrive_svc, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(gdrive_svc, "LOCAL_GDRIVE_TOKEN_CACHE_PATH", no_cache("gdrive")),
            patch.object(gdrive_svc, "BASE_DIR", self._tmp_dir.name),
            patch.object(gdrive_svc, "GOOGLE_DRIVE_REFRESH_TOKEN", ""),
            patch.dict(os.environ, {"GOOGLE_DRIVE_REFRESH_TOKEN": ""}, clear=False),
        ):
            gdrive_svc._save_gdrive_auth_store(refresh_token="rt_test_123", folder_id="fld_abc", connected_email="owner@example.com")
            os.remove(no_cache("gdrive"))
            gdrive_svc.GDRIVE_AUTH_CACHE.update({"loaded": False, "refresh_token": "", "folder_id": "", "connected_email": ""})
            st = gdrive_svc._load_gdrive_auth_store(force_cloud=True)
            self.assertEqual(st["refresh_token"], "rt_test_123")
            self.assertEqual(st["folder_id"], "fld_abc")

        # 6. textbee_sms_config_v1
        with (
            patch.object(sms_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.dict(os.environ, {"TEXTBEE_API_KEY": "", "TEXTBEE_DEVICE_ID": "", "TEXTBEE_SIM_SUBSCRIPTION_ID": "", "TEXTBEE_WEBHOOK_SECRET": ""}, clear=False),
        ):
            sms_routes._save_textbee_config_to_cloudinary({
                "api_key": "tb_key_xyz",
                "device_id": "6600112233445566778899aa",
                "sim_subscription_id": "1",
                "webhook_secret": "wh_sec_1",
            })
            sms_routes.TEXTBEE_RUNTIME_CONFIG["loaded"] = False
            sms_routes.TEXTBEE_API_KEY = ""
            sms_routes.TEXTBEE_DEVICE_ID = ""
            cfg = sms_routes._load_textbee_config_from_cloudinary()
            self.assertEqual(cfg["api_key"], "tb_key_xyz")
            self.assertEqual(cfg["device_id"], "6600112233445566778899aa")

        # 7. user_settings_profiles_v1
        with (
            patch.object(settings_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(settings_routes, "LOCAL_USER_SETTINGS_CACHE_PATH", no_cache("settings")),
        ):
            settings_routes.USER_SETTINGS_PROFILES_STORE["profiles"] = {"client:demo": {"theme": "light"}}
            self.assertTrue(settings_routes._save_user_settings_profiles_store())
            os.remove(no_cache("settings"))
            settings_routes.USER_SETTINGS_PROFILES_STORE["profiles"] = {}
            settings_routes.USER_SETTINGS_PROFILES_STORE["loaded"] = False
            st = settings_routes._load_user_settings_profiles_store(force_cloud=True)
            self.assertEqual(st["profiles"]["client:demo"]["theme"], "light")

        # 8. files_vault_v1
        with (
            patch.object(files_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(files_routes, "LOCAL_FILES_VAULT_CACHE_PATH", no_cache("files")),
        ):
            files_routes.FILES_VAULT_STORE["files"] = [{"file_id": "file_abc123", "filename": "promo.mp4", "gdrive_file_id": "gd_999"}]
            self.assertTrue(files_routes._save_files_vault_store())
            os.remove(no_cache("files"))
            files_routes.FILES_VAULT_STORE["files"] = []
            files_routes.FILES_VAULT_STORE["loaded"] = False
            st = files_routes._load_files_vault_store(force_cloud=True)
            self.assertEqual(st["files"][0]["gdrive_file_id"], "gd_999")

        # 9. spreadsheets_store_v1
        with (
            patch.object(sheet_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(sheet_routes, "LOCAL_SPREADSHEETS_CACHE_PATH", no_cache("sheets")),
        ):
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = [{
                "id": "wb_script",
                "name": "Script.xlsx",
                "gdrive_file_id": "gd_script_1",
                "sheets": [{"name": "Sheet1", "rows": [["Q", "A"]]}],
            }]
            self.assertTrue(sheet_routes._save_spreadsheets_store())
            os.remove(no_cache("sheets"))
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = []
            sheet_routes.SPREADSHEETS_STORE["loaded"] = False
            st = sheet_routes._load_spreadsheets_store(force_cloud=True)
            self.assertEqual(st["workbooks"][0]["name"], "Script.xlsx")

        # 10. automations_canvas_workflows_v1
        with (
            patch.object(auto_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(auto_routes, "LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH", no_cache("automations")),
        ):
            auto_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [{"id": "wf_custom_1", "name": "Custom Flow", "enabled": True}]
            auto_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = [{"run_id": "run_1", "status": "ok"}]
            self.assertTrue(auto_routes._save_automations_canvas_state(sync_cloud=True))
            os.remove(no_cache("automations"))
            auto_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = []
            auto_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
            auto_routes.AUTOMATIONS_CANVAS_STATE["loaded"] = False
            st = auto_routes._load_automations_canvas_state(force_cloud=True)
            self.assertEqual(st["workflows"][0]["id"], "wf_custom_1")
            self.assertEqual(st["execution_history"][0]["run_id"], "run_1")

        # 11. paypal_config_v1
        with (
            patch.object(auto_routes, "CLOUDINARY_CLOUD_NAME", ""),
            patch.object(auto_routes, "LOCAL_PAYPAL_CONFIG_CACHE_PATH", no_cache("paypal")),
            patch.object(auto_routes, "PAYPAL_CLIENT_ID", ""),
            patch.object(auto_routes, "PAYPAL_CLIENT_SECRET", ""),
            patch.dict(os.environ, {"PAYPAL_CLIENT_ID": "", "PAYPAL_CLIENT_SECRET": ""}, clear=False),
        ):
            auto_routes.PAYPAL_RUNTIME_STATE.update({
                "client_id": "pp_cid_1",
                "client_secret": "pp_sec_1",
                "mode": "live",
                "transactions": [{"id": "tx_1"}],
            })
            auto_routes._save_paypal_backend_config(sync_cloud=True)
            os.remove(no_cache("paypal"))
            auto_routes.PAYPAL_RUNTIME_STATE.update({
                "loaded": False,
                "client_id": "",
                "client_secret": "",
                "mode": "sandbox",
                "transactions": [],
            })
            st = auto_routes._load_paypal_backend_config(force_cloud=True)
            self.assertEqual(st["client_id"], "pp_cid_1")
            self.assertEqual(st["mode"], "live")
            self.assertEqual(st["transactions"][0]["id"], "tx_1")

        # Confirm all 11 canonical state keys are stored in glennbot_kv_state!
        expected_11 = sorted([
            "automations_canvas_workflows_v1",
            "comments_notifications_v1",
            "files_vault_v1",
            "google_drive_oauth_token_v1",
            "messages_inbox_v1",
            "paypal_config_v1",
            "registered_user_external_keys_v1",
            "spreadsheets_store_v1",
            "textbee_sms_config_v1",
            "user_settings_profiles_v1",
            "zernio_api_keys_v1",
        ])
        self.assertEqual(db_mod.db_list_kv_state_keys(), expected_11)


if __name__ == "__main__":
    unittest.main()
