"""Startup service connection prompts — DEPRECATED.

This module's functionality has been replaced by the gateway web UI (Feature 002).
Service connections are now managed via the web dashboard at /dashboard.
This file is kept as a no-op to avoid import errors in any code that references it.
"""
from __future__ import annotations


async def prompt_service_connections(*args, **kwargs) -> None:
    """No-op. Service connections are now handled via the gateway web UI."""
    pass
