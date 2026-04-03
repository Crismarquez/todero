"""Notion service: API reading + page creation/update.

Validates API key on connect, provides read_items() for indexing,
and write operations (create/update page) for agent actions.
"""

from __future__ import annotations

from typing import AsyncIterator

import httpx
import structlog

from todero.services.base import AuthenticationError

logger = structlog.get_logger()

_NOTION_API = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"


class NotionService:
    """Notion integration via official REST API."""

    service_type = "notion"

    def __init__(self) -> None:
        self._credentials: dict = {}
        self._client: httpx.AsyncClient | None = None

    def _make_client(self) -> httpx.AsyncClient:
        api_key = self._credentials.get("api_key", "")
        return httpx.AsyncClient(
            base_url=_NOTION_API,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Notion-Version": _NOTION_VERSION,
                "Content-Type": "application/json",
            },
            timeout=30.0,
        )

    async def connect(self, credentials: dict) -> bool:
        """Validate Notion API key via /users/me. Returns True if valid."""
        self._credentials = credentials
        if self._client:
            await self._client.aclose()
        self._client = self._make_client()
        try:
            resp = await self._client.get("/users/me")
            return resp.status_code == 200
        except Exception as e:
            logger.warning("notion_connect_failed", error=str(e))
            return False

    async def validate(self) -> bool:
        if not self._client:
            return False
        try:
            resp = await self._client.get("/users/me")
            return resp.status_code == 200
        except Exception:
            return False

    async def read_items(self, cursor: dict | None = None) -> AsyncIterator[dict]:
        """Yield Notion pages from search."""
        if not self._client:
            return
        try:
            start_cursor = cursor.get("notion_cursor") if cursor else None
            while True:
                body: dict = {"page_size": 50}
                if start_cursor:
                    body["start_cursor"] = start_cursor
                resp = await self._client.post("/search", json=body)
                if resp.status_code != 200:
                    break
                data = resp.json()
                for page in data.get("results", []):
                    title = ""
                    for prop in page.get("properties", {}).values():
                        if prop.get("type") == "title":
                            titles = prop.get("title", [])
                            if titles:
                                title = titles[0].get("plain_text", "")
                                break
                    yield {
                        "id": page.get("id", ""),
                        "type": "page",
                        "title": title,
                        "url": page.get("url", ""),
                        "created_time": page.get("created_time", ""),
                        "last_edited_time": page.get("last_edited_time", ""),
                        "source": "notion",
                    }
                if not data.get("has_more"):
                    break
                start_cursor = data.get("next_cursor")
        except Exception as e:
            logger.error("notion_read_failed", error=str(e))

    async def disconnect(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _check_auth(self, resp: httpx.Response) -> None:
        """Raise AuthenticationError on 401 responses."""
        if resp.status_code == 401:
            raise AuthenticationError(
                f"Notion API returned 401: {resp.text[:200]}"
            )

    async def create_page(self, parent_id: str, title: str, content: str) -> dict:
        """Create a new Notion page. Returns page dict or empty dict on error.

        Raises AuthenticationError if API key is invalid/expired.
        """
        if not self._client:
            return {}
        try:
            body = {
                "parent": {"page_id": parent_id},
                "properties": {
                    "title": {
                        "title": [{"type": "text", "text": {"content": title}}]
                    }
                },
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [{"type": "text", "text": {"content": content}}]
                        },
                    }
                ],
            }
            resp = await self._client.post("/pages", json=body)
            self._check_auth(resp)
            if resp.status_code == 200:
                return resp.json()
            return {}
        except AuthenticationError:
            raise
        except Exception as e:
            logger.error("notion_create_page_failed", parent_id=parent_id, error=str(e))
            return {}

    async def update_page(self, page_id: str, content: str) -> bool:
        """Append content blocks to a page. Returns True on success.

        Raises AuthenticationError if API key is invalid/expired.
        """
        if not self._client:
            return False
        try:
            body = {
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [{"type": "text", "text": {"content": content}}]
                        },
                    }
                ]
            }
            resp = await self._client.patch(f"/blocks/{page_id}/children", json=body)
            self._check_auth(resp)
            return resp.status_code == 200
        except AuthenticationError:
            raise
        except Exception as e:
            logger.error("notion_update_page_failed", page_id=page_id, error=str(e))
            return False
