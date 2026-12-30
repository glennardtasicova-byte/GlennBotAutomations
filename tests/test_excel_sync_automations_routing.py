import asyncio
import copy
import json
import os
import unittest
from unittest.mock import MagicMock, patch


class ExcelSyncAutomationsRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main  # noqa: F401 - ensures router globals are initialized

        wf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json",
        )
        with open(wf_path, "r", encoding="utf-8") as fh:
            cls.excel_wf_json = json.load(fh)

    def _make_fake_request(self, body=None, headers=None):
        class FakeRequest:
            def __init__(self, b, h):
                self._body = b if b is not None else {}
                self.headers = h or {"x-api-key": "test_key"}
                self.cookies = {}
                self.url = MagicMock(scheme="http", netloc="localhost:3000")

            async def json(self):
                return self._body

        return FakeRequest(body, headers)

    def _sample_workbook(self, file_id="file_test_auto_999"):
        return {
            "workbook_id": "wb_test_auto_999",
            "file_id": file_id,
            "title": "Test_Auto_Sync.xlsx",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 25,
                    "col_count": 10,
                    "cells": {"A1": "Item", "B1": "Status", "A2": "Alpha", "B2": "Open"},
                }
            ],
        }

    def test_pull_snapshot_routes_through_active_json_workflow_and_logs_execution(self):
        from routers import automations_routes as ar
        from routers import excel_portal_routes as epr
        from routers import internal_api_routes as iapi
        from routers import spreadsheet_routes as sr

        fid = "file_test_auto_999"
        wb = self._sample_workbook(fid)
        canvas_wf_active = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync",
            "active": True,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        orig_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        orig_store = list(sr.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_active]
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
            sr.SPREADSHEETS_STORE["workbooks"] = [copy.deepcopy(wb)]

            with patch.object(iapi, "_verify_internal_api_key", return_value={"id": "k1"}), patch.object(
                ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE
            ), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_schedule_debounced_automations_canvas_save", return_value=None
            ), patch.object(
                sr, "_sync_spreadsheets_with_gdrive_and_vault", return_value=([copy.deepcopy(wb)], {})
            ):
                resp = asyncio.run(
                    epr.api_v1_excel_portal_pull_snapshot(self._make_fake_request(), file_id=fid)
                )
                self.assertEqual(resp.status_code, 200)
                body_text = resp.body.decode("utf-8")
                self.assertTrue(body_text.startswith(f"OK\t{fid}\tTest_Auto_Sync.xlsx\t"))
                self.assertIn("SHEET\tSheet1", body_text)
                self.assertIn("CELL\tSheet1\tA2\tAlpha", body_text)

                hist = ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or []
                self.assertEqual(len(hist), 1)
                self.assertEqual(hist[0].get("event_type"), "spreadsheet.sync")
                self.assertEqual(hist[0].get("status"), "success")
                self.assertEqual(hist[0].get("canonical_slot"), "glennbot_excel_xlsm_sync")
                self.assertGreaterEqual(int(hist[0].get("steps_count") or 0), 5)
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_hist
            sr.SPREADSHEETS_STORE["workbooks"] = orig_store

    def test_pull_snapshot_returns_409_paused_when_workflow_paused_and_no_n8n(self):
        from routers import automations_routes as ar
        from routers import excel_portal_routes as epr
        from routers import internal_api_routes as iapi

        canvas_wf_paused = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync",
            "active": False,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        orig_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_paused]
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = []

            with patch.object(iapi, "_verify_internal_api_key", return_value={"id": "k1"}), patch.object(
                ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE
            ), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                iapi, "_dispatch_outbound_n8n_webhook_sync", return_value={"dispatched": False, "reason": "no_active_workflow_url"}
            ):
                resp = asyncio.run(
                    epr.api_v1_excel_portal_pull_snapshot(self._make_fake_request(), file_id="file_test_auto_999")
                )
                self.assertEqual(resp.status_code, 409)
                self.assertTrue(resp.body.decode("utf-8").startswith("PAUSED\t"))
                self.assertEqual(len(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or []), 0)
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_hist

    def test_push_sheet_via_automations_preserves_rich_formatting_and_logs_execution(self):
        from routers import automations_routes as ar
        from routers import internal_api_routes as iapi
        from routers import spreadsheet_routes as sr

        fid = "file_test_auto_999"
        wb = self._sample_workbook(fid)
        canvas_wf_active = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync",
            "active": True,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        orig_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        orig_store = list(sr.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_active]
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
            sr.SPREADSHEETS_STORE["workbooks"] = [copy.deepcopy(wb)]

            push_body = {
                "event_type": "spreadsheet.sync",
                "live_execution": True,
                "is_test_run": False,
                "payload": {
                    "action": "push_sheet",
                    "file_id": fid,
                    "sheet_name": "Sheet1",
                    "replace_sheet": True,
                    "edit_source": "excel_desktop",
                    "cells": {"A1": "Item", "B1": "Status", "A2": "Beta", "B2": "Done"},
                    "cell_styles": {"A1": {"b": True, "bg": "#1D4ED8", "fg": "#FFFFFF", "wrap": True}},
                    "auto_filter": {"ref": "A1:B2"},
                    "tables": [{"name": "SalesTable", "ref": "A1:B2", "header_row": True}],
                    "data_validations": [{"sqref": "B2:B10", "type": "list", "options": ["Open", "Done"]}],
                },
            }

            with patch.object(ar, "_get_authenticated_dashboard_session", return_value=None), patch.object(
                iapi, "_verify_internal_api_key", return_value={"id": "k1"}
            ), patch.object(
                ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE
            ), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_schedule_debounced_automations_canvas_save", return_value=None
            ), patch.object(
                sr, "_save_spreadsheets_store", return_value=None
            ), patch.object(
                sr, "_schedule_debounced_workbook_cloud_sync", return_value=None
            ):
                out = asyncio.run(
                    ar.api_execute_automations_canvas_workflow(self._make_fake_request(push_body))
                )
                self.assertEqual(out.get("status"), "success")
                wh_resp = (out.get("execution") or {}).get("webhook_response") or {}
                self.assertEqual(wh_resp.get("status"), "success")
                self.assertTrue(bool(wh_resp.get("workbook_hash")))

                # Verify workbook in memory got rich formatting + new cell values
                saved_sh = sr.SPREADSHEETS_STORE["workbooks"][0]["sheets"][0]
                self.assertEqual(saved_sh["cells"].get("A2"), "Beta")
                self.assertTrue(saved_sh.get("cell_styles", {}).get("A1", {}).get("b"))
                self.assertEqual(saved_sh.get("auto_filter", {}).get("ref"), "A1:B2")
                self.assertEqual(len(saved_sh.get("tables") or []), 1)
                self.assertEqual(saved_sh.get("data_validations", [{}])[0].get("options"), ["Open", "Done"])

                # Verify Execution History logged in Automations Modal
                hist = ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or []
                self.assertEqual(len(hist), 1)
                self.assertEqual(hist[0].get("event_type"), "spreadsheet.sync")
                self.assertEqual(hist[0].get("status"), "success")
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_hist
            sr.SPREADSHEETS_STORE["workbooks"] = orig_store

    def test_legacy_direct_update_cells_from_excel_desktop_routes_through_automations(self):
        from routers import automations_routes as ar
        from routers import internal_api_routes as iapi
        from routers import spreadsheet_routes as sr

        fid = "file_test_auto_999"
        wb = self._sample_workbook(fid)
        canvas_wf_active = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync",
            "active": True,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        orig_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        orig_store = list(sr.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_active]
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
            sr.SPREADSHEETS_STORE["workbooks"] = [copy.deepcopy(wb)]

            legacy_body = {
                "file_id": fid,
                "sheet_name": "Sheet1",
                "replace_sheet": True,
                "edit_source": "excel_desktop",
                "cells": {"A1": "Item", "A2": "LegacyVBA"},
            }
            with patch.object(sr, "_verify_internal_api_key", return_value={"id": "k1"}), patch.object(
                ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE
            ), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_schedule_debounced_automations_canvas_save", return_value=None
            ), patch.object(
                sr, "_save_spreadsheets_store", return_value=None
            ), patch.object(
                sr, "_schedule_debounced_workbook_cloud_sync", return_value=None
            ):
                out = asyncio.run(
                    sr.api_v1_update_spreadsheet_cells(self._make_fake_request(legacy_body))
                )
                self.assertEqual(out.get("status"), "success")
                self.assertEqual(out.get("executed_via"), "automations_canvas")
                self.assertEqual(len(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or []), 1)
                self.assertEqual(sr.SPREADSHEETS_STORE["workbooks"][0]["sheets"][0]["cells"].get("A2"), "LegacyVBA")
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_hist
            sr.SPREADSHEETS_STORE["workbooks"] = orig_store

    def test_pull_snapshot_emits_rich_formatting_tables_and_changes_hash_on_style_edit(self):
        from routers import automations_routes as ar
        from routers import excel_portal_routes as epr
        from routers import internal_api_routes as iapi
        from routers import spreadsheet_routes as sr

        fid = "file_test_rich_pull_999"
        wb = {
            "workbook_id": "wb_test_rich_pull_999",
            "file_id": fid,
            "title": "Rich_TwoWay.xlsx",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 20,
                    "col_count": 8,
                    "cells": {"B5": "Header A", "C5": "Header B", "B6": "Val 1", "C6": "OK"},
                    "cell_styles": {
                        "B4": {"bb": True, "bc": "#000000"},
                        "B5": {"b": True, "bt": True, "br": True, "bb": True, "bl": True, "bc": "#000000"},
                        "C6": {"bg": "#7dd3fc"},
                    },
                    "wrap_cells": {"B5": True},
                    "tables": [
                        {
                            "name": "MainTable",
                            "ref": "B5:C6",
                            "header_row": True,
                            "banded_rows": True,
                            "style_name": "TableStyleMedium2",
                        }
                    ],
                    "auto_filter": {"ref": "B5:C6"},
                    "data_validations": [
                        {"sqref": "C6:C20", "formula": '"OK,NG"', "options": ["OK", "NG"]}
                    ],
                }
            ],
        }
        canvas_wf_active = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync",
            "active": True,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        orig_wfs = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        orig_hist = list(ar.AUTOMATIONS_CANVAS_STATE.get("execution_history") or [])
        orig_store = list(sr.SPREADSHEETS_STORE.get("workbooks") or [])
        try:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_active]
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
            sr.SPREADSHEETS_STORE["workbooks"] = [copy.deepcopy(wb)]

            with patch.object(iapi, "_verify_internal_api_key", return_value={"id": "k1"}), patch.object(
                ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE
            ), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_schedule_debounced_automations_canvas_save", return_value=None
            ), patch.object(
                sr, "_sync_spreadsheets_with_gdrive_and_vault", side_effect=lambda *a, **kw: (copy.deepcopy(sr.SPREADSHEETS_STORE["workbooks"]), {})
            ):
                resp1 = asyncio.run(
                    epr.api_v1_excel_portal_pull_snapshot(self._make_fake_request(), file_id=fid)
                )
                self.assertEqual(resp1.status_code, 200)
                body1 = resp1.body.decode("utf-8")
                hash1 = body1.splitlines()[0].split("\t")[3]
                self.assertIn("STYLE\tSheet1\tB4\tbb=1;bc=#000000", body1)
                self.assertIn("STYLE\tSheet1\tB5\tb=1;w=1;bt=1;br=1;bb=1;bl=1;bc=#000000", body1)
                self.assertIn("STYLE\tSheet1\tC6\tbg=#7dd3fc", body1)
                self.assertIn("TABLE\tSheet1\tMainTable\tB5:C6\t1\t1\tTableStyleMedium2", body1)
                self.assertIn("AUTOFILTER\tSheet1\tB5:C6", body1)
                self.assertIn('DV\tSheet1\tC6:C20\t"OK,NG"', body1)

                # Formatting-only edit (no cell value changes) must produce a different hash!
                sr.SPREADSHEETS_STORE["workbooks"][0]["sheets"][0]["cell_styles"]["C6"] = {"bg": "#fef08a"}
                resp2 = asyncio.run(
                    epr.api_v1_excel_portal_pull_snapshot(self._make_fake_request(), file_id=fid)
                )
                self.assertEqual(resp2.status_code, 200)
                body2 = resp2.body.decode("utf-8")
                hash2 = body2.splitlines()[0].split("\t")[3]
                self.assertNotEqual(hash1, hash2)
                self.assertIn("STYLE\tSheet1\tC6\tbg=#fef08a", body2)
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_wfs
                ar.AUTOMATIONS_CANVAS_STATE["execution_history"] = orig_hist
            sr.SPREADSHEETS_STORE["workbooks"] = orig_store

    def test_vba_macro_targets_automations_execute_endpoint(self):
        from services.excel_portal_service import build_excel_vba_macro_source

        src = build_excel_vba_macro_source("https://app.glennardtasico.com", "file_test_auto_999")
        self.assertIn('/api/automations/workflows/execute', src)
        self.assertIn('""event_type"":""spreadsheet.sync""', src)
        self.assertIn('""action"":""push_sheet""', src)
        self.assertIn('If http.Status = 409 Then', src)


if __name__ == "__main__":
    unittest.main()
