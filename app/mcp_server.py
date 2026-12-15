import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import func, or_, select
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from .categorizer import infer_category
from .config import settings
from .db import SessionLocal, init_db
from .models import Budget, Habit, HabitLog, Note, Reminder, Transaction
from .push import notify_devices_sync_reminders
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
                proto = request.headers.get("x-forwarded-proto", request.url.scheme)
                host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
                render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
                base = (
                    settings.public_base_url.rstrip("/")
                    if settings.public_base_url != "http://localhost:8000"
                    else (render_url or f"{proto}://{host}")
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
    with SessionLocal() as db:
        q = select(Transaction).order_by(Transaction.occurred_at.desc()).limit(min(max(limit, 1), 200))
        if direction in ("debit", "credit"):
            q = q.where(Transaction.direction == direction)
        if category:
            q = q.where(func.lower(Transaction.category) == category.strip().lower())
        items = [
            {
                "id": r.id,
                "amount": str(r.amount),
                "currency": r.currency,
                "direction": r.direction,
                "merchant": r.merchant,
                "category": r.category,
                "is_recurring": r.is_recurring,
                "occurred_at": r.occurred_at.isoformat(),
            }
            for r in db.scalars(q).all()
        ]
        return {"count": len(items), "transactions": items}


@mcp.tool()
def add_expense(amount: float, merchant: str, category: str = "", direction: str = "debit") -> dict:
    """Record an expense or income explicitly provided by the user; auto-categorizes if category is omitted."""
    dir_clean = direction if direction in ("debit", "credit") else "debit"
    resolved_cat = category.strip() or infer_category(merchant)
    with SessionLocal() as db:
        row = Transaction(
            amount=Decimal(str(amount)),
            currency=settings.default_currency,
            direction=dir_clean,
            merchant=merchant[:160],
            category=resolved_cat[:80],
            source="gemini_manual",
            occurred_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {
            "created": True,
            "id": row.id,
            "amount": str(row.amount),
            "currency": row.currency,
            "merchant": row.merchant,
            "category": row.category,
        }


@mcp.tool()
def recategorize_transaction(transaction_id: int, category: str) -> dict:
    """Update the category of an existing transaction."""
    with SessionLocal() as db:
        row = db.get(Transaction, transaction_id)
        if not row:
            return {"updated": False, "error": "Transaction not found"}
        row.category = category.strip()[:80] or "Uncategorised"
        db.commit()
        return {"updated": True, "id": row.id, "category": row.category}


@mcp.tool()
def monthly_spending(month: str) -> dict:
    """Summarise debit and credit totals by category for YYYY-MM."""
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    with SessionLocal() as db:
        rows = db.execute(
            select(Transaction.category, Transaction.direction, func.sum(Transaction.amount))
            .where(Transaction.occurred_at >= start, Transaction.occurred_at < end)
            .group_by(Transaction.category, Transaction.direction)
        ).all()
        return {
            "month": month,
            "totals": [{"category": c, "direction": d, "amount": str(a)} for c, d, a in rows],
        }


@mcp.tool()
def set_budget(category: str, monthly_limit: float) -> dict:
    """Set or update a monthly spending budget for a category."""
    cat = category.strip()[:80]
    with SessionLocal() as db:
        row = db.scalar(select(Budget).where(func.lower(Budget.category) == cat.lower()))
        if row:
            row.monthly_limit = Decimal(str(monthly_limit))
        else:
            row = Budget(category=cat, monthly_limit=Decimal(str(monthly_limit)), currency=settings.default_currency)
            db.add(row)
        db.commit()
        return {"saved": True, "category": row.category, "monthly_limit": str(row.monthly_limit)}


@mcp.tool()
def budget_status(month: str = "") -> dict:
    """Check monthly spending against configured category budgets for YYYY-MM (defaults to current month)."""
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    start = datetime.strptime(target_month, "%Y-%m").replace(tzinfo=timezone.utc)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    with SessionLocal() as db:
        budgets = db.scalars(select(Budget).order_by(Budget.category.asc())).all()
        spent_rows = db.execute(
            select(Transaction.category, func.sum(Transaction.amount))
            .where(
                Transaction.direction == "debit",
                Transaction.occurred_at >= start,
                Transaction.occurred_at < end,
            )
            .group_by(Transaction.category)
        ).all()
        spent_map = {c.lower(): a for c, a in spent_rows}
        items = []
        for b in budgets:
            spent = spent_map.get(b.category.lower(), Decimal("0"))
            pct = float((spent / b.monthly_limit) * 100) if b.monthly_limit > 0 else 0.0
            items.append(
                {
                    "category": b.category,
                    "limit": str(b.monthly_limit),
                    "spent": str(spent),
                    "remaining": str(b.monthly_limit - spent),
                    "percent_used": round(pct, 1),
                    "over_budget": spent > b.monthly_limit,
                }
            )
        return {"month": target_month, "budgets": items}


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
    """Create a reminder; due_at must be ISO-8601 with timezone. Optional recurrence: daily, weekly, monthly."""
    raw_due = due_at.strip()
    if raw_due.endswith("Z"):
        raw_due = raw_due[:-1] + "+00:00"
    when = datetime.fromisoformat(raw_due)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    rec = recurrence.strip().lower() if recurrence.strip().lower() in ("daily", "weekly", "monthly") else None
    with SessionLocal() as db:
        row = Reminder(title=title[:240], due_at=when, notes=notes or None, recurrence=rec)
        db.add(row)
        db.commit()
        db.refresh(row)
        push_res = notify_devices_sync_reminders(
            reminder_id=row.id,
            title=row.title,
            due_at=row.due_at.isoformat(),
            notes=row.notes or "",
        )
        return {
            "created": True,
            "id": row.id,
            "title": row.title,
            "due_at": row.due_at.isoformat(),
            "recurrence": row.recurrence,
            "device_push": push_res,
        }


@mcp.tool()
def list_reminders(include_completed: bool = False) -> dict:
    """List reminders ordered by due date."""
    with SessionLocal() as db:
        q = select(Reminder).order_by(Reminder.due_at.asc())
        if not include_completed:
            q = q.where(Reminder.completed.is_(False))
        items = [
            {
                "id": r.id,
                "title": r.title,
                "due_at": r.due_at.isoformat(),
                "notes": r.notes,
                "recurrence": r.recurrence,
                "completed": r.completed,
            }
            for r in db.scalars(q).all()
        ]
        return {"count": len(items), "reminders": items}


@mcp.tool()
def complete_reminder(reminder_id: int) -> dict:
    """Mark a reminder complete (and schedule next occurrence if recurring)."""
    with SessionLocal() as db:
        row = db.get(Reminder, reminder_id)
        if not row:
            return {"completed": False, "error": "Reminder not found"}
        row.completed = True
        next_id = None
        if row.recurrence:
            delta = timedelta(days=1 if row.recurrence == "daily" else 7 if row.recurrence == "weekly" else 30)
            nxt = Reminder(title=row.title, due_at=row.due_at + delta, notes=row.notes, recurrence=row.recurrence)
            db.add(nxt)
            db.flush()
            next_id = nxt.id
        db.commit()
        notify_devices_sync_reminders()
        return {"completed": True, "id": row.id, "next_reminder_id": next_id}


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
    with SessionLocal() as db:
        row = Note(title=title[:200], content=content, tags=tags[:240], pinned=pinned)
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"created": True, "id": row.id, "title": row.title, "tags": row.tags}


@mcp.tool()
def search_notes(query: str, limit: int = 20) -> dict:
    """Search personal notes by title, content, or tag."""
    q_like = f"%{query.strip()}%"
    with SessionLocal() as db:
        rows = db.scalars(
            select(Note)
            .where(or_(Note.title.ilike(q_like), Note.content.ilike(q_like), Note.tags.ilike(q_like)))
            .order_by(Note.pinned.desc(), Note.updated_at.desc())
            .limit(min(max(limit, 1), 50))
        ).all()
        items = [{"id": r.id, "title": r.title, "content": r.content, "tags": r.tags, "pinned": r.pinned} for r in rows]
        return {"count": len(items), "notes": items}


@mcp.tool()
def list_notes(limit: int = 20) -> dict:
    """List recent personal notes."""
    with SessionLocal() as db:
        rows = db.scalars(
            select(Note).order_by(Note.pinned.desc(), Note.updated_at.desc()).limit(min(max(limit, 1), 50))
        ).all()
        items = [{"id": r.id, "title": r.title, "content": r.content, "tags": r.tags, "pinned": r.pinned} for r in rows]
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
    clean_name = name.strip()[:120]
    today = date.today()
    with SessionLocal() as db:
        habit = db.scalar(select(Habit).where(func.lower(Habit.name) == clean_name.lower()))
        if not habit:
            habit = Habit(name=clean_name, target_per_day=max(target_per_day, 1), unit=unit[:40])
            db.add(habit)
            db.flush()
        log = db.scalar(select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.log_date == today))
        if log:
            log.count += count
            if notes:
                log.notes = notes[:240]
        else:
            log = HabitLog(habit_id=habit.id, log_date=today, count=count, notes=notes[:240] or None)
            db.add(log)
        db.commit()
        return {
            "habit": habit.name,
            "date": today.isoformat(),
            "count": log.count,
            "target": habit.target_per_day,
            "unit": habit.unit,
        }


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


def main():
    init_db()
    app = mcp.streamable_http_app()
    app.add_middleware(McpAuthMiddleware)
    import uvicorn
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port)


if __name__ == "__main__":
    main()
