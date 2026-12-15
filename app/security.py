import hashlib
import secrets
from datetime import datetime, timezone
from typing import Optional
from fastapi import Header, HTTPException
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .models import OAuthToken


def check_token(header: Optional[str], expected: str):
    if not header or not header.startswith("Bearer ") or not secrets.compare_digest(header[7:].strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


def require_api(authorization: Optional[str] = Header(default=None)):
    check_token(authorization, settings.api_bearer_token)


def require_device(authorization: Optional[str] = Header(default=None)):
    check_token(authorization, settings.device_bearer_token)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_mcp_bearer_or_oauth(token: str) -> bool:
    if not token:
        return False
    if secrets.compare_digest(token, settings.mcp_bearer_token):
        return True
    token_hash = hash_token(token)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        row = db.scalar(
            select(OAuthToken).where(
                OAuthToken.token_hash == token_hash,
                OAuthToken.revoked.is_(False),
            )
        )
        if not row:
            return False
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return expires > now
