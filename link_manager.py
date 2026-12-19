"""Telegram deep-link generation and validation."""
from __future__ import annotations

import re

_FILE_ID_RE = re.compile(r"^[a-f0-9]{24}$")


class LinkManager:
    def __init__(self, bot_username: str = "") -> None:
        self.bot_username = bot_username.strip().lstrip("@")

    def set_bot_username(self, username: str) -> None:
        self.bot_username = username.strip().lstrip("@")

    @staticmethod
    def make_payload(file_id: str) -> str:
        if not _FILE_ID_RE.fullmatch(file_id):
            raise ValueError("Invalid file ID")
        # Telegram start parameter: 1-64 chars; only A-Z, a-z, 0-9, _ and -.
        return f"f_{file_id}"

    def make_link(self, file_id: str) -> str:
        if not self.bot_username:
            raise RuntimeError("Bot username is not available yet")
        return f"https://t.me/{self.bot_username}?start={self.make_payload(file_id)}"

    @staticmethod
    def parse_payload(payload: str) -> str | None:
        if not isinstance(payload, str) or not payload.startswith("f_"):
            return None
        file_id = payload[2:]
        return file_id if _FILE_ID_RE.fullmatch(file_id) else None
