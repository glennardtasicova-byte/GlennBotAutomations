import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tests.test_rbac_3tier_isolation import MiniASGIClient  # noqa: E402
import main as app_main  # noqa: E402
from routers import automations_routes, email_send_webhooks_routes, internal_api_routes, settings_rbac_routes  # noqa: E402


class TestAutomationsPausedAndN8nDispatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MiniASGIClient(app_main.app)
        cls.sys03_json = json.loads((ROOT_DIR / "Portfolio_SYS03_Compose_Batch_Email_Workflow.json").read_text(encoding="utf-8"))
        cls.sys04_json = json.loads((ROOT_DIR / "Portfolio_SYS04_PayPal_Paid_Customer_Workflow.json").read_text(encoding="utf-8"))
        cls.sys01_json = {
            "name": "SYS-01 Social Post Scheduler",
            "nodes": [
                {
                    "id": "n1",
                    "name": "Webhook Trigger",
                    "type": "n8n-nodes-base.webhook",
                    "typeVersion": 2,
                    "webhookId": "glennbot-sys01-post-scheduled",
                    "parameters": {"httpMethod": "POST", "path": "glennbot-post-scheduled"},
                }
            ],
            "connections": {},
        }
        cls.sys02_comment_json = {
            "name": "SYS-02 Social Comment Auto-Reply",
            "nodes": [
                {
                    "id": "n2",
                    "name": "Webhook Trigger",
                    "type": "n8n-nodes-base.webhook",
                    "typeVersion": 2,
                    "webhookId": "glennbot-sys02-comment",
                    "parameters": {"httpMethod": "POST", "path": "glennbot-comment-reply"},
                }
            ],
            "connections": {},
        }

    def setUp(self):
        self.orig_canvas_state = {
            "workflows": list(automations_routes.AUTOMATIONS_CANVAS_STATE.get("workflows") or []),
            "execution_history": list(automations_routes.AUTOMATIONS_CANVAS_STATE.get("execution_history") or []),
            "loaded_from_cloud": automations_routes.AUTOMATIONS_CANVAS_STATE.get("loaded_from_cloud", False),
        }
        self.orig_iapi_state = {
            "keys": list(internal_api_routes.INTERNAL_API_STATE.get("keys") or []),
            "n8n_workflows": list(internal_api_routes.INTERNAL_API_STATE.get("n8n_workflows") or []),
            "n8n_webhook_url": internal_api_routes.INTERNAL_API_STATE.get("n8n_webhook_url", ""),
            "n8n_events": dict(internal_api_routes.INTERNAL_API_STATE.get("n8n_events") or {}),
            "loaded_from_cloud": internal_api_routes.INTERNAL_API_STATE.get("loaded_from_cloud", False),
            "table_initialized": internal_api_routes.INTERNAL_API_STATE.get("table_initialized", False),
        }
        internal_api_routes.INTERNAL_API_STATE["loaded_from_cloud"] = True
        internal_api_routes.INTERNAL_API_STATE["table_initialized"] = True
        internal_api_routes.INTERNAL_API_STATE["keys"] = [
            {
                "id": "ikey_test_sys",
                "name": "Test n8n Master Key",
                "api_key": "gb_live_test_master_key_2026",
                "scopes": "all",
                "status": "ACTIVE",
                "requests_count": 0,
                "last_used_at": "Never",
                "created_at": "2026-12-13",
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_webhook_url"] = ""
        automations_routes.AUTOMATIONS_CANVAS_STATE["loaded_from_cloud"] = True
        automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
        automations_routes._AUTOMATION_EVENT_DEDUP_MAP.clear()

    def tearDown(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = self.orig_canvas_state["workflows"]
        automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = self.orig_canvas_state["execution_history"]
        automations_routes.AUTOMATIONS_CANVAS_STATE["loaded_from_cloud"] = self.orig_canvas_state["loaded_from_cloud"]
        internal_api_routes.INTERNAL_API_STATE["keys"] = self.orig_iapi_state["keys"]
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = self.orig_iapi_state["n8n_workflows"]
        internal_api_routes.INTERNAL_API_STATE["n8n_webhook_url"] = self.orig_iapi_state["n8n_webhook_url"]
        internal_api_routes.INTERNAL_API_STATE["n8n_events"] = self.orig_iapi_state["n8n_events"]
        internal_api_routes.INTERNAL_API_STATE["loaded_from_cloud"] = self.orig_iapi_state["loaded_from_cloud"]
        internal_api_routes.INTERNAL_API_STATE["table_initialized"] = self.orig_iapi_state["table_initialized"]
        automations_routes._AUTOMATION_EVENT_DEDUP_MAP.clear()

    def test_01_workflow_json_audit_and_event_detection(self):
        # SYS-03 JSON integrity + event detection
        wh_sys03 = next(n for n in self.sys03_json["nodes"] if "webhook" in str(n.get("type", "")).lower())
        self.assertEqual(wh_sys03.get("webhookId"), "portfolio-sys03-compose-outreach")
        self.assertEqual(self.sys03_json.get("settings", {}).get("executionOrder"), "v1")
        a3 = internal_api_routes._analyze_n8n_workflow_json(self.sys03_json)
        self.assertTrue(a3["events"]["portfolio.batch_email"])
        self.assertFalse(a3["events"]["email.received"])
        self.assertEqual(a3["webhook_path"], "portfolio-sys03-compose-outreach")

        # SYS-04 JSON integrity + event detection
        wh_sys04 = next(n for n in self.sys04_json["nodes"] if "webhook" in str(n.get("type", "")).lower())
        self.assertEqual(wh_sys04.get("webhookId"), "paypal-paid-customer-logger")
        self.assertEqual(self.sys04_json.get("settings", {}).get("executionOrder"), "v1")
        a4 = internal_api_routes._analyze_n8n_workflow_json(self.sys04_json)
        self.assertTrue(a4["events"]["payment.completed"])
        self.assertFalse(a4["events"]["email.received"])
        self.assertEqual(a4["webhook_path"], "paypal-paid-customer-logger")

        # SYS-01 & SYS-02 detection
        a1 = internal_api_routes._analyze_n8n_workflow_json(self.sys01_json)
        self.assertTrue(a1["events"]["post.scheduled"])
        a2 = internal_api_routes._analyze_n8n_workflow_json(self.sys02_comment_json)
        self.assertTrue(a2["events"]["comment.received"])

    def test_02_paused_automations_modal_never_runs_and_never_pulls_internal_api_cards(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {"id": "c_sys01", "name": "SYS-01", "active": False, "events": {"post.scheduled": True}, "workflow_json": self.sys01_json},
            {"id": "c_sys02", "name": "SYS-02", "active": False, "events": {"comment.received": True}, "workflow_json": self.sys02_comment_json},
            {"id": "c_sys03", "name": "SYS-03", "active": False, "events": {"portfolio.batch_email": True}, "workflow_json": self.sys03_json},
            {"id": "c_sys04", "name": "SYS-04", "active": False, "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        # Even when Internal API (n8n) cards are ENABLED, Automations Modal must NEVER execute them natively!
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {"id": "n_sys01", "name": "SYS-01 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-post-scheduled", "events": {"post.scheduled": True}, "workflow_json": self.sys01_json},
            {"id": "n_sys02", "name": "SYS-02 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-comment-reply", "events": {"comment.received": True}, "workflow_json": self.sys02_comment_json},
            {"id": "n_sys03", "name": "SYS-03 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach", "events": {"portfolio.batch_email": True}, "workflow_json": self.sys03_json},
            {"id": "n_sys04", "name": "SYS-04 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-paypal-paid-customer", "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        with patch.object(automations_routes, "_execute_n8n_workflow_json_natively") as mock_native:
            for evt, payload in (
                ("post.scheduled", {"queued_posts": [{"id": "p1"}]}),
                ("comment.received", {"comment_id": "c1", "message": "Hi"}),
                ("portfolio.batch_email", {"actionMode": "queue_batch_waiting", "emailAddress": "a@b.com"}),
                ("payment.completed", {"order_id": "ORD1", "customer_email": "a@b.com"}),
            ):
                automations_routes._execute_active_dashboard_automations_for_event(evt, payload, wait_for_completion=True)
            mock_native.assert_not_called()
            self.assertEqual(len(automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"]), 0)

    def test_03_direct_execute_endpoint_respects_paused_and_forwards_live_sys03_to_n8n(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "wf_sys03_canvas",
                "name": "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)",
                "active": False,
                "events": {"portfolio.batch_email": True},
                "workflow_json": self.sys03_json,
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {
                "id": "wf_sys03_n8n",
                "name": "SYS-03 n8n Card",
                "enabled": True,
                "webhook_path": "portfolio-sys03-compose-outreach",
                "webhook_url": "https://n8n.example.test/webhook-test/portfolio-sys03-compose-outreach",
                "events": {"portfolio.batch_email": True},
                "workflow_json": self.sys03_json,
            }
        ]
        fake_resp = MagicMock(status_code=200, text='{"message":"Workflow was started"}')
        with patch.object(automations_routes, "_execute_n8n_workflow_json_natively") as mock_native, \
             patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post, \
             patch.object(internal_api_routes, "_upsert_internal_api_key_in_db"):
            res = self.client.post(
                "/api/automations/workflows/execute",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={
                    "workflow_id": "wf_sys03_canvas",
                    "event_type": "portfolio.batch_email",
                    "live_execution": True,
                    "batch_payloads": [
                        {
                            "actionMode": "queue_batch_waiting",
                            "emailAddress": "lead@example.com",
                            "firstName": "Juan",
                            "composedMessageRaw": "Hi [[First Name]]",
                        }
                    ],
                },
            )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertTrue(body.get("skipped_canvas_paused"))
            self.assertTrue(body.get("dispatched_to_n8n"))
            self.assertIsNone(body.get("execution"))
            mock_native.assert_not_called()
            self.assertEqual(len(automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"]), 0)
            mock_post.assert_called_once()
            # Explicitly saved /webhook-test/ URL must be tried FIRST!
            called_url = mock_post.call_args[0][0]
            self.assertEqual(called_url, "https://n8n.example.test/webhook-test/portfolio-sys03-compose-outreach")

            # Manual test run on a paused workflow without live payload must also NEVER run natively
            res_test = self.client.post(
                "/api/automations/workflows/execute",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={"workflow_id": "wf_sys03_canvas", "is_test_run": True},
            )
            self.assertEqual(res_test.status_code, 200)
            body_test = res_test.json()
            self.assertEqual(body_test.get("status"), "paused")
            self.assertTrue(body_test.get("skipped_canvas_paused"))
            self.assertIsNone(body_test.get("execution"))
            mock_native.assert_not_called()

    def test_04_internal_api_n8n_enabled_fires_and_disabled_never_fires_even_with_legacy_url(self):
        sys03_url = "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach"
        sys04_url = "https://n8n.example.test/webhook/glennbot-paypal-paid-customer"
        sys01_url = "https://n8n.example.test/webhook/glennbot-post-scheduled"
        sys02_url = "https://n8n.example.test/webhook/glennbot-comment-reply"

        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {"id": "n1", "name": "SYS-01", "enabled": True, "webhook_url": sys01_url, "events": {"post.scheduled": True}, "workflow_json": self.sys01_json},
            {"id": "n2", "name": "SYS-02", "enabled": True, "webhook_url": sys02_url, "events": {"comment.received": True}, "workflow_json": self.sys02_comment_json},
            # Simulate legacy mis-tagged SYS-03 that had email.received=True in DB: must STILL only fire on portfolio.batch_email!
            {"id": "n3", "name": "SYS-03", "enabled": True, "webhook_url": sys03_url, "events": {"email.received": True}, "workflow_json": self.sys03_json},
            {"id": "n4", "name": "SYS-04", "enabled": True, "webhook_url": sys04_url, "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        fake_resp = MagicMock(status_code=200, text="ok")
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post:
            # email.received must NOT trigger SYS-03 or SYS-04!
            res_em = internal_api_routes._dispatch_outbound_n8n_webhook_sync("email.received", {"subject": "Hello"})
            self.assertFalse(res_em["dispatched"])
            mock_post.assert_not_called()

            # SYS-01, SYS-02, SYS-03, SYS-04 each trigger their exact webhook URL!
            for evt, expected_url in (
                ("post.scheduled", sys01_url),
                ("comment.received", sys02_url),
                ("portfolio.batch_email", sys03_url),
                ("payment.completed", sys04_url),
            ):
                mock_post.reset_mock()
                res = internal_api_routes._dispatch_outbound_n8n_webhook_sync(evt, {"probe": evt})
                self.assertTrue(res["dispatched"], f"Expected {evt} to dispatch to {expected_url}")
                mock_post.assert_called_once()
                self.assertEqual(mock_post.call_args[0][0], expected_url)

        # Now DISABLE SYS-03 and also place its URL into legacy n8n_webhook_url: it must NEVER fire!
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"][2]["enabled"] = False
        internal_api_routes.INTERNAL_API_STATE["n8n_webhook_url"] = sys03_url
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post:
            res_dis = internal_api_routes._dispatch_outbound_n8n_webhook_sync("portfolio.batch_email", {"actionMode": "queue_batch_waiting"})
            self.assertFalse(res_dis["dispatched"])
            mock_post.assert_not_called()

            # Test endpoint must also refuse paused n8n workflow card!
            test_resp = settings_rbac_routes._test_outbound_n8n_webhook_sync({"workflow_id": "n3"})
            self.assertEqual(test_resp.status_code, 400)
            self.assertIn("paused", test_resp.body.decode("utf-8").lower())
            mock_post.assert_not_called()

    def test_05_email_send_accepts_internal_api_key_for_sys03(self):
        # Without auth -> 401
        res_unauth = self.client.post("/api/email/send", json={"to": "a@b.com", "subject": "Hi", "body": "Test"})
        self.assertEqual(res_unauth.status_code, 401)

        # With valid X-API-Key -> allowed (owner_scope="")
        with patch.object(email_send_webhooks_routes, "_send_single_account_email_sync", return_value={"status": "success", "mocked": True}) as mock_send, \
             patch.object(internal_api_routes, "_upsert_internal_api_key_in_db"):
            res_ok = self.client.post(
                "/api/email/send",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={"to": "a@b.com", "subject": "Hi", "body": "Test"},
            )
            self.assertEqual(res_ok.status_code, 200)
            self.assertTrue(res_ok.json().get("mocked"))
            mock_send.assert_called_once()
            self.assertEqual(mock_send.call_args.kwargs.get("owner_scope"), "")


if __name__ == "__main__":
    unittest.main()
