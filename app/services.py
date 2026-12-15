import calendar
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from sqlalchemy import func, or_, select
from .categorizer import infer_category
from .config import LOCAL_TZ, local_today, month_bounds_utc, settings
from .events import event_bus
from .push import notify_devices_data, notify_devices_sync_reminders
from .db import SessionLocal
from .models import (
    Bookmark,
    Budget,
    ClipboardItem,
    ConnectedDevice,
    DropFile,
    Habit,
    HabitLog,
    HandoffItem,
    MirroredNotification,
    Note,
    Reminder,
    SplitEntry,
    Subscription,
    Task,
    Transaction,
    WhatsAppMessage,
    WhatsAppMutedChat,
)

CADENCE_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}
CADENCES = ("daily", "weekly", "monthly", "quarterly", "yearly")
SUB_CADENCES = ("weekly", "monthly", "quarterly", "yearly")
REMINDER_RECURRENCES = ("daily", "weekly", "monthly", "yearly")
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
        rows_sorted = sorted(rows, key=lambda r: (PRIORITY_ORDER.get(r.priority, 2), r.due_at.replace(tzinfo=None) if r.due_at else datetime.max, -r.id))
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
        "received_at": _iso_utc(r.received_at),
    }


def _purge_old_whatsapp(db) -> int:
    days = settings.whatsapp_retention_days
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    old = db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.created_at < cutoff)).all()
    for r in old:
        db.delete(r)
    return len(old)


def muted_whatsapp_chats() -> List[str]:
    with SessionLocal() as db:
        return [c.lower() for c in db.scalars(select(WhatsAppMutedChat.chat_name)).all()]


def set_whatsapp_chat_muted(chat: str, muted: bool = True) -> Dict[str, Any]:
    name = (chat or "").strip()[:180]
    if not name:
        return {"updated": False, "error": "chat is required"}
    key = name.lower()
    with SessionLocal() as db:
        row = next((r for r in db.scalars(select(WhatsAppMutedChat)).all() if r.chat_name.lower() == key), None)
        if muted and not row:
            db.add(WhatsAppMutedChat(chat_name=name))
        elif not muted and row:
            db.delete(row)
        cleared = 0
        if muted:
            for r in db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.read.is_(False))).all():
                if r.chat_name.lower() == key:
                    r.read = True
                    cleared += 1
        db.commit()
    return {"updated": True, "chat": name, "muted": muted, "marked_read": cleared}


def whatsapp_inbox(limit: int = 20) -> List[Dict[str, Any]]:
    """Unread WhatsApp messages grouped per chat, newest chat first."""
    with SessionLocal() as db:
        rows = db.scalars(
            select(WhatsAppMessage)
            .where(WhatsAppMessage.read.is_(False))
            .order_by(WhatsAppMessage.received_at.desc(), WhatsAppMessage.id.desc())
            .limit(1000)
        ).all()
    chats: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        key = r.chat_name.lower()
        if key not in chats:
            chats[key] = {
                "chat_name": r.chat_name,
                "is_group": r.is_group,
                "unread": 0,
                "senders": [],
                "last_sender": r.sender,
                "last_message": r.body[:200],
                "last_at": _iso_utc(r.received_at),
                "action_items": 0,
            }
        chat = chats[key]
        chat["unread"] += 1
        if r.sender not in chat["senders"] and len(chat["senders"]) < 5:
            chat["senders"].append(r.sender)
        if _wa_action_kinds(r.body):
            chat["action_items"] += 1
    return list(chats.values())[: min(max(limit, 1), 100)]


_WA_MONEY = re.compile(r"(?:₹|\brs\.?|\binr\b)\s*\d|\b(?:pay|paid|send|transfer|owe|owes|due|split|upi|gpay)\b[^\n]{0,40}\d", re.I)
_WA_TIME = re.compile(
    r"\b(?:tomorrow|tonight|today|tmrw|next week|this weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day|deadline|by eod)\b"
    r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\bat\s+\d{1,2}(?::\d{2})?\b",
    re.I,
)
_WA_REQUEST = re.compile(r"\b(?:can you|could you|please|pls|plz|don't forget|dont forget|remind|call me|let me know|send me)\b", re.I)


def _wa_action_kinds(body: str) -> List[str]:
    kinds = []
    if _WA_MONEY.search(body or ""):
        kinds.append("money")
    if _WA_TIME.search(body or ""):
        kinds.append("time")
    if _WA_REQUEST.search(body or ""):
        kinds.append("request")
    return kinds


def whatsapp_action_items(days: int = 7, limit: int = 30) -> List[Dict[str, Any]]:
    """Recent unread WhatsApp messages that look like asks: money requests, plans with a time, or explicit requests."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(days, 1))
    with SessionLocal() as db:
        rows = db.scalars(
            select(WhatsAppMessage)
            .where(WhatsAppMessage.received_at >= cutoff, WhatsAppMessage.read.is_(False))
            .order_by(WhatsAppMessage.received_at.desc(), WhatsAppMessage.id.desc())
            .limit(500)
        ).all()
    items = []
    for r in rows:
        kinds = _wa_action_kinds(r.body)
        if kinds:
            items.append({**_wa_dict(r), "kinds": kinds})
        if len(items) >= min(max(limit, 1), 100):
            break
    return items


def whatsapp_to_task(message_id: int, priority: str = "P2", due_at: Optional[str] = None) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(WhatsAppMessage, message_id)
        if not row:
            return {"created": False, "error": "Message not found"}
        who = row.sender if not row.is_group or row.sender == row.chat_name else f"{row.sender} ({row.chat_name})"
        first_line = (row.body.splitlines() or [""])[0]
        title = f"{who}: {first_line}"[:240]
        notes = f"From WhatsApp {row.chat_name} at {_iso_utc(row.received_at)} (message #{row.id})\n\n{row.body}"
    with SessionLocal() as db:
        existing = db.scalar(select(Task).where(Task.project == "WhatsApp", Task.notes == notes.strip()).limit(1))
        if existing:
            mark_whatsapp_read(message_id=message_id)
            return {"created": False, "existing": True, "task": _task_dict(existing)}
    task = create_task(title=title, project="WhatsApp", priority=priority, due_at=due_at, notes=notes)
    mark_whatsapp_read(message_id=message_id)
    return {"created": True, "task": task}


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
    if parsed["chat_name"].lower() in muted_whatsapp_chats():
        return {"accepted": False, "reason": "muted"}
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
        _purge_old_whatsapp(db)
        db.commit()
        db.refresh(row)
        return {
            "accepted": True,
            "kind": "whatsapp",
            "id": row.id,
            "chat_name": row.chat_name,
            "sender": row.sender,
            "is_group": row.is_group,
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
    """Naive local wall-clock time as written in the export."""
    clean_t = time_s.strip().upper().replace("\u202f", " ")
    for dfmt in ("%d/%m/%y", "%d/%m/%Y", "%m/%d/%y", "%m/%d/%Y"):
        for tfmt in ("%I:%M %p", "%I:%M:%S %p", "%H:%M", "%H:%M:%S"):
            try:
                return datetime.strptime(f"{date_s.strip()} {clean_t}", f"{dfmt} {tfmt}")
            except ValueError:
                continue
    return datetime.now(LOCAL_TZ).replace(tzinfo=None)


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
            # Event IDs keep the original naive-as-UTC timestamp so re-imports of older exports still dedupe.
            eid = "wa-export:" + hashlib.sha256(
                f"{clean_chat}|{item['dt'].replace(tzinfo=timezone.utc).isoformat()}|{item['sender']}|{item['body']}|{idx}".encode("utf-8")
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
                    received_at=item["dt"].replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc),
                )
            )
            inserted += 1
        db.commit()
    return {"imported": inserted, "skipped": skipped, "chat_name": clean_chat}


# ---------------- Ecosystem Continuity (Devices, Clipboard & Handoff) ----------------

_URL_RE = re.compile(r"^https?://\S+$", re.I)


def _device_dict(d: ConnectedDevice) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    seen = d.last_seen_at if d.last_seen_at.tzinfo else d.last_seen_at.replace(tzinfo=timezone.utc)
    age_s = max(0, int((now - seen).total_seconds()))
    status = "online" if age_s <= 180 else "idle" if age_s <= 900 else "offline"
    return {
        "id": d.id,
        "device_id": d.device_id,
        "name": d.name,
        "platform": d.platform,
        "battery_level": d.battery_level,
        "is_charging": d.is_charging,
        "active_app": d.active_app,
        "capabilities": [c.strip() for c in (d.capabilities or "").split(",") if c.strip()],
        "status": status,
        "seconds_since_seen": age_s,
        "last_seen_at": _iso_utc(d.last_seen_at),
    }


def _clipboard_dict(c: ClipboardItem) -> Dict[str, Any]:
    return {
        "id": c.id,
        "content": c.content,
        "kind": c.kind,
        "source_device_id": c.source_device_id,
        "source_device_name": c.source_device_name,
        "source_platform": c.source_platform,
        "pinned": c.pinned,
        "created_at": _iso_utc(c.created_at),
    }


def _handoff_dict(h: HandoffItem) -> Dict[str, Any]:
    return {
        "id": h.id,
        "title": h.title,
        "url": h.url,
        "text": h.text,
        "kind": h.kind,
        "source_device_id": h.source_device_id,
        "source_device_name": h.source_device_name,
        "target_device_id": h.target_device_id,
        "status": h.status,
        "created_at": _iso_utc(h.created_at),
        "opened_at": _iso_utc(h.opened_at),
    }


def upsert_device(
    *,
    device_id: str,
    name: str = "",
    platform: str = "unknown",
    battery_level: Optional[int] = None,
    is_charging: Optional[bool] = None,
    active_app: str = "",
    capabilities: str = "",
) -> Dict[str, Any]:
    """Register or refresh a companion device's live presence and telemetry."""
    did = (device_id or "").strip()[:120]
    if not did:
        raise ValueError("device_id is required")
    now = datetime.now(timezone.utc)
    clean_batt = max(0, min(100, int(battery_level))) if battery_level is not None else None
    clean_plat = (platform or "unknown").strip().lower()[:32]
    clean_name = (name or "").strip()[:140]
    with SessionLocal() as db:
        row = db.scalar(select(ConnectedDevice).where(ConnectedDevice.device_id == did))
        if row:
            if clean_name:
                row.name = clean_name
            if clean_plat and clean_plat != "unknown":
                row.platform = clean_plat
            if clean_batt is not None:
                row.battery_level = clean_batt
            if is_charging is not None:
                row.is_charging = bool(is_charging)
            if active_app is not None:
                row.active_app = active_app.strip()[:160]
            if capabilities:
                row.capabilities = capabilities.strip()[:240]
            row.last_seen_at = now
        else:
            row = ConnectedDevice(
                device_id=did,
                name=clean_name or did,
                platform=clean_plat,
                battery_level=clean_batt,
                is_charging=is_charging,
                active_app=(active_app or "").strip()[:160],
                capabilities=(capabilities or "").strip()[:240],
                last_seen_at=now,
            )
            db.add(row)
        db.commit()
        db.refresh(row)
        out = _device_dict(row)
    event_bus.publish("device.heartbeat", out)
    return out


def list_devices() -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = db.scalars(select(ConnectedDevice).order_by(ConnectedDevice.last_seen_at.desc())).all()
        return [_device_dict(r) for r in rows]


def ping_device(target_device_id: str = "", message: str = "Ping from ShikharOS", source_device_name: str = "") -> Dict[str, Any]:
    """Ring/notify a registered device (Find My / Continuity ping) via FCM and real-time SSE."""
    payload = {
        "action": "ping_device",
        "target_device_id": target_device_id.strip(),
        "message": (message or "Ping from ShikharOS").strip()[:200],
        "source_device_name": (source_device_name or "ShikharOS").strip()[:120],
    }
    event_bus.publish("device.ping", payload)
    push_res = notify_devices_data(payload, target_device_id=target_device_id or None)
    return {"pinged": True, **payload, "push": push_res}


def _infer_clipboard_kind(content: str, explicit_kind: str = "") -> str:
    k = (explicit_kind or "").strip().lower()
    if k in ("text", "url", "code"):
        return k
    stripped = content.strip()
    if _URL_RE.match(stripped):
        return "url"
    if "\n" in stripped and any(tok in stripped for tok in ("def ", "class ", "import ", "{", "=>", "SELECT ")):
        return "code"
    return "text"


def push_clipboard(
    *,
    content: str,
    kind: str = "",
    source_device_id: str = "",
    source_device_name: str = "",
    source_platform: str = "",
    pinned: bool = False,
) -> Dict[str, Any]:
    """Push content to Universal Clipboard, deduplicating consecutive identical items."""
    raw = (content or "").strip()
    if not raw:
        raise ValueError("Clipboard content cannot be empty")
    raw = raw[:20000]
    chash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    resolved_kind = _infer_clipboard_kind(raw, kind)

    with SessionLocal() as db:
        latest = db.scalar(select(ClipboardItem).order_by(ClipboardItem.created_at.desc(), ClipboardItem.id.desc()).limit(1))
        if latest and latest.content_hash == chash:
            return {"pushed": False, "duplicate": True, "item": _clipboard_dict(latest)}

        row = ClipboardItem(
            content=raw,
            kind=resolved_kind,
            content_hash=chash,
            source_device_id=(source_device_id or "").strip()[:120],
            source_device_name=(source_device_name or "Unknown").strip()[:140],
            source_platform=(source_platform or "").strip().lower()[:32],
            pinned=bool(pinned),
        )
        db.add(row)
        db.flush()

        # Trim older unpinned history beyond 100 items
        old_unpinned = db.scalars(
            select(ClipboardItem)
            .where(ClipboardItem.pinned.is_(False))
            .order_by(ClipboardItem.created_at.desc(), ClipboardItem.id.desc())
            .offset(100)
        ).all()
        for old in old_unpinned:
            db.delete(old)

        db.commit()
        db.refresh(row)
        item = _clipboard_dict(row)

    event_bus.publish("clipboard.updated", item)
    if (source_platform or "").strip().lower() != "android":
        notify_devices_data(
            {
                "action": "clipboard",
                "clipboard_id": str(item["id"]),
                "content": item["content"][:400],
                "kind": item["kind"],
                "source_device_name": item["source_device_name"],
            }
        )
    return {"pushed": True, "duplicate": False, "item": item}


def list_clipboard(limit: int = 25) -> List[Dict[str, Any]]:
    cap = min(max(limit, 1), 100)
    with SessionLocal() as db:
        rows = db.scalars(
            select(ClipboardItem)
            .order_by(ClipboardItem.pinned.desc(), ClipboardItem.created_at.desc(), ClipboardItem.id.desc())
            .limit(cap)
        ).all()
        return [_clipboard_dict(r) for r in rows]


def latest_clipboard() -> Optional[Dict[str, Any]]:
    with SessionLocal() as db:
        row = db.scalar(select(ClipboardItem).order_by(ClipboardItem.created_at.desc(), ClipboardItem.id.desc()).limit(1))
        return _clipboard_dict(row) if row else None


def pin_clipboard(item_id: int, pinned: bool = True) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(ClipboardItem, item_id)
        if not row:
            return {"updated": False, "error": "Clipboard item not found"}
        row.pinned = bool(pinned)
        db.commit()
        db.refresh(row)
        item = _clipboard_dict(row)
    event_bus.publish("clipboard.pinned", item)
    return {"updated": True, "item": item}


def delete_clipboard(item_id: int) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(ClipboardItem, item_id)
        if not row:
            return {"deleted": False, "error": "Clipboard item not found"}
        db.delete(row)
        db.commit()
    event_bus.publish("clipboard.deleted", {"id": item_id})
    return {"deleted": True, "id": item_id}


def create_handoff(
    *,
    title: str = "",
    url: str = "",
    text: str = "",
    kind: str = "",
    source_device_id: str = "",
    source_device_name: str = "",
    target_device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Send a URL, note, or snippet to continue on another device."""
    clean_url = (url or "").strip()[:2000]
    clean_text = (text or "").strip()[:10000]
    clean_title = (title or "").strip()[:240]
    if not clean_url and not clean_text and not clean_title:
        raise ValueError("Provide at least a url, title, or text for handoff")
    if not clean_url and clean_text and _URL_RE.match(clean_text):
        clean_url = clean_text
    resolved_kind = (kind or "").strip().lower()[:32] or ("link" if clean_url else "snippet")
    if not clean_title:
        clean_title = (clean_url or clean_text.splitlines()[0])[:120]

    target = (target_device_id or "").strip()[:120] or None
    with SessionLocal() as db:
        row = HandoffItem(
            title=clean_title,
            url=clean_url,
            text=clean_text,
            kind=resolved_kind,
            source_device_id=(source_device_id or "").strip()[:120],
            source_device_name=(source_device_name or "ShikharOS").strip()[:140],
            target_device_id=target,
            status="pending",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        item = _handoff_dict(row)

    event_bus.publish("handoff.created", item)
    notify_devices_data(
        {
            "action": "handoff",
            "handoff_id": str(item["id"]),
            "title": item["title"][:160],
            "url": item["url"][:350],
            "text": item["text"][:350],
            "kind": item["kind"],
            "source_device_name": item["source_device_name"],
        },
        target_device_id=target,
    )
    return item


def list_handoffs(target_device_id: str = "", include_opened: bool = False, limit: int = 30) -> List[Dict[str, Any]]:
    cap = min(max(limit, 1), 100)
    target = (target_device_id or "").strip()
    with SessionLocal() as db:
        stmt = select(HandoffItem).order_by(HandoffItem.created_at.desc(), HandoffItem.id.desc())
        if not include_opened:
            stmt = stmt.where(HandoffItem.status == "pending")
        if target:
            stmt = stmt.where(or_(HandoffItem.target_device_id.is_(None), HandoffItem.target_device_id == "", HandoffItem.target_device_id == target))
        rows = db.scalars(stmt.limit(cap)).all()
        return [_handoff_dict(r) for r in rows]


def update_handoff_status(handoff_id: int, status: str = "opened") -> Dict[str, Any]:
    clean = (status or "").strip().lower()
    if clean not in ("pending", "opened", "dismissed"):
        return {"updated": False, "error": "status must be pending, opened, or dismissed"}
    with SessionLocal() as db:
        row = db.get(HandoffItem, handoff_id)
        if not row:
            return {"updated": False, "error": "Handoff item not found"}
        row.status = clean
        row.opened_at = datetime.now(timezone.utc) if clean == "opened" else row.opened_at
        db.commit()
        db.refresh(row)
        item = _handoff_dict(row)
    event_bus.publish("handoff.updated", item)
    return {"updated": True, "handoff": item}


MAX_DROP_BYTES = 5 * 1024 * 1024


def _drop_dict(d: DropFile) -> Dict[str, Any]:
    return {
        "id": d.id,
        "filename": d.filename,
        "mime_type": d.mime_type,
        "size_bytes": d.size_bytes,
        "sha256": d.sha256,
        "source_device_id": d.source_device_id,
        "source_device_name": d.source_device_name,
        "target_device_id": d.target_device_id,
        "created_at": _iso_utc(d.created_at),
    }


def create_drop(
    *,
    filename: str,
    mime_type: str,
    raw_bytes: bytes,
    source_device_id: str = "",
    source_device_name: str = "",
    target_device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Store an AirDrop-style quick file/photo drop (<= 5 MB) and broadcast to devices."""
    if not raw_bytes:
        raise ValueError("File cannot be empty")
    if len(raw_bytes) > MAX_DROP_BYTES:
        raise ValueError("Drop exceeds 5 MB limit")
    clean_name = re.sub(r"[^\w.\- ()]+", "_", (filename or "drop.bin").strip())[:240] or "drop.bin"
    digest = hashlib.sha256(raw_bytes).hexdigest()
    target = (target_device_id or "").strip()[:120] or None

    with SessionLocal() as db:
        row = DropFile(
            filename=clean_name,
            mime_type=(mime_type or "application/octet-stream").strip()[:120],
            size_bytes=len(raw_bytes),
            sha256=digest,
            content=raw_bytes,
            source_device_id=(source_device_id or "").strip()[:120],
            source_device_name=(source_device_name or "Device").strip()[:140],
            target_device_id=target,
        )
        db.add(row)
        db.flush()

        # Keep at most 20 latest drops and 7 days retention
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        for old in db.scalars(select(DropFile).where(DropFile.created_at < cutoff)).all():
            db.delete(old)
        for extra in db.scalars(select(DropFile).order_by(DropFile.created_at.desc(), DropFile.id.desc()).offset(20)).all():
            db.delete(extra)

        db.commit()
        db.refresh(row)
        meta = _drop_dict(row)

    event_bus.publish("drop.created", meta)
    notify_devices_data(
        {
            "action": "drop",
            "drop_id": str(meta["id"]),
            "filename": meta["filename"][:140],
            "mime_type": meta["mime_type"][:80],
            "size_bytes": str(meta["size_bytes"]),
            "source_device_name": meta["source_device_name"],
        },
        target_device_id=target,
    )
    return meta


def list_drops(target_device_id: str = "", limit: int = 20) -> List[Dict[str, Any]]:
    cap = min(max(limit, 1), 50)
    target = (target_device_id or "").strip()
    with SessionLocal() as db:
        stmt = select(DropFile).order_by(DropFile.created_at.desc(), DropFile.id.desc())
        if target:
            stmt = stmt.where(or_(DropFile.target_device_id.is_(None), DropFile.target_device_id == "", DropFile.target_device_id == target))
        return [_drop_dict(r) for r in db.scalars(stmt.limit(cap)).all()]


def get_drop(drop_id: int) -> Optional[tuple]:
    with SessionLocal() as db:
        row = db.get(DropFile, drop_id)
        if not row:
            return None
        return _drop_dict(row), bytes(row.content)


def delete_drop(drop_id: int) -> Dict[str, Any]:
    with SessionLocal() as db:
        row = db.get(DropFile, drop_id)
        if not row:
            return {"deleted": False, "error": "Drop not found"}
        db.delete(row)
        db.commit()
    event_bus.publish("drop.deleted", {"id": drop_id})
    return {"deleted": True, "id": drop_id}


def _notif_dict(n: MirroredNotification) -> Dict[str, Any]:
    return {
        "id": n.id,
        "event_id": n.event_id,
        "package_name": n.package_name,
        "app_label": n.app_label,
        "title": n.title,
        "body": n.body,
        "source_device_id": n.source_device_id,
        "source_device_name": n.source_device_name,
        "dismissed": n.dismissed,
        "received_at": _iso_utc(n.received_at),
    }


def mirror_notification(
    *,
    event_id: str = "",
    package_name: str = "",
    app_label: str = "Phone",
    title: str = "",
    body: str = "",
    source_device_id: str = "",
    source_device_name: str = "Android",
    posted_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Mirror an Android notification to Mac & Web in real time, filtering sensitive OTPs."""
    clean_title = (title or "").strip()[:240]
    clean_body = (body or "").strip()[:1500]
    if (not clean_title and not clean_body) or _WA_OTP.search(f"{clean_title} {clean_body}"):
        return {"mirrored": False, "reason": "empty_or_sensitive"}

    when = posted_at or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    eid = (event_id or "").strip()[:240]
    if not eid:
        eid = "mir:" + hashlib.sha256(f"{package_name}|{clean_title}|{clean_body}|{when.isoformat()}".encode("utf-8")).hexdigest()[:32]

    with SessionLocal() as db:
        existing = db.scalar(select(MirroredNotification).where(MirroredNotification.event_id == eid))
        if existing:
            return {"mirrored": False, "duplicate": True, "notification": _notif_dict(existing)}

        row = MirroredNotification(
            event_id=eid,
            package_name=(package_name or "").strip()[:120],
            app_label=(app_label or "Phone").strip()[:80],
            title=clean_title,
            body="[redacted]" if settings.redact_raw_notifications else clean_body,
            source_device_id=(source_device_id or "").strip()[:120],
            source_device_name=(source_device_name or "Android").strip()[:140],
            received_at=when,
        )
        db.add(row)
        db.flush()

        for old in db.scalars(
            select(MirroredNotification).order_by(MirroredNotification.received_at.desc(), MirroredNotification.id.desc()).offset(60)
        ).all():
            db.delete(old)

        db.commit()
        db.refresh(row)
        out = _notif_dict(row)

    event_bus.publish("notification.mirrored", out)
    return {"mirrored": True, "notification": out}


def list_mirrored_notifications(limit: int = 25, include_dismissed: bool = False) -> List[Dict[str, Any]]:
    cap = min(max(limit, 1), 60)
    with SessionLocal() as db:
        stmt = select(MirroredNotification).order_by(MirroredNotification.received_at.desc(), MirroredNotification.id.desc())
        if not include_dismissed:
            stmt = stmt.where(MirroredNotification.dismissed.is_(False))
        return [_notif_dict(r) for r in db.scalars(stmt.limit(cap)).all()]


def dismiss_mirrored_notification(notif_id: int = 0) -> Dict[str, Any]:
    with SessionLocal() as db:
        count = 0
        if notif_id > 0:
            row = db.get(MirroredNotification, notif_id)
            if not row:
                return {"updated": False, "error": "Notification not found"}
            if not row.dismissed:
                row.dismissed = True
                count = 1
        else:
            for r in db.scalars(select(MirroredNotification).where(MirroredNotification.dismissed.is_(False))).all():
                r.dismissed = True
                count += 1
        db.commit()
    event_bus.publish("notification.dismissed", {"notif_id": notif_id, "count": count})
    return {"updated": True, "dismissed": count}


def continuity_state(device_id: str = "", clipboard_limit: int = 20, handoff_limit: int = 20) -> Dict[str, Any]:
    """Snapshot of all Continuity state: devices, clipboard, handoffs, drops, mirrored notifications, and counts."""
    clips = list_clipboard(limit=clipboard_limit)
    with SessionLocal() as db:
        open_tasks = db.scalar(select(func.count(Task.id)).where(Task.status != "done")) or 0
        active_rems = db.scalar(select(func.count(Reminder.id)).where(Reminder.completed.is_(False))) or 0
        unread_wa = db.scalar(select(func.count(WhatsAppMessage.id)).where(WhatsAppMessage.read.is_(False))) or 0
    return {
        "seq": event_bus.latest_seq(),
        "devices": list_devices(),
        "latest_clipboard": clips[0] if clips else None,
        "clipboard_history": clips,
        "handoffs": list_handoffs(target_device_id=device_id, include_opened=False, limit=handoff_limit),
        "drops": list_drops(target_device_id=device_id, limit=15),
        "mirrored_notifications": list_mirrored_notifications(limit=20, include_dismissed=False),
        "counts": {"open_tasks": open_tasks, "active_reminders": active_rems, "unread_whatsapp": unread_wa},
    }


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
        wa_msgs = db.scalars(
            select(WhatsAppMessage).where(
                or_(WhatsAppMessage.chat_name.ilike(like), WhatsAppMessage.sender.ilike(like), WhatsAppMessage.body.ilike(like))
            ).order_by(WhatsAppMessage.received_at.desc()).limit(cap)
        ).all()
        clips = db.scalars(
            select(ClipboardItem).where(
                or_(ClipboardItem.content.ilike(like), ClipboardItem.source_device_name.ilike(like))
            ).order_by(ClipboardItem.created_at.desc()).limit(cap)
        ).all()
        handoffs = db.scalars(
            select(HandoffItem).where(
                or_(HandoffItem.title.ilike(like), HandoffItem.url.ilike(like), HandoffItem.text.ilike(like))
            ).order_by(HandoffItem.created_at.desc()).limit(cap)
        ).all()
        drops = db.scalars(
            select(DropFile).where(
                or_(DropFile.filename.ilike(like), DropFile.source_device_name.ilike(like))
            ).order_by(DropFile.created_at.desc()).limit(cap)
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
        "whatsapp": [_wa_dict(r) for r in wa_msgs],
        "clipboard": [_clipboard_dict(r) for r in clips],
        "handoffs": [_handoff_dict(r) for r in handoffs],
        "drops": [_drop_dict(r) for r in drops],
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

    devices = list_devices()
    return {
        "generated_at": now.isoformat(),
        "month_to_date_spending": str(month_spend or 0),
        "currency": settings.default_currency,
        "upcoming_reminders": list_reminders(limit=10),
        "open_tasks": list_tasks(status="open")[:10],
        "upcoming_subscriptions": list_subscriptions(within_days=7),
        "split_summary": split_balances(),
        "unread_bookmarks": list_bookmarks(unread_only=True)[:8],
        "unread_whatsapp": list_whatsapp_messages(limit=10, unread_only=True),
        "whatsapp_inbox": whatsapp_inbox()[:8],
        "whatsapp_action_items": whatsapp_action_items(days=2)[:8],
        "pinned_notes": [{"id": n.id, "title": n.title} for n in pinned],
        "habits": compute_habit_streaks(),
        "devices_online": [d for d in devices if d["status"] == "online"],
        "latest_clipboard": latest_clipboard(),
        "pending_handoffs": list_handoffs(limit=5),
    }
