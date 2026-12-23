import pathlib
import unittest
from unittest.mock import MagicMock, patch

from routers import calendar_sync_routes as cal_routes


class TestCalendarMultiAccountSupport(unittest.TestCase):
    def setUp(self):
        self._orig_state = {
            "accounts": list(cal_routes.CALENDAR_HUB_STATE.get("accounts") or []),
            "events": list(cal_routes.CALENDAR_HUB_STATE.get("events") or []),
            "deleted_external_ids": set(cal_routes.CALENDAR_HUB_STATE.get("deleted_external_ids") or set()),
            "loaded_from_cloud": cal_routes.CALENDAR_HUB_STATE.get("loaded_from_cloud"),
            "last_live_sync_ts": cal_routes.CALENDAR_HUB_STATE.get("last_live_sync_ts"),
            "zoom_list_sync_ts_by_acc": dict(cal_routes.CALENDAR_HUB_STATE.get("zoom_list_sync_ts_by_acc") or {}),
            "zoom_list_rate_limit_until_by_acc": dict(
                cal_routes.CALENDAR_HUB_STATE.get("zoom_list_rate_limit_until_by_acc") or {}
            ),
            "zoom_indiv_sync_ts_by_acc": dict(cal_routes.CALENDAR_HUB_STATE.get("zoom_indiv_sync_ts_by_acc") or {}),
        }
        cal_routes.CALENDAR_HUB_STATE["accounts"] = []
        cal_routes.CALENDAR_HUB_STATE["events"] = []
        cal_routes.CALENDAR_HUB_STATE["deleted_external_ids"] = set()
        cal_routes.CALENDAR_HUB_STATE["loaded_from_cloud"] = True
        cal_routes.CALENDAR_HUB_STATE["last_live_sync_ts"] = 0.0
        cal_routes.CALENDAR_HUB_STATE["zoom_list_sync_ts_by_acc"] = {}
        cal_routes.CALENDAR_HUB_STATE["zoom_list_rate_limit_until_by_acc"] = {}
        cal_routes.CALENDAR_HUB_STATE["zoom_indiv_sync_ts_by_acc"] = {}

    def tearDown(self):
        for k, v in self._orig_state.items():
            cal_routes.CALENDAR_HUB_STATE[k] = v

    def test_upsert_allows_multiple_distinct_accounts_per_platform_and_dedups_same_email(self):
        with patch.object(cal_routes, "_ensure_calendar_hub_tables", return_value=None):
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_gcal_1",
                    "provider": "google_calendar",
                    "toolkit_slug": "googlecalendar",
                    "email_address": "glennardtasico@gmail.com",
                    "display_name": "Glennard Personal",
                    "composio_connection_id": "conn_gcal_1",
                    "composio_entity_id": "glennbot_cal_google_calendar_1001",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_gcal_2",
                    "provider": "google_calendar",
                    "toolkit_slug": "googlecalendar",
                    "email_address": "work.glennard@company.com",
                    "display_name": "Glennard Work",
                    "composio_connection_id": "conn_gcal_2",
                    "composio_entity_id": "glennbot_cal_google_calendar_1002",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_zoom_1",
                    "provider": "zoom",
                    "toolkit_slug": "zoom",
                    "email_address": "glennardtasico@gmail.com",
                    "display_name": "Zoom Main",
                    "composio_connection_id": "conn_zoom_1",
                    "composio_entity_id": "glennbot_cal_zoom_2001",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_zoom_2",
                    "provider": "zoom",
                    "toolkit_slug": "zoom",
                    "email_address": "sales@agency.io",
                    "display_name": "Zoom Sales",
                    "composio_connection_id": "conn_zoom_2",
                    "composio_entity_id": "glennbot_cal_zoom_2002",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_ms_1",
                    "provider": "outlook_calendar",
                    "toolkit_slug": "outlook",
                    "email_address": "glennard@outlook.com",
                    "display_name": "Outlook 1",
                    "composio_connection_id": "conn_ms_1",
                    "composio_entity_id": "glennbot_cal_outlook_3001",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_ms_2",
                    "provider": "outlook_calendar",
                    "toolkit_slug": "outlook",
                    "email_address": "team@company.onmicrosoft.com",
                    "display_name": "Teams Work",
                    "composio_connection_id": "conn_ms_2",
                    "composio_entity_id": "glennbot_cal_outlook_3002",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )

            # Re-authenticating the SAME email on Google Calendar replaces only that matching row
            cal_routes._upsert_calendar_account_in_db(
                {
                    "id": "cal_gcal_2_renewed",
                    "provider": "google_calendar",
                    "toolkit_slug": "googlecalendar",
                    "email_address": "work.glennard@company.com",
                    "display_name": "Glennard Work Renewed",
                    "composio_connection_id": "conn_gcal_2_new",
                    "composio_entity_id": "glennbot_cal_google_calendar_1003",
                    "status": "ACTIVE",
                },
                sync_cloud=False,
            )

        accs = cal_routes.CALENDAR_HUB_STATE["accounts"]
        gcal_emails = sorted(a["email_address"] for a in accs if a["provider"] == "google_calendar")
        zoom_emails = sorted(a["email_address"] for a in accs if a["provider"] == "zoom")
        ms_emails = sorted(a["email_address"] for a in accs if a["provider"] == "outlook_calendar")

        self.assertEqual(gcal_emails, ["glennardtasico@gmail.com", "work.glennard@company.com"])
        self.assertEqual(zoom_emails, ["glennardtasico@gmail.com", "sales@agency.io"])
        self.assertEqual(ms_emails, ["glennard@outlook.com", "team@company.onmicrosoft.com"])
        gcal_ids = {a["id"] for a in accs if a["provider"] == "google_calendar"}
        self.assertIn("cal_gcal_1", gcal_ids)
        self.assertIn("cal_gcal_2_renewed", gcal_ids)
        self.assertNotIn("cal_gcal_2", gcal_ids)

    def test_discover_composio_accounts_retains_multiple_accounts_per_platform(self):
        fake_items = [
            {
                "id": "conn_g1",
                "status": "ACTIVE",
                "toolkit": {"slug": "googlecalendar"},
                "user_id": "glennbot_cal_google_calendar_101",
                "created_at": "2026-12-20T08:00:00Z",
            },
            {
                "id": "conn_g2",
                "status": "ACTIVE",
                "toolkit": {"slug": "googlecalendar"},
                "user_id": "glennbot_cal_google_calendar_102",
                "created_at": "2026-12-21T08:00:00Z",
            },
            {
                # Older duplicate connection for the same Google email should be skipped
                "id": "conn_g2_old",
                "status": "ACTIVE",
                "toolkit": {"slug": "googlecalendar"},
                "user_id": "glennbot_cal_google_calendar_100",
                "created_at": "2026-12-19T08:00:00Z",
            },
            {
                "id": "conn_z1",
                "status": "ACTIVE",
                "toolkit": {"slug": "zoom"},
                "user_id": "glennbot_cal_zoom_201",
                "created_at": "2026-12-20T09:00:00Z",
            },
            {
                "id": "conn_z2",
                "status": "ACTIVE",
                "toolkit": {"slug": "zoom"},
                "user_id": "glennbot_cal_zoom_202",
                "created_at": "2026-12-21T09:00:00Z",
            },
            {
                "id": "conn_o1",
                "status": "ACTIVE",
                "toolkit": {"slug": "outlook"},
                "user_id": "glennbot_cal_outlook_301",
                "created_at": "2026-12-20T10:00:00Z",
            },
            {
                "id": "conn_o2",
                "status": "ACTIVE",
                "toolkit": {"slug": "outlook"},
                "user_id": "glennbot_cal_outlook_302",
                "created_at": "2026-12-21T10:00:00Z",
            },
        ]
        email_map = {
            "conn_g1": ("glennardtasico@gmail.com", "Glennard"),
            "conn_g2": ("ops@agency.com", "Agency Ops"),
            "conn_g2_old": ("ops@agency.com", "Agency Ops Old"),
            "conn_z1": ("glennardtasico@gmail.com", "Zoom Main"),
            "conn_z2": ("zoom.team@agency.com", "Zoom Team"),
            "conn_o1": ("glennard@outlook.com", "Outlook Main"),
            "conn_o2": ("teams@agency.com", "Teams Agency"),
        }

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"items": fake_items}

        with (
            patch.object(cal_routes, "_load_calendar_hub_state", return_value=cal_routes.CALENDAR_HUB_STATE),
            patch.object(cal_routes, "_prune_deprecated_or_placeholder_calendar_accounts", return_value=None),
            patch.object(cal_routes, "_ensure_calendar_hub_tables", return_value=None),
            patch.object(cal_routes.HTTP_SESSION, "get", return_value=mock_resp),
            patch.object(
                cal_routes,
                "_resolve_real_email_for_calendar_toolkit",
                side_effect=lambda tk, cid, eid, item: email_map[cid],
            ),
            patch.object(cal_routes, "db_engine") as mock_db,
        ):
            mock_db.begin.return_value.__enter__.return_value = MagicMock()
            discovered = cal_routes._discover_composio_calendar_accounts()

        by_prov = {}
        for a in discovered:
            by_prov.setdefault(a["provider"], []).append((a["email_address"], a["composio_connection_id"]))

        self.assertEqual(
            sorted(by_prov.get("google_calendar", [])),
            [("glennardtasico@gmail.com", "conn_g1"), ("ops@agency.com", "conn_g2")],
        )
        self.assertEqual(
            sorted(by_prov.get("zoom", [])),
            [("glennardtasico@gmail.com", "conn_z1"), ("zoom.team@agency.com", "conn_z2")],
        )
        self.assertEqual(
            sorted(by_prov.get("outlook_calendar", [])),
            [("glennard@outlook.com", "conn_o1"), ("teams@agency.com", "conn_o2")],
        )

    def test_sync_isolates_deletions_and_zoom_timers_strictly_per_account_id(self):
        cal_routes.CALENDAR_HUB_STATE["accounts"] = [
            {
                "id": "cal_gcal_a",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennardtasico@gmail.com",
                "composio_connection_id": "conn_gcal_a",
                "composio_entity_id": "glennbot_cal_google_calendar_a",
                "status": "ACTIVE",
            },
            {
                "id": "cal_gcal_b",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "work@company.com",
                "composio_connection_id": "conn_gcal_b",
                "composio_entity_id": "glennbot_cal_google_calendar_b",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_a",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "glennardtasico@gmail.com",
                "composio_connection_id": "conn_zoom_a",
                "composio_entity_id": "glennbot_cal_zoom_a",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_b",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "sales@company.com",
                "composio_connection_id": "conn_zoom_b",
                "composio_entity_id": "glennbot_cal_zoom_b",
                "status": "ACTIVE",
            },
            {
                "id": "cal_ms_a",
                "provider": "outlook_calendar",
                "toolkit_slug": "outlook",
                "email_address": "glennard@outlook.com",
                "composio_connection_id": "conn_ms_a",
                "composio_entity_id": "glennbot_cal_outlook_a",
                "status": "ACTIVE",
            },
            {
                "id": "cal_ms_b",
                "provider": "outlook_calendar",
                "toolkit_slug": "outlook",
                "email_address": "teams@company.onmicrosoft.com",
                "composio_connection_id": "conn_ms_b",
                "composio_entity_id": "glennbot_cal_outlook_b",
                "status": "ACTIVE",
            },
        ]

        # Seed a stale event on cal_gcal_a and cal_ms_a that should be removed, while account B events stay untouched
        cal_routes.CALENDAR_HUB_STATE["events"] = [
            {
                "id": cal_routes._make_calendar_event_pk("google_calendar", "cal_gcal_a", "g_stale_1"),
                "external_event_id": "g_stale_1",
                "account_id": "cal_gcal_a",
                "provider": "google_calendar",
                "email_address": "glennardtasico@gmail.com",
                "subject": "Deleted From Google A",
                "start_iso": "2026-12-24T09:00:00+08:00",
                "end_iso": "2026-12-24T10:00:00+08:00",
                "timezone": "Asia/Manila",
            },
            {
                "id": cal_routes._make_calendar_event_pk("outlook_calendar", "cal_ms_a", "ms_stale_1"),
                "external_event_id": "ms_stale_1",
                "account_id": "cal_ms_a",
                "provider": "outlook_calendar",
                "email_address": "glennard@outlook.com",
                "subject": "Deleted From Outlook A",
                "start_iso": "2026-12-24T16:00:00+08:00",
                "end_iso": "2026-12-24T17:00:00+08:00",
                "timezone": "Asia/Manila",
            },
        ]

        zoom_calls = []

        def fake_composio_exec(tool_slug, conn_id, entity_id, args):
            if tool_slug == "GOOGLECALENDAR_EVENTS_LIST":
                if conn_id == "conn_gcal_a":
                    return {
                        "successful": True,
                        "data": {
                            "items": [
                                {
                                    "id": "g_live_a",
                                    "summary": "Live Meeting on Google A",
                                    "start": {"dateTime": "2026-12-24T11:00:00+08:00", "timeZone": "Asia/Manila"},
                                    "end": {"dateTime": "2026-12-24T12:00:00+08:00", "timeZone": "Asia/Manila"},
                                    "hangoutLink": "https://meet.google.com/aaa-bbbb-ccc",
                                }
                            ]
                        },
                    }
                if conn_id == "conn_gcal_b":
                    return {
                        "successful": True,
                        "data": {
                            "items": [
                                {
                                    "id": "g_live_b",
                                    "summary": "Live Meeting on Google B",
                                    "start": {"dateTime": "2026-12-25T14:00:00+08:00", "timeZone": "Asia/Manila"},
                                    "end": {"dateTime": "2026-12-25T15:00:00+08:00", "timeZone": "Asia/Manila"},
                                    "hangoutLink": "https://meet.google.com/ddd-eeee-fff",
                                }
                            ]
                        },
                    }
            if tool_slug == "OUTLOOK_OUTLOOK_LIST_EVENTS":
                if conn_id == "conn_ms_a":
                    return {
                        "successful": True,
                        "data": {
                            "value": [
                                {
                                    "id": "ms_live_a",
                                    "subject": "Live Teams Meeting A",
                                    "start": {"dateTime": "2026-12-25T09:00:00", "timeZone": "Asia/Manila"},
                                    "end": {"dateTime": "2026-12-25T10:00:00", "timeZone": "Asia/Manila"},
                                    "isOnlineMeeting": True,
                                    "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/a"},
                                }
                            ]
                        },
                    }
                if conn_id == "conn_ms_b":
                    return {
                        "successful": True,
                        "data": {
                            "value": [
                                {
                                    "id": "ms_live_b",
                                    "subject": "Live Teams Meeting B",
                                    "start": {"dateTime": "2026-12-25T11:00:00", "timeZone": "Asia/Manila"},
                                    "end": {"dateTime": "2026-12-25T12:00:00", "timeZone": "Asia/Manila"},
                                    "isOnlineMeeting": True,
                                    "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/b"},
                                }
                            ]
                        },
                    }
            if tool_slug == "ZOOM_LIST_MEETINGS":
                zoom_calls.append(conn_id)
                if conn_id == "conn_zoom_a":
                    return {
                        "successful": True,
                        "data": {
                            "meetings": [
                                {
                                    "id": 111222333,
                                    "topic": "Zoom Account A Call",
                                    "start_time": "2026-12-26T09:00:00Z",
                                    "duration": 30,
                                    "timezone": "Asia/Manila",
                                    "join_url": "https://us02web.zoom.us/j/111222333",
                                    "host_email": "glennardtasico@gmail.com",
                                }
                            ]
                        },
                    }
                if conn_id == "conn_zoom_b":
                    return {
                        "successful": True,
                        "data": {
                            "meetings": [
                                {
                                    "id": 444555666,
                                    "topic": "Zoom Account B Call",
                                    "start_time": "2026-12-26T13:00:00Z",
                                    "duration": 45,
                                    "timezone": "Asia/Manila",
                                    "join_url": "https://us02web.zoom.us/j/444555666",
                                    "host_email": "sales@company.com",
                                }
                            ]
                        },
                    }
            return {"successful": False, "data": {}}

        with (
            patch.object(cal_routes, "_ensure_calendar_hub_tables", return_value=None),
            patch.object(cal_routes, "_composio_execute_tool", side_effect=fake_composio_exec),
            patch.object(cal_routes, "_remove_calendar_event_ids_from_db", side_effect=lambda ids: cal_routes.CALENDAR_HUB_STATE.__setitem__(
                "events", [e for e in cal_routes.CALENDAR_HUB_STATE["events"] if e.get("id") not in set(ids)]
            )),
        ):
            cal_routes._sync_external_composio_calendar_events(month=12, year=2026)

        # Both Zoom accounts MUST have been polled independently!
        self.assertEqual(zoom_calls, ["conn_zoom_a", "conn_zoom_b"])
        self.assertIn("cal_zoom_a", cal_routes.CALENDAR_HUB_STATE["zoom_list_sync_ts_by_acc"])
        self.assertIn("cal_zoom_b", cal_routes.CALENDAR_HUB_STATE["zoom_list_sync_ts_by_acc"])

        # All 6 live events across 2 Google + 2 Outlook + 2 Zoom accounts must coexist, and only stale events removed
        evs = cal_routes.CALENDAR_HUB_STATE["events"]
        ext_pairs = sorted((e["account_id"], e["external_event_id"]) for e in evs)
        self.assertEqual(
            ext_pairs,
            [
                ("cal_gcal_a", "g_live_a"),
                ("cal_gcal_b", "g_live_b"),
                ("cal_ms_a", "ms_live_a"),
                ("cal_ms_b", "ms_live_b"),
                ("cal_zoom_a", "111222333"),
                ("cal_zoom_b", "444555666"),
            ],
        )

    def test_portfolio_sys05_remains_locked_to_host_emails_with_multi_accounts(self):
        cal_routes.CALENDAR_HUB_STATE["last_live_sync_ts"] = 9999999999.0
        cal_routes.CALENDAR_HUB_STATE["accounts"] = [
            {
                "id": "cal_gcal_demo_va",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennard.tasico.va@gmail.com",
                "composio_entity_id": "glennbot_cal_google_calendar_demo_va",
                "status": "ACTIVE",
            },
            {
                "id": "cal_gcal_host",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "glennardtasico@gmail.com",
                "composio_entity_id": "glennbot_cal_google_calendar_host",
                "status": "ACTIVE",
            },
            {
                "id": "cal_gcal_extra",
                "provider": "google_calendar",
                "toolkit_slug": "googlecalendar",
                "email_address": "second.work@agency.com",
                "composio_entity_id": "glennbot_cal_google_calendar_extra",
                "status": "ACTIVE",
            },
            {
                "id": "cal_zoom_extra",
                "provider": "zoom",
                "toolkit_slug": "zoom",
                "email_address": "second.zoom@agency.com",
                "composio_entity_id": "glennbot_cal_zoom_extra",
                "status": "ACTIVE",
            },
        ]
        cal_routes.CALENDAR_HUB_STATE["events"] = [
            {
                "id": "ev_demo_va",
                "account_id": "cal_gcal_demo_va",
                "provider": "google_calendar",
                "email_address": "glennard.tasico.va@gmail.com",
                "subject": "SYS-05 Demo Slot",
                "start_iso": "2026-12-24T09:00:00+08:00",
                "end_iso": "2026-12-24T10:00:00+08:00",
                "meeting_platform": "google_meet",
                "status": "confirmed",
            },
            {
                "id": "ev_host",
                "account_id": "cal_gcal_host",
                "provider": "google_calendar",
                "email_address": "glennardtasico@gmail.com",
                "subject": "Real Client Audit: Private Name",
                "start_iso": "2026-12-24T10:00:00+08:00",
                "end_iso": "2026-12-24T10:15:00+08:00",
                "meeting_platform": "google_meet",
                "status": "confirmed",
            },
            {
                "id": "ev_extra_gcal",
                "account_id": "cal_gcal_extra",
                "provider": "google_calendar",
                "email_address": "second.work@agency.com",
                "subject": "Private Secondary Google Account Event",
                "start_iso": "2026-12-24T13:00:00+08:00",
                "end_iso": "2026-12-24T14:00:00+08:00",
                "meeting_platform": "google_meet",
                "status": "confirmed",
            },
            {
                "id": "ev_extra_zoom",
                "account_id": "cal_zoom_extra",
                "provider": "zoom",
                "email_address": "second.zoom@agency.com",
                "subject": "Private Secondary Zoom Event",
                "start_iso": "2026-12-24T15:00:00+08:00",
                "end_iso": "2026-12-24T16:00:00+08:00",
                "meeting_platform": "zoom",
                "status": "confirmed",
            },
        ]

        with patch.object(cal_routes, "_sync_external_composio_calendar_events", return_value=None):
            demo_payload = cal_routes._build_portfolio_sys05_calendar_payload_sync()
            live_payload = cal_routes._build_portfolio_live_audit_calendar_payload_sync()

        # SYS-05 Demo strictly locked to glennard.tasico.va@gmail.com
        self.assertEqual(len(demo_payload["events"]), 1)
        self.assertEqual(demo_payload["events"][0]["subject"], "SYS-05 Demo Slot")
        self.assertEqual(demo_payload["host_email"], "glennard.tasico.va@gmail.com")

        # CTA Live Audit strictly locked to glennardtasico@gmail.com with client PII masked
        self.assertEqual(len(live_payload["events"]), 1)
        self.assertEqual(live_payload["host_email"], "glennardtasico@gmail.com")
        self.assertEqual(live_payload["events"][0]["subject"], "Reserved 15-Min Audit • Google Meet")
        self.assertNotIn("Private Name", str(live_payload))

    def test_schedule_modal_template_and_js_contain_multi_account_picker(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        modal_html = (root / "templates" / "partials" / "modals_meetings_email_crm_sms.html").read_text(encoding="utf-8")
        cal_js = (root / "static" / "js" / "app_calendar_queue.js").read_text(encoding="utf-8")

        self.assertIn('id="sched-cal-account-select"', modal_html)
        self.assertIn('onchange="onScheduleMeetingAccountSelectChange()"', modal_html)
        self.assertIn('id="sched-cal-add-another-btn"', modal_html)
        self.assertIn("function onScheduleMeetingAccountSelectChange()", cal_js)
        self.assertIn("matchedAccounts", cal_js)
        self.assertIn("glennbot_cal_oauth_${provider}_${Date.now()}", cal_js)


if __name__ == "__main__":
    unittest.main()
