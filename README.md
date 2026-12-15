# PersonalOS — All-in-One Life & Work MCP Connector for Gemini

Unified personal operating system: **FastAPI + SQLAlchemy (PostgreSQL / SQLite)**, **StreamableHTTP MCP server (`34` tools)** with **both OAuth 2.1 (for `gemini.google.com` Custom Apps) and Bearer token auth (for Gemini CLI)**, an **Editorial Web Dashboard**, and a **Kotlin Android companion** with SMS & WhatsApp notification ingestion, FCM scheduled reminders, and Android Share Sheet quick capture.

## Unified Modules Included
- **Money, Subscriptions & Splits:** Transactions (`Android SMS` + manual), category Budgets, recurring **Subscriptions & Bills**, and **"Who Owes Whom" IOU Splits**.
- **Tasks & Reminders:** Prioritized **Tasks (`P0–P3` across Projects)** + recurring **Reminders** synced to Android exact alarms via Firebase Cloud Messaging.
- **Second Brain:** Searchable **Notes** and **Bookmarks / Reading List** (also via Android Share Sheet).
- **Habits:** Daily **Habit Streaks** — track sleep, workouts or steps as habits (e.g. `Sleep 7 hrs`, `Workout 30 mins`).
- **WhatsApp:** Live Android notification sync + chat export import, an **inbox grouped per chat**, auto-detected **action items** (money asks, plans with a time, explicit requests), one-tap **message → task**, **mute noisy chats/groups**, and automatic cleanup after `WHATSAPP_RETENTION_DAYS` (default 90, `0` keeps forever).
- **Renewals (passport, insurance, licence):** create a `yearly` reminder instead of a separate document vault.
- **Cross-Everything Intelligence:** Universal `search_everything` across all modules and a unified `daily_briefing`.

## MCP Tools (34)
- **Finance, Subscriptions & Splits (11):** `get_transactions`, `add_expense`, `recategorize_transaction`, `monthly_spending`, `set_budget`, `budget_status`, `add_subscription`, `list_subscriptions`, `add_split`, `split_balances`, `settle_split`
- **Tasks & Reminders (6):** `create_reminder`, `list_reminders`, `complete_reminder`, `add_task`, `list_tasks`, `update_task_status`
- **Brain (6):** `save_note`, `search_notes`, `list_notes`, `save_bookmark`, `list_bookmarks`, `mark_bookmark_read`
- **Habits (2):** `log_habit`, `habit_streaks`
- **WhatsApp (7):** `whatsapp_inbox`, `whatsapp_action_items`, `whatsapp_to_task`, `mute_whatsapp_chat`, `list_whatsapp_messages`, `search_whatsapp`, `mark_whatsapp_read`
- **Cross-OS (2):** `search_everything`, `daily_briefing`

## Run locally (Docker Compose)
1. Copy `.env.example` to `.env` and set strong random secrets (`openssl rand -hex 32`), including `OAUTH_ADMIN_PASSCODE`.
2. Start PostgreSQL + Unified Gateway:
   ```bash
   docker compose up --build
   ```
3. Open `http://localhost:8000` in your browser (enter `API_BEARER_TOKEN` to view the dashboard).

## Host with HTTPS & Connect to Gemini
1. Deploy over HTTPS (`render.yaml` Blueprint included, or a `cloudflared` tunnel via `scripts/run_tunnel.sh`). The server refuses to start on a public `https://` URL while any `dev-*` default secret is still in use. Set `TIMEZONE` (default `Asia/Kolkata`) so "today", budgets and month summaries follow your local calendar.
2. In **Gemini Web/Mobile (`gemini.google.com`)**: **Settings → Connected Apps → Custom Apps → Add** `https://YOUR-HTTPS-HOST/mcp` and authorize via `OAUTH_ADMIN_PASSCODE`.
3. **Gemini CLI:**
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

## Android Companion (`android/`)
Open `android/` in Android Studio or build with Gradle, configure your `https://` URL and `DEVICE_BEARER_TOKEN` in **Settings**, grant Notification Access for automatic bank/UPI ingestion, and share any link/text from other apps directly to **PersonalOS** to save Bookmarks, Notes, or Tasks.
