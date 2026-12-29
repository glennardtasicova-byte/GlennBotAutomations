import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from core.config import (
    HTTP_SESSION,
    MANILA_TZ,
    _extract_origin_from_request,
)
from routers.email_accounts_routes import (
    COMPOSIO_BASE_URL,
    _composio_execute_tool,
    _extract_email_from_composio_item,
    _get_composio_headers,
    _get_or_create_composio_auth_config_id,
    _is_placeholder_connected_email,
    _load_email_hub_state,
)

router = APIRouter(tags=["Portfolio Visitor Ephemeral Email OAuth"])

PORTFOLIO_VISITOR_ENTITY_PREFIX = "portfolio_visitor_email_"
PORTFOLIO_TOKEN_TTL_SECONDS = 24 * 60 * 60  # 24 hours
PORTFOLIO_SEND_RATE_WINDOW_SECONDS = 10 * 60  # 10 minutes
PORTFOLIO_SEND_RATE_MAX = 5
PORTFOLIO_BATCH_RATE_WINDOW_SECONDS = 15 * 60  # 15 minutes
PORTFOLIO_BATCH_RATE_MAX = 25

_EPHEMERAL_SIGNING_FALLBACK = secrets.token_hex(32)
_PENDING_OAUTH_LOCK = threading.RLock()
_PENDING_VISITOR_OAUTH: Dict[str, Dict[str, Any]] = {}
_RATE_LIMIT_LOCK = threading.RLock()
_SEND_RATE_BUCKETS: Dict[str, List[float]] = {}
_BATCH_RATE_BUCKETS: Dict[str, List[float]] = {}
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _get_portfolio_inquiry_recipient() -> str:
    raw = (os.getenv("PORTFOLIO_INQUIRY_RECIPIENT_EMAIL") or "glennardtasico@gmail.com").strip().lower()
    if "@" not in raw or "." not in raw.split("@")[-1]:
        return "glennardtasico@gmail.com"
    return raw


def _get_token_signing_secret() -> bytes:
    secret = (
        os.getenv("PORTFOLIO_EMAIL_TOKEN_SECRET")
        or os.getenv("SESSION_SECRET")
        or _EPHEMERAL_SIGNING_FALLBACK
    )
    return str(secret).encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(val: str) -> bytes:
    pad = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode((val + pad).encode("ascii"))


def _normalize_provider(raw: str) -> str:
    p = str(raw or "").strip().lower()
    if p in ("gmail", "google", "google_mail"):
        return "gmail"
    if p in ("microsoft", "outlook", "office365", "hotmail", "live"):
        return "microsoft"
    return ""


def _sanitize_callback_origin(raw_origin: str) -> str:
    """
    Validates postMessage target origin against trusted Portfolio / GlennBot origins.
    Returns empty string if invalid or untrusted.
    """
    raw = str(raw_origin or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ""
        origin = f"{parsed.scheme}://{parsed.netloc}"
        host = (parsed.hostname or "").lower()
        extra_allowed = [
            o.strip().lower().rstrip("/")
            for o in (os.getenv("PORTFOLIO_ALLOWED_ORIGINS") or "").split(",")
            if o.strip()
        ]
        if origin.lower() in extra_allowed:
            return origin
        if host in ("localhost", "127.0.0.1"):
            return origin
        if host == "glennardtasico.com" or host.endswith(".glennardtasico.com"):
            return origin
        if host.endswith(".sslip.io") and "2.29.196.54" in host:
            return origin
        if host.endswith(".run.app") or host.endswith(".onrender.com"):
            return origin
        return ""
    except Exception:
        return ""


def sign_portfolio_email_token(
    *,
    connected_account_id: str,
    entity_id: str,
    provider: str,
    email_address: str,
    display_name: str = "",
    ttl_seconds: int = PORTFOLIO_TOKEN_TTL_SECONDS,
) -> Tuple[str, int]:
    clean_p = _normalize_provider(provider)
    clean_cid = str(connected_account_id or "").strip()
    clean_eid = str(entity_id or "").strip()
    if not clean_cid or not clean_eid.startswith(PORTFOLIO_VISITOR_ENTITY_PREFIX) or not clean_p:
        raise ValueError("Invalid visitor session parameters for token signing.")
    now = int(time.time())
    exp = now + max(60, int(ttl_seconds))
    payload = {
        "cid": clean_cid,
        "eid": clean_eid,
        "prv": clean_p,
        "em": str(email_address or "").strip().lower(),
        "dn": str(display_name or "").strip()[:120],
        "iat": now,
        "exp": exp,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(_get_token_signing_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}", exp


def verify_portfolio_email_token(token: str) -> Optional[Dict[str, Any]]:
    raw = str(token or "").strip()
    if not raw or "." not in raw:
        return None
    parts = raw.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts
    try:
        expected_sig = hmac.new(_get_token_signing_secret(), payload_b64.encode("ascii"), hashlib.sha256).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        exp = int(payload.get("exp") or 0)
        if exp <= int(time.time()):
            return None
        cid = str(payload.get("cid") or "").strip()
        eid = str(payload.get("eid") or "").strip()
        prv = _normalize_provider(str(payload.get("prv") or ""))
        if not cid or not eid.startswith(PORTFOLIO_VISITOR_ENTITY_PREFIX) or not prv:
            return None
        return {
            "connected_account_id": cid,
            "entity_id": eid,
            "provider": prv,
            "email_address": str(payload.get("em") or "").strip().lower(),
            "display_name": str(payload.get("dn") or "").strip(),
            "iat": int(payload.get("iat") or 0),
            "exp": exp,
        }
    except Exception:
        return None


def _check_and_record_send_rate_limit(keys: List[str], now_ts: Optional[float] = None) -> Tuple[bool, int]:
    now = float(now_ts if now_ts is not None else time.time())
    cutoff = now - PORTFOLIO_SEND_RATE_WINDOW_SECONDS
    with _RATE_LIMIT_LOCK:
        for k in keys:
            if not k:
                continue
            bucket = [ts for ts in _SEND_RATE_BUCKETS.get(k, []) if ts > cutoff]
            _SEND_RATE_BUCKETS[k] = bucket
            if len(bucket) >= PORTFOLIO_SEND_RATE_MAX:
                retry_after = max(1, int(PORTFOLIO_SEND_RATE_WINDOW_SECONDS - (now - bucket[0])))
                return False, retry_after
        for k in keys:
            if not k:
                continue
            _SEND_RATE_BUCKETS.setdefault(k, []).append(now)
        if len(_SEND_RATE_BUCKETS) > 1000:
            stale_keys = [
                bk for bk, arr in _SEND_RATE_BUCKETS.items()
                if not arr or max(arr) <= cutoff
            ]
            for sk in stale_keys:
                _SEND_RATE_BUCKETS.pop(sk, None)
    return True, 0


def _prune_pending_oauth() -> None:
    now = time.time()
    with _PENDING_OAUTH_LOCK:
        stale = [k for k, v in _PENDING_VISITOR_OAUTH.items() if (now - float(v.get("created_ts") or 0)) > 1800]
        for k in stale:
            _PENDING_VISITOR_OAUTH.pop(k, None)


def _extract_bearer_or_body_token(request: Request, body: Dict[str, Any]) -> str:
    auth_hdr = str(request.headers.get("authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok
    return str(body.get("session_token") or body.get("token") or "").strip()


def _resolve_oauth_base_url(request: Request) -> str:
    try:
        origin = _extract_origin_from_request(request)
        if origin and origin.startswith(("http://", "https://")):
            return origin.rstrip("/")
    except Exception:
        pass
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:3000"
    proto = request.headers.get("x-forwarded-proto") or (
        "https" if any(d in host.lower() for d in ("glennardtasico.com", "sslip.io", "run.app", "onrender.com", "ngrok")) else "http"
    )
    return f"{proto}://{host}".rstrip("/")


def _create_visitor_composio_oauth_link(
    provider: str,
    request: Request,
    callback_origin: str = "",
) -> Dict[str, Any]:
    """
    Creates an isolated Composio Managed OAuth2 popup URL for a Portfolio visitor
    (Gmail or Microsoft Outlook) using GlennBot's server-side COMPOSIO_API_KEY.
    Never saves anything into GlennBot's admin Email Hub or database.
    """
    _load_email_hub_state()
    clean_p = _normalize_provider(provider)
    if not clean_p:
        return {"status": "error", "message": "Unsupported provider. Choose 'gmail' or 'microsoft'."}

    safe_origin = _sanitize_callback_origin(callback_origin)
    entity_id = f"{PORTFOLIO_VISITOR_ENTITY_PREFIX}{clean_p}_{secrets.token_hex(6)}"
    base_url = _resolve_oauth_base_url(request)
    qs = urllib.parse.urlencode(
        {k: v for k, v in {"provider": clean_p, "entity_id": entity_id, "callback_origin": safe_origin}.items() if v}
    )
    callback_url = f"{base_url}/api/public/portfolio-email/oauth/callback?{qs}"

    headers = _get_composio_headers()
    if not headers.get("x-api-key"):
        return {
            "status": "error",
            "message": "Composio credentials are not configured on the GlennBot server.",
        }

    for force_flag in (False, True):
        auth_config_id = _get_or_create_composio_auth_config_id(clean_p, force_lookup=force_flag)
        if not auth_config_id:
            continue
        link_payload = {
            "auth_config_id": auth_config_id,
            "user_id": entity_id,
            "callback_url": callback_url,
        }
        try:
            r = HTTP_SESSION.post(
                f"{COMPOSIO_BASE_URL}/connected_accounts/link",
                headers=headers,
                json=link_payload,
                timeout=20,
            )
            data = r.json() if r.content else {}
            redirect_url = str(data.get("redirect_url") or data.get("redirectUrl") or "").strip()
            conn_id = str(data.get("connected_account_id") or data.get("id") or "").strip()
            if r.status_code in (200, 201) and redirect_url:
                _prune_pending_oauth()
                with _PENDING_OAUTH_LOCK:
                    _PENDING_VISITOR_OAUTH[entity_id] = {
                        "connected_account_id": conn_id,
                        "provider": clean_p,
                        "callback_origin": safe_origin,
                        "created_ts": time.time(),
                    }
                return {
                    "status": "success",
                    "provider": clean_p,
                    "auth_url": redirect_url,
                    "connected_account_id": conn_id,
                    "entity_id": entity_id,
                    "recipient_email": _get_portfolio_inquiry_recipient(),
                }
            err_msg = (data.get("error") or {}).get("message") or data.get("message") or f"HTTP {r.status_code}"
            if force_flag:
                return {"status": "error", "message": f"OAuth initialization failed: {err_msg}"}
        except Exception as exc:
            if force_flag:
                return {"status": "error", "message": f"Failed to initialize {clean_p} OAuth: {exc}"}

    return {
        "status": "error",
        "message": f"Could not resolve Composio OAuth configuration for {clean_p}.",
    }


def _resolve_visitor_connected_account(
    provider: str,
    conn_id: str,
    entity_id: str,
) -> Dict[str, Any]:
    """
    Verifies the newly authorized visitor connection on Composio and resolves
    their real email address and display name without touching GlennBot's admin DB.
    """
    _load_email_hub_state()
    headers = _get_composio_headers()
    clean_p = _normalize_provider(provider)
    clean_cid = str(conn_id or "").strip()
    clean_eid = str(entity_id or "").strip()

    if not clean_eid.startswith(PORTFOLIO_VISITOR_ENTITY_PREFIX):
        return {"status": "error", "message": "Invalid visitor OAuth session scope."}

    item_obj: Optional[Dict[str, Any]] = None
    # Poll briefly (up to 3 quick attempts) for Composio connection to become ACTIVE
    for attempt in range(3):
        if clean_cid:
            try:
                r_single = HTTP_SESSION.get(
                    f"{COMPOSIO_BASE_URL}/connected_accounts/{urllib.parse.quote(clean_cid, safe='')}",
                    headers=headers,
                    timeout=12,
                )
                if r_single.status_code == 200:
                    cand = r_single.json() or {}
                    cand_uid = str(
                        cand.get("user_id") or cand.get("entity_id") or cand.get("clientUniqueUserId") or ""
                    ).strip()
                    if not cand_uid or cand_uid == clean_eid:
                        item_obj = cand
                        if str(cand.get("status") or "").upper() == "ACTIVE":
                            break
            except Exception:
                pass
        if not item_obj or str(item_obj.get("status") or "").upper() != "ACTIVE":
            try:
                r_list = HTTP_SESSION.get(
                    f"{COMPOSIO_BASE_URL}/connected_accounts",
                    headers=headers,
                    params={"user_ids": clean_eid},
                    timeout=12,
                )
                if r_list.status_code == 200:
                    for it in (r_list.json().get("items") or []):
                        uid = str(
                            it.get("user_id") or it.get("entity_id") or it.get("clientUniqueUserId") or ""
                        ).strip()
                        if uid != clean_eid:
                            continue
                        if str(it.get("status") or "").upper() == "ACTIVE":
                            item_obj = it
                            clean_cid = str(it.get("id") or clean_cid).strip()
                            break
                        if not item_obj:
                            item_obj = it
                            clean_cid = str(it.get("id") or clean_cid).strip()
            except Exception:
                pass
        if item_obj and str(item_obj.get("status") or "").upper() == "ACTIVE":
            break
        if attempt < 2:
            time.sleep(0.8)

    if not clean_cid:
        return {"status": "error", "message": "Authorization was cancelled or did not complete."}
    if item_obj and str(item_obj.get("status") or "").upper() in ("FAILED", "EXPIRED"):
        return {"status": "error", "message": "OAuth authorization expired or failed. Please try again."}

    email_addr = ""
    display_name = ""
    if item_obj:
        meta_email, meta_display = _extract_email_from_composio_item(item_obj)
        if meta_email and not _is_placeholder_connected_email(meta_email):
            email_addr = meta_email
            display_name = meta_display

    if not email_addr:
        if clean_p == "gmail":
            prof_res = _composio_execute_tool("GMAIL_GET_PROFILE", clean_cid, clean_eid, {"user_id": "me"})
            data_obj = prof_res.get("data") or {}
            if isinstance(data_obj, dict):
                resp_data = data_obj.get("response_data") or data_obj
                if isinstance(resp_data, dict):
                    email_addr = str(resp_data.get("emailAddress") or resp_data.get("email") or "").strip().lower()
        elif clean_p == "microsoft":
            prof_res = _composio_execute_tool("OUTLOOK_OUTLOOK_GET_PROFILE", clean_cid, clean_eid, {"user_id": "me"})
            data_obj = prof_res.get("data") or {}
            if isinstance(data_obj, dict):
                resp_data = data_obj.get("response_data") or data_obj
                if isinstance(resp_data, dict):
                    email_addr = str(
                        resp_data.get("mail") or resp_data.get("userPrincipalName") or resp_data.get("emailAddress") or ""
                    ).strip().lower()
                    display_name = str(resp_data.get("displayName") or "").strip()

    if not email_addr:
        email_addr = "Verified Gmail Account" if clean_p == "gmail" else "Verified Outlook Account"
    if not display_name:
        display_name = email_addr.split("@")[0] if "@" in email_addr else email_addr

    session_token, expires_at = sign_portfolio_email_token(
        connected_account_id=clean_cid,
        entity_id=clean_eid,
        provider=clean_p,
        email_address=email_addr,
        display_name=display_name,
    )
    return {
        "status": "success",
        "provider": clean_p,
        "email_address": email_addr,
        "display_name": display_name,
        "session_token": session_token,
        "expires_at": expires_at,
        "recipient_email": _get_portfolio_inquiry_recipient(),
    }


@router.post("/api/public/portfolio-email/oauth/start")
async def api_portfolio_email_oauth_start(request: Request):
    """
    Returns a Composio Managed OAuth2 authorization URL for a Portfolio visitor
    (Google Gmail or Microsoft Outlook) using GlennBot's server-side Composio credentials.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    qp = request.query_params
    provider = str(body.get("provider") or qp.get("provider") or "gmail").strip().lower()
    cb_origin = str(body.get("callback_origin") or qp.get("callback_origin") or request.headers.get("origin") or "").strip()
    res = await run_in_threadpool(lambda: _create_visitor_composio_oauth_link(provider, request, callback_origin=cb_origin))
    if res.get("status") == "success":
        return res
    return JSONResponse(res, status_code=400)


@router.get("/api/public/portfolio-email/oauth/redirect", response_class=HTMLResponse)
async def api_portfolio_email_oauth_redirect(request: Request, provider: str = "gmail", callback_origin: str = ""):
    """
    Popup-blocker-safe redirect helper that immediately forwards a newly opened popup
    window to Composio's Google Gmail or Microsoft Outlook OAuth login page.
    """
    clean_p = _normalize_provider(provider)
    label = "Google Gmail" if clean_p == "gmail" else ("Microsoft Outlook" if clean_p == "microsoft" else "Email")
    res = await run_in_threadpool(
        lambda: _create_visitor_composio_oauth_link(provider, request, callback_origin=callback_origin)
    )
    if res.get("status") == "success" and res.get("auth_url"):
        auth_url = str(res["auth_url"])
        safe_url_attr = html.escape(auth_url, quote=True)
        safe_url_js = json.dumps(auth_url).replace("</", "<\\/")
        page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Connecting {html.escape(label)}...</title>
  <style>
    body {{ background:#050b14; color:#e2e8f0; font-family:system-ui,-apple-system,sans-serif; display:flex; align-items:center; justify-content:center; height:100vh; margin:0; text-align:center; }}
    .card {{ background:rgba(15,23,42,0.95); border:1px solid rgba(56,189,248,0.45); border-radius:16px; padding:32px 28px; max-width:400px; box-shadow:0 12px 40px rgba(0,0,0,0.45); }}
    .spinner {{ width:36px; height:36px; border:3px solid rgba(56,189,248,0.2); border-top-color:#38bdf8; border-radius:50%; animation:spin 0.8s linear infinite; margin:0 auto 16px; }}
    @keyframes spin {{ to {{ transform:rotate(360deg); }} }}
    .title {{ color:#38bdf8; font-size:17px; font-weight:700; margin-bottom:8px; }}
    .sub {{ color:#94a3b8; font-size:13px; line-height:1.5; }}
    a {{ color:#38bdf8; font-size:12px; display:inline-block; margin-top:14px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="spinner"></div>
    <div class="title">Connecting {html.escape(label)}...</div>
    <p class="sub">Redirecting you to secure OAuth2 sign-in. Your email session stays isolated in your browser only.</p>
    <a href="{safe_url_attr}">Continue to {html.escape(label)} sign-in</a>
  </div>
  <script>window.location.replace({safe_url_js});</script>
</body>
</html>"""
        return HTMLResponse(content=page)

    err_msg = html.escape(str(res.get("message") or "Could not start email OAuth session."))
    err_page = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8" /><title>Email Sign-In Error</title></head>
<body style="background:#050b14;color:#f87171;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;">
  <div style="padding:28px;border:1px solid rgba(248,113,113,0.45);border-radius:16px;background:#0f172a;max-width:400px;">
    <h3 style="margin:0 0 10px;">Could Not Start {html.escape(label)} Sign-In</h3>
    <p style="color:#cbd5e1;font-size:13px;line-height:1.5;">{err_msg}</p>
  </div>
</body>
</html>"""
    return HTMLResponse(content=err_page, status_code=400)


@router.get("/api/public/portfolio-email/oauth/callback", response_class=HTMLResponse)
@router.get("/api/public/portfolio-email/oauth/callback/", response_class=HTMLResponse)
async def api_portfolio_email_oauth_callback(request: Request):
    """
    OAuth popup callback for Portfolio visitor Gmail/Outlook sign-in.
    Returns a browser-scoped signed session token via window.opener.postMessage
    and NEVER stores the visitor's account inside GlennBot Automations.
    """
    qp = request.query_params
    provider = _normalize_provider(str(qp.get("provider") or "gmail"))
    entity_id = str(qp.get("entity_id") or "").strip()
    conn_id = str(qp.get("connectedAccountId") or qp.get("connected_account_id") or qp.get("connectionId") or "").strip()
    cb_origin = _sanitize_callback_origin(str(qp.get("callback_origin") or ""))

    with _PENDING_OAUTH_LOCK:
        pending = _PENDING_VISITOR_OAUTH.pop(entity_id, None) or {}
    if not conn_id:
        conn_id = str(pending.get("connected_account_id") or "").strip()
    if not provider:
        provider = _normalize_provider(str(pending.get("provider") or "gmail"))
    if not cb_origin:
        cb_origin = _sanitize_callback_origin(str(pending.get("callback_origin") or ""))

    res = await run_in_threadpool(lambda: _resolve_visitor_connected_account(provider, conn_id, entity_id))
    is_ok = res.get("status") == "success"
    target_origin = cb_origin or "https://glennardtasico.com"

    payload_for_opener = {
        "type": "GLENNBOT_PORTFOLIO_EMAIL_OAUTH_DONE",
        "status": res.get("status") or "error",
        "provider": res.get("provider") or provider,
        "email_address": res.get("email_address") or "",
        "display_name": res.get("display_name") or "",
        "session_token": res.get("session_token") or "",
        "expires_at": res.get("expires_at") or 0,
        "recipient_email": res.get("recipient_email") or _get_portfolio_inquiry_recipient(),
        "message": res.get("message") or "",
    }
    payload_js = json.dumps(payload_for_opener).replace("</", "<\\/")
    target_origin_js = json.dumps(target_origin).replace("</", "<\\/")

    title_text = "Email Connected!" if is_ok else "Sign-In Incomplete"
    accent_color = "#34d399" if is_ok else "#f87171"
    body_msg = (
        f"Signed in as <strong>{html.escape(str(res.get('email_address') or ''))}</strong>. "
        "Your session is stored in your browser only. Returning to composer..."
        if is_ok
        else html.escape(str(res.get("message") or "Could not complete sign-in. Please close this window and try again."))
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title_text)}</title>
  <style>
    body {{ background:#050b14; color:#e2e8f0; font-family:system-ui,-apple-system,sans-serif; display:flex; align-items:center; justify-content:center; height:100vh; margin:0; text-align:center; }}
    .card {{ background:rgba(15,23,42,0.95); border:1px solid {accent_color}; border-radius:16px; padding:32px 28px; max-width:410px; box-shadow:0 12px 40px rgba(0,0,0,0.45); }}
    .title {{ color:{accent_color}; font-size:18px; font-weight:700; margin-bottom:10px; }}
    .sub {{ color:#cbd5e1; font-size:13px; line-height:1.55; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="title">{html.escape(title_text)}</div>
    <p class="sub">{body_msg}</p>
  </div>
  <script>
    (function() {{
      var msg = {payload_js};
      var targetOrigin = {target_origin_js};
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.postMessage(msg, targetOrigin);
        }}
      }} catch (e) {{}}
      setTimeout(function() {{ window.close(); }}, {900 if is_ok else 2200});
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=page, status_code=200 if is_ok else 400)


@router.post("/api/public/portfolio-email/status")
async def api_portfolio_email_status(request: Request):
    """
    Validates a browser-cached visitor email session token and checks that its
    ephemeral Composio connection is still active.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    token = _extract_bearer_or_body_token(request, body)
    sess = verify_portfolio_email_token(token)
    if not sess:
        return JSONResponse(
            {"status": "error", "authenticated": False, "message": "Session expired or invalid. Please sign in again."},
            status_code=401,
        )

    def _verify_live():
        _load_email_hub_state()
        headers = _get_composio_headers()
        cid = sess["connected_account_id"]
        try:
            r = HTTP_SESSION.get(
                f"{COMPOSIO_BASE_URL}/connected_accounts/{urllib.parse.quote(cid, safe='')}",
                headers=headers,
                timeout=10,
            )
            if r.status_code == 404:
                return False
            if r.status_code == 200:
                st = str((r.json() or {}).get("status") or "").upper()
                if st in ("FAILED", "EXPIRED"):
                    return False
        except Exception:
            pass
        return True

    still_active = await run_in_threadpool(_verify_live)
    if not still_active:
        return JSONResponse(
            {"status": "error", "authenticated": False, "message": "Your email session is no longer active. Please reconnect."},
            status_code=401,
        )

    return {
        "status": "success",
        "authenticated": True,
        "provider": sess["provider"],
        "email_address": sess["email_address"],
        "display_name": sess["display_name"],
        "expires_at": sess["exp"],
        "recipient_email": _get_portfolio_inquiry_recipient(),
    }


@router.post("/api/public/portfolio-email/send")
async def api_portfolio_email_send(request: Request):
    """
    Sends an inquiry email from the visitor's own authenticated Gmail or Outlook account
    strictly to Glennard's configured inbox (glennardtasico@gmail.com).
    Cannot be used as an open relay to arbitrary recipients.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Invalid JSON request body."}, status_code=400)

    token = _extract_bearer_or_body_token(request, body)
    sess = verify_portfolio_email_token(token)
    if not sess:
        return JSONResponse(
            {"status": "error", "message": "Please sign in with Google or Outlook first to send your email."},
            status_code=401,
        )

    raw_subject = re.sub(r"[\r\n]+", " ", str(body.get("subject") or "")).strip()
    raw_message = str(body.get("body") or body.get("message") or "").strip()
    sender_name = re.sub(r"[\r\n]+", " ", str(body.get("sender_name") or sess.get("display_name") or "")).strip()[:120]
    project_type = re.sub(r"[\r\n]+", " ", str(body.get("project_type") or "")).strip()[:120]
    send_copy_to_self = bool(body.get("send_copy_to_self"))

    if not raw_subject:
        return JSONResponse({"status": "error", "message": "Please enter an email subject."}, status_code=400)
    if not raw_message:
        return JSONResponse({"status": "error", "message": "Please enter your inquiry message."}, status_code=400)
    if len(raw_subject) > 200:
        return JSONResponse({"status": "error", "message": "Subject must be 200 characters or fewer."}, status_code=400)
    if len(raw_message) > 8000:
        return JSONResponse({"status": "error", "message": "Message must be 8,000 characters or fewer."}, status_code=400)

    client_ip = (
        str(request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    allowed, retry_after = _check_and_record_send_rate_limit([f"eid:{sess['entity_id']}", f"ip:{client_ip}"])
    if not allowed:
        return JSONResponse(
            {
                "status": "error",
                "message": f"Rate limit reached. Please wait {retry_after} seconds before sending another inquiry.",
            },
            status_code=429,
        )

    recipient_email = _get_portfolio_inquiry_recipient()
    meta_lines = []
    if sender_name:
        meta_lines.append(f"From: {sender_name} ({sess['email_address']})")
    if project_type:
        meta_lines.append(f"Project Type: {project_type}")
    meta_lines.append(f"Sent via: Glennard Tasico Portfolio Inquiry Composer ({sess['provider'].upper()} OAuth)")
    meta_lines.append(f"Timestamp (Manila): {datetime.now(MANILA_TZ).strftime('%Y-%m-%d %I:%M %p PHT')}")
    composed_body = raw_message + "\n\n---\n" + "\n".join(meta_lines)

    cc_self = (
        [sess["email_address"]]
        if (send_copy_to_self and "@" in sess["email_address"] and sess["email_address"] != recipient_email)
        else []
    )

    def _dispatch_email() -> Dict[str, Any]:
        _load_email_hub_state()
        prv = sess["provider"]
        cid = sess["connected_account_id"]
        eid = sess["entity_id"]
        if prv == "gmail":
            tool_args: Dict[str, Any] = {
                "user_id": "me",
                "recipient_email": recipient_email,
                "subject": raw_subject,
                "body": composed_body,
                "is_html": False,
            }
            if cc_self:
                tool_args["cc"] = cc_self
            return _composio_execute_tool("GMAIL_SEND_EMAIL", cid, eid, tool_args)
        tool_args = {
            "user_id": "me",
            "to_email": recipient_email,
            "subject": raw_subject,
            "body": composed_body,
            "is_html": False,
        }
        if cc_self:
            tool_args["cc_emails"] = cc_self
        return _composio_execute_tool("OUTLOOK_OUTLOOK_SEND_EMAIL", cid, eid, tool_args)

    res = await run_in_threadpool(_dispatch_email)
    if not res.get("successful", True) or res.get("error"):
        err_detail = str(res.get("error") or "Failed to send email via provider.")
        return JSONResponse(
            {"status": "error", "message": f"Email delivery failed: {err_detail}"},
            status_code=400,
        )

    return {
        "status": "success",
        "message": f"Your email was sent to {recipient_email} from {sess['email_address']}.",
        "provider": sess["provider"],
        "from_email": sess["email_address"],
        "to_email": recipient_email,
    }


def _check_and_record_batch_rate_limit(keys: List[str], now_ts: Optional[float] = None) -> Tuple[bool, int]:
    now = float(now_ts if now_ts is not None else time.time())
    cutoff = now - PORTFOLIO_BATCH_RATE_WINDOW_SECONDS
    with _RATE_LIMIT_LOCK:
        for k in keys:
            if not k:
                continue
            bucket = [ts for ts in _BATCH_RATE_BUCKETS.get(k, []) if ts > cutoff]
            _BATCH_RATE_BUCKETS[k] = bucket
            if len(bucket) >= PORTFOLIO_BATCH_RATE_MAX:
                retry_after = max(1, int(PORTFOLIO_BATCH_RATE_WINDOW_SECONDS - (now - bucket[0])))
                return False, retry_after
        for k in keys:
            if not k:
                continue
            _BATCH_RATE_BUCKETS.setdefault(k, []).append(now)
        if len(_BATCH_RATE_BUCKETS) > 1000:
            stale_keys = [
                bk for bk, arr in _BATCH_RATE_BUCKETS.items()
                if not arr or max(arr) <= cutoff
            ]
            for sk in stale_keys:
                _BATCH_RATE_BUCKETS.pop(sk, None)
    return True, 0


def send_email_via_visitor_token_sync(
    token: str,
    to_email: str,
    subject: str,
    body_text: str,
    cc_list: Optional[List[str]] = None,
    extra_recipients: Optional[List[str]] = None,
    client_ip: str = "",
) -> Tuple[int, Dict[str, Any]]:
    """
    Validates an HMAC-signed browser-only visitor OAuth token (Google Gmail or Microsoft Outlook)
    and dispatches a personalized SYS-03 outreach email strictly from the visitor's own authenticated inbox.
    Never accesses or falls back to GlennBot's admin email accounts.
    """
    sess = verify_portfolio_email_token(token)
    if not sess:
        return 401, {
            "status": "error",
            "message": "Your Gmail/Outlook OAuth session has expired or is invalid. Please reconnect your email account.",
        }

    clean_to = str(to_email or "").strip()
    if not clean_to or not _EMAIL_RE.match(clean_to):
        return 400, {"status": "error", "message": "A valid recipient email address is required."}

    clean_subject = re.sub(r"[\r\n]+", " ", str(subject or "")).strip() or "(No Subject)"
    clean_body = str(body_text or "").strip()
    if not clean_body:
        return 400, {"status": "error", "message": "Email message body cannot be empty."}
    if len(clean_subject) > 200:
        return 400, {"status": "error", "message": "Subject must be 200 characters or fewer."}
    if len(clean_body) > 12000:
        return 400, {"status": "error", "message": "Message body must be 12,000 characters or fewer."}

    rl_keys = [f"batch_eid:{sess['entity_id']}"]
    if client_ip:
        rl_keys.append(f"batch_ip:{client_ip}")
    allowed, retry_after = _check_and_record_batch_rate_limit(rl_keys)
    if not allowed:
        return 429, {
            "status": "error",
            "message": f"Batch demo rate limit reached ({PORTFOLIO_BATCH_RATE_MAX} emails / 15 min). Please wait {retry_after}s.",
        }

    _load_email_hub_state()
    prv = sess["provider"]
    cid = sess["connected_account_id"]
    eid = sess["entity_id"]
    clean_cc = [c.strip() for c in (cc_list or []) if c and _EMAIL_RE.match(c.strip())]
    clean_extra = [e.strip() for e in (extra_recipients or []) if e and _EMAIL_RE.match(e.strip())]

    if prv == "gmail":
        tool_args: Dict[str, Any] = {
            "user_id": "me",
            "recipient_email": clean_to,
            "subject": clean_subject,
            "body": clean_body,
            "is_html": False,
        }
        if clean_extra:
            tool_args["extra_recipients"] = clean_extra
        if clean_cc:
            tool_args["cc"] = clean_cc
        res = _composio_execute_tool("GMAIL_SEND_EMAIL", cid, eid, tool_args)
    else:
        tool_args = {
            "user_id": "me",
            "to_email": clean_to,
            "subject": clean_subject,
            "body": clean_body,
            "is_html": False,
        }
        if clean_cc or clean_extra:
            tool_args["cc_emails"] = clean_extra + clean_cc
        res = _composio_execute_tool("OUTLOOK_OUTLOOK_SEND_EMAIL", cid, eid, tool_args)

    if not res.get("successful", True) or res.get("error"):
        err_detail = str(res.get("error") or "Failed to send email via connected account.")
        return 400, {"status": "error", "message": f"Email delivery failed: {err_detail}"}

    return 200, {
        "status": "success",
        "message": f"Sent to {clean_to} from {sess['email_address']} ({prv}).",
        "provider": prv,
        "from_email": sess["email_address"],
        "to_email": clean_to,
        "sender_mode": "visitor_oauth",
    }


@router.post("/api/public/portfolio-email/batch-send")
async def api_portfolio_email_batch_send(request: Request):
    """
    Triggers the generic `email.batch` automation event strictly through active JSON workflows
    (Automations Modal and/or Internal API n8n webhooks).
    STRICT PURE-JSON RULE: Never sends emails directly in Python when no active/enabled
    `email.batch` workflow JSON exists!
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "Invalid JSON request body."}, status_code=400)

    token = _extract_bearer_or_body_token(request, body)
    sess = verify_portfolio_email_token(token)
    if not sess:
        return JSONResponse(
            {
                "status": "error",
                "message": "Your Gmail/Outlook OAuth session has expired or is invalid. Please reconnect your email account.",
            },
            status_code=401,
        )

    to_email = str(body.get("to") or body.get("recipient_email") or body.get("email") or body.get("emailAddress") or "").strip()
    if not to_email or not _EMAIL_RE.match(to_email):
        return JSONResponse({"status": "error", "message": "A valid recipient email address is required."}, status_code=400)
    subject = str(body.get("subject") or body.get("personalizedSubject") or "").strip()
    body_text = str(body.get("body") or body.get("message") or body.get("personalizedMessage") or "").strip()
    if not body_text:
        return JSONResponse({"status": "error", "message": "Email message body cannot be empty."}, status_code=400)

    event_payload = {
        "actionMode": str(body.get("actionMode") or "send_and_mark_done").strip(),
        "composedMessageRaw": str(body.get("composedMessageRaw") or body_text).strip(),
        "subjectTemplate": str(body.get("subjectTemplate") or subject or "Custom Outreach Message").strip(),
        "personalizedSubject": subject or "Custom Outreach Message",
        "personalizedMessage": body_text,
        "firstName": str(body.get("firstName") or body.get("first_name") or "").strip(),
        "middleName": str(body.get("middleName") or body.get("middle_name") or "").strip(),
        "lastName": str(body.get("lastName") or body.get("last_name") or "").strip(),
        "companyName": str(body.get("companyName") or body.get("company_name") or "").strip(),
        "emailAddress": to_email,
        "contactNumber": str(body.get("contactNumber") or body.get("contact_number") or "").strip(),
        "batchRowKey": str(body.get("batchRowKey") or body.get("batch_row_key") or f"batch_row_{to_email}").strip(),
        "visitorSessionToken": token,
        "visitor_session_token": token,
    }

    def _dispatch_batch_via_json_only():
        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_sync
        from routers.automations_routes import _execute_active_dashboard_automations_for_event

        n8n_res = _dispatch_outbound_n8n_webhook_sync("email.batch", event_payload)
        canvas_res = _execute_active_dashboard_automations_for_event("email.batch", event_payload, wait_for_completion=True)
        n8n_ok = bool(isinstance(n8n_res, dict) and n8n_res.get("dispatched"))
        canvas_ok = bool(isinstance(canvas_res, list) and len(canvas_res) > 0)
        return n8n_ok, canvas_ok, n8n_res, canvas_res

    n8n_ok, canvas_ok, n8n_res, canvas_res = await run_in_threadpool(_dispatch_batch_via_json_only)
    if not n8n_ok and not canvas_ok:
        return JSONResponse(
            {
                "status": "inactive",
                "dispatched_to_n8n": False,
                "canvas_executed": False,
                "message": "No active Batch Email (email.batch) JSON workflow is enabled in Automations Modal or Internal API (n8n). Upload and activate a workflow JSON first.",
            },
            status_code=409,
        )
    return {
        "status": "success",
        "dispatched_to_n8n": n8n_ok,
        "canvas_executed": canvas_ok,
        "provider": sess["provider"],
        "from_email": sess["email_address"],
        "to_email": to_email,
        "n8n_result": n8n_res,
        "canvas_results": canvas_res,
        "message": f"Triggered active 'email.batch' workflow JSON for {to_email}!",
    }


@router.post("/api/public/portfolio-email/disconnect")
async def api_portfolio_email_disconnect(request: Request):
    """
    Revokes and deletes the visitor's ephemeral Composio connection so zero
    visitor email credentials remain linked on Composio after they sign out.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    token = _extract_bearer_or_body_token(request, body)
    sess = verify_portfolio_email_token(token)
    if not sess:
        return {"status": "success", "disconnected": True, "message": "Session cleared."}

    def _revoke_ephemeral():
        _load_email_hub_state()
        headers = _get_composio_headers()
        cid = sess["connected_account_id"]
        try:
            HTTP_SESSION.delete(
                f"{COMPOSIO_BASE_URL}/connected_accounts/{urllib.parse.quote(cid, safe='')}",
                headers=headers,
                timeout=12,
            )
        except Exception:
            pass

    await run_in_threadpool(_revoke_ephemeral)
    return {
        "status": "success",
        "disconnected": True,
        "provider": sess["provider"],
        "message": "Your email account has been disconnected and cleared.",
    }
