"""Strict JSON edit_plan.json validator and runner for GlennBot Loom Studio.

Converts a validated edit_plan.json dictionary into loom_engine dataclasses and executes
either fast Privacy Blur QA previews or full 1920x1080@30fps rendering without generating
or duplicating any per-video .py scripts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


ALLOWED_CHAPTER_KINDS = {"intro", "demo", "outro"}
ALLOWED_ZOOM_MODES = {"ease_in_out", "late_ease", "zoom_and_ease_back"}
ALLOWED_XFADE_TRANSITIONS = {
    "fade", "fadeblack", "dissolve", "smoothleft", "smoothright",
    "smoothup", "smoothdown", "wipeleft", "wiperight", "slideleft", "slideright",
}
ALLOWED_BADGE_POSITIONS = {"top_left", "top_right", "bottom_left", "bottom_right"}
ALLOWED_CALLOUT_KINDS = {"spotlight", "box", "arrow", "click"}
ALLOWED_L3_POSITIONS = {"bottom_left", "top_left"}
ALLOWED_MOTION_TRANSITIONS = {"zoom_fade", "slide_left", "slide_up", "fade"}
NAMED_ACCENT_RGB: Dict[str, Tuple[int, int, int]] = {
    "cyan": (0, 240, 255),
    "emerald": (16, 185, 129),
    "green": (16, 185, 129),
    "amber": (245, 158, 11),
    "yellow": (245, 158, 11),
    "violet": (139, 92, 246),
    "purple": (139, 92, 246),
    "rose": (244, 63, 94),
    "red": (244, 63, 94),
    "white": (248, 250, 252),
}
SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_\-]+")
SAFE_VOICE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}-[A-Za-z0-9]+Neural$")
SAFE_RATE_RE = re.compile(r"^[+-]\d{1,2}%$")


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(round(float(val)))
    except Exception:
        return default
    return max(lo, min(hi, n))


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(val)
    except Exception:
        return default
    return max(lo, min(hi, f))


def _sanitize_slug(raw: Any, fallback: str, max_len: int = 64) -> str:
    s = SAFE_STEM_RE.sub("_", str(raw or "").strip()).strip("_-")
    return (s or fallback)[:max_len]


def _parse_rgb_or_bgr_tuple(raw: Any, default: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return (
            _clamp_int(raw[0], 0, 255, default[0]),
            _clamp_int(raw[1], 0, 255, default[1]),
            _clamp_int(raw[2], 0, 255, default[2]),
        )
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in NAMED_ACCENT_RGB:
            return NAMED_ACCENT_RGB[s]
        hx = s.lstrip("#")
        if len(hx) == 6 and all(ch in "0123456789abcdef" for ch in hx):
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    return default


def validate_edit_plan_dict(
    raw_plan: Any,
    video_info: Optional[Dict[str, Any]] = None,
    default_voice: str = "en-US-AndrewNeural",
    default_output_stem: str = "Loom_Polished_Demo",
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Strictly validates and normalizes an AI Studio edit_plan.json dictionary.

    Returns (normalized_plan, errors). If errors is non-empty, normalized_plan is None.
    """
    errors: List[str] = []
    if not isinstance(raw_plan, dict):
        return None, ["edit_plan must be a JSON object."]

    src_w = _clamp_int((video_info or {}).get("width"), 320, 7680, 1920)
    src_h = _clamp_int((video_info or {}).get("height"), 240, 4320, 1080)
    src_dur = _clamp_float((video_info or {}).get("duration_sec"), 1.0, 7200.0, 600.0)

    output_stem = _sanitize_slug(raw_plan.get("output_stem"), default_output_stem, max_len=72)
    voice = str(raw_plan.get("voice") or default_voice).strip()
    if not SAFE_VOICE_RE.match(voice):
        voice = default_voice if SAFE_VOICE_RE.match(default_voice) else "en-US-AndrewNeural"

    voice_rate = str(raw_plan.get("voice_rate") or "+4%").strip()
    if not SAFE_RATE_RE.match(voice_rate):
        voice_rate = "+4%"

    ass_title = str(raw_plan.get("ass_title") or output_stem.replace("_", " ")).strip()[:120] or "GlennBot Automations Demo"

    # Validate intro_spec
    raw_intro = raw_plan.get("intro_spec") if isinstance(raw_plan.get("intro_spec"), dict) else {}
    intro_spec = {
        "eyebrow": str(raw_intro.get("eyebrow") or "GLENNBOT AUTOMATIONS").strip()[:80],
        "title": str(raw_intro.get("title") or output_stem.replace("_", " ")).strip()[:110],
        "subtitle": str(raw_intro.get("subtitle") or "Automated Live Product Walkthrough").strip()[:160],
        "meta": str(raw_intro.get("meta") or "LIVE PRODUCTION DEMO  •  GLENNBOT AUTOMATIONS").strip()[:120],
    }

    # Validate outro_spec
    raw_outro = raw_plan.get("outro_spec") if isinstance(raw_plan.get("outro_spec"), dict) else {}
    outro_spec = {
        "headline": str(raw_outro.get("headline") or "Ready to Automate Your Workflow?").strip()[:110],
        "subline": str(raw_outro.get("subline") or "Built with GlennBot Automations — Zero-Friction AI Systems").strip()[:160],
        "cta": str(raw_outro.get("cta") or "Book a Live Demo Today").strip()[:100],
    }

    # Validate crop_presets (auto-scales smart defaults to actual source resolution if omitted)
    raw_presets = raw_plan.get("crop_presets") if isinstance(raw_plan.get("crop_presets"), dict) else {}
    crop_presets: Dict[str, Dict[str, int]] = {}
    for pname, pval in raw_presets.items():
        clean_name = _sanitize_slug(pname, "", max_len=32).lower()
        if not clean_name or not isinstance(pval, dict):
            continue
        sx = _clamp_int(pval.get("src_x"), 0, max(0, src_w - 64), 0)
        sy = _clamp_int(pval.get("src_y"), 0, max(0, src_h - 64), 0)
        sw = _clamp_int(pval.get("src_w"), 64, max(64, src_w - sx), max(64, src_w - sx))
        sh = _clamp_int(pval.get("src_h"), 64, max(64, src_h - sy), max(64, src_h - sy))
        bw = _clamp_int(pval.get("box_w"), 320, 1880, 1792)
        bh = _clamp_int(pval.get("box_h"), 200, 960, 860)
        bx = _clamp_int(pval.get("box_x"), 0, max(0, 1920 - bw), max(0, (1920 - bw) // 2))
        by = _clamp_int(pval.get("box_y"), 0, max(0, 1080 - bh), 48)
        rad = _clamp_int(pval.get("radius"), 0, 48, 16)
        crop_presets[clean_name] = {
            "src_x": sx, "src_y": sy, "src_w": sw, "src_h": sh,
            "box_w": bw, "box_h": bh, "box_x": bx, "box_y": by, "radius": rad,
        }

    if "tab" not in crop_presets:
        # Compute crisp 16:9-safe default crop for any source resolution (e.g. 1280x720, 1920x1080)
        top_chrome = int(round(src_h * 0.068)) if src_h >= 600 else 0
        bot_bar = int(round(src_h * 0.04)) if src_h >= 600 else 0
        crop_h = max(64, src_h - top_chrome - bot_bar)
        aspect = src_w / max(1, crop_h)
        box_w = 1792
        box_h = min(876, max(480, int(round(box_w / max(0.5, aspect)))))
        box_x = (1920 - box_w) // 2
        box_y = max(42, (956 - box_h) // 2)
        crop_presets["tab"] = {
            "src_x": 0, "src_y": top_chrome, "src_w": src_w, "src_h": crop_h,
            "box_w": box_w, "box_h": box_h, "box_x": box_x, "box_y": box_y, "radius": 16,
        }
    if "popout" not in crop_presets:
        crop_presets["popout"] = dict(crop_presets["tab"])
        crop_presets["popout"]["src_y"] = max(0, int(round(src_h * 0.04)))
        crop_presets["popout"]["src_h"] = max(64, src_h - crop_presets["popout"]["src_y"] - int(round(src_h * 0.04)))
    if "full" not in crop_presets:
        aspect_full = src_w / max(1, src_h)
        fw = 1792
        fh = min(876, max(480, int(round(fw / max(0.5, aspect_full)))))
        crop_presets["full"] = {
            "src_x": 0, "src_y": 0, "src_w": src_w, "src_h": src_h,
            "box_w": fw, "box_h": fh, "box_x": (1920 - fw) // 2, "box_y": max(42, (956 - fh) // 2), "radius": 16,
        }

    # Validate global_blurs (optional list applied to every demo clip in addition to clip-level blurs)
    def _parse_blur_list(raw_list: Any, label: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not isinstance(raw_list, list):
            return out
        for bi, b in enumerate(raw_list[:40]):
            if not isinstance(b, dict):
                errors.append(f"{label}[{bi}] must be an object.")
                continue
            bx = _clamp_int(b.get("x"), 0, max(0, src_w - 4), -1)
            by = _clamp_int(b.get("y"), 0, max(0, src_h - 4), -1)
            bw = _clamp_int(b.get("w"), 4, src_w, 0)
            bh = _clamp_int(b.get("h"), 4, src_h, 0)
            if bx < 0 or by < 0 or bw < 4 or bh < 4:
                errors.append(f"{label}[{bi}] has invalid coordinates (x, y, w, h required within {src_w}x{src_h}).")
                continue
            bw = min(bw, src_w - bx)
            bh = min(bh, src_h - by)
            st = _clamp_float(b.get("start_src_t"), 0.0, src_dur, 0.0) if b.get("start_src_t") is not None else None
            et = _clamp_float(b.get("end_src_t"), 0.0, src_dur, src_dur) if b.get("end_src_t") is not None else None
            if st is not None and et is not None and et < st:
                st, et = et, st
            out.append({
                "x": bx,
                "y": by,
                "w": bw,
                "h": bh,
                "sigma": _clamp_float(b.get("sigma"), 6.0, 60.0, 24.0),
                "passes": _clamp_int(b.get("passes"), 1, 6, 3),
                "tint_alpha": _clamp_float(b.get("tint_alpha"), 0.0, 0.85, 0.0),
                "tint_bgr": list(_parse_rgb_or_bgr_tuple(b.get("tint_bgr"), (245, 245, 245))),
                "start_src_t": st,
                "end_src_t": et,
            })
        return out

    global_blurs = _parse_blur_list(raw_plan.get("global_blurs"), "global_blurs")

    def _parse_callout_list(raw_list: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not isinstance(raw_list, list):
            return out
        for co in raw_list[:8]:
            if not isinstance(co, dict):
                continue
            kind = str(co.get("kind") or "box").strip().lower()
            if kind not in ALLOWED_CALLOUT_KINDS:
                kind = "box"
            cx = _clamp_int(co.get("x"), 0, max(0, src_w - 8), -1)
            cy = _clamp_int(co.get("y"), 0, max(0, src_h - 8), -1)
            if cx < 0 or cy < 0:
                continue
            default_sz = 36 if kind in ("click", "arrow") else 140
            cw = _clamp_int(co.get("w"), 12, src_w, default_sz)
            ch_px = _clamp_int(co.get("h"), 12, src_h, 36 if kind in ("click", "arrow") else 48)
            cw = min(cw, max(12, src_w - cx))
            ch_px = min(ch_px, max(12, src_h - cy))
            su = _clamp_float(co.get("start_u"), 0.0, 0.95, 0.08)
            eu = _clamp_float(co.get("end_u"), 0.05, 1.0, 0.92)
            if eu <= su + 0.04:
                eu = min(1.0, su + 0.25)
            lbl = str(co.get("label") or "").strip()[:48] or None
            col = list(_parse_rgb_or_bgr_tuple(co.get("color"), (0, 240, 255)))
            track_scroll = bool(co.get("track_scroll", True))
            end_x = _clamp_int(co.get("end_x"), 0, max(0, src_w - 8), -1) if co.get("end_x") is not None else None
            end_y = _clamp_int(co.get("end_y"), 0, max(0, src_h - 8), -1) if co.get("end_y") is not None else None
            if end_x is not None and end_x < 0:
                end_x = None
            if end_y is not None and end_y < 0:
                end_y = None
            anchor_src_t = (
                round(_clamp_float(co.get("anchor_src_t"), 0.0, src_dur, -1.0), 3)
                if co.get("anchor_src_t") is not None
                else None
            )
            if anchor_src_t is not None and anchor_src_t < 0:
                anchor_src_t = None
            out.append({
                "kind": kind,
                "x": cx,
                "y": cy,
                "w": cw,
                "h": ch_px,
                "label": lbl,
                "start_u": round(su, 3),
                "end_u": round(eu, 3),
                "color": col,
                "track_scroll": track_scroll,
                "end_x": end_x,
                "end_y": end_y,
                "anchor_src_t": anchor_src_t,
            })
        return out

    def _parse_stat_card_list(raw_list: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not isinstance(raw_list, list):
            return out
        for sc in raw_list[:4]:
            if not isinstance(sc, dict):
                continue
            val = str(sc.get("value") or "").strip()[:24]
            lbl = str(sc.get("label") or "").strip()[:44]
            if not val or not lbl:
                continue
            pos = str(sc.get("position") or "top_right").strip().lower()
            if pos not in ALLOWED_BADGE_POSITIONS:
                pos = "top_right"
            su = _clamp_float(sc.get("start_u"), 0.0, 0.95, 0.08)
            eu = _clamp_float(sc.get("end_u"), 0.05, 1.0, 0.92)
            if eu <= su + 0.04:
                eu = min(1.0, su + 0.30)
            accent = list(_parse_rgb_or_bgr_tuple(sc.get("accent"), (0, 240, 255)))
            out.append({
                "value": val,
                "label": lbl,
                "accent": accent,
                "position": pos,
                "start_u": round(su, 3),
                "end_u": round(eu, 3),
            })
        return out

    raw_mg = raw_plan.get("motion_graphics") if isinstance(raw_plan.get("motion_graphics"), dict) else {}
    motion_graphics = {
        "show_step_bar": bool(raw_mg.get("show_step_bar", True)),
        "show_audio_waveform": bool(raw_mg.get("show_audio_waveform", True)),
        "living_backdrop": bool(raw_mg.get("living_backdrop", True)),
    }

    # Validate chapters
    raw_chapters = raw_plan.get("chapters")
    if not isinstance(raw_chapters, list) or len(raw_chapters) == 0:
        return None, ["edit_plan.chapters must be a non-empty list."]
    if len(raw_chapters) > 25:
        errors.append("edit_plan.chapters cannot exceed 25 chapters.")

    normalized_chapters: List[Dict[str, Any]] = []
    demo_clip_count = 0

    for ci, ch in enumerate(raw_chapters[:25]):
        if not isinstance(ch, dict):
            errors.append(f"chapters[{ci}] must be an object.")
            continue
        ch_id = _sanitize_slug(ch.get("ch_id") or f"ch{ci + 1:02d}", f"ch{ci + 1:02d}", max_len=40)
        kind = str(ch.get("kind") or "demo").strip().lower()
        if kind not in ALLOWED_CHAPTER_KINDS:
            errors.append(f"chapters[{ci}].kind '{kind}' must be one of intro, demo, outro.")
            continue

        raw_beats = ch.get("beats")
        if not isinstance(raw_beats, list) or len(raw_beats) == 0:
            errors.append(f"chapters[{ci}] ({ch_id}) must contain at least one beat.")
            continue

        norm_beats: List[Dict[str, Any]] = []
        for bi, beat in enumerate(raw_beats[:30]):
            if not isinstance(beat, dict):
                errors.append(f"chapters[{ci}].beats[{bi}] must be an object.")
                continue
            beat_id = _sanitize_slug(beat.get("beat_id") or f"{ch_id}_b{bi + 1}", f"{ch_id}_b{bi + 1}", max_len=48)
            text = str(beat.get("text") or "").strip()
            if not text:
                errors.append(f"chapters[{ci}].beats[{bi}] ({beat_id}) requires non-empty narration 'text'.")
                continue
            text = text[:1200]

            norm_clips: List[Dict[str, Any]] = []
            raw_clips = beat.get("clips") if isinstance(beat.get("clips"), list) else []
            if kind == "demo" and not raw_clips:
                errors.append(f"Demo beat '{beat_id}' requires at least one clip with src_start and src_end.")
                continue

            for mi, mc in enumerate(raw_clips[:12]):
                if not isinstance(mc, dict):
                    errors.append(f"Beat '{beat_id}' clip[{mi}] must be an object.")
                    continue
                clip_id = _sanitize_slug(mc.get("clip_id") or f"{beat_id}_c{mi + 1}", f"{beat_id}_c{mi + 1}", max_len=48)
                src_start = _clamp_float(mc.get("src_start"), 0.0, max(0.0, src_dur - 0.1), -1.0)
                src_end = _clamp_float(mc.get("src_end"), 0.1, src_dur, -1.0)
                if src_start < 0 or src_end <= src_start:
                    errors.append(f"Clip '{clip_id}' has invalid timestamps (src_start={mc.get('src_start')}, src_end={mc.get('src_end')}, video_dur={src_dur}s).")
                    continue
                wtype = _sanitize_slug(mc.get("window_type") or "tab", "tab", max_len=32).lower()
                if wtype not in crop_presets:
                    wtype = "tab"

                raw_z = mc.get("zoom") if isinstance(mc.get("zoom"), dict) else {}
                z_mode = str(raw_z.get("mode") or "ease_in_out").strip().lower()
                if z_mode not in ALLOWED_ZOOM_MODES:
                    z_mode = "ease_in_out"
                zoom_norm = {
                    "z0": _clamp_float(raw_z.get("z0"), 1.0, 2.5, 1.0),
                    "z1": _clamp_float(raw_z.get("z1"), 1.0, 2.5, 1.0),
                    "fx": _clamp_float(raw_z.get("fx"), 0.05, 0.95, 0.5),
                    "fy": _clamp_float(raw_z.get("fy"), 0.05, 0.95, 0.5),
                    "mode": z_mode,
                    "z_mid": _clamp_float(raw_z.get("z_mid"), 1.0, 2.5, 1.14),
                }

                clip_blurs = _parse_blur_list(mc.get("blurs"), f"clip:{clip_id}.blurs")
                merged_blurs = list(global_blurs) + clip_blurs

                badge_text = str(mc.get("badge_text") or "").strip()[:60] or None
                badge_pos = str(mc.get("badge_pos") or "top_right").strip().lower()
                if badge_pos not in ALLOWED_BADGE_POSITIONS:
                    badge_pos = "top_right"
                badge_color = list(_parse_rgb_or_bgr_tuple(mc.get("badge_color"), (16, 185, 129)))
                clip_callouts = _parse_callout_list(mc.get("callouts"))
                clip_stat_cards = _parse_stat_card_list(mc.get("stat_cards"))

                norm_clips.append({
                    "clip_id": clip_id,
                    "src_start": round(src_start, 3),
                    "src_end": round(src_end, 3),
                    "window_type": wtype,
                    "zoom": zoom_norm,
                    "blurs": merged_blurs,
                    "weight": _clamp_float(mc.get("weight"), 0.1, 10.0, 1.0),
                    "badge_text": badge_text,
                    "badge_pos": badge_pos,
                    "badge_color": badge_color,
                    "callouts": clip_callouts,
                    "stat_cards": clip_stat_cards,
                })
                demo_clip_count += 1

            norm_beats.append({
                "beat_id": beat_id,
                "text": text,
                "clips": norm_clips,
            })

        xfade = str(ch.get("xfade_transition") or "fade").strip().lower()
        if xfade not in ALLOWED_XFADE_TRANSITIONS:
            xfade = "fade"

        l3_title = str(ch.get("lower_third_title") or "").strip()[:80] or None
        l3_sub = str(ch.get("lower_third_sub") or "").strip()[:120] or None
        l3_pos = str(ch.get("l3_position") or "bottom_left").strip().lower()
        if l3_pos not in ALLOWED_L3_POSITIONS:
            l3_pos = "bottom_left"
        motion_tr = str(ch.get("motion_transition") or "zoom_fade").strip().lower()
        if motion_tr not in ALLOWED_MOTION_TRANSITIONS:
            motion_tr = "zoom_fade"
        ch_stat_cards = _parse_stat_card_list(ch.get("stat_cards"))

        normalized_chapters.append({
            "ch_id": ch_id,
            "kind": kind,
            "beats": norm_beats,
            "lower_third_title": l3_title,
            "lower_third_sub": l3_sub,
            "l3_start": _clamp_float(ch.get("l3_start"), 0.0, 10.0, 0.30),
            "l3_hold": _clamp_float(ch.get("l3_hold"), 1.0, 12.0, 3.50),
            "l3_position": l3_pos,
            "motion_transition": motion_tr,
            "stat_cards": ch_stat_cards,
            "xfade_transition": xfade,
            "xfade_dur": _clamp_float(ch.get("xfade_dur"), 0.1, 1.5, 0.40),
            "micro_dissolve_dur": _clamp_float(ch.get("micro_dissolve_dur"), 0.05, 1.0, 0.28),
            "extra_beat_pad": _clamp_float(ch.get("extra_beat_pad"), 0.0, 3.0, 0.0),
            "lead_in": _clamp_float(ch.get("lead_in"), 0.0, 3.0, 0.25) if ch.get("lead_in") is not None else None,
            "tail_pad": _clamp_float(ch.get("tail_pad"), 0.0, 3.0, 0.30) if ch.get("tail_pad") is not None else None,
        })

    if demo_clip_count == 0:
        errors.append("edit_plan must include at least one 'demo' chapter with a valid video clip.")

    raw_casing = raw_plan.get("casing_map") if isinstance(raw_plan.get("casing_map"), dict) else {}
    casing_map: Dict[str, str] = {}
    for k, v in list(raw_casing.items())[:80]:
        ks = str(k or "").strip().lower()[:48]
        vs = str(v or "").strip()[:64]
        if ks and vs:
            casing_map[ks] = vs

    if errors:
        return None, errors

    return {
        "schema_version": "1.1",
        "output_stem": output_stem,
        "voice": voice,
        "voice_rate": voice_rate,
        "ass_title": ass_title,
        "intro_spec": intro_spec,
        "outro_spec": outro_spec,
        "crop_presets": crop_presets,
        "global_blurs": global_blurs,
        "casing_map": casing_map,
        "motion_graphics": motion_graphics,
        "chapters": normalized_chapters,
    }, []


def run_edit_plan(
    project_dir: Path,
    raw_video_name: str,
    normalized_plan: Dict[str, Any],
    preview_only: bool = False,
) -> Dict[str, Any]:
    """Executes loom_engine.run_pipeline() using a strictly validated edit_plan dict."""
    from services.loom_studio import loom_engine as le

    crop_presets = {
        name: le.CropPreset(
            src_x=int(p["src_x"]),
            src_y=int(p["src_y"]),
            src_w=int(p["src_w"]),
            src_h=int(p["src_h"]),
            box_w=int(p["box_w"]),
            box_h=int(p["box_h"]),
            box_x=int(p["box_x"]),
            box_y=int(p["box_y"]),
            radius=int(p.get("radius", 16)),
        )
        for name, p in (normalized_plan.get("crop_presets") or {}).items()
    }

    chapters: List[Any] = []
    for ch in normalized_plan.get("chapters") or []:
        beats: List[Any] = []
        for b in ch.get("beats") or []:
            clips: List[Any] = []
            for c in b.get("clips") or []:
                z = c.get("zoom") or {}
                zoom_obj = le.ZoomSpec(
                    z0=float(z.get("z0", 1.0)),
                    z1=float(z.get("z1", 1.0)),
                    fx=float(z.get("fx", 0.5)),
                    fy=float(z.get("fy", 0.5)),
                    mode=str(z.get("mode", "ease_in_out")),
                    z_mid=float(z.get("z_mid", 1.14)),
                )
                blurs = [
                    le.BlurBox(
                        x=int(bb["x"]),
                        y=int(bb["y"]),
                        w=int(bb["w"]),
                        h=int(bb["h"]),
                        sigma=float(bb.get("sigma", 24.0)),
                        passes=int(bb.get("passes", 3)),
                        tint_alpha=float(bb.get("tint_alpha", 0.0)),
                        tint_bgr=tuple(bb.get("tint_bgr") or (245, 245, 245)),
                        start_src_t=bb.get("start_src_t"),
                        end_src_t=bb.get("end_src_t"),
                    )
                    for bb in (c.get("blurs") or [])
                ]
                callouts = [
                    le.CalloutSpec(
                        kind=str(co.get("kind", "box")),
                        x=int(co["x"]),
                        y=int(co["y"]),
                        w=int(co.get("w", 140)),
                        h=int(co.get("h", 48)),
                        label=co.get("label"),
                        start_u=float(co.get("start_u", 0.08)),
                        end_u=float(co.get("end_u", 0.92)),
                        color=tuple(co.get("color") or (0, 240, 255)),
                        track_scroll=bool(co.get("track_scroll", True)),
                        end_x=int(co["end_x"]) if co.get("end_x") is not None else None,
                        end_y=int(co["end_y"]) if co.get("end_y") is not None else None,
                        anchor_src_t=float(co["anchor_src_t"]) if co.get("anchor_src_t") is not None else None,
                    )
                    for co in (c.get("callouts") or [])
                ]
                clip_stats = [
                    le.StatCardSpec(
                        value=str(sc["value"]),
                        label=str(sc["label"]),
                        accent=tuple(sc.get("accent") or (0, 240, 255)),
                        position=str(sc.get("position", "top_right")),
                        start_u=float(sc.get("start_u", 0.08)),
                        end_u=float(sc.get("end_u", 0.92)),
                    )
                    for sc in (c.get("stat_cards") or [])
                ]
                clips.append(
                    le.MicroClip(
                        clip_id=str(c["clip_id"]),
                        src_start=float(c["src_start"]),
                        src_end=float(c["src_end"]),
                        window_type=str(c.get("window_type", "tab")),
                        zoom=zoom_obj,
                        blurs=blurs,
                        weight=float(c.get("weight", 1.0)),
                        badge_text=c.get("badge_text"),
                        badge_pos=str(c.get("badge_pos", "top_right")),
                        badge_color=tuple(c.get("badge_color") or (16, 185, 129)),
                        callouts=callouts,
                        stat_cards=clip_stats,
                    )
                )
            beats.append(le.BeatSpec(beat_id=str(b["beat_id"]), text=str(b["text"]), clips=clips))

        ch_stats = [
            le.StatCardSpec(
                value=str(sc["value"]),
                label=str(sc["label"]),
                accent=tuple(sc.get("accent") or (0, 240, 255)),
                position=str(sc.get("position", "top_right")),
                start_u=float(sc.get("start_u", 0.08)),
                end_u=float(sc.get("end_u", 0.92)),
            )
            for sc in (ch.get("stat_cards") or [])
        ]
        chapters.append(
            le.ChapterSpec(
                ch_id=str(ch["ch_id"]),
                kind=str(ch["kind"]),
                beats=beats,
                lower_third_title=ch.get("lower_third_title"),
                lower_third_sub=ch.get("lower_third_sub"),
                l3_start=float(ch.get("l3_start", 0.30)),
                l3_hold=float(ch.get("l3_hold", 3.50)),
                l3_position=str(ch.get("l3_position", "bottom_left")),
                motion_transition=str(ch.get("motion_transition", "zoom_fade")),
                stat_cards=ch_stats,
                xfade_transition=str(ch.get("xfade_transition", "fade")),
                xfade_dur=float(ch.get("xfade_dur", 0.40)),
                micro_dissolve_dur=float(ch.get("micro_dissolve_dur", 0.28)),
                extra_beat_pad=float(ch.get("extra_beat_pad", 0.0)),
                lead_in=ch.get("lead_in"),
                tail_pad=ch.get("tail_pad"),
            )
        )

    intro_d = normalized_plan["intro_spec"]
    outro_d = normalized_plan["outro_spec"]
    intro_spec = le.IntroSpec(
        eyebrow=str(intro_d["eyebrow"]),
        title=str(intro_d["title"]),
        subtitle=str(intro_d["subtitle"]),
        meta=str(intro_d.get("meta") or "LIVE PRODUCTION DEMO  •  GLENNBOT AUTOMATIONS"),
    )
    outro_spec = le.OutroSpec(
        headline=str(outro_d["headline"]),
        subline=str(outro_d["subline"]),
        cta=str(outro_d["cta"]),
    )

    mg = normalized_plan.get("motion_graphics") if isinstance(normalized_plan.get("motion_graphics"), dict) else {}
    config = le.ProjectConfig(
        project_dir=Path(project_dir),
        output_stem=str(normalized_plan["output_stem"]),
        raw_video_name=raw_video_name,
        voice=str(normalized_plan["voice"]),
        voice_rate=str(normalized_plan.get("voice_rate") or "+4%"),
        crop_presets=crop_presets,
        casing_map=dict(normalized_plan.get("casing_map") or {}),
        ass_title=str(normalized_plan.get("ass_title") or "GlennBot Automations Demo"),
        keep_working_tmp=False,
        show_step_bar=bool(mg.get("show_step_bar", True)),
        show_audio_waveform=bool(mg.get("show_audio_waveform", True)),
        living_backdrop=bool(mg.get("living_backdrop", True)),
    )

    out_mp4 = le.run_pipeline(
        config=config,
        chapters=chapters,
        intro_spec=intro_spec,
        outro_spec=outro_spec,
        preview_only=bool(preview_only),
    )

    qa_dir = config.working_dir / "qa_previews"
    qa_files = sorted([p.name for p in qa_dir.glob("*.png")]) if qa_dir.exists() else []
    qa_final_dir = config.working_dir / "qa_final"
    qa_final_files = sorted([p.name for p in qa_final_dir.glob("*.png")]) if qa_final_dir.exists() else []
    srt_path = config.output_dir / f"{config.output_stem}.srt"
    thumb_path = config.output_dir / "thumbnail.png"

    return {
        "preview_only": bool(preview_only),
        "output_stem": config.output_stem,
        "mp4_path": str(out_mp4) if out_mp4.exists() else "",
        "srt_path": str(srt_path) if srt_path.exists() else "",
        "thumbnail_path": str(thumb_path) if thumb_path.exists() else "",
        "qa_previews": qa_files,
        "qa_final": qa_final_files,
    }


def get_edit_plan_schema_guide() -> Dict[str, Any]:
    return {
        "output_stem": "GlennBot_Demo_Polished",
        "voice": "en-US-AndrewNeural",
        "voice_rate": "+4%",
        "ass_title": "GlennBot Automations Demo",
        "intro_spec": {
            "eyebrow": "GLENNBOT AUTOMATIONS",
            "title": "Short Punchy Title",
            "subtitle": "One-line value proposition",
            "meta": "LIVE PRODUCTION DEMO  •  GLENNBOT AUTOMATIONS",
        },
        "outro_spec": {
            "headline": "Automate Your Operations Today",
            "subline": "Custom AI & Pure JSON Workflows by GlennBot",
            "cta": "Book a Live Demo",
        },
        "global_blurs": [
            {"x": 100, "y": 50, "w": 260, "h": 34, "sigma": 24.0, "passes": 3, "start_src_t": 0.0, "end_src_t": 45.0}
        ],
        "casing_map": {"glennbot": "GlennBot", "n8n": "n8n", "vapi": "VAPI"},
        "motion_graphics": {
            "show_step_bar": True,
            "show_audio_waveform": True,
            "living_backdrop": True,
        },
        "chapters": [
            {
                "ch_id": "ch01_intro",
                "kind": "intro",
                "motion_transition": "zoom_fade",
                "beats": [{"beat_id": "intro_b1", "text": "Opening hook narration (6-10 seconds)."}],
            },
            {
                "ch_id": "ch02_walkthrough",
                "kind": "demo",
                "lower_third_title": "Step 1 — Live Workflow",
                "lower_third_sub": "Real-time Pure JSON orchestration",
                "l3_position": "bottom_left",
                "motion_transition": "slide_left",
                "stat_cards": [
                    {"value": "85%", "label": "FASTER RESPONSE", "accent": "cyan", "position": "top_right", "start_u": 0.15, "end_u": 0.85}
                ],
                "beats": [
                    {
                        "beat_id": "demo_b1",
                        "text": "Narration aligned to this screen moment.",
                        "clips": [
                            {
                                "clip_id": "clip_01",
                                "src_start": 1.0,
                                "src_end": 8.5,
                                "window_type": "tab",
                                "zoom": {"z0": 1.0, "z1": 1.06, "fx": 0.50, "fy": 0.50, "mode": "ease_in_out"},
                                "blurs": [],
                                "badge_text": "LIVE DEMO",
                                "badge_pos": "top_right",
                                "callouts": [
                                    {"kind": "spotlight", "x": 420, "y": 240, "w": 320, "h": 110, "label": "Auto Trigger", "start_u": 0.12, "end_u": 0.60, "color": "cyan"},
                                    {"kind": "click", "x": 580, "y": 310, "w": 36, "h": 36, "label": "Click Run", "start_u": 0.62, "end_u": 0.94, "color": "emerald"},
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "ch_id": "ch03_outro",
                "kind": "outro",
                "motion_transition": "zoom_fade",
                "beats": [{"beat_id": "outro_b1", "text": "Closing call-to-action narration."}],
            },
        ],
    }


def get_loom_agent_instructions(
    job_id: str,
    submit_plan_url: str,
    handoff_mode: str = "initial",
    polish_round: int = 0,
    polish_feedback: str = "",
    has_script_context: bool = False,
    script_source_name: str = "",
) -> str:
    src_lbl = str(script_source_name or "Script.xlsx").strip()
    script_clause = (
        f" KNOWLEDGE BASE CONTEXT ATTACHED ({src_lbl}): Read `script_context.formatted_context` FIRST so you know the exact product concept, architecture terms, real system names (e.g. SYS-01..SYS-05), key metrics for `stat_cards`, and authentic CTA—never invent facts that contradict {src_lbl}, while keeping every spoken beat strictly synced to what is actually visible on screen!"
        if has_script_context
        else ""
    )
    quality_rules = (
        "QUALITY & MOTION GRAPHICS GUARDRAILS (CRITICAL): "
        "(a) NEVER let a clip's src_start..src_end bleed into unintended tab switches, AI Studio chat windows, OS file dialogs, or blank loading screens—verify BOTH start and end frames against the raw keyframes. "
        "(b) NEVER cut off important UI columns/buttons with aggressive zoom: keep wide dashboards/tables at z0=1.0, z1=1.03..1.08 centered (fx=0.50, fy=0.50); only zoom >1.12 on small centered modals. "
        "(c) Blur or crop out distracting floating extension popups (such as IDM 'Download audio from this page' bars in the bottom-left), browser bookmarks/address bars, and ALL visible PII (emails, phone numbers, API keys, private tabs). "
        "(d) Ensure every chapter's narration matches what is ACTUALLY visible on screen during that exact clip window; keep `l3_position: 'bottom_left'` on centered modals so lower thirds never collide with modal headers, and keep intro narration crisp (6-8 seconds). "
        "(e) ELEVATE THE DEMO WITH BUILT-IN ZERO-API MOTION GRAPHICS: add 1-2 purposeful `callouts` (`spotlight`, `box`, `arrow`, or `click` in original source pixel coords from the 100px cyan ruler—read `{x, y, w, h}` tightly around the target element excluding modal scrollbars at the exact `start_u` keyframe or pass `\"anchor_src_t\"` explicitly so the dual-strip scroll tracker locks pixel-tight when modals scroll!), 1 punchy `stat_cards` metric card (e.g. `{\"value\": \"24/7\", \"label\": \"AUTO SYNC\", \"accent\": \"emerald\", \"position\": \"top_right\"}`) on highlight chapters, and varied `motion_transition` (`zoom_fade`, `slide_left`, `slide_up`). Top Chapter Step Progress Bar + Live Voiceover Audio Waveform + Living Studio Backdrop render automatically!"
    )
    if str(handoff_mode or "").strip().lower() == "polish":
        fb_clause = f" USER POLISH NOTES: '{polish_feedback}'." if str(polish_feedback or "").strip() else ""
        return (
            f"You are running POST-RENDER POLISH ROUND #{max(1, int(polish_round or 1))} for GlennBot Loom Studio Job '{job_id}'.{fb_clause}{script_clause} "
            "1) FIRST inspect `rendered_audit_sheet_urls` and `rendered_audit_frame_urls` (extracted directly from the finished 1080p edited video) alongside `previous_edit_plan`. "
            "2) List every visual/editorial flaw you spot in the rendered output: wrong clip/tab bleed (e.g. showing AI Studio or blank screens instead of the narrated feature), clipped sidebars/buttons from bad crop or over-zoom, visible extension popups (like 'Download audio from this page'), missed PII blurs, or narration/visual mismatch. "
            "3) Inspect the original raw video `contact_sheet_urls` and `keyframe_urls` (100px cyan pixel rulers) to find exact clean replacement timestamps (`src_start`/`src_end`), tighter blur boxes, balanced `crop_presets` / `zoom`, and crisp `callouts` / `stat_cards` motion graphics. "
            f"4) {quality_rules} "
            f"5) POST your refined `edit_plan` JSON ({{\"edit_plan\": {{...}}}}) to {submit_plan_url} so GlennBot's Pure JSON workflow re-renders the polished 1080p video."
        )
    return (
        f"You are directing GlennBot Loom Studio Job '{job_id}'.{script_clause} "
        "1) Inspect `script_context` (if provided) together with the extracted pixel-grid keyframe images (`contact_sheet_urls` + `keyframe_urls`, each with 100px cyan X/Y rulers in original source pixels and timestamp labels). "
        "2) Detect ALL visible PII/sensitive regions (emails, phone numbers, API keys, passwords, private URLs) and floating extension popups, mapping exact BlurBox {x, y, w, h, start_src_t, end_src_t} coordinates in original source pixels. "
        "3) Author a tight, punchy studio edit_plan.json with an intro chapter, 2-5 demo chapters with concept-grounded narration beats, micro-clips (src_start -> src_end), balanced zooms, lower thirds, UI callouts (`spotlight`/`box`/`arrow`/`click`), animated `stat_cards`, and an outro chapter. "
        f"4) {quality_rules} "
        f"5) POST your edit_plan JSON payload ({{\"edit_plan\": {{...}}}}) directly to {submit_plan_url}. "
        "Zero .py files are needed—GlennBot's Pure JSON workflow and shared loom_engine.py will handle QA previews, 1080p rendering, post-render audit, and saving final outputs straight into the Admin Files Modal."
    )
