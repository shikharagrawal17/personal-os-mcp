from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .models import DevicePushToken, Transaction
from .parser import parse_notification
from .push import notify_devices_sync_reminders
from .security import require_api, require_device
from . import services

router = APIRouter()
API = [Depends(require_api)]
DEVICE = [Depends(require_device)]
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


@router.post("/v1/ingest/notification", dependencies=DEVICE)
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


@router.get("/v1/transactions", dependencies=API)
def get_transactions(limit: int = 100):
    return services.list_transactions(limit=limit)


@router.post("/v1/transactions", dependencies=API)
@router.post("/v1/device/transactions", dependencies=DEVICE)
def add_transaction(p: TransactionIn):
    try:
        return services.add_transaction(**p.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/v1/summary/monthly", dependencies=API)
def summary(month: str):
    try:
        return services.monthly_summary(month)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM")


@router.get("/v1/budgets", dependencies=API)
def list_budgets():
    return services.list_budgets()


@router.get("/v1/budgets/status", dependencies=API)
def budget_status_api(month: str = ""):
    try:
        return services.budget_status(month)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM")


@router.post("/v1/budgets", dependencies=API)
@router.post("/v1/device/budgets", dependencies=DEVICE)
def upsert_budget(p: BudgetIn):
    return services.upsert_budget(p.category, p.monthly_limit)


@router.get("/v1/reminders", dependencies=API)
def reminders(include_completed: bool = False):
    return services.list_reminders(include_completed=include_completed)


@router.post("/v1/reminders", dependencies=API)
@router.post("/v1/device/reminders", dependencies=DEVICE)
def create_reminder(p: ReminderIn):
    return services.create_reminder(**p.model_dump())


@router.patch("/v1/reminders/{reminder_id}/complete", dependencies=API)
@router.patch("/v1/device/reminders/{reminder_id}/complete", dependencies=DEVICE)
def complete_reminder(reminder_id: int):
    res = services.complete_reminder(reminder_id)
    if not res:
        raise HTTPException(404, "Reminder not found")
    return res


@router.get("/v1/notes", dependencies=API)
def list_notes(q: str = ""):
    return services.list_notes(q)


@router.post("/v1/notes", dependencies=API)
@router.post("/v1/device/notes", dependencies=DEVICE)
def create_note(p: NoteIn):
    return services.save_note(**p.model_dump())


@router.get("/v1/habits", dependencies=API)
def list_habits():
    return services.compute_habit_streaks()


@router.post("/v1/habits/log", dependencies=API)
@router.post("/v1/device/habits/log", dependencies=DEVICE)
def log_habit_api(p: HabitLogIn):
    return services.log_habit(**p.model_dump())


@router.get("/v1/tasks", dependencies=API)
def get_tasks_api(status: str = "open", project: str = "", priority: str = ""):
    return services.list_tasks(status=status, project=project, priority=priority)


@router.post("/v1/tasks", dependencies=API)
@router.post("/v1/device/tasks", dependencies=DEVICE)
def create_task_api(p: TaskIn):
    return services.create_task(**p.model_dump())


@router.patch("/v1/tasks/{task_id}/status", dependencies=API)
@router.patch("/v1/device/tasks/{task_id}/status", dependencies=DEVICE)
def update_task_api(task_id: int, p: TaskStatusIn):
    res = services.update_task_status(task_id, p.status)
    if not res.get("updated"):
        raise HTTPException(400 if "must be" in res.get("error", "") else 404, res.get("error"))
    return res


@router.get("/v1/subscriptions", dependencies=API)
def get_subscriptions_api(within_days: Optional[int] = None):
    return services.list_subscriptions(within_days=within_days)


@router.post("/v1/subscriptions", dependencies=API)
@router.post("/v1/device/subscriptions", dependencies=DEVICE)
def upsert_subscription_api(p: SubscriptionIn):
    return services.upsert_subscription(**p.model_dump())


@router.post("/v1/subscriptions/{sub_id}/cycle", dependencies=API)
def cycle_subscription_api(sub_id: int, record_expense: bool = True):
    res = services.advance_subscription_cycle(sub_id, record_expense=record_expense)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/splits", dependencies=API)
def get_splits_api(include_settled: bool = False):
    return {"summary": services.split_balances(), "entries": services.list_splits(include_settled=include_settled)}


@router.post("/v1/splits", dependencies=API)
@router.post("/v1/device/splits", dependencies=DEVICE)
def add_split_api(p: SplitIn):
    return services.add_split(**p.model_dump())


@router.post("/v1/splits/settle", dependencies=API)
@router.post("/v1/device/splits/settle", dependencies=DEVICE)
def settle_split_api(p: SplitSettleIn):
    return services.settle_split(split_id=p.split_id, person=p.person)


@router.get("/v1/bookmarks", dependencies=API)
def get_bookmarks_api(unread_only: bool = False, q: str = ""):
    return services.list_bookmarks(unread_only=unread_only, q=q)


@router.post("/v1/bookmarks", dependencies=API)
@router.post("/v1/device/bookmarks", dependencies=DEVICE)
def save_bookmark_api(p: BookmarkIn):
    return services.save_bookmark(**p.model_dump())


@router.patch("/v1/bookmarks/{bookmark_id}/read", dependencies=API)
@router.patch("/v1/device/bookmarks/{bookmark_id}/read", dependencies=DEVICE)
def read_bookmark_api(bookmark_id: int):
    res = services.mark_bookmark_read(bookmark_id)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/health/logs", dependencies=API)
def get_health_api(days: int = 14):
    return services.health_summary(days=days)


@router.post("/v1/health/logs", dependencies=API)
@router.post("/v1/device/health/logs", dependencies=DEVICE)
def log_health_api(p: HealthLogIn):
    return services.log_health(**p.model_dump())


@router.get("/v1/jobs", dependencies=API)
def get_jobs_api(status: str = "all"):
    return services.list_job_applications(status=status)


@router.post("/v1/jobs", dependencies=API)
@router.post("/v1/device/jobs", dependencies=DEVICE)
def add_job_api(p: JobIn):
    return services.log_job_application(**p.model_dump())


@router.patch("/v1/jobs/{job_id}/status", dependencies=API)
@router.patch("/v1/device/jobs/{job_id}/status", dependencies=DEVICE)
def update_job_api(job_id: int, p: JobStatusIn):
    res = services.update_job_status(job_id, p.status, p.notes)
    if not res.get("updated"):
        raise HTTPException(404 if "not found" in res.get("error", "").lower() else 400, res.get("error"))
    return res


@router.get("/v1/docs-vault", dependencies=API)
def get_docs_api(within_days: Optional[int] = None):
    return services.list_doc_expiries(within_days=within_days)


@router.post("/v1/docs-vault", dependencies=API)
@router.post("/v1/device/docs-vault", dependencies=DEVICE)
def add_doc_api(p: DocVaultIn):
    return services.add_doc_expiry(**p.model_dump())


@router.get("/v1/contacts", dependencies=API)
def get_contacts_api(only_overdue: bool = False):
    return services.list_contacts(only_overdue=only_overdue)


@router.post("/v1/contacts", dependencies=API)
@router.post("/v1/device/contacts", dependencies=DEVICE)
def upsert_contact_api(p: ContactIn):
    return services.upsert_contact(**p.model_dump())


@router.get("/v1/whatsapp", dependencies=API)
@router.get("/v1/device/whatsapp", dependencies=DEVICE)
def get_whatsapp_api(limit: int = 30, chat: str = "", unread_only: bool = False, q: str = ""):
    if q.strip():
        return services.search_whatsapp_messages(q, limit=limit)
    return services.list_whatsapp_messages(limit=limit, chat=chat, unread_only=unread_only)


@router.patch("/v1/whatsapp/read", dependencies=API)
@router.patch("/v1/device/whatsapp/read", dependencies=DEVICE)
def mark_whatsapp_read_api(p: WhatsAppReadIn):
    return services.mark_whatsapp_read(message_id=p.message_id, chat=p.chat)


@router.post("/v1/whatsapp/import", dependencies=API)
def import_whatsapp_api(p: WhatsAppImportIn):
    return services.import_whatsapp_export(chat_name=p.chat_name, export_text=p.export_text)


@router.post("/v1/whatsapp/dedup", dependencies=API)
@router.post("/v1/device/whatsapp/dedup", dependencies=DEVICE)
def dedup_whatsapp_api():
    return services.deduplicate_whatsapp_messages()


@router.get("/v1/search", dependencies=API)
@router.get("/v1/device/search", dependencies=DEVICE)
def search_api(q: str = "", limit: int = 25):
    return services.search_everything(q, limit=limit)


@router.get("/v1/briefing", dependencies=API)
def briefing_api():
    return services.unified_briefing()


# ---------------- Device-only Companion Routes ----------------

@router.post("/v1/device/push-token", dependencies=DEVICE)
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


@router.get("/v1/device/reminders", dependencies=DEVICE)
def device_reminders():
    return [
        {**r, "notes": r["notes"] or "", "recurrence": r["recurrence"] or ""}
        for r in services.list_reminders(limit=100)
    ]


@router.post("/v1/device/reminders/test-push", dependencies=DEVICE)
def test_push():
    return notify_devices_sync_reminders(reminder_id=0, title="PersonalOS Push Test", due_at=datetime.now(timezone.utc).isoformat())


@router.get("/v1/device/dashboard", dependencies=DEVICE)
def device_dashboard(limit: int = 25):
    health = services.health_summary(days=14)
    return {
        "transactions": services.list_transactions(limit=limit),
        "budget_status": services.budget_status(),
        "reminders": services.list_reminders(),
        "notes": services.list_notes(),
        "habits": services.compute_habit_streaks(),
        "tasks": services.list_tasks(status="open"),
        "subscriptions": services.list_subscriptions(),
        "split_summary": services.split_balances(),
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
