import asyncio
import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .events import event_bus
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


class WhatsAppReadIn(BaseModel):
    message_id: Optional[int] = None
    chat: Optional[str] = None


class WhatsAppMuteIn(BaseModel):
    chat: str
    muted: bool = True


class WhatsAppToTaskIn(BaseModel):
    priority: str = "P2"
    due_at: Optional[str] = None


class WhatsAppImportIn(BaseModel):
    chat_name: str = "WhatsApp Export"
    export_text: str


class DeviceHeartbeatIn(BaseModel):
    device_id: str
    name: str = ""
    platform: str = "unknown"
    battery_level: Optional[int] = None
    is_charging: Optional[bool] = None
    active_app: str = ""
    capabilities: str = ""


class DevicePingIn(BaseModel):
    target_device_id: str = ""
    message: str = "Ping from ShikharOS"
    source_device_name: str = ""


class ClipboardIn(BaseModel):
    content: str
    kind: str = ""
    source_device_id: str = ""
    source_device_name: str = ""
    source_platform: str = ""
    pinned: bool = False


class ClipboardPinIn(BaseModel):
    pinned: bool = True


class HandoffIn(BaseModel):
    title: str = ""
    url: str = ""
    text: str = ""
    kind: str = ""
    source_device_id: str = ""
    source_device_name: str = ""
    target_device_id: Optional[str] = None


class HandoffStatusIn(BaseModel):
    status: str = "opened"


class DropB64In(BaseModel):
    filename: str
    mime_type: str = "application/octet-stream"
    data_b64: str
    source_device_id: str = ""
    source_device_name: str = ""
    target_device_id: Optional[str] = None


class NotificationMirrorIn(BaseModel):
    event_id: str = ""
    package_name: str = ""
    app_label: str = "Phone"
    title: str = ""
    body: str = ""
    source_device_id: str = ""
    source_device_name: str = "Android"
    posted_at: Optional[datetime] = None


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/v1/ingest/notification", dependencies=DEVICE)
def ingest(payload: NotificationIn):
    if payload.package_name not in ALLOWED_PACKAGES:
        raise HTTPException(403, "Package not allowed; explicitly allowlist it on the server")
    if payload.package_name in WHATSAPP_PACKAGES:
        res = services.ingest_whatsapp_message(
            package_name=payload.package_name,
            title=payload.title,
            text=payload.text,
            posted_at=payload.posted_at,
            event_id=payload.event_id,
            conversation_title=payload.conversation_title,
        )
        if res.get("accepted"):
            services.mirror_notification(
                event_id=f"ingest:{payload.event_id}",
                package_name=payload.package_name,
                app_label="WhatsApp",
                title=res.get("chat_name") or payload.title,
                body=f"{res.get('sender', '')}: {payload.text}" if res.get("is_group") else payload.text,
                posted_at=payload.posted_at,
            )
        return res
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
        services.mirror_notification(
            event_id=f"ingest:{payload.event_id}",
            package_name=payload.package_name,
            app_label="Money",
            title=f"{row.merchant} ({row.currency} {row.amount})",
            body=f"{row.direction.upper()} · {row.category}",
            posted_at=when,
        )
        event_bus.publish("data.changed", {"kind": "transaction", "id": row.id})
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
    out = services.create_reminder(**p.model_dump())
    event_bus.publish("data.changed", {"kind": "reminder", "id": out.get("id")})
    return out


@router.patch("/v1/reminders/{reminder_id}/complete", dependencies=API)
@router.patch("/v1/device/reminders/{reminder_id}/complete", dependencies=DEVICE)
def complete_reminder(reminder_id: int):
    res = services.complete_reminder(reminder_id)
    if not res:
        raise HTTPException(404, "Reminder not found")
    event_bus.publish("data.changed", {"kind": "reminder", "id": reminder_id})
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
    out = services.create_task(**p.model_dump())
    event_bus.publish("data.changed", {"kind": "task", "id": out.get("id")})
    return out


@router.patch("/v1/tasks/{task_id}/status", dependencies=API)
@router.patch("/v1/device/tasks/{task_id}/status", dependencies=DEVICE)
def update_task_api(task_id: int, p: TaskStatusIn):
    res = services.update_task_status(task_id, p.status)
    if not res.get("updated"):
        raise HTTPException(400 if "must be" in res.get("error", "") else 404, res.get("error"))
    event_bus.publish("data.changed", {"kind": "task", "id": task_id})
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


@router.get("/v1/whatsapp/inbox", dependencies=API)
@router.get("/v1/device/whatsapp/inbox", dependencies=DEVICE)
def whatsapp_inbox_api():
    return {"chats": services.whatsapp_inbox(), "action_items": services.whatsapp_action_items(), "muted": services.muted_whatsapp_chats()}


@router.post("/v1/whatsapp/mute", dependencies=API)
@router.post("/v1/device/whatsapp/mute", dependencies=DEVICE)
def mute_whatsapp_api(p: WhatsAppMuteIn):
    res = services.set_whatsapp_chat_muted(p.chat, p.muted)
    if not res.get("updated"):
        raise HTTPException(400, res.get("error"))
    return res


@router.post("/v1/whatsapp/{message_id}/to-task", dependencies=API)
@router.post("/v1/device/whatsapp/{message_id}/to-task", dependencies=DEVICE)
def whatsapp_to_task_api(message_id: int, p: Optional[WhatsAppToTaskIn] = None):
    p = p or WhatsAppToTaskIn()
    res = services.whatsapp_to_task(message_id, priority=p.priority, due_at=p.due_at)
    if res.get("error"):
        raise HTTPException(404, res.get("error"))
    return res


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
        "whatsapp": services.list_whatsapp_messages(limit=30),
        "whatsapp_inbox": services.whatsapp_inbox(),
        "briefing": services.unified_briefing(),
        "continuity": services.continuity_state(),
    }


# ---------------- Ecosystem Continuity Routes (Devices, Clipboard, Handoff, SSE) ----------------

@router.get("/v1/continuity/state", dependencies=API)
@router.get("/v1/device/continuity/state", dependencies=DEVICE)
def continuity_state_api(device_id: str = ""):
    return services.continuity_state(device_id=device_id)


@router.get("/v1/continuity/devices", dependencies=API)
@router.get("/v1/device/continuity/devices", dependencies=DEVICE)
def list_devices_api():
    return services.list_devices()


@router.post("/v1/continuity/devices/heartbeat", dependencies=API)
@router.post("/v1/device/continuity/heartbeat", dependencies=DEVICE)
def device_heartbeat_api(p: DeviceHeartbeatIn):
    try:
        return services.upsert_device(**p.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/v1/continuity/devices/ping", dependencies=API)
@router.post("/v1/device/continuity/ping", dependencies=DEVICE)
def ping_device_api(p: DevicePingIn):
    return services.ping_device(**p.model_dump())


@router.get("/v1/continuity/clipboard", dependencies=API)
@router.get("/v1/device/continuity/clipboard", dependencies=DEVICE)
def list_clipboard_api(limit: int = 25):
    return services.list_clipboard(limit=limit)


@router.post("/v1/continuity/clipboard", dependencies=API)
@router.post("/v1/device/continuity/clipboard", dependencies=DEVICE)
def push_clipboard_api(p: ClipboardIn):
    try:
        return services.push_clipboard(**p.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.patch("/v1/continuity/clipboard/{item_id}/pin", dependencies=API)
@router.patch("/v1/device/continuity/clipboard/{item_id}/pin", dependencies=DEVICE)
def pin_clipboard_api(item_id: int, p: ClipboardPinIn):
    res = services.pin_clipboard(item_id, pinned=p.pinned)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


@router.delete("/v1/continuity/clipboard/{item_id}", dependencies=API)
@router.delete("/v1/device/continuity/clipboard/{item_id}", dependencies=DEVICE)
def delete_clipboard_api(item_id: int):
    res = services.delete_clipboard(item_id)
    if not res.get("deleted"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/continuity/handoffs", dependencies=API)
@router.get("/v1/device/continuity/handoffs", dependencies=DEVICE)
def list_handoffs_api(device_id: str = "", include_opened: bool = False, limit: int = 30):
    return services.list_handoffs(target_device_id=device_id, include_opened=include_opened, limit=limit)


@router.post("/v1/continuity/handoffs", dependencies=API)
@router.post("/v1/device/continuity/handoffs", dependencies=DEVICE)
def create_handoff_api(p: HandoffIn):
    try:
        return services.create_handoff(**p.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.patch("/v1/continuity/handoffs/{handoff_id}", dependencies=API)
@router.patch("/v1/device/continuity/handoffs/{handoff_id}", dependencies=DEVICE)
def update_handoff_api(handoff_id: int, p: HandoffStatusIn):
    res = services.update_handoff_status(handoff_id, status=p.status)
    if not res.get("updated"):
        raise HTTPException(400 if "must be" in res.get("error", "") else 404, res.get("error"))
    return res


@router.get("/v1/continuity/drops", dependencies=API)
@router.get("/v1/device/continuity/drops", dependencies=DEVICE)
def list_drops_api(device_id: str = "", limit: int = 20):
    return services.list_drops(target_device_id=device_id, limit=limit)


@router.post("/v1/continuity/drops", dependencies=API)
@router.post("/v1/device/continuity/drops", dependencies=DEVICE)
def create_drop_api(p: DropB64In):
    try:
        raw = base64.b64decode(p.data_b64, validate=True)
    except Exception:
        raise HTTPException(400, "Invalid base64 payload")
    try:
        return services.create_drop(
            filename=p.filename,
            mime_type=p.mime_type,
            raw_bytes=raw,
            source_device_id=p.source_device_id,
            source_device_name=p.source_device_name,
            target_device_id=p.target_device_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/v1/continuity/drops/{drop_id}/download", dependencies=API)
@router.get("/v1/device/continuity/drops/{drop_id}/download", dependencies=DEVICE)
def download_drop_api(drop_id: int):
    res = services.get_drop(drop_id)
    if not res:
        raise HTTPException(404, "Drop not found")
    meta, raw = res
    return Response(
        content=raw,
        media_type=meta["mime_type"] or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{meta["filename"]}"'},
    )


@router.delete("/v1/continuity/drops/{drop_id}", dependencies=API)
@router.delete("/v1/device/continuity/drops/{drop_id}", dependencies=DEVICE)
def delete_drop_api(drop_id: int):
    res = services.delete_drop(drop_id)
    if not res.get("deleted"):
        raise HTTPException(404, res.get("error"))
    return res


@router.get("/v1/continuity/notifications", dependencies=API)
@router.get("/v1/device/continuity/notifications", dependencies=DEVICE)
def list_mirrored_notifications_api(limit: int = 25, include_dismissed: bool = False):
    return services.list_mirrored_notifications(limit=limit, include_dismissed=include_dismissed)


@router.post("/v1/continuity/notifications", dependencies=API)
@router.post("/v1/device/continuity/notifications", dependencies=DEVICE)
def mirror_notification_api(p: NotificationMirrorIn):
    return services.mirror_notification(**p.model_dump())


@router.patch("/v1/continuity/notifications/dismiss", dependencies=API)
@router.patch("/v1/device/continuity/notifications/dismiss", dependencies=DEVICE)
def dismiss_mirrored_notification_api(notif_id: int = 0):
    res = services.dismiss_mirrored_notification(notif_id=notif_id)
    if not res.get("updated"):
        raise HTTPException(404, res.get("error"))
    return res


async def _continuity_sse(request: Request, since: int = 0, once: bool = False):
    last_id_hdr = request.headers.get("last-event-id", "")
    since_id = since or (int(last_id_hdr) if last_id_hdr.isdigit() else 0)
    queue, replay = event_bus.subscribe(since_id=since_id)

    async def gen():
        try:
            yield event_bus.format_sse({"id": event_bus.latest_seq(), "type": "connected", "payload": {"seq": event_bus.latest_seq()}, "ts": datetime.now(timezone.utc).isoformat()})
            for evt in replay:
                yield event_bus.format_sse(evt)
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield event_bus.format_sse(evt)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_bus.unsubscribe(queue)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/v1/continuity/stream", dependencies=API)
async def continuity_stream_api(request: Request, since: int = 0, once: bool = False):
    return await _continuity_sse(request, since=since, once=once)


@router.get("/v1/device/continuity/stream", dependencies=DEVICE)
async def continuity_stream_device(request: Request, since: int = 0, once: bool = False):
    return await _continuity_sse(request, since=since, once=once)
