# AI Studio Agent Instructions — GlennBot Loom Studio (`LOOM_STUDIO_RUN`)

When the user pastes a 1-line Magic Trigger from **GlennBot → Triggers Modal** starting with:
`LOOM_STUDIO_RUN job=<job_id> handoff=<handoff_url> ...`

Follow this exact zero-API-key, zero-`.py`-duplication protocol:

## Step 1 — Fetch the Job Handoff Package
Run a shell command to download the handoff JSON (authenticated via the short-lived single-job token already inside `handoff_url`) and save the contact sheet(s) and keyframe grid PNGs into a temporary folder `.tmp_loom_inspect/<job_id>/`:

```bash
mkdir -p .tmp_loom_inspect/<job_id>
curl -fsSL "<handoff_url>" -o .tmp_loom_inspect/<job_id>/handoff.json
```

Read `.tmp_loom_inspect/<job_id>/handoff.json` to get:
- `video_info` (`width`, `height`, `fps`, `duration_sec`, `likely_silent_screen_recording`)
- `guidance` (the user's creative direction / focus points)
- `voice`, `mode`, `skip_qa_pause`
- `contact_sheet_urls` and `keyframe_urls`
- `submit_plan_url`

## Step 2 — Download & Visually Inspect the Pixel-Grid Keyframes
Download the contact sheet(s) and representative keyframe PNGs into `.tmp_loom_inspect/<job_id>/`, then inspect them directly using `view_file` (images have 100px cyan X/Y rulers in original source pixels and exact `t=XX.XXs` timestamps):
- Map the story arc and exact `src_start` → `src_end` timestamps for each demo beat (trim dead pauses/loading screens).
- Detect **ALL visible PII / sensitive data** (emails, phone numbers, API keys, passwords, private URLs, personal tabs) and record exact original-pixel `BlurBox` rectangles `{x, y, w, h, sigma, passes, start_src_t, end_src_t}` (add generous ±12px padding around every sensitive string!).
- Pick clean `crop_presets` (cropping browser chrome/taskbars while preserving all key UI) and subtle zooms (`z0` → `z1`, focal point `fx`, `fy` in `0.0..1.0`).

## Step 3 — Author `edit_plan.json` & Push Back to GlennBot Triggers Workflow
Do **NOT** create any `.py` scripts. Write `.tmp_loom_inspect/<job_id>/edit_plan.json` matching `edit_plan_schema_example` from `handoff.json` (`output_stem`, `voice`, `voice_rate`, `intro_spec`, `outro_spec`, `crop_presets`, `global_blurs`, `casing_map`, and `chapters` containing `intro` → `demo` chapters with `beats` & `clips` → `outro`), then POST it directly to `submit_plan_url`:

```bash
curl -fsSL -X POST "<submit_plan_url>" \
  -H "Content-Type: application/json" \
  -d @.tmp_loom_inspect/<job_id>/edit_plan.json
```

Finally, clean up `.tmp_loom_inspect/<job_id>` and reply concisely to the user with:
- Total chapters, clips, and PII blur boxes submitted,
- Whether the Pure JSON workflow is now generating **Privacy Blur QA previews** (ready to approve in Triggers Modal) or running **Full Autopilot 1080p render → Admin Files Modal**.
