"""Service protocol for third-party service integrations.

Each service (email, github, notion) implements this protocol
for both read operations (via Airweave connectors) and write operations.
"""

from typing import Any, AsyncIterator, Protocol


class AuthenticationError(Exception):
    """Raised when a service operation fails due to expired or invalid credentials."""


class Service(Protocol):
    """Protocol for service account integrations."""

    service_type: str

    async def connect(self, credentials: dict) -> bool:
        """Authenticate with the service. Returns True if successful."""
        ...

    async def validate(self) -> bool:
        """Check if current credentials are still valid."""
        ...

    async def read_items(self, cursor: dict | None = None) -> AsyncIterator[dict]:
        """Yield content items since cursor for indexing."""
        ...

    async def disconnect(self) -> None:
        """Clean up connections."""
        ...
