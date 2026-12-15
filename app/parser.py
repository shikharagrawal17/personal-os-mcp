import re
from decimal import Decimal
from .categorizer import infer_category, is_recurring_hint

OTP = re.compile(r"\b(otp|one.?time password|verification code|authentication code|do not share)\b", re.I)
AMOUNT = re.compile(r"(?:INR|Rs\.?|₹|USD|\$)\s*([0-9,]+(?:\.\d{1,2})?)", re.I)
REF = re.compile(r"(?:UPI Ref(?:erence)?|Txn(?:\s*ID)?|UTR|Ref(?:erence)?(?:\s*No\.?)?)[\s:#-]*([A-Za-z0-9-]{6,})", re.I)
MERCHANT = re.compile(
    r"(?:\bat\b|\bto\b|\bfrom\b|\btowards\b|\bvia\b)\s+([A-Za-z0-9 &._*-]{2,45}?)(?=\s*(?:\bon\b|\bvia\b|\bref\b|\bupi\b|\bfor\b|\.|\n|$))",
    re.I,
)
DEBIT = re.compile(r"debited|spent|purchase|paid|payment of|\bsent\b(?!\s+(?:you|to\s+you)\b|\s+by\b(?!\s*:?\s*you\b))|withdrawn|charged", re.I)
CREDIT = re.compile(r"credited|received|refund|cashback|deposited|\bsent\s+(?:you|to\s+you)\b|\bsent\s+by\b(?!\s*:?\s*you\b)", re.I)


def parse_notification(title: str, body: str):
    text = f"{title} {body}".strip()
    if not text or OTP.search(text):
        return None
    match = AMOUNT.search(text)
    if not match:
        return None
    debit, credit = DEBIT.search(text), CREDIT.search(text)
    if not debit and not credit:
        return None
    # Bank SMS often mention both ("debited from A/c ... credited to VPA"); the first verb describes your account.
    direction = "debit" if debit and (not credit or debit.start() < credit.start()) else "credit"
    ref = REF.search(text)
    merchant_match = MERCHANT.search(body or title)
    merchant = (merchant_match.group(1).strip(" .:-") if merchant_match else title.strip())[:160] or "Bank notification"
    currency = "USD" if ("USD" in text.upper() or "$" in match.group(0)) else "INR"
    return {
        "amount": Decimal(match.group(1).replace(",", "")),
        "currency": currency,
        "direction": direction,
        "merchant": merchant,
        "category": infer_category(merchant, text),
        "source": "android_notification",
        "reference": ref.group(1) if ref else None,
        "is_recurring": is_recurring_hint(merchant, text),
    }
