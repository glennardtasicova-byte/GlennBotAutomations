"""Zero-API-key TTS resilience helpers for GlennBot Loom Studio.

Protects Edge-TTS synthesis on cloud VPS IPs (e.g. Hetzner) against Microsoft's
transient WebSocket close code 1006 / rate-limiting errors via:
- SSML-safe text sanitization
- Same-gender Neural voice fallback chains
- Sentence-boundary chunking + pure-stdlib free fallback TTS
- Character-weighted proportional word-boundary estimation for Whisper alignment
"""

from __future__ import annotations

import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List


_FEMALE_VOICE_HINTS = (
    "jenny", "aria", "ava", "emma", "michelle", "ana", "sonia", "libby",
    "maisie", "natasha", "clara", "blessica", "monica", "cora", "elizabeth",
    "jane", "nancy", "sara", "amber", "ashley",
)

MALE_FALLBACK_VOICES: List[str] = [
    "en-US-AndrewNeural",
    "en-US-GuyNeural",
    "en-US-ChristopherNeural",
    "en-US-EricNeural",
    "en-US-BrianNeural",
    "en-US-AndrewMultilingualNeural",
    "en-GB-RyanNeural",
]

FEMALE_FALLBACK_VOICES: List[str] = [
    "en-US-JennyNeural",
    "en-US-AriaNeural",
    "en-US-MichelleNeural",
    "en-US-EmmaNeural",
    "en-US-AvaMultilingualNeural",
    "en-GB-SoniaNeural",
]


def sanitize_tts_text(text: str) -> str:
    """Normalizes narration text so Edge-TTS SSML never triggers close code 1006."""
    s = str(text or "").strip()
    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2014": ", ",
        "\u2013": ", ",
        "\u2026": "...",
        "&": " and ",
        "<": " ",
        ">": " ",
        "|": ", ",
        "\n": " ",
        "\r": " ",
        "\t": " ",
    }
    for bad, good in replacements.items():
        s = s.replace(bad, good)
    # Strip control characters and collapse excessive whitespace
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or "Welcome to GlennBot Automations."


def build_fallback_voice_chain(requested_voice: str) -> List[str]:
    """Returns requested voice followed by reliable same-gender Neural fallback voices."""
    req = str(requested_voice or "en-US-AndrewNeural").strip() or "en-US-AndrewNeural"
    low = req.lower()
    is_female = any(h in low for h in _FEMALE_VOICE_HINTS)
    pool = FEMALE_FALLBACK_VOICES if is_female else MALE_FALLBACK_VOICES
    chain: List[str] = [req]
    for v in pool:
        if v not in chain:
            chain.append(v)
    return chain


def split_tts_chunks(text: str, max_chars: int = 180) -> List[str]:
    """Splits text into <= max_chars natural chunks along sentence/clause/word boundaries."""
    clean = sanitize_tts_text(text)
    if len(clean) <= max_chars:
        return [clean]
    parts = re.split(r"(?<=[.!?])\s+", clean)
    chunks: List[str] = []
    cur = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            if not cur:
                cur = part
            elif len(cur) + 1 + len(part) <= max_chars:
                cur = f"{cur} {part}"
            else:
                chunks.append(cur)
                cur = part
        else:
            if cur:
                chunks.append(cur)
                cur = ""
            # Split long sentence by words
            words = part.split()
            buf = ""
            for w in words:
                if not buf:
                    buf = w[:max_chars]
                elif len(buf) + 1 + len(w) <= max_chars:
                    buf = f"{buf} {w}"
                else:
                    chunks.append(buf)
                    buf = w[:max_chars]
            if buf:
                cur = buf
    if cur:
        chunks.append(cur)
    return chunks or [clean[:max_chars]]


def synth_google_translate_tts_mp3(text: str, mp3_path: Path, lang: str = "en", timeout_sec: float = 20.0) -> None:
    """Pure-stdlib zero-API-key fallback TTS if Microsoft Edge-TTS is temporarily IP-blocked."""
    chunks = split_tts_chunks(text, max_chars=180)
    lang_code = (str(lang or "en").split("-")[0].strip().lower() or "en")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://translate.google.com/",
    }
    audio_parts: List[bytes] = []
    for chunk in chunks:
        qs = urllib.parse.urlencode({"ie": "UTF-8", "client": "tw-ob", "tl": lang_code, "q": chunk})
        url = f"https://translate.google.com/translate_tts?{qs}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = resp.read()
        if not data or len(data) < 128:
            raise RuntimeError("Fallback TTS returned empty audio payload.")
        audio_parts.append(data)
    mp3_path.write_bytes(b"".join(audio_parts))


def estimate_word_boundaries(text: str, total_dur: float) -> List[Dict]:
    """Generates character-weighted word timings when TTS omits WordBoundary metadata."""
    tokens = [tok for tok in sanitize_tts_text(text).split() if tok]
    dur = max(0.25, float(total_dur))
    if not tokens:
        return []
    weights: List[float] = []
    for tok in tokens:
        w = float(max(2, len(re.sub(r"[^A-Za-z0-9]", "", tok))))
        if tok.endswith((".", "!", "?")):
            w += 3.0
        elif tok.endswith((",", ";", ":")):
            w += 1.5
        weights.append(w)
    total_w = sum(weights) or 1.0
    cursor = 0.0
    out: List[Dict] = []
    for tok, w in zip(tokens, weights):
        wdur = max(0.05, dur * (w / total_w))
        if cursor + wdur > dur:
            wdur = max(0.04, dur - cursor)
        out.append({
            "start": round(cursor, 4),
            "dur": round(wdur, 4),
            "text": tok,
            "estimated": True,
        })
        cursor = min(dur, cursor + wdur)
    return out
