import os
import sys
import unittest

os.environ["GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC"] = "1"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import main as app_main
from tests.test_rbac_3tier_isolation import MiniASGIClient


class TestLogoutHardReload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = MiniASGIClient(app_main.app)

    def test_01_logout_returns_clear_site_data_and_no_cache_headers(self):
        resp = self.client.post("/api/auth/logout")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body.get("status"), "success")
        self.assertTrue(body.get("hard_reload_recommended"))

        headers = {k.lower(): v for k, v in resp.headers.items()}
        csd = headers.get("clear-site-data", "")
        self.assertIn('"cache"', csd)
        self.assertIn('"cookies"', csd)
        self.assertIn('"storage"', csd)

        cc = headers.get("cache-control", "")
        self.assertIn("no-store", cc)
        self.assertIn("no-cache", cc)
        self.assertEqual(headers.get("pragma"), "no-cache")
        self.assertEqual(headers.get("expires"), "0")

    def test_02_home_hard_reload_busts_static_assets_and_sanitizes_input(self):
        # Normal request should NOT include _hr_ suffix
        normal = self.client.get("/")
        self.assertEqual(normal.status_code, 200)
        normal_headers = {k.lower(): v for k, v in normal.headers.items()}
        self.assertIn("no-store", normal_headers.get("cache-control", ""))
        self.assertNotIn("_hr_", normal.text)
        self.assertIn("app_files_sheets_sms.js?v=20261229_skeleton_handoff_v1", normal.text)

        # Hard-reload request appends sanitized _hr_<ts> to all CSS/JS assets
        hr = self.client.get('/?_hard_reload=1766899999000"><script>alert(1)</script>')
        self.assertEqual(hr.status_code, 200)
        hr_headers = {k.lower(): v for k, v in hr.headers.items()}
        self.assertIn("no-store", hr_headers.get("cache-control", ""))
        self.assertEqual(hr_headers.get("pragma"), "no-cache")
        self.assertIn("style.css?v=20261229_skeleton_handoff_v1_hr_1766899999000scriptalert", hr.text)
        self.assertIn("app_files_sheets_sms.js?v=20261229_skeleton_handoff_v1_hr_1766899999000scriptalert", hr.text)
        self.assertNotIn("<script>alert(1)</script>", hr.text)

    def test_03_hard_reloaded_static_asset_sets_no_store_cache_control(self):
        import asyncio
        from starlette.requests import Request
        from starlette.responses import PlainTextResponse

        async def _check(qs: bytes):
            scope = {
                "type": "http",
                "method": "GET",
                "path": "/static/js/app_files_sheets_sms.js",
                "query_string": qs,
                "headers": [],
            }
            req = Request(scope)

            async def _fake_next(_r):
                return PlainTextResponse("ok", status_code=200)

            return await app_main._dynamic_origin_auto_detect_middleware(req, _fake_next)

        hr_resp = asyncio.run(_check(b"v=20261227_hard_logout_v1_hr_123456"))
        self.assertIn("no-store", hr_resp.headers.get("cache-control", ""))

        normal_resp = asyncio.run(_check(b"v=20261227_hard_logout_v1"))
        self.assertIn("max-age=604800", normal_resp.headers.get("cache-control", ""))

        js_path = os.path.join(ROOT_DIR, "static", "js", "app_files_sheets_sms.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js_src = f.read()
        self.assertIn("_clearAllClientBrowserCachesForLogout", js_src)
        self.assertIn("window.location.replace(hardReloadUrl)", js_src)
        self.assertIn("localStorage.clear()", js_src)
        self.assertIn("sessionStorage.clear()", js_src)


if __name__ == "__main__":
    unittest.main()
