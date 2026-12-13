# GlennBot Automations — Account Handoff & Continuation Prompt

> **How to use this file:** Copy the entire prompt inside the section **"COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT"** below (or tell the new AI Studio assistant: *"Read `/GLENNBOT_HANDOFF_PROMPT.md` and continue from where we left off"*).

---

## COPY-PASTE PROMPT FOR NEW AI STUDIO ACCOUNT

I am continuing development on **GlennBot Automations** (`main.py` FastAPI SaaS running on port `3000` in dev / currently deployed on **Hetzner** in production). Please read this entire brief and inspect the referenced files before editing anything.

### 1. Overall Ecosystem Purpose
**GlennBot Automations** is the central omnichannel automation backend & dashboard connected to:
1. **Portfolio Website (SYS-01 ~ SYS-04)**:
   - Uses `.env` `DASHBOARD_USER=glennbot_client` / `DASHBOARD_USER_ID=glennbot_client` and `/api/v1/*` (`X-API-Key`) for live showcases, Portfolio live DMs (`fb_live_`, `ig_live_`, `wa_live_`, `portfolio_`), comments, email compose/batch (`SYS-03`), PayPal paid customer workflow (`SYS-04`), and calendar booking (`SYS-01 ~ SYS-02`).
   - **Critical rule**: Adding new registered users or user accounts in GlennBot MUST NEVER disrupt, clear, or pollute Portfolio `SYS-01 ~ SYS-04` or `.env` `DASHBOARD_USER` (`glennbot_client`).
2. **Upwork Fit Engine / n8n Workflows & Internal API (`/api/internal-api/*` + `/api/v1/*`)**:
   - Integrates visual n8n workflows (`View 11: Automations`), Internal API keys, and webhooks for automated outreach, CRM lead ingestion, email/social triggers, and job-fit pipelines.
3. **Production Deployment (Hetzner)**:
   - Persistent backend infrastructure shared across the platform: **PostgreSQL / Supabase** (`core/database.py`), **Cloudinary** (`services/cloudinary_service.py`), **Composio** (Email/Calendar/Google Contacts OAuth & sync), **Zernio** (`services/zernio_service.py` — multi-key social media & unified inbox), **TextBee.dev** (SIM SMS Gateway), and **Google Drive Vault** (`services/gdrive_service.py` — root folder `GOOGLE_DRIVE_FOLDER_NAME` + `Accounts.xlsx` user registry).
   - Never pollute live `Accounts.xlsx` on Google Drive, live Cloudinary JSON configs, or live DB rows during testing (always use `GLENNBOT_SKIP_GDRIVE_ACCOUNT_SYNC=1`, mock external APIs in tests, and clean up test DB rows/memory stores in `finally`).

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
