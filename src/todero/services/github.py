"""GitHub service: REST API reading + write operations.

Validates GitHub token on connect, provides read_items() for indexing,
and write operations (comment on PR, create issue) for agent actions.
"""

from __future__ import annotations

from typing import AsyncIterator

import httpx
import structlog

from todero.services.base import AuthenticationError

logger = structlog.get_logger()

_GITHUB_API = "https://api.github.com"


class GitHubService:
    """GitHub integration via REST API."""

    service_type = "github"

    def __init__(self) -> None:
        self._credentials: dict = {}
        self._client: httpx.AsyncClient | None = None

    def _make_client(self) -> httpx.AsyncClient:
        token = self._credentials.get("token", "")
        return httpx.AsyncClient(
            base_url=_GITHUB_API,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30.0,
        )

    async def connect(self, credentials: dict) -> bool:
        """Validate GitHub token via /user. Returns True if valid."""
        self._credentials = credentials
        if self._client:
            await self._client.aclose()
        self._client = self._make_client()
        try:
            resp = await self._client.get("/user")
            return resp.status_code == 200
        except Exception as e:
            logger.warning("github_connect_failed", error=str(e))
            return False

    async def validate(self) -> bool:
        if not self._client:
            return False
        try:
            resp = await self._client.get("/user")
            return resp.status_code == 200
        except Exception:
            return False

    async def read_items(self, cursor: dict | None = None) -> AsyncIterator[dict]:
        """Yield GitHub issues assigned to the authenticated user."""
        if not self._client:
            return
        try:
            page = 1
            while True:
                resp = await self._client.get(
                    "/issues",
                    params={"state": "open", "page": page, "per_page": 50},
                )
                if resp.status_code != 200:
                    break
                items = resp.json()
                if not items:
                    break
                for item in items:
                    yield {
                        "id": str(item["id"]),
                        "type": "issue",
                        "title": item.get("title", ""),
                        "body": item.get("body", ""),
                        "url": item.get("html_url", ""),
                        "repo": (item.get("repository") or {}).get("full_name", ""),
                        "state": item.get("state", ""),
                        "created_at": item.get("created_at", ""),
                        "source": "github",
                    }
                page += 1
        except Exception as e:
            logger.error("github_read_failed", error=str(e))

    async def disconnect(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _check_auth(self, resp: httpx.Response) -> None:
        """Raise AuthenticationError on 401/403 responses."""
        if resp.status_code in (401, 403):
            raise AuthenticationError(
                f"GitHub API returned {resp.status_code}: {resp.text[:200]}"
            )

    async def comment_on_pr(self, repo: str, pr_number: int, body: str) -> bool:
        """Add a comment on a PR/issue. Returns True on success.

        Raises AuthenticationError if token is invalid/expired.
        """
        if not self._client:
            return False
        try:
            resp = await self._client.post(
                f"/repos/{repo}/issues/{pr_number}/comments",
                json={"body": body},
            )
            self._check_auth(resp)
            return resp.status_code == 201
        except AuthenticationError:
            raise
        except Exception as e:
            logger.error("github_comment_failed", repo=repo, pr=pr_number, error=str(e))
            return False

    async def create_issue(self, repo: str, title: str, body: str) -> dict:
        """Create a new issue. Returns issue dict or empty dict on error.

        Raises AuthenticationError if token is invalid/expired.
        """
        if not self._client:
            return {}
        try:
            resp = await self._client.post(
                f"/repos/{repo}/issues",
                json={"title": title, "body": body},
            )
            self._check_auth(resp)
            if resp.status_code == 201:
                return resp.json()
            return {}
        except AuthenticationError:
            raise
        except Exception as e:
            logger.error("github_create_issue_failed", repo=repo, error=str(e))
            return {}
