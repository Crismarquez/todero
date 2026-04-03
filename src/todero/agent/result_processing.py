"""Tool result truncation to prevent context window overflow."""

from __future__ import annotations

import json


def truncate_result(
    result: dict,
    max_data_chars: int = 8000,
    max_error_chars: int = 400,
) -> dict:
    """Truncate oversized tool results before they enter the LLM context.

    Returns a shallow copy — the original dict is never mutated.
    Adds ``"truncated": True`` when any field is shortened.
    """
    out = dict(result)

    # Truncate error messages
    if out.get("status") == "error" and isinstance(out.get("message"), str):
        msg = out["message"]
        if len(msg) > max_error_chars:
            out["message"] = msg[: max_error_chars - 16] + "... [truncated]"
            out["truncated"] = True

    # Truncate data payload
    data = out.get("data")
    if data is None:
        return out

    if isinstance(data, str):
        if len(data) > max_data_chars:
            total = len(data)
            suffix = f"... [truncated, {total} chars total]"
            out["data"] = data[: max_data_chars - len(suffix)] + suffix
            out["truncated"] = True

    elif isinstance(data, list):
        serialized = json.dumps(data, default=str)
        if len(serialized) > max_data_chars:
            total = len(data)
            # Find how many items fit within budget
            shown = 0
            for i in range(total):
                partial = json.dumps(data[: i + 1], default=str)
                if len(partial) > max_data_chars - 100:  # leave room for wrapper
                    break
                shown = i + 1
            shown = max(shown, 1)  # always show at least 1
            out["data"] = {"count": total, "shown": shown, "items": data[:shown]}
            out["truncated"] = True

    elif isinstance(data, dict):
        serialized = json.dumps(data, default=str)
        if len(serialized) > max_data_chars:
            out["data"] = serialized[: max_data_chars - 16] + "... [truncated]"
            out["truncated"] = True

    return out
