"""Admin-only storage-channel setup and validation helpers."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError

from firebase_manager import FirebaseManager

SLOTS = tuple(f"{side}{pair}" for pair in range(1, 6) for side in ("A", "B"))


class AdminManager:
    def __init__(self, firebase: FirebaseManager, admin_id: int) -> None:
        self.firebase = firebase
        self.admin_id = int(admin_id or 0)
        self.log = logging.getLogger("cloudstoringbot.admin")

    def is_admin(self, user_id: int | None) -> bool:
        return bool(self.admin_id and user_id and int(user_id) == self.admin_id)

    @staticmethod
    def slot_picker_keyboard() -> InlineKeyboardMarkup:
        rows = []
        for pair in range(1, 6):
            rows.append([
                InlineKeyboardButton(f"A{pair} · Storage A", callback_data=f"admin:assign:A{pair}"),
                InlineKeyboardButton(f"B{pair} · Storage B", callback_data=f"admin:assign:B{pair}"),
            ])
        rows.append([InlineKeyboardButton("✖ Cancel", callback_data="admin:assign-cancel")])
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def replace_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Replace channel", callback_data="admin:replace:yes"),
            InlineKeyboardButton("✖ Cancel", callback_data="admin:replace:no"),
        ]])

    async def panel(self) -> tuple[str, InlineKeyboardMarkup]:
        slots = await asyncio.to_thread(self.firebase.get_channel_slots) if self.firebase.enabled else {}
        lines = [
            "⚙️ STORAGE CHANNEL SETUP",
            "",
            "EASY SETUP:",
            "1. Tap ➕ Set A1 / Set B1 (or another slot) below.",
            "2. Forward any post from that Storage Channel to this bot.",
            "3. The bot verifies Admin permissions and saves the Channel ID to Firebase.",
            "",
            "CURRENT CHANNELS:",
        ]
        for pair in range(1, 6):
            parts = []
            for slot in (f"A{pair}", f"B{pair}"):
                info = slots.get(slot, {})
                channel_id = info.get("channel_id")
                title = info.get("title") or (str(channel_id) if channel_id else "Not set")
                parts.append(f"{slot}: {'✅ ' + title if channel_id else '❌ Not set'}")
            lines.append(" | ".join(parts))
        lines.extend([
            "",
            "If forwarding is disabled, send the Channel ID (-100...) to the bot.",
            "Only the configured Admin can change these settings.",
        ])
        rows = []
        for pair in range(1, 6):
            rows.append([
                InlineKeyboardButton(f"➕ Set A{pair}", callback_data=f"admin:setup-slot:A{pair}"),
                InlineKeyboardButton(f"➕ Set B{pair}", callback_data=f"admin:setup-slot:B{pair}"),
            ])
        rows.append([InlineKeyboardButton("🔍 Check all 10 channels", callback_data="admin:check")])
        keyboard = InlineKeyboardMarkup(rows)
        return "\n".join(lines), keyboard

    @staticmethod
    def forwarded_channel(message: Any) -> tuple[int, str, str] | None:
        """Extract the original channel from modern or legacy forwarded messages."""
        origin = getattr(message, "forward_origin", None)
        origin_type = getattr(origin, "type", None)
        origin_type = getattr(origin_type, "value", origin_type)
        if origin is not None and origin_type == "channel":
            chat = getattr(origin, "chat", None)
            if chat is not None and getattr(chat, "id", None) is not None:
                return int(chat.id), str(getattr(chat, "title", "") or "Private Channel"), str(getattr(chat, "username", "") or "")

        legacy_chat = getattr(message, "forward_from_chat", None)
        if legacy_chat is not None and getattr(legacy_chat, "type", None) == "channel":
            return int(legacy_chat.id), str(getattr(legacy_chat, "title", "") or "Private Channel"), str(getattr(legacy_chat, "username", "") or "")
        return None

    @staticmethod
    def numeric_channel_id(message: Any) -> int | None:
        text = getattr(message, "text", None)
        if not isinstance(text, str):
            return None
        value = text.strip()
        if value.startswith("-100") and value[1:].isdigit():
            try:
                return int(value)
            except ValueError:
                return None
        return None

    async def validate_channel(self, bot: Any, channel_id: int) -> tuple[int, str, str]:
        chat = await bot.get_chat(int(channel_id))
        if chat.type != "channel":
            raise ValueError("This is not a Telegram channel.")
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        if member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            raise ValueError("CloudStoringBot is not an administrator in this channel.")
        if member.status == ChatMemberStatus.ADMINISTRATOR:
            if not bool(getattr(member, "can_post_messages", False)):
                raise ValueError("Enable Post Messages permission for the bot.")
            if not bool(getattr(member, "can_delete_messages", False)):
                raise ValueError("Enable Delete Messages permission for the bot.")
        return int(chat.id), chat.title or "Private Channel", chat.username or ""

    async def check_all(self, bot: Any) -> list[tuple[str, bool, str]]:
        # Read one Firebase snapshot. This is the same canonical slot map used by
        # Many Files readiness checks, preventing contradictory setup reports.
        slots = await asyncio.to_thread(self.firebase.get_channel_slots) if self.firebase.enabled else {}
        results: list[tuple[str, bool, str]] = []
        for slot in SLOTS:
            channel_id = (slots.get(slot) or {}).get("channel_id")
            if channel_id is None:
                results.append((slot, False, "Not configured in Firebase"))
                continue
            try:
                verified_id, title, _ = await self.validate_channel(bot, int(channel_id))
                results.append((slot, True, f"{title}: Admin permissions OK ({verified_id})"))
            except (TelegramError, ValueError) as exc:
                results.append((slot, False, str(exc)[:120]))
        return results
