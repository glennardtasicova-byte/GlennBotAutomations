import io
import json
import os
import sys
import unittest
import zipfile
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from services.kie_ai_service import (
    DEFAULT_KIE_KITTEN_COUPLE_PROMPT,
    KIE_BACKUP_KEYS_FILE_ID,
    KIE_KITTEN_TRIGGER_EVENT,
    KIE_KITTEN_WORKFLOW_CANONICAL_SLOT,
    KIE_KITTEN_WORKFLOW_FILENAME,
    build_kie_veo_extend_payload,
    build_kie_veo_generate_payload,
    estimate_kie_veo_plan,
    extract_kie_keys_from_xlsx_bytes,
    kie_create_veo_video_sync,
    kie_extend_sequence_sync,
    kie_get_account_sync,
    kie_wait_for_task_sync,
    parse_kie_record_info,
    select_kie_hybrid_key_plan,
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
             patch("services.kie_ai_service.load_kie_backup_keys_from_vault", return_value={"keys": [], "source": "", "file_id": KIE_BACKUP_KEYS_FILE_ID, "filename": "API_Kyes.xlsx", "count": 0}), \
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

    def test_extract_kie_keys_from_xlsx_column_a(self):
        # Build a valid minimal in-memory .xlsx ZIP with sharedStrings + Column A + Column B noise
        shared_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="5" uniqueCount="5">'
            '<si><t>API Key</t></si>'
            '<si><t>backupkey00000000000000000000001</t></si>'
            '<si><t>backupkey00000000000000000000002</t></si>'
            '<si><t>ignored_col_b_key_00000000000099</t></si>'
            '<si><t>not a key</t></si>'
            '</sst>'
        )
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>3</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
            '<row r="3"><c r="A3" t="s"><v>4</v></c></row>'
            '<row r="4"><c r="A4" t="s"><v>2</v></c></row>'
            '<row r="5"><c r="A5" t="s"><v>1</v></c></row>'
            '<row r="6"><c r="A6" t="inlineStr"><is><t>backupkey00000000000000000000003</t></is></c></row>'
            '</sheetData>'
            '</worksheet>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/sharedStrings.xml", shared_xml)
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        keys = extract_kie_keys_from_xlsx_bytes(buf.getvalue())
        self.assertEqual(
            keys,
            [
                "backupkey00000000000000000000001",
                "backupkey00000000000000000000002",
                "backupkey00000000000000000000003",
            ],
        )

    def test_hybrid_key_planner_option_a_and_option_b_shared_credits(self):
        # 1. Option A: Primary has 20 cr (insufficient), Backup #1 has 60 cr -> picks Backup #1 for native veo/extend
        pool_opt_a = [
            {"key_id": "env_primary", "label": "Primary (.env)", "api_key": "k_primary_111111111111", "masked": "k_pr...1111", "status": "success", "credits": 20},
            {"key_id": "xlsx_backup_1", "label": "API_Kyes.xlsx #1", "api_key": "k_backup_2222222222222", "masked": "k_ba...2222", "status": "success", "credits": 60},
        ]
        plan_a = select_kie_hybrid_key_plan(pool_opt_a, resolution="720p", segments=2)
        self.assertEqual(plan_a["strategy"], "option_a_native_extend")
        self.assertFalse(plan_a["use_last_frame_i2v"])
        self.assertEqual(plan_a["part1_key"]["key_id"], "xlsx_backup_1")

        # 2. Option B (Shared Credits): Primary has 30 cr, Backup #1 has 30 cr -> combined 60 cr across 2 keys!
        pool_opt_b = [
            {"key_id": "env_primary", "label": "Primary (.env)", "api_key": "k_primary_111111111111", "masked": "k_pr...1111", "status": "success", "credits": 30},
            {"key_id": "xlsx_backup_1", "label": "API_Kyes.xlsx #1", "api_key": "k_backup_2222222222222", "masked": "k_ba...2222", "status": "success", "credits": 30},
        ]
        plan_b = select_kie_hybrid_key_plan(pool_opt_b, resolution="720p", segments=2)
        self.assertEqual(plan_b["strategy"], "option_b_shared_last_frame")
        self.assertTrue(plan_b["use_last_frame_i2v"])
        self.assertEqual(plan_b["part1_key"]["key_id"], "env_primary")
        self.assertEqual(plan_b["continuation_keys"][0]["key_id"], "xlsx_backup_1")

        # 3. Insufficient combined credits
        pool_low = [
            {"key_id": "env_primary", "label": "Primary (.env)", "api_key": "k_primary_111111111111", "masked": "k_pr...1111", "status": "success", "credits": 20},
            {"key_id": "xlsx_backup_1", "label": "API_Kyes.xlsx #1", "api_key": "k_backup_2222222222222", "masked": "k_ba...2222", "status": "success", "credits": 15},
        ]
        plan_low = select_kie_hybrid_key_plan(pool_low, resolution="720p", segments=2)
        self.assertEqual(plan_low["strategy"], "insufficient_credits")

    def test_option_b_runtime_fallback_on_402_and_zero_secret_leak_in_pool_account(self):
        primary_k = "primary_secret_key_aaaaaaaaaaaaaa"
        backup_k = "backup_secret_key_bbbbbbbbbbbbbbb"
        posted_calls = []

        def _fake_get(url, headers=None, params=None, **kwargs):
            auth = (headers or {}).get("Authorization", "")
            if "/chat/credit" in url:
                if primary_k in auth:
                    return _DummyResp(200, {"code": 200, "msg": "success", "data": 0})
                if backup_k in auth:
                    return _DummyResp(200, {"code": 200, "msg": "success", "data": 80})
            if "/jobs/recordInfo" in url:
                tid = (params or {}).get("taskId", "")
                return _DummyResp(200, {
                    "code": 200,
                    "msg": "success",
                    "data": {
                        "taskId": tid,
                        "state": "success",
                        "resultJson": json.dumps({"resultUrls": ["https://cdn.kie.ai/part2_from_backup.mp4"]}),
                    },
                })
            return _DummyResp(404, {"code": 404, "msg": "not found"})

        def _fake_post(url, headers=None, json=None, **kwargs):
            auth = (headers or {}).get("Authorization", "")
            posted_calls.append({"url": url, "auth": auth, "json": json})
            if (json or {}).get("model") == "veo/extend" and primary_k in auth:
                return _DummyResp(200, {"code": 402, "msg": "Insufficient credits"})
            if (json or {}).get("model") == "veo-3-1" and backup_k in auth:
                return _DummyResp(200, {"code": 200, "msg": "success", "data": {"taskId": "kie_backup_i2v_99"}})
            return _DummyResp(400, {"code": 400, "msg": "unexpected post"})

        with patch.dict(os.environ, {"KIE_AI_API_KEY": primary_k}), \
             patch("services.kie_ai_service.load_kie_backup_keys_from_vault", return_value={"keys": [backup_k], "source": "gdrive_xlsx", "file_id": KIE_BACKUP_KEYS_FILE_ID, "filename": "API_Kyes.xlsx", "count": 1}), \
             patch("services.kie_ai_service.HTTP_SESSION") as mock_http, \
             patch("services.kie_ai_service._extract_last_frame_and_upload_public_sync", return_value={"status": "success", "image_url": "https://res.cloudinary.com/demo/image/upload/last_frame.jpg", "cleanup_provider": "cloudinary", "cleanup_id": "temp_1"}), \
             patch("services.kie_ai_service._cleanup_temp_last_frame_sync") as mock_cleanup:
            mock_http.get.side_effect = _fake_get
            mock_http.post.side_effect = _fake_post

            # Verify pool account response summarizes credits cleanly & NEVER leaks raw keys
            acct = kie_get_account_sync(include_backup_pool=True, force_refresh=True)
            acct_json = json.dumps(acct)
            self.assertNotIn(primary_k, acct_json)
            self.assertNotIn(backup_k, acct_json)
            self.assertEqual(acct["pool_keys_count"], 2)
            self.assertEqual(acct["backup_keys_count"], 1)
            self.assertEqual(acct["pool_total_credits"], 80.0)

            # Trigger extend where Part 1's key hits 402 -> automatic Option B Last-Frame I2V on backup key!
            res = kie_extend_sequence_sync({
                "task_id": "kie_part1_dry",
                "previous_video_url": "https://cdn.kie.ai/part1_dry.mp4",
                "extend_prompts": ["Direct seamless continuation after the silent pause — DO NOT repeat Part 1."],
                "resolution": "720p",
                "aspect_ratio": "9:16",
                "poll_interval_seconds": 2,
                "max_wait_seconds": 30,
            })
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["strategy_used"], "option_b_shared_last_frame")
            self.assertTrue(res["shared_credit_fallback_used"])
            self.assertTrue(res["needs_ffmpeg_stitch"])
            self.assertEqual(res["clip_urls"], ["https://cdn.kie.ai/part1_dry.mp4", "https://cdn.kie.ai/part2_from_backup.mp4"])
            mock_cleanup.assert_called_once()
            # Verify Option B used FIRST_AND_LAST_FRAMES_2_VIDEO with image_urls on backup key
            i2v_calls = [c for c in posted_calls if c["json"].get("model") == "veo-3-1"]
            self.assertEqual(len(i2v_calls), 1)
            self.assertIn(backup_k, i2v_calls[0]["auth"])
            self.assertEqual(i2v_calls[0]["json"]["input"]["generation_type"], "FIRST_AND_LAST_FRAMES_2_VIDEO")
            self.assertEqual(i2v_calls[0]["json"]["input"]["image_urls"], ["https://res.cloudinary.com/demo/image/upload/last_frame.jpg"])

    def test_suggestion_1_no_repeat_pacing_and_hybrid_payloads_in_workflow_json(self):
        wf_path = os.path.join(ROOT_DIR, KIE_KITTEN_WORKFLOW_FILENAME)
        with open(wf_path, "r", encoding="utf-8") as f:
            raw = f.read()
        wf = json.loads(raw)
        self.assertEqual(wf.get("meta", {}).get("glennbot_workflow_version"), "2026-12-26-hybrid-v3")
        self.assertIn("10 to 15 SPOKEN WORDS", raw)
        self.assertIn("DO NOT repeat", raw)
        self.assertIn("silent", raw.lower())
        self.assertIn("shared_credit_mode", raw)
        self.assertIn("creative_json", raw)
        self.assertIn("MANDATORY ROLLED SETTING", raw)
        # Ensure the old cardboard box fallback episode is completely removed
        self.assertNotIn("Evicted Him From the Cardboard Box", raw)

    def test_creative_json_ai_mode_bypasses_dm_persona_and_randomizes_kitten_stories(self):
        from routers.automations_routes import _execute_n8n_code_node
        import services.ai_service as ai_svc

        wf_path = os.path.join(ROOT_DIR, KIE_KITTEN_WORKFLOW_FILENAME)
        with open(wf_path, "r", encoding="utf-8") as f:
            wf = json.load(f)
        norm_node = next(n for n in wf["nodes"] if n["name"] == "Normalize Kitten Trigger Input")
        parse_node = next(n for n in wf["nodes"] if n["name"] == "Parse Episode Script & Prompts")

        # 1. Roll 12 normalized runs and verify genuine variety + zero cardboard box settings
        rolled_pairs = set()
        sample_norm = None
        for idx in range(12):
            out = _execute_n8n_code_node(
                norm_node,
                {"body": {"data": {"mode": "post_now", "target_duration_seconds": 16, "trigger_run_id": f"r_{idx}"}}},
                {},
            )
            sample_norm = out
            self.assertTrue(out.get("rolled_setting"))
            self.assertTrue(out.get("rolled_argument"))
            self.assertNotIn("cardboard box", out["rolled_setting"].lower())
            rolled_pairs.add((out["rolled_setting"], out["rolled_argument"]))
        self.assertGreaterEqual(len(rolled_pairs), 4, "Rolled settings/arguments must vary across runs")

        # 2. Verify _execute_glennbot_ask_ai_core with creative_json + force_reply_mode=True
        # bypasses Glennard DM persona, uses high temperature (>=1.0), and returns intact structured JSON
        captured_payloads = []
        fake_episode = {
            "scenario": "Arguing over the warm laptop keyboard on a cozy desk",
            "video_title": "Who Owns the Warm Laptop Keys?!",
            "caption": "He stole her favorite warm keyboard seat! #KittenCouple",
            "part1_prompt": (
                "Ultra-realistic photorealistic video on a cozy home office desk next to a glowing laptop. "
                "White kitten says in a cute little girl voice: 'Hey, I warmed those keys first!' "
                "Orange kitten answers in a tiny boy voice: 'Too slow, my paws are freezing!' "
                "Both finish speaking by 6.5s with a 1.5-second silent reaction beat and mouths closed."
            ),
            "extend_prompts": [
                "Direct seamless continuation after the silent pause — DO NOT repeat anything from Part 1. "
                "White kitten nudges him saying: 'Scoot over or I press delete!' "
                "Orange kitten grins saying: 'Deal, fifty-fifty cuddles!' Both snuggle silently."
            ],
        }

        def _fake_post(url, headers=None, json=None, timeout=30):
            captured_payloads.append(json)
            return _DummyResp(200, {
                "candidates": [{
                    "content": {
                        "parts": [{"text": __import__("json").dumps(fake_episode)}]
                    }
                }]
            })

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIza_fake_test_key"}), \
             patch.object(ai_svc.requests, "post", side_effect=_fake_post):
            ai_res = ai_svc._execute_glennbot_ask_ai_core(
                user_topic=sample_norm["ai_creative_prompt"],
                tone_str="funny",
                lang_str="english",
                post_type_str="creative_json",
                force_reply_mode=True,
                use_search=False,
            )
            self.assertEqual(ai_res["status"], "success")
            self.assertFalse(ai_res["fallback_used"])
            self.assertEqual(ai_res["creative_json"]["scenario"], fake_episode["scenario"])
            self.assertGreaterEqual(captured_payloads[0]["generationConfig"]["temperature"], 1.0)
            sent_text = captured_payloads[0]["contents"][0]["parts"][0]["text"]
            self.assertNotIn("Glennard R. Tasico", sent_text)

            # 3. Verify Parse Episode Script & Prompts cleanly adopts live AI JSON (used_live_ai_script=True)
            parsed_out = _execute_n8n_code_node(
                parse_node,
                ai_res,
                {"Normalize Kitten Trigger Input": sample_norm},
            )
            self.assertTrue(parsed_out.get("used_live_ai_script"))
            self.assertEqual(parsed_out["scenario"], fake_episode["scenario"])
            self.assertEqual(parsed_out["video_title"], fake_episode["video_title"])
            self.assertEqual(len(parsed_out["extend_prompts"]), 1)

            # 4. Verify normal DM reply STILL uses Glennard persona (zero regression to Portfolio SYS-02)
            captured_payloads.clear()
            with patch.object(ai_svc.requests, "post", return_value=_DummyResp(200, {
                "candidates": [{"content": {"parts": [{"text": '{"reply": "Hi! Yes, I can help with your automation.", "intent": "contextual_reply"}'}]}}]
            })) as mock_dm_post:
                dm_res = ai_svc._execute_glennbot_ask_ai_core(
                    user_topic="Hi Glennard, do you build n8n workflows?",
                    tone_str="engaging",
                    lang_str="english",
                    post_type_str="dm_reply",
                    force_reply_mode=True,
                    use_search=False,
                )
                self.assertEqual(dm_res["status"], "success")
                dm_sent = mock_dm_post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
                self.assertIn("Glennard R. Tasico", dm_sent)

    def test_native_veo_extend_result_urls_only_does_not_double_stitch_part1(self):
        """Regression test: Kie.ai native veo/extend puts the ALREADY-combined 16s video in resultUrls (no fullResultUrls).
        It MUST replace clip_urls[-1] and set needs_ffmpeg_stitch=False so Part 1 is NEVER stitched twice (8s+16s=24s bug)."""
        with patch.dict(os.environ, {"KIE_AI_API_KEY": "test_kie_key_ephemeral"}), \
             patch("services.kie_ai_service.load_kie_backup_keys_from_vault", return_value={"keys": [], "source": "", "file_id": KIE_BACKUP_KEYS_FILE_ID, "filename": "API_Kyes.xlsx", "count": 0}), \
             patch("services.kie_ai_service.HTTP_SESSION") as mock_http:
            mock_http.post.return_value = _DummyResp(200, {"code": 200, "msg": "success", "data": {"taskId": "kie_ext_combined_16s"}})
            mock_http.get.return_value = _DummyResp(200, {
                "code": 200,
                "msg": "success",
                "data": {
                    "taskId": "kie_ext_combined_16s",
                    "state": "success",
                    "resultJson": json.dumps({"resultUrls": ["https://cdn.kie.ai/already_combined_16s.mp4"]}),
                },
            })
            ext_res = kie_extend_sequence_sync({
                "task_id": "kie_part1_8s",
                "previous_video_url": "https://cdn.kie.ai/part1_8s.mp4",
                "extend_prompts": ["Part 2 brand new punchline"],
                "poll_interval_seconds": 2,
                "max_wait_seconds": 30,
            })
            self.assertEqual(ext_res["status"], "success")
            self.assertEqual(ext_res["strategy_used"], "option_a_native_extend")
            self.assertFalse(ext_res["needs_ffmpeg_stitch"], "Native veo/extend must NOT re-stitch Part 1 + combined 16s!")
            self.assertTrue(ext_res["has_full_stitched"])
            self.assertEqual(ext_res["clip_urls"], ["https://cdn.kie.ai/already_combined_16s.mp4"])
            self.assertEqual(ext_res["video_url"], "https://cdn.kie.ai/already_combined_16s.mp4")


if __name__ == "__main__":
    unittest.main()


