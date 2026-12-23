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
            {
                "id": "cal_google_calendar_host1",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennardtasico@gmail.com",
                "display_name": "Glennard",
                "composio_connection_id": "conn_secret_gcal_123",
                "composio_entity_id": "glennbot_cal_google_calendar_1",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_host1",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "glennardtasico@gmail.com",
                "display_name": "Glennard Zoom",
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
            {
                "id": "ev_gmeet_1",
                "account_id": "cal_google_calendar_host1",
                "provider": "google_calendar",
                "email_address": "glennardtasico@gmail.com",
                "organizer_email": "glennardtasico@gmail.com",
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
                "id": "ev_zoom_1",
                "account_id": "cal_zoom_host1",
                "provider": "zoom",
                "email_address": "glennardtasico@gmail.com",
                "organizer_email": "glennardtasico@gmail.com",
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
                "account_id": "cal_google_calendar_host1",
                "provider": "google_calendar",
                "email_address": "glennardtasico@gmail.com",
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

    def test_public_appointments_strictly_filters_host_and_redacts_private_fields(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            payload = cal_routes._build_portfolio_sys05_calendar_payload_sync(sync=False)

        self.assertEqual(payload["status"], "success")
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["host_email"], "glennardtasico@gmail.com")
        self.assertTrue(payload["google_calendar_connected"])
        self.assertTrue(payload["zoom_connected"])
        self.assertEqual(payload["connected_providers"], ["google_calendar", "zoom"])

        # Only Google Meet + Zoom events for glennardtasico@gmail.com (excludes Outlook, other user, cancelled)
        ids = [ev["id"] for ev in payload["events"]]
        self.assertEqual(ids, ["ev_gmeet_1", "ev_zoom_1"])

        # Verify strict privacy redaction across entire serialized payload
        serialized = str(payload)
        self.assertNotIn("conn_secret_gcal_123", serialized)
        self.assertNotIn("conn_secret_zoom_456", serialized)
        self.assertNotIn("secret.client@example.com", serialized)
        self.assertNotIn("vip@company.com", serialized)
        self.assertNotIn("meet.google.com/abc-defg-hij", serialized)
        self.assertNotIn("zoom.us/j/999888777", serialized)
        self.assertNotIn("someoneelse@example.com", serialized)
        self.assertNotIn("Private Outlook Meeting", serialized)

        # Verify public display fields remain intact
        gmeet_ev = payload["events"][0]
        self.assertEqual(gmeet_ev["meeting_platform"], "google_meet")
        self.assertTrue(gmeet_ev["has_meeting_link"])
        self.assertEqual(gmeet_ev["attendee_count"], 1)
        self.assertIn("[Private Meeting Link Issued]", gmeet_ev["description"])
        self.assertIn("[verified attendee]", gmeet_ev["description"])

    def test_public_appointments_platform_filter(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            zoom_only = cal_routes._build_portfolio_sys05_calendar_payload_sync(platform="zoom", sync=False)
            meet_only = cal_routes._build_portfolio_sys05_calendar_payload_sync(platform="google_meet", sync=False)

        self.assertEqual([e["id"] for e in zoom_only["events"]], ["ev_zoom_1"])
        self.assertEqual([e["id"] for e in meet_only["events"]], ["ev_gmeet_1"])

    def test_base_client_sees_glennardtasico_google_meet_and_zoom_accounts(self):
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
        # Even if Zoom had a legacy non-base entity_id, Base Client still shares glennardtasico@gmail.com Zoom!
        self.assertIn("cal_zoom_host1", acc_ids)
        # Registered user's calendar remains strictly isolated!
        self.assertNotIn("cal_google_other_user", acc_ids)

        ev_ids = {e["id"] for e in ev_res["events"]}
        self.assertIn("ev_gmeet_1", ev_ids)
        self.assertIn("ev_zoom_1", ev_ids)
        self.assertNotIn("ev_other_user_1", ev_ids)

    def test_readonly_calendar_viewer_html_renders_and_escapes_script_tags(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            resp = asyncio.run(cal_routes.api_portfolio_sys05_readonly_calendar_viewer(theme="light"))

        self.assertEqual(resp.status_code, 200)
        body = resp.body.decode("utf-8")
        # 1:1 GlennBot Calendar Modal UI elements
        self.assertIn("Unified Schedule &amp; Appointments Calendar", body)
        self.assertIn("/static/css/style.css", body)
        self.assertIn('id="calendar-grid"', body)
        self.assertIn('id="gb-tooltip"', body)
        self.assertIn('id="day-modal"', body)
        self.assertIn("glennardtasico@gmail.com", body)
        self.assertIn("GLENNBOT_THEME_CHANGE", body)
        self.assertIn('var INITIAL_THEME = "light"', body)
        # Strictly Read-Only: must NOT include write/connect/cancel controls
        self.assertNotIn("openScheduleMeetingModal", body)
        self.assertNotIn("startCalendarOAuthPopup", body)
        self.assertNotIn("deleteComposioCalendarEvent", body)
        # Script closing tag inside event subject MUST be escaped so it cannot break out of inline JSON
        self.assertNotIn("</script>\"", body)
        self.assertIn("<\\/script>", body)

    def test_vapi_portfolio_config_exposes_calendar_viewer_urls(self):
        with patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE):
            cfg = vapi_routes._build_portfolio_vapi_showcase_status()

        self.assertTrue(cfg["calendar_connected"])
        self.assertEqual(cfg["calendar_host_email"], "glennardtasico@gmail.com")
        self.assertEqual(cfg["calendar_providers"], ["google_calendar", "zoom"])
        self.assertEqual(cfg["bubble_menu_urls"]["calendar_viewer"], "/api/v1/portfolio/calendar/viewer")
        self.assertEqual(cfg["bubble_menu_urls"]["calendar_json"], "/api/v1/portfolio/calendar/appointments")


if __name__ == "__main__":
    unittest.main()
