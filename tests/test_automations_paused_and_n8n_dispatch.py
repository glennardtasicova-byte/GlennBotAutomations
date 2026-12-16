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
from routers import (  # noqa: E402
    automations_routes,
    email_send_webhooks_routes,
    internal_api_routes,
    portfolio_email_routes,
    settings_rbac_routes,
)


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
            "loaded": automations_routes.AUTOMATIONS_CANVAS_STATE.get("loaded", False),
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
        automations_routes.AUTOMATIONS_CANVAS_STATE["loaded"] = True
        automations_routes.AUTOMATIONS_CANVAS_STATE["loaded_from_cloud"] = True
        automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
        automations_routes._AUTOMATION_EVENT_DEDUP_MAP.clear()

    def tearDown(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["loaded"] = self.orig_canvas_state["loaded"]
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

    def test_01_workflow_json_audit_generic_events_and_node_wiring(self):
        # SYS-03 JSON integrity + generic `email.batch` detection + /api/v1/emails/send
        wh_sys03 = next(n for n in self.sys03_json["nodes"] if "webhook" in str(n.get("type", "")).lower())
        self.assertEqual(wh_sys03.get("webhookId"), "portfolio-sys03-compose-outreach")
        self.assertEqual(self.sys03_json.get("settings", {}).get("executionOrder"), "v1")
        self.assertTrue(self.sys03_json.get("events", {}).get("email.batch"))
        send_node_sys03 = next(n for n in self.sys03_json["nodes"] if n.get("id") == "node-sys03-send-email")
        self.assertIn("/api/v1/emails/send", send_node_sys03["parameters"]["url"])
        a3 = internal_api_routes._analyze_n8n_workflow_json(self.sys03_json)
        self.assertTrue(a3["events"]["email.batch"])
        self.assertFalse(a3["events"]["email.received"])
        self.assertEqual(a3["webhook_path"], "portfolio-sys03-compose-outreach")

        # SYS-04 JSON integrity + generic `payment.completed` + Receipt Email node wired before Paid Customer.xlsx
        wh_sys04 = next(n for n in self.sys04_json["nodes"] if "webhook" in str(n.get("type", "")).lower())
        self.assertEqual(wh_sys04.get("webhookId"), "paypal-paid-customer-logger")
        self.assertEqual(self.sys04_json.get("settings", {}).get("executionOrder"), "v1")
        receipt_node = next(n for n in self.sys04_json["nodes"] if n.get("id") == "node-sys04-send-receipt-email")
        self.assertIn("/api/v1/emails/send", receipt_node["parameters"]["url"])
        hdr_names = [h.get("name") for h in receipt_node["parameters"]["headerParameters"]["parameters"]]
        self.assertIn("X-API-Key", hdr_names)
        conns = self.sys04_json["connections"]
        parse_targets = [c["node"] for c in conns["Parse PayPal Receipt Email (glennard.tasico.va@gmail.com)"]["main"][0]]
        self.assertIn("Send Payment Confirmation Receipt Email via GlennBot", parse_targets)
        receipt_targets = [c["node"] for c in conns["Send Payment Confirmation Receipt Email via GlennBot"]["main"][0]]
        self.assertIn("Save Paid Customer to Paid Customer.xlsx (Sheet1)", receipt_targets)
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
            {"id": "c_sys03", "name": "SYS-03", "active": False, "events": {"email.batch": True}, "workflow_json": self.sys03_json},
            {"id": "c_sys04", "name": "SYS-04", "active": False, "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        # Even when Internal API (n8n) cards are ENABLED, Automations Modal must NEVER execute them natively!
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {"id": "n_sys01", "name": "SYS-01 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-post-scheduled", "events": {"post.scheduled": True}, "workflow_json": self.sys01_json},
            {"id": "n_sys02", "name": "SYS-02 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-comment-reply", "events": {"comment.received": True}, "workflow_json": self.sys02_comment_json},
            {"id": "n_sys03", "name": "SYS-03 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach", "events": {"email.batch": True}, "workflow_json": self.sys03_json},
            {"id": "n_sys04", "name": "SYS-04 n8n", "enabled": True, "webhook_url": "https://n8n.example.test/webhook/glennbot-paypal-paid-customer", "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        with patch.object(automations_routes, "_execute_n8n_workflow_json_natively") as mock_native:
            for evt, payload in (
                ("post.scheduled", {"queued_posts": [{"id": "p1"}]}),
                ("comment.received", {"comment_id": "c1", "message": "Hi"}),
                ("email.batch", {"actionMode": "queue_batch_waiting", "emailAddress": "a@b.com"}),
                ("portfolio.batch_email", {"actionMode": "queue_batch_waiting", "emailAddress": "a2@b.com"}),
                ("payment.completed", {"order_id": "ORD1", "customer_email": "a@b.com"}),
            ):
                automations_routes._execute_active_dashboard_automations_for_event(evt, payload, wait_for_completion=True)
            mock_native.assert_not_called()
            self.assertEqual(len(automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"]), 0)

    def test_03_deleted_or_paused_execute_endpoint_never_runs_natively_and_forwards_to_n8n(self):
        # Case A: Workflow is DELETED from Automations Modal (empty list), AND no n8n workflow exists.
        # Even if caller passes inline `workflow_json` with `"active": true`, NOTHING may run!
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = []
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = []
        with patch.object(automations_routes, "_execute_n8n_workflow_json_natively") as mock_native, \
             patch.object(internal_api_routes, "_upsert_internal_api_key_in_db"):
            res_del = self.client.post(
                "/api/automations/workflows/execute",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={
                    "workflow_id": "wf_deleted_sys03",
                    "event_type": "email.batch",
                    "active": True,
                    "live_execution": True,
                    "workflow_json": self.sys03_json,
                    "batch_payloads": [{"actionMode": "send_and_mark_done", "emailAddress": "lead@example.com"}],
                },
            )
            self.assertEqual(res_del.status_code, 200)
            body_del = res_del.json()
            self.assertEqual(body_del.get("status"), "inactive")
            self.assertTrue(body_del.get("deleted_or_missing"))
            self.assertFalse(body_del.get("dispatched_to_n8n"))
            self.assertIsNone(body_del.get("execution"))
            mock_native.assert_not_called()

        # Case B: Workflow is PAUSED in Automations Modal, ENABLED in Internal API (n8n)
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "wf_sys03_canvas",
                "name": "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)",
                "active": False,
                "events": {"email.batch": True},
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
                "events": {"email.batch": True},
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
                    "event_type": "portfolio.batch_email",  # legacy alias still normalized -> email.batch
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
            self.assertEqual(mock_post.call_args[0][0], "https://n8n.example.test/webhook-test/portfolio-sys03-compose-outreach")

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
            # Legacy mis-tagged SYS-03 that had email.received=True in DB: must STILL only fire on email.batch!
            {"id": "n3", "name": "SYS-03", "enabled": True, "webhook_url": sys03_url, "events": {"email.received": True}, "workflow_json": self.sys03_json},
            {"id": "n4", "name": "SYS-04", "enabled": True, "webhook_url": sys04_url, "events": {"payment.completed": True}, "workflow_json": self.sys04_json},
        ]
        fake_resp = MagicMock(status_code=200, text="ok")
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post:
            res_em = internal_api_routes._dispatch_outbound_n8n_webhook_sync("email.received", {"subject": "Hello"})
            self.assertFalse(res_em["dispatched"])
            mock_post.assert_not_called()

            for evt, expected_url in (
                ("post.scheduled", sys01_url),
                ("comment.received", sys02_url),
                ("email.batch", sys03_url),
                ("portfolio.batch_email", sys03_url),
                ("payment.completed", sys04_url),
            ):
                mock_post.reset_mock()
                res = internal_api_routes._dispatch_outbound_n8n_webhook_sync(evt, {"probe": evt})
                self.assertTrue(res["dispatched"], f"Expected {evt} to dispatch to {expected_url}")
                mock_post.assert_called_once()
                self.assertEqual(mock_post.call_args[0][0], expected_url)

        # Disable SYS-03 and also place its URL into legacy n8n_webhook_url: it must NEVER fire!
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"][2]["enabled"] = False
        internal_api_routes.INTERNAL_API_STATE["n8n_webhook_url"] = sys03_url
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post:
            res_dis = internal_api_routes._dispatch_outbound_n8n_webhook_sync("email.batch", {"actionMode": "queue_batch_waiting"})
            self.assertFalse(res_dis["dispatched"])
            mock_post.assert_not_called()

            test_resp = settings_rbac_routes._test_outbound_n8n_webhook_sync({"workflow_id": "n3"})
            self.assertEqual(test_resp.status_code, 400)
            self.assertIn("paused", test_resp.body.decode("utf-8").lower())
            mock_post.assert_not_called()

    def test_05_pure_json_portfolio_batch_send_never_bypasses_when_deleted_or_paused(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = []
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = []
        fake_sess = {
            "provider": "gmail",
            "email_address": "visitor@example.org",
            "connected_account_id": "ca_vis_1",
            "entity_id": "ent_vis_1",
        }
        with patch.object(portfolio_email_routes, "verify_portfolio_email_token", return_value=fake_sess), \
             patch.object(portfolio_email_routes, "send_email_via_visitor_token_sync") as mock_direct_send:
            # 1) All JSONs deleted -> 409 inactive, 0 emails sent!
            res_inactive = self.client.post(
                "/api/public/portfolio-email/batch-send",
                headers={"Authorization": "Bearer fake_vis_tok"},
                json={"to": "client@acme.io", "subject": "Hello", "body": "Hi there"},
            )
            self.assertEqual(res_inactive.status_code, 409)
            self.assertEqual(res_inactive.json().get("status"), "inactive")
            mock_direct_send.assert_not_called()

            # 2) Enable n8n `email.batch` workflow -> dispatches strictly to n8n webhook!
            sys03_url = "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach"
            internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
                {"id": "n_b", "name": "Batch Email n8n", "enabled": True, "webhook_url": sys03_url, "events": {"email.batch": True}, "workflow_json": self.sys03_json}
            ]
            fake_resp = MagicMock(status_code=200, text="ok")
            with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post:
                res_ok = self.client.post(
                    "/api/public/portfolio-email/batch-send",
                    headers={"Authorization": "Bearer fake_vis_tok"},
                    json={"to": "client@acme.io", "subject": "Hello", "body": "Hi there"},
                )
                self.assertEqual(res_ok.status_code, 200)
                self.assertTrue(res_ok.json().get("dispatched_to_n8n"))
                mock_post.assert_called_once()
                self.assertEqual(mock_post.call_args[0][0], sys03_url)
                mock_direct_send.assert_not_called()

    def test_06_pure_json_paypal_capture_sends_zero_direct_emails_in_python(self):
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = []
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = []
        with patch.object(automations_routes, "_execute_v1_send_email_inprocess") as mock_v1_send, \
             patch.object(automations_routes, "_send_single_account_email_sync") as mock_raw_send, \
             patch.object(automations_routes, "_save_paypal_backend_config"), \
             patch.object(internal_api_routes, "_dispatch_outbound_n8n_webhook_async") as mock_dispatch:
            res = automations_routes._capture_or_complete_paypal_order_sync({
                "order_id": "SIM_ORDER_PURE_JSON_001",
                "customer_name": "Jane Doe",
                "customer_email": "jane@acme.io",
                "product_name": "GlennBot Kit",
                "amount": "0.00",
                "currency": "USD",
                "send_email_receipt": True,
            })
            self.assertEqual(res.get("status"), "success")
            mock_v1_send.assert_not_called()
            mock_raw_send.assert_not_called()
            mock_dispatch.assert_called_once()
            self.assertEqual(mock_dispatch.call_args[0][0], "payment.completed")
            dispatched_payload = mock_dispatch.call_args[0][1]
            self.assertTrue(dispatched_payload.get("receipt_body"))
            self.assertEqual(dispatched_payload.get("customer_email"), "jane@acme.io")

    def test_07_email_send_and_v1_emails_send_accept_internal_api_key_and_visitor_token(self):
        # /api/email/send without auth -> 401
        res_unauth = self.client.post("/api/email/send", json={"to": "a@b.com", "subject": "Hi", "body": "Test"})
        self.assertEqual(res_unauth.status_code, 401)

        # /api/email/send with X-API-Key -> allowed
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

        # /api/v1/emails/send with X-API-Key + visitor_session_token routes to visitor OAuth sender
        with patch.object(portfolio_email_routes, "send_email_via_visitor_token_sync", return_value=(200, {"status": "success", "sender_mode": "visitor_oauth"})) as mock_vis, \
             patch.object(internal_api_routes, "_upsert_internal_api_key_in_db"):
            res_v1 = self.client.post(
                "/api/v1/emails/send",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={"to": "lead@acme.io", "subject": "Hi", "body": "Personalized", "visitor_session_token": "tok_abc"},
            )
            self.assertEqual(res_v1.status_code, 200)
            self.assertEqual(res_v1.json().get("sender_mode"), "visitor_oauth")
            mock_vis.assert_called_once()

    def test_08_n8n_failure_diagnostics_url_normalization_and_independent_delete(self):
        # 1. Automations Modal is PAUSED, n8n card exists with scheme-less URL, and n8n returns HTTP 404 -> exact diagnostic surfaced!
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "wf_shared_id_sys03",
                "name": "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)",
                "active": False,
                "events": {"email.batch": True},
                "workflow_json": self.sys03_json,
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {
                "id": "wf_shared_id_sys03",
                "name": "SYS-03 n8n Card",
                "enabled": True,
                "webhook_url": "n8n.example.test/webhook/portfolio-sys03-compose-outreach",
                "events": {"email.batch": True},
                "workflow_json": self.sys03_json,
            }
        ]
        resp_404 = MagicMock(status_code=404, text='{"code":404,"message":"The requested webhook is not registered"}')
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=resp_404) as mock_post, \
             patch.object(internal_api_routes, "_upsert_internal_api_key_in_db"):
            res = self.client.post(
                "/api/automations/workflows/execute",
                headers={"X-API-Key": "gb_live_test_master_key_2026"},
                json={
                    "event_type": "email.batch",
                    "live_execution": True,
                    "is_test_run": False,
                    "payload": {"actionMode": "save_custom_message", "composedMessageRaw": "Hi [[First Name]]"},
                },
            )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body.get("status"), "paused")
            self.assertFalse(body.get("dispatched_to_n8n"))
            self.assertIn("HTTP 404", body.get("message", ""))
            self.assertIn("https://n8n.example.test/", body.get("message", ""))
            # Verify scheme-less URL was normalized to https://
            self.assertTrue(mock_post.call_args_list[0][0][0].startswith("https://n8n.example.test/"))

        # 2. Deleting workflow in Automations Modal must NEVER delete the card from INTERNAL_API_STATE["n8n_workflows"]!
        admin_email = settings_rbac_routes._get_live_env_auth_config()["admin_email"]
        admin_tok = settings_rbac_routes._create_dashboard_session_token(
            role="admin", user_id=admin_email, email=admin_email, display_name="Master Admin"
        )
        with patch.object(automations_routes, "_save_automations_canvas_state"):
            res_del = self.client.delete(
                "/api/automations/workflows/wf_shared_id_sys03",
                headers={"X-GlennBot-Session": admin_tok},
            )
            self.assertEqual(res_del.status_code, 200)
            self.assertEqual(len(automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"]), 0)
            self.assertEqual(len(internal_api_routes.INTERNAL_API_STATE["n8n_workflows"]), 1)
            self.assertEqual(internal_api_routes.INTERNAL_API_STATE["n8n_workflows"][0]["id"], "wf_shared_id_sys03")

    def test_09_sys04_widget_cleaned_debit_card_payer_extraction_and_pure_json_receipt_flow(self):
        # 1. Widget HTML must NOT contain redundant Customer Name / Customer Email inputs or 1-Click button
        res_widget = self.client.get("/api/paypal/checkout-widget?theme=dark")
        self.assertEqual(res_widget.status_code, 200)
        html_str = res_widget.text
        self.assertNotIn("custNameIn", html_str)
        self.assertNotIn("custEmailIn", html_str)
        self.assertNotIn("instantSandboxBtn", html_str)
        self.assertNotIn("1-Click Test PayPal Order", html_str)
        self.assertNotIn("Customer Email (for Automated Digital Product Receipt)", html_str)
        self.assertIn("paypal-button-container", html_str)

        # 2. PayPal Debit/Credit Card Guest Checkout capture:
        #    Simulate capture returning payment_source.card.name="Mikee Quintos" (payer.name omitted)
        #    and GET /v2/checkout/orders/{id} supplying payer.email_address="meekikintos@gmail.com".
        cap_resp = MagicMock(
            status_code=201,
            text='{"status":"COMPLETED"}',
            json=MagicMock(return_value={
                "id": "CARD_ORDER_991",
                "status": "COMPLETED",
                "payment_source": {"card": {"name": "Mikee Quintos", "last_digits": "4242"}},
                "purchase_units": [{"payments": {"captures": [{"id": "CAP_CARD_991", "amount": {"currency_code": "USD", "value": "0.01"}}]}}],
            }),
        )
        get_order_resp = MagicMock(
            status_code=200,
            text='{"status":"COMPLETED"}',
            json=MagicMock(return_value={
                "id": "CARD_ORDER_991",
                "status": "COMPLETED",
                "payer": {"email_address": "meekikintos@gmail.com"},
                "payment_source": {"card": {"name": "Mikee Quintos"}},
            }),
        )
        dispatched_events = []

        def _capture_evt(evt_name, payload):
            dispatched_events.append((evt_name, payload))

        with patch.object(automations_routes, "_get_paypal_oauth_token_sync", return_value=("tok_sbx", "https://api-m.sandbox.paypal.com", "sandbox")), \
             patch.object(automations_routes.requests, "post", return_value=cap_resp) as mock_pp_post, \
             patch.object(automations_routes.requests, "get", return_value=get_order_resp) as mock_pp_get, \
             patch.object(automations_routes, "_execute_v1_send_email_inprocess") as mock_direct_v1_email, \
             patch.object(automations_routes, "_send_single_account_email_sync") as mock_direct_raw_email, \
             patch.object(automations_routes, "_save_paypal_backend_config"), \
             patch.object(internal_api_routes, "_dispatch_outbound_n8n_webhook_async", side_effect=_capture_evt):
            cap_res = automations_routes._capture_or_complete_paypal_order_sync({
                "order_id": "CARD_ORDER_991",
                "product_name": "GlennBot Digital Automation Blueprint & Template Pack (SYS-04)",
                "amount": "0.00",
            })
            # Verify Prefer: return=representation was sent to PayPal Capture API
            sent_hdrs = mock_pp_post.call_args.kwargs.get("headers") or {}
            self.assertEqual(sent_hdrs.get("Prefer"), "return=representation")
            mock_pp_get.assert_called_once()
            # Zero emails sent directly by backend Python!
            mock_direct_v1_email.assert_not_called()
            mock_direct_raw_email.assert_not_called()
            self.assertEqual(cap_res.get("status"), "success")
            self.assertEqual(cap_res.get("customer_name"), "Mikee Quintos")
            self.assertEqual(cap_res.get("customer_email"), "meekikintos@gmail.com")
            self.assertEqual(len(dispatched_events), 1)
            self.assertEqual(dispatched_events[0][0], "payment.completed")

        # 3. Now execute the ACTIVE SYS-04 JSON workflow natively against that exact payment.completed payload
        #    and verify Node 4 sends the receipt email to meekikintos@gmail.com & Node 5 logs Mikee Quintos!
        evt_payload = dispatched_events[0][1]
        sent_email_calls = []
        sheet_append_calls = []

        def _fake_v1_email(body, is_test_run=False):
            sent_email_calls.append(dict(body))
            return {"status": "success", "to": body.get("to")}

        def _fake_append_row(body):
            sheet_append_calls.append(dict(body))
            return {"status": "success", "appended_row_number": 2}

        with patch.object(automations_routes, "_execute_v1_send_email_inprocess", side_effect=_fake_v1_email), \
             patch.object(automations_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append_row):
            exec_res = automations_routes._execute_n8n_workflow_json_natively(
                self.sys04_json,
                event_type="payment.completed",
                event_data=evt_payload,
                is_test_run=False,
            )
            self.assertEqual(exec_res.get("status"), "success")
            self.assertEqual(len(sent_email_calls), 1)
            self.assertEqual(sent_email_calls[0]["to"], "meekikintos@gmail.com")
            self.assertEqual(sent_email_calls[0]["from_email"], "glennard.tasico.va@gmail.com")
            self.assertIn("Dear Mikee Quintos,", sent_email_calls[0]["body"])
            self.assertIn("CARD_ORDER_991", sent_email_calls[0]["body"])
            self.assertEqual(len(sheet_append_calls), 1)
            self.assertEqual(sheet_append_calls[0]["workbook_id"], "Paid Customer.xlsx")
            self.assertEqual(sheet_append_calls[0]["row"]["A"], "Mikee Quintos")
            self.assertEqual(sheet_append_calls[0]["row"]["C"], "CARD_ORDER_991")
            self.assertEqual(sheet_append_calls[0]["row"]["D"], "CAP_CARD_991")

    def test_10_sys02_auto_reply_email_json_passes_if_filter_and_replies(self):
        sys02_email_json = json.loads((ROOT_DIR / "Portfolio_SYS02_Auto_Reply_Email_Workflow.json").read_text(encoding="utf-8"))
        # 1. Verify webhook analysis detects email.received cleanly (not email.batch / payment.completed)
        a_em = internal_api_routes._analyze_n8n_workflow_json(sys02_email_json)
        self.assertTrue(a_em["events"]["email.received"])
        self.assertFalse(a_em["events"]["email.batch"])
        self.assertFalse(a_em["events"]["payment.completed"])
        self.assertEqual(a_em["webhook_path"], "email-thread-ai-agent")

        # 2. Verify NO `$json.data.` crash pattern exists anywhere in Filter GlennBot Automations Emails
        if_node = next(n for n in sys02_email_json["nodes"] if n.get("name") == "Filter GlennBot Automations Emails")
        if_dump = json.dumps(if_node.get("parameters") or {})
        self.assertNotIn("$json.data.", if_dump)

        # 3. Execute natively with a real incoming client email to glennard.tasico.va@gmail.com
        incoming_evt = {
            "event": "email.received",
            "account_id": "email_gmail_ca_svlaQjI-x1S7",
            "account_email": "glennard.tasico.va@gmail.com",
            "message_id": "msg_live_901",
            "thread_id": "thr_live_901",
            "subject": "Automation Inquiry",
            "sender": "Mikee Quintos <meekikintos@gmail.com>",
            "sender_name": "Mikee Quintos",
            "sender_email": "meekikintos@gmail.com",
            "snippet": "Hi Glennard, how much is an n8n automation workflow?",
            "body": "Hi Glennard, how much is an n8n automation workflow?",
        }
        sent_emails = []
        appended_rows = []
        with patch.object(automations_routes, "_read_spreadsheet_cells_sync", return_value={"status": "success", "rows": [], "next_empty_row": 2}), \
             patch.object(automations_routes, "_append_spreadsheet_row_sync", side_effect=lambda b: (appended_rows.append(dict(b)), {"status": "success", "appended_row_number": 2})[1]), \
             patch.object(automations_routes, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": "Dear Mikee Quintos,\n\nThanks for reaching out! I can help build your n8n workflow.\n\nRegards,\nGlennard"}), \
             patch.object(automations_routes, "_execute_v1_send_email_inprocess", side_effect=lambda b, is_test_run=False: (sent_emails.append(dict(b)), {"status": "success"})[1]):
            res_ok = automations_routes._execute_n8n_workflow_json_natively(
                sys02_email_json,
                event_type="email.received",
                event_data=incoming_evt,
                is_test_run=False,
            )
            self.assertEqual(res_ok.get("status"), "success")
            self.assertEqual(len(sent_emails), 1)
            self.assertEqual(sent_emails[0]["to"], "meekikintos@gmail.com")
            self.assertEqual(sent_emails[0]["subject"], "Re: Automation Inquiry")
            self.assertIn("Dear Mikee Quintos,", sent_emails[0]["body"])
            self.assertGreaterEqual(len(appended_rows), 2)

        # 4. Self-email from glennard.tasico.va@gmail.com must be routed to FALSE and send ZERO emails!
        self_evt = dict(incoming_evt, sender_email="glennard.tasico.va@gmail.com", sender="Glennard <glennard.tasico.va@gmail.com>")
        sent_self = []
        with patch.object(automations_routes, "_execute_v1_send_email_inprocess", side_effect=lambda b, is_test_run=False: (sent_self.append(dict(b)), {"status": "success"})[1]):
            automations_routes._execute_n8n_workflow_json_natively(
                sys02_email_json,
                event_type="email.received",
                event_data=self_evt,
                is_test_run=False,
            )
            self.assertEqual(len(sent_self), 0)

    def test_11_v1_comment_reply_resolves_or_auto_heals_missing_post_ext_record(self):
        import copy
        from datetime import datetime
        import pytz
        from sqlalchemy import text
        from core.database import db_engine
        from services.cloudinary_service import CLOUDINARY_COMMENTS_STORE
        from routers import comment_actions_routes

        rec_ext_id = "post_ext_aca573cdae"
        canon_id = "post_canon_ig_test_01"
        post_id_ig = "18119060471005406"
        comm_id_ig = "17987525078878673"
        fake_connected = [{
            "platform": "instagram",
            "account_id": "acc_ig_glennbot_test",
            "account_name": "GlennBot Automations",
            "username": "glennbot.automation",
        }]

        orig_loaded = CLOUDINARY_COMMENTS_STORE.get("loaded")
        orig_posts = copy.deepcopy(CLOUDINARY_COMMENTS_STORE.get("posts") or {})
        try:
            with db_engine.begin() as conn:
                conn.execute(text("DELETE FROM glennbot_scheduled_posts WHERE id IN (:a, :b)"), {"a": rec_ext_id, "b": canon_id})
                conn.execute(
                    text("""
                        INSERT INTO glennbot_scheduled_posts
                        (id, platform, page_id, account_name, post_type, caption, media_preview_url,
                         scheduled_time, status, status_message, external_post_id, permalink_url)
                        VALUES (:id, 'instagram', 'acc_ig_glennbot_test', 'GlennBot Automations', 'reels',
                                'Live IG test post', '', :stime, 'published',
                                'External API ID: z_ig_1 | Platform ID: 18119060471005406', :extid, '')
                    """),
                    {"id": canon_id, "stime": datetime.now(pytz.utc), "extid": post_id_ig},
                )

            # Case A: Stale post_ext_aca573cdae exists in CLOUDINARY_COMMENTS_STORE, deleted in DB (canonical post exists)
            CLOUDINARY_COMMENTS_STORE["loaded"] = True
            CLOUDINARY_COMMENTS_STORE["posts"] = {
                rec_ext_id: {
                    "platform": "instagram",
                    "page_id": "acc_ig_glennbot_test",
                    "account_name": "GlennBot Automations",
                    "comments": {
                        comm_id_ig: {
                            "comment_id": comm_id_ig,
                            "record_id": rec_ext_id,
                            "external_post_id": post_id_ig,
                            "platform": "instagram",
                            "account_name": "GlennBot Automations",
                            "author_name": "glenntasico",
                            "message": "comment testing",
                        }
                    },
                }
            }
            resolved_a = automations_routes._resolve_record_id_for_comment_v1(rec_ext_id, comm_id_ig, post_id_ig)
            self.assertEqual(resolved_a, canon_id)

            # Case B: Neither post_ext_aca573cdae nor canonical post exists in DB, only in CLOUDINARY_COMMENTS_STORE
            with db_engine.begin() as conn:
                conn.execute(text("DELETE FROM glennbot_scheduled_posts WHERE id IN (:a, :b)"), {"a": rec_ext_id, "b": canon_id})
            with patch.object(comment_actions_routes, "refresh_connected_accounts_cache", return_value=fake_connected), \
                 patch.object(comment_actions_routes, "get_zernio_commented_posts_list", return_value=[]):
                row_b = comment_actions_routes._find_or_heal_post_row_in_db(
                    record_id=rec_ext_id,
                    comment_id=comm_id_ig,
                    post_id=post_id_ig,
                )
                self.assertIsNotNone(row_b)
                self.assertEqual(row_b["id"], rec_ext_id)
                self.assertEqual(row_b["platform"], "instagram")
                self.assertEqual(row_b["external_post_id"], post_id_ig)

            # Case C: Missing in BOTH DB AND CLOUDINARY_COMMENTS_STORE; exact 5-field payload from n8n screenshot!
            with db_engine.begin() as conn:
                conn.execute(text("DELETE FROM glennbot_scheduled_posts WHERE id IN (:a, :b)"), {"a": rec_ext_id, "b": canon_id})
            CLOUDINARY_COMMENTS_STORE["posts"] = {}
            captured_reply_payload = []
            with patch.object(comment_actions_routes, "refresh_connected_accounts_cache", return_value=fake_connected), \
                 patch.object(comment_actions_routes, "get_zernio_commented_posts_list", return_value=[]), \
                 patch.object(automations_routes, "reply_to_comment", create=True, side_effect=lambda p: (captured_reply_payload.append(p), {"status": "success", "record_id": p.record_id})[1]), \
                 patch.object(automations_routes, "CommentReplyPayload", comment_actions_routes.CommentReplyPayload, create=True):
                res_c = automations_routes._execute_v1_comment_reply_or_dm_inprocess(
                    {
                        "record_id": rec_ext_id,
                        "post_id": post_id_ig,
                        "comment_id": comm_id_ig,
                        "message": "Yes, this is a live test!",
                        "send_dm": False,
                    },
                    is_send_dm_route=False,
                    is_test_run=False,
                )
                self.assertEqual(res_c.get("status"), "success")
                self.assertEqual(len(captured_reply_payload), 1)
                self.assertEqual(captured_reply_payload[0].record_id, rec_ext_id)
                self.assertEqual(captured_reply_payload[0].post_id, post_id_ig)
            # Confirm healed row actually persisted into glennbot_scheduled_posts
            with db_engine.connect() as conn:
                persisted = conn.execute(
                    text("SELECT id, platform, external_post_id FROM glennbot_scheduled_posts WHERE id = :id"),
                    {"id": rec_ext_id},
                ).mappings().first()
                self.assertIsNotNone(persisted)
                self.assertEqual(persisted["platform"], "instagram")
                self.assertEqual(persisted["external_post_id"], post_id_ig)
        finally:
            CLOUDINARY_COMMENTS_STORE["loaded"] = orig_loaded
            CLOUDINARY_COMMENTS_STORE["posts"] = orig_posts
            try:
                with db_engine.begin() as conn:
                    conn.execute(text("DELETE FROM glennbot_scheduled_posts WHERE id IN (:a, :b)"), {"a": rec_ext_id, "b": canon_id})
            except Exception:
                pass

    def test_12_paused_modal_and_no_dm_card_never_auto_replies_even_with_ghost_legacy_or_ai_url(self):
        # Reproduce exact user report:
        # 1. All Automations Modal workflows are PAUSED (active=False)
        # 2. Internal API (n8n) has NO Auto reply to DM card (only Post/Email cards)
        # 3. Stale ghost legacy `n8n_webhook_url` AND `last_ai_generated_workflow` point to an old DM n8n webhook!
        dm_wf_json = {
            "name": "Auto reply to DM (GlennBot Automations)",
            "active": False,
            "nodes": [
                {
                    "id": "n_dm",
                    "name": "Webhook Trigger",
                    "type": "n8n-nodes-base.webhook",
                    "typeVersion": 2,
                    "parameters": {"httpMethod": "POST", "path": "dm-thread-ai-agent"},
                }
            ],
            "connections": {},
        }
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "auto_wf_dm_paused",
                "name": "Auto reply to DM (GlennBot Automations)",
                "active": False,
                "events": {"message.received": True},
                "workflow_json": dm_wf_json,
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {
                "id": "n_post_only",
                "name": "Auto reply to post (GlennBot Automations)",
                "enabled": True,
                "webhook_url": "https://n8n.example.test/webhook/comment-thread-ai-agent",
                "events": {"comment.received": True, "message.received": False},
                "workflow_json": self.sys02_comment_json,
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_webhook_url"] = "https://n8n.example.test/webhook/dm-thread-ai-agent"
        internal_api_routes.INTERNAL_API_STATE["n8n_events"] = {"message.received": True}
        orig_last_ai = internal_api_routes.INTERNAL_API_STATE.get("last_ai_generated_workflow")
        internal_api_routes.INTERNAL_API_STATE["last_ai_generated_workflow"] = {
            "name": "Auto reply to DM (GlennBot Automations)",
            "webhook_path": "dm-thread-ai-agent",
            "events": {"message.received": True},
        }
        try:
            incoming_dm = {
                "platform": "instagram",
                "account_name": "GlennBot Automations",
                "conversation_id": "conv_ig_123",
                "text": "Kumusta kana?",
                "is_own": False,
            }
            with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post") as mock_post, \
                 patch.object(automations_routes, "_execute_n8n_workflow_json_natively") as mock_native:
                res_n8n = internal_api_routes._dispatch_outbound_n8n_webhook_sync("message.received", incoming_dm)
                self.assertFalse(res_n8n["dispatched"])
                mock_post.assert_not_called()

                automations_routes._execute_active_dashboard_automations_for_event(
                    "message.received", incoming_dm, wait_for_completion=True
                )
                mock_native.assert_not_called()
        finally:
            internal_api_routes.INTERNAL_API_STATE["last_ai_generated_workflow"] = orig_last_ai

    def test_13_whatsapp_dm_sender_updated_to_63_995_260_1753_across_json_and_backend(self):
        from routers import messages_routes

        dm_json_path = ROOT_DIR / "Portfolio_SYS02_Auto_Reply_DM_Workflow.json"
        self.assertTrue(dm_json_path.exists(), "Portfolio_SYS02_Auto_Reply_DM_Workflow.json must exist")
        raw_text = dm_json_path.read_text(encoding="utf-8")
        dm_wf = json.loads(raw_text)

        self.assertIn("+63 995 260 1753", raw_text)
        self.assertIn("9952601753", raw_text)
        self.assertIn("6b2217a2f209312492278d5b", raw_text)
        self.assertNotIn("+1 555 320 3003", raw_text)
        self.assertNotIn("+63 917 549 7760", raw_text)
        self.assertNotIn("$json.data.", raw_text)

        analyzed = internal_api_routes._analyze_n8n_workflow_json(dm_wf)
        evts = analyzed.get("events") or {}
        self.assertTrue(evts.get("message.received"))
        self.assertFalse(evts.get("comment.received"))
        self.assertFalse(evts.get("email.received"))

        # Verify own-sender classification: +63 995 260 1753 is own (no self-reply loop), client numbers are is_own=False
        msg_from_bot = messages_routes._parse_single_message_item(
            {"id": "m_bot_1", "sender": {"id": "639952601753", "name": "GlennBot Automations"}, "text": "Hi there!"},
            account_id="6b2217a2f209312492278d5b",
            account_name="GlennBot Automations",
            platform="whatsapp",
        )
        self.assertTrue(msg_from_bot["is_own"])

        msg_from_client = messages_routes._parse_single_message_item(
            {"id": "m_cust_1", "sender": {"id": "639175497760", "name": "Glennard"}, "text": "Hello test!"},
            account_id="6b2217a2f209312492278d5b",
            account_name="GlennBot Automations",
            platform="whatsapp",
        )
        self.assertFalse(msg_from_client["is_own"])

        # Verify preferred WhatsApp account lookup prefers +63 995 260 1753 (6b2217a2f209312492278d5b) over legacy numbers
        fake_wa_conns = [
            {"account_id": "6adda70399e7b30829e8859c", "platform": "whatsapp", "account_name": "HappyFinds Hub", "username": "+63 917 549 7760"},
            {"account_id": "6af6210fb722435238788b8f", "platform": "whatsapp", "account_name": "Glennard Tasico", "username": "+1 555 320 3003"},
            {"account_id": "6b2217a2f209312492278d5b", "platform": "whatsapp", "account_name": "GlennBot Automations", "username": "+63 995 260 1753"},
        ]
        with patch.object(messages_routes, "refresh_connected_accounts_cache", return_value=fake_wa_conns):
            pref_id, pref_name, pref_uname = messages_routes._resolve_preferred_whatsapp_account()
            self.assertEqual(pref_id, "6b2217a2f209312492278d5b")
            self.assertEqual(pref_name, "GlennBot Automations")
            self.assertEqual(pref_uname, "+63 995 260 1753")

        # Verify Filter GlennBot Automations DMs expression passes +63 995 260 1753 and excludes legacy +1 555 320 3003 / +63 917 549 7760
        filter_node = next(n for n in dm_wf["nodes"] if n.get("name") == "Filter GlennBot Automations DMs")
        expr_val1 = filter_node["parameters"]["conditions"]["string"][0]["value1"]
        expr_inner = expr_val1.strip()[3:-2].strip()

        wa_new_payload = {
            "body": {
                "event": "message.received",
                "platform": "whatsapp",
                "account_id": "6b2217a2f209312492278d5b",
                "account_name": "GlennBot Automations",
                "username": "+63 995 260 1753",
                "sender_phone": "+63 917 549 7760",
                "conversation_id": "wa_conv_1",
                "is_own": False,
            }
        }
        eval_new = automations_routes._eval_n8n_js_expression(expr_inner, wa_new_payload, {})
        self.assertIn("GlennBot Automations", str(eval_new))
        self.assertIn("+63 995 260 1753", str(eval_new))

        wa_old_555_payload = {
            "body": {
                "event": "message.received",
                "platform": "whatsapp",
                "account_id": "6af6210fb722435238788b8f",
                "account_name": "Glennard Tasico (+1 555 320 3003)",
                "username": "+1 555 320 3003",
                "conversation_id": "wa_conv_old_555",
                "is_own": False,
            }
        }
        eval_old_555 = automations_routes._eval_n8n_js_expression(expr_inner, wa_old_555_payload, {})
        self.assertNotIn("GlennBot Automations", str(eval_old_555))

        wa_old_917_payload = {
            "body": {
                "event": "message.received",
                "platform": "whatsapp",
                "account_id": "6adda70399e7b30829e8859c",
                "account_name": "Glennard Tasico (+63 917 549 7760)",
                "username": "+63 917 549 7760",
                "conversation_id": "wa_conv_old",
                "is_own": False,
            }
        }
        eval_old_917 = automations_routes._eval_n8n_js_expression(expr_inner, wa_old_917_payload, {})
        self.assertNotIn("GlennBot Automations", str(eval_old_917))

    def test_14_automations_modal_dm_send_resolves_new_whatsapp_platform_and_exposes_400_reason(self):
        from routers import messages_routes

        dm_wf = json.loads((ROOT_DIR / "Portfolio_SYS02_Auto_Reply_DM_Workflow.json").read_text(encoding="utf-8"))
        # 1. Verify SendMessagePayload accepts live WhatsApp account_id without defaulting to facebook
        fake_wa_conns = [
            {"account_id": "6b2217a2f209312492278d5b", "platform": "whatsapp", "account_name": "GlennBot Automations", "username": "+63 995 260 1753"},
        ]
        captured_resolve_args = []

        def fake_resolve_pairs(platform="", account_id="", account_name="", stored_z_acc_id="", preferred_key=""):
            captured_resolve_args.append((platform, account_id, account_name))
            return []

        orig_loaded = messages_routes.CLOUDINARY_MESSAGES_STORE.get("loaded")
        orig_convs = dict(messages_routes.CLOUDINARY_MESSAGES_STORE.get("conversations") or {})
        try:
            messages_routes.CLOUDINARY_MESSAGES_STORE["loaded"] = True
            messages_routes.CLOUDINARY_MESSAGES_STORE["conversations"] = {}
            with patch.object(messages_routes, "refresh_connected_accounts_cache", return_value=fake_wa_conns), \
                 patch.object(messages_routes, "deduplicate_and_merge_conversations_store", return_value=False), \
                 patch.object(messages_routes, "resolve_live_zernio_account_and_key_pairs", side_effect=fake_resolve_pairs):
                res = messages_routes.send_direct_message_reply(
                    messages_routes.SendMessagePayload(
                        conversation_id="conv_live_wa_995",
                        account_id="6b2217a2f209312492278d5b",
                        recipient_id="639175497760",
                        message="Hello from +63 995 260 1753",
                    ),
                    trigger_n8n_webhook=False,
                )
                self.assertEqual(res.get("status"), "error")
                self.assertEqual(res.get("error_code"), "WHATSAPP_SEND_ERROR")
                self.assertEqual(captured_resolve_args[0][0], "whatsapp")
                self.assertEqual(captured_resolve_args[0][1], "6b2217a2f209312492278d5b")
                self.assertEqual(captured_resolve_args[0][2], "GlennBot Automations")
        finally:
            messages_routes.CLOUDINARY_MESSAGES_STORE["loaded"] = orig_loaded
            messages_routes.CLOUDINARY_MESSAGES_STORE["conversations"] = orig_convs

        # 2. Verify Automations Modal DM execution passes 6b2217a2f209312492278d5b & exposes exact error message
        captured_send_payloads = []

        def fake_inprocess_send(body_dict, **kwargs):
            captured_send_payloads.append(dict(body_dict))
            return {"status": "error", "message": "Recipient phone number not in allowed list"}

        with patch.object(automations_routes, "_read_spreadsheet_cells_sync", return_value={"status": "success", "rows": [], "cells": {}, "next_empty_row": 2}), \
             patch.object(automations_routes, "_append_spreadsheet_row_sync", return_value={"status": "success", "appended_row_number": 21}), \
             patch.object(automations_routes, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": "Hello!"}), \
             patch.object(automations_routes, "enqueue_and_acquire_supabase_comment_queue_turn", return_value={"status": "success", "queueId": "q1"}), \
             patch.object(automations_routes, "complete_supabase_comment_queue_turn", return_value={"status": "success"}), \
             patch.object(automations_routes, "_execute_v1_send_message_inprocess", side_effect=fake_inprocess_send), \
             patch.object(automations_routes, "_schedule_debounced_automations_canvas_save", return_value=None):
            exec_res = automations_routes._execute_n8n_workflow_json_natively(
                dm_wf,
                "message.received",
                {
                    "platform": "whatsapp",
                    "account_id": "6b2217a2f209312492278d5b",
                    "account_name": "GlennBot Automations",
                    "username": "+63 995 260 1753",
                    "conversation_id": "conv_live_wa_995",
                    "participant_id": "639175497760",
                    "participant_name": "Glennard",
                    "text": "Hi test",
                    "is_own": False,
                },
                is_test_run=False,
            )
            send_step = next(s for s in exec_res["trace"] if s["node_name"] == "Send DM Reply as GlennBot Automations")
            self.assertEqual(send_step["status"], "error")
            self.assertIn("Recipient phone number not in allowed list", send_step["detail"])
            self.assertTrue(captured_send_payloads)
            self.assertEqual(captured_send_payloads[0].get("account_id"), "6b2217a2f209312492278d5b")
            self.assertEqual(captured_send_payloads[0].get("platform"), "whatsapp")

    def test_15_sys03_compose_batch_email_multiline_json_and_live_account_fallback(self):
        """
        Regression test for SYS-03 failing in both n8n (multi-line jsonBody dict crash)
        and Automations Modal (/api/email/send + stale email_gmail_ca_58qp11H0JD4J 404).
        """
        sys03_wf = json.loads((ROOT_DIR / "Portfolio_SYS03_Compose_Batch_Email_Workflow.json").read_text(encoding="utf-8"))
        # 1. All 5 HTTP Request nodes must use JSON.stringify string expressions (not raw dicts) and active Composio ID
        http_nodes = [n for n in sys03_wf["nodes"] if n.get("type") == "n8n-nodes-base.httpRequest"]
        self.assertEqual(len(http_nodes), 5)
        for hn in http_nodes:
            jb = (hn.get("parameters") or {}).get("jsonBody")
            self.assertIsInstance(jb, str, f"Node '{hn.get('name')}' jsonBody must be an expression string")
            self.assertTrue(jb.startswith("={{ JSON.stringify("), f"Node '{hn.get('name')}' must use JSON.stringify")
            self.assertNotIn("email_gmail_ca_58qp11H0JD4J", jb)

        # 2. All 3 SYS-03 actionModes with multi-line + quoted template execute cleanly in Automations Modal
        multiline_tpl = (
            'Hi [[First Name]] [[Last Name]],\n\n'
            'I came across "[[Company Name]]" and wanted to share how we automate CRM outreach.\n\n'
            'Contact: [[Email Address]] / [[Contact Number]]\n\n'
            'Best regards,\nGlennard'
        )
        captured_appends = []
        captured_sends = []

        def _fake_append(body):
            captured_appends.append(body)
            return {"status": "success", "appended_row_number": len(captured_appends)}

        def _fake_send_email(body, is_test_run=False):
            captured_sends.append((body, is_test_run))
            return {"status": "success", "to": body.get("to"), "from_email": "glennard.tasico.va@gmail.com"}

        with patch.object(automations_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append), \
             patch.object(automations_routes, "_execute_v1_send_email_inprocess", side_effect=_fake_send_email), \
             patch.object(automations_routes, "_schedule_debounced_automations_canvas_save", return_value=None):
            res_save = automations_routes._execute_n8n_workflow_json_natively(
                sys03_wf,
                "email.batch",
                {"actionMode": "save_custom_message", "composedMessageRaw": multiline_tpl},
                is_test_run=False,
            )
            self.assertEqual(res_save["status"], "success")
            self.assertEqual(captured_appends[-1]["sheet_name"], "Sheet1")
            self.assertIn("[[Company Name]]", captured_appends[-1]["row"]["A"])
            self.assertIn("\n\n", captured_appends[-1]["row"]["A"])

            res_wait = automations_routes._execute_n8n_workflow_json_natively(
                sys03_wf,
                "email.batch",
                {
                    "actionMode": "queue_batch_waiting",
                    "composedMessageRaw": multiline_tpl,
                    "subjectTemplate": "Quick question for [[Company Name]]",
                    "firstName": "Glennard",
                    "lastName": "Tasico",
                    "companyName": "Nexus Logistics PH",
                    "emailAddress": "glennardtasico@gmail.com",
                    "contactNumber": "+63 917 555 0142",
                    "batchRowKey": "row_nexus_1",
                },
                is_test_run=False,
            )
            self.assertEqual(res_wait["status"], "success")
            self.assertEqual(captured_appends[-1]["sheet_name"], "Sheet2")
            self.assertEqual(captured_appends[-1]["row"]["A"], "Waiting")
            self.assertIn('"Nexus Logistics PH"', captured_appends[-1]["row"]["H"])

            res_send = automations_routes._execute_n8n_workflow_json_natively(
                sys03_wf,
                "email.batch",
                {
                    "actionMode": "send_and_mark_done",
                    "composedMessageRaw": multiline_tpl,
                    "subjectTemplate": "Quick question for [[Company Name]]",
                    "firstName": "Glennard",
                    "lastName": "Tasico",
                    "companyName": "Nexus Logistics PH",
                    "emailAddress": "glennardtasico@gmail.com",
                    "contactNumber": "+63 917 555 0142",
                    "batchRowKey": "row_nexus_1",
                },
                is_test_run=False,
            )
            self.assertEqual(res_send["status"], "success")
            self.assertEqual(len(captured_sends), 1)
            sent_body, was_test = captured_sends[0]
            self.assertFalse(was_test)
            self.assertEqual(sent_body["to"], "glennardtasico@gmail.com")
            self.assertEqual(sent_body["subject"], "Quick question for Nexus Logistics PH")
            self.assertIn('"Nexus Logistics PH"', sent_body["body"])
            self.assertEqual(captured_appends[-1]["row"]["A"], "Done")

        # 3. Auto-heal converts legacy dict jsonBody + /api/email/send + stale account_id cleanly
        legacy_wf = json.loads(json.dumps(sys03_wf))
        for nd in legacy_wf["nodes"]:
            if nd.get("id") == "node-sys03-send-email":
                nd["parameters"]["url"] = "https://glennbot.2.29.196.54.sslip.io/api/email/send"
                nd["parameters"]["jsonBody"] = {
                    "account_id": "={{ 'email_gmail_ca_58qp11H0JD4J' }}",
                    "to": "={{ $('Parse [[Attributes]] & Prepare Compose.xlsx Data').item.json.emailAddress || '' }}",
                    "subject": "={{ $('Parse [[Attributes]] & Prepare Compose.xlsx Data').item.json.personalizedSubject || '' }}",
                    "body": "={{ $('Parse [[Attributes]] & Prepare Compose.xlsx Data').item.json.personalizedMessage || '' }}",
                }
        healed = internal_api_routes._auto_inject_credentials_into_workflow_json(legacy_wf, "https://glennbot.2.29.196.54.sslip.io/api/v1")
        healed_send = next(n for n in healed["nodes"] if n.get("id") == "node-sys03-send-email")
        self.assertIn("/api/v1/emails/send", healed_send["parameters"]["url"])
        self.assertIsInstance(healed_send["parameters"]["jsonBody"], str)
        self.assertIn("JSON.stringify", healed_send["parameters"]["jsonBody"])
        self.assertIn("email_gmail_ca_svlaQjI-x1S7", healed_send["parameters"]["jsonBody"])

        # 4. _send_single_account_email_sync falls back from stale ID to active glennard.tasico.va@gmail.com account
        #    while STILL returning 403 if an account belongs to another workspace!
        import routers.email_send_webhooks_routes as email_send_routes
        orig_accounts = list(email_send_routes.EMAIL_HUB_STATE.get("accounts") or [])
        try:
            email_send_routes.EMAIL_HUB_STATE["accounts"] = [
                {
                    "id": "email_gmail_ca_svlaQjI-x1S7",
                    "composio_connection_id": "ca_svlaQjI-x1S7",
                    "composio_entity_id": "glennbot_email_user",
                    "provider": "gmail",
                    "email_address": "glennard.tasico.va@gmail.com",
                },
                {
                    "id": "email_other_user_acc",
                    "owner_username": "alice",
                    "composio_connection_id": "ca_other",
                    "provider": "gmail",
                    "email_address": "alice@example.com",
                },
            ]
            with patch.object(email_send_routes, "_load_email_hub_state", return_value=None), \
                 patch.object(email_send_routes, "_composio_execute_tool", return_value={"successful": True, "data": {"id": "gm_1"}}) as mock_comp:
                ok_res = email_send_routes._send_single_account_email_sync(
                    {
                        "account_id": "email_gmail_ca_58qp11H0JD4J",
                        "to": "glennardtasico@gmail.com",
                        "subject": "SYS-03 Test",
                        "body": "Hello from fallback test",
                    },
                    owner_scope="",
                )
                self.assertEqual(ok_res.get("status"), "success")
                mock_comp.assert_called_once()
                self.assertEqual(mock_comp.call_args[0][1], "ca_svlaQjI-x1S7")

                denied_res = email_send_routes._send_single_account_email_sync(
                    {
                        "account_id": "email_other_user_acc",
                        "to": "glennardtasico@gmail.com",
                        "subject": "Cross-tenant test",
                        "body": "Should be denied",
                    },
                    owner_scope="bob",
                )
                self.assertEqual(getattr(denied_res, "status_code", 200), 403)
        finally:
            email_send_routes.EMAIL_HUB_STATE["accounts"] = orig_accounts

    def test_16_public_portfolio_sys03_execute_allowed_while_rbac_blocks_other_workflows(self):
        """
        Regression test for 3-tier RBAC middleware returning HTTP 401 on public Portfolio SYS-03
        browser calls to POST /api/automations/workflows/execute (Save Custom Message & Start Batch Email Send).
        """
        sys03_wf = json.loads((ROOT_DIR / "Portfolio_SYS03_Compose_Batch_Email_Workflow.json").read_text(encoding="utf-8"))
        # Case 1: Automations Modal is PAUSED, n8n SYS-03 card is ENABLED -> public browser call (NO X-API-Key, NO cookie) MUST dispatch to n8n!
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "auto_wf_1797154371572_aa048",
                "name": "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)",
                "active": False,
                "events": {"email.batch": True},
                "workflow_json": sys03_wf,
            }
        ]
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {
                "id": "n8n_sys03_live",
                "name": "Portfolio SYS-03",
                "enabled": True,
                "webhook_path": "portfolio-sys03-compose-outreach",
                "webhook_url": "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach",
                "events": {"email.batch": True},
                "workflow_json": sys03_wf,
            }
        ]
        fake_resp = MagicMock(status_code=200, text='{"message":"Workflow was started"}')
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp) as mock_post, \
             patch.object(automations_routes, "_schedule_debounced_automations_canvas_save", return_value=None):
            r_pub_n8n = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "workflow_id": "auto_wf_glennbot_portfolio_sys03_batch_email",
                    "event_type": "portfolio.batch_email",
                    "live_execution": True,
                    "test_payload": {
                        "actionMode": "save_custom_message",
                        "composedMessageRaw": "Hi [[First Name]],\n\nTest message!",
                        "subjectTemplate": "Quick question for [[Company Name]]",
                    },
                },
            )
            self.assertEqual(r_pub_n8n.status_code, 200)
            b_n8n = r_pub_n8n.json()
            self.assertEqual(b_n8n.get("status"), "success")
            self.assertTrue(b_n8n.get("dispatched_to_n8n"))
            self.assertEqual(b_n8n.get("execution_history"), [])
            mock_post.assert_called_once()

        # Case 2: Automations Modal is ACTIVE, n8n disabled -> public browser call (NO X-API-Key, NO cookie) runs natively!
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"][0]["active"] = True
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = []
        with patch.object(automations_routes, "_append_spreadsheet_row_sync", return_value={"status": "success", "appended_row_number": 2}) as mock_app, \
             patch.object(automations_routes, "_schedule_debounced_automations_canvas_save", return_value=None):
            r_pub_canvas = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "workflow_id": "auto_wf_glennbot_portfolio_sys03_batch_email",
                    "event_type": "email.batch",
                    "test_payload": {
                        "actionMode": "save_custom_message",
                        "composedMessageRaw": "Hi [[First Name]],\n\nSaved via Automations Modal!",
                    },
                },
            )
            self.assertEqual(r_pub_canvas.status_code, 200)
            b_can = r_pub_canvas.json()
            self.assertEqual(b_can.get("status"), "success")
            self.assertEqual(b_can.get("execution", {}).get("status"), "success")
            self.assertEqual(b_can.get("execution_history"), [])
            mock_app.assert_called_once()

        # Case 3: Unauthenticated caller trying to execute a NON-SYS-03 workflow -> STILL blocked with HTTP 401!
        r_blocked = self.client.post(
            "/api/automations/workflows/execute",
            json={
                "workflow_id": "auto_wf_glennbot_dm_default",
                "event_type": "message.received",
                "test_payload": {"text": "intrusion"},
            },
        )
        self.assertEqual(r_blocked.status_code, 401)

    def test_17_sys03_batch_payloads_no_circular_reference_and_full_portfolio_sequence(self):
        """
        Regression test for the production HTTP 500 bug where `primary_res["batch_results"] = batch_results`
        mutated `summary_record` in-place (which was stored by reference in `execution_history`), creating
        a circular reference (`ValueError: Circular reference detected`) that crashed batch_payloads AND
        permanently poisoned every subsequent `/api/automations/workflows/execute` call.
        Also verifies Portfolio's exact `mark_batch_sending` actionMode and `paused=False` when n8n dispatches.
        """
        sys03_wf = json.loads(Path("Portfolio_SYS03_Compose_Batch_Email_Workflow.json").read_text(encoding="utf-8"))
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"] = [
            {
                "id": "auto_wf_1797242999195_abb55",
                "name": "Portfolio SYS-03 — Custom Message & Batch Email Automation (Compose.xlsx)",
                "active": True,
                "events": {"email.batch": True},
                "workflow_json": sys03_wf,
            }
        ]
        automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"] = []
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = []

        appended_rows = []
        sent_emails = []

        def _fake_append(body):
            appended_rows.append(dict(body))
            return {"status": "success", "appended_row_number": len(appended_rows)}

        def _fake_send_email(body, is_test_run=False):
            sent_emails.append(dict(body))
            return {"status": "success", "message": "Email sent"}

        # Do NOT mock `_save_automations_canvas_state(sync_cloud=False)` — let real json.dumps run!
        with patch.object(automations_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append), \
             patch.object(automations_routes, "_execute_v1_send_email_inprocess", side_effect=_fake_send_email), \
             patch.object(automations_routes, "CLOUDINARY_CLOUD_NAME", ""):
            # 1. Phase 1: `batch_payloads` queue_batch_waiting (previously created circular ref & HTTP 500!)
            r_batch = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "event_type": "email.batch",
                    "live_execution": True,
                    "batch_payloads": [
                        {
                            "actionMode": "queue_batch_waiting",
                            "firstName": "Glennard",
                            "lastName": "Tasico",
                            "companyName": "Nexus Logistics PH",
                            "emailAddress": "glennardtasico@gmail.com",
                            "contactNumber": "+63 917 555 0142",
                            "composedMessageRaw": "Hi [[First Name]] [[Last Name]],\n\nChecking in about [[Company Name]]!",
                            "batchRowKey": "portfolio_row_test_1",
                        }
                    ],
                },
            )
            self.assertEqual(r_batch.status_code, 200, r_batch.text)
            b_batch = r_batch.json()
            self.assertEqual(b_batch.get("status"), "success")
            self.assertEqual(b_batch.get("execution", {}).get("status"), "success")
            self.assertEqual(b_batch.get("execution", {}).get("batch_count"), 1)
            self.assertEqual(len(b_batch.get("batch_results") or []), 1)
            # Confirm execution_history is 100% JSON-serializable with zero circular references
            json.dumps(automations_routes.AUTOMATIONS_CANVAS_STATE["execution_history"])

            # 2. Immediately follow with Save Custom Message (must NOT hit poisoned history 500!)
            r_save = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "event_type": "email.batch",
                    "test_payload": {
                        "actionMode": "save_custom_message",
                        "composedMessageRaw": "Hi [[First Name]],\n\nSecond paragraph!",
                        "subjectTemplate": "Quick question for [[Company Name]]",
                    },
                },
            )
            self.assertEqual(r_save.status_code, 200, r_save.text)
            self.assertEqual(r_save.json().get("status"), "success")
            self.assertEqual(r_save.json().get("execution", {}).get("status"), "success")

            # 3. Phase 2 Step A: Portfolio's exact `mark_batch_sending` actionMode (even without event_type)
            r_sending = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "test_payload": {
                        "actionMode": "mark_batch_sending",
                        "firstName": "Glennard",
                        "lastName": "Tasico",
                        "companyName": "Nexus Logistics PH",
                        "emailAddress": "glennardtasico@gmail.com",
                        "composedMessageRaw": "Hi [[First Name]]",
                        "batchRowKey": "portfolio_row_test_1",
                    }
                },
            )
            self.assertEqual(r_sending.status_code, 200, r_sending.text)
            self.assertEqual(r_sending.json().get("status"), "success")
            self.assertEqual(r_sending.json().get("execution", {}).get("status"), "success")

            # 4. Phase 2 Step B: `send_and_mark_done`
            r_done = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "event_type": "email.batch",
                    "test_payload": {
                        "actionMode": "send_and_mark_done",
                        "firstName": "Glennard",
                        "lastName": "Tasico",
                        "companyName": "Nexus Logistics PH",
                        "emailAddress": "glennardtasico@gmail.com",
                        "composedMessageRaw": "Hi [[First Name]],\n\nReady to automate [[Company Name]]?",
                        "subjectTemplate": "Quick question for [[Company Name]]",
                        "batchRowKey": "portfolio_row_test_1",
                    },
                },
            )
            self.assertEqual(r_done.status_code, 200, r_done.text)
            self.assertEqual(r_done.json().get("status"), "success")
            self.assertEqual(r_done.json().get("execution", {}).get("status"), "success")
            self.assertEqual(len(sent_emails), 1)
            self.assertEqual(sent_emails[0].get("to"), "glennardtasico@gmail.com")
            self.assertEqual(sent_emails[0].get("subject"), "Quick question for Nexus Logistics PH")
            # Confirm statuses written to Compose.xlsx: Waiting, Sheet1 save, Sending, Sending+Done
            sheet2_statuses = [r["row"]["A"] for r in appended_rows if r.get("sheet_name") == "Sheet2"]
            self.assertIn("Waiting", sheet2_statuses)
            self.assertIn("Sending", sheet2_statuses)
            self.assertIn("Done", sheet2_statuses)

        # 5. Paused Automations Modal + Enabled n8n -> must return paused=False, status="success", dispatched_to_n8n=True
        automations_routes.AUTOMATIONS_CANVAS_STATE["workflows"][0]["active"] = False
        internal_api_routes.INTERNAL_API_STATE["n8n_workflows"] = [
            {
                "id": "n8n_sys03_live_17",
                "name": "Portfolio SYS-03",
                "enabled": True,
                "webhook_path": "portfolio-sys03-compose-outreach",
                "webhook_url": "https://n8n.example.test/webhook/portfolio-sys03-compose-outreach",
                "events": {"email.batch": True},
                "workflow_json": sys03_wf,
            }
        ]
        fake_resp = MagicMock(status_code=200, text='{"message":"Workflow was started"}')
        with patch.object(internal_api_routes.N8N_HTTP_SESSION, "post", return_value=fake_resp):
            r_n8n = self.client.post(
                "/api/automations/workflows/execute",
                json={
                    "event_type": "email.batch",
                    "test_payload": {"actionMode": "save_custom_message", "composedMessageRaw": "Hi [[First Name]]"},
                },
            )
            self.assertEqual(r_n8n.status_code, 200)
            b_n8n = r_n8n.json()
            self.assertEqual(b_n8n.get("status"), "success")
            self.assertTrue(b_n8n.get("dispatched_to_n8n"))
            self.assertFalse(b_n8n.get("paused"))


if __name__ == "__main__":
    unittest.main()




