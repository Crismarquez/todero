"""Telegram Bot API channel using python-telegram-bot v21+.

Built new for Todero (NanoClaw doesn't have Telegram).
"""

from __future__ import annotations

import structlog
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from telegram import Update
from telegram.ext import Application, MessageHandler, filters

from todero.channels.base import IncomingMessage, MessageCallback

if TYPE_CHECKING:
    from telegram.ext import ContextTypes

logger = structlog.get_logger()


class TelegramChannel:
    """Telegram Bot API channel implementation."""

    def __init__(self, bot_token: str) -> None:
        self._token = bot_token
        self._app: Application | None = None
        self._callback: MessageCallback | None = None

    def on_message(self, callback: MessageCallback) -> None:
        self._callback = callback

    async def start(self) -> None:
        self._app = Application.builder().token(self._token).build()
        self._app.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self._handle_update)
        )
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling(drop_pending_updates=True)
        logger.info("telegram_channel_started")

    async def stop(self) -> None:
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
            logger.info("telegram_channel_stopped")

    async def send_message(self, chat_id: str, text: str) -> None:
        if not self._app:
            return
        try:
            await self._app.bot.send_message(
                chat_id=int(chat_id),
                text=text,
                parse_mode="Markdown",
            )
        except Exception:
            # Fallback to plain text if Markdown fails
            await self._app.bot.send_message(chat_id=int(chat_id), text=text)

    async def _handle_update(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not update.message.text or not self._callback:
            return
        msg = update.message
        incoming = IncomingMessage(
            channel_type="telegram",
            channel_id=str(msg.chat_id),
            sender_id=str(msg.from_user.id) if msg.from_user else "unknown",
            sender_name=(
                msg.from_user.full_name if msg.from_user else "Unknown"
            ),
            text=msg.text,
            timestamp=msg.date or datetime.now(timezone.utc),
            reply_to=(
                str(msg.reply_to_message.message_id)
                if msg.reply_to_message
                else None
            ),
        )
        await self._callback(incoming)
