"""Tool-call loop detection to prevent runaway agent behaviour.

Detects three patterns:
1. **Repeat** — same tool + same args called repeatedly.
2. **Ping-pong** — two tools alternating with identical results (A→B→A→B).
3. **Circuit breaker** — total tool calls exceed a hard cap.

Write-tools (email_send, etc.) use *lower* thresholds than read-tools.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from typing import Any


class DetectionLevel(Enum):
    OK = "ok"
    WARN = "warn"
    BLOCK = "block"


@dataclass(frozen=True)
class DetectionResult:
    level: DetectionLevel
    reason: str
    detector: str  # "repeat" | "pingpong" | "circuit_breaker" | ""


_OK = DetectionResult(DetectionLevel.OK, "", "")

WRITE_TOOLS: set[str] = {
    "email_send",
    "github_comment",
    "notion_create_page",
    "add_credentials",
    "remove_credentials",
    "authorize_user",
    "remove_user",
    "schedule_task",
    "cancel_task",
    "create_rule",
    "delete_rule",
    "file_write",
    "file_edit",
    "exec",
}


def _call_key(tool_name: str, tool_args: dict[str, Any]) -> str:
    canonical = json.dumps(tool_args, sort_keys=True, default=str)
    raw = f"{tool_name}:{canonical}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _result_hash(result: dict[str, Any]) -> str:
    canonical = json.dumps(result, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


class LoopDetector:
    """Per-invocation detector — create one for each ``handle_message`` call."""

    def __init__(
        self,
        repeat_warn: int = 3,
        repeat_block: int = 5,
        repeat_warn_write: int = 2,
        repeat_block_write: int = 3,
        pingpong_warn: int = 2,
        pingpong_block: int = 3,
        circuit_breaker_limit: int = 15,
    ) -> None:
        self._repeat_warn = repeat_warn
        self._repeat_block = repeat_block
        self._repeat_warn_write = repeat_warn_write
        self._repeat_block_write = repeat_block_write
        self._pingpong_warn = pingpong_warn
        self._pingpong_block = pingpong_block
        self._circuit_breaker_limit = circuit_breaker_limit

        self._call_counts: dict[str, int] = defaultdict(int)
        self._call_sequence: list[str] = []
        self._result_hashes: dict[str, list[str]] = defaultdict(list)  # key -> [hash, hash, ...]
        self._pingpong_cycles: int = 0
        self._total_calls: int = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def check(self, tool_name: str, tool_args: dict[str, Any]) -> DetectionResult:
        """Check whether *tool_name(tool_args)* should be allowed.

        Call **before** executing the tool.  Returns the detection verdict.
        """
        self._total_calls += 1

        # 1. Circuit breaker
        if self._total_calls >= self._circuit_breaker_limit:
            return DetectionResult(
                DetectionLevel.BLOCK,
                f"Circuit breaker: {self._total_calls} tool calls without a final text response.",
                "circuit_breaker",
            )

        key = _call_key(tool_name, tool_args)
        self._call_counts[key] += 1
        count = self._call_counts[key]

        # 2. Repeat detection
        is_write = tool_name in WRITE_TOOLS
        warn_at = self._repeat_warn_write if is_write else self._repeat_warn
        block_at = self._repeat_block_write if is_write else self._repeat_block

        if count >= block_at:
            return DetectionResult(
                DetectionLevel.BLOCK,
                f"Blocked: {tool_name} called {count} times with identical arguments.",
                "repeat",
            )
        if count >= warn_at:
            result = DetectionResult(
                DetectionLevel.WARN,
                f"Warning: {tool_name} called {count} times with the same arguments. "
                "Consider a different approach.",
                "repeat",
            )
            self._call_sequence.append(key)
            return result

        # 3. Ping-pong detection
        self._call_sequence.append(key)
        pp = self._check_pingpong()
        if pp.level != DetectionLevel.OK:
            return pp

        return _OK

    def record_result(self, tool_name: str, tool_args: dict[str, Any], result: dict[str, Any]) -> None:
        """Record a tool result for ping-pong detection.  Call **after** execution."""
        key = _call_key(tool_name, tool_args)
        self._result_hashes[key].append(_result_hash(result))

    def reset(self) -> None:
        """Clear all state."""
        self._call_counts.clear()
        self._call_sequence.clear()
        self._result_hashes.clear()
        self._pingpong_cycles = 0
        self._total_calls = 0

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _check_pingpong(self) -> DetectionResult:
        """Detect A-B-A-B alternation with identical results."""
        seq = self._call_sequence
        if len(seq) < 4:
            return _OK

        a1, b1, a2, b2 = seq[-4], seq[-3], seq[-2], seq[-1]
        if a1 == a2 and b1 == b2 and a1 != b1:
            # Keys alternate — now check that each tool returned stable results
            # (last two results for each key must match)
            hashes_a = self._result_hashes.get(a1, [])
            hashes_b = self._result_hashes.get(b1, [])
            a_stable = len(hashes_a) >= 2 and hashes_a[-1] == hashes_a[-2]
            b_stable = len(hashes_b) >= 2 and hashes_b[-1] == hashes_b[-2]

            if a_stable and b_stable:
                self._pingpong_cycles += 1

                if self._pingpong_cycles >= self._pingpong_block:
                    return DetectionResult(
                        DetectionLevel.BLOCK,
                        "Blocked: detected repeating ping-pong pattern between two tools "
                        "with no progress.",
                        "pingpong",
                    )
                if self._pingpong_cycles >= self._pingpong_warn:
                    return DetectionResult(
                        DetectionLevel.WARN,
                        "Warning: possible ping-pong loop detected between two tools. "
                        "Try a different approach.",
                        "pingpong",
                    )

        return _OK
