# GlennBot Automations — Account Handoff & Continuation Prompt

> **How to use this file:** Copy the entire prompt inside the section **"COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT"** below (or tell the new AI Studio assistant: *"Read `/GLENNBOT_HANDOFF_PROMPT.md` and continue from where we left off"*).

---

## COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT

I am continuing development on **GlennBot Automations** (`main.py` FastAPI SaaS running on port `3000` in dev / currently deployed on **Hetzner** in production). Please read this entire brief and inspect the referenced files before editing anything.

### 1. Overall Ecosystem Purpose, Dependencies & URLs
**GlennBot Automations** is the central omnichannel automation backend & dashboard. **It is tightly coupled to two sibling projects** — any API, auth, `.env`, webhook, or schema change here MUST preserve compatibility with them:
1. **Portfolio Website (SYS-01 ~ SYS-04)** — Primary Live: **`https://glennardtasico.com/`** *(legacy fallback still active in Caddy: `https://glennard-tasico.2.29.196.54.sslip.io/`, `https://portfolio.2.29.196.54.sslip.io/`)* | Repo: `https://github.com/glennardtasicova-byte/Glennard-Tasico`
   - Uses `.env` `DASHBOARD_USER=glennbot_client` / `DASHBOARD_USER_ID=glennbot_client` and `/api/v1/*` (`X-API-Key`) for live showcases, Portfolio live DMs (`fb_live_`, `ig_live_`, `wa_live_`, `portfolio_`), comments, email compose/batch (`SYS-03`), PayPal paid customer workflow (`SYS-04`), and calendar booking (`SYS-01 ~ SYS-02`).
   - **Critical rule**: Adding new registered users or user accounts in GlennBot MUST NEVER disrupt, clear, or pollute Portfolio `SYS-01 ~ SYS-04` or `.env` `DASHBOARD_USER` (`glennbot_client`).
   - **Critical `.env` rule**: Portfolio has its own `.env` on the Hetzner VPS. NEVER modify Portfolio's `.env` when updating GlennBot's `.env`. Always target `/opt/glennbot/.env` (confirm `routers/vapi_routes.py` exists in that directory first).
2. **Upwork Fit Engine (BidFit) / n8n Workflows & Internal API (`/api/internal-api/*` + `/api/v1/*`)** — Live: `https://bidfit.2.29.196.54.sslip.io/` *(port `3010`; ready to add `bidfit.glennardtasico.com` anytime)* | Repo: `https://github.com/glennardtasicova-byte/Upwork-Job-Analyzer`
   - Sibling automation project dependent on GlennBot's visual n8n workflows (`View 11: Automations`), Internal API keys, webhooks, CRM lead ingestion, email/social triggers, and job-fit pipelines.
3. **Production URLs, Custom Domain, Repositories & Infrastructure (Hetzner VPS `2.29.196.54` — `ubuntu-1gb-hel1-1`, 1GB RAM)**:
   - **Custom Domain (Cloudflare Registrar)**: **`glennardtasico.com`** (Active, expires Dec 29, 2027; DNS managed on Cloudflare; SSL/TLS mode **`Full (strict)`** when orange-cloud Proxied is enabled so Caddy never redirect-loops).
   - **Reverse Proxy**: **Caddy** (`/etc/caddy/Caddyfile`, backup at `/etc/caddy/Caddyfile.bak`):
     - **Portfolio (`127.0.0.1:8000`)**: **`https://glennardtasico.com/`** (`www.glennardtasico.com` → 301 redirect to `https://glennardtasico.com`; legacy `glennard-tasico.2.29.196.54.sslip.io` & `portfolio.2.29.196.54.sslip.io` also kept active)
     - **GlennBot Automations SaaS (`127.0.0.1:3000`)**: **`https://app.glennardtasico.com/`** *(legacy `https://glennbot.2.29.196.54.sslip.io/` kept active in parallel so existing webhooks, n8n callbacks, and OAuth redirect URIs never break during transition)*
     - **Upwork Fit Engine / BidFit (`127.0.0.1:3010`)**: `https://bidfit.2.29.196.54.sslip.io/`
   - **Portfolio GitHub Repo**: `https://github.com/glennardtasicova-byte/Glennard-Tasico`
   - **Upwork Fit Engine GitHub Repo**: `https://github.com/glennardtasicova-byte/Upwork-Job-Analyzer`
   - **Previous AI Studio Workspace** (from `README.md`): `https://ai.studio/apps/ed1f999a-2991-45d0-914c-3bd76f0a0307`
   - **VPS App Directory & Service (GlennBot)**: `/opt/glennbot` running under systemd unit **`glennbot.service`**
   - **GlennBot Git Repo**: Check `git remote -v` inside `/opt/glennbot` on the VPS — never overwrite or confuse remotes between GlennBot, Portfolio, and Upwork Fit Engine.
   - Persistent backend infrastructure shared across the platform: **PostgreSQL / `pgvector` (Hetzner)** (`core/database.py`, `deploy/hetzner-pgvector/`), **Cloudinary** (`services/cloudinary_service.py`), **Composio** (Email/Calendar/Google Contacts OAuth & sync), **Zernio** (`services/zernio_service.py` — multi-key social media & unified inbox), **TextBee.dev** (SIM SMS Gateway), **Google Drive Vault** (`services/gdrive_service.py` — root folder `GOOGLE_DRIVE_FOLDER_NAME` + `Accounts.xlsx` user registry), and **VAPI** (`routers/vapi_routes.py` — Voice AI calls, logs, transcripts & prompt sync).
   - Never pollute live `Accounts.xlsx` on Google Drive, live Cloudinary JSON configs, or live DB rows during testing (always use `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1`, mock external APIs in tests, and clean up test DB rows/memory stores in `finally`).

---

### 1A. Mandatory Hetzner Production Deployment & Restart Protocol
Whenever you finish code changes (or `.env` updates) that need to go live on Hetzner, **ALWAYS give the user the exact deploy + restart command** (remember the user often runs commands from **Windows CMD `cmd.exe`** or **Android Termux**):

```bash
ssh root@2.29.196.54 "cd /opt/glennbot && git pull && systemctl restart glennbot.service && systemctl is-active glennbot.service"
```

- **CRITICAL SERVICE NAME GOTCHA**: On the Hetzner VPS, there are **two** units matching `glennbot`:
  - `glennbot-autodeploy.service` (usually `inactive` — sorts **first** alphabetically!)
  - **`glennbot.service`** (the **actual running FastAPI server**)
  - **NEVER** auto-pick the first `systemctl list-units` line matching `glennbot` — always restart **`glennbot.service`** explicitly and verify `systemctl is-active glennbot.service` prints `active`!
- **Why restarting matters**: FastAPI loads `.env` (`override=True`) at process startup (`main.py` + `core/config.py`). Updating `/opt/glennbot/.env` or pulling code **will NOT take effect** until `glennbot.service` is restarted.
- **If changing Portfolio or Upwork Fit Engine**: Confirm the exact directory and systemd service name first before pulling/restarting so you never restart the wrong app or touch the wrong `.env`.
- **Windows CMD (`cmd.exe`) quoting tip**: When generating one-liner `ssh root@2.29.196.54 "python3 -c \"...\""` commands for the user on Windows CMD, use ONLY single quotes `'...'` inside Python, zero `$`, zero backticks, and `chr(10)` instead of `\n`.
- **Secrets rule**: Never commit or paste raw API keys (`VAPI_PRIVATE_KEY`, `GEMINI_API_KEY`, DB passwords, etc.) into source code, `.env.example`, or `.md` files.

---

### 1B. Standing Non-Negotiable Architecture Rule: Pure JSON-Driven Automations (Zero Backend Workflow Logic)
1. **Zero Hardcoded Workflow JSON or Automation Logic in Backend**: NEVER hardcode, embed, store, or execute workflow JSON actions (auto-sending receipt/batch emails, auto-replying to comments/DMs, auto-writing to spreadsheets) inside the GlennBot Python backend or any external app backend (such as the Portfolio repo).
2. **Backend = Generic Event Triggers + Authenticated `/api/v1/*` Tool APIs Only**:
   - The backend MAY emit **generic event triggers** (e.g., `email.batch`, `payment.completed`, `email.received`, `comment.received`, `message.received`, `post.scheduled`, `calendar.scheduled` — always generic names, NEVER SYS/project-specific titles) and expose authenticated `/api/v1/*` tool endpoints protected by the Master `X-API-Key`.
   - New generic event triggers may be added in the backend when needed, but the backend NEVER executes workflow steps directly.
3. **Uploaded `.json` Workflows Purely Run All Nodes**:
   - Only **Automations Modal** (native runner) or **Internal API (n8n)** (live n8n webhook) executes workflow nodes — and ONLY when an uploaded `.json` workflow is **Active/Enabled** there.
   - Every workflow `.json` must remain portable between **Automations Modal** and **n8n** (import/export cleanly using Master `X-API-Key` + `/api/v1/*` HTTP Request nodes).
   - **Independent Lifecycle & Strict Paused/Deleted Invariant**: Pausing or deleting a workflow in Automations Modal MUST NEVER pause or delete its card in Internal API (n8n) (and vice versa). If a workflow is **Paused** or **Deleted** in BOTH Automations Modal and Internal API (n8n), **nothing executes** (zero emails sent, zero AI replies, zero spreadsheet writes).

---

### 2. Confirmed & Approved Architecture: 3-Tier Access + Master Admin Sync
We previously locked down and approved ("Go!") this exact 3-tier architecture (building on `Accounts.xlsx` registration, Google OAuth, and per-user Google Drive folders):

#### Tier 1 — Master Admin (`glennardtasico@gmail.com`, `role == "admin"`, `is_admin == True`) — **Controls EVERYTHING**
Sees and controls **ALL original/base connected accounts PLUS ALL new data/accounts created or connected by registered users (`Accounts.xlsx` / non-admin Google OAuth)**:
- **Manage APIs (Zernio Keys)**: Original/base keys + ALL registered users' Zernio API keys (with owner username badge; Admin can view, activate, or cascade-delete any key).
- **Social Medias (Zernio), Messages (Zernio + TextBee SMS), Comments, Scheduled Posts, Presets & Analytics**: Original accounts + ALL social accounts, messages, comments, scheduled posts, presets, and analytics connected/created via registered users' Zernio keys.
  - Note: When Admin creates a new OAuth social link (`POST /api/oauth/connect_popup/{platform}`), it uses Admin's own base pool (`scope=""`).
- **Composio (Email, Calendar, Contacts/CRM)**: Original accounts + ALL Emails, Calendars/Events, and Contacts connected or created by registered users (with owner tag, full edit/delete control while preserving the user's `owner_scope` when Admin edits an existing user record, and using `for_creation=True` -> `scope=""` when Admin adds new connections so Admin stays synced with `DASHBOARD_USER`).
- **Files & Spreadsheets (Google Drive)**: Root `GOOGLE_DRIVE_FOLDER_NAME` files + ALL `<username>` subfolders (`glennbot_client` + every registered user's folder) with folder filtering, preview/stream, save, and delete.
- **Automations**: Full control (upload, edit JSON, execute, delete) — **Admin only**.
- **Logs (`/api/python-logs`) & Internal API (n8n) (`/api/internal-api/*`)**: **Admin only**.

#### Tier 2 — `.env` `DASHBOARD_USER` / `DASHBOARD_USER_ID` (`glennbot_client`, `role == "client"`) & Portfolio `SYS-01 ~ SYS-04` (`/api/v1/*`) — **Stick Strictly to Original Accounts**
- Keeps ALL original/base connected accounts as-is (same original Zernio keys, Social Medias, Messages, TextBee SMS, Comments, Scheduled Posts, Presets, Analytics, Composio Email, Calendar, Contacts — kept in sync with Admin's base workspace so Portfolio `SYS-01 ~ SYS-04` never breaks).
- **NEVER receives or syncs** any Zernio keys, social accounts, messages, comments, scheduled posts, presets, emails, calendars, or contacts from registered users (`Accounts.xlsx` / non-admin Google OAuth). Everything registered users create syncs upward to `glennardtasico@gmail.com` **ONLY**, never to `glennbot_client`!
- **Files & Spreadsheets**: Strictly locked to its own `glennbot_client` subfolder inside `GOOGLE_DRIVE_FOLDER_NAME` (cannot see Admin root files or other users' folders).
- **Automations**: Read-only mode. **Logs & Internal API (n8n)**: Hidden (`403`).

#### Tier 3 — Registered Users (`Accounts.xlsx` / non-admin Google OAuth, `role == "registered"`) — **Isolated From Each Other, Client & Admin, Synced Upward to Master Admin ONLY**
- Sees **ONLY their own data** (never sees Admin's, `glennbot_client`'s, or other registered users' accounts/data).
- **Manage APIs & Zernio**: Starts empty. Can add/activate/delete their own Zernio API key(s). Once they add a Zernio key, their own Social Medias, OAuth Connect, Schedule/Publish, Messages, Comments, Presets, and Analytics unlock live using ONLY their own Zernio key(s) — and automatically sync upward to `glennardtasico@gmail.com`! (TextBee SMS stays isolated/blocked because it is Admin's `.env` SIM device.)
- **Composio (Email, Calendar, Contacts/CRM)**: Uses the shared backend `COMPOSIO_API_KEY`, strictly scoped to `gbuser_<username>__` — isolated per user and visible/manageable by Master Admin.
- **Files & Spreadsheets**: Strictly locked to their own `<username>` subfolder inside `GOOGLE_DRIVE_FOLDER_NAME` — visible to Master Admin too.
- **Automations**: Read-only mode. **Logs & Internal API (n8n)**: Hidden (`403`).

#### Tier 4 — Shared Backend Infrastructure
- Cloudinary, Supabase/Postgres Database, Composio, and Google Drive remain shared across all accounts (raw backend secrets/keys remain hidden from non-admins).
- Keep the smooth session persistence behavior already implemented (staying logged in across expanded views / new tabs without flashing the login screen).

---

### 3. Exact Implementation Progress Already Completed in Repo
Before the account switch, **Steps 1–3** of this 3-tier rollout were implemented and verified with `python3 -m py_compile` (no syntax errors):

1. **`services/cloudinary_service.py` (DONE)**:
   - Added `ZERNIO_SCOPE_ADMIN_ALL = "__admin_all__"`, `ZERNIO_SCOPE_UNAUTH = "__unauthenticated__"`, `CURRENT_ZERNIO_SCOPE` (`contextvars.ContextVar`, default `""`), `get_current_zernio_scope()`, `set_current_zernio_scope()`, `reset_current_zernio_scope()`.
   - Centralized `USER_EXT_KEYS_LOCK`, `USER_EXT_KEYS_CACHE_PATH`, `USER_EXT_KEYS_CLOUDINARY_ID`, `USER_EXT_KEYS_STORE`, `load_registered_user_ext_keys_store()`, `save_registered_user_ext_keys_store()`, `user_has_registered_zernio_key()`, `get_owner_scope_for_zernio_key()`, `get_preferred_active_zernio_key_for_scope()`.
   - Updated `get_all_external_key_records(scope=None)`, `get_all_zernio_keys(scope=None)`, and added `get_all_zernio_keys_global()`.

2. **`routers/settings_rbac_routes.py` (DONE)**:
   - Added `CALLER_SCOPE_ADMIN_ALL = "__admin_all__"` and `_get_account_owner_username(account)`.
   - Updated `_resolve_composio_owner_scope(request, default_admin_if_none=True, for_creation=False)` (Master Admin gets `"__admin_all__"` on reads and `""` when `for_creation=True`; `client` and `/api/v1/*` always get `""`; `registered` gets `<username>`).
   - Updated `_account_belongs_to_owner_scope` to allow `"__admin_all__"`.
   - Updated `_build_registered_user_isolated_response(path, method, has_own_zernio_key=False)` so TextBee SMS stays blocked while Zernio routes run live once the registered user adds a Zernio key.
   - Updated `_internal_api_admin_rbac_middleware` to set/reset `CURRENT_ZERNIO_SCOPE` per request.

3. **`routers/auth_and_keys.py` (DONE)**:
   - Switched Manage API endpoints (`GET/POST/activate/DELETE /api/external_api/keys`) to centralized 3-tier helpers (`_cascade_cleanup_for_deleted_zernio_key`, Master Admin control over user keys, `owner_username` metadata).
   - Added `owner_scope` / `owner_username` to `/api/social/accounts` & `/api/connected_accounts` and ownership checks (`403`) to save/delete connected accounts.
   - Updated `POST /api/oauth/connect_popup/{platform}` and fixed `request: Request` signatures on `start_*_oauth`.

4. **`services/zernio_service.py` (DONE)**:
   - Updated `fetch_zernio_connected_accounts`, `evaluate_external_api_pool_status`, `get_active_zernio_key`, `refresh_connected_accounts_cache` (refreshes global DB/live cache safely without deleting other tiers' rows, tags each item with `owner_scope` / `owner_username`, returns strictly filtered slice), `get_zernio_posts_map`, and `get_zernio_commented_posts_list`.

5. **`routers/messages_routes.py`, `routers/comments_routes.py`, `routers/scheduler_routes.py`, `routers/analytics_routes.py` (DONE)**:
   - `messages_routes.py`: Background sync runs under `ZERNIO_SCOPE_ADMIN_ALL`; synthetic TextBee/Portfolio accounts gated to `("", "__admin_all__")`; `_is_conversation_allowed_for_current_scope` enforced (`403`) on thread, send, mark_read, and delete.
   - `comments_routes.py`: `sync_all_connected_posts_to_cloudinary` runs under `ZERNIO_SCOPE_ADMIN_ALL`; `dismiss_or_clear_comment_notifications` scoped to caller's connected accounts.
   - `scheduler_routes.py`: `GET/POST/DELETE /api/presets` scoped via `gbuser_<username>__` prefix + Master Admin sees/manages all; `DELETE /api/scheduled/{record_id}` checks ownership (`403`).
   - `analytics_routes.py`: `_sync_external_analytics_snapshot` refreshes under `ZERNIO_SCOPE_ADMIN_ALL`; `ANALYTICS_CACHE["by_period"]` keyed by `f"{cur_scope}:{clean_period}"` and reads strictly scoped accounts/posts/comments/analytics.

---

### 4. Remaining Work To Complete & Verify

Please pick up directly from **Step 3 finish -> Steps 4, 5, 6**:

1. **Ownership Guards on Comment Actions (`routers/comment_actions_routes.py`)**:
   - Inspect `/api/comments/reply`, `/api/comments/send_dm`, `/api/comments/like`, `/api/comments/hide`, `/api/comments/delete_reply` (and `_perform_comment_moderation`). They call `is_post_account_connected(r_dict)`, which now respects `CURRENT_ZERNIO_SCOPE`, EXCEPT check if `delete_comment_reply_endpoint` when `is_local_rep` is true or `dismiss_or_clear_comment_notifications` still allows cross-tenant access when `record_id` isn't owned — verify HTTP `403` JSONResponse is returned when a non-admin tries acting on a post outside their scope.

2. **Composio 3-Tier Master Admin Visibility (`routers/email_accounts_routes.py`, `routers/email_send_webhooks_routes.py`, `routers/calendar_sync_routes.py`, `routers/calendar_booking_routes.py`, `routers/contacts_routes.py`)**:
   - **Rule for ALL creation routes**: Pass `for_creation=True` to `_resolve_composio_owner_scope(request, default_admin_if_none=False, for_creation=True)` so Master Admin creates base `""` records (staying synced with `DASHBOARD_USER`), NEVER stamping `owner_scope="__admin_all__"`:
     - `routers/email_accounts_routes.py`: `_create_composio_oauth_link_for_provider`, `api_connect_imap_account`. Also include `owner_username: _get_account_owner_username(a)` in `GET /api/email/accounts` & `GET /api/email/discover`.
     - `routers/calendar_sync_routes.py`: `_create_composio_calendar_oauth_link`; update line ~1301 `caller_scope == ""` check to `caller_scope in ("", CALLER_SCOPE_ADMIN_ALL)`; include `owner_username` on returned calendar accounts/events.
     - `routers/calendar_booking_routes.py`: Verify Admin (`CALLER_SCOPE_ADMIN_ALL`) can also cancel/reschedule any user's event (note lines ~1074 and ~1553 have `and owner_scope != ""` — allow `owner_scope not in ("", CALLER_SCOPE_ADMIN_ALL)`!). And in `_schedule_composio_calendar_event_sync`, resolve target account within caller's scope (`__admin_all__` allows picking a user's account or Admin's default base account).
     - `routers/contacts_routes.py`:
       - Replace `== caller_scope` checks on reads/sync/update/delete/bulk-delete with `_contact_matches_caller_scope(contact, caller_scope)` (`True` if `caller_scope == CALLER_SCOPE_ADMIN_ALL`, `False` if `"__unauthenticated__"`, else `_contact_owner_scope(contact) == caller_scope`).
       - Pass `for_creation=True` on new contact creation (`_create_or_update_crm_contact_sync` when creating new), Google Contacts OAuth/import, and Apollo CSV import.
       - Preserve existing contact's owner scope when Admin edits an existing user's contact in `api_create_or_update_crm_contact` / `api_update_crm_contact`!
       - Update lines ~672 & ~698 `if refresh and caller_scope == ""` to `caller_scope in ("", CALLER_SCOPE_ADMIN_ALL)`.
       - Include `owner_username: _contact_owner_scope(c)` on returned CRM contacts.

3. **Google Drive Vault & Spreadsheets 3-Tier Visibility (`services/gdrive_service.py`, `routers/files_routes.py`, `routers/spreadsheet_routes.py`)**:
   - `services/gdrive_service.py`: Add `gdrive_list_subfolders_in_vault() -> List[Dict[str, str]]` listing all non-trashed subfolders directly inside `GOOGLE_DRIVE_FOLDER_NAME`.
   - `routers/files_routes.py`:
     - When `is_admin == True`: `GET /api/files` accepts optional `folder: str = "all"`, discovers root (`""`) + ALL `<username>` subfolders (`glennbot_client` + registered users), returns files tagged with `owner_scope` & `folder_name` (`"Root"` or `<username>`), plus `"folders": [...]` metadata for UI filtering.
     - Update `DELETE /api/files/{file_id}` so when `is_admin == True`, remaining files returned include all folders (not just `""`).
     - Ensure `GET /api/gdrive-media/{gdrive_file_id}` & download/preview work cleanly for Admin across all subfolders while non-admins remain strictly locked to their `<username>` subfolder.
   - `routers/spreadsheet_routes.py`:
     - When `is_admin == True`: `GET /api/spreadsheets` returns root + all user subfolders' workbooks tagged with `owner_scope` & `folder_name`; `GET /api/spreadsheets/{workbook_id}/sync` syncs using the target workbook's actual `owner_scope`; `POST /api/spreadsheets/save` preserves an existing user workbook's `owner_scope` if Admin edits it (or `""` for new Admin workbooks); `DELETE /api/spreadsheets/{workbook_id}` returns all remaining workbooks for Admin.
     - Non-admins (`glennbot_client` and registered users) remain strictly locked to their own `<username>` subfolder.

4. **Frontend UI Owner Tags & Admin Folder Filter (`static/js/app_core.js`, `static/js/app_files_sheets_sms.js`, `templates/partials/view_files.html`, and Email/Calendar/Contacts JS partials)**:
   - **Manage API modal (`static/js/app_core.js`)**: In `renderExternalApiKeysHistoryList`, if `item.is_user_key && item.owner_username`, show a subtle badge (`User: <username>`).
   - **Files modal (`templates/partials/view_files.html` + `static/js/app_files_sheets_sms.js`)**: Add an Admin-only folder filter bar (`All Folders`, `Root`, plus each `<username>` subfolder) shown only when `data.is_admin && data.folders?.length`, plus a folder badge (`Root` or `<username>`) next to filenames.
   - **Spreadsheets (`static/js/app_files_sheets_sms.js`)**: Append ` (${wb.owner_scope})` to `<option>` labels when Admin views user spreadsheets.
   - **Email / Calendar / Contacts**: Show subtle `(${owner_username})` badge when Admin views a registered user's connected email, calendar/meeting, or CRM contact.

5. **End-to-End Verification Before Finishing**:
   - Run `python3 -m py_compile` on all touched Python files and `node --check` on all touched JS files.
   - Write & run an isolated ASGI test script (using `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1`, mocked external HTTP calls, and `finally` cleanup so zero live Drive/Cloudinary/DB records are polluted) proving:
     1. Registered User A & User B are mutually isolated on Manage API, Zernio Socials/Messages/Comments/Posts/Presets/Analytics, Composio Email/Calendar/Contacts, and Drive Files/Spreadsheets (and get `403` on cross-tenant writes/deletes and SMS/Logs/Internal API/Automations mutations).
     2. `DASHBOARD_USER` (`glennbot_client`) & Portfolio `/api/v1/*` see ONLY original/base connected accounts (ZERO records from User A or User B!), own `glennbot_client` Drive subfolder, and read-only Automations.
     3. Master Admin (`glennardtasico@gmail.com`) sees & controls BOTH base accounts AND User A + User B across Manage API, Zernio Socials/Messages/Comments/Posts/Presets/Analytics, Composio Email/Calendar/Contacts, Drive root + all user subfolders, plus full Automations/Logs/Internal API.
   - Verify the live running app on `http://localhost:3000` in a real headless browser (`playwright-cli`) checking all 3 roles with zero console/page errors, then remove `.playwright-cli/` artifacts.

---

### 5. Recent Gemini / Hetzner PostgreSQL `pgvector` & Auto-Reply Workflow Updates (Append-Only — Added Before Account Switch)

#### A. User's Latest Reported Concern & Full Diagnosis
User's exact concern raised before account switch:
> *"hanggang ngaun hindi padin gumagana ang gemini sa automations modal, pero ung ask AI gumagana ng maayos, paki full audit naman ng JSON files ng auto reply to email, dm at post. actually nung hindi pa nating ginagawang hetzner postgresql si script.xlsx eh ayos namn sya, nag kandaleche leche na si gemini api key nung may hetzner postgresql"*

Note: User was also on **Android / Termux** needing clean SSH/git/systemctl commands to update the Hetzner VPS (`root@2.29.196.54:/opt/glennbot`, `glennbot.service`, live at `https://glennbot.2.29.196.54.sslip.io`). Always make sure Hetzner VPS runs `git pull && systemctl restart glennbot.service` so code fixes reach production, and never commit or paste raw `.env` `GEMINI_API_KEY` tokens into source control or `.md` files.

#### B. Root Causes Found & Fixed in Repo
1. **Why Create Post `Ask AI` Worked While Automations Modal Gemini Failed / Fell Back to `Script.xlsx` Verbatim**:
   - **18s vs 30s Timeout Mismatch (`services/ai_service.py`)**: Live server telemetry showed `gemini-3.5-flash` taking ~24.6s (`24570ms`). Create Post Ask AI (`/api/ai/ask`) used a `30s` timeout and succeeded, whereas Automations Modal (`POST /api/v1/ai/ask` with `force_reply_mode=True`) enforced an `18s` timeout, killing live Gemini 3.5 Flash mid-flight and cascading into `gemini-flash-latest` (HTTP 429) or `glennbot-resilient-fallback` (which copy-pasted `Script.xlsx` Column B verbatim via regex). Raised `req_timeout = 30` for reply mode too, while keeping immediate `Timeout` model failover.
   - **Silent Fallback Masked Gemini Errors (`services/ai_service.py` + `routers/automations_routes.py`)**: Previously, `/api/v1/ai/ask` fast-path unconditionally logged `HTTP 200 (In-Process FastPath)` even when Gemini errored/timed out and returned `glennbot-resilient-fallback`. Added `"fallback_used"` & `"fallback_reason"` metadata in `services/ai_service.py` and surfaced exact model name (`gemini-3.5-flash`, `gemini-3.5-flash-lite`, etc.) or `Fallback (<model>) — Gemini error: <reason>` directly inside the Automations Modal execution trace.
   - **`AQ.` Key Routing & `.env` `GEMINI_MODEL` Priority (`services/ai_service.py`, `services/rag_vector_service.py`, `routers/settings_rbac_routes.py`)**: Defaulted both `AIza...` and `AQ.` keys to Google AI Studio `generativelanguage.googleapis.com` unless `GEMINI_API_MODE=vertex` is explicitly set (stopping spurious Vertex HTTP 403 `aiplatform.googleapis.com` errors). Honored `.env` `GEMINI_MODEL` first across all endpoints, added `_extract_gemini_non_thought_text` for Gemini 3.5 thought parts + `maxOutputTokens: 4096`, added multi-key pool rotation (`GEMINI_API_KEY` + `GEMINI_BACKUP_API_KEYS` + UI Backup Pool) with `mark_gemini_key_cooldown(..., 60.0)` on HTTP 429 across **all** callers (`ai_service.py`, `rag_vector_service.py` `:embedContent`, and `"Ask AI (.JSON)"` in `settings_rbac_routes.py`). Also fixed `rag_vector_service.py` `_get_gemini_api_key()` / `embed_text_via_gemini()` so it resolves from `get_gemini_api_key_pool()` instead of aborting when only backup keys exist, skips embeddings on empty tables, and fixes `extract_script_rows_from_workbook` / `list_rag_chunks_as_script_rows` (`ImportError`/`NameError` fixes).
2. **Broken Inline IIFE `jsonBody` & Duplicate RAG Lookup in Automations Modal (`routers/automations_routes.py`)**:
   - `_eval_single_n8n_js_token` previously intercepted any `(() => ...)` IIFE (used by `Read Script.xlsx Sheet1` `POST /api/v1/rag/search` `jsonBody`) and returned `""`. Upgraded `_eval_single_n8n_js_token` to evaluate `(() => ...)` / `function(...)` IIFEs cleanly via Node.js with `$json`, `$input`, and `$('...')` context.
   - Updated `_score_script_rows_py` so whenever `Read Script.xlsx Sheet1` returns a `/api/v1/rag/search` response dict (`"search_engine" in script_sheet or "pgvector_enabled" in script_sheet`), Python reuses `matches` and **never** fires a duplicate second Gemini embedding call.
3. **Dynamic `Test Run` IF-Filter Mismatches (`routers/internal_api_routes.py`)**:
   - `_build_dynamic_test_payload_for_workflow` previously defaulted DM `Test Run` `account_name` to `"GlennBot Official Page"` (which failed `Filter GlennBot Automations DMs`) and could fall back to `glennardtasico@gmail.com` on Email `Test Run` (failing `Filter GlennBot Automations Emails`). Updated DM test default to `cond_map.get("account_name") or "GlennBot Automations"` and Email test lookup to honor `glennard.tasico.va@gmail.com` when required.
4. **Full Audit Fixes Across the 3 Auto-Reply Workflows**:
   - **Auto reply to post (`Auto reply to post (GlennBot Automations)`)**: Stored dynamically in DB/Cloudinary (no standalone template file in repo root) and normalized via `_auto_inject_credentials_into_workflow_json` (`routers/internal_api_routes.py`) + executed via `routers/automations_routes.py` (`sync_gdrive=false` on `Conversations.xlsx`, `/api/v1/rag/search` on `Script.xlsx`, `score >= 18`). Note: Verify live saved Post workflow JSON in Automations Modal / Internal API after deploy in case an old DB copy needs re-save to trigger `_auto_inject_credentials_into_workflow_json`.
   - **Auto reply to DM (`Portfolio_SYS02_Auto_Reply_DM_Workflow.json`)**: Aligned `topScriptMatches` / `hasScriptMatch` scoring threshold in `Build DM Thread ID & Pipe Conversation` from `score >= 8` -> `score >= 18` to match Python & Email engines so spurious single-word matches don't hijack DM replies.
   - **Auto reply to email (`Portfolio_SYS02_Auto_Reply_Email_Workflow.json`)**: Unified all `X-API-Key` placeholders to `gb_live_YOUR_GLENNBOT_API_KEY`; added `retryOnFail: true`, `maxTries: 2`, `waitBetweenTries: 1500`, `onError: "continueRegularOutput"` on `Ask Gemini 3.5 Flash AI Agent`; upgraded `Supabase FIFO Email Queue` and `Complete & Release Turn` to portable `pg` + `/api/v1/automations/supabase-queue/*` HTTP fallback; added Tagalog keyword mappings + Damerau-Levenshtein typo tolerance (`wordSimilarity`) + `matchedScriptRow`/`matchedScriptKeywords`/`matchedScriptGuide` outputs to `Build Email Thread ID & Pipe Conversation`; and hardened `Format Email Reply & Update Sheet3 Pipe History` with speaker-prefix stripping + `"apologies for the brief delay"` guard.

#### C. Verification & Deployment Checklist for Next Session
- **Unit tests**: Keep `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1 python3 -m unittest tests/test_pgvector_rag.py tests/test_automations_paused_and_n8n_dispatch.py -v` passing.
- **To push fixes live to Hetzner VPS (works from Android Termux SSH)**:
  1. Push local repo commits to origin, then SSH into `root@2.29.196.54`, `cd /opt/glennbot && git pull && systemctl restart glennbot.service`.
  2. Re-upload or click **Save** on the updated Auto-Reply JSONs (`Auto reply to DM`, `Auto reply to email`, and confirm `Auto reply to post`) in Automations Modal so PostgreSQL/Cloudinary stores the audited JSONs.
  3. If Gemini still shows `HTTP 429` or `403` in Automations Modal trace (`POST /api/v1/ai/ask -> Fallback (...) — Gemini error: ...`), verify `.env` `GEMINI_API_KEY` and `GEMINI_MODEL` on the VPS (ensuring Google AI Studio project billing/free-tier quota is active for both `generateContent` and `gemini-embedding-001`) and restart `glennbot.service`. Note: `GEMINI_BACKUP_API_KEYS` / multi-key failover pool & cooldown rotation was completely removed per user request so all endpoints strictly use the single `.env` `GEMINI_API_KEY` via `get_gemini_api_key()`.
  4. **3-Tier RBAC Rollout Status (COMPLETED & VERIFIED)**: All Section 4 Steps 1–5 (`comment_actions_routes.py`, Composio 3-Tier Master Admin visibility, Drive/Spreadsheets folder visibility, Frontend owner badges + `window.gbCurrentAuthUser` admin detection fix, 41/41 isolated ASGI unit tests, and 3-role headless Chromium browser verification) are complete and passing. Ready to deploy via `git pull && systemctl restart glennbot.service` on Hetzner VPS.

---

### 6. Latest Active Workstream — VAPI "Calls" Modal (Where We Left Off)

#### A. What Is Already Built & Verified in the Repo
All VAPI features live in:
- **Backend**: `routers/vapi_routes.py` (strictly Admin-only via `_require_vapi_admin`; never leaks `VAPI_PRIVATE_KEY` to the browser; reads credentials strictly from env vars `VAPI_PRIVATE_KEY`, `VAPI_PUBLIC_KEY`, `VAPI_ASSISTANT_ID`, optional `VAPI_BASE_URL` — listed empty in `.env.example`).
- **UI & Client JS**: `templates/partials/view_calls.html`, `static/js/app_vapi_calls.js` (loaded in `templates/index.html` as `?v=20261220_vapi5`).
- **Unit Tests**: `tests/test_vapi_calls.py` (run with `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1 python3 -m unittest tests/test_vapi_calls.py -v`).

Implemented endpoints & features:
1. **`GET /api/vapi/config`**: Returns `configured` flags, `public_key`, `assistant_id`, and cached assistant summary (never returns `VAPI_PRIVATE_KEY`).
2. **`GET /api/vapi/calls` & `GET /api/vapi/calls/{call_id}`**: Live fetches call logs, transcripts, recordings, metrics (`total_calls`, `completed_calls`, `avg_duration_seconds`, `total_cost`) directly from `https://api.vapi.ai/call` (NOT stored in GlennBot's database).
   - *Note*: `GET /api/vapi/calls` currently queries `/call?limit={limit}` **without** an `assistantId` filter. If multiple assistants share one VAPI account, old calls/cost from other assistants will appear unless an `assistantId` filter is added.
3. **Assistant Prompt Editor + 1-Click `Script.xlsx` Hybrid Sync**:
   - `GET /api/vapi/assistant`, `PATCH /api/vapi/assistant`, `GET /api/vapi/script-prompt`.
   - Live First Message + System Prompt editor, `Reload` / `Revert` / `Save to VAPI` buttons in the header (kept clear of bottom-right toast overlays), `Sync Script.xlsx into Prompt` & `Voice + Script Template` buttons, and `Auto-extract verified Email & Lead JSON via VAPI Analysis (for n8n / Automations)` toggle (`analysisPlan.structuredDataPlan`).
4. **Spoken-Email Normalizer, Taglish Particle Scrubbing & Inline Editable n8n Card**:
   - Fixes spoken email transcription issues (standalone `.`, `co`/`con` TLD confusion, Tagalog prefix gluing like `naglenardtasiko` / `ayglennardtasiko`) and performs phonetic canonical matching against known emails from `Script.xlsx` / Workspace / Contacts.
   - **Automation-Ready Contact Data (n8n)** card in Call Detail & Transcript with inline editable email input, clickable candidate chips, `Check Spelling` / `Matched Script.xlsx` badges, and `Copy n8n JSON`.
5. **Hardened 3-Step Stop-and-Spell Verification Protocol** in `_build_default_voice_script_template` (`routers/vapi_routes.py`) so VAPI enforces letter-by-letter email spelling & read-back confirmation even if the caller says Name, Phone, and Email in one sentence.

#### B. Exact Production State & Where We Stopped
- User updated `/opt/glennbot/.env` on Hetzner with a **brand-new VAPI account & Assistant ID** (do NOT store raw keys in `.md` or repo files).
- Verified directly against the VAPI API from Hetzner that the new key returns **`VAPI_CALLS_RETURNED: 0` (`ASSISTANT_IDS: []`)**.
- **Bug we caught right before switching accounts**: The helper SSH restart command grabbed `glennbot-autodeploy.service` (`inactive`) instead of **`glennbot.service`**, so the live site still showed old logs and total cost until `glennbot.service` is restarted:
  ```bash
  ssh root@2.29.196.54 "systemctl restart glennbot.service && systemctl is-active glennbot.service"
  ```
- **Next steps to continue on the VAPI "Calls" modal**:
  1. Confirm the live **Calls → VAPI** view shows `0` calls, `$0.00` cost, and the new Assistant ID after restarting `glennbot.service` (and confirm the user sees `active`).
  2. Use **Calls → VAPI → Prompt Editor** (`Voice + Script Template` / `Sync Script.xlsx into Prompt` → `Save to VAPI`) to push the 3-step Stop-and-Spell email verification prompt + `Script.xlsx` knowledge + structured data extraction plan (`analysisPlan.structuredDataPlan`) to the new VAPI assistant, then place a live WebRTC test call to verify transcript normalization & `Automation-Ready Contact Data (n8n)`.
  3. **(Planned Next Discussion / Feature — Not Built Yet)**: Connect **VAPI Tools** to GlennBot's **Calendar Modal** for live appointment booking! We already discussed VAPI Tools vs. custom backend code (hybrid is best). GlennBot **already has** calendar endpoints ready to reuse/wrap:
     - `GET /api/calendar/events` (`routers/calendar_sync_routes.py`)
     - `POST /api/calendar/events`, `POST /api/calendar/events/{event_id}/reschedule`, `POST /api/calendar/events/{event_id}/cancel` (`routers/calendar_booking_routes.py`)
     - `POST /api/v1/calendar/schedule` (`routers/calendar_booking_routes.py`)
  4. Optional polish if user asks: add `assistantId` filtering on `GET /api/vapi/calls` so logs & total cost strictly reflect the configured `VAPI_ASSISTANT_ID`.

#### C. Historical Quick Prompt (VAPI "Calls" Modal)
> *(See Section 7 below for the latest December 2026 handoff state — VAPI calendar booking tools, Triggers, Hard Logout, Lazy Tab Performance Optimization, and Custom Domain `glennardtasico.com`.)*

---

### 7. Latest Completed Milestones & Exact Current State (Dec 28, 2026 — Where We Left Off)

#### A. Frontend Lazy Tab Loading + Live Badge-Counts API + GPU CSS Optimization (COMPLETED & VERIFIED IN REPO — Pending Push/Pull to Hetzner VPS)
Built specifically to eliminate GUI lag and protect the 1GB RAM Hetzner VPS (`ubuntu-1gb-hel1-1`) as multi-user SaaS traffic grows — with **ZERO impact on 24/7 backend automations** and **100% live sidebar badges/unread alerts**:
1. **Ultra-Lightweight Live Badge-Counts API (`routers/settings_rbac_routes.py`, `routers/health.py`)**:
   - Added `GET /api/dashboard/badge-counts` (`_compute_dashboard_badge_counts_snapshot`) bypassing `_build_registered_user_isolated_response` via `"/api/dashboard/"` in `bypass_prefixes` so it enforces its own strict per-module multi-tenant RBAC isolation.
   - Pure in-memory / fast local state counts (**ZERO external Google Drive, Zernio, or Composio HTTP calls**). Returns `queue_count`, `comments_unread`, `comments_total`, `messages_unread`, `messages_total`, `email_accounts_count`, `email_unread`, `email_latest_seq`, `email_events`, `contacts_count`, `files_count`, `spreadsheets_count`, `social_accounts_count`, `isolated`, `ts`.
   - Excluded `/api/dashboard/badge-counts` from noisy runtime log capture in `routers/health.py` (`append_python_runtime_log`).
2. **True Lazy Tab Loading & Active-Tab-Only Polling (`static/js/app_files_sheets_sms.js`, `static/js/app_automations.js`, `templates/index.html`)**:
   - **Boot Waterfall Eliminated**: Replaced the 10-call startup waterfall in `unlockGlennBotDashboardWithSession` with `pollDashboardBadgeCounts(true)` + ONLY the active tab's loader (default `scheduler` only calls `fetchSocialAccounts()`). All other tabs lazy-load on click via `switchTab()` in `static/js/app_core.js`.
   - **Live Badges & Cross-Tab Alerts Preserved**: Single lightweight `pollDashboardBadgeCounts(false)` runs every `6000ms` (only when `!document.hidden` and authenticated), updating all sidebar badges (`#queue-badge`, `#comments-unread-badge`, `#comments-total-badge`, `#messages-unread-badge`, `#messages-total-badge`, `#email-unread-badge`, `#email-accounts-badge`, `#contacts-total-badge`, `#files-total-badge`, `#spreadsheet-total-badge`, `#analytics-pages-badge`, `#header-connected-badge`) and triggering `playNotificationSound(false)` + toast / `handleIncomingRealtimeEmailEvent(evt)` whenever new unread Comments, Messages, or Emails arrive while on another tab.
   - **Active-Tab-Only Pollers + `document.hidden` Guards**:
     - Eliminated the old `650ms` busy-loop poller and off-tab Google Drive sync storm!
     - `startSpreadsheetLiveAutoSyncPoller` now enforces `_isSpreadsheetTabVisibleForAutoSync()` (`!document.hidden` AND `activeTab === 'spreadsheet'` or popout `spreadsheet`) at `2500ms`.
     - Comments (`2500ms`), Messages (`2500ms`), Email Inbox (`15000ms`), Email Realtime Webhooks (`4000ms`), Calendar/Queue/Analytics (`15000ms`), and Automations Live Executions (`pollAutomationsCanvasLiveExecutions` in `static/js/app_automations.js`) all pause when `document.hidden` or when on a different tab.
3. **Lighter GPU Compositing (`static/css/style.css`, `templates/index.html`)**:
   - Removed `background-attachment: fixed;` from `body` and replaced expensive `backdrop-filter: blur(16px)` on persistent `.glass-panel` panels with crisp `background: rgba(15, 23, 42, 0.92)` while retaining `backdrop-filter: blur(12px)` only on `.gb-modal-box.glass-panel` modals.
   - Bumped asset cache-busting query versions in `templates/index.html`: `style.css?v=20261228_perf_v1`, `app_files_sheets_sms.js?v=20261228_lazy_perf_v1`, `app_automations.js?v=20261228_lazy_perf_v1`.
4. **Tests & Browser Verification (ALL PASSING)**:
   - Added `tests/test_dashboard_badge_counts_perf.py` and updated version assertions in `tests/test_logout_hard_reload.py`.
   - Verified `15/15` tests pass (`test_dashboard_badge_counts_perf.py`, `test_popout_performance_optimization.py`, `test_rbac_3tier_isolation.py`, `test_logout_hard_reload.py`) and verified in headless Chromium (`playwright-cli`) with `0` console errors and live sidebar badges rendering cleanly.

#### B. Custom Domain Migration (`glennardtasico.com` & `app.glennardtasico.com`) — LIVE ON HETZNER CADDY
- User purchased **`glennardtasico.com`** on **Cloudflare Registrar** ($11.17/yr, active until Dec 29, 2027) and configured Cloudflare `A` records (`@`, `www`, `app` → `2.29.196.54`).
- Updated `/etc/caddy/Caddyfile` on Hetzner VPS (`root@2.29.196.54`, backup at `/etc/caddy/Caddyfile.bak`) so:
  - **`https://glennardtasico.com`** → Portfolio (`127.0.0.1:8000`, with `www.glennardtasico.com` permanently redirecting to apex)
  - **`https://app.glennardtasico.com`** → GlennBot Automations SaaS (`127.0.0.1:3000`)
  - All legacy `sslip.io` hostnames (`glennbot.2.29.196.54.sslip.io`, `glennard-tasico.2.29.196.54.sslip.io`, `portfolio.2.29.196.54.sslip.io`, `bidfit.2.29.196.54.sslip.io`) remain active in parallel for zero downtime.
- **Pending / Optional Next Tasks** (do only when user requests):
  1. **Deploy latest GlennBot lazy-loading optimization to Hetzner VPS**: push repo changes to GitHub, then run:
     ```bash
     ssh root@2.29.196.54 "cd /opt/glennbot && git pull && systemctl restart glennbot.service && systemctl is-active glennbot.service"
     ```
  2. **Switch internal default URLs from `sslip.io` to `glennardtasico.com` / `app.glennardtasico.com`** when user is ready to migrate OAuth/Webhooks (`core/config.py` `HETZNER_PRODUCTION_URL` / `HETZNER_PORTFOLIO_URL`, `static/js/app_automations.js`, `/opt/glennbot/.env` `PUBLIC_APP_URL`, plus external OAuth/Webhook callbacks in Composio/Google, Zernio/Meta, VAPI, PayPal).
  3. **Optional**: Add `bidfit.glennardtasico.com` (Cloudflare `A` record `bidfit` → `2.29.196.54` + add to `127.0.0.1:3010` Caddy block) and/or free Cloudflare Email Routing (`contact@glennardtasico.com`).

#### C. Latest Copy-Paste Prompt for New AI Studio Account
> *"Read `/GLENNBOT_HANDOFF_PROMPT.md` (especially Sections 1, 1A, 1B, and 7). We are continuing work on **GlennBot Automations** (`main.py` FastAPI SaaS, port `3000` dev, Hetzner VPS `2.29.196.54` at `/opt/glennbot`, unit **`glennbot.service`** — never restart `glennbot-autodeploy.service` and never touch Portfolio's `.env`). Our live custom domain on Cloudflare + Hetzner Caddy is now **`https://glennardtasico.com`** (Portfolio, port `8000`, repo `Glennard-Tasico`) and **`https://app.glennardtasico.com`** (GlennBot SaaS, port `3000`), with legacy `sslip.io` URLs (`glennbot.2.29.196.54.sslip.io`, `glennard-tasico.2.29.196.54.sslip.io`, `bidfit.2.29.196.54.sslip.io` on port `3010` / repo `Upwork-Job-Analyzer`) still active in parallel for zero-downtime compatibility. We just completed and verified the Frontend Lazy Tab Loading + Active-Tab-Only Polling + `/api/dashboard/badge-counts` live badge API + lighter GPU CSS optimization (`tests/test_dashboard_badge_counts_perf.py` passing) and migrated the VPS Caddyfile to `glennardtasico.com` / `app.glennardtasico.com`. Wait for my next instruction before editing any files."*


