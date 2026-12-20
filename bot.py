"""CloudStoringBot - Batch-based dual-channel storage (official Telegram Bot API only)."""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from admin_manager import AdminManager
from config import settings
from firebase_manager import FirebaseManager
from health_server import start_health_server
from link_manager import LinkManager
from queue_manager import QueueManager
from storage_manager import StorageManager

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=getattr(logging, settings.log_level, logging.INFO),
)
logger = logging.getLogger("cloudstoringbot")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

firebase = FirebaseManager(settings.firebase_database_url, settings.firebase_service_account_json)
admin = AdminManager(firebase, settings.admin_id)
storage = StorageManager(firebase, settings.upload_retry_seconds)
links = LinkManager(settings.bot_username)

WELCOME_MESSAGE = (
    "🗂 𝐒𝐡𝐚𝐫𝐞 𝐚𝐧𝐲 𝐟𝐢𝐥𝐞𝐬.\n\n"
    "<blockquote>"
    "1️⃣ 𝐓𝐚𝐩 📁 𝐌𝐚𝐧𝐲 𝐅𝐢𝐥𝐞𝐬\n"
    "2️⃣ 𝐒𝐞𝐧𝐝 𝐲𝐨𝐮𝐫 𝐯𝐢𝐝𝐞𝐨𝐬, 𝐩𝐡𝐨𝐭𝐨𝐬 𝐨𝐫 𝐝𝐨𝐜𝐮𝐦𝐞𝐧𝐭𝐬\n"
    "3️⃣ 𝐓𝐚𝐩 ✅ 𝐌𝐚𝐤𝐞 𝐦𝐲 𝐥𝐢𝐧𝐤"
    "</blockquote>\n"
    "𝐎𝐧𝐞 𝐛𝐚𝐭𝐜𝐡. 𝐎𝐧𝐞 𝐥𝐢𝐧𝐤.\n"
    "𝐀𝐧𝐲𝐨𝐧𝐞 𝐰𝐡𝐨 𝐭𝐚𝐩𝐬 𝐢𝐭 𝐠𝐞𝐭𝐬 𝐞𝐯𝐞𝐫𝐲 𝐟𝐢𝐥𝐞."
)
COMING_SOON_MESSAGE = "🚧 This feature is coming soon."
JOIN_REQUIRED_MESSAGE = (
    "📢 CHANNEL JOIN REQUIRED\n\n"
    "Join our official updates channel, then return and tap ✅ I've Joined."
)
HELP_MESSAGE = (
    "🛟 CLOUDSTORINGBOT HELP\n\n"
    "1. Tap 📁 Many Files.\n"
    "2. Send up to 200 videos, photos, documents, audio, text or other copyable messages.\n"
    "3. All items in one batch use the same A/B Storage Pair.\n"
    "4. Tap ✅ Make my link when finished. The whole batch gets ONE link; opening it sends every file of that batch.\n"
    "5. Your links are available in 🔗 My Links. Delete a batch there to invalidate its link and remove all its files from both channels.\n\n"
    f"Support: {settings.admin_username}"
)


def main_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton("🔗 My Links"), KeyboardButton("📁 Many Files")],
        [KeyboardButton("🤖 Clone Bots"), KeyboardButton("ℹ️ Help")],
        [KeyboardButton("⚙️ Default Settings")],
    ]
    if admin.is_admin(user_id):
        rows.append([KeyboardButton("⚙️ Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True,
                               input_field_placeholder="Choose Many Files or send your content...")


def batch_keyboard(batch_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Make my link", callback_data=f"batch:make:{batch_id}")],
        [InlineKeyboardButton("✖ Cancel", callback_data=f"batch:cancel:{batch_id}")],
    ])


MAKE_LINK_TEXT = "Make my link when you're done."
BANNER_PATH = Path(__file__).resolve().parent / "assets" / "many_files_banner.png"
_banner_file_id: str | None = None


def _bold(text: str) -> str:
    """Telegram-safe mathematical bold letters (digits and punctuation stay plain)."""
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(0x1D400 + ord(ch) - ord("A")))
        elif "a" <= ch <= "z":
            out.append(chr(0x1D41A + ord(ch) - ord("a")))
        else:
            out.append(ch)
    return "".join(out)


def many_files_caption(count: int) -> str:
    return (
        f"📦 {_bold('MANY FILES')}\n\n"
        f"<blockquote>1️⃣ {_bold('Send your files, one by one or all at once.')}\n\n"
        f"{_bold('Files so far')}: {int(count)}</blockquote>\n"
        f"2️⃣ {_bold('Tap')} ✅ {_bold(MAKE_LINK_TEXT)}"
    )


async def _send_many_files_prompt(message: Any, batch_id: str) -> Any:
    """Send the Many Files banner + caption (falls back to plain text if the image fails)."""
    global _banner_file_id
    caption, keyboard = many_files_caption(0), batch_keyboard(batch_id)
    try:
        if _banner_file_id:
            return await message.reply_photo(photo=_banner_file_id, caption=caption,
                                             parse_mode=ParseMode.HTML, reply_markup=keyboard)
        if BANNER_PATH.exists():
            with BANNER_PATH.open("rb") as handle:
                sent = await message.reply_photo(photo=handle, caption=caption,
                                                 parse_mode=ParseMode.HTML, reply_markup=keyboard)
            if sent.photo:
                _banner_file_id = sent.photo[-1].file_id
            return sent
    except TelegramError:
        logger.exception("Could not send the Many Files banner; falling back to text")
        _banner_file_id = None
    return await message.reply_text(caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)


class PromptUpdater:
    """Keeps the 'Files so far' counter exact without hitting Telegram edit limits."""

    def __init__(self) -> None:
        self._ids: dict[str, tuple[int, int]] = {}
        self._latest: dict[str, int] = {}
        self._shown: dict[str, int] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def set_ids(self, batch_id: str, chat_id: int, message_id: int) -> None:
        self._ids[batch_id] = (int(chat_id), int(message_id))
        self._shown[batch_id] = 0

    def schedule(self, batch_id: str, count: int) -> None:
        self._latest[batch_id] = int(count)
        task = self._tasks.get(batch_id)
        if task is None or task.done():
            self._tasks[batch_id] = asyncio.create_task(self._run(batch_id))

    def stop(self, batch_id: str) -> None:
        task = self._tasks.pop(batch_id, None)
        if task and not task.done():
            task.cancel()
        for store in (self._latest, self._shown, self._ids):
            store.pop(batch_id, None)

    async def _run(self, batch_id: str) -> None:
        try:
            for _ in range(80):
                await asyncio.sleep(1.0)
                count = self._latest.get(batch_id)
                if count is None or count == self._shown.get(batch_id):
                    return
                if await self._edit(batch_id, count):
                    self._shown[batch_id] = count
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Counter update task failed for batch %s", batch_id)

    async def _edit(self, batch_id: str, count: int) -> bool:
        ids = self._ids.get(batch_id)
        if ids is None:
            batch = await _db(firebase.get_batch, batch_id)
            if not batch or not batch.get("prompt_chat_id") or not batch.get("prompt_message_id"):
                return True
            ids = (int(batch["prompt_chat_id"]), int(batch["prompt_message_id"]))
            self._ids[batch_id] = ids
        bot = queue_manager._bot
        caption, keyboard = many_files_caption(count), batch_keyboard(batch_id)
        try:
            try:
                await bot.edit_message_caption(chat_id=ids[0], message_id=ids[1], caption=caption,
                                               parse_mode=ParseMode.HTML, reply_markup=keyboard)
            except BadRequest as exc:
                if "no caption" in str(exc).lower():
                    await bot.edit_message_text(chat_id=ids[0], message_id=ids[1], text=caption,
                                                parse_mode=ParseMode.HTML, reply_markup=keyboard)
                else:
                    raise
            return True
        except BadRequest as exc:
            return "not modified" in str(exc).lower()
        except TelegramError as exc:
            wait = getattr(exc, "retry_after", None)
            if wait is not None:
                try:
                    wait = wait.total_seconds()
                except AttributeError:
                    pass
                await asyncio.sleep(min(float(wait) + 1, 30))
            else:
                logger.debug("Counter update will retry: %s", type(exc).__name__)
            return False


prompt_updater = PromptUpdater()


async def _edit_query_message(query: Any, text: str) -> None:
    """Edit a callback message whether it is a photo (caption) or plain text."""
    try:
        if getattr(query.message, "photo", None):
            await query.edit_message_caption(caption=text)
        else:
            await query.edit_message_text(text)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


def _file_details(message: Any) -> tuple[str, str, str | None]:
    """Return safe display name, media type and Telegram file_unique_id if present."""
    candidates = (
        ("video", "video"), ("document", "document"), ("audio", "audio"),
        ("voice", "voice"), ("animation", "animation"), ("video_note", "video note"),
        ("sticker", "sticker"), ("contact", "contact"), ("location", "location"),
        ("venue", "venue"), ("poll", "poll"), ("dice", "dice"),
    )
    for attr, kind in candidates:
        obj = getattr(message, attr, None)
        if obj:
            name = getattr(obj, "file_name", None) or kind.replace("_", " ").title()
            unique = getattr(obj, "file_unique_id", None)
            return str(name)[:256], kind, unique
    photos = getattr(message, "photo", None)
    if photos:
        photo = photos[-1]
        return "Photo", "photo", getattr(photo, "file_unique_id", None)
    if getattr(message, "text", None) is not None:
        plain = message.text.strip().replace("\n", " ")
        return (plain[:80] or "Text message"), "text", None
    if getattr(message, "caption", None) is not None:
        caption = message.caption.strip().replace("\n", " ")
        return (caption[:80] or "Captioned message"), "caption", None
    return "Message", "message", None


def _has_copyable_content(message: Any) -> bool:
    if getattr(message, "text", None) is not None or getattr(message, "caption", None) is not None:
        return True
    names = (
        "photo", "video", "document", "audio", "voice", "animation", "video_note",
        "sticker", "contact", "location", "venue", "poll", "dice", "game",
    )
    return any(getattr(message, name, None) for name in names)


def _friendly_date(value: str | None) -> str:
    if not value:
        return "Unknown"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y, %I:%M %p UTC")
    except Exception:
        return value


async def _db(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _save_storage_slot_verified(slot: str, channel_id: int, title: str, username: str) -> None:
    """Save a channel slot and trust the Firebase manager's direct read-back verification.

    save_channel_slot() writes the exact pair node, reads that same node back,
    verifies the channel ID and metadata, and returns a verified result. Doing
    a second full storage_pairs read here was redundant and could produce a
    false-negative setup error even after the direct write verification passed.
    """
    result = await _db(firebase.save_channel_slot, slot, channel_id, title, username)
    expected_slot = str(slot).strip().upper()
    try:
        confirmed_id = int(result.get("channel_id")) if isinstance(result, dict) else None
    except (TypeError, ValueError):
        confirmed_id = None

    if (
        not isinstance(result, dict)
        or result.get("verified") is not True
        or result.get("slot") != expected_slot
        or confirmed_id != int(channel_id)
    ):
        raise RuntimeError(
            f"Firebase did not confirm {expected_slot}. "
            f"Expected Channel ID {int(channel_id)}; please check Firebase logs."
        )


async def check_news_membership(app: Application, user_id: int) -> bool | None:
    try:
        chat_id = app.bot_data.get("news_channel_id", settings.news_channel)
        member = await app.bot.get_chat_member(chat_id, user_id)
        if member.status in {ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            return True
        if member.status == ChatMemberStatus.RESTRICTED:
            return bool(getattr(member, "is_member", False))
        return False
    except (BadRequest, Forbidden, NetworkError, TelegramError) as exc:
        logger.warning("News membership check failed: %s", type(exc).__name__)
        return None


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if user is None or message is None:
        return
    if firebase.enabled:
        try:
            await _db(firebase.save_user, user)
        except Exception:
            logger.exception("Could not save user profile")
    payload = context.args[0] if context.args else ""
    batch_link_id = LinkManager.parse_batch_payload(payload)
    if batch_link_id:
        await deliver_batch(message, context, batch_link_id)
        return
    file_id = LinkManager.parse_payload(payload)  # older single-file links
    if file_id:
        await deliver_file(message, context, file_id)
        return
    await message.reply_text(WELCOME_MESSAGE, reply_markup=main_keyboard(user.id), parse_mode=ParseMode.HTML)


async def deliver_file(message: Any, context: ContextTypes.DEFAULT_TYPE, file_id: str) -> None:
    if not firebase.enabled:
        await message.reply_text("⚠️ This file link is temporarily unavailable. Please try again later.")
        return
    try:
        success, side = await storage.retrieve_to_user(context.bot, file_id, message.chat_id)
        if not success:
            await message.reply_text(
                "❌ This file link is invalid, deleted, or both storage copies are currently unavailable."
            )
    except Exception:
        logger.exception("File delivery failed: %s", file_id)
        await message.reply_text("⚠️ The file could not be delivered right now. Please try again later.")


async def _send_batch_files(bot: Any, chat_id: int, items: list[dict]) -> tuple[int, int]:
    """Send every file; items that fail are retried in later rounds so none is silently skipped."""
    sent = 0
    remaining = list(items)
    for round_no in range(3):
        still_failed: list[dict] = []
        for item in remaining:
            try:
                ok, _side = await storage.retrieve_to_user(bot, str(item["file_id"]), chat_id)
            except Exception:
                logger.exception("Batch delivery item failed: %s", item.get("file_id"))
                ok = False
            if ok:
                sent += 1
            else:
                still_failed.append(item)
            await asyncio.sleep(0.5)  # stay well under Telegram's per-chat send limit
        remaining = still_failed
        if not remaining:
            break
        await asyncio.sleep(5 * (round_no + 1))
    return sent, len(remaining)


async def deliver_batch(message: Any, context: ContextTypes.DEFAULT_TYPE, batch_id: str) -> None:
    if not firebase.enabled:
        await message.reply_text("⚠️ This link is temporarily unavailable. Please try again later.")
        return
    try:
        items = await _db(firebase.get_batch_deliverables, batch_id)
    except Exception:
        logger.exception("Batch link lookup failed: %s", batch_id)
        await message.reply_text("⚠️ The files could not be delivered right now. Please try again later.")
        return
    if not items:
        await message.reply_text("❌ This link is invalid or deleted.")
        return
    chat_id = message.chat_id
    bot = context.bot
    await message.reply_text(f"📦 Sending {len(items)} file(s)…")

    async def run() -> None:
        sent, failed = await _send_batch_files(bot, chat_id, items)
        text = f"✅ Done. {sent} file(s) sent."
        if failed:
            text = f"⚠️ {sent} file(s) sent, {failed} could not be delivered because both storage copies were unavailable."
        try:
            await bot.send_message(chat_id=chat_id, text=text)
        except TelegramError:
            logger.warning("Could not send delivery summary to %s", chat_id)

    # Run in the background so a big batch does not block other users' updates.
    context.application.create_task(run())


async def many_files(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if user is None or message is None:
        return
    # The news-channel check is intentionally performed only from the Many Files action.
    joined = await check_news_membership(context.application, user.id)
    if joined is False:
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📢 Join Channel", url=settings.news_channel_url)],
            [InlineKeyboardButton("✅ I've Joined", callback_data="subscription:check")],
        ])
        await message.reply_text(JOIN_REQUIRED_MESSAGE, reply_markup=keyboard)
        return
    if joined is None:
        await message.reply_text("⚠️ I couldn't verify your channel membership. Please try again.")
        return
    if not firebase.enabled:
        await message.reply_text("⚠️ Storage is unavailable because Firebase is not configured.")
        return
    try:
        ready, missing = await _db(firebase.all_pairs_ready)
    except Exception:
        logger.exception("Could not load Storage Pair configuration")
        await message.reply_text("⚠️ Storage configuration could not be loaded. Please contact the Admin.")
        return
    if not ready:
        await message.reply_text(
            "⚠️ Storage channels are not fully configured yet. Missing: " + ", ".join(missing)
            + "\nThe Admin must configure all 10 channels first."
        )
        return

    batch_id = uuid.uuid4().hex
    try:
        old_batch, new_batch = await _db(firebase.create_batch, user.id, batch_id)
        if old_batch and old_batch.get("file_count", 0):
            await queue_manager.finalize_batch(str(old_batch["batch_id"]))
        prompt = await _send_many_files_prompt(message, batch_id)
        prompt_updater.set_ids(batch_id, prompt.chat_id, prompt.message_id)
        await _db(firebase.set_batch_prompt, batch_id, prompt.chat_id, prompt.message_id)
    except Exception:
        logger.exception("Could not create a new upload batch for user %s", user.id)
        await message.reply_text("⚠️ I couldn't start a storage batch. Please try again.")


async def subscription_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer("Checking membership…")
    joined = await check_news_membership(context.application, query.from_user.id)
    if joined is True:
        await query.message.edit_text("✅ Membership verified. Return to the menu and tap 📁 Many Files.")
    elif joined is False:
        await query.message.edit_text(JOIN_REQUIRED_MESSAGE, reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📢 Join Channel", url=settings.news_channel_url)],
            [InlineKeyboardButton("✅ I've Joined", callback_data="subscription:check")],
        ]))
    else:
        await query.message.edit_text("⚠️ Membership check failed. Please try again shortly.")


def _names_preview(names: list[str], limit: int = 3) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" +{len(names) - limit} more" if len(names) > limit else "")


async def _notify_batch_complete(bot: Any, batch_id: str) -> None:
    batch = await _db(firebase.get_batch, batch_id)
    if not batch:
        return
    items = await _db(firebase.get_batch_items, batch_id)
    owner_id = int(batch["owner_id"])
    complete = [item for item in items if item.get("status") == "complete" and item.get("link_active")]
    failed = [item for item in items if item.get("status") == "failed"]
    pending = [item for item in items if item.get("status") in {"pending", "partial", "copying"}]
    if not complete:
        await bot.send_message(
            chat_id=owner_id,
            text=f"⚠️ BATCH FINISHED, BUT NO FILE WAS STORED\n⚠️ Failed items: {len(failed)}",
            reply_markup=main_keyboard(owner_id),
        )
        return
    link = links.make_batch_link(batch_id)
    text = (
        "✅ YOUR BATCH LINK IS READY\n\n"
        f"📁 Files: {len(complete)}\n"
        f"🗂 {_names_preview([str(x.get('file_name', 'File')) for x in complete])}\n"
        f"📦 Pair: {batch.get('pair') or 'Not assigned'}\n"
        + (f"⚠️ Telegram could not copy {len(failed)} item(s) (not in the link): "
           f"{_names_preview([str(x.get('file_name', 'File')) for x in failed])}\n" if failed else "")
        + (f"🕓 Still pending: {len(pending)}\n" if pending else "")
        + f"\n🔗 {link}\n\n"
        "Opening this one link sends all files of this batch. Manage it in 🔗 My Links."
    )
    await bot.send_message(chat_id=owner_id, text=text, reply_markup=main_keyboard(owner_id), disable_web_page_preview=True)


queue_manager = QueueManager(
    firebase, storage, retry_seconds=settings.upload_retry_seconds,
    on_batch_complete=_notify_batch_complete,
)


async def handle_incoming_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if message is None or user is None or message.chat.type != "private":
        return

    # Admin channel setup input is handled before normal user uploads.
    pending_slot = context.user_data.get("pending_channel_slot") if admin.is_admin(user.id) else None
    if pending_slot:
        await handle_admin_channel_input(update, context, pending_slot)
        return

    # Admin can simply forward a Storage Channel post; no need to choose a slot first.
    if admin.is_admin(user.id) and await handle_admin_channel_candidate(update, context):
        return

    if not _has_copyable_content(message):
        await message.reply_text("Please send a copyable message/file after tapping 📁 Many Files.")
        return
    if not firebase.enabled:
        await message.reply_text("⚠️ Storage is temporarily unavailable. Firebase is not configured.")
        return
    try:
        batch = await _db(firebase.get_active_batch, user.id)
    except Exception:
        logger.exception("Could not read active batch for user %s", user.id)
        await message.reply_text("⚠️ I couldn't read your active batch. Please tap Many Files again.")
        return
    if not batch:
        await message.reply_text("First tap 📁 Many Files to start a new Batch.", reply_markup=main_keyboard(user.id))
        return

    file_name, media_type, unique_file_id = _file_details(message)
    file_id = uuid.uuid4().hex[:24]
    batch_id = str(batch["batch_id"])
    result = None
    for attempt in range(3):
        try:
            result = await _db(
                firebase.register_item,
                file_id=file_id,
                batch_id=batch_id,
                owner_id=user.id,
                source_chat_id=message.chat_id,
                source_message_id=message.message_id,
                file_name=file_name,
                media_type=media_type,
                unique_file_id=unique_file_id,
                update_id=update.update_id,
            )
            break
        except Exception:
            # The Firebase write is atomic, so retrying with the same ids is safe.
            logger.exception("Could not register incoming content (attempt %s/3)", attempt + 1)
            await asyncio.sleep(1 + attempt)
    if result is None:
        await message.reply_text("⚠️ This item was NOT saved. Please send it again.")
        return

    if not result.get("ok"):
        reason = result.get("reason")
        if reason == "duplicate_update":
            # Telegram re-delivered an update we already handled: make sure it is queued, stay silent.
            if result.get("existing_file_id"):
                await queue_manager.enqueue(str(result["existing_file_id"]))
            current = await _db(firebase.get_batch, batch_id) or {}
            prompt_updater.schedule(batch_id, int(current.get("file_count", 0)))
        elif reason == "limit_reached":
            await message.reply_text("⚠️ This Batch already has 200 items. It is closed; tap Many Files to start the next Batch.")
        elif reason == "no_active_batch":
            await message.reply_text("Your Batch is closed. Tap 📁 Many Files to start another one.")
        else:
            await message.reply_text("⚠️ This item was NOT saved. Please send it again.")
        return

    await queue_manager.enqueue(result["file_id"])
    count = int(result["count"])
    prompt_updater.schedule(batch_id, count)
    if result.get("auto_finalized"):
        await message.reply_text("✅ This Batch reached the 200-item limit and is now closed. Its link will appear in My Links.")
        await queue_manager.finalize_batch(batch_id)


async def batch_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or not query.data:
        return
    parts = query.data.split(":", 2)
    if len(parts) != 3:
        await query.answer("Invalid action", show_alert=True)
        return
    action, batch_id = parts[1], parts[2]
    batch = await _db(firebase.get_batch, batch_id)
    if not batch or int(batch.get("owner_id", 0)) != query.from_user.id:
        await query.answer("Batch not found", show_alert=True)
        return
    try:
        closed = await _db(firebase.finalize_batch, query.from_user.id, batch_id)
        if not closed:
            await query.answer("Batch not found", show_alert=True)
            return
        prompt_updater.stop(batch_id)
        await query.answer("Finalizing batch…")
        await queue_manager.finalize_batch(batch_id)
        updated = await _db(firebase.get_batch, batch_id) or closed
        items = await _db(firebase.get_batch_items, batch_id)
        complete_count = sum(1 for item in items if item.get("status") == "complete" and item.get("link_active"))
        pending_count = sum(1 for item in items if item.get("status") in {"pending", "partial", "copying"})
        if action == "cancel":
            prefix = "Session stopped. Files already received are being kept and processed safely."
        else:
            prefix = "Your Batch has been closed."
        if updated.get("status") in {"completed", "completed_with_errors", "completed_empty"}:
            suffix = f"\nFiles stored: {complete_count}. Your batch link is in My Links."
        else:
            suffix = f"\nFiles verified so far: {complete_count}. Pending items: {pending_count}. Remaining items will be retried automatically."
        await _edit_query_message(query, prefix + suffix)
    except Exception:
        logger.exception("Batch finalize failed for %s", batch_id)
        await query.answer("Could not finalize right now. Try again.", show_alert=True)


async def my_links(update: Update, context: ContextTypes.DEFAULT_TYPE, offset: int = 0) -> None:
    user, message = update.effective_user, update.effective_message
    if user is None or message is None:
        return
    if not firebase.enabled:
        await message.reply_text("My Links is unavailable because Firebase is not configured.")
        return
    try:
        batches, total = await _db(firebase.list_user_batches, user.id, 8, offset)
        pending = await _db(firebase.count_user_pending, user.id)
        active_batch = await _db(firebase.get_active_batch, user.id)
        current_batch_count = int(active_batch.get("file_count", 0)) if active_batch else 0
        if not batches and offset == 0:
            await message.reply_text(
                f"🔗 MY LINKS\n\nNo active links yet.\nPending uploads: {pending}\n"
                + (f"Unfinalized Batch: {current_batch_count} item(s). Tap Make my link in its prompt when finished." if active_batch else ""),
                reply_markup=main_keyboard(user.id),
            )
            return
        await message.reply_text(
            f"🔗 MY LINKS\nPage {offset // 8 + 1} · {total} link(s) · Pending uploads: {pending}"
            + (f" · Unfinalized batch: {current_batch_count}" if active_batch else ""),
            reply_markup=main_keyboard(user.id),
        )
        for row in batches:
            link = links.make_batch_link(row["batch_id"])
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🗑 Delete Link & Files", callback_data=f"bdel:ask:{row['batch_id']}")
            ]])
            await message.reply_text(
                f"📁 {row['file_count']} file(s)\n"
                f"🗂 {_names_preview(row['names'])}\n"
                f"📦 Pair: {row.get('pair')} (A{row.get('pair')} + B{row.get('pair')})\n"
                f"📅 {_friendly_date(row.get('created_at'))}\n"
                f"🔗 {link}",
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )
        nav = []
        if offset > 0:
            nav.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"links:page:{max(0, offset - 8)}"))
        if offset + 8 < total:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"links:page:{offset + 8}"))
        if nav:
            await message.reply_text("Link pages:", reply_markup=InlineKeyboardMarkup([nav]))
    except Exception:
        logger.exception("My Links failed for user %s", user.id)
        await message.reply_text("Couldn't load your links right now. Please try again.")


async def links_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()
    try:
        offset = max(0, int(query.data.rsplit(":", 1)[1]))
    except ValueError:
        return

    class MessageProxy:
        chat_id = query.message.chat_id

        async def reply_text(self, *args, **kwargs):
            return await context.bot.send_message(chat_id=self.chat_id, text=args[0], **kwargs)

    class UpdateProxy:
        effective_user = query.from_user
        effective_message = MessageProxy()

    await my_links(UpdateProxy(), context, offset)


async def delete_file_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    file_id = query.data.split(":", 2)[2]
    try:
        item = await _db(firebase.begin_delete, file_id, query.from_user.id)
        if not item:
            await query.answer("File not found or not owned by you.", show_alert=True)
            return
        await query.answer("Link disabled. Deleting both copies…")
        failures = []
        for side in ("A", "B"):
            ok = await storage.delete_copy(context.bot, file_id, side)
            if not ok:
                failures.append(side)
        if failures:
            await _db(
                firebase.schedule_delete_retry,
                file_id,
                settings.delete_retry_seconds,
                "Delete pending for side(s): " + ",".join(failures),
            )
            latest = await _db(firebase.get_file, file_id) or {}
            blocked = [side for side in failures if (latest.get("copies", {}).get(side, {}) or {}).get("delete_status") == "blocked"]
            if blocked:
                await query.edit_message_text(
                    "🕓 Share link is already invalid. Telegram Bot API cannot delete Storage Message(s) older than 48 hours. "
                    "Blocked side(s): " + ", ".join(blocked) + ". Those old copies must be removed manually from their Storage Channel; other failed deletions remain queued for retry."
                )
            else:
                await query.edit_message_text("🕓 Share link is already invalid. One or both copies could not be deleted yet; automatic retry is queued.")
        else:
            await _db(firebase.finish_delete, file_id)
            await query.edit_message_text("🗑 File deleted from both Storage Channels. Its share link is permanently invalid.")
    except Exception:
        logger.exception("Delete action failed for %s", file_id)
        await query.answer("Delete could not be completed. The link remains disabled if deletion started.", show_alert=True)


async def delete_batch_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    parts = query.data.split(":", 2)
    if len(parts) != 3:
        await query.answer("Invalid action", show_alert=True)
        return
    action, batch_id = parts[1], parts[2]
    if action == "no":
        await query.answer("Cancelled")
        await query.edit_message_text("Delete cancelled. Your link is still active.")
        return
    if action == "ask":
        await query.answer()
        await query.edit_message_text(
            "🗑 Delete this link and ALL its files from both Storage Channels?\nThis cannot be undone.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Yes, delete", callback_data=f"bdel:yes:{batch_id}"),
                InlineKeyboardButton("✖ Cancel", callback_data=f"bdel:no:{batch_id}"),
            ]]),
        )
        return
    if action != "yes":
        await query.answer("Invalid action", show_alert=True)
        return
    try:
        file_ids = await _db(firebase.begin_delete_batch, batch_id, query.from_user.id)
        if file_ids is None:
            await query.answer("Link not found or not owned by you.", show_alert=True)
            return
        await query.answer("Link disabled. Deleting files…")
        pending_files = 0
        blocked_files = 0
        for file_id in file_ids:
            item = await _db(firebase.begin_delete, file_id, query.from_user.id)
            if not item:
                continue
            failures = []
            for side in ("A", "B"):
                if not await storage.delete_copy(context.bot, file_id, side):
                    failures.append(side)
            if failures:
                await _db(firebase.schedule_delete_retry, file_id, settings.delete_retry_seconds,
                          "Delete pending for side(s): " + ",".join(failures))
                latest = await _db(firebase.get_file, file_id) or {}
                if any((latest.get("copies", {}).get(side, {}) or {}).get("delete_status") == "blocked" for side in failures):
                    blocked_files += 1
                else:
                    pending_files += 1
            else:
                await _db(firebase.finish_delete, file_id)
            await asyncio.sleep(0.05)
        if blocked_files:
            text = (f"🕓 The link is already invalid. {blocked_files} file(s) are older than 48 hours, and the Telegram Bot API "
                    "cannot delete those from the Storage Channels; remove them manually there."
                    + (f" {pending_files} other file(s) will be retried automatically." if pending_files else ""))
        elif pending_files:
            text = f"🕓 The link is already invalid. {pending_files} file(s) could not be deleted yet; automatic retry is queued."
        else:
            text = "🗑 The link and all its files were deleted from both Storage Channels."
        await query.edit_message_text(text)
    except Exception:
        logger.exception("Batch delete failed for %s", batch_id)
        await query.answer("Delete could not be completed. The link stays disabled if deletion started.", show_alert=True)


async def help_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_MESSAGE, reply_markup=main_keyboard(update.effective_user.id))


async def coming_soon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Clone Bots and Default Settings are menu placeholders for now."""
    await update.effective_message.reply_text(COMING_SOON_MESSAGE, reply_markup=main_keyboard(update.effective_user.id))


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None or not admin.is_admin(user.id):
        return
    if not firebase.enabled:
        await update.effective_message.reply_text("Firebase is not configured; channel settings cannot be saved.")
        return
    text, keyboard = await admin.panel()
    await update.effective_message.reply_text(text, reply_markup=keyboard)


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    if not admin.is_admin(query.from_user.id):
        await query.answer("Admin access required.", show_alert=True)
        return

    if query.data.startswith("admin:setup-slot:"):
        slot = query.data.rsplit(":", 1)[-1].upper()
        if slot not in {f"{side}{pair}" for pair in range(1, 6) for side in "AB"}:
            await query.answer("Invalid channel slot.", show_alert=True)
            return
        if not firebase.enabled:
            await query.answer("Firebase is unavailable.", show_alert=True)
            return
        context.user_data["pending_channel_slot"] = slot
        context.user_data.pop("pending_storage_channel", None)
        context.user_data.pop("pending_storage_replace_slot", None)
        current_slots = await _db(firebase.get_channel_slots)
        existing = (current_slots.get(slot) or {}).get("channel_id")
        await query.answer(f"Setup {slot}")
        current_line = (
            f"\nCurrent Channel ID: {existing}. A replacement will require confirmation."
            if existing else ""
        )
        await query.message.reply_text(
            f"📌 Setting up Storage {slot}.\n\n"
            f"Now forward any post from the Channel that should be {slot}.\n"
            "The bot will detect its Channel ID, verify its Admin permissions, "
            "save it to Firebase, and read it back to confirm.\n\n"
            "If forwarding is disabled, send that Channel's numeric ID (-100...)."
            + current_line
        )

    elif query.data.startswith("admin:assign:"):
        slot = query.data.rsplit(":", 1)[-1].upper()
        if slot not in {f"{side}{pair}" for pair in range(1, 6) for side in "AB"}:
            await query.answer("Invalid channel slot.", show_alert=True)
            return
        selection = context.user_data.get("pending_storage_channel")
        if not isinstance(selection, dict) or not selection.get("channel_id"):
            await query.answer("First forward a post from the channel.", show_alert=True)
            return
        try:
            channel_id, title, username = await admin.validate_channel(
                context.bot, int(selection["channel_id"])
            )
            pair = int(slot[1])
            field = "channel_a" if slot.startswith("A") else "channel_b"
            current = await _db(firebase.get_pair_config, pair) or {}
            current_id = current.get(field) if isinstance(current, dict) else None
            if current_id and int(current_id) != channel_id:
                context.user_data["pending_storage_replace_slot"] = slot
                await query.answer()
                await query.message.reply_text(
                    f"⚠️ {slot} already contains another channel.\n\n"
                    f"Current: {((current.get(field + '_meta') or {}).get('title') if isinstance(current.get(field + '_meta'), dict) else '') or current_id}\n"
                    f"New: {title} ({channel_id})\n\nReplace {slot}?",
                    reply_markup=admin.replace_keyboard(),
                )
                return
            await _save_storage_slot_verified(slot, channel_id, title, username)
            context.user_data.pop("pending_channel_slot", None)
            context.user_data.pop("pending_storage_channel", None)
            context.user_data.pop("pending_storage_replace_slot", None)
            await query.answer(f"{slot} saved.")
            await query.message.reply_text(
                f"✅ {slot} successfully connected.\nChannel: {title}\nID: {channel_id}\n\n"
                "Now forward a post from the next Storage Channel, then select its slot."
            )
        except Exception as exc:
            logger.warning("Channel assignment failed for %s: %s", slot, exc)
            await query.answer("Could not save this channel. See the message for details.", show_alert=True)
            await query.message.reply_text(
                f"❌ Could not configure {slot}: {str(exc)[:250]}\n"
                "The existing configuration was not intentionally changed. Check the channel and try again."
            )

    elif query.data == "admin:replace:yes":
        slot = context.user_data.get("pending_storage_replace_slot")
        selection = context.user_data.get("pending_storage_channel")
        if not slot or not isinstance(selection, dict):
            await query.answer("Setup expired. Forward the channel post again.", show_alert=True)
            return
        try:
            channel_id, title, username = await admin.validate_channel(
                context.bot, int(selection["channel_id"])
            )
            await _save_storage_slot_verified(slot, channel_id, title, username)
            context.user_data.pop("pending_channel_slot", None)
            context.user_data.pop("pending_storage_channel", None)
            context.user_data.pop("pending_storage_replace_slot", None)
            await query.answer("Channel replaced.")
            await query.message.reply_text(
                f"✅ {slot} updated successfully.\nChannel: {title}\nID: {channel_id}\n\n"
                "Forward the next Storage Channel post to continue."
            )
        except Exception as exc:
            logger.warning("Channel replacement failed for %s: %s", slot, exc)
            await query.answer("Replacement failed.", show_alert=True)
            await query.message.reply_text(f"❌ Could not replace {slot}: {str(exc)[:250]}")

    elif query.data == "admin:replace:no" or query.data == "admin:assign-cancel":
        context.user_data.pop("pending_storage_channel", None)
        context.user_data.pop("pending_storage_replace_slot", None)
        context.user_data.pop("pending_channel_slot", None)
        await query.answer("Cancelled.")
        await query.message.reply_text("Channel selection cancelled. No configuration was changed.")

    elif query.data == "admin:check":
        await query.answer("Checking configured channels…")
        results = await admin.check_all(context.bot)
        lines = ["🔍 STORAGE CHANNEL CHECK", ""]
        for slot, ok, detail in results:
            lines.append(f"{'✅' if ok else '❌'} {slot}: {detail}")
        ready, missing = await _db(firebase.all_pairs_ready)
        lines.extend(["", "✅ All 10 slots are ready." if ready else "⚠️ Missing/duplicate: " + ", ".join(missing)])
        await query.message.reply_text("\n".join(lines))


async def handle_admin_channel_candidate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Detect a forwarded storage-channel post and ask the Admin for its slot."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None or not admin.is_admin(user.id):
        return False

    forwarded = admin.forwarded_channel(message)
    if forwarded is not None:
        channel_id, forwarded_title, forwarded_username = forwarded
    else:
        numeric_id = admin.numeric_channel_id(message)
        if numeric_id is None:
            return False
        channel_id, forwarded_title, forwarded_username = numeric_id, "", ""

    try:
        channel_id, title, username = await admin.validate_channel(context.bot, channel_id)
        context.user_data["pending_storage_channel"] = {
            "channel_id": channel_id, "title": title or forwarded_title,
            "username": username or forwarded_username,
        }
        context.user_data.pop("pending_storage_replace_slot", None)
        await message.reply_text(
            f"✅ Channel detected and bot permissions verified.\n\n"
            f"Channel: {title}\nID: {channel_id}\n\n"
            "Now choose exactly where this channel belongs:",
            reply_markup=admin.slot_picker_keyboard(),
        )
    except Exception as exc:
        logger.warning("Forwarded channel validation failed: %s", exc)
        await message.reply_text(
            f"❌ I could not verify this channel: {str(exc)[:250]}\n\n"
            "Make sure CloudStoringBot is an Admin with Post Messages and Delete Messages permission, "
            "then forward a channel post again."
        )
    return True


async def handle_admin_channel_input(update: Update, context: ContextTypes.DEFAULT_TYPE, slot: str) -> None:
    """Complete the selected slot using a forwarded post or a numeric channel ID."""
    message = update.effective_message
    if message is None:
        return

    forwarded = admin.forwarded_channel(message)
    channel_id = forwarded[0] if forwarded is not None else admin.numeric_channel_id(message)
    if channel_id is None:
        await message.reply_text(
            f"I couldn't detect a Channel ID for {slot}. Forward a post from that Channel "
            "or send its numeric ID (-100...)."
        )
        return

    try:
        verified_id, title, username = await admin.validate_channel(context.bot, channel_id)
        current_slots = await _db(firebase.get_channel_slots)
        current_id = (current_slots.get(slot) or {}).get("channel_id")
        if current_id and int(current_id) != verified_id:
            context.user_data["pending_storage_channel"] = {
                "channel_id": verified_id, "title": title, "username": username,
            }
            context.user_data["pending_storage_replace_slot"] = slot
            context.user_data.pop("pending_channel_slot", None)
            await message.reply_text(
                f"⚠️ {slot} already contains another Channel.\n\n"
                f"Current Channel ID: {current_id}\n"
                f"New Channel: {title} ({verified_id})\n\n"
                f"Replace {slot}?",
                reply_markup=admin.replace_keyboard(),
            )
            return

        await _save_storage_slot_verified(slot, verified_id, title, username)
        context.user_data.pop("pending_channel_slot", None)
        context.user_data.pop("pending_storage_channel", None)
        context.user_data.pop("pending_storage_replace_slot", None)
        await message.reply_text(
            f"✅ Storage {slot} saved and verified in Firebase.\n"
            f"Channel: {title}\n"
            f"Channel ID: {verified_id}\n"
            f"Firebase: CloudStoringBot/storage_pairs/{slot[1]}\n\n"
            "Open ⚙️ Admin Panel to configure the next slot."
        )
    except Exception as exc:
        logger.exception("Channel setup failed for %s", slot)
        await message.reply_text(
            f"❌ Could not configure {slot}: {type(exc).__name__}: {str(exc)[:240]}\n\n"
            "No success was reported. Check the error above, then try again."
        )


async def unknown_private_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user and update.effective_message:
        await update.effective_message.reply_text(
            "Choose 📁 Many Files first, then send your content. Use 🔗 My Links to view saved links.",
            reply_markup=main_keyboard(user.id),
        )


async def on_queue_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    await queue_manager.scan_pending()


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([("start", "Open CloudStoringBot")])
    me = await app.bot.get_me()
    links.set_bot_username(me.username or settings.bot_username)
    app.bot_data["bot_username"] = me.username
    try:
        news_chat = await app.bot.get_chat(settings.news_channel)
        app.bot_data["news_channel_id"] = news_chat.id
        member = await app.bot.get_chat_member(news_chat.id, me.id)
        if member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            logger.error("Bot must be admin in news channel %s", settings.news_channel)
    except TelegramError as exc:
        logger.error("News channel check failed: %s", type(exc).__name__)

    if firebase.enabled:
        # Optional compatibility: seed missing slots from Render ENV, never overwrite Admin Panel choices.
        for slot in (f"{side}{pair}" for pair in range(1, 6) for side in "AB"):
            try:
                channel_id = settings.env_channel_id(slot)
            except ValueError:
                logger.exception("Invalid ENV channel ID for %s", slot)
                continue
            if channel_id:
                try:
                    verified_id, title, username = await admin.validate_channel(app.bot, channel_id)
                    await _db(firebase.seed_env_channel_if_missing, slot, verified_id, title)
                except Exception as exc:
                    logger.warning("ENV channel %s could not be validated: %s", slot, type(exc).__name__)
        try:
            ready, missing = await _db(firebase.all_pairs_ready)
            if ready:
                logger.info("All 10 storage channel slots are configured.")
            else:
                logger.warning("Storage channel slots missing: %s", ", ".join(missing))
        except Exception:
            logger.exception("Could not read Storage Pair configuration")
        await queue_manager.start(app.bot)
        if app.job_queue:
            app.job_queue.run_repeating(
                on_queue_scan,
                interval=settings.queue_scan_seconds,
                first=5,
                name="durable-upload-and-delete-queue",
            )
    else:
        logger.error("Firebase is disabled. File storage cannot operate until Firebase env vars are set.")
    logger.info("CloudStoringBot started using Telegram Bot API (no user sessions).")


async def post_shutdown(app: Application) -> None:
    await queue_manager.stop()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err = context.error
    logger.error("Update handler error: %s", type(err).__name__ if err else "unknown", exc_info=err)


def build_application() -> Application:
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is missing. Set it in Render Environment Variables.")
    if not settings.admin_id:
        logger.warning("ADMIN_ID is not configured; Admin Panel will be unavailable.")
    app = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .concurrent_updates(False)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CallbackQueryHandler(subscription_callback, pattern=r"^subscription:check$"))
    app.add_handler(CallbackQueryHandler(batch_action_callback, pattern=r"^batch:(make|cancel):"))
    app.add_handler(CallbackQueryHandler(delete_file_callback, pattern=r"^file:delete:"))
    app.add_handler(CallbackQueryHandler(delete_batch_callback, pattern=r"^bdel:(ask|yes|no):"))
    app.add_handler(CallbackQueryHandler(links_page_callback, pattern=r"^links:page:"))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^admin:"))

    app.add_handler(MessageHandler(filters.Regex(r"^📁 Many Files$") & filters.ChatType.PRIVATE, many_files))
    app.add_handler(MessageHandler(filters.Regex(r"^🔗 My Links$") & filters.ChatType.PRIVATE, my_links))
    app.add_handler(MessageHandler(filters.Regex(r"^ℹ️ Help$") & filters.ChatType.PRIVATE, help_menu))
    app.add_handler(MessageHandler(filters.Regex(r"^(🤖 Clone Bots|⚙️ Default Settings)$") & filters.ChatType.PRIVATE, coming_soon))
    app.add_handler(MessageHandler(filters.Regex(r"^⚙️ Admin Panel$") & filters.ChatType.PRIVATE, admin_panel))
    app.add_handler(MessageHandler(filters.ALL & filters.ChatType.PRIVATE, handle_incoming_content))
    app.add_error_handler(error_handler)
    return app


def main() -> None:
    health = start_health_server()
    app = build_application()
    try:
        app.run_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)
    finally:
        if health:
            health.shutdown()
            health.server_close()


if __name__ == "__main__":
    main()
