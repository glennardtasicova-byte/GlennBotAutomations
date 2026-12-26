import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_MAX_CELL_PREVIEW_CHARS = 750
DEFAULT_MAX_INSPECT_CHARS = 30000
HARD_MAX_INSPECT_CHARS = 120000
MAX_INSPECT_TURNS = 150


def format_char_count_compact(char_count: int) -> str:
    n = max(0, int(char_count or 0))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M chars"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K chars"
    return f"{n} chars"


def is_conversation_tail_column(slot: str, col_idx: int, val_str: str) -> bool:
    """
    Detect append-only conversation log cells (e.g., SYS-02 Conversations.xlsx col B
    or any pipe-delimited multi-turn transcript) where the newest entries live at the end.
    """
    norm_slot = str(slot or "").strip().lower()
    if norm_slot == "sys02" and col_idx >= 1:
        return True
    if val_str and val_str.count(" | ") >= 2:
        return True
    return False


def build_compact_cell_preview(
    raw_value: Any,
    max_chars: int = DEFAULT_MAX_CELL_PREVIEW_CHARS,
    prefer_tail: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """
    Truncate oversized spreadsheet cells to a fast, layout-safe preview while returning
    structured truncation metadata so the UI can inspect full content on demand.
    """
    text = "" if raw_value is None else str(raw_value)
    total_len = len(text)
    limit = max(120, int(max_chars or DEFAULT_MAX_CELL_PREVIEW_CHARS))
    if total_len <= limit:
        return text, None

    if prefer_tail:
        snippet = text[-limit:]
        # Snap forward to a clean message turn (" | ") or whitespace boundary in the first 30%
        snap_window = int(limit * 0.30)
        pipe_idx = snippet.find(" | ")
        if 0 <= pipe_idx <= snap_window:
            snippet = snippet[pipe_idx + 3 :]
        else:
            ws_idx = snippet.find(" ")
            if 0 <= ws_idx <= min(60, snap_window):
                snippet = snippet[ws_idx + 1 :]
        snippet = snippet.strip()
        meta = {
            "truncated": True,
            "mode": "tail",
            "total_chars": total_len,
            "preview_chars": len(snippet),
            "size_label": format_char_count_compact(total_len),
        }
        return snippet, meta

    snippet = text[:limit]
    snap_floor = int(limit * 0.85)
    ws_idx = snippet.rfind(" ")
    if ws_idx >= snap_floor:
        snippet = snippet[:ws_idx]
    snippet = snippet.rstrip()
    meta = {
        "truncated": True,
        "mode": "head",
        "total_chars": total_len,
        "preview_chars": len(snippet),
        "size_label": format_char_count_compact(total_len),
    }
    return snippet, meta


def optimize_readonly_sheet_grid(
    sheet_obj: Dict[str, Any],
    label_map: Dict[str, str],
    slot: str = "sys02",
    max_cell_chars: Optional[int] = DEFAULT_MAX_CELL_PREVIEW_CHARS,
    split_coord_fn: Optional[Callable[[str], Any]] = None,
    col_idx_to_letter_fn: Optional[Callable[[int], str]] = None,
    evaluate_formula_fn: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
) -> Dict[str, Any]:
    """
    Build a read-only sheet grid from raw cell map with two critical optimizations:
    1. Only invoke formula evaluation when a cell actually starts with '='.
    2. Cap cell text length in grid responses (default 750 chars, tail-preserving for logs)
       so multi-megabyte cells never bloat network payloads or freeze browser table layout.
    """
    if split_coord_fn is None or col_idx_to_letter_fn is None:
        from routers.spreadsheet_routes import (
            _col_idx_to_letter,
            _evaluate_spreadsheet_formula,
            _split_cell_coord,
        )

        split_coord_fn = split_coord_fn or _split_cell_coord
        col_idx_to_letter_fn = col_idx_to_letter_fn or _col_idx_to_letter
        evaluate_formula_fn = evaluate_formula_fn or _evaluate_spreadsheet_formula

    s_name = str(sheet_obj.get("name") or "Sheet1").strip()
    raw_cells = sheet_obj.get("cells") or {}
    if not isinstance(raw_cells, dict):
        raw_cells = {}

    rows_map: Dict[int, Dict[int, str]] = {}
    truncated_cells: Dict[str, Dict[str, Any]] = {}
    max_col_idx = 0
    max_row_num = 0
    total_raw_chars = 0

    for coord, raw_val in raw_cells.items():
        if raw_val is None:
            continue
        raw_str = raw_val if isinstance(raw_val, str) else str(raw_val)
        if not raw_str or not raw_str.strip():
            continue
        parsed = split_coord_fn(coord)
        if not parsed:
            continue
        _, col_idx, row_num = parsed
        if row_num > 500 or col_idx >= 26:
            continue

        # Huge CPU win: skip formula parser unless the cell actually begins with '='
        if evaluate_formula_fn is not None and raw_str.lstrip().startswith("="):
            try:
                val_str = str(evaluate_formula_fn(raw_str, raw_cells))
            except Exception:
                val_str = raw_str
        else:
            val_str = raw_str

        total_raw_chars += len(val_str)

        if max_cell_chars and max_cell_chars > 0 and len(val_str) > max_cell_chars:
            prefer_tail = is_conversation_tail_column(slot, col_idx, val_str)
            preview_str, trunc_meta = build_compact_cell_preview(
                val_str,
                max_chars=max_cell_chars,
                prefer_tail=prefer_tail,
            )
            rows_map.setdefault(row_num, {})[col_idx] = preview_str
            if trunc_meta:
                truncated_cells[f"{row_num}:{col_idx}"] = trunc_meta
        else:
            rows_map.setdefault(row_num, {})[col_idx] = val_str

        if col_idx > max_col_idx:
            max_col_idx = col_idx
        if row_num > max_row_num:
            max_row_num = row_num

    col_count = min(26, max(1, max_col_idx + 1)) if rows_map else 0
    columns = [col_idx_to_letter_fn(i) for i in range(col_count)]
    grid_rows: List[Dict[str, Any]] = []
    for r_num in sorted(rows_map.keys()):
        col_vals = rows_map[r_num]
        grid_rows.append(
            {
                "row_number": r_num,
                "cells": [col_vals.get(c_i, "") for c_i in range(col_count)],
            }
        )

    return {
        "name": s_name,
        "label": label_map.get(s_name, s_name),
        "columns": columns,
        "rows": grid_rows,
        "row_count": len(grid_rows),
        "max_row": max_row_num,
        "truncated_cells": truncated_cells,
        "truncated_count": len(truncated_cells),
        "raw_total_chars": total_raw_chars,
    }


def compact_prebuilt_sheet_grid(
    sheet_grid: Dict[str, Any],
    slot: str = "sys02",
    max_cell_chars: int = DEFAULT_MAX_CELL_PREVIEW_CHARS,
) -> Dict[str, Any]:
    """
    Applies the same cell preview compaction to an already-materialized sheet grid
    (e.g., returned by a remote fallback endpoint).
    """
    if not isinstance(sheet_grid, dict):
        return {}
    out = dict(sheet_grid)
    orig_rows = sheet_grid.get("rows") or []
    existing_trunc = dict(sheet_grid.get("truncated_cells") or {})
    new_rows: List[Dict[str, Any]] = []
    total_raw_chars = int(sheet_grid.get("raw_total_chars") or 0)
    computed_raw = 0

    for row in orig_rows:
        if not isinstance(row, dict):
            continue
        r_num = int(row.get("row_number") or 0)
        cells = list(row.get("cells") or [])
        new_cells: List[str] = []
        for c_idx, val in enumerate(cells):
            val_str = "" if val is None else str(val)
            computed_raw += len(val_str)
            if max_cell_chars and len(val_str) > max_cell_chars:
                prefer_tail = is_conversation_tail_column(slot, c_idx, val_str)
                preview_str, trunc_meta = build_compact_cell_preview(
                    val_str,
                    max_chars=max_cell_chars,
                    prefer_tail=prefer_tail,
                )
                new_cells.append(preview_str)
                if trunc_meta:
                    existing_trunc[f"{r_num}:{c_idx}"] = trunc_meta
            else:
                new_cells.append(val_str)
        new_rows.append({"row_number": r_num, "cells": new_cells})

    out["rows"] = new_rows
    out["row_count"] = len(new_rows)
    out["truncated_cells"] = existing_trunc
    out["truncated_count"] = len(existing_trunc)
    out["raw_total_chars"] = max(total_raw_chars, computed_raw)
    return out


def parse_conversation_turns(text_slice: str, max_turns: int = MAX_INSPECT_TURNS) -> List[Dict[str, str]]:
    """
    Splits pipe-delimited conversation logs ('Speaker: message | Speaker2: message')
    into clean structured turns for readable rendering inside the cell inspector modal.
    """
    raw = str(text_slice or "").strip()
    if not raw or " | " not in raw:
        return []
    parts = [p.strip() for p in raw.split(" | ") if p.strip()]
    if len(parts) < 2:
        return []
    if len(parts) > max_turns:
        parts = parts[-max_turns:]

    turns: List[Dict[str, str]] = []
    speaker_re = re.compile(r"^([^:\n]{1,90}):\s*(.*)$", re.DOTALL)
    for part in parts:
        m = speaker_re.match(part)
        if m:
            turns.append({"speaker": m.group(1).strip(), "message": m.group(2).strip()})
        else:
            turns.append({"speaker": "", "message": part})
    return turns


def extract_cell_detail_slice(
    full_text: str,
    mode: str = "tail",
    limit: int = DEFAULT_MAX_INSPECT_CHARS,
    offset: int = 0,
) -> Dict[str, Any]:
    """
    Safely slices a large cell for on-demand inspection so even a 3MB+ cell
    never sends megabytes at once or hangs the browser.
    - mode='tail': offset counts characters backwards from the end of the string.
    - mode='head': offset counts characters forwards from the start of the string.
    """
    text = "" if full_text is None else str(full_text)
    total_chars = len(text)
    safe_limit = max(500, min(HARD_MAX_INSPECT_CHARS, int(limit or DEFAULT_MAX_INSPECT_CHARS)))
    safe_offset = max(0, int(offset or 0))
    norm_mode = "head" if str(mode or "").strip().lower() == "head" else "tail"

    if total_chars == 0:
        return {
            "text": "",
            "turns": [],
            "mode": norm_mode,
            "total_chars": 0,
            "size_label": "0 chars",
            "returned_chars": 0,
            "offset": 0,
            "next_offset": 0,
            "has_more": False,
        }

    if norm_mode == "tail":
        end_idx = max(0, total_chars - safe_offset)
        start_idx = max(0, end_idx - safe_limit)
        chunk = text[start_idx:end_idx]
        if start_idx > 0:
            pipe_idx = chunk.find(" | ")
            if 0 <= pipe_idx <= min(400, len(chunk) // 4):
                chunk = chunk[pipe_idx + 3 :]
        has_more = start_idx > 0
        next_offset = total_chars - start_idx
    else:
        start_idx = min(total_chars, safe_offset)
        end_idx = min(total_chars, start_idx + safe_limit)
        chunk = text[start_idx:end_idx]
        has_more = end_idx < total_chars
        next_offset = end_idx

    turns = parse_conversation_turns(chunk)
    return {
        "text": chunk,
        "turns": turns,
        "mode": norm_mode,
        "total_chars": total_chars,
        "size_label": format_char_count_compact(total_chars),
        "returned_chars": len(chunk),
        "offset": safe_offset,
        "next_offset": next_offset,
        "has_more": has_more,
    }


def compute_spreadsheet_payload_hash(payload: Dict[str, Any]) -> str:
    """
    Computes a stable short content hash for a public spreadsheet response so the
    browser viewer only re-renders the DOM when actual spreadsheet data changes.
    """
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return ""
    digest_input = {
        "slot": payload.get("slot"),
        "title": payload.get("title"),
        "sheets": [
            {
                "name": s.get("name"),
                "columns": s.get("columns"),
                "row_count": s.get("row_count"),
                "raw_total_chars": s.get("raw_total_chars"),
                "rows": s.get("rows"),
            }
            for s in (payload.get("sheets") or [])
            if isinstance(s, dict)
        ],
    }
    encoded = json.dumps(digest_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]
