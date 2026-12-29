import unittest
from unittest.mock import patch

from routers import spreadsheet_routes as sr


class TestScriptXlsxAutoMigration(unittest.TestCase):
    def test_01_canonical_script_contains_audited_facts_and_zero_legacy_refs(self):
        fresh = sr._build_fresh_script_xlsx_cells()
        joined = "\n".join(fresh.values())

        # Updated mobile/WhatsApp & social channels
        self.assertIn("+63 995 260 1753", fresh["B5"])
        self.assertIn("https://wa.me/639952601753", fresh["B5"])
        self.assertIn("upwork.com/freelancers/~01b1f751cc384842f0", fresh["B5"])

        # Core Tech Stack matches Portfolio 100%
        for token in (
            "Python",
            "FastAPI",
            "SQLAlchemy",
            "Self-Hosted PostgreSQL + pgvector",
            "openpyxl",
            "JavaScript (ES6+)",
            "Tailwind CSS",
            "Jinja2",
            "n8n",
            "Google Gemini API",
            "VAPI Voice AI",
            "Hybrid RAG",
            "APScheduler",
            "Google Drive API v3",
            "Zernio Social APIs",
            "Composio",
            "TextBee SMS Gateway",
            "PayPal REST API v2",
            "Cloudflare",
            "Caddy Reverse Proxy",
            "Hetzner Cloud",
            "Render",
        ):
            self.assertIn(token, fresh["B7"], f"Missing Core Tech Stack item: {token}")

        # Custom domain URLs everywhere & zero sslip.io / onrender.com URLs
        self.assertIn("https://glennardtasico.com/", fresh["B5"])
        self.assertIn("https://glennardtasico.com/", fresh["B8"])
        self.assertIn("https://app.glennardtasico.com/", fresh["B6"])
        self.assertIn("https://app.glennardtasico.com/", fresh["B8"])
        self.assertNotIn("sslip.io", joined)
        self.assertNotIn("onrender.com", joined)

        # SYS-01..SYS-05 aligned with live Portfolio
        self.assertIn("SYS-03", fresh["B8"])
        self.assertIn("SYS-04", fresh["B8"])
        self.assertIn("SYS-05", fresh["B8"])
        self.assertIn("Compose.xlsx", fresh["B8"])
        self.assertIn("Paid Customer.xlsx", fresh["B8"])
        self.assertIn("Appointment.xlsx", fresh["B8"])
        self.assertNotIn("SYS-03", fresh["B13"])
        self.assertNotIn("SYS-04", fresh["B14"])

        # 3-Tier RBAC + single .env GEMINI_API_KEY
        self.assertIn("3-Tier Role-Based Access Control", fresh["B22"])
        self.assertIn("GEMINI_API_KEY", fresh["B22"])

        # Extra canonical rows present (33..37: SYS-03, SYS-04, pgvector, SYS-05 VAPI, Gemini Voice Q&A)
        self.assertIn("sys-03", fresh["A33"].lower())
        self.assertIn("paypal", fresh["A34"].lower())
        self.assertIn("pgvector", fresh["A35"].lower())
        self.assertIn("sys-05", fresh["A36"].lower())
        self.assertIn("vapi", fresh["A36"].lower())
        self.assertIn("Appointment.xlsx", fresh["B36"])
        self.assertIn("gemini voice", fresh["A37"].lower())
        self.assertIn("11-node Gemini AI Voice Agent", fresh["B37"])

        # Zero outdated legacy tokens anywhere
        self.assertNotIn("+63 917 549 7760", joined)
        self.assertNotIn("+1 555 320 3003", joined)
        self.assertNotIn("PostgreSQL (Supabase)", joined)
        self.assertNotIn("Cloudinary", joined)
        self.assertNotIn("Multi-Key Gemini API Pool", joined)

    def test_02_upgrade_preserves_custom_rows_and_respects_future_manual_edits(self):
        # Simulate live Hetzner Script.xlsx with old v2 data (including rows 33-35 + 2 custom user rows)
        old_cells = {
            "A1": "Keywords / Possible Client Questions",
            "B1": "Reference Script / Core Answer (First-Person as Glennard R. Tasico)",
            "A5": "contact, phone, whatsapp",
            "B5": "Visit https://glennard-tasico.2.29.196.54.sslip.io/ or WhatsApp +63 995 260 1753.",
            "A7": "tech stack",
            "B7": "I use PostgreSQL (Supabase) and Cloudinary.",
            "A33": "custom topic one, my secret promo",
            "B33": "Custom answer row 33 added by Glennard directly in Files Modal.",
            "A34": "custom topic two, special faq",
            "B34": "Custom answer row 34 added by Glennard directly in Google Drive.",
            "A35": "rag, hybrid rag, pgvector, vector database",
            "B35": "Old v2 pgvector row without custom domain.",
        }
        wb = {
            "workbook_id": "wb_script_live",
            "title": "Script.xlsx",
            "script_canonical_version": "2026-12-16-v2-hetzner-pgvector-wa995",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 35,
                    "col_count": 10,
                    "cells": old_cells,
                }
            ],
        }

        changed = sr._ensure_script_xlsx_all_english(wb)
        self.assertTrue(changed)
        self.assertEqual(wb.get("script_canonical_version"), sr.SCRIPT_XLSX_CANONICAL_VERSION)

        cells = wb["sheets"][0]["cells"]
        # Updated canonical rows
        self.assertIn("+63 995 260 1753", cells["B5"])
        self.assertIn("https://glennardtasico.com/", cells["B5"])
        self.assertIn("VAPI Voice AI", cells["B7"])
        # Custom user rows 33 and 34 are 100% preserved untouched!
        self.assertEqual(cells["A33"], "custom topic one, my secret promo")
        self.assertEqual(cells["B33"], "Custom answer row 33 added by Glennard directly in Files Modal.")
        self.assertEqual(cells["A34"], "custom topic two, special faq")
        self.assertEqual(cells["B34"], "Custom answer row 34 added by Glennard directly in Google Drive.")
        # Existing canonical extra row 35 (pgvector) refreshed in-place with custom domain!
        self.assertIn("https://app.glennardtasico.com/", cells["B35"])
        # Remaining 4 missing extra canonical topics cleanly appended at rows 36..39
        self.assertIn("sys-03", cells["A36"].lower())
        self.assertIn("paypal", cells["A37"].lower())
        self.assertIn("sys-05", cells["A38"].lower())
        self.assertIn("gemini voice", cells["A39"].lower())
        self.assertGreaterEqual(wb["sheets"][0]["row_count"], 39)

        # Idempotent: second call does nothing
        self.assertFalse(sr._ensure_script_xlsx_all_english(wb))

        # Future manual user edit to Row 4 is NEVER overwritten once version-stamped
        cells["B4"] = "My updated custom retainer rate is $2,500/month."
        self.assertFalse(sr._ensure_script_xlsx_all_english(wb))
        self.assertEqual(cells["B4"], "My updated custom retainer rate is $2,500/month.")

    def test_03_registered_tenant_script_xlsx_is_never_modified(self):
        tenant_wb = {
            "workbook_id": "wb_tenant_script",
            "title": "Script.xlsx",
            "owner_scope": "client_user@example.com",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 10,
                    "col_count": 5,
                    "cells": {"A1": "Q", "B1": "A", "A2": "hello", "B2": "Welcome to Client Shop!"},
                }
            ],
        }
        self.assertFalse(sr._ensure_script_xlsx_all_english(tenant_wb))
        self.assertEqual(tenant_wb["sheets"][0]["cells"]["B2"], "Welcome to Client Shop!")

    def test_04_load_store_auto_saves_and_schedules_files_modal_drive_sync_on_upgrade(self):
        orig_loaded = sr.SPREADSHEETS_STORE.get("loaded")
        orig_wbs = list(sr.SPREADSHEETS_STORE.get("workbooks") or [])
        saved_calls = []
        sync_calls = []
        try:
            sr.SPREADSHEETS_STORE["loaded"] = False
            sr.SPREADSHEETS_STORE["workbooks"] = []
            legacy_db_payload = {
                "workbooks": [
                    {
                        "workbook_id": "wb_script_1",
                        "title": "Script.xlsx",
                        "gdrive_file_id": "gd_script_123",
                        "sheets": [
                            {
                                "id": "sheet_1",
                                "name": "Sheet1",
                                "row_count": 32,
                                "col_count": 10,
                                "cells": {
                                    "A5": "contact",
                                    "B5": "Call me at +63 917 549 7760.",
                                },
                            }
                        ],
                    }
                ]
            }
            with patch.object(sr, "db_load_kv_state", return_value=legacy_db_payload), \
                 patch.object(sr, "_save_spreadsheets_store", side_effect=lambda: saved_calls.append(True) or True), \
                 patch.object(sr, "_schedule_debounced_workbook_cloud_sync", side_effect=lambda wb, delay_seconds=1.2: sync_calls.append(wb.get("title"))):
                store = sr._load_spreadsheets_store(force_cloud=False)
                self.assertEqual(len(saved_calls), 1)
                self.assertEqual(sync_calls, ["Script.xlsx"])
                upgraded_cells = store["workbooks"][0]["sheets"][0]["cells"]
                self.assertIn("+63 995 260 1753", upgraded_cells["B5"])
                self.assertIn("https://glennardtasico.com/", upgraded_cells["B5"])
                self.assertIn("Self-Hosted PostgreSQL + pgvector", upgraded_cells["B7"])
                self.assertIn("VAPI Voice AI", upgraded_cells["B7"])
        finally:
            sr.SPREADSHEETS_STORE["loaded"] = orig_loaded
            sr.SPREADSHEETS_STORE["workbooks"] = orig_wbs

    def test_05_rag_extraction_normalizes_legacy_urls_and_indexes_all_36_canonical_rows(self):
        from services import rag_vector_service as rvs

        wb = {
            "workbook_id": "wb_script_rag",
            "title": "Script.xlsx",
            "sheets": [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "row_count": 37,
                    "col_count": 10,
                    "cells": sr._build_fresh_script_xlsx_cells(),
                }
            ],
        }
        entries = rvs.extract_script_rows_from_workbook(wb)
        self.assertEqual(len(entries), 36)  # Rows 2..37 inclusive
        all_answers = "\n".join(e["answerGuide"] for e in entries)
        self.assertIn("https://glennardtasico.com/", all_answers)
        self.assertIn("https://app.glennardtasico.com/", all_answers)
        self.assertIn("VAPI AI Voice Receptionist", all_answers)
        self.assertNotIn("sslip.io", all_answers)

        # Verify legacy sslip.io URL in any custom row is also normalized during extraction
        wb["sheets"][0]["cells"]["A38"] = "legacy link test"
        wb["sheets"][0]["cells"]["B38"] = "Check https://glennard-tasico.2.29.196.54.sslip.io/ and https://glennbot.2.29.196.54.sslip.io/."
        entries2 = rvs.extract_script_rows_from_workbook(wb)
        row38 = [e for e in entries2 if e["rowNumber"] == 38][0]
        self.assertIn("https://glennardtasico.com/", row38["answerGuide"])
        self.assertIn("https://app.glennardtasico.com/", row38["answerGuide"])
        self.assertNotIn("sslip.io", row38["answerGuide"])


if __name__ == "__main__":
    unittest.main()
