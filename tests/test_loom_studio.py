"""Unit & integration tests for GlennBot Loom Studio (AI Studio Director + Pure JSON Automations)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.requests import Request as StarletteRequest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.loom_studio.edit_plan_runner import validate_edit_plan_dict
from services.loom_studio import job_manager as jm


def _make_mock_request(path: str, method: str = "GET", body_dict=None, query_string: str = ""):
    raw_body = json.dumps(body_dict).encode("utf-8") if body_dict is not None else b""

    async def _receive():
        return {"type": "http.request", "body": raw_body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query_string.encode("utf-8"),
        "headers": [(b"content-type", b"application/json"), (b"host", b"localhost:3000")],
        "scheme": "http",
        "server": ("localhost", 3000),
    }
    return StarletteRequest(scope, _receive)


def _make_valid_edit_plan() -> dict:
    return {
        "output_stem": "Client Demo: Lead Sync!",
        "voice": "en-US-AndrewNeural",
        "voice_rate": "+6%",
        "intro_spec": {
            "eyebrow": "GLENNBOT AUTOMATIONS",
            "title": "Instant Lead Sync",
            "subtitle": "Zero manual copy-paste",
        },
        "outro_spec": {
            "headline": "Automate Today",
            "subline": "Built with GlennBot",
            "cta": "Book a Demo",
        },
        "global_blurs": [
            {"x": 40, "y": 20, "w": 180, "h": 30, "start_src_t": 0.0, "end_src_t": 30.0}
        ],
        "chapters": [
            {
                "ch_id": "ch01_intro",
                "kind": "intro",
                "beats": [{"beat_id": "b1", "text": "Welcome to our automated lead sync demo."}],
            },
            {
                "ch_id": "ch02_demo",
                "kind": "demo",
                "lower_third_title": "Live Workflow",
                "lower_third_sub": "Triggered in real time",
                "beats": [
                    {
                        "beat_id": "b2",
                        "text": "Watch how incoming leads flow straight into the tracker.",
                        "clips": [
                            {
                                "clip_id": "c1",
                                "src_start": 1.0,
                                "src_end": 8.5,
                                "window_type": "tab",
                                "zoom": {"z0": 1.0, "z1": 1.15, "fx": 0.5, "fy": 0.45, "mode": "ease_in_out"},
                                "blurs": [{"x": 500, "y": 100, "w": 220, "h": 40}],
                                "badge_text": "LIVE",
                            }
                        ],
                    }
                ],
            },
            {
                "ch_id": "ch03_outro",
                "kind": "outro",
                "beats": [{"beat_id": "b3", "text": "Book your live workflow audit today."}],
            },
        ],
    }


class TestLoomStudio(unittest.TestCase):
    def test_workflow_json_structure_and_canonical_slot(self):
        wf_path = ROOT / "Loom_Studio_AIStudio_Video_Editor_Workflow.json"
        self.assertTrue(wf_path.is_file(), "Bundled Loom Studio Pure JSON workflow must exist at repo root")
        wf = json.loads(wf_path.read_text(encoding="utf-8"))

        self.assertEqual(wf.get("meta", {}).get("glennbot_workflow_version"), "1.1.1")
        nodes = wf.get("nodes") or []
        self.assertEqual(len(nodes), 14)

        webhook_nodes = [n for n in nodes if n.get("type") == "n8n-nodes-base.webhook"]
        self.assertEqual(len(webhook_nodes), 1)
        self.assertEqual(webhook_nodes[0]["parameters"]["path"], "trigger-loom-studio")

        if_nodes = [n for n in nodes if n.get("type") == "n8n-nodes-base.if"]
        self.assertEqual(len(if_nodes), 3)
        for n in if_nodes:
            self.assertEqual(n.get("typeVersion"), 2)
            self.assertIsInstance(n["parameters"]["conditions"]["conditions"], list)

        http_nodes = [n for n in nodes if n.get("type") == "n8n-nodes-base.httpRequest"]
        self.assertEqual(len(http_nodes), 5)
        urls = [n["parameters"]["url"] for n in http_nodes]
        self.assertTrue(any("/api/v1/loom-studio/extract-keyframes" in u for u in urls))
        self.assertTrue(any("/api/v1/loom-studio/prepare-polish" in u for u in urls))
        self.assertTrue(any("/api/v1/loom-studio/render-qa" in u for u in urls))
        self.assertTrue(any("/api/v1/loom-studio/render-final" in u for u in urls))
        self.assertTrue(any("/api/v1/loom-studio/save-to-vault" in u for u in urls))
        for n in http_nodes:
            headers = n["parameters"]["headerParameters"]["parameters"]
            api_hdr = next((h for h in headers if h.get("name") == "X-API-Key"), None)
            self.assertIsNotNone(api_hdr)
            self.assertEqual(api_hdr["value"], "gb_live_YOUR_GLENNBOT_API_KEY")

        from routers.automations_routes import _canonical_automation_slot
        from routers.internal_api_routes import _analyze_n8n_workflow_json, _auto_inject_credentials_into_workflow_json

        analysis = _analyze_n8n_workflow_json(wf)
        self.assertTrue(analysis["events"].get("trigger.loom_studio"))
        self.assertEqual(
            _canonical_automation_slot({"name": wf["name"], "workflow_json": wf}),
            "glennbot_loom_studio_video_editor",
        )

        # Credential injection preserves POST across all 4 atomic Loom Studio endpoints
        healed = _auto_inject_credentials_into_workflow_json(
            json.loads(json.dumps(wf)), "https://glennbot.2.29.196.54.sslip.io/api/v1"
        )
        for nd in healed["nodes"]:
            if nd.get("type") == "n8n-nodes-base.httpRequest":
                self.assertEqual(nd["parameters"]["method"], "POST")

    def test_validate_edit_plan_normalizes_and_merges_blurs(self):
        plan = _make_valid_edit_plan()
        norm, errs = validate_edit_plan_dict(
            plan,
            video_info={"width": 1280, "height": 720, "duration_sec": 45.0},
        )
        self.assertEqual(errs, [])
        self.assertIsNotNone(norm)
        self.assertEqual(norm["output_stem"], "Client_Demo_Lead_Sync")
        self.assertEqual(norm["voice"], "en-US-AndrewNeural")
        self.assertIn("tab", norm["crop_presets"])
        self.assertIn("popout", norm["crop_presets"])
        self.assertIn("full", norm["crop_presets"])
        demo_clip = norm["chapters"][1]["beats"][0]["clips"][0]
        self.assertEqual(len(demo_clip["blurs"]), 2)

    def test_validate_edit_plan_rejects_bad_timestamps_and_missing_demo_clips(self):
        bad_plan = _make_valid_edit_plan()
        bad_plan["chapters"][1]["beats"][0]["clips"][0]["src_start"] = 12.0
        bad_plan["chapters"][1]["beats"][0]["clips"][0]["src_end"] = 5.0
        norm, errs = validate_edit_plan_dict(
            bad_plan, video_info={"width": 1920, "height": 1080, "duration_sec": 30.0}
        )
        self.assertIsNone(norm)
        self.assertTrue(any("invalid timestamps" in e for e in errs))

        no_demo = {
            "chapters": [
                {"ch_id": "ch01", "kind": "intro", "beats": [{"beat_id": "b1", "text": "Only intro"}]}
            ]
        }
        norm2, errs2 = validate_edit_plan_dict(
            no_demo, video_info={"width": 1920, "height": 1080, "duration_sec": 30.0}
        )
        self.assertIsNone(norm2)
        self.assertTrue(any("demo" in e.lower() for e in errs2))

    def test_handoff_token_verification_and_path_traversal_guard(self):
        jid = "loom_test_sec_01"
        good_tok = "lt_super_secret_single_job_token_123"
        with jm._LOOM_JOBS_LOCK:
            jm._LOOM_JOBS_LOADED = True
            jm._LOOM_JOBS[jid] = {
                "job_id": jid,
                "handoff_token": good_tok,
                "token_expires_epoch": time.time() + 600,
                "token_revoked": False,
            }
        try:
            job, err, code = jm.verify_loom_handoff_token(jid, good_tok)
            self.assertEqual(code, 200)
            self.assertIsNone(err)
            self.assertEqual(job["job_id"], jid)

            _, err_bad, code_bad = jm.verify_loom_handoff_token(jid, "lt_wrong_token")
            self.assertEqual(code_bad, 401)
            self.assertTrue(bool(err_bad))

            with jm._LOOM_JOBS_LOCK:
                jm._LOOM_JOBS[jid]["token_expires_epoch"] = time.time() - 5
            with patch.object(jm, "_persist_jobs_locked"):
                _, err_exp, code_exp = jm.verify_loom_handoff_token(jid, good_tok)
            self.assertEqual(code_exp, 401)
            self.assertIn("expired", (err_exp or "").lower())

            with tempfile.TemporaryDirectory() as td:
                tmp_path = Path(td)
                with patch.object(jm, "_LOOM_TMP_ROOT", tmp_path):
                    inspect_dir = tmp_path / jid / "05_working_files" / "inspect"
                    inspect_dir.mkdir(parents=True, exist_ok=True)
                    valid_img = inspect_dir / "kf_001.png"
                    valid_img.write_bytes(b"\x89PNG\r\n\x1a\n")

                    self.assertEqual(
                        jm.resolve_safe_job_media_path(jid, "keyframes", "kf_001.png"),
                        valid_img.resolve(),
                    )
                    self.assertIsNone(jm.resolve_safe_job_media_path(jid, "keyframes", "../secret.png"))
                    self.assertIsNone(jm.resolve_safe_job_media_path(jid, "keyframes", "../../etc/passwd"))
                    self.assertIsNone(jm.resolve_safe_job_media_path(jid, "keyframes", "script.py"))
                    self.assertIsNone(jm.resolve_safe_job_media_path(jid, "unknown_kind", "kf_001.png"))
        finally:
            with jm._LOOM_JOBS_LOCK:
                jm._LOOM_JOBS.pop(jid, None)

    def test_save_to_vault_writes_admin_scope_revokes_token_and_cleans_temp(self):
        jid = "loom_test_vault_01"
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with patch.object(jm, "_LOOM_TMP_ROOT", tmp_path), patch.object(jm, "_persist_jobs_locked"):
                job_dir = tmp_path / jid
                out_dir = job_dir / "06_final_output"
                plan_dir = job_dir / "04_captions_and_plan"
                out_dir.mkdir(parents=True, exist_ok=True)
                plan_dir.mkdir(parents=True, exist_ok=True)

                mp4 = out_dir / "Demo_Polished.mp4"
                srt = out_dir / "Demo_Polished.srt"
                thumb = out_dir / "thumbnail.png"
                plan_file = plan_dir / "edit_plan.json"
                mp4.write_bytes(b"FAKE_MP4")
                srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
                thumb.write_bytes(b"FAKE_PNG")
                plan_file.write_text(json.dumps({"output_stem": "Demo_Polished"}), encoding="utf-8")

                with jm._LOOM_JOBS_LOCK:
                    jm._LOOM_JOBS_LOADED = True
                    jm._LOOM_JOBS[jid] = {
                        "job_id": jid,
                        "source_filename": "raw_loom.mp4",
                        "handoff_token": "lt_active_token_abc",
                        "token_expires_epoch": time.time() + 3600,
                        "token_revoked": False,
                        "save_edit_plan_to_vault": True,
                        "edit_plan": {"output_stem": "Demo_Polished"},
                        "render_result": {
                            "output_stem": "Demo_Polished",
                            "mp4_path": str(mp4),
                            "srt_path": str(srt),
                            "thumbnail_path": str(thumb),
                        },
                        "logs": [],
                    }

                saved_calls = []

                def _fake_save(**kwargs):
                    saved_calls.append(kwargs)
                    idx = len(saved_calls)
                    return {
                        "record": {
                            "file_id": f"file_mock_{idx}",
                            "filename": kwargs["filename"],
                            "size_human": "1.0 KB",
                        }
                    }

                try:
                    with patch("routers.files_routes.save_uploaded_bytes_to_files_vault", side_effect=_fake_save):
                        res = jm.save_loom_outputs_to_vault_sync(jid, cleanup_temp=True)

                    self.assertEqual(res["status"], "success")
                    self.assertEqual(res["saved_count"], 4)
                    self.assertTrue(
                        all(c["owner_scope"] == "" for c in saved_calls),
                        "All outputs must be saved to Admin Files Modal (owner_scope='')",
                    )
                    self.assertFalse(job_dir.exists(), "Temp job workspace must be auto-cleaned after vault save")

                    _, err, code = jm.verify_loom_handoff_token(jid, "lt_active_token_abc")
                    self.assertEqual(code, 401)
                    self.assertIn("revoked", (err or "").lower())
                finally:
                    with jm._LOOM_JOBS_LOCK:
                        jm._LOOM_JOBS.pop(jid, None)

    def test_routes_rbac_and_pure_json_paused_enforcement(self):
        from routers import loom_studio_routes as lsr

        # 1) Unauthenticated access to Admin Triggers routes must be blocked (401)
        with patch("routers.settings_rbac_routes._get_authenticated_dashboard_session", return_value=None):
            r_st = asyncio.run(lsr.api_triggers_loom_studio_status(_make_mock_request("/api/triggers/loom-studio/status")))
            self.assertEqual(r_st.status_code, 401)
            r_pr = asyncio.run(lsr.api_triggers_loom_studio_prepare(_make_mock_request("/api/triggers/loom-studio/prepare", "POST", {"source_file_id": "file_1"})))
            self.assertEqual(r_pr.status_code, 401)
            r_ap = asyncio.run(lsr.api_triggers_loom_studio_approve_render(_make_mock_request("/api/triggers/loom-studio/approve-render", "POST", {"job_id": "loom_1"})))
            self.assertEqual(r_ap.status_code, 401)

        # 2) Admin authenticated + paused workflow -> 409 strictly enforced
        paused_wf = {
            "found_in_automations": True,
            "workflow_id": "wf_loom",
            "workflow_name": "Loom Studio",
            "active": False,
            "canvas_active": False,
            "external_n8n_active": False,
        }
        deps_ok = {"ready_for_extract": True, "ready_for_render": True, "missing_extract": [], "missing_render": []}

        with patch.object(lsr, "_require_triggers_admin", return_value=None), \
             patch.object(lsr, "check_loom_studio_runtime_deps", return_value=deps_ok), \
             patch.object(lsr, "_find_loom_studio_workflow_status_sync", return_value=paused_wf):
            r_prep = asyncio.run(
                lsr.api_triggers_loom_studio_prepare(
                    _make_mock_request("/api/triggers/loom-studio/prepare", "POST", {"source_file_id": "file_1"})
                )
            )
            self.assertEqual(r_prep.status_code, 409)
            self.assertTrue(json.loads(r_prep.body).get("workflow_paused"))

            r_appr = asyncio.run(
                lsr.api_triggers_loom_studio_approve_render(
                    _make_mock_request("/api/triggers/loom-studio/approve-render", "POST", {"job_id": "loom_1"})
                )
            )
            self.assertEqual(r_appr.status_code, 409)
            self.assertTrue(json.loads(r_appr.body).get("workflow_paused"))

        # 3) Handoff submit plan: wrong token returns 401 BEFORE revealing paused status; valid token returns 409 when paused
        jid = "loom_test_route_01"
        tok = "lt_route_valid_tok_999"
        with jm._LOOM_JOBS_LOCK:
            jm._LOOM_JOBS_LOADED = True
            jm._LOOM_JOBS[jid] = {
                "job_id": jid,
                "handoff_token": tok,
                "token_expires_epoch": time.time() + 600,
                "token_revoked": False,
                "video_info": {"width": 1280, "height": 720, "duration_sec": 30.0},
            }
        try:
            with patch.object(lsr, "_find_loom_studio_workflow_status_sync", return_value=paused_wf):
                r_unauth = asyncio.run(
                    lsr.api_v1_loom_handoff_submit_plan(
                        jid,
                        _make_mock_request(
                            f"/api/v1/loom-studio/handoff/{jid}/plan",
                            "POST",
                            {"edit_plan": _make_valid_edit_plan()},
                            query_string="token=lt_bad_token",
                        ),
                        token="lt_bad_token",
                    )
                )
                self.assertEqual(r_unauth.status_code, 401)

                r_paused = asyncio.run(
                    lsr.api_v1_loom_handoff_submit_plan(
                        jid,
                        _make_mock_request(
                            f"/api/v1/loom-studio/handoff/{jid}/plan",
                            "POST",
                            {"edit_plan": _make_valid_edit_plan()},
                            query_string=f"token={tok}",
                        ),
                        token=tok,
                    )
                )
                self.assertEqual(r_paused.status_code, 409)
                self.assertTrue(json.loads(r_paused.body).get("workflow_paused"))
        finally:
            with jm._LOOM_JOBS_LOCK:
                jm._LOOM_JOBS.pop(jid, None)

    def test_automations_fastpath_executes_pure_json_branches(self):
        import main  # noqa: F401 - binds runtime helpers in routers.automations_routes
        from routers import automations_routes as ar

        wf_path = ROOT / "Loom_Studio_AIStudio_Video_Editor_Workflow.json"
        raw_wf = json.loads(wf_path.read_text(encoding="utf-8"))
        wf_record = {
            "id": "wf_loom_test",
            "name": raw_wf["name"],
            "active": True,
            "workflow_json": raw_wf,
            "events": {"trigger.loom_studio": True},
        }

        calls = []

        def _fake_extract(**kwargs):
            calls.append(("extract", kwargs))
            return {
                "status": "success",
                "job_id": kwargs.get("job_id"),
                "keyframe_count": 12,
                "magic_trigger": "LOOM_STUDIO_RUN ...",
            }

        def _fake_qa(job_id):
            calls.append(("render_qa", job_id))
            return {"status": "success", "job_id": job_id, "qa_previews": ["qa_01.png"]}

        def _fake_final(job_id):
            calls.append(("render_final", job_id))
            return {"status": "success", "job_id": job_id, "output_stem": "Demo_Polished"}

        def _fake_save(job_id, cleanup_temp=True):
            calls.append(("save_vault", job_id, cleanup_temp))
            return {"status": "success", "job_id": job_id, "saved_count": 3, "saved_vault_outputs": []}

        def _fake_polish(**kwargs):
            calls.append(("prepare_polish", kwargs.get("job_id"), kwargs.get("polish_feedback")))
            return {"status": "success", "job_id": kwargs.get("job_id"), "polish_round": 1, "audit_frame_count": 16, "magic_trigger": "LOOM_STUDIO_POLISH ..."}

        with patch("services.loom_studio.create_or_extract_loom_job_sync", side_effect=_fake_extract), \
             patch("services.loom_studio.render_loom_qa_previews_sync", side_effect=_fake_qa), \
             patch("services.loom_studio.render_loom_final_video_sync", side_effect=_fake_final), \
             patch("services.loom_studio.save_loom_outputs_to_vault_sync", side_effect=_fake_save), \
             patch("services.loom_studio.prepare_loom_polish_round_sync", side_effect=_fake_polish):
            # Branch 1: action=prepare
            res1 = ar._execute_n8n_workflow_json_natively(
                raw_wf,
                "trigger.loom_studio",
                {"action": "prepare", "job_id": "loom_fp_1", "source_file_id": "file_123", "mode": "pause_qa"},
                is_test_run=False,
                workflow_id="wf_loom_test",
            )
            self.assertEqual(res1.get("status"), "success")

            # Branch 2: action=plan_submitted (pause_qa -> render_qa only)
            res2 = ar._execute_n8n_workflow_json_natively(
                raw_wf,
                "trigger.loom_studio",
                {"action": "plan_submitted", "job_id": "loom_fp_1", "skip_qa_pause": False},
                is_test_run=False,
                workflow_id="wf_loom_test",
            )
            self.assertEqual(res2.get("status"), "success")

            # Branch 3: action=approve_render (-> render_final -> save_to_vault)
            res3 = ar._execute_n8n_workflow_json_natively(
                raw_wf,
                "trigger.loom_studio",
                {"action": "approve_render", "job_id": "loom_fp_1", "skip_qa_pause": True},
                is_test_run=False,
                workflow_id="wf_loom_test",
            )
            self.assertEqual(res3.get("status"), "success")

            # Branch 4: action=plan_submitted with Full Autopilot (skip_qa_pause=True -> render_final -> save_to_vault)
            res4 = ar._execute_n8n_workflow_json_natively(
                raw_wf,
                "trigger.loom_studio",
                {"action": "plan_submitted", "job_id": "loom_fp_2", "skip_qa_pause": True},
                is_test_run=False,
                workflow_id="wf_loom_test",
            )
            self.assertEqual(res4.get("status"), "success")

            # Branch 5: action=prepare_polish (-> prepare_polish)
            res5 = ar._execute_n8n_workflow_json_natively(
                raw_wf,
                "trigger.loom_studio",
                {"action": "prepare_polish", "job_id": "loom_fp_1", "polish_feedback": "Fix tab bleed at 1:20"},
                is_test_run=False,
                workflow_id="wf_loom_test",
            )
            self.assertEqual(res5.get("status"), "success")

        stages = [c[0] for c in calls]
        self.assertEqual(stages, ["extract", "render_qa", "render_final", "save_vault", "render_final", "save_vault", "prepare_polish"])

    def test_render_final_auto_rehydrates_missing_raw_video_from_vault(self):
        jid = "loom_test_rehydrate_01"
        plan = _make_valid_edit_plan()
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with patch.object(jm, "_LOOM_TMP_ROOT", tmp_path), patch.object(jm, "_persist_jobs_locked"):
                with jm._LOOM_JOBS_LOCK:
                    jm._LOOM_JOBS_LOADED = True
                    jm._LOOM_JOBS[jid] = {
                        "job_id": jid,
                        "source_file_id": "file_sys01",
                        "source_filename": "SYS01.mp4",
                        "edit_plan": plan,
                        "video_info": {"width": 1280, "height": 720, "duration_sec": 30.0},
                        "logs": [],
                    }

                seen_raw_exists = {}

                def _fake_run_edit_plan(job_dir, raw_name, edit_plan, preview_only=False):
                    raw_p = job_dir / "01_raw_video" / raw_name
                    plan_p = job_dir / "04_captions_and_plan" / "edit_plan.json"
                    seen_raw_exists["raw_bytes"] = raw_p.read_bytes() if raw_p.is_file() else b""
                    seen_raw_exists["plan_exists"] = plan_p.is_file()
                    return {
                        "output_stem": "SYS01_Polished",
                        "mp4_path": str(job_dir / "06_final_output" / "SYS01_Polished.mp4"),
                        "srt_path": str(job_dir / "06_final_output" / "SYS01_Polished.srt"),
                        "thumbnail_path": str(job_dir / "06_final_output" / "thumbnail.png"),
                        "qa_final": [],
                    }

                try:
                    deps_ok = {"ready_for_extract": True, "ready_for_render": True, "missing_extract": [], "missing_render": []}
                    with patch.object(jm, "check_loom_studio_runtime_deps", return_value=deps_ok), \
                         patch("routers.files_routes.read_vault_file_bytes_by_id", return_value=(b"REHYDRATED_MP4", {"file_id": "file_sys01", "owner_scope": ""})), \
                         patch.object(jm, "run_edit_plan", side_effect=_fake_run_edit_plan):
                        res = jm.render_loom_final_video_sync(jid)

                    self.assertEqual(res["status"], "success")
                    self.assertEqual(seen_raw_exists.get("raw_bytes"), b"REHYDRATED_MP4")
                    self.assertTrue(seen_raw_exists.get("plan_exists"))
                finally:
                    with jm._LOOM_JOBS_LOCK:
                        jm._LOOM_JOBS.pop(jid, None)

    def test_prepare_polish_round_builds_polish_handoff_payload(self):
        jid = "loom_test_polish_01"
        plan = _make_valid_edit_plan()
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with patch.object(jm, "_LOOM_TMP_ROOT", tmp_path), patch.object(jm, "_persist_jobs_locked"):
                job_dir = tmp_path / jid
                audit_dir = job_dir / "05_working_files" / "qa_final"
                inspect_dir = job_dir / "05_working_files" / "inspect"
                audit_dir.mkdir(parents=True, exist_ok=True)
                inspect_dir.mkdir(parents=True, exist_ok=True)
                (audit_dir / "audit_sheet_01.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                (audit_dir / "audit_01_003.00s.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                (inspect_dir / "inspect_sheet_1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                (inspect_dir / "frame_001_000.50s.png").write_bytes(b"\x89PNG\r\n\x1a\n")

                with jm._LOOM_JOBS_LOCK:
                    jm._LOOM_JOBS_LOADED = True
                    jm._LOOM_JOBS[jid] = {
                        "job_id": jid,
                        "source_file_id": "file_raw_1",
                        "source_filename": "SYS01.mp4",
                        "edited_video_file_id": "file_ed_1",
                        "edited_video_filename": "SYS01_Polished.mp4",
                        "edit_plan": plan,
                        "video_info": {"width": 1280, "height": 720, "duration_sec": 518.0},
                        "public_base_url": "https://app.glennardtasico.com",
                        "logs": [],
                    }
                try:
                    deps_ok = {"ready_for_extract": True, "ready_for_render": True, "missing_extract": [], "missing_render": []}
                    with patch.object(jm, "check_loom_studio_runtime_deps", return_value=deps_ok):
                        res = jm.prepare_loom_polish_round_sync(
                            job_id=jid,
                            polish_feedback="Replace AI Studio tab clip at 1:20 and hide bottom-left popup",
                            public_base_url="https://app.glennardtasico.com",
                        )
                    self.assertEqual(res["status"], "success")
                    self.assertEqual(res["polish_round"], 1)
                    self.assertIn("LOOM_STUDIO_POLISH", res["magic_trigger"])

                    with jm._LOOM_JOBS_LOCK:
                        tok = jm._LOOM_JOBS[jid]["handoff_token"]
                    handoff, code = jm.get_loom_handoff_payload_sync(jid, tok, "https://app.glennardtasico.com")
                    self.assertEqual(code, 200)
                    self.assertEqual(handoff["handoff_mode"], "polish")
                    self.assertEqual(handoff["polish_round"], 1)
                    self.assertIn("previous_edit_plan", handoff)
                    self.assertEqual(len(handoff["rendered_audit_sheet_urls"]), 1)
                    self.assertIn("/audit/audit_sheet_01.png", handoff["rendered_audit_sheet_urls"][0])
                    self.assertIn("POST-RENDER POLISH ROUND #1", handoff["agent_instructions"])
                finally:
                    with jm._LOOM_JOBS_LOCK:
                        jm._LOOM_JOBS.pop(jid, None)

    def test_polish_revision_auto_deletes_previous_vault_outputs_but_protects_raw_source(self):
        jid = "loom_test_replace_01"
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with patch.object(jm, "_LOOM_TMP_ROOT", tmp_path), patch.object(jm, "_persist_jobs_locked"):
                job_dir = tmp_path / jid
                out_dir = job_dir / "06_final_output"
                out_dir.mkdir(parents=True, exist_ok=True)
                mp4 = out_dir / "SYS01_Polished.mp4"
                srt = out_dir / "SYS01_Polished.srt"
                mp4.write_bytes(b"REVISED_MP4")
                srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nRevised\n", encoding="utf-8")

                with jm._LOOM_JOBS_LOCK:
                    jm._LOOM_JOBS_LOADED = True
                    jm._LOOM_JOBS[jid] = {
                        "job_id": jid,
                        "source_file_id": "file_raw_protected",
                        "source_filename": "SYS01.mp4",
                        "edited_video_file_id": "file_old_mp4",
                        "saved_vault_outputs": [
                            {"role": "video", "file_id": "file_old_mp4", "filename": "SYS01_v1.mp4"},
                            {"role": "captions", "file_id": "file_old_srt", "filename": "SYS01_v1.srt"},
                            {"role": "video", "file_id": "file_raw_protected", "filename": "SYS01.mp4"},
                        ],
                        "save_edit_plan_to_vault": False,
                        "edit_plan": {"output_stem": "SYS01_Polished"},
                        "render_result": {
                            "output_stem": "SYS01_Polished",
                            "mp4_path": str(mp4),
                            "srt_path": str(srt),
                        },
                        "logs": [],
                    }

                save_counter = [0]

                def _fake_save(**kwargs):
                    save_counter[0] += 1
                    return {"record": {"file_id": f"file_new_{save_counter[0]}", "filename": kwargs["filename"], "size_human": "2.0 MB"}}

                deleted_ids = []

                def _fake_delete(fid):
                    deleted_ids.append(fid)
                    return {"status": "success", "deleted": True, "deleted_file_id": fid}

                try:
                    with patch("routers.files_routes.save_uploaded_bytes_to_files_vault", side_effect=_fake_save), \
                         patch("routers.files_routes._delete_vault_file_internal", side_effect=_fake_delete):
                        res = jm.save_loom_outputs_to_vault_sync(jid, cleanup_temp=True)

                    self.assertEqual(res["status"], "success")
                    self.assertEqual(res["saved_count"], 2)
                    self.assertEqual(res["replaced_previous_count"], 2)
                    self.assertEqual(deleted_ids, ["file_old_mp4", "file_old_srt"])
                    self.assertNotIn("file_raw_protected", deleted_ids)
                finally:
                    with jm._LOOM_JOBS_LOCK:
                        jm._LOOM_JOBS.pop(jid, None)

    def test_motion_graphics_schema_validation_and_backward_compat_defaults(self):
        # 1) Legacy plan without any motion_graphics keys gets full auto defaults
        legacy = _make_valid_edit_plan()
        norm_legacy, errs_legacy = validate_edit_plan_dict(
            legacy, video_info={"width": 1280, "height": 720, "duration_sec": 45.0}
        )
        self.assertEqual(errs_legacy, [])
        self.assertTrue(norm_legacy["motion_graphics"]["show_step_bar"])
        self.assertTrue(norm_legacy["motion_graphics"]["show_audio_waveform"])
        self.assertTrue(norm_legacy["motion_graphics"]["living_backdrop"])
        self.assertEqual(norm_legacy["chapters"][1]["l3_position"], "bottom_left")
        self.assertEqual(norm_legacy["chapters"][1]["motion_transition"], "zoom_fade")
        self.assertGreaterEqual(norm_legacy["crop_presets"]["tab"]["box_y"], 42)

        # 2) Full motion graphics plan normalizes colors, clamps coords, and preserves callouts & stat_cards
        rich = _make_valid_edit_plan()
        rich["motion_graphics"] = {"show_step_bar": True, "show_audio_waveform": False, "living_backdrop": True}
        rich["chapters"][1]["l3_position"] = "top_left"
        rich["chapters"][1]["motion_transition"] = "slide_left"
        rich["chapters"][1]["stat_cards"] = [
            {"value": "85%", "label": "FASTER FOLLOW-UP", "accent": "emerald", "position": "top_right", "start_u": 0.1, "end_u": 0.9},
            {"value": "", "label": "IGNORED EMPTY"},
        ]
        rich["chapters"][1]["beats"][0]["clips"][0]["callouts"] = [
            {"kind": "spotlight", "x": 400, "y": 200, "w": 300, "h": 120, "label": "Trigger Panel", "color": "#00F0FF"},
            {"kind": "click", "x": 640, "y": 360, "color": "amber", "label": "Click Run"},
            {"kind": "arrow", "x": 1200, "y": 680, "w": 500, "h": 200, "color": [139, 92, 246]},
        ]
        rich["chapters"][1]["beats"][0]["clips"][0]["stat_cards"] = [
            {"value": "$1,250+", "label": "SAVED MONTHLY", "accent": "#10B981", "position": "bottom_right"}
        ]
        norm_rich, errs_rich = validate_edit_plan_dict(
            rich, video_info={"width": 1280, "height": 720, "duration_sec": 45.0}
        )
        self.assertEqual(errs_rich, [])
        self.assertFalse(norm_rich["motion_graphics"]["show_audio_waveform"])
        ch_demo = norm_rich["chapters"][1]
        self.assertEqual(ch_demo["l3_position"], "top_left")
        self.assertEqual(ch_demo["motion_transition"], "slide_left")
        self.assertEqual(len(ch_demo["stat_cards"]), 1)
        self.assertEqual(ch_demo["stat_cards"][0]["accent"], [16, 185, 129])
        clip = ch_demo["beats"][0]["clips"][0]
        self.assertEqual(len(clip["callouts"]), 3)
        self.assertEqual(clip["callouts"][0]["color"], [0, 240, 255])
        self.assertEqual(clip["callouts"][1]["w"], 36)  # default click size
        self.assertEqual(clip["callouts"][1]["color"], [245, 158, 11])
        self.assertEqual(clip["callouts"][2]["w"], 80)  # clamped to 1280 - 1200
        self.assertEqual(clip["callouts"][2]["h"], 40)  # clamped to 720 - 680
        self.assertEqual(len(clip["stat_cards"]), 1)
        self.assertEqual(clip["stat_cards"][0]["position"], "bottom_right")

    def test_motion_math_projection_stat_counter_easing_and_waveform(self):
        from services.loom_studio.motion_math import (
            compute_callout_envelope,
            compute_waveform_bars,
            ease_out_back,
            interpolate_stat_value,
            project_source_rect_to_canvas,
        )

        # Projection at zoom=1.0 maps source rect linearly into studio box
        cx, cy, cw, ch = project_source_rect_to_canvas(
            x=640, y=360, w=128, h=72,
            src_x=0, src_y=0, src_w=1280, src_h=720,
            box_x=64, box_y=48, box_w=1792, box_h=896,
            zoom=1.0, fx=0.5, fy=0.5,
        )
        self.assertAlmostEqual(cx, 64 + 896.0, places=2)
        self.assertAlmostEqual(cy, 48 + 448.0, places=2)
        self.assertAlmostEqual(cw, 179.2, places=2)
        self.assertAlmostEqual(ch, 89.6, places=2)

        # Projection at zoom=2.0 centered at (0.5, 0.5) doubles width/height and keeps center fixed
        cx2, cy2, cw2, ch2 = project_source_rect_to_canvas(
            x=640, y=360, w=128, h=72,
            src_x=0, src_y=0, src_w=1280, src_h=720,
            box_x=64, box_y=48, box_w=1792, box_h=896,
            zoom=2.0, fx=0.5, fy=0.5,
        )
        self.assertAlmostEqual(cx2, 64 + 896.0, places=2)
        self.assertAlmostEqual(cy2, 48 + 448.0, places=2)
        self.assertAlmostEqual(cw2, 358.4, places=2)
        self.assertAlmostEqual(ch2, 179.2, places=2)

        # Spring overshoot ease_out_back peaks > 1.0 mid-curve and lands at 1.0
        self.assertAlmostEqual(ease_out_back(0.0), 0.0, places=4)
        self.assertGreater(ease_out_back(0.6), 1.0)
        self.assertAlmostEqual(ease_out_back(1.0), 1.0, places=4)

        # Animated stat counter preserves formatting, commas, decimals, and prefixes/suffixes
        self.assertEqual(interpolate_stat_value("85% Faster", 0.0), "0% Faster")
        self.assertEqual(interpolate_stat_value("85% Faster", 1.0), "85% Faster")
        self.assertEqual(interpolate_stat_value("$1,200+", 1.0), "$1,200+")
        mid_money = interpolate_stat_value("$1,200+", 0.5)
        self.assertTrue(mid_money.startswith("$") and mid_money.endswith("+"))
        self.assertIn(".", interpolate_stat_value("3.2x ROI", 0.5))
        self.assertEqual(interpolate_stat_value("AUTO", 0.5), "AUTO")

        # Callout envelope gates cleanly
        self.assertEqual(compute_callout_envelope(0.02, 0.10, 0.90)[0], False)
        active, lp, op = compute_callout_envelope(0.50, 0.10, 0.90)
        self.assertTrue(active)
        self.assertAlmostEqual(lp, 0.5, places=3)
        self.assertAlmostEqual(op, 1.0, places=3)

        # Live waveform equalizer returns 16 bars reacting strongly to voice RMS
        quiet_bars = compute_waveform_bars(0.0, frame_idx=10, num_bars=16)
        loud_bars = compute_waveform_bars(0.85, frame_idx=10, num_bars=16)
        self.assertEqual(len(quiet_bars), 16)
        self.assertEqual(len(loud_bars), 16)
        self.assertGreater(sum(loud_bars), sum(quiet_bars) * 2.5)

    def test_tts_resilience_helpers(self):
        from services.loom_studio.tts_utils import (
            build_fallback_voice_chain,
            estimate_word_boundaries,
            sanitize_tts_text,
            split_tts_chunks,
        )

        # SSML-breaking chars are safely normalized
        cleaned = sanitize_tts_text("Step 1 — Fast & <clean> “AI”\tsync…")
        self.assertNotIn("&", cleaned)
        self.assertNotIn("<", cleaned)
        self.assertNotIn(">", cleaned)
        self.assertIn("and", cleaned)

        # Same-gender fallback chains preserve requested voice first
        male_chain = build_fallback_voice_chain("en-US-AndrewNeural")
        self.assertEqual(male_chain[0], "en-US-AndrewNeural")
        self.assertIn("en-US-GuyNeural", male_chain)
        self.assertNotIn("en-US-JennyNeural", male_chain)

        female_chain = build_fallback_voice_chain("en-US-JennyNeural")
        self.assertEqual(female_chain[0], "en-US-JennyNeural")
        self.assertIn("en-US-AriaNeural", female_chain)
        self.assertNotIn("en-US-GuyNeural", female_chain)

        # Chunking respects max_chars cleanly
        long_txt = " ".join([f"Sentence number {i} demonstrates automated lead sync." for i in range(12)])
        chunks = split_tts_chunks(long_txt, max_chars=160)
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(len(c) <= 160 for c in chunks))

        # Word boundary estimation produces monotonic timings covering total_dur
        wb = estimate_word_boundaries("Welcome to GlennBot Automations.", 2.4)
        self.assertEqual(len(wb), 4)
        self.assertTrue(all(w.get("estimated") for w in wb))
        self.assertAlmostEqual(wb[0]["start"], 0.0, places=3)
        self.assertLessEqual(wb[-1]["start"] + wb[-1]["dur"], 2.41)

    def test_scroll_tracker_and_stat_card_collision_avoidance(self):
        from services.loom_studio.motion_math import (
            pick_non_overlapping_corner,
            step_scroll_tracker,
        )

        # 1) Static UI with minor noise/typing stays locked with zero micro-jitter
        nx, ny, lost, vis = step_scroll_tracker(
            cur_x=400.0, cur_y=300.0,
            best_x=401.5, best_y=301.2,
            score_best=0.92, score_stay=0.91,
            lost_frames=0, vis_mult=1.0,
        )
        self.assertEqual((nx, ny, lost, vis), (400.0, 300.0, 0, 1.0))

        # 2) Genuine mouse-wheel scroll snaps rapidly toward scrolled UI position
        nx2, ny2, lost2, vis2 = step_scroll_tracker(
            cur_x=400.0, cur_y=300.0,
            best_x=400.0, best_y=180.0,
            score_best=0.94, score_stay=0.20,
            lost_frames=0, vis_mult=1.0,
        )
        self.assertEqual(lost2, 0)
        self.assertEqual(vis2, 1.0)
        self.assertLess(ny2, 210.0)  # Snaps 85% toward y=180 immediately

        # 3) Element scrolls off-screen -> fades out smoothly after patience window
        cur_lost, cur_vis = 0, 1.0
        for _ in range(10):
            _, _, cur_lost, cur_vis = step_scroll_tracker(
                cur_x=400.0, cur_y=180.0,
                best_x=400.0, best_y=180.0,
                score_best=0.22, score_stay=0.22,
                lost_frames=cur_lost, vis_mult=cur_vis,
            )
        self.assertGreaterEqual(cur_lost, 10)
        self.assertEqual(cur_vis, 0.0)

        # 4) Stat card avoids right-side Inspector callout box automatically
        right_inspector_rect = (1440.0, 120.0, 1840.0, 760.0)
        picked = pick_non_overlapping_corner(
            preferred="top_right",
            box_x=64, box_y=48, box_w=1792, box_h=888,
            card_w=240, card_h=86,
            occupied_rects=[right_inspector_rect],
        )
        self.assertEqual(picked, "bottom_left")

        # When top_right is clear, preferred corner is preserved
        picked_clear = pick_non_overlapping_corner(
            preferred="top_right",
            box_x=64, box_y=48, box_w=1792, box_h=888,
            card_w=240, card_h=86,
            occupied_rects=[(100.0, 150.0, 500.0, 600.0)],
        )
        self.assertEqual(picked_clear, "top_right")

        # 5) Edit plan validator preserves track_scroll default, optional end_x/end_y, and anchor_src_t
        plan = _make_valid_edit_plan()
        plan["chapters"][1]["beats"][0]["clips"][0]["callouts"] = [
            {"kind": "box", "x": 300, "y": 400, "w": 260, "h": 110, "anchor_src_t": 2.5},
            {"kind": "spotlight", "x": 300, "y": 400, "w": 260, "h": 110, "track_scroll": False, "end_y": 240},
        ]
        norm, errs = validate_edit_plan_dict(plan, video_info={"width": 1280, "height": 720, "duration_sec": 30.0})
        self.assertEqual(errs, [])
        c0, c1 = norm["chapters"][1]["beats"][0]["clips"][0]["callouts"]
        self.assertTrue(c0["track_scroll"])
        self.assertIsNone(c0["end_y"])
        self.assertEqual(c0["anchor_src_t"], 2.5)
        self.assertFalse(c1["track_scroll"])
        self.assertEqual(c1["end_y"], 240)
        self.assertIsNone(c1["anchor_src_t"])

    def test_v2_dual_strip_frame_scroll_consensus(self):
        from services.loom_studio.motion_math import resolve_frame_scroll_delta

        # 1) Both upper & lower inset strips agree on -45px upward scroll -> 1.0x immediate delta (zero lag!)
        dx, dy, lost, vis = resolve_frame_scroll_delta(
            candidates=[
                (0.0, -44.5, 0.96, 0.24),
                (0.0, -45.5, 0.94, 0.22),
            ],
            lost_frames=0,
            vis_mult=1.0,
        )
        self.assertEqual(lost, 0)
        self.assertEqual(vis, 1.0)
        self.assertAlmostEqual(dx, 0.0, places=2)
        self.assertAlmostEqual(dy, -45.0, delta=0.6)

        # 2) Upper strip is still (e.g. sticky modal header) or clipped at top, lower strip scrolled -38px -> tracks cleanly
        dx2, dy2, lost2, vis2 = resolve_frame_scroll_delta(
            candidates=[
                (0.0, 0.0, 1.0, 1.0),
                (0.0, -38.0, 0.92, 0.28),
            ],
            lost_frames=0,
            vis_mult=1.0,
        )
        self.assertEqual(lost2, 0)
        self.assertEqual(vis2, 1.0)
        self.assertAlmostEqual(dy2, -38.0, places=2)

        # 3) Mouse hover / cursor flicker over static modal -> high score_stay keeps box rock-steady (0, 0)
        dx3, dy3, lost3, vis3 = resolve_frame_scroll_delta(
            candidates=[
                (0.5, -1.5, 0.95, 0.93),
                (0.0, 0.5, 0.97, 0.96),
            ],
            lost_frames=0,
            vis_mult=1.0,
        )
        self.assertEqual((dx3, dy3, lost3, vis3), (0.0, 0.0, 0, 1.0))

        # 4) Cut scene / modal closed -> low match scores trigger smooth fade-out to vis=0.0
        cur_lost, cur_vis = 0, 1.0
        for _ in range(10):
            dx4, dy4, cur_lost, cur_vis = resolve_frame_scroll_delta(
                candidates=[(0.0, 12.0, 0.18, 0.15), (0.0, -8.0, 0.21, 0.19)],
                lost_frames=cur_lost,
                vis_mult=cur_vis,
            )
            self.assertEqual((dx4, dy4), (0.0, 0.0))
        self.assertEqual(cur_vis, 0.0)

    def test_script_xlsx_context_ranking_and_handoff_embedding(self):
        import io
        import zipfile
        from services.loom_studio.script_context import (
            build_script_context_from_sheets,
            load_script_context_for_loom_job,
            parse_xlsx_bytes_to_sheets,
        )

        # 1) Pure-stdlib ZIP/XML .xlsx parser handles real OOXML workbooks without openpyxl
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>Keywords</t></si><si><t>Reference Script</t></si>"
                "<si><t>sys-03, batch email, compose.xlsx</t></si>"
                "<si><t>SYS-03 automates CRM Contact Hub and personalized batch Gmail outreach via Compose.xlsx.</t></si>"
                "<si><t>sys-05, vapi, voice receptionist</t></si>"
                "<si><t>SYS-05 runs VAPI AI Voice Receptionist with live Google Meet booking.</t></si>"
                "<si><t>who are you, glennbot</t></si>"
                "<si><t>GlennBot Automations is built by Glennard Tasico.</t></si>"
                "</sst>",
            )
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Script" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                '<row r="3"><c r="A3" t="s"><v>4</v></c><c r="B3" t="s"><v>5</v></c></row>'
                '<row r="4"><c r="A4" t="s"><v>6</v></c><c r="B4" t="s"><v>7</v></c></row>'
                "</sheetData></worksheet>",
            )

        sheets = parse_xlsx_bytes_to_sheets(buf.getvalue())
        self.assertEqual(len(sheets), 1)
        self.assertEqual(sheets[0]["name"], "Script")
        self.assertEqual(len(sheets[0]["rows"]), 4)

        # 2) Alias-aware ranking puts SYS-03 row #1 for 'SYS03_Raw.mp4' and includes brand overview
        ctx = build_script_context_from_sheets(
            source_name="Script.xlsx",
            source_type="spreadsheet_modal",
            source_id="wb:wb_script",
            sheets=sheets,
            source_filename="SYS03_Raw.mp4",
            guidance="Highlight personalized email composer",
        )
        self.assertGreaterEqual(ctx["matched_count"], 1)
        self.assertIn("SYS-03", ctx["matched_rows"][0]["content"])
        self.assertIn("Compose.xlsx", ctx["formatted_context"])
        self.assertTrue(any("GlennBot" in r["content"] for r in ctx["brand_overview_rows"]))

        # 3) Explicit opt-out ('none') returns None
        self.assertIsNone(load_script_context_for_loom_job(script_source="none", source_filename="SYS03.mp4"))

        # 4) Handoff payload embeds script_context and injects Script.xlsx instructions
        jid = "loom_test_script_handoff_01"
        tok = "lt_script_ctx_tok_123"
        fake_store = {
            "workbooks": [
                {
                    "workbook_id": "wb_script_main",
                    "title": "Script.xlsx",
                    "owner_scope": "",
                    "sheets": [
                        {
                            "name": "Sheet1",
                            "cells": {
                                "A1": "Keywords",
                                "B1": "Reference Script",
                                "A2": "sys-04, paypal, receipt, paid customer.xlsx",
                                "B2": "SYS-04 processes PayPal checkout and logs paid customers live into Paid Customer.xlsx.",
                            },
                        }
                    ],
                }
            ]
        }
        with jm._LOOM_JOBS_LOCK:
            jm._LOOM_JOBS_LOADED = True
            jm._LOOM_JOBS[jid] = {
                "job_id": jid,
                "source_filename": "SYS04_Demo.mp4",
                "guidance": "Focus on PayPal receipt sync",
                "script_source": "auto",
                "handoff_token": tok,
                "token_expires_epoch": time.time() + 600,
                "token_revoked": False,
                "video_info": {"width": 1280, "height": 720, "duration_sec": 60.0},
            }
        try:
            with patch("routers.spreadsheet_routes._load_spreadsheets_store", return_value=fake_store):
                payload, code = jm.get_loom_handoff_payload_sync(jid, tok, "https://app.glennardtasico.com")
            self.assertEqual(code, 200)
            self.assertIsNotNone(payload.get("script_context"))
            self.assertEqual(payload["script_context"]["source_name"], "Script.xlsx")
            self.assertIn("Paid Customer.xlsx", payload["script_context"]["formatted_context"])
            self.assertIn("KNOWLEDGE BASE CONTEXT ATTACHED (Script.xlsx)", payload["agent_instructions"])
        finally:
            with jm._LOOM_JOBS_LOCK:
                jm._LOOM_JOBS.pop(jid, None)


if __name__ == "__main__":
    unittest.main()
