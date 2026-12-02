"""Telegram bot. Talks to MediaService directly (no HTTP round-trip through the API)."""

import html
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)
from aiogram.utils.chat_action import ChatActionSender
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.config import Settings, get_settings
from app.errors import MediaError
from app.logging_config import setup_logging
from app.models import MediaKind, Session
from app.service import MediaService, create_service
from app.utils import format_duration, format_size

log = logging.getLogger(__name__)
router = Router()
URL_RE = re.compile(r"https?://\S+")


# ── callback payloads (typed, <64 bytes) ────────────────────────────────────


class KindCb(CallbackData, prefix="k"):
    sid: str
    kind: MediaKind


class QualityCb(CallbackData, prefix="q"):
    sid: str
    kind: MediaKind
    quality: str


class BackCb(CallbackData, prefix="b"):
    sid: str


class CancelCb(CallbackData, prefix="x"):
    sid: str


# ── access control ──────────────────────────────────────────────────────────


class AccessMiddleware(BaseMiddleware):
    """Optional allow-list (ALLOWED_USER_IDS). Empty list means open to everyone."""

    def __init__(self, allowed: set[int]):
        self.allowed = allowed

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if self.allowed and (user is None or user.id not in self.allowed):
            log.warning("Blocked user %s", user.id if user else None)
            if isinstance(event, Message):
                await event.answer("⛔ You're not allowed to use this bot.")
            elif isinstance(event, CallbackQuery):
                await event.answer("Not allowed", show_alert=True)
            return None
        return await handler(event, data)


# ── keyboards ───────────────────────────────────────────────────────────────


def kind_keyboard(sid: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🎬 Video", callback_data=KindCb(sid=sid, kind=MediaKind.VIDEO))
    kb.button(text="🎵 Audio", callback_data=KindCb(sid=sid, kind=MediaKind.AUDIO))
    kb.button(text="✖ Cancel", callback_data=CancelCb(sid=sid))
    kb.adjust(2, 1)
    return kb.as_markup()


def quality_keyboard(session: Session, sid: str, kind: MediaKind, max_bytes: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for opt in session.info.options(kind):
        too_big = opt.size_bytes is not None and opt.size_bytes > max_bytes
        text = f"{opt.label} · {format_size(opt.size_bytes, estimate=True)}" + (" ⚠️" if too_big else "")
        kb.button(text=text, callback_data=QualityCb(sid=sid, kind=kind, quality=opt.id))
    kb.adjust(1)
    kb.row(
        InlineKeyboardButton(text="⬅ Back", callback_data=BackCb(sid=sid).pack()),
        InlineKeyboardButton(text="✖ Cancel", callback_data=CancelCb(sid=sid).pack()),
    )
    return kb.as_markup()


def _describe(session: Session) -> str:
    info = session.info
    lines = [f"<b>{html.escape(info.title)}</b>"]
    if info.platform:
        lines.append(f"🌐 Source: {html.escape(info.platform)}")
    if info.uploader:
        lines.append(f"👤 {html.escape(info.uploader)}")
    lines.append(f"⏱ {format_duration(info.duration)}")
    return "\n".join(lines)


async def _owned_session(cb: CallbackQuery, service: MediaService, sid: str) -> Session | None:
    """Load the session, or tell the user why we can't (expired / someone else's menu)."""
    session = await service.store.load_session(sid)
    if session is None:
        await cb.answer("This menu expired. Send the link again.", show_alert=True)
        return None
    if session.user_id != cb.from_user.id:
        await cb.answer("This menu belongs to someone else.", show_alert=True)
        return None
    return session


# ── handlers ────────────────────────────────────────────────────────────────


@router.message(CommandStart())
@router.message(Command("help"))
async def start(message: Message) -> None:
    await message.answer("👋 Send me a video link (YouTube, Instagram, X, …) and I'll fetch it as video or audio.")


@router.message(F.text.regexp(URL_RE))
async def on_url(message: Message, service: MediaService) -> None:
    url = URL_RE.search(message.text).group(0)
    status = await message.answer("🔍 Looking that up…")
    try:
        async def hold_on() -> None:
            await status.edit_text("⏳ Hold on a bit…")

        info = await service.get_info(url, on_retry=hold_on)
    except MediaError as exc:
        await status.edit_text(f"❌ {html.escape(str(exc))}")
        return
    except Exception:
        log.exception("fetch_info failed for %s", url)
        await status.edit_text("❌ Something went wrong while reading that link.")
        return

    sid = await service.store.save_session(info, message.from_user.id)
    session = Session(user_id=message.from_user.id, info=info)
    await status.edit_text(f"{_describe(session)}\n\nWhat do you want?", reply_markup=kind_keyboard(sid))


@router.message()
async def fallback(message: Message) -> None:
    await message.answer("Please send a link starting with http:// or https://")


@router.callback_query(KindCb.filter())
async def on_kind(cb: CallbackQuery, callback_data: KindCb, service: MediaService, settings: Settings) -> None:
    session = await _owned_session(cb, service, callback_data.sid)
    if not session:
        return
    kind = callback_data.kind
    if not session.info.options(kind):
        await cb.answer(f"No {kind.value} formats found for this link.", show_alert=True)
        return
    await cb.message.edit_text(
        f"{_describe(session)}\n\nChoose {kind.value} quality "
        f"(max {settings.max_file_mb} MB, ⚠️ = too large):",
        reply_markup=quality_keyboard(session, callback_data.sid, kind, settings.max_file_bytes),
    )
    await cb.answer()


@router.callback_query(BackCb.filter())
async def on_back(cb: CallbackQuery, callback_data: BackCb, service: MediaService) -> None:
    session = await _owned_session(cb, service, callback_data.sid)
    if not session:
        return
    await cb.message.edit_text(f"{_describe(session)}\n\nWhat do you want?", reply_markup=kind_keyboard(callback_data.sid))
    await cb.answer()


@router.callback_query(CancelCb.filter())
async def on_cancel(cb: CallbackQuery) -> None:
    await cb.message.edit_text("Cancelled.")
    await cb.answer()


@router.callback_query(QualityCb.filter())
async def on_quality(
    cb: CallbackQuery, callback_data: QualityCb, service: MediaService, settings: Settings
) -> None:
    session = await _owned_session(cb, service, callback_data.sid)
    if not session:
        return
    option = next((o for o in session.info.options(callback_data.kind) if o.id == callback_data.quality), None)
    if option is None:
        await cb.answer("Unknown quality.", show_alert=True)
        return
    if option.size_bytes is not None and option.size_bytes > settings.max_file_bytes:
        await cb.answer(
            f"That's {format_size(option.size_bytes, True)}, over the {settings.max_file_mb} MB limit. "
            "Pick a lower quality.",
            show_alert=True,
        )
        return
    # Toast pop-up at the top of the screen, same style as an alert but non-blocking.
    await cb.answer(f"⏳ Downloading {option.label} {callback_data.kind.value}…")
    await _deliver(cb.message, service, session, callback_data.kind, option.id)


async def _deliver(msg: Message, service: MediaService, session: Session, kind: MediaKind, quality: str) -> None:
    """Download → Redis → send → remove from Redis."""
    stored = None
    action = ChatAction.UPLOAD_VIDEO if kind is MediaKind.VIDEO else ChatAction.UPLOAD_VOICE
    try:
        await msg.edit_text(f"⏳ Downloading…\n{_describe(session)}", reply_markup=None)
        # "sending video/audio…" stays visible in the chat header for the whole download + upload.
        async with ChatActionSender(bot=msg.bot, chat_id=msg.chat.id, action=action):
            async def hold_on() -> None:
                await msg.edit_text("⏳ Hold on a bit…")

            stored = await service.download(session.info.url, kind, quality, on_retry=hold_on)

            loaded = await service.store.load_file(stored.file_id)
            if loaded is None:
                raise MediaError("The file expired before it could be sent. Please try again.")
            meta, data = loaded

            await msg.edit_text("📤 Uploading…")
            upload = BufferedInputFile(data, filename=meta.filename)
            caption = html.escape(meta.title)[:1000]
            if kind is MediaKind.VIDEO:
                await msg.answer_video(
                    upload,
                    caption=caption,
                    duration=meta.duration,
                    width=meta.width,
                    height=meta.height,
                    supports_streaming=True,
                )
            else:
                await msg.answer_audio(
                    upload,
                    caption=caption,
                    title=meta.title[:64],
                    performer=meta.uploader,
                    duration=meta.duration,
                )
        await msg.delete()
    except MediaError as exc:
        await msg.edit_text(f"❌ {html.escape(str(exc))}")
    except TelegramAPIError:
        log.exception("Telegram rejected the upload")
        await msg.edit_text("❌ Telegram rejected the file. Try a lower quality.")
    except Exception:
        log.exception("download/send failed")
        await msg.edit_text("❌ Something went wrong. Please try again.")
    finally:
        if stored:
            await service.store.delete_file(stored.file_id)


# ── wiring ──────────────────────────────────────────────────────────────────


def build_bot(settings: Settings) -> Bot:
    api = TelegramAPIServer.from_base(settings.telegram_api_url) if settings.telegram_api_url else None
    session = AiohttpSession(api=api, timeout=300) if api else AiohttpSession(timeout=300)
    return Bot(
        token=settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def run_bot() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set (see .env.example).")

    service = create_service(settings)
    dp = Dispatcher(service=service, settings=settings)
    access = AccessMiddleware(settings.allowed_user_id_set)
    router.message.outer_middleware(access)
    router.callback_query.outer_middleware(access)
    dp.include_router(router)

    bot = build_bot(settings)
    try:
        log.info("Bot started")
        await dp.start_polling(bot, drop_pending_updates=True)
    finally:
        await bot.session.close()
        await service.aclose()
