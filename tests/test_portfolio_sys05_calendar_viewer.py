import asyncio
import unittest
from unittest.mock import patch

from starlette.requests import Request

from routers import calendar_sync_routes as cal_routes
from routers import vapi_routes


def _make_mock_request(path: str, headers: dict | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("glennbot.test", 443),
    }
    return Request(scope)


class TestPortfolioSys05CalendarViewer(unittest.TestCase):
    def setUp(self):
        self._orig_accounts = list(cal_routes.CALENDAR_HUB_STATE.get("accounts") or [])
        self._orig_events = list(cal_routes.CALENDAR_HUB_STATE.get("events") or [])
        self._orig_loaded = cal_routes.CALENDAR_HUB_STATE.get("loaded_from_cloud")
        self._orig_last_sync = cal_routes.CALENDAR_HUB_STATE.get("last_live_sync_ts")

        cal_routes.CALENDAR_HUB_STATE["loaded_from_cloud"] = True
        cal_routes.CALENDAR_HUB_STATE["last_live_sync_ts"] = 9999999999.0
        cal_routes.CALENDAR_HUB_STATE["accounts"] = [
            # SYS-05 Showcase Demo Host (glennard.tasico.va@gmail.com)
            {
                "id": "cal_google_calendar_demo_va",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennard.tasico.va@gmail.com",
                "display_name": "Glennard VA Demo",
                "composio_connection_id": "conn_secret_demo_gcal_123",
                "composio_entity_id": "glennbot_cal_google_calendar_va",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_demo_va",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "glennard.tasico.va@gmail.com",
                "display_name": "Glennard VA Zoom",
                "composio_connection_id": "conn_secret_demo_zoom_456",
                "composio_entity_id": "gbuser_admin_legacy__cal_zoom_va",
                "status": "ACTIVE",
            },
            # CTA Live Client Audit Host (glennardtasico@gmail.com — real personal email)
            {
                "id": "cal_google_calendar_host1",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennardtasico@gmail.com",
                "display_name": "Glennard Real",
                "composio_connection_id": "conn_secret_gcal_123",
                "composio_entity_id": "glennbot_cal_google_calendar_1",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_host1",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "glennardtasico@gmail.com",
                "display_name": "Glennard Real Zoom",
                "composio_connection_id": "conn_secret_zoom_456",
                "composio_entity_id": "gbuser_admin_legacy__cal_zoom_1",
                "status": "ACTIVE",
            },
            {
                "id": "cal_outlook_host1",
                "provider": "outlook_calendar",
                "toolkit_slug": "outlook",
                "email_address": "glennardtasico@gmail.com",
                "display_name": "Glennard Outlook",
                "composio_connection_id": "conn_secret_outlook_789",
                "composio_entity_id": "glennbot_cal_outlook_1",
                "status": "ACTIVE",
            },
            {
                "id": "cal_google_other_user",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "someoneelse@example.com",
                "display_name": "Other User",
                "composio_connection_id": "conn_secret_other_999",
                "composio_entity_id": "gbuser_other__cal_gcal_1",
                "status": "ACTIVE",
            },
        ]
        cal_routes.CALENDAR_HUB_STATE["events"] = [
            # SYS-05 Demo events (glennard.tasico.va@gmail.com)
            {
                "id": "ev_demo_gmeet_1",
                "account_id": "cal_google_calendar_demo_va",
                "provider": "google_calendar",
                "email_address": "glennard.tasico.va@gmail.com",
                "organizer_email": "glennard.tasico.va@gmail.com",
                "subject": "Discovery Call with Geo Ong",
                "description": "Caller email secret.client@example.com join https://meet.google.com/abc-defg-hij",
                "start_iso": "2026-12-24T10:00:00+08:00",
                "end_iso": "2026-12-24T11:00:00+08:00",
                "timezone": "Asia/Manila",
                "duration_minutes": 60,
                "meeting_platform": "google_meet",
                "meeting_url": "https://meet.google.com/abc-defg-hij",
                "is_online_meeting": True,
                "attendees": ["secret.client@example.com"],
                "status": "confirmed",
            },
            {
                "id": "ev_demo_zoom_1",
                "account_id": "cal_zoom_demo_va",
                "provider": "zoom",
                "email_address": "glennard.tasico.va@gmail.com",
                "organizer_email": "glennard.tasico.va@gmail.com",
                "subject": "Automation Demo <script>alert(1)</script>",
                "description": "Zoom URL https://us02web.zoom.us/j/999888777",
                "start_iso": "2026-12-25T14:00:00+08:00",
                "end_iso": "2026-12-25T14:45:00+08:00",
                "timezone": "Asia/Manila",
                "duration_minutes": 45,
                "meeting_platform": "zoom",
                "meeting_url": "https://us02web.zoom.us/j/999888777",
                "is_online_meeting": True,
                "attendees": ["vip@company.com"],
                "status": "confirmed",
            },
            # CTA Real Live Client Audit events (glennardtasico@gmail.com)
            {
                "id": "ev_live_client_gmeet_1",
                "account_id": "cal_google_calendar_host1",
                "provider": "google_calendar",
                "email_address": "glennardtasico@gmail.com",
                "organizer_email": "glennardtasico@gmail.com",
                "subject": "15-Min Automation Audit: Jonathan Vance (Acme Corp)",
                "description": "Booked live by Jonathan Vance | Phone: +1 415 555 9876 | Email: jonathan.vance@acmecorp.io | Join https://meet.google.com/priv-live-xyz",
                "start_iso": "2026-12-26T10:00:00+08:00",
                "end_iso": "2026-12-26T10:15:00+08:00",
                "timezone": "Asia/Manila",
                "duration_minutes": 15,
                "meeting_platform": "google_meet",
                "meeting_url": "https://meet.google.com/priv-live-xyz",
                "is_online_meeting": True,
                "attendees": ["jonathan.vance@acmecorp.io"],
                "status": "confirmed",
            },
            {
                "id": "ev_live_client_zoom_1",
                "account_id": "cal_zoom_host1",
                "provider": "zoom",
                "email_address": "glennardtasico@gmail.com",
                "organizer_email": "glennardtasico@gmail.com",
                "subject": "15-Min Automation Audit: Elena Rostova",
                "description": "Email: elena.rostova@enterprise.co | Zoom https://us02web.zoom.us/j/555444333",
                "start_iso": "2026-12-26T15:00:00+08:00",
                "end_iso": "2026-12-26T15:15:00+08:00",
                "timezone": "Asia/Manila",
                "duration_minutes": 15,
                "meeting_platform": "zoom",
                "meeting_url": "https://us02web.zoom.us/j/555444333",
                "is_online_meeting": True,
                "attendees": ["elena.rostova@enterprise.co"],
                "status": "confirmed",
            },
            # Excluded events (Outlook, other tenant, cancelled)
            {
                "id": "ev_outlook_1",
                "account_id": "cal_outlook_host1",
                "provider": "outlook_calendar",
                "email_address": "glennardtasico@gmail.com",
                "subject": "Private Outlook Meeting",
                "start_iso": "2026-12-26T09:00:00+08:00",
                "end_iso": "2026-12-26T10:00:00+08:00",
                "meeting_platform": "microsoft_teams",
                "status": "confirmed",
            },
            {
                "id": "ev_other_user_1",
                "account_id": "cal_google_other_user",
                "provider": "google_calendar",
                "email_address": "someoneelse@example.com",
                "subject": "Other Tenant Private Event",
                "start_iso": "2026-12-26T11:00:00+08:00",
                "end_iso": "2026-12-26T12:00:00+08:00",
                "meeting_platform": "google_meet",
                "status": "confirmed",
            },
            {
                "id": "ev_cancelled_1",
                "account_id": "cal_google_calendar_demo_va",
                "provider": "google_calendar",
                "email_address": "glennard.tasico.va@gmail.com",
                "subject": "[CANCELLED] Old Booking",
                "start_iso": "2026-12-27T11:00:00+08:00",
                "end_iso": "2026-12-27T12:00:00+08:00",
                "meeting_platform": "google_meet",
                "status": "cancelled",
            },
        ]

    def tearDown(self):
        cal_routes.CALENDAR_HUB_STATE["accounts"] = self._orig_accounts
        cal_routes.CALENDAR_HUB_STATE["events"] = self._orig_events
        cal_routes.CALENDAR_HUB_STATE["loaded_from_cloud"] = self._orig_loaded
        cal_routes.CALENDAR_HUB_STATE["last_live_sync_ts"] = self._orig_last_sync

    def test_sys05_demo_appointments_strictly_filters_va_host_and_excludes_real_clients(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            payload = cal_routes._build_portfolio_sys05_calendar_payload_sync(sync=False)

        self.assertEqual(payload["status"], "success")
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["slot"], "sys05")
        self.assertFalse(payload["privacy_masked"])
        self.assertEqual(payload["host_email"], "glennard.tasico.va@gmail.com")
        self.assertTrue(payload["google_calendar_connected"])
        self.assertTrue(payload["zoom_connected"])
        self.assertEqual(payload["connected_providers"], ["google_calendar", "zoom"])

        # ONLY SYS-05 demo events (glennard.tasico.va@gmail.com) — NEVER real client events!
        ids = [ev["id"] for ev in payload["events"]]
        self.assertEqual(ids, ["ev_demo_gmeet_1", "ev_demo_zoom_1"])

        serialized = str(payload)
        self.assertNotIn("conn_secret_demo_gcal_123", serialized)
        self.assertNotIn("conn_secret_demo_zoom_456", serialized)
        self.assertNotIn("secret.client@example.com", serialized)
        self.assertNotIn("vip@company.com", serialized)
        self.assertNotIn("meet.google.com/abc-defg-hij", serialized)
        self.assertNotIn("zoom.us/j/999888777", serialized)
        self.assertNotIn("Jonathan Vance", serialized)
        self.assertNotIn("jonathan.vance@acmecorp.io", serialized)
        self.assertNotIn("someoneelse@example.com", serialized)
        self.assertNotIn("Private Outlook Meeting", serialized)

        gmeet_ev = payload["events"][0]
        self.assertEqual(gmeet_ev["meeting_platform"], "google_meet")
        self.assertTrue(gmeet_ev["has_meeting_link"])
        self.assertEqual(gmeet_ev["attendee_count"], 1)
        self.assertIn("[Private Meeting Link Issued]", gmeet_ev["description"])
        self.assertIn("[verified attendee]", gmeet_ev["description"])

    def test_live_audit_cta_appointments_strictly_masks_client_name_email_and_agenda(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            payload = cal_routes._build_portfolio_live_audit_calendar_payload_sync(sync=False)

        self.assertEqual(payload["status"], "success")
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["slot"], "live_audit")
        self.assertTrue(payload["privacy_masked"])
        self.assertEqual(payload["host_email"], "glennardtasico@gmail.com")
        self.assertTrue(payload["google_calendar_connected"])
        self.assertTrue(payload["zoom_connected"])

        # ONLY real personal host events — NEVER dummy SYS-05 demo events!
        ids = [ev["id"] for ev in payload["events"]]
        self.assertEqual(ids, ["ev_live_client_gmeet_1", "ev_live_client_zoom_1"])

        # STRICT CLIENT PRIVACY: Zero client name, zero email, zero phone, zero join URL!
        serialized = str(payload)
        for forbidden in (
            "Jonathan Vance",
            "Acme Corp",
            "jonathan.vance@acmecorp.io",
            "+1 415 555 9876",
            "priv-live-xyz",
            "Elena Rostova",
            "elena.rostova@enterprise.co",
            "555444333",
            "Geo Ong",
            "glennard.tasico.va@gmail.com",
            "conn_secret_gcal_123",
            "Private Outlook Meeting",
        ):
            self.assertNotIn(forbidden, serialized, f"Privacy leak detected: {forbidden}")

        gmeet_ev = payload["events"][0]
        zoom_ev = payload["events"][1]
        self.assertEqual(gmeet_ev["subject"], "Reserved 15-Min Audit • Google Meet")
        self.assertEqual(zoom_ev["subject"], "Reserved 15-Min Audit • Zoom")
        self.assertEqual(gmeet_ev["description"], "Client name & email hidden for privacy • Time slot reserved")
        self.assertEqual(gmeet_ev["attendee_count"], 0)
        self.assertTrue(gmeet_ev["privacy_masked"])

    def test_public_appointments_platform_filter(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            zoom_only = cal_routes._build_portfolio_sys05_calendar_payload_sync(platform="zoom", sync=False)
            meet_only = cal_routes._build_portfolio_sys05_calendar_payload_sync(platform="google_meet", sync=False)
            live_zoom = cal_routes._build_portfolio_live_audit_calendar_payload_sync(platform="zoom", sync=False)

        self.assertEqual([e["id"] for e in zoom_only["events"]], ["ev_demo_zoom_1"])
        self.assertEqual([e["id"] for e in meet_only["events"]], ["ev_demo_gmeet_1"])
        self.assertEqual([e["id"] for e in live_zoom["events"]], ["ev_live_client_zoom_1"])

    def test_base_client_sees_both_portfolio_host_google_meet_and_zoom_accounts(self):
        req_acc = _make_mock_request("/api/calendar/accounts")
        req_ev = _make_mock_request("/api/calendar/events")
        with (
            patch.object(cal_routes, "_resolve_composio_owner_scope", return_value=""),
            patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE),
        ):
            acc_res = asyncio.run(cal_routes.api_get_calendar_accounts(req_acc, discover=False))
            ev_res = asyncio.run(cal_routes.api_get_calendar_events(req_ev, sync=False))

        acc_ids = {a["id"] for a in acc_res["accounts"]}
        self.assertIn("cal_google_calendar_host1", acc_ids)
        self.assertIn("cal_zoom_host1", acc_ids)
        self.assertIn("cal_google_calendar_demo_va", acc_ids)
        self.assertIn("cal_zoom_demo_va", acc_ids)
        # Registered user's calendar remains strictly isolated!
        self.assertNotIn("cal_google_other_user", acc_ids)

        ev_ids = {e["id"] for e in ev_res["events"]}
        self.assertIn("ev_demo_gmeet_1", ev_ids)
        self.assertIn("ev_live_client_gmeet_1", ev_ids)
        self.assertNotIn("ev_other_user_1", ev_ids)

    def test_readonly_calendar_viewers_render_both_tracks_and_protect_live_client_pii(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            resp_demo = asyncio.run(cal_routes.api_portfolio_sys05_readonly_calendar_viewer(theme="light"))
            resp_live = asyncio.run(cal_routes.api_portfolio_live_audit_readonly_calendar_viewer(theme="dark"))

        # 1. SYS-05 Demo Viewer (glennard.tasico.va@gmail.com)
        self.assertEqual(resp_demo.status_code, 200)
        body_demo = resp_demo.body.decode("utf-8")
        self.assertIn("Unified Schedule &amp; Appointments Calendar", body_demo)
        self.assertIn("glennard.tasico.va@gmail.com", body_demo)
        self.assertIn('var INITIAL_THEME = "light"', body_demo)
        self.assertIn('var VIEWER_MODE = "sys05"', body_demo)
        self.assertIn('var API_ENDPOINT = "/api/portfolio/calendar/appointments"', body_demo)
        self.assertNotIn("openScheduleMeetingModal", body_demo)
        self.assertNotIn("Jonathan Vance", body_demo)
        self.assertNotIn("</script>\"", body_demo)
        self.assertIn("<\\/script>", body_demo)

        # 2. CTA Live Client Audit Viewer (glennardtasico@gmail.com, Privacy Mode)
        self.assertEqual(resp_live.status_code, 200)
        body_live = resp_live.body.decode("utf-8")
        self.assertIn("Unified Schedule &amp; Appointments Calendar", body_live)
        self.assertIn("glennardtasico@gmail.com", body_live)
        self.assertIn("Privacy Mode", body_live)
        self.assertIn("Private Client (Hidden)", body_live)
        self.assertIn('var INITIAL_THEME = "dark"', body_live)
        self.assertIn('var VIEWER_MODE = "live_audit"', body_live)
        self.assertIn('var API_ENDPOINT = "/api/portfolio/live-audit/calendar/appointments"', body_live)
        self.assertIn("Reserved 15-Min Audit", body_live)
        self.assertNotIn("Jonathan Vance", body_live)
        self.assertNotIn("jonathan.vance@acmecorp.io", body_live)
        self.assertNotIn("Elena Rostova", body_live)
        self.assertNotIn("Geo Ong", body_live)
        self.assertNotIn("Appointment v2.xlsx", body_live)
        self.assertNotIn("openScheduleMeetingModal", body_live)

    def test_vapi_portfolio_config_exposes_dual_track_hosts_and_no_private_urls_for_live_audit(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            cfg = vapi_routes._build_portfolio_vapi_showcase_status()

        # SYS-05 Demo track
        self.assertTrue(cfg["calendar_connected"])
        self.assertEqual(cfg["calendar_host_email"], "glennard.tasico.va@gmail.com")
        self.assertEqual(cfg["calendar_providers"], ["google_calendar", "zoom"])
        self.assertEqual(cfg["bubble_menu_urls"]["calendar_viewer"], "/api/v1/portfolio/calendar/viewer")
        self.assertEqual(cfg["bubble_menu_urls"]["calendar_json"], "/api/v1/portfolio/calendar/appointments")

        # CTA Live Client Audit track (Calendar Viewer ONLY — NO workflow, NO spreadsheet, NO copy JSON!)
        live_cfg = cfg["live_audit"]
        self.assertTrue(live_cfg["calendar_connected"])
        self.assertEqual(live_cfg["calendar_host_email"], "glennardtasico@gmail.com")
        self.assertEqual(live_cfg["calendar_providers"], ["google_calendar", "zoom"])
        self.assertTrue(live_cfg["privacy_protected"])
        self.assertEqual(live_cfg["calendar_viewer_url"], "/api/v1/portfolio/live-audit/calendar/viewer")
        self.assertEqual(live_cfg["calendar_json_url"], "/api/v1/portfolio/live-audit/calendar/appointments")
        self.assertNotIn("workflow_viewer", live_cfg)
        self.assertNotIn("spreadsheet_viewer", live_cfg)
        self.assertNotIn("workflow_json", live_cfg)


if __name__ == "__main__":
    unittest.main()
