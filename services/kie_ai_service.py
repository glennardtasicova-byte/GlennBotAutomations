import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from core.config import (
    CLOUDINARY_API_KEY,
    CLOUDINARY_API_SECRET,
    CLOUDINARY_CLOUD_NAME,
    HTTP_SESSION,
)

KIE_AI_API_BASE = "https://api.kie.ai/api/v1"
KIE_KITTEN_WORKFLOW_CANONICAL_SLOT = "glennbot_kie_kitten_autopost"
KIE_KITTEN_WORKFLOW_FILENAME = "KittenCouple_KieAI_MultiPlatform_AutoPost_Workflow.json"
KIE_KITTEN_TRIGGER_EVENT = "trigger.kie_kitten_video"
KIE_BACKUP_KEYS_FILE_ID = str(os.getenv("KIE_BACKUP_KEYS_FILE_ID") or "file_2514093678a9").strip() or "file_2514093678a9"
KIE_BACKUP_KEYS_FILENAMES = ("api_kyes.xlsx", "api_keys.xlsx")

DEFAULT_KIE_KITTEN_COUPLE_PROMPT = (
    "Create a random, funny, adorable, and highly entertaining short video featuring two tiny, fluffy kittens who act like a young boyfriend and girlfriend.\n\n"
    "**CHARACTERS:**\n\n"
    "1. **Orange Kitten (Boyfriend):** A tiny, adorable, fluffy orange kitten with small ears, round innocent eyes, and a cute baby face. He has a young, playful, slightly dramatic personality. His voice should sound like a very young boy speaking English.\n\n"
    "2. **White Kitten (Girlfriend):** A tiny, adorable, fluffy white kitten with small ears, round innocent eyes, and a cute baby face. She has a playful, slightly bossy, sassy, and easily annoyed personality. Her voice should sound like a very young girl speaking English.\n\n"
    "**STORY AND SCENARIO:**\n\n"
    "Every generated video must feature a completely RANDOM and DIFFERENT situation involving the two kittens. They behave like a real young couple who constantly argue over the smallest, silliest, and most ridiculous things.\n\n"
    "Their arguments should be funny, innocent, spontaneous, and relatable to couples. They might argue about food, sharing toys, attention, jealousy, sleeping positions, personal space, or other unexpected everyday situations.\n\n"
    "**DIALOGUE AND VOICES:**\n\n"
    "- Both kittens must speak natural English.\n"
    "- Their voices must sound extremely young, cute, soft, and adorable, like little children.\n"
    "- Give each kitten a distinct voice and personality.\n"
    "- Include funny conversations, playful disagreements, dramatic reactions, and unexpected comebacks.\n"
    "- Make their dialogue sound natural and spontaneous rather than scripted or robotic.\n"
    "- Synchronize their mouth movements with their dialogue as naturally as possible.\n\n"
    "**VIDEO STYLE:**\n\n"
    "- Ultra-realistic, photorealistic kittens.\n"
    "- Extremely cute facial expressions and body language.\n"
    "- Cinematic lighting and high-quality visuals.\n"
    "- Natural kitten movements and realistic fur details.\n"
    "- Funny comedic timing and entertaining interactions.\n"
    "- Both kittens must remain visually consistent throughout the video.\n\n"
    "**RANDOMIZATION RULE:**\n\n"
    "IMPORTANT: Every time this prompt is used, invent a completely NEW scenario, new argument, new dialogue, and a different funny ending. Avoid repeating previous situations or conversations. Be creative and unpredictable.\n\n"
    "The result should feel like a new episode of an adorable kitten boyfriend-and-girlfriend comedy series.\n\n"
    "Make the video funny, heartwarming, cute, and entertaining enough that viewers would want to watch more episodes."
)

KIE_VEO_MODEL_OPTIONS = [
    {
        "id": "veo3_lite",
        "label": "Veo 3.1 Lite (Recommended · 30 cr / 8s @ 720p · Native Audio)",
        "outer_model": "veo-3-1",
        "extend_tier": "lite",
        "credits_720p": 30,
        "credits_1080p": 35,
        "supports_extend": True,
        "default": True,
    },
]

KIE_VEO_DURATION_OPTIONS = [
    {"seconds": 8, "segments": 1, "extend_steps": 0, "label": "8s (1×8s · ~30 cr @ 720p)"},
    {"seconds": 16, "segments": 2, "extend_steps": 1, "label": "16s (8s + Extend · ~60 cr @ 720p · Best for 80 Free Credits)", "default": True},
    {"seconds": 24, "segments": 3, "extend_steps": 2, "label": "24s (8s + 2×Extend · ~90 cr @ 720p)"},
]

# Thread-safe in-memory mapping of task_id -> owning API key metadata (never exposed raw to clients)
_KIE_STATE_LOCK = threading.RLock()
_KIE_TASK_KEY_MAP: Dict[str, Dict[str, str]] = {}
_KIE_VAULT_KEYS_CACHE: Dict[str, Any] = {
    "loaded_at": 0.0,
    "keys": [],
    "source": "",
    "file_id": KIE_BACKUP_KEYS_FILE_ID,
    "filename": "API_Kyes.xlsx",
}
_KIE_VAULT_CACHE_TTL_SEC = 20.0

_HEADER_SKIP_WORDS = {
    "api key",
    "api keys",
    "apikey",
    "apikeys",
    "kie api key",
    "kie.ai api key",
    "kie_ai_api_key",
    "backup key",
    "backup keys",
    "backup api key",
    "backup api keys",
    "key",
    "keys",
    "token",
    "secret",
    "credits",
    "status",
    "notes",
}


def mask_kie_api_key(api_key: str) -> str:
    clean = str(api_key or "").strip()
    if len(clean) <= 8:
        return "****" if clean else ""
    return f"{clean[:4]}...{clean[-4:]}"


def get_kie_ai_api_key() -> str:
    return str(os.getenv("KIE_AI_API_KEY") or "").strip()


def _kie_headers(api_key: Optional[str] = None) -> Dict[str, str]:
    resolved_key = str(api_key or "").strip() or get_kie_ai_api_key()
    if not resolved_key:
        raise RuntimeError(
            "KIE_AI_API_KEY is not configured in .env yet (and no backup keys found in API_Kyes.xlsx)."
        )
    return {
        "Authorization": f"Bearer {resolved_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _remember_task_owner_key(task_id: str, api_key: str, label: str = "") -> None:
    tid = str(task_id or "").strip()
    key = str(api_key or "").strip()
    if not tid or not key:
        return
    with _KIE_STATE_LOCK:
        _KIE_TASK_KEY_MAP[tid] = {
            "api_key": key,
            "label": str(label or "").strip() or mask_kie_api_key(key),
            "masked": mask_kie_api_key(key),
        }
        if len(_KIE_TASK_KEY_MAP) > 200:
            oldest = next(iter(_KIE_TASK_KEY_MAP))
            _KIE_TASK_KEY_MAP.pop(oldest, None)


def _get_task_owner_key_entry(task_id: str) -> Optional[Dict[str, str]]:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    with _KIE_STATE_LOCK:
        entry = _KIE_TASK_KEY_MAP.get(tid)
        return dict(entry) if isinstance(entry, dict) else None


def _is_valid_kie_key_candidate(raw_val: Any) -> bool:
    s = str(raw_val or "").strip()
    if not s:
        return False
    low = s.lower()
    if low in _HEADER_SKIP_WORDS or low.startswith(("api_key", "kie_ai", "http://", "https://", "#")):
        return False
    if any(ch.isspace() for ch in s):
        return False
    # Kie.ai API keys are typically 32-char hex strings or >= 16-char alphanumeric/dash/underscore tokens
    if len(s) < 16 or len(s) > 128:
        return False
    return bool(re.match(r"^[A-Za-z0-9._-]+$", s))


def extract_kie_keys_from_rows(rows: Any) -> List[str]:
    """Pure parser: extracts deduplicated valid Kie.ai API keys from Column A of spreadsheet rows."""
    out: List[str] = []
    seen = set()
    if not isinstance(rows, list):
        return out
    for row in rows:
        cell_val = None
        if isinstance(row, (list, tuple)) and row:
            cell_val = row[0]
        elif isinstance(row, dict):
            # Support dict-style row representations
            for k in ("A", "a", "col_a", "api_key", "key"):
                if k in row and row[k]:
                    cell_val = row[k]
                    break
            if cell_val is None and row:
                cell_val = next(iter(row.values()))
        elif isinstance(row, str):
            cell_val = row
        val_str = str(cell_val or "").strip()
        if not _is_valid_kie_key_candidate(val_str):
            continue
        if val_str not in seen:
            seen.add(val_str)
            out.append(val_str)
    return out


def extract_kie_keys_from_xlsx_bytes(xlsx_bytes: bytes) -> List[str]:
    """Pure zero-dependency parser: reads Column A from the first worksheet of an .xlsx file."""
    if not xlsx_bytes:
        return []
    # 1. Try lightweight stdlib zipfile + XML parser first (handles all standard .xlsx cleanly)
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            names = zf.namelist()
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in names:
                root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root_ss.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        parts = [
                            (t.text or "")
                            for t in si.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ]
                        shared_strings.append("".join(parts))

            sheet_path = "xl/worksheets/sheet1.xml"
            if sheet_path not in names:
                ws_candidates = sorted(
                    n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
                )
                sheet_path = ws_candidates[0] if ws_candidates else ""

            if sheet_path and sheet_path in names:
                root_ws = ET.fromstring(zf.read(sheet_path))
                col_a_values: List[Tuple[int, str]] = []
                for cell in root_ws.iter():
                    if not (cell.tag.endswith("}c") or cell.tag == "c"):
                        continue
                    ref = str(cell.attrib.get("r") or "").strip().upper()
                    m = re.match(r"^([A-Z]+)(\d+)$", ref)
                    if not m or m.group(1) != "A":
                        continue
                    row_num = int(m.group(2))
                    ctype = str(cell.attrib.get("t") or "").strip()
                    val_text = ""
                    if ctype == "inlineStr":
                        val_text = "".join(
                            (t.text or "")
                            for t in cell.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        )
                    else:
                        v_node = next(
                            (ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"),
                            None,
                        )
                        raw_v = (v_node.text or "").strip() if v_node is not None else ""
                        if ctype == "s" and raw_v.isdigit():
                            idx = int(raw_v)
                            val_text = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                        else:
                            val_text = raw_v
                    col_a_values.append((row_num, val_text))
                col_a_values.sort(key=lambda item: item[0])
                return extract_kie_keys_from_rows([[v] for _, v in col_a_values])
    except Exception:
        pass

    # 2. Fallback to openpyxl if installed
    try:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
        ws = wb.active
        rows = [[row[0]] for row in ws.iter_rows(min_col=1, max_col=1, values_only=True) if row]
        wb.close()
        return extract_kie_keys_from_rows(rows)
    except Exception:
        return []


def load_kie_backup_keys_from_vault(
    file_id: str = KIE_BACKUP_KEYS_FILE_ID,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Reads Admin-root API_Kyes.xlsx (file_2514093678a9) Column A backup Kie.ai API keys."""
    clean_fid = str(file_id or KIE_BACKUP_KEYS_FILE_ID).strip() or KIE_BACKUP_KEYS_FILE_ID
    now = time.time()
    with _KIE_STATE_LOCK:
        if (
            not force_refresh
            and _KIE_VAULT_KEYS_CACHE.get("file_id") == clean_fid
            and (now - float(_KIE_VAULT_KEYS_CACHE.get("loaded_at") or 0.0)) < _KIE_VAULT_CACHE_TTL_SEC
        ):
            return {
                "keys": list(_KIE_VAULT_KEYS_CACHE.get("keys") or []),
                "source": str(_KIE_VAULT_KEYS_CACHE.get("source") or ""),
                "file_id": clean_fid,
                "filename": str(_KIE_VAULT_KEYS_CACHE.get("filename") or "API_Kyes.xlsx"),
                "count": len(_KIE_VAULT_KEYS_CACHE.get("keys") or []),
            }

    keys: List[str] = []
    source_used = ""
    resolved_filename = "API_Kyes.xlsx"

    # 1. Look up file in Files Vault (Admin root owner_scope == "" ONLY for strict RBAC hygiene)
    target_entry: Optional[Dict[str, Any]] = None
    try:
        from routers.files_routes import (
            _load_files_vault_store,
            _read_local_vault_file_bytes,
            _record_owner_scope,
        )

        store = _load_files_vault_store(force_cloud=False)
        all_files = store.get("files") if isinstance(store, dict) else []
        for f in (all_files or []):
            if not isinstance(f, dict):
                continue
            if _record_owner_scope(f) != "":
                continue
            if str(f.get("file_id") or "").strip() == clean_fid:
                target_entry = f
                break
        if target_entry is None:
            for f in (all_files or []):
                if not isinstance(f, dict) or _record_owner_scope(f) != "":
                    continue
                fn_low = str(f.get("filename") or "").strip().lower()
                if fn_low in KIE_BACKUP_KEYS_FILENAMES:
                    target_entry = f
                    break

        if isinstance(target_entry, dict):
            resolved_filename = str(target_entry.get("filename") or resolved_filename)
            gd_fid = str(target_entry.get("gdrive_file_id") or "").strip()
            # 1a. Try fresh Google Drive download first so user edits in Drive take effect immediately
            if gd_fid and "/" not in gd_fid:
                try:
                    from services.gdrive_service import gdrive_get_access_token, is_gdrive_authorized

                    if is_gdrive_authorized():
                        tok = gdrive_get_access_token(force_refresh=False)
                        gd_headers = {"Authorization": f"Bearer {tok}"}
                        r = HTTP_SESSION.get(
                            f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(gd_fid, safe='')}?alt=media",
                            headers=gd_headers,
                            timeout=20,
                        )
                        if r.status_code == 200 and r.content:
                            parsed_keys = extract_kie_keys_from_xlsx_bytes(r.content)
                            if parsed_keys:
                                keys = parsed_keys
                                source_used = "gdrive_xlsx"
                        elif r.status_code == 403:
                            # Handle native Google Sheets export to .xlsx
                            export_mime = urllib.parse.quote(
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                safe="",
                            )
                            r_exp = HTTP_SESSION.get(
                                f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(gd_fid, safe='')}/export?mimeType={export_mime}",
                                headers=gd_headers,
                                timeout=20,
                            )
                            if r_exp.status_code == 200 and r_exp.content:
                                parsed_keys = extract_kie_keys_from_xlsx_bytes(r_exp.content)
                                if parsed_keys:
                                    keys = parsed_keys
                                    source_used = "gdrive_sheets_export"
                except Exception:
                    pass

            # 1b. Fallback to local vault bytes cache
            if not keys:
                local_bytes = _read_local_vault_file_bytes(str(target_entry.get("file_id") or clean_fid))
                if local_bytes:
                    parsed_keys = extract_kie_keys_from_xlsx_bytes(local_bytes)
                    if parsed_keys:
                        keys = parsed_keys
                        source_used = "local_vault_xlsx"
    except Exception:
        pass

    # 2. Fallback: read from Spreadsheets Modal store (Admin root workbooks)
    if not keys:
        try:
            from routers.spreadsheet_routes import _load_spreadsheets_store

            sp_store = _load_spreadsheets_store()
            wbs = sp_store.get("workbooks") if isinstance(sp_store, dict) else []
            target_gd = str((target_entry or {}).get("gdrive_file_id") or "").strip()
            matched_wb = None
            for wb in (wbs or []):
                if not isinstance(wb, dict):
                    continue
                if str(wb.get("owner_scope") or "").strip() != "":
                    continue
                wb_name = str(wb.get("filename") or wb.get("name") or "").strip().lower()
                wb_gd = str(wb.get("gdrive_file_id") or "").strip()
                wb_fid = str(wb.get("file_id") or wb.get("id") or "").strip()
                if (
                    wb_fid == clean_fid
                    or (target_gd and wb_gd == target_gd)
                    or wb_name in KIE_BACKUP_KEYS_FILENAMES
                ):
                    matched_wb = wb
                    break
            if isinstance(matched_wb, dict):
                resolved_filename = str(matched_wb.get("filename") or resolved_filename)
                sheets = matched_wb.get("sheets") if isinstance(matched_wb.get("sheets"), list) else []
                if sheets and isinstance(sheets[0], dict):
                    rows = sheets[0].get("rows") or sheets[0].get("data") or []
                    parsed_keys = extract_kie_keys_from_rows(rows)
                    if parsed_keys:
                        keys = parsed_keys
                        source_used = "spreadsheet_store"
        except Exception:
            pass

    with _KIE_STATE_LOCK:
        _KIE_VAULT_KEYS_CACHE["loaded_at"] = now
        _KIE_VAULT_KEYS_CACHE["keys"] = list(keys)
        _KIE_VAULT_KEYS_CACHE["source"] = source_used
        _KIE_VAULT_KEYS_CACHE["file_id"] = clean_fid
        _KIE_VAULT_KEYS_CACHE["filename"] = resolved_filename

    return {
        "keys": keys,
        "source": source_used,
        "file_id": clean_fid,
        "filename": resolved_filename,
        "count": len(keys),
    }


def get_kie_api_key_pool(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Returns ordered, deduplicated list of Kie.ai keys: Primary (.env) first, then API_Kyes.xlsx Column A backups."""
    pool: List[Dict[str, Any]] = []
    seen = set()

    primary_key = get_kie_ai_api_key()
    if primary_key:
        seen.add(primary_key)
        pool.append({
            "key_id": "env_primary",
            "source": "env",
            "label": "Primary (.env)",
            "api_key": primary_key,
            "masked": mask_kie_api_key(primary_key),
            "is_primary": True,
        })

    vault_info = load_kie_backup_keys_from_vault(force_refresh=force_refresh)
    fname = vault_info.get("filename") or "API_Kyes.xlsx"
    for idx, bkey in enumerate(vault_info.get("keys") or [], start=1):
        clean_b = str(bkey or "").strip()
        if not clean_b or clean_b in seen:
            continue
        seen.add(clean_b)
        pool.append({
            "key_id": f"xlsx_backup_{idx}",
            "source": "vault_xlsx",
            "label": f"{fname} #{idx}",
            "api_key": clean_b,
            "masked": mask_kie_api_key(clean_b),
            "is_primary": False,
        })

    return pool


def normalize_kie_veo_model(model: Any) -> str:
    """Normalizes Veo 3.1 tier names to Kie.ai's active 'veo3_lite' tier."""
    raw = str(model or "veo3_lite").strip().lower()
    if raw in ("veo3_lite", "veo-3.1-lite", "veo-3-1-lite", "veo3.1-lite", "lite", "veo-3-1"):
        return "veo3_lite"
    # Kie.ai deprecated veo3_fast and veo3 quality tiers as of 2026-12-09; map safely to veo3_lite.
    if raw in ("veo3_fast", "veo3", "fast", "quality"):
        return "veo3_lite"
    return "veo3_lite"


def normalize_kie_resolution(resolution: Any) -> str:
    raw = str(resolution or "720p").strip().lower()
    if raw in ("1080p", "1080"):
        return "1080p"
    return "720p"


def normalize_kie_aspect_ratio(aspect_ratio: Any) -> str:
    raw = str(aspect_ratio or "9:16").strip()
    if raw in ("9:16", "16:9", "Auto"):
        return raw
    if raw.lower() == "auto":
        return "Auto"
    return "9:16"


def estimate_kie_veo_plan(
    model: Any = "veo3_lite",
    resolution: Any = "720p",
    target_duration_seconds: Any = 16,
    aspect_ratio: Any = "9:16",
) -> Dict[str, Any]:
    """Pure planner for Kie.ai Veo 3.1 Lite segment count, extend steps, and estimated credit cost."""
    clean_model = normalize_kie_veo_model(model)
    clean_res = normalize_kie_resolution(resolution)
    clean_ar = normalize_kie_aspect_ratio(aspect_ratio)
    try:
        raw_dur = int(float(target_duration_seconds or 16))
    except Exception:
        raw_dur = 16
    if raw_dur <= 10:
        segments = 1
    elif raw_dur <= 18:
        segments = 2
    else:
        segments = 3
    total_seconds = segments * 8
    extend_steps = segments - 1
    base_credits = 35 if clean_res == "1080p" else 30
    extend_credits_each = 30
    estimated_credits = base_credits + (extend_steps * extend_credits_each)
    mode_label = (
        f"1×8s ({clean_res})"
        if extend_steps == 0
        else f"8s + {extend_steps}×Extend = {total_seconds}s ({clean_res})"
    )
    return {
        "model": clean_model,
        "outer_model": "veo-3-1",
        "extend_tier": "lite",
        "resolution": clean_res,
        "aspect_ratio": clean_ar,
        "segments": segments,
        "extend_steps": extend_steps,
        "target_duration_seconds": total_seconds,
        "base_credits": base_credits,
        "extend_credits_each": extend_credits_each,
        "estimated_credits": estimated_credits,
        "summary": f"{clean_ar} · {mode_label} · ~{estimated_credits} cr",
    }


def select_kie_hybrid_key_plan(
    pool_entries_with_credits: List[Dict[str, Any]],
    resolution: str = "720p",
    segments: int = 2,
) -> Dict[str, Any]:
    """
    Pure Hybrid (Option A + Option B) credit-allocation planner across Primary (.env) + API_Kyes.xlsx keys:
      - Option A (Preferred): Finds a single key with enough credits for ALL segments (Part 1 + native veo/extend).
      - Option B (Shared Credits Fallback): If no single key can cover all segments, allocates multiple keys
        across segments so Part 1 runs on Key A and Part 2+ runs via Last-Frame Image-to-Video + FFmpeg stitch on Key B+.
    """
    clean_res = normalize_kie_resolution(resolution)
    seg_count = max(1, min(int(segments or 1), 3))
    base_cost = 35 if clean_res == "1080p" else 30
    native_extend_cost = 30
    i2v_seg_cost = 35 if clean_res == "1080p" else 30
    total_native_cost = base_cost + max(0, seg_count - 1) * native_extend_cost
    total_i2v_cost = base_cost + max(0, seg_count - 1) * i2v_seg_cost

    eligible: List[Dict[str, Any]] = []
    total_pool_credits = 0.0
    for item in (pool_entries_with_credits or []):
        if not isinstance(item, dict):
            continue
        cr_raw = item.get("credits")
        try:
            cr = float(cr_raw) if cr_raw is not None else -1.0
        except Exception:
            cr = -1.0
        if cr >= 0:
            total_pool_credits += cr
        if item.get("status") == "success" and cr >= base_cost:
            eligible.append({**item, "_cr": cr})

    # Option A: Single key can fund the ENTIRE run (Part 1 + native veo/extend)
    for item in eligible:
        if item["_cr"] >= total_native_cost:
            chosen = {k: v for k, v in item.items() if k != "_cr"}
            return {
                "strategy": "option_a_native_extend" if seg_count >= 2 else "single_8s",
                "use_last_frame_i2v": False,
                "part1_key": chosen,
                "continuation_keys": [chosen] * max(0, seg_count - 1),
                "required_credits": total_native_cost,
                "total_pool_credits": round(total_pool_credits, 2),
                "reason": (
                    f"{chosen.get('label') or chosen.get('masked')} has {int(item['_cr'])} cr "
                    f"(>= {total_native_cost} cr needed for seamless native {'veo/extend' if seg_count >= 2 else '8s'})."
                ),
            }

    # Option B: Hybrid Shared Credits across multiple keys (Part 1 on Key A, Part 2+ via Last-Frame I2V on Key B+)
    if seg_count >= 2 and eligible:
        virtual_balances = [float(it["_cr"]) for it in eligible]
        assigned: List[Dict[str, Any]] = []
        seg_costs = [base_cost] + [i2v_seg_cost] * (seg_count - 1)
        for cost in seg_costs:
            picked_idx = None
            for i, bal in enumerate(virtual_balances):
                if bal >= cost:
                    picked_idx = i
                    break
            if picked_idx is None:
                assigned = []
                break
            virtual_balances[picked_idx] -= cost
            assigned.append({k: v for k, v in eligible[picked_idx].items() if k != "_cr"})

        if len(assigned) == seg_count:
            distinct_keys = len({a.get("api_key") or a.get("masked") for a in assigned})
            return {
                "strategy": "option_b_shared_last_frame",
                "use_last_frame_i2v": distinct_keys >= 2,
                "part1_key": assigned[0],
                "continuation_keys": assigned[1:],
                "required_credits": total_i2v_cost,
                "total_pool_credits": round(total_pool_credits, 2),
                "reason": (
                    f"No single key had >= {total_native_cost} cr; sharing credits across {distinct_keys} keys "
                    f"via Last-Frame Image-to-Video + FFmpeg stitch ({total_i2v_cost} cr total)."
                ),
            }

    # Fallback if a single key still has >= base_cost (e.g. for 1-segment call or best-effort attempt)
    return {
        "strategy": "insufficient_credits",
        "use_last_frame_i2v": False,
        "part1_key": ({k: v for k, v in eligible[0].items() if k != "_cr"} if eligible else None),
        "continuation_keys": [],
        "required_credits": total_native_cost,
        "total_pool_credits": round(total_pool_credits, 2),
        "reason": (
            f"Insufficient combined Kie.ai credits across all {len(pool_entries_with_credits or [])} key(s): "
            f"{round(total_pool_credits, 1)} cr available, {total_native_cost} cr needed for {seg_count * 8}s @ {clean_res}."
        ),
    }


def build_kie_veo_generate_payload(
    prompt: str,
    model: str = "veo3_lite",
    resolution: str = "720p",
    aspect_ratio: str = "9:16",
    generation_type: str = "TEXT_2_VIDEO",
    enable_translation: bool = False,
    seeds: Optional[int] = None,
    watermark: str = "",
    image_urls: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Builds the exact Kie.ai POST /api/v1/jobs/createTask payload for Veo 3.1 Lite (Text-to-Video or Last-Frame I2V)."""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Missing 'prompt' for Kie.ai Veo 3.1 Lite video generation.")
    clean_model = normalize_kie_veo_model(model)
    clean_res = normalize_kie_resolution(resolution)
    clean_ar = normalize_kie_aspect_ratio(aspect_ratio)
    clean_imgs = [
        str(u or "").strip()
        for u in (image_urls or [])
        if str(u or "").strip().startswith(("http://", "https://"))
    ]
    clean_gen_type = str(generation_type or "TEXT_2_VIDEO").strip().upper()
    if clean_imgs and clean_gen_type == "TEXT_2_VIDEO":
        clean_gen_type = "FIRST_AND_LAST_FRAMES_2_VIDEO"
    if clean_gen_type not in ("TEXT_2_VIDEO", "FIRST_AND_LAST_FRAMES_2_VIDEO", "REFERENCE_2_VIDEO"):
        clean_gen_type = "TEXT_2_VIDEO"

    input_obj: Dict[str, Any] = {
        "prompt": clean_prompt,
        "model": clean_model,
        "generation_type": clean_gen_type,
        "aspect_ratio": clean_ar,
        "resolution": clean_res,
        "enable_translation": bool(enable_translation),
    }
    if clean_imgs:
        input_obj["image_urls"] = clean_imgs[:2]
    if seeds is not None:
        try:
            seed_int = int(seeds)
            if 10000 <= seed_int <= 99999:
                input_obj["seeds"] = seed_int
        except Exception:
            pass
    wm = str(watermark or "").strip()
    if wm:
        input_obj["watermark"] = wm

    return {
        "model": "veo-3-1",
        "input": input_obj,
    }


def build_kie_veo_extend_payload(
    task_id: str,
    prompt: str,
    extend_tier: str = "lite",
    seeds: Optional[int] = None,
    watermark: str = "",
) -> Dict[str, Any]:
    """Builds the exact Kie.ai POST /api/v1/jobs/createTask payload for Veo 3.1 Video Extension."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        raise ValueError("Missing 'task_id' for Kie.ai Veo 3.1 video extension.")
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Missing 'prompt' for Kie.ai Veo 3.1 video extension.")
    clean_tier = str(extend_tier or "lite").strip().lower()
    if clean_tier not in ("lite",):
        clean_tier = "lite"

    input_obj: Dict[str, Any] = {
        "task_id": clean_task_id,
        "prompt": clean_prompt,
        "model": clean_tier,
    }
    if seeds is not None:
        try:
            seed_int = int(seeds)
            if 10000 <= seed_int <= 99999:
                input_obj["seeds"] = seed_int
        except Exception:
            pass
    wm = str(watermark or "").strip()
    if wm:
        input_obj["watermark"] = wm

    return {
        "model": "veo/extend",
        "input": input_obj,
    }


def _extract_url_list(obj: Any) -> List[str]:
    if isinstance(obj, str):
        u = obj.strip()
        return [u] if u.startswith(("http://", "https://")) else []
    if isinstance(obj, list):
        out: List[str] = []
        for item in obj:
            if isinstance(item, str) and item.strip().startswith(("http://", "https://")):
                out.append(item.strip())
            elif isinstance(item, dict):
                for k in ("url", "videoUrl", "video_url", "downloadUrl", "download_url"):
                    v = str(item.get(k) or "").strip()
                    if v.startswith(("http://", "https://")):
                        out.append(v)
                        break
        return out
    return []


def parse_kie_record_info(raw_response: Any, task_id: str = "") -> Dict[str, Any]:
    """Pure parser for Kie.ai GET /api/v1/jobs/recordInfo (and veo/record-info) payloads."""
    if not isinstance(raw_response, dict):
        return {
            "status": "error",
            "task_id": task_id,
            "message": "Invalid non-JSON response from Kie.ai.",
        }

    code = raw_response.get("code")
    if code is not None and int(code) != 200:
        msg = str(raw_response.get("msg") or raw_response.get("message") or f"Kie.ai API error code {code}").strip()
        return {
            "status": "error",
            "task_id": task_id,
            "kie_code": int(code),
            "message": msg,
            "raw": raw_response,
        }

    data = raw_response.get("data") if isinstance(raw_response.get("data"), dict) else raw_response
    resolved_task_id = str(data.get("taskId") or data.get("task_id") or task_id or "").strip()

    state_raw = str(data.get("state") or "").strip().lower()
    success_flag = data.get("successFlag")
    if not state_raw and success_flag is not None:
        sf_map = {0: "generating", 1: "success", 2: "fail", 3: "fail"}
        try:
            state_raw = sf_map.get(int(success_flag), "generating")
        except Exception:
            state_raw = "generating"
    if not state_raw:
        state_raw = "generating"

    is_complete = state_raw in ("success", "completed", "complete")
    is_failed = state_raw in ("fail", "failed", "error", "canceled", "cancelled")

    parsed_result: Dict[str, Any] = {}
    raw_result_json = data.get("resultJson") or data.get("result_json")
    if isinstance(raw_result_json, dict):
        parsed_result = raw_result_json
    elif isinstance(raw_result_json, str) and raw_result_json.strip():
        try:
            loaded = json.loads(raw_result_json)
            if isinstance(loaded, dict):
                parsed_result = loaded
        except Exception:
            parsed_result = {}

    info_obj = data.get("info") if isinstance(data.get("info"), dict) else {}
    nested_data = parsed_result.get("data") if isinstance(parsed_result.get("data"), dict) else {}
    nested_info = parsed_result.get("info") if isinstance(parsed_result.get("info"), dict) else {}

    def _collect_first(keys: List[str]) -> List[str]:
        for src in (parsed_result, nested_data, nested_info, info_obj, data):
            if not isinstance(src, dict):
                continue
            for k in keys:
                if k in src:
                    urls = _extract_url_list(src.get(k))
                    if urls:
                        return urls
        return []

    full_result_urls = _collect_first(["fullResultUrls", "full_result_urls"])
    result_urls = _collect_first(["resultUrls", "result_urls", "videoUrls", "video_urls", "videoUrl", "video_url"])
    origin_urls = _collect_first(["originUrls", "origin_urls"])

    primary_video_url = ""
    if full_result_urls:
        primary_video_url = full_result_urls[0]
    elif result_urls:
        primary_video_url = result_urls[0]
    elif origin_urls:
        primary_video_url = origin_urls[0]

    fail_msg = str(
        data.get("failMsg")
        or data.get("fail_msg")
        or data.get("errorMessage")
        or data.get("error_message")
        or ""
    ).strip()

    return {
        "status": "success",
        "task_id": resolved_task_id,
        "render_status": state_raw,
        "complete": bool(is_complete and primary_video_url),
        "state_success": bool(is_complete),
        "failed": bool(is_failed),
        "video_url": primary_video_url,
        "download_url": primary_video_url,
        "has_full_stitched": bool(full_result_urls),
        "full_result_urls": full_result_urls,
        "result_urls": result_urls,
        "origin_urls": origin_urls,
        "error_message": fail_msg,
        "credits_consumed": data.get("creditsConsumed") or data.get("consumeCredits"),
        "raw": raw_response,
    }


def _extract_kie_http_error(resp: Any) -> str:
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            msg = payload.get("msg") or payload.get("message") or payload.get("error") or payload.get("detail")
            if msg:
                return str(msg)[:320]
    except Exception:
        pass
    return (getattr(resp, "text", "") or f"HTTP {getattr(resp, 'status_code', 502)}")[:320]


def _is_kie_credit_or_auth_error(res: Dict[str, Any]) -> bool:
    if not isinstance(res, dict):
        return False
    code = int(res.get("kie_code") or res.get("http_status") or 0)
    if code in (401, 402, 403):
        return True
    msg_low = str(res.get("message") or "").lower()
    return any(tok in msg_low for tok in ("credit", "balance", "insufficient", "quota", "unauthorized", "invalid api key", "not enough"))


def kie_check_single_key_credit_sync(api_key: str) -> Dict[str, Any]:
    """Queries GET https://api.kie.ai/api/v1/chat/credit for one specific Kie.ai API key."""
    clean_key = str(api_key or "").strip()
    if not clean_key:
        return {
            "status": "unconfigured",
            "configured": False,
            "credits": None,
            "message": "Empty Kie.ai API key.",
        }
    try:
        resp = HTTP_SESSION.get(
            f"{KIE_AI_API_BASE}/chat/credit",
            headers=_kie_headers(clean_key),
            timeout=15,
        )
        if resp.status_code != 200:
            return {
                "status": "error",
                "configured": True,
                "credits": None,
                "http_status": resp.status_code,
                "message": _extract_kie_http_error(resp),
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "configured": True,
                "credits": None,
                "kie_code": code,
                "message": str(data.get("msg") or f"Kie.ai returned code {code}"),
            }
        credits_val = data.get("data") if isinstance(data, dict) else None
        return {
            "status": "success",
            "configured": True,
            "credits": credits_val,
            "raw": data,
        }
    except Exception as exc:
        return {
            "status": "error",
            "configured": True,
            "credits": None,
            "message": str(exc),
        }


def _probe_kie_pool_live_internal(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Internal helper returning full pool entries (including raw api_key — NEVER return this directly to browser!)."""
    pool = get_kie_api_key_pool(force_refresh=force_refresh)
    if not pool:
        return []

    def _probe_one(entry: Dict[str, Any]) -> Dict[str, Any]:
        chk = kie_check_single_key_credit_sync(entry["api_key"])
        return {
            **entry,
            "status": chk.get("status"),
            "credits": chk.get("credits"),
            "message": chk.get("message") or "",
        }

    if len(pool) == 1:
        return [_probe_one(pool[0])]

    with ThreadPoolExecutor(max_workers=min(6, len(pool))) as ex:
        return list(ex.map(_probe_one, pool))


def kie_get_account_sync(include_backup_pool: bool = True, force_refresh: bool = False) -> Dict[str, Any]:
    """Queries live Kie.ai credit balance across Primary (.env) + API_Kyes.xlsx backup pool (never returns raw keys)."""
    pool = get_kie_api_key_pool(force_refresh=force_refresh) if include_backup_pool else (
        [{"key_id": "env_primary", "source": "env", "label": "Primary (.env)", "api_key": get_kie_ai_api_key(), "masked": mask_kie_api_key(get_kie_ai_api_key()), "is_primary": True}]
        if get_kie_ai_api_key()
        else []
    )
    if not pool:
        return {
            "status": "unconfigured",
            "configured": False,
            "credits": None,
            "pool_total_credits": 0,
            "pool_keys_count": 0,
            "backup_keys_count": 0,
            "backup_file_id": KIE_BACKUP_KEYS_FILE_ID,
            "message": "KIE_AI_API_KEY is not set in .env yet (and no backup keys loaded from API_Kyes.xlsx).",
        }

    # Fast single-key path when no backups are present (keeps exact unit-test HTTP call behavior!)
    if len(pool) == 1:
        single = kie_check_single_key_credit_sync(pool[0]["api_key"])
        cr_num = float(single.get("credits") or 0) if single.get("credits") is not None else 0.0
        return {
            "status": single.get("status"),
            "configured": True,
            "credits": single.get("credits"),
            "primary_credits": single.get("credits") if pool[0]["is_primary"] else None,
            "pool_total_credits": round(cr_num, 2) if single.get("status") == "success" else 0,
            "pool_keys_count": 1,
            "backup_keys_count": 0 if pool[0]["is_primary"] else 1,
            "usable_keys_count": 1 if (single.get("status") == "success" and cr_num >= 30) else 0,
            "backup_file_id": KIE_BACKUP_KEYS_FILE_ID,
            "pool_keys": [{
                "key_id": pool[0]["key_id"],
                "label": pool[0]["label"],
                "source": pool[0]["source"],
                "masked": pool[0]["masked"],
                "status": single.get("status"),
                "credits": single.get("credits"),
                "message": single.get("message") or "",
            }],
            "message": single.get("message") or "",
            "raw": single.get("raw"),
        }

    probed = _probe_kie_pool_live_internal(force_refresh=force_refresh)
    sanitized_keys: List[Dict[str, Any]] = []
    total_cr = 0.0
    usable_count = 0
    primary_cr = None
    first_ok_cr = None
    any_ok = False
    first_err_msg = ""

    for item in probed:
        ok = item.get("status") == "success"
        cr_val = item.get("credits")
        cr_f = float(cr_val) if (ok and cr_val is not None) else 0.0
        if ok:
            any_ok = True
            total_cr += cr_f
            if cr_f >= 30:
                usable_count += 1
            if first_ok_cr is None:
                first_ok_cr = cr_val
            if item.get("is_primary"):
                primary_cr = cr_val
        elif not first_err_msg:
            first_err_msg = str(item.get("message") or "")
        sanitized_keys.append({
            "key_id": item.get("key_id"),
            "label": item.get("label"),
            "source": item.get("source"),
            "masked": item.get("masked"),
            "status": item.get("status"),
            "credits": cr_val,
            "message": item.get("message") or "",
        })

    backup_count = sum(1 for item in probed if not item.get("is_primary"))
    return {
        "status": "success" if any_ok else "error",
        "configured": True,
        "credits": primary_cr if primary_cr is not None else first_ok_cr,
        "primary_credits": primary_cr,
        "pool_total_credits": round(total_cr, 2),
        "pool_keys_count": len(sanitized_keys),
        "backup_keys_count": backup_count,
        "usable_keys_count": usable_count,
        "backup_file_id": KIE_BACKUP_KEYS_FILE_ID,
        "hybrid_shared_enabled": True,
        "pool_keys": sanitized_keys,
        "message": "" if any_ok else (first_err_msg or "All configured Kie.ai keys returned an error."),
    }


def _extract_last_frame_and_upload_public_sync(video_url: str) -> Dict[str, Any]:
    """
    Option B helper: downloads the completed Part 1 video (with SSRF guard), extracts the exact final frame
    as a crisp JPEG via FFmpeg, and uploads it to a public HTTPS URL (Cloudinary preferred, Admin Files Vault fallback)
    so a backup Kie.ai key can continue the scene via FIRST_AND_LAST_FRAMES_2_VIDEO.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return {
            "status": "error",
            "message": "FFmpeg is required for cross-key Last-Frame continuation (Option B), but 'ffmpeg' is not installed on this server.",
        }

    from routers.files_routes import _validate_safe_remote_media_url

    try:
        safe_url = _validate_safe_remote_media_url(video_url)
    except Exception as exc:
        return {"status": "error", "message": f"Invalid Part 1 video URL for last-frame extraction: {exc}"}

    tmp_dir = tempfile.mkdtemp(prefix="glennbot_kie_lastframe_")
    try:
        vid_path = os.path.join(tmp_dir, "part1.mp4")
        frame_path = os.path.join(tmp_dir, "last_frame.jpg")
        resp = HTTP_SESSION.get(
            safe_url,
            headers={"User-Agent": "GlennBot-Kie-LastFrame/1.0"},
            stream=True,
            timeout=(15, 120),
            allow_redirects=True,
        )
        if resp.status_code != 200:
            return {"status": "error", "message": f"Failed to download Part 1 video for last-frame extraction (HTTP {resp.status_code})."}
        total_b = 0
        with open(vid_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                total_b += len(chunk)
                if total_b > 120 * 1024 * 1024:
                    return {"status": "error", "message": "Part 1 video exceeded 120 MB safety limit during last-frame extraction."}
                f.write(chunk)

        # Extract final frame (~0.15s from end; fallback -0.5s, then first frame)
        extracted = False
        for seek_args in (["-sseof", "-0.15"], ["-sseof", "-0.5"], []):
            cmd = [ffmpeg_bin, "-y"] + seek_args + ["-i", vid_path, "-update", "1", "-frames:v", "1", "-q:v", "2", frame_path]
            proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=30)
            if proc.returncode == 0 and os.path.exists(frame_path) and os.path.getsize(frame_path) > 512:
                extracted = True
                break
        if not extracted:
            return {"status": "error", "message": "FFmpeg could not extract the final frame from Part 1 video."}

        with open(frame_path, "rb") as ff:
            jpg_bytes = ff.read()

        # Upload to Cloudinary for fast, globally-reachable HTTPS image URL
        if CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
            try:
                import cloudinary.uploader

                pub_id = f"glennbot_temp_kie_frames/frame_{uuid.uuid4().hex[:12]}"
                up = cloudinary.uploader.upload(
                    io.BytesIO(jpg_bytes),
                    resource_type="image",
                    public_id=pub_id,
                    format="jpg",
                    overwrite=True,
                )
                sec_url = str((up or {}).get("secure_url") or "").strip()
                if sec_url.startswith("https://"):
                    return {
                        "status": "success",
                        "image_url": sec_url,
                        "cleanup_provider": "cloudinary",
                        "cleanup_id": pub_id,
                    }
            except Exception:
                pass

        # Fallback: save temporary image to Admin Files Vault (publicly streamable for image/*)
        try:
            from core.config import get_dynamic_base_url
            from routers.files_routes import save_uploaded_bytes_to_files_vault

            fname = f"kie_temp_lastframe_{uuid.uuid4().hex[:10]}.jpg"
            saved = save_uploaded_bytes_to_files_vault(
                file_bytes=jpg_bytes,
                filename=fname,
                content_type="image/jpeg",
                notes="Temporary Kie.ai Last-Frame Bridge (Auto-cleaned)",
                async_gdrive=False,
                owner_scope="",
            )
            rec = saved.get("record") if isinstance(saved, dict) and isinstance(saved.get("record"), dict) else (saved if isinstance(saved, dict) else {})
            fid = str(rec.get("file_id") or "").strip()
            if fid:
                origin = get_dynamic_base_url(prefer_public=True).rstrip("/")
                return {
                    "status": "success",
                    "image_url": f"{origin}/api/files/{fid}/stream",
                    "cleanup_provider": "files_vault",
                    "cleanup_id": fid,
                }
        except Exception as exc:
            return {"status": "error", "message": f"Failed to host temporary last-frame image: {exc}"}

        return {"status": "error", "message": "Could not generate a public HTTPS URL for Part 1's last frame."}
    finally:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def _cleanup_temp_last_frame_sync(upload_info: Optional[Dict[str, Any]]) -> None:
    if not isinstance(upload_info, dict):
        return
    prov = str(upload_info.get("cleanup_provider") or "").strip()
    cid = str(upload_info.get("cleanup_id") or "").strip()
    if not prov or not cid:
        return
    if prov == "cloudinary":
        try:
            import cloudinary.uploader

            cloudinary.uploader.destroy(cid, resource_type="image", invalidate=True)
        except Exception:
            pass
    elif prov == "files_vault":
        try:
            from routers.files_routes import _delete_vault_file_internal

            _delete_vault_file_internal(cid)
        except Exception:
            pass


def _submit_kie_veo_create_with_key_sync(
    payload: Dict[str, Any],
    api_key: str,
    key_label: str = "",
) -> Dict[str, Any]:
    """Submits POST /api/v1/jobs/createTask using a specific Kie.ai API key."""
    try:
        resp = HTTP_SESSION.post(
            f"{KIE_AI_API_BASE}/jobs/createTask",
            headers=_kie_headers(api_key),
            json=payload,
            timeout=45,
        )
        if resp.status_code not in (200, 201, 202):
            return {
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Kie.ai Veo generate failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
                "request_payload": payload,
                "key_label": key_label,
                "key_masked": mask_kie_api_key(api_key),
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "http_status": 402 if code == 402 else 400,
                "kie_code": code,
                "message": f"Kie.ai Veo generate rejected ({code}): {data.get('msg') or 'Unknown error'}",
                "raw": data,
                "key_label": key_label,
                "key_masked": mask_kie_api_key(api_key),
            }
        task_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        task_id = str(task_data.get("taskId") or task_data.get("task_id") or "").strip()
        if not task_id:
            return {
                "status": "error",
                "message": "Kie.ai createTask succeeded without returning a 'taskId'.",
                "raw": data,
            }
        _remember_task_owner_key(task_id, api_key, label=key_label)
        return {
            "status": "success",
            "task_id": task_id,
            "taskId": task_id,
            "key_label": key_label,
            "key_masked": mask_kie_api_key(api_key),
            "raw": data,
        }
    except Exception as exc:
        return {"status": "error", "message": f"Kie.ai generate request exception: {exc}"}


def kie_create_veo_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Starts a Veo 3.1 Lite video generation task on Kie.ai with automatic Hybrid (Option A + Option B) key selection."""
    prompt_val = str(body.get("prompt") or DEFAULT_KIE_KITTEN_COUPLE_PROMPT).strip()
    model_val = normalize_kie_veo_model(body.get("model") or "veo3_lite")
    resolution_val = normalize_kie_resolution(body.get("resolution") or "720p")
    aspect_ratio = normalize_kie_aspect_ratio(body.get("aspect_ratio") or "9:16")
    generation_type = str(body.get("generation_type") or "TEXT_2_VIDEO").strip().upper()
    enable_translation = bool(body.get("enable_translation", False))
    seeds = body.get("seeds")
    watermark = str(body.get("watermark") or "").strip()
    image_urls = body.get("image_urls") if isinstance(body.get("image_urls"), list) else None
    explicit_api_key = str(body.get("api_key_override") or "").strip()
    explicit_key_label = str(body.get("key_label") or "").strip()

    try:
        segments = int(body.get("segments") or 0)
    except Exception:
        segments = 0
    if segments <= 0 and body.get("target_duration_seconds"):
        segments = estimate_kie_veo_plan(
            model=model_val,
            resolution=resolution_val,
            target_duration_seconds=body.get("target_duration_seconds"),
            aspect_ratio=aspect_ratio,
        )["segments"]
    if segments <= 0:
        segments = 1

    try:
        payload = build_kie_veo_generate_payload(
            prompt=prompt_val,
            model=model_val,
            resolution=resolution_val,
            aspect_ratio=aspect_ratio,
            generation_type=generation_type,
            enable_translation=enable_translation,
            seeds=seeds,
            watermark=watermark,
            image_urls=image_urls,
        )
    except ValueError as ve:
        return {"status": "error", "message": str(ve)}

    # Explicit key override path (used internally by Option B continuation step)
    if explicit_api_key:
        res = _submit_kie_veo_create_with_key_sync(payload, explicit_api_key, key_label=explicit_key_label or mask_kie_api_key(explicit_api_key))
        if res.get("status") == "success":
            res.update({"model": model_val, "resolution": resolution_val, "aspect_ratio": aspect_ratio})
        return res

    pool = get_kie_api_key_pool(force_refresh=False)
    if not pool:
        return {
            "status": "error",
            "configured": False,
            "message": "KIE_AI_API_KEY is not configured in .env yet (and no backup keys found in API_Kyes.xlsx).",
        }

    # Build candidate order:
    # - If only 1 key exists, call directly (zero extra credit-check roundtrip, 100% unit-test compatible)
    # - If backup pool has >= 2 keys, probe live credits & run Hybrid (Option A + Option B) planner!
    strategy_used = "single_key"
    shared_credit_mode = False
    ordered_candidates: List[Dict[str, Any]] = []
    if len(pool) == 1:
        ordered_candidates = list(pool)
    else:
        probed = _probe_kie_pool_live_internal(force_refresh=True)
        hybrid_plan = select_kie_hybrid_key_plan(probed, resolution=resolution_val, segments=segments)
        strategy_used = str(hybrid_plan.get("strategy") or "option_a_native_extend")
        shared_credit_mode = bool(hybrid_plan.get("use_last_frame_i2v"))
        preferred = hybrid_plan.get("part1_key")
        seen_keys = set()
        if isinstance(preferred, dict) and preferred.get("api_key"):
            ordered_candidates.append(preferred)
            seen_keys.add(preferred["api_key"])
        # Append remaining healthy keys sorted by highest credits first as instant failover
        rest = [
            it for it in probed
            if it.get("api_key") and it["api_key"] not in seen_keys and it.get("status") == "success" and float(it.get("credits") or 0) >= (35 if resolution_val == "1080p" else 30)
        ]
        rest.sort(key=lambda x: float(x.get("credits") or 0), reverse=True)
        ordered_candidates.extend(rest)
        if not ordered_candidates:
            # No key had enough credits — return clear pool credit summary before wasting calls
            return {
                "status": "error",
                "http_status": 402,
                "strategy": "insufficient_credits",
                "message": hybrid_plan.get("reason") or "All Kie.ai keys (primary + API_Kyes.xlsx) have insufficient credits.",
            }

    last_err: Dict[str, Any] = {}
    for cand in ordered_candidates:
        api_k = str(cand.get("api_key") or "").strip()
        lbl = str(cand.get("label") or mask_kie_api_key(api_k))
        res = _submit_kie_veo_create_with_key_sync(payload, api_k, key_label=lbl)
        if res.get("status") == "success":
            res.update({
                "model": model_val,
                "resolution": resolution_val,
                "aspect_ratio": aspect_ratio,
                "strategy": strategy_used,
                "shared_credit_mode": shared_credit_mode,
            })
            return res
        last_err = res
        if not _is_kie_credit_or_auth_error(res):
            return res

    return last_err or {"status": "error", "message": "Failed to create Kie.ai Veo video across all configured keys."}


def kie_extend_veo_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Starts a Veo 3.1 Lite video extension task on Kie.ai via POST /api/v1/jobs/createTask (model='veo/extend')."""
    source_task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    prompt_val = str(body.get("prompt") or "").strip()
    extend_tier = str(body.get("extend_tier") or body.get("tier") or "lite").strip().lower()
    seeds = body.get("seeds")
    watermark = str(body.get("watermark") or "").strip()

    owner_entry = _get_task_owner_key_entry(source_task_id)
    explicit_key = str(body.get("api_key_override") or "").strip()
    resolved_key = explicit_key or (owner_entry.get("api_key") if owner_entry else "") or get_kie_ai_api_key()
    resolved_label = (owner_entry.get("label") if owner_entry else "") or ("Primary (.env)" if resolved_key == get_kie_ai_api_key() else mask_kie_api_key(resolved_key))

    try:
        headers = _kie_headers(resolved_key)
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}

    try:
        payload = build_kie_veo_extend_payload(
            task_id=source_task_id,
            prompt=prompt_val,
            extend_tier=extend_tier,
            seeds=seeds,
            watermark=watermark,
        )
    except ValueError as ve:
        return {"status": "error", "message": str(ve)}

    try:
        resp = HTTP_SESSION.post(
            f"{KIE_AI_API_BASE}/jobs/createTask",
            headers=headers,
            json=payload,
            timeout=45,
        )
        if resp.status_code not in (200, 201, 202):
            return {
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Kie.ai Veo extend failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
                "request_payload": payload,
                "key_label": resolved_label,
                "key_masked": mask_kie_api_key(resolved_key),
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "http_status": 402 if code == 402 else 400,
                "kie_code": code,
                "message": f"Kie.ai Veo extend rejected ({code}): {data.get('msg') or 'Unknown error'}",
                "raw": data,
                "key_label": resolved_label,
                "key_masked": mask_kie_api_key(resolved_key),
            }
        task_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        new_task_id = str(task_data.get("taskId") or task_data.get("task_id") or "").strip()
        if not new_task_id:
            return {
                "status": "error",
                "message": "Kie.ai veo/extend succeeded without returning a 'taskId'.",
                "raw": data,
            }
        _remember_task_owner_key(new_task_id, resolved_key, label=resolved_label)
        return {
            "status": "success",
            "task_id": new_task_id,
            "taskId": new_task_id,
            "source_task_id": source_task_id,
            "extend_tier": "lite",
            "key_label": resolved_label,
            "key_masked": mask_kie_api_key(resolved_key),
            "raw": data,
        }
    except Exception as exc:
        return {"status": "error", "message": f"Kie.ai extend request exception: {exc}"}


def kie_get_task_status_sync(task_id: str, api_key_override: Optional[str] = None) -> Dict[str, Any]:
    """Queries GET https://api.kie.ai/api/v1/jobs/recordInfo?taskId=<task_id> using the owning API key."""
    clean_id = str(task_id or "").strip()
    if not clean_id:
        return {"status": "error", "message": "Missing Kie.ai 'task_id'."}
    owner_entry = _get_task_owner_key_entry(clean_id)
    resolved_key = str(api_key_override or "").strip() or (owner_entry.get("api_key") if owner_entry else "") or get_kie_ai_api_key()
    try:
        headers = _kie_headers(resolved_key)
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}
    try:
        resp = HTTP_SESSION.get(
            f"{KIE_AI_API_BASE}/jobs/recordInfo",
            headers=headers,
            params={"taskId": clean_id},
            timeout=30,
        )
        if resp.status_code != 200:
            return {
                "status": "error",
                "task_id": clean_id,
                "http_status": resp.status_code,
                "message": f"Kie.ai recordInfo failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
            }
        raw_data = resp.json() if resp.content else {}
        return parse_kie_record_info(raw_data, task_id=clean_id)
    except Exception as exc:
        return {"status": "error", "task_id": clean_id, "message": f"Kie.ai status check exception: {exc}"}


def kie_wait_for_task_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Polls Kie.ai recordInfo until the Veo 3.1 Lite task succeeds, fails, or times out.
    Also accepts optional `previous_video_urls` (for extension tasks) so if Kie.ai returns only the
    continuation segment without `fullResultUrls`, the caller receives `clip_urls` + `needs_ffmpeg_stitch=True`."""
    task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    if not task_id:
        return {"status": "error", "message": "Missing 'task_id' for Kie.ai render wait."}
    try:
        poll_interval = max(2.0, min(float(body.get("poll_interval_seconds") or 6.0), 30.0))
    except Exception:
        poll_interval = 6.0
    try:
        max_wait = max(15.0, min(float(body.get("max_wait_seconds") or 480.0), 900.0))
    except Exception:
        max_wait = 480.0

    prev_urls_raw = body.get("previous_video_urls")
    prev_urls: List[str] = []
    if isinstance(prev_urls_raw, list) and prev_urls_raw:
        prev_urls = [str(u or "").strip() for u in prev_urls_raw if str(u or "").strip().startswith(("http://", "https://"))]
    elif isinstance(body.get("previous_video_url"), str):
        pu = str(body.get("previous_video_url") or "").strip()
        if pu.startswith(("http://", "https://")):
            prev_urls = [pu]

    api_key_override = str(body.get("api_key_override") or "").strip() or None
    started = time.time()
    polls = 0
    while True:
        polls += 1
        st = kie_get_task_status_sync(task_id, api_key_override=api_key_override)
        if st.get("status") != "success":
            return {**st, "polls": polls, "elapsed_seconds": round(time.time() - started, 2)}
        if st.get("complete") and st.get("video_url"):
            video_url = str(st.get("video_url") or "")
            has_full = bool(st.get("has_full_stitched"))
            clip_urls = list(prev_urls)
            if video_url and (not clip_urls or clip_urls[-1] != video_url):
                clip_urls.append(video_url)
            needs_ffmpeg_stitch = bool(prev_urls) and (not has_full) and (len(clip_urls) >= 2)
            return {
                "status": "success",
                "task_id": task_id,
                "render_status": "success",
                "complete": True,
                "video_url": video_url,
                "download_url": video_url,
                "has_full_stitched": has_full,
                "full_result_urls": st.get("full_result_urls") or [],
                "result_urls": st.get("result_urls") or [video_url],
                "clip_urls": clip_urls,
                "needs_ffmpeg_stitch": needs_ffmpeg_stitch,
                "credits_consumed": st.get("credits_consumed"),
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        if st.get("failed"):
            return {
                "status": "error",
                "task_id": task_id,
                "render_status": st.get("render_status") or "fail",
                "complete": False,
                "message": st.get("error_message") or f"Kie.ai render ended with status '{st.get('render_status')}'.",
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        elapsed = time.time() - started
        if elapsed >= max_wait:
            return {
                "status": "error",
                "task_id": task_id,
                "render_status": st.get("render_status") or "generating",
                "complete": False,
                "message": f"Timed out waiting for Kie.ai video render after {int(elapsed)}s (last status: {st.get('render_status')}).",
                "polls": polls,
                "elapsed_seconds": round(elapsed, 2),
            }
        time.sleep(min(poll_interval, max(0.2, max_wait - elapsed)))


def _run_option_b_last_frame_continuation_sync(
    prev_video_url: str,
    prompt: str,
    resolution: str,
    aspect_ratio: str,
    exclude_api_key: str = "",
    poll_interval: float = 6.0,
    max_wait: float = 480.0,
) -> Dict[str, Any]:
    """
    Option B (Shared Credits Fallback):
      1. Extracts the exact final frame from `prev_video_url` via FFmpeg and hosts it publicly.
      2. Picks a backup Kie.ai API key from API_Kyes.xlsx (or primary if different) with enough credits.
      3. Generates the continuation clip via Veo 3.1 Lite `FIRST_AND_LAST_FRAMES_2_VIDEO`.
      4. Cleans up the temp frame image and returns the new segment URL + task_id.
    """
    needed_cr = 35 if normalize_kie_resolution(resolution) == "1080p" else 30
    probed = _probe_kie_pool_live_internal(force_refresh=True)
    candidates = [
        it for it in probed
        if it.get("status") == "success" and float(it.get("credits") or 0) >= needed_cr
    ]
    # Prefer a different backup key when the Part 1 key ran dry, sorted by highest credits
    candidates.sort(
        key=lambda x: (1 if x.get("api_key") != exclude_api_key else 0, float(x.get("credits") or 0)),
        reverse=True,
    )
    if not candidates:
        return {
            "status": "error",
            "http_status": 402,
            "message": f"Option B Shared-Credits fallback failed: no backup key in API_Kyes.xlsx has >= {needed_cr} credits left.",
        }

    frame_res = _extract_last_frame_and_upload_public_sync(prev_video_url)
    if frame_res.get("status") != "success" or not frame_res.get("image_url"):
        return {
            "status": "error",
            "http_status": 502,
            "message": frame_res.get("message") or "Could not extract last frame for Option B continuation.",
        }

    last_err: Dict[str, Any] = {}
    try:
        for cand in candidates:
            api_k = str(cand.get("api_key") or "").strip()
            lbl = str(cand.get("label") or mask_kie_api_key(api_k))
            gen_res = kie_create_veo_video_sync({
                "prompt": prompt,
                "model": "veo3_lite",
                "resolution": resolution,
                "aspect_ratio": aspect_ratio,
                "generation_type": "FIRST_AND_LAST_FRAMES_2_VIDEO",
                "image_urls": [frame_res["image_url"]],
                "api_key_override": api_k,
                "key_label": lbl,
            })
            if gen_res.get("status") != "success":
                last_err = gen_res
                if _is_kie_credit_or_auth_error(gen_res):
                    continue
                return gen_res
            next_tid = str(gen_res.get("task_id") or "")
            wait_res = kie_wait_for_task_sync({
                "task_id": next_tid,
                "api_key_override": api_k,
                "poll_interval_seconds": poll_interval,
                "max_wait_seconds": max_wait,
            })
            if wait_res.get("status") != "success":
                return {
                    "status": "error",
                    "http_status": 502,
                    "task_id": next_tid,
                    "key_label": lbl,
                    "message": wait_res.get("message") or "Option B last-frame continuation render failed.",
                }
            return {
                "status": "success",
                "task_id": next_tid,
                "video_url": str(wait_res.get("video_url") or ""),
                "has_full_stitched": False,
                "method": "option_b_last_frame_i2v",
                "key_label": lbl,
                "key_masked": mask_kie_api_key(api_k),
                "elapsed_seconds": wait_res.get("elapsed_seconds"),
            }
        return last_err or {"status": "error", "http_status": 402, "message": "All backup keys failed during Option B continuation."}
    finally:
        _cleanup_temp_last_frame_sync(frame_res)


def kie_extend_sequence_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    Hybrid (Option A + Option B) Veo 3.1 Lite continuation engine:
      - Tries Option A (native `veo/extend` on the Part 1 owner key) first when that key still has credits.
      - If Part 1's key runs out of credits (HTTP 402 / insufficient balance) or Hybrid shared-credit mode is active,
        automatically falls back to Option B: extracts Part 1's exact last frame, calls a backup key from
        `API_Kyes.xlsx` (`file_2514093678a9`, Column A) via `FIRST_AND_LAST_FRAMES_2_VIDEO`, and flags
        `needs_ffmpeg_stitch=True` so the Pure JSON workflow stitches the clips seamlessly!
    """
    current_task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    if not current_task_id:
        return {"status": "error", "message": "Missing Part 1 'task_id' for Kie.ai Veo extension sequence."}

    raw_prompts = body.get("extend_prompts") or body.get("prompts")
    extend_prompts: List[str] = []
    if isinstance(raw_prompts, list):
        extend_prompts = [str(p or "").strip() for p in raw_prompts if str(p or "").strip()][:2]
    if not extend_prompts:
        single_p = str(body.get("prompt") or "").strip()
        if single_p:
            extend_prompts = [single_p]
    if not extend_prompts:
        return {"status": "error", "message": "Missing continuation prompt(s) for Kie.ai Veo extension."}

    prev_url = str(body.get("previous_video_url") or "").strip()
    resolution_val = normalize_kie_resolution(body.get("resolution") or "720p")
    aspect_ratio = normalize_kie_aspect_ratio(body.get("aspect_ratio") or "9:16")
    force_option_b = bool(body.get("shared_credit_mode", False))
    clip_urls: List[str] = [prev_url] if prev_url.startswith(("http://", "https://")) else []
    poll_interval = float(body.get("poll_interval_seconds") or 6.0)
    max_wait = float(body.get("max_wait_seconds") or 480.0)

    started = time.time()
    step_results: List[Dict[str, Any]] = []
    last_video_url = prev_url
    last_has_full = False
    used_option_b = False
    keys_used: List[str] = []

    owner_initial = _get_task_owner_key_entry(current_task_id)
    if owner_initial and owner_initial.get("label"):
        keys_used.append(f"{owner_initial['label']} ({owner_initial.get('masked')})")

    for idx, ext_prompt in enumerate(extend_prompts):
        step_owner = _get_task_owner_key_entry(current_task_id)
        owner_api_key = (step_owner.get("api_key") if step_owner else "") or get_kie_ai_api_key()
        did_option_b_step = False

        # Try Option A (Native veo/extend) unless Hybrid shared-credit mode explicitly requested Option B
        ext_res: Dict[str, Any] = {}
        if not force_option_b:
            ext_res = kie_extend_veo_video_sync({
                "task_id": current_task_id,
                "prompt": ext_prompt,
                "extend_tier": "lite",
            })

        if force_option_b or (ext_res.get("status") != "success" and _is_kie_credit_or_auth_error(ext_res)):
            # Automatic Hybrid Fallback -> Option B (Last-Frame Image-to-Video using backup key from API_Kyes.xlsx)
            if not last_video_url.startswith(("http://", "https://")):
                return {
                    "status": "error",
                    "http_status": 402,
                    "failed_step": idx + 1,
                    "message": (
                        f"Kie.ai extend step {idx + 1} ran out of credits on Part 1 key, and no previous_video_url "
                        "was provided for Option B Last-Frame fallback."
                    ),
                    "steps": step_results,
                }
            opt_b_res = _run_option_b_last_frame_continuation_sync(
                prev_video_url=last_video_url,
                prompt=ext_prompt,
                resolution=resolution_val,
                aspect_ratio=aspect_ratio,
                exclude_api_key=owner_api_key,
                poll_interval=poll_interval,
                max_wait=max_wait,
            )
            if opt_b_res.get("status") != "success":
                return {
                    "status": "error",
                    "http_status": opt_b_res.get("http_status") or 502,
                    "failed_step": idx + 1,
                    "message": (
                        f"Kie.ai Hybrid step {idx + 1}/{len(extend_prompts)} failed "
                        f"(Option A: {ext_res.get('message') or 'skipped'}; Option B: {opt_b_res.get('message')})"
                    ),
                    "steps": step_results,
                }
            used_option_b = True
            did_option_b_step = True
            current_task_id = str(opt_b_res.get("task_id") or "")
            last_video_url = str(opt_b_res.get("video_url") or "")
            last_has_full = False
            if last_video_url and (not clip_urls or clip_urls[-1] != last_video_url):
                clip_urls.append(last_video_url)
            k_tag = f"{opt_b_res.get('key_label')} ({opt_b_res.get('key_masked')})"
            if k_tag not in keys_used:
                keys_used.append(k_tag)
            step_results.append({
                "step": idx + 1,
                "method": "option_b_last_frame_i2v",
                "task_id": current_task_id,
                "video_url": last_video_url,
                "has_full_stitched": False,
                "key_label": opt_b_res.get("key_label"),
                "key_masked": opt_b_res.get("key_masked"),
                "elapsed_seconds": opt_b_res.get("elapsed_seconds"),
            })
            # After switching keys once, subsequent steps can try native extend on the new key if it has credits
            force_option_b = False

        if not did_option_b_step:
            if ext_res.get("status") != "success":
                return {
                    "status": "error",
                    "http_status": ext_res.get("http_status") or 400,
                    "failed_step": idx + 1,
                    "message": f"Kie.ai extend step {idx + 1}/{len(extend_prompts)} failed to submit: {ext_res.get('message')}",
                    "steps": step_results,
                }
            next_task_id = str(ext_res.get("task_id") or "")
            wait_res = kie_wait_for_task_sync({
                "task_id": next_task_id,
                "poll_interval_seconds": poll_interval,
                "max_wait_seconds": max_wait,
            })
            if wait_res.get("status") != "success":
                return {
                    "status": "error",
                    "http_status": 502,
                    "failed_step": idx + 1,
                    "task_id": next_task_id,
                    "message": f"Kie.ai extend step {idx + 1}/{len(extend_prompts)} render failed: {wait_res.get('message')}",
                    "steps": step_results,
                }
            current_task_id = next_task_id
            last_video_url = str(wait_res.get("video_url") or "")
            # Kie.ai's native `veo/extend` ALREADY returns the full combined video (source + extension)
            # inside `resultUrls[0]` (or `fullResultUrls[0]`), so it REPLACES the clip it extended rather
            # than appending (appending caused Video A + Combined A&B = 24s with duplicated Part 1!).
            if last_video_url:
                if clip_urls:
                    clip_urls[-1] = last_video_url
                else:
                    clip_urls = [last_video_url]
            last_has_full = len(clip_urls) == 1
            step_results.append({
                "step": idx + 1,
                "method": "option_a_native_extend",
                "task_id": next_task_id,
                "video_url": last_video_url,
                "has_full_stitched": last_has_full,
                "key_label": ext_res.get("key_label"),
                "key_masked": ext_res.get("key_masked"),
                "elapsed_seconds": wait_res.get("elapsed_seconds"),
            })

    needs_ffmpeg_stitch = len(clip_urls) >= 2
    return {
        "status": "success",
        "strategy_used": "option_b_shared_last_frame" if used_option_b else "option_a_native_extend",
        "shared_credit_fallback_used": used_option_b,
        "keys_used": keys_used,
        "task_id": current_task_id,
        "video_url": last_video_url,
        "download_url": last_video_url,
        "has_full_stitched": len(clip_urls) == 1,
        "clip_urls": clip_urls,
        "download_urls": clip_urls,
        "extend_steps_completed": len(step_results),
        "total_duration_seconds": (1 + len(step_results)) * 8,
        "needs_ffmpeg_stitch": needs_ffmpeg_stitch,
        "steps": step_results,
        "elapsed_seconds": round(time.time() - started, 2),
    }
