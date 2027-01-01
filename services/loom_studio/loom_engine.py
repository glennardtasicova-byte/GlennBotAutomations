#!/usr/bin/env python3
"""
GlennBot Automations — Reusable Studio-Polished Loom Video Rendering Engine
===========================================================================
100% Free Local Open-Source Stack (Zero Paid APIs):
- Python 3 + OpenCV + NumPy + Pillow + FFmpeg / FFprobe
- edge-tts (Microsoft Neural TTS + WordBoundary timestamps)
- faster-whisper (local CPU word_timestamps=True via FFmpeg float32 PCM pipe)
- Procedural dark-tech ambient BGM + glass UI chimes + air-whoosh SFX
- Broadcast audio mastering (sidechaincompress ducking + -14 LUFS loudnorm)
- Dual .ass (burned-in karaoke highlight) + .srt (soft subtitle) + 1080p thumbnail export

Path-Agnostic Design:
- Never hardcodes any local machine paths or raw video locations.
- Every project script imports this module, declares its ProjectConfig, IntroSpec,
  OutroSpec, and ChapterSpec list, and calls `run_pipeline(...)`.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import difflib
import gc
import json
import math
import os
import re
import shutil
import subprocess
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import edge_tts
import numpy as np
from faster_whisper import WhisperModel
from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    from studio_bridge import StudioLogger
except Exception:
    StudioLogger = None  # type: ignore[assignment]

try:
    from services.loom_studio.motion_math import (
        compute_callout_envelope,
        compute_waveform_bars,
        compute_zoom_factor,
        ease_cosine,
        ease_out_back,
        ease_out_cubic,
        interpolate_stat_value,
        pick_non_overlapping_corner,
        project_source_rect_to_canvas,
        resolve_frame_scroll_delta,
        step_scroll_tracker,
    )
except Exception:
    from motion_math import (  # type: ignore[no-redef]
        compute_callout_envelope,
        compute_waveform_bars,
        compute_zoom_factor,
        ease_cosine,
        ease_out_back,
        ease_out_cubic,
        interpolate_stat_value,
        pick_non_overlapping_corner,
        project_source_rect_to_canvas,
        resolve_frame_scroll_delta,
        step_scroll_tracker,
    )

try:
    from services.loom_studio.tts_utils import (
        build_fallback_voice_chain,
        estimate_word_boundaries,
        sanitize_tts_text,
        synth_google_translate_tts_mp3,
    )
except Exception:
    from tts_utils import (  # type: ignore[no-redef]
        build_fallback_voice_chain,
        estimate_word_boundaries,
        sanitize_tts_text,
        synth_google_translate_tts_mp3,
    )

# ==============================================================================
# 1. BRAND CONSTANTS & CROSS-PLATFORM FONT LOADER
# ==============================================================================

OUT_W, OUT_H = 1920, 1080
FPS = 30
SR = 48000

DEFAULT_VOICE = "en-US-AndrewNeural"
DEFAULT_VOICE_RATE = "+5%"

XFADE_DUR = 0.35
MICRO_DISSOLVE = 0.22
BEAT_GAP = 0.22

# GlennBot Automations Brand Palette (RGB)
NAVY_CANVAS = (5, 11, 20)        # #050B14
SLATE_GLASS = (11, 19, 36)       # #0B1324
CYAN = (0, 240, 255)             # #00F0FF
EMERALD = (16, 185, 129)         # #10B981
AMBER = (245, 158, 11)           # #F59E0B
WHITE = (248, 250, 252)          # #F8FAFC
SUB_LIGHT = (203, 213, 225)      # #CBD5E1
MUTED = (148, 163, 184)          # #94A3B8

FONT_CANDIDATES = {
    "black": [
        r"C:\Windows\Fonts\seguibl.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    "bold": [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ],
    "semibold": [
        r"C:\Windows\Fonts\seguisb.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ],
    "regular": [
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ],
}


def load_font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES.get(weight, FONT_CANDIDATES["bold"]):
        if os.path.exists(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                continue
    return ImageFont.load_default()


def fit_font(weight: str, text: str, max_size: int, max_width: int) -> ImageFont.FreeTypeFont:
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    for sz in range(max_size, 22, -2):
        f = load_font(weight, sz)
        bb = dummy.textbbox((0, 0), text, font=f)
        if (bb[2] - bb[0]) <= max_width:
            return f
    return load_font(weight, 22)


# ==============================================================================
# 2. DATA STRUCTURES
# ==============================================================================

@dataclass
class BlurBox:
    """Privacy / PII blur box in ORIGINAL source video pixel coordinates."""
    x: int
    y: int
    w: int
    h: int
    sigma: float = 24.0
    passes: int = 3
    tint_alpha: float = 0.0
    tint_bgr: Tuple[int, int, int] = (245, 245, 245)
    start_src_t: Optional[float] = None
    end_src_t: Optional[float] = None


@dataclass
class ZoomSpec:
    z0: float = 1.0
    z1: float = 1.0
    fx: float = 0.5
    fy: float = 0.5
    mode: str = "ease_in_out"  # ease_in_out | late_ease | zoom_and_ease_back
    z_mid: float = 1.14


@dataclass
class CropPreset:
    """Source crop rectangle (in source pixels) -> studio viewport box (in 1920x1080)."""
    src_x: int
    src_y: int
    src_w: int
    src_h: int
    box_w: int
    box_h: int
    box_x: int
    box_y: int
    radius: int = 16


DEFAULT_CROP_PRESETS: Dict[str, CropPreset] = {
    "popout": CropPreset(0, 46, 1280, 634, 1792, 888, 64, 40, radius=16),
    "tab":    CropPreset(0, 74, 1280, 606, 1792, 848, 64, 56, radius=16),
}


@dataclass
class CalloutSpec:
    """Animated UI callout in ORIGINAL source video pixel coordinates (projects through zoom/crop).

    When track_scroll=True (default), CalloutScrollTracker automatically follows vertical/2D
    UI scrolling inside the screen recording so highlight squares never drift off scrolled targets.
    """
    kind: str = "box"  # "spotlight" | "box" | "arrow" | "click"
    x: int = 0
    y: int = 0
    w: int = 140
    h: int = 48
    label: Optional[str] = None
    start_u: float = 0.08
    end_u: float = 0.92
    color: Tuple[int, int, int] = CYAN  # RGB
    track_scroll: bool = True
    end_x: Optional[int] = None
    end_y: Optional[int] = None
    anchor_src_t: Optional[float] = None


@dataclass
class StatCardSpec:
    """Animated glassmorphic metric card with spring entrance and numeric count-up."""
    value: str
    label: str
    accent: Tuple[int, int, int] = CYAN  # RGB
    position: str = "top_right"  # top_right | top_left | bottom_right | bottom_left
    start_u: float = 0.08
    end_u: float = 0.92


@dataclass
class MicroClip:
    clip_id: str
    src_start: float
    src_end: float
    window_type: str = "tab"
    zoom: ZoomSpec = field(default_factory=ZoomSpec)
    blurs: List[BlurBox] = field(default_factory=list)
    frame_filter: Optional[Callable[[np.ndarray, float], np.ndarray]] = None
    weight: float = 1.0
    badge_text: Optional[str] = None
    badge_pos: str = "top_right"
    badge_color: Tuple[int, int, int] = EMERALD
    callouts: List[CalloutSpec] = field(default_factory=list)
    stat_cards: List[StatCardSpec] = field(default_factory=list)


@dataclass
class BeatSpec:
    beat_id: str
    text: str
    clips: List[MicroClip] = field(default_factory=list)


@dataclass
class ChapterSpec:
    ch_id: str
    kind: str  # "intro", "demo", "outro"
    beats: List[BeatSpec]
    lower_third_title: Optional[str] = None
    lower_third_sub: Optional[str] = None
    l3_start: float = 0.30
    l3_hold: float = 3.50
    l3_position: str = "bottom_left"  # "bottom_left" | "top_left"
    motion_transition: str = "zoom_fade"  # "zoom_fade" | "slide_left" | "slide_up" | "fade"
    stat_cards: List[StatCardSpec] = field(default_factory=list)
    xfade_transition: str = "fade"
    xfade_dur: float = XFADE_DUR
    micro_dissolve_dur: float = MICRO_DISSOLVE
    extra_beat_pad: float = 0.0
    lead_in: Optional[float] = None
    tail_pad: Optional[float] = None


@dataclass
class IntroSpec:
    eyebrow: str
    title: str
    subtitle: str
    meta: str = "LIVE PRODUCTION DEMO  •  GLENNBOT AUTOMATIONS"


@dataclass
class OutroSpec:
    headline: str
    subline: str
    cta: str


@dataclass
class ProjectConfig:
    project_dir: Path
    output_stem: str = "Polished_Demo"
    raw_video_name: Optional[str] = None
    voice: str = DEFAULT_VOICE
    voice_rate: str = DEFAULT_VOICE_RATE
    crop_presets: Dict[str, CropPreset] = field(default_factory=lambda: dict(DEFAULT_CROP_PRESETS))
    casing_map: Dict[str, str] = field(default_factory=dict)
    custom_token_normalizer: Optional[Callable[[List[Dict]], List[Dict]]] = None
    chime_times_fn: Optional[Callable[[Dict], List[Tuple[float, str]]]] = None
    ass_title: str = "GlennBot Automations Demo"
    keep_working_tmp: bool = False
    show_step_bar: bool = True
    show_audio_waveform: bool = True
    living_backdrop: bool = True

    @property
    def raw_dir(self) -> Path:
        return self.project_dir / "01_raw_video"

    @property
    def assets_dir(self) -> Path:
        return self.project_dir / "02_brand_assets"

    @property
    def plan_dir(self) -> Path:
        return self.project_dir / "04_captions_and_plan"

    @property
    def working_dir(self) -> Path:
        return self.project_dir / "05_working_files"

    @property
    def output_dir(self) -> Path:
        return self.project_dir / "06_final_output"

    def resolve_raw_video(self) -> Path:
        if self.raw_video_name:
            p = self.raw_dir / self.raw_video_name
            if not p.exists():
                raise FileNotFoundError(f"Raw video not found: {p}")
            return p
        exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        vids = sorted([p for p in self.raw_dir.iterdir() if p.is_file() and p.suffix.lower() in exts])
        if not vids:
            raise FileNotFoundError(f"No raw video found in {self.raw_dir}")
        return vids[0]

    def resolve_asset(self, stem_candidates: Tuple[str, ...]) -> Path:
        for name in stem_candidates:
            p = self.assets_dir / name
            if p.exists():
                return p
        raise FileNotFoundError(f"Missing brand asset ({stem_candidates}) inside {self.assets_dir}")


# ==============================================================================
# 3. VOICEOVER, FASTER-WHISPER ALIGNMENT & .ASS / .SRT AUTO-CAPTIONS
# ==============================================================================

def trim_wav_silence(wav_path: Path, thresh_db: float = -45.0, pad_start: float = 0.04, pad_end: float = 0.08) -> Tuple[float, float]:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    data = np.frombuffer(raw, dtype=np.int16).reshape(-1, nch)
    mono = np.abs(data.astype(np.float32)).mean(axis=1) / 32768.0
    thresh = 10 ** (thresh_db / 20.0)
    idx = np.where(mono > thresh)[0]
    if len(idx) == 0:
        return 0.0, len(data) / sr
    s0 = max(0, int(idx[0]) - int(pad_start * sr))
    s1 = min(len(data), int(idx[-1]) + int(pad_end * sr))
    trimmed = data[s0:s1]
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(nch)
        wf.setsampwidth(sw)
        wf.setframerate(sr)
        wf.writeframes(trimmed.tobytes())
    return s0 / sr, len(trimmed) / sr


async def _synth_edge_once(text: str, mp3_path: Path, voice: str, voice_rate: str, boundary: str = "WordBoundary") -> List[Dict]:
    mp3_path.unlink(missing_ok=True)
    comm = edge_tts.Communicate(text, voice, rate=voice_rate, boundary=boundary)
    words: List[Dict] = []
    audio_bytes = 0
    try:
        with open(mp3_path, "wb") as f:
            async for ch in comm.stream():
                if ch["type"] == "audio":
                    data = ch["data"]
                    f.write(data)
                    audio_bytes += len(data)
                elif ch["type"] == "WordBoundary":
                    words.append({
                        "start": ch["offset"] / 1e7,
                        "dur": ch["duration"] / 1e7,
                        "text": ch["text"],
                    })
    except Exception:
        mp3_path.unlink(missing_ok=True)
        raise
    if audio_bytes < 256:
        mp3_path.unlink(missing_ok=True)
        raise RuntimeError(f"Edge-TTS produced empty audio ({audio_bytes} bytes) for voice {voice}.")
    return words


async def _synth_beat_async(text: str, mp3_path: Path, voice: str, voice_rate: str) -> Tuple[List[Dict], str]:
    """Resilient zero-API-key TTS with backoff, SentenceBoundary fallback, voice rotation & last-resort free TTS."""
    clean_text = sanitize_tts_text(text)
    voice_chain = build_fallback_voice_chain(voice)
    primary = voice_chain[0]

    # Attempt plan: retry requested voice first (WordBoundary x2, then SentenceBoundary + neutral rate),
    # then rotate to reliable same-gender Neural voices before last-resort free TTS.
    attempts: List[Tuple[str, str, str, float]] = [
        (primary, voice_rate, "WordBoundary", 0.0),
        (primary, voice_rate, "WordBoundary", 1.6),
        (primary, "+0%", "SentenceBoundary", 2.2),
    ]
    for fb_voice in voice_chain[1:4]:
        attempts.append((fb_voice, voice_rate, "WordBoundary", 1.8))
        attempts.append((fb_voice, "+0%", "SentenceBoundary", 1.6))

    last_exc: Optional[Exception] = None
    for idx, (cand_voice, cand_rate, cand_boundary, delay_s) in enumerate(attempts):
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        try:
            words = await _synth_edge_once(clean_text, mp3_path, cand_voice, cand_rate, boundary=cand_boundary)
            if idx > 0:
                print(f"    [TTS Recovered] voice={cand_voice} rate={cand_rate} boundary={cand_boundary} (attempt #{idx + 1})", flush=True)
            return words, cand_voice
        except Exception as exc:
            last_exc = exc
            print(f"    [TTS Retry {idx + 1}/{len(attempts)}] voice={cand_voice} ({cand_boundary}) failed: {str(exc)[:140]}", flush=True)

    # Last-resort free fallback if Microsoft Edge-TTS is temporarily IP-blocking the VPS
    try:
        print("    [TTS Fallback] Microsoft Edge-TTS unavailable; switching to free fallback TTS...", flush=True)
        lang_hint = primary.split("-")[0] if "-" in primary else "en"
        await asyncio.to_thread(synth_google_translate_tts_mp3, clean_text, mp3_path, lang_hint)
        return [], primary
    except Exception as fb_exc:
        raise RuntimeError(f"Edge-TTS failed after retries ({last_exc}); fallback TTS also failed ({fb_exc})") from last_exc


def generate_voiceovers_and_timeline(
    chapters: List[ChapterSpec],
    vo_dir: Path,
    voice: str = DEFAULT_VOICE,
    voice_rate: str = DEFAULT_VOICE_RATE,
    allow_overlap: bool = True,
) -> Dict:
    vo_dir.mkdir(parents=True, exist_ok=True)
    print("\n[1/6] Generating edge-tts voiceovers & computing exact beat timeline...", flush=True)
    beat_data: Dict[str, Dict] = {}

    async def synth_all():
        active_voice = voice
        synth_count = 0
        for ch in chapters:
            for beat in ch.beats:
                mp3_p = vo_dir / f"{beat.beat_id}.mp3"
                wav_p = vo_dir / f"{beat.beat_id}.wav"
                words_p = vo_dir / f"{beat.beat_id}_words.json"
                if wav_p.exists() and words_p.exists() and wav_p.stat().st_size > 1024:
                    info = json.loads(words_p.read_text(encoding="utf-8"))
                    if info.get("text") == beat.text and info.get("voice") in (voice, active_voice) and info.get("rate") == voice_rate:
                        beat_data[beat.beat_id] = info
                        continue
                if synth_count > 0:
                    # Polite spacing between Edge-TTS beats prevents Microsoft close-1006 burst throttling
                    await asyncio.sleep(0.45)
                words, used_voice = await _synth_beat_async(beat.text, mp3_p, active_voice, voice_rate)
                active_voice = used_voice
                synth_count += 1
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(mp3_p), "-ar", str(SR), "-ac", "2", str(wav_p)],
                    check=True,
                )
                trim_s, dur = trim_wav_silence(wav_p)
                if words:
                    for w in words:
                        w["start"] = max(0.0, w["start"] - trim_s)
                        if w["start"] + w["dur"] > dur:
                            w["dur"] = max(0.04, dur - w["start"])
                else:
                    words = estimate_word_boundaries(beat.text, dur)
                info = {
                    "id": beat.beat_id,
                    "text": beat.text,
                    "voice": used_voice,
                    "rate": voice_rate,
                    "dur": dur,
                    "wav": str(wav_p),
                    "words": words,
                }
                words_p.write_text(json.dumps(info, indent=2), encoding="utf-8")
                beat_data[beat.beat_id] = info
                print(f"  VO {beat.beat_id}: {dur:.2f}s ({len(words)} words, voice={used_voice})", flush=True)

    asyncio.run(synth_all())

    timeline: Dict = {"chapters": [], "xfade_times": [], "words": [], "total_dur": 0.0}
    global_cursor = 0.0
    for ci, ch in enumerate(chapters):
        ch_global_start = global_cursor
        if ci > 0:
            timeline["xfade_times"].append(ch_global_start)

        lead_in = ch.lead_in if ch.lead_in is not None else (0.22 if ch.kind == "intro" else (0.28 if ch.kind == "outro" else 0.25))
        tail_pad = ch.tail_pad if ch.tail_pad is not None else (0.35 if ch.kind == "intro" else (1.40 if ch.kind == "outro" else 0.35))
        gap_between = BEAT_GAP + ch.extra_beat_pad

        local_t = lead_in
        ch_beats_out = []
        for bi, beat in enumerate(ch.beats):
            binfo = beat_data[beat.beat_id]
            bdur = binfo["dur"]
            audio_local_start = local_t
            audio_global_start = ch_global_start + audio_local_start

            vis_start = 0.0 if bi == 0 else (audio_local_start - gap_between * 0.30)
            if bi == len(ch.beats) - 1:
                vis_end = audio_local_start + bdur + tail_pad + ch.extra_beat_pad
            else:
                vis_end = audio_local_start + bdur + gap_between * 0.70

            ch_beats_out.append({
                "beat_id": beat.beat_id,
                "wav": binfo["wav"],
                "audio_local_start": audio_local_start,
                "audio_global_start": audio_global_start,
                "audio_dur": bdur,
                "vis_start": vis_start,
                "vis_dur": vis_end - vis_start,
            })

            for w in binfo["words"]:
                timeline["words"].append({
                    "start": audio_global_start + w["start"],
                    "end": audio_global_start + w["start"] + w["dur"],
                    "text": w["text"],
                    "beat_id": beat.beat_id,
                })

            local_t += bdur + (gap_between if bi < len(ch.beats) - 1 else 0.0)

        ch_frames = int(round((local_t + tail_pad + ch.extra_beat_pad) * FPS))
        ch_dur = ch_frames / FPS
        if ch_beats_out:
            prev_sum = sum(b["vis_dur"] for b in ch_beats_out[:-1])
            ch_beats_out[-1]["vis_dur"] = ch_dur - prev_sum

        timeline["chapters"].append({
            "ch_id": ch.ch_id,
            "kind": ch.kind,
            "global_start": ch_global_start,
            "dur": ch_dur,
            "frames": ch_frames,
            "xfade_dur": ch.xfade_dur,
            "beats": ch_beats_out,
        })
        print(f"  Chapter {ch.ch_id}: start={ch_global_start:.2f}s, dur={ch_dur:.2f}s ({ch_frames}f)", flush=True)

        if allow_overlap and ci < len(chapters) - 1:
            global_cursor = ch_global_start + ch_dur - chapters[ci + 1].xfade_dur
        else:
            global_cursor = ch_global_start + ch_dur

    timeline["total_dur"] = global_cursor
    timeline["allow_overlap"] = bool(allow_overlap)
    print(f"  ==> Total exact timeline duration: {global_cursor:.2f}s ({int(global_cursor//60)}:{global_cursor%60:05.2f})", flush=True)

    total_samples = int(math.ceil(global_cursor * SR))
    vo_buf = np.zeros((total_samples, 2), dtype=np.float32)
    for ch_t in timeline["chapters"]:
        for b in ch_t["beats"]:
            with wave.open(b["wav"], "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            arr = np.frombuffer(raw, dtype=np.int16).reshape(-1, 2).astype(np.float32) / 32768.0
            s0 = int(round(b["audio_global_start"] * SR))
            s1 = min(total_samples, s0 + len(arr))
            if s1 > s0:
                vo_buf[s0:s1] += arr[: s1 - s0]

    vo_master = vo_dir / "vo_master.wav"
    vo_int16 = np.clip(vo_buf * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(vo_master), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(vo_int16.tobytes())

    timeline["vo_master"] = str(vo_master)
    (vo_dir / "timeline.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    return timeline


def run_whisper_alignment(vo_master: Path, vo_dir: Path, words: List[Dict], low_ram: bool = False) -> List[Dict]:
    """Decode audio via FFmpeg f32le PCM pipe into faster-whisper (avoids pyav metadata_errors)."""
    whisper_json = vo_dir / ("whisper_words_lowram.json" if low_ram else "whisper_words.json")
    if whisper_json.exists():
        w_words = json.loads(whisper_json.read_text(encoding="utf-8"))
        print(f"  Reusing cached faster-whisper alignment ({len(w_words)} words)", flush=True)
    else:
        model_name = "tiny.en" if low_ram else "base.en"
        print(f"  Running local faster-whisper ({model_name}, word_timestamps=True)...", flush=True)
        try:
            p = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(vo_master), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                capture_output=True,
                check=True,
            )
            audio_np = np.frombuffer(p.stdout, dtype=np.float32)
            model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=1 if low_ram else 4)
            segs, _ = model.transcribe(audio_np, word_timestamps=True, vad_filter=False)
            w_words = []
            for s in segs:
                if s.words:
                    for ww in s.words:
                        tok = ww.word.strip()
                        if tok:
                            w_words.append({"start": float(ww.start), "end": float(ww.end), "text": tok})
            whisper_json.write_text(json.dumps(w_words, indent=2), encoding="utf-8")
            print(f"  faster-whisper extracted {len(w_words)} word timestamps.", flush=True)
            del segs
            del model
            del audio_np
            gc.collect()
        except Exception as exc:
            print(f"  faster-whisper skipped ({exc}); using exact Edge-TTS WordBoundary timestamps.", flush=True)
            return [dict(w) for w in words]

    def _norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    gt_keys = [_norm(w["text"]) for w in words]
    wh_keys = [_norm(w["text"]) for w in w_words]
    sm = difflib.SequenceMatcher(None, gt_keys, wh_keys, autojunk=False)
    aligned = [dict(w) for w in words]
    matched_count = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                gw = aligned[i1 + k]
                ww = w_words[j1 + k]
                if gw.get("estimated"):
                    if abs(gw["start"] - ww["start"]) <= 1.25:
                        gw["start"] = float(ww["start"])
                        gw["end"] = max(gw["start"] + 0.05, float(ww["end"]))
                        matched_count += 1
                elif abs(gw["start"] - ww["start"]) <= 0.10 and abs(gw["end"] - ww["end"]) <= 0.12:
                    new_s = 0.65 * gw["start"] + 0.35 * ww["start"]
                    new_e = max(new_s + 0.05, 0.65 * gw["end"] + 0.35 * ww["end"])
                    gw["start"] = new_s
                    gw["end"] = new_e
                    matched_count += 1
    print(f"  Whisper-verified & aligned {matched_count}/{len(words)} words within +-0.10s.", flush=True)
    return aligned


def default_normalize_tokens(words: List[Dict], extra_casing: Optional[Dict[str, str]] = None) -> List[Dict]:
    casing = {
        "glennbot": "GlennBot",
        "glennbot's": "GlennBot's",
        "automations": "Automations",
        "n8n": "n8n",
        "vapi": "VAPI",
        "paypal": "PayPal",
        "api": "API",
        "crm": "CRM",
        "oauth": "OAuth",
        "google": "Google",
        "sheets": "Sheets",
        "gmail": "Gmail",
        "whatsapp": "WhatsApp",
        "instagram": "Instagram",
        "facebook": "Facebook",
        "tiktok": "TikTok",
        "youtube": "YouTube",
        "gemini": "Gemini",
        "postgresql": "PostgreSQL",
    }
    if extra_casing:
        casing.update({k.lower(): v for k, v in extra_casing.items()})

    out: List[Dict] = []
    n = len(words)
    i = 0

    def _same_beat(a: int, b: int) -> bool:
        return 0 <= a < n and 0 <= b < n and words[a]["beat_id"] == words[b]["beat_id"]

    def _alnum(idx: int) -> str:
        return re.sub(r"[^a-z0-9]", "", words[idx]["text"].lower())

    def _low(idx: int) -> str:
        return words[idx]["text"].strip().lower().strip(".,;:?!")

    def _trailing_punct(idx: int) -> str:
        t = words[idx]["text"].strip()
        return t[len(t.rstrip(".,;:?!")) :]

    while i < n:
        w = words[i]
        bid = w["beat_id"]
        txt = w["text"].strip()
        low = _low(i)

        # Normalize spoken 'en-eight-en' -> 'n8n'
        if _alnum(i) == "eneighten":
            out.append({"start": w["start"], "end": w["end"], "text": "n8n" + _trailing_punct(i), "beat_id": bid})
            i += 1
            continue
        if low == "en":
            acc = "en"
            matched = False
            for j in range(i + 1, min(n, i + 6)):
                if not _same_beat(i, j):
                    break
                piece = _alnum(j)
                if piece in ("eight", "8", "en", ""):
                    acc += piece
                    if acc in ("eneighten", "en8en"):
                        out.append({"start": w["start"], "end": words[j]["end"], "text": "n8n" + _trailing_punct(j), "beat_id": bid})
                        i = j + 1
                        matched = True
                        break
                else:
                    break
            if matched:
                continue

        # Glue standalone punctuation onto preceding token
        if txt in (".", ",", ";", ":", "?", "!", "—", "-") and out and out[-1]["beat_id"] == bid:
            if txt not in ("—", "-"):
                out[-1]["text"] += txt
            out[-1]["end"] = max(out[-1]["end"], w["end"])
            i += 1
            continue

        clean_key = txt.lower().strip(".,;:?!")
        if clean_key in casing:
            trailing = txt[len(txt.rstrip(".,;:?!")) :]
            txt = casing[clean_key] + trailing

        item = dict(w)
        item["text"] = txt
        out.append(item)
        i += 1

    return out


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    cs = int(round(sec * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _fmt_srt_time(sec: float) -> str:
    sec = max(0.0, sec)
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def generate_ass_and_srt_captions(
    timeline: Dict,
    vo_dir: Path,
    ass_path: Path,
    srt_path: Path,
    config: ProjectConfig,
    low_ram: bool = False,
) -> None:
    print(f"[2/6] Aligning with faster-whisper & generating .ass + .srt captions -> {ass_path.name}", flush=True)
    aligned = run_whisper_alignment(Path(timeline["vo_master"]), vo_dir, timeline["words"], low_ram=low_ram)
    if config.custom_token_normalizer is not None:
        words = config.custom_token_normalizer(aligned)
    else:
        words = default_normalize_tokens(aligned, extra_casing=config.casing_map)

    phrases: List[List[Dict]] = []
    cur: List[Dict] = []
    for w in words:
        cur_chars = sum(len(x["text"]) + 1 for x in cur)
        gap = (w["start"] - cur[-1]["end"]) if cur else 0.0
        same_beat = (w["beat_id"] == cur[-1]["beat_id"]) if cur else True
        is_long_tok = len(w["text"]) >= 22
        has_long_tok = any(len(x["text"]) >= 22 for x in cur)

        should_break = False
        if cur:
            prev_txt = str(cur[-1].get("text") or "")
            prev_ended_sentence = bool(prev_txt) and prev_txt[-1] in ".?!" and not (len(prev_txt) >= 2 and prev_txt[-2].isdigit())
            if not same_beat:
                should_break = True
            elif prev_ended_sentence:
                should_break = True
            elif is_long_tok and cur_chars > 14:
                should_break = True
            elif has_long_tok and cur_chars + len(w["text"]) > 44:
                should_break = True
            elif gap > 0.34 and len(cur) >= 2:
                should_break = True
            elif len(cur) >= 5:
                should_break = True
            elif not has_long_tok and cur_chars + len(w["text"]) > 36 and len(cur) >= 3:
                should_break = True

        if should_break:
            phrases.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        phrases.append(cur)

    merged: List[List[Dict]] = []
    for ph in phrases:
        prev_tail_txt = str(merged[-1][-1].get("text") or "") if merged else ""
        prev_tail_sentence = bool(prev_tail_txt) and prev_tail_txt[-1] in ".?!"
        if (
            len(ph) == 1
            and len(ph[0]["text"]) < 20
            and merged
            and not prev_tail_sentence
            and merged[-1][-1]["beat_id"] == ph[0]["beat_id"]
            and len(merged[-1]) <= 5
            and not any(len(x["text"]) >= 22 for x in merged[-1])
        ):
            merged[-1].extend(ph)
        else:
            merged.append(ph)
    phrases = merged

    header = f"""[Script Info]
Title: {config.ass_title}
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Segoe UI,42,&H00FCFAF8,&H00FCFAF8,&HA8140B05,&HA8140B05,-1,0,0,0,100,100,0.4,0,3,13,0,2,80,80,50,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ass_lines = [header]
    srt_blocks: List[str] = []
    caption_events: List[Dict] = []
    CYAN_TAG = r"{\c&H00FFF000&}"
    WHITE_TAG = r"{\c&H00FCFAF8&}"

    for pi, ph in enumerate(phrases):
        next_phrase_start = phrases[pi + 1][0]["start"] if pi + 1 < len(phrases) else (ph[-1]["end"] + 0.35)
        ph_start = ph[0]["start"]
        ph_end = min(ph[-1]["end"] + 0.14, next_phrase_start - 0.02)
        if ph_end <= ph_start + 0.05:
            ph_end = ph_start + 0.10
        srt_text = " ".join(tok["text"] for tok in ph)
        srt_blocks.append(f"{pi + 1}\n{_fmt_srt_time(ph_start)} --> {_fmt_srt_time(ph_end)}\n{srt_text}\n")
        phrase_words = [token["text"] for token in ph]

        for wi, w in enumerate(ph):
            ev_start = w["start"]
            ev_end = ph[wi + 1]["start"] if wi + 1 < len(ph) else ph_end
            if ev_end <= ev_start + 0.02:
                ev_end = ev_start + 0.05
            parts = []
            for j, token in enumerate(ph):
                txt = token["text"].replace("{", "(").replace("}", ")")
                parts.append(f"{CYAN_TAG}{txt}{WHITE_TAG}" if j == wi else txt)
            rendered = "  " + " ".join(parts) + "  "
            ass_lines.append(f"Dialogue: 0,{_fmt_ass_time(ev_start)},{_fmt_ass_time(ev_end)},Default,,0,0,0,,{rendered}\n")
            caption_events.append({
                "start": float(ev_start),
                "end": float(ev_end),
                "words": phrase_words,
                "active_idx": wi,
            })

    timeline["caption_events"] = caption_events
    ass_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text("".join(ass_lines), encoding="utf-8-sig")
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
    print(f"  Generated {len(phrases)} caption phrases ({len(words)} highlighted word events).", flush=True)


# ==============================================================================
# 4. PROCEDURAL DARK-TECH BGM, GLASS UI CHIMES, WHOOSHES & -14 LUFS MASTERING
# ==============================================================================

def _lowpass_fft(x: np.ndarray, cutoff_hz: float, sr: int) -> np.ndarray:
    n = len(x)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    f0, f1 = cutoff_hz * 0.75, cutoff_hz * 1.45
    h = np.ones_like(freqs)
    mask = (freqs > f0) & (freqs < f1)
    h[mask] = 0.5 * (1.0 + np.cos(np.pi * (freqs[mask] - f0) / (f1 - f0)))
    h[freqs >= f1] = 0.0
    if x.ndim == 1:
        return np.fft.irfft(np.fft.rfft(x) * h, n=n).astype(np.float32)
    out = np.empty_like(x, dtype=np.float32)
    for ch in range(x.shape[1]):
        out[:, ch] = np.fft.irfft(np.fft.rfft(x[:, ch]) * h, n=n)
    return out


def generate_ambient_bgm(total_dur: float, out_wav: Path) -> None:
    """Synthesize warm dark-tech ambient synth bed (Cmaj9 -> Am9 -> Fmaj9 -> G6 at 94 BPM)."""
    print("[3/6] Synthesizing dark-tech ambient BGM, glass UI chimes & whoosh SFX...", flush=True)
    dur = total_dur + 1.0
    n = int(math.ceil(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR

    bpm = 94.0
    beat_sec = 60.0 / bpm
    bar_sec = beat_sec * 4.0

    chords = [
        [130.81, 196.00, 246.94, 293.66, 329.63],
        [110.00, 164.81, 196.00, 246.94, 261.63],
        [87.31,  130.81, 164.81, 196.00, 220.00],
        [98.00,  146.83, 164.81, 246.94, 293.66],
    ]
    arp_notes = [
        [329.63, 392.00, 493.88, 587.33],
        [261.63, 329.63, 392.00, 493.88],
        [220.00, 261.63, 329.63, 392.00],
        [246.94, 293.66, 392.00, 493.88],
    ]

    pad_l = np.zeros(n, dtype=np.float32)
    pad_r = np.zeros(n, dtype=np.float32)
    pluck_l = np.zeros(n, dtype=np.float32)
    pluck_r = np.zeros(n, dtype=np.float32)
    pulse = np.zeros(n, dtype=np.float32)

    for b in range(int(math.ceil(dur / bar_sec)) + 1):
        ci = b % 4
        b_start = int(b * bar_sec * SR)
        if b_start >= n:
            break
        seg_len = min(int(bar_sec * SR), n - b_start)
        bt = np.arange(seg_len, dtype=np.float32) / SR

        env = np.ones(seg_len, dtype=np.float32)
        fade = min(int(0.28 * SR), seg_len // 3)
        if fade > 0:
            env[:fade] = np.sin(0.5 * np.pi * np.linspace(0, 1, fade, dtype=np.float32)) ** 2
            env[-fade:] = np.cos(0.5 * np.pi * np.linspace(0, 1, fade, dtype=np.float32)) ** 2

        ch_l = np.zeros(seg_len, dtype=np.float32)
        ch_r = np.zeros(seg_len, dtype=np.float32)
        for fi, freq in enumerate(chords[ci]):
            amp = 0.24 if fi == 0 else (0.14 if fi <= 2 else 0.09)
            phase0 = b * 0.7 + fi * 1.3
            f_l = freq * (1.0 - 0.0018 * (fi % 2 * 2 - 1))
            f_r = freq * (1.0 + 0.0018 * (fi % 2 * 2 - 1))
            ch_l += amp * (np.sin(2 * np.pi * f_l * bt + phase0) + 0.12 * np.sin(4 * np.pi * f_l * bt + phase0))
            ch_r += amp * (np.sin(2 * np.pi * f_r * bt + phase0 + 0.4) + 0.12 * np.sin(4 * np.pi * f_r * bt + phase0))

        pad_l[b_start : b_start + seg_len] += ch_l * env
        pad_r[b_start : b_start + seg_len] += ch_r * env

        for step in range(4):
            s0 = int((b * bar_sec + step * beat_sec) * SR)
            n_dur = int(min(1.10 * SR, n - s0))
            if n_dur <= 100 or s0 >= n:
                continue
            nt = np.arange(n_dur, dtype=np.float32) / SR
            f = arp_notes[ci][step % len(arp_notes[ci])]
            tone = (np.sin(2 * np.pi * f * nt) + 0.18 * np.sin(4 * np.pi * f * nt) * np.exp(-nt * 8.0)) * np.minimum(1.0, nt / 0.015) * np.exp(-nt * 3.5) * 0.11
            pan = 0.35 if (step % 2 == 0) else 0.65
            pluck_l[s0 : s0 + n_dur] += tone * (1.0 - pan)
            pluck_r[s0 : s0 + n_dur] += tone * pan

        for beat_idx in (0, 2):
            s0 = int((b * bar_sec + beat_idx * beat_sec) * SR)
            k_len = int(min(0.18 * SR, n - s0))
            if k_len <= 100 or s0 >= n:
                continue
            kt = np.arange(k_len, dtype=np.float32) / SR
            phase = 2 * np.pi * np.cumsum(76.0 * np.exp(-kt * 22.0) + 45.0) / SR
            pulse[s0 : s0 + k_len] += 0.13 * np.sin(phase) * np.minimum(1.0, kt / 0.008) * np.exp(-kt * 18.0)

    delay_samp = int(beat_sec * 0.75 * SR)
    if delay_samp < n:
        pluck_l[delay_samp:] += 0.26 * pluck_r[:-delay_samp]
        pluck_r[delay_samp:] += 0.26 * pluck_l[:-delay_samp]

    lfo = 0.88 + 0.12 * np.sin(2 * np.pi * 0.12 * t)
    mix = np.stack([
        pad_l * lfo * 0.55 + pluck_l * 0.68 + pulse * 0.48,
        pad_r * lfo * 0.55 + pluck_r * 0.68 + pulse * 0.48,
    ], axis=1)
    mix = _lowpass_fft(mix, cutoff_hz=2300.0, sr=SR)

    fi_n, fo_n = int(0.8 * SR), int(2.0 * SR)
    if fi_n < n:
        mix[:fi_n] *= np.linspace(0, 1, fi_n, dtype=np.float32)[:, None]
    end_idx = min(n, int(total_dur * SR))
    if fo_n < end_idx:
        mix[end_idx - fo_n : end_idx] *= np.linspace(1, 0, fo_n, dtype=np.float32)[:, None]
        mix[end_idx:] = 0.0

    mix = mix / (np.max(np.abs(mix)) + 1e-6) * 0.70
    pcm = np.clip(mix * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def synth_glass_chime(f1: float = 587.33, f2: float = 880.0, dur: float = 0.62, peak: float = 0.10) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n, dtype=np.float32) / SR
    out = np.zeros((n, 2), dtype=np.float32)
    e1 = np.minimum(1.0, t / 0.008) * np.exp(-t * 8.5)
    n1 = (np.sin(2 * np.pi * f1 * t) + 0.18 * np.sin(4 * np.pi * f1 * t) * np.exp(-t * 14.0)) * e1
    out[:, 0] += n1 * 0.56
    out[:, 1] += n1 * 0.44
    off = int(0.075 * SR)
    if off < n:
        t2 = np.arange(n - off, dtype=np.float32) / SR
        e2 = np.minimum(1.0, t2 / 0.008) * np.exp(-t2 * 7.2)
        n2 = (np.sin(2 * np.pi * f2 * t2) + 0.16 * np.sin(4 * np.pi * f2 * t2) * np.exp(-t2 * 13.0)) * e2
        out[off:, 0] += n2 * 0.44
        out[off:, 1] += n2 * 0.56
    return (out / (float(np.max(np.abs(out))) + 1e-6)) * peak


def generate_sfx_track(timeline: Dict, out_wav: Path, chime_events: Optional[List[Tuple[float, str]]] = None) -> None:
    total_dur = timeline["total_dur"]
    n = int(math.ceil(total_dur * SR))
    buf = np.zeros((n, 2), dtype=np.float32)

    w_dur = 0.42
    wn = int(w_dur * SR)
    wt = np.arange(wn, dtype=np.float32) / SR
    noise = np.random.default_rng(42).standard_normal(wn).astype(np.float32)
    freqs = np.fft.rfftfreq(wn, d=1.0 / SR)
    bp = np.exp(-0.5 * ((freqs - 680.0) / 360.0) ** 2)
    swoosh = np.fft.irfft(np.fft.rfft(noise) * bp, n=wn).astype(np.float32)
    swoosh /= np.max(np.abs(swoosh)) + 1e-6
    bell = np.sin(np.pi * wt / w_dur) ** 1.8
    sub = 0.25 * np.sin(2 * np.pi * np.cumsum(220.0 + 240.0 * np.sin(np.pi * wt / w_dur)) / SR)
    mono_whoosh = (swoosh * 0.75 + sub) * bell
    whoosh_st = np.stack([
        mono_whoosh * np.cos(0.5 * np.pi * wt / w_dur * 0.65 + 0.15),
        mono_whoosh * np.sin(0.5 * np.pi * wt / w_dur * 0.65 + 0.15),
    ], axis=1) * 0.11

    for xt in timeline["xfade_times"]:
        s0 = max(0, int((xt - 0.06) * SR))
        s1 = min(n, s0 + wn)
        if s1 > s0:
            buf[s0:s1] += whoosh_st[: s1 - s0]

    chime_std = synth_glass_chime(587.33, 880.00, dur=0.60, peak=0.10)
    chime_win = synth_glass_chime(659.25, 987.77, dur=0.72, peak=0.11)
    for ct, style in (chime_events or []):
        sig = chime_win if style == "win" else chime_std
        s0 = max(0, int(ct * SR))
        s1 = min(n, s0 + len(sig))
        if s1 > s0:
            buf[s0:s1] += sig[: s1 - s0]

    pcm = np.clip(buf * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def master_audio(vo_wav: Path, bgm_wav: Path, sfx_wav: Path, out_wav: Path, total_dur: float) -> None:
    print("[4/6] Mixing & mastering audio (sidechain ducking + -14 LUFS loudnorm)...", flush=True)
    fc = (
        "[0:a]highpass=f=75,equalizer=f=3200:t=q:w=1.2:g=1.8,"
        "acompressor=threshold=-18dB:ratio=2.5:attack=8:release=120:makeup=1.5,asplit=2[vo_main][vo_sc];"
        "[1:a]volume=-23dB[bgm_lvl];"
        "[bgm_lvl][vo_sc]sidechaincompress=threshold=0.018:ratio=4.5:attack=45:release=380:knee=4[bgm_ducked];"
        "[vo_main][bgm_ducked][2:a]amix=inputs=3:duration=first:dropout_transition=0:normalize=0,"
        f"atrim=0:{total_dur:.4f},asetpts=PTS-STARTPTS,"
        "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=summary[aout]"
    )
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "info",
            "-i", str(vo_wav), "-i", str(bgm_wav), "-i", str(sfx_wav),
            "-filter_complex", fc, "-map", "[aout]",
            "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(out_wav),
        ],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg audio mastering failed:\n{res.stderr[-2000:]}")
    for line in res.stderr.splitlines():
        if any(k in line for k in ("Output Integrated", "Output True Peak", "Output LRA")):
            print(" ", line.strip(), flush=True)


# ==============================================================================
# 5. BRANDED GRAPHICS ENGINE (PILLOW RGBA — #050B14 / #00F0FF / #10B981)
# ==============================================================================

def _rgba_to_bgr_alpha(pil_img: Image.Image) -> Tuple[np.ndarray, np.ndarray]:
    arr = np.array(pil_img.convert("RGBA"))
    return arr[:, :, [2, 1, 0]].astype(np.float32), (arr[:, :, 3:4].astype(np.float32)) / 255.0


def _rgba_to_cropped_layer(pil_img: Image.Image) -> Tuple[int, int, np.ndarray, np.ndarray]:
    bbox = pil_img.getbbox()
    if bbox is None:
        return 0, 0, np.zeros((1, 1, 3), dtype=np.float32), np.zeros((1, 1, 1), dtype=np.float32)
    x0, y0, x1, y1 = bbox
    bgr, a = _rgba_to_bgr_alpha(pil_img.crop(bbox))
    return x0, y0, bgr, a


def build_studio_backdrop() -> np.ndarray:
    img = Image.new("RGBA", (OUT_W, OUT_H), (*NAVY_CANVAS, 255))
    yy, xx = np.mgrid[0:OUT_H, 0:OUT_W].astype(np.float32)
    dist = np.sqrt(((xx - OUT_W * 0.5) / 880.0) ** 2 + ((yy - OUT_H * 0.44) / 520.0) ** 2)
    glow = np.clip(1.0 - dist, 0.0, 1.0) ** 2.2

    base = np.array(img, dtype=np.float32)
    base[:, :, 0] += glow * 4.0
    base[:, :, 1] += glow * 28.0
    base[:, :, 2] += glow * 38.0

    vdist = np.sqrt(((xx - OUT_W * 0.5) / (OUT_W * 0.65)) ** 2 + ((yy - OUT_H * 0.5) / (OUT_H * 0.65)) ** 2)
    vig = np.clip(1.0 - np.clip(vdist - 0.55, 0.0, 1.0) * 0.45, 0.55, 1.0)
    base[:, :, :3] *= vig[:, :, None]

    grid_mask = np.zeros((OUT_H, OUT_W), dtype=np.float32)
    grid_mask[::64, :] = 1.0
    grid_mask[:, ::64] = 1.0
    base[:, :, 0] += grid_mask * 1.5
    base[:, :, 1] += grid_mask * 8.0
    base[:, :, 2] += grid_mask * 11.0
    return np.clip(base[:, :, :3], 0, 255).astype(np.uint8)[:, :, ::-1].copy()


def build_watermark_badge(profile_img: Path, size: int = 54) -> Tuple[np.ndarray, np.ndarray]:
    pad = 10
    full = size + pad * 2
    canvas = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    sh = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse([pad, pad + 2, pad + size, pad + size + 2], fill=(0, 0, 0, 155))
    canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(5)))

    prof = Image.open(profile_img).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    m2 = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(m2).ellipse([0, 0, size * 2 - 1, size * 2 - 1], fill=255)
    mask = m2.resize((size, size), Image.Resampling.LANCZOS)
    badge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    badge.paste(prof, (0, 0), mask)
    canvas.paste(badge, (pad, pad), badge)

    rim = Image.new("RGBA", (full * 2, full * 2), (0, 0, 0, 0))
    ImageDraw.Draw(rim).ellipse(
        [pad * 2 + 1, pad * 2 + 1, (pad + size) * 2 - 1, (pad + size) * 2 - 1],
        outline=(*CYAN, 180), width=3,
    )
    canvas = Image.alpha_composite(canvas, rim.resize((full, full), Image.Resampling.LANCZOS))
    arr = np.array(canvas)
    arr[:, :, 3] = (arr[:, :, 3].astype(np.float32) * 0.82).astype(np.uint8)
    return _rgba_to_bgr_alpha(Image.fromarray(arr))


def build_frame_chrome(preset: CropPreset) -> Dict:
    box_w, box_h, box_x, box_y, radius = preset.box_w, preset.box_h, preset.box_x, preset.box_y, preset.radius
    m2 = Image.new("L", (box_w * 2, box_h * 2), 0)
    ImageDraw.Draw(m2).rounded_rectangle([0, 0, box_w * 2 - 1, box_h * 2 - 1], radius=radius * 2, fill=255)
    mask_f = (np.array(m2.resize((box_w, box_h), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0)[:, :, None]

    backdrop_rgba = Image.fromarray(build_studio_backdrop()[:, :, ::-1]).convert("RGBA")
    shadow = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [box_x - 4, box_y + 8, box_x + box_w + 4, box_y + box_h + 18], radius=radius + 4, fill=(1, 3, 8, 195),
    )
    backdrop_rgba = Image.alpha_composite(backdrop_rgba, shadow.filter(ImageFilter.GaussianBlur(22)))

    glow = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(
        [box_x - 2, box_y - 2, box_x + box_w + 2, box_y + box_h + 2], radius=radius + 2, outline=(*CYAN, 62), width=4,
    )
    backdrop_rgba = Image.alpha_composite(backdrop_rgba, glow.filter(ImageFilter.GaussianBlur(6)))
    bg_bgr = np.array(backdrop_rgba.convert("RGB"))[:, :, ::-1].copy()

    pad = 4
    ow, oh = box_w + pad * 2, box_h + pad * 2
    b2 = Image.new("RGBA", (ow * 2, oh * 2), (0, 0, 0, 0))
    ImageDraw.Draw(b2).rounded_rectangle(
        [pad * 2, pad * 2, (pad + box_w) * 2 - 1, (pad + box_h) * 2 - 1], radius=radius * 2, outline=(*CYAN, 105), width=3,
    )
    border_bgr, border_a = _rgba_to_bgr_alpha(b2.resize((ow, oh), Image.Resampling.LANCZOS))
    strip = radius + pad + 4
    border_strips = [
        (box_x - pad, box_y - pad, border_bgr[:strip, :], border_a[:strip, :]),
        (box_x - pad, box_y + box_h + pad - strip, border_bgr[oh - strip :, :], border_a[oh - strip :, :]),
        (box_x - pad, box_y - pad + strip, border_bgr[strip : oh - strip, :strip], border_a[strip : oh - strip, :strip]),
        (box_x + box_w + pad - strip, box_y - pad + strip, border_bgr[strip : oh - strip, ow - strip :], border_a[strip : oh - strip, ow - strip :]),
    ]
    cs = radius + 2
    corner_bg = [
        (0, 0, bg_bgr[box_y : box_y + cs, box_x : box_x + cs].astype(np.float32), mask_f[:cs, :cs]),
        (box_w - cs, 0, bg_bgr[box_y : box_y + cs, box_x + box_w - cs : box_x + box_w].astype(np.float32), mask_f[:cs, box_w - cs :]),
        (0, box_h - cs, bg_bgr[box_y + box_h - cs : box_y + box_h, box_x : box_x + cs].astype(np.float32), mask_f[box_h - cs :, :cs]),
        (box_w - cs, box_h - cs, bg_bgr[box_y + box_h - cs : box_y + box_h, box_x + box_w - cs : box_x + box_w].astype(np.float32), mask_f[box_h - cs :, box_w - cs :]),
    ]
    return {
        "preset": preset, "box_x": box_x, "box_y": box_y, "box_w": box_w, "box_h": box_h,
        "cs": cs, "corner_bg": corner_bg, "bg_bgr": bg_bgr, "border_strips": border_strips,
    }


def build_lower_third_asset(title: str, subtitle: str) -> Tuple[np.ndarray, np.ndarray]:
    f_title, f_sub = load_font("bold", 24), load_font("semibold", 17)
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    card_w = max(dummy.textbbox((0, 0), title, font=f_title)[2], dummy.textbbox((0, 0), subtitle, font=f_sub)[2]) + 64
    card_h, pad = 84, 18
    full_w, full_h = card_w + pad * 2, card_h + pad * 2

    canvas = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
    sh = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 5, pad + card_w, pad + card_h + 5], radius=12, fill=(0, 0, 0, 165))
    canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(10)))

    card = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle([pad, pad, pad + card_w, pad + card_h], radius=12, fill=(*SLATE_GLASS, 236), outline=(*CYAN, 85), width=1)
    bar_glow = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
    ImageDraw.Draw(bar_glow).rounded_rectangle([pad + 1, pad + 10, pad + 8, pad + card_h - 10], radius=3, fill=(*CYAN, 175))
    card = Image.alpha_composite(card, bar_glow.filter(ImageFilter.GaussianBlur(5)))

    dr = ImageDraw.Draw(card)
    dr.rounded_rectangle([pad + 2, pad + 10, pad + 7, pad + card_h - 10], radius=3, fill=(*CYAN, 255))
    dr.text((pad + 24, pad + 13), title, font=f_title, fill=(*WHITE, 255))
    dr.text((pad + 24, pad + 48), subtitle, font=f_sub, fill=(*SUB_LIGHT, 238))
    return _rgba_to_bgr_alpha(Image.alpha_composite(canvas, card))


def build_status_pill_asset(text: str, accent_rgb: Tuple[int, int, int] = EMERALD) -> Tuple[np.ndarray, np.ndarray, int]:
    f = load_font("bold", 19)
    bb = ImageDraw.Draw(Image.new("RGBA", (10, 10))).textbbox((0, 0), text, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pill_w, pill_h, pad = tw + 64, 46, 12
    fw, fh = pill_w + pad * 2, pill_h + pad * 2

    canvas = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    sh = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 3, pad + pill_w, pad + pill_h + 3], radius=pill_h // 2, fill=(0, 0, 0, 165))
    canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(7)))

    pill = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle([pad, pad, pad + pill_w, pad + pill_h], radius=pill_h // 2, fill=(*SLATE_GLASS, 235), outline=(*accent_rgb, 210), width=2)
    dot_cx, dot_cy = pad + 24, pad + pill_h // 2
    dot_glow = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    ImageDraw.Draw(dot_glow).ellipse([dot_cx - 8, dot_cy - 8, dot_cx + 8, dot_cy + 8], fill=(*accent_rgb, 190))
    pill = Image.alpha_composite(pill, dot_glow.filter(ImageFilter.GaussianBlur(4)))
    dr = ImageDraw.Draw(pill)
    dr.ellipse([dot_cx - 5, dot_cy - 5, dot_cx + 5, dot_cy + 5], fill=(*accent_rgb, 255))
    dr.text((pad + 40, pad + (pill_h - th) // 2 - 3), text, font=f, fill=(*WHITE, 255))
    bgr, a = _rgba_to_bgr_alpha(Image.alpha_composite(canvas, pill))
    return bgr, a, pad


def prepare_cover_kenburns_canvas(cover_img: Path) -> np.ndarray:
    cw, ch = 2112, 1188
    bg = Image.new("RGBA", (cw, ch), (*NAVY_CANVAS, 255))
    cov = Image.open(cover_img).convert("RGBA")
    new_h = int(round(cw * cov.height / cov.width))
    cov = cov.resize((cw, new_h), Image.Resampling.LANCZOS)

    arr = np.array(cov, dtype=np.float32)
    y_grad = np.ones(new_h, dtype=np.float32)
    f_px = int(new_h * 0.22)
    y_grad[:f_px] = np.sin(0.5 * np.pi * np.linspace(0, 1, f_px)) ** 1.6
    y_grad[-f_px:] = np.cos(0.5 * np.pi * np.linspace(0, 1, f_px)) ** 1.6
    arr[:, :, 3] = 255.0 * y_grad[:, None]
    cov_f = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    bg.paste(cov_f, (0, (ch - new_h) // 2 - 20), cov_f)

    np_bg = np.array(bg.convert("RGB"), dtype=np.float32)
    yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
    r = np.sqrt(((xx - cw * 0.5) / (cw * 0.27)) ** 2 + ((yy - ch * 0.50) / (ch * 0.34)) ** 2)
    center_mask = 0.5 * (1.0 + np.cos(np.pi * np.clip((r - 0.78) / 0.68, 0.0, 1.0)))
    dark_alpha = 0.36 + 0.63 * center_mask
    navy = np.array(NAVY_CANVAS, dtype=np.float32)[None, None, :]
    np_bg = np_bg * (1.0 - dark_alpha[:, :, None]) + navy * dark_alpha[:, :, None]

    r_glow = np.sqrt(((xx - cw * 0.5) / 620.0) ** 2 + ((yy - ch * 0.42) / 380.0) ** 2)
    glow = np.clip(1.0 - r_glow, 0.0, 1.0) ** 2.3
    np_bg[:, :, 0] += glow * 3.0
    np_bg[:, :, 1] += glow * 34.0
    np_bg[:, :, 2] += glow * 42.0
    return np.clip(np_bg, 0, 255).astype(np.uint8)[:, :, ::-1].copy()


def build_profile_hero_badge(profile_img: Path, size: int = 200) -> Image.Image:
    pad = 44
    full = size + pad * 2
    canvas = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    aura = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    ImageDraw.Draw(aura).ellipse([pad - 4, pad - 4, pad + size + 4, pad + size + 4], fill=(*CYAN, 95))
    canvas = Image.alpha_composite(canvas, aura.filter(ImageFilter.GaussianBlur(24)))

    sh = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse([pad, pad + 8, pad + size, pad + size + 8], fill=(0, 0, 0, 195))
    canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(14)))

    prof = Image.open(profile_img).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    m2 = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(m2).ellipse([0, 0, size * 2 - 1, size * 2 - 1], fill=255)
    circ = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    circ.paste(prof, (0, 0), m2.resize((size, size), Image.Resampling.LANCZOS))
    canvas.paste(circ, (pad, pad), circ)

    rim = Image.new("RGBA", (full * 2, full * 2), (0, 0, 0, 0))
    ImageDraw.Draw(rim).ellipse([pad * 2, pad * 2, (pad + size) * 2 - 1, (pad + size) * 2 - 1], outline=(*CYAN, 225), width=6)
    return Image.alpha_composite(canvas, rim.resize((full, full), Image.Resampling.LANCZOS))


def build_intro_text_layers(spec: IntroSpec) -> Dict[str, Tuple[int, int, np.ndarray, np.ndarray]]:
    layers = {}
    f_eye = load_font("bold", 24)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    bb = dr.textbbox((0, 0), spec.eyebrow, font=f_eye)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pw, ph = tw + 56, th + 24
    px, py = (OUT_W - pw) // 2, 424
    dr.rounded_rectangle([px, py, px + pw, py + ph], radius=ph // 2, fill=(0, 240, 255, 22), outline=(*CYAN, 185), width=2)
    dr.text((px + 28, py + 9), spec.eyebrow, font=f_eye, fill=(*CYAN, 255))
    layers["eyebrow"] = _rgba_to_cropped_layer(im)

    f_title = fit_font("black", spec.title, max_size=56, max_width=1700)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    tw = dr.textbbox((0, 0), spec.title, font=f_title)[2]
    tx, ty = (OUT_W - tw) // 2, 504
    dr.text((tx, ty + 4), spec.title, font=f_title, fill=(0, 0, 0, 175))
    dr.text((tx, ty), spec.title, font=f_title, fill=(*WHITE, 255))
    layers["title"] = _rgba_to_cropped_layer(im)

    f_sub = fit_font("semibold", spec.subtitle, max_size=26, max_width=1680)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle([(OUT_W - 280) // 2, 606, OUT_W // 2, 610], radius=2, fill=(*CYAN, 235))
    dr.rounded_rectangle([OUT_W // 2, 606, (OUT_W + 280) // 2, 610], radius=2, fill=(*EMERALD, 235))
    tw = dr.textbbox((0, 0), spec.subtitle, font=f_sub)[2]
    dr.text(((OUT_W - tw) // 2, 638), spec.subtitle, font=f_sub, fill=(*SUB_LIGHT, 248))
    f_by = load_font("semibold", 21)
    tw2 = dr.textbbox((0, 0), spec.meta, font=f_by)[2]
    dr.text(((OUT_W - tw2) // 2, 706), spec.meta, font=f_by, fill=(*MUTED, 230))
    layers["subtitle"] = _rgba_to_cropped_layer(im)
    return layers


def build_outro_text_layers(spec: OutroSpec) -> Dict[str, Tuple[int, int, np.ndarray, np.ndarray]]:
    layers = {}
    f_title = fit_font("black", spec.headline, max_size=48, max_width=1740)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    tw = dr.textbbox((0, 0), spec.headline, font=f_title)[2]
    tx, ty = (OUT_W - tw) // 2, 456
    dr.text((tx, ty + 4), spec.headline, font=f_title, fill=(0, 0, 0, 175))
    dr.text((tx, ty), spec.headline, font=f_title, fill=(*WHITE, 255))
    layers["headline"] = _rgba_to_cropped_layer(im)

    f_sub = fit_font("semibold", spec.subline, max_size=27, max_width=1680)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    tw = dr.textbbox((0, 0), spec.subline, font=f_sub)[2]
    dr.text(((OUT_W - tw) // 2, 546), spec.subline, font=f_sub, fill=(*SUB_LIGHT, 245))
    layers["subline"] = _rgba_to_cropped_layer(im)

    f_cta = fit_font("bold", spec.cta, max_size=26, max_width=1450)
    im = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    bb = dr.textbbox((0, 0), spec.cta, font=f_cta)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pw, ph = tw + 92, 70
    px, py = (OUT_W - pw) // 2, 636

    glow = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle([px - 4, py - 4, px + pw + 4, py + ph + 4], radius=ph // 2 + 4, fill=(*CYAN, 70))
    im = Image.alpha_composite(im, glow.filter(ImageFilter.GaussianBlur(14)))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle([px, py, px + pw, py + ph], radius=ph // 2, fill=(*SLATE_GLASS, 240), outline=(*CYAN, 235), width=2)
    dr.ellipse([px + 28, py + ph // 2 - 6, px + 40, py + ph // 2 + 6], fill=(*EMERALD, 255))
    dr.text((px + 54, py + (ph - th) // 2 - 3), spec.cta, font=f_cta, fill=(*WHITE, 255))
    layers["cta"] = _rgba_to_cropped_layer(im)
    return layers


# ==============================================================================
# 6. VIDEO RENDERING ENGINE (SUB-PIXEL COSINE ZOOM + FEATHERED PRIVACY BLURS)
# ==============================================================================

def compute_zoom(spec: ZoomSpec, u: float) -> float:
    return compute_zoom_factor(spec.z0, spec.z1, spec.mode, spec.z_mid, u)


def apply_privacy_blurs(frame_bgr: np.ndarray, blurs: List[BlurBox], src_t: float) -> np.ndarray:
    if not blurs:
        return frame_bgr
    out = frame_bgr.copy()
    H, W = out.shape[:2]
    for b in blurs:
        if b.start_src_t is not None and src_t < b.start_src_t:
            continue
        if b.end_src_t is not None and src_t > b.end_src_t:
            continue
        x0, y0 = max(0, b.x), max(0, b.y)
        x1, y1 = min(W, b.x + b.w), min(H, b.y + b.h)
        if x1 <= x0 + 2 or y1 <= y0 + 2:
            continue
        pad = min(24, int(b.sigma))
        px0, py0 = max(0, x0 - pad), max(0, y0 - pad)
        px1, py1 = min(W, x1 + pad), min(H, y1 + pad)
        roi = out[py0:py1, px0:px1].copy()
        rh, rw = roi.shape[:2]
        if b.sigma >= 12.0 and rh >= 36 and rw >= 36:
            scale_d = 4 if (b.sigma >= 20.0 and rh >= 64 and rw >= 64) else 2
            small = cv2.resize(roi, (max(4, rw // scale_d), max(4, rh // scale_d)), interpolation=cv2.INTER_AREA)
            s_sig = b.sigma / scale_d
            for _ in range(b.passes):
                small = cv2.GaussianBlur(small, (0, 0), sigmaX=s_sig, sigmaY=s_sig, borderType=cv2.BORDER_REPLICATE)
            roi = cv2.resize(small, (rw, rh), interpolation=cv2.INTER_CUBIC)
        else:
            for _ in range(b.passes):
                roi = cv2.GaussianBlur(roi, (0, 0), sigmaX=b.sigma, sigmaY=b.sigma, borderType=cv2.BORDER_REPLICATE)
        blurred_crop = roi[y0 - py0 : y1 - py0, x0 - px0 : x1 - px0]
        if b.tint_alpha > 0.0:
            tint = np.array(b.tint_bgr, dtype=np.float32)
            blurred_crop = np.clip(
                blurred_crop.astype(np.float32) * (1.0 - b.tint_alpha) + tint * b.tint_alpha, 0, 255,
            ).astype(np.uint8)

        bh, bw = y1 - y0, x1 - x0
        feath = min(1 if (bh < 30 or bw < 160) else 3, bh // 4, bw // 4)
        if feath >= 2:
            mx, my = np.ones(bw, dtype=np.float32), np.ones(bh, dtype=np.float32)
            ramp = np.linspace(0.0, 1.0, feath, dtype=np.float32)
            if x0 > 0:
                mx[:feath] = ramp
            if x1 < W:
                mx[-feath:] = ramp[::-1]
            if y0 > 0:
                my[:feath] = ramp
            if y1 < H:
                my[-feath:] = ramp[::-1]
            m = (my[:, None] * mx[None, :])[:, :, None]
            out[y0:y1, x0:x1] = np.clip(
                out[y0:y1, x0:x1].astype(np.float32) * (1.0 - m) + blurred_crop.astype(np.float32) * m, 0, 255,
            ).astype(np.uint8)
        else:
            out[y0:y1, x0:x1] = blurred_crop
    return out


def subpixel_zoom_crop(cropped_bgr: np.ndarray, dst_w: int, dst_h: int, zoom: float, fx: float, fy: float) -> np.ndarray:
    sh, sw = cropped_bgr.shape[:2]
    zoom = max(1.0, zoom)
    view_w, view_h = sw / zoom, sh / zoom
    vx0 = max(0.0, min(sw - view_w, fx * sw - view_w * 0.5))
    vy0 = max(0.0, min(sh - view_h, fy * sh - view_h * 0.5))
    sx, sy = dst_w / view_w, dst_h / view_h
    M = np.array([[sx, 0.0, -vx0 * sx], [0.0, sy, -vy0 * sy]], dtype=np.float64)
    return cv2.warpAffine(cropped_bgr, M, (dst_w, dst_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def alpha_blit(dst_bgr: np.ndarray, src_bgr_f: np.ndarray, src_a: np.ndarray, x: int, y: int, opacity: float = 1.0) -> None:
    if opacity <= 0.001:
        return
    H, W = dst_bgr.shape[:2]
    sh, sw = src_bgr_f.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + sw), min(H, y + sh)
    if x1 <= x0 or y1 <= y0:
        return
    sx0, sy0 = x0 - x, y0 - y
    a = src_a[sy0 : sy0 + (y1 - y0), sx0 : sx0 + (x1 - x0)] * opacity
    roi = dst_bgr[y0:y1, x0:x1].astype(np.float32)
    dst_bgr[y0:y1, x0:x1] = np.clip(roi * (1.0 - a) + src_bgr_f[sy0 : sy0 + (y1 - y0), sx0 : sx0 + (x1 - x0)] * a, 0, 255).astype(np.uint8)


def build_callout_label_asset(text: str, accent_rgb: Tuple[int, int, int] = CYAN) -> Tuple[np.ndarray, np.ndarray, int]:
    """Builds a crisp dark-glass callout tag pill with glowing accent dot (cached)."""
    f = load_font("bold", 18)
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bb = dummy.textbbox((0, 0), text, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pill_w, pill_h, pad = tw + 44, 36, 10
    fw, fh = pill_w + pad * 2, pill_h + pad * 2

    canvas = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    sh = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 3, pad + pill_w, pad + pill_h + 3], radius=10, fill=(0, 0, 0, 185))
    canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(6)))

    pill = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    dr = ImageDraw.Draw(pill)
    dr.rounded_rectangle([pad, pad, pad + pill_w, pad + pill_h], radius=10, fill=(*SLATE_GLASS, 242), outline=(*accent_rgb, 225), width=2)
    dot_cx, dot_cy = pad + 16, pad + pill_h // 2
    dr.ellipse([dot_cx - 4, dot_cy - 4, dot_cx + 4, dot_cy + 4], fill=(*accent_rgb, 255))
    dr.text((pad + 28, pad + (pill_h - th) // 2 - 2), text, font=f, fill=(*WHITE, 255))
    bgr, a = _rgba_to_bgr_alpha(Image.alpha_composite(canvas, pill))
    return bgr, a, pad


def _draw_corner_brackets(
    frame_bgr: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color_bgr: Tuple[int, int, int],
    thickness: int = 3,
    arm: int = 18,
) -> None:
    a = max(8, min(arm, (x1 - x0) // 3, (y1 - y0) // 3))
    pts = [
        ((x0, y0 + a), (x0, y0), (x0 + a, y0)),
        ((x1 - a, y0), (x1, y0), (x1, y0 + a)),
        ((x0, y1 - a), (x0, y1), (x0 + a, y1)),
        ((x1 - a, y1), (x1, y1), (x1, y1 - a)),
    ]
    for p1, p2, p3 in pts:
        cv2.line(frame_bgr, p1, p2, color_bgr, thickness, cv2.LINE_AA)
        cv2.line(frame_bgr, p2, p3, color_bgr, thickness, cv2.LINE_AA)


class CalloutScrollTracker:
    """Zero-API-key, <300KB RAM inset-interior dual-strip frame-to-frame scroll tracker (v2).

    Why v2 eliminates modal scroll offset completely:
    1. Horizontal & vertical edge insets strip out static bright white vertical scrollbars
       and outer modal borders that previously fooled full-box template matching.
    2. Dual interior strips (upper + lower halves) track frame-to-frame (prev -> curr) so
       even partially clipped or newly revealed scrolling modal tables stay pixel-locked.
    3. Parabolic subpixel peak refinement + 1.0x immediate delta via resolve_frame_scroll_delta
       eliminates exponential lag/undershoot while keeping zero micro-jitter on static frames.
    4. Tracks from anchor_u (clip start when start_u <= 0.25, or explicit anchor_src_t) so
       early scrolls before fade-in are captured accurately, and fades out cleanly off-screen.
    """

    def __init__(self, scale: float = 0.5):
        self.scale = float(scale)
        self._states: Dict[Tuple[str, int], Dict] = {}
        self._clip_frames: Dict[str, Dict] = {}

    def clear_clip(self, clip_id: str) -> None:
        self._clip_frames.pop(clip_id, None)
        for k in [k for k in self._states if k[0] == clip_id]:
            del self._states[k]

    def clear(self) -> None:
        self._clip_frames.clear()
        self._states.clear()

    @staticmethod
    def _compute_anchor_u(clip: MicroClip, co: CalloutSpec) -> float:
        if co.anchor_src_t is not None:
            dur = max(0.01, float(clip.src_end) - float(clip.src_start))
            return max(0.0, min(1.0, (float(co.anchor_src_t) - float(clip.src_start)) / dur))
        # Start tracking from frame 0 when the callout fades in near clip start so early scrolls aren't missed
        return 0.0 if float(co.start_u) <= 0.25 else float(co.start_u)

    def _build_interior_strips(
        self,
        cur_x: float,
        cur_y: float,
        co_w: int,
        co_h: int,
        min_x: int,
        min_y: int,
        max_x: int,
        max_y: int,
    ) -> List[Tuple[int, int, int, int]]:
        """Computes 1-2 inset interior rects (x0, y0, x1, y1) in source pixels, excluding scrollbars/chrome."""
        w = max(12, int(co_w))
        h = max(12, int(co_h))
        if w < 80 or h < 52:
            # Small button/click/arrow target: modestly pad to capture surrounding UI texture
            pad_x = max(0, (84 - w) // 2)
            pad_y = max(0, (56 - h) // 2)
            ix0 = int(round(cur_x)) - pad_x
            ix1 = int(round(cur_x + w)) + pad_x
            iy0 = int(round(cur_y)) - pad_y
            iy1 = int(round(cur_y + h)) + pad_y
        else:
            # Strip right vertical scrollbar & outer modal borders cleanly
            left_in = min(32, max(14, int(round(w * 0.08))))
            right_in = min(44, max(20, int(round(w * 0.14))))
            vert_in = min(14, max(4, int(round(h * 0.06))))
            ix0 = int(round(cur_x)) + left_in
            ix1 = int(round(cur_x + w)) - right_in
            iy0 = int(round(cur_y)) + vert_in
            iy1 = int(round(cur_y + h)) - vert_in

        ix0 = max(min_x, min(max_x - 24, ix0))
        ix1 = max(ix0 + 24, min(max_x, ix1))
        iy0 = max(min_y, min(max_y - 20, iy0))
        iy1 = max(iy0 + 20, min(max_y, iy1))
        iw, ih = ix1 - ix0, iy1 - iy0
        if iw < 24 or ih < 20:
            return []

        if ih >= 88:
            mid_y = iy0 + ih // 2
            gap = 4
            strips: List[Tuple[int, int, int, int]] = []
            if (mid_y - gap) - iy0 >= 28:
                strips.append((ix0, iy0, ix1, mid_y - gap))
            if iy1 - (mid_y + gap) >= 28:
                strips.append((ix0, mid_y + gap, ix1, iy1))
            if strips:
                return strips
        return [(ix0, iy0, ix1, iy1)]

    def step_clip(
        self,
        clip: MicroClip,
        u: float,
        src_bgr: np.ndarray,
        pr: CropPreset,
        src_idx: int = -1,
    ) -> None:
        """Advances frame-to-frame scroll tracking for all track_scroll callouts in this clip."""
        if not clip.callouts:
            return
        trackable = [
            (idx, co)
            for idx, co in enumerate(clip.callouts)
            if co.track_scroll and co.end_x is None and co.end_y is None
        ]
        if not trackable:
            return

        sh, sw = src_bgr.shape[:2]
        scale = self.scale
        ds_w = max(32, int(round(sw * scale)))
        ds_h = max(32, int(round(sh * scale)))

        clip_mem = self._clip_frames.get(clip.clip_id)
        if clip_mem is not None and src_idx >= 0 and clip_mem.get("src_idx") == src_idx:
            # Same source video frame (e.g. slow-mo or 24fps->30fps repeat): skip redundant work
            for co_idx, co in trackable:
                key = (clip.clip_id, co_idx)
                if key not in self._states and u >= self._compute_anchor_u(clip, co):
                    self._states[key] = {
                        "cur_x": float(co.x),
                        "cur_y": float(co.y),
                        "lost": 0,
                        "vis": 1.0,
                    }
            return

        gray = cv2.cvtColor(src_bgr, cv2.COLOR_BGR2GRAY)
        curr_ds = cv2.resize(gray, (ds_w, ds_h), interpolation=cv2.INTER_AREA)

        prev_ds = clip_mem.get("gray_ds") if clip_mem is not None else None
        min_x = max(0, int(pr.src_x))
        min_y = max(0, int(pr.src_y))
        max_x = min(sw, int(pr.src_x + pr.src_w))
        max_y = min(sh, int(pr.src_y + pr.src_h))

        ds_min_x = max(0, int(round(min_x * scale)))
        ds_min_y = max(0, int(round(min_y * scale)))
        ds_max_x = min(ds_w, int(round(max_x * scale)))
        ds_max_y = min(ds_h, int(round(max_y * scale)))

        search_dx = max(2, int(round(4.0 * scale)))    # ±4 src px horizontal tolerance
        search_dy = max(16, int(round(220.0 * scale))) # ±220 src px vertical wheel-scroll band

        for co_idx, co in trackable:
            anchor_u = self._compute_anchor_u(clip, co)
            if u < anchor_u:
                continue
            key = (clip.clip_id, co_idx)
            st = self._states.get(key)
            if st is None:
                self._states[key] = {
                    "cur_x": float(co.x),
                    "cur_y": float(co.y),
                    "lost": 0,
                    "vis": 1.0,
                }
                continue

            if prev_ds is None:
                continue

            # Fade out gracefully once the tracked element scrolls out of the crop viewport
            if (st["cur_y"] + co.h) < (min_y + 24) or st["cur_y"] > (max_y - 24):
                st["vis"] = round(max(0.0, float(st["vis"]) - 0.25), 4)
                continue

            strips = self._build_interior_strips(
                st["cur_x"], st["cur_y"], co.w, co.h, min_x, min_y, max_x, max_y,
            )
            candidates: List[Tuple[float, float, float, float]] = []

            for sx0_src, sy0_src, sx1_src, sy1_src in strips:
                tx0 = max(ds_min_x, min(ds_max_x - 8, int(round(sx0_src * scale))))
                ty0 = max(ds_min_y, min(ds_max_y - 8, int(round(sy0_src * scale))))
                tx1 = max(tx0 + 8, min(ds_max_x, int(round(sx1_src * scale))))
                ty1 = max(ty0 + 8, min(ds_max_y, int(round(sy1_src * scale))))
                tw_ds, th_ds = tx1 - tx0, ty1 - ty0
                if tw_ds < 10 or th_ds < 10:
                    continue

                tmpl = prev_ds[ty0:ty1, tx0:tx1]
                if float(np.std(tmpl)) < 5.0:
                    continue

                # Fast static bypass: if interior pixels barely changed, this strip did not scroll
                curr_same = curr_ds[ty0:ty1, tx0:tx1]
                if float(np.mean(cv2.absdiff(tmpl, curr_same))) < 1.5:
                    candidates.append((0.0, 0.0, 1.0, 1.0))
                    continue

                rx0 = max(ds_min_x, tx0 - search_dx)
                ry0 = max(ds_min_y, ty0 - search_dy)
                rx1 = min(ds_max_x, tx1 + search_dx)
                ry1 = min(ds_max_y, ty1 + search_dy)
                if (rx1 - rx0) <= tw_ds or (ry1 - ry0) <= th_ds:
                    continue

                roi = curr_ds[ry0:ry1, rx0:rx1]
                res = cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                mx, my = int(max_loc[0]), int(max_loc[1])

                # Parabolic subpixel refinement eliminates 0.5x quantization drift across long scrolls
                sub_x = 0.0
                if 0 < mx < res.shape[1] - 1:
                    vm1, v0, vp1 = float(res[my, mx - 1]), float(res[my, mx]), float(res[my, mx + 1])
                    denom = vm1 - 2.0 * v0 + vp1
                    if abs(denom) > 1e-6:
                        sub_x = max(-0.5, min(0.5, 0.5 * (vm1 - vp1) / denom))
                sub_y = 0.0
                if 0 < my < res.shape[0] - 1:
                    vm1, v0, vp1 = float(res[my - 1, mx]), float(res[my, mx]), float(res[my + 1, mx])
                    denom = vm1 - 2.0 * v0 + vp1
                    if abs(denom) > 1e-6:
                        sub_y = max(-0.5, min(0.5, 0.5 * (vm1 - vp1) / denom))

                dx_src = ((rx0 + mx + sub_x) - tx0) / scale
                dy_src = ((ry0 + my + sub_y) - ty0) / scale

                stay_mx = max(0, min(res.shape[1] - 1, tx0 - rx0))
                stay_my = max(0, min(res.shape[0] - 1, ty0 - ry0))
                score_stay = float(res[stay_my, stay_mx])
                candidates.append((dx_src, dy_src, float(max_val), score_stay))

            if candidates:
                dx, dy, new_lost, new_vis = resolve_frame_scroll_delta(
                    candidates=candidates,
                    lost_frames=st["lost"],
                    vis_mult=st["vis"],
                )
                st["cur_x"] = float(st["cur_x"]) + dx
                st["cur_y"] = float(st["cur_y"]) + dy
                st["lost"] = new_lost
                st["vis"] = new_vis
                if (st["cur_y"] + co.h) < (min_y + 24) or st["cur_y"] > (max_y - 24):
                    st["vis"] = round(max(0.0, float(st["vis"]) - 0.25), 4)

        self._clip_frames[clip.clip_id] = {
            "gray_ds": curr_ds,
            "src_idx": src_idx,
        }

    def get_pos(self, clip_id: str, co_idx: int, co: CalloutSpec) -> Tuple[float, float, float]:
        st = self._states.get((clip_id, co_idx))
        if st is None:
            return (float(co.x), float(co.y), 1.0)
        return (float(st["cur_x"]), float(st["cur_y"]), float(st["vis"]))


def _collect_callout_canvas_rects(
    clips: List[MicroClip],
    chrome_map: Dict[str, Dict],
) -> List[Tuple[float, float, float, float]]:
    """Pre-projects active callout boxes + label pill zones onto canvas coords for collision avoidance."""
    rects: List[Tuple[float, float, float, float]] = []
    for mc in clips:
        if not mc.callouts:
            continue
        chrome = chrome_map.get(mc.window_type, next(iter(chrome_map.values())))
        pr: CropPreset = chrome["preset"]
        bx, by, bw, bh = chrome["box_x"], chrome["box_y"], chrome["box_w"], chrome["box_h"]
        z = compute_zoom(mc.zoom, 0.5)
        for co in mc.callouts:
            cx, cy, cw, ch = project_source_rect_to_canvas(
                co.x, co.y, co.w, co.h,
                pr.src_x, pr.src_y, pr.src_w, pr.src_h,
                bx, by, bw, bh,
                zoom=z, fx=mc.zoom.fx, fy=mc.zoom.fy,
            )
            # Include floating label pill clearance above the callout box
            top_pad = 54.0 if co.label else 12.0
            rects.append((cx - 12.0, cy - top_pad, cx + cw + 12.0, cy + ch + 16.0))
    return rects


def render_clip_callouts(
    frame_bgr: np.ndarray,
    clip: MicroClip,
    u: float,
    chrome: Dict,
    callout_label_cache: Dict,
    src_bgr: Optional[np.ndarray] = None,
    scroll_tracker: Optional[CalloutScrollTracker] = None,
    src_idx: int = -1,
) -> None:
    """Renders animated source-projected UI callouts (spotlight, box, arrow, click) clipped to viewport."""
    if not clip.callouts:
        return
    pr: CropPreset = chrome["preset"]
    bx, by, bw, bh = chrome["box_x"], chrome["box_y"], chrome["box_w"], chrome["box_h"]
    vx_min, vy_min, vx_max, vy_max = bx + 4, by + 4, bx + bw - 4, by + bh - 4
    z = compute_zoom(clip.zoom, u)

    # Advance frame-to-frame scroll tracking BEFORE active filtering so pre-fade-in scrolls are tracked too
    if scroll_tracker is not None and src_bgr is not None:
        scroll_tracker.step_clip(clip, u, src_bgr, pr, src_idx=src_idx)

    for co_idx, co in enumerate(clip.callouts):
        active, local_p, op = compute_callout_envelope(u, co.start_u, co.end_u, fade_u=0.09)
        if not active or op <= 0.01:
            continue

        cur_x, cur_y, vis_mult = float(co.x), float(co.y), 1.0
        if co.end_x is not None or co.end_y is not None:
            e_p = ease_cosine(local_p)
            if co.end_x is not None:
                cur_x = float(co.x) + (float(co.end_x) - float(co.x)) * e_p
            if co.end_y is not None:
                cur_y = float(co.y) + (float(co.end_y) - float(co.y)) * e_p
        elif co.track_scroll and scroll_tracker is not None and src_bgr is not None:
            cur_x, cur_y, vis_mult = scroll_tracker.get_pos(clip.clip_id, co_idx, co)

        op = op * vis_mult
        if op <= 0.02:
            continue

        cx, cy, cw, ch = project_source_rect_to_canvas(
            cur_x, cur_y, co.w, co.h,
            pr.src_x, pr.src_y, pr.src_w, pr.src_h,
            bx, by, bw, bh,
            zoom=z, fx=clip.zoom.fx, fy=clip.zoom.fy,
        )
        # Check visibility inside studio screen viewport
        rx0 = int(round(max(vx_min, min(vx_max - 4, cx))))
        ry0 = int(round(max(vy_min, min(vy_max - 4, cy))))
        rx1 = int(round(max(rx0 + 4, min(vx_max, cx + cw))))
        ry1 = int(round(max(ry0 + 4, min(vy_max, cy + ch))))
        if rx1 <= rx0 + 4 or ry1 <= ry0 + 4:
            continue

        accent_rgb = tuple(co.color) if isinstance(co.color, (list, tuple)) and len(co.color) == 3 else CYAN
        accent_bgr = (int(accent_rgb[2]), int(accent_rgb[1]), int(accent_rgb[0]))
        kind = str(co.kind or "box").strip().lower()
        pulse = 0.5 + 0.5 * math.sin(local_p * math.pi * 4.0)
        enter_s = ease_out_back(min(1.0, local_p / 0.18), overshoot=1.25)

        if kind == "spotlight":
            # Fast zero-mask ROI dimming of the 4 bands surrounding the bright target cutout
            dim_gain = 1.0 - 0.56 * op
            if ry0 > by:
                frame_bgr[by:ry0, bx : bx + bw] = cv2.convertScaleAbs(frame_bgr[by:ry0, bx : bx + bw], alpha=dim_gain, beta=0)
            if ry1 < by + bh:
                frame_bgr[ry1 : by + bh, bx : bx + bw] = cv2.convertScaleAbs(frame_bgr[ry1 : by + bh, bx : bx + bw], alpha=dim_gain, beta=0)
            if rx0 > bx:
                frame_bgr[ry0:ry1, bx:rx0] = cv2.convertScaleAbs(frame_bgr[ry0:ry1, bx:rx0], alpha=dim_gain, beta=0)
            if rx1 < bx + bw:
                frame_bgr[ry0:ry1, rx1 : bx + bw] = cv2.convertScaleAbs(frame_bgr[ry0:ry1, rx1 : bx + bw], alpha=dim_gain, beta=0)

            pad_b = max(0, int(round((1.0 - min(1.15, enter_s)) * 14)))
            ox0, oy0 = max(vx_min, rx0 - pad_b), max(vy_min, ry0 - pad_b)
            ox1, oy1 = min(vx_max, rx1 + pad_b), min(vy_max, ry1 + pad_b)
            # Soft outer glow + crisp rim + corner brackets
            cv2.rectangle(frame_bgr, (max(vx_min, ox0 - 2), max(vy_min, oy0 - 2)), (min(vx_max, ox1 + 2), min(vy_max, oy1 + 2)), accent_bgr, 1, cv2.LINE_AA)
            cv2.rectangle(frame_bgr, (ox0, oy0), (ox1, oy1), accent_bgr, 2, cv2.LINE_AA)
            _draw_corner_brackets(frame_bgr, ox0 - 1, oy0 - 1, ox1 + 1, oy1 + 1, (255, 255, 255), thickness=2, arm=16)

        elif kind == "box":
            # Subtle glowing highlight fill inside target box
            roi = frame_bgr[ry0:ry1, rx0:rx1]
            tint = np.empty_like(roi)
            tint[:] = accent_bgr
            fill_a = (0.09 + 0.05 * pulse) * op
            cv2.addWeighted(roi, 1.0 - fill_a, tint, fill_a, 0.0, dst=roi)
            expand = int(round((1.0 - min(1.08, enter_s)) * 12))
            ox0, oy0 = max(vx_min, rx0 - expand), max(vy_min, ry0 - expand)
            ox1, oy1 = min(vx_max, rx1 + expand), min(vy_max, ry1 + expand)
            cv2.rectangle(frame_bgr, (ox0, oy0), (ox1, oy1), accent_bgr, 2, cv2.LINE_AA)
            _draw_corner_brackets(frame_bgr, ox0, oy0, ox1, oy1, accent_bgr, thickness=4, arm=20)

        elif kind == "click":
            tcx = int(round(max(vx_min + 12, min(vx_max - 12, cx + cw * 0.5))))
            tcy = int(round(max(vy_min + 12, min(vy_max - 12, cy + ch * 0.5))))
            # Dual staggered expanding concentric ripples (2 full waves per callout)
            for phase_off in (0.0, 0.5):
                rp = (local_p * 2.2 + phase_off) % 1.0
                rad = int(round(10 + rp * 48))
                r_op = (1.0 - rp) * op
                if r_op > 0.05:
                    # Blend ring onto small local ROI for crisp translucent glow
                    r_pad = rad + 6
                    x0_r, y0_r = max(vx_min, tcx - r_pad), max(vy_min, tcy - r_pad)
                    x1_r, y1_r = min(vx_max, tcx + r_pad), min(vy_max, tcy + r_pad)
                    if x1_r > x0_r + 4 and y1_r > y0_r + 4:
                        sub = frame_bgr[y0_r:y1_r, x0_r:x1_r]
                        ring_ov = sub.copy()
                        cv2.circle(ring_ov, (tcx - x0_r, tcy - y0_r), rad, accent_bgr, 3 if rp < 0.45 else 2, cv2.LINE_AA)
                        cv2.addWeighted(sub, 1.0 - r_op * 0.85, ring_ov, r_op * 0.85, 0.0, dst=sub)
            # Crisp center pointer dot
            cv2.circle(frame_bgr, (tcx, tcy), 8, (255, 255, 255), -1, cv2.LINE_AA)
            cv2.circle(frame_bgr, (tcx, tcy), 5, accent_bgr, -1, cv2.LINE_AA)

        elif kind == "arrow":
            tcx = int(round(max(vx_min + 16, min(vx_max - 16, cx + cw * 0.5))))
            tcy = int(round(max(vy_min + 16, min(vy_max - 16, cy + ch * 0.5))))
            # Choose clean approach vector away from viewport borders
            dx_dir = -1 if tcx > bx + bw * 0.55 else 1
            dy_dir = -1 if tcy > by + bh * 0.45 else 1
            bob = math.sin(local_p * math.pi * 6.0) * 7.0
            slide_in = (1.0 - min(1.12, enter_s)) * 42.0
            tip_x = int(round(max(vx_min + 8, min(vx_max - 8, tcx + dx_dir * (10 + bob + slide_in)))))
            tip_y = int(round(max(vy_min + 8, min(vy_max - 8, tcy + dy_dir * (10 + bob + slide_in)))))
            tail_x = int(round(max(vx_min + 12, min(vx_max - 12, tip_x + dx_dir * 78))))
            tail_y = int(round(max(vy_min + 12, min(vy_max - 12, tip_y + dy_dir * 54))))
            # Dark shadow stroke + bright neon arrow shaft & head
            cv2.arrowedLine(frame_bgr, (tail_x, tail_y + 2), (tip_x, tip_y + 2), (10, 14, 22), 7, cv2.LINE_AA, tipLength=0.34)
            cv2.arrowedLine(frame_bgr, (tail_x, tail_y), (tip_x, tip_y), accent_bgr, 4, cv2.LINE_AA, tipLength=0.34)
            cv2.circle(frame_bgr, (tcx, tcy), 5, accent_bgr, -1, cv2.LINE_AA)

            # Attach label neatly at arrow tail if provided
            if co.label:
                lkey = (co.label, accent_rgb)
                if lkey not in callout_label_cache:
                    if len(callout_label_cache) >= 32:
                        callout_label_cache.clear()
                    callout_label_cache[lkey] = build_callout_label_asset(co.label, accent_rgb)
                lbgr, la, lpad = callout_label_cache[lkey]
                lh, lw = lbgr.shape[:2]
                lx = tail_x - (lw - lpad) if dx_dir < 0 else tail_x - lpad
                ly = tail_y - (lh // 2)
                lx = max(vx_min, min(vx_max - lw, lx))
                ly = max(vy_min, min(vy_max - lh, ly))
                alpha_blit(frame_bgr, lbgr, la, lx, ly, op)
            continue

        # Floating glass label pill for spotlight / box / click
        if co.label:
            lkey = (co.label, accent_rgb)
            if lkey not in callout_label_cache:
                if len(callout_label_cache) >= 32:
                    callout_label_cache.clear()
                callout_label_cache[lkey] = build_callout_label_asset(co.label, accent_rgb)
            lbgr, la, lpad = callout_label_cache[lkey]
            lh, lw = lbgr.shape[:2]
            lx = int(round(rx0 + (rx1 - rx0 - lw) * 0.5))
            # Prefer above target box; flip below if near top edge
            ly = ry0 - lh + lpad - 6
            if ly < vy_min:
                ly = ry1 - lpad + 6
            lx = max(vx_min, min(vx_max - lw, lx))
            ly = max(vy_min, min(vy_max - lh, ly))
            alpha_blit(frame_bgr, lbgr, la, lx, ly, op)


class StatCardOverlay:
    """Animated glassmorphic metric card overlay with spring slide-in & numeric count-up (~0.6MB cache)."""

    def __init__(self):
        self._cache: Dict[Tuple, Tuple[np.ndarray, np.ndarray, int]] = {}
        self._f_val = load_font("black", 32)
        self._f_lbl = load_font("semibold", 15)
        self._dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    def _build_card(self, val_str: str, label_str: str, accent_rgb: Tuple[int, int, int]) -> Tuple[np.ndarray, np.ndarray, int]:
        key = (val_str, label_str, accent_rgb)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if len(self._cache) >= 24:
            self._cache.clear()

        v_bb = self._dummy.textbbox((0, 0), val_str, font=self._f_val)
        l_bb = self._dummy.textbbox((0, 0), label_str, font=self._f_lbl)
        vw, lw = v_bb[2] - v_bb[0], l_bb[2] - l_bb[0]
        card_w = max(210, min(400, max(vw, lw) + 58))
        card_h, pad = 86, 14
        fw, fh = card_w + pad * 2, card_h + pad * 2

        canvas = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        sh = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 5, pad + card_w, pad + card_h + 5], radius=14, fill=(0, 0, 0, 175))
        canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(8)))

        card = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        dr = ImageDraw.Draw(card)
        dr.rounded_rectangle([pad, pad, pad + card_w, pad + card_h], radius=14, fill=(*SLATE_GLASS, 238), outline=(*accent_rgb, 155), width=2)
        dr.rounded_rectangle([pad + 4, pad + 12, pad + 10, pad + card_h - 12], radius=3, fill=(*accent_rgb, 255))
        dr.text((pad + 24, pad + 10), val_str, font=self._f_val, fill=(*accent_rgb, 255))
        dr.text((pad + 24, pad + 52), label_str, font=self._f_lbl, fill=(*SUB_LIGHT, 242))
        bgr, a = _rgba_to_bgr_alpha(Image.alpha_composite(canvas, card))
        res = (bgr, a, pad)
        self._cache[key] = res
        return res

    def blit_cards(
        self,
        frame_bgr: np.ndarray,
        cards: List[StatCardSpec],
        u: float,
        chrome: Dict,
        occupied_rects: Optional[List[Tuple[float, float, float, float]]] = None,
    ) -> None:
        if not cards:
            return
        bx, by, bw, bh = chrome["box_x"], chrome["box_y"], chrome["box_w"], chrome["box_h"]
        pos_offsets: Dict[str, int] = {}
        for card in cards:
            active, local_p, op = compute_callout_envelope(u, card.start_u, card.end_u, fade_u=0.09)
            if not active or op <= 0.01:
                continue
            accent_rgb = tuple(card.accent) if isinstance(card.accent, (list, tuple)) and len(card.accent) == 3 else CYAN
            count_p = min(1.0, local_p / 0.34)
            disp_val = interpolate_stat_value(card.value, count_p)
            cbgr, ca, cpad = self._build_card(disp_val, card.label, accent_rgb)
            ch_h, cw_w = cbgr.shape[:2]

            pos = pick_non_overlapping_corner(
                card.position or "top_right",
                bx, by, bw, bh,
                cw_w - cpad * 2, ch_h - cpad * 2,
                occupied_rects or [],
            )
            stack_y = pos_offsets.get(pos, 0)
            pos_offsets[pos] = stack_y + (ch_h - cpad * 2 + 12)

            spring = ease_out_back(min(1.0, local_p / 0.16), overshoot=1.35)
            slide_dx = int(round((1.0 - spring) * 44))

            if pos == "top_left":
                x = bx + 22 - cpad - slide_dx
                y = by + 22 - cpad + stack_y
            elif pos == "bottom_left":
                x = bx + 22 - cpad - slide_dx
                y = by + bh - ch_h - 14 - stack_y
            elif pos == "bottom_right":
                x = bx + bw - cw_w - 14 + slide_dx
                y = by + bh - ch_h - 14 - stack_y
            else:  # top_right (tucked cleanly beneath the top-right profile watermark)
                x = bx + bw - cw_w - 14 + slide_dx
                y = by + 76 - cpad + stack_y
            alpha_blit(frame_bgr, cbgr, ca, x, y, op)

    def clear(self) -> None:
        self._cache.clear()


class StepProgressBarOverlay:
    """Sleek top studio chapter step progress strip (y=4..36) across all demo chapters (~0.25MB cache)."""

    def __init__(self, chapters: List[ChapterSpec], timeline: Dict):
        self.steps: List[Dict] = []
        self.total_dur = max(0.1, float(timeline.get("total_dur", 1.0)))
        tl_chapters = timeline.get("chapters") or []
        demo_idx = 0
        for ch, ch_tl in zip(chapters, tl_chapters):
            if ch.kind != "demo":
                continue
            demo_idx += 1
            raw_lbl = (ch.lower_third_title or ch.ch_id).strip()
            # Shorten long step titles cleanly for the compact header strip
            clean_lbl = re.sub(r"^(?:step\s*\d+\s*[\-—:]\s*)", "", raw_lbl, flags=re.IGNORECASE).strip() or raw_lbl
            if len(clean_lbl) > 22:
                clean_lbl = clean_lbl[:20].rstrip() + "…"
            g_start = float(ch_tl.get("global_start", 0.0))
            g_end = g_start + float(ch_tl.get("dur", 0.0))
            self.steps.append({
                "num": f"{demo_idx:02d}",
                "label": clean_lbl,
                "start": g_start,
                "end": g_end,
            })
        self.enabled = len(self.steps) >= 1
        self._font = load_font("bold", 13)
        self._font_num = load_font("black", 12)
        self._cached_key: Optional[Tuple[int, int]] = None
        self._cached_layer: Optional[Tuple[np.ndarray, np.ndarray]] = None

    def _render_bar(self, active_idx: int, prog_px: int) -> Tuple[np.ndarray, np.ndarray]:
        bar_w, bar_h = 1792, 30
        img = Image.new("RGBA", (bar_w, bar_h), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        dr.rounded_rectangle([0, 0, bar_w - 1, bar_h - 1], radius=9, fill=(*SLATE_GLASS, 218), outline=(*CYAN, 58), width=1)

        # Continuous bottom progress rail
        rail_y0, rail_y1 = bar_h - 4, bar_h - 2
        dr.rounded_rectangle([8, rail_y0, bar_w - 9, rail_y1], radius=1, fill=(30, 41, 59, 210))
        fill_x1 = max(10, min(bar_w - 9, 8 + prog_px))
        dr.rounded_rectangle([8, rail_y0, fill_x1, rail_y1], radius=1, fill=(*CYAN, 240))

        # Distribute step pills evenly along header
        n = len(self.steps)
        slot_w = (bar_w - 32) / max(1, n)
        for idx, st in enumerate(self.steps):
            sx = int(16 + idx * slot_w)
            is_done = idx < active_idx
            is_active = idx == active_idx
            dot_col = EMERALD if is_done else (CYAN if is_active else (71, 85, 105))
            txt_col = WHITE if is_active else (SUB_LIGHT if is_done else MUTED)
            # Step badge dot + number + label
            cy = 13
            dr.ellipse([sx + 4, cy - 4, sx + 12, cy + 4], fill=(*dot_col, 255))
            dr.text((sx + 18, 5), f"{st['num']}  {st['label']}", font=self._font, fill=(*txt_col, 255))
        return _rgba_to_bgr_alpha(img)

    def blit(self, frame_bgr: np.ndarray, global_t: float) -> None:
        if not self.enabled:
            return
        active_idx = 0
        for idx, st in enumerate(self.steps):
            if global_t >= st["start"] - 0.05:
                active_idx = idx
        demo_start = self.steps[0]["start"]
        demo_end = max(demo_start + 0.5, self.steps[-1]["end"])
        pct = max(0.0, min(1.0, (global_t - demo_start) / (demo_end - demo_start)))
        # Quantize to 6px buckets so cache hits >97% of frames
        prog_px = int(round((pct * (1792 - 18)) / 6.0)) * 6
        key = (active_idx, prog_px)
        if self._cached_key != key:
            self._cached_key = key
            self._cached_layer = self._render_bar(active_idx, prog_px)
        if self._cached_layer is not None:
            bgr, a = self._cached_layer
            alpha_blit(frame_bgr, bgr, a, 64, 5, 1.0)

    def clear(self) -> None:
        self._cached_layer = None
        self._cached_key = None


def compute_vo_rms_envelope(vo_wav_path: Path, total_frames: int) -> np.ndarray:
    """Streams vo_master.wav into a tiny 1D float32 RMS array (~12KB RAM) for live equalizer bars."""
    n = max(1, int(total_frames))
    env = np.zeros(n, dtype=np.float32)
    if not vo_wav_path.is_file():
        return env
    try:
        with wave.open(str(vo_wav_path), "rb") as wf:
            sr = max(1, wf.getframerate())
            ch = max(1, wf.getnchannels())
            samp_w = wf.getsampwidth()
            if samp_w != 2:
                return env
            spf = max(1, int(round(sr / FPS)))
            for fi in range(n):
                raw = wf.readframes(spf)
                if not raw:
                    break
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                if ch > 1 and arr.size >= ch:
                    arr = arr[::ch]
                if arr.size > 0:
                    rms = float(np.sqrt(np.mean((arr / 32768.0) ** 2)))
                    env[fi] = min(1.0, rms * 4.2)
    except Exception:
        return env
    # Smooth envelope with tiny 3-frame EMA so bar motion feels buttery
    for fi in range(1, n):
        env[fi] = 0.58 * env[fi] + 0.42 * env[fi - 1]
    return env


def build_waveform_pill_base() -> Tuple[np.ndarray, np.ndarray]:
    """Static dark-glass pill base (152x44) for the bottom-right live audio waveform equalizer."""
    pw, ph = 152, 44
    img = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    dr.rounded_rectangle([0, 0, pw - 1, ph - 1], radius=12, fill=(*SLATE_GLASS, 224), outline=(*CYAN, 95), width=1)
    # Tiny glowing live-audio status dot on the left
    dr.ellipse([12, ph // 2 - 4, 20, ph // 2 + 4], fill=(*EMERALD, 255))
    return _rgba_to_bgr_alpha(img)


def render_audio_waveform_pill(
    frame_bgr: np.ndarray,
    pill_base: Tuple[np.ndarray, np.ndarray],
    rms_val: float,
    global_fi: int,
) -> None:
    """Blits a compact live 16-bar voiceover equalizer pill into the bottom-right studio margin."""
    px, py = OUT_W - 196, OUT_H - 86
    alpha_blit(frame_bgr, pill_base[0], pill_base[1], px, py, 1.0)
    bars = compute_waveform_bars(rms_val, global_fi, num_bars=16)
    max_half_h = 14
    mid_y = py + 22
    start_x = px + 30
    cyan_bgr = (CYAN[2], CYAN[1], CYAN[0])
    em_bgr = (EMERALD[2], EMERALD[1], EMERALD[0])
    for i, h_norm in enumerate(bars):
        bx = start_x + i * 7
        hh = max(2, int(round(h_norm * max_half_h)))
        # Subtle cyan-to-emerald gradient across the 16 bars
        t_col = i / 15.0
        col = (
            int(cyan_bgr[0] * (1.0 - t_col) + em_bgr[0] * t_col),
            int(cyan_bgr[1] * (1.0 - t_col) + em_bgr[1] * t_col),
            int(cyan_bgr[2] * (1.0 - t_col) + em_bgr[2] * t_col),
        )
        cv2.line(frame_bgr, (bx, mid_y - hh), (bx, mid_y + hh), col, 3, cv2.LINE_AA)


def apply_living_backdrop_sheen(frame_bgr: np.ndarray, chrome: Dict, global_t: float) -> None:
    """Lightweight living studio motion: animated cyan/emerald edge shimmer along the rounded frame border."""
    bx, by, bw, bh = chrome["box_x"], chrome["box_y"], chrome["box_w"], chrome["box_h"]
    # Traveling specular sweep along top and bottom borders (zero full-frame allocation)
    sweep_u = (global_t * 0.22) % 1.0
    sweep_x = int(bx + 40 + sweep_u * max(1, bw - 80))
    span = 110
    sx0, sx1 = max(bx + 20, sweep_x - span), min(bx + bw - 20, sweep_x + span)
    if sx1 > sx0 + 4:
        t_arr = np.linspace(-1.0, 1.0, sx1 - sx0, dtype=np.float32)
        glow = (np.maximum(0.0, 1.0 - t_arr * t_arr) ** 2)[:, None] * 0.55
        cyan_vec = np.array([CYAN[2], CYAN[1], CYAN[0]], dtype=np.float32)[None, :]
        for edge_y in (max(0, by - 1), min(OUT_H - 2, by + bh)):
            row = frame_bgr[edge_y : edge_y + 2, sx0:sx1].astype(np.float32)
            frame_bgr[edge_y : edge_y + 2, sx0:sx1] = np.clip(row * (1.0 - glow[None, :, :]) + cyan_vec[None, :, :] * glow[None, :, :], 0, 255).astype(np.uint8)
    # Softly breathing subtle cyber-grid accent dots in left & right #050B14 margins
    pulse = 0.35 + 0.35 * math.sin(global_t * 2.1)
    dot_col = (int(55 * pulse), int(125 * pulse), int(140 * pulse))  # muted cyan-teal BGR
    for mx in (22, 42, OUT_W - 42, OUT_W - 22):
        for my in range(by + 60, by + bh - 40, 110):
            cv2.circle(frame_bgr, (mx, my), 1, dot_col, -1)


def compose_studio_frame(
    blurred_bgr: np.ndarray,
    clip: MicroClip,
    u: float,
    chrome_map: Dict[str, Dict],
    wm_bgr: np.ndarray,
    wm_a: np.ndarray,
    pill_cache: Dict,
    callout_label_cache: Optional[Dict] = None,
    stat_overlay: Optional[StatCardOverlay] = None,
    global_t: float = 0.0,
    living_backdrop: bool = True,
    scroll_tracker: Optional[CalloutScrollTracker] = None,
    src_idx: int = -1,
) -> np.ndarray:
    chrome = chrome_map.get(clip.window_type, next(iter(chrome_map.values())))
    pr: CropPreset = chrome["preset"]
    cropped = blurred_bgr[pr.src_y : pr.src_y + pr.src_h, pr.src_x : pr.src_x + pr.src_w]
    z = compute_zoom(clip.zoom, u)
    zoomed = subpixel_zoom_crop(cropped, chrome["box_w"], chrome["box_h"], z, clip.zoom.fx, clip.zoom.fy)

    frame = chrome["bg_bgr"].copy()
    bx, by, bw, bh = chrome["box_x"], chrome["box_y"], chrome["box_w"], chrome["box_h"]
    frame[by : by + bh, bx : bx + bw] = zoomed
    cs = chrome["cs"]
    for cx_off, cy_off, c_bg, c_m in chrome["corner_bg"]:
        z_c = zoomed[cy_off : cy_off + cs, cx_off : cx_off + cs].astype(np.float32)
        frame[by + cy_off : by + cy_off + cs, bx + cx_off : bx + cx_off + cs] = np.clip(
            c_bg * (1.0 - c_m) + z_c * c_m, 0, 255,
        ).astype(np.uint8)

    for sx_b, sy_b, sbgr, sa in chrome["border_strips"]:
        alpha_blit(frame, sbgr, sa, sx_b, sy_b, 1.0)

    if living_backdrop:
        apply_living_backdrop_sheen(frame, chrome, global_t)

    if clip.callouts:
        render_clip_callouts(
            frame,
            clip,
            u,
            chrome,
            callout_label_cache if callout_label_cache is not None else pill_cache,
            src_bgr=blurred_bgr,
            scroll_tracker=scroll_tracker,
            src_idx=src_idx,
        )

    wm_h, wm_w = wm_bgr.shape[:2]
    wm_x, wm_y = bx + bw - wm_w - 8, by + 8
    alpha_blit(frame, wm_bgr, wm_a, wm_x, wm_y, 1.0)

    if clip.badge_text:
        pkey = (clip.badge_text, clip.badge_color)
        if pkey not in pill_cache:
            pill_cache[pkey] = build_status_pill_asset(clip.badge_text, clip.badge_color)
        pbgr, pa, ppad = pill_cache[pkey]
        pw = pbgr.shape[1]
        if clip.badge_pos == "top_left":
            alpha_blit(frame, pbgr, pa, bx + 28 - ppad, by + 22 - ppad, 1.0)
        else:
            alpha_blit(frame, pbgr, pa, wm_x - (pw - ppad) - 8, by + 16 - ppad, 1.0)

    if stat_overlay is not None and clip.stat_cards:
        clip_occ = _collect_callout_canvas_rects([clip], chrome_map)
        stat_overlay.blit_cards(frame, clip.stat_cards, u, chrome, occupied_rects=clip_occ)
    return frame


def overlay_lower_third(
    frame_bgr: np.ndarray,
    l3_bgr: np.ndarray,
    l3_a: np.ndarray,
    ch_t: float,
    t0: float = 0.30,
    t_hold: float = 3.50,
    position: str = "bottom_left",
    chrome: Optional[Dict] = None,
) -> None:
    t_in, t_out = 0.42, 0.35
    dt = ch_t - t0
    if dt < 0.0 or dt > (t_in + t_hold + t_out):
        return
    if str(position or "bottom_left").strip().lower() == "top_left":
        base_x = (chrome["box_x"] + 16) if chrome else 80
        base_y = (chrome["box_y"] + 12) if chrome else 64
    else:
        base_x, base_y = 70, 767
    if dt < t_in:
        u_in = dt / t_in
        e_slide = ease_out_back(u_in, overshoot=1.30)
        e_op = ease_out_cubic(min(1.0, u_in * 1.35))
        x, op = int(round(base_x - 56 * (1.0 - e_slide))), e_op
    elif dt < t_in + t_hold:
        x, op = base_x, 1.0
    else:
        e = ease_cosine((dt - t_in - t_hold) / t_out)
        x, op = int(round(base_x - 40 * e)), 1.0 - e
    alpha_blit(frame_bgr, l3_bgr, l3_a, x, base_y, op)


def _open_ffmpeg_writer(out_mp4: Path, crf: int = 16, low_ram: bool = False):
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    err_log = out_mp4.parent / f".{out_mp4.stem}_enc_err.log"
    if low_ram:
        # Ultra-low-RAM single-pass profile (<35MB FFmpeg RAM at 1920x1080) compatible with all FFmpeg 4.x-7.x builds
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}", "-r", str(FPS),
            "-i", "-",
            "-threads", "1",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25", "-pix_fmt", "yuv420p",
            "-x264-params", "rc-lookahead=0:ref=1:bframes=0:sync-lookahead=0",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}", "-r", str(FPS),
            "-i", "-",
            "-threads", "2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-x264-params", "rc-lookahead=10:ref=1:bframes=2:sync-lookahead=0",
            str(out_mp4),
        ]
    err_fp = open(err_log, "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err_fp)
    return proc, err_fp, err_log


def _finish_ffmpeg_writer(proc: subprocess.Popen, err_fp, err_log: Path, out_mp4: Path, label: str) -> None:
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except Exception:
        pass
    rc = proc.wait()
    try:
        err_fp.close()
    except Exception:
        pass
    err_txt = ""
    try:
        err_txt = err_log.read_text(encoding="utf-8", errors="ignore").strip()
        err_log.unlink(missing_ok=True)
    except Exception:
        pass
    if rc != 0:
        out_mp4.unlink(missing_ok=True)
        oom_hint = " (Killed by OOM killer)" if rc in (-9, 137) else ""
        detail = f": {err_txt[-1200:]}" if err_txt else ""
        raise RuntimeError(f"FFmpeg encode failed for {label} (exit code {rc}{oom_hint}){detail}")


class KaraokeCaptionOverlay:
    """Zero-libass Pillow karaoke caption renderer (~0.4MB RAM cache) for 1GB VPS single-pass baking."""

    def __init__(self, events: List[Dict]):
        self.events = events or []
        self.font = load_font("bold", 40)
        self._cursor = 0
        self._cached_idx = -1
        self._cached_item: Optional[Tuple[int, int, np.ndarray, np.ndarray]] = None
        self._dummy_draw = ImageDraw.Draw(Image.new("RGBA", (8, 8)))

    def _render_event(self, ev: Dict) -> Tuple[int, int, np.ndarray, np.ndarray]:
        words = ev.get("words") or []
        active_idx = int(ev.get("active_idx", -1))
        sp_w = int(self._dummy_draw.textlength(" ", font=self.font))
        word_widths = [int(math.ceil(self._dummy_draw.textlength(w, font=self.font))) for w in words]
        total_txt_w = sum(word_widths) + sp_w * max(0, len(words) - 1)
        pad_x, pad_y = 26, 14
        pill_w = min(OUT_W - 120, total_txt_w + pad_x * 2)
        pill_h = 68
        img = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        dr.rounded_rectangle([0, 0, pill_w - 1, pill_h - 1], radius=14, fill=(5, 11, 20, 212), outline=(0, 240, 255, 70), width=1)
        cur_x = max(pad_x, (pill_w - total_txt_w) // 2)
        ty = (pill_h - 42) // 2 - 2
        for idx, (w_txt, ww) in enumerate(zip(words, word_widths)):
            color = (0, 240, 255, 255) if idx == active_idx else (248, 250, 252, 255)
            dr.text((cur_x, ty), w_txt, font=self.font, fill=color)
            cur_x += ww + sp_w
        bgr, alpha = _rgba_to_bgr_alpha(img)
        bx = max(40, (OUT_W - pill_w) // 2)
        by = OUT_H - pill_h - 38
        return (bx, by, bgr, alpha)

    def blit(self, frame_bgr: np.ndarray, global_t: float) -> None:
        evs = self.events
        n = len(evs)
        if n == 0:
            return
        idx = self._cursor
        if idx >= n or evs[idx]["start"] > global_t:
            idx = 0
        while idx < n and evs[idx]["end"] < global_t:
            idx += 1
        self._cursor = idx
        if idx >= n:
            return
        ev = evs[idx]
        if not (ev["start"] <= global_t <= ev["end"]):
            return
        if self._cached_idx != idx:
            self._cached_idx = idx
            self._cached_item = self._render_event(ev)
        if self._cached_item is not None:
            bx, by, bgr, alpha = self._cached_item
            alpha_blit(frame_bgr, bgr, alpha, bx, by, 1.0)


def _apply_chapter_motion_transition(
    frame_bgr: np.ndarray,
    fi: int,
    total_frames: int,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
    transition_style: str = "zoom_fade",
) -> np.ndarray:
    """Zero-reencode chapter boundary motion transition (zoom_fade, slide_left, slide_up, fade)."""
    style = str(transition_style or "zoom_fade").strip().lower()
    is_in = fade_in_frames > 0 and fi < fade_in_frames
    is_out = fade_out_frames > 0 and fi >= total_frames - fade_out_frames
    if not is_in and not is_out:
        return frame_bgr

    navy_bgr = (NAVY_CANVAS[2], NAVY_CANVAS[1], NAVY_CANVAS[0])
    out = frame_bgr
    gain = 1.0
    if is_in:
        p = ease_out_cubic((fi + 1) / (fade_in_frames + 1))
        gain = min(gain, p)
        if style == "zoom_fade":
            sc = 1.045 - 0.045 * p
            M = np.array([[sc, 0.0, (1.0 - sc) * OUT_W * 0.5], [0.0, sc, (1.0 - sc) * OUT_H * 0.5]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)
        elif style == "slide_left":
            dx = 96.0 * (1.0 - p)
            M = np.array([[1.0, 0.0, dx], [0.0, 1.0, 0.0]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)
        elif style == "slide_up":
            dy = 60.0 * (1.0 - p)
            M = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, dy]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)
    if is_out:
        rem = max(0, total_frames - 1 - fi)
        p = ease_out_cubic((rem + 1) / (fade_out_frames + 1))
        gain = min(gain, p)
        if style == "zoom_fade":
            sc = 1.0 + 0.035 * (1.0 - p)
            M = np.array([[sc, 0.0, (1.0 - sc) * OUT_W * 0.5], [0.0, sc, (1.0 - sc) * OUT_H * 0.5]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)
        elif style == "slide_left":
            dx = -72.0 * (1.0 - p)
            M = np.array([[1.0, 0.0, dx], [0.0, 1.0, 0.0]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)
        elif style == "slide_up":
            dy = -48.0 * (1.0 - p)
            M = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, dy]], dtype=np.float64)
            out = cv2.warpAffine(out, M, (OUT_W, OUT_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=navy_bgr)

    if gain < 0.999:
        return cv2.convertScaleAbs(out, alpha=max(0.08, gain), beta=0)
    return out


def _apply_chapter_edge_fade(
    frame_bgr: np.ndarray,
    fi: int,
    total_frames: int,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
) -> np.ndarray:
    return _apply_chapter_motion_transition(frame_bgr, fi, total_frames, fade_in_frames, fade_out_frames, "fade")


def render_intro_or_outro_frame(
    kind: str,
    t: float,
    dur: float,
    cover_canvas: np.ndarray,
    badge_pil: Image.Image,
    text_layers: Dict[str, Tuple[int, int, np.ndarray, np.ndarray]],
    steady_badge: Optional[Tuple[np.ndarray, np.ndarray]] = None,
) -> np.ndarray:
    u = max(0.0, min(1.0, t / max(0.01, dur)))
    z = (1.00 + 0.05 * u) if kind == "intro" else (1.05 - 0.05 * u)
    frame = subpixel_zoom_crop(cover_canvas, OUT_W, OUT_H, z, 0.5, 0.48)

    b_prog = ease_out_cubic(min(1.0, t / 0.55))
    badge_cy = 266 if kind == "intro" else 276
    if b_prog >= 0.999 and steady_badge is not None:
        b_bgr, b_a = steady_badge
        bh, bw = b_bgr.shape[:2]
        alpha_blit(frame, b_bgr, b_a, (OUT_W - bw) // 2, badge_cy - bh // 2, 1.0)
    else:
        b_scale = 0.86 + 0.14 * b_prog
        bw, bh = max(10, int(round(badge_pil.width * b_scale))), max(10, int(round(badge_pil.height * b_scale)))
        b_bgr, b_a = _rgba_to_bgr_alpha(badge_pil.resize((bw, bh), Image.Resampling.LANCZOS))
        alpha_blit(frame, b_bgr, b_a, (OUT_W - bw) // 2, badge_cy - bh // 2, b_prog)

    staggers = (
        [("eyebrow", 0.18, 0.38), ("title", 0.34, 0.45), ("subtitle", 0.55, 0.48)]
        if kind == "intro"
        else [("headline", 0.18, 0.45), ("subline", 0.40, 0.45), ("cta", 0.62, 0.50)]
    )
    for key, t_start, t_dur in staggers:
        if t < t_start:
            continue
        p = ease_out_cubic(min(1.0, (t - t_start) / t_dur))
        lx, ly, l_bgr, l_a = text_layers[key]
        alpha_blit(frame, l_bgr, l_a, lx, ly + int(round(18 * (1.0 - p))), p)

    if kind == "intro" and t < 0.35:
        a = ease_cosine(t / 0.35)
        navy = np.array(NAVY_CANVAS[::-1], dtype=np.float32)[None, None, :]
        frame = np.clip(navy * (1.0 - a) + frame.astype(np.float32) * a, 0, 255).astype(np.uint8)
    elif kind == "outro" and t > dur - 0.75:
        a = ease_cosine((dur - t) / 0.75)
        navy = np.array(NAVY_CANVAS[::-1], dtype=np.float32)[None, None, :]
        frame = np.clip(navy * (1.0 - a) + frame.astype(np.float32) * a, 0, 255).astype(np.uint8)
    return frame


class VideoSourceCache:
    def __init__(self, video_path: Path):
        self.cap = cv2.VideoCapture(str(video_path))
        if not self.cap.isOpened():
            raise RuntimeError(f"Cannot open source video: {video_path}")
        self.src_fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.last_idx = -999
        self.last_frame: Optional[np.ndarray] = None

    def get_frame_at(self, sec: float) -> np.ndarray:
        idx = max(0, min(self.total_frames - 1, int(round(sec * self.src_fps))))
        if idx == self.last_idx and self.last_frame is not None:
            return self.last_frame
        delta = idx - self.last_idx
        if 1 < delta <= 90:
            for _ in range(delta - 1):
                self.cap.grab()
        elif delta != 1:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = self.cap.read()
        if not ok or frame is None:
            if self.last_frame is not None:
                return self.last_frame
            raise RuntimeError(f"Failed reading source frame {idx} ({sec:.2f}s)")
        self.last_idx, self.last_frame = idx, frame
        return frame

    def close(self) -> None:
        self.cap.release()


def render_intro_outro_chapter(
    ch: ChapterSpec,
    ch_tl: Dict,
    out_mp4: Path,
    cover_canvas: np.ndarray,
    badge_pil: Image.Image,
    layers: Dict,
    caption_overlay: Optional[KaraokeCaptionOverlay] = None,
    low_ram: bool = False,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
) -> None:
    print(f"  Rendering {ch.ch_id} ({ch.kind}, {ch_tl['dur']:.2f}s / {ch_tl['frames']}f)...", flush=True)
    steady_badge = _rgba_to_bgr_alpha(badge_pil)
    proc, err_fp, err_log = _open_ffmpeg_writer(out_mp4, low_ram=low_ram)
    assert proc.stdin is not None
    dur = ch_tl["dur"]
    total_f = ch_tl["frames"]
    g_start = float(ch_tl.get("global_start", 0.0))
    try:
        for fi in range(total_f):
            frame = render_intro_or_outro_frame(ch.kind, fi / FPS, dur, cover_canvas, badge_pil, layers, steady_badge)
            if caption_overlay is not None:
                caption_overlay.blit(frame, g_start + fi / FPS)
            if fade_in_frames > 0 or fade_out_frames > 0:
                frame = _apply_chapter_motion_transition(frame, fi, total_f, fade_in_frames, fade_out_frames, ch.motion_transition)
            proc.stdin.write(frame.tobytes())
    except BrokenPipeError:
        pass
    _finish_ffmpeg_writer(proc, err_fp, err_log, out_mp4, ch.ch_id)


def render_demo_chapter(
    ch: ChapterSpec,
    ch_tl: Dict,
    out_mp4: Path,
    src_cache: VideoSourceCache,
    chrome_map: Dict[str, Dict],
    wm_bgr: np.ndarray,
    wm_a: np.ndarray,
    pill_cache: Dict,
    caption_overlay: Optional[KaraokeCaptionOverlay] = None,
    low_ram: bool = False,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
    callout_label_cache: Optional[Dict] = None,
    stat_overlay: Optional[StatCardOverlay] = None,
    step_bar_overlay: Optional[StepProgressBarOverlay] = None,
    vo_rms: Optional[np.ndarray] = None,
    waveform_pill_base: Optional[Tuple[np.ndarray, np.ndarray]] = None,
    living_backdrop: bool = True,
) -> None:
    print(f"  Rendering {ch.ch_id} ({ch_tl['dur']:.2f}s / {ch_tl['frames']}f)...", flush=True)
    t0 = time.time()
    has_l3 = bool(ch.lower_third_title)
    l3_bgr, l3_a = build_lower_third_asset(ch.lower_third_title or "", ch.lower_third_sub or "") if has_l3 else (None, None)
    dissolve_frames = int(round(ch.micro_dissolve_dur * FPS))
    g_start = float(ch_tl.get("global_start", 0.0))
    first_chrome = chrome_map.get(
        ch.beats[0].clips[0].window_type if (ch.beats and ch.beats[0].clips) else "tab",
        next(iter(chrome_map.values())),
    )

    flat_clips: List[Tuple[MicroClip, float]] = []
    for beat, b_tl in zip(ch.beats, ch_tl["beats"]):
        w_sum = sum(c.weight for c in beat.clips)
        for mc in beat.clips:
            flat_clips.append((mc, b_tl["vis_dur"] * (mc.weight / w_sum)))

    total_frames = ch_tl["frames"]
    seg_frames: List[int] = []
    cum, prev_f = 0.0, 0
    for i, (_, d) in enumerate(flat_clips):
        cum += d
        cur_f = total_frames if i == len(flat_clips) - 1 else int(round(cum * FPS))
        seg_frames.append(max(dissolve_frames + 2, cur_f - prev_f))
        prev_f = cur_f
    seg_frames[-1] += total_frames - sum(seg_frames)

    blur_cache: Dict[Tuple, np.ndarray] = {}
    scroll_tracker = CalloutScrollTracker()
    ch_callout_occ = _collect_callout_canvas_rects([mc for mc, _ in flat_clips], chrome_map)

    def _apply_chapter_overlays(frame_in: np.ndarray, local_gfi: int) -> np.ndarray:
        ch_t = local_gfi / FPS
        global_t = g_start + ch_t
        ch_u = local_gfi / max(1, total_frames - 1)
        if step_bar_overlay is not None:
            step_bar_overlay.blit(frame_in, global_t)
        if stat_overlay is not None and ch.stat_cards:
            stat_overlay.blit_cards(frame_in, ch.stat_cards, ch_u, first_chrome, occupied_rects=ch_callout_occ)
        if has_l3 and l3_bgr is not None and l3_a is not None:
            overlay_lower_third(
                frame_in, l3_bgr, l3_a, ch_t, ch.l3_start, ch.l3_hold,
                position=ch.l3_position, chrome=first_chrome,
            )
        if caption_overlay is not None:
            caption_overlay.blit(frame_in, global_t)
        if vo_rms is not None and waveform_pill_base is not None:
            abs_fi = max(0, min(len(vo_rms) - 1, int(round(global_t * FPS))))
            render_audio_waveform_pill(frame_in, waveform_pill_base, float(vo_rms[abs_fi]), abs_fi)
        if fade_in_frames > 0 or fade_out_frames > 0:
            return _apply_chapter_motion_transition(
                frame_in, local_gfi, total_frames, fade_in_frames, fade_out_frames, ch.motion_transition,
            )
        return frame_in

    def render_clip_frame(mc: MicroClip, local_fi: int, clip_n_frames: int, local_gfi: int) -> np.ndarray:
        u = local_fi / max(1, clip_n_frames - 1)
        src_t = mc.src_start + u * (mc.src_end - mc.src_start)
        src_idx = max(0, min(src_cache.total_frames - 1, int(round(src_t * src_cache.src_fps))))
        gate_key = tuple(
            1 if ((b.start_src_t is None or src_t >= b.start_src_t) and (b.end_src_t is None or src_t <= b.end_src_t)) else 0
            for b in mc.blurs
        )
        ckey = (mc.clip_id, src_idx, gate_key)
        blurred = blur_cache.get(ckey)
        if blurred is None:
            raw = src_cache.get_frame_at(src_t)
            if mc.frame_filter is not None:
                raw = mc.frame_filter(raw, src_t)
            blurred = apply_privacy_blurs(raw, mc.blurs, src_t)
            if len(blur_cache) > (3 if low_ram else 8):
                blur_cache.clear()
            blur_cache[ckey] = blurred
        return compose_studio_frame(
            blurred, mc, u, chrome_map, wm_bgr, wm_a, pill_cache,
            callout_label_cache=callout_label_cache,
            stat_overlay=stat_overlay,
            global_t=g_start + local_gfi / FPS,
            living_backdrop=living_backdrop,
            scroll_tracker=scroll_tracker,
            src_idx=src_idx,
        )

    proc, err_fp, err_log = _open_ffmpeg_writer(out_mp4, low_ram=low_ram)
    assert proc.stdin is not None
    global_fi = 0
    try:
        for si, (mc, _) in enumerate(flat_clips):
            nf = seg_frames[si]
            has_next = si + 1 < len(flat_clips)
            next_mc = flat_clips[si + 1][0] if has_next else None
            next_nf = seg_frames[si + 1] if has_next else 0
            tail_frames: List[Tuple[int, np.ndarray]] = []
            for lf in range(nf):
                frame = render_clip_frame(mc, lf, nf, global_fi)
                if has_next and lf >= nf - dissolve_frames:
                    tail_frames.append((global_fi, frame))
                else:
                    frame = _apply_chapter_overlays(frame, global_fi)
                    proc.stdin.write(frame.tobytes())
                global_fi += 1

            scroll_tracker.clear_clip(mc.clip_id)

            if has_next and tail_frames:
                assert next_mc is not None
                for d_idx, (gfi, cur_frame) in enumerate(tail_frames):
                    next_frame = render_clip_frame(next_mc, d_idx, next_nf, gfi)
                    alpha = (d_idx + 1) / (dissolve_frames + 1)
                    blended = cv2.addWeighted(cur_frame, 1.0 - alpha, next_frame, alpha, 0.0)
                    blended = _apply_chapter_overlays(blended, gfi)
                    proc.stdin.write(blended.tobytes())
                scroll_tracker.clear_clip(next_mc.clip_id)
        scroll_tracker.clear()
    except BrokenPipeError:
        pass

    blur_cache.clear()
    _finish_ffmpeg_writer(proc, err_fp, err_log, out_mp4, ch.ch_id)
    gc.collect()
    print(f"    -> Finished {ch.ch_id} in {time.time() - t0:.1f}s", flush=True)


# ==============================================================================
# 7. ASSEMBLY, PREVIEW QA & POST-RENDER AUDIT
# ==============================================================================

def _detect_total_ram_mb() -> int:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return max(256, int(parts[1]) // 1024)
    except Exception:
        pass
    return 8192


def _blend_transition_frame(a: np.ndarray, b: np.ndarray, alpha: float, transition: str) -> np.ndarray:
    u = max(0.0, min(1.0, float(alpha)))
    # Smooth cubic ease for polished studio transitions
    u_smooth = u * u * (3.0 - 2.0 * u)
    tr = str(transition or "fade").strip().lower()
    if tr == "fadeblack":
        if u_smooth < 0.5:
            return cv2.convertScaleAbs(a, alpha=max(0.0, 1.0 - 2.0 * u_smooth), beta=0)
        return cv2.convertScaleAbs(b, alpha=max(0.0, 2.0 * u_smooth - 1.0), beta=0)
    if tr in ("smoothleft", "slideleft", "wipeleft"):
        shift = int(round(u_smooth * a.shape[1]))
        if shift <= 0:
            return a
        if shift >= a.shape[1]:
            return b
        out = np.empty_like(a)
        w = a.shape[1]
        out[:, : w - shift] = a[:, shift:]
        out[:, w - shift :] = b[:, :shift]
        return out
    if tr in ("smoothright", "slideright", "wiperight"):
        shift = int(round(u_smooth * a.shape[1]))
        if shift <= 0:
            return a
        if shift >= a.shape[1]:
            return b
        out = np.empty_like(a)
        w = a.shape[1]
        out[:, shift:] = a[:, : w - shift]
        out[:, :shift] = b[:, w - shift :]
        return out
    return cv2.addWeighted(a, 1.0 - u_smooth, b, u_smooth, 0.0)


def _stream_assemble_low_ram(
    chapters: List[ChapterSpec],
    ch_mp4s: List[Path],
    audio_wav: Path,
    ass_path: Path,
    out_mp4: Path,
) -> None:
    """Memory-bounded single-pass assembly (<220MB RAM) for 1GB-2GB VPS environments.

    Streams chapters sequentially with at most one active OpenCV decoder + tiny overlap ring buffer
    into a single libx264 FFmpeg encoder with burned-in .ass captions and mastered audio.
    """
    ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    err_log = out_mp4.parent / f".{out_mp4.stem}_ffmpeg_err.log"

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24", "-s", f"{OUT_W}x{OUT_H}", "-r", str(FPS),
        "-i", "-",
        "-i", str(audio_wav),
        "-filter_threads", "1",
        "-vf", f"subtitles='{ass_escaped}',format=yuv420p",
        "-map", "0:v:0", "-map", "1:a:0",
        "-threads", "2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
        "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
        "-x264-params", "rc-lookahead=10:ref=1:bframes=2:sync-lookahead=0",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-movflags", "+faststart", "-shortest",
        str(out_mp4),
    ]

    with open(err_log, "wb") as err_fp:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err_fp)
        assert proc.stdin is not None
        prev_tail: List[Optional[np.ndarray]] = []
        broken_pipe = False
        try:
            total_ch = len(ch_mp4s)
            for ci, ch_path in enumerate(ch_mp4s):
                tr_name = chapters[ci].xfade_transition if ci > 0 else "fade"
                next_ov = (
                    max(0, min(int(round(chapters[ci + 1].xfade_dur * FPS)), 24))
                    if ci < total_ch - 1
                    else 0
                )
                tail_buf: collections.deque = collections.deque()
                cap = cv2.VideoCapture(str(ch_path))
                if not cap.isOpened():
                    raise RuntimeError(f"Could not open rendered chapter video: {ch_path}")
                ov_idx = 0
                n_prev = len(prev_tail)
                try:
                    while True:
                        ok, fr = cap.read()
                        if not ok:
                            break
                        if fr.shape[1] != OUT_W or fr.shape[0] != OUT_H:
                            fr = cv2.resize(fr, (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
                        if ov_idx < n_prev:
                            a_fr = prev_tail[ov_idx]
                            prev_tail[ov_idx] = None
                            if a_fr is not None:
                                blended = _blend_transition_frame(a_fr, fr, (ov_idx + 1) / (n_prev + 1), tr_name)
                                proc.stdin.write(blended.tobytes())
                            else:
                                proc.stdin.write(fr.tobytes())
                            ov_idx += 1
                            continue
                        if next_ov > 0:
                            if len(tail_buf) >= next_ov:
                                oldest = tail_buf.popleft()
                                proc.stdin.write(oldest.tobytes())
                            tail_buf.append(fr)
                        else:
                            proc.stdin.write(fr.tobytes())
                    while ov_idx < n_prev:
                        a_fr = prev_tail[ov_idx]
                        prev_tail[ov_idx] = None
                        if a_fr is not None:
                            proc.stdin.write(a_fr.tobytes())
                        ov_idx += 1
                except BrokenPipeError:
                    broken_pipe = True
                    break
                finally:
                    cap.release()
                prev_tail = list(tail_buf)
                tail_buf.clear()
                gc.collect()

            if not broken_pipe and prev_tail:
                for rem in prev_tail:
                    if rem is not None:
                        try:
                            proc.stdin.write(rem.tobytes())
                        except BrokenPipeError:
                            break
                prev_tail.clear()
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            rc = proc.wait()

    err_text = ""
    try:
        err_text = err_log.read_text(encoding="utf-8", errors="ignore").strip()
        err_log.unlink(missing_ok=True)
    except Exception:
        pass

    if rc != 0:
        oom_hint = " (Killed by Linux OOM killer — add swap or free RAM)" if rc in (-9, 137) else ""
        raise RuntimeError(f"Final FFmpeg assembly failed (exit code {rc}{oom_hint}):\n{err_text[-2500:]}")
    print(f"  Successfully rendered {out_mp4} ({out_mp4.stat().st_size / (1024*1024):.2f} MB) [low-RAM stream]", flush=True)


def _concat_copy_zero_reencode(
    ch_mp4s: List[Path],
    audio_wav: Path,
    out_mp4: Path,
) -> None:
    """Zero-reencode FFmpeg concat (-c:v copy) using ~15MB RAM total and finishing in ~1-2s."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_file = out_mp4.parent / f".{out_mp4.stem}_concat.txt"
    lines = []
    for p in ch_mp4s:
        escaped = str(p.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    try:
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_file),
                "-i", str(audio_wav),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
                "-movflags", "+faststart", "-shortest",
                str(out_mp4),
            ],
            capture_output=True, text=True,
        )
    finally:
        concat_file.unlink(missing_ok=True)

    if res.returncode != 0:
        oom_hint = " (Killed by Linux OOM killer — add swap or free RAM)" if res.returncode in (-9, 137) else ""
        raise RuntimeError(f"Final FFmpeg concat failed (exit code {res.returncode}{oom_hint}):\n{res.stderr[-2500:]}")
    print(f"  Successfully assembled {out_mp4} ({out_mp4.stat().st_size / (1024*1024):.2f} MB) [zero-reencode concat]", flush=True)


def assemble_final_video(
    chapters: List[ChapterSpec],
    timeline: Dict,
    ch_mp4s: List[Path],
    audio_wav: Path,
    ass_path: Path,
    out_mp4: Path,
    concat_copy_only: bool = False,
) -> None:
    if concat_copy_only:
        print(f"\n[6/6] Assembling final video via zero-reencode FFmpeg concat ({len(ch_mp4s)} chapters, ~15MB RAM) -> {out_mp4.name}", flush=True)
        _concat_copy_zero_reencode(ch_mp4s, audio_wav, out_mp4)
        return

    total_ram_mb = _detect_total_ram_mb()
    force_low_ram = os.environ.get("LOOM_STUDIO_LOW_RAM", "").strip().lower() in ("1", "true", "yes")
    if force_low_ram or total_ram_mb <= 3500 or len(ch_mp4s) > 2:
        print(
            f"\n[6/6] Assembling final video in low-RAM streaming mode ({len(ch_mp4s)} chapters, host RAM={total_ram_mb}MB) -> {out_mp4.name}",
            flush=True,
        )
        _stream_assemble_low_ram(chapters, ch_mp4s, audio_wav, ass_path, out_mp4)
        return

    print(f"\n[6/6] Assembling final video with FFmpeg xfade + burned-in .ass captions -> {out_mp4.name}", flush=True)
    inputs: List[str] = []
    for p in ch_mp4s:
        inputs.extend(["-i", str(p)])
    inputs.extend(["-i", str(audio_wav)])
    audio_idx = len(ch_mp4s)

    filters = []
    cur_label = "[0:v]"
    if len(ch_mp4s) > 1:
        offset = timeline["chapters"][0]["dur"] - chapters[1].xfade_dur
        for i in range(1, len(ch_mp4s)):
            out_label = f"[xv{i}]"
            filters.append(f"{cur_label}[{i}:v]xfade=transition={chapters[i].xfade_transition}:duration={chapters[i].xfade_dur:.3f}:offset={offset:.4f}{out_label}")
            cur_label = out_label
            if i < len(ch_mp4s) - 1:
                offset += timeline["chapters"][i]["dur"] - chapters[i + 1].xfade_dur

    ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    filters.append(f"{cur_label}subtitles='{ass_escaped}',format=yuv420p[vout]")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            *inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", f"{audio_idx}:a",
            "-r", str(FPS),
            "-threads", "2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
            "-movflags", "+faststart", "-shortest",
            str(out_mp4),
        ],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        oom_hint = " (Killed by Linux OOM killer — add swap or free RAM)" if res.returncode in (-9, 137) else ""
        raise RuntimeError(f"Final FFmpeg assembly failed (exit code {res.returncode}{oom_hint}):\n{res.stderr[-2500:]}")
    print(f"  Successfully rendered {out_mp4} ({out_mp4.stat().st_size / (1024*1024):.2f} MB)", flush=True)


def run_final_verification(out_mp4: Path, timeline: Dict, qa_final_dir: Path) -> Dict[str, str]:
    print("\n================ AUTOMATED QA VERIFICATION ================", flush=True)
    pr = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(out_mp4)],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(pr.stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    dur = float(info["format"]["duration"])
    dur_str = f"{int(dur//60):02d}:{dur%60:05.2f}"
    res_str = f"{v['width']}x{v['height']} @ {v['r_frame_rate'].split('/')[0]}fps"
    print(f"  Video: {v['width']}x{v['height']} @ {v['r_frame_rate']} fps, codec={v['codec_name']}, pix_fmt={v['pix_fmt']}")
    print(f"  Audio: {a['codec_name']}, {a['sample_rate']} Hz, {a['channels']}ch, {int(a.get('bit_rate', 0))//1000} kbps")
    print(f"  Duration: {dur:.2f}s ({dur_str}) | AV Delta: {abs(float(v['duration']) - float(a['duration'])):.3f}s")

    eb = subprocess.run(
        ["ffmpeg", "-i", str(out_mp4), "-vn", "-af", "ebur128=peak=true,silencedetect=noise=-45dB:d=1.0", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    summary_lines = [l.strip() for l in eb.stderr.splitlines() if any(k in l for k in ("I:", "LRA:", "Peak:", "silence_"))]
    lufs_str = "-14.0 LUFS"
    for line in summary_lines[-6:]:
        print(f"  AudioAudit: {line}")
        m_i = re.search(r"I:\s*([-\d.]+\s*LUFS)", line)
        if m_i:
            lufs_str = m_i.group(1)

    qa_final_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(out_mp4))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step_frames = max(1, int(round(2.0 * fps)))
    fi, tiles = 0, []
    while True:
        if fi % step_frames == 0:
            ok, fr = cap.read()
            if not ok:
                break
            t = fi / fps
            tile = cv2.resize(fr, (480, 270), interpolation=cv2.INTER_AREA)
            cv2.rectangle(tile, (6, 6), (92, 30), (5, 11, 20), -1)
            cv2.putText(tile, f"{int(t//60):02d}:{t%60:04.1f}", (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 240, 255), 2, cv2.LINE_AA)
            tiles.append(tile)
        else:
            if not cap.grab():
                break
        fi += 1
    cap.release()

    for s_idx in range(0, len(tiles), 25):
        batch = tiles[s_idx : s_idx + 25]
        sheet = np.full((270 * 5, 480 * 5, 3), (5, 11, 20), dtype=np.uint8)
        for ti, tile in enumerate(batch):
            r, c = divmod(ti, 5)
            sheet[r * 270 : (r + 1) * 270, c * 480 : (c + 1) * 480] = tile
        cv2.imwrite(str(qa_final_dir / f"contact_sheet_{s_idx // 25 + 1}.png"), sheet)
    print(f"  Saved {len(tiles)} every-2s frames across {(len(tiles)+24)//25} contact sheets -> {qa_final_dir}")
    print("===========================================================\n", flush=True)
    return {"duration_str": dur_str, "resolution": res_str, "loudness": lufs_str}


def run_pipeline(
    config: ProjectConfig,
    chapters: List[ChapterSpec],
    intro_spec: IntroSpec,
    outro_spec: OutroSpec,
    preview_only: bool = False,
) -> Path:
    """Full end-to-end or --preview-qa execution inside a clean local video workspace."""
    t0 = time.time()
    config.plan_dir.mkdir(parents=True, exist_ok=True)
    config.working_dir.mkdir(parents=True, exist_ok=True)
    config.output_dir.mkdir(parents=True, exist_ok=True)

    s_log = StudioLogger(config.project_dir, source="Engine") if StudioLogger is not None else None
    if s_log:
        s_log.set_stage("storyboard", 35, "Synthesizing Edge-TTS voiceovers & computing beat timeline...")

    raw_video = config.resolve_raw_video()
    profile_img = config.resolve_asset(("profile_picture.jfif", "Profile Picture.jfif", "profile_picture.png"))
    cover_img = config.resolve_asset(("cover_photo.jfif", "Cover Photo.jfif", "cover_photo.png"))

    tmp_dir = config.working_dir / "_render_tmp"
    vo_dir = tmp_dir / "vo"
    ch_dir = tmp_dir / "chapters"
    ch_dir.mkdir(parents=True, exist_ok=True)

    ass_path = config.plan_dir / f"{config.output_stem}.ass"
    srt_path = config.output_dir / f"{config.output_stem}.srt"
    out_mp4 = config.output_dir / f"{config.output_stem}.mp4"
    thumb_png = config.output_dir / "thumbnail.png"

    low_ram_concat = (
        os.environ.get("LOOM_STUDIO_LOW_RAM", "").strip().lower() in ("1", "true", "yes")
        or _detect_total_ram_mb() <= 3500
    )

    timeline = generate_voiceovers_and_timeline(
        chapters,
        vo_dir,
        voice=config.voice,
        voice_rate=config.voice_rate,
        allow_overlap=not low_ram_concat,
    )
    if s_log:
        s_log.set_stage("storyboard", 44, f"Aligning captions via faster-whisper ({timeline['total_dur']:.2f}s timeline)...")
    generate_ass_and_srt_captions(timeline, vo_dir, ass_path, srt_path, config, low_ram=low_ram_concat)
    caption_overlay = KaraokeCaptionOverlay(timeline.get("caption_events") or []) if low_ram_concat else None

    print("[Assets] Preparing #050B14 studio backdrop, rounded neon-cyan frames & brand graphics...", flush=True)
    chrome_map = {k: build_frame_chrome(v) for k, v in config.crop_presets.items()}
    wm_bgr, wm_a = build_watermark_badge(profile_img, size=54)
    cover_canvas = prepare_cover_kenburns_canvas(cover_img)
    badge_pil = build_profile_hero_badge(profile_img, size=200)
    intro_layers = build_intro_text_layers(intro_spec)
    outro_layers = build_outro_text_layers(outro_spec)
    pill_cache: Dict = {}
    callout_label_cache: Dict = {}
    stat_overlay = StatCardOverlay()
    step_bar_overlay = StepProgressBarOverlay(chapters, timeline) if config.show_step_bar else None
    total_timeline_frames = max(1, int(round(float(timeline.get("total_dur", 1.0)) * FPS)))
    vo_rms = (
        compute_vo_rms_envelope(Path(timeline["vo_master"]), total_timeline_frames)
        if config.show_audio_waveform
        else None
    )
    waveform_pill_base = build_waveform_pill_base() if config.show_audio_waveform else None

    # Always export clean 1080p branded thumbnail (no captions)
    thumb_frame = render_intro_or_outro_frame("intro", 2.2, 4.0, cover_canvas, badge_pil, intro_layers)
    cv2.imwrite(str(thumb_png), thumb_frame)

    src_cache = VideoSourceCache(raw_video)
    try:
        if preview_only:
            if s_log:
                s_log.set_stage("preview_qa", 52, "Generating Preview QA PNGs for privacy-blur & motion graphics check...")
            qa_dir = config.working_dir / "qa_previews"
            qa_dir.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(qa_dir / "00_intro.png"), thumb_frame)
            cv2.imwrite(str(qa_dir / "99_outro.png"), render_intro_or_outro_frame("outro", 2.5, 5.5, cover_canvas, badge_pil, outro_layers))
            idx = 1
            for ch, ch_tl in zip(chapters, timeline["chapters"]):
                g_mid = float(ch_tl.get("global_start", 0.0)) + float(ch_tl.get("dur", 1.0)) * 0.5
                for beat in ch.beats:
                    for mc in beat.clips:
                        src_t = 0.5 * (mc.src_start + mc.src_end)
                        raw = src_cache.get_frame_at(src_t)
                        if mc.frame_filter is not None:
                            raw = mc.frame_filter(raw, src_t)
                        blurred = apply_privacy_blurs(raw, mc.blurs, src_t)
                        frame = compose_studio_frame(
                            blurred, mc, 0.5, chrome_map, wm_bgr, wm_a, pill_cache,
                            callout_label_cache=callout_label_cache,
                            stat_overlay=stat_overlay,
                            global_t=g_mid,
                            living_backdrop=config.living_backdrop,
                        )
                        cur_chrome = chrome_map.get(mc.window_type, next(iter(chrome_map.values())))
                        if step_bar_overlay is not None:
                            step_bar_overlay.blit(frame, g_mid)
                        if ch.stat_cards:
                            stat_overlay.blit_cards(frame, ch.stat_cards, 0.5, cur_chrome)
                        if ch.lower_third_title:
                            l3_b, l3_a = build_lower_third_asset(ch.lower_third_title, ch.lower_third_sub or "")
                            overlay_lower_third(
                                frame, l3_b, l3_a, 1.5, ch.l3_start, ch.l3_hold,
                                position=ch.l3_position, chrome=cur_chrome,
                            )
                        if vo_rms is not None and waveform_pill_base is not None:
                            render_audio_waveform_pill(frame, waveform_pill_base, 0.65, 15)
                        cv2.imwrite(str(qa_dir / f"{idx:02d}_{mc.clip_id}.png"), frame)
                        idx += 1
            print(f"\nPreview QA complete ({idx + 1} PNGs -> {qa_dir}) in {time.time() - t0:.1f}s.", flush=True)
            if s_log:
                s_log.set_stage("preview_qa", 58, f"Preview QA complete ({idx + 1} PNGs). Inspect blurs in QA Gallery before full render.", level="success")
            return out_mp4

        audio_suffix = "_lowram" if low_ram_concat else ""
        bgm_wav = tmp_dir / f"bgm{audio_suffix}.wav"
        sfx_wav = tmp_dir / f"sfx{audio_suffix}.wav"
        final_audio = tmp_dir / f"final_audio{audio_suffix}.wav"
        if s_log:
            s_log.set_stage("render", 62, "Synthesizing dark-tech BGM, UI chimes & mastering audio to -14 LUFS...")
        if not (bgm_wav.exists() and bgm_wav.stat().st_size > 1_000_000):
            generate_ambient_bgm(timeline["total_dur"], bgm_wav)
            gc.collect()
        chime_events = config.chime_times_fn(timeline) if config.chime_times_fn else []
        if not (sfx_wav.exists() and sfx_wav.stat().st_size > 1_000_000):
            generate_sfx_track(timeline, sfx_wav, chime_events=chime_events)
            gc.collect()
        if not (final_audio.exists() and final_audio.stat().st_size > 1_000_000):
            master_audio(Path(timeline["vo_master"]), bgm_wav, sfx_wav, final_audio, timeline["total_dur"])
            gc.collect()

        print(f"\n[5/6] Rendering {len(chapters)} studio-framed chapters (1920x1080 @ 30fps, low_ram={low_ram_concat})...", flush=True)
        ch_mp4s: List[Path] = []
        n_ch = max(1, len(chapters))
        fade_f = 8 if low_ram_concat else 0  # Smooth 0.27s chapter boundary motion transition when using zero-reencode concat
        for ci, (ch, ch_tl) in enumerate(zip(chapters, timeline["chapters"])):
            pct = 66 + int(22 * ci / n_ch)
            if s_log:
                s_log.set_stage("render", pct, f"Rendering chapter {ci + 1}/{n_ch}: {ch.ch_id} ({ch_tl['dur']:.2f}s)...")
            ch_mp4 = ch_dir / (f"{ch.ch_id}_lowram.mp4" if low_ram_concat else f"{ch.ch_id}.mp4")
            if ch_mp4.exists() and ch_mp4.stat().st_size > 200_000:
                ch_mp4s.append(ch_mp4)
                continue
            fi_f = fade_f if ci > 0 else 0
            fo_f = fade_f if ci < n_ch - 1 else 0
            if ch.kind == "intro":
                render_intro_outro_chapter(
                    ch, ch_tl, ch_mp4, cover_canvas, badge_pil, intro_layers,
                    caption_overlay=caption_overlay, low_ram=low_ram_concat, fade_in_frames=fi_f, fade_out_frames=fo_f,
                )
            elif ch.kind == "outro":
                render_intro_outro_chapter(
                    ch, ch_tl, ch_mp4, cover_canvas, badge_pil, outro_layers,
                    caption_overlay=caption_overlay, low_ram=low_ram_concat, fade_in_frames=fi_f, fade_out_frames=fo_f,
                )
            else:
                render_demo_chapter(
                    ch, ch_tl, ch_mp4, src_cache, chrome_map, wm_bgr, wm_a, pill_cache,
                    caption_overlay=caption_overlay, low_ram=low_ram_concat, fade_in_frames=fi_f, fade_out_frames=fo_f,
                    callout_label_cache=callout_label_cache,
                    stat_overlay=stat_overlay,
                    step_bar_overlay=step_bar_overlay,
                    vo_rms=vo_rms,
                    waveform_pill_base=waveform_pill_base,
                    living_backdrop=config.living_backdrop,
                )
            ch_mp4s.append(ch_mp4)
    finally:
        src_cache.close()

    # Release all heavy image/graphics caches before final assembly
    callout_label_cache.clear()
    stat_overlay.clear()
    if step_bar_overlay is not None:
        step_bar_overlay.clear()
    del chrome_map, wm_bgr, wm_a, cover_canvas, badge_pil, intro_layers, outro_layers, pill_cache, callout_label_cache, stat_overlay, step_bar_overlay, vo_rms, waveform_pill_base, caption_overlay, thumb_frame
    gc.collect()

    if s_log:
        s_log.set_stage("render", 90, f"Assembling final {out_mp4.name} ({'zero-reencode concat' if low_ram_concat else 'FFmpeg xfade'})...")
    assemble_final_video(chapters, timeline, ch_mp4s, final_audio, ass_path, out_mp4, concat_copy_only=low_ram_concat)

    if s_log:
        s_log.set_stage("audit", 96, "Running automated ffprobe, -14 LUFS audit & every-2s contact sheets...")
    qa_stats = run_final_verification(out_mp4, timeline, config.working_dir / "qa_final")

    if not config.keep_working_tmp and tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if s_log:
        s_log.publish_output(
            out_mp4,
            srt_path=srt_path,
            thumbnail_path=thumb_png,
            duration_str=qa_stats["duration_str"],
            resolution=qa_stats["resolution"],
            loudness=qa_stats["loudness"],
        )

    print(f"ALL DONE in {time.time() - t0:.1f}s -> {out_mp4}", flush=True)
    return out_mp4


def make_cli_parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--project-dir", default=str(Path(__file__).resolve().parent.parent), help="Local video project root.")
    p.add_argument("--preview-qa", action="store_true", help="Generate VO, captions & pre-render QA blur PNGs.")
    p.add_argument("--full", action="store_true", help="Render final 1080p30 video + QA audit.")
    p.add_argument("--keep-tmp", action="store_true", help="Keep intermediate _render_tmp folder.")
    return p
