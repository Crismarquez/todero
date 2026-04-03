"""Email service: IMAP reading + SMTP sending.

Validates credentials on connect, provides read_items() for indexing,
and send_email() for write operations.
"""

from __future__ import annotations

import asyncio
import email as email_lib
import imaplib
import smtplib
import ssl
from email.mime.text import MIMEText
from typing import AsyncIterator

import structlog

from todero.services.base import AuthenticationError

logger = structlog.get_logger()

_AUTH_ERRORS = ("LOGIN failed", "AUTHENTICATE failed", "authentication failed",
                "Invalid credentials", "Username and Password not accepted",
                "AUTHENTICATIONFAILED", "535")


def _is_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(e.lower() in msg for e in _AUTH_ERRORS)


class EmailService:
    """Email integration via IMAP (read) + SMTP (send)."""

    service_type = "email"

    def __init__(self) -> None:
        self._credentials: dict = {}

    def _is_oauth(self) -> bool:
        return bool(self._credentials.get("access_token"))

    async def connect(self, credentials: dict) -> bool:
        """Validate IMAP credentials. Returns True if login succeeds."""
        self._credentials = credentials
        try:
            await asyncio.to_thread(self._imap_login)
            return True
        except Exception as e:
            logger.warning("email_connect_failed", error=str(e))
            return False

    def _imap_login(self) -> None:
        host = self._credentials.get("imap_host", "imap.gmail.com")
        port = int(self._credentials.get("imap_port", 993))
        imap = imaplib.IMAP4_SSL(host, port)
        if self._is_oauth():
            from todero.auth.oauth import build_xoauth2_string
            auth_str = build_xoauth2_string(
                self._credentials["username"],
                self._credentials["access_token"],
            )
            imap.authenticate("XOAUTH2", lambda _: auth_str)
        else:
            imap.login(
                self._credentials.get("username", ""),
                self._credentials.get("password", ""),
            )
        imap.logout()

    async def validate(self) -> bool:
        if not self._credentials:
            return False
        return await self.connect(self._credentials)

    async def read_items(self, cursor: dict | None = None) -> AsyncIterator[dict]:
        items = await asyncio.to_thread(self._fetch_emails, cursor)
        for item in items:
            yield item

    def _fetch_emails(self, cursor: dict | None) -> list[dict]:
        host = self._credentials.get("imap_host", "imap.gmail.com")
        port = int(self._credentials.get("imap_port", 993))
        username = self._credentials.get("username", "")
        results: list[dict] = []
        try:
            imap = imaplib.IMAP4_SSL(host, port)
            if self._is_oauth():
                from todero.auth.oauth import build_xoauth2_string
                auth_str = build_xoauth2_string(username, self._credentials["access_token"])
                imap.authenticate("XOAUTH2", lambda _: auth_str)
            else:
                imap.login(username, self._credentials.get("password", ""))
            imap.select("INBOX", readonly=True)
            since_date = cursor.get("since") if cursor else None
            search_criteria = f'SINCE "{since_date}"' if since_date else "ALL"
            _, msg_nums = imap.search(None, search_criteria)
            for num in (msg_nums[0].split() or [])[-50:]:
                _, data = imap.fetch(num, "(RFC822.HEADER)")
                if data and data[0]:
                    raw = data[0][1] if isinstance(data[0], tuple) else data[0]
                    msg = email_lib.message_from_bytes(raw)
                    results.append({
                        "id": num.decode(),
                        "from": msg.get("From", ""),
                        "to": msg.get("To", ""),
                        "subject": msg.get("Subject", ""),
                        "date": msg.get("Date", ""),
                        "source": "email",
                    })
            imap.logout()
        except Exception as e:
            logger.error("email_fetch_failed", error=str(e))
        return results

    async def disconnect(self) -> None:
        pass

    async def send_email(self, to: str, subject: str, body: str) -> bool:
        """Send an email via SMTP. Returns True on success.

        Raises AuthenticationError if SMTP login fails due to invalid/expired credentials.
        """
        try:
            await asyncio.to_thread(self._smtp_send, to, subject, body)
            return True
        except AuthenticationError:
            raise
        except Exception as e:
            if _is_auth_error(e):
                raise AuthenticationError(f"Email SMTP auth failed: {e}") from e
            logger.error("email_send_failed", to=to, error=str(e))
            return False

    def _smtp_send(self, to: str, subject: str, body: str) -> None:
        host = self._credentials.get("smtp_host", "smtp.gmail.com")
        port = int(self._credentials.get("smtp_port", 587))
        username = self._credentials.get("username", "")
        msg = MIMEText(body, "plain")
        msg["Subject"] = subject
        msg["From"] = username
        msg["To"] = to
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port) as smtp:
            smtp.ehlo()
            smtp.starttls(context=context)
            if self._is_oauth():
                from todero.auth.oauth import build_xoauth2_string
                auth_str = build_xoauth2_string(username, self._credentials["access_token"])
                smtp.docmd("AUTH", f"XOAUTH2 {auth_str}")
            else:
                smtp.login(username, self._credentials.get("password", ""))
            smtp.sendmail(username, to, msg.as_string())
