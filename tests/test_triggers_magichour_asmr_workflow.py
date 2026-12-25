import asyncio
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from starlette.requests import Request as StarletteRequest


def _make_mock_request(path: str, method: str = "GET", body_dict=None):
    raw_body = json.dumps(body_dict).encode("utf-8") if body_dict is not None else b""

    async def _receive():
        return {"type": "http.request", "body": raw_body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
    }
    return StarletteRequest(scope, _receive)


class TestTriggersMagicHourAsmrWorkflow(unittest.TestCase):
    def test_01_zero_hardcoded_magic_hour_keys_and_env_placeholder(self):
        env_ex_path = os.path.join(ROOT_DIR, ".env.example")
        with open(env_ex_path, "r", encoding="utf-8") as f:
            env_ex = f.read()
        self.assertIn("MAGIC_HOUR_API_KEY=", env_ex)
        self.assertNotIn("mhk_live_", env_ex)

        scan_exts = (".py", ".js", ".html", ".json")
        skip_dirs = {".git", "node_modules", "__pycache__", ".playwright-cli", "dist"}
        for dirpath, dirnames, filenames in os.walk(ROOT_DIR):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fn in filenames:
                if not fn.endswith(scan_exts):
                    continue
                fpath = os.path.join(dirpath, fn)
                if os.path.abspath(fpath) == os.path.abspath(__file__):
                    continue
                with open(fpath, "r", encoding="utf-8", errors="ignore") as fp:
                    content = fp.read()
                self.assertNotRegex(
                    content,
                    r"mhk_live_[A-Za-z0-9]{20,}",
                    msg=f"Hardcoded Magic Hour live API key found in {fpath}!",
                )

    def test_02_asmr_workflow_json_structure_and_routing(self):
        wf_path = os.path.join(ROOT_DIR, "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
        self.assertTrue(os.path.isfile(wf_path), "ASMR_MagicHour_Facebook_AutoPost_Workflow.json must exist")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf = json.load(f)
        self.assertIsInstance(wf.get("nodes"), list)
        self.assertGreaterEqual(len(wf["nodes"]), 12)
        node_names = {n["name"] for n in wf["nodes"]}
        for required_node in (
            "Webhook Trigger (ASMR Video Trigger)",
            "Normalize Trigger Input",
            "AI Concept, Title & Caption Generator",
            "Parse AI Creative Output",
            "Magic Hour Generate ASMR Video",
            "Magic Hour Wait For Render",
            "IF Multiple Clips (Use FFmpeg)?",
            "FFmpeg Stitch Clips to Files Modal",
            "Save Temp Video to Files Modal",
            "Resolve Saved Temp File",
            "IF Post Now or Post Later?",
            "Publish Reel to Selected Social Pages",
            "IF Social Publish Succeeded?",
            "Delete Temp Video from Files Modal",
            "Schedule in Create Post Queue",
        ):
            self.assertIn(required_node, node_names)

        from routers.internal_api_routes import _analyze_n8n_workflow_json, _auto_inject_credentials_into_workflow_json
        from routers.automations_routes import _canonical_automation_slot

        analysis = _analyze_n8n_workflow_json(wf)
        self.assertTrue(analysis["events"].get("trigger.asmr_video"), "Webhook path must auto-detect trigger.asmr_video")
        self.assertEqual(_canonical_automation_slot({"workflow_json": wf}), "glennbot_asmr_magichour_autopost")

        # Verify credential injection preserves POST /api/v1/files/import-url, POST /api/v1/files/stitch-videos,
        # DELETE /api/v1/files/{id}, and target_accounts — AND heals previously clobbered GET copies cleanly
        broken_copy = json.loads(json.dumps(wf))
        for nd in broken_copy["nodes"]:
            if nd["name"] in ("Save Temp Video to Files Modal", "FFmpeg Stitch Clips to Files Modal", "Delete Temp Video from Files Modal"):
                nd["parameters"]["method"] = "GET"
        healed = _auto_inject_credentials_into_workflow_json(broken_copy, "https://glennbot.2.29.196.54.sslip.io/api/v1")
        nodes_by_name = {n["name"]: n for n in healed["nodes"]}
        self.assertEqual(nodes_by_name["Save Temp Video to Files Modal"]["parameters"]["method"], "POST")
        self.assertEqual(nodes_by_name["FFmpeg Stitch Clips to Files Modal"]["parameters"]["method"], "POST")
        self.assertEqual(nodes_by_name["Delete Temp Video from Files Modal"]["parameters"]["method"], "DELETE")
        self.assertIn("target_accounts", nodes_by_name["Publish Reel to Selected Social Pages"]["parameters"].get("jsonBody", ""))
        self.assertIn("target_accounts", nodes_by_name["Schedule in Create Post Queue"]["parameters"].get("jsonBody", ""))

    def test_03_strict_admin_only_rbac_for_triggers(self):
        from routers.settings_rbac_routes import _internal_api_admin_rbac_middleware
        from routers.triggers_magichour_routes import api_get_triggers_config, api_run_asmr_video_trigger

        async def _ok_next(_req):
            return {"passed": True}

        # 1. Unauthenticated -> 401 (both middleware & route)
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value=None):
            mw_unauth = asyncio.run(_internal_api_admin_rbac_middleware(_make_mock_request("/api/triggers/config"), _ok_next))
            self.assertEqual(mw_unauth.status_code, 401)
            rt_unauth = asyncio.run(api_run_asmr_video_trigger(_make_mock_request("/api/triggers/asmr-video/run", "POST", {"mode": "post_now"})))
            self.assertEqual(rt_unauth.status_code, 401)

        # 2. Non-admin client -> 403
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={
            "role": "client", "is_admin": False, "email": "visitor@example.com", "user_id": "client"
        }):
            mw_client = asyncio.run(_internal_api_admin_rbac_middleware(_make_mock_request("/api/triggers/config"), _ok_next))
            self.assertEqual(mw_client.status_code, 403)
            rt_client = asyncio.run(api_run_asmr_video_trigger(_make_mock_request("/api/triggers/asmr-video/run", "POST", {"mode": "post_now"})))
            self.assertEqual(rt_client.status_code, 403)

        # 3. Different admin email -> 403
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={
            "role": "admin", "is_admin": True, "email": "other-admin@example.com", "user_id": "other"
        }):
            mw_other = asyncio.run(_internal_api_admin_rbac_middleware(_make_mock_request("/api/triggers/config"), _ok_next))
            self.assertEqual(mw_other.status_code, 403)
            rt_other = asyncio.run(api_get_triggers_config(_make_mock_request("/api/triggers/config"), check_credits=False))
            self.assertEqual(rt_other.status_code, 403)

        # 4. Exact Admin glennardtasico@gmail.com -> passes middleware & returns 200 config with verbatim prompt
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={
            "role": "admin", "is_admin": True, "email": "glennardtasico@gmail.com", "user_id": "admin"
        }):
            mw_adm = asyncio.run(_internal_api_admin_rbac_middleware(_make_mock_request("/api/triggers/config"), _ok_next))
            self.assertEqual(mw_adm, {"passed": True})
            body = asyncio.run(api_get_triggers_config(_make_mock_request("/api/triggers/config"), check_credits=False))
            self.assertIsInstance(body, dict)
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["admin_email"], "glennardtasico@gmail.com")
            self.assertEqual(body["default_target_page"], "GlennBot Automations")
            self.assertIn("cutting kinetic sand, crushing colorful crystals", body["default_prompt"])
            self.assertIn("Vertical 9:16 format, approximately 10 seconds.", body["default_prompt"])

    def test_04_magic_hour_proxy_and_polling(self):
        from routers import triggers_magichour_routes as tmr

        mock_acc_resp = MagicMock(status_code=200, content=b'{"credits": 1250}')
        mock_acc_resp.json.return_value = {"credits": 1250}

        mock_create_resp = MagicMock(status_code=200, content=b'{"id": "mh_proj_123", "credits_charged": 25}')
        mock_create_resp.json.return_value = {"id": "mh_proj_123", "credits_charged": 25}

        mock_poll_1 = MagicMock(status_code=200, content=b'{"id": "mh_proj_123", "status": "rendering"}')
        mock_poll_1.json.return_value = {"id": "mh_proj_123", "status": "rendering"}

        mock_poll_2 = MagicMock(status_code=200, content=b'{"id": "mh_proj_123", "status": "complete"}')
        mock_poll_2.json.return_value = {
            "id": "mh_proj_123",
            "status": "complete",
            "downloads": [{"url": "https://cdn.magichour.ai/renders/asmr_test.mp4", "expires_at": "2026-12-26T00:00:00Z"}],
        }

        with patch.dict(os.environ, {"MAGIC_HOUR_API_KEY": "test_ephemeral_key_001"}):
            with patch.object(tmr.HTTP_SESSION, "get", side_effect=[mock_acc_resp, mock_poll_1, mock_poll_2]) as m_get, \
                 patch.object(tmr.HTTP_SESSION, "post", return_value=mock_create_resp) as m_post, \
                 patch("routers.triggers_magichour_routes.time.sleep", return_value=None):
                acc = tmr.magic_hour_get_account_sync()
                self.assertEqual(acc["status"], "success")
                self.assertEqual(acc["credits"], 1250)

                created = tmr.magic_hour_create_text_to_video_sync({})
                self.assertEqual(created["status"], "success")
                self.assertEqual(created["project_id"], "mh_proj_123")
                sent_json = m_post.call_args.kwargs["json"]
                self.assertEqual(sent_json["model"], "minimax-h3")
                self.assertEqual(sent_json["resolution"], "480p")
                self.assertEqual(sent_json["aspect_ratio"], "9:16")
                self.assertEqual(sent_json["audio"], True)
                self.assertEqual(sent_json["end_seconds"], 10.0)

                waited = tmr.magic_hour_wait_for_video_sync({"project_id": "mh_proj_123", "poll_interval_seconds": 1})
                self.assertEqual(waited["status"], "success")
                self.assertEqual(waited["complete"], True)
                self.assertEqual(waited["polls"], 2)
                self.assertEqual(waited["download_url"], "https://cdn.magichour.ai/renders/asmr_test.mp4")
                self.assertEqual(m_get.call_count, 3)

            # Verify automatic Free Tier fallback when 720p returns HTTP 402 subscription tier error
            mock_402 = MagicMock(status_code=402, content=b'{"message": "Resolution 720p is not available for your subscription tier"}')
            mock_402.json.return_value = {"message": "Resolution 720p is not available for your subscription tier"}
            with patch.object(tmr.HTTP_SESSION, "post", side_effect=[mock_402, mock_create_resp]) as m_post_fb:
                fb_res = tmr.magic_hour_create_text_to_video_sync({"model": "minimax-h3", "resolution": "720p", "end_seconds": 10})
                self.assertEqual(fb_res["status"], "success")
                self.assertEqual(fb_res["resolution"], "480p")
                self.assertEqual(fb_res["resolution_fallback_from"], "720p")
                self.assertEqual(m_post_fb.call_count, 2)
                self.assertEqual(m_post_fb.call_args_list[1].kwargs["json"]["resolution"], "480p")

    def test_05_files_import_url_ssrf_guard_and_no_auth_header_forwarding(self):
        from routers import files_routes as fr

        for bad_url in (
            "http://example.com/video.mp4",
            "https://localhost/secret.mp4",
            "https://127.0.0.1/secret.mp4",
            "https://169.254.169.254/latest/meta-data/",
            "ftp://example.com/a.mp4",
        ):
            with self.assertRaises(ValueError):
                fr._validate_safe_remote_media_url(bad_url)

        mock_dl_resp = MagicMock(status_code=200, url="https://cdn.magichour.ai/renders/clip.mp4")
        mock_dl_resp.headers = {"Content-Type": "video/mp4"}
        mock_dl_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftypmp42asmr_video_bytes"]

        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(fr.HTTP_SESSION, "get", return_value=mock_dl_resp) as m_dl, \
             patch.object(fr, "is_gdrive_authorized", return_value=False), \
             patch.object(fr, "_save_files_vault_store", return_value=True):
            imp = fr._import_remote_url_to_files_vault_sync(
                url="https://cdn.magichour.ai/renders/clip.mp4",
                filename="test_asmr_clip.mp4",
                auto_delete_after_publish=True,
            )
            self.assertEqual(imp["status"], "success")
            fid = imp["file_id"]
            self.assertTrue(fid)
            self.assertTrue(imp["auto_delete_after_publish"])
            sent_headers = m_dl.call_args.kwargs.get("headers") or {}
            self.assertNotIn("Authorization", sent_headers)
            self.assertNotIn("authorization", {k.lower() for k in sent_headers.keys()})

            # Verify delete removes it cleanly
            del_res = fr._delete_vault_file_internal(fid)
            self.assertEqual(del_res["status"], "success")
            self.assertTrue(del_res["deleted"])
            # Second delete returns not_found
            del_again = fr._delete_vault_file_internal(fid)
            self.assertEqual(del_again["status"], "not_found")

    def test_06_e2e_pure_json_workflow_post_now_multi_platform_and_temp_cleanup(self):
        from routers import automations_routes as ar
        from routers import files_routes as fr
        from routers import triggers_magichour_routes as tmr

        wf_path = os.path.join(ROOT_DIR, "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        mock_dl_resp = MagicMock(status_code=200, url="https://cdn.magichour.ai/renders/e2e_now.mp4")
        mock_dl_resp.headers = {"Content-Type": "video/mp4"}
        mock_dl_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftypmp42e2e_now_bytes"]

        ai_reply_json = json.dumps({
            "concept": "Slicing translucent obsidian crystal jelly cubes",
            "video_title": "Crisp Obsidian Crystal Jelly ASMR",
            "caption": "Sound ON for pure macro crystal crunch!\nWait for the final slice.\n\n#ASMR #OddlySatisfying #Shorts",
            "video_prompt": "Selected Unique ASMR Concept: Slicing translucent obsidian crystal jelly cubes. " + tmr.DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT,
        })

        connected_mock = [
            {"platform": "facebook", "account_id": "fb_glennbot_01", "account_name": "GlennBot Automations"},
            {"platform": "instagram", "account_id": "ig_glennbot_02", "account_name": "@glennbot.asmr"},
            {"platform": "youtube", "account_id": "yt_glennbot_03", "account_name": "GlennBot ASMR Channel"},
        ]
        selected_targets = [
            {"platform": "facebook", "account_id": "fb_glennbot_01", "account_name": "GlennBot Automations"},
            {"platform": "instagram", "account_id": "ig_glennbot_02", "account_name": "@glennbot.asmr"},
            {"platform": "youtube", "account_id": "yt_glennbot_03", "account_name": "GlennBot ASMR Channel"},
        ]

        with patch.object(ar, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": ai_reply_json, "model": "gemini-test"}), \
             patch.object(tmr, "magic_hour_create_text_to_video_sync", return_value={"status": "success", "project_id": "mh_now_1", "id": "mh_now_1", "project_ids": ["mh_now_1"], "clip_count": 1}), \
             patch.object(tmr, "magic_hour_wait_for_video_sync", return_value={"status": "success", "project_id": "mh_now_1", "project_ids": ["mh_now_1"], "render_status": "complete", "complete": True, "download_url": "https://cdn.magichour.ai/renders/e2e_now.mp4", "download_urls": ["https://cdn.magichour.ai/renders/e2e_now.mp4"], "clip_count": 1, "use_ffmpeg": False, "polls": 2}), \
             patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(fr.HTTP_SESSION, "get", return_value=mock_dl_resp), \
             patch.object(fr, "_stitch_remote_videos_to_files_vault_sync", side_effect=AssertionError("FFmpeg stitch MUST NOT run when clip_count=1!")), \
             patch.object(fr, "is_gdrive_authorized", return_value=False), \
             patch.object(fr, "_save_files_vault_store", return_value=True), \
             patch.object(ar, "refresh_connected_accounts_cache", return_value=connected_mock), \
             patch("routers.scheduler_routes._transfer_vault_file_to_zernio_media_item", return_value={"url": "https://media.zernio.com/asmr_now.mp4", "type": "video", "storage": "zernio"}), \
             patch("services.zernio_service.post_via_zernio", return_value=True) as m_pub, \
             patch.object(ar, "_dispatch_outbound_n8n_webhook_async", return_value=None), \
             patch.object(ar, "_save_automations_canvas_state", return_value=True):
            res = ar._execute_n8n_workflow_json_natively(
                wf_json,
                "trigger.asmr_video",
                {
                    "mode": "post_now",
                    "target_accounts": selected_targets,
                    "model": "minimax-h3",
                    "resolution": "480p",
                    "duration_seconds": 10,
                    "clip_count": 1,
                    "prompt": tmr.DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT,
                },
                is_test_run=False,
            )
            self.assertEqual(res["status"], "success", msg=f"Trace: {res.get('trace')}")
            step_names = [s["node_name"] for s in res["trace"]]
            self.assertIn("IF Multiple Clips (Use FFmpeg)?", step_names)
            self.assertIn("Save Temp Video to Files Modal", step_names)
            self.assertNotIn("FFmpeg Stitch Clips to Files Modal", step_names)
            self.assertIn("Publish Reel to Selected Social Pages", step_names)
            self.assertIn("Delete Temp Video from Files Modal", step_names)
            self.assertNotIn("Schedule in Create Post Queue", step_names)
            self.assertEqual(m_pub.call_count, 3)
            called_targets = [(c.args[1], c.args[2]) for c in m_pub.call_args_list]
            self.assertEqual(
                called_targets,
                [("facebook", "fb_glennbot_01"), ("instagram", "ig_glennbot_02"), ("youtube", "yt_glennbot_03")],
            )
            yt_call = m_pub.call_args_list[2]
            self.assertEqual(yt_call.kwargs.get("title"), "Crisp Obsidian Crystal Jelly ASMR")

            save_step = next(s for s in res["trace"] if s["node_name"] == "Save Temp Video to Files Modal")
            saved_out = json.loads(save_step["output_preview"]) if save_step["output_preview"].endswith("}") else {}
            saved_fid = saved_out.get("file_id")
            if saved_fid:
                remaining_ids = {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])}
                self.assertNotIn(saved_fid, remaining_ids)

    def test_07_e2e_pure_json_workflow_post_now_keeps_temp_file_on_partial_publish_failure(self):
        from routers import automations_routes as ar
        from routers import files_routes as fr
        from routers import triggers_magichour_routes as tmr

        wf_path = os.path.join(ROOT_DIR, "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        mock_dl_resp = MagicMock(status_code=200, url="https://cdn.magichour.ai/renders/e2e_fail.mp4")
        mock_dl_resp.headers = {"Content-Type": "video/mp4"}
        mock_dl_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftypmp42e2e_fail_bytes"]

        connected_mock = [
            {"platform": "facebook", "account_id": "fb_glennbot_01", "account_name": "GlennBot Automations"},
            {"platform": "instagram", "account_id": "ig_glennbot_02", "account_name": "@glennbot.asmr"},
        ]

        # Facebook succeeds (True), Instagram fails (False) -> published MUST be False & temp video KEPT!
        with patch.object(ar, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": "plain text fallback", "model": "gemini-test"}), \
             patch.object(tmr, "magic_hour_create_text_to_video_sync", return_value={"status": "success", "project_id": "mh_fail_1", "id": "mh_fail_1"}), \
             patch.object(tmr, "magic_hour_wait_for_video_sync", return_value={"status": "success", "project_id": "mh_fail_1", "render_status": "complete", "complete": True, "download_url": "https://cdn.magichour.ai/renders/e2e_fail.mp4", "polls": 1}), \
             patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(fr.HTTP_SESSION, "get", return_value=mock_dl_resp), \
             patch.object(fr, "is_gdrive_authorized", return_value=False), \
             patch.object(fr, "_save_files_vault_store", return_value=True), \
             patch.object(ar, "refresh_connected_accounts_cache", return_value=connected_mock), \
             patch("routers.scheduler_routes._transfer_vault_file_to_zernio_media_item", return_value={"url": "https://media.zernio.com/asmr_fail.mp4", "type": "video", "storage": "zernio"}), \
             patch("services.zernio_service.post_via_zernio", side_effect=[True, False]), \
             patch.object(ar, "_dispatch_outbound_n8n_webhook_async", return_value=None), \
             patch.object(ar, "_save_automations_canvas_state", return_value=True):
            res = ar._execute_n8n_workflow_json_natively(
                wf_json,
                "trigger.asmr_video",
                {"mode": "post_now", "target_accounts": connected_mock},
                is_test_run=False,
            )
            step_names = [s["node_name"] for s in res["trace"]]
            self.assertNotIn("Delete Temp Video from Files Modal", step_names)
            self.assertIn("Respond Publish Failed (Temp Kept)", step_names)
            # Clean up kept file after asserting it survived
            kept_files = [f for f in (fr.FILES_VAULT_STORE.get("files") or []) if "ASMR Magic Hour Temp Video" in str(f.get("notes") or "")]
            self.assertGreaterEqual(len(kept_files), 1)
            for kf in kept_files:
                fr._delete_vault_file_internal(kf["file_id"])

    def test_08_e2e_pure_json_workflow_post_later_multi_platform_defers_temp_delete_until_last_target(self):
        from core import database as db
        from routers import automations_routes as ar
        from routers import files_routes as fr
        from routers import triggers_magichour_routes as tmr

        wf_path = os.path.join(ROOT_DIR, "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        mock_dl_resp = MagicMock(status_code=200, url="https://cdn.magichour.ai/renders/e2e_later.mp4")
        mock_dl_resp.headers = {"Content-Type": "video/mp4"}
        mock_dl_resp.iter_content.return_value = [b"\x00\x00\x00\x18ftypmp42e2e_later_bytes"]

        scheduled_record_ids = []

        def _fake_bg_schedule(record_id, *args, **kwargs):
            scheduled_record_ids.append(record_id)

        connected_mock = [
            {"platform": "facebook", "account_id": "fb_glennbot_01", "account_name": "GlennBot Automations"},
            {"platform": "instagram", "account_id": "ig_glennbot_02", "account_name": "@glennbot.asmr"},
            {"platform": "youtube", "account_id": "yt_glennbot_03", "account_name": "GlennBot ASMR Channel"},
        ]

        with patch.object(ar, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": '{"concept":"Honeycomb slice","video_title":"Golden Honeycomb ASMR","caption":"Pure crunch! #ASMR","video_prompt":"Selected Unique ASMR Concept: Honeycomb slice. ' + tmr.DEFAULT_ASMR_TEXT_TO_VIDEO_PROMPT.replace("\n", " ") + '"}', "model": "gemini-test"}), \
             patch.object(tmr, "magic_hour_create_text_to_video_sync", return_value={"status": "success", "project_id": "mh_later_1", "id": "mh_later_1"}), \
             patch.object(tmr, "magic_hour_wait_for_video_sync", return_value={"status": "success", "project_id": "mh_later_1", "render_status": "complete", "complete": True, "download_url": "https://cdn.magichour.ai/renders/e2e_later.mp4", "polls": 1}), \
             patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(fr.HTTP_SESSION, "get", return_value=mock_dl_resp), \
             patch.object(fr, "is_gdrive_authorized", return_value=False), \
             patch.object(fr, "_save_files_vault_store", return_value=True), \
             patch.object(ar, "refresh_connected_accounts_cache", return_value=connected_mock), \
             patch.object(ar, "_process_schedule_payload_background", side_effect=_fake_bg_schedule), \
             patch.object(ar, "_dispatch_outbound_n8n_webhook_async", return_value=None), \
             patch.object(ar, "_save_automations_canvas_state", return_value=True), \
             patch.object(db, "db_save_kv_state", return_value=True):
            res = ar._execute_n8n_workflow_json_natively(
                wf_json,
                "trigger.asmr_video",
                {
                    "mode": "post_later",
                    "date": "2026-12-26",
                    "time": "19:30",
                    "timezone": "America/New_York",
                    "target_accounts": connected_mock,
                },
                is_test_run=False,
            )
            self.assertEqual(res["status"], "success", msg=f"Trace: {res.get('trace')}")
            step_names = [s["node_name"] for s in res["trace"]]
            self.assertIn("Schedule in Create Post Queue", step_names)
            self.assertNotIn("Delete Temp Video from Files Modal", step_names)

            import time as _t
            for _ in range(30):
                if len(scheduled_record_ids) >= 3:
                    break
                _t.sleep(0.02)
            self.assertEqual(len(scheduled_record_ids), 3, "All 3 social platforms should be queued")
            temp_fids = [db.get_scheduled_post_auto_delete_file(rid) for rid in scheduled_record_ids]
            self.assertTrue(all(temp_fids) and len(set(temp_fids)) == 1, "All 3 queued posts must share the same temp file_id")
            temp_fid = temp_fids[0]

            # While waiting, temp file MUST exist
            self.assertIn(temp_fid, {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])})

            # Publish #1 (Facebook) -> temp file MUST STILL EXIST (2 targets left!)
            db.update_post_status(scheduled_record_ids[0], "published", "Published to Facebook")
            self.assertIn(temp_fid, {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])})

            # Publish #2 (Instagram) -> temp file MUST STILL EXIST (1 target left!)
            db.update_post_status(scheduled_record_ids[1], "published", "Published to Instagram")
            self.assertIn(temp_fid, {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])})

            # Publish #3 (YouTube - LAST target) -> temp file MUST NOW AUTO-DELETE!
            db.update_post_status(scheduled_record_ids[2], "published", "Published to YouTube")
            self.assertNotIn(temp_fid, {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])})
            self.assertEqual(db.get_scheduled_post_auto_delete_file(scheduled_record_ids[2]), "")

    def test_09_dynamic_social_pages_list_and_empty_target_validation(self):
        from routers import triggers_magichour_routes as tmr

        # 1. Dynamic connected accounts: only Facebook, Instagram, YouTube appear; tiktok/twitter excluded
        mock_accounts_v1 = [
            {"platform": "tiktok", "account_id": "tt_1", "account_name": "TikTok Ignored"},
            {"platform": "youtube", "account_id": "yt_1", "account_name": "GlennBot YouTube"},
            {"platform": "instagram", "account_id": "ig_1", "account_name": "@glennbot_ig"},
            {"platform": "facebook", "account_id": "fb_2", "account_name": "Savvy Finds"},
            {"platform": "facebook", "account_id": "fb_1", "account_name": "GlennBot Automations"},
        ]
        with patch("services.zernio_service.refresh_connected_accounts_cache", return_value=mock_accounts_v1):
            pages_v1 = tmr._list_connected_social_pages_sync(force=True)
        self.assertEqual([p["platform"] for p in pages_v1], ["facebook", "facebook", "instagram", "youtube"])
        self.assertEqual(pages_v1[0]["account_name"], "GlennBot Automations")
        self.assertTrue(pages_v1[0]["is_default_glennbot"])
        self.assertNotIn("tiktok", {p["platform"] for p in pages_v1})

        # 2. When an account is disconnected and a new IG page is connected, list updates dynamically
        mock_accounts_v2 = [
            {"platform": "instagram", "account_id": "ig_2", "account_name": "@new_asmr_ig"},
            {"platform": "facebook", "account_id": "fb_1", "account_name": "GlennBot Automations"},
        ]
        with patch("services.zernio_service.refresh_connected_accounts_cache", return_value=mock_accounts_v2):
            pages_v2 = tmr._list_connected_social_pages_sync(force=True)
        self.assertEqual([(p["platform"], p["account_id"]) for p in pages_v2], [("facebook", "fb_1"), ("instagram", "ig_2")])

        # 3. Empty target_accounts=[] MUST be rejected with HTTP 400
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value={
            "role": "admin", "is_admin": True, "email": "glennardtasico@gmail.com", "user_id": "admin"
        }), patch.dict(os.environ, {"MAGIC_HOUR_API_KEY": "test_key_123"}):
            resp = asyncio.run(tmr.api_run_asmr_video_trigger(
                _make_mock_request("/api/triggers/asmr-video/run", "POST", {"mode": "post_now", "target_accounts": []})
            ))
            self.assertEqual(resp.status_code, 400)

    def test_10_e2e_multi_clip_parallel_render_and_real_ffmpeg_stitch_workflow(self):
        import shutil
        import subprocess
        import tempfile
        from routers import automations_routes as ar
        from routers import files_routes as fr
        from routers import triggers_magichour_routes as tmr

        # Guard: stitching < 2 clips must always raise ValueError (single-clip bypasses FFmpeg!)
        with self.assertRaises(ValueError):
            fr._stitch_remote_videos_to_files_vault_sync(["https://cdn.magichour.ai/only_one.mp4"])

        # Guard: SSRF check blocks localhost even on stitch endpoint
        with self.assertRaises(ValueError):
            fr._stitch_remote_videos_to_files_vault_sync(["https://localhost/a.mp4", "https://localhost/b.mp4"])

        ffmpeg_bin = shutil.which("ffmpeg")
        self.assertTrue(ffmpeg_bin, "ffmpeg must be installed in test container for real stitch E2E")

        # Synthesize two genuine tiny 1-second 9:16 MP4 clips (with real audio tones) via FFmpeg
        tmp_gen = tempfile.mkdtemp(prefix="test_asmr_clips_")
        try:
            c1_path = os.path.join(tmp_gen, "c1.mp4")
            c2_path = os.path.join(tmp_gen, "c2.mp4")
            for out_p, color, freq in ((c1_path, "0x114466", 440), (c2_path, "0x552266", 660)):
                subprocess.run(
                    [
                        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", f"color=c={color}:s=240x426:d=1:r=24",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out_p,
                    ],
                    check=True,
                )
            c1_bytes = open(c1_path, "rb").read()
            c2_bytes = open(c2_path, "rb").read()
        finally:
            shutil.rmtree(tmp_gen, ignore_errors=True)

        def _fake_download(url, *args, **kwargs):
            m = MagicMock(status_code=200, url=url)
            m.headers = {"Content-Type": "video/mp4"}
            m.iter_content.return_value = [c1_bytes if "clip1" in url else c2_bytes]
            return m

        wf_path = os.path.join(ROOT_DIR, "ASMR_MagicHour_Facebook_AutoPost_Workflow.json")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_json = json.load(f)

        ai_multi_json = json.dumps({
            "concept": "Kinetic Sand & Amethyst Crystal Compilation",
            "video_title": "2-Clip Crisp ASMR Compilation",
            "caption": "Double tactile satisfaction!\n\n#ASMR #OddlySatisfying #Shorts",
            "video_prompt": "Clip 1 prompt " + ("x" * 90),
            "clip_prompts": [
                "Clip 1: Slicing iridescent pastel kinetic sand cubes on dark marble with crisp macro crunch. " + ("a" * 50),
                "Clip 2: Crushing sparkling amethyst crystal clusters into shimmering sand with sharp crackling audio. " + ("b" * 50),
            ],
        })

        connected_mock = [
            {"platform": "facebook", "account_id": "fb_glennbot_01", "account_name": "GlennBot Automations"},
            {"platform": "instagram", "account_id": "ig_glennbot_02", "account_name": "@glennbot.asmr"},
        ]

        # Test batch Magic Hour parallel create + wait + real FFmpeg stitch inside Pure n8n workflow
        mh_create_calls = []

        def _fake_mh_single_create(b):
            idx = len(mh_create_calls) + 1
            mh_create_calls.append(b)
            return {
                "status": "success",
                "project_id": f"mh_batch_{idx}",
                "id": f"mh_batch_{idx}",
                "project_ids": [f"mh_batch_{idx}"],
                "clip_count": 1,
                "credits_charged": 72,
                "model": b.get("model", "minimax-h3"),
                "resolution": b.get("resolution", "480p"),
                "aspect_ratio": "9:16",
                "end_seconds": b.get("end_seconds", 3.0),
                "audio": True,
            }

        def _fake_mh_get_project(pid):
            url = "https://cdn.magichour.ai/renders/clip1.mp4" if pid.endswith("_1") else "https://cdn.magichour.ai/renders/clip2.mp4"
            return {
                "status": "success",
                "project_id": pid,
                "render_status": "complete",
                "complete": True,
                "failed": False,
                "download_url": url,
            }

        with patch.object(ar, "_execute_glennbot_ask_ai_core", return_value={"status": "success", "reply": ai_multi_json, "model": "gemini-test"}), \
             patch.object(tmr, "_magic_hour_create_single_clip_sync", side_effect=_fake_mh_single_create), \
             patch.object(tmr, "magic_hour_get_video_project_sync", side_effect=_fake_mh_get_project), \
             patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(fr.HTTP_SESSION, "get", side_effect=_fake_download), \
             patch.object(fr, "_import_remote_url_to_files_vault_sync", side_effect=AssertionError("Single-clip importer must NOT run when clip_count=2!")), \
             patch.object(fr, "is_gdrive_authorized", return_value=False), \
             patch.object(fr, "_save_files_vault_store", return_value=True), \
             patch.object(ar, "refresh_connected_accounts_cache", return_value=connected_mock), \
             patch("routers.scheduler_routes._transfer_vault_file_to_zernio_media_item", return_value={"url": "https://media.zernio.com/asmr_stitched.mp4", "type": "video", "storage": "zernio"}), \
             patch("services.zernio_service.post_via_zernio", return_value=True) as m_pub, \
             patch.object(ar, "_dispatch_outbound_n8n_webhook_async", return_value=None), \
             patch.object(ar, "_save_automations_canvas_state", return_value=True):
            res = ar._execute_n8n_workflow_json_natively(
                wf_json,
                "trigger.asmr_video",
                {
                    "mode": "post_now",
                    "clip_count": 2,
                    "duration_seconds": 3,
                    "model": "minimax-h3",
                    "resolution": "480p",
                    "target_accounts": connected_mock,
                },
                is_test_run=False,
            )
            self.assertEqual(res["status"], "success", msg=f"Trace: {res.get('trace')}")
            self.assertEqual(len(mh_create_calls), 2, "Should create 2 separate Magic Hour clips")
            step_names = [s["node_name"] for s in res["trace"]]
            self.assertIn("IF Multiple Clips (Use FFmpeg)?", step_names)
            self.assertIn("FFmpeg Stitch Clips to Files Modal", step_names)
            self.assertNotIn("Save Temp Video to Files Modal", step_names)
            self.assertIn("Resolve Saved Temp File", step_names)
            self.assertIn("Publish Reel to Selected Social Pages", step_names)
            self.assertIn("Delete Temp Video from Files Modal", step_names)
            self.assertEqual(m_pub.call_count, 2)

            stitch_step = next(s for s in res["trace"] if s["node_name"] == "FFmpeg Stitch Clips to Files Modal")
            stitch_out = json.loads(stitch_step["output_preview"]) if stitch_step["output_preview"].endswith("}") else {}
            if stitch_out:
                self.assertTrue(stitch_out.get("stitched"))
                self.assertTrue(stitch_out.get("ffmpeg_used"))
                self.assertEqual(stitch_out.get("clip_count"), 2)
                self.assertGreaterEqual(float(stitch_out.get("duration_seconds") or 0), 1.7)
                # Confirm stitched temp file was cleaned up after both platforms succeeded!
                remaining_ids = {f.get("file_id") for f in (fr.FILES_VAULT_STORE.get("files") or [])}
                self.assertNotIn(stitch_out.get("file_id"), remaining_ids)


if __name__ == "__main__":
    unittest.main()
