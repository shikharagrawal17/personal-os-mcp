from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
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

router = APIRouter()
ALLOWED_PACKAGES = {
    "com.google.android.apps.messaging",
    "com.samsung.android.messaging",
    "com.google.android.apps.nbu.paisa.user",
    "com.phonepe.app",
    "net.one97.paytm",
}


class NotificationIn(BaseModel):
    package_name: str
    title: str = ""
    text: str = ""
    posted_at: datetime
    event_id: str


class TransactionIn(BaseModel):
    amount: Decimal = Field(gt=0)
    merchant: str = "Unknown"
    category: str = ""
    direction: str = "debit"
    occurred_at: datetime | None = None


class BudgetIn(BaseModel):
    category: str
    monthly_limit: Decimal = Field(gt=0)


class ReminderIn(BaseModel):
    title: str
    due_at: datetime
    notes: str | None = None
    recurrence: str | None = None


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
    notes: str | None = None


class PushTokenIn(BaseModel):
    device_id: str
    fcm_token: str
    platform: str = "android"


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/v1/ingest/notification", dependencies=[Depends(require_device)])
def ingest(payload: NotificationIn):
    if payload.package_name not in ALLOWED_PACKAGES:
        raise HTTPException(403, "Package not allowed; explicitly allowlist it on the server")
    parsed = parse_notification(payload.title, payload.text)
    if not parsed:
        return {"accepted": False, "reason": "not_recognised_or_sensitive"}
    with SessionLocal() as db:
        if parsed["reference"] and db.scalar(select(Transaction).where(Transaction.reference == parsed["reference"])):
            return {"accepted": False, "reason": "duplicate"}
        raw_text = None if settings.redact_raw_notifications else (payload.title + " " + payload.text)[:1500]
        row = Transaction(**parsed, occurred_at=payload.posted_at, raw_notification=raw_text)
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


def _mark_reminder_complete(reminder_id: int) -> dict | None:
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
    today = date.today()
    with SessionLocal() as db:
        habits = db.scalars(select(Habit).order_by(Habit.name.asc())).all()
        out = []
        for h in habits:
            today_log = db.scalar(select(HabitLog).where(HabitLog.habit_id == h.id, HabitLog.log_date == today))
            out.append(
                {
                    "id": h.id,
                    "name": h.name,
                    "target_per_day": h.target_per_day,
                    "unit": h.unit,
                    "today_count": today_log.count if today_log else 0,
                }
            )
        return out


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


app = FastAPI(title="PersonalOS API", version="0.2.0")
app.include_router(router)


@app.on_event("startup")
def startup():
    init_db()
