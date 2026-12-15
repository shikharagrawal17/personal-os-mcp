import calendar
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from sqlalchemy import func, or_, select
from .categorizer import infer_category
from .config import LOCAL_TZ, local_today, month_bounds_utc, settings
from .push import notify_devices_sync_reminders
from .db import SessionLocal
from .models import (
    Bookmark,
    Budget,
    Contact,
    DocVaultItem,
    Habit,
    HabitLog,
    HealthLog,
    JobApplication,
    Note,
    Reminder,
    SplitEntry,
    Subscription,
    Task,
    Transaction,
    WhatsAppMessage,
)

CADENCE_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}
CADENCES = ("daily", "weekly", "monthly", "quarterly", "yearly")
SUB_CADENCES = ("weekly", "monthly", "quarterly", "yearly")
REMINDER_RECURRENCES = ("daily", "weekly", "monthly")
PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _parse_date(val: Optional[str], default: Optional[date] = None) -> Optional[date]:
    if not val or not str(val).strip():
        return default
    raw = str(val).strip()[:10]
    return date.fromisoformat(raw)


def _parse_dt(val: Optional[str]) -> Optional[datetime]:
    if not val or not str(val).strip():
        return None
    raw = str(val).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def advance(value, cadence: str):
    """Advance a date/datetime by one cadence step, keeping the same day-of-month for monthly cadences."""
    if cadence == "daily":
        return value + timedelta(days=1)
    if cadence == "weekly":
        return value + timedelta(days=7)
    months = CADENCE_MONTHS.get(cadence, 1)
    total = value.month - 1 + months
    year, month = value.year + total // 12, total % 12 + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))


# ---------------- Transactions & Budgets ----------------

def _iso_utc(value: Optional[datetime]) -> Optional[str]:
    """SQLite drops tzinfo; stored datetimes are UTC, so always emit an explicit offset for clients."""
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _tx_dict(r: Transaction) -> Dict[str, Any]:
    return {
        "id": r.id,
        "amount": str(r.amount),
        "currency": r.currency,
        "direction": r.direction,
        "merchant": r.merchant,
        "category": r.category,
        "source": r.source,
        "is_recurring": r.is_recurring,
        "occurred_at": _iso_utc(r.occurred_at),
    }


def list_transactions(limit: int = 100, direction: str = "all", category: str = "") -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Transaction).order_by(Transaction.occurred_at.desc()).limit(min(max(limit, 1), 500))
        if direction in ("debit", "credit"):
            stmt = stmt.where(Transaction.direction == direction)
        if category.strip():
            stmt = stmt.where(func.lower(Transaction.category) == category.strip().lower())
        return [_tx_dict(r) for r in db.scalars(stmt).all()]


def add_transaction(
    *,
    amount: Any,
    merchant: str = "Unknown",
    category: str = "",
    direction: str = "debit",
    occurred_at: Optional[datetime] = None,
    source: str = "manual",
) -> Dict[str, Any]:
    if direction not in ("debit", "credit"):
        raise ValueError("direction must be debit or credit")
    clean_merchant = (merchant or "Unknown").strip()[:160] or "Unknown"
    with SessionLocal() as db:
        row = Transaction(
            amount=Decimal(str(amount)),
            currency=settings.default_currency,
            direction=direction,
            merchant=clean_merchant,
            category=(category.strip() or infer_category(clean_merchant))[:80],
            source=source,
            occurred_at=occurred_at or datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _tx_dict(row)


def recategorize_transaction(transaction_id: int, category: str) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(Transaction, transaction_id)
        if not row:
            return {"updated": False, "error": "Transaction not found"}
        row.category = category.strip()[:80] or "Uncategorised"
        db.commit()
        return {"updated": True, "id": row.id, "category": row.category}


def monthly_summary(month: str) -> Dict[str, Any]:
    target, start, end = month_bounds_utc(month)
    with SessionLocal() as db:
        rows = db.execute(
            select(Transaction.category, Transaction.direction, func.sum(Transaction.amount))
            .where(Transaction.occurred_at >= start, Transaction.occurred_at < end)
            .group_by(Transaction.category, Transaction.direction)
        ).all()
        return {"month": target, "totals": [{"category": c, "direction": d, "amount": str(a)} for c, d, a in rows]}


def list_budgets() -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        return [
            {"id": b.id, "category": b.category, "monthly_limit": str(b.monthly_limit), "currency": b.currency}
            for b in db.scalars(select(Budget).order_by(Budget.category.asc())).all()
        ]


def upsert_budget(category: str, monthly_limit: Any) -> Dict[str, Any]:
    cat = category.strip()[:80]
    limit = Decimal(str(monthly_limit))
    with SessionLocal() as db:
        row = db.scalar(select(Budget).where(func.lower(Budget.category) == cat.lower()))
        if row:
            row.monthly_limit = limit
        else:
            row = Budget(category=cat, monthly_limit=limit, currency=settings.default_currency)
            db.add(row)
        db.commit()
        db.refresh(row)
        return {"id": row.id, "category": row.category, "monthly_limit": str(row.monthly_limit)}


def budget_status(month: str = "") -> Dict[str, Any]:
    target, start, end = month_bounds_utc(month)
    with SessionLocal() as db:
        budgets = db.scalars(select(Budget).order_by(Budget.category.asc())).all()
        spent_rows = db.execute(
            select(Transaction.category, func.sum(Transaction.amount))
            .where(Transaction.direction == "debit", Transaction.occurred_at >= start, Transaction.occurred_at < end)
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
                    "currency": b.currency,
                    "limit": str(b.monthly_limit),
                    "spent": str(spent),
                    "remaining": str(b.monthly_limit - spent),
                    "percent_used": round(pct, 1),
                    "over_budget": spent > b.monthly_limit,
                }
            )
        return {"month": target, "budgets": items}


# ---------------- Reminders ----------------

def _reminder_dict(r: Reminder) -> Dict[str, Any]:
    return {
        "id": r.id,
        "title": r.title,
        "due_at": _iso_utc(r.due_at),
        "notes": r.notes,
        "recurrence": r.recurrence,
        "completed": r.completed,
    }


def create_reminder(*, title: str, due_at: Any, notes: Optional[str] = None, recurrence: Optional[str] = None) -> Dict[str, Any]:
    when = due_at if isinstance(due_at, datetime) else _parse_dt(due_at)
    if when is None:
        raise ValueError("due_at is required (ISO-8601)")
    when = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    rec = (recurrence or "").strip().lower()
    with SessionLocal() as db:
        row = Reminder(
            title=title.strip()[:240],
            due_at=when,
            notes=(notes or "").strip() or None,
            recurrence=rec if rec in REMINDER_RECURRENCES else None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        result = _reminder_dict(row)
    result["push"] = notify_devices_sync_reminders(
        reminder_id=result["id"], title=result["title"], due_at=result["due_at"], notes=result["notes"] or ""
    )
    return result


def list_reminders(include_completed: bool = False, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Reminder).order_by(Reminder.due_at.asc())
        if limit:
            stmt = stmt.limit(limit)
        if not include_completed:
            stmt = stmt.where(Reminder.completed.is_(False))
        return [_reminder_dict(r) for r in db.scalars(stmt).all()]


def complete_reminder(reminder_id: int) -> Optional[Dict[str, Any]]:
    with SessionLocal() as db:
        row = db.get(Reminder, reminder_id)
        if not row:
            return None
        row.completed = True
        next_id = None
        if row.recurrence:
            due = row.due_at if row.due_at.tzinfo else row.due_at.replace(tzinfo=timezone.utc)
            next_due = advance(due.astimezone(LOCAL_TZ), row.recurrence).astimezone(timezone.utc)
            nxt = Reminder(title=row.title, due_at=next_due, notes=row.notes, recurrence=row.recurrence)
            db.add(nxt)
            db.flush()
            next_id = nxt.id
        db.commit()
    notify_devices_sync_reminders()
    return {"id": reminder_id, "completed": True, "next_reminder_id": next_id}


# ---------------- Notes ----------------

def _note_dict(n: Note) -> Dict[str, Any]:
    return {"id": n.id, "title": n.title, "content": n.content, "tags": n.tags, "pinned": n.pinned}


def save_note(*, title: str, content: str, tags: str = "", pinned: bool = False) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = Note(title=title.strip()[:200], content=content, tags=tags.strip()[:240], pinned=pinned)
        db.add(row)
        db.commit()
        db.refresh(row)
        return _note_dict(row)


def list_notes(q: str = "", limit: int = 100) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Note).order_by(Note.pinned.desc(), Note.updated_at.desc()).limit(min(max(limit, 1), 100))
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Note.title.ilike(like), Note.content.ilike(like), Note.tags.ilike(like)))
        return [_note_dict(n) for n in db.scalars(stmt).all()]


# ---------------- Habits ----------------

def log_habit(*, name: str, count: int = 1, target_per_day: int = 1, unit: str = "times", notes: Optional[str] = None) -> Dict[str, Any]:
    clean_name = name.strip()[:120]
    today = local_today()
    with SessionLocal() as db:
        habit = db.scalar(select(Habit).where(func.lower(Habit.name) == clean_name.lower()))
        if not habit:
            habit = Habit(name=clean_name, target_per_day=max(target_per_day, 1), unit=(unit or "times")[:40])
            db.add(habit)
            db.flush()
        log = db.scalar(select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.log_date == today))
        clean_notes = (notes or "").strip()[:240] or None
        if log:
            log.count += count
            if clean_notes:
                log.notes = clean_notes
        else:
            log = HabitLog(habit_id=habit.id, log_date=today, count=count, notes=clean_notes)
            db.add(log)
        db.commit()
        return {"habit": habit.name, "date": today.isoformat(), "count": log.count, "target": habit.target_per_day, "unit": habit.unit}


# ---------------- Tasks ----------------

def create_task(
    *,
    title: str,
    project: str = "Inbox",
    priority: str = "P2",
    due_at: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    prio = priority.strip().upper() if priority.strip().upper() in PRIORITY_ORDER else "P2"
    dt = _parse_dt(due_at)
    with SessionLocal() as db:
        row = Task(
            title=title.strip()[:240],
            project=(project.strip() or "Inbox")[:80],
            priority=prio,
            status="todo",
            due_at=dt,
            notes=notes.strip() or None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _task_dict(row)


def _task_dict(r: Task) -> Dict[str, Any]:
    return {
        "id": r.id,
        "title": r.title,
        "project": r.project,
        "priority": r.priority,
        "status": r.status,
        "due_at": r.due_at.isoformat() if r.due_at else None,
        "notes": r.notes,
    }


def list_tasks(status: str = "open", project: str = "", priority: str = "") -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Task)
        if status == "open":
            stmt = stmt.where(Task.status != "done")
        elif status in ("todo", "in_progress", "done"):
            stmt = stmt.where(Task.status == status)
        if project.strip():
            stmt = stmt.where(func.lower(Task.project) == project.strip().lower())
        if priority.strip():
            stmt = stmt.where(func.upper(Task.priority) == priority.strip().upper())
        rows = db.scalars(stmt.order_by(Task.created_at.desc()).limit(150)).all()
        rows_sorted = sorted(rows, key=lambda r: (PRIORITY_ORDER.get(r.priority, 2), r.due_at or datetime.max.replace(tzinfo=timezone.utc), -r.id))
        return [_task_dict(r) for r in rows_sorted]


def update_task_status(task_id: int, status: str) -> Dict[str, Any]:
    clean = status.strip().lower()
    if clean not in ("todo", "in_progress", "done"):
        return {"updated": False, "error": "status must be todo, in_progress, or done"}
    with SessionLocal() as db:
        row = db.get(Task, task_id)
        if not row:
            return {"updated": False, "error": "Task not found"}
        row.status = clean
        db.commit()
        return {"updated": True, "task": _task_dict(row)}


# ---------------- Subscriptions ----------------

def upsert_subscription(
    *,
    name: str,
    amount: float,
    cadence: str = "monthly",
    next_due_date: Optional[str] = None,
    category: str = "",
    auto_pay: bool = True,
    notes: str = "",
) -> Dict[str, Any]:
    clean_name = name.strip()[:140]
    cad = cadence.strip().lower() if cadence.strip().lower() in SUB_CADENCES else "monthly"
    due = _parse_date(next_due_date, default=advance(local_today(), cad))
    cat = category.strip() or infer_category(clean_name)
    with SessionLocal() as db:
        row = db.scalar(select(Subscription).where(func.lower(Subscription.name) == clean_name.lower()))
        if row:
            row.amount = Decimal(str(amount))
            row.cadence = cad
            row.next_due_date = due
            row.category = cat[:80]
            row.auto_pay = auto_pay
            row.active = True
            if notes:
                row.notes = notes
        else:
            row = Subscription(
                name=clean_name,
                amount=Decimal(str(amount)),
                currency=settings.default_currency,
                cadence=cad,
                next_due_date=due,
                category=cat[:80],
                auto_pay=auto_pay,
                active=True,
                notes=notes or None,
            )
            db.add(row)
        db.commit()
        db.refresh(row)
        return _sub_dict(row)


def _sub_dict(r: Subscription) -> Dict[str, Any]:
    days_until = (r.next_due_date - local_today()).days
    return {
        "id": r.id,
        "name": r.name,
        "amount": str(r.amount),
        "currency": r.currency,
        "cadence": r.cadence,
        "next_due_date": r.next_due_date.isoformat(),
        "days_until_due": days_until,
        "category": r.category,
        "auto_pay": r.auto_pay,
        "active": r.active,
        "notes": r.notes,
    }


def list_subscriptions(within_days: Optional[int] = None, include_inactive: bool = False) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Subscription).order_by(Subscription.next_due_date.asc())
        if not include_inactive:
            stmt = stmt.where(Subscription.active.is_(True))
        if within_days is not None:
            cutoff = local_today() + timedelta(days=max(within_days, 0))
            stmt = stmt.where(Subscription.next_due_date <= cutoff)
        return [_sub_dict(r) for r in db.scalars(stmt).all()]


def advance_subscription_cycle(sub_id: int, record_expense: bool = True) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(Subscription, sub_id)
        if not row:
            return {"updated": False, "error": "Subscription not found"}
        tx_id = None
        if record_expense:
            tx = Transaction(
                amount=row.amount,
                currency=row.currency,
                direction="debit",
                merchant=row.name[:160],
                category=row.category,
                source="subscription_cycle",
                is_recurring=True,
                occurred_at=datetime.now(timezone.utc),
            )
            db.add(tx)
            db.flush()
            tx_id = tx.id
        row.next_due_date = advance(row.next_due_date, row.cadence)
        db.commit()
        db.refresh(row)
        return {"updated": True, "transaction_id": tx_id, "subscription": _sub_dict(row)}


# ---------------- Splits / IOUs ----------------

def add_split(
    *,
    person: str,
    amount: float,
    direction: str = "owed_to_me",
    description: str = "",
) -> Dict[str, Any]:
    dir_clean = direction.strip().lower()
    if dir_clean not in ("owed_to_me", "i_owe"):
        dir_clean = "owed_to_me"
    with SessionLocal() as db:
        row = SplitEntry(
            person=person.strip()[:120],
            amount=Decimal(str(amount)),
            currency=settings.default_currency,
            direction=dir_clean,
            description=description.strip()[:240],
            settled=False,
            occurred_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _split_dict(row)


def _split_dict(r: SplitEntry) -> Dict[str, Any]:
    return {
        "id": r.id,
        "person": r.person,
        "amount": str(r.amount),
        "currency": r.currency,
        "direction": r.direction,
        "description": r.description,
        "settled": r.settled,
        "occurred_at": r.occurred_at.isoformat() if r.occurred_at else None,
    }


def list_splits(include_settled: bool = False) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(SplitEntry).order_by(SplitEntry.occurred_at.desc()).limit(150)
        if not include_settled:
            stmt = stmt.where(SplitEntry.settled.is_(False))
        return [_split_dict(r) for r in db.scalars(stmt).all()]


def split_balances() -> Dict[str, Any]:
    with SessionLocal() as db:
        rows = db.scalars(select(SplitEntry).where(SplitEntry.settled.is_(False))).all()
        by_person: Dict[str, Decimal] = {}
        display_names: Dict[str, str] = {}
        for r in rows:
            key = r.person.strip().lower()
            display_names.setdefault(key, r.person.strip())
            delta = r.amount if r.direction == "owed_to_me" else -r.amount
            by_person[key] = by_person.get(key, Decimal("0")) + delta

        balances = []
        total_owed_to_me = Decimal("0")
        total_i_owe = Decimal("0")
        for key, net in sorted(by_person.items(), key=lambda kv: abs(kv[1]), reverse=True):
            if net > 0:
                total_owed_to_me += net
                status = "owes_you"
            elif net < 0:
                total_i_owe += -net
                status = "you_owe"
            else:
                status = "even"
            balances.append(
                {
                    "person": display_names[key],
                    "net_amount": str(abs(net)),
                    "status": status,
                    "currency": settings.default_currency,
                }
            )
        return {
            "currency": settings.default_currency,
            "total_owed_to_me": str(total_owed_to_me),
            "total_i_owe": str(total_i_owe),
            "net_balance": str(total_owed_to_me - total_i_owe),
            "balances": balances,
        }


def settle_split(split_id: Optional[int] = None, person: Optional[str] = None) -> Dict[str, Any]:
    with SessionLocal() as db:
        count = 0
        if split_id is not None:
            row = db.get(SplitEntry, split_id)
            if not row:
                return {"settled": False, "error": "Split not found"}
            row.settled = True
            count = 1
        elif person and person.strip():
            rows = db.scalars(
                select(SplitEntry).where(
                    SplitEntry.settled.is_(False),
                    func.lower(SplitEntry.person) == person.strip().lower(),
                )
            ).all()
            for r in rows:
                r.settled = True
                count += 1
        db.commit()
        return {"settled": count > 0, "settled_count": count}


# ---------------- Bookmarks ----------------

def save_bookmark(
    *,
    title: str,
    url: str,
    tags: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    clean_url = url.strip()
    with SessionLocal() as db:
        existing = db.scalar(select(Bookmark).where(Bookmark.url == clean_url, Bookmark.read.is_(False)))
        if existing:
            if title.strip():
                existing.title = title.strip()[:240]
            if tags.strip():
                existing.tags = tags.strip()[:240]
            if summary.strip():
                existing.summary = summary.strip()
            db.commit()
            db.refresh(existing)
            return _bookmark_dict(existing)
        row = Bookmark(
            title=(title.strip() or clean_url)[:240],
            url=clean_url,
            tags=tags.strip()[:240],
            summary=summary.strip() or None,
            read=False,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _bookmark_dict(row)


def _bookmark_dict(r: Bookmark) -> Dict[str, Any]:
    return {
        "id": r.id,
        "title": r.title,
        "url": r.url,
        "tags": r.tags,
        "summary": r.summary,
        "read": r.read,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def list_bookmarks(unread_only: bool = False, q: str = "") -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(Bookmark).order_by(Bookmark.read.asc(), Bookmark.created_at.desc()).limit(100)
        if unread_only:
            stmt = stmt.where(Bookmark.read.is_(False))
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Bookmark.title.ilike(like), Bookmark.url.ilike(like), Bookmark.tags.ilike(like)))
        return [_bookmark_dict(r) for r in db.scalars(stmt).all()]


def mark_bookmark_read(bookmark_id: int) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(Bookmark, bookmark_id)
        if not row:
            return {"updated": False, "error": "Bookmark not found"}
        row.read = True
        db.commit()
        return {"updated": True, "bookmark": _bookmark_dict(row)}


# ---------------- Health Logs ----------------

def log_health(
    *,
    metric: str,
    value: float,
    unit: str = "",
    notes: str = "",
    log_date: Optional[str] = None,
) -> Dict[str, Any]:
    d = _parse_date(log_date, default=local_today())
    clean_metric = metric.strip().lower()[:60]
    default_units = {"sleep_hrs": "hrs", "weight_kg": "kg", "steps": "steps", "workout": "mins", "mood": "/5"}
    resolved_unit = unit.strip()[:32] or default_units.get(clean_metric, "")
    with SessionLocal() as db:
        row = HealthLog(
            log_date=d,
            metric=clean_metric,
            value=float(value),
            unit=resolved_unit,
            notes=notes.strip()[:240] or None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {
            "id": row.id,
            "log_date": row.log_date.isoformat(),
            "metric": row.metric,
            "value": row.value,
            "unit": row.unit,
            "notes": row.notes,
        }


def health_summary(days: int = 14) -> Dict[str, Any]:
    cutoff = local_today() - timedelta(days=max(days, 1))
    with SessionLocal() as db:
        rows = db.scalars(
            select(HealthLog).where(HealthLog.log_date >= cutoff).order_by(HealthLog.log_date.desc(), HealthLog.id.desc())
        ).all()
        grouped: Dict[str, List[HealthLog]] = {}
        for r in rows:
            grouped.setdefault(r.metric, []).append(r)
        averages = []
        for metric, items in sorted(grouped.items()):
            avg_val = round(sum(i.value for i in items) / len(items), 2)
            averages.append(
                {
                    "metric": metric,
                    "entries": len(items),
                    "average": avg_val,
                    "latest": items[0].value,
                    "unit": items[0].unit,
                }
            )
        recent = [
            {
                "id": r.id,
                "log_date": r.log_date.isoformat(),
                "metric": r.metric,
                "value": r.value,
                "unit": r.unit,
                "notes": r.notes,
            }
            for r in rows[:40]
        ]
        return {"window_days": days, "averages": averages, "logs": recent}


# ---------------- Career / Job Applications ----------------

def log_job_application(
    *,
    company: str,
    role: str,
    location: str = "",
    status: str = "applied",
    url: str = "",
    fit_score: int = 0,
    follow_up_date: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    valid = {"saved", "applied", "oa", "interview", "offer", "rejected"}
    st = status.strip().lower() if status.strip().lower() in valid else "applied"
    fdate = _parse_date(follow_up_date, default=(local_today() + timedelta(days=7) if st == "applied" else None))
    with SessionLocal() as db:
        row = JobApplication(
            company=company.strip()[:140],
            role=role.strip()[:180],
            location=location.strip()[:120],
            status=st,
            url=url.strip(),
            fit_score=max(0, min(100, int(fit_score))),
            follow_up_date=fdate,
            notes=notes.strip() or None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _job_dict(row)


def _job_dict(r: JobApplication) -> Dict[str, Any]:
    return {
        "id": r.id,
        "company": r.company,
        "role": r.role,
        "location": r.location,
        "status": r.status,
        "url": r.url,
        "fit_score": r.fit_score,
        "follow_up_date": r.follow_up_date.isoformat() if r.follow_up_date else None,
        "notes": r.notes,
    }


def list_job_applications(status: str = "all") -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(JobApplication).order_by(JobApplication.updated_at.desc(), JobApplication.id.desc()).limit(100)
        if status and status != "all":
            stmt = stmt.where(JobApplication.status == status.strip().lower())
        return [_job_dict(r) for r in db.scalars(stmt).all()]


def update_job_status(job_id: int, status: str, notes: str = "") -> Dict[str, Any]:
    valid = {"saved", "applied", "oa", "interview", "offer", "rejected"}
    st = status.strip().lower()
    if st not in valid:
        return {"updated": False, "error": f"status must be one of {sorted(valid)}"}
    with SessionLocal() as db:
        row = db.get(JobApplication, job_id)
        if not row:
            return {"updated": False, "error": "Job application not found"}
        row.status = st
        if notes.strip():
            row.notes = notes.strip()
        db.commit()
        db.refresh(row)
        return {"updated": True, "job": _job_dict(row)}


# ---------------- Document Expiry Vault ----------------

def add_doc_expiry(
    *,
    title: str,
    doc_type: str = "other",
    expiry_date: Optional[str] = None,
    reminder_days_before: int = 30,
    notes: str = "",
) -> Dict[str, Any]:
    exp = _parse_date(expiry_date)
    with SessionLocal() as db:
        row = DocVaultItem(
            title=title.strip()[:180],
            doc_type=(doc_type.strip().lower() or "other")[:60],
            expiry_date=exp,
            reminder_days_before=max(1, int(reminder_days_before)),
            notes=notes.strip() or None,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _doc_dict(row)


def _doc_dict(r: DocVaultItem) -> Dict[str, Any]:
    days_left = (r.expiry_date - local_today()).days if r.expiry_date else None
    return {
        "id": r.id,
        "title": r.title,
        "doc_type": r.doc_type,
        "expiry_date": r.expiry_date.isoformat() if r.expiry_date else None,
        "days_left": days_left,
        "expiring_soon": days_left is not None and days_left <= r.reminder_days_before,
        "reminder_days_before": r.reminder_days_before,
        "notes": r.notes,
    }


def list_doc_expiries(within_days: Optional[int] = None) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(DocVaultItem).order_by(DocVaultItem.expiry_date.asc()).limit(100)
        if within_days is not None:
            cutoff = local_today() + timedelta(days=max(within_days, 0))
            stmt = stmt.where(DocVaultItem.expiry_date.is_not(None), DocVaultItem.expiry_date <= cutoff)
        return [_doc_dict(r) for r in db.scalars(stmt).all()]


# ---------------- Personal CRM / Contacts ----------------

def upsert_contact(
    *,
    name: str,
    relationship: str = "peer",
    company: str = "",
    contact_info: str = "",
    last_contacted: Optional[str] = None,
    cadence_days: int = 45,
    notes: str = "",
) -> Dict[str, Any]:
    clean = name.strip()[:140]
    lc = _parse_date(last_contacted, default=local_today())
    with SessionLocal() as db:
        row = db.scalar(select(Contact).where(func.lower(Contact.name) == clean.lower()))
        if row:
            row.relationship = (relationship.strip().lower() or row.relationship)[:60]
            if company.strip():
                row.company = company.strip()[:140]
            if contact_info.strip():
                row.contact_info = contact_info.strip()[:200]
            row.last_contacted = lc
            row.cadence_days = max(1, int(cadence_days))
            if notes.strip():
                row.notes = notes.strip()
        else:
            row = Contact(
                name=clean,
                relationship=(relationship.strip().lower() or "peer")[:60],
                company=company.strip()[:140],
                contact_info=contact_info.strip()[:200],
                last_contacted=lc,
                cadence_days=max(1, int(cadence_days)),
                notes=notes.strip() or None,
            )
            db.add(row)
        db.commit()
        db.refresh(row)
        return _contact_dict(row)


def _contact_dict(r: Contact) -> Dict[str, Any]:
    days_since = (local_today() - r.last_contacted).days if r.last_contacted else None
    overdue = days_since is None or days_since >= r.cadence_days
    return {
        "id": r.id,
        "name": r.name,
        "relationship": r.relationship,
        "company": r.company,
        "contact_info": r.contact_info,
        "last_contacted": r.last_contacted.isoformat() if r.last_contacted else None,
        "days_since_contact": days_since,
        "cadence_days": r.cadence_days,
        "overdue": overdue,
        "notes": r.notes,
    }


def list_contacts(only_overdue: bool = False) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = [_contact_dict(r) for r in db.scalars(select(Contact).order_by(Contact.name.asc())).all()]
        if only_overdue:
            return [c for c in rows if c["overdue"]]
        return rows


# ---------------- Habits Helper ----------------

def compute_habit_streaks() -> List[Dict[str, Any]]:
    today = local_today()
    with SessionLocal() as db:
        habits = db.scalars(select(Habit).order_by(Habit.name.asc())).all()
        results = []
        for h in habits:
            logs = db.scalars(
                select(HabitLog).where(HabitLog.habit_id == h.id).order_by(HabitLog.log_date.desc()).limit(60)
            ).all()
            by_day = {lg.log_date: lg.count for lg in logs}
            streak = 0
            cursor = today if by_day.get(today, 0) >= h.target_per_day else today - timedelta(days=1)
            while by_day.get(cursor, 0) >= h.target_per_day:
                streak += 1
                cursor -= timedelta(days=1)
            results.append(
                {
                    "id": h.id,
                    "name": h.name,
                    "today_count": by_day.get(today, 0),
                    "target_per_day": h.target_per_day,
                    "unit": h.unit,
                    "streak_days": streak,
                }
            )
        return results


# ---------------- WhatsApp Sync ----------------

_WA_NOISE = re.compile(
    r"^(?:checking for new messages|whatsapp web is currently active|waiting for this message.*|this message was deleted|deleted this message|\d+\s+new messages?|\d+\s+messages?(?:\s+from \d+ chats?)?|incoming (?:voice|video) call|ongoing (?:voice|video) call|missed (?:voice|video) call|ringing\.*|backup in progress.*|restoring media.*|tap for more info)$",
    re.I,
)
_WA_OTP = re.compile(r"\b(?:otp|one.?time password|verification code|authentication code|do not share)\b", re.I)
_WA_COUNT_SUFFIX = re.compile(r"\s*\(\d+\s+messages?\)$", re.I)
_WA_EXPORT_LINE = re.compile(
    r"^(?:\[)?(\d{1,2}/\d{1,2}/\d{2,4}),\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[apAP][mM])?)(?:\])?(?:\s+-\s+|\s+)([^:]{1,120}):\s+(.*)$"
)


def _wa_dict(r: WhatsAppMessage) -> Dict[str, Any]:
    return {
        "id": r.id,
        "chat_name": r.chat_name,
        "sender": r.sender,
        "is_group": r.is_group,
        "body": r.body,
        "package_name": r.package_name,
        "read": r.read,
        "received_at": r.received_at.isoformat() if r.received_at else None,
    }


def _parse_wa_header(title: str, conversation_title: str = "") -> Dict[str, Any]:
    raw_title = _WA_COUNT_SUFFIX.sub("", (title or "").strip())
    conv = _WA_COUNT_SUFFIX.sub("", (conversation_title or "").strip())
    if conv and raw_title and conv.lower() != raw_title.lower():
        if raw_title.lower().startswith(conv.lower() + ":"):
            sender = raw_title[len(conv) + 1:].strip() or conv
            return {"chat_name": conv[:180], "sender": sender[:140], "is_group": True}
        return {"chat_name": conv[:180], "sender": raw_title[:140], "is_group": True}
    if ": " in raw_title:
        chat_part, sender_part = raw_title.split(": ", 1)
        if chat_part.strip() and sender_part.strip():
            return {"chat_name": chat_part.strip()[:180], "sender": sender_part.strip()[:140], "is_group": True}
    name = (conv or raw_title or "WhatsApp")[:140]
    return {"chat_name": name[:180], "sender": name, "is_group": False}


def _norm_wa_body(text: str) -> str:
    return " ".join((text or "").split()).strip()


def ingest_whatsapp_message(
    *,
    package_name: str,
    title: str,
    text: str,
    posted_at: datetime,
    event_id: str,
    conversation_title: str = "",
) -> Dict[str, Any]:
    body = (text or "").strip()
    if not body or _WA_NOISE.match(body) or _WA_OTP.search(f"{title} {body}"):
        return {"accepted": False, "reason": "noise_or_sensitive"}

    parsed = _parse_wa_header(title, conversation_title)
    when = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
    eid = (event_id or "").strip()[:240]
    norm_body = _norm_wa_body(body)
    if not eid:
        eid = hashlib.sha256(f"{parsed['chat_name'].lower()}|{parsed['sender'].lower()}|{norm_body}|{when.isoformat()}".encode("utf-8")).hexdigest()

    with SessionLocal() as db:
        if db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.event_id == eid)):
            return {"accepted": False, "reason": "duplicate"}

        recent_rows = db.scalars(
            select(WhatsAppMessage).where(
                func.lower(WhatsAppMessage.chat_name) == parsed["chat_name"].lower(),
                WhatsAppMessage.received_at >= when - timedelta(hours=24),
                WhatsAppMessage.received_at <= when + timedelta(hours=24),
            )
        ).all()
        for prev in recent_rows:
            prev_norm = _norm_wa_body(prev.body)
            if prev.sender.lower() == parsed["sender"].lower() and prev_norm == norm_body:
                return {"accepted": False, "reason": "duplicate"}

        # If legacy Android notification concatenated multiple unread lines, keep only unseen lines
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if len(lines) > 1 and recent_rows:
            seen_norms = {_norm_wa_body(r.body) for r in recent_rows}
            unseen = [ln for ln in lines if _norm_wa_body(ln) not in seen_norms and not _WA_NOISE.match(ln)]
            if not unseen:
                return {"accepted": False, "reason": "duplicate"}
            body = "\n".join(unseen)

        raw_body = "[redacted]" if settings.redact_raw_notifications else body[:4000]
        row = WhatsAppMessage(
            event_id=eid,
            package_name=package_name[:80],
            chat_name=parsed["chat_name"],
            sender=parsed["sender"],
            is_group=parsed["is_group"],
            body=raw_body,
            read=False,
            received_at=when,
        )
        db.add(row)

        crm_updated = False
        if not parsed["is_group"]:
            contact = db.scalar(select(Contact).where(func.lower(Contact.name) == parsed["sender"].lower()))
            if contact and (contact.last_contacted is None or when.date() > contact.last_contacted):
                contact.last_contacted = when.date()
                crm_updated = True

        db.commit()
        db.refresh(row)
        return {
            "accepted": True,
            "kind": "whatsapp",
            "id": row.id,
            "chat_name": row.chat_name,
            "sender": row.sender,
            "is_group": row.is_group,
            "crm_updated": crm_updated,
        }


def deduplicate_whatsapp_messages() -> Dict[str, Any]:
    """Remove previously stored duplicate WhatsApp messages keeping the earliest occurrence per (chat, sender, normalized body, 24h)."""
    with SessionLocal() as db:
        rows = db.scalars(select(WhatsAppMessage).order_by(WhatsAppMessage.received_at.asc(), WhatsAppMessage.id.asc())).all()
        seen: Dict[tuple, datetime] = {}
        removed = 0
        for r in rows:
            key = (r.chat_name.strip().lower(), r.sender.strip().lower(), _norm_wa_body(r.body))
            prev_ts = seen.get(key)
            if prev_ts is not None and abs((r.received_at - prev_ts).total_seconds()) <= 86400:
                db.delete(r)
                removed += 1
            else:
                seen[key] = r.received_at
        if removed:
            db.commit()
        return {"removed": removed, "remaining": len(rows) - removed}


def list_whatsapp_messages(limit: int = 30, chat: str = "", unread_only: bool = False) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(WhatsAppMessage).order_by(WhatsAppMessage.received_at.desc(), WhatsAppMessage.id.desc())
        if unread_only:
            stmt = stmt.where(WhatsAppMessage.read.is_(False))
        if chat.strip():
            like = f"%{chat.strip()}%"
            stmt = stmt.where(or_(WhatsAppMessage.chat_name.ilike(like), WhatsAppMessage.sender.ilike(like)))
        rows = db.scalars(stmt.limit(min(max(limit, 1), 200))).all()
        return [_wa_dict(r) for r in rows]


def search_whatsapp_messages(query: str, limit: int = 25) -> List[Dict[str, Any]]:
    q = query.strip()
    if not q:
        return []
    like = f"%{q}%"
    with SessionLocal() as db:
        rows = db.scalars(
            select(WhatsAppMessage)
            .where(
                or_(
                    WhatsAppMessage.chat_name.ilike(like),
                    WhatsAppMessage.sender.ilike(like),
                    WhatsAppMessage.body.ilike(like),
                )
            )
            .order_by(WhatsAppMessage.received_at.desc(), WhatsAppMessage.id.desc())
            .limit(min(max(limit, 1), 100))
        ).all()
        return [_wa_dict(r) for r in rows]


def mark_whatsapp_read(message_id: Optional[int] = None, chat: Optional[str] = None) -> Dict[str, Any]:
    with SessionLocal() as db:
        count = 0
        if message_id is not None and message_id > 0:
            row = db.get(WhatsAppMessage, message_id)
            if not row:
                return {"updated": False, "error": "Message not found"}
            if not row.read:
                row.read = True
                count = 1
        elif chat and chat.strip():
            rows = db.scalars(
                select(WhatsAppMessage).where(
                    WhatsAppMessage.read.is_(False),
                    func.lower(WhatsAppMessage.chat_name) == chat.strip().lower(),
                )
            ).all()
            for r in rows:
                r.read = True
                count += 1
        else:
            rows = db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.read.is_(False))).all()
            for r in rows:
                r.read = True
                count += 1
        db.commit()
        return {"updated": True, "marked_read": count}


def _parse_wa_export_dt(date_s: str, time_s: str) -> datetime:
    clean_t = time_s.strip().upper().replace("\u202f", " ")
    for dfmt in ("%d/%m/%y", "%d/%m/%Y", "%m/%d/%y", "%m/%d/%Y"):
        for tfmt in ("%I:%M %p", "%I:%M:%S %p", "%H:%M", "%H:%M:%S"):
            try:
                return datetime.strptime(f"{date_s.strip()} {clean_t}", f"{dfmt} {tfmt}").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return datetime.now(timezone.utc)


def import_whatsapp_export(chat_name: str, export_text: str) -> Dict[str, Any]:
    clean_chat = (chat_name or "WhatsApp Export").strip()[:180]
    lines = (export_text or "").splitlines()
    parsed_msgs: List[Dict[str, Any]] = []
    for line in lines:
        m = _WA_EXPORT_LINE.match(line.strip())
        if m:
            dt = _parse_wa_export_dt(m.group(1), m.group(2))
            sender = m.group(3).strip()[:140]
            body = m.group(4).strip()
            if body and body != "<Media omitted>" and not _WA_OTP.search(body):
                parsed_msgs.append({"dt": dt, "sender": sender, "body": body})
        elif parsed_msgs and line.strip():
            parsed_msgs[-1]["body"] += "\n" + line.strip()

    inserted = 0
    skipped = 0
    is_group = len({m["sender"].lower() for m in parsed_msgs}) > 2
    with SessionLocal() as db:
        for idx, item in enumerate(parsed_msgs[:500]):
            eid = "wa-export:" + hashlib.sha256(
                f"{clean_chat}|{item['dt'].isoformat()}|{item['sender']}|{item['body']}|{idx}".encode("utf-8")
            ).hexdigest()[:40]
            if db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.event_id == eid)):
                skipped += 1
                continue
            db.add(
                WhatsAppMessage(
                    event_id=eid,
                    package_name="com.whatsapp.export",
                    chat_name=clean_chat,
                    sender=item["sender"],
                    is_group=is_group,
                    body=item["body"][:4000],
                    read=True,
                    received_at=item["dt"],
                )
            )
            inserted += 1
        db.commit()
    return {"imported": inserted, "skipped": skipped, "chat_name": clean_chat}


# ---------------- Cross-OS Universal Search & Unified Briefing ----------------

def search_everything(query: str, limit: int = 25) -> Dict[str, Any]:
    q = query.strip()
    if not q:
        return {"query": "", "total_hits": 0, "results": {}}
    like = f"%{q}%"
    cap = min(max(limit, 1), 50)
    with SessionLocal() as db:
        txs = db.scalars(
            select(Transaction).where(or_(Transaction.merchant.ilike(like), Transaction.category.ilike(like))).limit(cap)
        ).all()
        notes = db.scalars(
            select(Note).where(or_(Note.title.ilike(like), Note.content.ilike(like), Note.tags.ilike(like))).limit(cap)
        ).all()
        tasks = db.scalars(
            select(Task).where(or_(Task.title.ilike(like), Task.project.ilike(like), Task.notes.ilike(like))).limit(cap)
        ).all()
        rems = db.scalars(
            select(Reminder).where(or_(Reminder.title.ilike(like), Reminder.notes.ilike(like))).limit(cap)
        ).all()
        subs = db.scalars(
            select(Subscription).where(or_(Subscription.name.ilike(like), Subscription.category.ilike(like))).limit(cap)
        ).all()
        splits = db.scalars(
            select(SplitEntry).where(or_(SplitEntry.person.ilike(like), SplitEntry.description.ilike(like))).limit(cap)
        ).all()
        bms = db.scalars(
            select(Bookmark).where(or_(Bookmark.title.ilike(like), Bookmark.url.ilike(like), Bookmark.tags.ilike(like))).limit(cap)
        ).all()
        jobs = db.scalars(
            select(JobApplication).where(or_(JobApplication.company.ilike(like), JobApplication.role.ilike(like), JobApplication.notes.ilike(like))).limit(cap)
        ).all()
        docs = db.scalars(
            select(DocVaultItem).where(or_(DocVaultItem.title.ilike(like), DocVaultItem.doc_type.ilike(like), DocVaultItem.notes.ilike(like))).limit(cap)
        ).all()
        contacts = db.scalars(
            select(Contact).where(or_(Contact.name.ilike(like), Contact.company.ilike(like), Contact.notes.ilike(like))).limit(cap)
        ).all()
        wa_msgs = db.scalars(
            select(WhatsAppMessage).where(
                or_(WhatsAppMessage.chat_name.ilike(like), WhatsAppMessage.sender.ilike(like), WhatsAppMessage.body.ilike(like))
            ).order_by(WhatsAppMessage.received_at.desc()).limit(cap)
        ).all()

    results = {
        "transactions": [
            {
                "id": r.id,
                "merchant": r.merchant,
                "amount": str(r.amount),
                "currency": r.currency,
                "direction": r.direction,
                "category": r.category,
                "occurred_at": r.occurred_at.isoformat() if r.occurred_at else None,
            }
            for r in txs
        ],
        "notes": [{"id": r.id, "title": r.title, "tags": r.tags} for r in notes],
        "tasks": [_task_dict(r) for r in tasks],
        "reminders": [{"id": r.id, "title": r.title, "due_at": r.due_at.isoformat()} for r in rems],
        "subscriptions": [_sub_dict(r) for r in subs],
        "splits": [_split_dict(r) for r in splits],
        "bookmarks": [_bookmark_dict(r) for r in bms],
        "jobs": [_job_dict(r) for r in jobs],
        "docs": [_doc_dict(r) for r in docs],
        "contacts": [_contact_dict(r) for r in contacts],
        "whatsapp": [_wa_dict(r) for r in wa_msgs],
    }
    non_empty = {k: v for k, v in results.items() if v}
    total = sum(len(v) for v in non_empty.values())
    return {"query": q, "total_hits": total, "results": non_empty}


def unified_briefing() -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    _, month_start, _ = month_bounds_utc()
    with SessionLocal() as db:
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
        "upcoming_reminders": list_reminders(limit=10),
        "open_tasks": list_tasks(status="open")[:10],
        "upcoming_subscriptions": list_subscriptions(within_days=7),
        "split_summary": split_balances(),
        "unread_bookmarks": list_bookmarks(unread_only=True)[:8],
        "active_jobs": [j for j in list_job_applications("all") if j["status"] in ("applied", "oa", "interview", "offer")][:8],
        "expiring_docs": list_doc_expiries(within_days=30),
        "contacts_to_ping": list_contacts(only_overdue=True)[:8],
        "unread_whatsapp": list_whatsapp_messages(limit=10, unread_only=True),
        "pinned_notes": [{"id": n.id, "title": n.title} for n in pinned],
        "habits": compute_habit_streaks(),
        "health_summary": health_summary(days=7)["averages"],
    }
