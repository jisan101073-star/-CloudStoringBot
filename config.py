"""Environment configuration for CloudStoringBot."""
from __future__ import annotations

import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # pragma: no cover - Render installs python-dotenv
    pass


def _int_env(name: str, default: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer Telegram ID") from exc


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "").strip()
    bot_username: str = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
    admin_id: int = _int_env("ADMIN_ID")
    news_channel: str = os.getenv("CHANNEL_USERNAME", "@StorageBotNews").strip()
    news_channel_url: str = os.getenv(
        "CHANNEL_URL", "https://t.me/StorageBotNews"
    ).strip()
    admin_username: str = os.getenv("ADMIN_USERNAME", "@ZinnBro").strip()
    firebase_database_url: str = os.getenv("FIREBASE_DATABASE_URL", "").strip()
    firebase_service_account_json: str = os.getenv(
        "FIREBASE_SERVICE_ACCOUNT_JSON", ""
    ).strip()
    log_level: str = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    max_batch_items: int = 200
    upload_retry_seconds: int = 20
    delete_retry_seconds: int = 60
    queue_scan_seconds: int = 15

    def env_channel_id(self, slot: str) -> int | None:
        key = f"STORING_{slot}_ID"
        raw = os.getenv(key, "").strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"{key} must be a numeric channel ID")


settings = Settings()
