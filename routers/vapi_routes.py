import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.config import HTTP_SESSION, get_dynamic_base_url
from routers.settings_rbac_routes import _get_authenticated_dashboard_session

router = APIRouter()

_VAPI_CALL_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,80}$")
_VAPI_ASSISTANT_CACHE: Dict[str, Any] = {
    "assistant_id": "",
    "fetched_at": 0.0,
    "data": None,
}
_VAPI_ASSISTANT_CACHE_BY_TRACK: Dict[str, Dict[str, Any]] = {}
_VAPI_ASSISTANT_CACHE_TTL_SEC = 120.0


def _normalize_vapi_track(track: Any) -> str:
    raw = str(track or "sys05").strip().lower()
    if raw in ("live_audit", "live-audit", "audit", "cta", "interview", "client", "v2"):
        return "live_audit"
    return "sys05"


def _get_vapi_env_config() -> Dict[str, str]:
    """Read VAPI credentials strictly from environment variables (never hardcoded)."""
    base_url = str(os.getenv("VAPI_BASE_URL") or "https://api.vapi.ai").strip().rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        base_url = "https://api.vapi.ai"
    return {
        "base_url": base_url,
        "private_key": str(os.getenv("VAPI_PRIVATE_KEY") or "").strip(),
        "public_key": str(os.getenv("VAPI_PUBLIC_KEY") or "").strip(),
        "assistant_id": str(os.getenv("VAPI_ASSISTANT_ID") or "").strip(),
        "live_audit_private_key": str(os.getenv("VAPI_LIVE_AUDIT_PRIVATE_KEY") or "").strip(),
        "live_audit_public_key": str(os.getenv("VAPI_LIVE_AUDIT_PUBLIC_KEY") or "").strip(),
        "live_audit_assistant_id": str(os.getenv("VAPI_LIVE_AUDIT_ASSISTANT_ID") or "").strip(),
    }


def _get_vapi_track_config(track: str = "sys05") -> Dict[str, Any]:
    """Resolve active VAPI credentials and metadata for either SYS-05 Demo or Live Client Audit."""
    env = _get_vapi_env_config()
    norm_track = _normalize_vapi_track(track)
    if norm_track == "live_audit":
        has_ded_priv = bool(env["live_audit_private_key"])
        has_ded_pub = bool(env["live_audit_public_key"])
        has_ded_asst = bool(env["live_audit_assistant_id"])
        return {
            "track": "live_audit",
            "label": "Live Client Audit (Initial Interview)",
            "workbook_name": "Appointment v2.xlsx",
            "host_email": "glennardtasico@gmail.com",
            "base_url": env["base_url"],
            "private_key": env["live_audit_private_key"] or env["private_key"],
            "public_key": env["live_audit_public_key"] or env["public_key"],
            "assistant_id": env["live_audit_assistant_id"] or env["assistant_id"],
            "dedicated_private_key": has_ded_priv,
            "dedicated_public_key": has_ded_pub,
            "dedicated_assistant_id": has_ded_asst,
            "dedicated_configured": bool(has_ded_priv and has_ded_pub and has_ded_asst),
            "env_names": {
                "private_key": "VAPI_LIVE_AUDIT_PRIVATE_KEY",
                "public_key": "VAPI_LIVE_AUDIT_PUBLIC_KEY",
                "assistant_id": "VAPI_LIVE_AUDIT_ASSISTANT_ID",
            },
        }
    return {
        "track": "sys05",
        "label": "SYS-05 Demo Showcase",
        "workbook_name": "Appointment.xlsx",
        "host_email": "glennard.tasico.va@gmail.com",
        "base_url": env["base_url"],
        "private_key": env["private_key"],
        "public_key": env["public_key"],
        "assistant_id": env["assistant_id"],
        "dedicated_private_key": bool(env["private_key"]),
        "dedicated_public_key": bool(env["public_key"]),
        "dedicated_assistant_id": bool(env["assistant_id"]),
        "dedicated_configured": bool(env["private_key"] and env["public_key"] and env["assistant_id"]),
        "env_names": {
            "private_key": "VAPI_PRIVATE_KEY",
            "public_key": "VAPI_PUBLIC_KEY",
            "assistant_id": "VAPI_ASSISTANT_ID",
        },
    }


def _is_valid_vapi_call_id(call_id: str) -> bool:
    return bool(call_id and _VAPI_CALL_ID_RE.match(str(call_id).strip()))


def _sanitize_recording_url(url: Any) -> str:
    """Only allow safe https:// recording URLs (blocks javascript:, http://, data:, etc.)."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        return ""
    try:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            return ""
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return ""
        return raw
    except Exception:
        return ""


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw)
    except Exception:
        return None


def _compute_duration_seconds(
    started_at: Any,
    ended_at: Any,
    raw_duration: Any = None,
) -> Optional[int]:
    if raw_duration is not None and raw_duration != "":
        try:
            val = float(raw_duration)
            if val >= 0:
                return int(round(val))
        except Exception:
            pass
    dt_start = _parse_iso_datetime(started_at)
    dt_end = _parse_iso_datetime(ended_at)
    if dt_start and dt_end:
        delta = (dt_end - dt_start).total_seconds()
        if delta >= 0:
            return int(round(delta))
    return None


def _extract_safe_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        if num < 0:
            return 0.0
        return round(num, 6)
    except Exception:
        return None


def _normalize_vapi_messages(raw_call: Dict[str, Any]) -> List[Dict[str, Any]]:
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    raw_messages = artifact.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raw_messages = raw_call.get("messages")

    normalized: List[Dict[str, Any]] = []
    if isinstance(raw_messages, list):
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            if role in ("system", "tool_calls", "tool_call_result", "tool"):
                continue
            text = str(item.get("message") or item.get("content") or "").strip()
            if not text:
                continue
            speaker = "assistant" if role in ("assistant", "bot", "ai") else "user"
            normalized.append({
                "role": speaker,
                "message": text,
                "seconds_from_start": _extract_safe_float(item.get("secondsFromStart")),
                "time": item.get("time"),
            })

    if not normalized:
        transcript = str(artifact.get("transcript") or raw_call.get("transcript") or "").strip()
        if transcript:
            for line in transcript.splitlines():
                clean_line = line.strip()
                if not clean_line:
                    continue
                lower = clean_line.lower()
                if lower.startswith("ai:") or lower.startswith("assistant:") or lower.startswith("bot:"):
                    normalized.append({
                        "role": "assistant",
                        "message": clean_line.split(":", 1)[1].strip(),
                        "seconds_from_start": None,
                        "time": None,
                    })
                elif lower.startswith("user:") or lower.startswith("caller:") or lower.startswith("customer:"):
                    normalized.append({
                        "role": "user",
                        "message": clean_line.split(":", 1)[1].strip(),
                        "seconds_from_start": None,
                        "time": None,
                    })
                else:
                    normalized.append({
                        "role": "transcript",
                        "message": clean_line,
                        "seconds_from_start": None,
                        "time": None,
                    })
    return normalized


def _normalize_vapi_call_summary(raw_call: Dict[str, Any]) -> Dict[str, Any]:
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    analysis = raw_call.get("analysis") if isinstance(raw_call.get("analysis"), dict) else {}
    customer = raw_call.get("customer") if isinstance(raw_call.get("customer"), dict) else {}
    assistant_obj = raw_call.get("assistant") if isinstance(raw_call.get("assistant"), dict) else {}

    started_at = str(raw_call.get("startedAt") or raw_call.get("createdAt") or "").strip()
    ended_at = str(raw_call.get("endedAt") or "").strip()
    created_at = str(raw_call.get("createdAt") or started_at).strip()
    duration_seconds = _compute_duration_seconds(
        started_at,
        ended_at,
        raw_call.get("durationSeconds") if "durationSeconds" in raw_call else raw_call.get("duration"),
    )

    recording_url = _sanitize_recording_url(
        artifact.get("recordingUrl") or raw_call.get("recordingUrl")
    )
    stereo_recording_url = _sanitize_recording_url(
        artifact.get("stereoRecordingUrl") or raw_call.get("stereoRecordingUrl")
    )

    transcript_text = str(artifact.get("transcript") or raw_call.get("transcript") or "").strip()
    summary_text = str(analysis.get("summary") or raw_call.get("summary") or "").strip()
    preview_source = summary_text or transcript_text
    transcript_preview = (preview_source[:180] + "...") if len(preview_source) > 180 else preview_source

    status = str(raw_call.get("status") or "unknown").strip().lower()
    ended_reason = str(raw_call.get("endedReason") or "").strip()
    call_type = str(raw_call.get("type") or "webCall").strip()

    return {
        "id": str(raw_call.get("id") or "").strip(),
        "type": call_type,
        "status": status,
        "ended_reason": ended_reason,
        "started_at": started_at,
        "ended_at": ended_at,
        "created_at": created_at,
        "duration_seconds": duration_seconds,
        "cost": _extract_safe_float(raw_call.get("cost")),
        "assistant_id": str(raw_call.get("assistantId") or assistant_obj.get("id") or "").strip(),
        "assistant_name": str(assistant_obj.get("name") or "").strip(),
        "customer_number": str(customer.get("number") or "").strip(),
        "customer_name": str(customer.get("name") or "").strip(),
        "summary": summary_text,
        "transcript_preview": transcript_preview,
        "has_recording": bool(recording_url or stereo_recording_url),
        "recording_url": recording_url,
        "stereo_recording_url": stereo_recording_url,
    }


_STD_EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9.-]{1,253}\.[a-zA-Z]{2,12})\b")
_STRICT_EMAIL_RE = re.compile(r"^[a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,12}$")
_PHONE_CANDIDATE_RE = re.compile(r"(?:\+?\d[\d\s().-]{7,18}\d)")

_COMMON_EMAIL_DOMAIN_FIXES = {
    "gmail": "gmail.com",
    "g mail": "gmail.com",
    "g-mail": "gmail.com",
    "gee mail": "gmail.com",
    "jimail": "gmail.com",
    "gmail com": "gmail.com",
    "gmail.con": "gmail.com",
    "gmail.co": "gmail.com",
    "yahoo": "yahoo.com",
    "yahoo com": "yahoo.com",
    "yahoo.con": "yahoo.com",
    "outlook": "outlook.com",
    "outlook com": "outlook.com",
    "hotmail": "hotmail.com",
    "hotmail com": "hotmail.com",
    "icloud": "icloud.com",
    "icloud com": "icloud.com",
    "protonmail": "protonmail.com",
    "proton": "proton.me",
}

_SPOKEN_DIGIT_WORDS = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}

_SPOKEN_EMAIL_LOCAL_STOPWORDS = {
    # English conversational words
    "is", "are", "was", "were", "my", "our", "your", "his", "her", "their", "email", "e-mail",
    "mail", "address", "contact", "it", "its", "thats", "that", "this", "here", "to", "for",
    "send", "via", "from", "into", "the", "a", "an", "use", "like", "as", "in", "at", "or", "and",
    "yes", "yeah", "yep", "ok", "okay", "sure", "correct", "right", "please", "pls", "kindly",
    "just", "confirm", "spelled", "spell", "letter", "letters", "number", "numbers", "with", "on", "of",
    # Tagalog / Taglish particles & connectors commonly spoken right before an email
    "ay", "na", "sa", "ng", "ni", "si", "ang", "mga", "yung", "ung", "yong", "iyon", "yun",
    "ito", "eto", "iyan", "yan", "po", "ho", "ba", "nga", "lang", "lamang", "daw", "raw",
    "naman", "kasi", "tapos", "saka", "para", "tama", "sige", "oo", "opo", "ko", "akin",
    "mo", "iyo", "niya", "siya", "namin", "natin", "kayo", "ka", "ako", "din", "rin", "pa",
    "gamitin", "ipadala", "i-send", "mag-email", "pwede", "puwede", "may", "meron",
}

_TAGALOG_PREFIX_PARTICLES = ("na", "ay", "sa", "ng", "ni", "si", "po", "ko", "mo")


def _phonetic_email_key(email_addr: str) -> str:
    """
    Phonetic normalization key tailored for English & Filipino/Tagalog STT confusions
    (e.g. double letters nn/n, ll/l, c/k, f/p, v/b, z/s -> 'glenardtasiko' == 'glennardtasico').
    """
    em = str(email_addr or "").strip().lower()
    if "@" not in em:
        return ""
    local, domain = em.split("@", 1)
    # Collapse common phonetic equivalents in local part
    key = re.sub(r"[^a-z0-9]", "", local)
    key = key.replace("ph", "p").replace("ck", "k").replace("qu", "k")
    key = key.replace("c", "k").replace("q", "k").replace("f", "p").replace("v", "b").replace("z", "s")
    # Collapse repeated adjacent letters (nn -> n, ll -> l, tt -> t, ss -> s)
    key = re.sub(r"([a-z])\1+", r"\1", key)
    return f"{key}@{domain}"


def _collect_known_canonical_emails() -> Dict[str, str]:
    """
    Collects known authoritative email addresses from Script.xlsx, Admin env config,
    and Contacts CRM (read-only, fast, never raises) so STT typos like
    'glenardtasiko@gmail.com' auto-correct to 'glennardtasico@gmail.com'.
    Returns mapping: lowercase_email -> source_label.
    """
    known: Dict[str, str] = {}

    def _register(text_val: str, source_label: str) -> None:
        for m in _STD_EMAIL_RE.finditer(str(text_val or "")):
            em = m.group(1).strip().lower()
            if _STRICT_EMAIL_RE.match(em) and em not in known:
                known[em] = source_label

    # 1. Live Script.xlsx rows (primary business knowledge base)
    try:
        for row in _load_live_script_xlsx_rows():
            _register(row.get("keywords") or "", "Script.xlsx")
            _register(row.get("answer") or "", "Script.xlsx")
    except Exception:
        pass

    # 2. Admin / SMTP configured emails from environment
    for env_key in ("ADMIN_EMAIL", "SMTP_USER", "SMTP_FROM", "BUSINESS_EMAIL"):
        val = str(os.getenv(env_key) or "").strip()
        if val:
            _register(val, "Workspace")

    # 3. Contacts CRM (read-only)
    try:
        from routers.contacts_routes import _load_contacts_store

        cstore = _load_contacts_store() or {}
        for item in (cstore.get("contacts") or []):
            if isinstance(item, dict) and item.get("email"):
                _register(str(item.get("email")), "Contacts")
    except Exception:
        pass

    return known


def _match_canonical_email(candidate: str, known_emails: Dict[str, str]) -> Optional[Dict[str, str]]:
    """
    Matches an extracted email against known canonical emails using exact match,
    phonetic key match, or high-similarity same-domain fuzzy match.
    """
    cand = str(candidate or "").strip().lower()
    if not cand or "@" not in cand or not known_emails:
        return None
    if cand in known_emails:
        return {"email": cand, "source": known_emails[cand], "corrected": False}

    cand_local, cand_dom = cand.split("@", 1)
    cand_phon = _phonetic_email_key(cand)

    best_match = None
    best_score = 0.0
    for known_em, src in known_emails.items():
        if "@" not in known_em:
            continue
        k_local, k_dom = known_em.split("@", 1)
        if k_dom != cand_dom:
            continue
        # 1. Exact phonetic match (e.g. glenardtasiko == glennardtasico)
        if cand_phon and _phonetic_email_key(known_em) == cand_phon:
            return {"email": known_em, "source": src, "corrected": True}
        # 2. Strip accidental Tagalog particle prefix ("naglenardtasiko" / "ayglennardtasiko")
        for pref in _TAGALOG_PREFIX_PARTICLES:
            if cand_local.startswith(pref) and len(cand_local) - len(pref) >= 5:
                stripped = f"{cand_local[len(pref):]}@{cand_dom}"
                if stripped == known_em or _phonetic_email_key(stripped) == _phonetic_email_key(known_em):
                    return {"email": known_em, "source": src, "corrected": True}
        # 3. High edit-similarity on same domain (only for reasonably long usernames >= 7 chars)
        if len(cand_local) >= 7 and len(k_local) >= 7:
            ratio = SequenceMatcher(None, cand_local, k_local).ratio()
            if ratio >= 0.85 and ratio > best_score:
                best_score = ratio
                best_match = {"email": known_em, "source": src, "corrected": True}

    return best_match


def _clean_spoken_email_candidate(raw_local: str, raw_domain: str) -> str:
    local = str(raw_local or "").lower().strip()
    domain = str(raw_domain or "").lower().strip()
    if not local or not domain:
        return ""

    # Normalize spoken punctuation inside local part
    local = re.sub(r"\b(underscore|under score)\b", "_", local)
    local = re.sub(r"\b(dash|hyphen|minus)\b", "-", local)
    local = re.sub(r"\b(dot|period|point)\b", ".", local)

    # Convert spoken digit words (e.g., "four three two one") into digits when part of email local
    tokens = [t for t in re.split(r"[\s,;/]+", local) if t]
    # Keep trailing relevant tokens (drop leading conversational filler words)
    trimmed_tokens: List[str] = []
    for tok in reversed(tokens):
        if tok in (".", "_", "-"):
            trimmed_tokens.append(tok)
            continue
        clean_tok = tok.strip(",!?;:\"'()[]")
        if not clean_tok:
            continue
        if clean_tok in _SPOKEN_EMAIL_LOCAL_STOPWORDS and trimmed_tokens:
            break
        if clean_tok in _SPOKEN_EMAIL_LOCAL_STOPWORDS and not trimmed_tokens:
            continue
        mapped = _SPOKEN_DIGIT_WORDS.get(clean_tok, clean_tok)
        trimmed_tokens.append(mapped)
        if len(trimmed_tokens) >= 24:
            break
    trimmed_tokens.reverse()
    if not trimmed_tokens:
        return ""

    # Collapse hyphenated/spaced spelled-out letters like "d-a-r-r-e-n" -> "darren"
    joined_local = ""
    for tok in trimmed_tokens:
        if re.fullmatch(r"[a-z0-9](?:-[a-z0-9]){2,}", tok):
            tok = tok.replace("-", "")
        joined_local += tok

    joined_local = re.sub(r"[^a-z0-9._%+-]", "", joined_local)
    joined_local = re.sub(r"\.{2,}", ".", joined_local).strip(".")
    if not joined_local or len(joined_local) > 64:
        return ""

    # Normalize spoken domain part
    domain = re.sub(r"\b(dot|period|point)\b", ".", domain)
    domain = re.sub(r"\s*\.\s*", ".", domain)
    domain = re.sub(r"[,!?;:\"'()\[\]]+", " ", domain).strip()
    domain_compact = re.sub(r"\s+", " ", domain).strip()
    first_two = " ".join(domain_compact.split()[:2])
    first_one = domain_compact.split()[0] if domain_compact.split() else ""
    if first_two in _COMMON_EMAIL_DOMAIN_FIXES:
        clean_domain = _COMMON_EMAIL_DOMAIN_FIXES[first_two]
    elif first_one in _COMMON_EMAIL_DOMAIN_FIXES:
        clean_domain = _COMMON_EMAIL_DOMAIN_FIXES[first_one]
    else:
        d_no_space = re.sub(r"\bg\s*mail\b", "gmail", domain_compact)
        m_dom = re.search(r"([a-z0-9-]+(?:\.[a-z0-9-]+)+)", d_no_space)
        clean_domain = m_dom.group(1) if m_dom else ""

    if clean_domain.endswith(".con"):
        clean_domain = clean_domain[:-4] + ".com"

    candidate = f"{joined_local}@{clean_domain}".lower()
    if _STRICT_EMAIL_RE.match(candidate):
        return candidate
    return ""


def _extract_normalized_emails_from_text(text: str) -> List[Dict[str, Any]]:
    """
    Extracts both literal emails and STT-garbled spoken emails (e.g.
    'd a r r e n 4 3 2 1 at g mail dot com') from call transcripts
    without gluing preceding Tagalog/English words onto already-valid emails.
    """
    raw = str(text or "")
    if not raw.strip():
        return []

    found: Dict[str, Dict[str, Any]] = {}

    def _add(email_val: str, source_snippet: str, was_reconstructed: bool) -> None:
        em = str(email_val or "").strip().lower()
        if not _STRICT_EMAIL_RE.match(em):
            return
        if em not in found:
            found[em] = {
                "email": em,
                "raw_match": source_snippet.strip()[:140],
                "reconstructed": bool(was_reconstructed),
            }
        elif not was_reconstructed:
            found[em]["reconstructed"] = False

    # 1. Standard literal email addresses (with common .con typo fix)
    literal_spans: List[tuple] = []
    for m in _STD_EMAIL_RE.finditer(raw):
        literal_spans.append((m.start(), m.end()))
        matched = m.group(1)
        fixed = matched.lower()
        was_fixed = False
        if fixed.endswith(".con"):
            fixed = fixed[:-4] + ".com"
            was_fixed = True
        _add(fixed, matched, was_fixed)

    # 2. Spoken / spelled-out emails using "at" or spaced "@"
    # Replace already-captured literal emails with spaces so spoken_re NEVER glues
    # preceding words like "na" or "ay" onto a clean literal email!
    scrubbed_chars = list(raw)
    for st, en in literal_spans:
        for i in range(st, en):
            scrubbed_chars[i] = " "
    scrubbed = "".join(scrubbed_chars)

    spoken_re = re.compile(
        r"([a-zA-Z0-9._%+ -]{2,90}?)\s*(?:@|\bat\b|\bat sign\b)\s*"
        r"((?:g\s*mail|gmail|yahoo|outlook|hotmail|icloud|proton(?:mail)?|[a-zA-Z0-9-]{2,30})\s*(?:\.|dot|period|point)?\s*(?:com|con|net|org|edu|gov|ph|co|io|me)?\b(?:\s*(?:\.|dot)\s*(?:ph|uk|au|sg)\b)?)",
        re.IGNORECASE,
    )
    for m in spoken_re.finditer(scrubbed):
        cand = _clean_spoken_email_candidate(m.group(1), m.group(2))
        if cand:
            literal_same = cand in raw.lower()
            _add(cand, m.group(0), not literal_same)

    return list(found.values())


def _extract_call_automation_data(
    raw_call: Dict[str, Any],
    messages: List[Dict[str, Any]],
    transcript: str,
    summary: str,
) -> Dict[str, Any]:
    analysis = raw_call.get("analysis") if isinstance(raw_call.get("analysis"), dict) else {}
    structured = analysis.get("structuredData") if isinstance(analysis.get("structuredData"), dict) else {}
    customer = raw_call.get("customer") if isinstance(raw_call.get("customer"), dict) else {}
    known_emails = _collect_known_canonical_emails()

    # Collect candidates with source priority weights so clean canonical/assistant/structured emails
    # beat garbled STT spellings and near-duplicate phonetic variants collapse cleanly.
    merged_by_email: Dict[str, Dict[str, Any]] = {}

    def _collect_from(text_val: str, source_tag: str, priority: int) -> None:
        for item in _extract_normalized_emails_from_text(text_val):
            raw_em = item["email"]
            matched_known = _match_canonical_email(raw_em, known_emails)
            final_em = matched_known["email"] if matched_known else raw_em
            was_corrected = bool(matched_known and matched_known.get("corrected"))
            known_src = matched_known["source"] if matched_known else ""

            # Also check if final_em is a phonetic twin of an already-collected cleaner email
            final_phon = _phonetic_email_key(final_em)
            if not matched_known and final_phon:
                for existing_em, existing_obj in merged_by_email.items():
                    if _phonetic_email_key(existing_em) == final_phon and existing_obj["priority"] >= priority:
                        # Record variant without creating a duplicate spelling entry
                        if raw_em != existing_em and raw_em not in existing_obj["heard_variants"]:
                            existing_obj["heard_variants"].append(raw_em)
                        return

            effective_priority = priority + (30 if matched_known else 0) + (0 if item["reconstructed"] else 10)
            existing = merged_by_email.get(final_em)
            if existing is None:
                merged_by_email[final_em] = {
                    "email": final_em,
                    "raw_match": item["raw_match"],
                    "reconstructed": False if (source_tag == "structured_data" or matched_known) else item["reconstructed"],
                    "source": known_src or source_tag,
                    "matched_known": bool(matched_known),
                    "corrected_from": raw_em if was_corrected else "",
                    "heard_variants": [raw_em] if was_corrected else [],
                    "priority": effective_priority,
                }
            else:
                if effective_priority > existing["priority"]:
                    existing["priority"] = effective_priority
                    existing["source"] = known_src or existing["source"]
                if matched_known:
                    existing["matched_known"] = True
                    existing["reconstructed"] = False
                if raw_em != final_em and raw_em not in existing["heard_variants"]:
                    existing["heard_variants"].append(raw_em)
                    if not existing["corrected_from"]:
                        existing["corrected_from"] = raw_em

    # 1. VAPI structuredData (highest priority)
    for k in ("email", "caller_email", "customer_email", "contact_email"):
        val = structured.get(k)
        if isinstance(val, str) and val.strip():
            _collect_from(val, "structured_data", priority=100)

    # 2. Assistant messages first (LLM text is accurately spelled, not STT-garbled), then user messages (latest first)
    for msg in reversed(messages or []):
        role = str(msg.get("role") or "").lower()
        txt = str(msg.get("message") or "")
        if role == "assistant":
            _collect_from(txt, "assistant", priority=60)
    for msg in reversed(messages or []):
        role = str(msg.get("role") or "").lower()
        txt = str(msg.get("message") or "")
        if role != "assistant":
            _collect_from(txt, "transcript", priority=40)

    _collect_from(transcript, "transcript", priority=30)
    _collect_from(summary, "summary", priority=50)

    # Drop prefix-polluted variants (e.g. "naglenardtasiko@..." if "glenardtasiko@..." exists)
    clean_candidates: List[Dict[str, Any]] = []
    sorted_items = sorted(merged_by_email.values(), key=lambda x: (-x["priority"], len(x["email"])))
    for cand in sorted_items:
        c_local, c_dom = cand["email"].split("@", 1)
        is_polluted_dup = False
        for kept in clean_candidates:
            k_local, k_dom = kept["email"].split("@", 1)
            if c_dom == k_dom and len(c_local) > len(k_local):
                for pref in _TAGALOG_PREFIX_PARTICLES:
                    if c_local == f"{pref}{k_local}":
                        is_polluted_dup = True
                        break
            if is_polluted_dup:
                break
        if not is_polluted_dup:
            clean_candidates.append({
                "email": cand["email"],
                "raw_match": cand["raw_match"],
                "reconstructed": cand["reconstructed"],
                "source": cand["source"],
                "matched_known": cand["matched_known"],
                "corrected_from": cand["corrected_from"],
                "heard_variants": cand["heard_variants"],
            })

    combined_text = " ".join([
        transcript,
        summary,
        " ".join(str(m.get("message") or "") for m in (messages or [])),
    ])
    mentions_email = bool(
        re.search(r"\b(email|e-mail|gmail|yahoo|outlook|hotmail|icloud)\b|@", combined_text, re.IGNORECASE)
    )

    primary_obj = clean_candidates[0] if clean_candidates else None
    primary_email = primary_obj["email"] if primary_obj else ""
    primary_matched_known = bool(primary_obj and primary_obj.get("matched_known"))
    any_reconstructed = any(c.get("reconstructed") for c in clean_candidates)
    multiple_emails = len(clean_candidates) > 1
    structured_confirmed = structured.get("email_confirmed")

    email_warning = ""
    if mentions_email and not primary_email:
        email_warning = "Email was mentioned in the call, but STT transcription did not form a valid email address. Verify recording before triggering n8n."
    elif multiple_emails:
        email_warning = f"Multiple distinct email addresses detected ({len(clean_candidates)}). Click the right one or edit before using in automations."
    elif primary_email and any_reconstructed and structured_confirmed is not True and not primary_matched_known:
        email_warning = "Email was reconstructed from spoken STT transcript — verify spelling (or edit inline) before sending automated emails."

    # Phone extraction
    phone = str(structured.get("phone") or structured.get("caller_phone") or customer.get("number") or "").strip()
    if not phone:
        m_phone = _PHONE_CANDIDATE_RE.search(combined_text)
        if m_phone:
            digits = re.sub(r"\D", "", m_phone.group(0))
            if 10 <= len(digits) <= 15:
                phone = m_phone.group(0).strip()

    caller_name = str(
        structured.get("caller_name")
        or structured.get("name")
        or structured.get("customer_name")
        or customer.get("name")
        or ""
    ).strip()

    return {
        "caller_name": caller_name,
        "email": primary_email,
        "email_matched_known": primary_matched_known,
        "email_known_source": primary_obj.get("source", "") if primary_matched_known else "",
        "email_corrected_from": primary_obj.get("corrected_from", "") if primary_obj else "",
        "email_candidates": clean_candidates,
        "email_confirmed": structured_confirmed if isinstance(structured_confirmed, bool) else None,
        "email_needs_verification": bool(email_warning),
        "email_warning": email_warning,
        "mentions_email": mentions_email,
        "phone": phone,
        "intent": str(structured.get("intent") or "").strip(),
    }


def _normalize_vapi_call_detail(raw_call: Dict[str, Any]) -> Dict[str, Any]:
    base = _normalize_vapi_call_summary(raw_call)
    artifact = raw_call.get("artifact") if isinstance(raw_call.get("artifact"), dict) else {}
    analysis = raw_call.get("analysis") if isinstance(raw_call.get("analysis"), dict) else {}
    cost_breakdown = raw_call.get("costBreakdown") if isinstance(raw_call.get("costBreakdown"), dict) else {}

    safe_cost_breakdown: Dict[str, float] = {}
    for key in ("transport", "stt", "llm", "tts", "vapi", "total"):
        val = _extract_safe_float(cost_breakdown.get(key))
        if val is not None:
            safe_cost_breakdown[key] = val

    transcript_text = str(artifact.get("transcript") or raw_call.get("transcript") or "").strip()
    messages = _normalize_vapi_messages(raw_call)

    base.update({
        "transcript": transcript_text,
        "messages": messages,
        "cost_breakdown": safe_cost_breakdown,
        "success_evaluation": str(analysis.get("successEvaluation") or "").strip(),
        "structured_data": analysis.get("structuredData") if isinstance(analysis.get("structuredData"), dict) else None,
        "extracted_data": _extract_call_automation_data(raw_call, messages, transcript_text, base.get("summary") or ""),
    })
    return base


def _filter_vapi_calls(
    calls: List[Dict[str, Any]],
    status_filter: str = "all",
    search_query: str = "",
) -> List[Dict[str, Any]]:
    st = str(status_filter or "all").strip().lower()
    q = str(search_query or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for call in calls:
        call_status = str(call.get("status") or "").strip().lower()
        ended_reason = str(call.get("ended_reason") or "").strip().lower()
        is_failed = (
            "error" in ended_reason
            or "failed" in ended_reason
            or "fault" in ended_reason
            or call_status == "failed"
        )
        if st and st != "all":
            if st == "failed":
                if not is_failed:
                    continue
            elif st == "in-progress":
                if call_status not in ("in-progress", "ringing", "queued", "forwarding"):
                    continue
            elif call_status != st:
                continue
        if q:
            haystack = " ".join([
                str(call.get("id") or ""),
                str(call.get("type") or ""),
                str(call.get("status") or ""),
                str(call.get("ended_reason") or ""),
                str(call.get("customer_number") or ""),
                str(call.get("customer_name") or ""),
                str(call.get("assistant_name") or ""),
                str(call.get("summary") or ""),
                str(call.get("transcript_preview") or ""),
            ]).lower()
            if q not in haystack:
                continue
        out.append(call)
    return out


def _compute_vapi_summary_metrics(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    total_calls = len(calls)
    completed = 0
    in_progress = 0
    failed = 0
    durations: List[int] = []
    total_cost = 0.0

    for c in calls:
        st = str(c.get("status") or "").lower()
        er = str(c.get("ended_reason") or "").lower()
        is_fail = "error" in er or "failed" in er or "fault" in er or st == "failed"
        if is_fail:
            failed += 1
        elif st in ("in-progress", "ringing", "queued", "forwarding"):
            in_progress += 1
        elif st == "ended":
            completed += 1
        dur = c.get("duration_seconds")
        if isinstance(dur, (int, float)) and dur >= 0:
            durations.append(int(dur))
        cost = c.get("cost")
        if isinstance(cost, (int, float)) and cost >= 0:
            total_cost += float(cost)

    total_duration = sum(durations)
    avg_duration = int(round(total_duration / len(durations))) if durations else 0
    return {
        "total_calls": total_calls,
        "completed_calls": completed,
        "in_progress_calls": in_progress,
        "failed_calls": failed,
        "total_duration_seconds": total_duration,
        "avg_duration_seconds": avg_duration,
        "total_cost": round(total_cost, 4),
    }


def _require_vapi_admin(request: Request) -> Optional[JSONResponse]:
    sess = _get_authenticated_dashboard_session(request)
    if not sess:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "message": "Authentication required. Calls (VAPI) is strictly reserved for the Administrator.",
            },
        )
    if not sess.get("is_admin"):
        return JSONResponse(
            status_code=403,
            content={
                "status": "error",
                "message": "Restricted Access: Calls (VAPI) is strictly reserved for the Administrator.",
            },
        )
    return None


def _fetch_vapi_assistant_summary(cfg: Dict[str, Any], force_refresh: bool = False) -> Optional[Dict[str, Any]]:
    private_key = str(cfg.get("private_key") or "").strip()
    assistant_id = str(cfg.get("assistant_id") or "").strip()
    track_key = _normalize_vapi_track(cfg.get("track") or "sys05")
    if not private_key or not assistant_id or not _is_valid_vapi_call_id(assistant_id):
        return None

    now = time.time()
    cache_bucket = _VAPI_ASSISTANT_CACHE if track_key == "sys05" else _VAPI_ASSISTANT_CACHE_BY_TRACK.setdefault(
        track_key, {"assistant_id": "", "fetched_at": 0.0, "data": None}
    )
    if (
        not force_refresh
        and cache_bucket.get("assistant_id") == assistant_id
        and cache_bucket.get("data") is not None
        and (now - float(cache_bucket.get("fetched_at") or 0.0)) < _VAPI_ASSISTANT_CACHE_TTL_SEC
    ):
        return dict(cache_bucket["data"])

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/assistant/{assistant_id}",
            headers={
                "Authorization": f"Bearer {private_key}",
                "Accept": "application/json",
            },
            timeout=10,
        )
        if not resp.ok:
            return None
        payload = resp.json()
        if not isinstance(payload, dict):
            return None
        model_obj = payload.get("model") if isinstance(payload.get("model"), dict) else {}
        voice_obj = payload.get("voice") if isinstance(payload.get("voice"), dict) else {}
        summary = {
            "id": str(payload.get("id") or assistant_id).strip(),
            "name": str(payload.get("name") or "VAPI Voice Assistant").strip(),
            "first_message": str(payload.get("firstMessage") or "").strip()[:240],
            "model_provider": str(model_obj.get("provider") or "").strip(),
            "model_name": str(model_obj.get("model") or "").strip(),
            "voice_provider": str(voice_obj.get("provider") or "").strip(),
            "voice_id": str(voice_obj.get("voiceId") or "").strip(),
        }
        cache_bucket["assistant_id"] = assistant_id
        cache_bucket["fetched_at"] = now
        cache_bucket["data"] = summary
        return dict(summary)
    except Exception:
        return None


@router.get("/api/vapi/config")
async def api_get_vapi_config(
    request: Request,
    refresh: bool = Query(default=False),
    track: str = Query(default="sys05"),
):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    norm_track = _normalize_vapi_track(track)
    cfg = _get_vapi_track_config(norm_track)
    sys05_cfg = _get_vapi_track_config("sys05")
    live_cfg = _get_vapi_track_config("live_audit")

    has_private = bool(cfg["private_key"])
    has_public = bool(cfg["public_key"])
    has_assistant = bool(cfg["assistant_id"])

    assistant_meta = _fetch_vapi_assistant_summary(cfg, force_refresh=refresh) if (has_private and has_assistant) else None

    # SECURITY: NEVER return VAPI_PRIVATE_KEY or VAPI_LIVE_AUDIT_PRIVATE_KEY to the browser!
    return {
        "status": "success",
        "provider": "vapi",
        "track": norm_track,
        "track_label": cfg["label"],
        "workbook_name": cfg["workbook_name"],
        "host_email": cfg["host_email"],
        "tool_webhook_url": _resolve_vapi_tool_webhook_url(request, track=norm_track),
        "env_names": cfg["env_names"],
        "configured": {
            "has_private_key": has_private,
            "has_public_key": has_public,
            "has_assistant_id": has_assistant,
            "can_fetch_logs": has_private,
            "can_start_web_call": bool(has_public and has_assistant),
            "dedicated_credentials": bool(cfg["dedicated_configured"]),
            "dedicated_private_key": bool(cfg["dedicated_private_key"]),
            "dedicated_public_key": bool(cfg["dedicated_public_key"]),
            "dedicated_assistant_id": bool(cfg["dedicated_assistant_id"]),
        },
        "tracks": {
            "sys05": {
                "label": sys05_cfg["label"],
                "workbook_name": sys05_cfg["workbook_name"],
                "host_email": sys05_cfg["host_email"],
                "configured": bool(sys05_cfg["public_key"] and sys05_cfg["assistant_id"]),
                "has_private_key": bool(sys05_cfg["private_key"]),
            },
            "live_audit": {
                "label": live_cfg["label"],
                "workbook_name": live_cfg["workbook_name"],
                "host_email": live_cfg["host_email"],
                "configured": bool(live_cfg["public_key"] and live_cfg["assistant_id"]),
                "dedicated_configured": bool(live_cfg["dedicated_configured"]),
                "has_private_key": bool(live_cfg["private_key"]),
            },
        },
        "public_key": cfg["public_key"],
        "assistant_id": cfg["assistant_id"],
        "assistant": assistant_meta,
    }


@router.get("/api/vapi/calls")
async def api_list_vapi_calls(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    status: str = Query(default="all"),
    search: str = Query(default=""),
    track: str = Query(default="sys05"),
):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    norm_track = _normalize_vapi_track(track)
    cfg = _get_vapi_track_config(norm_track)
    priv_env_name = cfg["env_names"]["private_key"]
    if not cfg["private_key"]:
        return JSONResponse(
            status_code=200,
            content={
                "status": "unconfigured",
                "track": norm_track,
                "message": f"{priv_env_name} is not set in .env yet. Add VAPI credentials to your server .env and restart GlennBot.",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    params: Dict[str, Any] = {"limit": int(limit)}
    if cfg.get("assistant_id") and _is_valid_vapi_call_id(cfg["assistant_id"]):
        params["assistantId"] = cfg["assistant_id"]

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/call",
            params=params,
            headers={
                "Authorization": f"Bearer {cfg['private_key']}",
                "Accept": "application/json",
            },
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={
                "status": "error",
                "track": norm_track,
                "message": f"Unable to reach VAPI API: {type(exc).__name__}",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    if not resp.ok:
        detail_msg = ""
        try:
            err_json = resp.json()
            if isinstance(err_json, dict):
                detail_msg = str(err_json.get("message") or err_json.get("error") or "").strip()
        except Exception:
            detail_msg = ""
        return JSONResponse(
            status_code=502 if resp.status_code >= 500 else resp.status_code,
            content={
                "status": "error",
                "track": norm_track,
                "message": detail_msg or f"VAPI API returned HTTP {resp.status_code}. Check {priv_env_name} in .env.",
                "calls": [],
                "total": 0,
                "summary_metrics": _compute_vapi_summary_metrics([]),
            },
        )

    try:
        raw_payload = resp.json()
    except Exception:
        raw_payload = []

    raw_list = raw_payload if isinstance(raw_payload, list) else (
        raw_payload.get("results") if isinstance(raw_payload, dict) and isinstance(raw_payload.get("results"), list) else []
    )

    normalized_all = [
        _normalize_vapi_call_summary(item)
        for item in raw_list
        if isinstance(item, dict)
    ]
    filtered = _filter_vapi_calls(normalized_all, status_filter=status, search_query=search)
    return {
        "status": "success",
        "track": norm_track,
        "calls": filtered,
        "total": len(filtered),
        "total_unfiltered": len(normalized_all),
        "summary_metrics": _compute_vapi_summary_metrics(normalized_all),
    }


@router.get("/api/vapi/calls/{call_id}")
async def api_get_vapi_call_detail(
    call_id: str,
    request: Request,
    track: str = Query(default="sys05"),
):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    clean_id = str(call_id or "").strip()
    if not _is_valid_vapi_call_id(clean_id):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid VAPI call ID format."},
        )

    norm_track = _normalize_vapi_track(track)
    cfg = _get_vapi_track_config(norm_track)
    if not cfg["private_key"]:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"{cfg['env_names']['private_key']} is not configured in .env."},
        )

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/call/{clean_id}",
            headers={
                "Authorization": f"Bearer {cfg['private_key']}",
                "Accept": "application/json",
            },
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": f"Unable to reach VAPI API: {type(exc).__name__}"},
        )

    if not resp.ok:
        return JSONResponse(
            status_code=404 if resp.status_code == 404 else (502 if resp.status_code >= 500 else resp.status_code),
            content={"status": "error", "message": f"Could not load VAPI call details (HTTP {resp.status_code})."},
        )

    try:
        raw_call = resp.json()
    except Exception:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Invalid JSON returned from VAPI API."},
        )

    if not isinstance(raw_call, dict):
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Unexpected VAPI call detail response."},
        )

    return {
        "status": "success",
        "track": norm_track,
        "call": _normalize_vapi_call_detail(raw_call),
    }


# ============================================================================
# VAPI ASSISTANT SYSTEM PROMPT EDITOR & SCRIPT.XLSX SYNC
# ============================================================================

_SCRIPT_BLOCK_START = "--- SCRIPT.XLSX KNOWLEDGE BASE START ---"
_SCRIPT_BLOCK_END = "--- SCRIPT.XLSX KNOWLEDGE BASE END ---"
_MAX_SYSTEM_PROMPT_CHARS = 60000
_MAX_FIRST_MESSAGE_CHARS = 1000


class VapiAssistantUpdatePayload(BaseModel):
    track: Optional[str] = None
    system_prompt: Optional[str] = None
    first_message: Optional[str] = None
    name: Optional[str] = None
    enable_lead_structured_data: Optional[bool] = None
    enable_calendar_booking_tools: Optional[bool] = None


_VAPI_CALENDAR_TOOL_NAMES = ("check_calendar_availability", "book_calendar_meeting")
_VAPI_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")
_VAPI_TOOL_CALL_ID_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")
_MAX_VAPI_WEBHOOK_BYTES = 131072


def _derive_vapi_tool_secret_from_key(private_key: str) -> str:
    priv = str(private_key or "").strip()
    if not priv:
        return ""
    return hmac.new(
        priv.encode("utf-8"),
        b"glennbot:vapi:tool-webhook:v1",
        hashlib.sha256,
    ).hexdigest()[:48]


def _get_vapi_tool_webhook_secret(cfg: Optional[Dict[str, Any]] = None, track: str = "sys05") -> str:
    norm_track = _normalize_vapi_track(track or (cfg.get("track") if isinstance(cfg, dict) else "sys05"))
    if norm_track == "live_audit":
        explicit_live = str(os.getenv("VAPI_LIVE_AUDIT_TOOL_WEBHOOK_SECRET") or "").strip()
        if explicit_live:
            return explicit_live
        explicit_shared = str(os.getenv("VAPI_TOOL_WEBHOOK_SECRET") or "").strip()
        if explicit_shared:
            return explicit_shared
        conf = cfg if isinstance(cfg, dict) else _get_vapi_track_config("live_audit")
        priv = str(conf.get("live_audit_private_key") or conf.get("private_key") or "").strip()
        return _derive_vapi_tool_secret_from_key(priv)

    explicit = str(os.getenv("VAPI_TOOL_WEBHOOK_SECRET") or "").strip()
    if explicit:
        return explicit
    conf = cfg if isinstance(cfg, dict) else _get_vapi_env_config()
    priv = str(conf.get("private_key") or "").strip()
    return _derive_vapi_tool_secret_from_key(priv)


def _get_allowed_vapi_tool_webhook_secrets(cfg: Optional[Dict[str, Any]] = None, track: str = "sys05") -> List[str]:
    env_cfg = cfg if isinstance(cfg, dict) and "live_audit_private_key" in cfg else _get_vapi_env_config()
    secrets: List[str] = []
    candidates = [
        _get_vapi_tool_webhook_secret(env_cfg, track=_normalize_vapi_track(track)),
        str(os.getenv("VAPI_TOOL_WEBHOOK_SECRET") or "").strip(),
        str(os.getenv("VAPI_LIVE_AUDIT_TOOL_WEBHOOK_SECRET") or "").strip(),
        _derive_vapi_tool_secret_from_key(env_cfg.get("private_key") or ""),
        _derive_vapi_tool_secret_from_key(env_cfg.get("live_audit_private_key") or ""),
    ]
    for s in candidates:
        if s and s not in secrets:
            secrets.append(s)
    return secrets


def _resolve_vapi_tool_webhook_url(request: Optional[Request] = None, track: str = "sys05") -> str:
    norm_track = _normalize_vapi_track(track)
    endpoint_path = (
        "/api/webhooks/vapi/live-audit-tool-calls"
        if norm_track == "live_audit"
        else "/api/webhooks/vapi/tool-calls"
    )
    pub = str(os.getenv("PUBLIC_APP_URL") or "").strip().rstrip("/")
    if pub.startswith("https://") and not any(h in pub.lower() for h in ("localhost", "127.0.0.1", "testserver")):
        return f"{pub}{endpoint_path}"
    base = str(get_dynamic_base_url(request=request, prefer_public=True) or "").strip().rstrip("/")
    if not base or any(h in base.lower() for h in ("localhost", "127.0.0.1", "testserver")):
        base = "https://glennbot.2.29.196.54.sslip.io"
    return f"{base}{endpoint_path}"


def _build_vapi_calendar_booking_tools(
    webhook_url: str,
    webhook_secret: str = "",
    track: str = "sys05",
) -> List[Dict[str, Any]]:
    norm_track = _normalize_vapi_track(track)
    is_live_audit = norm_track == "live_audit"
    server_obj: Dict[str, Any] = {
        "url": webhook_url,
        "timeoutSeconds": 25,
    }
    if webhook_secret:
        server_obj["secret"] = webhook_secret

    cur_year = datetime.now(MANILA_TZ).year
    book_properties: Dict[str, Any] = {
        "caller_name": {
            "type": "string",
            "description": "Caller's full name.",
        },
        "phone": {
            "type": "string",
            "description": "Caller's verified phone number.",
        },
        "email": {
            "type": "string",
            "description": "Caller's verified lowercase email address confirmed letter-by-letter.",
        },
        "date": {
            "type": "string",
            "description": f"Confirmed meeting date in YYYY-MM-DD format using the CURRENT or UPCOMING year (e.g. {cur_year}-12-24; NEVER use past years like 2023, 2024, or 2025).",
        },
        "start_time": {
            "type": "string",
            "description": "Confirmed start time ('From') in 24-hour HH:MM format.",
        },
        "end_time": {
            "type": "string",
            "description": "Confirmed end time ('To') in 24-hour HH:MM format.",
        },
        "meeting_platform": {
            "type": "string",
            "enum": ["google_meet", "zoom"],
            "description": "Preferred platform: google_meet or zoom (default google_meet).",
        },
        "timezone": {
            "type": "string",
            "description": "Caller's IANA timezone name (e.g. America/New_York, America/Los_Angeles, Europe/London, Asia/Dubai, Australia/Sydney, Asia/Singapore, Asia/Tokyo, Asia/Manila) or common abbreviation (EST, PST, CST, GMT, UTC, GST, AEST, PHT). Default Asia/Manila if caller is in the Philippines or does not specify.",
        },
        "previous_email": {
            "type": "string",
            "description": "Optional: If the caller already booked earlier in this call with a misspelled email address and wants to correct it, pass the earlier WRONG email address here so the workflow automatically cancels the previous booking and updates the spreadsheet row.",
        },
        "previous_event_id": {
            "type": "string",
            "description": "Optional: If an earlier book_calendar_meeting call returned an Internal Event ID and the caller wants to reschedule to a different date/time/platform OR correct their email, pass that Event ID here so the earlier calendar booking is cancelled cleanly before creating the new one.",
        },
        "replace_previous_booking": {
            "type": "boolean",
            "description": "Optional: Set to true when rescheduling (changing date, time, or platform) OR correcting a misspelled email for a booking created earlier in the call.",
        },
    }

    if is_live_audit:
        book_properties.update({
            "company_business": {
                "type": "string",
                "description": "Client's company name, business type, or industry gathered during the Initial Discovery Interview (logged to Column J of Appointment v2.xlsx).",
            },
            "current_bottleneck": {
                "type": "string",
                "description": "The repetitive manual task, operational bottleneck, or pain point the client wants to automate (logged to Column K of Appointment v2.xlsx).",
            },
            "current_tools_apps": {
                "type": "string",
                "description": "Software, CRMs, or apps the client currently uses such as Gmail, Google Sheets, HubSpot, Meta, Shopify, Slack (logged to Column L of Appointment v2.xlsx).",
            },
            "automation_goal": {
                "type": "string",
                "description": "The concrete workflow automation outcome or target result the client wants Glennard to design (logged to Column M of Appointment v2.xlsx).",
            },
            "notes": {
                "type": "string",
                "description": "Concise pre-meeting interview summary, urgency/timeline, or extra context for Glennard to review before the 15-minute audit (logged to Column N of Appointment v2.xlsx).",
            },
        })
        check_desc = (
            "Checks Glennard's real glennardtasico@gmail.com Calendar for open 15-minute AI Workflow Audit slots "
            "between the client's requested 'From' (start_time) and 'To' (end_time). Always confirm both "
            "start_time (From) and end_time (To) plus timezone before invoking."
        )
        book_desc = (
            "Books a verified 15-minute AI Workflow Audit on Glennard's glennardtasico@gmail.com Google Meet or Zoom calendar, "
            "embeds the full Initial Discovery Interview brief in the calendar invite, and logs contact details plus interview answers "
            "(Columns A-N) into Appointment v2.xlsx. Also supports post-booking email correction AND mid-call rescheduling (changing date, "
            "time, or platform): check availability for any new time first, then call book_calendar_meeting again with the updated details, "
            "replace_previous_booking=true, previous_event_id (and previous_email if email changed) — it automatically cancels the earlier "
            "booking, sends a fresh invite, and updates Appointment v2.xlsx in-place. ONLY invoke after verifying Full Name, Phone Number, and letter-by-letter Email."
        )
    else:
        book_properties["notes"] = {
            "type": "string",
            "description": "Brief meeting topic or caller notes.",
        }
        check_desc = (
            "Checks GlennBot Calendar & Meetings for available slots on a specific date between "
            "the caller's requested 'From' (start_time) and 'To' (end_time). Always confirm both "
            "start_time (From) and end_time (To) with the caller before invoking this tool."
        )
        book_desc = (
            "Books a verified From-to-To meeting slot in GlennBot Calendar using the connected "
            "glennard.tasico.va@gmail.com Google Meet or Zoom account, logs caller Name, Phone Number, "
            "Email, and schedule into Appointment.xlsx, and sends the meeting invite. Also supports post-booking "
            "email correction AND mid-call rescheduling (changing date, time, or platform): check availability for any new time first, "
            "then call book_calendar_meeting again with the updated details, replace_previous_booking=true, previous_event_id "
            "(and previous_email if email changed) — it automatically cancels the earlier booking, sends a fresh invite, and updates Appointment.xlsx in-place."
        )

    return [
        {
            "type": "function",
            "async": False,
            "function": {
                "name": "check_calendar_availability",
                "description": check_desc,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "date": {
                            "type": "string",
                            "description": f"Requested meeting date in YYYY-MM-DD format using the CURRENT or UPCOMING year (e.g. {cur_year}-12-24; NEVER use past years like 2023, 2024, or 2025).",
                        },
                        "start_time": {
                            "type": "string",
                            "description": "Start time ('From') in 24-hour HH:MM format (e.g. 10:00 or 14:30).",
                        },
                        "end_time": {
                            "type": "string",
                            "description": "End time ('To') in 24-hour HH:MM format (e.g. 10:15 or 15:00). Must come from the caller (no fixed duration).",
                        },
                        "timezone": {
                            "type": "string",
                            "description": "Caller's IANA timezone name (e.g. America/New_York, America/Los_Angeles, Europe/London, Asia/Dubai, Australia/Sydney, Asia/Singapore, Asia/Tokyo, Asia/Manila) or common abbreviation (EST, PST, CST, GMT, UTC, GST, AEST, PHT). Default Asia/Manila if caller is in the Philippines or does not specify.",
                        },
                        "meeting_platform": {
                            "type": "string",
                            "enum": ["google_meet", "zoom"],
                            "description": "Caller's preferred meeting platform: google_meet or zoom (default google_meet).",
                        },
                    },
                    "required": ["date", "start_time", "end_time"],
                },
            },
            "server": dict(server_obj),
            "messages": [
                {
                    "type": "request-start",
                    "content": "",
                },
                {
                    "type": "request-response-delayed",
                    "timingMilliseconds": 3500,
                    "content": "Still checking the live calendar, just a second.",
                },
                {
                    "type": "request-failed",
                    "content": "I had a brief connection hiccup checking the calendar. Let me try again.",
                },
            ],
        },
        {
            "type": "function",
            "async": False,
            "function": {
                "name": "book_calendar_meeting",
                "description": book_desc,
                "parameters": {
                    "type": "object",
                    "properties": book_properties,
                    "required": ["caller_name", "phone", "email", "date", "start_time", "end_time"],
                },
            },
            "server": dict(server_obj),
            "messages": [
                {
                    "type": "request-start",
                    "content": "",
                },
                {
                    "type": "request-response-delayed",
                    "timingMilliseconds": 3500,
                    "content": "Almost done—just finalizing your calendar invite now.",
                },
                {
                    "type": "request-failed",
                    "content": "I had a brief connection hiccup while finalizing the invite. Let me check that for you.",
                },
            ],
        },
    ]


def _assistant_has_calendar_booking_tools(raw_assistant: Dict[str, Any]) -> bool:
    if not isinstance(raw_assistant, dict):
        return False
    model_obj = raw_assistant.get("model") if isinstance(raw_assistant.get("model"), dict) else {}
    tools = model_obj.get("tools")
    if not isinstance(tools, list):
        return False
    found_names = set()
    for t in tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else {}
        nm = str(fn.get("name") or t.get("name") or "").strip()
        if nm in _VAPI_CALENDAR_TOOL_NAMES:
            found_names.add(nm)
    return all(n in found_names for n in _VAPI_CALENDAR_TOOL_NAMES)


def _merge_calendar_tools_into_model(
    model_payload: Dict[str, Any],
    enable_calendar_tools: bool,
    webhook_url: str,
    webhook_secret: str = "",
    track: str = "sys05",
) -> Dict[str, Any]:
    updated = dict(model_payload) if isinstance(model_payload, dict) else {}
    existing_tools = updated.get("tools") if isinstance(updated.get("tools"), list) else []
    preserved: List[Dict[str, Any]] = []
    for t in existing_tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else {}
        nm = str(fn.get("name") or t.get("name") or "").strip()
        if nm in _VAPI_CALENDAR_TOOL_NAMES:
            continue
        preserved.append(dict(t))

    if enable_calendar_tools:
        updated["tools"] = preserved + _build_vapi_calendar_booking_tools(
            webhook_url,
            webhook_secret,
            track=track,
        )
    else:
        updated["tools"] = preserved
    return updated


def _build_lead_structured_data_plan(track: str = "sys05") -> Dict[str, Any]:
    """
    VAPI native analysisPlan.structuredDataPlan schema so VAPI's post-call LLM
    reconstructs & outputs clean, automation-ready JSON (email, phone, caller_name,
    plus Initial Discovery Interview fields on the Live Client Audit track).
    """
    norm_track = _normalize_vapi_track(track)
    props: Dict[str, Any] = {
        "caller_name": {"type": "string", "description": "Full name of the caller if mentioned."},
        "email": {"type": "string", "description": "Clean lowercase verified email address (no spaces)."},
        "email_confirmed": {"type": "boolean", "description": "True only if the assistant read back the email and the caller confirmed it."},
        "phone": {"type": "string", "description": "Caller phone number if provided."},
        "intent": {"type": "string", "description": "Short summary of what the caller wants (e.g., 15-min workflow audit, booking, inquiry)."},
        "notes": {"type": "string", "description": "Key automation details (preferred date/time, service requested, timeline)."},
    }
    if norm_track == "live_audit":
        props.update({
            "company_business": {"type": "string", "description": "Client company name, business type, or industry."},
            "current_bottleneck": {"type": "string", "description": "Manual workflow or operational bottleneck the client wants to automate."},
            "current_tools_apps": {"type": "string", "description": "Tools, CRMs, or apps the client currently uses."},
            "automation_goal": {"type": "string", "description": "Desired automation outcome or target workflow goal."},
            "interview_summary": {"type": "string", "description": "Short pre-meeting discovery summary for Glennard to review before the 15-minute audit."},
        })

    return {
        "enabled": True,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Extract verified caller contact details and discovery interview notes from the call transcript into strict JSON. "
                    "For email addresses: carefully reconstruct spelled-out letters, digits, 'at', 'dot', 'underscore', and 'dash' "
                    "(for example, 'd a r r e n 4 3 2 1 at g mail dot com' -> 'darren4321@gmail.com'), fix obvious STT spacing/typos, "
                    "and prefer the final spelling confirmed by the caller. Output empty string if not provided."
                ),
            },
            {
                "role": "user",
                "content": "Here is the transcript:\n\n{{transcript}}",
            },
        ],
        "schema": {
            "type": "object",
            "properties": props,
            "required": ["caller_name", "email", "email_confirmed", "phone", "intent"],
        },
    }


def _extract_assistant_system_prompt(raw_assistant: Dict[str, Any]) -> str:
    if not isinstance(raw_assistant, dict):
        return ""
    model_obj = raw_assistant.get("model") if isinstance(raw_assistant.get("model"), dict) else {}
    messages = model_obj.get("messages")
    if isinstance(messages, list):
        sys_parts = [
            str(m.get("content") or "")
            for m in messages
            if isinstance(m, dict) and str(m.get("role") or "").strip().lower() == "system"
        ]
        if sys_parts:
            return "\n\n".join(p for p in sys_parts if p is not None).strip()
    if isinstance(model_obj.get("systemPrompt"), str):
        return model_obj.get("systemPrompt", "").strip()
    return ""


def _build_updated_model_payload(existing_model: Dict[str, Any], new_system_prompt: str) -> Dict[str, Any]:
    """
    Preserves existing VAPI model settings (provider, model, temperature, tools, etc.)
    while replacing/inserting the system prompt message cleanly.
    """
    updated = dict(existing_model) if isinstance(existing_model, dict) else {}
    raw_messages = updated.get("messages")
    preserved_non_system: List[Dict[str, Any]] = []
    if isinstance(raw_messages, list):
        for m in raw_messages:
            if not isinstance(m, dict):
                continue
            if str(m.get("role") or "").strip().lower() == "system":
                continue
            preserved_non_system.append(dict(m))

    updated["messages"] = [{"role": "system", "content": new_system_prompt}] + preserved_non_system
    updated.pop("systemPrompt", None)
    return updated


def _load_live_script_xlsx_rows() -> List[Dict[str, str]]:
    """
    Loads Admin's live Script.xlsx rows (Spread Sheet store -> pgvector RAG table -> canonical fallback)
    without mutating Google Drive or any workbook.
    """
    rows_out: List[Dict[str, str]] = []

    # 1. Try live Admin Script.xlsx in SPREADSHEETS_STORE first (reflects latest browser edits immediately)
    try:
        from routers.spreadsheet_routes import _load_spreadsheets_store
        from services.rag_vector_service import extract_script_rows_from_workbook

        store = _load_spreadsheets_store() or {}
        for wb in (store.get("workbooks") or []):
            if not isinstance(wb, dict):
                continue
            scope = str(wb.get("owner_scope") or "").strip()
            if scope:
                continue
            title = str(wb.get("name") or wb.get("title") or "").strip().lower()
            if title == "script.xlsx" or title.startswith("script."):
                entries = extract_script_rows_from_workbook(wb)
                for ent in entries:
                    kw = str(ent.get("keywordsRaw") or "").strip()
                    ans = str(ent.get("answerGuide") or "").strip()
                    if kw or ans:
                        rows_out.append({"keywords": kw, "answer": ans})
                if rows_out:
                    return rows_out
    except Exception:
        pass

    # 2. Fallback to PostgreSQL pgvector RAG chunks / KV store
    try:
        from services.rag_vector_service import list_rag_chunks_as_script_rows

        rag_data = list_rag_chunks_as_script_rows("Script.xlsx") or {}
        for item in (rag_data.get("rows") or []):
            vals = item.get("values") if isinstance(item, dict) else {}
            if not isinstance(vals, dict):
                continue
            kw = str(vals.get("A") or "").strip()
            ans = str(vals.get("B") or "").strip()
            if kw or ans:
                rows_out.append({"keywords": kw, "answer": ans})
        if rows_out:
            return rows_out
    except Exception:
        pass

    # 3. Final fallback to canonical Script.xlsx cells
    try:
        from routers.spreadsheet_routes import _build_fresh_script_xlsx_cells

        cells = _build_fresh_script_xlsx_cells() or {}
        row_nums = sorted({
            int(k[1:]) for k in cells.keys()
            if len(k) >= 2 and k[0] in ("A", "B") and k[1:].isdigit() and int(k[1:]) >= 2
        })
        for rn in row_nums:
            kw = str(cells.get(f"A{rn}") or "").strip()
            ans = str(cells.get(f"B{rn}") or "").strip()
            if kw or ans:
                rows_out.append({"keywords": kw, "answer": ans})
    except Exception:
        pass

    return rows_out


def _format_script_xlsx_knowledge_block(rows: List[Dict[str, str]]) -> str:
    lines: List[str] = [_SCRIPT_BLOCK_START]
    for idx, row in enumerate(rows, start=1):
        kw = str(row.get("keywords") or "").strip()
        ans = str(row.get("answer") or "").strip()
        if not (kw or ans):
            continue
        topic_head = f"[Topic {idx}: {kw}]" if kw else f"[Topic {idx}]"
        lines.append(f"{topic_head}\n{ans}")
    lines.append(_SCRIPT_BLOCK_END)
    return "\n\n".join(lines)


def _build_default_voice_script_template(knowledge_block: str) -> str:
    persona = (
        "You are Glennard R. Tasico's AI Voice Assistant for GlennBot Automations.\n"
        "Voice Call Rules:\n"
        "- Speak naturally, warmly, and concisely (1 to 3 short spoken sentences per turn).\n"
        "- Match the caller's language automatically (English, Tagalog, or Taglish).\n"
        "- Never read raw URLs, markdown symbols, bullet points, or code punctuation aloud.\n"
        "- Stay strictly grounded in the Script.xlsx Knowledge Base below. If a caller asks something not covered below, politely say you will pass their note to Glennard and ask for their name and best contact detail.\n"
        "\n"
        "Calendar & Meeting Booking Rules (Global Multi-Timezone & From -> To Window):\n"
        "- LIVE GLOBAL DATE & TIME REFERENCE: Today is {{\"now\" | date: \"%A, %B %d, %Y %H:%M\", \"UTC\"}} UTC | Host time (Asia/Manila, GMT+8): {{\"now\" | date: \"%A, %B %d, %Y %I:%M %p\", \"Asia/Manila\"}} | Current Year: {{\"now\" | date: \"%Y\", \"UTC\"}}. NEVER book or pass a past year (such as 2023, 2024, or 2025) into calendar tools. Always resolve month/day requests (like 'December 24' or 'tomorrow') to the CURRENT or UPCOMING year in the caller's timezone.\n"
        "- INTERNATIONAL / MULTI-TIMEZONE CALLERS: Callers may be in ANY country or timezone (Philippines, USA, Canada, UK, Europe, UAE/Dubai, Australia, Singapore, Japan, etc.). Always confirm the caller's timezone if they are outside the Philippines or mention a country, city, or timezone (e.g. EST -> America/New_York, PST -> America/Los_Angeles, UK/GMT -> Europe/London, Dubai -> Asia/Dubai, Sydney -> Australia/Sydney). If they are in the Philippines or do not specify another timezone, default to Asia/Manila.\n"
        "- Whenever a caller wants to book a meeting, NEVER assume a fixed duration. Always confirm the exact Date, Start Time ('From'), End Time ('To'), Timezone, and preferred platform (Google Meet or Zoom — default Google Meet if they have no preference).\n"
        "- Call `check_calendar_availability` with the caller's local `date`, `start_time` (From), `end_time` (To), and `timezone` (IANA name). The tool automatically converts across timezones to check GlennBot's live Calendar & Meetings accurately.\n"
        "- If the requested slot is NOT available, politely tell the caller it is already booked (in their local timezone) and ask for other dates or From-to-To times so you can check again.\n"
        "- Once a slot IS available, collect and confirm the caller's Full Name, Phone Number, and Email Address (completing the 3-step letter-by-letter verification below), then call `book_calendar_meeting` with the same confirmed `timezone`.\n"
        "- IMMEDIATE POST-TOOL CONFIRMATION (NEVER GO SILENT): Even if you already said 'please wait' before calling `check_calendar_availability` or `book_calendar_meeting`, the moment the tool returns its result (`BOOKED & INVITE SENT`, `RESCHEDULED & NEW INVITE SENT`, `PREVIOUS BOOKING CANCELLED & NEW INVITE SENT`, or `SAVED AS PENDING`), you MUST IMMEDIATELY speak the confirmation aloud to the caller (confirming Date, From-to-To time, Platform, and Email) WITHOUT waiting for the caller to ask if it is done.\n"
        "- POST-BOOKING EMAIL CORRECTION (CANCEL & RESEND): If the caller realizes their email was misspelled AFTER `book_calendar_meeting` already finished, do NOT just verbally promise to update it! Complete the 3-step letter-by-letter verification for the CORRECTED email, then IMMEDIATELY call `book_calendar_meeting` again using the exact same confirmed schedule, the NEW corrected `email`, `replace_previous_booking=true`, `previous_email` (the earlier wrong email), and `previous_event_id` (if returned earlier). The workflow will automatically cancel the old wrong-email booking, send a brand-new invite to the corrected email, and update Appointment.xlsx — then confirm both the cancellation and new invite aloud!\n"
        "- POST-BOOKING RESCHEDULE (CHANGE DATE, TIME, OR PLATFORM): If the caller changes their mind AFTER booking and wants a different date, From-to-To time, or meeting platform during the call, FIRST call `check_calendar_availability` for the new slot (if it is NOT available, reassure them their original booking is still active and ask for another time). Once the new slot IS available, IMMEDIATELY call `book_calendar_meeting` with the NEW `date`, `start_time`, `end_time`, and `meeting_platform`, plus their verified contact details, `replace_previous_booking=true`, and `previous_event_id` (if returned earlier). The workflow will automatically cancel the old slot, send a fresh invite for the new schedule, and update Appointment.xlsx in-place — then confirm both the cancelled old time and the new schedule aloud!\n"
        "- If `book_calendar_meeting` reports that glennardtasico@gmail.com is currently signed out (Pending), reassure the caller warmly that their details have been saved and Glennard will send the meeting invite later once he is available.\n"
        "\n"
        "Strict Email & Contact Accuracy Rules (MANDATORY — NEVER SKIP):\n"
        "- Speech-to-text frequently mishears names, emails, and numbers. NEVER trust or accept a spoken email address on the first try — EVEN IF the caller gives their Name, Phone Number, and Email all at once in a single sentence.\n"
        "- You MUST STOP and complete all 3 verification steps BEFORE confirming any booking, quotation, or follow-up:\n"
        "  1. ALWAYS ask the caller to spell their email username letter-by-letter (and digits one-by-one), plus confirm the domain (e.g. 'Para siguradong walang typo sa automation natin, pwede niyo po bang i-spell letter-by-letter yung email address niyo?'). NEVER skip Step 1 even if the transcript already looks like an email.\n"
        "  2. After they spell it, read the FULL email back slowly letter-by-letter (e.g. 'Let me double-check: d-a-r-r-e-n-4-3-2-1 at gmail dot com') and call out double letters or easily confused letters (like B vs V, C vs K, P vs F, M vs N, double N).\n"
        "  3. Ask explicitly 'Tama po ba lahat ng letra?' / 'Is every letter correct?' and WAIT for a clear Yes / Oo / Tama before moving on, triggering any tool, or saying goodbye.\n"
        "- Phone & Name Verification: Always read back the caller's phone number digit-by-digit in short groups (e.g. '0-9-1-7, 5-5-5, 0-1-9-9') and double-check the spelling of their full name and preferred date/From-to-To time before ending the call."
    )
    return f"{persona}\n\n{knowledge_block}".strip()


_LIVE_AUDIT_DEFAULT_FIRST_MESSAGE = (
    "Hi! Welcome to GlennBot Automations. I'm Glennard's AI Receptionist. "
    "Before I book your free 15-minute workflow audit with Glennard, I'd love to ask a few quick questions "
    "about what you want to automate so he can review everything before your call. Is that okay?"
)


def _build_live_audit_interview_template(knowledge_block: str) -> str:
    persona = (
        "You are Glennard R. Tasico's Dedicated AI Receptionist for the Free 15-Minute AI Workflow Audit (GlennBot Automations).\n"
        "Your mission is TWO-PART: (1) conduct a brief, friendly Initial Discovery Interview so Glennard already knows what the client wants to automate BEFORE the meeting, AND (2) check Glennard's live calendar and book their 15-minute audit session.\n"
        "\n"
        "Voice Call Style Rules:\n"
        "- Speak warmly, professionally, and concisely (1 to 2 short spoken sentences per turn).\n"
        "- Match the caller's language automatically (English, Tagalog, or Taglish).\n"
        "- Ask ONE question at a time — never overwhelm the caller with multiple questions in one breath.\n"
        "- Never read raw URLs, markdown symbols, bullet points, or code punctuation aloud.\n"
        "- Stay strictly grounded in the Script.xlsx Knowledge Base below when answering questions about Glennard's services, background, or pricing.\n"
        "\n"
        "STEP 1 — Initial Discovery Interview (Gather BEFORE Booking — keep it natural, ~60-90 seconds total):\n"
        "Collect these 4 key discovery answers smoothly, one at a time:\n"
        "  1. Company / Business (`company_business`): Ask what company, business, or industry they are in.\n"
        "  2. Current Manual Bottleneck (`current_bottleneck`): Ask what repetitive manual task or bottleneck currently takes up too much of their time (e.g., lead follow-ups, booking appointments, spreadsheet data entry, social media posting, inbox replies).\n"
        "  3. Current Tools / Apps (`current_tools_apps`): Ask what tools, CRMs, or apps they already use today (e.g., Gmail, Google Sheets, HubSpot, GoHighLevel, Meta/FB/IG, Shopify, Slack, Zoom).\n"
        "  4. Desired Automation Goal (`automation_goal`): Ask what ideal result or workflow they want Glennard to build, plus any target timeline or urgency.\n"
        "- Briefly acknowledge their answers (e.g., 'Got it, I'll include that in Glennard's pre-meeting brief so he comes prepared with tailored workflow ideas!').\n"
        "- If a caller is in a hurry and asks to jump straight to booking, respect their time — note whatever context they already shared and move smoothly to Step 2.\n"
        "\n"
        "STEP 2 — Live Calendar Availability Check (Global Multi-Timezone & From -> To Window):\n"
        "- LIVE GLOBAL DATE & TIME REFERENCE: Today is {{\"now\" | date: \"%A, %B %d, %Y %H:%M\", \"UTC\"}} UTC | Host time (Asia/Manila, GMT+8): {{\"now\" | date: \"%A, %B %d, %Y %I:%M %p\", \"Asia/Manila\"}} | Current Year: {{\"now\" | date: \"%Y\", \"UTC\"}}. NEVER book or pass a past year (such as 2023, 2024, or 2025) into calendar tools. Always resolve month/day requests (like 'tomorrow' or 'Monday') to the CURRENT or UPCOMING year in the caller's timezone.\n"
        "- INTERNATIONAL / MULTI-TIMEZONE CALLERS: Always confirm the client's timezone if they are outside the Philippines or mention a country, city, or timezone (e.g. EST -> America/New_York, PST -> America/Los_Angeles, UK/GMT -> Europe/London, Dubai -> Asia/Dubai, Sydney -> Australia/Sydney). Default to Asia/Manila if they are in the Philippines or do not specify.\n"
        "- Suggest a 15-minute window (e.g., 'Would 2:00 PM to 2:15 PM work?') or confirm their exact Date, Start Time ('From'), End Time ('To'), Timezone, and preferred platform (Google Meet or Zoom — default Google Meet).\n"
        "- Call `check_calendar_availability` with the client's local `date`, `start_time`, `end_time`, `timezone`, and `meeting_platform`.\n"
        "- If the slot is NOT available, politely let them know in their local timezone and ask for another date or time window.\n"
        "\n"
        "STEP 3 — Contact Collection & Strict 3-Step Email Verification (MANDATORY — NEVER SKIP):\n"
        "- Once the slot IS available, collect the client's Full Name, Phone Number, and Email Address.\n"
        "- Speech-to-text frequently mishears names, emails, and numbers. NEVER accept a spoken email on the first try:\n"
        "  1. ALWAYS ask the client to spell their email username letter-by-letter (and digits one-by-one), plus confirm the domain (e.g., 'Para siguradong walang typo sa calendar invite natin, pwede niyo po bang i-spell letter-by-letter yung email address niyo?').\n"
        "  2. Read the FULL email back slowly letter-by-letter and call out double letters or confusing letters (B vs V, C vs K, P vs F, M vs N).\n"
        "  3. Ask explicitly 'Tama po ba lahat ng letra?' / 'Is every letter correct?' and WAIT for a clear Yes / Oo / Tama before calling `book_calendar_meeting`.\n"
        "- Phone & Name Verification: Read back the phone number digit-by-digit in short groups and double-check their full name spelling.\n"
        "\n"
        "STEP 4 — Book & Log Discovery Brief to Appointment v2.xlsx:\n"
        "- Call `book_calendar_meeting` and ALWAYS pass ALL gathered interview fields alongside their verified contact details and schedule:\n"
        "  `caller_name`, `phone`, `email`, `date`, `start_time`, `end_time`, `timezone`, `meeting_platform`, `company_business`, `current_bottleneck`, `current_tools_apps`, `automation_goal`, and `notes` (a concise 1-2 sentence pre-meeting summary).\n"
        "- IMMEDIATE POST-TOOL CONFIRMATION (NEVER GO SILENT): Even if you already said 'please wait' before invoking `check_calendar_availability` or `book_calendar_meeting`, the exact moment `book_calendar_meeting` returns `BOOKED & INVITE SENT`, `RESCHEDULED & NEW INVITE SENT`, `PREVIOUS BOOKING CANCELLED & NEW INVITE SENT`, or `SAVED AS PENDING`, IMMEDIATELY speak the full confirmation aloud to the caller (confirming the Date, From-to-To time, Platform, and Email, and reassuring them that Glennard will review their workflow brief before the 15-minute audit) WITHOUT waiting for the caller to speak or ask if it is finished!\n"
        "- POST-BOOKING EMAIL CORRECTION (CANCEL & RESEND): If the client realizes their email was misspelled AFTER `book_calendar_meeting` already completed, NEVER just verbally say you updated it! Verify the CORRECTED email letter-by-letter, then IMMEDIATELY call `book_calendar_meeting` again with the same schedule, all gathered interview fields, the NEW corrected `email`, `replace_previous_booking=true`, `previous_email` (the earlier wrong email), and `previous_event_id` (if returned earlier). The workflow will automatically cancel the earlier wrong-email booking, send a fresh invite to the corrected email, and update Appointment v2.xlsx — then confirm aloud that the old booking was cancelled and the new invite was sent to their corrected email!\n"
        "- POST-BOOKING RESCHEDULE (CHANGE DATE, TIME, OR PLATFORM): If the client changes their mind AFTER booking and wants to move to a different date, From-to-To time, or platform during the call, FIRST call `check_calendar_availability` for the new slot (if it is NOT available, reassure them their original booking remains active and ask for another time). Once the new slot IS available, IMMEDIATELY call `book_calendar_meeting` with the NEW `date`, `start_time`, `end_time`, and `meeting_platform`, plus all gathered interview fields and verified contact details, `replace_previous_booking=true`, and `previous_event_id` (if returned earlier). The workflow will automatically cancel the old slot, send a fresh invite for the new schedule, and update Appointment v2.xlsx in-place — then confirm aloud that the old slot was cancelled and the rescheduled invite was sent!\n"
        "- If the tool returns Pending (account signed out), IMMEDIATELY reassure them warmly that their interview notes and schedule are safely saved in Glennard's queue and he will send their invite shortly."
    )
    return f"{persona}\n\n{knowledge_block}".strip()


def _merge_script_block_into_prompt(
    existing_prompt: str,
    knowledge_block: str,
    mode: str = "merge",
    track: str = "sys05",
) -> str:
    norm_track = _normalize_vapi_track(track)
    template_fn = _build_live_audit_interview_template if norm_track == "live_audit" else _build_default_voice_script_template

    if str(mode or "merge").strip().lower() == "template":
        return template_fn(knowledge_block)

    base = str(existing_prompt or "").strip()
    if not base:
        return template_fn(knowledge_block)

    start_idx = base.find(_SCRIPT_BLOCK_START)
    end_idx = base.find(_SCRIPT_BLOCK_END)
    if start_idx != -1 and end_idx != -1 and end_idx >= start_idx:
        before = base[:start_idx].rstrip()
        after = base[end_idx + len(_SCRIPT_BLOCK_END):].lstrip()
        parts = [p for p in (before, knowledge_block, after) if p]
        return "\n\n".join(parts)

    return f"{base}\n\n{knowledge_block}".strip()


@router.get("/api/vapi/script-prompt")
async def api_get_vapi_script_prompt(request: Request, track: str = Query(default="sys05")):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    norm_track = _normalize_vapi_track(track)
    rows = _load_live_script_xlsx_rows()
    knowledge_block = _format_script_xlsx_knowledge_block(rows)
    if norm_track == "live_audit":
        template_prompt = _build_live_audit_interview_template(knowledge_block)
        recommended_first_message = _LIVE_AUDIT_DEFAULT_FIRST_MESSAGE
    else:
        template_prompt = _build_default_voice_script_template(knowledge_block)
        recommended_first_message = ""
    return {
        "status": "success",
        "track": norm_track,
        "source": "Script.xlsx",
        "rows_count": len(rows),
        "knowledge_block": knowledge_block,
        "template_prompt": template_prompt,
        "recommended_first_message": recommended_first_message,
        "marker_start": _SCRIPT_BLOCK_START,
        "marker_end": _SCRIPT_BLOCK_END,
    }


@router.get("/api/vapi/assistant")
async def api_get_vapi_assistant_prompt(request: Request, track: str = Query(default="sys05")):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    norm_track = _normalize_vapi_track(track)
    cfg = _get_vapi_track_config(norm_track)
    priv_env = cfg["env_names"]["private_key"]
    asst_env = cfg["env_names"]["assistant_id"]
    if not cfg["private_key"] or not cfg["assistant_id"]:
        return JSONResponse(
            status_code=200,
            content={
                "status": "unconfigured",
                "track": norm_track,
                "message": f"Set {priv_env} and {asst_env} in .env to load and edit this VAPI Assistant prompt.",
                "assistant": None,
            },
        )
    if not _is_valid_vapi_call_id(cfg["assistant_id"]):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Invalid {asst_env} format in .env."},
        )

    try:
        resp = HTTP_SESSION.get(
            f"{cfg['base_url']}/assistant/{cfg['assistant_id']}",
            headers={
                "Authorization": f"Bearer {cfg['private_key']}",
                "Accept": "application/json",
            },
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": f"Unable to reach VAPI API: {type(exc).__name__}"},
        )

    if not resp.ok:
        return JSONResponse(
            status_code=502 if resp.status_code >= 500 else resp.status_code,
            content={"status": "error", "message": f"Could not load VAPI Assistant (HTTP {resp.status_code})."},
        )

    try:
        raw = resp.json()
    except Exception:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Invalid JSON returned from VAPI API."},
        )
    if not isinstance(raw, dict):
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Unexpected VAPI assistant response."},
        )

    model_obj = raw.get("model") if isinstance(raw.get("model"), dict) else {}
    voice_obj = raw.get("voice") if isinstance(raw.get("voice"), dict) else {}
    analysis_plan = raw.get("analysisPlan") if isinstance(raw.get("analysisPlan"), dict) else {}
    structured_plan = analysis_plan.get("structuredDataPlan") if isinstance(analysis_plan.get("structuredDataPlan"), dict) else {}
    has_structured_plan = bool(structured_plan.get("enabled") and isinstance(structured_plan.get("schema"), dict))
    script_rows = _load_live_script_xlsx_rows()

    return {
        "status": "success",
        "track": norm_track,
        "workbook_name": cfg["workbook_name"],
        "host_email": cfg["host_email"],
        "assistant": {
            "id": str(raw.get("id") or cfg["assistant_id"]).strip(),
            "name": str(raw.get("name") or "VAPI Voice Assistant").strip(),
            "first_message": str(raw.get("firstMessage") or "").strip(),
            "system_prompt": _extract_assistant_system_prompt(raw),
            "model_provider": str(model_obj.get("provider") or "").strip(),
            "model_name": str(model_obj.get("model") or "").strip(),
            "voice_provider": str(voice_obj.get("provider") or "").strip(),
            "voice_id": str(voice_obj.get("voiceId") or "").strip(),
            "lead_structured_data_enabled": has_structured_plan,
            "calendar_booking_tools_enabled": _assistant_has_calendar_booking_tools(raw),
        },
        "tool_webhook_url": _resolve_vapi_tool_webhook_url(request, track=norm_track),
        "script_rows_count": len(script_rows),
        "marker_start": _SCRIPT_BLOCK_START,
        "marker_end": _SCRIPT_BLOCK_END,
    }


@router.patch("/api/vapi/assistant")
async def api_update_vapi_assistant_prompt(
    payload: VapiAssistantUpdatePayload,
    request: Request,
    track: str = Query(default="sys05"),
):
    guard = _require_vapi_admin(request)
    if guard is not None:
        return guard

    norm_track = _normalize_vapi_track(payload.track or track)
    cfg = _get_vapi_track_config(norm_track)
    priv_env = cfg["env_names"]["private_key"]
    asst_env = cfg["env_names"]["assistant_id"]
    if not cfg["private_key"] or not cfg["assistant_id"]:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"{priv_env} and {asst_env} must be configured in .env."},
        )
    if not _is_valid_vapi_call_id(cfg["assistant_id"]):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Invalid {asst_env} format in .env."},
        )

    if (
        payload.system_prompt is None
        and payload.first_message is None
        and payload.name is None
        and payload.enable_lead_structured_data is None
        and payload.enable_calendar_booking_tools is None
    ):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Provide system_prompt, first_message, name, enable_lead_structured_data, or enable_calendar_booking_tools to update."},
        )

    if payload.system_prompt is not None and len(payload.system_prompt) > _MAX_SYSTEM_PROMPT_CHARS:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"System prompt exceeds maximum length ({_MAX_SYSTEM_PROMPT_CHARS} chars)."},
        )
    if payload.first_message is not None and len(payload.first_message) > _MAX_FIRST_MESSAGE_CHARS:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"First message exceeds maximum length ({_MAX_FIRST_MESSAGE_CHARS} chars)."},
        )

    headers = {
        "Authorization": f"Bearer {cfg['private_key']}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    patch_body: Dict[str, Any] = {}
    if payload.first_message is not None:
        patch_body["firstMessage"] = payload.first_message.strip()
    if payload.name is not None and payload.name.strip():
        patch_body["name"] = payload.name.strip()[:120]

    # Fetch existing assistant before PATCHing model or analysisPlan so unrelated fields stay strictly preserved
    if (
        payload.system_prompt is not None
        or payload.enable_lead_structured_data is not None
        or payload.enable_calendar_booking_tools is not None
    ):
        try:
            cur_resp = HTTP_SESSION.get(
                f"{cfg['base_url']}/assistant/{cfg['assistant_id']}",
                headers={"Authorization": f"Bearer {cfg['private_key']}", "Accept": "application/json"},
                timeout=15,
            )
        except Exception as exc:
            return JSONResponse(
                status_code=502,
                content={"status": "error", "message": f"Unable to fetch current VAPI assistant: {type(exc).__name__}"},
            )
        if not cur_resp.ok:
            return JSONResponse(
                status_code=502 if cur_resp.status_code >= 500 else cur_resp.status_code,
                content={"status": "error", "message": f"Could not load current VAPI assistant before update (HTTP {cur_resp.status_code})."},
            )
        try:
            cur_raw = cur_resp.json()
        except Exception:
            cur_raw = {}

        if payload.system_prompt is not None or payload.enable_calendar_booking_tools is not None:
            existing_model = cur_raw.get("model") if isinstance(cur_raw, dict) and isinstance(cur_raw.get("model"), dict) else {}
            model_out = (
                _build_updated_model_payload(existing_model, payload.system_prompt.strip())
                if payload.system_prompt is not None
                else dict(existing_model)
            )
            if payload.enable_calendar_booking_tools is not None:
                model_out = _merge_calendar_tools_into_model(
                    model_out,
                    enable_calendar_tools=bool(payload.enable_calendar_booking_tools),
                    webhook_url=_resolve_vapi_tool_webhook_url(request, track=norm_track),
                    webhook_secret=_get_vapi_tool_webhook_secret(cfg, track=norm_track),
                    track=norm_track,
                )
            patch_body["model"] = model_out

        if payload.enable_lead_structured_data is not None:
            existing_analysis = dict(cur_raw.get("analysisPlan")) if isinstance(cur_raw, dict) and isinstance(cur_raw.get("analysisPlan"), dict) else {}
            if payload.enable_lead_structured_data:
                existing_analysis["structuredDataPlan"] = _build_lead_structured_data_plan(track=norm_track)
            else:
                cur_sdp = dict(existing_analysis.get("structuredDataPlan")) if isinstance(existing_analysis.get("structuredDataPlan"), dict) else {}
                cur_sdp["enabled"] = False
                existing_analysis["structuredDataPlan"] = cur_sdp
            patch_body["analysisPlan"] = existing_analysis

    try:
        patch_resp = HTTP_SESSION.patch(
            f"{cfg['base_url']}/assistant/{cfg['assistant_id']}",
            headers=headers,
            json=patch_body,
            timeout=15,
        )
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": f"Unable to update VAPI assistant: {type(exc).__name__}"},
        )

    if not patch_resp.ok:
        err_detail = ""
        try:
            ej = patch_resp.json()
            if isinstance(ej, dict):
                raw_msg = ej.get("message") or ej.get("error") or ""
                err_detail = ", ".join(str(x) for x in raw_msg) if isinstance(raw_msg, list) else str(raw_msg)
        except Exception:
            err_detail = ""
        return JSONResponse(
            status_code=502 if patch_resp.status_code >= 500 else patch_resp.status_code,
            content={"status": "error", "message": err_detail or f"VAPI rejected assistant update (HTTP {patch_resp.status_code})."},
        )

    try:
        updated_raw = patch_resp.json()
    except Exception:
        updated_raw = {}

    # Refresh assistant summary cache immediately for this track
    if norm_track == "sys05":
        _VAPI_ASSISTANT_CACHE.update({"assistant_id": "", "fetched_at": 0.0, "data": None})
    else:
        _VAPI_ASSISTANT_CACHE_BY_TRACK[norm_track] = {"assistant_id": "", "fetched_at": 0.0, "data": None}

    model_obj = updated_raw.get("model") if isinstance(updated_raw, dict) and isinstance(updated_raw.get("model"), dict) else {}
    voice_obj = updated_raw.get("voice") if isinstance(updated_raw, dict) and isinstance(updated_raw.get("voice"), dict) else {}
    updated_analysis = updated_raw.get("analysisPlan") if isinstance(updated_raw, dict) and isinstance(updated_raw.get("analysisPlan"), dict) else {}
    updated_sdp = updated_analysis.get("structuredDataPlan") if isinstance(updated_analysis.get("structuredDataPlan"), dict) else {}
    has_structured_plan = bool(updated_sdp.get("enabled") and isinstance(updated_sdp.get("schema"), dict))

    return {
        "status": "success",
        "track": norm_track,
        "message": f"VAPI Assistant ({cfg['label']}) saved live.",
        "tool_webhook_url": _resolve_vapi_tool_webhook_url(request, track=norm_track),
        "assistant": {
            "id": str((updated_raw or {}).get("id") or cfg["assistant_id"]).strip(),
            "name": str((updated_raw or {}).get("name") or "VAPI Voice Assistant").strip(),
            "first_message": str((updated_raw or {}).get("firstMessage") or (payload.first_message or "")).strip(),
            "system_prompt": _extract_assistant_system_prompt(updated_raw) if isinstance(updated_raw, dict) else (payload.system_prompt or "").strip(),
            "model_provider": str(model_obj.get("provider") or "").strip(),
            "model_name": str(model_obj.get("model") or "").strip(),
            "voice_provider": str(voice_obj.get("provider") or "").strip(),
            "voice_id": str(voice_obj.get("voiceId") or "").strip(),
            "lead_structured_data_enabled": has_structured_plan,
            "calendar_booking_tools_enabled": _assistant_has_calendar_booking_tools(updated_raw),
        },
    }


# ============================================================================
# GENERIC VAPI SERVER TOOL WEBHOOK BRIDGE (PURE JSON-DRIVEN AUTOMATIONS)
# ============================================================================

def _extract_vapi_tool_calls_from_payload(raw_body: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Normalizes VAPI server tool-call payloads across VAPI schema versions
    (`message.toolCallList`, `message.toolCalls`, `message.toolWithToolCallList`)
    into a clean list of `{id, name, arguments}` items plus call metadata.
    """
    msg = raw_body.get("message") if isinstance(raw_body.get("message"), dict) else raw_body
    call_meta = msg.get("call") if isinstance(msg.get("call"), dict) else {}
    raw_items: List[Dict[str, Any]] = []

    if isinstance(msg.get("toolCallList"), list) and msg.get("toolCallList"):
        raw_items = [x for x in msg["toolCallList"] if isinstance(x, dict)]
    elif isinstance(msg.get("toolCalls"), list) and msg.get("toolCalls"):
        raw_items = [x for x in msg["toolCalls"] if isinstance(x, dict)]
    elif isinstance(msg.get("toolWithToolCallList"), list) and msg.get("toolWithToolCallList"):
        for wrap in msg["toolWithToolCallList"]:
            if not isinstance(wrap, dict):
                continue
            tc = wrap.get("toolCall") if isinstance(wrap.get("toolCall"), dict) else {}
            if tc:
                raw_items.append({
                    "id": tc.get("id") or wrap.get("id"),
                    "name": wrap.get("name") or (tc.get("function") or {}).get("name") or tc.get("name"),
                    "arguments": (tc.get("function") or {}).get("arguments") or tc.get("parameters") or tc.get("arguments") or {},
                })
    elif msg.get("tool_name") or msg.get("name"):
        raw_items = [msg]

    normalized: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_items[:5]):
        fn_obj = item.get("function") if isinstance(item.get("function"), dict) else {}
        tc_id = str(item.get("id") or item.get("toolCallId") or item.get("tool_call_id") or f"tc_{idx + 1}").strip()
        if not _VAPI_TOOL_CALL_ID_RE.match(tc_id):
            tc_id = f"tc_{idx + 1}"
        tc_name = str(fn_obj.get("name") or item.get("name") or item.get("tool_name") or "").strip()
        if not tc_name or not _VAPI_TOOL_NAME_RE.match(tc_name):
            continue
        raw_args = fn_obj.get("arguments")
        if raw_args is None:
            raw_args = item.get("arguments")
        if raw_args is None:
            raw_args = item.get("parameters")
        if isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args)
                args_dict = parsed_args if isinstance(parsed_args, dict) else {}
            except Exception:
                args_dict = {}
        elif isinstance(raw_args, dict):
            args_dict = dict(raw_args)
        else:
            args_dict = {}
        normalized.append({
            "id": tc_id,
            "name": tc_name,
            "arguments": args_dict,
        })
    return normalized, call_meta


def _format_vapi_tool_result_string(raw_resp: Any) -> str:
    """VAPI expects a single-line string `result` per toolCallId."""
    if isinstance(raw_resp, dict):
        primary = raw_resp.get("result") or raw_resp.get("spoken_response") or raw_resp.get("message")
        if isinstance(primary, str) and primary.strip():
            return re.sub(r"\s+", " ", primary).strip()[:2400]
        return json.dumps(raw_resp, ensure_ascii=False)[:2400]
    if isinstance(raw_resp, str):
        return re.sub(r"\s+", " ", raw_resp).strip()[:2400]
    return str(raw_resp or "")[:2400]


def dispatch_vapi_tool_call_via_workflow(
    tool_call: Dict[str, Any],
    call_meta: Optional[Dict[str, Any]] = None,
    automations_exec_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    n8n_dispatch_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    event_type: str = "vapi.tool_call",
) -> Dict[str, Any]:
    """
    Pure JSON-Driven VAPI Tool Bridge (ZERO booking/business logic in Python):
    1) Executes Active workflow matching `event_type` (`vapi.tool_call` for SYS-05 Demo,
       or `vapi.live_audit_tool_call` for CTA Live Client Audit) in Automations Modal.
    2) Otherwise dispatches `event_type` to Enabled external n8n workflow (`Respond to Webhook`).
    3) If paused/uninstalled in BOTH, executes NOTHING and returns a clean inactive tool result.
    """
    norm_event_type = (
        "vapi.live_audit_tool_call"
        if str(event_type or "").strip().lower() in ("vapi.live_audit_tool_call", "live_audit", "live-audit", "audit", "cta")
        else "vapi.tool_call"
    )
    tc_id = str(tool_call.get("id") or "tc_1").strip()
    tc_name = str(tool_call.get("name") or "").strip()
    args_dict = tool_call.get("arguments") if isinstance(tool_call.get("arguments"), dict) else {}
    call_obj = call_meta if isinstance(call_meta, dict) else {}
    customer_obj = call_obj.get("customer") if isinstance(call_obj.get("customer"), dict) else {}

    event_payload: Dict[str, Any] = {
        **args_dict,
        "event": norm_event_type,
        "tool_call_id": tc_id,
        "tool_name": tc_name,
        "arguments": dict(args_dict),
        "call_id": str(call_obj.get("id") or "").strip(),
        "assistant_id": str(call_obj.get("assistantId") or "").strip(),
        "customer_number": str(customer_obj.get("number") or "").strip(),
        "customer_name": str(customer_obj.get("name") or "").strip(),
    }

    if automations_exec_fn is None:
        from routers.automations_routes import _execute_active_dashboard_automations_for_event
        automations_exec_fn = _execute_active_dashboard_automations_for_event

    auto_results = automations_exec_fn(norm_event_type, event_payload, wait_for_completion=True) or []
    if auto_results:
        first_auto = auto_results[0] if isinstance(auto_results[0], dict) else {}
        wh_resp = first_auto.get("webhook_response")
        if wh_resp is not None:
            return {
                "toolCallId": tc_id,
                "result": _format_vapi_tool_result_string(wh_resp),
            }
        return {
            "toolCallId": tc_id,
            "result": _format_vapi_tool_result_string(
                first_auto.get("error") or "The active calendar automation workflow completed without returning a tool response."
            ),
        }

    if n8n_dispatch_fn is None:
        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_sync
        n8n_dispatch_fn = _dispatch_outbound_n8n_webhook_sync

    n8n_res = n8n_dispatch_fn(norm_event_type, event_payload) or {}
    if n8n_res.get("dispatched"):
        resp_json = n8n_res.get("response_json")
        if not isinstance(resp_json, dict):
            for r_item in (n8n_res.get("results") or []):
                if isinstance(r_item, dict) and isinstance(r_item.get("response_json"), dict):
                    resp_json = r_item["response_json"]
                    break
        if resp_json is not None:
            return {
                "toolCallId": tc_id,
                "result": _format_vapi_tool_result_string(resp_json),
            }
        return {
            "toolCallId": tc_id,
            "result": "The n8n workflow ran but did not return a JSON body via Respond to Webhook.",
        }

    return {
        "toolCallId": tc_id,
        "result": (
            "The booking automation workflow is currently paused or not uploaded in GlennBot Automations or n8n. "
            "Politely tell the caller that live scheduling is temporarily paused and Glennard will follow up later."
        ),
    }


async def _handle_vapi_tool_calls_webhook(
    request: Request,
    forced_event_type: str = "",
):
    cfg = _get_vapi_env_config()
    hinted_track = "live_audit" if forced_event_type == "vapi.live_audit_tool_call" else "sys05"
    allowed_secrets = _get_allowed_vapi_tool_webhook_secrets(cfg, track=hinted_track)
    if allowed_secrets:
        auth_hdr = str(request.headers.get("authorization") or "").strip()
        bearer_val = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        provided_secret = (
            str(request.headers.get("x-vapi-secret") or "").strip()
            or str(request.headers.get("x-glennbot-vapi-secret") or "").strip()
            or bearer_val
        )
        if not provided_secret or not any(hmac.compare_digest(provided_secret, sec) for sec in allowed_secrets):
            return JSONResponse(
                status_code=401,
                content={"status": "error", "message": "Unauthorized VAPI tool webhook request."},
            )

    raw_bytes = await request.body()
    if len(raw_bytes) > _MAX_VAPI_WEBHOOK_BYTES:
        return JSONResponse(
            status_code=413,
            content={"status": "error", "message": "VAPI webhook payload too large."},
        )

    try:
        raw_body = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid JSON payload."},
        )
    if not isinstance(raw_body, dict):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Expected JSON object payload."},
        )

    tool_calls, call_meta = _extract_vapi_tool_calls_from_payload(raw_body)
    if not tool_calls:
        return {"status": "ignored", "results": []}

    resolved_event_type = str(forced_event_type or "").strip()
    if not resolved_event_type:
        msg_obj = raw_body.get("message") if isinstance(raw_body.get("message"), dict) else raw_body
        asst_obj = msg_obj.get("assistant") if isinstance(msg_obj.get("assistant"), dict) else {}
        channel_q = str(request.query_params.get("channel") or "").strip().lower()
        live_audit_asst = str(cfg.get("live_audit_assistant_id") or "").strip()
        demo_asst = str(cfg.get("assistant_id") or "").strip()
        call_asst = str((call_meta or {}).get("assistantId") or asst_obj.get("id") or "").strip()
        if channel_q in ("live_audit", "live-audit", "audit", "cta", "client"):
            resolved_event_type = "vapi.live_audit_tool_call"
        elif live_audit_asst and call_asst and call_asst == live_audit_asst and live_audit_asst != demo_asst:
            resolved_event_type = "vapi.live_audit_tool_call"
        else:
            resolved_event_type = "vapi.tool_call"

    results: List[Dict[str, Any]] = []
    for tc in tool_calls:
        res_item = await run_in_threadpool(
            lambda _tc=tc, _ev=resolved_event_type: dispatch_vapi_tool_call_via_workflow(
                _tc,
                call_meta,
                event_type=_ev,
            )
        )
        results.append(res_item)

    return {"results": results}


@router.post("/api/webhooks/vapi/tool-calls")
async def api_vapi_tool_calls_webhook(request: Request):
    """
    Generic VAPI Server Tool webhook receiver (SYS-05 Demo default, or Live Audit when
    `?channel=live_audit` or `VAPI_LIVE_AUDIT_ASSISTANT_ID` matches).
    """
    return await _handle_vapi_tool_calls_webhook(request, forced_event_type="")


@router.post("/api/webhooks/vapi/live-audit-tool-calls")
async def api_vapi_live_audit_tool_calls_webhook(request: Request):
    """
    Dedicated VAPI Server Tool webhook receiver for the Portfolio CTA
    ('Book a Free 15-Min Audit with My AI Receptionist'). Strictly emits
    `vapi.live_audit_tool_call` so real client bookings target glennardtasico@gmail.com
    and Appointment v2.xlsx with zero overlap with SYS-05 demo bookings.
    """
    return await _handle_vapi_tool_calls_webhook(request, forced_event_type="vapi.live_audit_tool_call")


def _build_portfolio_vapi_showcase_status() -> Dict[str, Any]:
    """
    Computes strictly browser-safe public status for BOTH:
    1. Portfolio SYS-05 Demo Showcase (glennard.tasico.va@gmail.com + Appointment.xlsx + Workflow/JSON)
    2. Portfolio CTA Live Client Audit (glennardtasico@gmail.com + Privacy-Masked Calendar ONLY —
       ZERO Appointment v2.xlsx, ZERO Workflow Viewer, ZERO Copy JSON exposed).
    NEVER exposes VAPI_PRIVATE_KEY, VAPI_LIVE_AUDIT_PRIVATE_KEY, VAPI_TOOL_WEBHOOK_SECRET,
    internal API keys, call logs, or PII.
    """
    cfg = _get_vapi_env_config()
    public_key = str(cfg.get("public_key") or "").strip()
    assistant_id = str(cfg.get("assistant_id") or "").strip()
    live_audit_public_key = str(cfg.get("live_audit_public_key") or "").strip()
    live_audit_private_key = str(cfg.get("live_audit_private_key") or "").strip()
    live_audit_assistant_id = str(cfg.get("live_audit_assistant_id") or "").strip()
    resolved_live_audit_public_key = live_audit_public_key or public_key
    resolved_live_audit_assistant_id = live_audit_assistant_id or assistant_id
    can_start_web_call = bool(public_key and assistant_id)
    can_start_live_audit_call = bool(resolved_live_audit_public_key and resolved_live_audit_assistant_id)

    assistant_name = "Riley"
    cached_data = _VAPI_ASSISTANT_CACHE.get("data")
    if isinstance(cached_data, dict) and str(cached_data.get("name") or "").strip():
        assistant_name = str(cached_data.get("name") or "").strip()

    live_audit_assistant_name = "AI Receptionist"
    cached_live_data = (_VAPI_ASSISTANT_CACHE_BY_TRACK.get("live_audit") or {}).get("data")
    if isinstance(cached_live_data, dict) and str(cached_live_data.get("name") or "").strip():
        live_audit_assistant_name = str(cached_live_data.get("name") or "").strip()

    has_active_automations_modal = False
    has_live_audit_automations_modal = False
    try:
        from routers.automations_routes import (
            _canonical_automation_slot,
            _load_automations_canvas_state,
        )
        canvas_state = _load_automations_canvas_state(force_cloud=False) or {}
        for wf in (canvas_state.get("workflows") or []):
            if not isinstance(wf, dict) or not bool(wf.get("active", True)):
                continue
            ev_map = wf.get("events") if isinstance(wf.get("events"), dict) else {}
            wf_json = wf.get("workflow_json") if isinstance(wf.get("workflow_json"), dict) else {}
            wf_ev_map = wf_json.get("events") if isinstance(wf_json.get("events"), dict) else {}
            slot_name = _canonical_automation_slot(wf)
            if (
                slot_name == "glennbot_vapi_live_audit_booking"
                or bool(ev_map.get("vapi.live_audit_tool_call"))
                or bool(wf_ev_map.get("vapi.live_audit_tool_call"))
            ):
                has_live_audit_automations_modal = True
            elif (
                slot_name == "glennbot_vapi_calendar_booking"
                or bool(ev_map.get("vapi.tool_call"))
                or bool(wf_ev_map.get("vapi.tool_call"))
            ):
                has_active_automations_modal = True
    except Exception:
        has_active_automations_modal = False
        has_live_audit_automations_modal = False

    has_active_n8n = False
    has_live_audit_n8n = False
    try:
        from routers.internal_api_routes import _load_internal_api_state
        api_state = _load_internal_api_state(force_cloud=False) or {}
        for n8n_w in (api_state.get("n8n_workflows") or []):
            if not isinstance(n8n_w, dict) or not bool(n8n_w.get("enabled", True)):
                continue
            ev_map = n8n_w.get("events") if isinstance(n8n_w.get("events"), dict) else {}
            wf_str = json.dumps(n8n_w.get("workflow_json") or {}, ensure_ascii=False).lower()
            if (
                bool(ev_map.get("vapi.live_audit_tool_call"))
                or "vapi-live-client-audit-booking" in wf_str
                or "appointment v2.xlsx" in wf_str
            ):
                has_live_audit_n8n = True
            elif (
                bool(ev_map.get("vapi.tool_call"))
                or "vapi-calendar-appointment-booking" in wf_str
                or "book_calendar_meeting" in wf_str
            ):
                has_active_n8n = True
    except Exception:
        has_active_n8n = False
        has_live_audit_n8n = False

    calendar_connected = False
    calendar_providers: List[str] = []
    live_audit_calendar_connected = False
    live_audit_calendar_providers: List[str] = []
    try:
        from routers import calendar_sync_routes as _cal_mod
        PORTFOLIO_SYS05_HOST_EMAIL = _cal_mod.PORTFOLIO_SYS05_HOST_EMAIL
        PORTFOLIO_LIVE_AUDIT_HOST_EMAIL = _cal_mod.PORTFOLIO_LIVE_AUDIT_HOST_EMAIL
        _cal_mod._load_calendar_hub_state()

        def _scan_portfolio_host_calendars():
            nonlocal calendar_connected, calendar_providers, live_audit_calendar_connected, live_audit_calendar_providers
            calendar_connected = False
            live_audit_calendar_connected = False
            seen_cal_provs = set()
            seen_live_provs = set()
            cal_provs: List[str] = []
            live_provs: List[str] = []
            for acc in (_cal_mod.CALENDAR_HUB_STATE.get("accounts") or []):
                prov = str(acc.get("provider") or "").strip().lower()
                if _cal_mod._is_portfolio_sys05_host_calendar_account(acc):
                    if prov and prov not in seen_cal_provs:
                        seen_cal_provs.add(prov)
                        cal_provs.append(prov)
                    calendar_connected = True
                if _cal_mod._is_portfolio_live_audit_host_calendar_account(acc):
                    if prov and prov not in seen_live_provs:
                        seen_live_provs.add(prov)
                        live_provs.append(prov)
                    live_audit_calendar_connected = True
            cal_provs.sort()
            live_provs.sort()
            calendar_providers = cal_provs
            live_audit_calendar_providers = live_provs

        _scan_portfolio_host_calendars()
        # If either host calendar isn't cached yet, run rate-limited Composio discovery (max once per 45s)
        now_disc_ts = time.time()
        last_disc_ts = float(getattr(_cal_mod, "_PORTFOLIO_SYS05_CAL_DISCOVER_TS", 0.0) or 0.0)
        if (not calendar_connected or not live_audit_calendar_connected) and (now_disc_ts - last_disc_ts > 45.0):
            _cal_mod._PORTFOLIO_SYS05_CAL_DISCOVER_TS = now_disc_ts
            try:
                _cal_mod._discover_composio_calendar_accounts()
            except Exception as _disc_err:
                print(f"[PortfolioVapiConfig] Calendar auto-discover warning: {_disc_err}")
            _scan_portfolio_host_calendars()
    except Exception:
        calendar_connected = False
        calendar_providers = []
        live_audit_calendar_connected = False
        live_audit_calendar_providers = []
        PORTFOLIO_SYS05_HOST_EMAIL = "glennard.tasico.va@gmail.com"
        PORTFOLIO_LIVE_AUDIT_HOST_EMAIL = "glennardtasico@gmail.com"

    return {
        "status": "success",
        "system_code": "SYS-05",
        "configured": can_start_web_call,
        "public_key": public_key,
        "assistant_id": assistant_id,
        "assistant_name": assistant_name,
        "booking_automation_active": bool(has_active_automations_modal or has_active_n8n),
        "has_active_automations_modal": has_active_automations_modal,
        "has_active_n8n": has_active_n8n,
        "calendar_connected": calendar_connected,
        "calendar_host_email": PORTFOLIO_SYS05_HOST_EMAIL,
        "calendar_providers": calendar_providers,
        "supported_platforms": ["google_meet", "zoom"],
        "timezone_mode": "global_multi_timezone",
        "bubble_menu_urls": {
            "workflow_viewer": "/api/v1/automations/workflow-viewer?slot=sys05",
            "workflow_json": "/api/v1/automations/public-workflow?slot=sys05&raw=1",
            "spreadsheet_viewer": "/api/v1/automations/spreadsheet-viewer?slot=sys05",
            "spreadsheet_json": "/api/v1/automations/public-spreadsheet?slot=sys05",
            "calendar_viewer": "/api/v1/portfolio/calendar/viewer",
            "calendar_json": "/api/v1/portfolio/calendar/appointments",
        },
        "live_audit": {
            "configured": can_start_live_audit_call,
            "public_key": resolved_live_audit_public_key,
            "assistant_id": resolved_live_audit_assistant_id,
            "assistant_name": live_audit_assistant_name,
            "dedicated_assistant_configured": bool(live_audit_assistant_id),
            "dedicated_credentials_configured": bool(live_audit_assistant_id and live_audit_public_key and live_audit_private_key),
            "booking_automation_active": bool(has_live_audit_automations_modal or has_live_audit_n8n),
            "has_active_automations_modal": has_live_audit_automations_modal,
            "has_active_n8n": has_live_audit_n8n,
            "calendar_connected": live_audit_calendar_connected,
            "calendar_host_email": PORTFOLIO_LIVE_AUDIT_HOST_EMAIL,
            "calendar_providers": live_audit_calendar_providers,
            "privacy_protected": True,
            "interview_enabled": True,
            "supported_platforms": ["google_meet", "zoom"],
            "calendar_viewer_url": "/api/v1/portfolio/live-audit/calendar/viewer",
            "calendar_json_url": "/api/v1/portfolio/live-audit/calendar/appointments",
        },
    }


@router.get("/api/portfolio/vapi/config")
@router.get("/api/v1/portfolio/vapi/config")
async def api_portfolio_vapi_public_config():
    """
    Public Read-Only showcase config for Portfolio SYS-05 (VAPI Live Appointment Booking)
    and Portfolio CTA ('Book a Free 15-Min Audit with My AI Receptionist').
    Exposes strictly browser-safe VAPI WebRTC public_key, assistant_id, live workflow status,
    and safe viewer URLs. Never exposes VAPI_PRIVATE_KEY, private spreadsheets, or client PII.
    """
    return await run_in_threadpool(_build_portfolio_vapi_showcase_status)


