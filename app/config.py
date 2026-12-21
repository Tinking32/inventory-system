import os
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Database
    database_url: str = "sqlite:///inventory.db"

    # Auth
    secret_key: str = "change-me-in-production"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # App
    app_env: str = "development"

    session_cookie_name: str = "inventory_session"
    demo_seed: bool = False
    max_import_bytes: int = 1_048_576
    max_import_rows: int = 1000

    # Optional OpenAI-compatible model gateway. Never supplied by API callers.
    llm_enabled: bool = False
    llm_base_url: str = "http://127.0.0.1:8100/v1"
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=65, ge=1, le=120, allow_inf_nan=False)
    llm_thinking_mode: Literal["auto", "provider_default", "enabled", "disabled"] = "auto"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    @model_validator(mode="after")
    def validate_production_secret(self):
        if self.app_env == "production" and (
            self.secret_key == "change-me-in-production" or len(self.secret_key) < 32
        ):
            raise ValueError("Production SECRET_KEY must be generated and at least 32 characters")
        return self

    @model_validator(mode="after")
    def validate_model_connection(self):
        if self.llm_enabled:
            url = urlsplit(self.llm_base_url)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError(
                    "LLM_BASE_URL must be an HTTP(S) base URL without credentials or query"
                )
            if url.scheme == "http" and url.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("Remote model gateways require HTTPS")
            if not self.llm_model.strip() or len(self.llm_model) > 200:
                raise ValueError("Set LLM_MODEL when enabling the model gateway")
        return self


settings = Settings(_env_file=None if os.environ.get("APP_ENV") == "testing" else ".env")
