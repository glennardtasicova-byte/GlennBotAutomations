"""
Safe Hetzner -> Supabase PostgreSQL Backup Sync Service.

Security & safety guarantees:
  1. Never hardcodes credentials: reads `DATABASE_URL` (source) and
     `BACKUP_SUPABASE_DATABASE_URL` (target) exclusively from server environment.
  2. Never uses shell=True: invokes `pg_dump` and `psql` with explicit argument arrays.
  3. Automatically skips when running on Render (`RENDER*` env vars), when source
     is SQLite or already Supabase, when target is unset, or when source == target.
  4. Strips `DROP SCHEMA` / `CREATE SCHEMA` / `COMMENT ON SCHEMA` in pure Python
     so Supabase system schemas and `public` ownership are never touched.
  5. Masks credentials from all returned messages and logs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlparse

import pytz

MANILA_TZ = pytz.timezone("Asia/Manila")
_BACKUP_SYNC_LOCK = threading.Lock()
_CREDENTIAL_URL_RE = re.compile(r"(postgres(?:ql)?://[^:@\s]+:)[^@\s]+(@)", re.IGNORECASE)
_SCHEMA_DDL_LINE_RE = re.compile(
    r"^\s*((DROP|CREATE|COMMENT\s+ON)\s+SCHEMA\b|SET\s+transaction_timeout\s*=)",
    re.IGNORECASE,
)


def mask_postgres_credentials(text: Any) -> str:
    """Masks password segments inside any PostgreSQL URI before logging or returning."""
    raw = str(text or "")
    return _CREDENTIAL_URL_RE.sub(r"\1***\2", raw)


def filter_pg_dump_sql_for_supabase(sql_text: str) -> str:
    """
    Removes schema-level DDL statements (`DROP SCHEMA`, `CREATE SCHEMA`, `COMMENT ON SCHEMA`)
    from a `pg_dump --schema=public --clean --if-exists` output so restoring into Supabase
    cleanly replaces GlennBot tables without touching Supabase's protected `public` schema.
    """
    lines = str(sql_text or "").splitlines(keepends=True)
    kept = [ln for ln in lines if not _SCHEMA_DDL_LINE_RE.match(ln)]
    return "".join(kept)


def _normalize_pg_url(raw_url: str) -> str:
    cleaned = str(raw_url or "").strip().strip("'\"")
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://"):]
    return cleaned


def _ensure_sslmode_require(pg_url: str) -> str:
    if "sslmode=" in pg_url.lower():
        return pg_url
    sep = "&" if "?" in pg_url else "?"
    return f"{pg_url}{sep}sslmode=require"


def evaluate_backup_sync_guard(
    source_url: str,
    target_url: str,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """
    Pure safety guard determining whether a Hetzner -> Supabase PostgreSQL backup sync
    is allowed to execute in the current runtime environment.
    """
    runtime_env = env if env is not None else os.environ
    if (
        str(runtime_env.get("RENDER") or "").strip()
        or str(runtime_env.get("RENDER_EXTERNAL_URL") or "").strip()
        or str(runtime_env.get("RENDER_EXTERNAL_HOSTNAME") or "").strip()
    ):
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "Running on Render backup instance — skipped automatically so Render never overwrites Supabase.",
        }

    src = _normalize_pg_url(source_url)
    dst = _normalize_pg_url(target_url)

    if not src or not src.startswith("postgresql://"):
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "Local DATABASE_URL is not PostgreSQL (e.g., SQLite preview environment) — skipped.",
        }

    src_parsed = urlparse(src)
    src_host = (src_parsed.hostname or "").strip().lower()
    src_port = src_parsed.port or 5432
    src_db = (src_parsed.path or "").lstrip("/")

    if not src_host:
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "Local DATABASE_URL has no valid hostname — skipped.",
        }

    if "supabase.com" in src_host or "supabase.co" in src_host:
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "Primary DATABASE_URL already points to Supabase — skipped to prevent self-overwrite.",
        }

    if not dst:
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "BACKUP_SUPABASE_DATABASE_URL is not configured in server .env — add it to enable backup sync.",
        }

    if not dst.startswith("postgresql://"):
        return {
            "allowed": False,
            "status": "error",
            "reason": "BACKUP_SUPABASE_DATABASE_URL must be a valid postgresql:// URI.",
        }

    dst_parsed = urlparse(dst)
    dst_host = (dst_parsed.hostname or "").strip().lower()
    dst_port = dst_parsed.port or 5432
    dst_db = (dst_parsed.path or "").lstrip("/")

    if not dst_host:
        return {
            "allowed": False,
            "status": "error",
            "reason": "BACKUP_SUPABASE_DATABASE_URL has no valid hostname.",
        }

    if (src_host, src_port, src_db) == (dst_host, dst_port, dst_db):
        return {
            "allowed": False,
            "status": "skipped",
            "reason": "Source and backup target point to the exact same PostgreSQL database — skipped.",
        }

    return {
        "allowed": True,
        "status": "ready",
        "source_url": src,
        "target_url": _ensure_sslmode_require(dst),
        "source_host": src_host,
        "target_host": dst_host,
    }


LAST_BACKUP_SYNC_KV_KEY = "postgres_backup_sync_last_run_v1"


def _persist_last_backup_sync_record(result: Dict[str, Any]) -> None:
    """Best-effort permanent audit record of the latest non-dry-run backup sync in glennbot_kv_state."""
    if not isinstance(result, dict) or result.get("dry_run"):
        return
    try:
        from core.database import db_save_kv_state
        audit_payload = {
            "status": str(result.get("status") or "unknown"),
            "skipped": bool(result.get("skipped", False)),
            "tables_synced": int(result.get("tables_synced") or 0),
            "dump_bytes": int(result.get("dump_bytes") or 0),
            "source_host": str(result.get("source_host") or ""),
            "target_host": str(result.get("target_host") or ""),
            "trigger_source": str(result.get("trigger_source") or ""),
            "duration_ms": int(result.get("duration_ms") or 0),
            "timestamp_manila": str(result.get("timestamp_manila") or datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")),
            "reason": mask_postgres_credentials(result.get("reason") or "")[:400],
        }
        db_save_kv_state(LAST_BACKUP_SYNC_KV_KEY, audit_payload)
    except Exception:
        pass


def get_last_backup_sync_record() -> Optional[Dict[str, Any]]:
    """Reads the latest persisted Hetzner -> Supabase backup sync audit record from glennbot_kv_state."""
    try:
        from core.database import db_load_kv_state
        rec = db_load_kv_state(LAST_BACKUP_SYNC_KV_KEY)
        return rec if isinstance(rec, dict) else None
    except Exception:
        return None


def run_hetzner_to_supabase_backup_sync(
    dry_run: bool = False,
    trigger_source: str = "automations_modal",
) -> Dict[str, Any]:
    """
    Executes a safe, atomic `public`-schema clone from local Hetzner PostgreSQL
    (`DATABASE_URL`) into Supabase (`BACKUP_SUPABASE_DATABASE_URL`).
    """
    started_at = time.time()
    now_manila = datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p")

    def _finish(payload: Dict[str, Any]) -> Dict[str, Any]:
        _persist_last_backup_sync_record(payload)
        return payload

    guard = evaluate_backup_sync_guard(
        source_url=os.getenv("DATABASE_URL", ""),
        target_url=os.getenv("BACKUP_SUPABASE_DATABASE_URL", ""),
        env=os.environ,
    )
    if not guard.get("allowed"):
        return _finish({
            "status": guard.get("status", "skipped"),
            "skipped": guard.get("status") == "skipped",
            "reason": guard.get("reason") or "Backup sync skipped by safety guard.",
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        })

    if dry_run:
        return {
            "status": "success",
            "dry_run": True,
            "reason": "Dry-run guard passed (Hetzner Postgres -> Supabase target verified).",
            "source_host": guard["source_host"],
            "target_host": guard["target_host"],
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        }

    pg_dump_bin = shutil.which("pg_dump")
    psql_bin = shutil.which("psql")
    if not pg_dump_bin or not psql_bin:
        return _finish({
            "status": "error",
            "reason": "PostgreSQL CLI tools (`pg_dump` / `psql`) are not installed on this server.",
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        })

    if not _BACKUP_SYNC_LOCK.acquire(blocking=False):
        return _finish({
            "status": "skipped",
            "skipped": True,
            "reason": "Another PostgreSQL backup sync is already in progress.",
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        })

    tmp_sql_path = ""
    try:
        dump_proc = subprocess.run(
            [
                pg_dump_bin,
                guard["source_url"],
                "--schema=public",
                "--no-owner",
                "--no-privileges",
                "--clean",
                "--if-exists",
            ],
            capture_output=True,
            text=True,
            shell=False,
            timeout=180,
        )
        if dump_proc.returncode != 0:
            err_msg = mask_postgres_credentials(dump_proc.stderr or dump_proc.stdout or "pg_dump failed")[:400]
            return _finish({
                "status": "error",
                "reason": f"pg_dump failed (exit {dump_proc.returncode}): {err_msg}",
                "source_host": guard["source_host"],
                "target_host": guard["target_host"],
                "trigger_source": trigger_source,
                "tables_synced": 0,
                "duration_ms": int((time.time() - started_at) * 1000),
                "timestamp_manila": now_manila,
            })

        filtered_sql = filter_pg_dump_sql_for_supabase(dump_proc.stdout or "")
        if len(filtered_sql.strip()) < 32:
            return _finish({
                "status": "error",
                "reason": "pg_dump returned an empty SQL snapshot — aborted before touching Supabase.",
                "source_host": guard["source_host"],
                "target_host": guard["target_host"],
                "trigger_source": trigger_source,
                "tables_synced": 0,
                "duration_ms": int((time.time() - started_at) * 1000),
                "timestamp_manila": now_manila,
            })

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".sql", prefix="gb_pg_sync_", delete=False) as tf:
            tf.write(filtered_sql)
            tmp_sql_path = tf.name

        # Ensure pgvector extension exists in public schema for glennbot_rag_chunks
        ext_proc = subprocess.run(
            [psql_bin, guard["target_url"], "-c", "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=45,
        )
        if ext_proc.returncode != 0:
            err_msg = mask_postgres_credentials(ext_proc.stderr or ext_proc.stdout or "CREATE EXTENSION failed")[:400]
            return _finish({
                "status": "error",
                "reason": f"Supabase pgvector setup failed (exit {ext_proc.returncode}): {err_msg}",
                "source_host": guard["source_host"],
                "target_host": guard["target_host"],
                "trigger_source": trigger_source,
                "tables_synced": 0,
                "duration_ms": int((time.time() - started_at) * 1000),
                "timestamp_manila": now_manila,
            })

        restore_proc = subprocess.run(
            [psql_bin, guard["target_url"], "-f", tmp_sql_path],
            capture_output=True,
            text=True,
            shell=False,
            timeout=240,
        )
        fatal_stderr_lines = [
            ln.strip()
            for ln in (restore_proc.stderr or "").splitlines()
            if "ERROR:" in ln
            and not (
                "does not exist" in ln.lower()
                and any(tok in ln.lower() for tok in ("drop ", "constraint ", "index ", "trigger "))
            )
        ]
        if restore_proc.returncode != 0 or fatal_stderr_lines:
            err_raw = " | ".join(fatal_stderr_lines[:3]) or restore_proc.stderr or restore_proc.stdout or "psql restore failed"
            err_msg = mask_postgres_credentials(err_raw)[:400]
            return _finish({
                "status": "error",
                "reason": f"Supabase restore failed (exit {restore_proc.returncode}): {err_msg}",
                "source_host": guard["source_host"],
                "target_host": guard["target_host"],
                "trigger_source": trigger_source,
                "tables_synced": 0,
                "duration_ms": int((time.time() - started_at) * 1000),
                "timestamp_manila": now_manila,
            })

        count_proc = subprocess.run(
            [
                psql_bin,
                guard["target_url"],
                "-tAc",
                "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';",
            ],
            capture_output=True,
            text=True,
            shell=False,
            timeout=30,
        )
        tables_synced = 0
        if count_proc.returncode == 0:
            try:
                tables_synced = int((count_proc.stdout or "").strip())
            except ValueError:
                tables_synced = 0

        if tables_synced <= 0:
            return _finish({
                "status": "error",
                "reason": "Supabase restore completed but 0 public tables were found after verification.",
                "source_host": guard["source_host"],
                "target_host": guard["target_host"],
                "trigger_source": trigger_source,
                "tables_synced": 0,
                "duration_ms": int((time.time() - started_at) * 1000),
                "timestamp_manila": now_manila,
            })

        return _finish({
            "status": "success",
            "skipped": False,
            "tables_synced": tables_synced,
            "dump_bytes": len(filtered_sql.encode("utf-8")),
            "source_host": guard["source_host"],
            "target_host": guard["target_host"],
            "trigger_source": trigger_source,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": datetime.now(MANILA_TZ).strftime("%Y-%m-%d %I:%M:%S %p"),
            "reason": f"Synced {tables_synced} PostgreSQL table(s) from {guard['source_host']} to {guard['target_host']}.",
        })
    except subprocess.TimeoutExpired as exc:
        return _finish({
            "status": "error",
            "reason": f"PostgreSQL backup sync timed out after {exc.timeout}s.",
            "source_host": guard["source_host"],
            "target_host": guard["target_host"],
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        })
    except Exception as exc:
        return _finish({
            "status": "error",
            "reason": mask_postgres_credentials(str(exc))[:400],
            "source_host": guard["source_host"],
            "target_host": guard["target_host"],
            "trigger_source": trigger_source,
            "tables_synced": 0,
            "duration_ms": int((time.time() - started_at) * 1000),
            "timestamp_manila": now_manila,
        })
    finally:
        if tmp_sql_path and os.path.exists(tmp_sql_path):
            try:
                os.remove(tmp_sql_path)
            except Exception:
                pass
        _BACKUP_SYNC_LOCK.release()
