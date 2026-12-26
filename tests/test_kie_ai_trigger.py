import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from services.kie_ai_service import (
    DEFAULT_KIE_KITTEN_COUPLE_PROMPT,
    KIE_KITTEN_TRIGGER_EVENT,
    KIE_KITTEN_WORKFLOW_CANONICAL_SLOT,
    KIE_KITTEN_WORKFLOW_FILENAME,
    build_kie_veo_extend_payload,
    build_kie_veo_generate_payload,
    estimate_kie_veo_plan,
    kie_create_veo_video_sync,
    kie_extend_sequence_sync,
    kie_get_account_sync,
    kie_wait_for_task_sync,
    parse_kie_record_info,
)


class _DummyResp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.content = self.text.encode("utf-8")

    def json(self):
        return self._payload


class TestKieAiServiceAndWorkflow(unittest.TestCase):
    def test_env_example_has_empty_kie_key_and_no_hardcoded_secret(self):
        env_ex_path = os.path.join(ROOT_DIR, ".env.example")
        with open(env_ex_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("KIE_AI_API_KEY=\n", content)
        self.assertIn("MAGIC_HOUR_API_KEY=", content)
        # Ensure user's raw key is NEVER stored in .env.example or workflow JSON
        wf_path = os.path.join(ROOT_DIR, KIE_KITTEN_WORKFLOW_FILENAME)
        with open(wf_path, "r", encoding="utf-8") as wf:
            wf_raw = wf.read()
        self.assertNotIn("3d2890883c5b63873603a939387d5069", content)
        self.assertNotIn("3d2890883c5b63873603a939387d5069", wf_raw)

    def test_estimate_kie_veo_plan_720p_and_1080p(self):
        p8 = estimate_kie_veo_plan("veo3_lite", "720p", 8, "9:16")
        self.assertEqual(p8["segments"], 1)
        self.assertEqual(p8["extend_steps"], 0)
        self.assertEqual(p8["target_duration_seconds"], 8)
        self.assertEqual(p8["estimated_credits"], 30)

        p16 = estimate_kie_veo_plan("veo3_lite", "720p", 16, "9:16")
        self.assertEqual(p16["segments"], 2)
        self.assertEqual(p16["extend_steps"], 1)
        self.assertEqual(p16["target_duration_seconds"], 16)
        self.assertEqual(p16["estimated_credits"], 60)
        self.assertLessEqual(p16["estimated_credits"], 80)  # Fits inside 80 free credits!

        p24 = estimate_kie_veo_plan("veo3_lite", "720p", 24, "9:16")
        self.assertEqual(p24["segments"], 3)
        self.assertEqual(p24["extend_steps"], 2)
        self.assertEqual(p24["estimated_credits"], 90)

        p16_1080 = estimate_kie_veo_plan("veo3_lite", "1080p", 16, "16:9")
        self.assertEqual(p16_1080["estimated_credits"], 65)
        self.assertEqual(p16_1080["aspect_ratio"], "16:9")

    def test_build_kie_veo_generate_and_extend_payloads(self):
        gen_payload = build_kie_veo_generate_payload(
            prompt="Two tiny fluffy kittens arguing over a salmon treat",
            model="veo3_lite",
            resolution="720p",
            aspect_ratio="9:16",
        )
        self.assertEqual(gen_payload["model"], "veo-3-1")
        self.assertEqual(gen_payload["input"]["model"], "veo3_lite")
        self.assertEqual(gen_payload["input"]["resolution"], "720p")
        self.assertEqual(gen_payload["input"]["aspect_ratio"], "9:16")
        self.assertEqual(gen_payload["input"]["generation_type"], "TEXT_2_VIDEO")

        ext_payload = build_kie_veo_extend_payload(
            task_id="veo_task_abc123",
            prompt="The orange kitten flops dramatically on his back",
            extend_tier="lite",
        )
        self.assertEqual(ext_payload["model"], "veo/extend")
        self.assertEqual(ext_payload["input"]["task_id"], "veo_task_abc123")
        self.assertEqual(ext_payload["input"]["model"], "lite")

    def test_parse_kie_record_info_states_and_full_result_urls(self):
        # 1. Generating state
        p_gen = parse_kie_record_info({
            "code": 200,
            "msg": "success",
            "data": {"taskId": "t1", "state": "generating", "resultJson": ""},
        }, task_id="t1")
        self.assertEqual(p_gen["status"], "success")
        self.assertFalse(p_gen["complete"])
        self.assertFalse(p_gen["failed"])

        # 2. Success state with stringified resultJson + fullResultUrls
        p_ok = parse_kie_record_info({
            "code": 200,
            "msg": "success",
            "data": {
                "taskId": "t2",
                "state": "success",
                "resultJson": json.dumps({
                    "resultUrls": ["https://cdn.kie.ai/part2_only.mp4"],
                    "fullResultUrls": ["https://cdn.kie.ai/full_16s_stitched.mp4"],
                }),
            },
        }, task_id="t2")
        self.assertTrue(p_ok["complete"])
        self.assertTrue(p_ok["has_full_stitched"])
        self.assertEqual(p_ok["video_url"], "https://cdn.kie.ai/full_16s_stitched.mp4")

        # 3. Success state with only resultUrls (no fullResultUrls)
        p_partial = parse_kie_record_info({
            "code": 200,
            "msg": "success",
            "data": {
                "taskId": "t3",
                "state": "success",
                "resultJson": json.dumps({"resultUrls": ["https://cdn.kie.ai/part2_clip.mp4"]}),
            },
        }, task_id="t3")
        self.assertTrue(p_partial["complete"])
        self.assertFalse(p_partial["has_full_stitched"])
        self.assertEqual(p_partial["video_url"], "https://cdn.kie.ai/part2_clip.mp4")

        # 4. Failed state
        p_fail = parse_kie_record_info({
            "code": 200,
            "msg": "success",
            "data": {"taskId": "t4", "state": "fail", "failMsg": "Content policy triggered"},
        }, task_id="t4")
        self.assertTrue(p_fail["failed"])
        self.assertIn("Content policy", p_fail["error_message"])

        # 5. API code != 200 inside HTTP 200 body
        p_err = parse_kie_record_info({"code": 402, "msg": "Insufficient credits"}, task_id="t5")
        self.assertEqual(p_err["status"], "error")
        self.assertEqual(p_err["kie_code"], 402)

    def test_kie_live_client_wrappers_with_mocked_http(self):
        with patch.dict(os.environ, {"KIE_AI_API_KEY": "test_kie_key_ephemeral"}), \
             patch("services.kie_ai_service.HTTP_SESSION") as mock_http:
            mock_http.get.return_value = _DummyResp(200, {"code": 200, "msg": "success", "data": 80})
            acct = kie_get_account_sync()
            self.assertEqual(acct["status"], "success")
            self.assertEqual(acct["credits"], 80)

            mock_http.post.return_value = _DummyResp(200, {"code": 200, "msg": "success", "data": {"taskId": "kie_t_001"}})
            created = kie_create_veo_video_sync({"prompt": DEFAULT_KIE_KITTEN_COUPLE_PROMPT, "resolution": "720p"})
            self.assertEqual(created["status"], "success")
            self.assertEqual(created["task_id"], "kie_t_001")

            # Wait video with previous_video_url and NO fullResultUrls -> needs_ffmpeg_stitch=True
            mock_http.get.return_value = _DummyResp(200, {
                "code": 200,
                "msg": "success",
                "data": {
                    "taskId": "kie_t_002",
                    "state": "success",
                    "resultJson": json.dumps({"resultUrls": ["https://cdn.kie.ai/part2.mp4"]}),
                },
            })
            waited = kie_wait_for_task_sync({
                "task_id": "kie_t_002",
                "previous_video_url": "https://cdn.kie.ai/part1.mp4",
                "poll_interval_seconds": 2,
                "max_wait_seconds": 30,
            })
            self.assertEqual(waited["status"], "success")
            self.assertTrue(waited["needs_ffmpeg_stitch"])
            self.assertEqual(waited["clip_urls"], ["https://cdn.kie.ai/part1.mp4", "https://cdn.kie.ai/part2.mp4"])

            # Extend sequence returning fullResultUrls -> needs_ffmpeg_stitch=False
            mock_http.post.return_value = _DummyResp(200, {"code": 200, "msg": "success", "data": {"taskId": "kie_t_ext_1"}})
            mock_http.get.return_value = _DummyResp(200, {
                "code": 200,
                "msg": "success",
                "data": {
                    "taskId": "kie_t_ext_1",
                    "state": "success",
                    "resultJson": json.dumps({
                        "resultUrls": ["https://cdn.kie.ai/ext_only.mp4"],
                        "fullResultUrls": ["https://cdn.kie.ai/full_16s.mp4"],
                    }),
                },
            })
            ext_seq = kie_extend_sequence_sync({
                "task_id": "kie_t_001",
                "previous_video_url": "https://cdn.kie.ai/part1.mp4",
                "extend_prompts": ["Part 2 funny comeback"],
                "poll_interval_seconds": 2,
                "max_wait_seconds": 30,
            })
            self.assertEqual(ext_seq["status"], "success")
            self.assertEqual(ext_seq["total_duration_seconds"], 16)
            self.assertTrue(ext_seq["has_full_stitched"])
            self.assertFalse(ext_seq["needs_ffmpeg_stitch"])
            self.assertEqual(ext_seq["video_url"], "https://cdn.kie.ai/full_16s.mp4")

    def test_pure_json_workflow_structure_and_autodetect(self):
        from routers.automations_routes import _canonical_automation_slot
        from routers.internal_api_routes import _analyze_n8n_workflow_json

        wf_path = os.path.join(ROOT_DIR, KIE_KITTEN_WORKFLOW_FILENAME)
        self.assertTrue(os.path.isfile(wf_path))
        with open(wf_path, "r", encoding="utf-8") as f:
            wf = json.load(f)

        self.assertIn("nodes", wf)
        self.assertIn("connections", wf)
        self.assertEqual(wf.get("meta", {}).get("glennbot_canonical_slot"), KIE_KITTEN_WORKFLOW_CANONICAL_SLOT)
        self.assertEqual(wf.get("meta", {}).get("glennbot_trigger_event"), KIE_KITTEN_TRIGGER_EVENT)

        analysis = _analyze_n8n_workflow_json(wf)
        self.assertTrue(analysis["events"].get(KIE_KITTEN_TRIGGER_EVENT), "Webhook path must auto-detect trigger.kie_kitten_video")
        self.assertFalse(analysis["events"].get("trigger.asmr_video"), "Must not collide with trigger.asmr_video")
        self.assertEqual(_canonical_automation_slot({"workflow_json": wf}), KIE_KITTEN_WORKFLOW_CANONICAL_SLOT)

        # Verify every connection target exists as a real node name
        node_names = {n["name"] for n in wf["nodes"]}
        for src_name, conn_obj in wf["connections"].items():
            self.assertIn(src_name, node_names)
            for branch in conn_obj.get("main", []):
                for edge in branch:
                    self.assertIn(edge["node"], node_names)

    def test_triggers_admin_rbac_and_config_includes_both_providers(self):
        import asyncio
        from starlette.requests import Request
        from routers.triggers_magichour_routes import (
            api_get_triggers_config,
            api_run_kie_kitten_trigger,
        )

        def _make_req(path, method="GET", body=None):
            raw = json.dumps(body or {}).encode("utf-8")
            sent = {"done": False}
            async def _recv():
                if not sent["done"]:
                    sent["done"] = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return {"type": "http.request", "body": b"", "more_body": False}
            scope = {
                "type": "http",
                "method": method,
                "path": path,
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
            }
            return Request(scope, _recv)

        # Unauthenticated must be blocked (401)
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value=None):
            r_unauth = asyncio.run(api_run_kie_kitten_trigger(_make_req("/api/triggers/kie-kitten/run", "POST", {"mode": "post_now"})))
            self.assertEqual(r_unauth.status_code, 401)

        # Non-admin must be forbidden (403)
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={"is_admin": False, "email": "guest@example.com"}):
            r_guest = asyncio.run(api_run_kie_kitten_trigger(_make_req("/api/triggers/kie-kitten/run", "POST", {"mode": "post_now"})))
            self.assertEqual(r_guest.status_code, 403)

        # Admin gets BOTH Magic Hour and Kie.ai config + auto-seeded workflows
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={"is_admin": True, "email": "glennardtasico@gmail.com"}), \
             patch("routers.triggers_magichour_routes._list_connected_social_pages_sync", return_value=[{"platform": "facebook", "account_id": "fb1", "account_name": "GlennBot Automations", "is_default_glennbot": True}]):
            cfg = asyncio.run(api_get_triggers_config(_make_req("/api/triggers/config"), check_credits=False))
            self.assertIsInstance(cfg, dict)
            self.assertIn("magic_hour", cfg)
            self.assertIn("asmr_workflow", cfg)
            self.assertIn("kie_ai", cfg)
            self.assertIn("kie_kitten_workflow", cfg)
            self.assertEqual(cfg["kie_default_model"], "veo3_lite")
            self.assertEqual(cfg["kie_default_resolution"], "720p")
            self.assertEqual(cfg["kie_default_duration_seconds"], 16)
            self.assertIn("Orange Kitten (Boyfriend)", cfg["kie_default_prompt"])
            self.assertIn("White Kitten (Girlfriend)", cfg["kie_default_prompt"])
            self.assertTrue(cfg["kie_kitten_workflow"]["found_in_automations"])
            self.assertTrue(cfg["kie_kitten_workflow"]["active"])


if __name__ == "__main__":
    unittest.main()
