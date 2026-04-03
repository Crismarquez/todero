"""OAuth 2.0 flows for Gmail, Notion, and GitHub.

Each run_*_oauth() function:
1. Starts a temporary local HTTP server on localhost
2. Opens the browser with the authorization URL
3. Waits for the OAuth callback (code + state)
4. Exchanges the code for tokens via httpx
5. Returns the credential dict ready for vault storage
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import webbrowser
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import structlog

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Callback server (asyncio stdlib — no extra dependencies)
# ---------------------------------------------------------------------------

class _CallbackServer:
    """Minimal HTTP server that captures a single OAuth callback GET request."""

    _HTML_SUCCESS = (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n"
        b"<html><body style='font-family:sans-serif;text-align:center;padding:60px'>"
        b"<h2>Authorization complete</h2>"
        b"<p>You can close this window and return to the terminal.</p>"
        b"</body></html>"
    )

    def __init__(self, port: int) -> None:
        self.port = port
        self._params: dict[str, str] = {}
        self._event = asyncio.Event()
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", self.port
        )

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def wait(self, timeout: int = 300) -> dict[str, str] | None:
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout)
            return self._params
        except asyncio.TimeoutError:
            return None

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            data = await reader.read(4096)
            request_line = data.split(b"\r\n")[0].decode(errors="replace")
            # GET /oauth/callback?code=...&state=... HTTP/1.1
            parts = request_line.split(" ")
            if len(parts) >= 2:
                path = parts[1]
                qs = urlparse(path).query
                raw = parse_qs(qs)
                self._params = {k: v[0] for k, v in raw.items()}
            writer.write(self._HTML_SUCCESS)
            await writer.drain()
        finally:
            writer.close()
            self._event.set()


# ---------------------------------------------------------------------------
# Google OAuth (Gmail)
# ---------------------------------------------------------------------------

_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

_GMAIL_SCOPES = [
    "https://mail.google.com/",  # Full IMAP/SMTP access (required for XOAUTH2)
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
    "openid",
    "email",
]


async def run_google_oauth(
    client_id: str,
    client_secret: str,
    port: int,
    base_url: str,
) -> dict | None:
    """
    Full Google OAuth 2.0 flow.
    Returns credential dict: {service_type, access_token, refresh_token, email}
    """
    if not client_id or not client_secret:
        print("    GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set in .env — skipping")
        return None

    # Desktop app OAuth requires plain http://localhost:{port} (no path)
    redirect_uri = f"http://localhost:{port}"
    state = secrets.token_urlsafe(16)

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(_GMAIL_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    auth_url = f"{_GOOGLE_AUTH_URL}?{urlencode(params)}"

    server = _CallbackServer(port)
    await server.start()
    try:
        print(f"    Opening browser...")
        webbrowser.open(auth_url)
        print(f"    Waiting for authorization (5 min timeout)...")

        cb = await server.wait(timeout=300)
        if cb is None:
            print("    Timed out waiting for Google authorization.")
            return None
        if cb.get("state") != state:
            print("    OAuth state mismatch — possible CSRF. Aborting.")
            return None
        if "error" in cb:
            print(f"    Google authorization denied: {cb['error']}")
            return None

        code = cb["code"]
    finally:
        await server.stop()

    # Exchange code for tokens
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code != 200:
            logger.error("google_token_exchange_failed", status=resp.status_code, body=resp.text)
            print(f"    Token exchange failed: {resp.status_code}")
            return None
        tokens = resp.json()

        # Fetch email address
        email = ""
        try:
            info_resp = await client.get(
                _GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            email = info_resp.json().get("email", "")
        except Exception:
            pass

    return {
        "service_type": "email",
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token", ""),
        "token_expiry": tokens.get("expires_in", 3600),
        "client_id": client_id,
        "client_secret": client_secret,
        "email": email,
        # IMAP/SMTP connection info
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "username": email,
    }


async def refresh_google_token(credentials: dict) -> dict:
    """Refresh an expired Google access token. Returns updated credentials dict."""
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "client_id": credentials["client_id"],
                "client_secret": credentials["client_secret"],
                "refresh_token": credentials["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        tokens = resp.json()
    return {
        **credentials,
        "access_token": tokens["access_token"],
        "token_expiry": tokens.get("expires_in", 3600),
    }


def build_xoauth2_string(email: str, access_token: str) -> str:
    """Build the XOAUTH2 base64 string for IMAP/SMTP authentication."""
    raw = f"user={email}\x01auth=Bearer {access_token}\x01\x01"
    return base64.b64encode(raw.encode()).decode()


# ---------------------------------------------------------------------------
# Notion OAuth
# ---------------------------------------------------------------------------

_NOTION_AUTH_URL = "https://api.notion.com/v1/oauth/authorize"
_NOTION_TOKEN_URL = "https://api.notion.com/v1/oauth/token"


async def run_notion_oauth(
    client_id: str,
    client_secret: str,
    port: int,
    base_url: str,
) -> dict | None:
    """
    Full Notion OAuth flow.
    Returns credential dict: {service_type, access_token, workspace_id, workspace_name}
    """
    if not client_id or not client_secret:
        print("    NOTION_CLIENT_ID / NOTION_CLIENT_SECRET not set in .env — skipping")
        return None

    redirect_uri = f"http://localhost:{port}"
    state = secrets.token_urlsafe(16)

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "owner": "user",
        "state": state,
    }
    auth_url = f"{_NOTION_AUTH_URL}?{urlencode(params)}"

    server = _CallbackServer(port)
    await server.start()
    try:
        print(f"    Opening browser...")
        webbrowser.open(auth_url)
        print(f"    Waiting for authorization (5 min timeout)...")

        cb = await server.wait(timeout=300)
        if cb is None:
            print("    Timed out waiting for Notion authorization.")
            return None
        if cb.get("state") != state:
            print("    OAuth state mismatch — possible CSRF. Aborting.")
            return None
        if "error" in cb:
            print(f"    Notion authorization denied: {cb['error']}")
            return None

        code = cb["code"]
    finally:
        await server.stop()

    # Exchange code for token
    credentials_b64 = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _NOTION_TOKEN_URL,
            headers={
                "Authorization": f"Basic {credentials_b64}",
                "Content-Type": "application/json",
            },
            content=json.dumps({
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            }),
        )
        if resp.status_code != 200:
            logger.error("notion_token_exchange_failed", status=resp.status_code, body=resp.text)
            print(f"    Token exchange failed: {resp.status_code}")
            return None
        data = resp.json()

    return {
        "service_type": "notion",
        "api_key": data["access_token"],
        "workspace_id": data.get("workspace_id", ""),
        "workspace_name": data.get("workspace_name", ""),
        "bot_id": data.get("bot_id", ""),
    }


# ---------------------------------------------------------------------------
# GitHub OAuth (optional — alternative to PAT)
# ---------------------------------------------------------------------------

_GITHUB_AUTH_URL = "https://github.com/login/oauth/authorize"
_GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
_GITHUB_USER_URL = "https://api.github.com/user"


async def run_github_oauth(
    client_id: str,
    client_secret: str,
    port: int,
    base_url: str,
) -> dict | None:
    """
    Full GitHub OAuth flow.
    Returns credential dict: {service_type, token, username}
    """
    if not client_id or not client_secret:
        print("    GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET not set in .env — skipping")
        return None

    redirect_uri = f"http://localhost:{port}"
    state = secrets.token_urlsafe(16)

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "repo read:user",
        "state": state,
    }
    auth_url = f"{_GITHUB_AUTH_URL}?{urlencode(params)}"

    server = _CallbackServer(port)
    await server.start()
    try:
        print(f"    Opening browser...")
        webbrowser.open(auth_url)
        print(f"    Waiting for authorization (5 min timeout)...")

        cb = await server.wait(timeout=300)
        if cb is None:
            print("    Timed out waiting for GitHub authorization.")
            return None
        if cb.get("state") != state:
            print("    OAuth state mismatch — possible CSRF. Aborting.")
            return None
        if "error" in cb:
            print(f"    GitHub authorization denied: {cb['error']}")
            return None

        code = cb["code"]
    finally:
        await server.stop()

    # Exchange code for token
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _GITHUB_TOKEN_URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        if resp.status_code != 200:
            print(f"    Token exchange failed: {resp.status_code}")
            return None
        data = resp.json()
        token = data.get("access_token", "")
        if not token:
            print(f"    No access_token in response: {data}")
            return None

        # Fetch username
        username = ""
        try:
            user_resp = await client.get(
                _GITHUB_USER_URL,
                headers={"Authorization": f"Bearer {token}"},
            )
            username = user_resp.json().get("login", "")
        except Exception:
            pass

    return {
        "service_type": "github",
        "token": token,
        "username": username,
    }
