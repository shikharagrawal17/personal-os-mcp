# PersonalOS — Personal Use MCP Connector for Gemini

Full personal connector stack: **FastAPI + SQLAlchemy (PostgreSQL / SQLite)**, **StreamableHTTP MCP server** with **both OAuth 2.1 (for `gemini.google.com` Custom Apps) and Bearer token auth (for Gemini CLI)**, a **Web Dashboard UI**, and a **Kotlin Android notification companion**.

## What is included
- **Unified Gateway (`app/main.py`)** on one port (`8000`):
  - `/` — PersonalOS Web Dashboard & "Connect to Gemini" tab
  - `/health`, `/docs`, `/v1/*` — REST API for expenses, budgets, reminders, notes, habits, and Android ingestion
  - `/.well-known/*`, `/oauth/*` — OAuth 2.1 + RFC 7591 Dynamic Client Registration + PKCE (`S256`) for **Gemini Web/Mobile Custom Apps**
  - `/mcp` — StreamableHTTP MCP endpoint (**15 tools**) accepting either OAuth tokens or static `MCP_BEARER_TOKEN`
- **Smart Parser & Auto-Categorizer (`app/parser.py`, `app/categorizer.py`)**: Extracts INR/USD amounts, direction, merchant, reference IDs, recurring hints, and filters OTP-like messages.
- **Android Companion (`android/`)**: Opt-in `NotificationListenerService` (default: Google Messages only) with connection health check and TLS enforcement.

## MCP Tools (15)
- **Finance & Budgets**: `get_transactions`, `add_expense`, `recategorize_transaction`, `monthly_spending`, `set_budget`, `budget_status`
- **Reminders**: `create_reminder`, `list_reminders`, `complete_reminder` (auto-schedules daily/weekly/monthly recurrences)
- **Second Brain (Notes)**: `save_note`, `search_notes`, `list_notes`
- **Habits & Briefing**: `log_habit`, `habit_streaks`, `daily_briefing`

## Run locally (Docker Compose)
1. Copy `.env.example` to `.env` (or use the generated `.env`) and set strong random secrets (`openssl rand -hex 32`), including `OAUTH_ADMIN_PASSCODE`.
2. Start PostgreSQL + Unified Gateway:
   ```bash
   docker compose up --build
   ```
3. Open `http://localhost:8000` in your browser (enter `API_BEARER_TOKEN` to view the dashboard).

## Host with HTTPS & Connect to Gemini
1. **Expose over HTTPS** (pick one):
   - Quick test tunnel: `./scripts/run_tunnel.sh` (requires `brew install cloudflared`), then set `PUBLIC_BASE_URL` in `.env` to the `https://*.trycloudflare.com` URL and restart.
   - Cloud Run: `./scripts/deploy_cloudrun.sh YOUR_GCP_PROJECT_ID us-central1` (attach a managed Postgres `DATABASE_URL` and env vars).
   - Render: Blueprint included in `render.yaml`.
2. **Connect to Gemini Web/Mobile (`gemini.google.com`)**:
   - Go to **Settings → Connected Apps → Custom Apps → Add**
   - Enter `https://YOUR-HTTPS-HOST/mcp`
   - Complete the OAuth consent prompt using your `OAUTH_ADMIN_PASSCODE`.
3. **Connect to Gemini CLI**:
   ```bash
   gemini mcp add --transport http \
     --header "Authorization: Bearer YOUR_MCP_BEARER_TOKEN" \
     personal-os https://YOUR-HTTPS-HOST/mcp --scope user
   ```

## Android Setup
Open `android/` in Android Studio, sync Gradle, and install on your device. Enter your `https://` URL and `DEVICE_BEARER_TOKEN`, tap **Test server health**, then **Grant notification access**. To allow specific bank/UPI apps, add their exact package IDs in both `NotificationCaptureService.kt` and `app/api.py`.

## Before real financial use
Verify parsed transactions carefully. Enable `REDACT_RAW_NOTIFICATIONS=true` if you do not want raw SMS/notification text stored after parsing, keep distinct secrets for API/device/MCP/OAuth passcode, and back up your PostgreSQL database.
