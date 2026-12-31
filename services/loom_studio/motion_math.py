"""Pure-Python motion graphics math helpers for GlennBot Loom Studio.

Zero external dependencies (stdlib only) so both loom_engine.py and lightweight
unit tests (even in environments without OpenCV/NumPy) share identical math for:
- Spring / cubic / cosine easing curves
- Sub-pixel source-to-1080p-canvas coordinate projection under live zoom/pan
- Animated numeric stat-card counter interpolation ("85% Faster" -> "0%..85%")
- Callout lifecycle envelopes & reactive 16-bar voiceover equalizer heights
"""

from __future__ import annotations

import math
import re
from typing import List, Tuple


_NUM_TOKEN_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")


def ease_cosine(u: float) -> float:
    u = max(0.0, min(1.0, float(u)))
    return 0.5 - 0.5 * math.cos(math.pi * u)


def ease_out_cubic(u: float) -> float:
    u = max(0.0, min(1.0, float(u)))
    return 1.0 - (1.0 - u) ** 3


def ease_out_back(u: float, overshoot: float = 1.45) -> float:
    """Spring-overshoot ease-out curve for crisp SaaS UI cards and lower thirds."""
    u = max(0.0, min(1.0, float(u)))
    c1 = float(overshoot)
    c3 = c1 + 1.0
    t = u - 1.0
    return 1.0 + c3 * (t ** 3) + c1 * (t ** 2)


def compute_zoom_factor(
    z0: float,
    z1: float,
    mode: str,
    z_mid: float,
    u: float,
) -> float:
    u = max(0.0, min(1.0, float(u)))
    if mode == "late_ease":
        return z0 if u < 0.35 else z0 + (z1 - z0) * ease_cosine((u - 0.35) / 0.65)
    if mode == "zoom_and_ease_back":
        if u < 0.45:
            return z0 + (z_mid - z0) * ease_cosine(u / 0.45)
        if u < 0.72:
            return z_mid
        return z_mid + (z1 - z_mid) * ease_cosine((u - 0.72) / 0.28)
    return z0 + (z1 - z0) * ease_cosine(u)


def project_source_rect_to_canvas(
    x: float,
    y: float,
    w: float,
    h: float,
    src_x: float,
    src_y: float,
    src_w: float,
    src_h: float,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
    zoom: float = 1.0,
    fx: float = 0.5,
    fy: float = 0.5,
) -> Tuple[float, float, float, float]:
    """Maps a rectangle in ORIGINAL source video pixels onto 1920x1080 canvas coordinates.

    Matches loom_engine.subpixel_zoom_crop() + CropPreset exactly so spotlights,
    focus boxes, pointer arrows, and click ripples stay pixel-locked during zoom/pan.
    """
    sw = max(1.0, float(src_w))
    sh = max(1.0, float(src_h))
    z = max(1.0, float(zoom))
    view_w = sw / z
    view_h = sh / z
    vx0 = max(0.0, min(sw - view_w, float(fx) * sw - view_w * 0.5))
    vy0 = max(0.0, min(sh - view_h, float(fy) * sh - view_h * 0.5))
    sx = float(box_w) / view_w
    sy = float(box_h) / view_h

    cx = float(box_x) + ((float(x) - float(src_x)) - vx0) * sx
    cy = float(box_y) + ((float(y) - float(src_y)) - vy0) * sy
    cw = max(2.0, float(w) * sx)
    ch = max(2.0, float(h) * sy)
    return (cx, cy, cw, ch)


def compute_callout_envelope(
    u: float,
    start_u: float,
    end_u: float,
    fade_u: float = 0.08,
) -> Tuple[bool, float, float]:
    """Computes (is_active, local_progress, opacity) for a callout/card window."""
    u = max(0.0, min(1.0, float(u)))
    s = max(0.0, min(0.98, float(start_u)))
    e = max(s + 0.02, min(1.0, float(end_u)))
    if u < s or u > e:
        return (False, 0.0, 0.0)
    span = max(0.02, e - s)
    local_p = (u - s) / span
    eff_fade = min(float(fade_u), span * 0.35)
    if eff_fade <= 1e-4:
        return (True, local_p, 1.0)
    if u - s < eff_fade:
        op = ease_out_cubic((u - s) / eff_fade)
    elif e - u < eff_fade:
        op = ease_out_cubic((e - u) / eff_fade)
    else:
        op = 1.0
    return (True, local_p, max(0.0, min(1.0, op)))


def interpolate_stat_value(value_str: str, progress: float) -> str:
    """Animates the first numeric figure in a stat string from 0 -> target value.

    Examples:
        interpolate_stat_value("85% Faster", 0.5)  -> "43% Faster"
        interpolate_stat_value("$1,200+", 1.0)     -> "$1,200+"
        interpolate_stat_value("3.2x ROI", 0.5)    -> "1.6x ROI"
        interpolate_stat_value("24/7 Live", 0.5)   -> "12/7 Live"
        interpolate_stat_value("AUTO", 0.5)        -> "AUTO"
    """
    text = str(value_str or "")
    p = ease_out_cubic(max(0.0, min(1.0, float(progress))))
    if p >= 0.999:
        return text
    match = _NUM_TOKEN_RE.search(text)
    if not match:
        return text
    int_part, frac_part = match.group(1), match.group(2)
    has_commas = "," in int_part
    raw_num = float(int_part.replace(",", "") + (f".{frac_part}" if frac_part is not None else ""))
    cur_val = raw_num * p
    if frac_part is not None:
        dec_places = len(frac_part)
        formatted = f"{cur_val:,.{dec_places}f}" if has_commas else f"{cur_val:.{dec_places}f}"
    else:
        iv = int(round(cur_val))
        formatted = f"{iv:,}" if has_commas else str(iv)
    return text[: match.start()] + formatted + text[match.end() :]


def compute_waveform_bars(rms_val: float, frame_idx: int, num_bars: int = 16) -> List[float]:
    """Computes smooth symmetrical audio equalizer bar heights (0.10..1.0) from VO RMS."""
    n = max(4, int(num_bars))
    level = max(0.0, min(1.0, float(rms_val)))
    # Non-linear voice boost so speech fills bars expressively while silence idles softly
    voiced = math.pow(level, 0.62)
    t = float(frame_idx) / 30.0
    mid = (n - 1) * 0.5
    heights: List[float] = []
    for i in range(n):
        dist = abs(i - mid) / max(1.0, mid)
        bell = 1.0 - 0.55 * (dist ** 1.45)
        wave1 = 0.5 + 0.5 * math.sin(t * 11.5 + i * 0.85)
        wave2 = 0.5 + 0.5 * math.cos(t * 7.2 - i * 1.25)
        harmonic = 0.42 + 0.58 * (0.62 * wave1 + 0.38 * wave2)
        idle = 0.10 + 0.05 * math.sin(t * 3.1 + i * 0.6)
        h = idle + voiced * bell * harmonic * 0.90
        heights.append(round(max(0.09, min(1.0, h)), 4))
    return heights
