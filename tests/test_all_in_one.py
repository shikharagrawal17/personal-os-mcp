import importlib.util
import os
import sys
import tempfile
import types
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"
os.environ["API_BEARER_TOKEN"] = "test-api-token"
os.environ["DEVICE_BEARER_TOKEN"] = "test-device-token"
os.environ["MCP_BEARER_TOKEN"] = "test-mcp-token"
os.environ["OAUTH_ADMIN_PASSCODE"] = "test-passcode"

_REGISTERED_TOOLS: list[str] = []

if importlib.util.find_spec("mcp") is None:
    mcp_pkg = types.ModuleType("mcp")
    mcp_server_pkg = types.ModuleType("mcp.server")
    fastmcp_mod = types.ModuleType("mcp.server.fastmcp")
    transport_mod = types.ModuleType("mcp.server.transport_security")

    class _FakeFastMCP:
        def __init__(self, *args, **kwargs):
            pass

        def tool(self):
            def _decorator(fn):
                _REGISTERED_TOOLS.append(fn.__name__)
                return fn

            return _decorator

        def streamable_http_app(self):
            return None

    class _FakeTransportSecuritySettings:
        def __init__(self, **kwargs):
            pass

    fastmcp_mod.FastMCP = _FakeFastMCP
    transport_mod.TransportSecuritySettings = _FakeTransportSecuritySettings
    sys.modules["mcp"] = mcp_pkg
    sys.modules["mcp.server"] = mcp_server_pkg
    sys.modules["mcp.server.fastmcp"] = fastmcp_mod
    sys.modules["mcp.server.transport_security"] = transport_mod

from fastapi import FastAPI  # noqa: E402
from app.api import router  # noqa: E402
from app.db import init_db  # noqa: E402
from app import mcp_server, services  # noqa: E402

API_HDR = {"Authorization": "Bearer test-api-token"}
DEV_HDR = {"Authorization": "Bearer test-device-token"}


@pytest.fixture(scope="module")
def client():
    init_db()
    api_app = FastAPI()
    api_app.include_router(router)
    with TestClient(api_app) as c:
        yield c


def test_rest_tasks_subs_splits(client):
    assert client.get("/health").status_code == 200

    # Tasks
    r = client.post(
        "/v1/tasks",
        headers=API_HDR,
        json={"title": "Ship PersonalOS 2.0", "project": "PersonalOS", "priority": "P0"},
    )
    assert r.status_code == 200
    task_id = r.json()["id"]
    assert client.get("/v1/tasks", headers=API_HDR).json()[0]["priority"] == "P0"
    upd = client.patch(f"/v1/tasks/{task_id}/status", headers=API_HDR, json={"status": "done"}).json()
    assert upd["updated"] is True
    assert upd["task"]["status"] == "done"

    # Subscriptions
    due = (date.today() + timedelta(days=5)).isoformat()
    sr = client.post(
        "/v1/subscriptions",
        headers=API_HDR,
        json={"name": "Render Pro", "amount": 1600, "cadence": "monthly", "next_due_date": due},
    )
    assert sr.status_code == 200
    sub_id = sr.json()["id"]
    assert len(client.get("/v1/subscriptions?within_days=7", headers=API_HDR).json()) >= 1
    cycled = client.post(f"/v1/subscriptions/{sub_id}/cycle", headers=API_HDR).json()
    assert cycled["updated"] is True
    assert cycled["transaction_id"] > 0

    # Splits
    sp1 = client.post(
        "/v1/splits",
        headers=API_HDR,
        json={"person": "Aarav", "amount": 900, "direction": "owed_to_me", "description": "Dinner"},
    ).json()
    assert sp1["id"] > 0
    assert sp1["amount"] == "900" or float(sp1["amount"]) == 900.0
    bal = client.get("/v1/splits", headers=API_HDR).json()
    assert float(bal["summary"]["total_owed_to_me"]) == 900.0
    settled = client.post("/v1/splits/settle", headers=API_HDR, json={"person": "Aarav"}).json()
    assert settled["settled"] is True
    assert settled["settled_count"] == 1


def test_rest_bookmarks(client):
    # Bookmarks
    bm = client.post(
        "/v1/bookmarks",
        headers=API_HDR,
        json={"title": "MCP Spec", "url": "https://modelcontextprotocol.io", "tags": "mcp,ai"},
    ).json()
    assert bm["id"] > 0
    assert bm["read"] is False
    read_resp = client.patch(f"/v1/bookmarks/{bm['id']}/read", headers=API_HDR).json()
    assert read_resp["updated"] is True
    assert read_resp["bookmark"]["read"] is True


def test_rest_search_briefing_and_device_dashboard(client):
    search = client.get("/v1/search?q=MCP", headers=API_HDR)
    assert search.status_code == 200
    assert len(search.json()["results"]["bookmarks"]) >= 1

    briefing = client.get("/v1/briefing", headers=API_HDR)
    assert briefing.status_code == 200
    assert "generated_at" in briefing.json()

    dash = client.get("/v1/device/dashboard?limit=20", headers=DEV_HDR)
    assert dash.status_code == 200
    body = dash.json()
    for key in (
        "transactions",
        "budget_status",
        "reminders",
        "notes",
        "habits",
        "tasks",
        "subscriptions",
        "split_summary",
        "splits",
        "bookmarks",
        "whatsapp_inbox",
        "briefing",
    ):
        assert key in body

    dev_search = client.get("/v1/device/search?q=MCP", headers=DEV_HDR)
    assert dev_search.status_code == 200
    assert len(dev_search.json()["results"]["bookmarks"]) >= 1


def test_whatsapp_ingest_export_and_read(client):
    wa1 = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.whatsapp",
            "title": "Meera",
            "text": "Hey Shikhar, let us catch up this Friday at 5pm!",
            "posted_at": f"{date.today().isoformat()}T10:15:00Z",
            "event_id": "wa-evt-1",
        },
    )
    assert wa1.status_code == 200
    assert wa1.json()["accepted"] is True

    # Group message with conversation_title
    wa_grp = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.whatsapp",
            "title": "Flatmates: Rohan",
            "conversation_title": "Flatmates",
            "text": "Paid the WiFi bill Rs 1200",
            "posted_at": f"{date.today().isoformat()}T11:00:00Z",
            "event_id": "wa-evt-2",
        },
    )
    assert wa_grp.status_code == 200
    assert wa_grp.json()["is_group"] is True
    assert wa_grp.json()["sender"] == "Rohan"

    # Noise and OTP filtered out
    wa_noise = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.whatsapp",
            "title": "WhatsApp",
            "text": "Checking for new messages",
            "posted_at": f"{date.today().isoformat()}T11:05:00Z",
            "event_id": "wa-evt-noise",
        },
    )
    assert wa_noise.json()["accepted"] is False

    # Chat export import
    imp = client.post(
        "/v1/whatsapp/import",
        headers=API_HDR,
        json={
            "chat_name": "Study Group",
            "export_text": "15/12/26, 9:30 am - Aarav: CFA mock test at 7pm\n15/12/26, 9:32 am - Shikhar: Works for me",
        },
    )
    assert imp.status_code == 200
    assert imp.json()["imported"] == 2

    # Duplicate unread WhatsApp re-post hours later with a new event_id is ignored
    wa_repost = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.whatsapp",
            "title": "Meera",
            "text": "Hey Shikhar, let us catch up this Friday at 5pm!",
            "posted_at": f"{date.today().isoformat()}T14:30:00Z",
            "event_id": "wa-evt-1-repost",
        },
    )
    assert wa_repost.status_code == 200
    assert wa_repost.json()["accepted"] is False
    assert wa_repost.json()["reason"] == "duplicate"

    # Stacked unread lines containing an already-seen line only store the new line
    wa_stacked = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.whatsapp",
            "title": "Meera",
            "text": "Hey Shikhar, let us catch up this Friday at 5pm!\nPing me when free",
            "posted_at": f"{date.today().isoformat()}T14:35:00Z",
            "event_id": "wa-evt-1-stacked",
        },
    )
    assert wa_stacked.status_code == 200
    assert wa_stacked.json()["accepted"] is True

    # Bank SMS without reference ID deduplicates on re-post
    sms1 = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.google.android.apps.messaging",
            "title": "HDFC Bank",
            "text": "Rs. 420.00 debited at Blue Tokai",
            "posted_at": f"{date.today().isoformat()}T12:00:00Z",
            "event_id": "sms-noref-1",
        },
    )
    sms2 = client.post(
        "/v1/ingest/notification",
        headers=DEV_HDR,
        json={
            "package_name": "com.google.android.apps.messaging",
            "title": "HDFC Bank",
            "text": "Rs. 420.00 debited at Blue Tokai",
            "posted_at": f"{date.today().isoformat()}T12:03:00Z",
            "event_id": "sms-noref-2",
        },
    )
    assert sms1.json()["accepted"] is True
    assert sms2.json()["accepted"] is False

    # Dedup endpoint works cleanly
    dedup = client.post("/v1/whatsapp/dedup", headers=API_HDR)
    assert dedup.status_code == 200
    assert "remaining" in dedup.json()

    # Query, dashboard, and mark read
    wa_list = client.get("/v1/whatsapp?q=Friday", headers=API_HDR).json()
    assert len(wa_list) == 1
    assert "whatsapp" in client.get("/v1/device/dashboard", headers=DEV_HDR).json()
    assert len(client.get("/v1/device/whatsapp?unread_only=true", headers=DEV_HDR).json()) >= 2
    read_res = client.patch("/v1/device/whatsapp/read", headers=DEV_HDR, json={"chat": "Flatmates"}).json()
    assert read_res["updated"] is True
    assert read_res["marked_read"] >= 1


def test_mcp_tools_all_registered_and_working():
    if _REGISTERED_TOOLS:
        assert len(_REGISTERED_TOOLS) == 42

    # Verify list-returning MCP tools wrap results in dicts (not bare lists) for Gemini MCP compatibility
    tx_res = mcp_server.get_transactions(limit=20)
    assert isinstance(tx_res, dict) and tx_res["count"] >= 1
    assert any(x["merchant"] == "Blue Tokai" for x in tx_res["transactions"])

    t = mcp_server.add_task("Prepare system design", project="Interviews", priority="P1")
    assert t["id"] > 0
    tasks_res = mcp_server.list_tasks(status="open", priority="P1")
    assert isinstance(tasks_res, dict) and tasks_res["count"] >= 1

    sp = mcp_server.add_split("Rohan", 450.0, direction="i_owe", description="Cab split")
    assert sp["id"] > 0
    assert "balances" in mcp_server.split_balances()

    bm = mcp_server.save_bookmark("FastAPI Docs", "https://fastapi.tiangolo.com", tags="python,api")
    assert bm["id"] > 0
    bm_res = mcp_server.list_bookmarks(query="FastAPI")
    assert isinstance(bm_res, dict) and bm_res["count"] >= 1

    hb = mcp_server.log_habit("Deep Work", count=1, target_per_day=2, unit="blocks")
    assert hb["habit"] == "Deep Work"
    assert hb["count"] >= 1
    hab_res = mcp_server.habit_streaks()
    assert isinstance(hab_res, dict) and hab_res["count"] >= 1


    res = mcp_server.search_everything("FastAPI")
    assert len(res["results"]["bookmarks"]) >= 1
    tx_search = mcp_server.search_everything("Blue Tokai")
    assert tx_search["results"]["transactions"][0]["direction"] == "debit"
    assert tx_search["results"]["transactions"][0]["occurred_at"]

    wa_hits = mcp_server.search_whatsapp("Friday")
    assert isinstance(wa_hits, dict) and wa_hits["count"] >= 1
    wa_all = mcp_server.list_whatsapp_messages(limit=10)
    assert isinstance(wa_all, dict) and wa_all["count"] >= 1
    assert mcp_server.mark_whatsapp_read(message_id=wa_hits["messages"][0]["id"])["updated"] is True
    brief = mcp_server.daily_briefing()
    assert "generated_at" in brief
    assert "unread_whatsapp" in brief


def test_whatsapp_inbox_actions_mute_and_to_task(client):
    def ingest(title, text, eid, conv=""):
        return client.post(
            "/v1/ingest/notification",
            headers=DEV_HDR,
            json={
                "package_name": "com.whatsapp",
                "title": title,
                "text": text,
                "conversation_title": conv,
                "posted_at": f"{date.today().isoformat()}T11:00:00Z",
                "event_id": eid,
            },
        ).json()

    assert ingest("Mom", "Please pay the electricity bill Rs 1200 by tomorrow", "wa-act-1")["accepted"] is True
    assert ingest("Mom", "Also call me tonight", "wa-act-2")["accepted"] is True
    assert ingest("Memes: Ankit", "lol", "wa-act-3", conv="Memes")["accepted"] is True

    inbox = client.get("/v1/whatsapp/inbox", headers=API_HDR).json()
    mom = next(c for c in inbox["chats"] if c["chat_name"] == "Mom")
    assert mom["unread"] >= 2 and mom["action_items"] >= 2
    bill = next(i for i in inbox["action_items"] if "electricity" in i["body"])
    assert {"money", "time", "request"} <= set(bill["kinds"])

    muted = client.post("/v1/whatsapp/mute", headers=API_HDR, json={"chat": "Memes"}).json()
    assert muted["muted"] is True and muted["marked_read"] >= 1
    assert ingest("Memes: Ankit", "another meme", "wa-act-4", conv="Memes")["reason"] == "muted"
    assert all(c["chat_name"] != "Memes" for c in client.get("/v1/device/whatsapp/inbox", headers=DEV_HDR).json()["chats"])
    client.post("/v1/whatsapp/mute", headers=API_HDR, json={"chat": "Memes", "muted": False})
    assert ingest("Memes: Ankit", "back again", "wa-act-5", conv="Memes")["accepted"] is True

    task = client.post(f"/v1/whatsapp/{bill['id']}/to-task", headers=API_HDR).json()
    assert task["created"] is True
    assert task["task"]["project"] == "WhatsApp"
    assert task["task"]["title"].startswith("Mom: Please pay")
    again = client.post(f"/v1/whatsapp/{bill['id']}/to-task", headers=API_HDR).json()
    assert again["existing"] is True and again["task"]["id"] == task["task"]["id"]
    assert all(i["id"] != bill["id"] for i in client.get("/v1/whatsapp/inbox", headers=API_HDR).json()["action_items"])
    assert client.post("/v1/whatsapp/999999/to-task", headers=API_HDR).status_code == 404

    tools = mcp_server.whatsapp_inbox()
    assert tools["total_unread"] >= 1
    assert mcp_server.whatsapp_action_items(days=2)["count"] >= 1


def test_whatsapp_mute_unmute_non_ascii_chat(client):
    assert client.post("/v1/whatsapp/mute", headers=API_HDR, json={"chat": "Élodie"}).json()["muted"] is True
    assert "élodie" in services.muted_whatsapp_chats()
    client.post("/v1/whatsapp/mute", headers=API_HDR, json={"chat": "ÉLODIE", "muted": False})
    assert "élodie" not in services.muted_whatsapp_chats()


def test_list_tasks_mixes_dated_and_undated_tasks():
    services.create_task(title="Undated P3", priority="P3")
    services.create_task(title="Dated P3", priority="P3", due_at="2030-01-01T09:00:00+05:30")
    titles = [x["title"] for x in services.list_tasks(priority="P3")]
    assert titles.index("Dated P3") < titles.index("Undated P3")


def test_ecosystem_continuity_devices_clipboard_handoff_and_sse(client):
    # Register Mac & Android devices
    mac = client.post(
        "/v1/device/continuity/heartbeat",
        headers=DEV_HDR,
        json={
            "device_id": "mac-air-1",
            "name": "Shikhar's MacBook Air",
            "platform": "mac",
            "battery_level": 88,
            "is_charging": True,
            "active_app": "Chrome",
            "capabilities": "clipboard,handoff,menubar",
        },
    )
    assert mac.status_code == 200 and mac.json()["status"] == "online"

    droid = client.post(
        "/v1/device/continuity/heartbeat",
        headers=DEV_HDR,
        json={
            "device_id": "android-galaxy-1",
            "name": "Galaxy Phone",
            "platform": "android",
            "battery_level": 64,
            "is_charging": False,
        },
    )
    assert droid.status_code == 200
    devs = client.get("/v1/continuity/devices", headers=API_HDR).json()
    assert len(devs) >= 2

    # Push Universal Clipboard + verify dedup + pin + delete
    c1 = client.post(
        "/v1/device/continuity/clipboard",
        headers=DEV_HDR,
        json={
            "content": "https://example.com/ecosystem-spec",
            "source_device_id": "mac-air-1",
            "source_device_name": "Shikhar's MacBook Air",
            "source_platform": "mac",
        },
    )
    assert c1.status_code == 200 and c1.json()["pushed"] is True
    assert c1.json()["item"]["kind"] == "url"

    c_dup = client.post(
        "/v1/device/continuity/clipboard",
        headers=DEV_HDR,
        json={"content": "https://example.com/ecosystem-spec", "source_device_id": "android-galaxy-1"},
    )
    assert c_dup.json()["duplicate"] is True

    cid = c1.json()["item"]["id"]
    pin = client.patch(f"/v1/continuity/clipboard/{cid}/pin", headers=API_HDR, json={"pinned": True})
    assert pin.status_code == 200 and pin.json()["item"]["pinned"] is True

    # Send Handoff and accept it
    ho = client.post(
        "/v1/device/continuity/handoffs",
        headers=DEV_HDR,
        json={
            "title": "Continue reading spec",
            "url": "https://example.com/handoff-target",
            "source_device_id": "android-galaxy-1",
            "source_device_name": "Galaxy Phone",
            "target_device_id": "mac-air-1",
        },
    )
    assert ho.status_code == 200
    hid = ho.json()["id"]

    state = client.get("/v1/device/continuity/state?device_id=mac-air-1", headers=DEV_HDR).json()
    assert state["latest_clipboard"]["id"] == cid
    assert any(h["id"] == hid for h in state["handoffs"])

    opened = client.patch(f"/v1/device/continuity/handoffs/{hid}", headers=DEV_HDR, json={"status": "opened"})
    assert opened.status_code == 200 and opened.json()["handoff"]["status"] == "opened"
    assert all(h["id"] != hid for h in client.get("/v1/continuity/handoffs", headers=API_HDR).json())

    # Ping & SSE stream once=1 smoke check
    ping = client.post(
        "/v1/continuity/devices/ping",
        headers=API_HDR,
        json={"target_device_id": "android-galaxy-1", "message": "Find phone"},
    )
    assert ping.status_code == 200 and ping.json()["pinged"] is True

    sse = client.get("/v1/continuity/stream?once=1", headers=API_HDR)
    assert sse.status_code == 200
    assert "event: connected" in sse.text

    # MCP Continuity tools + Universal Search integration
    mcp_clip = mcp_server.set_clipboard("MCP synced snippet", device_name="Gemini", pinned=False)
    assert mcp_clip["pushed"] is True
    assert mcp_server.get_clipboard(limit=5)["count"] >= 1
    mcp_ho = mcp_server.send_handoff(title="Gemini link", url="https://ai.google.dev")
    assert mcp_ho["id"] > 0
    assert mcp_server.list_handoffs()["count"] >= 1
    assert mcp_server.list_devices()["count"] >= 2
    assert mcp_server.ping_device(device_id="mac-air-1")["pinged"] is True

    hits = mcp_server.search_everything("ecosystem-spec")
    assert len(hits["results"]["clipboard"]) >= 1

    # Delete clipboard item cleanly
    d_res = client.delete(f"/v1/continuity/clipboard/{cid}", headers=API_HDR)
    assert d_res.status_code == 200 and d_res.json()["deleted"] is True

    # AirDrop file drop + download + delete + MCP list_drops
    import base64 as _b64
    drop_payload = _b64.b64encode(b"hello shikharos airdrop").decode("ascii")
    dr = client.post(
        "/v1/device/continuity/drops",
        headers=DEV_HDR,
        json={
            "filename": "notes.txt",
            "mime_type": "text/plain",
            "data_b64": drop_payload,
            "source_device_id": "mac-air-1",
            "source_device_name": "Shikhar's MacBook Air",
        },
    )
    assert dr.status_code == 200
    did = dr.json()["id"]
    assert dr.json()["size_bytes"] == 23
    dl = client.get(f"/v1/continuity/drops/{did}/download", headers=API_HDR)
    assert dl.status_code == 200 and dl.content == b"hello shikharos airdrop"
    assert mcp_server.list_drops()["count"] >= 1
    assert client.delete(f"/v1/continuity/drops/{did}", headers=API_HDR).json()["deleted"] is True

    # Mirrored notifications + OTP filtering + dismiss + MCP list_mirrored_notifications
    otp_mir = client.post(
        "/v1/device/continuity/notifications",
        headers=DEV_HDR,
        json={"title": "Bank OTP", "body": "Your verification code is 482910"},
    )
    assert otp_mir.status_code == 200 and otp_mir.json()["mirrored"] is False

    mir = client.post(
        "/v1/device/continuity/notifications",
        headers=DEV_HDR,
        json={
            "event_id": "mir-test-1",
            "package_name": "com.whatsapp",
            "app_label": "WhatsApp",
            "title": "Aarav",
            "body": "Reaching in 10 mins",
            "source_device_id": "android-galaxy-1",
            "source_device_name": "Galaxy Phone",
        },
    )
    assert mir.status_code == 200 and mir.json()["mirrored"] is True
    assert mcp_server.list_mirrored_notifications()["count"] >= 1
    dis = client.patch("/v1/continuity/notifications/dismiss?notif_id=0", headers=API_HDR)
    assert dis.status_code == 200 and dis.json()["updated"] is True
