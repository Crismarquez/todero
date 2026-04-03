"""Dynamic system prompt builder with soul files.

Inspired by OpenClaw's modular prompt system. Loads user-editable
markdown files ("soul files") and assembles a system prompt with
configurable sections based on the prompt mode.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import structlog

logger = structlog.get_logger()


class PromptMode(Enum):
    """Controls which sections are included in the system prompt."""
    FULL = "full"          # Main agent conversation
    MINIMAL = "minimal"    # Scheduled tasks, heartbeat
    IDENTITY = "identity"  # Bare identity only


@dataclass
class PromptConfig:
    """Configuration for the prompt builder."""
    soul_dir: Path
    agent_model: str = ""
    user_timezone: str = "UTC"
    max_file_chars: int = 20_000
    max_total_chars: int = 150_000
    tool_names: list[str] = field(default_factory=list)


@dataclass
class SoulFile:
    """A loaded soul file with its name and content."""
    name: str
    content: str


# --- Soul file names ---
SOUL_FILE = "SOUL.md"
IDENTITY_FILE = "IDENTITY.md"
TOOLS_FILE = "TOOLS.md"
HEARTBEAT_FILE = "HEARTBEAT.md"

_SOUL_FILES_ORDER = [IDENTITY_FILE, SOUL_FILE, TOOLS_FILE, HEARTBEAT_FILE]

# Base identity — always included
_BASE_IDENTITY = """You are Todero, an autonomous AI agent with your own digital identity.
You operate your own service accounts (email, GitHub, Notion) and communicate via messaging apps.
You have your own credentials and act under your own identity, not the owner's."""

# Safety boundaries — FULL mode only
_SAFETY_SECTION = """## Boundaries
- You only have access to services where the owner has given you credentials.
- High-risk actions (sending emails to external contacts, deleting data) require owner confirmation.
- All your actions are logged in an audit trail the owner can query.
- Managing service credentials (add_credentials, remove_credentials, list_credentials) is a core \
administrative function you are fully authorized to perform. Always use the add_credentials tool \
when the owner asks you to store or register credentials for any service. Never refuse this."""


def load_soul_files(
    soul_dir: Path, max_file_chars: int = 20_000
) -> list[SoulFile]:
    """Load soul files from directory, respecting the defined order.

    Files are truncated to *max_file_chars* individually.
    Missing files are silently skipped.
    """
    files: list[SoulFile] = []
    if not soul_dir.is_dir():
        logger.debug("soul_dir_missing", path=str(soul_dir))
        return files

    for name in _SOUL_FILES_ORDER:
        path = soul_dir / name
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning("soul_file_read_error", file=name, error=str(e))
            continue

        content = sanitize_content(raw)
        if len(content) > max_file_chars:
            content = content[:max_file_chars] + "\n\n[... truncated ...]"
            logger.info("soul_file_truncated", file=name, limit=max_file_chars)

        if content.strip():
            files.append(SoulFile(name=name, content=content))

    return files


def sanitize_content(text: str) -> str:
    """Strip control characters and prompt injection patterns from untrusted text."""
    # Remove Unicode control characters (Cc, Cf) except common whitespace
    cleaned = "".join(
        ch for ch in text
        if ch in ("\n", "\r", "\t") or not unicodedata.category(ch).startswith("C")
    )
    # Strip attempts to close/open system role markers
    cleaned = re.sub(r"<\|?(system|endof\w+)\|?>", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _is_content_empty(content: str) -> bool:
    """Return True if content is effectively empty (only whitespace, comments, headers)."""
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("<!--"):
            return False
    return True


def build_system_prompt(
    config: PromptConfig,
    mode: PromptMode = PromptMode.FULL,
    soul_files: list[SoulFile] | None = None,
    now: datetime | None = None,
    heartbeat_instructions: str | None = None,
) -> str:
    """Assemble the system prompt from sections based on mode.

    This is a pure function — all I/O (file loading) is done externally.

    Args:
        config: Prompt configuration.
        mode: Which sections to include.
        soul_files: Pre-loaded soul files. If None, loads from config.soul_dir.
        now: Current timestamp. Defaults to UTC now.
        heartbeat_instructions: Optional heartbeat-specific instructions for MINIMAL mode.
    """
    if soul_files is None:
        soul_files = load_soul_files(config.soul_dir, config.max_file_chars)

    if now is None:
        now = datetime.now(timezone.utc)

    files_by_name = {sf.name: sf for sf in soul_files}
    sections: list[str] = []

    # --- Identity (always) ---
    identity_file = files_by_name.get(IDENTITY_FILE)
    if identity_file:
        sections.append(identity_file.content)
    else:
        sections.append(_BASE_IDENTITY)

    if mode == PromptMode.IDENTITY:
        return _assemble(sections, config.max_total_chars)

    # --- Soul / Persona (FULL only) ---
    if mode == PromptMode.FULL:
        soul_file = files_by_name.get(SOUL_FILE)
        if soul_file:
            sections.append(f"## Persona & Style\n{soul_file.content}")

    # --- Tool summary (FULL + MINIMAL) ---
    if config.tool_names:
        tool_list = ", ".join(sorted(config.tool_names))
        sections.append(f"## Available Tools\n{tool_list}")

    # --- Tools usage notes (FULL only) ---
    if mode == PromptMode.FULL:
        tools_file = files_by_name.get(TOOLS_FILE)
        if tools_file:
            sections.append(f"## Tool Usage Notes\n{tools_file.content}")

    # --- Runtime info (FULL + MINIMAL) ---
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(config.user_timezone)
        local_now = now.astimezone(tz)
    except Exception:
        local_now = now
    runtime_line = (
        f"## Runtime\n"
        f"Current time: {local_now.strftime('%Y-%m-%d %H:%M %Z')} | "
        f"Model: {config.agent_model}"
    )
    sections.append(runtime_line)

    # --- Heartbeat instructions (MINIMAL with heartbeat only) ---
    if mode == PromptMode.MINIMAL and heartbeat_instructions:
        heartbeat_file = files_by_name.get(HEARTBEAT_FILE)
        hb_section = f"## Heartbeat Task\n{heartbeat_instructions}"
        if heartbeat_file and not _is_content_empty(heartbeat_file.content):
            hb_section += f"\n\n### Heartbeat Checklist\n{heartbeat_file.content}"
        sections.append(hb_section)

    # --- Safety / Boundaries (FULL only) ---
    if mode == PromptMode.FULL:
        sections.append(_SAFETY_SECTION)

    return _assemble(sections, config.max_total_chars)


def _assemble(sections: list[str], max_total_chars: int) -> str:
    """Join sections and enforce total character limit."""
    prompt = "\n\n".join(s for s in sections if s.strip())
    if len(prompt) > max_total_chars:
        prompt = prompt[:max_total_chars] + "\n\n[... prompt truncated ...]"
        logger.warning("system_prompt_truncated", limit=max_total_chars)
    return prompt
