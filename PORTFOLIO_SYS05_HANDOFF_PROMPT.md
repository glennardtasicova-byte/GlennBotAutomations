# Portfolio SYS-05 Handoff Prompt — VAPI AI Voice Receptionist & Live Appointment Booking

> **How to use:** Open your **Portfolio Website** project (`https://github.com/glennardtasicova-byte/Glennard-Tasico`, live at `https://glennard-tasico.2.29.196.54.sslip.io/`) in AI Studio and paste everything below **"COPY-PASTE PROMPT FOR PORTFOLIO REPO"**.
>
> All required **GlennBot Automations** backend endpoints (`https://glennbot.2.29.196.54.sslip.io`) are ALREADY built and live-ready once GlennBot is pulled & restarted on Hetzner.

---

## COPY-PASTE PROMPT FOR PORTFOLIO REPO (`Glennard-Tasico`)

Add a new **SYS-05** showcase system to my Portfolio website (`https://glennard-tasico.2.29.196.54.sslip.io/`) matching the **exact visual architecture, typography, spacing, Dark & Light Mode auto-adaptation, interactive Case Study modal/drawer, and Hover / Long-Press Bubble Menu specifications** already used by **SYS-01 ~ SYS-04**.

### 1. System Identity & Card Copy (`SYS-05`)
- **System Code**: `SYS-05`
- **Title**: `AI Voice Receptionist & Live Appointment Booking`
- **Subtitle / One-Liner**: `Real-time VAPI voice AI that checks live multi-timezone calendar availability, verifies caller email letter-by-letter, sends Google Meet / Zoom invites, and logs every booking to Appointment.xlsx.`
- **Tech Stack Tags (match SYS-01 ~ SYS-04 styling)**: `VAPI Voice AI`, `n8n / Pure JSON`, `Multi-Timezone Calendar`, `Google Meet & Zoom`, `Appointment.xlsx`
- **Live Status Pill**: Dynamically fetched from `GET https://glennbot.2.29.196.54.sslip.io/api/portfolio/vapi/config`:
  - Show **LIVE VOICE BOOKING** when `configured === true && booking_automation_active === true`
  - Show **VOICE Q&A ONLY (BOOKING PAUSED)** when `configured === true && booking_automation_active === false`
  - Never hardcode or expose `VAPI_PRIVATE_KEY`, `VAPI_TOOL_WEBHOOK_SECRET`, or any internal `X-API-Key` in the Portfolio frontend or backend!

---

### 2. Strict Parity with SYS-01 ~ SYS-04 (Dark & Light Mode Auto-Adaptation)
- **Web Card + Interactive Demo + Case Study + Bubble Menu** MUST automatically adapt to the Portfolio site's existing **Dark Mode & Light Mode** toggle (using the exact same CSS variables / Tailwind `dark:` classes as `SYS-01 ~ SYS-04` — zero hardcoded dark-only backgrounds or unreadable light-mode text).
- **Live Theme Sync to Embedded GlennBot Viewers**:
  - Pass `&theme=dark` or `&theme=light` (matching the active Portfolio theme) when opening either the **Workflow Viewer** or **Spreadsheet Viewer** iframe/modal.
  - Whenever the user toggles Dark/Light mode on the Portfolio page, broadcast `iframe.contentWindow.postMessage({ type: 'GLENNBOT_THEME_CHANGE', theme: currentTheme }, 'https://glennbot.2.29.196.54.sslip.io')` so both the embedded **VAPI Workflow Viewer** and **`Appointment.xlsx` Viewer** switch themes instantly without reloading!

---

### 3. Live Interactive SYS-05 Demo Panel (Inside SYS-05 Card / Modal)
Build an interactive **Live VAPI Voice Call Tester** directly inside SYS-05 (auto-adapting Dark/Light UI):
1. **Fetch Safe Public Config on Mount / Open**:
   - `GET https://glennbot.2.29.196.54.sslip.io/api/portfolio/vapi/config`
   - Response shape:
     ```json
     {
       "status": "success",
       "system_code": "SYS-05",
       "configured": true,
       "public_key": "<VAPI_PUBLIC_KEY>",
       "assistant_id": "<VAPI_ASSISTANT_ID>",
       "assistant_name": "Riley",
       "booking_automation_active": true,
       "has_active_automations_modal": true,
       "has_active_n8n": true,
       "calendar_connected": true,
       "calendar_host_email": "glennardtasico@gmail.com",
       "calendar_providers": ["google_calendar", "zoom"],
       "supported_platforms": ["google_meet", "zoom"],
       "timezone_mode": "global_multi_timezone",
       "bubble_menu_urls": {
         "workflow_viewer": "/api/v1/automations/workflow-viewer?slot=sys05",
         "workflow_json": "/api/v1/automations/public-workflow?slot=sys05&raw=1",
         "spreadsheet_viewer": "/api/v1/automations/spreadsheet-viewer?slot=sys05",
         "spreadsheet_json": "/api/v1/automations/public-spreadsheet?slot=sys05",
         "calendar_viewer": "/api/v1/portfolio/calendar/viewer",
         "calendar_json": "/api/v1/portfolio/calendar/appointments"
       }
     }
     ```
2. **Start / End Live Voice Call (`@vapi-ai/web`)**:
   - Dynamically import VAPI Web SDK (same ESM loader pattern as GlennBot: `https://esm.sh/@vapi-ai/web@2.5.2?bundle`, resolving `mod.default || mod.Vapi || mod`).
   - Controls:
     - **Call AI Receptionist (Riley)** button (green/cyan primary CTA) -> starts WebRTC voice call using `public_key` + `assistant_id`.
     - **Mute / Unmute Mic** button + **End Call** button + live call timer (`MM:SS`) + animated voice volume bars.
     - **Live Call Transcript** box streaming `assistant` & `user` bubbles in real time (`client.on('message', ...)` when `msg.type === 'transcript'`).
   - Helpful Visitor Quick-Tips bar right under the call button (adapts Dark/Light):
     - *"Use earphones on mobile to prevent echo · Ask to book a Google Meet or Zoom meeting in ANY timezone (PH, US, UK, Dubai, AU) with your preferred From → To time."*
   - On the SYS-05 card's **"Try Me! Click Below Options"** bar AND inside the Call Modal footer, include **3 live buttons**:
     1. **`📞 Call AI Receptionist`** (opens live VAPI Voice Call modal)
     2. **`📅 View Calendar Appointments`** -> opens `https://glennbot.2.29.196.54.sslip.io/api/v1/portfolio/calendar/viewer?theme=${activeTheme}` in a **new browser tab (`target="_blank" rel="noopener noreferrer"`)** — showing ONLY live Google Calendar/Meet & Zoom bookings for `glennardtasico@gmail.com`!
     3. **`📊 View Appointments`** -> opens `https://glennbot.2.29.196.54.sslip.io/api/v1/automations/spreadsheet-viewer?slot=sys05&theme=${activeTheme}` in a **new browser tab (`target="_blank" rel="noopener noreferrer"`)** to verify `Appointment.xlsx`!

---

### 4. SYS-05 Hover / Long-Press Bubble Menu (Exact SYS-01 ~ SYS-04 Spec — Separate Browser Tab)
Attach the exact same **Hover / Long-Press Bubble Menu** component used on `SYS-01` ~ `SYS-04` to `SYS-05` with these live actions (opening viewers in a **separate browser tab** matching `SYS-01 ~ SYS-04`):
1. **View VAPI Workflow (Read-Only Canvas)**
   - Opens in a new browser tab (`target="_blank" rel="noopener noreferrer"`):
     `https://glennbot.2.29.196.54.sslip.io/api/v1/automations/workflow-viewer?slot=sys05&theme=${activeTheme}`
   - Shows the live **VAPI Live Calendar Booking & Appointment.xlsx** node graph straight from GlennBot's Automations Modal (pan, zoom, inspect every node, Copy n8n JSON, strictly Read-Only).
2. **View Calendar Appointments (Google Meet & Zoom — `glennardtasico@gmail.com`)**
   - Opens in a new browser tab (`target="_blank" rel="noopener noreferrer"`):
     `https://glennbot.2.29.196.54.sslip.io/api/v1/portfolio/calendar/viewer?theme=${activeTheme}`
   - Strictly read-only live calendar synced to `glennardtasico@gmail.com` (Google Calendar/Meet + Zoom ONLY, auto-adapts Dark/Light mode, multi-timezone display, 15s live auto-refresh, private join links & attendee emails safely redacted).
3. **Copy JSON (Paste to n8n Canvas)**
   - Fetches `https://glennbot.2.29.196.54.sslip.io/api/v1/automations/public-workflow?slot=sys05&raw=1`
   - Copies the sanitized, secret-masked n8n JSON to clipboard and shows a toast: *"Copied SYS-05 VAPI Booking Workflow JSON! Paste (Ctrl+V) in n8n Canvas."*
4. **View `Appointment.xlsx` (Live Sync Spreadsheet)**
   - Opens in a new browser tab (`target="_blank" rel="noopener noreferrer"`):
     `https://glennbot.2.29.196.54.sslip.io/api/v1/automations/spreadsheet-viewer?slot=sys05&theme=${activeTheme}`
   - Displays all 10 live columns (`Timestamp`, `Full Name`, `Phone Number`, `Email Address`, `Meeting Date`, `Meeting Time`, `Platform`, `Meeting Link`, `Status`, `Notes / Purpose`) with 8-second live auto-refresh, Dark/Light theme auto-adaptation, and `Booked & Invite Sent` / `Pending` status badges.

---

### 5. SYS-05 Interactive Case Study Modal / Drawer (Exact SYS-01 ~ SYS-04 Spec)
Include a complete **Case Study** modal/section for `SYS-05` matching the layout, structure, and Dark/Light styling of `SYS-01 ~ SYS-04`:
- **Problem Solved**: Manual phone scheduling suffers from double-bookings, timezone math errors with overseas clients, misheard email typos during speech-to-text, and forgotten follow-ups when the organizer's calendar account is offline.
- **Pure JSON-Driven Architecture**:
  1. Caller speaks naturally in English, Tagalog, or Taglish to **VAPI Voice AI (Riley)**.
  2. VAPI triggers `check_calendar_availability` → GlennBot dispatches `vapi.tool_call` to the active **Pure JSON Workflow** (Automations Modal or n8n).
  3. Workflow resolves **any global IANA timezone** (with DST conversion) into exact UTC/Host overlap checks against live **Calendar & Meetings** (`GET /api/v1/calendar/events`) — confirming the caller's exact **From → To** window (no rigid fixed duration).
  4. If busy, Riley suggests alternative dates/times. If open, Riley enforces a **3-Step Stop-and-Spell Email & Phone Verification** before invoking `book_calendar_meeting`.
  5. When `glennardtasico@gmail.com` is signed in via Composio, the workflow creates a real **Google Meet or Zoom** meeting (`POST /api/v1/calendar/schedule`), emails the official invite, and logs `Booked & Invite Sent` to **`Appointment.xlsx`** (`POST /api/v1/spreadsheets/append-row`). If signed out, it gracefully logs `Pending (Send Invite Later)` to `Appointment.xlsx` and reassures the caller.
- **Key Highlights / Metrics Cards** (adapt Dark/Light):
  - `Global Multi-Timezone` — Automatic DST-safe conversion & dual Caller + Manila host time logging.
  - `Zero Double-Bookings` — Real-time interval overlap check against synced Google Calendar & Zoom.
  - `3-Step Email Accuracy` — Mandatory letter-by-letter spelling & read-back verification before booking.
  - `100% Pure JSON Portable` — Zero hardcoded backend booking rules; pause/resume anytime in Automations Modal or n8n.

---

### 6. Safety & Compatibility Rules
- **Do NOT touch or break** `SYS-01`, `SYS-02`, `SYS-03`, `SYS-04`, or any existing `.env` keys in the Portfolio repo.
- **Pure JSON-Driven Rule**: Zero hardcoded calendar booking logic in the Portfolio backend — all live tool execution stays strictly inside GlennBot Automations / n8n.
- Verify both **Dark Mode** and **Light Mode** on Desktop and Mobile viewports before finishing.
