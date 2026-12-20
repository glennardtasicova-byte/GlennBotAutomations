import unittest
from unittest.mock import patch

import main  # noqa: F401
import routers.files_routes as files_routes
import routers.spreadsheet_routes as sheet_routes


class _FakeHttpResp:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


class TestFilesAndSpreadsheetsSyncReconciliation(unittest.TestCase):
    def test_01_transient_gdrive_patch_error_never_creates_duplicate_spreadsheet(self):
        patch_calls = []

        def fake_patch(url, headers=None, data=None, timeout=None):
            patch_calls.append(url)
            return _FakeHttpResp(503, {}, "Service Unavailable")

        with (
            patch.object(sheet_routes, "is_gdrive_authorized", return_value=True),
            patch.object(sheet_routes, "gdrive_get_access_token", return_value="tok_test"),
            patch.object(sheet_routes.HTTP_SESSION, "patch", side_effect=fake_patch),
            patch.object(sheet_routes, "upload_media_to_gdrive") as mock_upload,
            patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                sheet_routes._upload_or_update_spreadsheet_on_gdrive(
                    xlsx_bytes=b"PK\x03\x04fake",
                    filename="Conversations.xlsx",
                    existing_gdrive_file_id="1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                    py_file_id="file_conv_live",
                )
            self.assertIn("Refusing to upload a duplicate copy", str(ctx.exception))
            self.assertEqual(len(patch_calls), 2)
            mock_upload.assert_not_called()

    def test_02_register_spreadsheet_deduplicates_same_filename_in_files_vault(self):
        orig_files = list(files_routes.FILES_VAULT_STORE.get("files") or [])
        try:
            files_routes.FILES_VAULT_STORE["files"] = [
                {
                    "file_id": "file_old_15",
                    "owner_scope": "",
                    "filename": "Conversations.xlsx",
                    "gdrive_file_id": "gd_old_15_rows",
                    "web_view_link": "https://drive.google.com/file/d/gd_old_15_rows/view",
                },
                {
                    "file_id": "file_live_33",
                    "owner_scope": "",
                    "filename": "Conversations.xlsx",
                    "gdrive_file_id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                    "web_view_link": "https://drive.google.com/file/d/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT/view",
                },
                {
                    "file_id": "file_other_user",
                    "owner_scope": "client_alice",
                    "filename": "Conversations.xlsx",
                    "gdrive_file_id": "gd_alice_copy",
                },
            ]
            with (
                patch.object(sheet_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
                patch.object(sheet_routes, "_save_files_vault_store", return_value=True),
            ):
                rec = sheet_routes._register_or_update_spreadsheet_in_files_vault(
                    py_file_id="file_live_33",
                    filename="Conversations.xlsx",
                    size_bytes=329304,
                    gdrive_info={
                        "gdrive_file_id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                        "gdrive_file_name": "Conversations.xlsx",
                        "web_view_link": "https://docs.google.com/spreadsheets/d/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT/edit",
                    },
                    workbook_id="wb_conv_live",
                    owner_scope="",
                )
            self.assertEqual(rec["gdrive_file_id"], "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT")
            root_convs = [
                f for f in files_routes.FILES_VAULT_STORE["files"]
                if str(f.get("owner_scope") or "") == "" and str(f.get("filename") or "").lower() == "conversations.xlsx"
            ]
            self.assertEqual(len(root_convs), 1)
            self.assertEqual(root_convs[0]["gdrive_file_id"], "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT")
            # Other user's scope must remain untouched
            alice_convs = [f for f in files_routes.FILES_VAULT_STORE["files"] if f.get("owner_scope") == "client_alice"]
            self.assertEqual(len(alice_convs), 1)
        finally:
            files_routes.FILES_VAULT_STORE["files"] = orig_files

    def test_03_sync_files_vault_reconciles_duplicate_and_mismatched_conversations_xlsx(self):
        orig_files = list(files_routes.FILES_VAULT_STORE.get("files") or [])
        orig_wbs = list(sheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            live_wb = {
                "workbook_id": "wb_conv_live",
                "owner_scope": "",
                "file_id": "file_live_33",
                "title": "Conversations.xlsx",
                "gdrive_file_id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                "web_view_link": "https://docs.google.com/spreadsheets/d/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT/edit",
                "size_bytes": 329304,
                "sheets": [{"name": "Sheet2", "cells": {f"A{i}": f"row_{i}" for i in range(1, 34)}}],
            }
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = [live_wb]
            files_routes.FILES_VAULT_STORE["files"] = []

            trashed_ids = []

            def fake_get(url, headers=None, params=None, timeout=None):
                if url.endswith("/drive/v3/files"):
                    return _FakeHttpResp(
                        200,
                        {
                            "files": [
                                {
                                    "id": "gd_stale_15_rows",
                                    "name": "Conversations.xlsx",
                                    "size": "18000",
                                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    "modifiedTime": "2026-12-10T10:00:00Z",
                                    "webViewLink": "https://docs.google.com/spreadsheets/d/gd_stale_15_rows/edit",
                                },
                                {
                                    "id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                                    "name": "Conversations.xlsx",
                                    "size": "329304",
                                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    "modifiedTime": "2026-12-20T11:04:00Z",
                                    "webViewLink": "https://docs.google.com/spreadsheets/d/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT/edit",
                                },
                            ]
                        },
                    )
                return _FakeHttpResp(404, {})

            def fake_patch(url, headers=None, json=None, timeout=None):
                if (json or {}).get("trashed") is True:
                    trashed_ids.append(url.rsplit("/", 1)[-1])
                return _FakeHttpResp(200, {"id": url.rsplit("/", 1)[-1], "trashed": True})

            class _ImmediateThread:
                def __init__(self, target=None, args=(), daemon=True):
                    self._t = target
                    self._a = args

                def start(self):
                    if self._t:
                        self._t(*self._a)

            with (
                patch.object(files_routes, "is_gdrive_authorized", return_value=True),
                patch.object(files_routes, "_ensure_drive_folder_for_scope", return_value="folder_root_123"),
                patch.object(files_routes, "gdrive_get_access_token", return_value="tok_test"),
                patch.object(files_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
                patch.object(files_routes, "_save_files_vault_store", return_value=True),
                patch.object(files_routes, "_load_spreadsheets_store", return_value=sheet_routes.SPREADSHEETS_STORE),
                patch.object(files_routes, "_save_spreadsheets_store", return_value=True),
                patch.object(files_routes.HTTP_SESSION, "get", side_effect=fake_get),
                patch.object(files_routes.HTTP_SESSION, "patch", side_effect=fake_patch),
                patch.object(files_routes.threading, "Thread", _ImmediateThread),
            ):
                synced = files_routes._sync_files_vault_with_gdrive(force=False, owner_scope="")

            convs = [f for f in synced if str(f.get("filename") or "").lower() == "conversations.xlsx"]
            self.assertEqual(len(convs), 1)
            self.assertEqual(convs[0]["gdrive_file_id"], "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT")
            self.assertEqual(convs[0]["file_id"], "file_live_33")
            self.assertEqual(trashed_ids, ["gd_stale_15_rows"])

            # Now test Case B: folder ONLY has stale copy while SPREADSHEETS_STORE points to live canonical file
            trashed_ids.clear()

            def fake_get_case_b(url, headers=None, params=None, timeout=None):
                if url.endswith("/drive/v3/files"):
                    return _FakeHttpResp(
                        200,
                        {
                            "files": [
                                {
                                    "id": "gd_stale_15_rows",
                                    "name": "Conversations.xlsx",
                                    "size": "18000",
                                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    "modifiedTime": "2026-12-10T10:00:00Z",
                                    "webViewLink": "https://docs.google.com/spreadsheets/d/gd_stale_15_rows/edit",
                                }
                            ]
                        },
                    )
                if url.endswith("/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT"):
                    return _FakeHttpResp(
                        200,
                        {
                            "id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                            "name": "Conversations.xlsx",
                            "size": "329304",
                            "webViewLink": "https://docs.google.com/spreadsheets/d/1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT/edit",
                            "trashed": False,
                        },
                    )
                return _FakeHttpResp(404, {})

            with (
                patch.object(files_routes, "is_gdrive_authorized", return_value=True),
                patch.object(files_routes, "_ensure_drive_folder_for_scope", return_value="folder_root_123"),
                patch.object(files_routes, "gdrive_get_access_token", return_value="tok_test"),
                patch.object(files_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
                patch.object(files_routes, "_save_files_vault_store", return_value=True),
                patch.object(files_routes, "_load_spreadsheets_store", return_value=sheet_routes.SPREADSHEETS_STORE),
                patch.object(files_routes, "_save_spreadsheets_store", return_value=True),
                patch.object(files_routes.HTTP_SESSION, "get", side_effect=fake_get_case_b),
                patch.object(files_routes.HTTP_SESSION, "patch", side_effect=fake_patch),
                patch.object(files_routes.threading, "Thread", _ImmediateThread),
            ):
                synced_b = files_routes._sync_files_vault_with_gdrive(force=False, owner_scope="")

            convs_b = [f for f in synced_b if str(f.get("filename") or "").lower() == "conversations.xlsx"]
            self.assertEqual(len(convs_b), 1)
            self.assertEqual(convs_b[0]["gdrive_file_id"], "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT")
            self.assertEqual(convs_b[0]["file_id"], "file_live_33")
            self.assertEqual(trashed_ids, ["gd_stale_15_rows"])
        finally:
            files_routes.FILES_VAULT_STORE["files"] = orig_files
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs

    def test_04_sync_spreadsheets_deduplicates_two_conversations_xlsx_in_store_and_skips_duplicate_remote_import(self):
        orig_files = list(files_routes.FILES_VAULT_STORE.get("files") or [])
        orig_wbs = list(sheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            stale_wb = {
                "workbook_id": "wb_file_b33eb3fd573b",
                "owner_scope": "",
                "file_id": "file_b33eb3fd573b",
                "title": "Conversations.xlsx",
                "gdrive_file_id": "gd_stale_15_rows",
                "size_bytes": 18000,
                "sheets": [{"name": "Sheet2", "cells": {f"A{i}": f"row_{i}" for i in range(1, 16)}}],
            }
            live_wb = {
                "workbook_id": "wb_file_348fd85ff260",
                "owner_scope": "",
                "file_id": "file_348fd85ff260",
                "title": "Conversations.xlsx",
                "gdrive_file_id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                "size_bytes": 329304,
                "sheets": [{"name": "Sheet2", "cells": {f"A{i}": f"row_{i}" for i in range(1, 34)}}],
            }
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = [stale_wb, live_wb]
            files_routes.FILES_VAULT_STORE["files"] = [
                {
                    "file_id": "file_b33eb3fd573b",
                    "owner_scope": "",
                    "filename": "Conversations.xlsx",
                    "gdrive_file_id": "gd_stale_15_rows",
                },
                {
                    "file_id": "file_348fd85ff260",
                    "owner_scope": "",
                    "filename": "Conversations.xlsx",
                    "gdrive_file_id": "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT",
                },
            ]

            trashed_ids = []

            def fake_patch(url, headers=None, json=None, timeout=None):
                if (json or {}).get("trashed") is True:
                    trashed_ids.append(url.rsplit("/", 1)[-1])
                return _FakeHttpResp(200, {"id": url.rsplit("/", 1)[-1], "trashed": True})

            class _ImmediateThread:
                def __init__(self, target=None, args=(), daemon=True):
                    self._t = target
                    self._a = args

                def start(self):
                    if self._t:
                        self._t(*self._a)

            with (
                patch.object(sheet_routes, "is_gdrive_authorized", return_value=True),
                patch.object(sheet_routes, "gdrive_get_access_token", return_value="tok_test"),
                patch.object(sheet_routes, "_load_spreadsheets_store", return_value=sheet_routes.SPREADSHEETS_STORE),
                patch.object(sheet_routes, "_save_spreadsheets_store", return_value=True),
                patch.object(sheet_routes, "_load_files_vault_store", return_value=files_routes.FILES_VAULT_STORE),
                patch.object(sheet_routes, "_save_files_vault_store", return_value=True),
                patch.object(sheet_routes.HTTP_SESSION, "get", return_value=_FakeHttpResp(200, {"files": []})),
                patch.object(sheet_routes.HTTP_SESSION, "patch", side_effect=fake_patch),
                patch.object(sheet_routes.threading, "Thread", _ImmediateThread),
            ):
                wbs_out, changed = sheet_routes._sync_spreadsheets_with_gdrive_and_vault(
                    force_gdrive_check=False,
                    owner_scope="",
                )

            self.assertTrue(changed)
            convs = [w for w in wbs_out if str(w.get("title") or "").lower() == "conversations.xlsx"]
            self.assertEqual(len(convs), 1)
            self.assertEqual(convs[0]["file_id"], "file_348fd85ff260")
            self.assertEqual(convs[0]["gdrive_file_id"], "1jNbZSc7xgQrxXAa3bjJXD4bGdXf5R_RT")
            vault_convs = [
                f for f in files_routes.FILES_VAULT_STORE["files"]
                if str(f.get("filename") or "").lower() == "conversations.xlsx"
            ]
            self.assertEqual(len(vault_convs), 1)
            self.assertEqual(vault_convs[0]["file_id"], "file_348fd85ff260")
            self.assertEqual(trashed_ids, ["gd_stale_15_rows"])
        finally:
            files_routes.FILES_VAULT_STORE["files"] = orig_files
            sheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs


if __name__ == "__main__":
    unittest.main()
