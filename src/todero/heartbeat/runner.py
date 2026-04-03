"""Heartbeat runner — periodic agent wake-up mechanism.

Inspired by OpenClaw's heartbeat system. The agent wakes up at
configurable intervals, reads HEARTBEAT.md, and decides if there
is anything to report. If nothing needs attention it replies with
HEARTBEAT_OK (silent). Real content is delivered to the target chat.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from typing import Any, Awaitable, Callable

import structlog

from todero.agent.prompt_builder import PromptConfig, PromptMode, build_system_prompt

logger = structlog.get_logger()

HEARTBEAT_OK_TOKEN = "HEARTBEAT_OK"
DEFAULT_HEARTBEAT_PROMPT = (
    "Read your heartbeat checklist and follow it strictly. "
    "Do not infer or repeat old tasks from prior chats. "
    "If nothing needs attention, reply exactly: HEARTBEAT_OK"
)

# Duplicate window: 24 hours in seconds
_DUPLICATE_WINDOW_SECONDS = 86_400

SendFn = Callable[[str, str], Awaitable[None]]


@dataclass
class HeartbeatConfig:
    """Configuration for the heartbeat runner."""
    enabled: bool = False
    interval_minutes: int = 30
    active_hours_start: time = field(default_factory=lambda: time(9, 0))
    active_hours_end: time = field(default_factory=lambda: time(22, 0))
    timezone: str = "UTC"
    target_conversation_id: str = ""
    prompt: str = ""


def parse_time(s: str) -> time:
    """Parse HH:MM string into a time object."""
    parts = s.strip().split(":")
    return time(int(parts[0]), int(parts[1]))


class HeartbeatRunner:
    """Periodic agent wake-up that checks HEARTBEAT.md and delivers alerts."""

    def __init__(
        self,
        hb_config: HeartbeatConfig,
        prompt_config: PromptConfig,
        agent_core: Any,  # AgentCore — avoid circular import
        store: Any,  # Store
        audit: Any,  # AuditLog
        queue: Any | None = None,  # MessageQueue — for busy check
    ) -> None:
        self._config = hb_config
        self._prompt_config = prompt_config
        self._agent = agent_core
        self._store = store
        self._audit = audit
        self._queue = queue
        self._send_fn: SendFn | None = None

    def set_send_fn(self, fn: SendFn) -> None:
        """Set the function used to deliver heartbeat alerts."""
        self._send_fn = fn

    async def tick(self) -> None:
        """Main heartbeat logic. Called by APScheduler on each interval."""
        if not self._config.enabled:
            return

        if not self.is_within_active_hours():
            logger.debug("heartbeat_outside_active_hours")
            return

        if self._queue and self._queue.is_busy():
            logger.debug("heartbeat_agent_busy")
            return

        # Load HEARTBEAT.md
        heartbeat_path = self._prompt_config.soul_dir / "HEARTBEAT.md"
        heartbeat_content = ""
        if heartbeat_path.is_file():
            try:
                heartbeat_content = heartbeat_path.read_text(encoding="utf-8")
            except Exception as e:
                logger.warning("heartbeat_file_read_error", error=str(e))

        if _is_content_empty(heartbeat_content):
            logger.debug("heartbeat_no_tasks")
            return

        # Build prompt and run agent
        heartbeat_instructions = self._config.prompt or DEFAULT_HEARTBEAT_PROMPT
        system_prompt = build_system_prompt(
            self._prompt_config,
            PromptMode.MINIMAL,
            heartbeat_instructions=heartbeat_instructions,
        )

        try:
            response = await self._agent.run_heartbeat(system_prompt, heartbeat_instructions)
        except Exception as e:
            logger.error("heartbeat_agent_error", error=str(e))
            await self._audit.log("heartbeat", f"Heartbeat error: {e}", status="failed")
            return

        # Process response
        if self.is_heartbeat_ok(response):
            logger.debug("heartbeat_ok")
            await self._store.upsert_heartbeat_state(is_ok=True)
            return

        # Check for duplicate
        if await self._check_duplicate(response):
            logger.info("heartbeat_duplicate_suppressed")
            return

        # Deliver alert
        await self._store.upsert_heartbeat_state(text=response)
        await self._audit.log("heartbeat", f"Alert: {response[:100]}")

        if self._send_fn and self._config.target_conversation_id:
            try:
                await self._send_fn(self._config.target_conversation_id, response)
            except Exception as e:
                logger.error("heartbeat_delivery_error", error=str(e))
        elif not self._config.target_conversation_id:
            logger.warning("heartbeat_no_target", msg="TODERO_HEARTBEAT_TARGET_CONVERSATION not set")

    def is_within_active_hours(self, now: datetime | None = None) -> bool:
        """Check if current time is within the configured active window.

        Supports cross-midnight windows (e.g., 22:00 - 06:00).
        """
        if now is None:
            now = datetime.now(timezone.utc)

        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(self._config.timezone)
            local_now = now.astimezone(tz)
        except Exception:
            local_now = now

        current = local_now.time()
        start = self._config.active_hours_start
        end = self._config.active_hours_end

        if start <= end:
            # Normal window: e.g., 09:00 - 22:00
            return start <= current < end
        else:
            # Cross-midnight: e.g., 22:00 - 06:00
            return current >= start or current < end

    @staticmethod
    def is_heartbeat_ok(text: str) -> bool:
        """Return True if the response is a HEARTBEAT_OK acknowledgement."""
        normalized = text.strip().rstrip(".")
        return normalized == HEARTBEAT_OK_TOKEN

    async def _check_duplicate(self, text: str) -> bool:
        """Return True if the same text was sent within the duplicate window."""
        state = await self._store.get_heartbeat_state()
        if not state or not state.get("last_heartbeat_text"):
            return False

        if state["last_heartbeat_text"].strip() != text.strip():
            return False

        last_at = state.get("last_heartbeat_at")
        if not last_at:
            return False

        try:
            last_dt = datetime.fromisoformat(last_at)
            elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
            return elapsed < _DUPLICATE_WINDOW_SECONDS
        except (ValueError, TypeError):
            return False


def _is_content_empty(content: str) -> bool:
    """Return True if content is effectively empty (only whitespace, comments, headers)."""
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("<!--"):
            # Check for end of HTML comment
            if "-->" in stripped and not any(
                c for c in stripped.replace("-->", "").strip()
                if c not in "#- "
            ):
                continue
            return False
    return True
