"""Admin-only storage-channel configuration helpers."""
from __future__ import annotations

import logging
import asyncio
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError

from firebase_manager import FirebaseManager


SLOTS = ("A1", "A2", "A3", "A4", "A5", "B1", "B2", "B3", "B4", "B5")


class AdminManager:
    def __init__(self, firebase: FirebaseManager, admin_id: int) -> None:
        self.firebase = firebase
        self.admin_id = int(admin_id or 0)
        self.log = logging.getLogger("cloudstoringbot.admin")

    def is_admin(self, user_id: int | None) -> bool:
        return bool(self.admin_id and user_id and int(user_id) == self.admin_id)

    async def panel(self, bot: Any) -> tuple[str, InlineKeyboardMarkup]:
        configs = await asyncio.to_thread(self.firebase.get_all_pair_configs) if self.firebase.enabled else {}
        lines = ["⚙️ STORAGE ADMIN PANEL", "", "Select a channel slot to configure it.",
                 "Forward a post from that Channel, or send its numeric Channel ID (-100...).", ""]
        rows = []
        for pair in range(1, 6):
            cfg = configs.get(str(pair), {}) if isinstance(configs, dict) else {}
            a_ok = bool(isinstance(cfg, dict) and cfg.get("channel_a"))
            b_ok = bool(isinstance(cfg, dict) and cfg.get("channel_b"))
            lines.append(f"Pair {pair}: A{'✅' if a_ok else '—'}  +  B{'✅' if b_ok else '—'}")
            rows.append([
                InlineKeyboardButton(f"{'✅' if a_ok else '➕'} A{pair}", callback_data=f"admin:slot:A{pair}"),
                InlineKeyboardButton(f"{'✅' if b_ok else '➕'} B{pair}", callback_data=f"admin:slot:B{pair}"),
            ])
        rows.append([InlineKeyboardButton("🔍 Check all 10 channels", callback_data="admin:check")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def validate_channel(self, bot: Any, channel_id: int) -> tuple[int, str, str]:
        chat = await bot.get_chat(int(channel_id))
        if chat.type != "channel":
            raise ValueError("This ID is not a Telegram channel.")
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        if member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            raise ValueError("CloudStoringBot is not an administrator in this channel.")
        if member.status == ChatMemberStatus.ADMINISTRATOR:
            can_post = bool(getattr(member, "can_post_messages", False))
            can_delete = bool(getattr(member, "can_delete_messages", False))
            if not can_post:
                raise ValueError("The bot needs the Post Messages permission.")
            if not can_delete:
                raise ValueError("The bot needs the Delete Messages permission.")
        return int(chat.id), chat.title or "Private Channel", chat.username or ""

    async def check_all(self, bot: Any) -> list[tuple[str, bool, str]]:
        results: list[tuple[str, bool, str]] = []
        for slot in SLOTS:
            pair = int(slot[1])
            cfg = await asyncio.to_thread(self.firebase.get_pair_config, pair) or {}
            key = "channel_a" if slot.startswith("A") else "channel_b"
            channel_id = cfg.get(key)
            if not channel_id:
                results.append((slot, False, "Not configured"))
                continue
            try:
                await self.validate_channel(bot, int(channel_id))
                results.append((slot, True, "Admin permissions OK"))
            except (TelegramError, ValueError) as exc:
                results.append((slot, False, str(exc)[:120]))
        return results
