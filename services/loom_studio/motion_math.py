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


def step_scroll_tracker(
    cur_x: float,
    cur_y: float,
    best_x: float,
    best_y: float,
    score_best: float,
    score_stay: float,
    lost_frames: int,
    vis_mult: float,
    min_score: float = 0.56,
    lost_score: float = 0.40,
    stay_hysteresis: float = 0.035,
    deadzone_px: float = 3.0,
    snap_jump_px: float = 18.0,
    lost_patience: int = 4,
) -> Tuple[float, float, int, float]:
    """Updates callout scroll-tracked (x, y), lost counter, and visibility multiplier.

    Pure-Python hysteresis & smoothing filter used by CalloutScrollTracker so
    highlight boxes stay rock-steady during static typing/hovering, snap cleanly
    on mouse-wheel scrolls, and fade out gracefully if the target scrolls off-screen.
    """
    dx = float(best_x) - float(cur_x)
    dy = float(best_y) - float(cur_y)
    dist = math.hypot(dx, dy)

    if score_best < lost_score:
        new_lost = int(lost_frames) + 1
        if new_lost >= lost_patience:
            new_vis = max(0.0, float(vis_mult) - 0.18)
        else:
            new_vis = float(vis_mult)
        return (float(cur_x), float(cur_y), new_lost, round(new_vis, 4))

    # Good or acceptable match: restore visibility smoothly
    new_lost = 0 if score_best >= min_score else max(0, int(lost_frames) - 1)
    new_vis = min(1.0, float(vis_mult) + 0.25) if score_best >= min_score else float(vis_mult)

    if score_best < min_score:
        return (float(cur_x), float(cur_y), new_lost, round(new_vis, 4))

    # Anti-jitter lock: ignore tiny sub-3px noise or weak improvements over current lock
    if dist < deadzone_px:
        return (float(cur_x), float(cur_y), new_lost, round(new_vis, 4))
    if score_stay >= 0.62 and score_best < score_stay + stay_hysteresis:
        return (float(cur_x), float(cur_y), new_lost, round(new_vis, 4))

    # Track genuine scroll: rapid blend on wheel-notch jumps, smooth glide otherwise
    blend = 0.85 if dist >= snap_jump_px else 0.55
    nx = float(cur_x) + dx * blend
    ny = float(cur_y) + dy * blend
    return (nx, ny, new_lost, round(new_vis, 4))


def resolve_frame_scroll_delta(
    candidates: List[Tuple[float, float, float, float]],
    lost_frames: int,
    vis_mult: float,
    min_score: float = 0.70,
    single_strip_min_score: float = 0.76,
    stay_margin: float = 0.045,
    stay_lock_score: float = 0.91,
    lost_score: float = 0.38,
    min_move_px: float = 2.0,
    lost_patience: int = 4,
) -> Tuple[float, float, int, float]:
    """Resolves frame-to-frame scroll (dx, dy) from 1-2 inset interior strip matches.

    Each candidate is `(best_dx, best_dy, score_best, score_stay)` in source pixels.
    Designed specifically for dark-mode scrolling UIs/modals:
    - Ignores static borders/scrollbars (excluded by caller's horizontal inset)
    - Applies 1.0x immediate delta on genuine scroll frames (zero exponential lag/undershoot)
    - Stays 100% locked (0, 0) during typing, mouse hover, or micro-noise
    - Fades out smoothly (`vis_mult -> 0`) if the target UI disappears/switches away
    """
    if not candidates:
        return (0.0, 0.0, int(lost_frames), float(vis_mult))

    max_best = max(float(c[2]) for c in candidates)
    if max_best < lost_score:
        new_lost = int(lost_frames) + 1
        new_vis = max(0.0, float(vis_mult) - 0.20) if new_lost >= lost_patience else float(vis_mult)
        return (0.0, 0.0, new_lost, round(new_vis, 4))

    new_lost = 0 if max_best >= min_score else max(0, int(lost_frames) - 1)
    new_vis = min(1.0, float(vis_mult) + 0.25) if max_best >= min_score else float(vis_mult)

    # Filter strips that clearly moved vs staying still
    movers: List[Tuple[float, float, float, float]] = []
    for dx, dy, s_best, s_stay in candidates:
        if float(s_stay) >= stay_lock_score:
            continue
        if float(s_best) < min_score:
            continue
        if float(s_best) < float(s_stay) + stay_margin:
            continue
        if abs(float(dy)) < min_move_px and abs(float(dx)) < min_move_px:
            continue
        movers.append((float(dx), float(dy), float(s_best), float(s_stay)))

    if not movers:
        return (0.0, 0.0, new_lost, round(new_vis, 4))

    if len(movers) >= 2:
        # Both upper and lower interior strips detected a scroll: check consensus
        m0, m1 = movers[0], movers[1]
        if abs(m0[1] - m1[1]) <= 14.0:
            # Strong consensus — pick weighted blend favoring higher confidence
            w0 = max(0.01, m0[2] - m0[3])
            w1 = max(0.01, m1[2] - m1[3])
            dx_out = (m0[0] * w0 + m1[0] * w1) / (w0 + w1)
            dy_out = (m0[1] * w0 + m1[1] * w1) / (w0 + w1)
            return (round(dx_out, 2), round(dy_out, 2), new_lost, round(new_vis, 4))

    # Single strong strip (e.g. other half was clipped at top/bottom edge of modal)
    best_m = max(movers, key=lambda m: (m[2] - m[3], m[2]))
    if len(candidates) == 1 or (best_m[2] >= single_strip_min_score and (best_m[2] - best_m[3]) >= stay_margin + 0.025):
        return (round(best_m[0], 2), round(best_m[1], 2), new_lost, round(new_vis, 4))

    return (0.0, 0.0, new_lost, round(new_vis, 4))


def _rect_intersection_area(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    iw = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    ih = max(0.0, min(ay1, by1) - max(ay0, by0))
    return iw * ih


def pick_non_overlapping_corner(
    preferred: str,
    box_x: int,
    box_y: int,
    box_w: int,
    box_h: int,
    card_w: int,
    card_h: int,
    occupied_rects: List[Tuple[float, float, float, float]],
    pad: int = 18,
) -> str:
    """Chooses the preferred stat-card corner unless it overlaps a callout/label rect."""
    pref = str(preferred or "top_right").strip().lower()
    if pref not in ("top_right", "top_left", "bottom_right", "bottom_left"):
        pref = "top_right"
    if not occupied_rects:
        return pref

    # Candidate rectangles on the 1920x1080 canvas matching StatCardOverlay.blit_cards
    corner_rects = {
        "top_right": (
            float(box_x + box_w - card_w - 14 - pad),
            float(box_y + 76 - pad),
            float(box_x + box_w - 14 + pad),
            float(box_y + 76 + card_h + pad),
        ),
        "bottom_left": (
            float(box_x + 22 - pad),
            float(box_y + box_h - card_h - 14 - pad),
            float(box_x + 22 + card_w + pad),
            float(box_y + box_h - 14 + pad),
        ),
        "top_left": (
            float(box_x + 22 - pad),
            float(box_y + 22 - pad),
            float(box_x + 22 + card_w + pad),
            float(box_y + 22 + card_h + pad),
        ),
        "bottom_right": (
            float(box_x + box_w - card_w - 14 - pad),
            float(box_y + box_h - card_h - 14 - pad),
            float(box_x + box_w - 14 + pad),
            float(box_y + box_h - 14 + pad),
        ),
    }

    fallback_order = {
        "top_right": ("top_right", "bottom_left", "bottom_right", "top_left"),
        "top_left": ("top_left", "bottom_right", "bottom_left", "top_right"),
        "bottom_right": ("bottom_right", "bottom_left", "top_right", "top_left"),
        "bottom_left": ("bottom_left", "bottom_right", "top_right", "top_left"),
    }[pref]

    best_corner = pref
    best_overlap = float("inf")
    for c in fallback_order:
        crect = corner_rects[c]
        ov = sum(_rect_intersection_area(crect, occ) for occ in occupied_rects)
        if ov <= 1.0:
            return c
        if ov < best_overlap:
            best_overlap = ov
            best_corner = c
    return best_corner

