"""CloudStoringBot - first development phase.

Features in this version:
- /start welcome message and persistent reply keyboard
- Force-subscription check ONLY when the user selects "Many Files"
- Help contact: @ZinnBro
- Firebase Realtime Database user registration (when configured)
- Clear placeholders for features planned for later phases

Secrets are read from environment variables; never put tokens in this file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    import firebase_admin
    from firebase_admin import credentials, db
except ImportError:  # pragma: no cover - dependency is listed in requirements.txt
    firebase_admin = None
    credentials = None
    db = None


load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "@StorageBotNews").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/StorageBotNews").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "@ZinnBro").strip()
FIREBASE_DATABASE_URL = os.getenv("FIREBASE_DATABASE_URL", "").strip()
FIREBASE_SERVICE_ACCOUNT_JSON = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()

WELCOME_MESSAGE = (
    "☁️ STORE YOUR FILES\n\n"
    "1️⃣ Send me any file, photo or video.\n"
    "2️⃣ I'll save it to your cloud storage.\n"
    "3️⃣ Get a link and share it with anyone.\n\n"
    "💡 Tap 📎 below to select a file and get started!"
)

JOIN_REQUIRED_MESSAGE = (
    "📢 CHANNEL ACCESS REQUIRED\n\n"
    "1️⃣ Join our official updates channel.\n"
    "2️⃣ Return here and tap ✅ I've Joined.\n\n"
    "💡 Join the channel to unlock file storage!"
)

HELP_MESSAGE = (
    "🛟 HELP & SUPPORT\n\n"
    "Need assistance with CloudStoringBot?\n\n"
    "For questions or issues, contact our Admin:\n"
    f"👤 Admin: {ADMIN_USERNAME}"
)


logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
)
logger = logging.getLogger("cloudstoringbot")


class FirebaseUserStore:
    """Small Firebase RTDB wrapper; safely disables itself if not configured."""

    def __init__(self) -> None:
        self._app = None
        self._enabled = False
        self._initialize()

    def _initialize(self) -> None:
        if not FIREBASE_DATABASE_URL or not FIREBASE_SERVICE_ACCOUNT_JSON:
            logger.warning(
                "Firebase is not configured. Bot will run, but user registration "
                "will not persist until Firebase environment variables are added."
            )
            return

        if firebase_admin is None:
            logger.error("firebase-admin is missing. Install requirements.txt.")
            return

        try:
            service_account_info = json.loads(FIREBASE_SERVICE_ACCOUNT_JSON)
            credential = credentials.Certificate(service_account_info)
            self._app = firebase_admin.initialize_app(
                credential,
                {"databaseURL": FIREBASE_DATABASE_URL},
                name="cloudstoringbot",
            )
            # Confirm the database reference can be constructed before enabling writes.
            db.reference("/", app=self._app)
            self._enabled = True
            logger.info("Firebase Realtime Database connected.")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.exception("Firebase service-account JSON is invalid: %s", exc)
        except Exception:
            logger.exception("Firebase initialization failed.")

    @property
    def enabled(self) -> bool:
        return self._enabled

    def upsert_user(self, user) -> None:
        if not self._enabled or self._app is None:
            return

        now = datetime.now(timezone.utc).isoformat()
        user_ref = db.reference(f"users/{user.id}", app=self._app)
        existing = user_ref.get()

        data = {
            "user_id": user.id,
            "first_name": user.first_name or "",
            "last_name": user.last_name or "",
            "username": user.username or "",
            "language_code": user.language_code or "",
            "is_bot": bool(user.is_bot),
            "last_seen": now,
            "status": "active",
        }
        if not existing or "created_at" not in existing:
            data["created_at"] = now
        user_ref.update(data)


firebase_store = FirebaseUserStore()


# Reply keyboard: two buttons on each of the first two rows, then one full-width row.
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton("My Links"), KeyboardButton("Many Files")],
        [KeyboardButton("Clone Bots"), KeyboardButton("Help")],
        [KeyboardButton("Default settings")],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Send a file or choose an option...",
)

JOIN_KEYBOARD = InlineKeyboardMarkup(
    [
        [InlineKeyboardButton("📢 Join Channel", url=CHANNEL_URL)],
        [InlineKeyboardButton("✅ I've Joined", callback_data="check_subscription")],
    ]
)


def membership_is_valid(member) -> bool:
    """Return True for channel members, admins, owners, or active restrictions."""
    if member.status in {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
    }:
        return True
    return member.status == ChatMemberStatus.RESTRICTED and bool(
        getattr(member, "is_member", False)
    )


async def check_channel_membership(
    application: Application, user_id: int
) -> Optional[bool]:
    """True=joined, False=not joined, None=Telegram could not verify membership."""
    try:
        member = await application.bot.get_chat_member(
            chat_id=CHANNEL_USERNAME,
            user_id=user_id,
        )
        return membership_is_valid(member)
    except Exception:
        logger.exception(
            "Could not verify user %s in channel %s. Check the bot's channel admin status.",
            user_id,
            CHANNEL_USERNAME,
        )
        return None


async def save_user_safely(user) -> None:
    if not firebase_store.enabled:
        return
    try:
        await asyncio.to_thread(firebase_store.upsert_user, user)
    except Exception:
        logger.exception("Could not save/update Firebase user %s", user.id)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.effective_message
    if user is None or message is None:
        return

    await save_user_safely(user)
    await message.reply_text(WELCOME_MESSAGE, reply_markup=MAIN_KEYBOARD)


async def show_join_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            JOIN_REQUIRED_MESSAGE,
            reply_markup=JOIN_KEYBOARD,
        )


async def show_storage_coming_soon(update: Update) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "✅ Channel membership verified!\n\n"
            "Your access is confirmed. File storage and file management "
            "will be added in the next development step.",
            reply_markup=MAIN_KEYBOARD,
        )


async def many_files(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None:
        return

    # This is the ONLY menu option that checks channel membership.
    joined = await check_channel_membership(context.application, user.id)
    if joined is True:
        await show_storage_coming_soon(update)
    elif joined is False:
        await show_join_prompt(update, context)
    else:
        message = update.effective_message
        if message is not None:
            await message.reply_text(
                "⚠️ I couldn't verify your channel membership right now.\n"
                "Please try again in a moment. If the issue continues, contact "
                f"{ADMIN_USERNAME}.",
                reply_markup=MAIN_KEYBOARD,
            )


async def check_subscription_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if query is None:
        return

    await query.answer()
    joined = await check_channel_membership(context.application, query.from_user.id)

    if joined is True:
        if query.message is not None:
            await query.message.edit_text(
                "✅ CHANNEL VERIFIED\n\n"
                "You're subscribed to our official channel.\n"
                "Your file-storage access is confirmed. File management will be "
                "added in the next development step."
            )
    elif joined is False:
        if query.message is not None:
            await query.message.edit_text(
                JOIN_REQUIRED_MESSAGE,
                reply_markup=JOIN_KEYBOARD,
            )
    else:
        if query.message is not None:
            await query.message.reply_text(
                "⚠️ Membership verification failed. Please try again shortly, "
                f"or contact {ADMIN_USERNAME} if the problem continues."
            )


async def my_links(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🔗 My Links\n\nYour saved and shared links will appear here. "
        "This feature is coming in a later update.",
        reply_markup=MAIN_KEYBOARD,
    )


async def clone_bots(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🤖 Clone Bots\n\nThis feature is planned for a later update.",
        reply_markup=MAIN_KEYBOARD,
    )


async def help_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        HELP_MESSAGE,
        reply_markup=MAIN_KEYBOARD,
    )


async def default_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "⚙️ DEFAULT SETTINGS\n\nYour settings are currently set to their defaults. "
        "More options will be available in a future update.",
        reply_markup=MAIN_KEYBOARD,
    )


async def handle_incoming_files(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "📥 File upload is not enabled in this first version, so this file "
            "has not been saved. Upload and storage features will be added next."
        )


async def unknown_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "Please send a file or choose an option from the menu below.",
            reply_markup=MAIN_KEYBOARD,
        )


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [("start", "Open CloudStoringBot")]
    )
    logger.info("CloudStoringBot is ready.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled exception while processing an update:", exc_info=context.error)


def build_application() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN is missing. Add your BotFather token as an environment variable."
        )

    application = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(check_subscription_callback, pattern=r"^check_subscription$"))

    application.add_handler(MessageHandler(filters.Regex(r"^My Links$"), my_links))
    application.add_handler(MessageHandler(filters.Regex(r"^Many Files$"), many_files))
    application.add_handler(MessageHandler(filters.Regex(r"^Clone Bots$"), clone_bots))
    application.add_handler(MessageHandler(filters.Regex(r"^Help$"), help_menu))
    application.add_handler(MessageHandler(filters.Regex(r"^Default settings$"), default_settings))

    file_filters = (
        filters.PHOTO
        | filters.VIDEO
        | filters.Document.ALL
        | filters.AUDIO
        | filters.VOICE
        | filters.ANIMATION
        | filters.VIDEO_NOTE
    )
    application.add_handler(MessageHandler(file_filters, handle_incoming_files))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_text))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    application = build_application()
    logger.info("Starting CloudStoringBot polling...")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
