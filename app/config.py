"""Infrastructure settings from environment variables.

Business settings (mode, interval, kill switch, strategies) live in Google Sheets and are
re-read every cycle; only secrets and infrastructure live here.
"""

from __future__ import annotations

import base64
import json
import os
from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

MSK = ZoneInfo("Europe/Moscow")

# Variables that would make Claude Code bill an API account instead of the subscription.
FORBIDDEN_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY")


class ForbiddenSecretError(RuntimeError):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Ozon
    ozon_client_id: SecretStr = SecretStr("")
    ozon_api_key: SecretStr = SecretStr("")
    ozon_base_url: str = "https://api-seller.ozon.ru"
    ozon_rps: float = Field(20.0, description="Own cap, below Ozon's 50 rps per Client-Id")
    ozon_max_price_updates_per_hour: int = Field(10, description="Ozon: <=10 price updates/hour/product")

    # DB. Railway Postgres plugin exposes DATABASE_URL=postgresql://...
    database_url: str = "sqlite:///./repricer.db"

    # Google Sheets
    google_sheet_id: str = ""
    # Either a path to the JSON key or the JSON itself / base64 (Railway has no persistent files).
    google_sa_json: SecretStr = SecretStr("")

    # Telegram
    telegram_bot_token: SecretStr = SecretStr("")
    # NoDecode: "689158475" or "1,2" from env, not JSON (a single number used to crash startup)
    telegram_allowed_user_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # Claude Code (subscription only)
    claude_code_oauth_token: SecretStr = SecretStr("")
    claude_bin: str = "claude"
    claude_timeout_s: int = 180

    # Misc
    log_level: str = "INFO"
    log_file: str = ""  # empty = stdout only (Railway collects stdout)

    @field_validator(
        "ozon_client_id",
        "ozon_api_key",
        "telegram_bot_token",
        "claude_code_oauth_token",
        "google_sheet_id",
        mode="before",
    )
    @classmethod
    def _strip(cls, v):
        """Values pasted into Railway often carry a trailing newline or spaces."""
        return v.strip() if isinstance(v, str) else v

    @field_validator("database_url")
    @classmethod
    def _normalize_db_url(cls, v: str) -> str:
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://") :]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://") :]
        return v

    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, v):
        if isinstance(v, str):
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        return v

    def google_credentials_info(self) -> dict:
        raw = self.google_sa_json.get_secret_value().strip()
        if not raw:
            raise RuntimeError("GOOGLE_SA_JSON is not set")
        if raw.startswith("{"):
            return json.loads(raw)
        if os.path.isfile(raw):
            with open(raw, encoding="utf-8") as f:
                return json.load(f)
        return json.loads(base64.b64decode(raw))

    def secret_values(self) -> list[str]:
        vals = [
            self.ozon_client_id,
            self.ozon_api_key,
            self.telegram_bot_token,
            self.claude_code_oauth_token,
            self.google_sa_json,
        ]
        return [s.get_secret_value() for s in vals if s.get_secret_value()]


def assert_no_api_keys(env: dict[str, str] | None = None) -> None:
    env = os.environ if env is None else env
    found = [k for k in FORBIDDEN_ENV if env.get(k)]
    if found:
        raise ForbiddenSecretError(
            f"Forbidden variables set: {', '.join(found)}. Claude must run on the subscription "
            "(CLAUDE_CODE_OAUTH_TOKEN), never on an API key. Remove them and restart."
        )


@lru_cache
def get_settings() -> Settings:
    assert_no_api_keys()
    return Settings()  # type: ignore[call-arg]
