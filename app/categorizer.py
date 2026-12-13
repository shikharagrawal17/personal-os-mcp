import re

CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Food & Dining", re.compile(r"\b(swiggy|zomato|starbucks|cafe|coffee|restaurant|pizza|burger|mcdonald|kfc|domino|eat|dining|bakery)\b", re.I)),
    ("Groceries", re.compile(r"\b(blinkit|zepto|instamart|bigbasket|dmart|grocery|supermarket|fresh|milk|mart)\b", re.I)),
    ("Transport", re.compile(r"\b(uber|ola|rapido|metro|irctc|indigo|air india|fuel|petrol|diesel|shell|hpcl|bpcl|fastag|parking|cab)\b", re.I)),
    ("Shopping", re.compile(r"\b(amazon|flipkart|myntra|ajio|nykaa|apple|croma|reliance digital|ikea|decathlon|mall)\b", re.I)),
    ("Bills & Utilities", re.compile(r"\b(airtel|jio|vi|vodafone|electricity|bescom|tata power|water|gas|broadband|wifi|recharge|bill|emi|insurance|rent)\b", re.I)),
    ("Subscriptions", re.compile(r"\b(netflix|spotify|youtube|google one|icloud|prime|hotstar|chatgpt|gemini|openai|anthropic|subscription)\b", re.I)),
    ("Health", re.compile(r"\b(pharmeasy|1mg|apollo|medplus|hospital|clinic|doctor|pharmacy|medical|dentist|gym|cult)\b", re.I)),
    ("Entertainment", re.compile(r"\b(bookmyshow|pvr|inox|cinema|movie|steam|playstation|xbox|gaming)\b", re.I)),
]

RECURRING_HINT = re.compile(r"\b(emi|subscription|autopay|auto-debit|mandate|netflix|spotify|icloud|google one|broadband|rent|sip)\b", re.I)


def infer_category(merchant: str, text: str = "") -> str:
    combined = f"{merchant} {text}".strip()
    for category, pattern in CATEGORY_RULES:
        if pattern.search(combined):
            return category
    return "Uncategorised"


def is_recurring_hint(merchant: str, text: str = "") -> bool:
    return bool(RECURRING_HINT.search(f"{merchant} {text}"))
