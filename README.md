# ShikharOS (PersonalOS) — All-in-One Life & Work MCP

Unified personal operating system built with **FastAPI + SQLAlchemy (PostgreSQL / SQLite)**, a **StreamableHTTP MCP server (`42` tools)** supporting **OAuth 2.1** (for `gemini.google.com` Custom Apps) and **Bearer auth** (for Gemini CLI), an **Editorial Web Dashboard with live SSE sync**, a **battery-optimized macOS Menu Bar & Continuity daemon (`mac/`)**, and a **Kotlin Android companion (`android/`)**.

## Unified Modules
- **Money, Subscriptions & Splits:** Bank/UPI transaction ingestion (`Android notifications` + manual), category budgets, recurring **Subscriptions & Bills**, and **"Who Owes Whom" IOU Splits**.
- **Tasks & Reminders:** Prioritized **Tasks (`P0–P3` across Projects)** + recurring **Reminders** (`daily`, `weekly`, `monthly`, `yearly`) synced to Android exact alarms via Firebase Cloud Messaging.
- **Second Brain:** Searchable **Notes** and **Bookmarks / Reading List** (including via Android Share Sheet).
- **Habits:** Daily **Habit Streaks** with target counts and consecutive-day tracking.
- **WhatsApp Sync & Triage:**
  - Live Android capture of **WhatsApp** and **WhatsApp Business** notifications using individual `MessagingStyle` bundles so multi-message unread stacks stay separated without duplicating, plus **chat `.txt` export import**.
  - **Inbox** grouped per chat, **Needs Action** detection for **unread** asks (`money`, `time`, `request`), idempotent one-tap **message → task** (keyed per message ID and auto-marked read), **chat mute/unmute**, server-side deduplication (`POST /v1/whatsapp/dedup`), and automatic retention pruning (`WHATSAPP_RETENTION_DAYS`, default `90`, `0` keeps forever).
- **Renewals (passport, insurance, licence):** Tracked with `yearly` reminders.
- **Cross-OS Intelligence:** Universal `search_everything` across all modules and a unified `daily_briefing`.
- **Ecosystem Continuity (Apple-style across Mac ↔ Android ↔ Web):**
  - **Universal Clipboard:** Instant sync of text, links, and code snippets across Mac (`pbcopy`/`pbpaste`), Android, Web Dashboard, and Gemini (`pinned` items + deduplicated history).
  - **Handoff ("Continue Elsewhere"):** Send browser tabs, URLs, or text snippets from Mac, Android Share Sheet, Web, or Gemini directly to your other devices (delivered over live SSE to Mac/Web and high-priority FCM push notifications to Android).
  - **AirDrop File & Photo Drop:** Share images, PDFs, screenshots, or files (up to 5 MB) seamlessly across Android Share Sheet, Mac Menu Bar (`Downloads/ShikharOS Drops`), and Web Dashboard.
  - **Mirrored Phone Alerts & Find My Ping:** Live device registry (online status, battery %, active app), one-tap **Ping / Ring**, and real-time Android WhatsApp/Finance notification mirroring to Mac & Web (with OTP filtering).
  - **Battery-Optimized Sync:** Mac uses `NSPasteboard.changeCount` O(1) checks, sleep/wake pause, Low Power Mode backoff, and zero polling when SSE is connected; Android uses FCM push (zero background polling) + battery-aware debounced heartbeats & 30-min `WorkManager` fallback.

## Web Dashboard
Served at `/` ([`app/static/index.html`](app/static/index.html) with [`app/static/logo.png`](app/static/logo.png)):
- **8 Tabs:** `Overview`, `Continuity`, `Money & Splits`, `Tasks & Reminders`, `Notes & Links`, `Habits`, `WhatsApp`, and `Gemini (42)`.
- Real-time SSE updates (`/v1/continuity/stream`) keep Clipboard, Handoff, Drops, Mirrored Alerts, and Device Ping status live without refreshing.
- Authenticate in the top dock using `API_BEARER_TOKEN` and query across every module via global search.

## MCP Tools (42)
- **Finance, Subscriptions & Splits (11):** `get_transactions`, `add_expense`, `recategorize_transaction`, `monthly_spending`, `set_budget`, `budget_status`, `add_subscription`, `list_subscriptions`, `add_split`, `split_balances`, `settle_split`
- **Tasks & Reminders (6):** `create_reminder`, `list_reminders`, `complete_reminder`, `add_task`, `list_tasks`, `update_task_status`
- **Second Brain (6):** `save_note`, `search_notes`, `list_notes`, `save_bookmark`, `list_bookmarks`, `mark_bookmark_read`
- **Habits (2):** `log_habit`, `habit_streaks`
- **WhatsApp (7):** `whatsapp_inbox`, `whatsapp_action_items`, `whatsapp_to_task`, `mute_whatsapp_chat`, `list_whatsapp_messages`, `search_whatsapp`, `mark_whatsapp_read`
- **Ecosystem Continuity (8):** `get_clipboard`, `set_clipboard`, `send_handoff`, `list_handoffs`, `list_devices`, `ping_device`, `list_drops`, `list_mirrored_notifications`
- **Cross-OS (2):** `search_everything`, `daily_briefing`

## Mac Productivity Suite (`mac/`)
Lightweight native AppKit apps sharing `~/.config/shikharos/config.json` (compile all four in seconds with `./mac/build_all.sh`):
- **Continuity Hub (`mac/ShikharOSMenu.swift` → `mac/build/ShikharOSMenu`):** Live SSE Menu Bar hub (`❖ OS`) for bi-directional Universal Clipboard (`NSPasteboard.changeCount`), pending Handoffs, active browser tab handoff, AirDrop file drops, phone alert mirroring, battery telemetry, and Find My Ping alerts.
- **Quick Command Spotlight (`mac/ShikharOSSpotlight.swift` → `mac/build/ShikharOSSpotlight`):** Global `⌥Space` floating command bar (`⌘OS`) — capture tasks (`t Review PR @Work !P0`), exact-alarm Android reminders (`r Call recruiter in 30m`), expenses (`e 420 Blue Tokai`), notes (`n Idea | body`), bookmarks (`b`), Handoffs (`h`), or universal search (`? keyword`).
- **Deep Work Focus Timer (`mac/ShikharOSFocus.swift` → `mac/build/ShikharOSFocus`):** Menu bar Pomodoro/deep-work sprint timer (`⏱ 25:00` / `50m`) that locks onto any open ShikharOS Task and auto-logs completed sprints to your daily **`Deep Work`** habit streak (zero idle timers when stopped).
- **Drop Shelf & Screenshot Auto-AirDrop (`mac/ShikharOSShelf.swift` → `mac/build/ShikharOSShelf`):** Uses kernel `kqueue` events (`0%` polling) on your screenshot folder to auto-AirDrop new screenshots (`Cmd+Shift+3/4/5`) to Android & Web, plus a floating drag-and-drop shelf (`📦 Shelf`).
- **Headless Continuity Daemon & CLI (`mac/continuity_agent.py`):** Zero-dependency Python 3 daemon supporting real-time SSE + bidirectional `pbcopy`/`pbpaste` sync, active Safari/Chrome/Arc tab handoffs (`handoff --tab`), Find My ping sounds, and `LaunchAgent` autostart:
  ```bash
  python3 mac/continuity_agent.py configure
  python3 mac/continuity_agent.py install-launchagent   # or `daemon`
  ```

## Android Companion (`android/`)
Kotlin app (`com.personal.os`, `minSdk 26`, `targetSdk 35`, `v0.3.0`) with **Overview**, **Continuity**, **Tasks**, **Money & Splits**, **Notes & Links**, **Habits**, **WhatsApp**, and **Settings** screens:
- **Notification Capture:** Uses `NotificationListenerService` + `WorkManager` offline retries and automatic OTP filtering. Toggle capture per app in **Settings** (`Google Messages`, `Samsung Messages`, and `WhatsApp` enabled by default; optional `WhatsApp Business`, `Google Pay`, `PhonePe`, `Paytm` — must match `ALLOWED_PACKAGES` in [`app/api.py`](app/api.py)).
- **Reminders & Alarms:** Registers FCM device tokens and schedules exact local alarms (`AlarmManager` + boot reschedule) with Snooze / Complete notification actions.
- **Share Sheet & Continuity:** Share any URL, text, **photo, PDF, or file** from other Android apps directly into **PersonalOS** to **Send via Handoff**, **AirDrop to Mac / Web**, **Copy to Universal Clipboard**, or save as a Bookmark, Note, or Task. Receives Handoffs, Clipboard pushes, Drops, and Find My pings via FCM push notifications.

### Build & Install APK
> **Note:** Firebase Messaging requires your own `android/app/google-services.json` (git-ignored).

1. Open `android/` in Android Studio and run, **or** build from the CLI:
   ```bash
   cd android
   gradle assembleDebug
   ```
   Output APK: `android/app/build/outputs/apk/debug/app-debug.apk`
2. Sideload via ADB:
   ```bash
   adb install -r android/app/build/outputs/apk/debug/app-debug.apk
   ```
3. In the app's **Settings**, set your HTTPS server URL and `DEVICE_BEARER_TOKEN`, then grant **Notification Access**, **Notifications**, **Exact Alarms**, and **Unrestricted Battery**.

## Run Locally (Docker Compose)
1. Copy `.env.example` to `.env` and set strong random secrets (`openssl rand -hex 32`), including `OAUTH_ADMIN_PASSCODE`.
2. Start PostgreSQL + Unified Gateway:
   ```bash
   docker compose up --build
   ```
3. Open `http://localhost:8000` in your browser and enter `API_BEARER_TOKEN`.

### Key Environment Variables (`.env`)
| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy connection string | `sqlite:///./personalos.db` |
| `API_BEARER_TOKEN` | Web dashboard & REST API auth | *(required in prod)* |
| `DEVICE_BEARER_TOKEN` | Android companion ingest & sync auth | *(required in prod)* |
| `MCP_BEARER_TOKEN` | Static Bearer auth for MCP clients | *(required in prod)* |
| `OAUTH_ADMIN_PASSCODE` | Passcode for OAuth 2.1 `/oauth/authorize` | *(required in prod)* |
| `PUBLIC_BASE_URL` | Public origin (`https://...`) for OAuth metadata | `http://localhost:8000` |
| `TIMEZONE` | Calendar timezone for dates, budgets & summaries | `Asia/Kolkata` |
| `DEFAULT_CURRENCY` | Default currency code | `INR` |
| `WHATSAPP_RETENTION_DAYS` | Auto-purge WhatsApp messages older than N days (`0` disables) | `90` |
| `REDACT_RAW_NOTIFICATIONS` | Store redacted placeholders instead of raw bodies | `false` |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | Raw JSON or base64 service account for FCM push | `""` |

## Host with HTTPS & Connect to Gemini
1. Deploy over HTTPS using [`render.yaml`](render.yaml) (Render Blueprint) or a local Cloudflare Quick Tunnel via [`scripts/run_tunnel.sh`](scripts/run_tunnel.sh). The server refuses to start on a public `https://` URL while any default/placeholder secret (`dev-*`, `replace-with*`, `change-me*`) is still set.
2. **Gemini Web/Mobile (`gemini.google.com`):** Go to **Settings → Connected Apps → Custom Apps → Add**, enter `https://YOUR-HTTPS-HOST/mcp`, and authorize via `OAUTH_ADMIN_PASSCODE`.
3. **Gemini CLI:** See [`gemini-cli.example.json`](gemini-cli.example.json) or run:
   ```bash
   gemini mcp add --transport http \
     --header "Authorization: Bearer YOUR_MCP_BEARER_TOKEN" \
     personal-os https://YOUR-HTTPS-HOST/mcp --scope user
   ```

## Tests
```bash
pip install -r requirements-dev.txt
pytest
```

## Project Structure
- `app/` — FastAPI app (`main.py`, `api.py`, `mcp_server.py`, `oauth.py`, `events.py`, `services.py`, `models.py`, `parser.py`, `push.py`, `security.py`, `config.py`) and web UI (`app/static/index.html`, `app/static/logo.png`)
- `mac/` — Native macOS Menu Bar app (`ShikharOSMenu.swift`) and Continuity daemon/CLI (`continuity_agent.py`)
- `android/` — Kotlin Android companion app and Gradle build configuration
- `tests/` — Pytest suite covering API routes, gateway/OAuth, parser, and daily-use edge cases
- `scripts/run_tunnel.sh` — Cloudflare Quick Tunnel helper for local HTTPS testing
