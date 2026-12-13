from app.categorizer import infer_category, is_recurring_hint
from app.parser import parse_notification


def test_debit_and_category():
    p = parse_notification("HDFC Bank", "Rs. 1,250.00 debited at AMAZON. UPI Ref: ABCD123456")
    assert p is not None
    assert p["direction"] == "debit"
    assert str(p["amount"]) == "1250.00"
    assert p["category"] == "Shopping"
    assert p["reference"] == "ABCD123456"


def test_upi_food_and_currency():
    p = parse_notification("ICICI Bank", "INR 450.50 paid to Swiggy via UPI Ref: 9988776655")
    assert p is not None
    assert p["direction"] == "debit"
    assert p["currency"] == "INR"
    assert p["category"] == "Food & Dining"


def test_credit_refund():
    p = parse_notification("Axis Bank", "₹899.00 credited as refund from Uber. Ref: REF998877")
    assert p is not None
    assert p["direction"] == "credit"
    assert p["category"] == "Transport"


def test_recurring_subscription():
    p = parse_notification("HDFC Card", "USD 15.99 charged at Netflix autopay")
    assert p is not None
    assert p["currency"] == "USD"
    assert p["category"] == "Subscriptions"
    assert p["is_recurring"] is True


def test_otp_ignored():
    assert parse_notification("Messages", "Your OTP is 123456 for Rs. 500") is None
    assert parse_notification("Bank", "Verification code 991122. Do not share.") is None


def test_non_transaction_ignored():
    assert parse_notification("Bank", "Your monthly statement is ready") is None


def test_categorizer_direct():
    assert infer_category("Blinkit") == "Groceries"
    assert infer_category("Random Corner Store") == "Uncategorised"
    assert is_recurring_hint("Spotify") is True
