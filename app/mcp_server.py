from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from .config import public_base_url
from .security import verify_mcp_bearer_or_oauth
from . import services

mcp = FastMCP(
    "PersonalOS",
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class McpAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith("/mcp"):
            auth = request.headers.get("authorization", "")
            token = auth[7:].strip() if auth.startswith("Bearer ") else ""
            if not verify_mcp_bearer_or_oauth(token):
                base = public_base_url(
                    request.headers.get("x-forwarded-proto", request.url.scheme),
                    request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000")),
                )
                return JSONResponse(
                    {"error": "Unauthorized"},
                    status_code=401,
                    headers={
                        "WWW-Authenticate": f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'
                    },
                )
        return await call_next(request)


# ---------------- Finance, Budgets, Subscriptions & Splits ----------------

@mcp.tool()
def get_transactions(limit: int = 30, direction: str = "all", category: str = "") -> dict:
    """List recent transactions; direction is all, debit, or credit, with optional category filter."""
    items = services.list_transactions(limit=min(limit, 200), direction=direction, category=category)
    return {"count": len(items), "transactions": items}


@mcp.tool()
def add_expense(amount: float, merchant: str, category: str = "", direction: str = "debit") -> dict:
    """Record an expense or income explicitly provided by the user; auto-categorizes if category is omitted."""
    dir_clean = direction if direction in ("debit", "credit") else "debit"
    row = services.add_transaction(amount=amount, merchant=merchant, category=category, direction=dir_clean, source="gemini_manual")
    return {"created": True, **row}


@mcp.tool()
def recategorize_transaction(transaction_id: int, category: str) -> dict:
    """Update the category of an existing transaction."""
    return services.recategorize_transaction(transaction_id, category)


@mcp.tool()
def monthly_spending(month: str) -> dict:
    """Summarise debit and credit totals by category for YYYY-MM."""
    return services.monthly_summary(month)


@mcp.tool()
def set_budget(category: str, monthly_limit: float) -> dict:
    """Set or update a monthly spending budget for a category."""
    return {"saved": True, **services.upsert_budget(category, monthly_limit)}


@mcp.tool()
def budget_status(month: str = "") -> dict:
    """Check monthly spending against configured category budgets for YYYY-MM (defaults to current month)."""
    return services.budget_status(month)


@mcp.tool()
def add_subscription(
    name: str,
    amount: float,
    cadence: str = "monthly",
    next_due_date: str = "",
    category: str = "",
    auto_pay: bool = True,
    notes: str = "",
) -> dict:
    """Track a recurring subscription, SIP, rent, or utility bill. cadence: weekly, monthly, quarterly, yearly; next_due_date: YYYY-MM-DD."""
    return services.upsert_subscription(
        name=name,
        amount=amount,
        cadence=cadence,
        next_due_date=next_due_date or None,
        category=category,
        auto_pay=auto_pay,
        notes=notes,
    )


@mcp.tool()
def list_subscriptions(within_days: int = 0) -> dict:
    """List active recurring bills/subscriptions; pass within_days > 0 to filter upcoming renewals."""
    items = services.list_subscriptions(within_days=within_days if within_days > 0 else None)
    return {"count": len(items), "subscriptions": items}


@mcp.tool()
def add_split(person: str, amount: float, direction: str = "owed_to_me", description: str = "") -> dict:
    """Record a shared expense / IOU. direction is 'owed_to_me' (they owe user) or 'i_owe' (user owes them)."""
    return services.add_split(person=person, amount=amount, direction=direction, description=description)


@mcp.tool()
def split_balances() -> dict:
    """Summarise net unsettled IOU balances ('who owes whom') grouped by person."""
    return services.split_balances()


@mcp.tool()
def settle_split(person: str = "", split_id: int = 0) -> dict:
    """Mark unsettled splits as settled by split_id or person name."""
    return services.settle_split(split_id=split_id if split_id > 0 else None, person=person or None)


# ---------------- Reminders & Tasks ----------------

@mcp.tool()
def create_reminder(title: str, due_at: str, notes: str = "", recurrence: str = "") -> dict:
    """Create a reminder; due_at is ISO-8601 (include the timezone offset, e.g. +05:30). Optional recurrence: daily, weekly, monthly, yearly (use yearly for passport/insurance renewals)."""
    return {"created": True, **services.create_reminder(title=title, due_at=due_at, notes=notes, recurrence=recurrence)}


@mcp.tool()
def list_reminders(include_completed: bool = False) -> dict:
    """List reminders ordered by due date."""
    items = services.list_reminders(include_completed=include_completed)
    return {"count": len(items), "reminders": items}


@mcp.tool()
def complete_reminder(reminder_id: int) -> dict:
    """Mark a reminder complete (and schedule next occurrence if recurring)."""
    res = services.complete_reminder(reminder_id)
    return res if res else {"completed": False, "error": "Reminder not found"}


@mcp.tool()
def add_task(title: str, project: str = "Inbox", priority: str = "P2", due_at: str = "", notes: str = "") -> dict:
    """Create a task with project grouping (Work, CFA, Personal, Career) and priority (P0, P1, P2, P3)."""
    return services.create_task(title=title, project=project, priority=priority, due_at=due_at or None, notes=notes)


@mcp.tool()
def list_tasks(status: str = "open", project: str = "", priority: str = "") -> dict:
    """List tasks sorted by priority and due date; status can be open, todo, in_progress, done, or all."""
    items = services.list_tasks(status=status, project=project, priority=priority)
    return {"count": len(items), "tasks": items}


@mcp.tool()
def update_task_status(task_id: int, status: str) -> dict:
    """Move a task to todo, in_progress, or done."""
    return services.update_task_status(task_id=task_id, status=status)


# ---------------- Second Brain (Notes, Bookmarks) ----------------

@mcp.tool()
def save_note(title: str, content: str, tags: str = "", pinned: bool = False) -> dict:
    """Save a personal note or reference snippet to your Second Brain."""
    return {"created": True, **services.save_note(title=title, content=content, tags=tags, pinned=pinned)}


@mcp.tool()
def search_notes(query: str, limit: int = 20) -> dict:
    """Search personal notes by title, content, or tag."""
    items = services.list_notes(q=query, limit=min(limit, 50))
    return {"count": len(items), "notes": items}


@mcp.tool()
def list_notes(limit: int = 20) -> dict:
    """List recent personal notes."""
    items = services.list_notes(limit=min(limit, 50))
    return {"count": len(items), "notes": items}


@mcp.tool()
def save_bookmark(title: str, url: str, tags: str = "", summary: str = "") -> dict:
    """Save a URL/article/repo to your reading list / bookmark inbox."""
    return services.save_bookmark(title=title, url=url, tags=tags, summary=summary)


@mcp.tool()
def list_bookmarks(unread_only: bool = False, query: str = "") -> dict:
    """List saved bookmarks/reading list items."""
    items = services.list_bookmarks(unread_only=unread_only, q=query)
    return {"count": len(items), "bookmarks": items}


@mcp.tool()
def mark_bookmark_read(bookmark_id: int) -> dict:
    """Mark a bookmark as read."""
    return services.mark_bookmark_read(bookmark_id)


# ---------------- Habits ----------------

@mcp.tool()
def log_habit(name: str, count: int = 1, target_per_day: int = 1, unit: str = "times", notes: str = "") -> dict:
    """Log progress on a daily habit (creates the habit automatically if new)."""
    return services.log_habit(name=name, count=count, target_per_day=target_per_day, unit=unit, notes=notes)


@mcp.tool()
def habit_streaks() -> dict:
    """List tracked habits with today's count and consecutive-day streak."""
    items = services.compute_habit_streaks()
    return {"count": len(items), "habits": items}


# ---------------- WhatsApp ----------------

@mcp.tool()
def list_whatsapp_messages(limit: int = 30, chat: str = "", unread_only: bool = False) -> dict:
    """List recent personal WhatsApp messages synced from Android (filter optionally by chat name or unread_only)."""
    items = services.list_whatsapp_messages(limit=limit, chat=chat, unread_only=unread_only)
    return {"count": len(items), "messages": items}


@mcp.tool()
def search_whatsapp(query: str, limit: int = 25) -> dict:
    """Search synced personal WhatsApp messages by contact, group chat, or message text."""
    items = services.search_whatsapp_messages(query=query, limit=limit)
    return {"count": len(items), "messages": items}


@mcp.tool()
def mark_whatsapp_read(message_id: int = 0, chat: str = "") -> dict:
    """Mark a WhatsApp message (by message_id), an entire chat (by chat name), or all unread WhatsApp messages as read."""
    return services.mark_whatsapp_read(message_id=message_id if message_id > 0 else None, chat=chat or None)


@mcp.tool()
def whatsapp_inbox() -> dict:
    """What did I miss on WhatsApp? Unread messages grouped per chat with counts, last message, and likely action items."""
    chats = services.whatsapp_inbox()
    return {"chats": chats, "total_unread": sum(c["unread"] for c in chats)}


@mcp.tool()
def whatsapp_action_items(days: int = 7) -> dict:
    """Unread WhatsApp messages from the last N days that look like asks: money requests, plans with a time, or explicit requests."""
    items = services.whatsapp_action_items(days=days)
    return {"count": len(items), "items": items}


@mcp.tool()
def whatsapp_to_task(message_id: int, priority: str = "P2", due_at: str = "") -> dict:
    """Turn a WhatsApp message into a task (project WhatsApp) and mark it read; converting the same message again returns the existing task. due_at is optional ISO-8601."""
    return services.whatsapp_to_task(message_id, priority=priority, due_at=due_at or None)


@mcp.tool()
def mute_whatsapp_chat(chat: str, muted: bool = True) -> dict:
    """Stop (or resume) syncing a noisy WhatsApp chat or group; muting also marks its unread messages read."""
    return services.set_whatsapp_chat_muted(chat, muted)


# ---------------- Ecosystem Continuity (Clipboard, Handoff & Devices) ----------------

@mcp.tool()
def get_clipboard(limit: int = 10) -> dict:
    """Get Universal Clipboard history across Mac, Android, and Web (latest item first)."""
    items = services.list_clipboard(limit=limit)
    return {"count": len(items), "latest": items[0] if items else None, "items": items}


@mcp.tool()
def set_clipboard(content: str, device_name: str = "Gemini", pinned: bool = False) -> dict:
    """Push text, a URL, or a code snippet to the Universal Clipboard across all synced devices."""
    return services.push_clipboard(
        content=content,
        source_device_id="gemini-mcp",
        source_device_name=device_name,
        source_platform="mcp",
        pinned=pinned,
    )


@mcp.tool()
def send_handoff(title: str = "", url: str = "", text: str = "", target_device: str = "") -> dict:
    """Send a URL, note, or snippet to open on another connected device (Android, Mac, or Web)."""
    return services.create_handoff(
        title=title,
        url=url,
        text=text,
        source_device_id="gemini-mcp",
        source_device_name="Gemini",
        target_device_id=target_device or None,
    )


@mcp.tool()
def list_handoffs(include_opened: bool = False) -> dict:
    """List pending (or recently opened) cross-device Handoff items."""
    items = services.list_handoffs(include_opened=include_opened)
    return {"count": len(items), "handoffs": items}


@mcp.tool()
def list_devices() -> dict:
    """List all registered companion devices (Android, Mac, Web) with online status and battery level."""
    items = services.list_devices()
    return {"count": len(items), "devices": items}


@mcp.tool()
def ping_device(device_id: str = "", message: str = "Find My Device ping from Gemini") -> dict:
    """Ring or notify a companion device across the ecosystem via FCM/real-time stream."""
    return services.ping_device(target_device_id=device_id, message=message, source_device_name="Gemini")


@mcp.tool()
def list_drops(limit: int = 15) -> dict:
    """List recent AirDrop-style files/photos dropped across Mac, Android, and Web."""
    items = services.list_drops(limit=limit)
    return {"count": len(items), "drops": items}


@mcp.tool()
def list_mirrored_notifications(limit: int = 15) -> dict:
    """List recent Android notifications mirrored to Mac & Web (WhatsApp, Finance, Phone alerts)."""
    items = services.list_mirrored_notifications(limit=limit)
    return {"count": len(items), "notifications": items}


# ---------------- Cross-OS Search & Unified Briefing ----------------

@mcp.tool()
def search_everything(query: str, limit: int = 25) -> dict:
    """Universal search across transactions, tasks, reminders, notes, bookmarks, subscriptions, splits, WhatsApp, clipboard, and handoffs."""
    return services.search_everything(query=query, limit=limit)


@mcp.tool()
def daily_briefing() -> dict:
    """Return a unified personal briefing across spend, open tasks, reminders, upcoming bills, IOUs, reading list, WhatsApp, Continuity devices/clipboard/handoffs, pinned notes, and habits."""
    return services.unified_briefing()

