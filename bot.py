"""CloudStoringBot - Phase 1 (revised).

Current features:
- /start welcome message and persistent reply keyboard
- Force-subscription check ONLY when the user selects "Many Files"
- Re-check membership whenever "Many Files" or "I've Joined" is used
- Clear channel setup diagnostics and safe handling of Telegram API errors
- Help contact: @ZinnBro
- Firebase Realtime Database user registration (when configured)
- File/menu placeholders for features planned for later phases

All credentials are read from environment variables. Never hardcode secrets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    "1️⃣ Send a file, photo or video.\n"
    "2️⃣ I'll keep it in your cloud storage.\n"
    "3️⃣ Get a link and share it with anyone.\n\n"
    "💡 Tap 📎 to choose a file and get started!"
)

JOIN_REQUIRED_MESSAGE = (
    "📢 CHANNEL JOIN REQUIRED\n\n"
    "1️⃣ Join our official updates channel.\n"
    "2️⃣ Return here and tap ✅ I've Joined.\n\n"
    "💡 Subscribe to unlock file storage!"
)

JOIN_CHECK_ERROR_MESSAGE = (
    "⚠️ MEMBERSHIP CHECK UNAVAILABLE\n\n"
    "I couldn't verify your membership right now. Please try again shortly.\n\n"
    f"If the issue continues, contact {ADMIN_USERNAME}."
)

HELP_MESSAGE = (
    "🛟 HELP & SUPPORT\n\n"
    "Need help with CloudStoringBot?\n"
    "For questions or support, contact our admin:\n\n"
    f"👤 {ADMIN_USERNAME}"
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
)
logger = logging.getLogger("cloudstoringbot")

# HTTPX logs include the full Telegram API request URL, which contains the bot
# token in its path. Keep these loggers above INFO so secrets cannot leak there.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class FirebaseUserStore:
    """Small Firebase RTDB wrapper; safely disables itself if not configured."""

    def __init__(self) -> None:
        self._app = None
        self._enabled = False
        self._initialize()

    def _initialize(self) -> None:
        if not FIREBASE_DATABASE_URL or not FIREBASE_SERVICE_ACCOUNT_JSON:
            logger.warning(
                "Firebase is not configured. User registration will not persist "
                "until Firebase environment variables are added."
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
            db.reference("/", app=self._app)
            self._enabled = True
            logger.info("Firebase Realtime Database initialized.")
        except (ValueError, TypeError, json.JSONDecodeError):
            logger.exception("Firebase service-account JSON is invalid.")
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
        if not isinstance(existing, dict) or "created_at" not in existing:
            data["created_at"] = now
        user_ref.update(data)


firebase_store = FirebaseUserStore()

# Reply keyboard layout requested for the bot.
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
    """Return True only for users who currently belong to the channel."""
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
    chat_id = application.bot_data.get("channel_id") or CHANNEL_USERNAME
    try:
        member = await application.bot.get_chat_member(
            chat_id=chat_id,
            user_id=user_id,
        )
        return membership_is_valid(member)
    except (BadRequest, Forbidden) as exc:
        # Usually means the channel username/ID is wrong, or the bot is not an
        # administrator in the channel. Do not treat an API failure as "not joined".
        logger.error(
            "Telegram rejected membership check for channel %s (%s): %s. "
            "Verify that the channel is accessible and this bot is an admin.",
            CHANNEL_USERNAME,
            type(exc).__name__,
            exc,
        )
        return None
    except NetworkError as exc:
        logger.warning("Temporary network error during membership check: %s", exc)
        return None
    except TelegramError as exc:
        logger.error(
            "Telegram API membership check failed (%s): %s",
            type(exc).__name__,
            exc,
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


async def show_join_prompt(update: Update) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(JOIN_REQUIRED_MESSAGE, reply_markup=JOIN_KEYBOARD)


async def show_join_check_error(update: Update) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(JOIN_CHECK_ERROR_MESSAGE, reply_markup=MAIN_KEYBOARD)


async def show_storage_placeholder(update: Update) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "✅ ACCESS VERIFIED\n\n"
            "You're subscribed to our official channel.\n"
            "Your file-storage access is ready. Storage tools will be added in the next update.",
            reply_markup=MAIN_KEYBOARD,
        )


async def many_files(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None:
        return

    # This is intentionally the ONLY reply-keyboard option that checks membership.
    joined = await check_channel_membership(context.application, user.id)
    if joined is True:
        await show_storage_placeholder(update)
    elif joined is False:
        await show_join_prompt(update)
    else:
        await show_join_check_error(update)


async def check_subscription_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if query is None:
        return

    await query.answer("Checking your channel membership…")
    joined = await check_channel_membership(context.application, query.from_user.id)

    if joined is True:
        if query.message is not None:
            await query.message.edit_text(
                "✅ CHANNEL VERIFIED\n\n"
                "You're subscribed to our official channel.\n"
                "Your file-storage access is ready. Storage tools will be added in the next update."
            )
    elif joined is False:
        if query.message is not None:
            await query.message.edit_text(
                JOIN_REQUIRED_MESSAGE,
                reply_markup=JOIN_KEYBOARD,
            )
    elif query.message is not None:
        await query.message.edit_text(
            JOIN_CHECK_ERROR_MESSAGE,
            reply_markup=JOIN_KEYBOARD,
        )


async def my_links(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🔗 MY LINKS\n\n"
        "Your saved file links will appear here.\n"
        "File-link management is coming in a future update.",
        reply_markup=MAIN_KEYBOARD,
    )


async def clone_bots(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🤖 CLONE BOTS\n\n"
        "Your bot copies and their settings will be managed here.\n"
        "This option will be available in a future update.",
        reply_markup=MAIN_KEYBOARD,
    )


async def help_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        HELP_MESSAGE,
        reply_markup=MAIN_KEYBOARD,
    )


async def default_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "⚙️ DEFAULT SETTINGS\n\n"
        "Your preferences are currently set to default.\n"
        "More settings will be available in future updates.",
        reply_markup=MAIN_KEYBOARD,
    )


async def handle_incoming_files(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "📥 FILE RECEIVED\n\n"
            "File saving isn't active yet, so this file has not been stored.\n"
            "Upload and storage will be enabled in an upcoming update."
        )


async def unknown_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is not None:
        await message.reply_text(
            "Choose an option below, or send a photo, video or document.",
            reply_markup=MAIN_KEYBOARD,
        )


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands([("start", "Open CloudStoringBot")])

    # Resolve the public channel once and check the bot's own admin status at startup.
    try:
        channel = await application.bot.get_chat(CHANNEL_USERNAME)
        application.bot_data["channel_id"] = channel.id
        bot_user = await application.bot.get_me()
        bot_member = await application.bot.get_chat_member(channel.id, bot_user.id)
        if bot_member.status in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}:
            logger.info("Channel setup verified: bot is admin in %s.", CHANNEL_USERNAME)
        else:
            logger.error(
                "Channel setup incomplete: bot status in %s is '%s'. "
                "Promote the bot to channel admin before testing Many Files.",
                CHANNEL_USERNAME,
                bot_member.status,
            )
    except (BadRequest, Forbidden) as exc:
        logger.error(
            "Could not access channel %s during startup (%s): %s. "
            "Check CHANNEL_USERNAME and add the bot as channel admin.",
            CHANNEL_USERNAME,
            type(exc).__name__,
            exc,
        )
    except TelegramError as exc:
        logger.error(
            "Channel startup check failed (%s): %s",
            type(exc).__name__,
            exc,
        )

    logger.info("CloudStoringBot is ready.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    if isinstance(error, TelegramError):
        logger.error("Telegram update error (%s): %s", type(error).__name__, error)
    else:
        logger.error(
            "Unhandled exception while processing an update: %s",
            type(error).__name__ if error else "UnknownError",
            exc_info=(type(error), error, error.__traceback__) if error else None,
        )


def build_application() -> Application:
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN is missing. Add your BotFather token as an environment variable."
        )

    application = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(
        CallbackQueryHandler(check_subscription_callback, pattern=r"^check_subscription$")
    )
    application.add_handler(MessageHandler(filters.Regex(r"^My Links$"), my_links))
    application.add_handler(MessageHandler(filters.Regex(r"^Many Files$"), many_files))
    application.add_handler(MessageHandler(filters.Regex(r"^Clone Bots$"), clone_bots))
    application.add_handler(MessageHandler(filters.Regex(r"^Help$"), help_menu))
    application.add_handler(
        MessageHandler(filters.Regex(r"^Default settings$"), default_settings)
    )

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


def start_render_health_server() -> Optional[ThreadingHTTPServer]:
    """Expose a tiny health endpoint when running as a Render Web Service."""
    raw_port = os.getenv("PORT", "").strip()
    if not raw_port:
        logger.info("PORT is not set; skipping the optional HTTP health server.")
        return None

    try:
        port = int(raw_port)
    except ValueError as exc:
        raise RuntimeError("Render supplied an invalid PORT value.") from exc

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API name
            if self.path in {"/", "/health"}:
                body = b"CloudStoringBot is running.\n"
                self.send_response(200)
            else:
                body = b"Not found.\n"
                self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            logger.debug("Health endpoint: " + format, *args)

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(
        target=server.serve_forever,
        name="cloudstoringbot-health",
        daemon=True,
    )
    thread.start()
    logger.info("Render health endpoint listening on port %s.", port)
    return server


def main() -> None:
    health_server = start_render_health_server()
    application = build_application()
    logger.info("Starting CloudStoringBot polling...")
    try:
        application.run_polling(drop_pending_updates=True)
    finally:
        if health_server is not None:
            health_server.shutdown()
            health_server.server_close()


if __name__ == "__main__":
    main()
