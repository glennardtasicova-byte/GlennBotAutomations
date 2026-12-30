import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from core.config import BASE_DIR, get_dynamic_base_url
from services.excel_portal_service import (
    DEFAULT_EXCEL_PORTAL_FILE_ID,
    MAX_CELL_REVISIONS_PER_CELL,
    bind_portal_session_pc,
    build_excel_thisworkbook_vba_source,
    build_excel_vba_macro_source,
    check_desktop_excel_unlock,
    clear_cell_revisions,
    get_cell_revisions,
    get_excel_portal_config,
    get_portal_session_by_id,
    get_sheet_revision_counts,
    get_total_revision_count,
    list_active_portal_sessions,
    logout_portal_session,
    save_excel_portal_config,
    start_or_resume_portal_session,
)
from services.spreadsheet_formatting import (
    normalize_auto_filter,
    normalize_cell_styles_map,
    normalize_data_validations,
    normalize_tables,
)

router = APIRouter()
_templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))


def _get_session_user(request: Request) -> Optional[Dict[str, Any]]:
    from routers.settings_rbac_routes import _get_authenticated_dashboard_session
    return _get_authenticated_dashboard_session(request)


def _is_admin_session(sess: Optional[Dict[str, Any]]) -> bool:
    return bool(isinstance(sess, dict) and sess.get("is_admin"))


def _resolve_public_origin(request: Request) -> str:
    base_url = (get_dynamic_base_url(request=request, prefer_public=True) or "https://app.glennardtasico.com").rstrip("/")
    if "onrender.com" in base_url.lower():
        base_url = "https://app.glennardtasico.com"
    return base_url


def _public_config_payload(cfg: Dict[str, Any]) -> Dict[str, Any]:
    target_fid = str(cfg.get("target_file_id") or DEFAULT_EXCEL_PORTAL_FILE_ID)
    synced_ids = list(cfg.get("synced_file_ids") or [target_fid])
    if target_fid and target_fid not in synced_ids:
        synced_ids.insert(0, target_fid)
    return {
        "target_file_id": target_fid,
        "synced_file_ids": synced_ids,
        "inactivity_timeout_seconds": int(cfg.get("inactivity_timeout_seconds") or 600),
        "sheet_password_configured": bool(cfg.get("sheet_password_configured")),
        "sheet_password_source": str(cfg.get("sheet_password_source") or "unset"),
        "updated_at": str(cfg.get("updated_at") or ""),
    }


@router.get("/excel-portal", response_class=HTMLResponse)
async def render_excel_portal_page(request: Request, file_id: str = ""):
    """Standalone shareable Excel Access Portal with unified GlennBot Login/Register + Live Sheet Viewer + Cell Revision Bubble."""
    cfg = await run_in_threadpool(get_excel_portal_config)
    base_url = _resolve_public_origin(request)
    sess = _get_session_user(request)
    allowed_ids = list(cfg.get("synced_file_ids") or [cfg.get("target_file_id") or DEFAULT_EXCEL_PORTAL_FILE_ID])
    req_fid = str(file_id or "").strip()
    if req_fid and (req_fid in allowed_ids or _is_admin_session(sess)):
        target_fid = req_fid
    else:
        target_fid = str(cfg.get("target_file_id") or allowed_ids[0] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()
    ctx = {
        "request": request,
        "portal_base_url": base_url,
        "shareable_url": f"{base_url}/excel-portal",
        "target_file_id": target_fid,
        "inactivity_timeout_seconds": int(cfg.get("inactivity_timeout_seconds") or 600),
        "sheet_password_configured": bool(cfg.get("sheet_password_configured")),
        "initial_authenticated": bool(sess),
        "initial_user_name": str((sess or {}).get("display_name") or (sess or {}).get("user_id") or ""),
        "initial_user_role": str((sess or {}).get("role") or ""),
        "initial_user": {
            "user_id": str((sess or {}).get("user_id") or ""),
            "display_name": str((sess or {}).get("display_name") or (sess or {}).get("user_id") or ""),
            "email": str((sess or {}).get("email") or ""),
            "role": str((sess or {}).get("role") or "registered"),
            "is_admin": bool((sess or {}).get("is_admin")),
        } if sess else None,
        "portal_config": {
            **_public_config_payload(cfg),
            "target_file_id": target_fid,
        },
    }
    try:
        resp = _templates.TemplateResponse(request=request, name="excel_portal.html", context=ctx)
    except TypeError:
        resp = _templates.TemplateResponse("excel_portal.html", ctx)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@router.post("/api/excel-portal/session/start")
async def api_excel_portal_start_session(request: Request):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Please sign in with your GlennBot account first."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    def _run():
        cfg = get_excel_portal_config()
        portal_sess = start_or_resume_portal_session(
            sess,
            existing_session_id=str(body.get("session_id") or ""),
            pc_name=str(body.get("pc_name") or ""),
            browser_id=str(body.get("browser_id") or ""),
            file_id=str(body.get("file_id") or cfg["target_file_id"]),
        )
        active_list = list_active_portal_sessions()
        return cfg, portal_sess, active_list

    cfg, portal_sess, active_list = await run_in_threadpool(_run)
    return {
        "status": "success",
        "authenticated": True,
        "user": {
            "user_id": str(sess.get("user_id") or ""),
            "display_name": str(sess.get("display_name") or sess.get("user_id") or ""),
            "email": str(sess.get("email") or ""),
            "role": str(sess.get("role") or "registered"),
            "is_admin": bool(sess.get("is_admin")),
        },
        "session": portal_sess,
        "active_editors": [
            {
                "display_name": s["display_name"],
                "user_id": s["user_id"],
                "pc_name": s["pc_name"] or "Web Only",
                "remaining_seconds": s["remaining_seconds"],
            }
            for s in active_list
        ],
        "config": _public_config_payload(cfg),
    }


@router.get("/api/excel-portal/session/status")
async def api_excel_portal_session_status(request: Request, session_id: str = ""):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "unauthenticated", "authenticated": False, "reason": "not_signed_in"})
    uid = str(sess.get("user_id") or sess.get("email") or "").strip()

    def _run():
        ps = get_portal_session_by_id(session_id, user_id=uid, touch=False)
        active_list = list_active_portal_sessions()
        cfg = get_excel_portal_config()
        return ps, active_list, cfg

    ps, active_list, cfg = await run_in_threadpool(_run)
    if not ps or not ps.get("active"):
        reason = str((ps or {}).get("logout_reason") or "inactivity_timeout")
        reason_messages = {
            "excel_closed": "Desktop Excel was closed — you have been automatically signed out.",
            "inactivity_timeout": "Signed out automatically after 10 minutes of inactivity.",
            "admin_force_logout": "Your Excel edit session was ended by the Administrator.",
            "manual_logout": "You have signed out of the Excel Portal.",
        }
        return {
            "status": "expired",
            "authenticated": False,
            "reason": reason,
            "message": reason_messages.get(reason, "Your Excel Portal session has ended. Please sign in again."),
        }

    return {
        "status": "success",
        "authenticated": True,
        "session": ps,
        "active_editors": [
            {
                "display_name": s["display_name"],
                "user_id": s["user_id"],
                "pc_name": s["pc_name"] or "Web Only",
                "remaining_seconds": s["remaining_seconds"],
            }
            for s in active_list
        ],
        "config": _public_config_payload(cfg),
    }


@router.post("/api/excel-portal/session/heartbeat")
async def api_excel_portal_heartbeat(request: Request):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "authenticated": False, "message": "Not signed in."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    sid = str((body or {}).get("session_id") or "").strip()
    uid = str(sess.get("user_id") or sess.get("email") or "").strip()
    ps = await run_in_threadpool(lambda: get_portal_session_by_id(sid, user_id=uid, touch=True))
    if not ps or not ps.get("active"):
        return JSONResponse(
            status_code=401,
            content={
                "status": "expired",
                "authenticated": False,
                "reason": str((ps or {}).get("logout_reason") or "inactivity_timeout"),
                "message": "Session expired. Please sign in again.",
            },
        )
    return {"status": "success", "authenticated": True, "session": ps}


@router.post("/api/excel-portal/session/bind-pc")
async def api_excel_portal_bind_pc(request: Request):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Not signed in."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    sid = str((body or {}).get("session_id") or "").strip()
    pc_name = str((body or {}).get("pc_name") or "").strip()
    uid = str(sess.get("user_id") or sess.get("email") or "").strip()
    updated = await run_in_threadpool(lambda: bind_portal_session_pc(sid, uid, pc_name))
    if not updated:
        return JSONResponse(status_code=404, content={"status": "error", "message": "Active Excel Portal session not found."})
    return {
        "status": "success",
        "session": updated,
        "message": f"PC '{updated['pc_name']}' linked to your Excel unlock session." if updated["pc_name"] else "PC Name cleared; use Session Code to unlock.",
    }


@router.post("/api/excel-portal/session/logout")
async def api_excel_portal_logout(request: Request):
    from routers.settings_rbac_routes import AUTH_SESSION_COOKIE_NAME
    sess = _get_session_user(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    sid = str(body.get("session_id") or "").strip()
    reason = str(body.get("reason") or "manual_logout").strip()
    uid = str((sess or {}).get("user_id") or (sess or {}).get("email") or "").strip()
    closed_count = await run_in_threadpool(
        lambda: logout_portal_session(session_id=sid, user_id=uid if not sid else "", reason=reason)
    )
    resp = JSONResponse(content={
        "status": "success",
        "closed_sessions": closed_count,
        "reason": reason,
        "message": "Signed out of Excel Portal and locked desktop sheets.",
    })
    if body.get("clear_auth_cookie", True):
        resp.delete_cookie(key=AUTH_SESSION_COOKIE_NAME, path="/")
    return resp


@router.get("/api/excel-portal/workbook")
async def api_excel_portal_get_workbook(
    request: Request,
    file_id: str = "",
    sheet_name: str = "",
    session_id: str = "",
    refresh: bool = False,
):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Sign in required to view Excel workbook."})
    uid = str(sess.get("user_id") or sess.get("email") or "").strip()

    def _run():
        from routers.spreadsheet_routes import (
            SPREADSHEETS_STORE,
            _find_workbook_by_query,
            _is_restricted_system_workbook,
            _load_spreadsheets_store,
            _record_owner_scope,
            _sync_spreadsheets_with_gdrive_and_vault,
        )
        is_admin = _is_admin_session(sess)
        if session_id:
            ps = get_portal_session_by_id(session_id, user_id=uid, touch=False)
            if ps and not ps.get("active"):
                return {"_expired": True, "reason": ps.get("logout_reason") or "inactivity_timeout"}
        cfg = get_excel_portal_config()
        target_q = str(file_id or cfg["target_file_id"] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()
        if refresh or not SPREADSHEETS_STORE.get("workbooks"):
            try:
                workbooks, _ = _sync_spreadsheets_with_gdrive_and_vault(
                    force_gdrive_check=bool(refresh),
                    target_id=target_q,
                    owner_scope="",
                )
            except Exception:
                workbooks = list((_load_spreadsheets_store(force_cloud=False) or {}).get("workbooks") or [])
        else:
            workbooks = list(SPREADSHEETS_STORE.get("workbooks") or [])

        # Only expose global/shared company workbooks (never Accounts.xlsx or another user's private Drive workbook)
        workbooks = [
            w for w in workbooks
            if isinstance(w, dict)
            and (is_admin or not _is_restricted_system_workbook(w))
            and (_record_owner_scope(w) == "" or str(w.get("file_id") or "") == target_q)
        ]

        target_wb = _find_workbook_by_query(workbooks, target_q) if workbooks else None
        if not target_wb and workbooks:
            target_wb = workbooks[0]

        wb_options = [
            {
                "file_id": str(w.get("file_id") or ""),
                "workbook_id": str(w.get("workbook_id") or ""),
                "title": str(w.get("title") or w.get("name") or "Untitled Workbook"),
            }
            for w in workbooks
            if isinstance(w, dict)
        ]
        if not target_wb:
            fallback_fid = target_q or DEFAULT_EXCEL_PORTAL_FILE_ID
            fallback_sheet = str(sheet_name or "Sheet1").strip() or "Sheet1"
            rev_counts = get_sheet_revision_counts(file_id=fallback_fid, sheet_name=fallback_sheet)
            recent_revs = get_cell_revisions(file_id=fallback_fid, sheet_name=fallback_sheet, limit=20)
            return {
                "status": "success",
                "workbooks": [{"file_id": fallback_fid, "workbook_id": fallback_fid, "title": f"{fallback_fid}.xlsx"}],
                "workbook": {
                    "file_id": fallback_fid,
                    "workbook_id": fallback_fid,
                    "title": f"{fallback_fid}.xlsx",
                    "sheets": [{"id": "sheet_1", "name": fallback_sheet, "row_count": 25, "col_count": 10}],
                },
                "active_sheet": {
                    "id": "sheet_1",
                    "name": fallback_sheet,
                    "row_count": 25,
                    "col_count": 10,
                    "cells": {},
                },
                "revision_counts": rev_counts,
                "recent_revisions": recent_revs,
            }

        sheets = list(target_wb.get("sheets") or [])
        active_sheet = None
        if sheet_name:
            active_sheet = next(
                (s for s in sheets if str(s.get("name") or "").strip().lower() == sheet_name.strip().lower()),
                None,
            )
        if not active_sheet and sheets:
            active_sheet = sheets[0]

        fid = str(target_wb.get("file_id") or "")
        wid = str(target_wb.get("workbook_id") or "")
        sname = str((active_sheet or {}).get("name") or "Sheet1")
        rev_counts = get_sheet_revision_counts(file_id=fid, workbook_id=wid, sheet_name=sname)
        recent_revs = get_cell_revisions(file_id=fid, workbook_id=wid, sheet_name=sname, limit=20)
        return {
            "status": "success",
            "workbooks": wb_options,
            "workbook": {
                "file_id": fid,
                "workbook_id": wid,
                "title": str(target_wb.get("title") or target_wb.get("name") or "Excel Workbook"),
                "sheets": [
                    {
                        "id": str(s.get("id") or f"sheet_{i+1}"),
                        "name": str(s.get("name") or f"Sheet{i+1}"),
                        "row_count": int(s.get("row_count") or 25),
                        "col_count": int(s.get("col_count") or 10),
                    }
                    for i, s in enumerate(sheets)
                    if isinstance(s, dict)
                ],
            },
            "active_sheet": {
                "id": str((active_sheet or {}).get("id") or "sheet_1"),
                "name": sname,
                "row_count": int((active_sheet or {}).get("row_count") or 25),
                "col_count": int((active_sheet or {}).get("col_count") or 10),
                "cells": dict((active_sheet or {}).get("cells") or {}),
                "cell_styles": normalize_cell_styles_map((active_sheet or {}).get("cell_styles") or {}),
                "wrap_cells": dict((active_sheet or {}).get("wrap_cells") or {}),
                "auto_filter": normalize_auto_filter((active_sheet or {}).get("auto_filter")),
                "tables": normalize_tables((active_sheet or {}).get("tables") or []),
                "data_validations": normalize_data_validations((active_sheet or {}).get("data_validations") or []),
                "col_widths": dict((active_sheet or {}).get("col_widths") or {}),
                "row_heights": dict((active_sheet or {}).get("row_heights") or {}),
            } if active_sheet else None,
            "revision_counts": rev_counts,
            "recent_revisions": recent_revs,
        }

    result = await run_in_threadpool(_run)
    if result.get("_expired"):
        return JSONResponse(status_code=401, content={"status": "expired", "authenticated": False, "reason": result["reason"]})
    return result


@router.get("/api/excel-portal/revision-counts")
async def api_excel_portal_revision_counts(
    request: Request,
    file_id: str = "",
    workbook_id: str = "",
    sheet_name: str = "Sheet1",
):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Sign in required."})
    counts = await run_in_threadpool(
        lambda: get_sheet_revision_counts(file_id=file_id, workbook_id=workbook_id, sheet_name=sheet_name)
    )
    return {
        "status": "success",
        "file_id": file_id,
        "sheet_name": sheet_name,
        "revision_counts": counts,
    }


@router.get("/api/excel-portal/cell-history")
async def api_excel_portal_cell_history(
    request: Request,
    file_id: str = "",
    workbook_id: str = "",
    sheet_name: str = "Sheet1",
    cell_coord: str = "",
    cell: str = "",
    limit: int = MAX_CELL_REVISIONS_PER_CELL,
):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Sign in required."})
    effective_coord = str(cell_coord or cell or "").strip().upper()
    if not effective_coord:
        return {
            "status": "success",
            "cell_coord": "",
            "sheet_name": sheet_name,
            "count": 0,
            "max_per_cell": MAX_CELL_REVISIONS_PER_CELL,
            "revisions": [],
        }
    capped_limit = max(1, min(int(limit or MAX_CELL_REVISIONS_PER_CELL), MAX_CELL_REVISIONS_PER_CELL))
    revs = await run_in_threadpool(
        lambda: get_cell_revisions(
            file_id=file_id,
            workbook_id=workbook_id,
            sheet_name=sheet_name,
            cell_coord=effective_coord,
            limit=capped_limit,
        )
    )
    return {
        "status": "success",
        "cell_coord": effective_coord,
        "sheet_name": sheet_name,
        "count": len(revs),
        "max_per_cell": MAX_CELL_REVISIONS_PER_CELL,
        "revisions": revs,
    }


@router.post("/api/excel-portal/edit-cell")
async def api_excel_portal_edit_cell(request: Request):
    sess = _get_session_user(request)
    if not sess:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Sign in required to edit cells."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Invalid JSON body."})

    sid = str(body.get("session_id") or "").strip()
    coord = str(body.get("cell_coord") or "").strip().upper()
    sheet_name = str(body.get("sheet_name") or "Sheet1").strip()
    val = "" if body.get("value") is None else str(body.get("value"))
    file_id = str(body.get("file_id") or body.get("workbook_id") or "").strip()
    uid = str(sess.get("user_id") or sess.get("email") or "").strip()
    if not coord:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Missing cell_coord."})

    def _run():
        from routers.spreadsheet_routes import _update_spreadsheet_cells_sync
        ps = get_portal_session_by_id(sid, user_id=uid, touch=True) if sid else None
        if sid and (not ps or not ps.get("active")):
            return {"status": "expired", "status_code": 401, "message": "Your session expired. Sign in again to edit."}
        cfg = get_excel_portal_config()
        target_fid = file_id or cfg["target_file_id"]
        update_res = _update_spreadsheet_cells_sync({
            "file_id": target_fid,
            "sheet_name": sheet_name,
            "cells": {coord: val},
            "sync_gdrive": False,
            "session_code": str((ps or {}).get("session_code") or ""),
            "pc_name": str((ps or {}).get("pc_name") or ""),
            "edited_by_user_id": uid,
            "edited_by_name": str(sess.get("display_name") or uid),
            "edited_by_email": str(sess.get("email") or ""),
            "edit_source": "excel_portal_web",
        })
        if update_res.get("status") != "success":
            return update_res
        revs = get_cell_revisions(
            file_id=str(update_res.get("file_id") or target_fid),
            workbook_id=str(update_res.get("workbook_id") or ""),
            sheet_name=str(update_res.get("sheet_name") or sheet_name),
            cell_coord=coord,
            limit=30,
        )
        update_res["cell_revisions"] = revs
        update_res["session"] = ps
        return update_res

    res = await run_in_threadpool(_run)
    if res.get("status") in ("error", "expired"):
        return JSONResponse(status_code=int(res.get("status_code") or 400), content=res)
    return res


@router.get("/api/excel-portal/admin/overview")
async def api_excel_portal_admin_overview(request: Request):
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    base_url = _resolve_public_origin(request)

    def _run():
        from routers.spreadsheet_routes import (
            SPREADSHEETS_STORE,
            _is_restricted_system_workbook,
            _load_spreadsheets_store,
        )
        cfg = get_excel_portal_config()
        active_sessions = list_active_portal_sessions()
        recent_revs = get_cell_revisions(file_id=cfg["target_file_id"], limit=25)
        wbs = list(SPREADSHEETS_STORE.get("workbooks") or (_load_spreadsheets_store() or {}).get("workbooks") or [])
        wb_opts = []
        seen_fids = set()
        for w in wbs:
            if not isinstance(w, dict) or _is_restricted_system_workbook(w):
                continue
            fid = str(w.get("file_id") or "").strip()
            if not fid or fid in seen_fids:
                continue
            seen_fids.add(fid)
            wb_opts.append({
                "file_id": fid,
                "workbook_id": str(w.get("workbook_id") or ""),
                "title": str(w.get("title") or w.get("name") or f"{fid}.xlsx"),
            })
        total_revs = get_total_revision_count()
        return cfg, active_sessions, recent_revs, wb_opts, total_revs

    cfg, active_sessions, recent_revs, wb_opts, total_revs = await run_in_threadpool(_run)
    return {
        "status": "success",
        "shareable_url": f"{base_url}/excel-portal",
        "config": _public_config_payload(cfg),
        "active_sessions": active_sessions,
        "recent_revisions": recent_revs,
        "total_revisions": total_revs,
        "max_revisions_per_cell": MAX_CELL_REVISIONS_PER_CELL,
        "workbooks": wb_opts,
    }


@router.post("/api/excel-portal/admin/clear-history")
async def api_excel_portal_admin_clear_history(request: Request):
    """Admin-only endpoint to clear stored cell revision history in PostgreSQL (all or per file_id)."""
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    target_fid = str(body.get("file_id") or "").strip()
    deleted_count = await run_in_threadpool(lambda: clear_cell_revisions(file_id=target_fid))
    remaining_total = await run_in_threadpool(get_total_revision_count)
    scope_label = f"for {target_fid}" if target_fid else "across all Excel Portal files"
    return {
        "status": "success",
        "file_id": target_fid,
        "deleted_count": deleted_count,
        "total_revisions": remaining_total,
        "message": f"Cleared {deleted_count} revision record{'s' if deleted_count != 1 else ''} {scope_label}.",
    }


@router.post("/api/excel-portal/admin/config")
async def api_excel_portal_admin_save_config(request: Request):
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    updated_by = str(sess.get("email") or sess.get("user_id") or "admin")
    raw_synced = body.get("synced_file_ids")
    synced_arg = raw_synced if isinstance(raw_synced, list) else None
    saved_cfg = await run_in_threadpool(
        lambda: save_excel_portal_config(
            target_file_id=body.get("target_file_id"),
            synced_file_ids=synced_arg,
            sheet_password=body.get("sheet_password"),
            clear_sheet_password=bool(body.get("clear_sheet_password", False)),
            inactivity_timeout_seconds=body.get("inactivity_timeout_seconds"),
            updated_by=updated_by,
        )
    )
    return {
        "status": "success",
        "config": saved_cfg,
        "message": "Excel Access Portal configuration saved.",
    }


@router.post("/api/excel-portal/admin/force-logout")
async def api_excel_portal_admin_force_logout(request: Request):
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    try:
        body = await request.json()
    except Exception:
        body = {}
    sid = str((body or {}).get("session_id") or "").strip()
    pc_name = str((body or {}).get("pc_name") or "").strip()
    closed = await run_in_threadpool(
        lambda: logout_portal_session(session_id=sid, pc_name=pc_name, reason="admin_force_logout")
    )
    return {
        "status": "success",
        "closed_sessions": closed,
        "active_sessions": await run_in_threadpool(list_active_portal_sessions),
    }


@router.get("/api/excel-portal/admin/vba-macro")
async def api_excel_portal_admin_vba_macro(request: Request, file_id: str = ""):
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    base_url = _resolve_public_origin(request)
    cfg = await run_in_threadpool(get_excel_portal_config)
    chosen_fid = str(file_id or cfg["target_file_id"] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()
    vba_src = build_excel_vba_macro_source(base_url, chosen_fid)
    this_wb_src = build_excel_thisworkbook_vba_source()
    return {
        "status": "success",
        "file_id": chosen_fid,
        "shareable_url": f"{base_url}/excel-portal?file_id={chosen_fid}",
        "vba_code": vba_src,
        "this_workbook_vba": this_wb_src,
    }


@router.get("/api/excel-portal/admin/sync-workflow-json")
async def api_excel_portal_admin_sync_workflow_json(request: Request, file_id: str = ""):
    """
    Returns the ready-to-upload Automations Modal / n8n `Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json`
    pre-configured with the active Excel Portal `file_id` and server base URL.
    """
    import copy as _copy
    import json as _json
    import os as _os
    sess = _get_session_user(request)
    if not _is_admin_session(sess):
        return JSONResponse(status_code=403, content={"status": "error", "message": "Admin access required."})
    base_url = _resolve_public_origin(request).rstrip("/")
    cfg = await run_in_threadpool(get_excel_portal_config)
    chosen_fid = str(file_id or cfg["target_file_id"] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()
    wf_path = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json",
    )
    try:
        with open(wf_path, "r", encoding="utf-8") as fh:
            wf_data = _json.load(fh)
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "error", "message": f"Workflow template missing: {exc}"})

    wf_out = _copy.deepcopy(wf_data)
    wf_str = _json.dumps(wf_out, ensure_ascii=False)
    wf_str = wf_str.replace("file_9e592f16f450", chosen_fid)
    wf_str = wf_str.replace("file-9e592f16f450", chosen_fid.replace("_", "-"))
    if base_url and base_url.startswith("http"):
        wf_str = wf_str.replace("https://app.glennardtasico.com", base_url)
    wf_final = _json.loads(wf_str)
    filename = f"Excel_XLSM_TwoWay_Workbook_Sync_{chosen_fid}.json"
    return PlainTextResponse(
        _json.dumps(wf_final, indent=2, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/api/v1/excel-portal/session-check")
async def api_v1_excel_portal_session_check(request: Request):
    """
    Desktop Excel (.xlsm) unlock verification endpoint.
    Requires a valid Internal API Key (`X-API-Key`) or an active portal `session_code`.
    Returns `sheet_password` ONLY when an active, non-expired user login matches this PC/code.
    """
    from routers.internal_api_routes import _verify_internal_api_key
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    pc_name = str(body.get("pc_name") or "").strip()
    session_code = str(body.get("session_code") or "").strip()
    touch_activity = bool(body.get("touch_activity", False))

    key_obj = _verify_internal_api_key(request)
    if not key_obj and not session_code:
        return JSONResponse(
            status_code=401,
            content={"status": "error", "unlocked": False, "message": "Missing valid X-API-Key or active session_code."},
        )

    # Without X-API-Key, only exact session_code lookup is permitted (prevent unauthenticated PC-name guessing)
    lookup_pc = pc_name if key_obj else ""
    res = await run_in_threadpool(
        lambda: check_desktop_excel_unlock(
            pc_name=lookup_pc,
            session_code=session_code,
            touch_activity=touch_activity,
        )
    )
    return res


@router.post("/api/v1/excel-portal/session-logout")
async def api_v1_excel_portal_session_logout(request: Request):
    """
    Called by Desktop Excel (.xlsm) `Workbook_BeforeClose` to immediately sign out the PC's
    Excel Portal session (which also auto-logs out the browser portal on next status poll).
    """
    from routers.internal_api_routes import _verify_internal_api_key
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    pc_name = str(body.get("pc_name") or "").strip()
    session_code = str(body.get("session_code") or "").strip()
    reason = str(body.get("reason") or "excel_closed").strip()

    key_obj = _verify_internal_api_key(request)
    if not key_obj and not session_code:
        return JSONResponse(status_code=401, content={"status": "error", "message": "Missing valid X-API-Key or session_code."})

    closed = await run_in_threadpool(
        lambda: logout_portal_session(
            session_code=session_code,
            pc_name=pc_name if (key_obj and not session_code) else "",
            reason=reason,
        )
    )
    return {
        "status": "success",
        "closed_sessions": closed,
        "reason": reason,
    }


@router.get("/api/v1/excel-portal/pull-snapshot")
async def api_v1_excel_portal_pull_snapshot(request: Request, file_id: str = ""):
    """
    Lightweight TSV workbook snapshot for Desktop Excel (.xlsm) VBA `SyncNow` pull.
    Strictly routes through the Automations Modal JSON workflow (`spreadsheet.sync`)
    so every Desktop Excel pull records a real Execution Log and respects Pause/Delete!
    Format:
      OK\\t<file_id>\\t<title>\\t<workbook_hash>
      SHEET\\t<sheet_name>
      CELL\\t<sheet_name>\\t<coord>\\t<escaped_value>
    """
    from routers.internal_api_routes import _verify_internal_api_key
    key_obj = _verify_internal_api_key(request)
    if not key_obj:
        return PlainTextResponse("ERROR\tUnauthorized", status_code=401)

    base_url = _resolve_public_origin(request)

    def _build_tsv() -> tuple[int, str]:
        from routers.automations_routes import dispatch_spreadsheet_sync_via_automations
        from routers.spreadsheet_routes import _compute_portal_workbook_hash

        cfg = get_excel_portal_config()
        target_q = str(file_id or cfg["target_file_id"] or DEFAULT_EXCEL_PORTAL_FILE_ID).strip()

        def _esc(val: Any) -> str:
            s = "" if val is None else str(val)
            return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "").replace("\n", "\\n")

        dispatch_res = dispatch_spreadsheet_sync_via_automations(
            {
                "action": "pull",
                "file_id": target_q,
                "sync_gdrive": False,
                "edit_source": "excel_desktop",
            },
            base_origin=base_url,
        )
        disp_status = str(dispatch_res.get("status") or "").strip().lower()
        if disp_status in ("paused", "inactive"):
            msg = str(dispatch_res.get("message") or "Excel Sync workflow is paused or not installed in Automations Modal.")
            return 409, f"PAUSED\t{_esc(target_q)}\t{_esc(msg)}\n"
        wh_resp = dispatch_res.get("webhook_response")
        if disp_status != "success" or not isinstance(wh_resp, dict):
            msg = str(dispatch_res.get("message") or "Excel Sync JSON workflow did not return a workbook snapshot.")
            return 502, f"ERROR\t{_esc(target_q)}\t{_esc(msg)}\n"
        if str(wh_resp.get("status") or "").strip().lower() != "success":
            return 200, f"EMPTY\t{_esc(target_q)}\tNotFound\t\n"

        out_fid = str(wh_resp.get("file_id") or target_q)
        out_title = str(wh_resp.get("title") or "")
        sheets_list = wh_resp.get("sheets") if isinstance(wh_resp.get("sheets"), list) else []
        wb_hash = _compute_portal_workbook_hash({"sheets": sheets_list}) or str(wh_resp.get("workbook_hash") or "").strip()

        out_lines = [f"OK\t{_esc(out_fid)}\t{_esc(out_title)}\t{_esc(wb_hash)}"]
        for sh in sheets_list:
            if not isinstance(sh, dict):
                continue
            sname = str(sh.get("name") or "").strip()
            if not sname or sname.lower() == "_gb_syncstate":
                continue
            out_lines.append(f"SHEET\t{_esc(sname)}")
            cells = sh.get("cells") or {}
            if isinstance(cells, dict):
                for coord, raw_v in cells.items():
                    c_str = str(coord or "").strip().upper()
                    if not c_str:
                        continue
                    v_str = "" if raw_v is None else str(raw_v)
                    if v_str == "":
                        continue
                    out_lines.append(f"CELL\t{_esc(sname)}\t{c_str}\t{_esc(v_str)}")
            norm_styles = normalize_cell_styles_map(sh.get("cell_styles") or {})
            wrap_map = {str(k).strip().upper(): True for k, v in (sh.get("wrap_cells") or {}).items() if v}
            all_style_coords = sorted(set(norm_styles.keys()) | set(wrap_map.keys()))
            for c_str in all_style_coords:
                st = dict(norm_styles.get(c_str) or {})
                if wrap_map.get(c_str):
                    st["wrap"] = True
                kv_parts: List[str] = []
                if st.get("b"):
                    kv_parts.append("b=1")
                if st.get("i"):
                    kv_parts.append("i=1")
                if st.get("u"):
                    kv_parts.append("u=1")
                if st.get("wrap"):
                    kv_parts.append("w=1")
                if st.get("fg"):
                    kv_parts.append(f"fg={st['fg']}")
                if st.get("bg"):
                    kv_parts.append(f"bg={st['bg']}")
                if st.get("align") in ("left", "center", "right"):
                    kv_parts.append(f"al={st['align']}")
                has_side_keys = any(k in st for k in ("bt", "br", "bb", "bl"))
                legacy_all = bool(st.get("border")) and not has_side_keys
                bt = bool(st.get("bt")) or legacy_all
                br = bool(st.get("br")) or legacy_all
                bb = bool(st.get("bb")) or legacy_all
                bl = bool(st.get("bl")) or legacy_all
                if bt:
                    kv_parts.append("bt=1")
                if br:
                    kv_parts.append("br=1")
                if bb:
                    kv_parts.append("bb=1")
                if bl:
                    kv_parts.append("bl=1")
                if (bt or br or bb or bl) and st.get("bc"):
                    kv_parts.append(f"bc={st['bc']}")
                if kv_parts:
                    out_lines.append(f"STYLE\t{_esc(sname)}\t{c_str}\t{_esc(';'.join(kv_parts))}")
            for tbl in normalize_tables(sh.get("tables") or []):
                t_name = str(tbl.get("name") or "Table1")
                t_ref = str(tbl.get("ref") or "")
                if not t_ref:
                    continue
                t_hdr = "1" if tbl.get("header_row", True) else "0"
                t_band = "1" if tbl.get("banded_rows", True) else "0"
                t_style = str(tbl.get("style_name") or "TableStyleMedium2")
                out_lines.append(f"TABLE\t{_esc(sname)}\t{_esc(t_name)}\t{_esc(t_ref)}\t{t_hdr}\t{t_band}\t{_esc(t_style)}")
            norm_af = normalize_auto_filter(sh.get("auto_filter"))
            if norm_af and norm_af.get("ref"):
                out_lines.append(f"AUTOFILTER\t{_esc(sname)}\t{_esc(norm_af['ref'])}")
            for dv in normalize_data_validations(sh.get("data_validations") or []):
                sqref = str(dv.get("sqref") or "").strip()
                formula_val = str(dv.get("formula") or "").strip()
                if not formula_val and isinstance(dv.get("options"), list) and dv["options"]:
                    formula_val = ",".join(str(o) for o in dv["options"])
                if sqref and formula_val:
                    out_lines.append(f"DV\t{_esc(sname)}\t{_esc(sqref)}\t{_esc(formula_val)}")
        return 200, "\n".join(out_lines) + "\n"

    status_code, tsv_body = await run_in_threadpool(_build_tsv)
    return PlainTextResponse(tsv_body, status_code=status_code, media_type="text/plain; charset=utf-8")
