"""User authorization allowlist management.

Only authorized users (owner + explicitly added users) can interact
with Todero. The owner manages the allowlist via chat commands.
"""

from todero.db.store import Store


class Allowlist:
    """Manages the authorized user allowlist backed by SQLite."""

    def __init__(self, store: Store) -> None:
        self._store = store

    async def is_authorized(self, platform_user_id: str, channel_type: str) -> bool:
        return await self._store.is_authorized(platform_user_id, channel_type)

    async def is_owner(self, platform_user_id: str, channel_type: str) -> bool:
        return await self._store.is_owner(platform_user_id, channel_type)

    async def authorize_user(
        self, platform_user_id: str, channel_type: str, display_name: str
    ) -> str:
        return await self._store.add_authorized_user(
            platform_user_id, channel_type, display_name, is_owner=False
        )

    async def remove_user(self, platform_user_id: str, channel_type: str) -> None:
        await self._store.remove_authorized_user(platform_user_id, channel_type)

    async def set_owner(
        self, platform_user_id: str, channel_type: str, display_name: str
    ) -> str:
        return await self._store.add_authorized_user(
            platform_user_id, channel_type, display_name, is_owner=True
        )

    async def list_users(self) -> list[dict]:
        return await self._store.get_authorized_users()
