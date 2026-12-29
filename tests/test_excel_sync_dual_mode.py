import asyncio
import copy
import json
import os
import unittest
from unittest.mock import MagicMock, patch


class ExcelSyncDualModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main  # noqa: F401 - ensures router globals are bound

        wf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json",
        )
        with open(wf_path, "r", encoding="utf-8") as fh:
            cls.excel_wf_json = json.load(fh)

    def test_analyze_detects_only_spreadsheet_sync_not_comment_received(self):
        from routers.internal_api_routes import _analyze_n8n_workflow_json

        analysis = _analyze_n8n_workflow_json(copy.deepcopy(self.excel_wf_json))
        evts = analysis["events"]
        self.assertTrue(evts.get("spreadsheet.sync"))
        self.assertFalse(evts.get("comment.received"))
        self.assertEqual(analysis.get("primary_event"), "spreadsheet.sync")
        self.assertEqual(
            analysis.get("webhook_path"),
            "excel-xlsm-twoway-sync-file-9e592f16f450",
        )

    def test_dynamic_test_payload_extracts_file_id_for_spreadsheet_sync(self):
        from routers.internal_api_routes import _build_dynamic_test_payload_for_workflow

        payload = _build_dynamic_test_payload_for_workflow(
            "spreadsheet.sync",
            {"name": "Excel Sync", "workflow_json": self.excel_wf_json},
        )
        self.assertEqual(payload.get("event"), "spreadsheet.sync")
        self.assertEqual(payload.get("action"), "pull")
        self.assertEqual(payload.get("file_id"), "file_9e592f16f450")
        self.assertIs(payload.get("sync_gdrive"), False)

    def test_outbound_n8n_dispatch_guards_and_unwraps_response_json(self):
        from routers import internal_api_routes as iapi

        saved_card = {
            "id": "wf_excel_sync_test",
            "name": "Excel Sync",
            "enabled": True,
            "webhook_url": "https://glennbottt.app.n8n.cloud/webhook/382c855f-d07a-436e-b9cc-16ba07919a59",
            "webhook_path": "excel-xlsm-twoway-sync-file-9e592f16f450",
            # Deliberately simulate the user's pre-fix mis-tagged card where comment.received was checked!
            "events": {"comment.received": True, "spreadsheet.sync": False},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }

        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.text = '{"status":"success","action":"pull","file_id":"file_9e592f16f450","sheets":[]}'
        fake_resp.json.return_value = [
            {
                "status": "success",
                "action": "pull",
                "file_id": "file_9e592f16f450",
                "workbook_hash": "deadbeef",
                "sheets": [{"name": "Sheet1", "cells": {"A1": "Hello"}}],
            }
        ]

        orig_wfs = list(iapi.INTERNAL_API_STATE.get("n8n_workflows") or [])
        try:
            with iapi.INTERNAL_API_LOCK:
                iapi.INTERNAL_API_STATE["n8n_workflows"] = [saved_card]

            with patch.dict(os.environ, {"GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC": "1"}), patch.object(
                iapi, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                iapi.N8N_HTTP_SESSION, "post", return_value=fake_resp
            ) as mock_post:
                # 1. Must NOT fire on comment.received even when comment.received was mis-checked!
                comment_res = iapi._dispatch_outbound_n8n_webhook_sync(
                    "comment.received",
                    {"comment_id": "c_123", "message": "Hi"},
                )
                self.assertFalse(comment_res.get("dispatched"))
                self.assertEqual(mock_post.call_count, 0)

                # 2. MUST fire on spreadsheet.sync and unwrap list response into dict response_json!
                sync_res = iapi._dispatch_outbound_n8n_webhook_sync(
                    "spreadsheet.sync",
                    {"action": "pull", "file_id": "file_9e592f16f450", "sync_gdrive": False},
                )
                self.assertTrue(sync_res.get("dispatched"))
                self.assertEqual(mock_post.call_count, 1)
                self.assertIsInstance(sync_res.get("response_json"), dict)
                self.assertEqual(sync_res["response_json"].get("workbook_hash"), "deadbeef")
        finally:
            with iapi.INTERNAL_API_LOCK:
                iapi.INTERNAL_API_STATE["n8n_workflows"] = orig_wfs

    def test_execute_endpoint_runs_native_when_active_and_relays_to_n8n_when_paused(self):
        from routers import automations_routes as ar
        from routers import internal_api_routes as iapi

        class FakeRequest:
            def __init__(self, body_dict):
                self._body = body_dict
                self.headers = {"x-api-key": "test_key"}
                self.cookies = {}
                self.url = MagicMock(scheme="https", netloc="app.glennardtasico.com")

            async def json(self):
                return self._body

        canvas_wf_active = {
            "id": "auto_wf_excel_xlsm_sync",
            "name": "Excel XLSM 2-Way Workbook Sync (file_9e592f16f450)",
            "active": True,
            "events": {"spreadsheet.sync": True},
            "workflow_json": copy.deepcopy(self.excel_wf_json),
        }
        canvas_wf_paused = copy.deepcopy(canvas_wf_active)
        canvas_wf_paused["active"] = False

        native_stub = {
            "status": "success",
            "workflow_name": canvas_wf_active["name"],
            "event_type": "spreadsheet.sync",
            "steps_count": 4,
            "duration_ms": 12,
            "trace": [],
            "webhook_response": {
                "status": "success",
                "action": "pull",
                "file_id": "file_9e592f16f450",
                "source_check": "native_canvas",
                "sheets": [],
            },
        }
        n8n_stub = {
            "dispatched": True,
            "status_code": 200,
            "response_json": {
                "status": "success",
                "action": "pull",
                "file_id": "file_9e592f16f450",
                "source_check": "n8n_cloud_relay",
                "sheets": [{"name": "Sheet1", "cells": {"A1": "From n8n"}}],
            },
            "results": [],
        }

        req_body = {
            "payload": {
                "action": "pull",
                "file_id": "file_9e592f16f450",
                "sync_gdrive": False,
            }
        }

        orig_canvas = list(ar.AUTOMATIONS_CANVAS_STATE.get("workflows") or [])
        try:
            # Case A: Automations Modal workflow is ACTIVE -> executes natively, skips duplicate n8n call
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_active]

            with patch.object(ar, "_get_authenticated_dashboard_session", return_value=None), patch.object(
                iapi, "_verify_internal_api_key", return_value=True
            ), patch.object(ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_schedule_debounced_automations_canvas_save", return_value=None
            ), patch.object(
                ar, "_execute_n8n_workflow_json_natively", return_value=copy.deepcopy(native_stub)
            ) as mock_native, patch.object(
                iapi, "_dispatch_outbound_n8n_webhook_sync", return_value=copy.deepcopy(n8n_stub)
            ) as mock_n8n:
                out_active = asyncio.run(ar.api_execute_automations_canvas_workflow(FakeRequest(req_body)))
                self.assertEqual(out_active["status"], "success")
                self.assertEqual(mock_native.call_count, 1)
                self.assertEqual(mock_n8n.call_count, 0)
                self.assertEqual(
                    out_active["execution"]["webhook_response"]["source_check"],
                    "native_canvas",
                )

            # Case B: Automations Modal workflow is PAUSED -> relays seamlessly to n8n Cloud & returns execution.webhook_response!
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = [canvas_wf_paused]

            with patch.object(ar, "_get_authenticated_dashboard_session", return_value=None), patch.object(
                iapi, "_verify_internal_api_key", return_value=True
            ), patch.object(ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                ar, "_execute_n8n_workflow_json_natively", return_value=copy.deepcopy(native_stub)
            ) as mock_native, patch.object(
                iapi, "_dispatch_outbound_n8n_webhook_sync", return_value=copy.deepcopy(n8n_stub)
            ) as mock_n8n:
                out_paused = asyncio.run(ar.api_execute_automations_canvas_workflow(FakeRequest(req_body)))
                self.assertEqual(out_paused["status"], "success")
                self.assertTrue(out_paused["dispatched_to_n8n"])
                self.assertEqual(mock_native.call_count, 0)
                self.assertEqual(mock_n8n.call_count, 1)
                self.assertIsInstance(out_paused.get("execution"), dict)
                self.assertEqual(out_paused["execution"]["source"], "outbound_n8n_webhook")
                self.assertEqual(
                    out_paused["execution"]["webhook_response"]["source_check"],
                    "n8n_cloud_relay",
                )

            # Case C: Automations Modal workflow is DELETED -> still relays seamlessly to n8n Cloud!
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = []

            with patch.object(ar, "_get_authenticated_dashboard_session", return_value=None), patch.object(
                iapi, "_verify_internal_api_key", return_value=True
            ), patch.object(ar, "_load_automations_canvas_state", return_value=ar.AUTOMATIONS_CANVAS_STATE), patch.object(
                ar, "_load_internal_api_state", return_value=iapi.INTERNAL_API_STATE
            ), patch.object(
                iapi, "_dispatch_outbound_n8n_webhook_sync", return_value=copy.deepcopy(n8n_stub)
            ) as mock_n8n:
                out_deleted = asyncio.run(ar.api_execute_automations_canvas_workflow(FakeRequest(req_body)))
                self.assertEqual(out_deleted["status"], "success")
                self.assertTrue(out_deleted["dispatched_to_n8n"])
                self.assertEqual(mock_n8n.call_count, 1)
                self.assertEqual(
                    out_deleted["execution"]["webhook_response"]["source_check"],
                    "n8n_cloud_relay",
                )
        finally:
            with ar.AUTOMATIONS_CANVAS_LOCK:
                ar.AUTOMATIONS_CANVAS_STATE["workflows"] = orig_canvas


if __name__ == "__main__":
    unittest.main()
