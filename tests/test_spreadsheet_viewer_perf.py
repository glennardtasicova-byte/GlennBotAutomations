import time
import unittest

from services.spreadsheet_viewer_utils import (
    DEFAULT_MAX_CELL_PREVIEW_CHARS,
    HARD_MAX_INSPECT_CHARS,
    build_compact_cell_preview,
    compact_prebuilt_sheet_grid,
    compute_spreadsheet_payload_hash,
    extract_cell_detail_slice,
    optimize_readonly_sheet_grid,
    parse_conversation_turns,
)


def _dummy_split_coord(coord: str):
    letters = ""
    digits = ""
    for ch in coord:
        if ch.isalpha():
            letters += ch.upper()
        elif ch.isdigit():
            digits += ch
    if not letters or not digits:
        return None
    col_idx = 0
    for ch in letters:
        col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
    return letters, col_idx - 1, int(digits)


def _dummy_col_letter(idx: int) -> str:
    return chr(ord("A") + idx)


class TestSpreadsheetViewerOptimization(unittest.TestCase):
    def test_huge_dm_cell_compacts_to_tail_and_skips_formula_eval(self):
        # Simulate SYS-02 Sheet2 Row 12 with ~2.9M chars of conversation history
        repeated_turn = "Tasico Glennard: hi | GlennBot Automations: Hello! How can I help? | "
        latest_turn = "Tasico Glennard: live test 2026 | GlennBot Automations: Instant auto-reply confirmed!"
        huge_cell = (repeated_turn * 42000) + latest_turn
        self.assertGreater(len(huge_cell), 2_800_000)

        formula_calls = []

        def fake_eval(expr, _cells):
            formula_calls.append(expr)
            return "42"

        sheet_obj = {
            "name": "Sheet2",
            "cells": {
                "A1": "Thread ID",
                "B1": "Conversations",
                "A2": "28783346117962442",
                "B2": huge_cell,
                "A3": "FormulaRow",
                "B3": "=SUM(1,2)",
            },
        }

        t0 = time.perf_counter()
        grid = optimize_readonly_sheet_grid(
            sheet_obj=sheet_obj,
            label_map={"Sheet2": "Sheet2 · DM Replies"},
            slot="sys02",
            max_cell_chars=DEFAULT_MAX_CELL_PREVIEW_CHARS,
            split_coord_fn=_dummy_split_coord,
            col_idx_to_letter_fn=_dummy_col_letter,
            evaluate_formula_fn=fake_eval,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        # Must be fast (< 250ms even on a 2.9M char cell)
        self.assertLess(elapsed_ms, 250.0)
        # Formula evaluator must ONLY be called for "=SUM(1,2)", never for the 2.9M text cell
        self.assertEqual(formula_calls, ["=SUM(1,2)"])

        # Preview cell must be compact and contain the latest DM reply at the tail
        row2 = next(r for r in grid["rows"] if r["row_number"] == 2)
        preview = row2["cells"][1]
        self.assertLessEqual(len(preview), DEFAULT_MAX_CELL_PREVIEW_CHARS)
        self.assertIn("Instant auto-reply confirmed!", preview)

        # Truncation metadata must be recorded for row 2 col 1
        self.assertIn("2:1", grid["truncated_cells"])
        meta = grid["truncated_cells"]["2:1"]
        self.assertTrue(meta["truncated"])
        self.assertEqual(meta["mode"], "tail")
        self.assertEqual(meta["total_chars"], len(huge_cell))
        self.assertIn("M chars", meta["size_label"])

    def test_short_cells_are_untouched(self):
        preview, meta = build_compact_cell_preview("Short DM reply", max_chars=750, prefer_tail=True)
        self.assertEqual(preview, "Short DM reply")
        self.assertIsNone(meta)

    def test_compact_prebuilt_sheet_grid(self):
        long_text = " | ".join(f"User: msg {i} | GlennBot Automations: reply {i}" for i in range(400))
        prebuilt = {
            "name": "Sheet2",
            "label": "Sheet2 · DM Replies",
            "columns": ["A", "B"],
            "rows": [
                {"row_number": 1, "cells": ["Thread ID", "Conversations"]},
                {"row_number": 2, "cells": ["999", long_text]},
            ],
            "row_count": 2,
        }
        compacted = compact_prebuilt_sheet_grid(prebuilt, slot="sys02", max_cell_chars=600)
        self.assertLessEqual(len(compacted["rows"][1]["cells"][1]), 600)
        self.assertIn("reply 399", compacted["rows"][1]["cells"][1])
        self.assertIn("2:1", compacted["truncated_cells"])

    def test_extract_cell_detail_slice_tail_pagination_and_turns(self):
        turns_text = " | ".join(
            f"Customer: Message number {i} | GlennBot Automations: Auto reply number {i}"
            for i in range(1, 401)
        )
        chunk1 = extract_cell_detail_slice(turns_text, mode="tail", limit=2000, offset=0)
        self.assertTrue(chunk1["has_more"])
        self.assertIn("Auto reply number 400", chunk1["text"])
        self.assertGreater(len(chunk1["turns"]), 5)
        self.assertEqual(chunk1["turns"][-1]["speaker"], "GlennBot Automations")

        chunk2 = extract_cell_detail_slice(turns_text, mode="tail", limit=2000, offset=chunk1["next_offset"])
        self.assertGreater(chunk2["returned_chars"], 0)
        self.assertNotIn("Auto reply number 400", chunk2["text"])

        # Hard cap protection against oversized limit requests
        capped = extract_cell_detail_slice("x" * 200_000, mode="tail", limit=999_999, offset=0)
        self.assertLessEqual(capped["returned_chars"], HARD_MAX_INSPECT_CHARS)

    def test_parse_conversation_turns(self):
        raw = "Tasico Glennard: Hi | GlennBot Automations: Hello! Welcome."
        turns = parse_conversation_turns(raw)
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0], {"speaker": "Tasico Glennard", "message": "Hi"})
        self.assertEqual(turns[1], {"speaker": "GlennBot Automations", "message": "Hello! Welcome."})

    def test_payload_hash_stability(self):
        payload_a = {
            "status": "success",
            "slot": "sys02",
            "title": "Conversations.xlsx",
            "updated_at": "10:00 AM",
            "sheets": [{"name": "Sheet1", "columns": ["A"], "row_count": 1, "raw_total_chars": 5, "rows": [{"row_number": 1, "cells": ["hello"]}]}],
        }
        payload_b = dict(payload_a, updated_at="10:01 AM")
        payload_c = {
            **payload_a,
            "sheets": [{"name": "Sheet1", "columns": ["A"], "row_count": 1, "raw_total_chars": 6, "rows": [{"row_number": 1, "cells": ["hello!"]}]}],
        }
        self.assertEqual(compute_spreadsheet_payload_hash(payload_a), compute_spreadsheet_payload_hash(payload_b))
        self.assertNotEqual(compute_spreadsheet_payload_hash(payload_a), compute_spreadsheet_payload_hash(payload_c))


if __name__ == "__main__":
    unittest.main()
