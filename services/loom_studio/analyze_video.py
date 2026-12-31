#!/usr/bin/env python3
"""
Autonomous Raw Loom Video Inspector & Pixel-Grid Keyframe Sampler.

Inspects the raw video placed inside <project_dir>/01_raw_video/, probes stream
metadata and audio presence via FFprobe/FFmpeg, exports pixel-grid annotated
frames into 05_working_files/inspect/ for exact crop & privacy-blur mapping,
and writes 04_captions_and_plan/video_info.json.

Usage:
  python 03_scripts/analyze_video.py --project-dir "/path/to/My_Loom_Demo" --interval 2.5
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import cv2
import numpy as np

try:
    from studio_bridge import StudioLogger
except Exception:
    StudioLogger = None  # type: ignore[assignment]

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def find_raw_video(raw_dir: Path, explicit_file: Optional[str] = None) -> Path:
    if explicit_file:
        p = Path(explicit_file)
        if not p.is_absolute():
            p = raw_dir / explicit_file
        if not p.exists():
            raise FileNotFoundError(f"Raw video not found: {p}")
        return p

    candidates = sorted(
        [p for p in raw_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No video files found in {raw_dir}. Drop your raw Loom recording there first.")
    return candidates[0]


def probe_video(video_path: Path) -> Dict:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(res.stdout)
    v_stream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    if v_stream is None:
        raise RuntimeError(f"No video stream found in {video_path}")

    fps_parts = str(v_stream.get("r_frame_rate", "30/1")).split("/")
    fps = float(fps_parts[0]) / float(fps_parts[1]) if len(fps_parts) == 2 and float(fps_parts[1]) != 0 else 30.0
    dur = float(info["format"].get("duration", v_stream.get("duration", 0.0)))

    audio_stats: Dict[str, Optional[float]] = {"has_audio_stream": a_stream is not None, "mean_volume_db": None, "max_volume_db": None}
    if a_stream is not None:
        vd = subprocess.run(
            ["ffmpeg", "-i", str(video_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        m_mean = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vd.stderr)
        m_max = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vd.stderr)
        if m_mean:
            audio_stats["mean_volume_db"] = float(m_mean.group(1))
        if m_max:
            audio_stats["max_volume_db"] = float(m_max.group(1))

    is_silent = (
        (not audio_stats["has_audio_stream"])
        or (audio_stats["mean_volume_db"] is not None and audio_stats["mean_volume_db"] <= -55.0)
    )

    return {
        "filename": video_path.name,
        "width": int(v_stream["width"]),
        "height": int(v_stream["height"]),
        "fps": round(fps, 3),
        "codec": v_stream.get("codec_name"),
        "duration_sec": round(dur, 3),
        "size_mb": round(video_path.stat().st_size / (1024 * 1024), 2),
        "audio": audio_stats,
        "likely_silent_screen_recording": is_silent,
    }


def draw_pixel_grid(frame_bgr: np.ndarray, timestamp_sec: float, grid_step: int = 100) -> np.ndarray:
    """Overlay crisp 100px coordinate rulers in original source pixels for exact crop/blur mapping."""
    out = frame_bgr.copy()
    h, w = out.shape[:2]

    for x in range(grid_step, w, grid_step):
        cv2.line(out, (x, 0), (x, h), (0, 220, 255), 1)
        cv2.putText(out, str(x), (x + 3, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 240, 255), 1, cv2.LINE_AA)
    for y in range(grid_step, h, grid_step):
        cv2.line(out, (0, y), (w, y), (0, 220, 255), 1)
        cv2.putText(out, str(y), (4, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 240, 255), 1, cv2.LINE_AA)

    lbl = f"t={timestamp_sec:06.2f}s ({int(timestamp_sec // 60):02d}:{timestamp_sec % 60:05.2f})"
    cv2.rectangle(out, (8, h - 34), (245, h - 8), (5, 11, 20), -1)
    cv2.putText(out, lbl, (14, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 240, 255), 1, cv2.LINE_AA)
    return out


def sample_keyframes(video_path: Path, inspect_dir: Path, interval_sec: float = 2.5, max_grid_frames: int = 80) -> List[str]:
    inspect_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total_frames / fps

    step = max(interval_sec, duration / max_grid_frames) if duration > 0 else interval_sec
    timestamps = []
    t = 0.5
    while t < max(0.6, duration - 0.1):
        timestamps.append(t)
        t += step

    saved_files: List[str] = []
    tiles: List[np.ndarray] = []

    for idx, ts in enumerate(timestamps, start=1):
        fi = max(0, min(total_frames - 1, int(round(ts * fps))))
        cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue

        grid_frame = draw_pixel_grid(frame, ts)
        fname = f"frame_{idx:03d}_{ts:06.2f}s.png"
        cv2.imwrite(str(inspect_dir / fname), grid_frame)
        saved_files.append(fname)

        tile = cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA)
        lbl = f"{int(ts // 60):02d}:{ts % 60:04.1f} ({ts:.1f}s)"
        cv2.rectangle(tile, (6, 6), (170, 30), (5, 11, 20), -1)
        cv2.putText(tile, lbl, (12, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 240, 255), 1, cv2.LINE_AA)
        tiles.append(tile)

    cap.release()

    per_sheet = 25
    for s_idx in range(0, len(tiles), per_sheet):
        batch = tiles[s_idx : s_idx + per_sheet]
        sheet = np.full((270 * 5, 480 * 5, 3), (5, 11, 20), dtype=np.uint8)
        for ti, tile in enumerate(batch):
            r, c = divmod(ti, 5)
            sheet[r * 270 : (r + 1) * 270, c * 480 : (c + 1) * 480] = tile
        cv2.imwrite(str(inspect_dir / f"inspect_sheet_{s_idx // per_sheet + 1}.png"), sheet)

    return saved_files


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe raw Loom video and extract pixel-grid keyframes.")
    parser.add_argument("--project-dir", required=True, help="Local Loom video project root folder.")
    parser.add_argument("--video", default=None, help="Optional filename inside 01_raw_video/.")
    parser.add_argument("--interval", type=float, default=2.5, help="Keyframe sampling interval in seconds.")
    args = parser.parse_args()

    project_dir = Path(args.project_dir).resolve()
    s_log = StudioLogger(project_dir, source="Analyze") if StudioLogger is not None else None
    if s_log:
        s_log.set_stage("analyze", 16, "Probing raw Loom video stream & audio levels...")

    raw_video = find_raw_video(project_dir / "01_raw_video", args.video)
    inspect_dir = project_dir / "05_working_files" / "inspect"
    plan_dir = project_dir / "04_captions_and_plan"
    plan_dir.mkdir(parents=True, exist_ok=True)

    meta = probe_video(raw_video)
    if s_log:
        s_log.update_state(stage="analyze", progress=22, status_text=f"Sampling pixel-grid frames from {raw_video.name}...")
        s_log.log(
            f"Detected {raw_video.name}: {meta['width']}x{meta['height']} @ {meta['fps']}fps, "
            f"{meta['duration_sec']:.1f}s ({meta['size_mb']} MB), silent={meta['likely_silent_screen_recording']}",
            level="info",
        )

    frames = sample_keyframes(raw_video, inspect_dir, interval_sec=args.interval)
    meta["sampled_frame_count"] = len(frames)

    info_json = plan_dir / "video_info.json"
    info_json.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if s_log:
        s_log.set_stage("analyze", 30, f"Analysis complete: {len(frames)} pixel-grid frames ready for storyboard & blur mapping.", level="success")

    print(f"Analyzed: {raw_video.name}")
    print(f"  Resolution : {meta['width']}x{meta['height']} @ {meta['fps']} fps ({meta['codec']})")
    print(f"  Duration   : {meta['duration_sec']:.2f}s ({int(meta['duration_sec']//60)}:{meta['duration_sec']%60:05.2f}) | {meta['size_mb']} MB")
    print(f"  Audio      : has_stream={meta['audio']['has_audio_stream']}, mean={meta['audio']['mean_volume_db']} dB, max={meta['audio']['max_volume_db']} dB")
    print(f"  Silent demo: {meta['likely_silent_screen_recording']}")
    print(f"  Saved      : {len(frames)} pixel-grid frames + contact sheets -> {inspect_dir}")
    print(f"  Metadata   : {info_json}")


if __name__ == "__main__":
    main()
