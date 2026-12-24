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
    def test_popout_profile_preserves_all_views_and_scripts_for_proxy_compatibility(self):
        for mode, tab in [
            ("", ""),
            ("comment_thread", ""),
            ("message_thread", ""),
            ("workspace_view", "scheduler"),
            ("workspace_view", "queue"),
            ("workspace_view", "calendar"),
            ("workspace_view", "contacts"),
        ]:
            prof = _resolve_popout_render_profile(mode, tab)
            self.assertFalse(prof["lean"])
            self.assertEqual(prof["views"], _ALL_DASHBOARD_VIEWS)
            self.assertEqual(prof["scripts"], _ALL_DASHBOARD_SCRIPTS)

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
            "/?popout_mode=workspace_view&tab=scheduler",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(status_html, 200)
        self.assertEqual(hdrs_html.get("content-encoding"), "gzip")
        raw_html = gzip.decompress(body_html)
        self.assertLess(len(body_html), len(raw_html) * 0.25)

    def test_popout_html_includes_all_views_so_cached_proxy_shell_works_for_every_tab(self):
        st, _, raw = _asgi_get("/?popout_mode=workspace_view&tab=scheduler")
        self.assertEqual(st, 200)
        html = raw.decode("utf-8")
        for view_id in ("view-scheduler", "view-queue", "view-calendar", "view-comments", "view-messages", "view-contacts"):
            self.assertIn(f'id="{view_id}"', html)
        self.assertIn("app_comments_inbox.js", html)
        self.assertIn("app_calendar_queue.js", html)
        self.assertIn("window.__GB_INITIAL_AUTH__", html)


if __name__ == "__main__":
    unittest.main()
