import base64
import json
import logging
from typing import Any
import httpx
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .models import DevicePushToken

logger = logging.getLogger("personalos.push")
FCM_SCOPE = ["https://www.googleapis.com/auth/firebase.messaging"]


def _load_service_account_info() -> dict[str, Any] | None:
    raw = settings.firebase_service_account_json.strip()
    if not raw:
        return None
    try:
        if raw.startswith("{"):
            return json.loads(raw)
        decoded = base64.b64decode(raw).decode("utf-8")
        return json.loads(decoded)
    except Exception as exc:
        logger.warning("Invalid FIREBASE_SERVICE_ACCOUNT_JSON: %s", exc)
        return None


def notify_devices_sync_reminders(
    reminder_id: int | None = None,
    title: str = "",
    due_at: str = "",
    notes: str = "",
) -> dict[str, Any]:
    info = _load_service_account_info()
    if not info:
        return {"sent": 0, "reason": "fcm_not_configured"}

    project_id = info.get("project_id")
    if not project_id:
        return {"sent": 0, "reason": "missing_project_id"}

    with SessionLocal() as db:
        tokens = db.scalars(select(DevicePushToken)).all()
        if not tokens:
            return {"sent": 0, "reason": "no_registered_devices"}

        creds = service_account.Credentials.from_service_account_info(info, scopes=FCM_SCOPE)
        creds.refresh(GoogleAuthRequest())
        url = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
        headers = {
            "Authorization": f"Bearer {creds.token}",
            "Content-Type": "application/json",
        }

        sent = 0
        failed = 0
        for row in tokens:
            body = {
                "message": {
                    "token": row.fcm_token,
                    "android": {"priority": "HIGH"},
                    "data": {
                        "action": "sync_reminders",
                        "reminder_id": str(reminder_id or ""),
                        "title": title[:200],
                        "due_at": due_at,
                        "notes": notes[:500],
                    },
                }
            }
            try:
                resp = httpx.post(url, headers=headers, json=body, timeout=10.0)
                if resp.status_code == 200:
                    sent += 1
                else:
                    failed += 1
                    logger.warning("FCM send failed (%s): %s", resp.status_code, resp.text[:200])
                    if resp.status_code == 404 or "UNREGISTERED" in resp.text:
                        db.delete(row)
            except Exception as exc:
                failed += 1
                logger.warning("FCM HTTP error: %s", exc)
        db.commit()
        return {"sent": sent, "failed": failed}
