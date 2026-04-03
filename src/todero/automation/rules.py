"""Event-driven automation rules engine.

Rules are evaluated against new content after each indexing sync.
When a rule matches, its action instruction is executed via the agent core
and the owner is notified in the target conversation.
"""

from __future__ import annotations

from typing import Any

import structlog

from todero.channels.base import IncomingMessage
from todero.db.store import Store
from todero.audit.log import AuditLog

logger = structlog.get_logger()


class AutomationEngine:
    """Evaluates automation rules against new content and fires matching actions."""

    def __init__(self, store: Store, audit: AuditLog) -> None:
        self._store = store
        self._audit = audit
        self._agent_fn: Any = None
        self._send_fn: Any = None

    def set_handler(self, agent_fn: Any, send_fn: Any) -> None:
        """Set the agent message handler and channel send function."""
        self._agent_fn = agent_fn
        self._send_fn = send_fn

    async def evaluate(self, service_account_id: str, new_items: list[dict]) -> int:
        """Evaluate active rules for this service against new items.

        Returns number of rules triggered.
        """
        if not new_items:
            return 0

        rules = await self._store.get_automation_rules(status="active")
        triggered = 0

        for rule in rules:
            if rule["trigger_service_id"] != service_account_id:
                continue

            matched_item = self._find_match(rule["trigger_condition"], new_items)
            if matched_item is None:
                continue

            triggered += 1
            await self._fire_rule(rule, matched_item)

        return triggered

    def _find_match(self, condition: str, items: list[dict]) -> dict | None:
        """Return the first item matching the condition, or None.

        Uses keyword matching: all whitespace-separated tokens in the condition
        must appear somewhere in the item's searchable text.
        """
        keywords = condition.lower().split()
        if not keywords:
            return None

        for item in items:
            searchable = " ".join(
                str(v) for v in [
                    item.get("title", ""),
                    item.get("subject", ""),
                    item.get("body", ""),
                    item.get("content", ""),
                    item.get("from", ""),
                    item.get("state", ""),
                ]
            ).lower()
            if all(kw in searchable for kw in keywords):
                return item

        return None

    async def _fire_rule(self, rule: dict, item: dict) -> None:
        """Execute a matched rule's action instruction."""
        await self._store.record_automation_trigger(rule["id"])

        item_summary = (
            item.get("title") or item.get("subject") or str(item.get("id", ""))
        )[:120]

        logger.info(
            "rule_triggered",
            rule=rule["name"],
            item=item_summary,
        )

        conv = await self._store.get_conversation(rule["notify_conversation_id"])
        if not conv:
            logger.error("rule_conv_not_found", rule_id=rule["id"])
            return

        # Build the instruction with context about what triggered it
        instruction = (
            f"[Automation rule '{rule['name']}' triggered]\n"
            f"Matched item: {item_summary}\n"
            f"Action: {rule['action_instruction']}"
        )

        if self._agent_fn:
            msg = IncomingMessage(
                channel_type=conv["channel_type"],
                channel_id=conv["channel_id"],
                sender_id="automation",
                sender_name="Automation Rule",
                text=instruction,
            )
            try:
                await self._agent_fn(msg)
            except Exception as e:
                logger.error("rule_action_failed", rule=rule["name"], error=str(e))
                if self._send_fn:
                    await self._send_fn(
                        conv["channel_id"],
                        f"Automation rule **{rule['name']}** failed: {e}",
                    )

        await self._audit.log(
            "automation_trigger",
            f"Rule '{rule['name']}' fired on: {item_summary}",
        )
