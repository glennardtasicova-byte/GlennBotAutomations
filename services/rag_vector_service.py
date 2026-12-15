import hashlib
import json
import math
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytz
from sqlalchemy import text

import core.database as db_mod
from core.config import HTTP_SESSION, MANILA_TZ

RAG_EMBEDDING_DIM = db_mod.RAG_EMBEDDING_DIM
DEFAULT_EMBEDDING_MODEL = (os.getenv("GEMINI_EMBEDDING_MODEL") or "gemini-embedding-001").strip() or "gemini-embedding-001"
_FALLBACK_EMBEDDING_MODELS = ("gemini-embedding-001", "text-embedding-005", "text-embedding-004")

_QUERY_EMBED_CACHE_LOCK = threading.Lock()
_QUERY_EMBED_CACHE: Dict[str, Tuple[float, List[float]]] = {}
_QUERY_EMBED_TTL_SEC = 300.0
_QUERY_EMBED_MAX_ITEMS = 256

_RAG_SYNC_DEBOUNCE_LOCK = threading.Lock()
_RAG_SYNC_TIMER: Optional[threading.Timer] = None


def _get_gemini_api_key() -> str:
    env_k = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip().strip('"').strip("'")
    if env_k:
        return env_k
    try:
        from services.ai_service import get_gemini_api_key_pool
        pool = get_gemini_api_key_pool()
        return pool[0] if pool else ""
    except Exception:
        return ""


def l2_normalize_vector(vec: Sequence[float], target_dim: int = RAG_EMBEDDING_DIM) -> List[float]:
    """Trims/pads to `target_dim` and L2-normalizes so cosine similarity equals dot product."""
    clean = [float(x) for x in (vec or [])[:target_dim]]
    if len(clean) < target_dim:
        clean.extend([0.0] * (target_dim - len(clean)))
    norm = math.sqrt(sum(v * v for v in clean))
    if norm <= 1e-12:
        return clean
    return [v / norm for v in clean]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Computes cosine similarity in [-1.0, 1.0] for two numeric vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(vec_a, vec_b):
        af = float(a)
        bf = float(b)
        dot += af * bf
        na += af * af
        nb += bf * bf
    denom = math.sqrt(na) * math.sqrt(nb)
    if denom <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / denom))


def format_pgvector_literal(vec: Sequence[float]) -> str:
    """Formats a float list into pgvector's canonical '[0.123456,...]' vector literal."""
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


def compute_chunk_content_hash(keywords_text: str, answer_text: str) -> str:
    raw = f"{str(keywords_text or '').strip()}\n---\n{str(answer_text or '').strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def extract_script_rows_from_workbook(wb: Dict[str, Any], sheet_filter: str = "") -> List[Dict[str, Any]]:
    """
    Extracts clean (rowNumber, sheetName, keywordsRaw, answerGuide) entries from a
    GlennBot workbook dictionary (supports both `cells` dict and `rows` 2D list formats).
    """
    if not isinstance(wb, dict):
        return []
    header_tokens_a = (
        "keyword", "keywords", "key sentence", "key phrases", "question",
        "questions", "tanong", "column a", "trigger", "topic", "thread id",
    )
    header_tokens_b = (
        "script", "answer", "answers", "reply", "replies", "sagot",
        "response", "column b", "conversations",
    )
    sheets = wb.get("sheets") or []
    if not isinstance(sheets, list):
        return []

    extracted: List[Dict[str, Any]] = []
    clean_sheet_filter = str(sheet_filter or "").strip().lower()

    for sh in sheets:
        if not isinstance(sh, dict):
            continue
        sh_name = str(sh.get("name") or "Sheet1").strip() or "Sheet1"
        if clean_sheet_filter and sh_name.lower() != clean_sheet_filter:
            continue

        row_pairs: Dict[int, Tuple[str, str]] = {}
        cells_map = sh.get("cells")
        if isinstance(cells_map, dict) and cells_map:
            row_nums = set()
            for ck in cells_map.keys():
                m = re.match(r"^[A-Za-z]+(\d+)$", str(ck or "").strip())
                if m:
                    row_nums.add(int(m.group(1)))
            for rn in sorted(row_nums):
                ca = str(cells_map.get(f"A{rn}") or cells_map.get(f"a{rn}") or "").strip()
                cb = str(cells_map.get(f"B{rn}") or cells_map.get(f"b{rn}") or "").strip()
                if ca and cb:
                    row_pairs[rn] = (ca, cb)

        rows_list = sh.get("rows")
        if not row_pairs and isinstance(rows_list, list):
            for idx, r_val in enumerate(rows_list, start=1):
                if isinstance(r_val, (list, tuple)) and len(r_val) >= 2:
                    ca = str(r_val[0] or "").strip()
                    cb = str(r_val[1] or "").strip()
                    if ca and cb:
                        row_pairs[idx] = (ca, cb)

        for rn in sorted(row_pairs.keys()):
            ca_s = re.sub(r"\s+", " ", row_pairs[rn][0]).strip()
            cb_s = re.sub(r"\s+", " ", row_pairs[rn][1]).strip()
            if not ca_s or not cb_s:
                continue
            if rn == 1 and (
                any(h in ca_s.lower() for h in header_tokens_a)
                or any(h in cb_s.lower() for h in header_tokens_b)
            ):
                continue
            cb_s = cb_s.replace(
                "https://glennard-tasico-rdqz.onrender.com",
                "https://glennard-tasico.2.29.196.54.sslip.io",
            )
            extracted.append({
                "rowNumber": rn,
                "sheetName": sh_name,
                "keywordsRaw": ca_s,
                "answerGuide": cb_s,
            })
        # Default to primary sheet (Sheet1) unless multi-sheet explicitly requested
        if extracted and not clean_sheet_filter:
            break

    return extracted


def embed_text_via_gemini(
    text_input: str,
    task_type: str = "RETRIEVAL_DOCUMENT",
    timeout: int = 12,
) -> Optional[List[float]]:
    """
    Generates a 768-dim L2-normalized semantic embedding via Gemini's REST Embedding API
    using the server-side `GEMINI_API_KEY` from `.env`. Returns None cleanly if unconfigured.
    """
    clean_text = re.sub(r"\s+", " ", str(text_input or "")).strip()
    if not clean_text:
        return None

    from services.ai_service import (
        get_gemini_api_key_pool,
        is_vertex_express_api_key,
        mark_gemini_key_cooldown,
    )
    key_pool = get_gemini_api_key_pool()
    if not key_pool:
        return None

    cache_key = ""
    if task_type == "RETRIEVAL_QUERY":
        cache_key = hashlib.sha256(f"{task_type}:{clean_text.lower()}".encode("utf-8")).hexdigest()
        now_ts = time.time()
        with _QUERY_EMBED_CACHE_LOCK:
            hit = _QUERY_EMBED_CACHE.get(cache_key)
            if hit and (now_ts - hit[0]) < _QUERY_EMBED_TTL_SEC:
                return list(hit[1])

    models_to_try: List[str] = []
    pref_model = (os.getenv("GEMINI_EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL).strip()
    for m in (pref_model, *_FALLBACK_EMBEDDING_MODELS):
        if m and m not in models_to_try:
            models_to_try.append(m)

    for active_key in key_pool:
        is_vertex_key = is_vertex_express_api_key(active_key)
        for model_name in models_to_try:
            try:
                if is_vertex_key:
                    url = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model_name}:predict"
                    headers = {
                        "Content-Type": "application/json",
                        "x-goog-api-key": active_key,
                    }
                    body = {
                        "instances": [
                            {
                                "content": clean_text[:6000],
                                "task_type": task_type,
                            }
                        ],
                        "parameters": {
                            "outputDimensionality": RAG_EMBEDDING_DIM,
                        },
                    }
                    resp = HTTP_SESSION.post(
                        url,
                        headers=headers,
                        json=body,
                        timeout=timeout,
                    )
                else:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:embedContent"
                    body = {
                        "model": f"models/{model_name}",
                        "content": {"parts": [{"text": clean_text[:6000]}]},
                        "taskType": task_type,
                        "outputDimensionality": RAG_EMBEDDING_DIM,
                    }
                    resp = HTTP_SESSION.post(
                        url,
                        params={"key": active_key},
                        json=body,
                        timeout=timeout,
                    )
                if resp.status_code == 200:
                    data = resp.json() or {}
                    values = ((data.get("embedding") or {}).get("values")) or []
                    if not values and isinstance(data.get("predictions"), list) and data["predictions"]:
                        pred0 = data["predictions"][0] or {}
                        values = ((pred0.get("embeddings") or {}).get("values")) or []
                    if isinstance(values, list) and len(values) >= 16:
                        norm_vec = l2_normalize_vector(values, target_dim=RAG_EMBEDDING_DIM)
                        if cache_key:
                            with _QUERY_EMBED_CACHE_LOCK:
                                if len(_QUERY_EMBED_CACHE) >= _QUERY_EMBED_MAX_ITEMS:
                                    oldest_k = min(_QUERY_EMBED_CACHE.items(), key=lambda kv: kv[1][0])[0]
                                    _QUERY_EMBED_CACHE.pop(oldest_k, None)
                                _QUERY_EMBED_CACHE[cache_key] = (time.time(), norm_vec)
                        return norm_vec
                elif resp.status_code in (400, 404):
                    continue
                elif resp.status_code == 429:
                    mark_gemini_key_cooldown(active_key, 60.0)
                    print(f"[RAG Embed] {model_name} (...{active_key[-4:] if len(active_key) >= 4 else '***'}) HTTP 429 -> rotating key")
                    break
                elif resp.status_code in (401, 403):
                    print(f"[RAG Embed] {model_name} (...{active_key[-4:] if len(active_key) >= 4 else '***'}) HTTP {resp.status_code} -> trying next key")
                    break
                else:
                    break
            except Exception:
                break
    return None


def sync_rag_entries_to_db(
    entries: List[Dict[str, Any]],
    source_name: str = "Script.xlsx",
    embed_fn: Optional[Callable[[str, str], Optional[List[float]]]] = None,
    force_reindex: bool = False,
) -> Dict[str, Any]:
    """
    Synchronizes parsed knowledge-base rows into `glennbot_rag_chunks` with content-hash
    deduplication so unchanged rows incur zero embedding API calls, edited/new rows are
    embedded and upserted, and removed rows are pruned.
    """
    pgvec_on = db_mod.ensure_rag_chunks_table()
    clean_source = str(source_name or "Script.xlsx").strip() or "Script.xlsx"
    embedder = embed_fn or (lambda txt, tt: embed_text_via_gemini(txt, task_type=tt))

    existing_hashes: Dict[str, str] = {}
    try:
        with db_mod.db_engine.connect() as conn:
            rows = conn.execute(
                text("SELECT chunk_id, content_hash FROM glennbot_rag_chunks WHERE source_name = :src"),
                {"src": clean_source},
            ).mappings().all()
            existing_hashes = {str(r["chunk_id"]): str(r["content_hash"] or "") for r in rows}
    except Exception as e:
        return {
            "status": "error",
            "source_name": clean_source,
            "pgvector_enabled": pgvec_on,
            "error": type(e).__name__,
        }

    indexed_count = 0
    skipped_count = 0
    failed_embed_count = 0
    active_chunk_ids = set()
    now_utc = datetime.now(pytz.utc)

    for ent in (entries or []):
        rn = int(ent.get("rowNumber") or 0)
        sh_name = str(ent.get("sheetName") or "Sheet1").strip() or "Sheet1"
        kw_text = str(ent.get("keywordsRaw") or "").strip()
        ans_text = str(ent.get("answerGuide") or "").strip()
        if rn <= 0 or not kw_text or not ans_text:
            continue

        chunk_id = f"{clean_source}:{sh_name}:row_{rn}"
        active_chunk_ids.add(chunk_id)
        c_hash = compute_chunk_content_hash(kw_text, ans_text)

        if not force_reindex and existing_hashes.get(chunk_id) == c_hash:
            skipped_count += 1
            continue

        doc_text = f"Questions / Keywords: {kw_text}\nAnswer / Script Guide: {ans_text}"
        vec = embedder(doc_text, "RETRIEVAL_DOCUMENT")
        if not vec:
            failed_embed_count += 1
            continue

        norm_vec = l2_normalize_vector(vec, target_dim=RAG_EMBEDDING_DIM)
        vec_json = json.dumps([round(v, 6) for v in norm_vec])
        vec_lit = format_pgvector_literal(norm_vec)

        try:
            with db_mod.db_engine.begin() as conn:
                if pgvec_on:
                    conn.execute(
                        text("""
                            INSERT INTO glennbot_rag_chunks
                            (chunk_id, source_name, sheet_name, row_number, keywords_text,
                             answer_text, content_hash, embedding_json, embedding, updated_at)
                            VALUES (:cid, :src, :sh, :rn, :kw, :ans, :ch, :ejson, CAST(:evec AS vector), :ts)
                            ON CONFLICT (chunk_id) DO UPDATE SET
                                source_name = EXCLUDED.source_name,
                                sheet_name = EXCLUDED.sheet_name,
                                row_number = EXCLUDED.row_number,
                                keywords_text = EXCLUDED.keywords_text,
                                answer_text = EXCLUDED.answer_text,
                                content_hash = EXCLUDED.content_hash,
                                embedding_json = EXCLUDED.embedding_json,
                                embedding = EXCLUDED.embedding,
                                updated_at = EXCLUDED.updated_at
                        """),
                        {
                            "cid": chunk_id,
                            "src": clean_source,
                            "sh": sh_name,
                            "rn": rn,
                            "kw": kw_text,
                            "ans": ans_text,
                            "ch": c_hash,
                            "ejson": vec_json,
                            "evec": vec_lit,
                            "ts": now_utc,
                        },
                    )
                else:
                    conn.execute(
                        text("""
                            INSERT INTO glennbot_rag_chunks
                            (chunk_id, source_name, sheet_name, row_number, keywords_text,
                             answer_text, content_hash, embedding_json, updated_at)
                            VALUES (:cid, :src, :sh, :rn, :kw, :ans, :ch, :ejson, :ts)
                            ON CONFLICT (chunk_id) DO UPDATE SET
                                source_name = EXCLUDED.source_name,
                                sheet_name = EXCLUDED.sheet_name,
                                row_number = EXCLUDED.row_number,
                                keywords_text = EXCLUDED.keywords_text,
                                answer_text = EXCLUDED.answer_text,
                                content_hash = EXCLUDED.content_hash,
                                embedding_json = EXCLUDED.embedding_json,
                                updated_at = EXCLUDED.updated_at
                        """),
                        {
                            "cid": chunk_id,
                            "src": clean_source,
                            "sh": sh_name,
                            "rn": rn,
                            "kw": kw_text,
                            "ans": ans_text,
                            "ch": c_hash,
                            "ejson": vec_json,
                            "ts": now_utc,
                        },
                    )
            indexed_count += 1
        except Exception:
            failed_embed_count += 1

    # Prune chunks whose rows were deleted from the workbook
    stale_ids = [cid for cid in existing_hashes.keys() if cid not in active_chunk_ids]
    deleted_count = 0
    if stale_ids and (indexed_count > 0 or skipped_count > 0 or len(entries) == 0):
        try:
            with db_mod.db_engine.begin() as conn:
                for cid in stale_ids:
                    conn.execute(
                        text("DELETE FROM glennbot_rag_chunks WHERE chunk_id = :cid"),
                        {"cid": cid},
                    )
                    deleted_count += 1
        except Exception:
            pass

    return {
        "status": "success",
        "source_name": clean_source,
        "pgvector_enabled": pgvec_on,
        "indexed": indexed_count,
        "skipped": skipped_count,
        "deleted": deleted_count,
        "failed_embeddings": failed_embed_count,
        "total_active": len(active_chunk_ids),
        "updated_at": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
    }


def sync_script_workbook_to_rag(
    wb: Dict[str, Any],
    embed_fn: Optional[Callable[[str, str], Optional[List[float]]]] = None,
    force_reindex: bool = False,
) -> Dict[str, Any]:
    """Extracts rows from a Script.xlsx workbook dict and syncs them into pgvector."""
    src_name = str(wb.get("name") or wb.get("title") or "Script.xlsx").strip() or "Script.xlsx"
    entries = extract_script_rows_from_workbook(wb)
    return sync_rag_entries_to_db(
        entries=entries,
        source_name=src_name,
        embed_fn=embed_fn,
        force_reindex=force_reindex,
    )


def schedule_sync_script_workbook_to_rag(wb: Dict[str, Any], delay_seconds: float = 1.5) -> None:
    """Debounced background sync from Google Drive / Dashboard Script.xlsx edits -> pgvector."""
    global _RAG_SYNC_TIMER
    if not isinstance(wb, dict) or not _get_gemini_api_key():
        return
    wb_copy = json.loads(json.dumps(wb, ensure_ascii=False, default=str))

    def _run_sync():
        global _RAG_SYNC_TIMER
        with _RAG_SYNC_DEBOUNCE_LOCK:
            _RAG_SYNC_TIMER = None
        try:
            res = sync_script_workbook_to_rag(wb_copy)
            if res.get("indexed") or res.get("deleted"):
                print(
                    f"[RAG pgvector Sync] {res.get('source_name')}: "
                    f"indexed={res.get('indexed')} skipped={res.get('skipped')} "
                    f"deleted={res.get('deleted')} pgvector={res.get('pgvector_enabled')}"
                )
        except Exception as e:
            print(f"[RAG pgvector Sync] Background warning: {type(e).__name__}")

    with _RAG_SYNC_DEBOUNCE_LOCK:
        if _RAG_SYNC_TIMER is not None:
            try:
                _RAG_SYNC_TIMER.cancel()
            except Exception:
                pass
        t = threading.Timer(delay_seconds, _run_sync)
        t.daemon = True
        _RAG_SYNC_TIMER = t
        t.start()


def search_rag_chunks(
    query_text: str,
    source_name: str = "Script.xlsx",
    top_k: int = 5,
    min_similarity: float = 0.58,
    embed_fn: Optional[Callable[[str, str], Optional[List[float]]]] = None,
) -> List[Dict[str, Any]]:
    """
    Runs semantic cosine similarity search against `glennbot_rag_chunks`.
    Uses native PostgreSQL pgvector HNSW `<=>` operator when available, and falls back
    seamlessly to exact JSON-vector cosine similarity on SQLite or non-pgvector DBs.
    """
    clean_q = re.sub(r"\s+", " ", str(query_text or "")).strip()
    if not clean_q or len(clean_q) < 2:
        return []

    pgvec_on = db_mod.ensure_rag_chunks_table()
    clean_source = str(source_name or "").strip()
    safe_top_k = max(1, min(int(top_k or 5), 25))
    embedder = embed_fn or (lambda txt, tt: embed_text_via_gemini(txt, task_type=tt))

    # Zero-quota guard: skip Gemini embedding API call completely if no chunks are indexed yet
    try:
        with db_mod.db_engine.connect() as conn:
            if clean_source:
                cnt_row = conn.execute(
                    text("SELECT COUNT(*) AS cnt FROM glennbot_rag_chunks WHERE LOWER(source_name) = LOWER(:src)"),
                    {"src": clean_source},
                ).mappings().first()
            else:
                cnt_row = conn.execute(text("SELECT COUNT(*) AS cnt FROM glennbot_rag_chunks")).mappings().first()
            if int((cnt_row or {}).get("cnt") or 0) <= 0:
                return []
    except Exception:
        return []

    q_vec = embedder(clean_q, "RETRIEVAL_QUERY")
    if not q_vec:
        return []
    norm_q = l2_normalize_vector(q_vec, target_dim=RAG_EMBEDDING_DIM)

    results: List[Dict[str, Any]] = []
    try:
        with db_mod.db_engine.connect() as conn:
            if pgvec_on:
                q_lit = format_pgvector_literal(norm_q)
                if clean_source:
                    sql = text("""
                        SELECT chunk_id, source_name, sheet_name, row_number,
                               keywords_text, answer_text,
                               (1 - (embedding <=> CAST(:qvec AS vector))) AS similarity
                        FROM glennbot_rag_chunks
                        WHERE LOWER(source_name) = LOWER(:src) AND embedding IS NOT NULL
                        ORDER BY embedding <=> CAST(:qvec AS vector) ASC
                        LIMIT :lim
                    """)
                    rows = conn.execute(sql, {"qvec": q_lit, "src": clean_source, "lim": safe_top_k}).mappings().all()
                else:
                    sql = text("""
                        SELECT chunk_id, source_name, sheet_name, row_number,
                               keywords_text, answer_text,
                               (1 - (embedding <=> CAST(:qvec AS vector))) AS similarity
                        FROM glennbot_rag_chunks
                        WHERE embedding IS NOT NULL
                        ORDER BY embedding <=> CAST(:qvec AS vector) ASC
                        LIMIT :lim
                    """)
                    rows = conn.execute(sql, {"qvec": q_lit, "lim": safe_top_k}).mappings().all()
                for r in rows:
                    sim = float(r.get("similarity") or 0.0)
                    if sim >= float(min_similarity):
                        results.append({
                            "chunk_id": str(r["chunk_id"]),
                            "sourceName": str(r["source_name"]),
                            "sheetName": str(r["sheet_name"]),
                            "rowNumber": int(r["row_number"]),
                            "keywordsRaw": str(r["keywords_text"]),
                            "answerGuide": str(r["answer_text"]),
                            "similarity": round(sim, 4),
                            "engine": "pgvector_hnsw",
                        })
                return results

            # JSON-vector cosine fallback (SQLite or PostgreSQL without pgvector extension)
            if clean_source:
                rows = conn.execute(
                    text("""
                        SELECT chunk_id, source_name, sheet_name, row_number,
                               keywords_text, answer_text, embedding_json
                        FROM glennbot_rag_chunks
                        WHERE LOWER(source_name) = LOWER(:src)
                    """),
                    {"src": clean_source},
                ).mappings().all()
            else:
                rows = conn.execute(
                    text("""
                        SELECT chunk_id, source_name, sheet_name, row_number,
                               keywords_text, answer_text, embedding_json
                        FROM glennbot_rag_chunks
                    """)
                ).mappings().all()

            scored: List[Dict[str, Any]] = []
            for r in rows:
                raw_ej = r.get("embedding_json")
                if not raw_ej:
                    continue
                try:
                    c_vec = json.loads(raw_ej)
                except Exception:
                    continue
                if not isinstance(c_vec, list) or not c_vec:
                    continue
                sim = cosine_similarity(norm_q, c_vec)
                if sim >= float(min_similarity):
                    scored.append({
                        "chunk_id": str(r["chunk_id"]),
                        "sourceName": str(r["source_name"]),
                        "sheetName": str(r["sheet_name"]),
                        "rowNumber": int(r["row_number"]),
                        "keywordsRaw": str(r["keywords_text"]),
                        "answerGuide": str(r["answer_text"]),
                        "similarity": round(sim, 4),
                        "engine": "json_cosine_fallback",
                    })
            scored.sort(key=lambda x: x["similarity"], reverse=True)
            return scored[:safe_top_k]
    except Exception:
        return []


def get_rag_vector_status() -> Dict[str, Any]:
    """Returns non-sensitive diagnostics for the pgvector RAG store."""
    pgvec_on = db_mod.ensure_rag_chunks_table()
    dialect_name = str(getattr(getattr(db_mod.db_engine, "dialect", None), "name", "") or "unknown")
    total_chunks = 0
    by_source: Dict[str, int] = {}
    try:
        with db_mod.db_engine.connect() as conn:
            rows = conn.execute(
                text("""
                    SELECT source_name, COUNT(*) AS cnt
                    FROM glennbot_rag_chunks
                    GROUP BY source_name
                    ORDER BY source_name ASC
                """)
            ).mappings().all()
            for r in rows:
                cnt = int(r.get("cnt") or 0)
                by_source[str(r.get("source_name") or "")] = cnt
                total_chunks += cnt
    except Exception:
        pass
    return {
        "status": "success",
        "database_dialect": dialect_name,
        "pgvector_enabled": pgvec_on,
        "search_engine": "pgvector_hnsw" if pgvec_on else "json_cosine_fallback",
        "embedding_dim": RAG_EMBEDDING_DIM,
        "embedding_model": (os.getenv("GEMINI_EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL).strip(),
        "gemini_key_configured": bool(_get_gemini_api_key()),
        "indexed_chunks": total_chunks,
        "sources": by_source,
        "kv_state_keys_count": len(db_mod.db_list_kv_state_keys()),
    }


def list_rag_chunks_as_script_rows(source_name: str = "Script.xlsx") -> Dict[str, Any]:
    """
    Reads indexed Script.xlsx knowledge-base rows directly from PostgreSQL (`glennbot_rag_chunks`)
    without touching Google Drive or Files Vault, formatted identically to `/api/v1/spreadsheets/read`
    (`rows` + `cells`) so both n8n and Automations Modal nodes work seamlessly.
    Falls back to PostgreSQL `glennbot_kv_state` (`spreadsheets_store_v1`) if chunks table is empty.
    """
    clean_source = str(source_name or "Script.xlsx").strip() or "Script.xlsx"
    rows_out: List[Dict[str, Any]] = []
    cells_out: Dict[str, str] = {"A1": "Keywords / Questions", "B1": "Reference Script / Core Answer"}
    try:
        db_mod.ensure_rag_chunks_table()
        with db_mod.db_engine.connect() as conn:
            db_rows = conn.execute(
                text("""
                    SELECT row_number, keywords_text, answer_text
                    FROM glennbot_rag_chunks
                    WHERE LOWER(source_name) = LOWER(:src)
                    ORDER BY row_number ASC
                """),
                {"src": clean_source},
            ).mappings().all()
        for r in db_rows:
            rn = int(r.get("row_number") or 0)
            kw = str(r.get("keywords_text") or "").strip()
            ans = str(r.get("answer_text") or "").strip()
            if rn > 0 and (kw or ans):
                rows_out.append({"row_number": rn, "values": {"A": kw, "B": ans}})
                cells_out[f"A{rn}"] = kw
                cells_out[f"B{rn}"] = ans
    except Exception:
        pass

    if not rows_out:
        try:
            store = db_mod.db_load_kv_state("spreadsheets_store_v1")
            wbs = (store.get("workbooks") or []) if isinstance(store, dict) else []
            for wb in wbs:
                if not isinstance(wb, dict):
                    continue
                title = str(wb.get("name") or wb.get("title") or "").strip().lower()
                if title == clean_source.lower() or (clean_source.lower().startswith("script.") and title.startswith("script.")):
                    entries = extract_script_rows_from_workbook(wb)
                    for ent in entries:
                        rn = int(ent.get("rowNumber") or 0)
                        kw = str(ent.get("keywordsRaw") or "").strip()
                        ans = str(ent.get("answerGuide") or "").strip()
                        if rn > 0 and (kw or ans):
                            rows_out.append({"row_number": rn, "values": {"A": kw, "B": ans}})
                            cells_out[f"A{rn}"] = kw
                            cells_out[f"B{rn}"] = ans
                    break
        except Exception:
            pass

    return {"rows": rows_out, "cells": cells_out}


def run_rag_search_payload(
    query_text: str,
    source_name: str = "Script.xlsx",
    top_k: int = 5,
    min_similarity: float = 0.55,
    include_rows: bool = True,
    embed_fn: Optional[Callable[[str, str], Optional[List[float]]]] = None,
) -> Dict[str, Any]:
    """
    Unified PostgreSQL pgvector RAG search payload used by `/api/v1/rag/search`
    and the Automations Modal in-process fast-path.
    """
    clean_q = re.sub(r"\s+", " ", str(query_text or "")).strip()
    clean_source = str(source_name or "Script.xlsx").strip() or "Script.xlsx"
    safe_top_k = max(1, min(int(top_k or 5), 25))
    safe_min_sim = max(0.0, min(float(min_similarity if min_similarity is not None else 0.55), 1.0))

    hits = (
        search_rag_chunks(
            query_text=clean_q,
            source_name=clean_source,
            top_k=safe_top_k,
            min_similarity=safe_min_sim,
            embed_fn=embed_fn,
        )
        if clean_q
        else []
    )
    st = get_rag_vector_status()
    payload: Dict[str, Any] = {
        "status": "success",
        "query": clean_q,
        "source_name": clean_source,
        "workbook_title": clean_source,
        "pgvector_enabled": st.get("pgvector_enabled"),
        "search_engine": st.get("search_engine"),
        "count": len(hits),
        "matches": hits,
    }
    if include_rows:
        row_bundle = list_rag_chunks_as_script_rows(clean_source)
        payload["rows"] = row_bundle["rows"]
        payload["cells"] = row_bundle["cells"]
    return payload

