# AI Studio Agent Instructions — GlennBot Loom Studio (`LOOM_STUDIO_RUN` & `LOOM_STUDIO_POLISH`)

When the user pastes a 1-line Magic Trigger from **GlennBot → Triggers Modal** starting with either:
- **Initial Directing**: `LOOM_STUDIO_RUN job=<job_id> handoff=<handoff_url> ...`
- **Post-Render Polishing**: `LOOM_STUDIO_POLISH job=<job_id> round=<N> handoff=<handoff_url> ...`

Follow this exact zero-API-key, zero-`.py`-duplication protocol:

## Step 1 — Fetch the Job Handoff Package
Download the handoff JSON (authenticated via the short-lived single-job token inside `handoff_url`) into a temporary folder `.tmp_loom_inspect/<job_id>/`:

```bash
mkdir -p .tmp_loom_inspect/<job_id>
curl -fsSL "<handoff_url>" -o .tmp_loom_inspect/<job_id>/handoff.json
```

Read `.tmp_loom_inspect/<job_id>/handoff.json` to get:
- `handoff_mode` (`"initial"` or `"polish"`), `polish_round`, `polish_feedback`
- `video_info` (`width`, `height`, `fps`, `duration_sec`, `likely_silent_screen_recording`)
- `guidance`, `voice`, `mode`, `skip_qa_pause`
- `script_context` *(when `Script.xlsx` or another Knowledge Base workbook is attached — read `script_context.formatted_context` FIRST to ground your narration, exact product/system names, architecture terms, `stat_cards`, and CTA in GlennBot's real positioning while staying strictly synced to what is visible on screen!)*
- `contact_sheet_urls` & `keyframe_urls` (original raw video pixel-grid keyframes with 100px cyan X/Y rulers)
- `rendered_audit_sheet_urls` & `rendered_audit_frame_urls` *(present in Polish Mode — extracted directly from the finished 1080p edited video!)*
- `previous_edit_plan` *(present in Polish Mode — exact `edit_plan.json` used to render the previous pass!)*
- `submit_plan_url`

## Step 2 — Visually Inspect & Audit

### If `handoff_mode == "polish"` (`LOOM_STUDIO_POLISH`):
1. Download `rendered_audit_sheet_urls` (4×4 overview of the finished 1080p video) and any flagged `rendered_audit_frame_urls`, then inspect them with `view_file` alongside `previous_edit_plan` and `polish_feedback`.
2. Explicitly audit the rendered video for:
   - **Wrong clip / tab bleed**: e.g., showing AI Studio chat, OS File Explorer, or blank loading screens instead of the actual live feature being narrated.
   - **Cut-off / off-center UI**: aggressive zoom or tight crop slicing off left sidebars, right action buttons, or table columns.
   - **Floating extension popups**: e.g., IDM `"Download audio from this page"` bar at bottom-left, bookmarks bar, or browser chrome.
   - **Missed PII blurs** or **lower-third banners covering important bottom UI** (like upload progress bars).
3. Download the needed raw video `contact_sheet_urls` / `keyframe_urls` to pick exact replacement `src_start`/`src_end` timestamps, cleaner crops, and blur rectangles.

### If `handoff_mode == "initial"` (`LOOM_STUDIO_RUN`):
Download `contact_sheet_urls` and representative `keyframe_urls` into `.tmp_loom_inspect/<job_id>/` and inspect them with `view_file`.

## Strict Quality Guardrails (BOTH Initial & Polish Passes)
1. **Zero Tab-Switch Bleed**: Verify BOTH `src_start` and `src_end` frames for every clip so a clip NEVER spills into AI Studio chat, blank pages, or file pickers.
2. **No Clipped Dashboards**: For wide composers/tables, keep `zoom` subtle and centered (`z0: 1.0`, `z1: 1.03..1.08`, `fx: 0.50`, `fy: 0.50`). Only zoom `> 1.12` on small centered modals.
3. **Hide Distractions & All PII**: Blur or crop out floating extension bars (like IDM `"Download audio from this page"` at bottom-left), browser address bars, emails, phone numbers, API keys, and private tabs (add generous ±12px padding).
4. **Visual-Narration Alignment & Zero Text Collision**: Every spoken beat must describe what is ACTUALLY visible on screen during those exact timestamps. Keep `"l3_position": "bottom_left"` for centered modals (so it sits cleanly in dark margin and never overlaps modal headers), and keep intro narration concise (~6–8 seconds).

## Built-In Zero-API-Key Motion Graphics Kit (Use Actively!)
The shared `loom_engine.py` renders **100% offline procedural motion graphics** driven directly from `edit_plan.json`:
- **Automatic Studio Polish** (enabled by default via `"motion_graphics": {"show_step_bar": true, "show_audio_waveform": true, "living_backdrop": true}`):
  - **Top Chapter Step Progress Bar**: auto-tracks every demo chapter (`01 ... 02 ... 03 ...`) in the top studio margin.
  - **Live Voiceover Audio Waveform Equalizer**: 16-bar reactive neon equalizer synced to real voiceover audio in the bottom-right margin.
  - **Living Studio Backdrop & Spring Lower Thirds**: animated specular border sheen + spring-overshoot lower thirds.
- **UI Callouts (`clip.callouts[]`)** — coordinates `{x, y, w, h}` are in **original source pixels** (read directly off the 100px cyan ruler tightly around the target UI element — excluding outer modal scrollbars — at the keyframe matching `start_u`, or pass `"anchor_src_t"` explicitly!) and automatically track through crop, subpixel zoom, **AND live modal/page scrolling** (`"track_scroll": true` by default — v2 inset-interior dual-strip frame-to-frame optical tracking ignores scrollbars/borders, follows every mouse-wheel scroll immediately with zero lag, and fades out cleanly once scrolled off-screen; optionally set `"end_x"`/`"end_y"` for manual keyframe glide or `"track_scroll": false` for pinned screen overlays):
  - `"kind": "spotlight"` — dims surrounding UI and spotlights the target card/panel with corner brackets + optional `"label"`.
  - `"kind": "box"` — pulsing neon highlight frame with corner brackets + optional `"label"`.
  - `"kind": "arrow"` — animated gliding pointer arrow pointing straight at a button/field + attached label pill.
  - `"kind": "click"` — expanding dual concentric ripple rings for clicks & triggers.
  - Supports `"start_u"` / `"end_u"` (`0.0..1.0` within the clip), optional `"anchor_src_t"` (source timestamp where `{x,y,w,h}` was measured), and `"color"` (`"cyan"`, `"emerald"`, `"amber"`, `"violet"`, or `[R,G,B]`).
- **Animated Stat Cards (`chapter.stat_cards[]` or `clip.stat_cards[]`)**:
  - Glassmorphic metric cards with spring pop-in, automatic numeric count-up (`"85%"`, `"3.2x"`, `"24/7"`, `"$12,500"`), and **automatic corner collision avoidance** (never overlaps active callouts or their label pills!), e.g. `{"value": "85%", "label": "FASTER FOLLOW-UP", "accent": "emerald", "position": "top_right", "start_u": 0.15, "end_u": 0.85}`.
- **Chapter Motion Transitions (`chapter.motion_transition`)**:
  - `"zoom_fade"` (default), `"slide_left"`, `"slide_up"`, or `"fade"`.

## Step 3 — Author / Refine `edit_plan.json` & Push Back
Do **NOT** create any `.py` scripts. Write `.tmp_loom_inspect/<job_id>/edit_plan.json` matching `edit_plan_schema_example` (in Polish Mode, start from `previous_edit_plan` and patch every flaw you found), then POST it to `submit_plan_url`:

```bash
curl -fsSL -X POST "<submit_plan_url>" \
  -H "Content-Type: application/json" \
  -d @.tmp_loom_inspect/<job_id>/edit_plan.json
```

Finally, clean up `.tmp_loom_inspect/<job_id>` and reply concisely with:
- What flaws were spotted and fixed (in Polish Mode) or total chapters, clips, callouts/stat cards, and PII blurs submitted,
- Confirmation that the Pure JSON workflow is now generating QA previews or rendering the polished 1080p video → Admin Files Modal.
