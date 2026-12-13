import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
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


@mcp.tool()
def get_transactions(limit: int = 30, direction: str = "all", category: str = "") -> list[dict]:
    """List recent transactions; direction is all, debit, or credit, with optional category filter."""
    with SessionLocal() as db:
        q = select(Transaction).order_by(Transaction.occurred_at.desc()).limit(min(max(limit, 1), 200))
        if direction in ("debit", "credit"):
            q = q.where(Transaction.direction == direction)
        if category:
            q = q.where(func.lower(Transaction.category) == category.strip().lower())
        return [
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
def create_reminder(title: str, due_at: str, notes: str = "", recurrence: str = "") -> dict:
    """Create a reminder; due_at must be ISO-8601 with timezone. Optional recurrence: daily, weekly, monthly."""
    when = datetime.fromisoformat(due_at)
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
def list_reminders(include_completed: bool = False) -> list[dict]:
    """List reminders ordered by due date."""
    with SessionLocal() as db:
        q = select(Reminder).order_by(Reminder.due_at.asc())
        if not include_completed:
            q = q.where(Reminder.completed.is_(False))
        return [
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
def save_note(title: str, content: str, tags: str = "", pinned: bool = False) -> dict:
    """Save a personal note or bookmark to your Second Brain."""
    with SessionLocal() as db:
        row = Note(title=title[:200], content=content, tags=tags[:240], pinned=pinned)
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"created": True, "id": row.id, "title": row.title, "tags": row.tags}


@mcp.tool()
def search_notes(query: str, limit: int = 20) -> list[dict]:
    """Search personal notes by title, content, or tag."""
    q_like = f"%{query.strip()}%"
    with SessionLocal() as db:
        rows = db.scalars(
            select(Note)
            .where(or_(Note.title.ilike(q_like), Note.content.ilike(q_like), Note.tags.ilike(q_like)))
            .order_by(Note.pinned.desc(), Note.updated_at.desc())
            .limit(min(max(limit, 1), 50))
        ).all()
        return [{"id": r.id, "title": r.title, "content": r.content, "tags": r.tags, "pinned": r.pinned} for r in rows]


@mcp.tool()
def list_notes(limit: int = 20) -> list[dict]:
    """List recent personal notes."""
    with SessionLocal() as db:
        rows = db.scalars(
            select(Note).order_by(Note.pinned.desc(), Note.updated_at.desc()).limit(min(max(limit, 1), 50))
        ).all()
        return [{"id": r.id, "title": r.title, "content": r.content, "tags": r.tags, "pinned": r.pinned} for r in rows]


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
def habit_streaks() -> list[dict]:
    """List tracked habits with today's count and consecutive-day streak."""
    today = date.today()
    with SessionLocal() as db:
        habits = db.scalars(select(Habit).order_by(Habit.name.asc())).all()
        results = []
        for h in habits:
            logs = db.scalars(
                select(HabitLog).where(HabitLog.habit_id == h.id).order_by(HabitLog.log_date.desc()).limit(60)
            ).all()
            by_day = {l.log_date: l.count for l in logs}
            streak = 0
            cursor = today if by_day.get(today, 0) >= h.target_per_day else today - timedelta(days=1)
            while by_day.get(cursor, 0) >= h.target_per_day:
                streak += 1
                cursor -= timedelta(days=1)
            results.append(
                {
                    "name": h.name,
                    "today_count": by_day.get(today, 0),
                    "target_per_day": h.target_per_day,
                    "unit": h.unit,
                    "streak_days": streak,
                }
            )
        return results


@mcp.tool()
def daily_briefing() -> dict:
    """Return a concise personal briefing: upcoming reminders, recent spending, pinned notes, and habits."""
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with SessionLocal() as db:
        upcoming = db.scalars(
            select(Reminder).where(Reminder.completed.is_(False)).order_by(Reminder.due_at.asc()).limit(10)
        ).all()
        month_spend = db.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.direction == "debit", Transaction.occurred_at >= month_start
            )
        )
        pinned = db.scalars(select(Note).where(Note.pinned.is_(True)).order_by(Note.updated_at.desc()).limit(5)).all()
    return {
        "generated_at": now.isoformat(),
        "month_to_date_spending": str(month_spend or 0),
        "currency": settings.default_currency,
        "upcoming_reminders": [{"id": r.id, "title": r.title, "due_at": r.due_at.isoformat()} for r in upcoming],
        "pinned_notes": [{"id": n.id, "title": n.title} for n in pinned],
        "habits": habit_streaks(),
    }


def main():
    init_db()
    app = mcp.streamable_http_app()
    app.add_middleware(McpAuthMiddleware)
    import uvicorn
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port)


if __name__ == "__main__":
    main()
