"""Dynamic channel lifecycle management."""
from __future__ import annotations

import asyncio
from typing import Any

import structlog

from todero.channels.telegram import TelegramChannel

logger = structlog.get_logger()


class ChannelManager:
    """Manages messaging channel lifecycle at runtime."""

    def __init__(self) -> None:
        self._telegram: TelegramChannel | None = None
        self._telegram_token: str = ""
        self._status: str = "not_configured"
        self._bot_username: str = ""

    @property
    def telegram_status(self) -> str:
        return self._status

    @property
    def telegram_bot_username(self) -> str:
        return self._bot_username

    @property
    def telegram_channel(self) -> TelegramChannel | None:
        return self._telegram

    async def start_telegram(self, token: str) -> str:
        """Start Telegram channel with given token. Returns bot username or raises."""
        if self._telegram:
            await self.stop_telegram()

        self._telegram_token = token
        self._status = "starting"

        try:
            # Validate token first
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
                if resp.status_code != 200:
                    self._status = "error"
                    raise ValueError("Invalid bot token")
                self._bot_username = resp.json()["result"].get("username", "")

            channel = TelegramChannel(token)
            await channel.start()
            self._telegram = channel
            self._status = "running"
            logger.info("telegram_started", bot=self._bot_username)
            return self._bot_username
        except Exception as e:
            self._status = "error"
            logger.error("telegram_start_failed", error=str(e))
            raise

    async def stop_telegram(self) -> None:
        """Stop the running Telegram channel."""
        if self._telegram:
            try:
                await self._telegram.stop()
            except Exception as e:
                logger.error("telegram_stop_failed", error=str(e))
            self._telegram = None
        self._status = "stopped" if self._telegram_token else "not_configured"
        logger.info("telegram_stopped")

    def get_status(self) -> dict:
        return {
            "type": "telegram",
            "status": self._status,
            "bot_username": self._bot_username,
            "configured": bool(self._telegram_token),
        }
