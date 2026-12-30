import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

import main  # noqa: F401
from routers import excel_portal_routes as epr
from routers import settings_rbac_routes, spreadsheet_routes
from services import excel_portal_service as eps


class _DummyURL:
    scheme = "https"
    netloc = "app.glennardtasico.com"


class _DummyRequest:
    def __init__(self, body=None, headers=None, cookies=None):
        self._body = body if body is not None else {}
        self.headers = {"host": "app.glennardtasico.com", **(headers or {})}
        self.cookies = cookies or {}
        self.url = _DummyURL()
        self.query_params = {}

    async def json(self):
        return self._body


class ExcelPortalEndToEndTests(unittest.TestCase):
    def setUp(self):
        eps.ensure_excel_portal_tables()
        self.orig_env_pwd = os.environ.get("EXCEL_PORTAL_SHEET_PASSWORD")
        os.environ["EXCEL_PORTAL_SHEET_PASSWORD"] = "UnitTest_Unlock_Key_2026"

    def tearDown(self):
        if self.orig_env_pwd is None:
            os.environ.pop("EXCEL_PORTAL_SHEET_PASSWORD", None)
        else:
            os.environ["EXCEL_PORTAL_SHEET_PASSWORD"] = self.orig_env_pwd
        eps.logout_portal_session(pc_name="UNITTEST-PC-A", reason="test_cleanup")
        eps.logout_portal_session(pc_name="UNITTEST-PC-B", reason="test_cleanup")

    def test_01_concurrent_pcs_unlock_and_10_min_inactivity_expiry(self):
        t0 = time.time()
        s_a = eps.start_or_resume_portal_session(
            {"user_id": "juan_ut", "display_name": "Juan Dela Cruz", "email": "juan@example.test", "role": "registered"},
            pc_name="UNITTEST-PC-A",
            browser_id="brw_ut_a",
            file_id="file_9e592f16f450",
            now_ts=t0,
        )
        s_b = eps.start_or_resume_portal_session(
            {"user_id": "maria_ut", "display_name": "Maria Santos", "email": "maria@example.test", "role": "registered"},
            pc_name="UNITTEST-PC-B",
            browser_id="brw_ut_b",
            file_id="file_9e592f16f450",
            now_ts=t0,
        )
        self.assertTrue(s_a["active"])
        self.assertTrue(s_b["active"])
        self.assertNotEqual(s_a["session_code"], s_b["session_code"])

        u_a = eps.check_desktop_excel_unlock(pc_name="UNITTEST-PC-A", now_ts=t0 + 30)
        u_b = eps.check_desktop_excel_unlock(pc_name="UNITTEST-PC-B", now_ts=t0 + 30)
        self.assertTrue(u_a["unlocked"])
        self.assertEqual(u_a["display_name"], "Juan Dela Cruz")
        self.assertEqual(u_a["sheet_password"], "UnitTest_Unlock_Key_2026")
        self.assertTrue(u_b["unlocked"])
        self.assertEqual(u_b["display_name"], "Maria Santos")

        # After 10 minutes + 5 seconds of inactivity -> both auto-expire and lock!
        u_a_exp = eps.check_desktop_excel_unlock(pc_name="UNITTEST-PC-A", now_ts=t0 + 605)
        self.assertFalse(u_a_exp["unlocked"])
        self.assertEqual(u_a_exp["sheet_password"], "")

    def test_02_desktop_excel_close_triggers_immediate_web_logout(self):
        tok = settings_rbac_routes._create_dashboard_session_token(
            role="registered",
            user_id="carlos_ut",
            email="carlos@example.test",
            display_name="Carlos Reyes",
        )
        req_start = _DummyRequest(
            body={"pc_name": "UNITTEST-PC-A", "browser_id": "brw_ut_close"},
            headers={"x-glennbot-session": tok},
        )
        start_data = asyncio.run(epr.api_excel_portal_start_session(req_start))
        self.assertEqual(start_data["status"], "success")
        sid = start_data["session"]["session_id"]
        scode = start_data["session"]["session_code"]
        # Browser response must NEVER leak sheet_password
        self.assertNotIn("UnitTest_Unlock_Key_2026", json.dumps(start_data))

        # Simulate Desktop Excel Workbook_BeforeClose sending session-logout with session_code
        req_close = _DummyRequest(body={"session_code": scode, "reason": "excel_closed"})
        close_data = asyncio.run(epr.api_v1_excel_portal_session_logout(req_close))
        self.assertEqual(close_data["status"], "success")
        self.assertGreaterEqual(close_data.get("closed_sessions", 0), 1)

        # Next browser poll immediately sees authenticated=False and reason=excel_closed
        req_stat = _DummyRequest(headers={"x-glennbot-session": tok})
        stat_data = asyncio.run(epr.api_excel_portal_session_status(req_stat, session_id=sid))
        self.assertFalse(stat_data["authenticated"])
        self.assertEqual(stat_data["reason"], "excel_closed")

    def test_03_cell_revision_history_records_per_user_changes(self):
        t0 = time.time()
        eps.start_or_resume_portal_session(
            {"user_id": "juan_rev", "display_name": "Juan Editor", "email": "juan@example.test", "role": "registered"},
            pc_name="UNITTEST-PC-A",
            browser_id="brw_rev_a",
            file_id="file_ut_rev_01",
            now_ts=t0,
        )
        fake_wb = {
            "workbook_id": "wb_ut_rev_01",
            "file_id": "file_ut_rev_01",
            "title": "Test Revision Sheet.xlsx",
            "sheets": [{"id": "sheet_1", "name": "Sheet1", "row_count": 25, "col_count": 10, "cells": {"B2": "Initial"}}],
        }
        orig_wbs = list(spreadsheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = [fake_wb]
            with patch.object(spreadsheet_routes, "_sync_spreadsheets_with_gdrive_and_vault", return_value=([fake_wb], False)), \
                 patch.object(spreadsheet_routes, "_save_spreadsheets_store"), \
                 patch.object(spreadsheet_routes, "_schedule_debounced_workbook_cloud_sync"):
                r1 = spreadsheet_routes._update_spreadsheet_cells_sync({
                    "file_id": "file_ut_rev_01",
                    "sheet_name": "Sheet1",
                    "cells": {"B2": "Updated By Juan"},
                    "pc_name": "UNITTEST-PC-A",
                })
                self.assertEqual(r1["status"], "success")
                self.assertEqual(r1["revisions_logged"], 1)

                r2 = spreadsheet_routes._update_spreadsheet_cells_sync({
                    "file_id": "file_ut_rev_01",
                    "sheet_name": "Sheet1",
                    "cells": {"B2": "Final By Maria"},
                    "edited_by_user_id": "maria_rev",
                    "edited_by_name": "Maria Reviewer",
                    "edit_source": "excel_portal_web",
                })
                self.assertEqual(r2["status"], "success")
                self.assertEqual(r2["revisions_logged"], 1)
        finally:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs

        revs = eps.get_cell_revisions(file_id="file_ut_rev_01", sheet_name="Sheet1", cell_coord="B2", limit=10)
        self.assertGreaterEqual(len(revs), 2)
        self.assertEqual(revs[0]["edited_by_name"], "Maria Reviewer")
        self.assertEqual(revs[0]["old_value"], "Updated By Juan")
        self.assertEqual(revs[0]["new_value"], "Final By Maria")
        self.assertEqual(revs[1]["edited_by_name"], "Juan Editor")
        self.assertEqual(revs[1]["old_value"], "Initial")
        self.assertEqual(revs[1]["new_value"], "Updated By Juan")

        counts = eps.get_sheet_revision_counts(file_id="file_ut_rev_01", sheet_name="Sheet1")
        self.assertGreaterEqual(counts.get("B2", 0), 2)

    def test_04_security_boundaries_and_vba_generator(self):
        # Unauthenticated session-check without key or code is rejected (401)
        res_unauth = asyncio.run(epr.api_v1_excel_portal_session_check(_DummyRequest(body={"pc_name": "UNITTEST-PC-A"})))
        self.assertEqual(res_unauth.status_code, 401)

        # Non-admin user cannot access admin config endpoint (403)
        reg_tok = settings_rbac_routes._create_dashboard_session_token(
            role="registered", user_id="regular_u", email="reg@example.test", display_name="Regular User"
        )
        res_forbid = asyncio.run(
            epr.api_excel_portal_admin_save_config(
                _DummyRequest(body={"sheet_password": "hack"}, headers={"x-glennbot-session": reg_tok})
            )
        )
        self.assertEqual(res_forbid.status_code, 403)

        # VBA macro never hardcodes the sheet password and includes all ThisWorkbook compatibility entry points
        vba = eps.build_excel_vba_macro_source("https://app.glennardtasico.com", "file_9e592f16f450")
        self.assertIn("/api/v1/excel-portal/session-check", vba)
        self.assertIn("/api/v1/excel-portal/session-logout", vba)
        self.assertIn("/api/v1/excel-portal/pull-snapshot", vba)
        self.assertNotIn("UnitTest_Unlock_Key_2026", vba)
        self.assertNotIn("Public Const GLENNBOT_FILE_ID", vba)
        self.assertNotIn("Public Const GLENNBOT_API_KEY", vba)
        self.assertIn("Private Const GBP_FILE_ID", vba)
        self.assertIn("_GB_SyncState", vba)
        self.assertIn("Public gIsSyncing As Boolean", vba)
        self.assertIn("Public Sub SyncNow()", vba)
        self.assertIn("Public Sub ScheduleDebouncedPush()", vba)
        self.assertIn("Public Sub SyncWorkbookWithGlennBot(", vba)
        self.assertIn("Public Sub CancelScheduledTimers()", vba)
        self.assertIn('""replace_sheet"":true', vba)
        self.assertIn("c.ClearContents", vba)
        self.assertIn("gLastSyncedHash", vba)

        # ThisWorkbook event hooks code is generated and returned by the admin VBA endpoint
        this_wb = eps.build_excel_thisworkbook_vba_source()
        self.assertIn("Option Explicit", this_wb)
        self.assertIn("Private Sub Workbook_Open()", this_wb)
        self.assertIn("SyncNow", this_wb)
        self.assertIn("Private Sub Workbook_SheetChange(", this_wb)
        self.assertIn("Private Sub Workbook_NewSheet(", this_wb)
        self.assertIn("ScheduleDebouncedPush", this_wb)
        self.assertIn("Private Sub Workbook_BeforeSave(", this_wb)
        self.assertIn('SyncWorkbookWithGlennBot "SAVE", False', this_wb)
        self.assertIn("Private Sub Workbook_BeforeClose(", this_wb)
        self.assertIn("CancelScheduledTimers", this_wb)

        admin_email = settings_rbac_routes._get_live_env_auth_config()["admin_email"]
        adm_tok = settings_rbac_routes._create_dashboard_session_token(
            role="admin", user_id="admin_vba_ut", email=admin_email, display_name="Admin"
        )
        vba_res = asyncio.run(
            epr.api_excel_portal_admin_vba_macro(
                _DummyRequest(headers={"x-glennbot-session": adm_tok}),
                file_id="file_9e592f16f450",
            )
        )
        self.assertEqual(vba_res["status"], "success")
        self.assertIn("Private Sub Workbook_Open()", vba_res["this_workbook_vba"])
        self.assertIn("Private Sub Workbook_BeforeClose(", vba_res["this_workbook_vba"])

        # pull-snapshot rejects unauthorized requests (401)
        res_pull_unauth = asyncio.run(epr.api_v1_excel_portal_pull_snapshot(_DummyRequest()))
        self.assertEqual(res_pull_unauth.status_code, 401)

        # pull-snapshot returns clean TSV lines with workbook_hash when authenticated AND Excel Sync JSON workflow is active
        fake_wb = {
            "workbook_id": "wb_ut_pull_01",
            "file_id": "file_ut_pull_01",
            "title": "Pull Test.xlsx",
            "sheets": [{"id": "s1", "name": "Sheet1", "cells": {"A1": "Header", "B2": "Line1\nLine2"}}],
        }
        expected_hash = spreadsheet_routes._compute_portal_workbook_hash(fake_wb)
        from routers import automations_routes as ar
        import copy as _copy, json as _json, os as _os
        wf_path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json")
        with open(wf_path, "r", encoding="utf-8") as _fh:
            _xl_wf = _json.load(_fh)
        orig_auto_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_auto_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [{
                    "id": "auto_wf_excel_xlsm_sync",
                    "name": "Excel XLSM 2-Way Workbook Sync",
                    "active": True,
                    "events": {"spreadsheet.sync": True},
                    "workflow_json": _copy.deepcopy(_xl_wf),
                }]
            with patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1"}), \
                 patch.object(ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE), \
                 patch.object(ar, "_schedule_debounced_automations_canvas_save", return_value=None), \
                 patch.object(spreadsheet_routes, "_sync_spreadsheets_with_gdrive_and_vault", return_value=([fake_wb], False)):
                res_pull_ok = asyncio.run(
                    epr.api_v1_excel_portal_pull_snapshot(_DummyRequest(), file_id="file_ut_pull_01")
                )
                self.assertEqual(res_pull_ok.status_code, 200)
                body_text = res_pull_ok.body.decode("utf-8")
                self.assertIn(f"OK\tfile_ut_pull_01\tPull Test.xlsx\t{expected_hash}", body_text)
                self.assertIn("SHEET\tSheet1", body_text)
                self.assertIn("CELL\tSheet1\tB2\tLine1\\nLine2", body_text)
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_auto_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_auto_hist

    def test_05_two_way_cell_deletion_and_portal_save_sync(self):
        t0 = time.time()
        eps.start_or_resume_portal_session(
            {"user_id": "rye_ut", "display_name": "Ninong Rye", "email": "rye@example.test", "role": "registered"},
            pc_name="UNITTEST-PC-A",
            browser_id="brw_del_a",
            file_id="file_ut_del_01",
            now_ts=t0,
        )
        shared_wb = {
            "workbook_id": "wb_ut_del_01",
            "file_id": "file_ut_del_01",
            "owner_scope": "",
            "title": "Excel Sync Test.xlsx",
            "sheets": [{"id": "sheet_1", "name": "Sheet1", "row_count": 25, "col_count": 10, "cells": {"A1": "Header", "A5": "Tengene!!!"}}],
        }
        private_other_wb = {
            "workbook_id": "wb_priv_other",
            "file_id": "file_priv_other",
            "owner_scope": "someone_else@example.test",
            "title": "Private.xlsx",
            "sheets": [{"id": "sheet_1", "name": "Sheet1", "row_count": 25, "col_count": 10, "cells": {"A1": "Secret"}}],
        }
        orig_wbs = list(spreadsheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = [shared_wb, private_other_wb]
            with patch.object(spreadsheet_routes, "_sync_spreadsheets_with_gdrive_and_vault", return_value=([shared_wb, private_other_wb], False)), \
                 patch.object(spreadsheet_routes, "_load_spreadsheets_store", return_value={"workbooks": [shared_wb, private_other_wb]}), \
                 patch.object(spreadsheet_routes, "_load_files_vault_store", return_value={"files": []}), \
                 patch.object(spreadsheet_routes, "_save_spreadsheets_store"), \
                 patch.object(spreadsheet_routes, "_schedule_debounced_workbook_cloud_sync"), \
                 patch.object(spreadsheet_routes, "is_gdrive_authorized", return_value=False), \
                 patch.object(eps, "get_allowed_portal_file_ids", return_value=["file_ut_del_01"]):
                # 1) Desktop Excel deletes A5 and pushes full sheet with replace_sheet=True
                r_del = spreadsheet_routes._update_spreadsheet_cells_sync({
                    "file_id": "file_ut_del_01",
                    "sheet_name": "Sheet1",
                    "replace_sheet": True,
                    "cells": {"A1": "Header"},
                    "pc_name": "UNITTEST-PC-A",
                })
                self.assertEqual(r_del["status"], "success")
                self.assertIn("A5", r_del["deleted_cells"])
                self.assertNotIn("A5", shared_wb["sheets"][0]["cells"])
                self.assertTrue(len(r_del.get("workbook_hash") or "") >= 8)

                revs_a5 = eps.get_cell_revisions(file_id="file_ut_del_01", sheet_name="Sheet1", cell_coord="A5", limit=5)
                self.assertTrue(revs_a5)
                self.assertEqual(revs_a5[0]["old_value"], "Tengene!!!")
                self.assertEqual(revs_a5[0]["new_value"], "")
                self.assertEqual(revs_a5[0]["edited_by_name"], "Ninong Rye")

                # 2) Registered user edits shared workbook from /excel-portal via /api/spreadsheets/save
                reg_tok = settings_rbac_routes._create_dashboard_session_token(
                    role="registered", user_id="rye_ut", email="rye@example.test", display_name="Ninong Rye"
                )
                req_save = _DummyRequest(
                    body={
                        "workbook_id": "wb_ut_del_01",
                        "file_id": "file_ut_del_01",
                        "title": "Excel Sync Test.xlsx",
                        "sheets": [{"id": "sheet_1", "name": "Sheet1", "row_count": 25, "col_count": 10, "cells": {"A1": "Header", "A4": "Portal Live Edit"}}],
                    },
                    headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"},
                )
                save_res = asyncio.run(spreadsheet_routes.api_save_spreadsheet_to_gdrive(req_save))
                self.assertEqual(save_res["status"], "success")
                self.assertGreaterEqual(save_res["revisions_logged"], 1)

                revs_a4 = eps.get_cell_revisions(file_id="file_ut_del_01", sheet_name="Sheet1", cell_coord="A4", limit=5)
                self.assertTrue(revs_a4)
                self.assertEqual(revs_a4[0]["new_value"], "Portal Live Edit")
                self.assertEqual(revs_a4[0]["edit_source"], "excel_portal_web")

                # 3) Registered user in portal mode STILL cannot overwrite another user's private workbook (403)
                req_priv = _DummyRequest(
                    body={
                        "workbook_id": "wb_priv_other",
                        "file_id": "file_priv_other",
                        "title": "Private.xlsx",
                        "sheets": [{"id": "sheet_1", "name": "Sheet1", "cells": {"A1": "Hacked"}}],
                    },
                    headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"},
                )
                priv_res = asyncio.run(spreadsheet_routes.api_save_spreadsheet_to_gdrive(req_priv))
                self.assertEqual(priv_res.status_code, 403)
        finally:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs

    def test_06_system_accounts_workbook_blocked_in_excel_portal(self):
        accounts_wb = {
            "workbook_id": "wb_accounts_sys",
            "file_id": "file_accounts_sys",
            "owner_scope": "",
            "title": "Accounts.xlsx",
            "sheets": [{"id": "sheet_1", "name": "Sheet1", "cells": {"A2": "Admin", "E2": "scrypt$secret"}}],
        }
        reg_tok = settings_rbac_routes._create_dashboard_session_token(
            role="registered", user_id="rye_sec", email="rye@example.test", display_name="Ninong Rye"
        )
        orig_wbs = list(spreadsheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = [accounts_wb]
            with patch.object(spreadsheet_routes, "_load_spreadsheets_store", return_value={"workbooks": [accounts_wb]}), \
                 patch.object(spreadsheet_routes, "_sync_spreadsheets_with_gdrive_and_vault", return_value=([accounts_wb], False)), \
                 patch.object(spreadsheet_routes, "_load_files_vault_store", return_value={"files": []}), \
                 patch.object(spreadsheet_routes, "_trigger_background_spreadsheets_gdrive_sync", return_value=False), \
                 patch.object(spreadsheet_routes, "is_gdrive_authorized", return_value=False):
                # 1) GET /api/spreadsheets in portal mode MUST exclude Accounts.xlsx and provide Excel Sync Test.xlsx
                req_list = _DummyRequest(headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"})
                list_res = asyncio.run(spreadsheet_routes.api_list_spreadsheets(req_list, force=False, sync_gdrive=False))
                self.assertEqual(list_res["status"], "success")
                titles = [str(w.get("title") or "").lower() for w in (list_res.get("workbooks") or [])]
                self.assertNotIn("accounts.xlsx", titles)
                self.assertTrue(any(str(w.get("file_id") or "") == "file_9e592f16f450" for w in list_res["workbooks"]))

                # 2) Direct save attempt against Accounts.xlsx MUST return 403
                req_save_acc = _DummyRequest(
                    body={
                        "workbook_id": "wb_accounts_sys",
                        "file_id": "file_accounts_sys",
                        "title": "Accounts.xlsx",
                        "sheets": [{"id": "sheet_1", "name": "Sheet1", "cells": {"A1": "Pwned"}}],
                    },
                    headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"},
                )
                save_acc_res = asyncio.run(spreadsheet_routes.api_save_spreadsheet_to_gdrive(req_save_acc))
                self.assertEqual(save_acc_res.status_code, 403)

                # 3) Direct sync attempt against Accounts.xlsx MUST return 404/403
                req_sync_acc = _DummyRequest(headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"})
                sync_acc_res = asyncio.run(spreadsheet_routes.api_sync_single_spreadsheet("wb_accounts_sys", req_sync_acc, force=False))
                self.assertIn(sync_acc_res.status_code, (403, 404))

                # 4) pull-snapshot MUST never expose Accounts.xlsx even if requested by file_id
                from routers import automations_routes as ar
                import copy as _copy, json as _json, os as _os
                wf_path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json")
                with open(wf_path, "r", encoding="utf-8") as _fh:
                    _xl_wf = _json.load(_fh)
                orig_auto_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
                orig_auto_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
                try:
                    with ar.AUTOMATIONS_CANVAS_LOCK:
                        ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [{
                            "id": "auto_wf_excel_xlsm_sync",
                            "name": "Excel XLSM 2-Way Workbook Sync",
                            "active": True,
                            "events": {"spreadsheet.sync": True},
                            "workflow_json": _copy.deepcopy(_xl_wf),
                        }]
                    with patch("routers.internal_api_routes._verify_internal_api_key", return_value={"id": "k1"}), \
                         patch.object(ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE), \
                         patch.object(ar, "_schedule_debounced_automations_canvas_save", return_value=None):
                        pull_res = asyncio.run(
                            epr.api_v1_excel_portal_pull_snapshot(_DummyRequest(), file_id="file_accounts_sys")
                        )
                        pull_body = pull_res.body.decode("utf-8")
                        self.assertNotIn("scrypt$secret", pull_body)
                        self.assertTrue(pull_body.startswith("EMPTY\t"))
                finally:
                    with ar.AUTOMATIONS_CANVAS_LOCK:
                        ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_auto_wfs
                        ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_auto_hist
        finally:
            spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs

    def test_07_per_cell_history_filter_and_triggers_synced_files_whitelist(self):
        orig_cfg = eps.get_excel_portal_config()
        reg_tok = settings_rbac_routes._create_dashboard_session_token(
            role="registered", user_id="rye_filter", email="rye@example.test", display_name="Ninong Rye"
        )
        try:
            # 1) Record revisions on two DIFFERENT cells (A5 and B2) of the same sheet
            eps.record_cell_revisions(
                file_id="file_ut_cell_iso",
                workbook_id="wb_ut_cell_iso",
                workbook_title="Iso Test.xlsx",
                sheet_name="Sheet1",
                changes=[("A5", "", "Only A5 Value"), ("B2", "", "Only B2 Value")],
                editor={"user_id": "rye_filter", "display_name": "Ninong Rye", "edit_source": "excel_portal_web"},
            )
            req = _DummyRequest(headers={"x-glennbot-session": reg_tok})
            res_a5 = asyncio.run(
                epr.api_excel_portal_cell_history(req, file_id="file_ut_cell_iso", sheet_name="Sheet1", cell_coord="A5")
            )
            self.assertEqual(res_a5["status"], "success")
            self.assertTrue(res_a5["revisions"])
            self.assertTrue(all(r["cell_coord"] == "A5" for r in res_a5["revisions"]))

            # Legacy alias ?cell=B2 also strictly filters to B2
            res_b2 = asyncio.run(
                epr.api_excel_portal_cell_history(req, file_id="file_ut_cell_iso", sheet_name="Sheet1", cell="B2")
            )
            self.assertTrue(res_b2["revisions"])
            self.assertTrue(all(r["cell_coord"] == "B2" for r in res_b2["revisions"]))

            # Empty cell coord returns [] instead of dumping all cells
            res_empty = asyncio.run(
                epr.api_excel_portal_cell_history(req, file_id="file_ut_cell_iso", sheet_name="Sheet1")
            )
            self.assertEqual(res_empty["revisions"], [])

            # 2) Triggers synced_file_ids strictly controls which shared workbooks non-admin portal users see
            eps.save_excel_portal_config(
                target_file_id="file_allowed_1",
                synced_file_ids=["file_allowed_1", "file_allowed_2"],
                updated_by="admin",
            )
            wb_ok_1 = {"workbook_id": "wb_file_allowed_1", "file_id": "file_allowed_1", "owner_scope": "", "title": "Allowed 1.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {}}]}
            wb_unlisted = {"workbook_id": "wb_unlisted", "file_id": "file_unlisted_999", "owner_scope": "", "title": "Secret Company Sheet.xlsx", "sheets": [{"id": "s1", "name": "Sheet1", "cells": {}}]}
            orig_wbs = list(spreadsheet_routes.SPREADSHEETS_STORE.get("workbooks") or [])
            try:
                spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = [wb_ok_1, wb_unlisted]
                with patch.object(spreadsheet_routes, "_load_spreadsheets_store", return_value={"workbooks": [wb_ok_1, wb_unlisted]}), \
                     patch.object(spreadsheet_routes, "_load_files_vault_store", return_value={"files": []}), \
                     patch.object(spreadsheet_routes, "_trigger_background_spreadsheets_gdrive_sync", return_value=False), \
                     patch.object(spreadsheet_routes, "is_gdrive_authorized", return_value=False):
                    req_list = _DummyRequest(headers={"x-glennbot-session": reg_tok, "x-excel-portal-mode": "1"})
                    list_res = asyncio.run(spreadsheet_routes.api_list_spreadsheets(req_list, force=False, sync_gdrive=False))
                    returned_fids = [str(w.get("file_id") or "") for w in (list_res.get("workbooks") or [])]
                    self.assertIn("file_allowed_1", returned_fids)
                    self.assertIn("file_allowed_2", returned_fids)
                    self.assertNotIn("file_unlisted_999", returned_fids)
            finally:
                spreadsheet_routes.SPREADSHEETS_STORE["workbooks"] = orig_wbs
        finally:
            eps.save_excel_portal_config(
                target_file_id=orig_cfg["target_file_id"],
                synced_file_ids=orig_cfg["synced_file_ids"],
                inactivity_timeout_seconds=orig_cfg["inactivity_timeout_seconds"],
            )

    def test_08_max_5_revisions_per_cell_and_admin_clear_history(self):
        fid = "file_ut_cap5_clear"
        eps.clear_cell_revisions(file_id=fid)
        base_ts = time.time()
        try:
            # Record 8 edits to the exact same cell C4
            prev = ""
            for i in range(1, 9):
                nxt = f"Rev #{i}"
                eps.record_cell_revisions(
                    file_id=fid,
                    workbook_id=f"wb_{fid}",
                    workbook_title="Cap5 Test.xlsx",
                    sheet_name="Sheet1",
                    changes=[("C4", prev, nxt)],
                    editor={"user_id": "rye_cap", "display_name": "Ninong Rye", "edit_source": "excel_portal_web"},
                    now_ts=base_ts + i,
                )
                prev = nxt

            # Database must automatically keep ONLY the latest 5 revisions (Rev #8 down to Rev #4)
            revs = eps.get_cell_revisions(file_id=fid, sheet_name="Sheet1", cell_coord="C4", limit=20)
            self.assertEqual(len(revs), 5)
            self.assertEqual([r["new_value"] for r in revs], ["Rev #8", "Rev #7", "Rev #6", "Rev #5", "Rev #4"])
            self.assertEqual(eps.get_total_revision_count(file_id=fid), 5)

            # Non-admin MUST receive 403 when attempting to clear history
            reg_tok = settings_rbac_routes._create_dashboard_session_token(
                role="registered", user_id="rye_cap", email="rye@example.test", display_name="Ninong Rye"
            )
            res_forbid = asyncio.run(
                epr.api_excel_portal_admin_clear_history(
                    _DummyRequest(body={"file_id": fid}, headers={"x-glennbot-session": reg_tok})
                )
            )
            self.assertEqual(res_forbid.status_code, 403)
            self.assertEqual(eps.get_total_revision_count(file_id=fid), 5)

            # Admin can clear history for that specific file
            admin_email = settings_rbac_routes._get_live_env_auth_config()["admin_email"]
            admin_tok = settings_rbac_routes._create_dashboard_session_token(
                role="admin", user_id="admin", email=admin_email, display_name="Administrator"
            )
            res_clear = asyncio.run(
                epr.api_excel_portal_admin_clear_history(
                    _DummyRequest(body={"file_id": fid}, headers={"x-glennbot-session": admin_tok})
                )
            )
            self.assertEqual(res_clear["status"], "success")
            self.assertEqual(res_clear["deleted_count"], 5)
            self.assertEqual(eps.get_total_revision_count(file_id=fid), 0)
            self.assertEqual(eps.get_cell_revisions(file_id=fid, sheet_name="Sheet1", cell_coord="C4"), [])
        finally:
            eps.clear_cell_revisions(file_id=fid)


if __name__ == "__main__":
    unittest.main()
