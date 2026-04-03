"""Append-only audit log, queryable via agent.

All agent actions are logged here. The agent can query the log
via natural language (LLM translates to SQL parameters).
"""

from todero.db.store import Store


class AuditLog:
    """Append-only audit log backed by SQLite."""

    def __init__(self, store: Store) -> None:
        self._store = store

    async def log(
        self,
        action_type: str,
        summary: str,
        service: str | None = None,
        conversation_id: str | None = None,
        details: dict | None = None,
        status: str = "success",
    ) -> str:
        return await self._store.append_audit_entry(
            action_type=action_type,
            summary=summary,
            service=service,
            conversation_id=conversation_id,
            details=details,
            status=status,
        )

    async def query(
        self,
        limit: int = 50,
        action_type: str | None = None,
        since: str | None = None,
    ) -> list[dict]:
        return await self._store.query_audit_entries(
            limit=limit, action_type=action_type, since=since
        )

    async def format_entries(self, entries: list[dict]) -> str:
        """Format audit entries for chat display."""
        if not entries:
            return "No audit entries found."
        lines = []
        for e in entries:
            ts = e["timestamp"][:19].replace("T", " ")
            svc = f" [{e['service']}]" if e.get("service") else ""
            lines.append(f"- {ts}{svc} ({e['action_type']}): {e['summary']}")
        return "\n".join(lines)
