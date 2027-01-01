"""Zero-API-key Script.xlsx & Knowledge Base context extractor for GlennBot Loom Studio.

Reads Admin spreadsheets (defaulting to `Script.xlsx`) directly from GlennBot's
Spread Sheet Modal PostgreSQL store or Admin Files Modal (with pure-stdlib `.xlsx`
ZIP/XML parsing fallback when openpyxl is unavailable), ranks rows relevant to the
current raw video filename + creative guidance, and produces a compact `script_context`
payload embedded inside `handoff.json` so AI Studio knows the exact product concept,
architecture terms, stat metrics, and CTA while directing the video edit.
"""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_FILE_EXTENSIONS = {".xlsx", ".csv", ".txt", ".md"}
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-\.]*")
_SYS_CODE_RE = re.compile(r"\bsys[\s_\-]?0?([1-9])\b", re.I)

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "our",
    "you", "are", "was", "were", "have", "has", "had", "can", "will", "not",
    "all", "any", "but", "about", "how", "what", "when", "where", "which",
    "demo", "video", "loom", "raw", "mp4", "mov", "webm", "mkv", "file",
    "edited", "polished", "screen", "recording", "clip", "new", "test", "final",
}

# Rows that always provide foundational brand/portfolio/CTA orientation
_CORE_BRAND_KEYWORDS = (
    "glennbot", "who are you", "portfolio", "about glennbot", "services",
    "what is glennbot", "tech stack", "contact", "why hire",
)


def _col_letters_to_index(col: str) -> int:
    idx = 0
    for ch in col.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _cells_map_to_rows(cells: Dict[str, Any]) -> List[List[str]]:
    """Converts Spread Sheet Modal `{'A1': '...', 'B1': '...'}` cell map into ordered row lists."""
    if not isinstance(cells, dict) or not cells:
        return []
    row_buckets: Dict[int, Dict[int, str]] = {}
    max_col = 0
    for ref, raw_val in cells.items():
        m = _CELL_REF_RE.match(str(ref or "").strip())
        if not m:
            continue
        col_i = _col_letters_to_index(m.group(1))
        row_i = int(m.group(2))
        val_s = str(raw_val if raw_val is not None else "").strip()
        if not val_s:
            continue
        row_buckets.setdefault(row_i, {})[col_i] = val_s
        if col_i > max_col:
            max_col = col_i
    if not row_buckets or max_col <= 0:
        return []
    out: List[List[str]] = []
    for r_idx in sorted(row_buckets.keys()):
        cols = row_buckets[r_idx]
        row_vals = [cols.get(c, "") for c in range(1, min(max_col, 16) + 1)]
        if any(row_vals):
            out.append(row_vals)
    return out


def parse_xlsx_bytes_to_sheets(data: bytes) -> List[Dict[str, Any]]:
    """Parses `.xlsx` bytes into `[{'name': str, 'rows': List[List[str]]}]` using openpyxl or pure-stdlib XML."""
    if not data:
        return []
    # Fast path: openpyxl if installed
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        sheets: List[Dict[str, Any]] = []
        try:
            for sname in wb.sheetnames[:12]:
                ws = wb[sname]
                rows: List[List[str]] = []
                for row in ws.iter_rows(values_only=True):
                    vals = [str(v).strip() if v is not None else "" for v in row[:16]]
                    if any(vals):
                        rows.append(vals)
                    if len(rows) >= 250:
                        break
                if rows:
                    sheets.append({"name": str(sname), "rows": rows})
        finally:
            wb.close()
        return sheets
    except Exception:
        pass

    # Pure-stdlib ZIP + XML fallback (zero third-party deps)
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = set(zf.namelist())
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in names:
                root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root_ss.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        shared_strings.append("".join(parts).strip())

            # Map sheet rId -> name and target path
            sheet_entries: List[Tuple[str, str]] = []
            if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
                rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                rid_to_target: Dict[str, str] = {}
                for rel in rels_root.iter():
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target")
                    if rid and target:
                        clean_t = target.lstrip("/")
                        if not clean_t.startswith("xl/"):
                            clean_t = f"xl/{clean_t}"
                        rid_to_target[rid] = clean_t
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wb_root.iter():
                    if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                        sname = sh.attrib.get("name") or "Sheet1"
                        rid = next((v for k, v in sh.attrib.items() if k.endswith("}id") or k == "r:id"), "")
                        tgt = rid_to_target.get(rid, "")
                        if tgt and tgt in names:
                            sheet_entries.append((sname, tgt))
            if not sheet_entries:
                for idx, zp in enumerate(sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))):
                    sheet_entries.append((f"Sheet{idx + 1}", zp))

            sheets_out: List[Dict[str, Any]] = []
            for sname, zp in sheet_entries[:12]:
                ws_root = ET.fromstring(zf.read(zp))
                cells_map: Dict[str, str] = {}
                for c in ws_root.iter():
                    if not (c.tag.endswith("}c") or c.tag == "c"):
                        continue
                    ref = c.attrib.get("r") or ""
                    ctype = c.attrib.get("t") or ""
                    val = ""
                    if ctype == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter() if t.tag.endswith("}t") or t.tag == "t").strip()
                    else:
                        v_el = next((ch for ch in c if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if ctype == "s" and raw_v.isdigit():
                            si_idx = int(raw_v)
                            val = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                        else:
                            val = raw_v
                    if ref and val:
                        cells_map[ref] = val
                rows = _cells_map_to_rows(cells_map)
                if rows:
                    sheets_out.append({"name": sname, "rows": rows[:250]})
            return sheets_out
    except Exception:
        return []


def parse_delimited_or_text_bytes_to_sheets(data: bytes, filename: str) -> List[Dict[str, Any]]:
    """Parses `.csv`, `.txt`, or `.md` bytes into the same sheet/rows representation."""
    if not data:
        return []
    text = data.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    low = str(filename or "").lower()
    if low.endswith(".csv"):
        rows: List[List[str]] = []
        reader = csv.reader(io.StringIO(text))
        for row in reader:
            vals = [str(v or "").strip() for v in row[:16]]
            if any(vals):
                rows.append(vals)
            if len(rows) >= 250:
                break
        return [{"name": "CSV", "rows": rows}] if rows else []

    # Plain text / markdown: group paragraphs into topic/content rows
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    rows = [[f"Section {i + 1}", blk[:1500]] for i, blk in enumerate(blocks[:80])]
    return [{"name": "Notes", "rows": rows}] if rows else []


def _expand_query_tokens(source_filename: str, guidance: str) -> Tuple[set, set]:
    """Extracts normalized keywords + strong system-code aliases (e.g. SYS03 -> sys-03, project 3)."""
    combined = f"{source_filename or ''} {guidance or ''}".lower()
    # Split camelCase/underscores/extensions neatly
    cleaned = re.sub(r"\.(mp4|mov|mkv|webm|m4v)$", " ", combined)
    cleaned = re.sub(r"[_\-/]+", " ", cleaned)
    raw_tokens = set(_TOKEN_RE.findall(cleaned))
    tokens = {t for t in raw_tokens if len(t) >= 2 and t not in _STOPWORDS}

    strong_aliases: set = set()
    for m in _SYS_CODE_RE.finditer(combined):
        num = m.group(1)
        for alias in (f"sys-0{num}", f"sys0{num}", f"sys {num}", f"sys-0{num}".replace("-", ""), f"project {num}"):
            strong_aliases.add(alias)
        tokens.add(f"sys-0{num}")
        tokens.add(f"sys0{num}")
    return tokens, strong_aliases


def _sheets_to_records(sheets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalizes tabular sheets (both 2-column Q&A Script.xlsx and multi-column sheets) into structured records."""
    records: List[Dict[str, Any]] = []
    for sh in sheets:
        sname = str(sh.get("name") or "Sheet1").strip()
        rows = sh.get("rows") or []
        if not rows:
            continue

        # Detect if row 0 is a header row
        first = rows[0]
        header_hint = " ".join(first).lower()
        has_header = (
            len(rows) >= 2
            and any(
                k in header_hint
                for k in (
                    "keyword", "question", "script", "answer", "topic", "section",
                    "scene", "chapter", "title", "concept", "narration", "system", "module",
                )
            )
        )
        headers = [str(h or f"Col{i+1}").strip() for i, h in enumerate(first)] if has_header else []
        data_rows = rows[1:] if has_header else rows

        for r_idx, row in enumerate(data_rows, start=2 if has_header else 1):
            non_empty = [c for c in row if str(c or "").strip()]
            if not non_empty:
                continue
            if len(non_empty) == 1:
                topic = f"{sname} Row {r_idx}"
                content = non_empty[0]
            elif len(row) == 2 or (len(non_empty) == 2 and not headers):
                topic = str(row[0] or "").strip() or f"{sname} Row {r_idx}"
                content = str(row[1] or "").strip()
            else:
                topic = str(row[0] or "").strip() or f"{sname} Row {r_idx}"
                parts = []
                for ci, val in enumerate(row):
                    vs = str(val or "").strip()
                    if not vs:
                        continue
                    col_name = headers[ci] if ci < len(headers) and headers[ci] else f"Col {ci + 1}"
                    parts.append(f"{col_name}: {vs}" if ci > 0 or len(headers) > 2 else vs)
                content = " | ".join(parts)

            if not content:
                continue
            records.append({
                "sheet": sname,
                "row": r_idx,
                "topic": topic[:220],
                "content": content[:1400],
            })
    return records


def build_script_context_from_sheets(
    *,
    source_name: str,
    source_type: str,
    source_id: str,
    sheets: List[Dict[str, Any]],
    source_filename: str = "",
    guidance: str = "",
    max_matched: int = 12,
    max_formatted_chars: int = 11500,
) -> Dict[str, Any]:
    """Ranks and formats relevant script rows for a specific raw video + creative guidance."""
    records = _sheets_to_records(sheets)
    sheet_names = [str(s.get("name") or "Sheet1") for s in sheets]
    tokens, strong_aliases = _expand_query_tokens(source_filename, guidance)

    scored: List[Tuple[float, int, Dict[str, Any]]] = []
    brand_rows: List[Dict[str, Any]] = []

    for idx, rec in enumerate(records):
        hay_topic = rec["topic"].lower()
        hay_sheet = rec["sheet"].lower()
        hay_full = f"{hay_sheet} {hay_topic} {rec['content'].lower()}"
        score = 0.0

        # Strong exact system code matches (e.g., SYS03.mp4 -> SYS-03 row!)
        for alias in strong_aliases:
            if alias in hay_sheet:
                score += 18.0
            if alias in hay_topic:
                score += 14.0
            elif alias in hay_full:
                score += 8.0

        # General keyword overlap
        for tok in tokens:
            if tok in hay_sheet:
                score += 5.0
            if tok in hay_topic:
                score += 3.5
            elif tok in hay_full:
                score += 1.2

        if score > 0.0:
            scored.append((score, idx, rec))

        if any(bk in hay_topic for bk in _CORE_BRAND_KEYWORDS):
            brand_rows.append(rec)

    scored.sort(key=lambda t: (-t[0], t[1]))
    matched_rows: List[Dict[str, Any]] = []
    seen_keys = set()

    for _, _, rec in scored[:max_matched]:
        k = (rec["sheet"], rec["row"])
        if k not in seen_keys:
            seen_keys.add(k)
            matched_rows.append(rec)

    # Always ensure foundational brand/overview context is included (up to 4 compact rows)
    overview_rows: List[Dict[str, Any]] = []
    for rec in brand_rows:
        k = (rec["sheet"], rec["row"])
        if k not in seen_keys and len(overview_rows) < 4:
            seen_keys.add(k)
            overview_rows.append(rec)

    # If video filename/guidance had no specific keyword matches (e.g. generic recording.mp4),
    # include the first 10 rows of Script.xlsx so AI Studio still sees the full core concept!
    if not matched_rows:
        for rec in records[:10]:
            k = (rec["sheet"], rec["row"])
            if k not in seen_keys:
                seen_keys.add(k)
                matched_rows.append(rec)

    # Compact index of remaining topics so AI Studio knows what else exists in Script.xlsx
    other_topics = [
        f"[{r['sheet']} R{r['row']}] {r['topic'][:90]}"
        for r in records
        if (r["sheet"], r["row"]) not in seen_keys
    ][:30]

    lines: List[str] = [
        f"=== KNOWLEDGE BASE CONTEXT: {source_name} ({len(records)} rows across {len(sheet_names)} sheet(s)) ===",
        f"Target Video: {source_filename or 'Unknown'} | Guidance: {(guidance or 'None')[:200]}",
        "Use this authoritative Script context to understand the EXACT product concept, system architecture, brand terminology, key stats/metrics, and CTA. Always keep spoken beats aligned with what is ACTUALLY visible on screen.",
        "",
    ]
    if matched_rows:
        lines.append("## Most Relevant Context for This Video:")
        for rec in matched_rows:
            lines.append(f"- [{rec['sheet']} · Row {rec['row']}] ({rec['topic']}): {rec['content']}")
        lines.append("")
    if overview_rows:
        lines.append("## Core Brand & Platform Overview:")
        for rec in overview_rows:
            lines.append(f"- [{rec['sheet']} · Row {rec['row']}] ({rec['topic']}): {rec['content']}")
        lines.append("")
    if other_topics:
        lines.append("## Other Topics in Workbook (Reference Index):")
        lines.append(" · ".join(other_topics[:20]))

    formatted = "\n".join(lines).strip()
    if len(formatted) > max_formatted_chars:
        formatted = formatted[: max_formatted_chars - 24].rstrip() + "\n... [truncated]"

    return {
        "source_name": source_name,
        "source_type": source_type,
        "source_id": source_id,
        "sheet_names": sheet_names,
        "total_rows": len(records),
        "matched_count": len(matched_rows),
        "matched_rows": matched_rows,
        "brand_overview_rows": overview_rows,
        "other_topics_index": other_topics,
        "formatted_context": formatted,
    }


def list_admin_script_sources() -> List[Dict[str, Any]]:
    """Lists available Admin Script/Knowledge Base sources (Spread Sheet Modal first, then Admin Files Modal)."""
    sources: List[Dict[str, Any]] = []
    seen_titles = set()

    # 1) Spread Sheet Modal workbooks (live PostgreSQL / Google Drive synced — includes Script.xlsx!)
    try:
        import routers.spreadsheet_routes as _sr

        _load_sp = _sr._load_spreadsheets_store
        _is_legacy = getattr(_sr, "_is_unsaved_legacy_default_workbook", lambda _wb: False)
        sp_store = _load_sp(force_cloud=False) or {}
        for wb in (sp_store.get("workbooks") or []):
            if not isinstance(wb, dict) or _is_legacy(wb):
                continue
            scope = str(wb.get("owner_scope") or "").strip().lower()
            if scope:
                continue  # Admin scope only
            wb_id = str(wb.get("workbook_id") or "").strip()
            title = str(wb.get("title") or wb.get("name") or wb_id).strip()
            if not wb_id or not title:
                continue
            sheets = wb.get("sheets") or []
            row_est = sum(len(_cells_map_to_rows((s or {}).get("cells") or {})) for s in sheets if isinstance(s, dict))
            is_script = title.lower() in ("script.xlsx", "script") or "script" in title.lower()
            sources.append({
                "source_id": f"wb:{wb_id}",
                "source_type": "spreadsheet_modal",
                "title": title,
                "row_count": row_est,
                "sheet_count": len(sheets),
                "is_default_script": title.lower() in ("script.xlsx", "script"),
                "priority": 0 if title.lower() in ("script.xlsx", "script") else (1 if is_script else 2),
            })
            seen_titles.add(title.lower())
    except Exception:
        pass

    # 2) Admin Files Modal `.xlsx` / `.csv` / `.txt` / `.md` files (fallback if uploaded directly to Files Modal)
    try:
        from routers.files_routes import _load_files_vault_store, _record_owner_scope

        store = _load_files_vault_store() or {}
        for rec in (store.get("files") or []):
            if not isinstance(rec, dict) or _record_owner_scope(rec) != "":
                continue
            fid = str(rec.get("file_id") or "").strip()
            fname = str(rec.get("filename") or rec.get("name") or "").strip()
            if not fid or not fname:
                continue
            low = fname.lower()
            if not any(low.endswith(ext) for ext in SCRIPT_FILE_EXTENSIONS):
                continue
            if low in seen_titles:
                continue
            is_script = low in ("script.xlsx", "script.csv", "script.txt", "script.md") or "script" in low
            sources.append({
                "source_id": f"file:{fid}",
                "source_type": "files_modal",
                "title": fname,
                "row_count": 0,
                "sheet_count": 1,
                "is_default_script": low in ("script.xlsx", "script.csv"),
                "priority": 0 if low == "script.xlsx" else (1 if is_script else 3),
            })
            seen_titles.add(low)
    except Exception:
        pass

    sources.sort(key=lambda s: (int(s.get("priority", 9)), str(s.get("title") or "").lower()))
    return sources


def load_script_context_for_loom_job(
    *,
    script_source: str = "auto",
    source_filename: str = "",
    guidance: str = "",
) -> Optional[Dict[str, Any]]:
    """Resolves `script_source` ('auto' | 'none' | 'wb:<id>' | 'file:<id>') and extracts ranked script context."""
    sel = str(script_source or "auto").strip()
    if sel.lower() in ("none", "off", "disabled", "false", "0"):
        return None

    target_wb_id = ""
    target_file_id = ""
    auto_mode = sel.lower() in ("", "auto", "default", "script.xlsx")

    if sel.startswith("wb:"):
        target_wb_id = sel[3:].strip()
    elif sel.startswith("file:"):
        target_file_id = sel[5:].strip()
    elif not auto_mode and sel.startswith("file_"):
        target_file_id = sel
    elif not auto_mode:
        target_wb_id = sel

    # 1) Try Spread Sheet Modal store first (instant live PostgreSQL workbook)
    if auto_mode or target_wb_id:
        try:
            import routers.spreadsheet_routes as _sr

            _load_sp = _sr._load_spreadsheets_store
            _is_legacy = getattr(_sr, "_is_unsaved_legacy_default_workbook", lambda _wb: False)
            sp_store = _load_sp(force_cloud=False) or {}
            workbooks = [
                wb for wb in (sp_store.get("workbooks") or [])
                if isinstance(wb, dict)
                and not _is_legacy(wb)
                and str(wb.get("owner_scope") or "").strip() == ""
            ]
            chosen_wb = None
            if target_wb_id:
                chosen_wb = next(
                    (wb for wb in workbooks if str(wb.get("workbook_id") or "").strip() == target_wb_id),
                    None,
                )
            elif auto_mode:
                # Prefer exact "Script.xlsx" / "Script", then any workbook containing "script"
                chosen_wb = next(
                    (wb for wb in workbooks if str(wb.get("title") or "").strip().lower() in ("script.xlsx", "script")),
                    None,
                ) or next(
                    (wb for wb in workbooks if "script" in str(wb.get("title") or "").strip().lower()),
                    None,
                )

            if chosen_wb:
                wb_id = str(chosen_wb.get("workbook_id") or "").strip()
                title = str(chosen_wb.get("title") or "Script.xlsx").strip()
                parsed_sheets: List[Dict[str, Any]] = []
                for sh in (chosen_wb.get("sheets") or []):
                    if not isinstance(sh, dict):
                        continue
                    rows = _cells_map_to_rows(sh.get("cells") or {})
                    if rows:
                        parsed_sheets.append({
                            "name": str(sh.get("name") or sh.get("title") or "Sheet1").strip(),
                            "rows": rows,
                        })
                if parsed_sheets:
                    return build_script_context_from_sheets(
                        source_name=title,
                        source_type="spreadsheet_modal",
                        source_id=f"wb:{wb_id}",
                        sheets=parsed_sheets,
                        source_filename=source_filename,
                        guidance=guidance,
                    )
        except Exception:
            pass

    # 2) Fallback: Admin Files Modal (uploaded Script.xlsx / .csv / .txt / .md)
    if auto_mode or target_file_id:
        try:
            from routers.files_routes import (
                _load_files_vault_store,
                _record_owner_scope,
                read_vault_file_bytes_by_id,
            )

            chosen_fid = target_file_id
            chosen_name = ""
            if auto_mode and not chosen_fid:
                store = _load_files_vault_store() or {}
                admin_files = [
                    r for r in (store.get("files") or [])
                    if isinstance(r, dict) and _record_owner_scope(r) == ""
                ]
                cand = next(
                    (r for r in admin_files if str(r.get("filename") or "").strip().lower() == "script.xlsx"),
                    None,
                ) or next(
                    (
                        r for r in admin_files
                        if "script" in str(r.get("filename") or "").strip().lower()
                        and any(str(r.get("filename") or "").strip().lower().endswith(ext) for ext in SCRIPT_FILE_EXTENSIONS)
                    ),
                    None,
                )
                if cand:
                    chosen_fid = str(cand.get("file_id") or "").strip()
                    chosen_name = str(cand.get("filename") or "").strip()

            if chosen_fid:
                raw_bytes, file_rec = read_vault_file_bytes_by_id(chosen_fid)
                if raw_bytes and file_rec and _record_owner_scope(file_rec) == "":
                    fname = chosen_name or str(file_rec.get("filename") or file_rec.get("name") or chosen_fid).strip()
                    if fname.lower().endswith(".xlsx"):
                        parsed_sheets = parse_xlsx_bytes_to_sheets(raw_bytes)
                    else:
                        parsed_sheets = parse_delimited_or_text_bytes_to_sheets(raw_bytes, fname)
                    if parsed_sheets:
                        return build_script_context_from_sheets(
                            source_name=fname,
                            source_type="files_modal",
                            source_id=f"file:{chosen_fid}",
                            sheets=parsed_sheets,
                            source_filename=source_filename,
                            guidance=guidance,
                        )
        except Exception:
            pass

    return None
