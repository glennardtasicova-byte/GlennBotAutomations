import json
import os
import subprocess
import unittest
from unittest.mock import patch

import routers.automations_routes as auto_routes
import routers.spreadsheet_routes as sheet_routes


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_n8n_js_node_with_node(js_code: str, node_map: dict, input_json: dict) -> dict:
    """Executes an n8n Code node's JS directly in Node.js (verifying standalone n8n parity)."""
    harness = (
        "const __NODE_MAP = " + json.dumps(node_map) + ";\n"
        "const $ = (name) => ({ first: () => ({ json: __NODE_MAP[name] || {} }), item: { json: __NODE_MAP[name] || {} } });\n"
        "const $input = { first: () => ({ json: " + json.dumps(input_json) + " }), all: () => [{ json: " + json.dumps(input_json) + " }] };\n"
        "const __fn = () => {\n" + js_code + "\n};\n"
        "const __res = __fn();\n"
        "const __out = Array.isArray(__res) ? (__res[0]?.json || __res[0] || {}) : (__res?.json || __res || {});\n"
        "process.stdout.write(JSON.stringify(__out));\n"
    )
    proc = subprocess.run(
        ["node", "-e", harness],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return json.loads(proc.stdout)


class TestConversationsFreshAfterDelete(unittest.TestCase):
    def test_01_dm_sheet2_starts_fresh_after_row_deletion_python_and_js(self):
        with open(os.path.join(REPO_ROOT, "Portfolio_SYS02_Auto_Reply_DM_Workflow.json"), "r", encoding="utf-8") as fh:
            dm_wf = json.load(fh)
        dm_node = next(n for n in dm_wf["nodes"] if "Build DM Thread ID" in n["name"])

        wh = {
            "body": {
                "conversation_id": "fb_user_del_01",
                "participant_id": "user_del_01",
                "participant_name": "Juan",
                "account_id": "6af0b109818eb5c88d1e87a6",
                "account_name": "GlennBot Automations",
                "platform": "facebook",
                "message": "Hello, bagong inquiry po",
                "is_own": False,
                "dm_transcript": (
                    "Juan: Lumang chat 1 | GlennBot Automations: Lumang sagot 1 | "
                    "Juan: Lumang chat 2 | GlennBot Automations: Lumang sagot 2 | "
                    "Juan: Hello, bagong inquiry po"
                ),
            }
        }
        empty_sheet2 = {
            "rows": [{"_row_number": 1, "A": "Thread ID", "B": "Conversations"}],
            "cells": {"A1": "Thread ID", "B1": "Conversations"},
            "next_empty_row": 2,
        }
        script_resp = {"rows": [], "matches": [], "title": "Script.xlsx"}
        node_outputs = {
            "Webhook Trigger": wh,
            "Supabase FIFO DM Queue (Enqueue & Acquire Turn)": {"queueId": "q1", "queuePosition": 1},
            "Read Conversations.xlsx Sheet2": empty_sheet2,
            "Read Script.xlsx Sheet1": script_resp,
        }

        # 1a. Native Python fast-path
        out_py = auto_routes._execute_n8n_code_node(dm_node, script_resp, node_outputs)
        self.assertEqual(out_py["sheetRowIdx"], 2)
        self.assertEqual(out_py["colBConversation"], "Juan: Hello, bagong inquiry po")
        self.assertNotIn("Lumang chat", out_py["colBConversation"])
        self.assertNotIn("Lumang chat", out_py["aiContextPrompt"])

        # 1b. Standalone n8n JS code
        out_js = _run_n8n_js_node_with_node(dm_node["parameters"]["jsCode"], node_outputs, script_resp)
        self.assertEqual(out_js["sheetRowIdx"], 2)
        self.assertEqual(out_js["colBConversation"], "Juan: Hello, bagong inquiry po")
        self.assertNotIn("Lumang chat", out_js["colBConversation"])
        self.assertNotIn("Lumang chat", out_js["aiContextPrompt"])

        # 1c. Subsequent turn on the newly created row MUST continue accumulating normally
        active_sheet2 = {
            "rows": [
                {"_row_number": 1, "A": "Thread ID", "B": "Conversations"},
                {
                    "_row_number": 2,
                    "A": "fb_user_del_01",
                    "B": "Juan: Hello, bagong inquiry po | GlennBot Automations: Hi Juan! Paano kita matutulungan?",
                },
            ],
            "cells": {
                "A1": "Thread ID",
                "B1": "Conversations",
                "A2": "fb_user_del_01",
                "B2": "Juan: Hello, bagong inquiry po | GlennBot Automations: Hi Juan! Paano kita matutulungan?",
            },
            "next_empty_row": 3,
        }
        wh_turn2 = json.loads(json.dumps(wh))
        wh_turn2["body"]["message"] = "Magkano po automation?"
        node_outputs_t2 = {
            "Webhook Trigger": wh_turn2,
            "Supabase FIFO DM Queue (Enqueue & Acquire Turn)": {"queueId": "q2", "queuePosition": 1},
            "Read Conversations.xlsx Sheet2": active_sheet2,
            "Read Script.xlsx Sheet1": script_resp,
        }
        out_py_t2 = auto_routes._execute_n8n_code_node(dm_node, script_resp, node_outputs_t2)
        self.assertEqual(out_py_t2["sheetRowIdx"], 2)
        self.assertEqual(
            out_py_t2["colBConversation"],
            "Juan: Hello, bagong inquiry po | GlennBot Automations: Hi Juan! Paano kita matutulungan? | Juan: Magkano po automation?",
        )
        self.assertNotIn("Lumang chat", out_py_t2["colBConversation"])

    def test_02_post_comments_sheet1_starts_fresh_after_row_deletion_python_legacy_and_js(self):
        with open(os.path.join(REPO_ROOT, "Portfolio_SYS02_Auto_Reply_Post_Workflow.json"), "r", encoding="utf-8") as fh:
            post_wf = json.load(fh)
        post_node = next(n for n in post_wf["nodes"] if "Build Thread ID" in n["name"])

        wh = {
            "body": {
                "comment_id": "100_999",
                "parent_comment_id": "100_111",
                "thread_id": "100_111",
                "root_comment_id": "100_111",
                "is_reply_to_comment": True,
                "author_name": "Maria",
                "parent_author_name": "Maria",
                "parent_message": "Lumang root comment na binura",
                "account_name": "GlennBot Automations",
                "platform": "facebook",
                "message": "Bagong comment po ito",
                "is_own_comment": False,
                "thread_transcript": (
                    "Maria: Lumang root comment na binura\n"
                    "GlennBot Automations (Page): Lumang reply ng page\n"
                    "Maria: Bagong comment po ito"
                ),
            }
        }
        empty_sheet1 = {
            "rows": [{"_row_number": 1, "A": "Thread ID", "B": "Conversations"}],
            "cells": {"A1": "Thread ID", "B1": "Conversations"},
            "next_empty_row": 2,
        }
        script_resp = {"rows": [], "matches": [], "title": "Script.xlsx"}
        node_outputs = {
            "Webhook Trigger": wh,
            "Supabase FIFO Comment Queue (Enqueue & Acquire Turn)": {"queueId": "qc1", "queuePosition": 1},
            "Read Conversations.xlsx Sheet1": empty_sheet1,
            "Read Script.xlsx Sheet1": script_resp,
        }

        # 2a. Native Python fast-path
        out_py = auto_routes._execute_n8n_code_node(post_node, script_resp, node_outputs)
        self.assertEqual(out_py["sheetRowIdx"], 2)
        self.assertEqual(out_py["colBConversation"], "Maria: Bagong comment po ito")
        self.assertNotIn("Lumang root comment", out_py["colBConversation"])
        self.assertNotIn("Lumang reply ng page", out_py["aiContextPrompt"])

        # 2b. Standalone n8n JS code
        out_js = _run_n8n_js_node_with_node(post_node["parameters"]["jsCode"], node_outputs, script_resp)
        self.assertEqual(out_js["sheetRowIdx"], 2)
        self.assertEqual(out_js["colBConversation"], "Maria: Bagong comment po ito")
        self.assertNotIn("Lumang root comment", out_js["colBConversation"])
        self.assertNotIn("Lumang reply ng page", out_js["aiContextPrompt"])

        # 2c. Legacy thread-grouping fast-path
        legacy_node = {
            "id": "legacy-thread-group",
            "name": "Group Thread & Find Matching Row",
            "parameters": {"jsCode": "// targetRowNumber [Thread: thread_transcript"},
        }
        out_legacy = auto_routes._execute_n8n_code_node(legacy_node, empty_sheet1, {"Webhook Trigger": wh})
        self.assertEqual(out_legacy["colB"], "Maria: Bagong comment po ito")
        self.assertNotIn("Lumang root comment", out_legacy["colB"])

    def test_03_voice_call_sheet2_starts_fresh_after_row_deletion(self):
        with open(os.path.join(REPO_ROOT, "Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json"), "r", encoding="utf-8") as fh:
            voice_wf = json.load(fh)
        voice_node = next(n for n in voice_wf["nodes"] if n["id"] == "node-voice-build-context")

        node_map = {
            "Webhook Trigger": {
                "body": {
                    "session_id": "call_deleted_01",
                    "caller_name": "Alex",
                    "transcript": "New question today",
                    "history": [
                        {"role": "user", "text": "Old deleted voice turn"},
                        {"role": "assistant", "text": "Old deleted voice reply"},
                    ],
                }
            },
            "Transcribe Voice Audio (Gemini STT)": {"transcript": "New question today", "stt_model": "client_transcript"},
            "Read Conversations.xlsx Sheet2": {
                "rows": [{"_row_number": 1, "A": "Thread ID", "B": "Conversations"}],
                "cells": {"A1": "Thread ID", "B1": "Conversations"},
                "next_empty_row": 2,
            },
            "Search Script.xlsx (PostgreSQL pgvector RAG)": {"matches": []},
        }
        out_js = _run_n8n_js_node_with_node(voice_node["parameters"]["jsCode"], node_map, {"matches": []})
        self.assertEqual(out_js["sheetRowIdx"], 2)
        self.assertEqual(out_js["colBConversation"], "Alex (Voice): New question today")
        self.assertNotIn("Old deleted voice turn", out_js["colBConversation"])
        self.assertNotIn("Old deleted voice turn", out_js["aiContextPrompt"])

        # Turn 2 while row exists in Sheet2 accumulates cleanly from existingColB
        node_map["Read Conversations.xlsx Sheet2"] = {
            "rows": [
                {"_row_number": 1, "A": "Thread ID", "B": "Conversations"},
                {
                    "_row_number": 2,
                    "A": "voice_call_deleted_01",
                    "B": "Alex (Voice): New question today | GlennBot Voice: Happy to help!",
                },
            ],
            "cells": {
                "A1": "Thread ID",
                "B1": "Conversations",
                "A2": "voice_call_deleted_01",
                "B2": "Alex (Voice): New question today | GlennBot Voice: Happy to help!",
            },
            "next_empty_row": 3,
        }
        node_map["Transcribe Voice Audio (Gemini STT)"]["transcript"] = "What stack do you use?"
        out_js_t2 = _run_n8n_js_node_with_node(voice_node["parameters"]["jsCode"], node_map, {"matches": []})
        self.assertEqual(
            out_js_t2["colBConversation"],
            "Alex (Voice): New question today | GlennBot Voice: Happy to help! | Alex (Voice): What stack do you use?",
        )

    def test_04_email_sheet3_starts_fresh_after_row_deletion(self):
        with open(os.path.join(REPO_ROOT, "Portfolio_SYS02_Auto_Reply_Email_Workflow.json"), "r", encoding="utf-8") as fh:
            email_wf = json.load(fh)
        email_node = next(n for n in email_wf["nodes"] if "Build Email Thread ID" in n["name"])

        wh = {
            "body": {
                "thread_id": "email_thread_del_01",
                "message_id": "msg_em_99",
                "sender_name": "Elena",
                "sender_email": "elena@example.com",
                "subject": "Fresh Email Inquiry",
                "body": "Hi Glennard, fresh email inquiry here.",
                "is_own": False,
            }
        }
        empty_sheet3 = {
            "rows": [{"_row_number": 1, "A": "Thread ID", "B": "Conversations"}],
            "cells": {"A1": "Thread ID", "B1": "Conversations"},
            "next_empty_row": 2,
        }
        script_resp = {"rows": [], "matches": [], "title": "Script.xlsx"}
        node_outputs = {
            "Webhook Trigger": wh,
            "Supabase FIFO Email Queue (Enqueue & Acquire Turn)": {"queueId": "qe1", "queuePosition": 1},
            "Read Conversations.xlsx Sheet3": empty_sheet3,
            "Read Script.xlsx Sheet1": script_resp,
        }
        out_py = auto_routes._execute_n8n_code_node(email_node, script_resp, node_outputs)
        self.assertEqual(out_py["sheetRowIdx"], 2)
        self.assertIn("fresh email inquiry here", out_py["colBConversation"].lower())
        self.assertNotIn("|", out_py["colBConversation"])

    def test_05_cleared_glennbot_saved_workbook_does_not_force_gdrive_overwrite_on_read(self):
        cleared_wb = {
            "workbook_id": "wb_conv_cleared",
            "title": "Conversations.xlsx",
            "last_edit_source": "glennbot",
            "last_local_save_ts": 1766820000.0,
            "sheets": [
                {"id": "s1", "name": "Sheet1", "cells": {"A1": "Thread ID", "B1": "Conversations"}},
                {"id": "s2", "name": "Sheet2", "cells": {}},
                {"id": "s3", "name": "Sheet3", "cells": {}},
            ],
        }
        sync_calls = []

        def fake_sync(force_gdrive_check=False, target_id="", **kwargs):
            sync_calls.append(bool(force_gdrive_check))
            return [cleared_wb], False

        with patch.object(sheet_routes, "_sync_spreadsheets_with_gdrive_and_vault", side_effect=fake_sync):
            res = sheet_routes._read_spreadsheet_cells_sync(
                workbook_id="Conversations.xlsx",
                sheet_name="Sheet2",
                sync_gdrive=False,
            )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["rows"], [])
        self.assertEqual(sync_calls, [False], "Must NOT trigger force_gdrive_check=True over a cleared GlennBot-saved workbook!")


if __name__ == "__main__":
    unittest.main()
