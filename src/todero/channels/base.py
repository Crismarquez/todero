"""Channel protocol and message types.

Translated from NanoClaw's Channel interface (src/types.ts).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable, Literal, Protocol


@dataclass
class IncomingMessage:
    """A message received from a messaging platform."""

    channel_type: Literal["telegram", "whatsapp"]
    channel_id: str
    sender_id: str
    sender_name: str
    text: str
    timestamp: datetime
    reply_to: str | None = None


MessageCallback = Callable[[IncomingMessage], Awaitable[None]]


class Channel(Protocol):
    """Protocol for messaging channel implementations."""

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def on_message(self, callback: MessageCallback) -> None: ...
    async def send_message(self, chat_id: str, text: str) -> None: ...
