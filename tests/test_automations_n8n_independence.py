import asyncio
import unittest
from unittest.mock import patch

import main  # noqa: F401 - ensures router globals are bound
from routers import automations_routes as ar
from routers import internal_api_routes as iar


class _DummyURL:
    scheme = "https"
    netloc = "app.glennardtasico.com"


class _DummyRequest:
    headers = {"host": "app.glennardtasico.com"}
    url = _DummyURL()
    cookies = {}
    query_params = {}


class AutomationsAndInternalN8nIndependenceTests(unittest.TestCase):
    def test_automations_dropdown_never_includes_internal_api_n8n_workflows(self):
        fake_canvas = {
            "loaded": True,
            "_loaded_mtime": 1700009999.0,
            "workflows": [
                {
                    "id": "auto_wf_excel_xlsm_sync",
                    "name": "Excel XLSM 2-Way Workbook Sync (file_9e592f16f450)",
                    "active": True,
                    "updated_at": "2026-12-30",
                    "workflow_json": {
                        "name": "Excel XLSM 2-Way Workbook Sync (file_9e592f16f450)",
                        "nodes": [
                            {
                                "id": "wh1",
                                "name": "Webhook",
                                "type": "n8n-nodes-base.webhook",
                                "parameters": {"path": "excel-xlsm-twoway-sync-file-9e592f16f450"},
                            }
                        ],
                        "connections": {},
                    },
                }
            ],
        }
        fake_n8n_cards = [
            {
                "id": "n8n_wf_excel_sync",
                "name": "Excel Sync",
                "enabled": True,
                "webhook_url": "https://glennbottt.app.n8n.cloud/webhook/382c855f-d07a-436e-b9cc-16ba07919a59",
                "workflow_json": {
                    "name": "Excel Sync",
                    "nodes": [
                        {
                            "id": "wh2",
                            "name": "Webhook",
                            "type": "n8n-nodes-base.webhook",
                            "parameters": {"path": "excel-sync"},
                        }
                    ],
                    "connections": {},
                },
            },
            {
                "id": "n8n_wf_render_pg_sync",
                "name": "Render PostgreSQL Sync",
                "enabled": True,
                "webhook_url": "https://glennbottt.app.n8n.cloud/webhook/render-pg-sync",
                "workflow_json": {
                    "name": "Render PostgreSQL Sync",
                    "nodes": [
                        {
                            "id": "cron1",
                            "name": "Schedule Trigger",
                            "type": "n8n-nodes-base.scheduleTrigger",
                            "parameters": {},
                        }
                    ],
                    "connections": {},
                },
            },
        ]

        orig_n8n_wfs = list(iar.INTERNAL_API_STATE.get("n8n_workflows") or [])
        with ar._AUTOMATIONS_WF_VIEW_CACHE_LOCK:
            ar._AUTOMATIONS_WF_VIEW_CACHE.clear()
        try:
            iar.INTERNAL_API_STATE["n8n_workflows"] = fake_n8n_cards
            with patch.object(ar, "_load_automations_canvas_state", return_value=fake_canvas), \
                 patch.object(ar, "_get_authenticated_dashboard_session", return_value={"is_admin": True}), \
                 patch.object(ar, "_get_active_internal_api_key_token", return_value="gb_live_admin_test"):
                res = asyncio.run(
                    ar.api_get_automations_canvas_workflows(_DummyRequest(), include_executions=False)
                )
        finally:
            iar.INTERNAL_API_STATE["n8n_workflows"] = orig_n8n_wfs
            with ar._AUTOMATIONS_WF_VIEW_CACHE_LOCK:
                ar._AUTOMATIONS_WF_VIEW_CACHE.clear()

        self.assertEqual(res["status"], "success")
        returned_names = [w.get("name") for w in res.get("workflows") or []]
        self.assertEqual(returned_names, ["Excel XLSM 2-Way Workbook Sync (file_9e592f16f450)"])
        self.assertNotIn("Excel Sync", returned_names)
        self.assertNotIn("Render PostgreSQL Sync", returned_names)


if __name__ == "__main__":
    unittest.main()
