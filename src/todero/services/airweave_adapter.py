"""Thin adapter to use Airweave connectors standalone (~50 LOC).

Provides the 3 constructor dependencies Airweave sources need:
- TokenProvider: wraps Todero vault credentials
- Logger: thin structlog wrapper
- HttpClient: wraps httpx.AsyncClient
"""

from __future__ import annotations

import structlog
import httpx


logger = structlog.get_logger()


class TodoeroTokenProvider:
    """Wraps Todero vault credentials as Airweave's TokenProviderProtocol."""

    def __init__(self, token: str) -> None:
        self._token = token

    async def get_token(self) -> str:
        return self._token

    @property
    def credentials(self) -> dict:
        return {"token": self._token}


class TodoeroLogger:
    """Thin wrapper matching Airweave's ContextualLogger interface."""

    def __init__(self, source_name: str) -> None:
        self._log = structlog.get_logger(source=source_name)

    def info(self, msg: str, **kwargs: object) -> None:
        self._log.info(msg, **kwargs)

    def warning(self, msg: str, **kwargs: object) -> None:
        self._log.warning(msg, **kwargs)

    def error(self, msg: str, **kwargs: object) -> None:
        self._log.error(msg, **kwargs)

    def debug(self, msg: str, **kwargs: object) -> None:
        self._log.debug(msg, **kwargs)


class TodoeroHttpClient:
    """Wraps httpx.AsyncClient to match Airweave's AirweaveHttpClient interface."""

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=30.0)

    async def get(self, url: str, **kwargs: object) -> httpx.Response:
        return await self._client.get(url, **kwargs)

    async def post(self, url: str, **kwargs: object) -> httpx.Response:
        return await self._client.post(url, **kwargs)

    async def close(self) -> None:
        await self._client.aclose()
