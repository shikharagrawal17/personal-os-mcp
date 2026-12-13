from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./personalos.db"
    api_bearer_token: str = "dev-api-token"
    device_bearer_token: str = "dev-device-token"
    mcp_bearer_token: str = "dev-mcp-token"

    # OAuth 2.1 settings for Gemini Web/Mobile Custom Apps (Personal Use Connector)
    public_base_url: str = "http://localhost:8000"
    oauth_admin_passcode: str = "dev-admin-passcode"
    oauth_token_ttl_seconds: int = 86400 * 30

    # Privacy & hosting settings
    redact_raw_notifications: bool = False
    default_currency: str = "INR"
    firebase_service_account_json: str = ""
    host: str = "0.0.0.0"
    port: int = 8000
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8001

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
