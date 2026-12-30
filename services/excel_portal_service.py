import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text

from core.config import MANILA_TZ
from core.database import db_engine, db_load_kv_state, db_save_kv_state

EXCEL_PORTAL_CONFIG_KV_KEY = "excel_portal_config_v1"
DEFAULT_EXCEL_PORTAL_FILE_ID = "file_9e592f16f450"
DEFAULT_INACTIVITY_TIMEOUT_SECONDS = 600  # 10 minutes
MAX_CELL_REVISIONS_PER_CELL = 5

_EXCEL_PORTAL_DB_LOCK = threading.RLock()
_EXCEL_PORTAL_TABLES_READY = False


def _now_manila_str(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=MANILA_TZ) if ts is not None else datetime.now(MANILA_TZ)
    return dt.strftime("%b %d, %Y · %I:%M:%S %p GMT+8")


def _normalize_pc_name(raw: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9._\- ]+", "", str(raw or "").strip())
    return s[:64].strip().upper()


def _normalize_session_code(raw: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9\-]+", "", str(raw or "").strip().upper())
    return s[:24]


def _generate_session_code() -> str:
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    part = "".join(secrets.choice(alphabet) for _ in range(6))
    return f"GB-{part[:3]}-{part[3:]}"


def ensure_excel_portal_tables() -> None:
    global _EXCEL_PORTAL_TABLES_READY
    if _EXCEL_PORTAL_TABLES_READY:
        return
    with _EXCEL_PORTAL_DB_LOCK:
        if _EXCEL_PORTAL_TABLES_READY:
            return
        with db_engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS glennbot_excel_portal_sessions (
                    session_id VARCHAR(120) PRIMARY KEY,
                    session_code VARCHAR(32) NOT NULL,
                    user_id VARCHAR(160) NOT NULL,
                    display_name VARCHAR(200) NOT NULL,
                    email VARCHAR(200) DEFAULT '',
                    role VARCHAR(40) DEFAULT 'registered',
                    pc_name VARCHAR(120) DEFAULT '',
                    browser_id VARCHAR(120) DEFAULT '',
                    file_id VARCHAR(120) DEFAULT '',
                    active BOOLEAN DEFAULT TRUE,
                    logout_reason VARCHAR(80) DEFAULT '',
                    created_at_ts DOUBLE PRECISION NOT NULL,
                    last_activity_ts DOUBLE PRECISION NOT NULL,
                    updated_at_str VARCHAR(80) DEFAULT ''
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS glennbot_spreadsheet_cell_revisions (
                    revision_id VARCHAR(120) PRIMARY KEY,
                    file_id VARCHAR(120) DEFAULT '',
                    workbook_id VARCHAR(120) DEFAULT '',
                    workbook_title VARCHAR(255) DEFAULT '',
                    sheet_name VARCHAR(160) NOT NULL,
                    cell_coord VARCHAR(32) NOT NULL,
                    old_value TEXT DEFAULT '',
                    new_value TEXT DEFAULT '',
                    edited_by_user_id VARCHAR(160) DEFAULT '',
                    edited_by_name VARCHAR(200) DEFAULT '',
                    edited_by_email VARCHAR(200) DEFAULT '',
                    pc_name VARCHAR(120) DEFAULT '',
                    edit_source VARCHAR(60) DEFAULT 'excel_desktop',
                    created_at_ts DOUBLE PRECISION NOT NULL,
                    created_at_str VARCHAR(80) DEFAULT ''
                )
            """))
            try:
                conn.execute(text("""
                    CREATE INDEX IF NOT EXISTS idx_gb_cell_rev_lookup
                    ON glennbot_spreadsheet_cell_revisions (file_id, sheet_name, cell_coord, created_at_ts DESC)
                """))
                conn.execute(text("""
                    CREATE INDEX IF NOT EXISTS idx_gb_excel_sess_active
                    ON glennbot_excel_portal_sessions (active, last_activity_ts DESC)
                """))
            except Exception:
                pass
        _EXCEL_PORTAL_TABLES_READY = True


def _normalize_synced_file_ids(raw_list: Any, default_fid: str = "") -> List[str]:
    out: List[str] = []
    seen = set()
    items = raw_list if isinstance(raw_list, list) else []
    for item in items:
        fid = str(item or "").strip()[:120]
        if fid and fid not in seen:
            seen.add(fid)
            out.append(fid)
    clean_def = str(default_fid or "").strip()[:120]
    if clean_def and clean_def not in seen:
        out.insert(0, clean_def)
    if not out:
        out.append(DEFAULT_EXCEL_PORTAL_FILE_ID)
    return out


def get_excel_portal_config() -> Dict[str, Any]:
    saved = db_load_kv_state(EXCEL_PORTAL_CONFIG_KV_KEY)
    saved_dict = saved if isinstance(saved, dict) else {}
    env_pwd = str(os.getenv("EXCEL_PORTAL_SHEET_PASSWORD") or "").strip()
    db_pwd = str(saved_dict.get("sheet_password") or "").strip()
    effective_pwd = env_pwd or db_pwd
    target_file_id = str(saved_dict.get("target_file_id") or DEFAULT_EXCEL_PORTAL_FILE_ID).strip() or DEFAULT_EXCEL_PORTAL_FILE_ID
    synced_file_ids = _normalize_synced_file_ids(saved_dict.get("synced_file_ids"), default_fid=target_file_id)
    if target_file_id not in synced_file_ids:
        target_file_id = synced_file_ids[0]
    try:
        timeout_sec = int(saved_dict.get("inactivity_timeout_seconds") or DEFAULT_INACTIVITY_TIMEOUT_SECONDS)
    except Exception:
        timeout_sec = DEFAULT_INACTIVITY_TIMEOUT_SECONDS
    timeout_sec = max(60, min(timeout_sec, 7200))
    return {
        "target_file_id": target_file_id,
        "synced_file_ids": synced_file_ids,
        "inactivity_timeout_seconds": timeout_sec,
        "sheet_password_configured": bool(effective_pwd),
        "sheet_password_source": "env" if env_pwd else ("admin_saved" if db_pwd else "unset"),
        "updated_at": str(saved_dict.get("updated_at") or ""),
        "_effective_sheet_password": effective_pwd,
    }


def get_allowed_portal_file_ids() -> List[str]:
    cfg = get_excel_portal_config()
    return list(cfg.get("synced_file_ids") or [cfg.get("target_file_id") or DEFAULT_EXCEL_PORTAL_FILE_ID])


def get_configured_sheet_password() -> str:
    return str(get_excel_portal_config().get("_effective_sheet_password") or "")


def save_excel_portal_config(
    *,
    target_file_id: Optional[str] = None,
    synced_file_ids: Optional[List[str]] = None,
    sheet_password: Optional[str] = None,
    clear_sheet_password: bool = False,
    inactivity_timeout_seconds: Optional[int] = None,
    updated_by: str = "",
) -> Dict[str, Any]:
    existing = db_load_kv_state(EXCEL_PORTAL_CONFIG_KV_KEY)
    cfg = dict(existing) if isinstance(existing, dict) else {}
    if target_file_id is not None and str(target_file_id).strip():
        cfg["target_file_id"] = str(target_file_id).strip()[:120]
    elif not cfg.get("target_file_id"):
        cfg["target_file_id"] = DEFAULT_EXCEL_PORTAL_FILE_ID

    if synced_file_ids is not None:
        norm_list = _normalize_synced_file_ids(synced_file_ids, default_fid=cfg["target_file_id"])
        # If target_file_id was explicitly removed from synced_file_ids (and caller didn't pass a new target_file_id), pick first item
        raw_clean = [str(x or "").strip()[:120] for x in synced_file_ids if str(x or "").strip()]
        if raw_clean and cfg["target_file_id"] not in raw_clean:
            cfg["target_file_id"] = raw_clean[0]
            norm_list = _normalize_synced_file_ids(raw_clean, default_fid=cfg["target_file_id"])
        cfg["synced_file_ids"] = norm_list
    else:
        cfg["synced_file_ids"] = _normalize_synced_file_ids(cfg.get("synced_file_ids"), default_fid=cfg["target_file_id"])

    if clear_sheet_password:
        cfg["sheet_password"] = ""
    elif sheet_password is not None and str(sheet_password).strip():
        cfg["sheet_password"] = str(sheet_password).strip()
    if inactivity_timeout_seconds is not None:
        try:
            t_val = int(inactivity_timeout_seconds)
            cfg["inactivity_timeout_seconds"] = max(60, min(t_val, 7200))
        except Exception:
            pass
    elif not cfg.get("inactivity_timeout_seconds"):
        cfg["inactivity_timeout_seconds"] = DEFAULT_INACTIVITY_TIMEOUT_SECONDS
    cfg["updated_at"] = _now_manila_str()
    if updated_by:
        cfg["updated_by"] = str(updated_by)[:160]
    db_save_kv_state(EXCEL_PORTAL_CONFIG_KV_KEY, cfg)
    public_cfg = get_excel_portal_config()
    public_cfg.pop("_effective_sheet_password", None)
    return public_cfg


def expire_stale_portal_sessions(now_ts: Optional[float] = None) -> int:
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    timeout_sec = int(get_excel_portal_config().get("inactivity_timeout_seconds") or DEFAULT_INACTIVITY_TIMEOUT_SECONDS)
    cutoff_ts = now_val - float(timeout_sec)
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            res = conn.execute(
                text("""
                    UPDATE glennbot_excel_portal_sessions
                    SET active = FALSE,
                        logout_reason = CASE WHEN COALESCE(logout_reason, '') = '' THEN 'inactivity_timeout' ELSE logout_reason END,
                        updated_at_str = :updated_str
                    WHERE active = TRUE AND last_activity_ts <= :cutoff_ts
                """),
                {"cutoff_ts": cutoff_ts, "updated_str": _now_manila_str(now_val)},
            )
            return int(res.rowcount or 0)


def _format_session_row(row: Dict[str, Any], now_ts: float, timeout_sec: int) -> Dict[str, Any]:
    last_ts = float(row.get("last_activity_ts") or 0.0)
    is_active = bool(row.get("active"))
    elapsed = max(0.0, now_ts - last_ts)
    remaining = max(0, int(round(float(timeout_sec) - elapsed))) if is_active else 0
    if is_active and remaining <= 0:
        is_active = False
    return {
        "session_id": str(row.get("session_id") or ""),
        "session_code": str(row.get("session_code") or ""),
        "user_id": str(row.get("user_id") or ""),
        "display_name": str(row.get("display_name") or row.get("user_id") or ""),
        "email": str(row.get("email") or ""),
        "role": str(row.get("role") or "registered"),
        "pc_name": str(row.get("pc_name") or ""),
        "file_id": str(row.get("file_id") or DEFAULT_EXCEL_PORTAL_FILE_ID),
        "active": is_active,
        "logout_reason": str(row.get("logout_reason") or ("" if is_active else "inactivity_timeout")),
        "remaining_seconds": remaining,
        "timeout_seconds": timeout_sec,
        "last_activity_ts": last_ts,
        "updated_at": str(row.get("updated_at_str") or ""),
    }


def start_or_resume_portal_session(
    user_obj: Dict[str, Any],
    *,
    existing_session_id: str = "",
    pc_name: str = "",
    browser_id: str = "",
    file_id: str = "",
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    expire_stale_portal_sessions(now_ts=now_val)
    cfg = get_excel_portal_config()
    timeout_sec = int(cfg["inactivity_timeout_seconds"])
    clean_uid = str(user_obj.get("user_id") or user_obj.get("email") or "user").strip()[:160]
    clean_name = str(user_obj.get("display_name") or clean_uid).strip()[:200]
    clean_email = str(user_obj.get("email") or "").strip()[:200]
    clean_role = str(user_obj.get("role") or "registered").strip()[:40]
    norm_pc = _normalize_pc_name(pc_name)
    clean_browser = str(browser_id or "").strip()[:120]
    target_fid = str(file_id or cfg["target_file_id"] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()[:120]
    now_str = _now_manila_str(now_val)

    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            found_row = None
            if existing_session_id:
                row = conn.execute(
                    text("""
                        SELECT * FROM glennbot_excel_portal_sessions
                        WHERE session_id = :sid AND user_id = :uid AND active = TRUE
                        LIMIT 1
                    """),
                    {"sid": str(existing_session_id).strip()[:120], "uid": clean_uid},
                ).mappings().first()
                if row:
                    found_row = dict(row)

            if not found_row and clean_browser:
                row = conn.execute(
                    text("""
                        SELECT * FROM glennbot_excel_portal_sessions
                        WHERE browser_id = :bid AND user_id = :uid AND active = TRUE
                        ORDER BY last_activity_ts DESC
                        LIMIT 1
                    """),
                    {"bid": clean_browser, "uid": clean_uid},
                ).mappings().first()
                if row:
                    found_row = dict(row)

            if found_row:
                next_pc = norm_pc if norm_pc else str(found_row.get("pc_name") or "")
                conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET display_name = :dname,
                            email = :email,
                            role = :role,
                            pc_name = :pc_name,
                            file_id = :file_id,
                            last_activity_ts = :last_ts,
                            updated_at_str = :updated_str
                        WHERE session_id = :sid
                    """),
                    {
                        "dname": clean_name,
                        "email": clean_email,
                        "role": clean_role,
                        "pc_name": next_pc,
                        "file_id": target_fid,
                        "last_ts": now_val,
                        "updated_str": now_str,
                        "sid": found_row["session_id"],
                    },
                )
                found_row.update({
                    "display_name": clean_name,
                    "email": clean_email,
                    "role": clean_role,
                    "pc_name": next_pc,
                    "file_id": target_fid,
                    "last_activity_ts": now_val,
                    "updated_at_str": now_str,
                })
                return _format_session_row(found_row, now_val, timeout_sec)

            new_sid = f"xlp_{uuid.uuid4().hex[:16]}"
            new_code = _generate_session_code()
            conn.execute(
                text("""
                    INSERT INTO glennbot_excel_portal_sessions (
                        session_id, session_code, user_id, display_name, email, role,
                        pc_name, browser_id, file_id, active, logout_reason,
                        created_at_ts, last_activity_ts, updated_at_str
                    ) VALUES (
                        :sid, :scode, :uid, :dname, :email, :role,
                        :pc_name, :bid, :fid, TRUE, '',
                        :created_ts, :last_ts, :updated_str
                    )
                """),
                {
                    "sid": new_sid,
                    "scode": new_code,
                    "uid": clean_uid,
                    "dname": clean_name,
                    "email": clean_email,
                    "role": clean_role,
                    "pc_name": norm_pc,
                    "bid": clean_browser,
                    "fid": target_fid,
                    "created_ts": now_val,
                    "last_ts": now_val,
                    "updated_str": now_str,
                },
            )
            return _format_session_row(
                {
                    "session_id": new_sid,
                    "session_code": new_code,
                    "user_id": clean_uid,
                    "display_name": clean_name,
                    "email": clean_email,
                    "role": clean_role,
                    "pc_name": norm_pc,
                    "file_id": target_fid,
                    "active": True,
                    "logout_reason": "",
                    "last_activity_ts": now_val,
                    "updated_at_str": now_str,
                },
                now_val,
                timeout_sec,
            )


def get_portal_session_by_id(
    session_id: str,
    *,
    user_id: str = "",
    touch: bool = False,
    now_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    ensure_excel_portal_tables()
    clean_sid = str(session_id or "").strip()[:120]
    if not clean_sid:
        return None
    now_val = float(now_ts if now_ts is not None else time.time())
    expire_stale_portal_sessions(now_ts=now_val)
    timeout_sec = int(get_excel_portal_config()["inactivity_timeout_seconds"])
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            if user_id:
                row = conn.execute(
                    text("SELECT * FROM glennbot_excel_portal_sessions WHERE session_id = :sid AND user_id = :uid LIMIT 1"),
                    {"sid": clean_sid, "uid": str(user_id).strip()[:160]},
                ).mappings().first()
            else:
                row = conn.execute(
                    text("SELECT * FROM glennbot_excel_portal_sessions WHERE session_id = :sid LIMIT 1"),
                    {"sid": clean_sid},
                ).mappings().first()
            if not row:
                return None
            rec = dict(row)
            if touch and bool(rec.get("active")):
                now_str = _now_manila_str(now_val)
                conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET last_activity_ts = :last_ts, updated_at_str = :updated_str
                        WHERE session_id = :sid AND active = TRUE
                    """),
                    {"last_ts": now_val, "updated_str": now_str, "sid": clean_sid},
                )
                rec["last_activity_ts"] = now_val
                rec["updated_at_str"] = now_str
            return _format_session_row(rec, now_val, timeout_sec)


def bind_portal_session_pc(
    session_id: str,
    user_id: str,
    pc_name: str,
    now_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    expire_stale_portal_sessions(now_ts=now_val)
    clean_sid = str(session_id or "").strip()[:120]
    clean_uid = str(user_id or "").strip()[:160]
    norm_pc = _normalize_pc_name(pc_name)
    timeout_sec = int(get_excel_portal_config()["inactivity_timeout_seconds"])
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            row = conn.execute(
                text("""
                    SELECT * FROM glennbot_excel_portal_sessions
                    WHERE session_id = :sid AND user_id = :uid AND active = TRUE
                    LIMIT 1
                """),
                {"sid": clean_sid, "uid": clean_uid},
            ).mappings().first()
            if not row:
                return None
            now_str = _now_manila_str(now_val)
            conn.execute(
                text("""
                    UPDATE glennbot_excel_portal_sessions
                    SET pc_name = :pc_name, last_activity_ts = :last_ts, updated_at_str = :updated_str
                    WHERE session_id = :sid
                """),
                {"pc_name": norm_pc, "last_ts": now_val, "updated_str": now_str, "sid": clean_sid},
            )
            rec = dict(row)
            rec["pc_name"] = norm_pc
            rec["last_activity_ts"] = now_val
            rec["updated_at_str"] = now_str
            return _format_session_row(rec, now_val, timeout_sec)


def logout_portal_session(
    *,
    session_id: str = "",
    session_code: str = "",
    pc_name: str = "",
    user_id: str = "",
    reason: str = "manual_logout",
    now_ts: Optional[float] = None,
) -> int:
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    clean_reason = re.sub(r"[^a-zA-Z0-9_\-]+", "", str(reason or "manual_logout"))[:60] or "manual_logout"
    now_str = _now_manila_str(now_val)
    clean_sid = str(session_id or "").strip()[:120]
    clean_code = _normalize_session_code(session_code)
    norm_pc = _normalize_pc_name(pc_name)
    clean_uid = str(user_id or "").strip()[:160]

    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            if clean_sid:
                res = conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET active = FALSE, logout_reason = :reason, updated_at_str = :updated_str
                        WHERE session_id = :sid AND active = TRUE
                    """),
                    {"reason": clean_reason, "updated_str": now_str, "sid": clean_sid},
                )
                return int(res.rowcount or 0)
            if clean_code:
                res = conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET active = FALSE, logout_reason = :reason, updated_at_str = :updated_str
                        WHERE session_code = :scode AND active = TRUE
                    """),
                    {"reason": clean_reason, "updated_str": now_str, "scode": clean_code},
                )
                return int(res.rowcount or 0)
            if norm_pc:
                res = conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET active = FALSE, logout_reason = :reason, updated_at_str = :updated_str
                        WHERE UPPER(pc_name) = :pc_name AND active = TRUE
                    """),
                    {"reason": clean_reason, "updated_str": now_str, "pc_name": norm_pc},
                )
                return int(res.rowcount or 0)
            if clean_uid:
                res = conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET active = FALSE, logout_reason = :reason, updated_at_str = :updated_str
                        WHERE user_id = :uid AND active = TRUE
                    """),
                    {"reason": clean_reason, "updated_str": now_str, "uid": clean_uid},
                )
                return int(res.rowcount or 0)
            return 0


def check_desktop_excel_unlock(
    *,
    pc_name: str = "",
    session_code: str = "",
    touch_activity: bool = False,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Called by Desktop Excel (.xlsm) VBA macro to verify whether this PC / Session Code
    currently has an active, non-expired GlennBot Excel Portal login.
    Returns `sheet_password` ONLY when unlocked is True.
    """
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    expire_stale_portal_sessions(now_ts=now_val)
    cfg = get_excel_portal_config()
    timeout_sec = int(cfg["inactivity_timeout_seconds"])
    clean_code = _normalize_session_code(session_code)
    norm_pc = _normalize_pc_name(pc_name)

    if not clean_code and not norm_pc:
        return {
            "status": "locked",
            "unlocked": False,
            "reason": "missing_pc_or_code",
            "message": "Provide pc_name or session_code to check Excel unlock status.",
            "sheet_password": "",
        }

    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            matched = None
            if clean_code:
                row = conn.execute(
                    text("""
                        SELECT * FROM glennbot_excel_portal_sessions
                        WHERE session_code = :scode AND active = TRUE
                        ORDER BY last_activity_ts DESC
                        LIMIT 1
                    """),
                    {"scode": clean_code},
                ).mappings().first()
                if row:
                    matched = dict(row)
                    # Auto-bind pc_name on first desktop handshake if user logged in with code
                    if norm_pc and not str(matched.get("pc_name") or "").strip():
                        conn.execute(
                            text("UPDATE glennbot_excel_portal_sessions SET pc_name = :pc_name WHERE session_id = :sid"),
                            {"pc_name": norm_pc, "sid": matched["session_id"]},
                        )
                        matched["pc_name"] = norm_pc

            if not matched and norm_pc:
                row = conn.execute(
                    text("""
                        SELECT * FROM glennbot_excel_portal_sessions
                        WHERE UPPER(pc_name) = :pc_name AND active = TRUE
                        ORDER BY last_activity_ts DESC
                        LIMIT 1
                    """),
                    {"pc_name": norm_pc},
                ).mappings().first()
                if row:
                    matched = dict(row)

            if not matched:
                return {
                    "status": "locked",
                    "unlocked": False,
                    "reason": "not_logged_in",
                    "message": "No active Excel Portal login found for this PC. Sign in via the shareable Excel Portal link to unlock.",
                    "sheet_password": "",
                }

            if touch_activity:
                now_str = _now_manila_str(now_val)
                conn.execute(
                    text("""
                        UPDATE glennbot_excel_portal_sessions
                        SET last_activity_ts = :last_ts, updated_at_str = :updated_str
                        WHERE session_id = :sid
                    """),
                    {"last_ts": now_val, "updated_str": now_str, "sid": matched["session_id"]},
                )
                matched["last_activity_ts"] = now_val
                matched["updated_at_str"] = now_str

            sess_info = _format_session_row(matched, now_val, timeout_sec)
            if not sess_info["active"]:
                return {
                    "status": "locked",
                    "unlocked": False,
                    "reason": "inactivity_timeout",
                    "message": "Session expired due to 10 minutes of inactivity. Sign in again to unlock.",
                    "sheet_password": "",
                }

            unlock_pwd = str(cfg.get("_effective_sheet_password") or "")
            return {
                "status": "unlocked",
                "unlocked": True,
                "session_id": sess_info["session_id"],
                "session_code": sess_info["session_code"],
                "user_id": sess_info["user_id"],
                "display_name": sess_info["display_name"],
                "email": sess_info["email"],
                "role": sess_info["role"],
                "pc_name": sess_info["pc_name"],
                "file_id": sess_info["file_id"],
                "remaining_seconds": sess_info["remaining_seconds"],
                "sheet_password_configured": bool(unlock_pwd),
                "sheet_password": unlock_pwd,
            }


def resolve_active_editor_for_sync(
    *,
    session_code: str = "",
    pc_name: str = "",
    explicit_user_id: str = "",
    explicit_name: str = "",
    explicit_email: str = "",
    edit_source: str = "excel_desktop",
) -> Dict[str, str]:
    """Resolves the logged-in editor identity for cell revision logging (and refreshes activity on real edits)."""
    if session_code or pc_name:
        res = check_desktop_excel_unlock(
            pc_name=pc_name,
            session_code=session_code,
            touch_activity=True,
        )
        if res.get("unlocked"):
            return {
                "user_id": str(res.get("user_id") or ""),
                "display_name": str(res.get("display_name") or res.get("user_id") or ""),
                "email": str(res.get("email") or ""),
                "pc_name": str(res.get("pc_name") or _normalize_pc_name(pc_name)),
                "edit_source": str(edit_source or "excel_desktop"),
            }
    uid = str(explicit_user_id or "").strip()
    dname = str(explicit_name or uid or "GlennBot User").strip()
    return {
        "user_id": uid[:160],
        "display_name": dname[:200],
        "email": str(explicit_email or "").strip()[:200],
        "pc_name": _normalize_pc_name(pc_name),
        "edit_source": str(edit_source or "api")[:60],
    }


def list_active_portal_sessions(now_ts: Optional[float] = None) -> List[Dict[str, Any]]:
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    expire_stale_portal_sessions(now_ts=now_val)
    timeout_sec = int(get_excel_portal_config()["inactivity_timeout_seconds"])
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.connect() as conn:
            rows = conn.execute(
                text("""
                    SELECT * FROM glennbot_excel_portal_sessions
                    WHERE active = TRUE
                    ORDER BY last_activity_ts DESC
                    LIMIT 100
                """)
            ).mappings().all()
            return [_format_session_row(dict(r), now_val, timeout_sec) for r in rows]


def record_cell_revisions(
    *,
    file_id: str,
    workbook_id: str,
    workbook_title: str,
    sheet_name: str,
    changes: List[Tuple[str, str, str]],
    editor: Dict[str, str],
    now_ts: Optional[float] = None,
) -> int:
    """
    Persists cell-level revision history rows for every (coord, old_val, new_val) where old_val != new_val.
    """
    if not changes:
        return 0
    ensure_excel_portal_tables()
    now_val = float(now_ts if now_ts is not None else time.time())
    now_str = _now_manila_str(now_val)
    rows_to_insert = []
    for coord, old_val, new_val in changes:
        c_norm = str(coord or "").strip().upper()
        old_s = str(old_val if old_val is not None else "")
        new_s = str(new_val if new_val is not None else "")
        if not c_norm or old_s == new_s:
            continue
        rows_to_insert.append({
            "rev_id": f"rev_{int(now_val * 1000)}_{uuid.uuid4().hex[:8]}",
            "file_id": str(file_id or "").strip()[:120],
            "workbook_id": str(workbook_id or "").strip()[:120],
            "workbook_title": str(workbook_title or "").strip()[:255],
            "sheet_name": str(sheet_name or "Sheet1").strip()[:160],
            "cell_coord": c_norm[:32],
            "old_value": old_s,
            "new_value": new_s,
            "edited_by_user_id": str(editor.get("user_id") or "").strip()[:160],
            "edited_by_name": str(editor.get("display_name") or editor.get("user_id") or "Unknown User").strip()[:200],
            "edited_by_email": str(editor.get("email") or "").strip()[:200],
            "pc_name": _normalize_pc_name(editor.get("pc_name") or ""),
            "edit_source": str(editor.get("edit_source") or "excel_desktop").strip()[:60],
            "created_at_ts": now_val,
            "created_at_str": now_str,
        })
    if not rows_to_insert:
        return 0
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO glennbot_spreadsheet_cell_revisions (
                        revision_id, file_id, workbook_id, workbook_title, sheet_name, cell_coord,
                        old_value, new_value, edited_by_user_id, edited_by_name, edited_by_email,
                        pc_name, edit_source, created_at_ts, created_at_str
                    ) VALUES (
                        :rev_id, :file_id, :workbook_id, :workbook_title, :sheet_name, :cell_coord,
                        :old_value, :new_value, :edited_by_user_id, :edited_by_name, :edited_by_email,
                        :pc_name, :edit_source, :created_at_ts, :created_at_str
                    )
                """),
                rows_to_insert,
            )
            # Enforce maximum 5 revisions per (file_id, sheet_name, cell_coord) by pruning older rows
            touched_cells = sorted({(r["file_id"], r["sheet_name"], r["cell_coord"]) for r in rows_to_insert})
            for t_fid, t_sheet, t_coord in touched_cells:
                existing_ids = conn.execute(
                    text("""
                        SELECT revision_id
                        FROM glennbot_spreadsheet_cell_revisions
                        WHERE file_id = :fid
                          AND LOWER(sheet_name) = LOWER(:sname)
                          AND UPPER(cell_coord) = :coord
                        ORDER BY created_at_ts DESC, revision_id DESC
                    """),
                    {"fid": t_fid, "sname": t_sheet, "coord": t_coord},
                ).scalars().all()
                stale_ids = list(existing_ids[MAX_CELL_REVISIONS_PER_CELL:])
                if stale_ids:
                    conn.execute(
                        text("DELETE FROM glennbot_spreadsheet_cell_revisions WHERE revision_id = :rid"),
                        [{"rid": rid} for rid in stale_ids],
                    )
    return len(rows_to_insert)


def clear_cell_revisions(*, file_id: str = "", workbook_id: str = "") -> int:
    """Deletes stored cell revision history from PostgreSQL (for a specific file_id or all files if blank)."""
    ensure_excel_portal_tables()
    clean_fid = str(file_id or "").strip()[:120]
    clean_wid = str(workbook_id or "").strip()[:120]
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.begin() as conn:
            if clean_fid and clean_wid:
                res = conn.execute(
                    text("DELETE FROM glennbot_spreadsheet_cell_revisions WHERE file_id = :fid OR workbook_id = :wid"),
                    {"fid": clean_fid, "wid": clean_wid},
                )
            elif clean_fid:
                res = conn.execute(
                    text("DELETE FROM glennbot_spreadsheet_cell_revisions WHERE file_id = :fid OR workbook_id = :fid OR workbook_id = :wb_fid"),
                    {"fid": clean_fid, "wb_fid": f"wb_{clean_fid}"},
                )
            elif clean_wid:
                res = conn.execute(
                    text("DELETE FROM glennbot_spreadsheet_cell_revisions WHERE workbook_id = :wid OR file_id = :wid"),
                    {"wid": clean_wid},
                )
            else:
                res = conn.execute(text("DELETE FROM glennbot_spreadsheet_cell_revisions"))
            return int(res.rowcount or 0)


def get_total_revision_count(*, file_id: str = "") -> int:
    ensure_excel_portal_tables()
    clean_fid = str(file_id or "").strip()[:120]
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.connect() as conn:
            if clean_fid:
                val = conn.execute(
                    text("SELECT COUNT(*) FROM glennbot_spreadsheet_cell_revisions WHERE file_id = :fid OR workbook_id = :fid OR workbook_id = :wb_fid"),
                    {"fid": clean_fid, "wb_fid": f"wb_{clean_fid}"},
                ).scalar()
            else:
                val = conn.execute(text("SELECT COUNT(*) FROM glennbot_spreadsheet_cell_revisions")).scalar()
            return int(val or 0)


def get_cell_revisions(
    *,
    file_id: str = "",
    workbook_id: str = "",
    sheet_name: str = "",
    cell_coord: str = "",
    limit: int = MAX_CELL_REVISIONS_PER_CELL,
) -> List[Dict[str, Any]]:
    ensure_excel_portal_tables()
    clean_fid = str(file_id or "").strip()[:120]
    clean_wid = str(workbook_id or "").strip()[:120]
    clean_sheet = str(sheet_name or "").strip()[:160]
    clean_coord = str(cell_coord or "").strip().upper()[:32]
    safe_limit = max(1, min(int(limit or MAX_CELL_REVISIONS_PER_CELL), 200))
    if clean_coord:
        safe_limit = min(safe_limit, MAX_CELL_REVISIONS_PER_CELL)

    where_clauses: List[str] = []
    params: Dict[str, Any] = {"lim": safe_limit}
    if clean_fid and clean_wid:
        where_clauses.append("(file_id = :fid OR workbook_id = :wid)")
        params["fid"] = clean_fid
        params["wid"] = clean_wid
    elif clean_fid:
        where_clauses.append("(file_id = :fid OR workbook_id = :fid)")
        params["fid"] = clean_fid
    elif clean_wid:
        where_clauses.append("(workbook_id = :wid OR file_id = :wid)")
        params["wid"] = clean_wid
    if clean_sheet:
        where_clauses.append("LOWER(sheet_name) = LOWER(:sname)")
        params["sname"] = clean_sheet
    if clean_coord:
        where_clauses.append("UPPER(cell_coord) = :coord")
        params["coord"] = clean_coord

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT revision_id, file_id, workbook_id, workbook_title, sheet_name, cell_coord,
               old_value, new_value, edited_by_user_id, edited_by_name, edited_by_email,
               pc_name, edit_source, created_at_ts, created_at_str
        FROM glennbot_spreadsheet_cell_revisions
        {where_sql}
        ORDER BY created_at_ts DESC
        LIMIT :lim
    """
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
            return [dict(r) for r in rows]


def get_sheet_revision_counts(
    *,
    file_id: str = "",
    workbook_id: str = "",
    sheet_name: str = "",
) -> Dict[str, int]:
    ensure_excel_portal_tables()
    clean_fid = str(file_id or "").strip()[:120]
    clean_wid = str(workbook_id or "").strip()[:120]
    clean_sheet = str(sheet_name or "").strip()[:160]

    where_clauses: List[str] = []
    params: Dict[str, Any] = {}
    if clean_fid and clean_wid:
        where_clauses.append("(file_id = :fid OR workbook_id = :wid)")
        params["fid"] = clean_fid
        params["wid"] = clean_wid
    elif clean_fid:
        where_clauses.append("(file_id = :fid OR workbook_id = :fid)")
        params["fid"] = clean_fid
    elif clean_wid:
        where_clauses.append("(workbook_id = :wid OR file_id = :wid)")
        params["wid"] = clean_wid
    if clean_sheet:
        where_clauses.append("LOWER(sheet_name) = LOWER(:sname)")
        params["sname"] = clean_sheet

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT UPPER(cell_coord) AS coord, COUNT(*) AS cnt
        FROM glennbot_spreadsheet_cell_revisions
        {where_sql}
        GROUP BY UPPER(cell_coord)
    """
    with _EXCEL_PORTAL_DB_LOCK:
        with db_engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
            return {str(r["coord"]): int(r["cnt"]) for r in rows if r.get("coord")}


def build_excel_vba_macro_source(base_url: str, file_id: str = DEFAULT_EXCEL_PORTAL_FILE_ID) -> str:
    clean_base = str(base_url or "https://app.glennardtasico.com").rstrip("/")
    clean_fid = str(file_id or DEFAULT_EXCEL_PORTAL_FILE_ID).strip() or DEFAULT_EXCEL_PORTAL_FILE_ID
    lines = [
        "' ==============================================================================",
        "' GlennBot ALL-IN-ONE VBA Module (`modGlennBotSync`)",
        "' True 2-Way Live Sync (including Cell Deletions!) + Excel Portal Auto-Unlock / Auto-Lock / Auto-Logout",
        "'",
        "' WHERE TO PASTE (2 STEPS ONLY):",
        "' 1. Open `modGlennBotSync` (Standard Module), press Ctrl+A, and paste ALL of this code.",
        "' 2. Paste your GlennBot Internal API Key into GBP_API_KEY below (never hardcode your sheet password!).",
        "' 3. Paste the `ThisWorkbook` event code (via 'Copy ThisWorkbook Code' button in Triggers Modal) into `ThisWorkbook` -> Debug -> Compile VBAProject -> Ctrl+S!",
        "' ==============================================================================",
        "Option Explicit",
        "",
        f'Private Const GBP_BASE_URL As String = "{clean_base}"',
        f'Private Const GBP_FILE_ID As String = "{clean_fid}"',
        'Private Const GBP_API_KEY As String = "PASTE_YOUR_GLENNBOT_INTERNAL_API_KEY_HERE"',
        "Private Const GBP_POLL_INTERVAL_SECONDS As Long = 4",
        "Private Const GBP_DEBOUNCE_SECONDS As Long = 2",
        "",
        "Public gIsSyncing As Boolean",
        "Public gPortalIsUnlocked As Boolean",
        "Private gPortalSheetPassword As String",
        "Public gPortalActiveUserName As String",
        "Public gPortalActiveSessionCode As String",
        "Private gPortalNextPollTime As Date",
        "Private gPortalNextPushTime As Date",
        "Private gHasPendingLocalPush As Boolean",
        "Private gLastSyncedHash As String",
        "Public gPortalSuppressChangePush As Boolean",
        "",
        "' --- COMPATIBILITY ENTRY POINTS FOR `ThisWorkbook` ---",
        "Public Sub SyncNow()",
        "    On Error GoTo ErrHandler",
        "    gHasPendingLocalPush = False",
        '    gLastSyncedHash = ""',
        "    GlennBot_OnWorkbookOpen",
        "    GlennBot_PullFromCloud True",
        "    Exit Sub",
        "ErrHandler:",
        "    gIsSyncing = False",
        "End Sub",
        "",
        "Public Sub ScheduleDebouncedPush()",
        "    On Error Resume Next",
        "    If gIsSyncing Or gPortalSuppressChangePush Then Exit Sub",
        "    If Not gPortalIsUnlocked Then Exit Sub",
        "    gHasPendingLocalPush = True",
        "    If gPortalNextPushTime <> 0 Then",
        '        Application.OnTime EarliestTime:=gPortalNextPushTime, Procedure:="GlennBot_RunDebouncedPush", Schedule:=False',
        "        gPortalNextPushTime = 0",
        "    End If",
        "    gPortalNextPushTime = Now + TimeSerial(0, 0, GBP_DEBOUNCE_SECONDS)",
        '    Application.OnTime EarliestTime:=gPortalNextPushTime, Procedure:="GlennBot_RunDebouncedPush", Schedule:=True',
        "End Sub",
        "",
        "Public Sub GlennBot_RunDebouncedPush()",
        "    On Error Resume Next",
        "    gPortalNextPushTime = 0",
        '    SyncWorkbookWithGlennBot "CHANGE", False',
        "End Sub",
        "",
        'Public Sub SyncWorkbookWithGlennBot(Optional ByVal triggerReason As String = "SAVE", Optional ByVal showToast As Boolean = False)',
        "    On Error GoTo ErrHandler",
        "    If gIsSyncing Or gPortalSuppressChangePush Then Exit Sub",
        '    If Len(Trim(GBP_API_KEY)) = 0 Or InStr(1, GBP_API_KEY, "PASTE_YOUR", vbTextCompare) > 0 Then Exit Sub',
        "    If Not gPortalIsUnlocked Then Exit Sub",
        "",
        "    gIsSyncing = True",
        "    Dim ws As Worksheet",
        "    Dim pushedSheets As Long",
        "    pushedSheets = 0",
        "    For Each ws In ThisWorkbook.Worksheets",
        '        If StrComp(ws.Name, "_GB_SyncState", vbTextCompare) <> 0 Then',
        "            If GBP_PushWorksheet(ws) Then",
        "                pushedSheets = pushedSheets + 1",
        "            End If",
        "        End If",
        "    Next ws",
        "",
        "    gHasPendingLocalPush = False",
        "    If showToast Then",
        '        Application.StatusBar = "GlennBot Synced (" & triggerReason & "): " & CStr(pushedSheets) & " sheet(s) pushed."',
        "    End If",
        "    gIsSyncing = False",
        "    Exit Sub",
        "ErrHandler:",
        "    gHasPendingLocalPush = False",
        "    gIsSyncing = False",
        '    Application.StatusBar = "GlennBot Sync Warning: Push skipped (" & Err.Description & ")"',
        "End Sub",
        "",
        "Public Sub CancelScheduledTimers()",
        "    On Error Resume Next",
        "    If gPortalNextPushTime <> 0 Then",
        '        Application.OnTime EarliestTime:=gPortalNextPushTime, Procedure:="GlennBot_RunDebouncedPush", Schedule:=False',
        "        gPortalNextPushTime = 0",
        "    End If",
        "    ' Flush last local edit before closing so even clicking Don't Save keeps cloud synced",
        "    If gHasPendingLocalPush And gPortalIsUnlocked And (Not gIsSyncing) Then",
        '        SyncWorkbookWithGlennBot "CLOSE", False',
        "    End If",
        "    gHasPendingLocalPush = False",
        "    GlennBot_OnWorkbookBeforeClose",
        "End Sub",
        "",
        "' --- EXCEL PORTAL UNLOCK / LOCK / LOGOUT LIFECYCLE ---",
        "Public Sub GlennBot_OnWorkbookOpen()",
        "    On Error Resume Next",
        "    gPortalIsUnlocked = False",
        '    gPortalActiveUserName = ""',
        '    gPortalSheetPassword = ""',
        '    Application.StatusBar = "GlennBot: Sheet Locked — Sign in at " & GBP_BASE_URL & "/excel-portal (PC: " & Environ("COMPUTERNAME") & ")"',
        "    GlennBot_CheckUnlockStatus",
        "    GlennBot_ScheduleNextPoll",
        "End Sub",
        "",
        "Public Sub GlennBot_OnWorkbookBeforeClose()",
        "    On Error Resume Next",
        "    If gPortalNextPollTime <> 0 Then",
        '        Application.OnTime EarliestTime:=gPortalNextPollTime, Procedure:="GlennBot_PollTick", Schedule:=False',
        "        gPortalNextPollTime = 0",
        "    End If",
        "    GlennBot_LockAllSheets",
        "    GlennBot_SendDesktopLogout",
        "    gPortalIsUnlocked = False",
        "    Application.StatusBar = False",
        "End Sub",
        "",
        "Public Sub GlennBot_ScheduleNextPoll()",
        "    On Error Resume Next",
        "    gPortalNextPollTime = Now + TimeSerial(0, 0, GBP_POLL_INTERVAL_SECONDS)",
        '    Application.OnTime EarliestTime:=gPortalNextPollTime, Procedure:="GlennBot_PollTick", Schedule:=True',
        "End Sub",
        "",
        "Public Sub GlennBot_PollTick()",
        "    On Error Resume Next",
        "    Dim wasUnlocked As Boolean",
        "    wasUnlocked = gPortalIsUnlocked",
        "    GlennBot_CheckUnlockStatus",
        "    If gPortalIsUnlocked And (Not gHasPendingLocalPush) And (Not gIsSyncing) Then",
        "        GlennBot_PullFromCloud (Not wasUnlocked)",
        "    End If",
        "    GlennBot_ScheduleNextPoll",
        "End Sub",
        "",
        "Public Sub GlennBot_EnterSessionCode()",
        "    On Error Resume Next",
        "    Dim codeIn As String",
        '    codeIn = Trim(InputBox("Enter the Session Code shown on " & GBP_BASE_URL & "/excel-portal (or leave blank to auto-match Windows PC Name " & Environ("COMPUTERNAME") & "):", "GlennBot Excel Unlock", gPortalActiveSessionCode))',
        "    gPortalActiveSessionCode = UCase(codeIn)",
        "    GlennBot_CheckUnlockStatus",
        "    If gPortalIsUnlocked Then GlennBot_PullFromCloud True",
        "End Sub",
        "",
        "Public Sub GlennBot_CheckUnlockStatus()",
        "    On Error GoTo ErrHandler",
        '    If Len(Trim(GBP_API_KEY)) = 0 Or InStr(1, GBP_API_KEY, "PASTE_YOUR", vbTextCompare) > 0 Then Exit Sub',
        "    Dim http As Object",
        "    Dim url As String",
        "    Dim payload As String",
        "    Dim respText As String",
        "    Dim pcName As String",
        '    pcName = Environ("COMPUTERNAME")',
        "",
        '    url = GBP_BASE_URL & "/api/v1/excel-portal/session-check"',
        '    payload = "{""pc_name"":""" & GBP_JsonEscape(pcName) & """,""session_code"":""" & GBP_JsonEscape(gPortalActiveSessionCode) & """}"',
        "",
        '    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")',
        '    http.Open "POST", url, False',
        '    http.setRequestHeader "Content-Type", "application/json"',
        '    http.setRequestHeader "X-API-Key", GBP_API_KEY',
        "    http.send payload",
        "    respText = http.responseText",
        "",
        '    If InStr(1, respText, """unlocked"":true", vbTextCompare) > 0 Or InStr(1, respText, """unlocked"": true", vbTextCompare) > 0 Then',
        "        Dim pwd As String",
        "        Dim dispName As String",
        '        pwd = GBP_ExtractJsonString(respText, "sheet_password")',
        '        dispName = GBP_ExtractJsonString(respText, "display_name")',
        "        If Len(pwd) > 0 Then",
        "            gPortalSheetPassword = pwd",
        "            If Not gPortalIsUnlocked Then",
        "                GlennBot_UnlockAllSheets pwd",
        "            End If",
        "            gPortalIsUnlocked = True",
        "            gPortalActiveUserName = dispName",
        '            Application.StatusBar = "GlennBot Unlocked — Signed in as " & dispName & " (PC: " & pcName & ")"',
        "        End If",
        "    Else",
        "        If gPortalIsUnlocked Then",
        "            GlennBot_LockAllSheets",
        "        End If",
        "        gPortalIsUnlocked = False",
        '        gPortalActiveUserName = ""',
        '        Application.StatusBar = "GlennBot Locked — Sign in at " & GBP_BASE_URL & "/excel-portal (PC: " & pcName & ")"',
        "    End If",
        "    Exit Sub",
        "ErrHandler:",
        '    Application.StatusBar = "GlennBot Sync Warning: Unable to reach portal server."',
        "End Sub",
        "",
        "Public Sub GlennBot_UnlockAllSheets(ByVal sheetPwd As String)",
        "    On Error Resume Next",
        "    Dim ws As Worksheet",
        "    For Each ws In ThisWorkbook.Worksheets",
        '        If StrComp(ws.Name, "_GB_SyncState", vbTextCompare) <> 0 Then',
        "            ws.Unprotect Password:=sheetPwd",
        "        End If",
        "    Next ws",
        "End Sub",
        "",
        "Public Sub GlennBot_LockAllSheets()",
        "    On Error Resume Next",
        "    Dim ws As Worksheet",
        "    For Each ws In ThisWorkbook.Worksheets",
        '        If StrComp(ws.Name, "_GB_SyncState", vbTextCompare) <> 0 Then',
        "            If Len(gPortalSheetPassword) > 0 Then",
        "                ws.Protect Password:=gPortalSheetPassword, UserInterfaceOnly:=True",
        "            Else",
        "                ws.Protect UserInterfaceOnly:=True",
        "            End If",
        "        End If",
        "    Next ws",
        "End Sub",
        "",
        "Public Sub GlennBot_SendDesktopLogout()",
        "    On Error Resume Next",
        '    If Len(Trim(GBP_API_KEY)) = 0 Or InStr(1, GBP_API_KEY, "PASTE_YOUR", vbTextCompare) > 0 Then Exit Sub',
        "    Dim http As Object",
        "    Dim url As String",
        "    Dim payload As String",
        '    url = GBP_BASE_URL & "/api/v1/excel-portal/session-logout"',
        '    payload = "{""pc_name"":""" & GBP_JsonEscape(Environ("COMPUTERNAME")) & """,""session_code"":""" & GBP_JsonEscape(gPortalActiveSessionCode) & """,""reason"":""excel_closed""}"',
        '    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")',
        '    http.Open "POST", url, False',
        '    http.setRequestHeader "Content-Type", "application/json"',
        '    http.setRequestHeader "X-API-Key", GBP_API_KEY',
        "    http.send payload",
        "End Sub",
        "",
        "Public Sub GlennBot_PullFromCloud(Optional ByVal forceApply As Boolean = False)",
        "    On Error GoTo ErrHandler",
        "    If gIsSyncing Or gHasPendingLocalPush Then Exit Sub",
        '    If Len(Trim(GBP_API_KEY)) = 0 Or InStr(1, GBP_API_KEY, "PASTE_YOUR", vbTextCompare) > 0 Then Exit Sub',
        "",
        "    Dim http As Object",
        "    Dim url As String",
        "    Dim respText As String",
        '    url = GBP_BASE_URL & "/api/v1/excel-portal/pull-snapshot?file_id=" & GBP_FILE_ID & "&_ts=" & CStr(CLng((Now - DateSerial(1970, 1, 1)) * 86400))',
        '    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")',
        '    http.Open "GET", url, False',
        '    http.setRequestHeader "X-API-Key", GBP_API_KEY',
        "    http.send",
        "    If http.Status = 409 Then",
        '        Application.StatusBar = "GlennBot Sync PAUSED — activate Excel Sync JSON workflow in Automations Modal."',
        "        Exit Sub",
        "    End If",
        "    If http.Status <> 200 Then Exit Sub",
        "    respText = http.responseText",
        '    If Left(respText, 3) <> "OK" & vbTab Then Exit Sub',
        "",
        "    Dim linesArr As Variant",
        "    linesArr = Split(Replace(respText, vbCrLf, vbLf), vbLf)",
        "    Dim hdrParts As Variant",
        "    Dim remoteHash As String",
        "    hdrParts = Split(linesArr(0), vbTab)",
        "    If UBound(hdrParts) >= 3 Then remoteHash = Trim(CStr(hdrParts(3)))",
        '    If (Not forceApply) And Len(remoteHash) > 0 And remoteHash = gLastSyncedHash Then Exit Sub',
        "",
        "    gIsSyncing = True",
        "    Dim prevUpdating As Boolean",
        "    prevUpdating = Application.ScreenUpdating",
        "    Application.ScreenUpdating = False",
        "    Dim sheetMap As Object",
        '    Set sheetMap = CreateObject("Scripting.Dictionary")',
        "    sheetMap.CompareMode = vbTextCompare",
        "    Dim styleMap As Object",
        '    Set styleMap = CreateObject("Scripting.Dictionary")',
        "    styleMap.CompareMode = vbTextCompare",
        "    Dim tableMap As Object",
        '    Set tableMap = CreateObject("Scripting.Dictionary")',
        "    tableMap.CompareMode = vbTextCompare",
        "    Dim afMap As Object",
        '    Set afMap = CreateObject("Scripting.Dictionary")',
        "    afMap.CompareMode = vbTextCompare",
        "    Dim dvMap As Object",
        '    Set dvMap = CreateObject("Scripting.Dictionary")',
        "    dvMap.CompareMode = vbTextCompare",
        "",
        "    Dim i As Long",
        "    Dim lineStr As String",
        "    Dim parts As Variant",
        "    Dim sName As String",
        "    Dim coord As String",
        "    Dim cellVal As String",
        "    Dim cellDict As Object",
        "    Dim stDict As Object",
        "    Dim tblCol As Collection",
        "    Dim dvCol As Collection",
        "    For i = 1 To UBound(linesArr)",
        "        lineStr = linesArr(i)",
        "        If Len(lineStr) > 0 Then",
        "            parts = Split(lineStr, vbTab)",
        '            If parts(0) = "SHEET" And UBound(parts) >= 1 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                If Not sheetMap.Exists(sName) Then",
        '                    Set cellDict = CreateObject("Scripting.Dictionary")',
        "                    cellDict.CompareMode = vbTextCompare",
        "                    sheetMap.Add sName, cellDict",
        "                End If",
        '            ElseIf parts(0) = "CELL" And UBound(parts) >= 3 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                coord = UCase(Trim(CStr(parts(2))))",
        "                cellVal = GBP_UnescapeTsv(CStr(parts(3)))",
        "                If Not sheetMap.Exists(sName) Then",
        '                    Set cellDict = CreateObject("Scripting.Dictionary")',
        "                    cellDict.CompareMode = vbTextCompare",
        "                    sheetMap.Add sName, cellDict",
        "                End If",
        "                Set cellDict = sheetMap(sName)",
        "                cellDict(coord) = cellVal",
        '            ElseIf parts(0) = "STYLE" And UBound(parts) >= 3 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                coord = UCase(Trim(CStr(parts(2))))",
        "                If Not styleMap.Exists(sName) Then",
        '                    Set stDict = CreateObject("Scripting.Dictionary")',
        "                    stDict.CompareMode = vbTextCompare",
        "                    styleMap.Add sName, stDict",
        "                End If",
        "                Set stDict = styleMap(sName)",
        "                stDict(coord) = GBP_UnescapeTsv(CStr(parts(3)))",
        '            ElseIf parts(0) = "TABLE" And UBound(parts) >= 6 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                If Not tableMap.Exists(sName) Then",
        "                    Set tblCol = New Collection",
        "                    tableMap.Add sName, tblCol",
        "                End If",
        "                Set tblCol = tableMap(sName)",
        "                tblCol.Add GBP_UnescapeTsv(CStr(parts(2))) & vbTab & GBP_UnescapeTsv(CStr(parts(3))) & vbTab & CStr(parts(4)) & vbTab & CStr(parts(5)) & vbTab & GBP_UnescapeTsv(CStr(parts(6)))",
        '            ElseIf parts(0) = "AUTOFILTER" And UBound(parts) >= 2 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                afMap(sName) = GBP_UnescapeTsv(CStr(parts(2)))",
        '            ElseIf parts(0) = "DV" And UBound(parts) >= 3 Then',
        "                sName = GBP_UnescapeTsv(CStr(parts(1)))",
        "                If Not dvMap.Exists(sName) Then",
        "                    Set dvCol = New Collection",
        "                    dvMap.Add sName, dvCol",
        "                End If",
        "                Set dvCol = dvMap(sName)",
        "                dvCol.Add GBP_UnescapeTsv(CStr(parts(2))) & vbTab & GBP_UnescapeTsv(CStr(parts(3)))",
        "            End If",
        "        End If",
        "    Next i",
        "",
        "    Dim kSheet As Variant",
        "    Dim kCoord As Variant",
        "    Dim targetWs As Worksheet",
        "    Dim usedRng As Range",
        "    Dim c As Range",
        "    Dim cAddr As String",
        "    Dim newVal As String",
        "    Dim sheetStyles As Object",
        "    Dim sheetTables As Collection",
        "    Dim sheetAfRef As String",
        "    Dim sheetDvs As Collection",
        "    For Each kSheet In sheetMap.Keys",
        "        Set targetWs = GBP_GetOrCreateSheet(CStr(kSheet))",
        "        Set cellDict = sheetMap(kSheet)",
        "        If Not targetWs Is Nothing Then",
        "            If Not targetWs.ProtectContents Then",
        "                ' Clear any cells that were deleted in Spread Sheet Modal / Excel Portal",
        "                Set usedRng = targetWs.UsedRange",
        "                If Not usedRng Is Nothing Then",
        "                    For Each c In usedRng.Cells",
        '                        cAddr = UCase(Replace(c.Address(False, False), "$", ""))',
        "                        If Not cellDict.Exists(cAddr) Then",
        '                            If Not IsEmpty(c.Value) Or Len(CStr(c.Formula)) > 0 Then',
        "                                c.ClearContents",
        "                            End If",
        "                        End If",
        "                    Next c",
        "                End If",
        "                ' Write new or updated cell values/formulas from cloud",
        "                For Each kCoord In cellDict.Keys",
        "                    newVal = CStr(cellDict(kCoord))",
        "                    If CStr(targetWs.Range(CStr(kCoord)).Formula) <> newVal Then",
        "                        targetWs.Range(CStr(kCoord)).Value = newVal",
        "                    End If",
        "                Next kCoord",
        "                ' Sync Excel Tables (ListObjects), Cell Styles & Per-Side Borders, AutoFilter, and Dropdowns",
        "                If tableMap.Exists(CStr(kSheet)) Then",
        "                    Set sheetTables = tableMap(CStr(kSheet))",
        "                Else",
        "                    Set sheetTables = Nothing",
        "                End If",
        "                GBP_ApplyTablesToSheet targetWs, sheetTables",
        "                If styleMap.Exists(CStr(kSheet)) Then",
        "                    Set sheetStyles = styleMap(CStr(kSheet))",
        "                Else",
        "                    Set sheetStyles = Nothing",
        "                End If",
        "                GBP_ApplyStylesToSheet targetWs, sheetStyles",
        '                sheetAfRef = ""',
        "                If afMap.Exists(CStr(kSheet)) Then sheetAfRef = CStr(afMap(CStr(kSheet)))",
        "                GBP_ApplyAutoFilterToSheet targetWs, sheetAfRef",
        "                If dvMap.Exists(CStr(kSheet)) Then",
        "                    Set sheetDvs = dvMap(CStr(kSheet))",
        "                Else",
        "                    Set sheetDvs = Nothing",
        "                End If",
        "                GBP_ApplyDataValidationsToSheet targetWs, sheetDvs",
        "            End If",
        "        End If",
        "    Next kSheet",
        "    If Len(remoteHash) > 0 Then gLastSyncedHash = remoteHash",
        "    Application.ScreenUpdating = prevUpdating",
        "    gIsSyncing = False",
        "    Exit Sub",
        "ErrHandler:",
        "    Application.ScreenUpdating = prevUpdating",
        "    gIsSyncing = False",
        "End Sub",
        "",
        "Public Sub GlennBot_OnSheetChange(ByVal Sh As Object, ByVal Target As Range)",
        "    On Error Resume Next",
        "    If gIsSyncing Or gPortalSuppressChangePush Then Exit Sub",
        "    If Not gPortalIsUnlocked Then Exit Sub",
        '    If StrComp(Sh.Name, "_GB_SyncState", vbTextCompare) = 0 Then Exit Sub',
        "    ScheduleDebouncedPush",
        "End Sub",
        "",
        "Private Function GBP_PushWorksheet(ByVal ws As Worksheet) As Boolean",
        "    On Error GoTo ErrHandler",
        "    Dim usedRng As Range",
        "    Set usedRng = ws.UsedRange",
        "",
        "    Dim c As Range",
        "    Dim cellsJson As String",
        "    Dim stylesJson As String",
        "    Dim firstItem As Boolean",
        "    Dim firstStyle As Boolean",
        "    Dim valStr As String",
        "    Dim addr As String",
        "    Dim stEntry As String",
        "    firstItem = True",
        "    firstStyle = True",
        '    cellsJson = "{"',
        '    stylesJson = "{"',
        "    If Not usedRng Is Nothing Then",
        "        Dim maxCells As Long",
        "        maxCells = 0",
        "        For Each c In usedRng.Cells",
        "            maxCells = maxCells + 1",
        "            If maxCells > 8000 Then Exit For",
        '            addr = UCase(Replace(c.Address(False, False), "$", ""))',
        "            If Not IsError(c.Value) Then",
        "                valStr = CStr(c.Formula)",
        "                If Len(valStr) > 0 Then",
        '                    If Not firstItem Then cellsJson = cellsJson & ","',
        '                    cellsJson = cellsJson & """" & addr & """:""" & GBP_JsonEscape(valStr) & """"',
        "                    firstItem = False",
        "                End If",
        "            End If",
        "            stEntry = GBP_BuildCellStyleJson(c)",
        "            If Len(stEntry) > 0 Then",
        '                If Not firstStyle Then stylesJson = stylesJson & ","',
        '                stylesJson = stylesJson & """" & addr & """:" & stEntry',
        "                firstStyle = False",
        "            End If",
        "        Next c",
        "    End If",
        '    cellsJson = cellsJson & "}"',
        '    stylesJson = stylesJson & "}"',
        "",
        "    Dim autoFilterJson As String",
        "    Dim tablesJson As String",
        "    Dim dvJson As String",
        "    autoFilterJson = GBP_BuildAutoFilterJson(ws)",
        "    tablesJson = GBP_BuildTablesJson(ws)",
        "    dvJson = GBP_BuildDataValidationsJson(ws, usedRng)",
        "",
        "    Dim http As Object",
        "    Dim url As String",
        "    Dim payload As String",
        "    Dim pushedHash As String",
        "    Dim respStatus As String",
        '    url = GBP_BASE_URL & "/api/automations/workflows/execute"',
        '    payload = "{""event_type"":""spreadsheet.sync"",""live_execution"":true,""is_test_run"":false,""payload"":{""action"":""push_sheet"",""file_id"":""" & GBP_JsonEscape(GBP_FILE_ID) & """,""sheet_name"":""" & GBP_JsonEscape(ws.Name) & """,""replace_sheet"":true,""sync_gdrive"":false,""pc_name"":""" & GBP_JsonEscape(Environ("COMPUTERNAME")) & """,""session_code"":""" & GBP_JsonEscape(gPortalActiveSessionCode) & """,""edit_source"":""excel_desktop"",""cells"":" & cellsJson & ",""cell_styles"":" & stylesJson & ",""auto_filter"":" & autoFilterJson & ",""tables"":" & tablesJson & ",""data_validations"":" & dvJson & "}}"',
        '    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")',
        '    http.Open "POST", url, False',
        '    http.setRequestHeader "Content-Type", "application/json"',
        '    http.setRequestHeader "X-API-Key", GBP_API_KEY',
        "    http.send payload",
        "    If http.Status >= 200 And http.Status < 300 Then",
        '        respStatus = LCase(Trim(GBP_ExtractJsonString(http.responseText, "status")))',
        '        If respStatus = "paused" Or respStatus = "inactive" Then',
        '            Application.StatusBar = "GlennBot Sync PAUSED — activate Excel Sync JSON workflow in Automations Modal."',
        "            GBP_PushWorksheet = False",
        "            Exit Function",
        "        End If",
        '        pushedHash = GBP_ExtractJsonString(http.responseText, "workbook_hash")',
        "        If Len(pushedHash) > 0 Then gLastSyncedHash = pushedHash",
        "        GBP_PushWorksheet = True",
        "    Else",
        "        GBP_PushWorksheet = False",
        "    End If",
        "    Exit Function",
        "ErrHandler:",
        "    GBP_PushWorksheet = False",
        "End Function",
        "",
        "Private Function GBP_ColorToHex(ByVal bgrColor As Long) As String",
        "    Dim r As Long, g As Long, b As Long",
        "    If bgrColor < 0 Then Exit Function",
        "    r = bgrColor And &HFF",
        "    g = (bgrColor \\ &H100) And &HFF",
        "    b = (bgrColor \\ &H10000) And &HFF",
        '    GBP_ColorToHex = "#" & Right("0" & Hex(r), 2) & Right("0" & Hex(g), 2) & Right("0" & Hex(b), 2)',
        "End Function",
        "",
        "Private Function GBP_BuildCellStyleJson(ByVal c As Range) As String",
        "    On Error Resume Next",
        "    Dim parts As String",
        '    parts = ""',
        '    If c.Font.Bold = True Then parts = parts & """b"":true,"',
        '    If c.Font.Italic = True Then parts = parts & """i"":true,"',
        '    If c.Font.Underline <> xlUnderlineStyleNone And c.Font.Underline <> False Then parts = parts & """u"":true,"',
        '    If c.WrapText = True Then parts = parts & """wrap"":true,"',
        "    Dim fgCol As Long",
        "    fgCol = CLng(c.Font.Color)",
        "    If fgCol > 0 Then",
        '        parts = parts & """fg"":""" & GBP_ColorToHex(fgCol) & ""","',
        "    End If",
        "    If c.Interior.ColorIndex <> xlColorIndexNone And c.Interior.Pattern <> xlPatternNone Then",
        "        Dim bgHex As String",
        "        bgHex = GBP_ColorToHex(CLng(c.Interior.Color))",
        '        If Len(bgHex) = 7 And UCase(bgHex) <> "#FFFFFF" Then',
        '            parts = parts & """bg"":""" & bgHex & ""","',
        "        End If",
        "    End If",
        "    If c.HorizontalAlignment = xlCenter Then",
        '        parts = parts & """align"":""center"","',
        "    ElseIf c.HorizontalAlignment = xlRight Then",
        '        parts = parts & """align"":""right"","',
        "    End If",
        "    Dim hasBt As Boolean, hasBr As Boolean, hasBb As Boolean, hasBl As Boolean",
        "    Dim bColHex As String",
        "    hasBt = (c.Borders(xlEdgeTop).LineStyle <> xlLineStyleNone)",
        "    hasBr = (c.Borders(xlEdgeRight).LineStyle <> xlLineStyleNone)",
        "    hasBb = (c.Borders(xlEdgeBottom).LineStyle <> xlLineStyleNone)",
        "    hasBl = (c.Borders(xlEdgeLeft).LineStyle <> xlLineStyleNone)",
        '    If hasBt Then parts = parts & """bt"":true,"',
        '    If hasBr Then parts = parts & """br"":true,"',
        '    If hasBb Then parts = parts & """bb"":true,"',
        '    If hasBl Then parts = parts & """bl"":true,"',
        "    If hasBt And hasBr And hasBb And hasBl Then",
        '        parts = parts & """border"":true,"',
        "    End If",
        "    If hasBt Or hasBr Or hasBb Or hasBl Then",
        '        bColHex = ""',
        "        If hasBt Then",
        "            bColHex = GBP_ColorToHex(CLng(c.Borders(xlEdgeTop).Color))",
        "        ElseIf hasBr Then",
        "            bColHex = GBP_ColorToHex(CLng(c.Borders(xlEdgeRight).Color))",
        "        ElseIf hasBb Then",
        "            bColHex = GBP_ColorToHex(CLng(c.Borders(xlEdgeBottom).Color))",
        "        ElseIf hasBl Then",
        "            bColHex = GBP_ColorToHex(CLng(c.Borders(xlEdgeLeft).Color))",
        "        End If",
        "        If Len(bColHex) = 7 Then",
        '            parts = parts & """bc"":""" & bColHex & ""","',
        "        End If",
        "    End If",
        "    If Len(parts) > 0 Then",
        '        GBP_BuildCellStyleJson = "{" & Left(parts, Len(parts) - 1) & "}"',
        "    End If",
        "End Function",
        "",
        "Private Function GBP_HexToBgr(ByVal hexStr As String) As Long",
        "    On Error Resume Next",
        "    Dim s As String",
        '    s = Replace(Trim(hexStr), "#", "")',
        "    If Len(s) <> 6 Then",
        "        GBP_HexToBgr = -1",
        "        Exit Function",
        "    End If",
        "    Dim r As Long, g As Long, b As Long",
        '    r = CLng("&H" & Mid(s, 1, 2))',
        '    g = CLng("&H" & Mid(s, 3, 2))',
        '    b = CLng("&H" & Mid(s, 5, 2))',
        "    GBP_HexToBgr = RGB(r, g, b)",
        "End Function",
        "",
        "Private Function GBP_IsCellInTable(ByVal ws As Worksheet, ByVal c As Range) As Boolean",
        "    On Error Resume Next",
        "    GBP_IsCellInTable = False",
        "    Dim lo As ListObject",
        "    For Each lo In ws.ListObjects",
        "        If Not Intersect(c, lo.Range) Is Nothing Then",
        "            GBP_IsCellInTable = True",
        "            Exit Function",
        "        End If",
        "    Next lo",
        "End Function",
        "",
        "Private Sub GBP_ApplyTablesToSheet(ByVal ws As Worksheet, ByVal tblCol As Collection)",
        "    On Error Resume Next",
        "    Dim desiredRefs As Object",
        '    Set desiredRefs = CreateObject("Scripting.Dictionary")',
        "    desiredRefs.CompareMode = vbTextCompare",
        "    Dim itemSpec As Variant",
        "    Dim tParts As Variant",
        "    Dim tName As String, tRef As String, tStyle As String",
        "    Dim hasHdr As Boolean, hasBand As Boolean",
        "    If Not tblCol Is Nothing Then",
        "        For Each itemSpec In tblCol",
        "            tParts = Split(CStr(itemSpec), vbTab)",
        "            If UBound(tParts) >= 4 Then",
        "                tRef = UCase(Trim(CStr(tParts(1))))",
        "                If Len(tRef) > 0 Then desiredRefs(tRef) = CStr(itemSpec)",
        "            End If",
        "        Next itemSpec",
        "    End If",
        "    ' Unlist any local tables removed in Web Spread Sheet",
        "    Dim idx As Long",
        "    Dim lo As ListObject",
        "    Dim curRef As String",
        "    For idx = ws.ListObjects.Count To 1 Step -1",
        "        Set lo = ws.ListObjects(idx)",
        '        curRef = UCase(Replace(lo.Range.Address(False, False), "$", ""))',
        "        If Not desiredRefs.Exists(curRef) Then",
        "            lo.Unlist",
        "        End If",
        "    Next idx",
        "    ' Add or update cloud tables",
        "    Dim kRef As Variant",
        "    Dim existingLo As ListObject",
        "    Dim scanLo As ListObject",
        "    For Each kRef In desiredRefs.Keys",
        "        tParts = Split(CStr(desiredRefs(kRef)), vbTab)",
        "        tName = Trim(CStr(tParts(0)))",
        "        tRef = UCase(Trim(CStr(tParts(1))))",
        '        hasHdr = (Trim(CStr(tParts(2))) <> "0")',
        '        hasBand = (Trim(CStr(tParts(3))) <> "0")',
        "        tStyle = Trim(CStr(tParts(4)))",
        '        If Len(tStyle) = 0 Then tStyle = "TableStyleMedium2"',
        "        Set existingLo = Nothing",
        "        For Each scanLo In ws.ListObjects",
        '            If UCase(Replace(scanLo.Range.Address(False, False), "$", "")) = tRef Then',
        "                Set existingLo = scanLo",
        "                Exit For",
        "            End If",
        "        Next scanLo",
        "        If existingLo Is Nothing Then",
        "            Err.Clear",
        "            Set existingLo = ws.ListObjects.Add(xlSrcRange, ws.Range(tRef), , IIf(hasHdr, xlYes, xlNo))",
        "        End If",
        "        If Not existingLo Is Nothing Then",
        "            If Len(tName) > 0 And StrComp(existingLo.Name, tName, vbTextCompare) <> 0 Then",
        "                Err.Clear",
        "                existingLo.Name = tName",
        "            End If",
        "            existingLo.ShowHeaders = hasHdr",
        "            existingLo.ShowTableStyleRowStripes = hasBand",
        "            Err.Clear",
        "            existingLo.TableStyle = tStyle",
        '            If Err.Number <> 0 Then existingLo.TableStyle = "TableStyleMedium2"',
        "        End If",
        "    Next kRef",
        "End Sub",
        "",
        "Private Sub GBP_ApplyStylesToSheet(ByVal ws As Worksheet, ByVal styleDict As Object)",
        "    On Error Resume Next",
        "    ' Phase 1: Clear stale explicit formatting/borders outside Excel Tables so removed styles sync back cleanly",
        "    Dim usedRng As Range",
        "    Set usedRng = ws.UsedRange",
        "    Dim c As Range",
        "    Dim addr As String",
        "    Dim maxClean As Long",
        "    maxClean = 0",
        "    If Not usedRng Is Nothing Then",
        "        For Each c In usedRng.Cells",
        "            maxClean = maxClean + 1",
        "            If maxClean > 8000 Then Exit For",
        "            If Not GBP_IsCellInTable(ws, c) Then",
        '                addr = UCase(Replace(c.Address(False, False), "$", ""))',
        "                If styleDict Is Nothing Or Not styleDict.Exists(addr) Then",
        "                    If c.Font.Bold = True Then c.Font.Bold = False",
        "                    If c.Font.Italic = True Then c.Font.Italic = False",
        "                    If c.Font.Underline <> xlUnderlineStyleNone Then c.Font.Underline = xlUnderlineStyleNone",
        "                    If c.Font.ColorIndex <> xlColorIndexAutomatic Then c.Font.ColorIndex = xlColorIndexAutomatic",
        "                    If c.Interior.Pattern <> xlPatternNone Then c.Interior.Pattern = xlPatternNone",
        "                    If c.WrapText = True Then c.WrapText = False",
        "                    If c.HorizontalAlignment <> xlGeneral Then c.HorizontalAlignment = xlGeneral",
        "                    c.Borders(xlEdgeTop).LineStyle = xlLineStyleNone",
        "                    c.Borders(xlEdgeRight).LineStyle = xlLineStyleNone",
        "                    c.Borders(xlEdgeBottom).LineStyle = xlLineStyleNone",
        "                    c.Borders(xlEdgeLeft).LineStyle = xlLineStyleNone",
        "                End If",
        "            End If",
        "        Next c",
        "    End If",
        "    If styleDict Is Nothing Then Exit Sub",
        "    If styleDict.Count = 0 Then Exit Sub",
        "    ' Phase 1b: Reset border edges on all styled cells before drawing active sides so shared edges never erase each other",
        "    Dim kCoord As Variant",
        "    Dim rngCell As Range",
        "    For Each kCoord In styleDict.Keys",
        "        Set rngCell = ws.Range(CStr(kCoord))",
        "        If Not GBP_IsCellInTable(ws, rngCell) Then",
        "            rngCell.Borders(xlEdgeTop).LineStyle = xlLineStyleNone",
        "            rngCell.Borders(xlEdgeRight).LineStyle = xlLineStyleNone",
        "            rngCell.Borders(xlEdgeBottom).LineStyle = xlLineStyleNone",
        "            rngCell.Borders(xlEdgeLeft).LineStyle = xlLineStyleNone",
        "        End If",
        "    Next kCoord",
        "    ' Phase 2: Apply exact per-cell formatting & per-side borders from cloud",
        "    Dim kvStr As String",
        "    Dim kvParts As Variant",
        "    Dim j As Long",
        "    Dim eqPos As Long",
        "    Dim kKey As String, kVal As String",
        "    Dim isBold As Boolean, isItalic As Boolean, isUnder As Boolean, isWrap As Boolean",
        "    Dim fgHex As String, bgHex As String, alignStr As String, bcHex As String",
        "    Dim bt As Boolean, br As Boolean, bb As Boolean, bl As Boolean",
        "    Dim bgrCol As Long",
        "    For Each kCoord In styleDict.Keys",
        "        Set rngCell = ws.Range(CStr(kCoord))",
        "        kvStr = CStr(styleDict(kCoord))",
        "        isBold = False: isItalic = False: isUnder = False: isWrap = False",
        '        fgHex = "": bgHex = "": alignStr = "": bcHex = ""',
        "        bt = False: br = False: bb = False: bl = False",
        '        kvParts = Split(kvStr, ";")',
        "        For j = LBound(kvParts) To UBound(kvParts)",
        '            eqPos = InStr(1, CStr(kvParts(j)), "=")',
        "            If eqPos > 1 Then",
        "                kKey = LCase(Trim(Left(CStr(kvParts(j)), eqPos - 1)))",
        "                kVal = Trim(Mid(CStr(kvParts(j)), eqPos + 1))",
        '                If kKey = "b" And kVal = "1" Then isBold = True',
        '                If kKey = "i" And kVal = "1" Then isItalic = True',
        '                If kKey = "u" And kVal = "1" Then isUnder = True',
        '                If kKey = "w" And kVal = "1" Then isWrap = True',
        '                If kKey = "fg" Then fgHex = kVal',
        '                If kKey = "bg" Then bgHex = kVal',
        '                If kKey = "al" Then alignStr = LCase(kVal)',
        '                If kKey = "bt" And kVal = "1" Then bt = True',
        '                If kKey = "br" And kVal = "1" Then br = True',
        '                If kKey = "bb" And kVal = "1" Then bb = True',
        '                If kKey = "bl" And kVal = "1" Then bl = True',
        '                If kKey = "bc" Then bcHex = kVal',
        "            End If",
        "        Next j",
        "        rngCell.Font.Bold = isBold",
        "        rngCell.Font.Italic = isItalic",
        "        rngCell.Font.Underline = IIf(isUnder, xlUnderlineStyleSingle, xlUnderlineStyleNone)",
        "        rngCell.WrapText = isWrap",
        "        If Len(fgHex) > 0 Then",
        "            bgrCol = GBP_HexToBgr(fgHex)",
        "            If bgrCol >= 0 Then rngCell.Font.Color = bgrCol",
        "        ElseIf Not GBP_IsCellInTable(ws, rngCell) Then",
        "            rngCell.Font.ColorIndex = xlColorIndexAutomatic",
        "        End If",
        "        If Len(bgHex) > 0 Then",
        "            bgrCol = GBP_HexToBgr(bgHex)",
        "            If bgrCol >= 0 Then rngCell.Interior.Color = bgrCol",
        "        ElseIf Not GBP_IsCellInTable(ws, rngCell) Then",
        "            rngCell.Interior.Pattern = xlPatternNone",
        "        End If",
        '        If alignStr = "center" Then',
        "            rngCell.HorizontalAlignment = xlCenter",
        '        ElseIf alignStr = "right" Then',
        "            rngCell.HorizontalAlignment = xlRight",
        '        ElseIf alignStr = "left" Then',
        "            rngCell.HorizontalAlignment = xlLeft",
        "        ElseIf Not GBP_IsCellInTable(ws, rngCell) Then",
        "            rngCell.HorizontalAlignment = xlGeneral",
        "        End If",
        "        If bt Or br Or bb Or bl Then",
        '            If Len(bcHex) = 0 Then bcHex = "#1E293B"',
        "            bgrCol = GBP_HexToBgr(bcHex)",
        "            If bt Then",
        "                rngCell.Borders(xlEdgeTop).LineStyle = xlContinuous",
        "                rngCell.Borders(xlEdgeTop).Weight = xlThin",
        "                If bgrCol >= 0 Then rngCell.Borders(xlEdgeTop).Color = bgrCol",
        "            End If",
        "            If br Then",
        "                rngCell.Borders(xlEdgeRight).LineStyle = xlContinuous",
        "                rngCell.Borders(xlEdgeRight).Weight = xlThin",
        "                If bgrCol >= 0 Then rngCell.Borders(xlEdgeRight).Color = bgrCol",
        "            End If",
        "            If bb Then",
        "                rngCell.Borders(xlEdgeBottom).LineStyle = xlContinuous",
        "                rngCell.Borders(xlEdgeBottom).Weight = xlThin",
        "                If bgrCol >= 0 Then rngCell.Borders(xlEdgeBottom).Color = bgrCol",
        "            End If",
        "            If bl Then",
        "                rngCell.Borders(xlEdgeLeft).LineStyle = xlContinuous",
        "                rngCell.Borders(xlEdgeLeft).Weight = xlThin",
        "                If bgrCol >= 0 Then rngCell.Borders(xlEdgeLeft).Color = bgrCol",
        "            End If",
        "        End If",
        "    Next kCoord",
        "End Sub",
        "",
        "Private Sub GBP_ApplyAutoFilterToSheet(ByVal ws As Worksheet, ByVal afRef As String)",
        "    On Error Resume Next",
        "    If ws.ListObjects.Count > 0 Then Exit Sub",
        "    Dim cleanRef As String",
        "    cleanRef = UCase(Trim(afRef))",
        "    If Len(cleanRef) = 0 Then",
        "        If ws.AutoFilterMode Then ws.AutoFilterMode = False",
        "        Exit Sub",
        "    End If",
        "    If ws.AutoFilterMode And (Not ws.AutoFilter Is Nothing) Then",
        '        If UCase(Replace(ws.AutoFilter.Range.Address(False, False), "$", "")) = cleanRef Then Exit Sub',
        "        ws.AutoFilterMode = False",
        "    End If",
        "    ws.Range(cleanRef).AutoFilter",
        "End Sub",
        "",
        "Private Sub GBP_ApplyDataValidationsToSheet(ByVal ws As Worksheet, ByVal dvCol As Collection)",
        "    On Error Resume Next",
        "    Dim dvRng As Range",
        "    Set dvRng = Nothing",
        "    Set dvRng = ws.Cells.SpecialCells(xlCellTypeAllValidation)",
        "    If Not dvRng Is Nothing Then",
        "        Dim vc As Range",
        "        For Each vc In dvRng.Cells",
        "            Err.Clear",
        "            If vc.Validation.Type = xlValidateList Then",
        "                vc.Validation.Delete",
        "            End If",
        "        Next vc",
        "    End If",
        "    If dvCol Is Nothing Then Exit Sub",
        "    Dim spec As Variant",
        "    Dim dParts As Variant",
        "    Dim sqref As String, f1 As String",
        "    Dim refTokens As Variant",
        "    Dim tokIdx As Long",
        "    Dim tokAddr As String",
        "    Dim targetRng As Range",
        "    For Each spec In dvCol",
        "        dParts = Split(CStr(spec), vbTab)",
        "        If UBound(dParts) >= 1 Then",
        "            sqref = Trim(CStr(dParts(0)))",
        "            f1 = Trim(CStr(dParts(1)))",
        "            If Len(sqref) > 0 And Len(f1) > 0 Then",
        '                refTokens = Split(sqref, " ")',
        "                For tokIdx = LBound(refTokens) To UBound(refTokens)",
        "                    tokAddr = Trim(CStr(refTokens(tokIdx)))",
        "                    If Len(tokAddr) > 0 Then",
        "                        Set targetRng = Nothing",
        "                        Set targetRng = ws.Range(tokAddr)",
        "                        If Not targetRng Is Nothing Then",
        "                            targetRng.Validation.Delete",
        "                            targetRng.Validation.Add Type:=xlValidateList, AlertStyle:=xlValidAlertStop, Operator:=xlBetween, Formula1:=f1",
        "                            targetRng.Validation.IgnoreBlank = True",
        "                            targetRng.Validation.InCellDropdown = True",
        "                        End If",
        "                    End If",
        "                Next tokIdx",
        "            End If",
        "        End If",
        "    Next spec",
        "End Sub",
        "",
        "Private Function GBP_BuildAutoFilterJson(ByVal ws As Worksheet) As String",
        "    On Error Resume Next",
        '    GBP_BuildAutoFilterJson = "null"',
        "    Dim afAddr As String",
        '    afAddr = ""',
        "    If ws.AutoFilterMode And (Not ws.AutoFilter Is Nothing) Then",
        '        afAddr = Replace(ws.AutoFilter.Range.Address(False, False), "$", "")',
        "    ElseIf ws.ListObjects.Count > 0 Then",
        "        Dim lo As ListObject",
        "        For Each lo In ws.ListObjects",
        "            If lo.ShowAutoFilter Then",
        '                afAddr = Replace(lo.Range.Address(False, False), "$", "")',
        "                Exit For",
        "            End If",
        "        Next lo",
        "    End If",
        "    If Len(afAddr) > 0 Then",
        '        GBP_BuildAutoFilterJson = "{""ref"":""" & GBP_JsonEscape(afAddr) & """}"',
        "    End If",
        "End Function",
        "",
        "Private Function GBP_BuildTablesJson(ByVal ws As Worksheet) As String",
        "    On Error Resume Next",
        '    GBP_BuildTablesJson = "[]"',
        "    If ws.ListObjects.Count = 0 Then Exit Function",
        "    Dim out As String",
        "    Dim firstT As Boolean",
        "    Dim lo As ListObject",
        "    Dim refStr As String",
        "    Dim stName As String",
        "    Dim hdrBool As String",
        "    Dim bandBool As String",
        '    out = "["',
        "    firstT = True",
        "    For Each lo In ws.ListObjects",
        '        refStr = Replace(lo.Range.Address(False, False), "$", "")',
        "        stName = CStr(lo.TableStyle.Name)",
        '        hdrBool = IIf(lo.ShowHeaders, "true", "false")',
        '        bandBool = IIf(lo.ShowTableStyleRowStripes, "true", "false")',
        '        If Not firstT Then out = out & ","',
        '        out = out & "{""name"":""" & GBP_JsonEscape(lo.Name) & """,""ref"":""" & GBP_JsonEscape(refStr) & """,""header_row"":" & hdrBool & ",""banded_rows"":" & bandBool & ",""style_name"":""" & GBP_JsonEscape(stName) & """}"',
        "        firstT = False",
        "    Next lo",
        '    GBP_BuildTablesJson = out & "]"',
        "End Function",
        "",
        "Private Function GBP_BuildDataValidationsJson(ByVal ws As Worksheet, ByVal usedRng As Range) As String",
        "    On Error Resume Next",
        '    GBP_BuildDataValidationsJson = "[]"',
        "    Dim dvRng As Range",
        "    Set dvRng = ws.Cells.SpecialCells(xlCellTypeAllValidation)",
        "    If dvRng Is Nothing Then Exit Function",
        "    Dim groups As Object",
        '    Set groups = CreateObject("Scripting.Dictionary")',
        "    Dim c As Range",
        "    Dim vType As Long",
        "    Dim f1 As String",
        "    Dim addr As String",
        "    Dim countDv As Long",
        "    countDv = 0",
        "    For Each c In dvRng.Cells",
        "        countDv = countDv + 1",
        "        If countDv > 2000 Then Exit For",
        "        vType = -1",
        "        Err.Clear",
        "        vType = c.Validation.Type",
        "        If Err.Number = 0 And vType = xlValidateList Then",
        "            f1 = Trim(CStr(c.Validation.Formula1))",
        "            If Len(f1) > 0 Then",
        '                addr = UCase(Replace(c.Address(False, False), "$", ""))',
        "                If groups.Exists(f1) Then",
        '                    groups(f1) = groups(f1) & " " & addr',
        "                Else",
        "                    groups.Add f1, addr",
        "                End If",
        "            End If",
        "        End If",
        "    Next c",
        "    If groups.Count = 0 Then Exit Function",
        "    Dim out As String",
        "    Dim firstDv As Boolean",
        "    Dim k As Variant",
        "    Dim optsJson As String",
        '    out = "["',
        "    firstDv = True",
        "    For Each k In groups.Keys",
        "        optsJson = GBP_ResolveValidationOptionsJson(ws, CStr(k))",
        '        If Not firstDv Then out = out & ","',
        '        out = out & "{""sqref"":""" & GBP_JsonEscape(CStr(groups(k))) & """,""formula"":""" & GBP_JsonEscape(CStr(k)) & """,""options"":" & optsJson & "}"',
        "        firstDv = False",
        "    Next k",
        '    GBP_BuildDataValidationsJson = out & "]"',
        "End Function",
        "",
        "Private Function GBP_ResolveValidationOptionsJson(ByVal ws As Worksheet, ByVal formula1 As String) As String",
        "    On Error Resume Next",
        '    GBP_ResolveValidationOptionsJson = "[]"',
        "    Dim cleaned As String",
        "    cleaned = Trim(formula1)",
        "    Dim out As String",
        "    Dim firstOpt As Boolean",
        '    out = "["',
        "    firstOpt = True",
        '    If Left(cleaned, 1) = "=" Then',
        "        Dim refRng As Range",
        "        Set refRng = ws.Evaluate(cleaned)",
        "        If Not refRng Is Nothing Then",
        "            Dim rc As Range",
        "            Dim rVal As String",
        "            Dim nOpt As Long",
        "            nOpt = 0",
        "            For Each rc In refRng.Cells",
        "                rVal = Trim(CStr(rc.Value))",
        "                If Len(rVal) > 0 Then",
        '                    If Not firstOpt Then out = out & ","',
        '                    out = out & """" & GBP_JsonEscape(rVal) & """"',
        "                    firstOpt = False",
        "                    nOpt = nOpt + 1",
        "                    If nOpt >= 150 Then Exit For",
        "                End If",
        "            Next rc",
        '            GBP_ResolveValidationOptionsJson = out & "]"',
        "            Exit Function",
        "        End If",
        "    End If",
        '    If Left(cleaned, 1) = """" And Right(cleaned, 1) = """" And Len(cleaned) >= 2 Then',
        "        cleaned = Mid(cleaned, 2, Len(cleaned) - 2)",
        "    End If",
        "    Dim arr As Variant",
        "    Dim idx As Long",
        "    Dim itemStr As String",
        '    arr = Split(cleaned, ",")',
        "    For idx = LBound(arr) To UBound(arr)",
        "        itemStr = Trim(CStr(arr(idx)))",
        "        If Len(itemStr) > 0 Then",
        '            If Not firstOpt Then out = out & ","',
        '            out = out & """" & GBP_JsonEscape(itemStr) & """"',
        "            firstOpt = False",
        "        End If",
        "    Next idx",
        '    GBP_ResolveValidationOptionsJson = out & "]"',
        "End Function",
        "",
        "Private Function GBP_GetOrCreateSheet(ByVal sheetName As String) As Worksheet",
        "    On Error Resume Next",
        "    Dim ws As Worksheet",
        "    Set ws = Nothing",
        "    Set ws = ThisWorkbook.Worksheets(sheetName)",
        "    If ws Is Nothing And Len(Trim(sheetName)) > 0 Then",
        "        Set ws = ThisWorkbook.Worksheets.Add(After:=ThisWorkbook.Worksheets(ThisWorkbook.Worksheets.Count))",
        "        ws.Name = Left(Trim(sheetName), 31)",
        "    End If",
        "    Set GBP_GetOrCreateSheet = ws",
        "End Function",
        "",
        "Private Function GBP_UnescapeTsv(ByVal s As String) As String",
        '    s = Replace(s, "\\\\", Chr(1))',
        '    s = Replace(s, "\\t", vbTab)',
        '    s = Replace(s, "\\n", vbLf)',
        '    s = Replace(s, Chr(1), "\\")',
        "    GBP_UnescapeTsv = s",
        "End Function",
        "",
        "Private Function GBP_JsonEscape(ByVal s As String) As String",
        '    s = Replace(s, "\\", "\\\\")',
        '    s = Replace(s, """", "\\""")',
        '    s = Replace(s, vbCrLf, "\\n")',
        '    s = Replace(s, vbCr, "\\n")',
        '    s = Replace(s, vbLf, "\\n")',
        "    GBP_JsonEscape = s",
        "End Function",
        "",
        "Private Function GBP_ExtractJsonString(ByVal jsonText As String, ByVal keyName As String) As String",
        "    Dim pattern As String",
        "    Dim pos As Long, startQ As Long, endQ As Long",
        '    pattern = """" & keyName & """"',
        "    pos = InStr(1, jsonText, pattern, vbTextCompare)",
        "    If pos = 0 Then Exit Function",
        '    pos = InStr(pos + Len(pattern), jsonText, ":")',
        "    If pos = 0 Then Exit Function",
        '    startQ = InStr(pos, jsonText, """")',
        "    If startQ = 0 Then Exit Function",
        '    endQ = InStr(startQ + 1, jsonText, """")',
        "    If endQ = 0 Then Exit Function",
        "    GBP_ExtractJsonString = Mid(jsonText, startQ + 1, endQ - startQ - 1)",
        "End Function",
    ]
    return "\n".join(lines) + "\n"


def build_excel_thisworkbook_vba_source() -> str:
    """
    Generate the exact `ThisWorkbook` VBA event hook code required in every
    `.xlsm` workbook alongside `modGlennBotSync` (Standard Module).
    """
    lines = [
        "' ==============================================================================",
        "' GlennBot `ThisWorkbook` Event Hooks",
        "' WHERE TO PASTE: Excel VBA Editor (Alt+F11) -> Double-click `ThisWorkbook` -> Ctrl+A -> Paste -> Ctrl+S",
        "' Works together with `modGlennBotSync` (Copy Active .xlsm VBA Macro / per-file VBA button).",
        "' ==============================================================================",
        "Option Explicit",
        "",
        "Private Sub Workbook_Open()",
        "    ' Pull latest changes mula sa GlennBot Spread Sheet pagkabukas at start auto-unlock polling",
        "    SyncNow",
        "End Sub",
        "",
        "Private Sub Workbook_SheetChange(ByVal Sh As Object, ByVal Target As Range)",
        "    If gIsSyncing Then Exit Sub",
        '    If StrComp(Sh.Name, "_GB_SyncState", vbTextCompare) = 0 Then Exit Sub',
        "    ScheduleDebouncedPush",
        "End Sub",
        "",
        "Private Sub Workbook_NewSheet(ByVal Sh As Object)",
        "    If gIsSyncing Then Exit Sub",
        '    If StrComp(Sh.Name, "_GB_SyncState", vbTextCompare) = 0 Then Exit Sub',
        "    ScheduleDebouncedPush",
        "End Sub",
        "",
        "Private Sub Workbook_BeforeSave(ByVal SaveAsUI As Boolean, Cancel As Boolean)",
        "    If Not gIsSyncing Then",
        '        SyncWorkbookWithGlennBot "SAVE", False',
        "    End If",
        "End Sub",
        "",
        "Private Sub Workbook_BeforeClose(Cancel As Boolean)",
        "    CancelScheduledTimers",
        "    Application.StatusBar = False",
        "End Sub",
    ]
    return "\n".join(lines) + "\n"
