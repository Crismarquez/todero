"""SQLite async database store.

Schema and CRUD operations translated from NanoClaw's db.ts patterns.
All relational state lives here; vector search is in Vespa.
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    channel_type TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    context TEXT,
    last_message_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(channel_type, channel_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK(role IN ('user', 'agent')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS service_accounts (
    id TEXT PRIMARY KEY,
    service_type TEXT NOT NULL CHECK(service_type IN ('email', 'github', 'notion')),
    display_name TEXT NOT NULL,
    encrypted_credentials BLOB NOT NULL,
    salt BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'auth_failed', 'disabled')),
    sync_cursor TEXT,
    last_sync_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS authorized_users (
    id TEXT PRIMARY KEY,
    platform_user_id TEXT NOT NULL,
    channel_type TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    is_owner INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(platform_user_id, channel_type)
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    instruction TEXT NOT NULL,
    schedule_type TEXT NOT NULL CHECK(schedule_type IN ('cron', 'interval', 'once')),
    schedule_value TEXT NOT NULL,
    target_conversation_id TEXT NOT NULL REFERENCES conversations(id),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'paused', 'completed', 'failed')),
    last_run_at TEXT,
    last_run_result TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS automation_rules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    trigger_service_id TEXT NOT NULL REFERENCES service_accounts(id),
    trigger_condition TEXT NOT NULL,
    action_instruction TEXT NOT NULL,
    notify_conversation_id TEXT NOT NULL REFERENCES conversations(id),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'paused')),
    last_triggered_at TEXT,
    trigger_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_entries (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    action_type TEXT NOT NULL,
    service TEXT,
    conversation_id TEXT REFERENCES conversations(id),
    summary TEXT NOT NULL,
    details TEXT,
    status TEXT NOT NULL DEFAULT 'success'
);
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_entries(timestamp);

CREATE TABLE IF NOT EXISTS heartbeat_state (
    id TEXT PRIMARY KEY DEFAULT 'singleton',
    last_heartbeat_text TEXT,
    last_heartbeat_at TEXT,
    last_ok_at TEXT
);

CREATE TABLE IF NOT EXISTS gateway_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    is_sensitive INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uuid() -> str:
    return str(uuid.uuid4())


class Store:
    """Async SQLite store for all Todero relational state."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self._db_path))
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(_SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    @property
    def db(self) -> aiosqlite.Connection:
        assert self._db is not None, "Store not connected"
        return self._db

    # --- Conversations ---

    async def get_or_create_conversation(
        self, channel_type: str, channel_id: str, display_name: str = ""
    ) -> dict:
        row = await self.db.execute_fetchall(
            "SELECT * FROM conversations WHERE channel_type = ? AND channel_id = ?",
            (channel_type, channel_id),
        )
        if row:
            return dict(row[0])
        conv_id = _uuid()
        now = _now()
        await self.db.execute(
            "INSERT INTO conversations (id, channel_type, channel_id, display_name, created_at) VALUES (?, ?, ?, ?, ?)",
            (conv_id, channel_type, channel_id, display_name, now),
        )
        await self.db.commit()
        return {
            "id": conv_id,
            "channel_type": channel_type,
            "channel_id": channel_id,
            "display_name": display_name,
            "context": None,
            "last_message_at": None,
            "created_at": now,
        }

    async def get_conversation(self, conv_id: str) -> dict | None:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        )
        return dict(rows[0]) if rows else None

    async def update_conversation_context(self, conv_id: str, context: str) -> None:
        await self.db.execute(
            "UPDATE conversations SET context = ? WHERE id = ?", (context, conv_id)
        )
        await self.db.commit()

    # --- Messages ---

    async def store_message(
        self,
        conversation_id: str,
        sender_id: str,
        sender_name: str,
        role: str,
        content: str,
    ) -> str:
        msg_id = _uuid()
        now = _now()
        await self.db.execute(
            "INSERT INTO messages (id, conversation_id, sender_id, sender_name, role, content, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (msg_id, conversation_id, sender_id, sender_name, role, content, now),
        )
        await self.db.execute(
            "UPDATE conversations SET last_message_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        await self.db.commit()
        return msg_id

    async def get_recent_messages(self, conversation_id: str, limit: int = 20) -> list[dict]:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at DESC LIMIT ?",
            (conversation_id, limit),
        )
        return [dict(r) for r in reversed(rows)]

    # --- Service Accounts ---

    async def create_service_account(
        self,
        service_type: str,
        display_name: str,
        encrypted_credentials: bytes,
        salt: bytes,
    ) -> str:
        sa_id = _uuid()
        now = _now()
        await self.db.execute(
            "INSERT INTO service_accounts (id, service_type, display_name, encrypted_credentials, salt, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sa_id, service_type, display_name, encrypted_credentials, salt, now, now),
        )
        await self.db.commit()
        return sa_id

    async def get_service_accounts(self, status: str | None = None) -> list[dict]:
        if status:
            rows = await self.db.execute_fetchall(
                "SELECT * FROM service_accounts WHERE status = ?", (status,)
            )
        else:
            rows = await self.db.execute_fetchall("SELECT * FROM service_accounts")
        return [dict(r) for r in rows]

    async def get_service_account(self, sa_id: str) -> dict | None:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM service_accounts WHERE id = ?", (sa_id,)
        )
        return dict(rows[0]) if rows else None

    async def update_service_account_status(self, sa_id: str, status: str) -> None:
        await self.db.execute(
            "UPDATE service_accounts SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), sa_id),
        )
        await self.db.commit()

    async def update_service_account_credentials(
        self, sa_id: str, encrypted_credentials: bytes, salt: bytes
    ) -> None:
        await self.db.execute(
            "UPDATE service_accounts SET encrypted_credentials = ?, salt = ?, status = 'active', updated_at = ? WHERE id = ?",
            (encrypted_credentials, salt, _now(), sa_id),
        )
        await self.db.commit()

    async def update_sync_cursor(self, sa_id: str, cursor: dict) -> None:
        await self.db.execute(
            "UPDATE service_accounts SET sync_cursor = ?, last_sync_at = ?, updated_at = ? WHERE id = ?",
            (json.dumps(cursor), _now(), _now(), sa_id),
        )
        await self.db.commit()

    async def delete_service_account(self, sa_id: str) -> None:
        await self.db.execute(
            "UPDATE service_accounts SET status = 'disabled', updated_at = ? WHERE id = ?",
            (_now(), sa_id),
        )
        await self.db.commit()

    # --- Authorized Users ---

    async def add_authorized_user(
        self, platform_user_id: str, channel_type: str, display_name: str, is_owner: bool = False
    ) -> str:
        user_id = _uuid()
        await self.db.execute(
            "INSERT OR REPLACE INTO authorized_users (id, platform_user_id, channel_type, display_name, is_owner, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, platform_user_id, channel_type, display_name, int(is_owner), _now()),
        )
        await self.db.commit()
        return user_id

    async def remove_authorized_user(self, platform_user_id: str, channel_type: str) -> None:
        await self.db.execute(
            "DELETE FROM authorized_users WHERE platform_user_id = ? AND channel_type = ?",
            (platform_user_id, channel_type),
        )
        await self.db.commit()

    async def is_authorized(self, platform_user_id: str, channel_type: str) -> bool:
        rows = await self.db.execute_fetchall(
            "SELECT 1 FROM authorized_users WHERE platform_user_id = ? AND channel_type = ?",
            (platform_user_id, channel_type),
        )
        return len(rows) > 0

    async def is_owner(self, platform_user_id: str, channel_type: str) -> bool:
        rows = await self.db.execute_fetchall(
            "SELECT 1 FROM authorized_users WHERE platform_user_id = ? AND channel_type = ? AND is_owner = 1",
            (platform_user_id, channel_type),
        )
        return len(rows) > 0

    async def get_authorized_users(self) -> list[dict]:
        rows = await self.db.execute_fetchall("SELECT * FROM authorized_users")
        return [dict(r) for r in rows]

    # --- Scheduled Tasks ---

    async def create_scheduled_task(
        self,
        name: str,
        instruction: str,
        schedule_type: str,
        schedule_value: str,
        target_conversation_id: str,
    ) -> str:
        task_id = _uuid()
        await self.db.execute(
            "INSERT INTO scheduled_tasks (id, name, instruction, schedule_type, schedule_value, target_conversation_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, name, instruction, schedule_type, schedule_value, target_conversation_id, _now()),
        )
        await self.db.commit()
        return task_id

    async def get_scheduled_tasks(self, status: str | None = None) -> list[dict]:
        if status:
            rows = await self.db.execute_fetchall(
                "SELECT * FROM scheduled_tasks WHERE status = ?", (status,)
            )
        else:
            rows = await self.db.execute_fetchall("SELECT * FROM scheduled_tasks")
        return [dict(r) for r in rows]

    async def update_scheduled_task_status(self, task_id: str, status: str) -> None:
        await self.db.execute(
            "UPDATE scheduled_tasks SET status = ? WHERE id = ?", (status, task_id)
        )
        await self.db.commit()

    async def update_scheduled_task_run(
        self, task_id: str, result: str, next_run_at: str | None = None
    ) -> None:
        await self.db.execute(
            "UPDATE scheduled_tasks SET last_run_at = ?, last_run_result = ?, next_run_at = ? WHERE id = ?",
            (_now(), result, next_run_at, task_id),
        )
        await self.db.commit()

    # --- Automation Rules ---

    async def create_automation_rule(
        self,
        name: str,
        trigger_service_id: str,
        trigger_condition: str,
        action_instruction: str,
        notify_conversation_id: str,
    ) -> str:
        rule_id = _uuid()
        await self.db.execute(
            "INSERT INTO automation_rules (id, name, trigger_service_id, trigger_condition, action_instruction, notify_conversation_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rule_id, name, trigger_service_id, trigger_condition, action_instruction, notify_conversation_id, _now()),
        )
        await self.db.commit()
        return rule_id

    async def get_automation_rules(self, status: str | None = None) -> list[dict]:
        if status:
            rows = await self.db.execute_fetchall(
                "SELECT * FROM automation_rules WHERE status = ?", (status,)
            )
        else:
            rows = await self.db.execute_fetchall("SELECT * FROM automation_rules")
        return [dict(r) for r in rows]

    async def update_automation_rule_status(self, rule_id: str, status: str) -> None:
        await self.db.execute(
            "UPDATE automation_rules SET status = ? WHERE id = ?", (status, rule_id)
        )
        await self.db.commit()

    async def record_automation_trigger(self, rule_id: str) -> None:
        await self.db.execute(
            "UPDATE automation_rules SET last_triggered_at = ?, trigger_count = trigger_count + 1 WHERE id = ?",
            (_now(), rule_id),
        )
        await self.db.commit()

    async def delete_automation_rule(self, rule_id: str) -> None:
        await self.db.execute("DELETE FROM automation_rules WHERE id = ?", (rule_id,))
        await self.db.commit()

    # --- Audit Entries ---

    async def append_audit_entry(
        self,
        action_type: str,
        summary: str,
        service: str | None = None,
        conversation_id: str | None = None,
        details: dict | None = None,
        status: str = "success",
    ) -> str:
        entry_id = _uuid()
        await self.db.execute(
            "INSERT INTO audit_entries (id, timestamp, action_type, service, conversation_id, summary, details, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry_id,
                _now(),
                action_type,
                service,
                conversation_id,
                summary,
                json.dumps(details) if details else None,
                status,
            ),
        )
        await self.db.commit()
        return entry_id

    async def query_audit_entries(
        self, limit: int = 50, action_type: str | None = None, since: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM audit_entries WHERE 1=1"
        params: list = []
        if action_type:
            query += " AND action_type = ?"
            params.append(action_type)
        if since:
            query += " AND timestamp >= ?"
            params.append(since)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        rows = await self.db.execute_fetchall(query, params)
        return [dict(r) for r in rows]

    # --- Heartbeat State ---

    async def get_heartbeat_state(self) -> dict | None:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM heartbeat_state WHERE id = 'singleton'"
        )
        return dict(rows[0]) if rows else None

    async def upsert_heartbeat_state(
        self, text: str | None = None, is_ok: bool = False
    ) -> None:
        now = _now()
        state = await self.get_heartbeat_state()
        if state is None:
            await self.db.execute(
                "INSERT INTO heartbeat_state (id, last_heartbeat_text, last_heartbeat_at, last_ok_at) VALUES ('singleton', ?, ?, ?)",
                (text, now if text else None, now if is_ok else None),
            )
        else:
            if is_ok:
                await self.db.execute(
                    "UPDATE heartbeat_state SET last_ok_at = ? WHERE id = 'singleton'",
                    (now,),
                )
            else:
                await self.db.execute(
                    "UPDATE heartbeat_state SET last_heartbeat_text = ?, last_heartbeat_at = ? WHERE id = 'singleton'",
                    (text, now),
                )
        await self.db.commit()

    # --- Gateway Config ---

    async def get_config(self, key: str) -> str | None:
        rows = await self.db.execute_fetchall(
            "SELECT value FROM gateway_config WHERE key = ?", (key,)
        )
        return rows[0]["value"] if rows else None

    async def set_config(self, key: str, value: str, is_sensitive: bool = False) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO gateway_config (key, value, is_sensitive, updated_at) VALUES (?, ?, ?, ?)",
            (key, value, int(is_sensitive), _now()),
        )
        await self.db.commit()

    async def delete_config(self, key: str) -> None:
        await self.db.execute("DELETE FROM gateway_config WHERE key = ?", (key,))
        await self.db.commit()
