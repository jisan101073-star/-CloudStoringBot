"""Telegram Bot API dual-copy storage and retrieval operations."""
from __future__ import annotations

import logging
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from firebase_manager import FirebaseManager


def _retry_after_seconds(exc: Exception) -> float | None:
    """Return Telegram's flood-control wait (seconds) or None for other errors."""
    wait = getattr(exc, "retry_after", None)
    if wait is None:
        return None
    try:
        wait = wait.total_seconds()
    except AttributeError:
        pass
    try:
        return max(float(wait), 1.0)
    except (TypeError, ValueError):
        return 5.0


def _is_transient_network_error(exc: Exception) -> bool:
    # Exact class names: BadRequest also inherits NetworkError in python-telegram-bot.
    return type(exc).__name__ in {"NetworkError", "TimedOut"} or isinstance(exc, (asyncio.TimeoutError, ConnectionError))


_PERMANENT_COPY_MARKERS = (
    "can't be copied", "cannot be copied", "message to copy not found",
    "message_id_invalid", "message can't be forwarded",
)


def _is_permanent_copy_error(exc: Exception) -> bool:
    """True only when Telegram itself says this message can never be copied."""
    if type(exc).__name__ != "BadRequest":
        return False
    text = str(exc).lower()
    return any(marker in text for marker in _PERMANENT_COPY_MARKERS)


class StorageManager:
    def __init__(self, firebase: FirebaseManager, retry_seconds: int = 20) -> None:
        self.firebase = firebase
        self.retry_seconds = retry_seconds
        self.log = logging.getLogger("cloudstoringbot.storage")

    @staticmethod
    def _error_text(exc: Exception) -> str:
        return f"{type(exc).__name__}: {exc}"[:500]

    async def _copy_with_flood_wait(self, bot: Any, **kwargs: Any) -> Any:
        """copy_message that waits out Telegram flood control instead of failing."""
        for attempt in range(6):
            try:
                return await bot.copy_message(**kwargs)
            except Exception as exc:
                wait = _retry_after_seconds(exc)
                if wait is None or attempt == 5:
                    raise
                self.log.warning("Telegram flood control while storing; waiting %.0fs", wait)
                await asyncio.sleep(min(wait + 1, 120))
        raise RuntimeError("unreachable")

    async def process_upload(self, bot: Any, file_id: str) -> str:
        """Try only the two channels belonging to the batch's reserved pair."""
        if not await asyncio.to_thread(self.firebase.claim_upload, file_id):
            return "busy"
        item = await asyncio.to_thread(self.firebase.get_file, file_id)
        if not isinstance(item, dict):
            self.log.error("Queue refers to missing file record %s", file_id)
            return "missing"
        if item.get("status") in {"deleted", "deleting", "failed", "complete"}:
            return str(item.get("status"))

        pair = int(item.get("pair", 0))
        copies = item.get("copies") or {}
        batch = await asyncio.to_thread(self.firebase.get_batch, str(item.get("batch_id", ""))) or {}
        expected_a = int(item.get("channel_a_id") or copies.get("A", {}).get("channel_id") or 0)
        expected_b = int(item.get("channel_b_id") or copies.get("B", {}).get("channel_id") or 0)
        channel_a = int(copies.get("A", {}).get("channel_id") or expected_a)
        channel_b = int(copies.get("B", {}).get("channel_id") or expected_b)
        if pair not in (1, 2, 3, 4, 5) or not channel_a or not channel_b or channel_a == channel_b:
            await asyncio.to_thread(self.firebase.mark_item_failed, file_id, "Invalid or mismatched Storage Pair configuration")
            return "failed"
        if (expected_a and channel_a != expected_a) or (expected_b and channel_b != expected_b):
            await asyncio.to_thread(self.firebase.mark_item_failed, file_id, "Pair channel mapping integrity check failed")
            return "failed"
        if batch and (
            int(batch.get("pair") or 0) != pair
            or int(batch.get("channel_a_id") or 0) != channel_a
            or int(batch.get("channel_b_id") or 0) != channel_b
        ):
            await asyncio.to_thread(self.firebase.mark_item_failed, file_id, "File-to-batch Pair mapping integrity check failed")
            return "failed"

        source_chat_id = int(item["source_chat_id"])
        source_message_id = int(item["source_message_id"])
        for side, channel_id in (("A", channel_a), ("B", channel_b)):
            current = await asyncio.to_thread(self.firebase.get_file, file_id) or item
            copy_info = (current.get("copies") or {}).get(side) or {}
            if copy_info.get("message_id") and copy_info.get("verified"):
                continue
            try:
                result = await self._copy_with_flood_wait(
                    bot,
                    chat_id=channel_id,
                    from_chat_id=source_chat_id,
                    message_id=source_message_id,
                )
                message_id = int(result.message_id)
                if message_id <= 0:
                    raise RuntimeError("Telegram returned an unusable MessageId (0)")
                # Persist each successful side immediately, before attempting the other side.
                try:
                    await asyncio.to_thread(self.firebase.update_copy_success, file_id, side, message_id)
                except Exception:
                    self.log.exception("Firebase save failed after Telegram copy %s for %s", side, file_id)
                    try:
                        await bot.delete_message(chat_id=channel_id, message_id=message_id)
                    except Exception:
                        self.log.critical(
                            "Possible unindexed orphan copy: file=%s pair=%s side=%s channel=%s message=%s",
                            file_id, pair, side, channel_id, message_id,
                        )
                    raise
            except Exception as exc:
                if _is_permanent_copy_error(exc):
                    # Telegram's own rules say this message cannot be copied: do not retry forever.
                    reason = f"Telegram cannot copy this message: {self._error_text(exc)}"
                    self.log.warning("Permanent copy failure: file=%s error=%s", file_id, reason)
                    done = await asyncio.to_thread(self.firebase.get_file, file_id) or {}
                    for done_side, info in (done.get("copies") or {}).items():
                        if isinstance(info, dict) and info.get("message_id") and info.get("channel_id"):
                            try:
                                await bot.delete_message(chat_id=int(info["channel_id"]), message_id=int(info["message_id"]))
                            except Exception:
                                self.log.warning("Could not remove partial copy %s of %s", done_side, file_id)
                    await asyncio.to_thread(self.firebase.mark_item_failed, file_id, reason)
                    return "failed"
                self.log.warning(
                    "Copy failed: file=%s pair=%s side=%s channel=%s error=%s",
                    file_id, pair, side, channel_id, self._error_text(exc),
                )
                try:
                    await asyncio.to_thread(self.firebase.update_copy_error, file_id, side, self._error_text(exc))
                except Exception:
                    self.log.exception("Could not persist upload error for %s", file_id)
                # Preserve any successful side and keep retrying the missing side.
                # Even errors that look permanent may be caused by temporary channel/permission changes.
                latest = await asyncio.to_thread(self.firebase.get_file, file_id) or {}
                attempt_map = latest.get("attempts") or {}
                total_attempts = sum(int(attempt_map.get(key, 0) or 0) for key in ("A", "B"))
                delay = min(600, self.retry_seconds * (2 ** min(total_attempts, 5)))
                await asyncio.to_thread(self.firebase.schedule_upload_retry, file_id, delay)
                return "partial"

        latest = await asyncio.to_thread(self.firebase.get_file, file_id) or {}
        latest_copies = latest.get("copies") or {}
        if all(
            isinstance(latest_copies.get(side), dict)
            and latest_copies[side].get("message_id")
            and latest_copies[side].get("verified")
            for side in ("A", "B")
        ):
            await asyncio.to_thread(self.firebase.mark_item_complete, file_id)
            self.log.info("Dual-copy upload complete: %s (Pair %s)", file_id, pair)
            return "complete"

        await asyncio.to_thread(self.firebase.schedule_upload_retry, file_id, self.retry_seconds)
        return "partial"

    async def retrieve_to_user(self, bot: Any, file_id: str, user_chat_id: int) -> tuple[bool, str]:
        item = await asyncio.to_thread(self.firebase.get_file, file_id)
        if not isinstance(item, dict) or item.get("status") != "complete" or not item.get("link_active"):
            return False, "invalid"
        copies = item.get("copies") or {}
        # A is always tried first; B is only the fallback for the same Pair.
        for side in ("A", "B"):
            copy_info = copies.get(side) or {}
            channel_id = copy_info.get("channel_id")
            message_id = copy_info.get("message_id")
            if not channel_id or not message_id:
                continue
            attempt = 0
            while attempt < 8:
                attempt += 1
                try:
                    await bot.copy_message(
                        chat_id=user_chat_id,
                        from_chat_id=int(channel_id),
                        message_id=int(message_id),
                    )
                    if side == "B":
                        self.log.warning("Retrieval used Pair %s secondary copy for file %s", item.get("pair"), file_id)
                    return True, side
                except Exception as exc:
                    wait = _retry_after_seconds(exc)
                    if wait is not None:
                        # Telegram flood control: wait as long as Telegram asks, then retry the same copy.
                        self.log.warning("Telegram rate limit while delivering %s; waiting %.0fs", file_id, wait)
                        await asyncio.sleep(min(wait + 1, 60))
                        continue
                    if _is_transient_network_error(exc) and attempt < 4:
                        await asyncio.sleep(2 * attempt)
                        continue
                    self.log.warning(
                        "Retrieval copy unavailable: file=%s side=%s error=%s",
                        file_id, side, self._error_text(exc),
                    )
                    break
        return False, "unavailable"

    @staticmethod
    def _message_already_missing(exc: Exception) -> bool:
        message = str(exc).lower()
        return any(term in message for term in (
            "message to delete not found",
            "message_id_invalid",
            "message identifier is not specified",
        ))

    @staticmethod
    def _outside_telegram_delete_window(info: dict) -> bool:
        raw = info.get("verified_at")
        if not raw:
            return False
        try:
            created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) - created >= timedelta(hours=48)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _delete_window_error(exc: Exception) -> bool:
        message = str(exc).lower()
        return "48 hours" in message or "can't be deleted for everyone" in message or "cannot be deleted after" in message

    async def delete_copy(self, bot: Any, file_id: str, side: str) -> bool:
        item = await asyncio.to_thread(self.firebase.get_file, file_id)
        if not isinstance(item, dict):
            return True
        info = (item.get("copies") or {}).get(side.upper()) or {}
        if info.get("delete_status") == "deleted":
            return True
        if info.get("delete_status") == "blocked":
            return False
        channel_id, message_id = info.get("channel_id"), info.get("message_id")
        if not channel_id or not message_id:
            await asyncio.to_thread(self.firebase.mark_delete_side_done, file_id, side)
            return True
        if self._outside_telegram_delete_window(info):
            await asyncio.to_thread(
                self.firebase.mark_delete_side_blocked,
                file_id,
                side,
                "Telegram Bot API deleteMessage only permits deletion within 48 hours; manual channel deletion is required.",
            )
            return False
        try:
            await bot.delete_message(chat_id=int(channel_id), message_id=int(message_id))
            await asyncio.to_thread(self.firebase.mark_delete_side_done, file_id, side)
            return True
        except Exception as exc:
            if self._message_already_missing(exc):
                await asyncio.to_thread(self.firebase.mark_delete_side_done, file_id, side)
                return True
            if self._delete_window_error(exc):
                await asyncio.to_thread(self.firebase.mark_delete_side_blocked, file_id, side, self._error_text(exc))
                return False
            self.log.warning("Delete failed: file=%s side=%s error=%s", file_id, side, self._error_text(exc))
            return False
