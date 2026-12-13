import base64
import hashlib
import os
import tempfile
from urllib.parse import parse_qs, urlparse

import pytest

# Configure isolated SQLite DB before importing app modules
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"
os.environ["API_BEARER_TOKEN"] = "test-api-token"
os.environ["DEVICE_BEARER_TOKEN"] = "test-device-token"
os.environ["MCP_BEARER_TOKEN"] = "test-mcp-token"
os.environ["OAUTH_ADMIN_PASSCODE"] = "test-passcode"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health_and_dashboard(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}

    dash = client.get("/")
    assert dash.status_code == 200
    assert "PersonalOS" in dash.text


def test_ingest_transactions_budgets_notes_habits_reminders(client):
    # Reject unallowed package
    bad_pkg = client.post(
        "/v1/ingest/notification",
        headers={"Authorization": "Bearer test-device-token"},
        json={
            "package_name": "com.unknown.app",
            "title": "Bank",
            "text": "Rs. 500 debited at Swiggy",
            "posted_at": "2026-12-10T10:00:00Z",
            "event_id": "evt-1",
        },
    )
    assert bad_pkg.status_code == 403

    # Accept allowed package & deduplicate reference
    ingest_payload = {
        "package_name": "com.google.android.apps.messaging",
        "title": "HDFC Bank",
        "text": "Rs. 350.00 debited at Swiggy. UPI Ref: TXN123456",
        "posted_at": "2026-12-10T10:00:00Z",
        "event_id": "evt-2",
    }
    ok = client.post(
        "/v1/ingest/notification",
        headers={"Authorization": "Bearer test-device-token"},
        json=ingest_payload,
    )
    assert ok.status_code == 200
    assert ok.json()["accepted"] is True
    assert ok.json()["category"] == "Food & Dining"

    dup = client.post(
        "/v1/ingest/notification",
        headers={"Authorization": "Bearer test-device-token"},
        json=ingest_payload,
    )
    assert dup.status_code == 200
    assert dup.json() == {"accepted": False, "reason": "duplicate"}

    # Budgets
    b = client.post(
        "/v1/budgets",
        headers={"Authorization": "Bearer test-api-token"},
        json={"category": "Food & Dining", "monthly_limit": 5000},
    )
    assert b.status_code == 200
    assert b.json()["category"] == "Food & Dining"

    bs = client.get(
        "/v1/budgets/status?month=2026-12",
        headers={"Authorization": "Bearer test-api-token"},
    )
    assert bs.status_code == 200
    assert bs.json()["budgets"][0]["spent"] == "350.00"

    # Notes
    n = client.post(
        "/v1/notes",
        headers={"Authorization": "Bearer test-api-token"},
        json={"title": "WiFi Password", "content": "Guest network", "tags": "home", "pinned": True},
    )
    assert n.status_code == 200
    notes = client.get("/v1/notes?q=WiFi", headers={"Authorization": "Bearer test-api-token"})
    assert len(notes.json()) == 1

    # Habits
    h = client.post(
        "/v1/habits/log",
        headers={"Authorization": "Bearer test-api-token"},
        json={"name": "Water", "count": 2, "target_per_day": 8, "unit": "glasses"},
    )
    assert h.status_code == 200
    assert h.json()["count"] == 2

    # Reminders
    rem = client.post(
        "/v1/reminders",
        headers={"Authorization": "Bearer test-api-token"},
        json={"title": "Pay rent", "due_at": "2026-12-15T09:00:00Z", "recurrence": "monthly"},
    )
    assert rem.status_code == 200
    rid = rem.json()["id"]
    done = client.patch(f"/v1/reminders/{rid}/complete", headers={"Authorization": "Bearer test-api-token"})
    assert done.status_code == 200

    # Device push token & reminder sync endpoints
    pt = client.post(
        "/v1/device/push-token",
        headers={"Authorization": "Bearer test-device-token"},
        json={"device_id": "android-test-1", "fcm_token": "fcm-dummy-token", "platform": "android"},
    )
    assert pt.status_code == 200
    assert pt.json()["registered"] is True

    rem2 = client.post(
        "/v1/reminders",
        headers={"Authorization": "Bearer test-api-token"},
        json={"title": "Book bus ticket", "due_at": "2026-12-20T09:00:00Z"},
    )
    rid2 = rem2.json()["id"]
    dlist = client.get("/v1/device/reminders", headers={"Authorization": "Bearer test-device-token"})
    assert dlist.status_code == 200
    assert any(r["id"] == rid2 for r in dlist.json())

    dcomp = client.patch(
        f"/v1/device/reminders/{rid2}/complete",
        headers={"Authorization": "Bearer test-device-token"},
    )
    assert dcomp.status_code == 200
    assert dcomp.json()["completed"] is True

    dash_dev = client.get("/v1/device/dashboard", headers={"Authorization": "Bearer test-device-token"})
    assert dash_dev.status_code == 200
    payload = dash_dev.json()
    assert "transactions" in payload and "budget_status" in payload and "reminders" in payload and "notes" in payload and "habits" in payload


def test_oauth_dcr_pkce_and_mcp_access(client):
    # Unauthenticated /mcp returns 401 with WWW-Authenticate resource_metadata
    unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert unauth.status_code == 401
    assert "resource_metadata" in unauth.headers.get("www-authenticate", "")

    # Discovery metadata
    meta = client.get("/.well-known/oauth-authorization-server")
    assert meta.status_code == 200
    assert meta.json()["registration_endpoint"].endswith("/oauth/register")

    # Dynamic Client Registration
    reg = client.post(
        "/oauth/register",
        json={"client_name": "Gemini Test", "redirect_uris": ["https://oauth.example/cb"]},
    )
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]

    # PKCE S256
    verifier = "verifier-secret-string-for-pkce-test-123456"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")

    # Consent POST with passcode
    auth_res = client.post(
        "/oauth/authorize",
        data={
            "client_id": client_id,
            "redirect_uri": "https://oauth.example/cb",
            "state": "xyz",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "mcp",
            "passcode": "test-passcode",
        },
        follow_redirects=False,
    )
    assert auth_res.status_code == 302
    code = parse_qs(urlparse(auth_res.headers["location"]).query)["code"][0]

    # Token exchange
    tok_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": "https://oauth.example/cb",
            "code_verifier": verifier,
        },
    )
    assert tok_res.status_code == 200
    access_token = tok_res.json()["access_token"]

    # Call MCP initialize using issued OAuth token
    mcp_res = client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
    )
    assert mcp_res.status_code == 200
    assert mcp_res.json()["result"]["serverInfo"]["name"] == "PersonalOS"
