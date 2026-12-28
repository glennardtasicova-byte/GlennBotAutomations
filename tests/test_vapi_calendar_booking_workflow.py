import copy
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import main as app_main
import routers.automations_routes as auto_routes
import routers.calendar_sync_routes as cal_sync_routes
import routers.internal_api_routes as internal_routes
import routers.settings_rbac_routes as rbac_routes
import routers.vapi_routes as vapi_routes
from tests.test_rbac_3tier_isolation import MiniASGIClient


WORKFLOW_JSON_PATH = os.path.join(ROOT_DIR, "VAPI_Calendar_Appointment_Booking_Workflow.json")
LIVE_AUDIT_WORKFLOW_JSON_PATH = os.path.join(ROOT_DIR, "VAPI_Live_Client_Audit_Booking_Workflow.json")
DEMO_HOST_EMAIL = "glennard.tasico.va@gmail.com"
LIVE_AUDIT_HOST_EMAIL = "glennardtasico@gmail.com"


def _mock_http_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.json.return_value = payload if payload is not None else {}
    return resp


class TestVapiCalendarBookingWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MiniASGIClient(app_main.app)
        cfg = rbac_routes._get_live_env_auth_config()
        cls.admin_email = cfg["admin_email"]
        cls.admin_tok = rbac_routes._create_dashboard_session_token(
            role="admin", user_id=cls.admin_email, email=cls.admin_email, display_name="Master Admin"
        )
        cls.hdr_admin = {"X-GlennBot-Session": cls.admin_tok}
        with open(WORKFLOW_JSON_PATH, "r", encoding="utf-8") as f:
            cls.workflow_json = json.load(f)
        with open(LIVE_AUDIT_WORKFLOW_JSON_PATH, "r", encoding="utf-8") as f:
            cls.live_audit_workflow_json = json.load(f)

    def setUp(self):
        vapi_routes._VAPI_ASSISTANT_CACHE.update({"assistant_id": "", "fetched_at": 0.0, "data": None})

    def test_01_workflow_json_classification_and_zero_secrets(self):
        raw_text = json.dumps(self.workflow_json)
        self.assertIn("gb_live_YOUR_GLENNBOT_API_KEY", raw_text)
        self.assertIn("Appointment.xlsx", raw_text)
        self.assertIn(DEMO_HOST_EMAIL, raw_text)
        self.assertNotIn("9c62a40e-baa9-4032-aa2d-c57125ee8ea3", raw_text)

        analysis = internal_routes._analyze_n8n_workflow_json(self.workflow_json)
        events = analysis.get("events") or {}
        self.assertTrue(events.get("vapi.tool_call"), "Must classify as vapi.tool_call=True")
        self.assertFalse(events.get("vapi.live_audit_tool_call"), "SYS-05 demo must NOT classify as live_audit")
        self.assertFalse(events.get("calendar.scheduled"), "Must NOT misfire on calendar.scheduled")

        live_raw = json.dumps(self.live_audit_workflow_json)
        self.assertIn("gb_live_YOUR_GLENNBOT_API_KEY", live_raw)
        self.assertIn("Appointment v2.xlsx", live_raw)
        self.assertIn(LIVE_AUDIT_HOST_EMAIL, live_raw)
        live_analysis = internal_routes._analyze_n8n_workflow_json(self.live_audit_workflow_json)
        live_events = live_analysis.get("events") or {}
        self.assertTrue(live_events.get("vapi.live_audit_tool_call"), "Live Audit JSON must classify as vapi.live_audit_tool_call=True")
        self.assertFalse(live_events.get("vapi.tool_call"), "Live Audit JSON must NOT misfire on SYS-05 vapi.tool_call")

    def test_02_webhook_auth_size_cap_and_paused_workflow_invariant(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_test_key_never_used_as_secret",
            "VAPI_TOOL_WEBHOOK_SECRET": "test_vapi_webhook_secret_abc123",
        }
        vapi_payload = {
            "message": {
                "type": "tool-calls",
                "call": {"id": "call_vapi_test_001"},
                "toolCallList": [
                    {
                        "id": "tc_001",
                        "type": "function",
                        "function": {
                            "name": "check_calendar_availability",
                            "arguments": {
                                "date": "2026-12-23",
                                "start_time": "10:00",
                                "end_time": "11:00",
                                "meeting_platform": "google_meet",
                            },
                        },
                    }
                ],
            }
        }
        with patch.dict(os.environ, fake_env, clear=False):
            # Missing secret -> 401
            r_no_sec = self.client.post("/api/webhooks/vapi/tool-calls", json=vapi_payload)
            self.assertEqual(r_no_sec.status_code, 401)

            # Wrong secret -> 401
            r_bad_sec = self.client.post(
                "/api/webhooks/vapi/tool-calls",
                headers={"x-vapi-secret": "wrong_secret"},
                json=vapi_payload,
            )
            self.assertEqual(r_bad_sec.status_code, 401)

            # Oversized payload (> 128 KB) -> 413
            r_big = self.client.post(
                "/api/webhooks/vapi/tool-calls",
                headers={"x-vapi-secret": "test_vapi_webhook_secret_abc123"},
                json={"pad": "x" * (130 * 1024)},
            )
            self.assertEqual(r_big.status_code, 413)

            # Valid secret, but NO active workflow in Automations Modal or n8n -> ZERO actions executed!
            with (
                patch.dict(auto_routes.AUTOMATIONS_CANVAS_STATE, {"workflows": []}, clear=False),
                patch.object(auto_routes, "_load_automations_canvas_state", return_value=auto_routes.AUTOMATIONS_CANVAS_STATE),
                patch.dict(internal_routes.INTERNAL_API_STATE, {"n8n_workflows": [], "n8n_webhook_url": ""}, clear=False),
                patch.object(auto_routes, "_append_spreadsheet_row_sync") as mock_append,
                patch("routers.calendar_booking_routes._schedule_composio_calendar_event_sync") as mock_sched,
            ):
                r_paused = self.client.post(
                    "/api/webhooks/vapi/tool-calls",
                    headers={"x-vapi-secret": "test_vapi_webhook_secret_abc123"},
                    json=vapi_payload,
                )
                self.assertEqual(r_paused.status_code, 200)
                body = r_paused.json()
                self.assertEqual(len(body["results"]), 1)
                self.assertEqual(body["results"][0]["toolCallId"], "tc_001")
                self.assertIn("currently paused", body["results"][0]["result"].lower())
                mock_append.assert_not_called()
                mock_sched.assert_not_called()

    def _run_native_workflow(
        self,
        tool_name,
        arguments,
        cal_events,
        cal_accounts,
        schedule_side_effect=None,
        workflow_json=None,
        event_type="vapi.tool_call",
    ):
        captured_appends = []
        captured_schedules = []

        def _fake_append(body_dict):
            captured_appends.append(dict(body_dict))
            return {"status": "success", "appended_row_number": len(captured_appends) + 1}

        def _fake_schedule(body_dict, owner_scope=""):
            captured_schedules.append({"body": dict(body_dict), "owner_scope": owner_scope})
            if callable(schedule_side_effect):
                return schedule_side_effect(body_dict, owner_scope)
            plat = body_dict.get("meeting_platform") or "google_meet"
            join_url = "https://zoom.us/j/98765432100" if plat == "zoom" else "https://meet.google.com/abc-defg-hij"
            return {
                "status": "success",
                "event": {
                    "id": "ev_live_001",
                    "meeting_url": join_url,
                    "html_link": join_url,
                    "meeting_platform": plat,
                },
                "message": "Scheduled live!",
            }

        event_data = {
            "tool_name": tool_name,
            "tool_call_id": f"tc_{tool_name}",
            "call_id": "call_live_999",
            "arguments": arguments,
            **arguments,
        }

        with (
            patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
            patch.object(cal_sync_routes, "_sync_external_composio_calendar_events", return_value=None),
            patch.dict(
                cal_sync_routes.CALENDAR_HUB_STATE,
                {
                    "accounts": list(cal_accounts),
                    "events": list(cal_events),
                    "last_live_sync_ts": 9999999999.0,
                },
                clear=False,
            ),
            patch.object(auto_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append),
            patch("routers.calendar_booking_routes._schedule_composio_calendar_event_sync", side_effect=_fake_schedule),
        ):
            res = auto_routes._execute_n8n_workflow_json_natively(
                workflow_json or self.workflow_json,
                event_type,
                event_data,
                is_test_run=False,
            )
        return res, captured_schedules, captured_appends

    def test_03_availability_conflict_and_from_to_validation(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        target_date = (datetime.now(MANILA_TZ) + timedelta(days=2)).strftime("%Y-%m-%d")
        busy_events = [
            {
                "id": "ev_busy_1",
                "account_id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "subject": "Existing Demo Call",
                "start_iso": f"{target_date}T10:00:00+08:00",
                "end_iso": f"{target_date}T11:00:00+08:00",
                "status": "confirmed",
                "availability": "busy",
            }
        ]
        signed_in_accounts = [
            {
                "id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_gcal_live_001",
            }
        ]

        # 1. Overlapping slot (10:30 - 11:30 overlaps 10:00 - 11:00) -> NOT AVAILABLE
        res_busy, scheds, appends = self._run_native_workflow(
            "check_calendar_availability",
            {"date": target_date, "start_time": "10:30", "end_time": "11:30", "meeting_platform": "google_meet"},
            busy_events,
            signed_in_accounts,
        )
        wh = res_busy.get("webhook_response") or {}
        self.assertFalse(wh.get("available"))
        self.assertIn("NOT AVAILABLE", wh.get("result", ""))
        self.assertIn("another date", wh.get("result", "").lower())
        self.assertEqual(len(scheds), 0)
        self.assertEqual(len(appends), 0)

        # 2. Missing end_time (must enforce From -> To, no fixed duration!)
        res_no_end, scheds2, appends2 = self._run_native_workflow(
            "check_calendar_availability",
            {"date": target_date, "start_time": "14:00", "meeting_platform": "google_meet"},
            busy_events,
            signed_in_accounts,
        )
        wh2 = res_no_end.get("webhook_response") or {}
        self.assertIn("start time (from) and end time (to)", wh2.get("result", "").lower())
        self.assertEqual(len(scheds2), 0)
        self.assertEqual(len(appends2), 0)

        # 3. Free slot (14:00 - 15:30) -> AVAILABLE
        res_ok, scheds3, appends3 = self._run_native_workflow(
            "check_calendar_availability",
            {"date": target_date, "start_time": "14:00", "end_time": "15:30", "meeting_platform": "google_meet"},
            busy_events,
            signed_in_accounts,
        )
        wh3 = res_ok.get("webhook_response") or {}
        self.assertTrue(wh3.get("available"))
        self.assertTrue(wh3.get("account_connected"))
        self.assertIn("AVAILABLE:", wh3.get("result", ""))
        self.assertEqual(len(scheds3), 0)
        self.assertEqual(len(appends3), 0)

    def test_04_book_meeting_when_glennard_signed_in_schedules_and_appends_appointment_xlsx(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        date_gm = (datetime.now(MANILA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")
        date_z = (datetime.now(MANILA_TZ) + timedelta(days=4)).strftime("%Y-%m-%d")
        signed_in_accounts = [
            {
                "id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_gcal_live_001",
            },
            {
                "id": "cal_zoom_glennard",
                "provider": "zoom",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_zoom_live_002",
            },
        ]

        # Test Google Meet booking with custom 90-minute From -> To (14:00 -> 15:30)
        res_gm, scheds_gm, appends_gm = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": date_gm,
                "start_time": "14:00",
                "end_time": "15:30",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Maria Santos",
                "phone": "+639171234567",
                "email": "maria.santos@example.com",
                "notes": "AI CRM & n8n Discovery Call",
            },
            [],
            signed_in_accounts,
        )
        wh_gm = res_gm.get("webhook_response") or {}
        self.assertTrue(wh_gm.get("booked"))
        self.assertEqual(wh_gm.get("meeting_url"), "https://meet.google.com/abc-defg-hij")
        self.assertIn("BOOKED & INVITE SENT", wh_gm.get("result", ""))

        self.assertEqual(len(scheds_gm), 1)
        s_body = scheds_gm[0]["body"]
        self.assertEqual(s_body["account_id"], "cal_gcal_glennard")
        self.assertEqual(s_body["meeting_platform"], "google_meet")
        self.assertEqual(s_body["date"], date_gm)
        self.assertEqual(s_body["start_time"], "14:00")
        self.assertEqual(s_body["end_time"], "15:30")
        self.assertEqual(s_body["attendees"], ["maria.santos@example.com"])
        self.assertEqual(s_body["sender_email"], DEMO_HOST_EMAIL)

        self.assertEqual(len(appends_gm), 1)
        a_body = appends_gm[0]
        self.assertEqual(a_body["workbook_id"], "Appointment.xlsx")
        self.assertEqual(a_body["sheet_name"], "Sheet1")
        row = a_body["row"]
        self.assertEqual(row["B"], "Maria Santos")
        self.assertEqual(row["C"], "+639171234567")
        self.assertEqual(row["D"], "maria.santos@example.com")
        self.assertEqual(row["E"], date_gm)
        self.assertEqual(row["F"], "2:00 PM - 3:30 PM (Asia/Manila)")
        self.assertEqual(row["G"], "Google Meet")
        self.assertEqual(row["H"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual(row["I"], "Booked & Invite Sent")
        self.assertEqual(row["J"], "AI CRM & n8n Discovery Call")

        # Also test Zoom booking with custom 45-minute From -> To (09:15 -> 10:00)
        res_z, scheds_z, appends_z = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": date_z,
                "start_time": "09:15",
                "end_time": "10:00",
                "meeting_platform": "zoom",
                "caller_name": "Carlo Reyes",
                "phone": "09185551234",
                "email": "carlo.reyes@example.com",
            },
            [],
            signed_in_accounts,
        )
        self.assertEqual(len(scheds_z), 1)
        self.assertEqual(scheds_z[0]["body"]["account_id"], "cal_zoom_glennard")
        self.assertEqual(scheds_z[0]["body"]["meeting_platform"], "zoom")
        self.assertEqual(appends_z[0]["row"]["G"], "Zoom")
        self.assertEqual(appends_z[0]["row"]["H"], "https://zoom.us/j/98765432100")
        self.assertEqual(appends_z[0]["row"]["I"], "Booked & Invite Sent")

    def test_05_book_meeting_when_glennard_signed_out_logs_pending_in_appointment_xlsx(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        date_pend = (datetime.now(MANILA_TZ) + timedelta(days=5)).strftime("%Y-%m-%d")
        # Even if ANOTHER account is connected, glennardtasico@gmail.com is NOT signed in!
        other_accounts = [
            {
                "id": "cal_gcal_other",
                "provider": "google_calendar",
                "email_address": "someone.else@gmail.com",
                "composio_connection_id": "ca_other_999",
            }
        ]
        res_pend, scheds, appends = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": date_pend,
                "start_time": "16:00",
                "end_time": "17:00",
                "meeting_platform": "google_meet",
                "caller_name": "Ana Cruz",
                "phone": "+639991112222",
                "email": "ana.cruz@example.com",
                "notes": "Portfolio Automation Quote",
            },
            [],
            other_accounts,
        )
        wh = res_pend.get("webhook_response") or {}
        self.assertFalse(wh.get("booked"))
        self.assertTrue(wh.get("pending"))
        self.assertIn("SAVED AS PENDING", wh.get("result", ""))
        self.assertIn("once he is available", wh.get("result", "").lower())

        # Must NOT schedule via another account
        self.assertEqual(len(scheds), 0)
        # MUST still append verified caller details to Appointment.xlsx as Pending
        self.assertEqual(len(appends), 1)
        row = appends[0]["row"]
        self.assertEqual(appends[0]["workbook_id"], "Appointment.xlsx")
        self.assertEqual(row["B"], "Ana Cruz")
        self.assertEqual(row["C"], "+639991112222")
        self.assertEqual(row["D"], "ana.cruz@example.com")
        self.assertEqual(row["E"], date_pend)
        self.assertEqual(row["F"], "4:00 PM - 5:00 PM (Asia/Manila)")
        self.assertEqual(row["G"], "Google Meet")
        self.assertEqual(row["H"], "")
        self.assertEqual(row["I"], "Pending (Send Invite Later)")

    def test_06_vapi_webhook_end_to_end_dispatches_active_automations_modal_workflow(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        date_e2e = (datetime.now(MANILA_TZ) + timedelta(days=6)).strftime("%Y-%m-%d")
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_e2e_vapi_key",
            "VAPI_TOOL_WEBHOOK_SECRET": "e2e_vapi_tool_secret_777",
        }
        active_wf_entry = {
            "id": "wf_vapi_cal_booking_test",
            "name": self.workflow_json["name"],
            "active": True,
            "events": {"vapi.tool_call": True},
            "workflow_json": self.workflow_json,
        }
        vapi_payload = {
            "message": {
                "type": "tool-calls",
                "call": {"id": "call_e2e_001"},
                "toolCallList": [
                    {
                        "id": "tc_live_e2e_1",
                        "type": "function",
                        "function": {
                            "name": "check_calendar_availability",
                            "arguments": json.dumps({
                                "date": date_e2e,
                                "start_time": "13:00",
                                "end_time": "14:00",
                                "meeting_platform": "google_meet",
                            }),
                        },
                    }
                ],
            }
        }
        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.dict(auto_routes.AUTOMATIONS_CANVAS_STATE, {"workflows": [active_wf_entry], "executions": []}, clear=False),
            patch.object(auto_routes, "_load_automations_canvas_state", return_value=auto_routes.AUTOMATIONS_CANVAS_STATE),
            patch.object(auto_routes, "_save_automations_canvas_state", return_value=True),
            patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
            patch.object(cal_sync_routes, "_sync_external_composio_calendar_events", return_value=None),
            patch.dict(
                cal_sync_routes.CALENDAR_HUB_STATE,
                {
                    "accounts": [
                        {
                            "id": "cal_gcal_glennard",
                            "provider": "google_calendar",
                            "email_address": DEMO_HOST_EMAIL,
                            "composio_connection_id": "ca_gcal_live_001",
                        }
                    ],
                    "events": [],
                    "last_live_sync_ts": 9999999999.0,
                },
                clear=False,
            ),
        ):
            r = self.client.post(
                "/api/webhooks/vapi/tool-calls",
                headers={"x-vapi-secret": "e2e_vapi_tool_secret_777"},
                json=vapi_payload,
            )
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(len(body["results"]), 1)
            self.assertEqual(body["results"][0]["toolCallId"], "tc_live_e2e_1")
            self.assertIn("AVAILABLE:", body["results"][0]["result"])
            # VAPI requires single-line strings without newlines
            self.assertNotIn("\n", body["results"][0]["result"])

    def test_07_patch_assistant_syncs_and_removes_calendar_booking_tools_safely(self):
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_tools_secret_never_leak",
            "VAPI_ASSISTANT_ID": "asst_tools_8888",
            "PUBLIC_APP_URL": "https://glennbot.2.29.196.54.sslip.io",
        }
        existing_asst = {
            "id": "asst_tools_8888",
            "name": "Riley",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "system", "content": "You are Riley."}],
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "custom_unrelated_tool", "description": "Keep me"},
                    }
                ],
            },
        }
        expected_secret = vapi_routes._get_vapi_tool_webhook_secret.__wrapped__ if hasattr(vapi_routes._get_vapi_tool_webhook_secret, "__wrapped__") else None

        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, existing_asst)),
            patch.object(vapi_routes.HTTP_SESSION, "patch") as mock_patch,
        ):
            derived_secret = vapi_routes._get_vapi_tool_webhook_secret()
            self.assertTrue(len(derived_secret) >= 32)
            self.assertNotEqual(derived_secret, "priv_tools_secret_never_leak")

            def _echo_patch(url, headers=None, json=None, timeout=15):
                merged = dict(existing_asst)
                merged.update(json or {})
                return _mock_http_response(200, merged)

            mock_patch.side_effect = _echo_patch

            # 1. Enable calendar booking tools
            r_on = self.client.request(
                "PATCH",
                "/api/vapi/assistant",
                headers=self.hdr_admin,
                json={"enable_calendar_booking_tools": True},
            )
            self.assertEqual(r_on.status_code, 200)
            self.assertNotIn("priv_tools_secret_never_leak", r_on.text)
            self.assertTrue(r_on.json()["assistant"]["calendar_booking_tools_enabled"])

            sent_tools = (mock_patch.call_args.kwargs.get("json") or {}).get("model", {}).get("tools", [])
            tool_names = [t["function"]["name"] for t in sent_tools]
            self.assertIn("custom_unrelated_tool", tool_names)
            self.assertIn("check_calendar_availability", tool_names)
            self.assertIn("book_calendar_meeting", tool_names)
            for t in sent_tools:
                if t["function"]["name"] in ("check_calendar_availability", "book_calendar_meeting"):
                    self.assertEqual(t["server"]["url"], "https://glennbot.2.29.196.54.sslip.io/api/webhooks/vapi/tool-calls")
                    self.assertEqual(t["server"]["secret"], derived_secret)
                    req_fields = t["function"]["parameters"]["required"]
                    self.assertIn("start_time", req_fields)
                    self.assertIn("end_time", req_fields)

            # 2. Disable calendar booking tools -> removes only our 2 tools, keeps unrelated tool
            r_off = self.client.request(
                "PATCH",
                "/api/vapi/assistant",
                headers=self.hdr_admin,
                json={"enable_calendar_booking_tools": False},
            )
            self.assertEqual(r_off.status_code, 200)
            self.assertFalse(r_off.json()["assistant"]["calendar_booking_tools_enabled"])
            sent_tools_off = (mock_patch.call_args.kwargs.get("json") or {}).get("model", {}).get("tools", [])
            self.assertEqual([t["function"]["name"] for t in sent_tools_off], ["custom_unrelated_tool"])

    def test_08_stale_llm_year_auto_corrects_to_current_year_and_blocks_past_dates(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        now_ph = datetime.now(MANILA_TZ)
        tomorrow_ph = now_ph + timedelta(days=1)
        yesterday_ph = now_ph - timedelta(days=1)
        stale_tomorrow_str = f"2024-{tomorrow_ph.strftime('%m-%d')}"
        expected_tomorrow_str = tomorrow_ph.strftime("%Y-%m-%d")

        signed_in_accounts = [
            {
                "id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_gcal_live_001",
            }
        ]

        # 1. Stale LLM year (e.g. 2024-12-24 when today is 2026-12-21) auto-rolls forward to current year!
        res_fixed, scheds, appends = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": stale_tomorrow_str,
                "start_time": "10:00",
                "end_time": "11:00",
                "meeting_platform": "google_meet",
                "caller_name": "Geo Ong",
                "phone": "09175497760",
                "email": "geo.ong@example.com",
            },
            [],
            signed_in_accounts,
        )
        self.assertEqual(len(scheds), 1)
        self.assertEqual(scheds[0]["body"]["date"], expected_tomorrow_str)
        self.assertEqual(appends[0]["row"]["E"], expected_tomorrow_str)
        self.assertTrue((res_fixed.get("webhook_response") or {}).get("booked"))

        # 2. Yesterday in the current year is cleanly rejected as a past date
        if yesterday_ph.year == now_ph.year:
            res_past, scheds_p, appends_p = self._run_native_workflow(
                "check_calendar_availability",
                {
                    "date": yesterday_ph.strftime("%Y-%m-%d"),
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "meeting_platform": "google_meet",
                },
                [],
                signed_in_accounts,
            )
            wh_p = res_past.get("webhook_response") or {}
            self.assertIn("already in the past", wh_p.get("result", "").lower())
            self.assertEqual(len(scheds_p), 0)
            self.assertEqual(len(appends_p), 0)

        # 3. Voice template includes live global UTC + Asia/Manila date Liquid variables
        tmpl = vapi_routes._build_default_voice_script_template("KB")
        self.assertIn("LIVE GLOBAL DATE & TIME REFERENCE", tmpl)
        self.assertIn("INTERNATIONAL / MULTI-TIMEZONE CALLERS", tmpl)
        self.assertIn("UTC", tmpl)
        self.assertIn("Asia/Manila", tmpl)

    def test_09_international_caller_timezones_convert_conflicts_and_log_dual_times(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from core.config import MANILA_TZ

        ny_tz = ZoneInfo("America/New_York")
        ny_day = datetime.now(ny_tz) + timedelta(days=5)
        ny_date_str = ny_day.strftime("%Y-%m-%d")
        busy_start_ph = datetime(ny_day.year, ny_day.month, ny_day.day, 10, 0, tzinfo=ny_tz).astimezone(MANILA_TZ)
        busy_end_ph = datetime(ny_day.year, ny_day.month, ny_day.day, 11, 0, tzinfo=ny_tz).astimezone(MANILA_TZ)
        open_start_ph = datetime(ny_day.year, ny_day.month, ny_day.day, 14, 0, tzinfo=ny_tz).astimezone(MANILA_TZ)
        open_end_ph = datetime(ny_day.year, ny_day.month, ny_day.day, 15, 0, tzinfo=ny_tz).astimezone(MANILA_TZ)
        expected_host_str = (
            f"Host: {open_start_ph.strftime('%Y-%m-%d')} "
            f"{open_start_ph.strftime('%I:%M %p').lstrip('0')} - "
            f"{open_end_ph.strftime('%I:%M %p').lstrip('0')} (Asia/Manila)"
        )

        signed_in_accounts = [
            {
                "id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_gcal_live_001",
            }
        ]
        # Existing Manila event matching exact UTC instant of 10:00 AM - 11:00 AM America/New_York
        busy_events = [
            {
                "id": "ev_busy_manila_late",
                "account_id": "cal_gcal_glennard",
                "provider": "google_calendar",
                "subject": "Late Night Manila Call",
                "start_iso": busy_start_ph.isoformat(),
                "end_iso": busy_end_ph.isoformat(),
                "status": "confirmed",
                "availability": "busy",
            }
        ]

        # 1. US caller passing abbreviation "EST" for 10:00-11:00 -> resolves to America/New_York and detects conflict!
        res_conflict, scheds_c, appends_c = self._run_native_workflow(
            "check_calendar_availability",
            {
                "date": ny_date_str,
                "start_time": "10:00",
                "end_time": "11:00",
                "timezone": "EST",
                "meeting_platform": "google_meet",
            },
            busy_events,
            signed_in_accounts,
        )
        wh_c = res_conflict.get("webhook_response") or {}
        self.assertFalse(wh_c.get("available"))
        self.assertIn("NOT AVAILABLE", wh_c.get("result", ""))
        self.assertIn("America/New_York", wh_c.get("result", ""))
        self.assertEqual(len(scheds_c), 0)
        self.assertEqual(len(appends_c), 0)

        # 2. US caller books open slot 14:00-15:00 America/New_York
        res_intl, scheds_i, appends_i = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": ny_date_str,
                "start_time": "14:00",
                "end_time": "15:00",
                "timezone": "America/New_York",
                "meeting_platform": "google_meet",
                "caller_name": "Sarah Jenkins",
                "phone": "+1 212 555 0199",
                "email": "sarah.jenkins@example.com",
                "notes": "US SaaS Automation Demo",
            },
            busy_events,
            signed_in_accounts,
        )
        wh_i = res_intl.get("webhook_response") or {}
        self.assertTrue(wh_i.get("booked"))
        self.assertEqual(len(scheds_i), 1)
        self.assertEqual(scheds_i[0]["body"]["timezone"], "America/New_York")
        self.assertEqual(scheds_i[0]["body"]["date"], ny_date_str)
        self.assertEqual(scheds_i[0]["body"]["start_time"], "14:00")
        self.assertEqual(scheds_i[0]["body"]["end_time"], "15:00")

        # Appointment.xlsx logs BOTH caller's local time AND Glennard's Manila host equivalent!
        self.assertEqual(len(appends_i), 1)
        row_i = appends_i[0]["row"]
        self.assertEqual(row_i["E"], ny_date_str)
        self.assertIn("2:00 PM - 3:00 PM (America/New_York)", row_i["F"])
        self.assertIn(expected_host_str, row_i["F"])

    def test_10_portfolio_sys05_vapi_config_workflow_and_appointment_xlsx_viewers(self):
        import routers.spreadsheet_routes as sheet_routes

        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_super_secret_must_never_leak",
            "VAPI_PUBLIC_KEY": "pub_safe_browser_key_123",
            "VAPI_ASSISTANT_ID": "asst_sys05_test_999",
            "VAPI_TOOL_WEBHOOK_SECRET": "whsec_must_never_leak_999",
        }
        active_auto_wf = {
            "id": "auto_wf_sys05_live",
            "name": "VAPI Live Calendar Booking & Appointment.xlsx (GlennBot Automations)",
            "active": True,
            "workflow_json": self.workflow_json,
        }
        fake_appointment_wb = {
            "id": "wb_appt_01",
            "title": "Appointment.xlsx",
            "name": "Appointment.xlsx",
            "updated_at": "2026-12-22 10:00 AM",
            "sheets": [
                {
                    "name": "Sheet1",
                    "cells": {
                        "A1": "Timestamp",
                        "B1": "Full Name",
                        "C1": "Phone Number",
                        "D1": "Email Address",
                        "E1": "Meeting Date",
                        "F1": "Meeting Time",
                        "G1": "Platform",
                        "H1": "Meeting Link",
                        "I1": "Status",
                        "J1": "Notes / Purpose",
                        "A2": "2026-12-22 10:00 AM",
                        "B2": "Geo Ong",
                        "C2": "09175497760",
                        "D2": "geo@example.com",
                        "E2": "2026-12-24",
                        "F2": "10:00 AM - 11:00 AM (Asia/Manila)",
                        "G2": "Google Meet",
                        "H2": "https://meet.google.com/abc-defg-hij",
                        "I2": "Booked & Invite Sent",
                        "J2": "Booked live via VAPI voice call",
                    },
                }
            ],
        }

        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.dict(auto_routes.AUTOMATIONS_CANVAS_STATE, {"workflows": [active_auto_wf]}, clear=False),
            patch.object(auto_routes, "_load_automations_canvas_state", return_value=auto_routes.AUTOMATIONS_CANVAS_STATE),
            patch.dict(internal_routes.INTERNAL_API_STATE, {"n8n_workflows": []}, clear=False),
            patch.object(internal_routes, "_load_internal_api_state", return_value=internal_routes.INTERNAL_API_STATE),
            patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
            patch.dict(
                cal_sync_routes.CALENDAR_HUB_STATE,
                {
                    "accounts": [
                        {
                            "id": "cal_gcal_glennard_va",
                            "provider": "google_calendar",
                            "email_address": DEMO_HOST_EMAIL,
                            "composio_connection_id": "ca_live_gcal_01",
                        }
                    ]
                },
                clear=False,
            ),
            patch.object(sheet_routes, "_load_spreadsheets_store", return_value={"workbooks": [fake_appointment_wb]}),
        ):
            # 1. Public Portfolio VAPI Config (no Admin cookie required, NEVER leaks private keys!)
            r_cfg = self.client.get("/api/portfolio/vapi/config")
            self.assertEqual(r_cfg.status_code, 200)
            cfg_body = r_cfg.json()
            raw_cfg = json.dumps(cfg_body)
            self.assertEqual(cfg_body["system_code"], "SYS-05")
            self.assertTrue(cfg_body["configured"])
            self.assertEqual(cfg_body["public_key"], "pub_safe_browser_key_123")
            self.assertEqual(cfg_body["assistant_id"], "asst_sys05_test_999")
            self.assertTrue(cfg_body["booking_automation_active"])
            self.assertTrue(cfg_body["calendar_connected"])
            self.assertEqual(cfg_body["calendar_host_email"], DEMO_HOST_EMAIL)
            self.assertNotIn("priv_super_secret_must_never_leak", raw_cfg)
            self.assertNotIn("whsec_must_never_leak_999", raw_cfg)
            self.assertNotIn("private_key", raw_cfg.lower())

            # 2. Public SYS-05 Workflow JSON + Read-Only Canvas Viewer (Dark & Light auto-adaptation)
            r_wf = self.client.get("/api/v1/automations/public-workflow?slot=sys05")
            self.assertEqual(r_wf.status_code, 200)
            wf_data = r_wf.json()
            self.assertEqual(wf_data["slot"], "sys05")
            self.assertEqual(wf_data["canonical_slot"], "glennbot_vapi_calendar_booking")
            self.assertTrue(wf_data["read_only"])
            self.assertIn("gb_live_YOUR_GLENNBOT_API_KEY", json.dumps(wf_data["workflow_json"]))

            r_wf_html = self.client.get("/api/v1/automations/workflow-viewer?slot=sys05&theme=light")
            self.assertEqual(r_wf_html.status_code, 200)
            self.assertIn("SYS-05 • VAPI VOICE CALLS &amp; LIVE APPOINTMENT BOOKING", r_wf_html.text)
            self.assertIn('data-theme="light"', r_wf_html.text)
            self.assertIn("GLENNBOT_THEME_CHANGE", r_wf_html.text)

            # 3. Public SYS-05 Appointment.xlsx Read-Only Spreadsheet + Viewer (Dark & Light auto-adaptation)
            r_sh = self.client.get("/api/v1/automations/public-spreadsheet?slot=sys05")
            self.assertEqual(r_sh.status_code, 200)
            sh_data = r_sh.json()
            self.assertEqual(sh_data["slot"], "sys05")
            self.assertEqual(sh_data["title"], "Appointment.xlsx")
            self.assertTrue(sh_data["read_only"])
            self.assertEqual(sh_data["sheets"][0]["rows"][1]["cells"][1], "Geo Ong")

            r_sh_html = self.client.get("/api/v1/automations/spreadsheet-viewer?slot=sys05&theme=light")
            self.assertEqual(r_sh_html.status_code, 200)
            self.assertIn("Appointment.xlsx", r_sh_html.text)
            self.assertIn("SYS-05 · Appointment", r_sh_html.text)
            self.assertIn("GLENNBOT_THEME_CHANGE", r_sh_html.text)

            # 4. Whitelist check: non-whitelisted workbook slot never loads Accounts.xlsx
            self.assertEqual(auto_routes._normalize_public_spreadsheet_slot("Accounts.xlsx"), "sys02")

    def test_11_dual_track_live_audit_workflow_isolation_and_appointment_v2_privacy(self):
        import routers.spreadsheet_routes as sheet_routes
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        target_date = (datetime.now(MANILA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")

        # 1. Separate canonical slots so both workflows coexist in Automations Canvas without overwriting each other
        slot_demo = auto_routes._canonical_automation_slot({
            "id": "wf_demo",
            "name": self.workflow_json["name"],
            "workflow_json": self.workflow_json,
        })
        slot_live = auto_routes._canonical_automation_slot({
            "id": "wf_live",
            "name": self.live_audit_workflow_json["name"],
            "workflow_json": self.live_audit_workflow_json,
        })
        self.assertEqual(slot_demo, "glennbot_vapi_calendar_booking")
        self.assertEqual(slot_live, "glennbot_vapi_live_audit_booking")

        # 2. Exact .xlsx lookup NEVER fuzzy-matches Appointment v2.xlsx when querying Appointment.xlsx!
        only_v2 = [{"id": "wb_v2", "title": "Appointment v2.xlsx", "sheets": []}]
        self.assertIsNone(sheet_routes._find_workbook_by_query(only_v2, "Appointment.xlsx"))
        self.assertIsNotNone(sheet_routes._find_workbook_by_query(only_v2, "Appointment v2.xlsx"))
        only_v1 = [{"id": "wb_v1", "title": "Appointment.xlsx", "sheets": []}]
        self.assertIsNone(sheet_routes._find_workbook_by_query(only_v1, "Appointment v2.xlsx"))

        # 3. Public spreadsheet endpoint NEVER exposes Appointment v2.xlsx (even if Appointment.xlsx is missing or requested directly)
        with patch.object(sheet_routes, "_load_spreadsheets_store", return_value={"workbooks": only_v2}):
            r_v2_direct = self.client.get("/api/v1/automations/public-spreadsheet?slot=Appointment%20v2.xlsx")
            self.assertEqual(r_v2_direct.status_code, 404)
            r_live_slot = self.client.get("/api/v1/automations/public-spreadsheet?slot=live_audit")
            self.assertEqual(r_live_slot.status_code, 404)

        # 4. Live Client Audit workflow schedules on glennardtasico@gmail.com, appends to Appointment v2.xlsx,
        #    and IGNORES dummy events sitting on glennard.tasico.va@gmail.com at the exact same time!
        both_accounts = [
            {
                "id": "cal_demo_va_gcal",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_demo_va_01",
            },
            {
                "id": "cal_real_personal_gcal",
                "provider": "google_calendar",
                "email_address": LIVE_AUDIT_HOST_EMAIL,
                "composio_connection_id": "ca_real_personal_01",
            },
        ]
        dummy_only_busy = [
            {
                "id": "ev_dummy_busy_same_time",
                "account_id": "cal_demo_va_gcal",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "subject": "Dummy Demo Call",
                "start_iso": f"{target_date}T10:00:00+08:00",
                "end_iso": f"{target_date}T10:15:00+08:00",
                "status": "confirmed",
                "availability": "busy",
            }
        ]
        res_live, scheds_live, appends_live = self._run_native_workflow(
            "book_calendar_meeting",
            {
                "date": target_date,
                "start_time": "10:00",
                "end_time": "10:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Real VIP Client",
                "phone": "+639178889999",
                "email": "vip.client@realcompany.com",
                "notes": "15-Min Free AI Workflow Audit",
            },
            dummy_only_busy,
            both_accounts,
            workflow_json=self.live_audit_workflow_json,
            event_type="vapi.live_audit_tool_call",
        )
        wh_live = res_live.get("webhook_response") or {}
        self.assertTrue(wh_live.get("booked"))
        self.assertEqual(len(scheds_live), 1)
        self.assertEqual(scheds_live[0]["body"]["account_id"], "cal_real_personal_gcal")
        self.assertEqual(scheds_live[0]["body"]["sender_email"], LIVE_AUDIT_HOST_EMAIL)
        self.assertEqual(len(appends_live), 1)
        self.assertEqual(appends_live[0]["workbook_id"], "Appointment v2.xlsx")
        self.assertEqual(appends_live[0]["row"]["B"], "Real VIP Client")
        self.assertEqual(appends_live[0]["row"]["D"], "vip.client@realcompany.com")

        # 5. Simultaneous active workflows: /api/webhooks/vapi/live-audit-tool-calls ONLY fires Live Audit,
        #    while /api/webhooks/vapi/tool-calls ONLY fires SYS-05 Demo (zero cross-triggering!)
        fake_env = {
            "VAPI_PRIVATE_KEY": "priv_dual_key",
            "VAPI_TOOL_WEBHOOK_SECRET": "dual_secret_999",
        }
        demo_entry = {
            "id": "wf_demo_active",
            "name": self.workflow_json["name"],
            "active": True,
            "events": {"vapi.tool_call": True, "vapi.live_audit_tool_call": False},
            "workflow_json": self.workflow_json,
        }
        live_entry = {
            "id": "wf_live_active",
            "name": self.live_audit_workflow_json["name"],
            "active": True,
            "events": {"vapi.live_audit_tool_call": True, "vapi.tool_call": False},
            "workflow_json": self.live_audit_workflow_json,
        }
        payload_check = {
            "message": {
                "type": "tool-calls",
                "call": {"id": "call_dual_test"},
                "toolCallList": [
                    {
                        "id": "tc_dual_1",
                        "type": "function",
                        "function": {
                            "name": "check_calendar_availability",
                            "arguments": {
                                "date": target_date,
                                "start_time": "10:00",
                                "end_time": "10:15",
                                "meeting_platform": "google_meet",
                            },
                        },
                    }
                ],
            }
        }
        with (
            patch.dict(os.environ, fake_env, clear=False),
            patch.dict(auto_routes.AUTOMATIONS_CANVAS_STATE, {"workflows": [demo_entry, live_entry], "executions": []}, clear=False),
            patch.object(auto_routes, "_load_automations_canvas_state", return_value=auto_routes.AUTOMATIONS_CANVAS_STATE),
            patch.object(auto_routes, "_save_automations_canvas_state", return_value=True),
            patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
            patch.object(cal_sync_routes, "_sync_external_composio_calendar_events", return_value=None),
            patch.dict(
                cal_sync_routes.CALENDAR_HUB_STATE,
                {"accounts": both_accounts, "events": dummy_only_busy, "last_live_sync_ts": 9999999999.0},
                clear=False,
            ),
        ):
            # Demo webhook sees the dummy conflict on glennard.tasico.va@gmail.com -> NOT AVAILABLE
            r_demo = self.client.post(
                "/api/webhooks/vapi/tool-calls",
                headers={"x-vapi-secret": "dual_secret_999"},
                json=payload_check,
            )
            self.assertEqual(r_demo.status_code, 200)
            self.assertIn("NOT AVAILABLE", r_demo.json()["results"][0]["result"])

            # Live Audit webhook checks glennardtasico@gmail.com (which is free!) -> AVAILABLE
            r_live = self.client.post(
                "/api/webhooks/vapi/live-audit-tool-calls",
                headers={"x-vapi-secret": "dual_secret_999"},
                json=payload_check,
            )
            self.assertEqual(r_live.status_code, 200)
            self.assertIn("AVAILABLE:", r_live.json()["results"][0]["result"])

    def test_12_dual_account_live_audit_credentials_interview_prompt_and_columns_a_to_n(self):
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        target_date = (datetime.now(MANILA_TZ) + timedelta(days=4)).strftime("%Y-%m-%d")
        fake_dual_env = {
            "VAPI_PRIVATE_KEY": "priv_sys05_secret_never_leak",
            "VAPI_PUBLIC_KEY": "pub_sys05_key_111",
            "VAPI_ASSISTANT_ID": "asst_sys05_111",
            "VAPI_LIVE_AUDIT_PRIVATE_KEY": "priv_live_audit_secret_never_leak",
            "VAPI_LIVE_AUDIT_PUBLIC_KEY": "pub_live_audit_key_222",
            "VAPI_LIVE_AUDIT_ASSISTANT_ID": "asst_live_audit_222",
            "VAPI_TOOL_WEBHOOK_SECRET": "",
            "VAPI_LIVE_AUDIT_TOOL_WEBHOOK_SECRET": "",
            "PUBLIC_APP_URL": "https://glennbot.2.29.196.54.sslip.io",
        }

        existing_live_asst = {
            "id": "asst_live_audit_222",
            "name": "GlennBot Live Audit Receptionist",
            "firstMessage": "Old greeting",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "system", "content": "Old prompt"}],
                "tools": [],
            },
        }

        with (
            patch.dict(os.environ, fake_dual_env, clear=False),
            patch.object(vapi_routes.HTTP_SESSION, "get", return_value=_mock_http_response(200, existing_live_asst)) as mock_get,
            patch.object(vapi_routes.HTTP_SESSION, "patch") as mock_patch,
        ):
            def _echo_patch(url, headers=None, json=None, timeout=15):
                merged = dict(existing_live_asst)
                merged.update(json or {})
                return _mock_http_response(200, merged)

            mock_patch.side_effect = _echo_patch

            # 1. Admin /api/vapi/config?track=live_audit uses dedicated Live Audit credentials & never leaks private keys
            r_cfg = self.client.get("/api/vapi/config?track=live_audit&refresh=true", headers=self.hdr_admin)
            self.assertEqual(r_cfg.status_code, 200)
            cfg_body = r_cfg.json()
            self.assertEqual(cfg_body["track"], "live_audit")
            self.assertEqual(cfg_body["public_key"], "pub_live_audit_key_222")
            self.assertEqual(cfg_body["assistant_id"], "asst_live_audit_222")
            self.assertTrue(cfg_body["configured"]["dedicated_credentials"])
            self.assertEqual(cfg_body["tool_webhook_url"], "https://glennbot.2.29.196.54.sslip.io/api/webhooks/vapi/live-audit-tool-calls")
            self.assertNotIn("priv_live_audit_secret_never_leak", r_cfg.text)
            self.assertNotIn("priv_sys05_secret_never_leak", r_cfg.text)

            # 2. Public /api/v1/portfolio/vapi/config returns distinct public_key + assistant_id per track
            r_pub = self.client.get("/api/v1/portfolio/vapi/config")
            self.assertEqual(r_pub.status_code, 200)
            pub_body = r_pub.json()
            self.assertEqual(pub_body["public_key"], "pub_sys05_key_111")
            self.assertEqual(pub_body["assistant_id"], "asst_sys05_111")
            self.assertEqual(pub_body["live_audit"]["public_key"], "pub_live_audit_key_222")
            self.assertEqual(pub_body["live_audit"]["assistant_id"], "asst_live_audit_222")
            self.assertTrue(pub_body["live_audit"]["dedicated_credentials_configured"])
            self.assertTrue(pub_body["live_audit"]["interview_enabled"])
            self.assertNotIn("priv_live_audit_secret_never_leak", r_pub.text)

            # 3. Initial Discovery Interview prompt template returned for track=live_audit
            r_sp = self.client.get("/api/vapi/script-prompt?track=live_audit", headers=self.hdr_admin)
            self.assertEqual(r_sp.status_code, 200)
            sp_body = r_sp.json()
            self.assertEqual(sp_body["track"], "live_audit")
            self.assertIn("Initial Discovery Interview", sp_body["template_prompt"])
            self.assertIn("company_business", sp_body["template_prompt"])
            self.assertIn("current_bottleneck", sp_body["template_prompt"])
            self.assertIn("current_tools_apps", sp_body["template_prompt"])
            self.assertIn("automation_goal", sp_body["template_prompt"])
            self.assertTrue(len(sp_body["recommended_first_message"]) > 20)

            # 4. PATCH /api/vapi/assistant?track=live_audit uses dedicated Live Audit private key, webhook URL, and interview tool schema
            r_patch = self.client.request(
                "PATCH",
                "/api/vapi/assistant?track=live_audit",
                headers=self.hdr_admin,
                json={
                    "track": "live_audit",
                    "first_message": sp_body["recommended_first_message"],
                    "system_prompt": sp_body["template_prompt"],
                    "enable_lead_structured_data": True,
                    "enable_calendar_booking_tools": True,
                },
            )
            self.assertEqual(r_patch.status_code, 200)
            patch_url = mock_patch.call_args.args[0]
            patch_headers = mock_patch.call_args.kwargs.get("headers") or {}
            patch_json = mock_patch.call_args.kwargs.get("json") or {}
            self.assertTrue(patch_url.endswith("/assistant/asst_live_audit_222"))
            self.assertEqual(patch_headers.get("Authorization"), "Bearer priv_live_audit_secret_never_leak")

            derived_live_secret = vapi_routes._get_vapi_tool_webhook_secret(track="live_audit")
            derived_sys05_secret = vapi_routes._get_vapi_tool_webhook_secret(track="sys05")
            self.assertNotEqual(derived_live_secret, derived_sys05_secret)

            tools_sent = (patch_json.get("model") or {}).get("tools") or []
            book_tool = next(t for t in tools_sent if t["function"]["name"] == "book_calendar_meeting")
            self.assertEqual(book_tool["server"]["url"], "https://glennbot.2.29.196.54.sslip.io/api/webhooks/vapi/live-audit-tool-calls")
            self.assertEqual(book_tool["server"]["secret"], derived_live_secret)
            book_props = book_tool["function"]["parameters"]["properties"]
            for field in ("company_business", "current_bottleneck", "current_tools_apps", "automation_goal", "notes"):
                self.assertIn(field, book_props)

            sdp_props = (((patch_json.get("analysisPlan") or {}).get("structuredDataPlan") or {}).get("schema") or {}).get("properties") or {}
            for field in ("company_business", "current_bottleneck", "current_tools_apps", "automation_goal", "interview_summary"):
                self.assertIn(field, sdp_props)

            # 5. Live Audit webhook authenticates using derived_live_secret (and rejects invalid secret)
            bad_wh = self.client.post(
                "/api/webhooks/vapi/live-audit-tool-calls",
                headers={"x-vapi-secret": "invalid_secret"},
                json={"message": {"type": "tool-calls", "toolCallList": []}},
            )
            self.assertEqual(bad_wh.status_code, 401)

            good_wh = self.client.post(
                "/api/webhooks/vapi/live-audit-tool-calls",
                headers={"x-vapi-secret": derived_live_secret},
                json={"message": {"type": "tool-calls", "toolCallList": []}},
            )
            self.assertEqual(good_wh.status_code, 200)

        # 6. Native Live Client Audit JSON maps Initial Discovery Interview fields into Columns A-N + Calendar Invite Description
        live_accounts = [
            {
                "id": "cal_real_personal_gcal",
                "provider": "google_calendar",
                "email_address": LIVE_AUDIT_HOST_EMAIL,
                "composio_connection_id": "ca_real_personal_01",
            }
        ]
        interview_args = {
            "date": target_date,
            "start_time": "15:00",
            "end_time": "15:15",
            "timezone": "Asia/Manila",
            "meeting_platform": "google_meet",
            "caller_name": "Elena Navarro",
            "phone": "+639175551122",
            "email": "elena@brightdental.ph",
            "company_business": "Bright Dental Clinic",
            "current_bottleneck": "Manual Facebook & SMS patient appointment reminders",
            "current_tools_apps": "Facebook Page, Google Sheets, Gmail, Google Calendar",
            "automation_goal": "Auto-reply to patient inquiries and sync bookings into Google Calendar",
            "notes": "Wants to launch before next month; 2 clinic branches.",
        }
        res_booked, scheds_b, appends_b = self._run_native_workflow(
            "book_calendar_meeting",
            interview_args,
            [],
            live_accounts,
            workflow_json=self.live_audit_workflow_json,
            event_type="vapi.live_audit_tool_call",
        )
        self.assertTrue((res_booked.get("webhook_response") or {}).get("booked"))
        self.assertEqual(len(scheds_b), 1)
        self.assertIn("Bright Dental Clinic", scheds_b[0]["body"]["subject"])
        self.assertIn("PRE-MEETING INITIAL INTERVIEW BRIEF", scheds_b[0]["body"]["description"])
        self.assertIn("Manual Facebook & SMS patient appointment reminders", scheds_b[0]["body"]["description"])

        self.assertEqual(len(appends_b), 1)
        row_b = appends_b[0]["row"]
        self.assertEqual(appends_b[0]["workbook_id"], "Appointment v2.xlsx")
        self.assertEqual(row_b["B"], "Elena Navarro")
        self.assertEqual(row_b["C"], "+639175551122")
        self.assertEqual(row_b["D"], "elena@brightdental.ph")
        self.assertEqual(row_b["I"], "Booked & Invite Sent")
        self.assertEqual(row_b["J"], "Bright Dental Clinic")
        self.assertEqual(row_b["K"], "Manual Facebook & SMS patient appointment reminders")
        self.assertEqual(row_b["L"], "Facebook Page, Google Sheets, Gmail, Google Calendar")
        self.assertEqual(row_b["M"], "Auto-reply to patient inquiries and sync bookings into Google Calendar")
        self.assertEqual(row_b["N"], "Wants to launch before next month; 2 clinic branches.")

        # Pending path (glennardtasico@gmail.com signed out) also preserves Columns A-N
        res_pend, scheds_p, appends_p = self._run_native_workflow(
            "book_calendar_meeting",
            interview_args,
            [],
            [],
            workflow_json=self.live_audit_workflow_json,
            event_type="vapi.live_audit_tool_call",
        )
        self.assertTrue((res_pend.get("webhook_response") or {}).get("pending"))
        self.assertEqual(len(scheds_p), 0)
        self.assertEqual(len(appends_p), 1)
        row_p = appends_p[0]["row"]
        self.assertEqual(row_p["I"], "Pending (Send Invite Later)")
        self.assertEqual(row_p["J"], "Bright Dental Clinic")
        self.assertEqual(row_p["K"], "Manual Facebook & SMS patient appointment reminders")
        self.assertEqual(row_p["L"], "Facebook Page, Google Sheets, Gmail, Google Calendar")
        self.assertEqual(row_p["M"], "Auto-reply to patient inquiries and sync bookings into Google Calendar")
        self.assertEqual(row_p["N"], "Wants to launch before next month; 2 clinic branches.")

    def test_13_tool_lifecycle_messages_and_fast_append_without_blocking_gdrive(self):
        import routers.spreadsheet_routes as sheet_routes

        # 1. Both SYS-05 and Live Audit VAPI tools configure lifecycle messages so callers never hit dead air
        for track in ("sys05", "live_audit"):
            tools = vapi_routes._build_vapi_calendar_booking_tools(
                "https://glennbot.2.29.196.54.sslip.io/api/webhooks/vapi/live-audit-tool-calls",
                webhook_secret="sec_test_123",
                track=track,
            )
            self.assertEqual(len(tools), 2)
            for t in tools:
                self.assertIs(t.get("async"), False)
                msgs = t.get("messages") or []
                msg_types = [m.get("type") for m in msgs if isinstance(m, dict)]
                self.assertIn("request-start", msg_types)
                self.assertIn("request-response-delayed", msg_types)
                self.assertIn("request-failed", msg_types)
                delayed = next(m for m in msgs if m.get("type") == "request-response-delayed")
                self.assertGreaterEqual(int(delayed.get("timingMilliseconds") or 0), 2000)

        # 2. Both voice templates explicitly require immediate post-tool spoken confirmation
        live_tmpl = vapi_routes._build_live_audit_interview_template("KB")
        demo_tmpl = vapi_routes._build_default_voice_script_template("KB")
        self.assertIn("IMMEDIATE POST-TOOL CONFIRMATION", live_tmpl)
        self.assertIn("IMMEDIATE POST-TOOL CONFIRMATION", demo_tmpl)

        # 3. _append_spreadsheet_row_sync skips synchronous Google Drive download when workbook is already in local store
        fake_wb = {
            "workbook_id": "wb_v2_fast",
            "title": "Appointment v2.xlsx",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 25,
                    "col_count": 14,
                    "cells": {"A1": "Timestamp", "B1": "Full Name"},
                }
            ],
        }
        with (
            patch.dict(sheet_routes.SPREADSHEETS_STORE, {"loaded": True, "workbooks": [fake_wb]}, clear=False),
            patch.object(sheet_routes, "_sync_spreadsheets_with_gdrive_and_vault") as mock_gd_sync,
            patch.object(sheet_routes, "_save_spreadsheets_store", return_value=True),
            patch.object(sheet_routes, "_schedule_debounced_workbook_cloud_sync", return_value=None),
        ):
            res = sheet_routes._append_spreadsheet_row_sync({
                "workbook_id": "Appointment v2.xlsx",
                "sheet_name": "Sheet1",
                "row": {"A": "2026-12-24 10:00 AM", "B": "Fast Caller"},
            })
            self.assertEqual(res.get("status"), "success")
            self.assertEqual(res.get("appended_row_number"), 2)
            mock_gd_sync.assert_not_called()

    def test_14_live_executions_concurrent_tracking_and_public_sanitization(self):
        # 1. Successful native execution records per-node trace, edges_taken, and display_time
        ok_wf = {
            "name": "VAPI Live Calendar Booking & Appointment.xlsx (SYS-05 Demo)",
            "active": True,
            "nodes": [
                {"id": "n1", "name": "Webhook Trigger", "type": "n8n-nodes-base.webhook", "position": [100, 200], "parameters": {"path": "vapi-calendar-appointment-booking"}},
                {"id": "n2", "name": "Prepare Data", "type": "n8n-nodes-base.code", "position": [360, 200], "parameters": {"jsCode": "return [{ json: { ok: true, greeting: 'hi' } }];"}},
                {"id": "n3", "name": "Set Output", "type": "n8n-nodes-base.set", "position": [620, 200], "parameters": {"values": {"string": [{"name": "status", "value": "done"}]}}},
            ],
            "connections": {
                "Webhook Trigger": {"main": [[{"node": "Prepare Data", "type": "main", "index": 0}]]},
                "Prepare Data": {"main": [[{"node": "Set Output", "type": "main", "index": 0}]]},
            },
        }
        err_wf = {
            "name": "VAPI Live Calendar Booking & Appointment.xlsx (SYS-05 Demo)",
            "active": True,
            "nodes": [
                {"id": "e1", "name": "Webhook Trigger", "type": "n8n-nodes-base.webhook", "position": [100, 200], "parameters": {"path": "vapi-calendar-appointment-booking"}},
                {"id": "e2", "name": "Broken Node", "type": "n8n-nodes-base.httpRequest", "position": [360, 200], "parameters": {"method": "POST", "url": "http://127.0.0.1:1/unreachable-test-endpoint"}},
            ],
            "connections": {
                "Webhook Trigger": {"main": [[{"node": "Broken Node", "type": "main", "index": 0}]]},
            },
        }
        isolated_state = {"loaded": True, "workflows": [], "execution_history": []}
        with (
            patch.object(auto_routes, "_load_automations_canvas_state", return_value=isolated_state),
            patch.object(auto_routes, "_save_automations_canvas_state", return_value=True),
            patch.dict(auto_routes.AUTOMATIONS_CANVAS_STATE, isolated_state, clear=True),
            patch.dict(auto_routes._LIVE_ACTIVE_EXECUTIONS, {}, clear=True),
        ):
            ok_run = auto_routes._execute_n8n_workflow_json_natively(ok_wf, "vapi_tool_call", {"hello": "world"}, is_test_run=True)
            self.assertEqual(ok_run["status"], "success")
            self.assertEqual(ok_run["canonical_slot"], "glennbot_vapi_calendar_booking")
            self.assertTrue(bool(ok_run.get("display_time")))
            self.assertEqual([s["node_name"] for s in ok_run["trace"]], ["Webhook Trigger", "Prepare Data", "Set Output"])
            self.assertTrue(all(s["status"] == "success" for s in ok_run["trace"]))
            self.assertEqual(len(ok_run["edges_taken"]), 2)
            self.assertEqual(ok_run["edges_taken"][0]["from"], "Webhook Trigger")
            self.assertEqual(ok_run["edges_taken"][0]["to"], "Prepare Data")
            self.assertEqual(ok_run["edges_taken"][0]["items_count"], 1)

            err_run = auto_routes._execute_n8n_workflow_json_natively(err_wf, "vapi_tool_call", {"hello": "err"}, is_test_run=True)
            self.assertEqual(err_run["status"], "error")
            broken_step = next(s for s in err_run["trace"] if s["node_name"] == "Broken Node")
            self.assertEqual(broken_step["status"], "error")

            # 2. Inject 2 concurrent live running executions (one SYS-05 public, one private Live Audit) with sensitive details
            auto_routes._LIVE_ACTIVE_EXECUTIONS["exec_live_sys05_1"] = {
                "execution_id": "exec_live_sys05_1",
                "workflow_name": "VAPI Live Calendar Booking & Appointment.xlsx (SYS-05 Demo)",
                "canonical_slot": "glennbot_vapi_calendar_booking",
                "event_type": "vapi_tool_call",
                "status": "running",
                "started_at_ts": 9999999999.0,
                "steps_count": 1,
                "trace": [
                    {
                        "node_name": "Webhook Trigger",
                        "status": "running",
                        "duration_ms": 12,
                        "items_count": 1,
                        "detail": "Caller client@example.com phone +63 917 555 1234 key gb_live_SECRETKEY123 Bearer tok_secret_999",
                        "output_preview": '{"secret": "must_not_leak"}',
                    }
                ],
                "edges_taken": [],
            }
            auto_routes._LIVE_ACTIVE_EXECUTIONS["exec_live_private_audit"] = {
                "execution_id": "exec_live_private_audit",
                "workflow_name": "VAPI Live 15-Min Client Audit & Appointment v2.xlsx (GlennBot Automations)",
                "canonical_slot": "glennbot_vapi_live_audit_booking",
                "event_type": "vapi_live_audit_tool_call",
                "status": "running",
                "started_at_ts": 9999999998.0,
                "steps_count": 1,
                "trace": [{"node_name": "Webhook Trigger", "status": "running", "duration_ms": 5, "items_count": 1, "detail": "Private audit"}],
                "edges_taken": [],
            }

            r_pub = self.client.get("/api/v1/automations/public-executions?slot=sys05&limit=20")
            self.assertEqual(r_pub.status_code, 200)
            pub_data = r_pub.json()
            self.assertEqual(pub_data["status"], "success")
            self.assertTrue(pub_data["read_only"])
            self.assertEqual(pub_data["running_count"], 1)
            exec_ids = [e["execution_id"] for e in pub_data["executions"]]
            # Live running execution appears FIRST, followed by persisted SYS-05 runs, and NEVER includes private audit!
            self.assertEqual(exec_ids[0], "exec_live_sys05_1")
            self.assertIn(ok_run["execution_id"], exec_ids)
            self.assertIn(err_run["execution_id"], exec_ids)
            self.assertNotIn("exec_live_private_audit", exec_ids)

            # Verify strict sanitization on public feed
            raw_pub = json.dumps(pub_data)
            self.assertNotIn("gb_live_SECRETKEY123", raw_pub)
            self.assertNotIn("tok_secret_999", raw_pub)
            self.assertNotIn("client@example.com", raw_pub)
            self.assertNotIn("917 555 1234", raw_pub)
            self.assertNotIn("must_not_leak", raw_pub)
            self.assertNotIn("output_preview", raw_pub)

            # 3. Verify Portfolio Read-Only Workflow Viewer renders Executions UI in Dark & Light modes
            for theme_mode in ("dark", "light"):
                r_view = self.client.get(f"/api/v1/automations/workflow-viewer?slot=sys05&theme={theme_mode}")
                self.assertEqual(r_view.status_code, 200)
                self.assertIn("modeBtnExecutions", r_view.text)
                self.assertIn("Auto refresh", r_view.text)
                self.assertIn("/api/v1/automations/public-executions", r_view.text)
                self.assertIn("n8n-exec-status-badge", r_view.text)

    def test_15_composio_calendar_pagination_and_non_destructive_pruning(self):
        """
        Verifies the fix for disappearing Google Calendar & Zoom connected accounts:
        1. _discover_composio_calendar_accounts() paginates ALL next_cursor pages (never truncating at Page 1).
        2. Local accounts missing from a list response are NEVER deleted unless direct GET /connected_accounts/{id}
           confirms 404 or EXPIRED/REVOKED/DISCONNECTED (transient 500 or ACTIVE direct check preserves them!).
        3. /api/v1/portfolio/vapi/config auto-discovers active host calendars when local cache is empty.
        """
        from routers import calendar_sync_routes as cal_mod

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.content = json.dumps(payload).encode("utf-8") if payload is not None else b""

            def json(self):
                return self._payload

        orig_accounts = copy.deepcopy(cal_mod.CALENDAR_HUB_STATE.get("accounts") or [])
        orig_loaded = cal_mod.CALENDAR_HUB_STATE.get("loaded_from_cloud")
        orig_ts = cal_mod._PORTFOLIO_SYS05_CAL_DISCOVER_TS
        try:
            # Pre-seed 3 local accounts:
            # - ca_live_gcal (will appear on Page 2 of Composio!)
            # - ca_transient_zoom (missing from list, but direct GET returns 500 -> MUST NOT be deleted!)
            # - ca_genuinely_revoked (missing from list, direct GET returns 404 -> MUST be pruned!)
            seeded = [
                {
                    "id": "cal_google_calendar_ca_live_gcal",
                    "provider": "google_calendar",
                    "toolkit_slug": "googlecalendar",
                    "email_address": LIVE_AUDIT_HOST_EMAIL,
                    "display_name": "Glenn Personal",
                    "composio_connection_id": "ca_live_gcal",
                    "composio_entity_id": "glennbot_cal_admin",
                    "status": "ACTIVE",
                    "created_at": "2026-12-20T00:00:00+08:00",
                },
                {
                    "id": "cal_zoom_ca_transient_zoom",
                    "provider": "zoom",
                    "toolkit_slug": "zoom",
                    "email_address": LIVE_AUDIT_HOST_EMAIL,
                    "display_name": "Glenn Zoom",
                    "composio_connection_id": "ca_transient_zoom",
                    "composio_entity_id": "glennbot_cal_admin",
                    "status": "ACTIVE",
                    "created_at": "2026-12-20T00:00:00+08:00",
                },
                {
                    "id": "cal_google_calendar_ca_genuinely_revoked",
                    "provider": "google_calendar",
                    "toolkit_slug": "googlecalendar",
                    "email_address": "old-revoked@example.com",
                    "display_name": "Old Revoked",
                    "composio_connection_id": "ca_genuinely_revoked",
                    "composio_entity_id": "glennbot_cal_admin",
                    "status": "ACTIVE",
                    "created_at": "2026-12-10T00:00:00+08:00",
                },
            ]
            cal_mod.CALENDAR_HUB_STATE["accounts"] = copy.deepcopy(seeded)
            cal_mod.CALENDAR_HUB_STATE["loaded_from_cloud"] = True

            def _fake_get(url, headers=None, params=None, timeout=15):
                params = params or {}
                if url.endswith("/connected_accounts"):
                    if not params.get("cursor"):
                        # Page 1 has unrelated Gmail item + next_cursor to Page 2
                        return _FakeResp(200, {
                            "items": [
                                {"id": "ca_gmail_page1", "status": "ACTIVE", "toolkit": {"slug": "gmail"}, "user_id": "glennbot_email_1"}
                            ],
                            "next_cursor": "cursor_page_2",
                        })
                    elif params.get("cursor") == "cursor_page_2":
                        # Page 2 has the active Google Calendar accounts for BOTH tracks!
                        return _FakeResp(200, {
                            "items": [
                                {
                                    "id": "ca_live_gcal",
                                    "status": "ACTIVE",
                                    "toolkit": {"slug": "googlecalendar"},
                                    "user_id": "glennbot_cal_admin",
                                    "created_at": "2026-12-20T00:00:00Z",
                                },
                                {
                                    "id": "ca_sys05_gcal_page2",
                                    "status": "ACTIVE",
                                    "toolkit": {"slug": "googlecalendar"},
                                    "user_id": "glennbot_cal_admin",
                                    "created_at": "2026-12-21T00:00:00Z",
                                },
                            ],
                            "next_cursor": None,
                        })
                if url.endswith("/connected_accounts/ca_transient_zoom"):
                    return _FakeResp(500, {"error": "temporary upstream timeout"})
                if url.endswith("/connected_accounts/ca_genuinely_revoked"):
                    return _FakeResp(404, {"error": "not found"})
                return _FakeResp(404, {})

            def _fake_resolve_email(tk_slug, conn_id, entity_id, item):
                if conn_id == "ca_sys05_gcal_page2":
                    return (DEMO_HOST_EMAIL, "Glenn VA")
                return (LIVE_AUDIT_HOST_EMAIL, "Glenn Personal")

            with patch.object(cal_mod.HTTP_SESSION, "get", side_effect=_fake_get), \
                 patch.object(cal_mod, "_resolve_real_email_for_calendar_toolkit", side_effect=_fake_resolve_email), \
                 patch.object(cal_mod, "_upsert_calendar_account_in_db", side_effect=lambda acc, sync_cloud=True: cal_mod.CALENDAR_HUB_STATE["accounts"].append(acc) if not any(a["id"] == acc["id"] for a in cal_mod.CALENDAR_HUB_STATE["accounts"]) else None):
                accounts_after = cal_mod._discover_composio_calendar_accounts()

            ids_after = {a["id"] for a in accounts_after}
            # Page 2 live audit & SYS-05 accounts discovered + transient 500 Zoom preserved + genuine 404 pruned!
            self.assertIn("cal_google_calendar_ca_live_gcal", ids_after)
            self.assertIn("cal_google_calendar_ca_sys05_gcal_page2", ids_after)
            self.assertIn("cal_zoom_ca_transient_zoom", ids_after)
            self.assertNotIn("cal_google_calendar_ca_genuinely_revoked", ids_after)

            # Verify /api/v1/portfolio/vapi/config reflects BOTH calendar_connected=True!
            cal_mod._PORTFOLIO_SYS05_CAL_DISCOVER_TS = 0.0
            status_payload = vapi_routes._build_portfolio_vapi_showcase_status()
            self.assertTrue(status_payload["calendar_connected"])
            self.assertIn("google_calendar", status_payload["calendar_providers"])
            self.assertTrue(status_payload["live_audit"]["calendar_connected"])
            self.assertIn("google_calendar", status_payload["live_audit"]["calendar_providers"])
            self.assertIn("zoom", status_payload["live_audit"]["calendar_providers"])
        finally:
            cal_mod.CALENDAR_HUB_STATE["accounts"] = orig_accounts
            cal_mod.CALENDAR_HUB_STATE["loaded_from_cloud"] = orig_loaded
            cal_mod._PORTFOLIO_SYS05_CAL_DISCOVER_TS = orig_ts

    def test_16_email_correction_cancels_previous_booking_and_resends_both_workflows(self):
        """
        Verifies end-to-end post-booking email correction on BOTH VAPI workflows:
        1. Live Client Audit (Appointment v2.xlsx / glennardtasico@gmail.com) with explicit previous_email/previous_event_id:
           cancels wrong-email event FIRST -> schedules fresh invite to corrected email -> updates existing row in-place via match_column='D'.
        2. Live Client Audit automatic detection WITHOUT previous_event_id/previous_email (via Call ID / phone on same slot):
           still detects, cancels wrong-email booking, resends invite to corrected email, and updates row in-place.
        3. SYS-05 Demo (Appointment.xlsx / glennard.tasico.va@gmail.com):
           check_calendar_availability recognizes caller's own same-call booking (does NOT block as NOT AVAILABLE),
           and book_calendar_meeting cancels prior event, schedules corrected invite, and updates Appointment.xlsx in-place.
        4. Safety invariant: a DIFFERENT client's overlapping booking is NEVER cancelled and strictly returns NOT AVAILABLE.
        """
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        target_date = (datetime.now(MANILA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")

        def _run_wf(wf_json, event_type, tool_name, arguments, cal_events, cal_accounts, call_id="call_corr_001"):
            captured_cancels = []
            captured_schedules = []
            captured_appends = []
            call_order = []

            def _fake_delete(event_id, body_dict=None, owner_scope=""):
                captured_cancels.append({"event_id": event_id, "body": dict(body_dict or {}), "owner_scope": owner_scope})
                call_order.append(f"cancel:{event_id}")
                return {
                    "status": "success",
                    "deleted_event_id": event_id,
                    "message": f"Cancelled {event_id}",
                }

            def _fake_schedule(body_dict, owner_scope=""):
                captured_schedules.append({"body": dict(body_dict), "owner_scope": owner_scope})
                att0 = (body_dict.get("attendees") or [""])[0]
                call_order.append(f"schedule:{att0}")
                plat = body_dict.get("meeting_platform") or "google_meet"
                join_url = "https://zoom.us/j/55544433322" if plat == "zoom" else "https://meet.google.com/new-corr-inv"
                return {
                    "status": "success",
                    "event": {
                        "id": "ev_corrected_new_001",
                        "meeting_url": join_url,
                        "html_link": join_url,
                        "meeting_platform": plat,
                    },
                    "message": "Scheduled live!",
                }

            def _fake_append(body_dict):
                captured_appends.append(dict(body_dict))
                call_order.append(f"append:{(body_dict.get('row') or {}).get('D', '')}")
                return {"status": "success", "appended_row_number": 2, "updated_existing_row": bool(body_dict.get("match_column"))}

            event_data = {
                "tool_name": tool_name,
                "tool_call_id": f"tc_{tool_name}_corr",
                "call_id": call_id,
                "arguments": arguments,
                **arguments,
            }
            with (
                patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
                patch.object(cal_sync_routes, "_sync_external_composio_calendar_events", return_value=None),
                patch.dict(
                    cal_sync_routes.CALENDAR_HUB_STATE,
                    {
                        "accounts": list(cal_accounts),
                        "events": list(cal_events),
                        "last_live_sync_ts": 9999999999.0,
                    },
                    clear=False,
                ),
                patch.object(auto_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append),
                patch("routers.calendar_booking_routes._schedule_composio_calendar_event_sync", side_effect=_fake_schedule),
                patch("routers.calendar_booking_routes._delete_composio_calendar_event_sync", side_effect=_fake_delete),
            ):
                res = auto_routes._execute_n8n_workflow_json_natively(
                    wf_json,
                    event_type,
                    event_data,
                    is_test_run=False,
                )
            return res, captured_cancels, captured_schedules, captured_appends, call_order

        # ------------------------------------------------------------------
        # Scenario A: Live Client Audit explicit email correction
        # ------------------------------------------------------------------
        live_accounts = [
            {
                "id": "cal_gcal_live_audit",
                "provider": "google_calendar",
                "email_address": LIVE_AUDIT_HOST_EMAIL,
                "composio_connection_id": "ca_live_gcal_001",
            }
        ]
        prior_live_event = {
            "id": "ev_wrong_live_001",
            "account_id": "cal_gcal_live_audit",
            "provider": "google_calendar",
            "email_address": LIVE_AUDIT_HOST_EMAIL,
            "subject": "15-Min Automation Audit — Juan Dela Cruz (Acme Logistics)",
            "description": (
                "Booked live via GlennBot Automations AI Voice Assistant.\n"
                "Call ID: call_corr_live_01\n"
                "Client: Juan Dela Cruz\n"
                "Phone: +639178889999\n"
                "Email: juan.wrong@gmail.com"
            ),
            "attendees": ["juan.wrong@gmail.com"],
            "start_iso": f"{target_date}T14:00:00+08:00",
            "end_iso": f"{target_date}T14:15:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        res_a, cancels_a, scheds_a, appends_a, order_a = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "book_calendar_meeting",
            {
                "date": target_date,
                "start_time": "14:00",
                "end_time": "14:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Juan Dela Cruz",
                "phone": "+639178889999",
                "email": "juan.correct@gmail.com",
                "company_name": "Acme Logistics",
                "bottleneck": "Manual invoice data entry",
                "previous_email": "juan.wrong@gmail.com",
                "previous_event_id": "ev_wrong_live_001",
                "replace_previous_booking": True,
            },
            [prior_live_event],
            live_accounts,
            call_id="call_corr_live_01",
        )
        wh_a = res_a.get("webhook_response") or {}
        self.assertTrue(wh_a.get("booked"))
        self.assertTrue(wh_a.get("email_corrected"))
        self.assertEqual(wh_a.get("cancelled_previous_event_id"), "ev_wrong_live_001")
        self.assertEqual(wh_a.get("event_id"), "ev_corrected_new_001")
        self.assertIn("PREVIOUS BOOKING CANCELLED & NEW INVITE SENT", wh_a.get("result", ""))
        self.assertIn("juan.correct@gmail.com", wh_a.get("result", ""))
        self.assertEqual(order_a, [
            "cancel:ev_wrong_live_001",
            "schedule:juan.correct@gmail.com",
            "append:juan.correct@gmail.com",
        ])
        self.assertEqual(len(cancels_a), 1)
        self.assertEqual(cancels_a[0]["event_id"], "ev_wrong_live_001")
        self.assertEqual(len(scheds_a), 1)
        self.assertEqual(scheds_a[0]["body"]["attendees"], ["juan.correct@gmail.com"])
        self.assertEqual(scheds_a[0]["body"]["account_id"], "cal_gcal_live_audit")
        self.assertEqual(len(appends_a), 1)
        self.assertEqual(appends_a[0]["workbook_id"], "Appointment v2.xlsx")
        self.assertEqual(appends_a[0]["match_column"], "D")
        self.assertEqual(appends_a[0]["match_value"], "juan.wrong@gmail.com")
        self.assertEqual(appends_a[0]["row"]["D"], "juan.correct@gmail.com")
        self.assertEqual(appends_a[0]["row"]["I"], "Booked & Invite Sent (Email Corrected)")

        # ------------------------------------------------------------------
        # Scenario B: Automatic detection WITHOUT previous_email / previous_event_id
        # ------------------------------------------------------------------
        prior_auto_event = {
            "id": "ev_wrong_auto_002",
            "account_id": "cal_gcal_live_audit",
            "provider": "google_calendar",
            "email_address": LIVE_AUDIT_HOST_EMAIL,
            "subject": "15-Min Automation Audit — Liza Ramos",
            "description": (
                "Booked live via GlennBot Automations AI Voice Assistant.\n"
                "Call ID: call_corr_auto_02\n"
                "Client: Liza Ramos\n"
                "Phone: +639175550101\n"
                "Email: liza.typo@gmail.com"
            ),
            "attendees": ["liza.typo@gmail.com"],
            "start_iso": f"{target_date}T15:00:00+08:00",
            "end_iso": f"{target_date}T15:15:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        res_b, cancels_b, scheds_b, appends_b, order_b = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "book_calendar_meeting",
            {
                "date": target_date,
                "start_time": "15:00",
                "end_time": "15:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Liza Ramos",
                "phone": "+639175550101",
                "email": "liza.ramos@gmail.com",
            },
            [prior_auto_event],
            live_accounts,
            call_id="call_corr_auto_02",
        )
        wh_b = res_b.get("webhook_response") or {}
        self.assertTrue(wh_b.get("booked"))
        self.assertTrue(wh_b.get("email_corrected"))
        self.assertEqual(wh_b.get("cancelled_previous_event_id"), "ev_wrong_auto_002")
        self.assertEqual(order_b, [
            "cancel:ev_wrong_auto_002",
            "schedule:liza.ramos@gmail.com",
            "append:liza.ramos@gmail.com",
        ])
        self.assertEqual(appends_b[0]["match_column"], "D")
        self.assertEqual(appends_b[0]["match_value"], "liza.typo@gmail.com")
        self.assertEqual(appends_b[0]["row"]["D"], "liza.ramos@gmail.com")

        # ------------------------------------------------------------------
        # Scenario C: SYS-05 Demo (Appointment.xlsx) availability check + cancel & rebook
        # ------------------------------------------------------------------
        sys05_accounts = [
            {
                "id": "cal_gcal_sys05",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_sys05_gcal_001",
            }
        ]
        prior_sys05_event = {
            "id": "ev_wrong_sys05_001",
            "account_id": "cal_gcal_sys05",
            "provider": "google_calendar",
            "email_address": DEMO_HOST_EMAIL,
            "subject": "Appointment with Maria Santos",
            "description": (
                "Booked live via VAPI AI Voice Assistant (GlennBot).\n"
                "Call ID: call_sys05_corr_03\n"
                "Caller: Maria Santos\n"
                "Phone: +639171234567\n"
                "Email: maria.typo@example.com"
            ),
            "attendees": ["maria.typo@example.com"],
            "start_iso": f"{target_date}T10:00:00+08:00",
            "end_iso": f"{target_date}T11:00:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        # C1: check_calendar_availability in the same call recognizes caller's own booking (doesn't false-block!)
        res_c_chk, cancels_c_chk, scheds_c_chk, appends_c_chk, _ = _run_wf(
            self.workflow_json,
            "vapi.tool_call",
            "check_calendar_availability",
            {
                "date": target_date,
                "start_time": "10:00",
                "end_time": "11:00",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
            },
            [prior_sys05_event],
            sys05_accounts,
            call_id="call_sys05_corr_03",
        )
        wh_c_chk = res_c_chk.get("webhook_response") or {}
        self.assertTrue(wh_c_chk.get("available"))
        self.assertTrue(wh_c_chk.get("is_own_booking"))
        self.assertEqual(wh_c_chk.get("previous_event_id"), "ev_wrong_sys05_001")
        self.assertEqual(len(cancels_c_chk), 0)
        self.assertEqual(len(scheds_c_chk), 0)
        self.assertEqual(len(appends_c_chk), 0)

        # C2: book_calendar_meeting cancels wrong-email booking and sends fresh invite to corrected email
        res_c, cancels_c, scheds_c, appends_c, order_c = _run_wf(
            self.workflow_json,
            "vapi.tool_call",
            "book_calendar_meeting",
            {
                "date": target_date,
                "start_time": "10:00",
                "end_time": "11:00",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Maria Santos",
                "phone": "+639171234567",
                "email": "maria.correct@example.com",
                "previous_email": "maria.typo@example.com",
                "previous_event_id": "ev_wrong_sys05_001",
                "replace_previous_booking": True,
            },
            [prior_sys05_event],
            sys05_accounts,
            call_id="call_sys05_corr_03",
        )
        wh_c = res_c.get("webhook_response") or {}
        self.assertTrue(wh_c.get("booked"))
        self.assertTrue(wh_c.get("email_corrected"))
        self.assertEqual(wh_c.get("cancelled_previous_event_id"), "ev_wrong_sys05_001")
        self.assertIn("PREVIOUS BOOKING CANCELLED & NEW INVITE SENT", wh_c.get("result", ""))
        self.assertEqual(order_c, [
            "cancel:ev_wrong_sys05_001",
            "schedule:maria.correct@example.com",
            "append:maria.correct@example.com",
        ])
        self.assertEqual(appends_c[0]["workbook_id"], "Appointment.xlsx")
        self.assertEqual(appends_c[0]["match_column"], "D")
        self.assertEqual(appends_c[0]["match_value"], "maria.typo@example.com")
        self.assertEqual(appends_c[0]["row"]["D"], "maria.correct@example.com")
        self.assertEqual(appends_c[0]["row"]["I"], "Booked & Invite Sent (Email Corrected)")

        # ------------------------------------------------------------------
        # Scenario D: SAFETY INVARIANT — NEVER cancel a DIFFERENT client's event!
        # ------------------------------------------------------------------
        other_client_event = {
            "id": "ev_other_vip_999",
            "account_id": "cal_gcal_live_audit",
            "provider": "google_calendar",
            "email_address": LIVE_AUDIT_HOST_EMAIL,
            "subject": "VIP Strategy Call — Existing Client",
            "description": "Call ID: call_different_person_999\nClient: VIP Boss\nPhone: +639170001111\nEmail: vip.boss@othercorp.com",
            "attendees": ["vip.boss@othercorp.com"],
            "start_iso": f"{target_date}T16:00:00+08:00",
            "end_iso": f"{target_date}T16:15:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        res_d, cancels_d, scheds_d, appends_d, _ = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "book_calendar_meeting",
            {
                "date": target_date,
                "start_time": "16:00",
                "end_time": "16:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "New Unrelated Caller",
                "phone": "+639189990000",
                "email": "unrelated@gmail.com",
                "previous_email": "nonexistent.typo@gmail.com",
                "replace_previous_booking": True,
            },
            [other_client_event],
            live_accounts,
            call_id="call_unrelated_caller_777",
        )
        wh_d = res_d.get("webhook_response") or {}
        self.assertFalse(wh_d.get("booked"))
        self.assertIn("NOT AVAILABLE", wh_d.get("result", ""))
        self.assertEqual(len(cancels_d), 0, "MUST NEVER cancel another client's calendar event!")
        self.assertEqual(len(scheds_d), 0)
        self.assertEqual(len(appends_d), 0)

    def test_17_vapi_email_correction_tools_prompts_and_auto_upgrade(self):
        """
        Verifies VAPI tool schemas, voice prompts, and Automations Modal DB auto-upgrade for both workflows.
        """
        # 1. Both live_audit and sys05 tool schemas expose email correction parameters on book_calendar_meeting
        for track in ("live_audit", "sys05"):
            tools = vapi_routes._build_vapi_calendar_booking_tools(
                "https://glennbot.2.29.196.54.sslip.io/api/webhooks/vapi/tool-calls",
                "test_secret",
                track=track,
            )
            book_tool = next(t for t in tools if t["function"]["name"] == "book_calendar_meeting")
            props = book_tool["function"]["parameters"]["properties"]
            self.assertIn("previous_email", props)
            self.assertIn("previous_event_id", props)
            self.assertIn("replace_previous_booking", props)
            self.assertIn("cancel", book_tool["function"]["description"].lower())

        # 2. Both voice prompts include explicit POST-BOOKING EMAIL CORRECTION instructions
        sys05_prompt = vapi_routes._build_default_voice_script_template("Test KB")
        live_prompt = vapi_routes._build_live_audit_interview_template("Test KB")
        self.assertIn("POST-BOOKING EMAIL CORRECTION", sys05_prompt)
        self.assertIn("previous_email", sys05_prompt)
        self.assertIn("POST-BOOKING EMAIL CORRECTION", live_prompt)
        self.assertIn("previous_email", live_prompt)

        # 3. Auto-upgrade upgrades legacy stored VAPI workflows lacking /api/v1/calendar/cancel
        legacy_live = copy.deepcopy(self.live_audit_workflow_json)
        legacy_live["nodes"] = [n for n in legacy_live["nodes"] if "Cancel Previous Booking" not in n.get("name", "")]
        legacy_sys05 = copy.deepcopy(self.workflow_json)
        legacy_sys05["nodes"] = [n for n in legacy_sys05["nodes"] if "Cancel Previous Booking" not in n.get("name", "")]

        fake_db_state = {
            "workflows": [
                {
                    "id": "auto_wf_glennbot_live_audit_vapi_booking",
                    "name": "VAPI Live 15-Min Client Audit & Appointment v2.xlsx (GlennBot Automations)",
                    "active": True,
                    "workflow_json": legacy_live,
                },
                {
                    "id": "auto_wf_glennbot_portfolio_sys05_vapi_booking",
                    "name": "VAPI Live Calendar Booking & Appointment.xlsx (SYS-05 Demo)",
                    "active": True,
                    "workflow_json": legacy_sys05,
                },
            ],
            "execution_history": [],
        }
        orig_state = copy.deepcopy(auto_routes.AUTOMATIONS_CANVAS_STATE)
        try:
            auto_routes.AUTOMATIONS_CANVAS_STATE["loaded"] = False
            with (
                patch.object(auto_routes, "db_load_kv_state", return_value=copy.deepcopy(fake_db_state)),
                patch.object(auto_routes, "db_save_kv_state", return_value=None),
                patch.object(auto_routes, "_save_automations_canvas_state", return_value=None),
                patch.object(auto_routes, "LOCAL_AUTOMATIONS_CANVAS_CACHE_PATH", "/tmp/__nonexistent_automations_canvas_test__.json"),
            ):
                loaded = auto_routes._load_automations_canvas_state(force_cloud=True)
            wf_by_id = {w["id"]: w for w in (loaded.get("workflows") or [])}
            self.assertIn(
                "/api/v1/calendar/cancel",
                json.dumps(wf_by_id["auto_wf_glennbot_live_audit_vapi_booking"]["workflow_json"]),
            )
            self.assertIn(
                "/api/v1/calendar/cancel",
                json.dumps(wf_by_id["auto_wf_glennbot_portfolio_sys05_vapi_booking"]["workflow_json"]),
            )
            self.assertIn(
                "Rescheduled & Invite Sent",
                json.dumps(wf_by_id["auto_wf_glennbot_live_audit_vapi_booking"]["workflow_json"]),
            )
        finally:
            auto_routes.AUTOMATIONS_CANVAS_STATE.clear()
            auto_routes.AUTOMATIONS_CANVAS_STATE.update(orig_state)

    def test_18_mid_call_reschedule_cancels_old_slot_updates_excel_and_protects_on_conflict(self):
        """
        Verifies end-to-end mid-call rescheduling on BOTH VAPI workflows:
        1. Live Client Audit: caller books Day+3 14:00, then reschedules to Day+4 16:00 during the same call
           (even WITHOUT passing previous_event_id or replace_previous_booking) -> check_calendar_availability
           detects the earlier slot without cancelling it -> book_calendar_meeting cancels old slot FIRST,
           schedules new slot SECOND, and updates Appointment v2.xlsx in-place (match_column='D', same email,
           status='Rescheduled & Invite Sent').
        2. SYS-05 Demo: simultaneous reschedule + platform switch (Google Meet -> Zoom) + email correction
           -> updates Appointment.xlsx in-place with status='Rescheduled & Email Corrected'.
        3. SAFETY INVARIANT: if caller asks to reschedule into a slot occupied by ANOTHER client,
           NEITHER the caller's old booking NOR the other client's booking is cancelled!
        4. Voice prompt templates include POST-BOOKING RESCHEDULE rules.
        """
        from datetime import datetime, timedelta
        from core.config import MANILA_TZ

        old_date = (datetime.now(MANILA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")
        new_date = (datetime.now(MANILA_TZ) + timedelta(days=4)).strftime("%Y-%m-%d")

        def _run_wf(wf_json, event_type, tool_name, arguments, cal_events, cal_accounts, call_id="call_resched_01"):
            captured_cancels = []
            captured_schedules = []
            captured_appends = []
            call_order = []

            def _fake_delete(event_id, body_dict=None, owner_scope=""):
                captured_cancels.append({"event_id": event_id, "body": dict(body_dict or {})})
                call_order.append(f"cancel:{event_id}")
                return {"status": "success", "deleted_event_id": event_id, "message": f"Cancelled {event_id}"}

            def _fake_schedule(body_dict, owner_scope=""):
                captured_schedules.append({"body": dict(body_dict)})
                call_order.append(f"schedule:{body_dict.get('date')}@{body_dict.get('start_time')}:{body_dict.get('meeting_platform')}")
                plat = body_dict.get("meeting_platform") or "google_meet"
                join_url = "https://zoom.us/j/77788899900" if plat == "zoom" else "https://meet.google.com/res-che-dul"
                return {
                    "status": "success",
                    "event": {
                        "id": "ev_rescheduled_new_001",
                        "meeting_url": join_url,
                        "html_link": join_url,
                        "meeting_platform": plat,
                    },
                    "message": "Rescheduled live!",
                }

            def _fake_append(body_dict):
                captured_appends.append(dict(body_dict))
                call_order.append(f"append:{(body_dict.get('row') or {}).get('E', '')}")
                return {"status": "success", "appended_row_number": 2, "updated_existing_row": bool(body_dict.get("match_column"))}

            event_data = {
                "tool_name": tool_name,
                "tool_call_id": f"tc_{tool_name}_resched",
                "call_id": call_id,
                "arguments": arguments,
                **arguments,
            }
            with (
                patch.object(cal_sync_routes, "_load_calendar_hub_state", return_value=None),
                patch.object(cal_sync_routes, "_sync_external_composio_calendar_events", return_value=None),
                patch.dict(
                    cal_sync_routes.CALENDAR_HUB_STATE,
                    {
                        "accounts": list(cal_accounts),
                        "events": list(cal_events),
                        "last_live_sync_ts": 9999999999.0,
                    },
                    clear=False,
                ),
                patch.object(auto_routes, "_append_spreadsheet_row_sync", side_effect=_fake_append),
                patch("routers.calendar_booking_routes._schedule_composio_calendar_event_sync", side_effect=_fake_schedule),
                patch("routers.calendar_booking_routes._delete_composio_calendar_event_sync", side_effect=_fake_delete),
            ):
                res = auto_routes._execute_n8n_workflow_json_natively(
                    wf_json,
                    event_type,
                    event_data,
                    is_test_run=False,
                )
            return res, captured_cancels, captured_schedules, captured_appends, call_order

        # ------------------------------------------------------------------
        # 1. Live Client Audit: mid-call reschedule to DIFFERENT date & time (same email, auto-detected via Call ID)
        # ------------------------------------------------------------------
        live_accounts = [
            {
                "id": "cal_gcal_live_audit",
                "provider": "google_calendar",
                "email_address": LIVE_AUDIT_HOST_EMAIL,
                "composio_connection_id": "ca_live_gcal_001",
            }
        ]
        existing_same_call_ev = {
            "id": "ev_old_slot_001",
            "account_id": "cal_gcal_live_audit",
            "provider": "google_calendar",
            "email_address": LIVE_AUDIT_HOST_EMAIL,
            "meeting_platform": "google_meet",
            "subject": "15-Min Automation Audit with Carlo Mendoza",
            "description": (
                "Booked via Live AI Receptionist (Free 15-Min Automation Audit & Initial Interview)\n"
                "Call ID: call_resched_live_01\n"
                "Full Name: Carlo Mendoza\n"
                "Phone Number: +639171112233\n"
                "Email Address: carlo.mendoza@gmail.com"
            ),
            "attendees": ["carlo.mendoza@gmail.com"],
            "start_iso": f"{old_date}T14:00:00+08:00",
            "end_iso": f"{old_date}T14:15:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        # 1a. Check availability on the NEW date/time -> AVAILABLE + reschedule hint (zero cancels!)
        res_chk, cancels_chk, scheds_chk, appends_chk, _ = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "check_calendar_availability",
            {
                "date": new_date,
                "start_time": "16:00",
                "end_time": "16:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
            },
            [existing_same_call_ev],
            live_accounts,
            call_id="call_resched_live_01",
        )
        wh_chk = res_chk.get("webhook_response") or {}
        self.assertTrue(wh_chk.get("available"))
        self.assertEqual(wh_chk.get("previous_event_id"), "ev_old_slot_001")
        self.assertIn("RESCHEDULE READY FOR THIS CALL", wh_chk.get("result", ""))
        self.assertEqual(len(cancels_chk), 0)
        self.assertEqual(len(scheds_chk), 0)

        # 1b. Book new date/time (even without passing previous_event_id / replace_previous_booking)
        res_mv, cancels_mv, scheds_mv, appends_mv, order_mv = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "book_calendar_meeting",
            {
                "date": new_date,
                "start_time": "16:00",
                "end_time": "16:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Carlo Mendoza",
                "phone": "+639171112233",
                "email": "carlo.mendoza@gmail.com",
            },
            [existing_same_call_ev],
            live_accounts,
            call_id="call_resched_live_01",
        )
        wh_mv = res_mv.get("webhook_response") or {}
        self.assertTrue(wh_mv.get("booked"))
        self.assertTrue(wh_mv.get("rescheduled"))
        self.assertFalse(wh_mv.get("email_corrected"))
        self.assertEqual(wh_mv.get("cancelled_previous_event_id"), "ev_old_slot_001")
        self.assertIn("RESCHEDULED & NEW INVITE SENT", wh_mv.get("result", ""))
        self.assertEqual(order_mv, [
            "cancel:ev_old_slot_001",
            f"schedule:{new_date}@16:00:google_meet",
            f"append:{new_date}",
        ])
        self.assertEqual(appends_mv[0]["workbook_id"], "Appointment v2.xlsx")
        self.assertEqual(appends_mv[0]["match_column"], "D")
        self.assertEqual(appends_mv[0]["match_value"], "carlo.mendoza@gmail.com")
        self.assertEqual(appends_mv[0]["row"]["E"], new_date)
        self.assertEqual(appends_mv[0]["row"]["I"], "Rescheduled & Invite Sent")
        self.assertIn("Rescheduled from", appends_mv[0]["row"]["N"])

        # ------------------------------------------------------------------
        # 2. SYS-05 Demo: simultaneous reschedule + platform switch (Meet -> Zoom) + email correction
        # ------------------------------------------------------------------
        sys05_accounts = [
            {
                "id": "cal_gcal_sys05",
                "provider": "google_calendar",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_sys05_gcal",
            },
            {
                "id": "cal_zoom_sys05",
                "provider": "zoom",
                "email_address": DEMO_HOST_EMAIL,
                "composio_connection_id": "ca_sys05_zoom",
            },
        ]
        old_sys05_ev = {
            "id": "ev_sys05_old_1000",
            "account_id": "cal_gcal_sys05",
            "provider": "google_calendar",
            "email_address": DEMO_HOST_EMAIL,
            "meeting_platform": "google_meet",
            "subject": "Meeting with Elena Cruz (GlennBot SYS-05 Demo)",
            "description": (
                "Booked via VAPI Voice Assistant (GlennBot SYS-05 Demo)\n"
                "Call ID: call_resched_sys05_02\n"
                "Full Name: Elena Cruz\n"
                "Phone Number: +639181234567\n"
                "Email Address: elena.typo@example.com"
            ),
            "attendees": ["elena.typo@example.com"],
            "start_iso": f"{old_date}T10:00:00+08:00",
            "end_iso": f"{old_date}T10:30:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        res_both, cancels_both, scheds_both, appends_both, order_both = _run_wf(
            self.workflow_json,
            "vapi.tool_call",
            "book_calendar_meeting",
            {
                "date": old_date,
                "start_time": "15:00",
                "end_time": "15:30",
                "timezone": "Asia/Manila",
                "meeting_platform": "zoom",
                "caller_name": "Elena Cruz",
                "phone": "+639181234567",
                "email": "elena.cruz@example.com",
                "previous_email": "elena.typo@example.com",
                "previous_event_id": "ev_sys05_old_1000",
                "replace_previous_booking": True,
            },
            [old_sys05_ev],
            sys05_accounts,
            call_id="call_resched_sys05_02",
        )
        wh_both = res_both.get("webhook_response") or {}
        self.assertTrue(wh_both.get("booked"))
        self.assertTrue(wh_both.get("rescheduled"))
        self.assertTrue(wh_both.get("email_corrected"))
        self.assertIn("RESCHEDULED & EMAIL UPDATED", wh_both.get("result", ""))
        self.assertEqual(order_both, [
            "cancel:ev_sys05_old_1000",
            f"schedule:{old_date}@15:00:zoom",
            f"append:{old_date}",
        ])
        self.assertEqual(appends_both[0]["workbook_id"], "Appointment.xlsx")
        self.assertEqual(appends_both[0]["match_column"], "D")
        self.assertEqual(appends_both[0]["match_value"], "elena.typo@example.com")
        self.assertEqual(appends_both[0]["row"]["D"], "elena.cruz@example.com")
        self.assertEqual(appends_both[0]["row"]["G"], "Zoom")
        self.assertEqual(appends_both[0]["row"]["I"], "Rescheduled & Email Corrected")

        # ------------------------------------------------------------------
        # 3. SAFETY INVARIANT: Reschedule to a CONFLICTING slot MUST NOT cancel caller's existing slot!
        # ------------------------------------------------------------------
        other_client_ev = {
            "id": "ev_other_client_1600",
            "account_id": "cal_gcal_live_audit",
            "provider": "google_calendar",
            "email_address": LIVE_AUDIT_HOST_EMAIL,
            "subject": "Another Client Audit",
            "description": "Call ID: call_other_999\nFull Name: Other Client\nEmail Address: other@corp.com",
            "attendees": ["other@corp.com"],
            "start_iso": f"{new_date}T16:00:00+08:00",
            "end_iso": f"{new_date}T16:15:00+08:00",
            "status": "confirmed",
            "availability": "busy",
        }
        res_conf, cancels_conf, scheds_conf, appends_conf, _ = _run_wf(
            self.live_audit_workflow_json,
            "vapi.live_audit_tool_call",
            "book_calendar_meeting",
            {
                "date": new_date,
                "start_time": "16:00",
                "end_time": "16:15",
                "timezone": "Asia/Manila",
                "meeting_platform": "google_meet",
                "caller_name": "Carlo Mendoza",
                "phone": "+639171112233",
                "email": "carlo.mendoza@gmail.com",
                "previous_event_id": "ev_old_slot_001",
                "replace_previous_booking": True,
            },
            [existing_same_call_ev, other_client_ev],
            live_accounts,
            call_id="call_resched_live_01",
        )
        wh_conf = res_conf.get("webhook_response") or {}
        self.assertFalse(wh_conf.get("booked"))
        self.assertIn("NOT AVAILABLE", wh_conf.get("result", ""))
        self.assertIn("remains active and was NOT cancelled", wh_conf.get("result", ""))
        self.assertEqual(len(cancels_conf), 0, "MUST NOT cancel caller's old booking when the new slot conflicts!")
        self.assertEqual(len(scheds_conf), 0)
        self.assertEqual(len(appends_conf), 0)

        # ------------------------------------------------------------------
        # 4. Voice prompts include POST-BOOKING RESCHEDULE instructions
        # ------------------------------------------------------------------
        self.assertIn("POST-BOOKING RESCHEDULE", vapi_routes._build_default_voice_script_template("Test KB"))
        self.assertIn("POST-BOOKING RESCHEDULE", vapi_routes._build_live_audit_interview_template("Test KB"))


if __name__ == "__main__":
    unittest.main(verbosity=2)





