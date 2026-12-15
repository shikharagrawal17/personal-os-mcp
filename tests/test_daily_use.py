from datetime import date, datetime, timezone

from app.config import LOCAL_TZ, Settings, month_bounds_utc
from app.parser import parse_notification
from app.db import init_db
from app.services import advance, complete_reminder, create_reminder, list_reminders


def test_monthly_advance_keeps_day_of_month():
    assert advance(date(2026, 1, 31), "monthly") == date(2026, 2, 28)
    assert advance(date(2026, 1, 15), "monthly") == date(2026, 2, 15)
    assert advance(date(2026, 11, 30), "quarterly") == date(2027, 2, 28)
    assert advance(date(2024, 2, 29), "yearly") == date(2025, 2, 28)
    assert advance(datetime(2026, 3, 31, 9, 0, tzinfo=timezone.utc), "monthly") == datetime(2026, 4, 30, 9, 0, tzinfo=timezone.utc)
    assert advance(date(2026, 1, 1), "weekly") == date(2026, 1, 8)


def test_month_bounds_use_local_timezone():
    target, start, end = month_bounds_utc("2026-12")
    assert target == "2026-12"
    assert start == datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 31, 18, 30, tzinfo=timezone.utc)


def test_debit_sms_mentioning_credit_is_debit():
    p = parse_notification(
        "HDFC Bank",
        "Rs.450.00 debited from A/c XX1234 on 12-12-26 to VPA swiggy@icici. Credited to Swiggy",
    )
    assert p and p["direction"] == "debit"


def test_incoming_transfer_is_credit():
    p = parse_notification("HDFC Bank", "Rahul sent you Rs.500.00 via UPI. Amount credited to A/c XX1234. UPI Ref 123456789")
    assert p and p["direction"] == "credit"


def test_sent_by_you_is_debit_and_wrapped_sent_you_is_credit():
    p = parse_notification("SBI", "Rs.300.00 sent by you to Ramesh via UPI Ref 987654321")
    assert p and p["direction"] == "debit"
    p = parse_notification("SBI", "Ramesh sent\nyou Rs.300.00 via UPI Ref 987654321")
    assert p and p["direction"] == "credit"
    p = parse_notification("SBI", "Rs.300.00 sent\nby  you to Ramesh. A/c XX12 debited. Ref 987654321")
    assert p and p["direction"] == "debit"
    p = parse_notification("SBI", "Rs.300.00 sent by: Ramesh. Credited to A/c XX12. Ref 987654321")
    assert p and p["direction"] == "credit"


def test_insecure_defaults_detected():
    assert "API_BEARER_TOKEN" in Settings(api_bearer_token="dev-api-token").insecure_defaults()
    assert "API_BEARER_TOKEN" in Settings(api_bearer_token="replace-with-random-secret-one").insecure_defaults()
    strong = Settings(
        api_bearer_token="a" * 32, device_bearer_token="b" * 32,
        mcp_bearer_token="c" * 32, oauth_admin_passcode="d" * 16,
    )
    assert strong.insecure_defaults() == []


def test_monthly_reminder_advances_in_local_calendar():
    init_db()
    for due_at, expected in (("2027-03-31T00:30:00+05:30", date(2027, 4, 30)), ("2027-03-30T23:30:00+05:30", date(2027, 4, 30))):
        r = create_reminder(title="Rent", due_at=due_at, recurrence="monthly")
        nxt = complete_reminder(r["id"])["next_reminder_id"]
        due = next(x["due_at"] for x in list_reminders() if x["id"] == nxt)
        assert due.endswith("+00:00")
        assert datetime.fromisoformat(due).astimezone(LOCAL_TZ).date() == expected
