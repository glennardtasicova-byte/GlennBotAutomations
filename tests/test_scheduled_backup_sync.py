import json
import os
import unittest
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler

from services.automation_schedule_service import (
    SCHEDULE_JOB_ID_PREFIX,
    extract_schedule_triggers_from_workflow,
    sync_scheduled_automation_workflows,
)
from services.postgres_backup_sync_service import (
    evaluate_backup_sync_guard,
    filter_pg_dump_sql_for_supabase,
    mask_postgres_credentials,
    run_hetzner_to_supabase_backup_sync,
)


class TestScheduledBackupSync(unittest.TestCase):
    def setUp(self):
        wf_path = Path(__file__).resolve().parent.parent / "Daily_3AM_Hetzner_to_Supabase_Backup_Sync_Workflow.json"
        self.backup_wf_json = json.loads(wf_path.read_text(encoding="utf-8"))

    def test_extract_daily_3am_schedule_trigger(self):
        specs = extract_schedule_triggers_from_workflow(self.backup_wf_json)
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec["mode"], "cron")
        self.assertEqual(spec["hour"], 3)
        self.assertEqual(spec["minute"], 0)
        self.assertEqual(spec["timezone"], "Asia/Manila")
        self.assertIn("03:00 AM", spec["label"])

    def test_extract_cron_interval_and_disabled_nodes(self):
        wf = {
            "settings": {"timezone": "Asia/Manila"},
            "nodes": [
                {
                    "name": "Disabled Cron",
                    "type": "n8n-nodes-base.scheduleTrigger",
                    "disabled": True,
                    "parameters": {"rule": {"interval": [{"field": "days", "triggerAtHour": 2}]}},
                },
                {
                    "name": "Every 30m",
                    "type": "n8n-nodes-base.scheduleTrigger",
                    "parameters": {"rule": {"interval": [{"field": "minutes", "minutesInterval": 30}]}},
                },
                {
                    "name": "Custom Cron",
                    "type": "n8n-nodes-base.scheduleTrigger",
                    "parameters": {"rule": {"interval": [{"field": "cronExpression", "expression": "15 4 * * 1-5"}]}},
                },
            ],
        }
        specs = extract_schedule_triggers_from_workflow(wf)
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0]["mode"], "interval")
        self.assertEqual(specs[0]["minutes"], 30)
        self.assertEqual(specs[1]["mode"], "cron_expr")
        self.assertEqual(specs[1]["hour"], "4")
        self.assertEqual(specs[1]["minute"], "15")

    def test_apscheduler_register_pause_and_delete_preserves_other_jobs(self):
        sched = BackgroundScheduler(timezone="Asia/Manila")
        sched.add_job(lambda: None, "interval", hours=24, id="social_post_job_1")

        wf_active = {
            "id": "wf_daily_backup",
            "name": "Daily 3AM Backup",
            "active": True,
            "workflow_json": self.backup_wf_json,
        }
        res_add = sync_scheduled_automation_workflows([wf_active], sched)
        self.assertEqual(len(res_add["registered"]), 1)
        job_ids = {j.id for j in sched.get_jobs()}
        self.assertIn("social_post_job_1", job_ids)
        self.assertIn(f"{SCHEDULE_JOB_ID_PREFIX}wf_daily_backup::0", job_ids)

        # Pausing removes scheduled job immediately while preserving unrelated jobs
        wf_paused = {**wf_active, "active": False}
        res_pause = sync_scheduled_automation_workflows([wf_paused], sched)
        self.assertEqual(len(res_pause["registered"]), 0)
        self.assertEqual(res_pause["removed"], [f"{SCHEDULE_JOB_ID_PREFIX}wf_daily_backup::0"])
        job_ids_after_pause = {j.id for j in sched.get_jobs()}
        self.assertIn("social_post_job_1", job_ids_after_pause)
        self.assertNotIn(f"{SCHEDULE_JOB_ID_PREFIX}wf_daily_backup::0", job_ids_after_pause)

    def test_backup_sync_safety_guards(self):
        local_pg = "postgresql://glennbot:secret123@127.0.0.1:5432/glennbot"
        supabase_pg = "postgresql://postgres.ref:supasecret@aws-1-eu-west-1.pooler.supabase.com:5432/postgres"

        # 1. Must auto-skip on Render
        g_render = evaluate_backup_sync_guard(local_pg, supabase_pg, env={"RENDER": "true"})
        self.assertFalse(g_render["allowed"])
        self.assertEqual(g_render["status"], "skipped")

        # 2. Must auto-skip on SQLite
        g_sqlite = evaluate_backup_sync_guard("sqlite:////tmp/glennbot.db", supabase_pg, env={})
        self.assertFalse(g_sqlite["allowed"])
        self.assertEqual(g_sqlite["status"], "skipped")

        # 3. Must auto-skip if source is already Supabase
        g_src_supa = evaluate_backup_sync_guard(supabase_pg, supabase_pg, env={})
        self.assertFalse(g_src_supa["allowed"])
        self.assertEqual(g_src_supa["status"], "skipped")

        # 4. Must auto-skip if BACKUP_SUPABASE_DATABASE_URL is unset
        g_missing = evaluate_backup_sync_guard(local_pg, "", env={})
        self.assertFalse(g_missing["allowed"])
        self.assertEqual(g_missing["status"], "skipped")

        # 5. Must auto-skip if source == target
        g_same = evaluate_backup_sync_guard(local_pg, local_pg, env={})
        self.assertFalse(g_same["allowed"])
        self.assertEqual(g_same["status"], "skipped")

        # 6. Must allow Hetzner -> Supabase and append sslmode=require
        g_ok = evaluate_backup_sync_guard(local_pg, supabase_pg, env={})
        self.assertTrue(g_ok["allowed"])
        self.assertEqual(g_ok["source_host"], "127.0.0.1")
        self.assertEqual(g_ok["target_host"], "aws-1-eu-west-1.pooler.supabase.com")
        self.assertIn("sslmode=require", g_ok["target_url"])

    def test_mask_credentials_and_filter_sql(self):
        masked = mask_postgres_credentials("psql failed on postgresql://postgres.abc:SuperSecret99@host.com:5432/postgres")
        self.assertNotIn("SuperSecret99", masked)
        self.assertIn("postgresql://postgres.abc:***@host.com:5432/postgres", masked)

        raw_sql = (
            "SET statement_timeout = 0;\n"
            "SET transaction_timeout = 0;\n"
            "DROP SCHEMA IF EXISTS public;\n"
            "CREATE SCHEMA public;\n"
            "COMMENT ON SCHEMA public IS 'standard';\n"
            "CREATE TABLE public.glennbot_kv_state (k text primary key);\n"
            "COPY public.glennbot_kv_state (k) FROM stdin;\n"
        )
        cleaned = filter_pg_dump_sql_for_supabase(raw_sql)
        self.assertNotIn("DROP SCHEMA", cleaned)
        self.assertNotIn("CREATE SCHEMA", cleaned)
        self.assertNotIn("COMMENT ON SCHEMA", cleaned)
        self.assertNotIn("SET transaction_timeout", cleaned)
        self.assertIn("CREATE TABLE public.glennbot_kv_state", cleaned)
        self.assertIn("COPY public.glennbot_kv_state", cleaned)

    def test_end_to_end_workflow_analysis_and_native_execution(self):
        # Ensure main binds routers cleanly
        import main  # noqa: F401
        from routers.automations_routes import _execute_n8n_workflow_json_natively
        from routers.internal_api_routes import _analyze_n8n_workflow_json

        analysis = _analyze_n8n_workflow_json(self.backup_wf_json)
        self.assertEqual(analysis["primary_event"], "schedule.triggered")
        self.assertTrue(analysis["events"].get("schedule.triggered"))
        self.assertFalse(analysis["events"].get("comment.received"))
        self.assertFalse(analysis["events"].get("post.scheduled"))
        self.assertIn("03:00 AM", analysis["schedule_summary"])

        # Execute natively in current preview env (safe skip since no live Hetzner Postgres + target env)
        res = _execute_n8n_workflow_json_natively(
            self.backup_wf_json,
            "schedule.triggered",
            {"trigger_source": "unit_test"},
            is_test_run=True,
        )
        self.assertEqual(res.get("status"), "success")
        trace = res.get("trace") or []
        self.assertEqual(len(trace), 4)
        self.assertTrue(all(t.get("status") == "success" for t in trace))
        http_step = next(t for t in trace if t.get("node_name") == "Sync Hetzner PostgreSQL to Supabase")
        self.assertIn("Skipped:", http_step.get("detail") or "")

    def test_dry_run_mode_when_env_configured(self):
        prev_src = os.environ.get("DATABASE_URL")
        prev_dst = os.environ.get("BACKUP_SUPABASE_DATABASE_URL")
        prev_render = os.environ.pop("RENDER", None)
        try:
            os.environ["DATABASE_URL"] = "postgresql://glennbot:pw@127.0.0.1:5432/glennbot"
            os.environ["BACKUP_SUPABASE_DATABASE_URL"] = "postgresql://postgres.ref:pw@aws-1-eu-west-1.pooler.supabase.com:5432/postgres"
            res = run_hetzner_to_supabase_backup_sync(dry_run=True, trigger_source="unit_test_dry")
            self.assertEqual(res["status"], "success")
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["target_host"], "aws-1-eu-west-1.pooler.supabase.com")
        finally:
            if prev_src is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_src
            if prev_dst is None:
                os.environ.pop("BACKUP_SUPABASE_DATABASE_URL", None)
            else:
                os.environ["BACKUP_SUPABASE_DATABASE_URL"] = prev_dst
            if prev_render is not None:
                os.environ["RENDER"] = prev_render

    def test_json_workflow_is_dual_compatible_for_n8n_and_automations_modal(self):
        http_node = next(n for n in self.backup_wf_json["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
        raw_body = http_node["parameters"]["jsonBody"]
        self.assertFalse(raw_body.strip().startswith("="), "Literal JSON body in n8n v4.2 must not start with '='")
        parsed_body = json.loads(raw_body)
        self.assertEqual(parsed_body["trigger_source"], "daily_3am_automations_schedule")
        self.assertFalse(parsed_body["dry_run"])

        headers = http_node["parameters"]["headerParameters"]["parameters"]
        header_names = {h["name"].lower() for h in headers}
        self.assertIn("x-api-key", header_names)
        self.assertIn("content-type", header_names)

        if_node = next(n for n in self.backup_wf_json["nodes"] if n["type"] == "n8n-nodes-base.if")
        self.assertEqual(if_node["typeVersion"], 2)
        v2_conds = if_node["parameters"]["conditions"].get("conditions")
        self.assertIsInstance(v2_conds, list)
        self.assertEqual(len(v2_conds), 1)
        self.assertEqual(v2_conds[0]["operator"]["operation"], "notEquals")

        import main  # noqa: F401
        from routers.automations_routes import _evaluate_n8n_if_node
        passed_ok, _ = _evaluate_n8n_if_node(if_node, {"status": "success"}, {})
        passed_skip, _ = _evaluate_n8n_if_node(if_node, {"status": "skipped"}, {})
        passed_err, _ = _evaluate_n8n_if_node(if_node, {"status": "error"}, {})
        self.assertTrue(passed_ok)
        self.assertTrue(passed_skip)
        self.assertFalse(passed_err)

    def test_per_workflow_retention_prevents_noisy_workflows_evicting_3am_backup(self):
        from services.automation_schedule_service import retain_execution_history_per_workflow

        # Simulate 60 Excel Sync executions followed by 3 older Daily 3AM Backup runs
        noisy_excel = [
            {
                "execution_id": f"exec_excel_{i}",
                "workflow_id": "wf_excel",
                "workflow_name": "Excel 2-Way Sync",
                "canonical_slot": "glennbot_excel_xlsm_sync",
                "status": "success",
            }
            for i in range(60)
        ]
        backup_runs = [
            {
                "execution_id": f"exec_backup_{i}",
                "workflow_id": "wf_backup",
                "workflow_name": "Daily 3AM Hetzner to Supabase PostgreSQL Backup Sync",
                "canonical_slot": "glennbot_daily_postgres_backup_sync",
                "status": "success",
            }
            for i in range(3)
        ]
        retained = retain_execution_history_per_workflow(noisy_excel + backup_runs, max_per_workflow=15, max_total=160)
        excel_kept = [r for r in retained if r["canonical_slot"] == "glennbot_excel_xlsm_sync"]
        backup_kept = [r for r in retained if r["canonical_slot"] == "glennbot_daily_postgres_backup_sync"]
        self.assertEqual(len(excel_kept), 15)
        self.assertEqual(len(backup_kept), 3)

    def test_scheduled_job_status_and_misfire_grace_time_and_last_backup_audit(self):
        from services.automation_schedule_service import get_scheduled_automation_jobs_status
        from services.postgres_backup_sync_service import get_last_backup_sync_record

        sched = BackgroundScheduler(timezone="Asia/Manila")
        sched.start()
        try:
            wf_active = {
                "id": "wf_daily_backup_status",
                "name": "Daily 3AM Hetzner to Supabase PostgreSQL Backup Sync",
                "active": True,
                "workflow_json": self.backup_wf_json,
            }
            sync_scheduled_automation_workflows([wf_active], sched)
            job = sched.get_job(f"{SCHEDULE_JOB_ID_PREFIX}wf_daily_backup_status::0")
            self.assertIsNotNone(job)
            self.assertEqual(job.misfire_grace_time, 3600)

            st_map = get_scheduled_automation_jobs_status(sched)
            self.assertIn("wf_daily_backup_status", st_map)
            self.assertTrue(st_map["wf_daily_backup_status"]["armed"])
            self.assertIn("03:00 AM GMT+8", st_map["wf_daily_backup_status"]["next_run_manila"])
        finally:
            sched.shutdown(wait=False)

        # Running a non-dry-run sync (safely skipped in SQLite preview) persists last_backup_sync record
        res = run_hetzner_to_supabase_backup_sync(dry_run=False, trigger_source="unit_test_audit_persist")
        self.assertEqual(res["status"], "skipped")
        audit_rec = get_last_backup_sync_record()
        self.assertIsInstance(audit_rec, dict)
        self.assertEqual(audit_rec["trigger_source"], "unit_test_audit_persist")
        self.assertEqual(audit_rec["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
