from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from .categorizer import infer_category
from .config import settings
from .db import SessionLocal, init_db
from .models import Budget, DevicePushToken, Habit, HabitLog, Note, Reminder, Transaction
from .parser import parse_notification
from .push import notify_devices_sync_reminders
from .security import require_api, require_device
from . import services

router = APIRouter()
ALLOWED_PACKAGES = {
    "com.google.android.apps.messaging",
    "com.samsung.android.messaging",
    "com.google.android.apps.nbu.paisa.user",
    "com.phonepe.app",
    "net.one97.paytm",
    "com.whatsapp",
    "com.whatsapp.w4b",
}
WHATSAPP_PACKAGES = {"com.whatsapp", "com.whatsapp.w4b"}


class NotificationIn(BaseModel):
    package_name: str
    title: str = ""
    text: str = ""
    posted_at: datetime
    event_id: str
    conversation_title: str = ""


class TransactionIn(BaseModel):
    amount: Decimal = Field(gt=0)
    merchant: str = "Unknown"
    category: str = ""
    direction: str = "debit"
    occurred_at: Optional[datetime] = None


class BudgetIn(BaseModel):
    category: str
    monthly_limit: Decimal = Field(gt=0)


class ReminderIn(BaseModel):
    title: str
    due_at: datetime
    notes: Optional[str] = None
    recurrence: Optional[str] = None


class NoteIn(BaseModel):
    title: str
    content: str
    tags: str = ""
    pinned: bool = False


class HabitLogIn(BaseModel):
    name: str
    count: int = 1
    target_per_day: int = 1
    unit: str = "times"
    notes: Optional[str] = None


class PushTokenIn(BaseModel):
    device_id: str
    fcm_token: str
    platform: str = "android"


class TaskIn(BaseModel):
    title: str
    project: str = "Inbox"
    priority: str = "P2"
    due_at: Optional[str] = None
    notes: str = ""


class TaskStatusIn(BaseModel):
    status: str


class SubscriptionIn(BaseModel):
    name: str
    amount: float = Field(gt=0)
    cadence: str = "monthly"
    next_due_date: Optional[str] = None
    category: str = ""
    auto_pay: bool = True
    notes: str = ""


class SplitIn(BaseModel):
    person: str
    amount: float = Field(gt=0)
    direction: str = "owed_to_me"
    description: str = ""


class SplitSettleIn(BaseModel):
    split_id: Optional[int] = None
    person: Optional[str] = None


class BookmarkIn(BaseModel):
    title: str = ""
    url: str
    tags: str = ""
    summary: str = ""


class HealthLogIn(BaseModel):
    metric: str
    value: float
    unit: str = ""
    notes: str = ""
    log_date: Optional[str] = None


class JobIn(BaseModel):
    company: str
    role: str
    location: str = ""
    status: str = "applied"
    url: str = ""
    fit_score: int = 0
    follow_up_date: Optional[str] = None
    notes: str = ""


class JobStatusIn(BaseModel):
    status: str
    notes: str = ""


class DocVaultIn(BaseModel):
    title: str
    doc_type: str = "other"
    expiry_date: Optional[str] = None
    reminder_days_before: int = 30
    notes: str = ""


class ContactIn(BaseModel):
    name: str
    relationship: str = "peer"
    company: str = ""
    contact_info: str = ""
    last_contacted: Optional[str] = None
    cadence_days: int = 45
    notes: str = ""


class WhatsAppReadIn(BaseModel):
    message_id: Optional[int] = None
    chat: Optional[str] = None


class WhatsAppImportIn(BaseModel):
    chat_name: str = "WhatsApp Export"
    export_text: str


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/v1/ingest/notification", dependencies=[Depends(require_device)])
def ingest(payload: NotificationIn):
    if payload.package_name not in ALLOWED_PACKAGES:
        raise HTTPException(403, "Package not allowed; explicitly allowlist it on the server")
    if payload.package_name in WHATSAPP_PACKAGES:
        return services.ingest_whatsapp_message(
            package_name=payload.package_name,
            title=payload.title,
            text=payload.text,
            posted_at=payload.posted_at,
            event_id=payload.event_id,
            conversation_title=payload.conversation_title,
        )
    parsed = parse_notification(payload.title, payload.text)
    if not parsed:
        return {"accepted": False, "reason": "not_recognised_or_sensitive"}
    with SessionLocal() as db:
        if parsed["reference"] and db.scalar(select(Transaction).where(Transaction.reference == parsed["reference"])):
            return {"accepted": False, "reason": "duplicate"}
        when = payload.posted_at if payload.posted_at.tzinfo else payload.posted_at.replace(tzinfo=timezone.utc)
        raw_text = None if settings.redact_raw_notifications else (payload.title + " " + payload.text)[:1500]
        dup_tx = db.scalar(
            select(Transaction).where(
                Transaction.amount == parsed["amount"],
                Transaction.direction == parsed["direction"],
                Transaction.merchant == parsed["merchant"],
                Transaction.occurred_at >= when - timedelta(minutes=10),
                Transaction.occurred_at <= when + timedelta(minutes=10),
            )
        )
        if dup_tx:
            return {"accepted": False, "reason": "duplicate"}
        row = Transaction(**parsed, occurred_at=when, raw_notification=raw_text)
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"accepted": True, "transaction_id": row.id, "category": row.category}


@router.get("/v1/transactions", dependencies=[Depends(require_api)])
def get_transactions(limit: int = 100):
    with SessionLocal() as db:
        rows = db.scalars(
            select(Transaction).order_by(Transaction.occurred_at.desc()).limit(min(max(limit, 1), 500))
        ).all()
        return [
            {
                "id": r.id,
                "amount": str(r.amount),
                "currency": r.currency,
                "direction": r.direction,
                "merchant": r.merchant,
                "category": r.category,
                "source": r.source,
                "is_recurring": r.is_recurring,
                "occurred_at": r.occurred_at,
            }
            for r in rows
        ]


@router.post("/v1/transactions", dependencies=[Depends(require_api)])
def add_transaction(p: TransactionIn):
    if p.direction not in ("debit", "credit"):
        raise HTTPException(400, "direction must be debit or credit")
    cat = p.category.strip() or infer_category(p.merchant)
    with SessionLocal() as db:
        row = Transaction(
            amount=p.amount,
            currency=settings.default_currency,
            merchant=p.merchant,
            category=cat,
            direction=p.direction,
            source="manual",
            occurred_at=p.occurred_at or datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"id": row.id, "amount": str(row.amount), "merchant": row.merchant, "category": row.category}


@router.get("/v1/summary/monthly", dependencies=[Depends(require_api)])
def summary(month: str):
    try:
        start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM")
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


@router.get("/v1/budgets", dependencies=[Depends(require_api)])
def list_budgets():
    with SessionLocal() as db:
        return [
            {"id": b.id, "category": b.category, "monthly_limit": str(b.monthly_limit), "currency": b.currency}
            for b in db.scalars(select(Budget).order_by(Budget.category.asc())).all()
        ]


@router.get("/v1/budgets/status", dependencies=[Depends(require_api)])
def budget_status_api(month: str = ""):
    target_month = month.strip() or datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        start = datetime.strptime(target_month, "%Y-%m").replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM")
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
                    "currency": b.currency,
                    "limit": str(b.monthly_limit),
                    "spent": str(spent),
                    "remaining": str(b.monthly_limit - spent),
                    "percent_used": round(pct, 1),
                    "over_budget": spent > b.monthly_limit,
                }
            )
        return {"month": target_month, "budgets": items}


@router.post("/v1/budgets", dependencies=[Depends(require_api)])
def upsert_budget(p: BudgetIn):
    cat = p.category.strip()[:80]
    with SessionLocal() as db:
        row = db.scalar(select(Budget).where(func.lower(Budget.category) == cat.lower()))
        if row:
            row.monthly_limit = p.monthly_limit
        else:
            row = Budget(category=cat, monthly_limit=p.monthly_limit, currency=settings.default_currency)
            db.add(row)
        db.commit()
        db.refresh(row)
        return {"id": row.id, "category": row.category, "monthly_limit": str(row.monthly_limit)}


@router.get("/v1/reminders", dependencies=[Depends(require_api)])
def reminders(include_completed: bool = False):
    with SessionLocal() as db:
        q = select(Reminder).order_by(Reminder.due_at.asc())
        if not include_completed:
            q = q.where(Reminder.completed.is_(False))
        return [
            {
                "id": r.id,
                "title": r.title,
                "due_at": r.due_at,
                "notes": r.notes,
                "recurrence": r.recurrence,
                "completed": r.completed,
            }
            for r in db.scalars(q).all()
        ]


@router.post("/v1/reminders", dependencies=[Depends(require_api)])
def create_reminder(p: ReminderIn):
    rec = p.recurrence.strip().lower() if p.recurrence and p.recurrence.strip().lower() in ("daily", "weekly", "monthly") else None
    with SessionLocal() as db:
        row = Reminder(title=p.title, due_at=p.due_at, notes=p.notes, recurrence=rec)
        db.add(row)
        db.commit()
        db.refresh(row)
        push_res = notify_devices_sync_reminders(
            reminder_id=row.id,
            title=row.title,
            due_at=row.due_at.isoformat(),
            notes=row.notes or "",
        )
        return {"id": row.id, "title": row.title, "due_at": row.due_at, "recurrence": row.recurrence, "push": push_res}


def _mark_reminder_complete(reminder_id: int) -> Optional[Dict[str, Any]]:
    with SessionLocal() as db:
        row = db.get(Reminder, reminder_id)
        if not row:
            return None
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
    return {"id": reminder_id, "completed": True, "next_reminder_id": next_id}


@router.patch("/v1/reminders/{reminder_id}/complete", dependencies=[Depends(require_api)])
def complete_reminder(reminder_id: int):
    res = _mark_reminder_complete(reminder_id)
    if not res:
        raise HTTPException(404, "Reminder not found")
    return res


@router.get("/v1/notes", dependencies=[Depends(require_api)])
def list_notes(q: str = ""):
    with SessionLocal() as db:
        stmt = select(Note).order_by(Note.pinned.desc(), Note.updated_at.desc()).limit(100)
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Note.title.ilike(like), Note.content.ilike(like), Note.tags.ilike(like)))
        return [
            {"id": n.id, "title": n.title, "content": n.content, "tags": n.tags, "pinned": n.pinned}
            for n in db.scalars(stmt).all()
        ]


@router.post("/v1/notes", dependencies=[Depends(require_api)])
def create_note(p: NoteIn):
    with SessionLocal() as db:
        row = Note(**p.model_dump())
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"id": row.id, "title": row.title, "tags": row.tags, "pinned": row.pinned}


@router.get("/v1/habits", dependencies=[Depends(require_api)])
def list_habits():
    return services.compute_habit_streaks()


@router.post("/v1/habits/log", dependencies=[Depends(require_api)])
def log_habit_api(p: HabitLogIn):
    today = date.today()
    with SessionLocal() as db:
        habit = db.scalar(select(Habit).where(func.lower(Habit.name) == p.name.strip().lower()))
        if not habit:
            habit = Habit(name=p.name.strip()[:120], target_per_day=max(p.target_per_day, 1), unit=p.unit[:40])
            db.add(habit)
            db.flush()
        log = db.scalar(select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.log_date == today))
        if log:
            log.count += p.count
        else:
            log = HabitLog(habit_id=habit.id, log_date=today, count=p.count, notes=p.notes)
            db.add(log)
        db.commit()
        return {"habit": habit.name, "date": today.isoformat(), "count": log.count, "target": habit.target_per_day}


# ---------------- Unified Life & Work OS Endpoints ----------------

@router.get("/v1/tasks", dependencies=[Depends(require_api)])
def get_tasks_api(status: str = "open", project: str = "", priority: str = ""):
    return services.list_tasks(status=status, project=project, priority=priority)


@router.post("/v1/tasks", dependencies=[Depends(require_api)])
def create_task_api(p: TaskIn):
    return services.create_task(**p.model_dump())


@router.patch("/v1/tasks/{task_id}/status", dependencies=[Depends(require_api)])
def update_task_api(task_id: int, p: TaskStatusIn):
    res = services.update_task_status(task_id, p.status)
    if not res.get("updated"):
        raise HTTPException(400 if "must be" in res.get("error", "") else 404, res.get("error"))
    return res


@router.get("/v1/subscriptions", dependencies=[Depends(require_api)])
def get_subscriptions_api(within_days: Optional[int] = None):
    return services.list_subscriptions(within_days=within_days)


@router.post("/v1/subscriptions", dependencies=[Depends(require_api)])
def upsert_subscription_api(p: SubscriptionIn):
    return services.upsert_subscription(**p.model_dump())


@router.post("/v1/subscriptions/{sub_id}/cycle", dependencies=[Depends(require_api)])
def cycle_subscription_api(sub_id: int, record_expense: bool = True):
    res = services.advance_subscription_cycle(sub_id, record_expense=record_expense)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/splits", dependencies=[Depends(require_api)])
def get_splits_api(include_settled: bool = False):
    return {"summary": services.split_balances(), "entries": services.list_splits(include_settled=include_settled)}


@router.post("/v1/splits", dependencies=[Depends(require_api)])
def add_split_api(p: SplitIn):
    return services.add_split(**p.model_dump())


@router.post("/v1/splits/settle", dependencies=[Depends(require_api)])
def settle_split_api(p: SplitSettleIn):
    return services.settle_split(split_id=p.split_id, person=p.person)


@router.get("/v1/bookmarks", dependencies=[Depends(require_api)])
def get_bookmarks_api(unread_only: bool = False, q: str = ""):
    return services.list_bookmarks(unread_only=unread_only, q=q)


@router.post("/v1/bookmarks", dependencies=[Depends(require_api)])
def save_bookmark_api(p: BookmarkIn):
    return services.save_bookmark(**p.model_dump())


@router.patch("/v1/bookmarks/{bookmark_id}/read", dependencies=[Depends(require_api)])
def read_bookmark_api(bookmark_id: int):
    res = services.mark_bookmark_read(bookmark_id)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/health/logs", dependencies=[Depends(require_api)])
def get_health_api(days: int = 14):
    return services.health_summary(days=days)


@router.post("/v1/health/logs", dependencies=[Depends(require_api)])
def log_health_api(p: HealthLogIn):
    return services.log_health(**p.model_dump())


@router.get("/v1/jobs", dependencies=[Depends(require_api)])
def get_jobs_api(status: str = "all"):
    return services.list_job_applications(status=status)


@router.post("/v1/jobs", dependencies=[Depends(require_api)])
def add_job_api(p: JobIn):
    return services.log_job_application(**p.model_dump())


@router.patch("/v1/jobs/{job_id}/status", dependencies=[Depends(require_api)])
def update_job_api(job_id: int, p: JobStatusIn):
    res = services.update_job_status(job_id, p.status, p.notes)
    if not res.get("updated"):
        raise HTTPException(404 if "not found" in res.get("error", "").lower() else 400, res.get("error"))
    return res


@router.get("/v1/docs-vault", dependencies=[Depends(require_api)])
def get_docs_api(within_days: Optional[int] = None):
    return services.list_doc_expiries(within_days=within_days)


@router.post("/v1/docs-vault", dependencies=[Depends(require_api)])
def add_doc_api(p: DocVaultIn):
    return services.add_doc_expiry(**p.model_dump())


@router.get("/v1/contacts", dependencies=[Depends(require_api)])
def get_contacts_api(only_overdue: bool = False):
    return services.list_contacts(only_overdue=only_overdue)


@router.post("/v1/contacts", dependencies=[Depends(require_api)])
def upsert_contact_api(p: ContactIn):
    return services.upsert_contact(**p.model_dump())


@router.get("/v1/whatsapp", dependencies=[Depends(require_api)])
def get_whatsapp_api(limit: int = 30, chat: str = "", unread_only: bool = False, q: str = ""):
    if q.strip():
        return services.search_whatsapp_messages(q, limit=limit)
    return services.list_whatsapp_messages(limit=limit, chat=chat, unread_only=unread_only)


@router.patch("/v1/whatsapp/read", dependencies=[Depends(require_api)])
def mark_whatsapp_read_api(p: WhatsAppReadIn):
    return services.mark_whatsapp_read(message_id=p.message_id, chat=p.chat)


@router.post("/v1/whatsapp/import", dependencies=[Depends(require_api)])
def import_whatsapp_api(p: WhatsAppImportIn):
    return services.import_whatsapp_export(chat_name=p.chat_name, export_text=p.export_text)


@router.post("/v1/whatsapp/dedup", dependencies=[Depends(require_api)])
def dedup_whatsapp_api():
    return services.deduplicate_whatsapp_messages()


@router.get("/v1/search", dependencies=[Depends(require_api)])
def search_api(q: str = "", limit: int = 25):
    return services.search_everything(q, limit=limit)


@router.get("/v1/briefing", dependencies=[Depends(require_api)])
def briefing_api():
    return services.unified_briefing()


# ---------------- Device Companion Routes ----------------

@router.post("/v1/device/push-token", dependencies=[Depends(require_device)])
def register_push_token(p: PushTokenIn):
    with SessionLocal() as db:
        row = db.scalar(select(DevicePushToken).where(DevicePushToken.device_id == p.device_id.strip()))
        if row:
            row.fcm_token = p.fcm_token.strip()
            row.platform = p.platform.strip()[:32]
        else:
            row = DevicePushToken(
                device_id=p.device_id.strip()[:120],
                fcm_token=p.fcm_token.strip()[:512],
                platform=p.platform.strip()[:32] or "android",
            )
            db.add(row)
        db.commit()
    return {"registered": True, "device_id": p.device_id.strip()}


@router.get("/v1/device/reminders", dependencies=[Depends(require_device)])
def device_reminders():
    with SessionLocal() as db:
        rows = db.scalars(
            select(Reminder).where(Reminder.completed.is_(False)).order_by(Reminder.due_at.asc()).limit(100)
        ).all()
        return [
            {
                "id": r.id,
                "title": r.title,
                "due_at": r.due_at.isoformat(),
                "notes": r.notes or "",
                "recurrence": r.recurrence or "",
            }
            for r in rows
        ]


@router.patch("/v1/device/reminders/{reminder_id}/complete", dependencies=[Depends(require_device)])
def device_complete_reminder(reminder_id: int):
    res = _mark_reminder_complete(reminder_id)
    if not res:
        raise HTTPException(404, "Reminder not found")
    return res


@router.post("/v1/device/reminders/test-push", dependencies=[Depends(require_device)])
def test_push():
    return notify_devices_sync_reminders(reminder_id=0, title="PersonalOS Push Test", due_at=datetime.now(timezone.utc).isoformat())


@router.get("/v1/device/dashboard", dependencies=[Depends(require_device)])
def device_dashboard(limit: int = 25):
    splits_bal = services.split_balances()
    health = services.health_summary(days=14)
    return {
        "transactions": [
            {**t, "occurred_at": t["occurred_at"].isoformat() if hasattr(t["occurred_at"], "isoformat") else t["occurred_at"]}
            for t in get_transactions(limit=limit)
        ],
        "budget_status": budget_status_api(""),
        "reminders": [
            {**r, "due_at": r["due_at"].isoformat() if hasattr(r["due_at"], "isoformat") else r["due_at"]}
            for r in reminders(include_completed=False)
        ],
        "notes": list_notes(""),
        "habits": list_habits(),
        "tasks": services.list_tasks(status="open"),
        "subscriptions": services.list_subscriptions(),
        "split_summary": splits_bal,
        "splits": services.list_splits(include_settled=False),
        "bookmarks": services.list_bookmarks(),
        "health_summary": health["averages"],
        "health_logs": health["logs"],
        "jobs": services.list_job_applications(),
        "docs": services.list_doc_expiries(),
        "contacts": services.list_contacts(),
        "whatsapp": services.list_whatsapp_messages(limit=30),
        "briefing": services.unified_briefing(),
    }


@router.post("/v1/device/transactions", dependencies=[Depends(require_device)])
def device_add_transaction(p: TransactionIn):
    return add_transaction(p)


@router.post("/v1/device/budgets", dependencies=[Depends(require_device)])
def device_upsert_budget(p: BudgetIn):
    return upsert_budget(p)


@router.post("/v1/device/reminders", dependencies=[Depends(require_device)])
def device_create_reminder(p: ReminderIn):
    return create_reminder(p)


@router.post("/v1/device/notes", dependencies=[Depends(require_device)])
def device_create_note(p: NoteIn):
    return create_note(p)


@router.post("/v1/device/habits/log", dependencies=[Depends(require_device)])
def device_log_habit(p: HabitLogIn):
    return log_habit_api(p)


@router.post("/v1/device/tasks", dependencies=[Depends(require_device)])
def device_create_task(p: TaskIn):
    return services.create_task(**p.model_dump())


@router.patch("/v1/device/tasks/{task_id}/status", dependencies=[Depends(require_device)])
def device_update_task(task_id: int, p: TaskStatusIn):
    return update_task_api(task_id, p)


@router.post("/v1/device/subscriptions", dependencies=[Depends(require_device)])
def device_upsert_sub(p: SubscriptionIn):
    return services.upsert_subscription(**p.model_dump())


@router.post("/v1/device/splits", dependencies=[Depends(require_device)])
def device_add_split(p: SplitIn):
    return services.add_split(**p.model_dump())


@router.post("/v1/device/splits/settle", dependencies=[Depends(require_device)])
def device_settle_split(p: SplitSettleIn):
    return services.settle_split(split_id=p.split_id, person=p.person)


@router.post("/v1/device/bookmarks", dependencies=[Depends(require_device)])
def device_save_bookmark(p: BookmarkIn):
    return services.save_bookmark(**p.model_dump())


@router.patch("/v1/device/bookmarks/{bookmark_id}/read", dependencies=[Depends(require_device)])
def device_read_bookmark(bookmark_id: int):
    return read_bookmark_api(bookmark_id)


@router.post("/v1/device/health/logs", dependencies=[Depends(require_device)])
def device_log_health(p: HealthLogIn):
    return services.log_health(**p.model_dump())


@router.post("/v1/device/jobs", dependencies=[Depends(require_device)])
def device_add_job(p: JobIn):
    return services.log_job_application(**p.model_dump())


@router.patch("/v1/device/jobs/{job_id}/status", dependencies=[Depends(require_device)])
def device_update_job(job_id: int, p: JobStatusIn):
    return update_job_api(job_id, p)


@router.post("/v1/device/docs-vault", dependencies=[Depends(require_device)])
def device_add_doc(p: DocVaultIn):
    return services.add_doc_expiry(**p.model_dump())


@router.post("/v1/device/contacts", dependencies=[Depends(require_device)])
def device_upsert_contact(p: ContactIn):
    return services.upsert_contact(**p.model_dump())


@router.get("/v1/device/search", dependencies=[Depends(require_device)])
def device_search(q: str = "", limit: int = 25):
    return services.search_everything(q, limit=limit)


@router.get("/v1/device/whatsapp", dependencies=[Depends(require_device)])
def device_whatsapp(limit: int = 30, chat: str = "", unread_only: bool = False):
    return services.list_whatsapp_messages(limit=limit, chat=chat, unread_only=unread_only)


@router.patch("/v1/device/whatsapp/read", dependencies=[Depends(require_device)])
def device_whatsapp_read(p: WhatsAppReadIn):
    return services.mark_whatsapp_read(message_id=p.message_id, chat=p.chat)


@router.post("/v1/device/whatsapp/dedup", dependencies=[Depends(require_device)])
def device_whatsapp_dedup():
    return services.deduplicate_whatsapp_messages()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="PersonalOS API", version="1.0.0", lifespan=_lifespan)
app.include_router(router)
