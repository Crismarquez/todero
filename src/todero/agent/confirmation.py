"""High-risk action confirmation flow (FR-016).

When a HIGH-RISK tool is called, the agent sends a confirmation
prompt to the owner via chat and waits for Yes/No reply.
"""

from __future__ import annotations

import asyncio
import structlog
from typing import Any

from todero import config

logger = structlog.get_logger()

# Tools that require owner confirmation before execution
HIGH_RISK_TOOLS = {"exec"}


class ConfirmationManager:
    """Manages pending confirmations for high-risk actions."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[bool]] = {}

    def is_high_risk(self, tool_name: str) -> bool:
        return tool_name in HIGH_RISK_TOOLS

    async def request_confirmation(
        self,
        chat_id: str,
        tool_name: str,
        description: str,
        send_fn: Any,
    ) -> bool:
        """Send confirmation request and wait for owner reply."""
        confirm_key = f"{chat_id}:{tool_name}"
        future: asyncio.Future[bool] = asyncio.get_event_loop().create_future()
        self._pending[confirm_key] = future

        await send_fn(
            chat_id,
            f"⚠️ **Confirmation required**\n\n{description}\n\nReply **Yes** to proceed or **No** to cancel.",
        )

        try:
            result = await asyncio.wait_for(
                future, timeout=config.CONFIRMATION_TIMEOUT_SECONDS
            )
            return result
        except asyncio.TimeoutError:
            await send_fn(chat_id, "Confirmation timed out. Action cancelled.")
            return False
        finally:
            self._pending.pop(confirm_key, None)

    def try_resolve(self, chat_id: str, text: str) -> bool:
        """Check if a message is a confirmation reply. Returns True if handled."""
        normalized = text.strip().lower()
        if normalized not in ("yes", "no", "si", "sí"):
            return False

        confirmed = normalized in ("yes", "si", "sí")

        # Find and resolve any pending confirmation for this chat
        to_resolve = [k for k in self._pending if k.startswith(f"{chat_id}:")]
        if not to_resolve:
            return False

        for key in to_resolve:
            future = self._pending.get(key)
            if future and not future.done():
                future.set_result(confirmed)

        return True
