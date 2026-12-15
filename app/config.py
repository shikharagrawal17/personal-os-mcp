import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_BASE_URL = "http://localhost:8000"


class Settings(BaseSettings):
    database_url: str = "sqlite:///./personalos.db"
    api_bearer_token: str = "dev-api-token"
    device_bearer_token: str = "dev-device-token"
    mcp_bearer_token: str = "dev-mcp-token"

    # OAuth 2.1 settings for Gemini Web/Mobile Custom Apps (Personal Use Connector)
    public_base_url: str = LOCAL_BASE_URL
    oauth_admin_passcode: str = "dev-admin-passcode"
    oauth_token_ttl_seconds: int = 86400 * 30

    # Privacy & hosting settings
    redact_raw_notifications: bool = False
    default_currency: str = "INR"
    timezone: str = "Asia/Kolkata"
    whatsapp_retention_days: int = 90
    firebase_service_account_json: str = ""
    host: str = "0.0.0.0"
    port: int = 8000

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    def insecure_defaults(self) -> list[str]:
        defaults = {
            "API_BEARER_TOKEN": (self.api_bearer_token, "dev-api-token"),
            "DEVICE_BEARER_TOKEN": (self.device_bearer_token, "dev-device-token"),
            "MCP_BEARER_TOKEN": (self.mcp_bearer_token, "dev-mcp-token"),
            "OAUTH_ADMIN_PASSCODE": (self.oauth_admin_passcode, "dev-admin-passcode"),
        }
        placeholders = ("replace-with", "change-me")
        return [
            name
            for name, (value, default) in defaults.items()
            if not value.strip() or value == default or value.strip().lower().startswith(placeholders)
        ]


settings = Settings()
LOCAL_TZ = ZoneInfo(settings.timezone)


def public_base_url(proto: str = "http", host: str = "localhost:8000") -> str:
    configured = settings.public_base_url.strip().rstrip("/")
    if configured and configured != LOCAL_BASE_URL:
        return configured
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        return render_url
    return f"{proto}://{host}".rstrip("/")


def is_public_deployment() -> bool:
    return public_base_url().startswith("https://")


def local_now() -> datetime:
    return datetime.now(LOCAL_TZ)


def local_today() -> date:
    return local_now().date()


def month_bounds_utc(month: str = "") -> tuple[str, datetime, datetime]:
    """Return (YYYY-MM, start, end) for a calendar month in the user's timezone, as UTC datetimes."""
    target = month.strip() or local_now().strftime("%Y-%m")
    start_local = datetime.strptime(target, "%Y-%m").replace(tzinfo=LOCAL_TZ)
    end_local = (start_local.replace(day=28) + timedelta(days=4)).replace(day=1)
    return target, start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)
