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


if __name__ == "__main__":
    unittest.main()
