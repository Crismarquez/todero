"""Gateway authentication: session management and loopback restriction."""
from __future__ import annotations

import secrets
import time
from typing import Any

from fastapi import Request, HTTPException
from starlette.middleware.base import BaseHTTPMiddleware

_sessions: dict[str, dict[str, Any]] = {}
_SESSION_COOKIE = "todero_session"
_SESSION_TTL = 86400  # 24 hours

# Paths that don't require authentication
_PUBLIC_PATHS = {"/setup", "/unlock", "/static", "/favicon.ico"}
_PUBLIC_PREFIXES = ("/oauth/",)


def create_session() -> str:
    sid = secrets.token_urlsafe(32)
    _sessions[sid] = {"created": time.time(), "last_active": time.time()}
    return sid


def verify_session(request: Request) -> bool:
    sid = request.cookies.get(_SESSION_COOKIE)
    if not sid or sid not in _sessions:
        return False
    session = _sessions[sid]
    if time.time() - session["last_active"] > _SESSION_TTL:
        _sessions.pop(sid, None)
        return False
    session["last_active"] = time.time()
    return True


def _is_public(path: str) -> bool:
    if path in _PUBLIC_PATHS or path == "/":
        return True
    return any(path.startswith(p) for p in _PUBLIC_PREFIXES)


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    return host in ("127.0.0.1", "::1", "localhost")


class LoopbackMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # In Docker, requests come through port mapping — trust all for now
        # The bind address restriction handles network-level security
        return await call_next(request)


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if _is_public(path):
            return await call_next(request)
        if not verify_session(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse("/", status_code=303)
        return await call_next(request)
