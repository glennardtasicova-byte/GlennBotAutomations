# GlennBot Automations — Project Handoff & Continuation Prompt

> **How to use this file:** Copy the entire prompt inside **"COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT"** below (or tell the new AI Studio assistant: *"Read `/GLENNBOT_HANDOFF_PROMPT.md` and inspect the referenced files/screenshots before editing anything."*).

---

## COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT

I am continuing development on **GlennBot Automations** (`main.py` FastAPI SaaS running on port `3000` in dev / deployed on **Hetzner VPS** in production). Please read this entire brief and inspect the referenced files before editing anything.

---

### 1. Ecosystem Purpose, Sibling Apps, Production URLs & Safety Rules

**GlennBot Automations** is the central omnichannel automation backend & SaaS dashboard (`View 1`–`View 13`, plus standalone `/excel-portal` and `/portfolio-calendar`). **Two sibling projects depend on GlennBot** — never break API/auth/`.env`/webhook/schema compatibility with them:

1. **Portfolio Website (`SYS-01` ~ `SYS-05`)**
   - **Primary Live URL**: `https://glennardtasico.com/` *(legacy parallel Caddy URLs kept active: `https://glennard-tasico.2.29.196.54.sslip.io/`, `https://portfolio.2.29.196.54.sslip.io/`)*
   - **GitHub Repo**: `https://github.com/glennardtasicova-byte/Glennard-Tasico`
   - **Integration**: Uses `.env` `DASHBOARD_USER=glennbot_client` / `DASHBOARD_USER_ID=glennbot_client` and `/api/v1/*` (`X-API-Key`) for Portfolio live showcases: DMs (`fb_live_`, `ig_live_`, `wa_live_`, `portfolio_`), comments, email compose/batch (`SYS-03`), PayPal paid customer workflow (`SYS-04`), calendar booking (`SYS-01` ~ `SYS-02`), and VAPI live audit / appointment booking (`SYS-05`).
   - **Critical Isolation Rule**: Registered users (`Accounts.xlsx` / non-admin Google OAuth) MUST NEVER disrupt, clear, or leak into `glennbot_client` or Portfolio `SYS-01` ~ `SYS-05`.
   - **Critical `.env` Rule**: Portfolio has its own `.env` on Hetzner. NEVER modify Portfolio's `.env` when editing GlennBot's `.env`. Always target `/opt/glennbot/.env`.

2. **Upwork Fit Engine (BidFit)**
   - **Live URL**: `https://bidfit.2.29.196.54.sslip.io/` *(port `3010`; ready for `bidfit.glennardtasico.com` anytime)*
   - **GitHub Repo**: `https://github.com/glennardtasicova-byte/Upwork-Job-Analyzer`
   - **Integration**: Depends on GlennBot visual n8n-compatible workflows (`View 11: Automations`), Internal API (`/api/internal-api/*`), `/api/v1/*`, webhooks, CRM lead ingestion, email/social triggers, and job-fit pipelines.

3. **Production Infrastructure (Hetzner VPS `2.29.196.54` — `ubuntu-1gb-hel1-1`, 1GB RAM)**
   - **Custom Domain (Cloudflare Registrar)**: `glennardtasico.com` (SSL/TLS mode `Full (strict)` with Cloudflare Proxy → Hetzner Caddy `/etc/caddy/Caddyfile`):
     - `https://glennardtasico.com/` (`www` → 301 apex) → Portfolio (`127.0.0.1:8000`)
     - `https://app.glennardtasico.com/` → GlennBot Automations SaaS (`127.0.0.1:3000`) *(legacy `https://glennbot.2.29.196.54.sslip.io/` kept active in parallel for webhooks, n8n callbacks, and OAuth redirect URIs)*
     - `https://bidfit.2.29.196.54.sslip.io/` → Upwork Fit Engine (`127.0.0.1:3010`)
   - **VPS Directory & Service**: `/opt/glennbot` running under systemd unit **`glennbot.service`**.
   - **Shared Backend Stack**:
     - **PostgreSQL + `pgvector`** (`core/database.py`, `deploy/hetzner-pgvector/`, `services/rag_vector_service.py`, `services/postgres_backup_sync_service.py`)
     - **Cloudinary** (`services/cloudinary_service.py` — persistent JSON/media snapshots)
     - **Google Drive Vault** (`services/gdrive_service.py` — root folder `GOOGLE_DRIVE_FOLDER_NAME` + `Accounts.xlsx` user registry + per-user subfolders)
     - **Composio** (Email, Google Calendar, Google Contacts OAuth & sync)
     - **Zernio** (`services/zernio_service.py` — multi-key social publishing, comments, messages, analytics)
     - **TextBee.dev** (SIM SMS Gateway)
     - **VAPI** (`routers/vapi_routes.py` — Voice AI calls, transcripts, prompt sync, calendar tools)
     - **Triggers / Media** (`ASMR_MagicHour_Facebook_AutoPost_Workflow.json`, `routers/triggers_magichour_routes.py`, `services/kie_ai_service.py`)
   - **Test & Data Hygiene**: Never pollute live `Accounts.xlsx` on Google Drive, live Cloudinary configs, or live DB tables during tests. Always set `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1`, mock external APIs in unit tests, clean up temporary DB/memory state in `finally`, and delete temporary `.playwright-cli/` artifacts after browser checks.

---

### 1A. Mandatory Hetzner Production Deployment & Restart Protocol

Whenever code or `.env` changes are ready to go live on Hetzner, **ALWAYS give the user the exact deploy + restart command** (user frequently runs commands from **Windows CMD `cmd.exe`** or **Android Termux**):

```bash
ssh root@2.29.196.54 "cd /opt/glennbot && git pull && systemctl restart glennbot.service && systemctl is-active glennbot.service"
```

- **CRITICAL SERVICE GOTCHA**: Hetzner has **two** units matching `glennbot`:
  - `glennbot-autodeploy.service` (usually `inactive` — sorts **first** alphabetically!)
  - **`glennbot.service`** (the **actual running FastAPI server**)
  - Always restart **`glennbot.service`** explicitly and verify `systemctl is-active glennbot.service` returns `active`.
- **`.env` Reload Rule**: FastAPI loads `.env` (`override=True`) on startup (`main.py` + `core/config.py`). Code pulls or `/opt/glennbot/.env` edits do NOT take effect until `glennbot.service` is restarted.
- **Windows CMD (`cmd.exe`) Quoting Rule**: For one-liner `ssh root@2.29.196.54 "python3 -c \"...\""` helpers, use ONLY single quotes `'...'` inside Python, zero `$`, zero backticks, and `chr(10)` instead of `\n`.
- **Secrets Rule**: Never commit or paste raw API keys, DB passwords, or private tokens into source files, `.env.example`, or `.md` files.

---

### 1B. Non-Negotiable Architecture Rule: Pure JSON-Driven Automations

1. **Zero Hardcoded Workflow Logic in Backend**: NEVER hardcode or silently execute automation workflow steps (auto-sending receipt/batch emails, auto-replying to DMs/comments/posts, or desktop Excel 2-way sync actions) inside GlennBot's Python backend or Portfolio's backend.
2. **Backend = Generic Event Triggers + Authenticated `/api/v1/*` Tool APIs Only**:
   - Backend emits generic events (`email.batch`, `payment.completed`, `email.received`, `comment.received`, `message.received`, `post.scheduled`, `calendar.scheduled`, `spreadsheet.sync`, etc. — always generic names) and exposes `/api/v1/*` tool routes protected by Master `X-API-Key`.
3. **Uploaded `.json` Workflows Execute All Nodes**:
   - Only **Automations Modal** (native runner) or **Internal API (n8n)** executes workflow nodes — and ONLY when an uploaded `.json` workflow is **Active/Enabled** there.
   - Pausing/deleting in Automations Modal MUST NEVER pause/delete in Internal API (n8n) and vice versa.
   - **If a workflow is Paused or Deleted in BOTH Automations Modal and Internal API (n8n), NOTHING executes** (e.g., Desktop Excel `.xlsm` Push/Pull returns HTTP `409` / `PAUSED` instead of bypassing to the backend!).
   - Every `.json` workflow must remain portable between Automations Modal and n8n.

---

### 2. Core Platform Architecture (Completed & Verified)

#### A. 3-Tier RBAC + Master Admin Sync (COMPLETED & VERIFIED)
- **Tier 1 — Master Admin (`glennardtasico@gmail.com`, `role == "admin"`, `is_admin == True`)**:
  - Full control over base accounts + ALL registered users' Zernio keys, Socials, Messages, Comments, Scheduled Posts, Presets, Analytics, Composio Email/Calendar/Contacts (`for_creation=True` → `scope=""` so new Admin items stay synced with `glennbot_client`), Drive Root + all `<username>` subfolders, VAPI Calls, Automations, Triggers, Logs, and Internal API (n8n).
- **Tier 2 — `glennbot_client` (`role == "client"`) & Portfolio `/api/v1/*`**:
  - Strictly sees ONLY original/base connected accounts + its own `glennbot_client` Drive subfolder. NEVER receives registered users' keys/data. Read-only Automations; Logs & Internal API hidden (`403`).
- **Tier 3 — Registered Users (`Accounts.xlsx` / non-admin Google OAuth, `role == "registered"`)**:
  - Strictly isolated per `<username>` subfolder and `gbuser_<username>__` scope (sees zero Admin/`glennbot_client`/other-user data). Registered user Zernio/Composio/Drive data syncs upward to Master Admin ONLY. TextBee SMS, Logs, Internal API, and Automations mutations remain blocked (`403`).

#### B. Multi-Channel Automations, Gemini RAG (`pgvector`), VAPI & Daily DB Backup (COMPLETED & VERIFIED)
- **Gemini AI & `pgvector` RAG (`services/ai_service.py`, `services/rag_vector_service.py`)**:
  - Strictly uses `.env` `GEMINI_API_KEY` and `GEMINI_MODEL` first (both `AIza...` and `AQ.` keys route to `generativelanguage.googleapis.com` unless `GEMINI_API_MODE=vertex`), with `30s` reply timeout, non-thought part extraction, transparent `fallback_used` / `fallback_reason` tracing in Automations Modal, and IIFE JS evaluation in `routers/automations_routes.py`.
- **Auto-Reply & Campaign JSON Templates (Root `.json` files)**:
  - `Portfolio_SYS02_Auto_Reply_DM_Workflow.json`
  - `Portfolio_SYS02_Auto_Reply_Email_Workflow.json`
  - `Portfolio_SYS02_Auto_Reply_Post_Workflow.json`
  - `Portfolio_SYS02_Auto_Reply_Voice_Call_Workflow.json`
  - `Portfolio_SYS03_Compose_Batch_Email_Workflow.json`
  - `Portfolio_SYS04_PayPal_Paid_Customer_Workflow.json`
  - `ASMR_MagicHour_Facebook_AutoPost_Workflow.json`
  - `KittenCouple_KieAI_MultiPlatform_AutoPost_Workflow.json`
- **VAPI Calls Modal & Portfolio `SYS-05` (`routers/vapi_routes.py`, `templates/partials/view_calls.html`, `static/js/app_vapi_calls.js`, `templates/portfolio_calendar_viewer.html`)**:
  - Live call logs, recordings, transcript spoken-email normalization & `Script.xlsx` matching, Assistant Prompt Editor + 1-click `Script.xlsx` sync, plus `VAPI_Calendar_Appointment_Booking_Workflow.json` & `VAPI_Live_Client_Audit_Booking_Workflow.json` (`PORTFOLIO_SYS05_HANDOFF_PROMPT.md`).
- **Daily 3AM Hetzner-to-Supabase PostgreSQL Backup Sync**:
  - `Daily_3AM_Hetzner_to_Supabase_Backup_Sync_Workflow.json` & `services/postgres_backup_sync_service.py` (`tests/test_scheduled_backup_sync.py`).

#### C. Frontend Lazy Tab Loading & Performance Optimization (COMPLETED & VERIFIED)
- `GET /api/dashboard/badge-counts` (`routers/settings_rbac_routes.py`, excluded from noisy runtime logs in `routers/health.py`) refreshes all sidebar counters every `6000ms` via lightweight in-memory counts (zero Drive/Zernio/Composio storms).
- Tabs lazy-load only when opened (`switchTab` in `static/js/app_core.js`), background pollers guard on `!document.hidden` & active tab, and `.glass-panel` avoids heavy persistent `backdrop-filter` GPU compositing (`static/css/style.css`).

---

### 3. Latest Major Work Completed (Dec 29–30, 2026): Excel Access Portal, Rich Formatting & Pure-JSON Excel Sync

1. **Excel Access Portal (`/excel-portal`) & Triggers Modal Card #03 (`Excel Access Portal & Unified .xlsm 2-Way Sync`)**:
   - **Files**: `routers/excel_portal_routes.py`, `services/excel_portal_service.py`, `templates/excel_portal.html`, `static/js/excel_portal_app.js`, `templates/partials/view_triggers.html`, `static/js/app_triggers.js`.
   - **Multi-PC Sheet Password & Session Security**: Users unlock allowed spreadsheets on `/excel-portal` via sheet password; `10-minute` web inactivity timer + automatic desktop/web logout triggers (`Workbook_BeforeClose`).
   - **Synced Excel Files Whitelist**: Configured inside Triggers Modal (`_sync_allowed_workbooks`); `/excel-portal` shows only whitelisted sheets (and hides the redundant Select Spreadsheet dropdown inside standalone `/excel-portal`).
   - **PostgreSQL Per-Cell Revision History**: Stores cell edit history in PostgreSQL capped at **max 5 revisions per cell**, with a **Clear History** button in Triggers Modal (auto-hidden when no file is loaded).
   - **Desktop `.xlsm` VBA Export Tools in Triggers Modal**:
     - `Copy Active .xlsm VBA Macro` (unified `modGlennBotSync.bas` module)
     - `Copy ThisWorkbook Code` (`Workbook_Open`, `Workbook_SheetChange`, `Workbook_NewSheet`, `Workbook_BeforeSave`, `Workbook_BeforeClose` with debounced push & no 15s timer)
     - `Download Sync .JSON` (`GET /api/excel-portal/admin/sync-workflow-json` → downloads `Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json`)

2. **Spread Sheet Modal (`View 10`) Light Mode & Rich Excel Formatting + OpenXML Round-Trip**:
   - **Files**: `services/spreadsheet_formatting.py`, `static/js/spreadsheet_rich_features.js`, `static/js/app_files_sheets_sms.js`, `templates/partials/view_spreadsheet.html`, `static/css/style.css`, `templates/index.html`, `templates/excel_portal.html`.
   - **Always-Readable Light Mode Grid**: Spreadsheet cells render in Light Mode (`#ffffff` cell background, `#0f172a` dark text) for readability across Desktop Excel and GlennBot web viewer.
   - **Rich Formatting & Excel Features**:
     - Toolbar controls & full `.xlsx` OpenXML (`styles.xml`, `sheet*.xml`, `table*.xml`, `autoFilter`, `dataValidations`, `col_widths`, `row_heights`) import/export round-trip: **Bold, Italic, Underline, Font Color, Fill Color, Alignment, Wrap Text, Borders, Excel Table Layout, AutoFilter + Sort UI, and Data Validation Dropdowns** (including literal lists & cross-sheet formula ranges).

3. **Desktop Excel `.xlsm` 2-Way Sync Routed Strictly Through Automations Modal JSON Workflow**:
   - **Files**: `Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json`, `routers/automations_routes.py` (`dispatch_spreadsheet_sync_via_automations`, `glennbot_excel_xlsm_sync` canonical slot, `JSON.stringify(...)` evaluator, `GET /api/v1/spreadsheets` & rich-formatting fast-paths), `routers/excel_portal_routes.py` (`GET /api/v1/excel-portal/pull-snapshot`), `routers/spreadsheet_routes.py` (`POST /api/v1/spreadsheets/update-cells` guard for `edit_source == "excel_desktop"`), `services/excel_portal_service.py` (VBA `GlennBot_PullFromCloud` + `GBP_PushWorksheet`).
   - **Zero Silent Backend Bypass**: Both Pull (`pull-snapshot`) and Push (`GBP_PushWorksheet` → `POST /api/automations/workflows/execute` with `event_type: "spreadsheet.sync"`, or direct `update-cells` calls without `via_workflow` / `X-GlennBot-Workflow-Node` / n8n relay) execute strictly through the active Automations Modal JSON workflow, recording full step-by-step **Execution History** logs (`Succeeded in ...s`) and returning HTTP `409` / `PAUSED` when the workflow is Paused or Deleted.
   - **Latest Verified Tests (All Passing Locally)**:
     - `python3 -m unittest tests/test_excel_sync_automations_routing.py tests/test_excel_sync_dual_mode.py tests/test_spreadsheet_rich_formatting.py tests/test_excel_portal.py -v` → **22/22 OK**
     - `node --test tests/spreadsheet_rich_features.test.mjs` → **5/5 pass**
     - Live Playwright check verified Triggers `Download Sync .JSON` button + Automations Modal `Executions` log (`0` console errors).

---

### 4. Exact Current State & Active Next Task (Where We Left Off — Dec 30, 2026)

1. **Immediate Active Bug to Fix Next — Spread Sheet Modal Table Position / Border Alignment vs. Desktop Excel**:
   - Right before hitting the model quota limit, the user reported:
     > *"hindi parehas ang position ng mga tables pucha, check mo ung excel screenshot sa unang photo"*
   - **Inspect both saved user screenshots in workspace FIRST**:
     - `/public/assets/aistudio/image_8af9f089.png` (**Desktop Excel screenshot**)
     - `/public/assets/aistudio/image_1236215a.png` (**GlennBot Spread Sheet Modal screenshot**)
   - **What the screenshots already reveal**:
     - In Desktop Excel (`image_8af9f089.png`), the cell values and blue fills sit at `B5:C11` with borders **strictly around `B5:C11`**.
     - In Spread Sheet Modal (`image_1236215a.png`), the cell text (`B5:C11`) and blue fills (`C6`, `B7`, `C9`) are in the right cells, **EXCEPT the borders expand outward into `B4:D12`** (extra border row above on Row `4`, extra border row below on Row `12`, extra border column to the right on Column `D`, and missing right edge between `C5:C11` vs `D5:D11`)!
     - **Why this happens (inspect & fix cleanly across Python + JS + VBA)**:
       1. In Excel, putting borders around `B5:C11` writes **shared single-side edge borders** onto neighboring empty cells (`B4:C4` get `bottom` border, `D5:D11` get `left` border, `B12:C12` get `top` border).
       2. Currently `services/spreadsheet_formatting.py` (`_parse_styles_xml` / `extract_formatting_from_xlsx` / `apply_formatting_to_xlsx`) AND Desktop Excel VBA `GBP_BuildCellStyleJson` (`services/excel_portal_service.py`) flatten ANY border edge (`left`/`right`/`top`/`bottom`) into a single boolean `"border": true` (which renders a **full 4-sided CSS box** in `static/js/spreadsheet_rich_features.js`!). Consequently, neighbor empty cells `B4:C4`, `D5:D11`, and `B12:C12` each draw all 4 edges, making the table look shifted/expanded by 1 cell in every direction!
       3. Fix plan to verify thoroughly: Support structured **per-side borders** (e.g., `borderTop`, `borderRight`, `borderBottom`, `borderLeft` / `borders: {t, r, b, l}` with backward compatibility for boolean `border: true`) across:
          - `services/spreadsheet_formatting.py` (`.xlsx` OpenXML parser + writer)
          - `services/excel_portal_service.py` (VBA `GBP_BuildCellStyleJson` & `GBP_ApplyFormattingSnapshot`)
          - `static/js/spreadsheet_rich_features.js` & `static/css/style.css` (CSS per-side cell borders on `#ss-grid-table`, respecting `border-collapse` / sticky headers)
          - Also double-check `<mergeCells>`, `col_widths` / `row_heights`, and table coordinate rendering (`tables` / `auto_filter`) so tables and borders sit 1:1 with Desktop Excel.
2. **Production Deploy Reminder (After Fixing & Testing Table Borders/Positions)**:
   - Push changes and run `git pull && systemctl restart glennbot.service` on Hetzner (`2.29.196.54:/opt/glennbot`).
   - Re-upload / save the latest `Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json` (via Triggers Modal → `Download Sync .JSON` → Automations Modal) and copy the updated VBA macro into the active `.xlsm` workbook so production desktop Excel + Automations Execution History match local.

---

### 5. Quick Workspace Map (Key Files & Tests)

- **Core & Entry**: `main.py`, `core/config.py`, `core/database.py`, `requirements.txt`
- **Routers (`/routers/`)**: `ai_routes.py`, `analytics_routes.py`, `auth_and_keys.py`, `automations_routes.py`, `calendar_booking_routes.py`, `calendar_sync_routes.py`, `comment_actions_routes.py`, `comments_routes.py`, `contacts_routes.py`, `email_accounts_routes.py`, `email_send_webhooks_routes.py`, `excel_portal_routes.py`, `files_routes.py`, `health.py`, `internal_api_routes.py`, `messages_routes.py`, `portfolio_email_routes.py`, `scheduler_routes.py`, `settings_rbac_routes.py`, `sms_routes.py`, `spreadsheet_routes.py`, `triggers_magichour_routes.py`, `vapi_routes.py`, `webhooks_routes.py`
- **Services (`/services/`)**: `ai_service.py`, `apollo_csv_service.py`, `automation_schedule_service.py`, `cloudinary_service.py`, `excel_portal_service.py`, `gdrive_service.py`, `kie_ai_service.py`, `postgres_backup_sync_service.py`, `rag_vector_service.py`, `spreadsheet_formatting.py`, `spreadsheet_viewer_utils.py`, `voice_agent_service.py`, `zernio_service.py`
- **Templates (`/templates/`)**: `index.html`, `excel_portal.html`, `portfolio_calendar_viewer.html`, `partials/view_triggers.html`, `partials/view_spreadsheet.html`, `partials/view_calls.html`, `partials/view_files.html`, etc.
- **Frontend JS (`/static/js/`)**: `app_core.js`, `app_files_sheets_sms.js`, `spreadsheet_rich_features.js`, `app_spreadsheet_formulas.js`, `spreadsheet_overflow.js`, `app_triggers.js`, `excel_portal_app.js`, `app_automations.js`, `app_vapi_calls.js`, `app_accounts_analytics.js`, `app_calendar_queue.js`, `app_comments_inbox.js`, `app_contacts_crm.js`, `app_email.js`, `app_internal_api_n8n.js`, `app_post_media.js`, `inbox_message_dedup.js`, `timezone_utils.js`
- **Key Unit Tests (`/tests/`)**: `test_excel_sync_automations_routing.py`, `test_excel_sync_dual_mode.py`, `test_spreadsheet_rich_formatting.py`, `test_excel_portal.py`, `spreadsheet_rich_features.test.mjs`, `test_rbac_3tier_isolation.py`, `test_dashboard_badge_counts_perf.py`, `test_pgvector_rag.py`, `test_automations_paused_and_n8n_dispatch.py`, `test_vapi_calls.py`, `test_vapi_calendar_booking_workflow.py`, `test_portfolio_sys05_calendar_viewer.py`, `test_scheduled_backup_sync.py`

---

### 6. Short Ready-to-Use Prompt (Quick Start)

> *"Read `/GLENNBOT_HANDOFF_PROMPT.md` (especially Sections 1, 1A, 1B, 3, and 4) and inspect `/public/assets/aistudio/image_8af9f089.png` and `/public/assets/aistudio/image_1236215a.png`. We are continuing work on **GlennBot Automations** (`main.py` FastAPI SaaS, port `3000` dev, Hetzner VPS `2.29.196.54:/opt/glennbot`, unit **`glennbot.service`** — never restart `glennbot-autodeploy.service` and never touch Portfolio's `.env`). Live domains are **`https://app.glennardtasico.com/`** (GlennBot) and **`https://glennardtasico.com/`** (Portfolio), with legacy `sslip.io` URLs (`bidfit.2.29.196.54.sslip.io`, etc.) active in parallel. All 3-tier RBAC, lazy tab loading, VAPI Calls + `SYS-05`, Excel Access Portal (`/excel-portal`), Rich Formatting Light Mode, and Pure-JSON Automations routing (`Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json` + Execution Logs + Triggers `Download Sync .JSON`) are already implemented and passing locally (`22` Python tests + `5` Node tests). Right before switching accounts, we saw a visual bug in the screenshots where table borders around `B5:C11` in Desktop Excel expand into neighboring empty cells (`B4:D12`) in Spread Sheet Modal (`services/spreadsheet_formatting.py`, `services/excel_portal_service.py`, `static/js/spreadsheet_rich_features.js`). Inspect those screenshots and files first, then fix the per-side border / table alignment mismatch cleanly without breaking any existing tests."*
