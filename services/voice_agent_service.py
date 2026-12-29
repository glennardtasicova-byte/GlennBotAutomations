import base64
import io
import os
import re
import struct
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from services.ai_service import (
    _extract_gemini_non_thought_text,
    build_gemini_generate_content_request,
    get_gemini_api_key,
    is_vertex_express_api_key,
)

ALLOWED_VOICE_NAMES = ("Kore", "Puck", "Charon", "Fenrir", "Zephyr")
DEFAULT_VOICE_NAME = "Kore"

ALLOWED_AUDIO_MIME_TYPES = {
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/aac",
    "audio/flac",
}

MAX_AUDIO_BASE64_CHARS = 11_000_000  # ~8 MB decoded audio
MAX_TRANSCRIPT_CHARS = 2000
MAX_HISTORY_TURNS = 8

_BOOKING_INTENT_RE = re.compile(
    r"\b("
    r"book(?:\s+a)?(?:\s+(?:call|demo|meeting|appointment|consultation|slot))?|"
    r"schedule(?:\s+a)?(?:\s+(?:call|demo|meeting|appointment|consultation))?|"
    r"appointment|consultation|discovery\s+call|set\s+a\s+(?:call|meeting)|"
    r"google\s+meet|zoom\s+call|calendar\s+slot|pa-?book|pa-?schedule|magpa-?schedule"
    r")\b",
    re.IGNORECASE,
)


def normalize_voice_name(raw: Any) -> str:
    val = str(raw or "").strip()
    for allowed in ALLOWED_VOICE_NAMES:
        if val.lower() == allowed.lower():
            return allowed
    return DEFAULT_VOICE_NAME


def normalize_audio_mime(raw: Any) -> str:
    clean = str(raw or "audio/webm").split(";")[0].strip().lower()
    if clean in ALLOWED_AUDIO_MIME_TYPES:
        return clean
    return "audio/webm"


def strip_markdown_for_speech(text: str) -> str:
    """Strips markdown syntax and raw URLs so TTS sounds natural and conversational."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\*([^*]+)\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"^\s*[-*•]\s+", "", s, flags=re.MULTILINE)
    s = re.sub(r"^\s*#+\s+", "", s, flags=re.MULTILINE)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", s)
    s = re.sub(r"https?://\S+", "our live portfolio page", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


_TAGALOG_WORDS = {
    "ang", "ng", "mga", "sa", "na", "pa", "po", "opo", "ba", "kasi", "naman", "lang",
    "ako", "ikaw", "ka", "ko", "mo", "natin", "namin", "niya", "nila", "kami", "kayo", "sila",
    "ano", "anong", "paano", "pano", "magkano", "bakit", "kailan", "saan", "sino",
    "pwede", "puwede", "gusto", "kailangan", "salamat", "kumusta", "kamusta", "maayos",
    "hindi", "oo", "meron", "mayroon", "wala", "yung", "ung", "dito", "doon", "dyan", "diyan",
    "naka", "paki", "pakisabi", "tulong", "tulungan", "matulungan", "pagtanong", "ginagawa",
    "trabaho", "proyekto", "negosyo", "usap", "kausap", "sabihin", "itanong", "talaga",
    "ngayon", "bukas", "kanina", "mamaya", "sige", "ayos", "magandang", "umaga", "hapon", "gabi",
    "mabuti", "masaya", "para", "kung", "kapag", "pag", "pero", "dahil", "kaya", "rin", "din",
}

_SPANISH_WORDS = {
    "hola", "gracias", "como", "estas", "quiero", "necesito", "precio", "buenos", "dias",
    "puedo", "ayuda", "proyecto", "automatizacion", "si", "claro", "por", "favor", "donde",
}

_VTT_TIMESTAMP_RE = re.compile(
    r"(?:^|\s)\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?\s*(?:-->\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)?(?=\s|$)"
)


def clean_stt_transcript(text: str) -> str:
    """Removes stray WebVTT/SRT timestamps (e.g. '0:01.385 --> 0:02.135') from audio transcriptions."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = _VTT_TIMESTAMP_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def detect_speech_language(text: str) -> Tuple[str, str]:
    """Auto-detects spoken language and returns (bcp47_lang_code, human_label).
    Used for both Gemini Neural TTS pronunciation guidance and browser SpeechSynthesis fallback.
    """
    raw = str(text or "").strip()
    if not raw:
        return "en-US", "English"
    if re.search(r"[\u3040-\u30ff]", raw):
        return "ja-JP", "Japanese"
    if re.search(r"[\uac00-\ud7af]", raw):
        return "ko-KR", "Korean"
    if re.search(r"[\u4e00-\u9fff]", raw):
        return "zh-CN", "Chinese"
    if re.search(r"[\u0600-\u06ff]", raw):
        return "ar-SA", "Arabic"

    words = re.findall(r"[a-zA-Z\u00c0-\u024f']+", raw.lower())
    tl_hits = sum(1 for w in words if w in _TAGALOG_WORDS)
    es_hits = sum(1 for w in words if w in _SPANISH_WORDS)
    if tl_hits >= 1 and tl_hits >= es_hits:
        return "fil-PH", "Tagalog / Taglish"
    if es_hits >= 2 and es_hits > tl_hits:
        return "es-ES", "Spanish"
    return "en-US", "English"


_TTS_DIAG_LOCK = threading.Lock()
_LAST_TTS_DIAGNOSTIC: Dict[str, Any] = {
    "tts_provider": "",
    "tts_quota_exhausted": False,
    "tts_fallback_reason": "",
    "tts_status_message": "",
    "updated_at": 0.0,
}


def _record_tts_diagnostic(
    tts_provider: str,
    quota_exhausted: bool,
    fallback_reason: str,
    status_message: str,
) -> None:
    with _TTS_DIAG_LOCK:
        _LAST_TTS_DIAGNOSTIC.update(
            {
                "tts_provider": str(tts_provider or ""),
                "tts_quota_exhausted": bool(quota_exhausted),
                "tts_fallback_reason": str(fallback_reason or ""),
                "tts_status_message": str(status_message or ""),
                "updated_at": time.time(),
            }
        )


def get_last_tts_diagnostic(max_age_seconds: float = 300.0) -> Dict[str, Any]:
    with _TTS_DIAG_LOCK:
        snap = dict(_LAST_TTS_DIAGNOSTIC)
    age = time.time() - float(snap.get("updated_at") or 0.0)
    if not snap.get("updated_at") or age > max_age_seconds:
        return {
            "tts_provider": "",
            "tts_quota_exhausted": False,
            "tts_fallback_reason": "",
            "tts_status_message": "",
        }
    return {
        "tts_provider": snap.get("tts_provider") or "",
        "tts_quota_exhausted": bool(snap.get("tts_quota_exhausted", False)),
        "tts_fallback_reason": snap.get("tts_fallback_reason") or "",
        "tts_status_message": snap.get("tts_status_message") or "",
    }


def detect_booking_intent(transcript: str, reply_text: str = "") -> bool:
    combined = f"{transcript or ''} {reply_text or ''}"
    return bool(_BOOKING_INTENT_RE.search(combined))


def wrap_pcm16_to_wav_base64(
    pcm_bytes: bytes,
    sample_rate: int = 24000,
    channels: int = 1,
    bits_per_sample: int = 16,
) -> str:
    """Wraps raw 16-bit PCM bytes into a standard 44-byte RIFF WAV container.
    If the payload already starts with a RIFF header, returns it unchanged.
    """
    if not pcm_bytes:
        return ""
    if len(pcm_bytes) >= 12 and pcm_bytes[:4] == b"RIFF" and pcm_bytes[8:12] == b"WAVE":
        return base64.b64encode(pcm_bytes).decode("ascii")

    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    data_size = len(pcm_bytes)
    riff_size = 36 + data_size

    buf = io.BytesIO()
    buf.write(b"RIFF")
    buf.write(struct.pack("<I", riff_size))
    buf.write(b"WAVE")
    buf.write(b"fmt ")
    buf.write(struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, block_align, bits_per_sample))
    buf.write(b"data")
    buf.write(struct.pack("<I", data_size))
    buf.write(pcm_bytes)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_interactions_output_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    out_txt = data.get("output_text")
    if isinstance(out_txt, str) and out_txt.strip():
        return out_txt.strip()
    outputs = data.get("outputs") or data.get("steps") or []
    parts: List[str] = []
    if isinstance(outputs, list):
        for item in outputs:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item.get("content"), list):
                for blk in item["content"]:
                    if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                        parts.append(blk["text"])
    return " ".join(p.strip() for p in parts if p and p.strip()).strip()


def _extract_interactions_output_audio(data: Any) -> Tuple[str, str]:
    """Returns (base64_audio, mime_type) from a Gemini v1beta Interactions response."""
    if not isinstance(data, dict):
        return "", ""
    out_audio = data.get("output_audio")
    if isinstance(out_audio, dict) and isinstance(out_audio.get("data"), str) and out_audio["data"].strip():
        return out_audio["data"].strip(), str(out_audio.get("mime_type") or "audio/wav").strip()
    outputs = data.get("outputs") or data.get("steps") or []
    if isinstance(outputs, list):
        for item in reversed(outputs):
            if not isinstance(item, dict):
                continue
            if item.get("type") == "audio" and isinstance(item.get("data"), str) and item["data"].strip():
                return item["data"].strip(), str(item.get("mime_type") or "audio/wav").strip()
            if isinstance(item.get("content"), list):
                for blk in reversed(item["content"]):
                    if isinstance(blk, dict) and blk.get("type") == "audio" and isinstance(blk.get("data"), str) and blk["data"].strip():
                        return blk["data"].strip(), str(blk.get("mime_type") or "audio/wav").strip()
    return "", ""


def transcribe_voice_audio(
    audio_base64: str,
    audio_mime_type: str = "audio/webm",
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[str, str]:
    """Transcribes caller audio using Gemini (`gemini-3.5-transcribe` with fast model failover).
    Returns (transcript_text, model_used).
    """
    key = str(api_key if api_key is not None else get_gemini_api_key() or "").strip()
    if not key:
        raise ValueError("GEMINI_API_KEY is not configured on the server.")
    clean_b64 = re.sub(r"^data:[^;]+;base64,", "", str(audio_base64 or "").strip(), flags=re.IGNORECASE)
    if not clean_b64:
        raise ValueError("Empty audio payload.")
    if len(clean_b64) > MAX_AUDIO_BASE64_CHARS:
        raise ValueError("Audio clip exceeds the 8 MB maximum size limit.")

    mime = normalize_audio_mime(audio_mime_type)
    http_post = post_fn or requests.post

    # 1) Prefer Gemini 3.5 Transcribe via v1beta Interactions API (standard AI Studio key)
    if not is_vertex_express_api_key(key):
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/interactions?key={key}"
            payload = {
                "model": "gemini-3.5-transcribe",
                "input": [
                    {"type": "audio", "data": clean_b64, "mime_type": mime},
                    {
                        "type": "text",
                        "text": (
                            "Transcribe this spoken message accurately in the exact language spoken "
                            "(English, Tagalog, Taglish, Arabic, Spanish, etc.). "
                            "Return ONLY the clean transcript text with no labels or commentary."
                        ),
                    },
                ],
                "store": False,
            }
            resp = http_post(
                url,
                headers={"Content-Type": "application/json", "User-Agent": "aistudio-build"},
                json=payload,
                timeout=25,
            )
            if getattr(resp, "status_code", 0) == 200:
                txt = clean_stt_transcript(_extract_interactions_output_text(resp.json()))
                if txt:
                    return txt[:MAX_TRANSCRIPT_CHARS], "gemini-3.5-transcribe"
        except Exception:
            pass

    # 2) Fallback: inline audio transcription on .env GEMINI_MODEL -> fast Flash models
    preferred_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    candidates: List[str] = []
    for m in [preferred_model, "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]:
        if m and m not in candidates:
            candidates.append(m)

    parts = [
        {"inlineData": {"mimeType": mime, "data": clean_b64}},
        {
            "text": (
                "Transcribe this spoken audio accurately in the exact language spoken "
                "(English, Tagalog, Taglish, Arabic, Spanish, etc.). "
                "Output ONLY the raw spoken words with zero timestamps, labels, or commentary."
            )
        },
    ]

    last_err = "Audio transcription failed."
    for model_name in candidates:
        try:
            url, headers, payload = build_gemini_generate_content_request(
                model_name=model_name,
                api_key=key,
                parts=parts,
                generation_config={"temperature": 0.1, "maxOutputTokens": 512},
            )
            headers["User-Agent"] = "aistudio-build"
            resp = http_post(url, headers=headers, json=payload, timeout=25)
            if getattr(resp, "status_code", 0) == 200:
                data = resp.json()
                cands = data.get("candidates") or []
                if cands:
                    cand_parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
                    txt = clean_stt_transcript(_extract_gemini_non_thought_text(cand_parts))
                    if txt:
                        return txt[:MAX_TRANSCRIPT_CHARS], model_name
            else:
                last_err = f"HTTP {getattr(resp, 'status_code', 500)}"
        except Exception as exc:
            last_err = str(exc)

    raise RuntimeError(f"Could not transcribe caller audio ({last_err}).")


def _search_script_knowledge(query_text: str, top_k: int = 4) -> Tuple[List[Dict[str, Any]], str]:
    """Searches Script.xlsx via PostgreSQL pgvector Hybrid RAG with safe canonical fallback."""
    clean_q = re.sub(r"\s+", " ", str(query_text or "")).strip()
    if not clean_q:
        return [], "none"

    try:
        from services.rag_vector_service import run_rag_search_payload

        res = run_rag_search_payload(
            query_text=clean_q,
            source_name="Script.xlsx",
            top_k=top_k,
            min_similarity=0.35,
            include_rows=False,
        )
        matches = res.get("matches") or []
        engine = str(res.get("search_engine") or ("pgvector_hnsw" if res.get("pgvector_enabled") else "keyword"))
        if matches:
            return matches[:top_k], engine
    except Exception:
        pass

    # Lightweight keyword fallback against canonical Script.xlsx rows (e.g. offline/unit tests)
    try:
        from routers.spreadsheet_routes import _build_fresh_script_xlsx_cells

        fresh_cells = _build_fresh_script_xlsx_cells()
        q_tokens = {w for w in re.findall(r"[a-z0-9+]+", clean_q.lower()) if len(w) >= 3}
        scored: List[Tuple[float, Dict[str, Any]]] = []
        row_nums = sorted({
            int(k[1:]) for k in fresh_cells.keys()
            if len(k) >= 2 and k[0] in ("A", "B") and k[1:].isdigit() and int(k[1:]) >= 2
        })
        for row_num in row_nums:
            kw = str(fresh_cells.get(f"A{row_num}") or "").strip()
            ans = str(fresh_cells.get(f"B{row_num}") or "").strip()
            if not kw or not ans:
                continue
            hay = f"{kw} {ans}".lower()
            hits = sum(1 for tok in q_tokens if tok in hay)
            if hits > 0:
                score = min(0.95, 0.35 + (hits / max(1, len(q_tokens))) * 0.6)
                scored.append(
                    (
                        score,
                        {
                            "row_number": row_num,
                            "keywords": kw,
                            "answer": ans,
                            "similarity": round(score, 4),
                        },
                    )
                )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:top_k]], "canonical_keyword_fallback"
    except Exception:
        return [], "none"


def generate_voice_grounded_reply(
    transcript: str,
    rag_matches: List[Dict[str, Any]],
    caller_name: str = "Visitor",
    history: Optional[List[Dict[str, str]]] = None,
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[str, str]:
    """Generates a concise, natural spoken first-person reply strictly grounded in Script.xlsx RAG."""
    key = str(api_key if api_key is not None else get_gemini_api_key() or "").strip()
    if not key:
        raise ValueError("GEMINI_API_KEY is not configured on the server.")

    rag_lines: List[str] = []
    for idx, m in enumerate(rag_matches[:4], 1):
        kw = str(m.get("keywords") or m.get("col_a") or m.get("topic") or "").strip()
        ans = str(m.get("answer") or m.get("col_b") or m.get("content") or "").strip()
        sim = m.get("similarity") or m.get("score") or ""
        if ans:
            rag_lines.append(f"[{idx}] Topic: {kw} (sim={sim})\nAnswer: {ans}")
    rag_block = "\n\n".join(rag_lines) if rag_lines else "No exact Script.xlsx match found."

    hist_lines: List[str] = []
    for turn in (history or [])[-MAX_HISTORY_TURNS:]:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "user").strip().lower()
        text = str(turn.get("text") or turn.get("content") or "").strip()
        if text:
            speaker = "Caller" if role in ("user", "caller", "human") else "GlennBot Voice"
            hist_lines.append(f"{speaker}: {text[:300]}")
    hist_block = "\n".join(hist_lines) if hist_lines else "(Start of voice call)"

    prompt = (
        f"You are Glennard R. Tasico's Live AI Voice Receptionist inside SYS-02 (GlennBot Automations), "
        f"speaking directly on a live voice call with {caller_name or 'a visitor'}.\n\n"
        "STRICT VOICE CONVERSATION RULES:\n"
        "1. Speak naturally in FIRST-PERSON representing Glennard ('I', 'my', 'GlennBot') — warm, confident, clear, and human.\n"
        "2. KEEP IT CONCISE FOR VOICE: Maximum 2 to 3 natural spoken sentences (about 35 to 65 words total). "
        "NEVER output bullet lists, markdown formatting, hashtags, emojis, or raw URLs.\n"
        "3. STRICT LANGUAGE MATCH: Reply in the EXACT same language as the caller's latest spoken message "
        "(Pure English if they spoke English; Tagalog/Taglish if they spoke Tagalog/Taglish; Arabic if Arabic; Spanish if Spanish).\n"
        "4. ZERO HALLUCINATION: Only state facts (tech stack, pricing, contact details, SYS-01..SYS-04 modules, experience) "
        "explicitly supported by the Script.xlsx RAG Matches or call history below. Never invent numbers, links, or claims.\n"
        "5. PROACTIVE HELPFULNESS: If their question is off-topic or a greeting, warmly greet them and ask what automation, "
        "n8n workflow, AI chatbot, or custom web app project they would like to build or test today. "
        "If they ask to schedule a call or demo, enthusiastically confirm they can book a slot right on the portfolio.\n\n"
        f"POSTGRESQL PGVECTOR RAG MATCHES (Script.xlsx):\n{rag_block}\n\n"
        f"RECENT VOICE CALL HISTORY:\n{hist_block}\n\n"
        f"CALLER'S LATEST SPOKEN MESSAGE:\n\"{transcript}\"\n\n"
        "Respond with ONLY the spoken words you will say aloud:"
    )

    preferred_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    candidates: List[str] = []
    for m in [preferred_model, "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash-preview", "gemini-2.5-flash"]:
        if m and m not in candidates:
            candidates.append(m)

    http_post = post_fn or requests.post
    last_err = "Gemini reply generation failed."
    for model_name in candidates:
        try:
            url, headers, payload = build_gemini_generate_content_request(
                model_name=model_name,
                api_key=key,
                parts=[{"text": prompt}],
                generation_config={"temperature": 0.4, "maxOutputTokens": 260},
            )
            headers["User-Agent"] = "aistudio-build"
            resp = http_post(url, headers=headers, json=payload, timeout=25)
            if getattr(resp, "status_code", 0) == 200:
                data = resp.json()
                cands = data.get("candidates") or []
                if cands:
                    cand_parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
                    reply_raw = _extract_gemini_non_thought_text(cand_parts)
                    cleaned = strip_markdown_for_speech(reply_raw)
                    if cleaned:
                        return cleaned, model_name
            else:
                last_err = f"HTTP {getattr(resp, 'status_code', 500)}"
        except Exception as exc:
            last_err = str(exc)

    raise RuntimeError(f"Could not generate AI voice reply ({last_err}).")


def _is_quota_error_response(resp: Any) -> bool:
    code = int(getattr(resp, "status_code", 0) or 0)
    if code == 429:
        return True
    try:
        body_txt = str(resp.json()).lower()
    except Exception:
        body_txt = str(getattr(resp, "text", "") or "").lower()
    return any(k in body_txt for k in ("resource_exhausted", "quota", "rate limit", "too many requests"))


def synthesize_voice_speech_detailed(
    text: str,
    voice_name: str = DEFAULT_VOICE_NAME,
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Synthesizes natural WAV audio via Gemini TTS with auto-detected language/accent guidance
    and explicit quota/fallback diagnostics for UI transparency.
    """
    spoken_text = strip_markdown_for_speech(text)
    speech_lang, detected_label = detect_speech_language(spoken_text)
    chosen_voice = normalize_voice_name(voice_name)

    if not spoken_text:
        return {
            "audio_base64": None,
            "audio_mime_type": "audio/wav",
            "tts_provider": "browser_fallback",
            "speech_lang": speech_lang,
            "detected_language": detected_label,
            "tts_quota_exhausted": False,
            "tts_fallback_reason": "empty_text",
            "tts_status_message": "No text to synthesize.",
        }

    key = str(api_key if api_key is not None else get_gemini_api_key() or "").strip()
    if not key or is_vertex_express_api_key(key):
        msg = "Browser voice active (standard Gemini AI Studio key required for Neural TTS)."
        _record_tts_diagnostic("browser_fallback", False, "no_tts_key", msg)
        return {
            "audio_base64": None,
            "audio_mime_type": "audio/wav",
            "tts_provider": "browser_fallback",
            "speech_lang": speech_lang,
            "detected_language": detected_label,
            "tts_quota_exhausted": False,
            "tts_fallback_reason": "no_tts_key",
            "tts_status_message": msg,
        }

    http_post = post_fn or requests.post
    style_hint = (
        "Warm, clear, natural Filipino AI receptionist speaking with authentic Tagalog/Taglish pronunciation"
        if speech_lang == "fil-PH"
        else f"Warm, clear, natural AI receptionist speaking smoothly in native {detected_label}"
    )

    quota_hit = False
    last_err = ""

    # 1) Primary: Gemini 3.8 Flash Lite TTS via v1beta Interactions API (returns full WAV file)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/interactions?key={key}"
        payload = {
            "model": "gemini-3.8-flash-lite-tts",
            "input": [
                {
                    "type": "text",
                    "text": spoken_text,
                    "annotations": [
                        {
                            "type": "speech_metadata",
                            "style": style_hint,
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio"},
            "generation_config": {
                "speech_config": [
                    {
                        "voice": chosen_voice,
                    }
                ]
            },
            "store": False,
        }
        resp = http_post(
            url,
            headers={"Content-Type": "application/json", "User-Agent": "aistudio-build"},
            json=payload,
            timeout=25,
        )
        if getattr(resp, "status_code", 0) == 200:
            b64_audio, mime = _extract_interactions_output_audio(resp.json())
            if b64_audio:
                raw_bytes = base64.b64decode(b64_audio)
                final_b64 = (
                    b64_audio
                    if ("wav" in mime.lower() or (len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF"))
                    else wrap_pcm16_to_wav_base64(raw_bytes)
                )
                msg = f"Gemini Neural Voice active ({chosen_voice} • {detected_label})"
                _record_tts_diagnostic("gemini-3.8-flash-lite-tts", False, "", msg)
                return {
                    "audio_base64": final_b64,
                    "audio_mime_type": "audio/wav",
                    "tts_provider": "gemini-3.8-flash-lite-tts",
                    "speech_lang": speech_lang,
                    "detected_language": detected_label,
                    "tts_quota_exhausted": False,
                    "tts_fallback_reason": "",
                    "tts_status_message": msg,
                }
        else:
            if _is_quota_error_response(resp):
                quota_hit = True
            last_err = f"HTTP {getattr(resp, 'status_code', 500)}"
    except Exception as exc:
        last_err = str(exc)

    # 2) Secondary fallback: Gemini 2.5 Flash Preview TTS via v1beta generateContent (PCM -> WAV)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent?key={key}"
        tts_prompt_text = (
            f"Say warmly in natural Filipino Tagalog pronunciation: {spoken_text}"
            if speech_lang == "fil-PH"
            else (
                f"Say warmly in natural {detected_label} pronunciation: {spoken_text}"
                if speech_lang != "en-US"
                else spoken_text
            )
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": tts_prompt_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": chosen_voice,
                        }
                    }
                },
            },
        }
        resp = http_post(
            url,
            headers={"Content-Type": "application/json", "User-Agent": "aistudio-build"},
            json=payload,
            timeout=25,
        )
        if getattr(resp, "status_code", 0) == 200:
            data = resp.json()
            cands = data.get("candidates") or []
            if cands:
                parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
                for part in parts:
                    inline = (part or {}).get("inlineData") or (part or {}).get("inline_data")
                    if isinstance(inline, dict) and inline.get("data"):
                        raw_bytes = base64.b64decode(str(inline["data"]))
                        wav_b64 = wrap_pcm16_to_wav_base64(raw_bytes, sample_rate=24000)
                        if wav_b64:
                            msg = f"Gemini Neural Voice active ({chosen_voice} • {detected_label})"
                            _record_tts_diagnostic("gemini-2.5-flash-preview-tts", False, "", msg)
                            return {
                                "audio_base64": wav_b64,
                                "audio_mime_type": "audio/wav",
                                "tts_provider": "gemini-2.5-flash-preview-tts",
                                "speech_lang": speech_lang,
                                "detected_language": detected_label,
                                "tts_quota_exhausted": False,
                                "tts_fallback_reason": "",
                                "tts_status_message": msg,
                            }
        else:
            if _is_quota_error_response(resp):
                quota_hit = True
            last_err = f"HTTP {getattr(resp, 'status_code', 500)}"
    except Exception as exc:
        last_err = str(exc)

    if quota_hit:
        reason = "gemini_tts_quota_exhausted"
        msg = f"Gemini Neural TTS free-tier quota reached (HTTP 429) — using browser voice ({speech_lang})."
    else:
        reason = "gemini_tts_unavailable"
        msg = f"Gemini Neural TTS temporarily unavailable ({last_err or 'fallback'}) — using browser voice ({speech_lang})."

    _record_tts_diagnostic("browser_fallback", quota_hit, reason, msg)
    return {
        "audio_base64": None,
        "audio_mime_type": "audio/wav",
        "tts_provider": "browser_fallback",
        "speech_lang": speech_lang,
        "detected_language": detected_label,
        "tts_quota_exhausted": quota_hit,
        "tts_fallback_reason": reason,
        "tts_status_message": msg,
    }


def synthesize_voice_speech(
    text: str,
    voice_name: str = DEFAULT_VOICE_NAME,
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[Optional[str], str, str]:
    """Synthesizes natural WAV audio via Gemini TTS (`gemini-3.8-flash-lite-tts` with fallback).
    Returns (audio_base64_or_None, mime_type, tts_provider).
    Never raises on TTS unavailability — falls back gracefully to `browser_fallback`.
    """
    res = synthesize_voice_speech_detailed(
        text=text,
        voice_name=voice_name,
        api_key=api_key,
        post_fn=post_fn,
    )
    return res["audio_base64"], res["audio_mime_type"], res["tts_provider"]


def _log_voice_turn_to_conversations_xlsx(
    session_id: str,
    caller_name: str,
    transcript: str,
    reply_text: str,
) -> bool:
    """Appends/updates the voice call transcript inside Conversations.xlsx (Sheet2)."""
    try:
        from routers.spreadsheet_routes import _append_spreadsheet_row_sync

        thread_id = f"voice:{session_id}"
        clean_caller = re.sub(r"[|\r\n]+", " ", str(caller_name or "Voice Visitor")).strip()[:60]
        clean_user = re.sub(r"[|\r\n]+", " ", str(transcript or "")).strip()[:300]
        clean_ai = re.sub(r"[|\r\n]+", " ", str(reply_text or "")).strip()[:350]
        pipe_entry = f"{clean_caller} (Voice): {clean_user} | GlennBot Voice: {clean_ai}"

        _append_spreadsheet_row_sync(
            {
                "title": "Conversations.xlsx",
                "sheet_name": "Sheet2",
                "match_col_a": thread_id,
                "values": [thread_id, pipe_entry],
            }
        )
        return True
    except Exception:
        return False


def get_voice_workflow_orchestration_status() -> Dict[str, Any]:
    """Inspects whether a `voice.received` JSON workflow is currently Active in Automations Modal or Enabled in n8n."""
    automations_active = False
    automations_wf_name = ""
    n8n_active = False
    n8n_wf_name = ""

    try:
        from routers.automations_routes import _canonical_automation_slot, _load_automations_canvas_state

        c_state = _load_automations_canvas_state(force_cloud=False)
        for wf in (c_state.get("workflows") or []):
            if not isinstance(wf, dict) or not bool(wf.get("active", False)):
                continue
            evts = wf.get("events") if isinstance(wf.get("events"), dict) else {}
            if bool(evts.get("voice.received", False)) or _canonical_automation_slot(wf) == "glennbot_voice_auto_reply":
                automations_active = True
                automations_wf_name = str(wf.get("name") or "Auto reply to Voice Calls (GlennBot Automations)")
                break
    except Exception:
        pass

    try:
        from routers.internal_api_routes import _load_internal_api_state

        api_state = _load_internal_api_state(force_cloud=False)
        for wf in (api_state.get("n8n_workflows") or []):
            if not isinstance(wf, dict) or not bool(wf.get("enabled", True)):
                continue
            evts = wf.get("events") if isinstance(wf.get("events"), dict) else {}
            raw_low = f"{wf.get('name', '')} {wf.get('webhook_path', '')} {wf.get('webhook_url', '')}".lower()
            is_voice = bool(evts.get("voice.received", False)) or any(
                k in raw_low for k in ("voice-call-ai-agent", "voice.received", "auto reply to voice")
            )
            if is_voice and (str(wf.get("webhook_url") or "").strip() or str(wf.get("webhook_path") or "").strip()):
                n8n_active = True
                n8n_wf_name = str(wf.get("name") or "Auto reply to Voice Calls (n8n)")
                break
    except Exception:
        pass

    if automations_active:
        active_orch = "automations_modal"
    elif n8n_active:
        active_orch = "n8n"
    else:
        active_orch = "none"

    return {
        "automations_modal_active": automations_active,
        "automations_modal_workflow": automations_wf_name,
        "n8n_active": n8n_active,
        "n8n_workflow": n8n_wf_name,
        "active_orchestrator": active_orch,
    }


def execute_voice_transcribe_tool(
    transcript: str = "",
    audio_base64: str = "",
    audio_mime_type: str = "audio/webm",
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Atomic STT tool invoked by `Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json` (Automations Modal or n8n)."""
    clean_transcript = re.sub(r"\s+", " ", str(transcript or "")).strip()[:MAX_TRANSCRIPT_CHARS]
    if clean_transcript:
        return {
            "status": "success",
            "transcript": clean_transcript,
            "stt_model": "client_transcript",
            "has_transcript": True,
        }
    if not str(audio_base64 or "").strip():
        return {
            "status": "error",
            "transcript": "",
            "stt_model": "none",
            "has_transcript": False,
            "message": "Provide either 'audio_base64' or 'transcript'.",
        }
    text_out, stt_model = transcribe_voice_audio(
        audio_base64=audio_base64,
        audio_mime_type=audio_mime_type,
        api_key=api_key,
        post_fn=post_fn,
    )
    return {
        "status": "success" if text_out else "error",
        "transcript": text_out,
        "stt_model": stt_model,
        "has_transcript": bool(text_out),
    }


def execute_voice_synthesize_tool(
    reply_text: str = "",
    transcript: str = "",
    voice_name: str = DEFAULT_VOICE_NAME,
    enable_tts: bool = True,
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Atomic TTS + speech-cleanup tool invoked by `Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json`."""
    cleaned_reply = strip_markdown_for_speech(reply_text)
    chosen_voice = normalize_voice_name(voice_name)
    wants_booking = detect_booking_intent(transcript, cleaned_reply)
    speech_lang, detected_label = detect_speech_language(cleaned_reply or transcript)
    if not cleaned_reply:
        return {
            "status": "error",
            "reply_text": "",
            "audio_base64": None,
            "audio_mime_type": "audio/wav",
            "tts_provider": "disabled",
            "voice_name": chosen_voice,
            "speech_lang": speech_lang,
            "detected_language": detected_label,
            "tts_quota_exhausted": False,
            "tts_fallback_reason": "",
            "tts_status_message": "",
            "wants_booking": wants_booking,
            "message": "No reply_text supplied to synthesize.",
        }
    audio_b64: Optional[str] = None
    audio_mime = "audio/wav"
    tts_provider = "disabled"
    tts_quota_exhausted = False
    tts_fallback_reason = ""
    tts_status_message = "TTS disabled"
    if enable_tts:
        tts_res = synthesize_voice_speech_detailed(
            text=cleaned_reply,
            voice_name=chosen_voice,
            api_key=api_key,
            post_fn=post_fn,
        )
        audio_b64 = tts_res["audio_base64"]
        audio_mime = tts_res["audio_mime_type"]
        tts_provider = tts_res["tts_provider"]
        speech_lang = tts_res["speech_lang"]
        detected_label = tts_res["detected_language"]
        tts_quota_exhausted = bool(tts_res["tts_quota_exhausted"])
        tts_fallback_reason = str(tts_res["tts_fallback_reason"] or "")
        tts_status_message = str(tts_res["tts_status_message"] or "")
    return {
        "status": "success",
        "reply_text": cleaned_reply,
        "audio_base64": audio_b64,
        "audio_mime_type": audio_mime,
        "tts_provider": tts_provider,
        "voice_name": chosen_voice,
        "speech_lang": speech_lang,
        "detected_language": detected_label,
        "tts_quota_exhausted": tts_quota_exhausted,
        "tts_fallback_reason": tts_fallback_reason,
        "tts_status_message": tts_status_message,
        "wants_booking": wants_booking,
    }


def dispatch_voice_turn_via_workflow(
    event_data: Dict[str, Any],
    automations_exec_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    n8n_dispatch_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Pure-JSON Voice Call Orchestrator:
    1) Executes Active `voice.received` workflow in GlennBot Automations Modal if active.
    2) Otherwise dispatches `voice.received` to Enabled external n8n webhook (`Respond to Webhook`).
    3) If neither is active, returns HTTP 503 `workflow_inactive` (strictly respecting Active/Paused state).
    """
    t0 = time.monotonic()
    clean_session = re.sub(r"[^a-zA-Z0-9_-]", "", str(event_data.get("session_id") or "").strip())[:48] or f"v_{uuid.uuid4().hex[:10]}"
    clean_caller = str(event_data.get("caller_name") or "Portfolio Visitor").strip()[:80] or "Portfolio Visitor"
    chosen_voice = normalize_voice_name(event_data.get("voice_name"))

    payload_for_wf = {
        **event_data,
        "event": "voice.received",
        "session_id": clean_session,
        "call_id": clean_session,
        "caller_name": clean_caller,
        "voice_name": chosen_voice,
        "enable_tts": bool(event_data.get("enable_tts", True)),
        "log_to_conversations": bool(event_data.get("log_to_conversations", True)),
    }

    # 1. Try Active Automations Modal native JSON workflow FIRST
    if automations_exec_fn is None:
        from routers.automations_routes import _execute_active_dashboard_automations_for_event
        automations_exec_fn = _execute_active_dashboard_automations_for_event

    def _enrich_voice_turn_output(out_dict: Dict[str, Any]) -> Dict[str, Any]:
        # Always guarantee speech_lang, detected_language, and Gemini TTS quota visibility even on older JSON copies!
        reply_for_lang = str(out_dict.get("reply_text") or out_dict.get("transcript") or "")
        auto_lang, auto_label = detect_speech_language(reply_for_lang)
        if not out_dict.get("speech_lang"):
            out_dict["speech_lang"] = auto_lang
        if not out_dict.get("detected_language"):
            out_dict["detected_language"] = auto_label
        last_diag = get_last_tts_diagnostic(max_age_seconds=120.0)
        provider_now = str(out_dict.get("tts_provider") or "").strip().lower()
        has_neural_audio = bool(out_dict.get("audio_base64")) and provider_now not in ("", "browser_fallback", "disabled")
        if has_neural_audio:
            out_dict.setdefault("tts_quota_exhausted", False)
            out_dict.setdefault("tts_fallback_reason", "")
            out_dict.setdefault(
                "tts_status_message",
                f"Gemini Neural Voice active ({out_dict.get('voice_name') or chosen_voice} • {out_dict['detected_language']})",
            )
        else:
            if "tts_quota_exhausted" not in out_dict:
                out_dict["tts_quota_exhausted"] = bool(last_diag.get("tts_quota_exhausted", False))
            if not out_dict.get("tts_fallback_reason"):
                out_dict["tts_fallback_reason"] = str(last_diag.get("tts_fallback_reason") or ("browser_fallback" if provider_now == "browser_fallback" else ""))
            if not out_dict.get("tts_status_message"):
                out_dict["tts_status_message"] = str(
                    last_diag.get("tts_status_message")
                    or (
                        f"Using browser voice fallback ({out_dict['speech_lang']})."
                        if provider_now == "browser_fallback"
                        else ""
                    )
                )
        return out_dict

    auto_results = automations_exec_fn("voice.received", payload_for_wf, wait_for_completion=True) or []
    if auto_results:
        first_auto = auto_results[0] if isinstance(auto_results[0], dict) else {}
        wh_resp = first_auto.get("webhook_response")
        if isinstance(wh_resp, dict) and (wh_resp.get("reply_text") or wh_resp.get("status") == "success"):
            out = dict(wh_resp)
            out.setdefault("status", "success")
            out.setdefault("session_id", clean_session)
            out.setdefault("caller_name", clean_caller)
            out.setdefault("voice_name", chosen_voice)
            out["orchestrator"] = "automations_modal"
            out["workflow_name"] = first_auto.get("workflow_name") or "Auto reply to Voice Calls (GlennBot Automations)"
            out["execution_id"] = first_auto.get("execution_id") or ""
            out.setdefault("latency_ms", int(round((time.monotonic() - t0) * 1000)))
            return 200, _enrich_voice_turn_output(out)
        return 502, {
            "status": "error",
            "orchestrator": "automations_modal",
            "workflow_name": first_auto.get("workflow_name") or "",
            "message": first_auto.get("error") or "Active Automations Modal voice workflow finished without returning a webhook response.",
        }

    # 2. Try Enabled external n8n `voice.received` workflow SECOND
    if n8n_dispatch_fn is None:
        from routers.internal_api_routes import _dispatch_outbound_n8n_webhook_sync
        n8n_dispatch_fn = _dispatch_outbound_n8n_webhook_sync

    n8n_res = n8n_dispatch_fn("voice.received", payload_for_wf) or {}
    if n8n_res.get("dispatched"):
        resp_json = n8n_res.get("response_json")
        if not isinstance(resp_json, dict):
            for r_item in (n8n_res.get("results") or []):
                if isinstance(r_item, dict) and isinstance(r_item.get("response_json"), dict):
                    resp_json = r_item["response_json"]
                    break
        if isinstance(resp_json, dict) and (resp_json.get("reply_text") or resp_json.get("status") == "success"):
            out = dict(resp_json)
            out.setdefault("status", "success")
            out.setdefault("session_id", clean_session)
            out.setdefault("caller_name", clean_caller)
            out.setdefault("voice_name", chosen_voice)
            out["orchestrator"] = "n8n"
            out["webhook_url"] = n8n_res.get("webhook_url") or ""
            out.setdefault("latency_ms", int(round((time.monotonic() - t0) * 1000)))
            return 200, _enrich_voice_turn_output(out)
        return 502, {
            "status": "error",
            "orchestrator": "n8n",
            "webhook_url": n8n_res.get("webhook_url") or "",
            "message": "n8n voice workflow executed but did not return a JSON body via 'Respond to Webhook'. Ensure your n8n Webhook node has Response Mode = 'Using Respond to Webhook Node'.",
        }

    # 3. Strictly report inactive when workflow is paused/uninstalled in both Automations Modal and n8n
    return 503, {
        "status": "workflow_inactive",
        "orchestrator": "none",
        "message": (
            "No active 'voice.received' workflow found in Automations Modal or n8n. "
            "Upload & activate 'Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json' in Automations Modal "
            "or enable its webhook in Internal API & n8n."
        ),
    }


def get_voice_agent_status() -> Dict[str, Any]:
    api_key_ready = bool(get_gemini_api_key())
    preferred_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    rag_info: Dict[str, Any] = {"pgvector_enabled": False, "search_engine": "canonical_keyword_fallback", "chunk_count": 0}
    try:
        from services.rag_vector_service import get_rag_vector_status

        st = get_rag_vector_status()
        if isinstance(st, dict):
            rag_info = {
                "pgvector_enabled": bool(st.get("pgvector_enabled")),
                "search_engine": st.get("search_engine") or "pgvector_hnsw",
                "chunk_count": int(st.get("indexed_chunks") or st.get("chunk_count") or st.get("total_chunks") or 0),
            }
    except Exception:
        pass

    orch = get_voice_workflow_orchestration_status()
    tts_diag = get_last_tts_diagnostic(max_age_seconds=300.0)

    return {
        "status": "success",
        "ready": api_key_ready and orch["active_orchestrator"] != "none",
        "gemini_configured": api_key_ready,
        "orchestration": orch,
        "active_orchestrator": orch["active_orchestrator"],
        "event_type": "voice.received",
        "reasoning_model": preferred_model,
        "stt_model": "gemini-3.5-transcribe",
        "tts_model": "gemini-3.8-flash-lite-tts",
        "tts_quota_exhausted": bool(tts_diag.get("tts_quota_exhausted", False)),
        "tts_fallback_reason": tts_diag.get("tts_fallback_reason") or "",
        "tts_status_message": tts_diag.get("tts_status_message") or "",
        "default_voice": DEFAULT_VOICE_NAME,
        "available_voices": list(ALLOWED_VOICE_NAMES),
        "rag": rag_info,
        "capabilities": [
            "pure_json_workflow_orchestration",
            "automations_modal_and_n8n_compatible",
            "auto_language_detection_tts",
            "multilingual_voice_stt",
            "pgvector_hybrid_rag_script_xlsx",
            "gemini_neural_wav_tts",
            "tts_quota_visibility",
            "conversations_xlsx_2way_logging",
            "booking_intent_detection",
        ],
    }


def execute_voice_agent_turn(
    transcript: str = "",
    audio_base64: str = "",
    audio_mime_type: str = "audio/webm",
    session_id: str = "",
    caller_name: str = "Portfolio Visitor",
    history: Optional[List[Dict[str, str]]] = None,
    voice_name: str = DEFAULT_VOICE_NAME,
    enable_tts: bool = True,
    log_to_conversations: bool = True,
    async_log: bool = True,
    api_key: Optional[str] = None,
    post_fn: Optional[Callable[..., Any]] = None,
    rag_search_fn: Optional[Callable[[str, int], Tuple[List[Dict[str, Any]], str]]] = None,
    log_fn: Optional[Callable[[str, str, str, str], bool]] = None,
) -> Dict[str, Any]:
    """Executes one complete SYS-02 Voice AI Receptionist turn:
    1) Optional Audio -> Text transcription (Gemini 3.5 Transcribe + failover)
    2) PostgreSQL pgvector Hybrid RAG search on Script.xlsx
    3) Grounded spoken first-person reply generation (.env GEMINI_MODEL priority)
    4) Neural WAV speech synthesis (Gemini 3.8 Flash Lite TTS -> browser fallback)
    5) 2-way audit logging into Conversations.xlsx (Sheet2)
    """
    t0 = time.monotonic()
    clean_session = re.sub(r"[^a-zA-Z0-9_-]", "", str(session_id or "").strip())[:48] or f"v_{uuid.uuid4().hex[:10]}"
    clean_caller = str(caller_name or "Portfolio Visitor").strip()[:80] or "Portfolio Visitor"
    chosen_voice = normalize_voice_name(voice_name)

    final_transcript = re.sub(r"\s+", " ", str(transcript or "")).strip()[:MAX_TRANSCRIPT_CHARS]
    stt_model_used = "client_transcript"

    if not final_transcript and str(audio_base64 or "").strip():
        final_transcript, stt_model_used = transcribe_voice_audio(
            audio_base64=audio_base64,
            audio_mime_type=audio_mime_type,
            api_key=api_key,
            post_fn=post_fn,
        )

    if not final_transcript:
        return {
            "status": "error",
            "message": "Please speak into the microphone or provide a voice transcript.",
        }

    search_fn = rag_search_fn or _search_script_knowledge
    rag_matches, rag_engine = search_fn(final_transcript, 4)

    reply_text, reasoning_model = generate_voice_grounded_reply(
        transcript=final_transcript,
        rag_matches=rag_matches,
        caller_name=clean_caller,
        history=history,
        api_key=api_key,
        post_fn=post_fn,
    )

    audio_out_b64: Optional[str] = None
    audio_out_mime = "audio/wav"
    tts_provider = "disabled"
    speech_lang, detected_label = detect_speech_language(reply_text or final_transcript)
    tts_quota_exhausted = False
    tts_fallback_reason = ""
    tts_status_message = ""
    if enable_tts:
        tts_res = synthesize_voice_speech_detailed(
            text=reply_text,
            voice_name=chosen_voice,
            api_key=api_key,
            post_fn=post_fn,
        )
        audio_out_b64 = tts_res["audio_base64"]
        audio_out_mime = tts_res["audio_mime_type"]
        tts_provider = tts_res["tts_provider"]
        speech_lang = tts_res["speech_lang"]
        detected_label = tts_res["detected_language"]
        tts_quota_exhausted = bool(tts_res["tts_quota_exhausted"])
        tts_fallback_reason = str(tts_res["tts_fallback_reason"] or "")
        tts_status_message = str(tts_res["tts_status_message"] or "")

    wants_booking = detect_booking_intent(final_transcript, reply_text)

    logged = False
    if log_to_conversations:
        writer = log_fn or _log_voice_turn_to_conversations_xlsx
        if async_log and log_fn is None:
            threading.Thread(
                target=writer,
                args=(clean_session, clean_caller, final_transcript, reply_text),
                daemon=True,
            ).start()
            logged = True
        else:
            logged = bool(writer(clean_session, clean_caller, final_transcript, reply_text))

    latency_ms = int(round((time.monotonic() - t0) * 1000))
    return {
        "status": "success",
        "session_id": clean_session,
        "transcript": final_transcript,
        "reply_text": reply_text,
        "audio_base64": audio_out_b64,
        "audio_mime_type": audio_out_mime,
        "tts_provider": tts_provider,
        "voice_name": chosen_voice,
        "speech_lang": speech_lang,
        "detected_language": detected_label,
        "tts_quota_exhausted": tts_quota_exhausted,
        "tts_fallback_reason": tts_fallback_reason,
        "tts_status_message": tts_status_message,
        "stt_model": stt_model_used,
        "model_used": reasoning_model,
        "rag_engine": rag_engine,
        "rag_match_count": len(rag_matches),
        "rag_matches": [
            {
                "row_number": m.get("row_number"),
                "keywords": m.get("keywords") or m.get("col_a") or "",
                "similarity": m.get("similarity") or m.get("score"),
            }
            for m in rag_matches[:3]
        ],
        "wants_booking": wants_booking,
        "logged_to_conversations": logged,
        "latency_ms": latency_ms,
    }
