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
    """Create a reminder; due_at is ISO-8601 (include the timezone offset, e.g. +05:30). Optional recurrence: daily, weekly, monthly."""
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


# ---------------- Second Brain (Notes, Bookmarks, Document Vault) ----------------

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


@mcp.tool()
def add_doc_expiry(title: str, doc_type: str = "other", expiry_date: str = "", reminder_days_before: int = 30, notes: str = "") -> dict:
    """Track renewal/expiry dates for Passport, License, Insurance, Tax, or Warranties (YYYY-MM-DD)."""
    return services.add_doc_expiry(
        title=title,
        doc_type=doc_type,
        expiry_date=expiry_date or None,
        reminder_days_before=reminder_days_before,
        notes=notes,
    )


@mcp.tool()
def list_doc_expiries(within_days: int = 0) -> dict:
    """List tracked document expiry dates; pass within_days > 0 to filter upcoming expiries."""
    items = services.list_doc_expiries(within_days=within_days if within_days > 0 else None)
    return {"count": len(items), "docs": items}


# ---------------- Habits & Health ----------------

@mcp.tool()
def log_habit(name: str, count: int = 1, target_per_day: int = 1, unit: str = "times", notes: str = "") -> dict:
    """Log progress on a daily habit (creates the habit automatically if new)."""
    return services.log_habit(name=name, count=count, target_per_day=target_per_day, unit=unit, notes=notes)


@mcp.tool()
def habit_streaks() -> dict:
    """List tracked habits with today's count and consecutive-day streak."""
    items = services.compute_habit_streaks()
    return {"count": len(items), "habits": items}


@mcp.tool()
def log_health(metric: str, value: float, unit: str = "", notes: str = "", log_date: str = "") -> dict:
    """Log health/fitness metric (e.g. sleep_hrs, workout, weight_kg, steps, mood)."""
    return services.log_health(metric=metric, value=value, unit=unit, notes=notes, log_date=log_date or None)


@mcp.tool()
def health_summary(days: int = 14) -> dict:
    """Get averages and recent health/fitness logs over the last N days."""
    return services.health_summary(days=days)


# ---------------- Career & Personal CRM ----------------

@mcp.tool()
def log_job_application(
    company: str,
    role: str,
    location: str = "",
    status: str = "applied",
    url: str = "",
    fit_score: int = 0,
    follow_up_date: str = "",
    notes: str = "",
) -> dict:
    """Track a job application (status: saved, applied, oa, interview, offer, rejected)."""
    return services.log_job_application(
        company=company,
        role=role,
        location=location,
        status=status,
        url=url,
        fit_score=fit_score,
        follow_up_date=follow_up_date or None,
        notes=notes,
    )


@mcp.tool()
def list_job_applications(status: str = "all") -> dict:
    """List tracked job applications and interview pipelines."""
    items = services.list_job_applications(status=status)
    return {"count": len(items), "jobs": items}


@mcp.tool()
def update_job_status(job_id: int, status: str, notes: str = "") -> dict:
    """Update a tracked job application status (saved, applied, oa, interview, offer, rejected)."""
    return services.update_job_status(job_id=job_id, status=status, notes=notes)


@mcp.tool()
def upsert_contact(
    name: str,
    relationship: str = "peer",
    company: str = "",
    contact_info: str = "",
    last_contacted: str = "",
    cadence_days: int = 45,
    notes: str = "",
) -> dict:
    """Add or update a person in your Personal CRM and record last contact date (YYYY-MM-DD)."""
    return services.upsert_contact(
        name=name,
        relationship=relationship,
        company=company,
        contact_info=contact_info,
        last_contacted=last_contacted or None,
        cadence_days=cadence_days,
        notes=notes,
    )


@mcp.tool()
def contacts_to_ping(only_overdue: bool = True) -> dict:
    """List CRM contacts due for a catch-up message (or all contacts when only_overdue=false)."""
    items = services.list_contacts(only_overdue=only_overdue)
    return {"count": len(items), "contacts": items}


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


# ---------------- Cross-OS Search & Unified Briefing ----------------

@mcp.tool()
def search_everything(query: str, limit: int = 25) -> dict:
    """Universal search across transactions, tasks, reminders, notes, bookmarks, subscriptions, splits, jobs, docs, contacts, and WhatsApp."""
    return services.search_everything(query=query, limit=limit)


@mcp.tool()
def daily_briefing() -> dict:
    """Return a unified personal briefing across spend, open tasks, reminders, upcoming bills, IOUs, reading list, jobs, expiring docs, CRM, habits, and health."""
    return services.unified_briefing()

