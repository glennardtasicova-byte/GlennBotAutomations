import asyncio
import gzip
import os
import sys
import unittest

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from main import app, _resolve_popout_render_profile, _ALL_DASHBOARD_VIEWS, _ALL_DASHBOARD_SCRIPTS


def _asgi_get(path_with_query: str, headers: dict = None):
    """Minimal zero-dependency ASGI GET helper returning (status, headers_dict, raw_bytes)."""
    path, _, query = path_with_query.partition("?")
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query.encode("latin-1"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 3000),
    }

    async def _run():
        status_holder = [500]
        resp_headers = {}
        body_chunks = []

        sent_request = False

        async def receive():
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(3600)
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status_holder[0] = message["status"]
                for hk, hv in message.get("headers", []):
                    resp_headers[hk.decode("latin-1").lower()] = hv.decode("latin-1")
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))

        await app(scope, receive, send)
        return status_holder[0], resp_headers, b"".join(body_chunks)

    return asyncio.run(_run())


class TestPopoutPerformanceOptimization(unittest.TestCase):
    def test_popout_profile_resolver_covers_all_lean_modes_and_full_fallback(self):
        full = _resolve_popout_render_profile("", "")
        self.assertFalse(full["lean"])
        self.assertEqual(full["views"], _ALL_DASHBOARD_VIEWS)
        self.assertEqual(full["scripts"], _ALL_DASHBOARD_SCRIPTS)

        unknown = _resolve_popout_render_profile("modal_popout", "")
        self.assertFalse(unknown["lean"])
        self.assertEqual(unknown["scripts"], _ALL_DASHBOARD_SCRIPTS)

        for mode, tab, expected_view in [
            ("comment_thread", "", "comments"),
            ("message_thread", "", "messages"),
            ("workspace_view", "scheduler", "scheduler"),
            ("workspace_view", "queue", "queue"),
            ("workspace_view", "calendar", "calendar"),
            ("workspace_view", "contacts", "contacts"),
        ]:
            prof = _resolve_popout_render_profile(mode, tab)
            self.assertTrue(prof["lean"], f"Expected lean profile for {mode}/{tab}")
            self.assertEqual(prof["views"], [expected_view])
            self.assertLess(len(prof["scripts"]), len(_ALL_DASHBOARD_SCRIPTS))
            self.assertIn("app_core", prof["scripts"])
            self.assertIn("app_files_sheets_sms", prof["scripts"])
            self.assertNotIn("app_automations", prof["scripts"])
            self.assertNotIn("app_spreadsheet_formulas", prof["scripts"])
            self.assertNotIn("app_vapi_calls", prof["scripts"])

    def test_gzip_compression_and_static_cache_headers(self):
        status_js, hdrs_js, body_js = _asgi_get(
            "/static/js/app_core.js?v=20261224_fastpopout",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(status_js, 200)
        self.assertEqual(hdrs_js.get("content-encoding"), "gzip")
        self.assertIn("max-age=604800", hdrs_js.get("cache-control", ""))
        raw_js = gzip.decompress(body_js)
        self.assertLess(len(body_js), len(raw_js) * 0.35)

        status_html, hdrs_html, body_html = _asgi_get(
            "/?popout_mode=comment_thread",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(status_html, 200)
        self.assertEqual(hdrs_html.get("content-encoding"), "gzip")
        raw_html = gzip.decompress(body_html)
        self.assertLess(len(body_html), len(raw_html) * 0.35)

    def test_lean_popouts_dramatically_reduce_html_and_script_payloads(self):
        st_full, _, raw_full = _asgi_get("/")
        self.assertEqual(st_full, 200)
        full_html = raw_full.decode("utf-8")
        self.assertIn('id="view-scheduler"', full_html)
        self.assertIn('id="view-automations"', full_html)
        self.assertIn("app_automations.js", full_html)
        self.assertIn("app_vapi_calls.js", full_html)
        self.assertIn("glennbot-login-gate-overlay", full_html)

        _, _, raw_comment = _asgi_get("/?popout_mode=comment_thread&record_id=test_1")
        comment_html = raw_comment.decode("utf-8")
        self.assertLess(len(comment_html), len(full_html) * 0.25)
        self.assertIn('id="view-comments"', comment_html)
        self.assertIn("window.__GB_INITIAL_AUTH__", comment_html)
        self.assertIn('id="gb-popout-window-bar"', comment_html)
        self.assertIn("app_comments_inbox.js", comment_html)
        self.assertNotIn("app_automations.js", comment_html)
        self.assertNotIn("app_spreadsheet_formulas.js", comment_html)
        self.assertNotIn("glennbot-login-gate-overlay", comment_html)

        _, _, raw_msg = _asgi_get("/?popout_mode=message_thread&platform=facebook")
        msg_html = raw_msg.decode("utf-8")
        self.assertLess(len(msg_html), len(full_html) * 0.25)
        self.assertIn('id="view-messages"', msg_html)
        self.assertIn('id="gb-messages-delete-confirm-modal"', msg_html)
        self.assertNotIn("app_automations.js", msg_html)

        _, _, raw_sched = _asgi_get("/?popout_mode=workspace_view&tab=scheduler")
        sched_html = raw_sched.decode("utf-8")
        self.assertLess(len(sched_html), len(full_html) * 0.25)
        self.assertIn('id="view-scheduler"', sched_html)
        self.assertIn("app_post_media.js", sched_html)
        self.assertNotIn("app_comments_inbox.js", sched_html)
        self.assertNotIn("app_automations.js", sched_html)

        _, _, raw_cal = _asgi_get("/?popout_mode=workspace_view&tab=calendar")
        cal_html = raw_cal.decode("utf-8")
        self.assertLess(len(cal_html), len(full_html) * 0.5)
        self.assertIn('id="view-calendar"', cal_html)
        self.assertIn("app_calendar_queue.js", cal_html)
        self.assertNotIn("app_automations.js", cal_html)


if __name__ == "__main__":
    unittest.main()
