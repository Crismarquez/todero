"""Tool registry for Claude tool-use.

Defines tool schemas (JSON) and handler functions that the agent can invoke.
Tools are organized by category: admin, service, search, scheduling, automation.
"""

from __future__ import annotations

from typing import Any, Callable, Awaitable

import structlog

from todero.db.store import Store
from todero.services.base import AuthenticationError
from todero.vault.credentials import Vault
from todero.auth.allowlist import Allowlist
from todero.audit.log import AuditLog

logger = structlog.get_logger()


ToolHandler = Callable[[dict], Awaitable[dict]]


def _create_service(service_type: str) -> Any:
    """Instantiate a service by type for credential validation."""
    from todero.services.email import EmailService
    from todero.services.github import GitHubService
    from todero.services.notion import NotionService

    if service_type == "email":
        return EmailService()
    if service_type == "github":
        return GitHubService()
    if service_type == "notion":
        return NotionService()
    return None


# --- Tool Schemas (Anthropic tool-use format) ---

LIST_CREDENTIALS_SCHEMA = {
    "name": "list_credentials",
    "description": "List all connected service accounts (no secrets shown)",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

LIST_USERS_SCHEMA = {
    "name": "list_users",
    "description": "List all authorized users who can interact with the agent",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

QUERY_AUDIT_LOG_SCHEMA = {
    "name": "query_audit_log",
    "description": "Query the audit log of actions taken by the agent. Can filter by action type and time range.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action_type": {
                "type": "string",
                "description": "Filter by type: read_query, write_action, scheduled_task, automation_trigger, credential_change, auth_change, system_event",
            },
            "since": {
                "type": "string",
                "description": "ISO datetime to filter entries since (e.g., '2026-03-29T00:00:00')",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum entries to return (default 20)",
            },
        },
        "required": [],
    },
}

AUTHORIZE_USER_SCHEMA = {
    "name": "authorize_user",
    "description": "Add a user to the authorized allowlist so they can interact with the agent",
    "input_schema": {
        "type": "object",
        "properties": {
            "platform_user_id": {"type": "string", "description": "Platform-specific user ID"},
            "channel_type": {"type": "string", "description": "telegram or whatsapp"},
            "display_name": {"type": "string", "description": "Human-readable name"},
        },
        "required": ["platform_user_id", "channel_type", "display_name"],
    },
}

REMOVE_USER_SCHEMA = {
    "name": "remove_user",
    "description": "Remove a user from the authorized allowlist",
    "input_schema": {
        "type": "object",
        "properties": {
            "platform_user_id": {"type": "string", "description": "Platform-specific user ID"},
            "channel_type": {"type": "string", "description": "telegram or whatsapp"},
        },
        "required": ["platform_user_id", "channel_type"],
    },
}

ADD_CREDENTIALS_SCHEMA = {
    "name": "add_credentials",
    "description": "Store credentials for a new service account (email, github, or notion). Credentials are encrypted at rest.",
    "input_schema": {
        "type": "object",
        "properties": {
            "service_type": {
                "type": "string",
                "enum": ["email", "github", "notion"],
                "description": "Type of service",
            },
            "display_name": {"type": "string", "description": "Human-readable name for this account"},
            "credentials": {
                "type": "object",
                "description": "Service-specific credentials. Email: {imap_host, imap_port, smtp_host, smtp_port, username, password}. GitHub: {token, username}. Notion: {api_key}.",
            },
        },
        "required": ["service_type", "display_name", "credentials"],
    },
}

REMOVE_CREDENTIALS_SCHEMA = {
    "name": "remove_credentials",
    "description": "Remove/disable a service account",
    "input_schema": {
        "type": "object",
        "properties": {
            "service_id": {"type": "string", "description": "Service account ID to remove"},
        },
        "required": ["service_id"],
    },
}

EMAIL_SEND_SCHEMA = {
    "name": "email_send",
    "description": "Send an email from Todero's email account. HIGH RISK — requires owner confirmation before sending.",
    "input_schema": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Recipient email address"},
            "subject": {"type": "string", "description": "Email subject line"},
            "body": {"type": "string", "description": "Email body (plain text)"},
        },
        "required": ["to", "subject", "body"],
    },
}

GITHUB_COMMENT_SCHEMA = {
    "name": "github_comment",
    "description": "Add a comment to a GitHub pull request or issue.",
    "input_schema": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Repository in owner/repo format (e.g. 'octocat/hello-world')"},
            "pr_number": {"type": "integer", "description": "PR or issue number"},
            "body": {"type": "string", "description": "Comment text (Markdown supported)"},
        },
        "required": ["repo", "pr_number", "body"],
    },
}

NOTION_CREATE_PAGE_SCHEMA = {
    "name": "notion_create_page",
    "description": "Create a new page inside a Notion parent page.",
    "input_schema": {
        "type": "object",
        "properties": {
            "parent_id": {"type": "string", "description": "Parent page UUID"},
            "title": {"type": "string", "description": "New page title"},
            "content": {"type": "string", "description": "Page body content"},
        },
        "required": ["parent_id", "title", "content"],
    },
}

SCHEDULE_TASK_SCHEMA = {
    "name": "schedule_task",
    "description": (
        "Schedule a recurring or one-time task. "
        "Parse the user's natural language schedule into the appropriate type and value."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Short descriptive name for the task"},
            "instruction": {
                "type": "string",
                "description": "The instruction Todero will execute when the task fires (e.g. 'Summarize my new emails')",
            },
            "schedule_type": {
                "type": "string",
                "enum": ["cron", "interval", "once"],
                "description": "cron: 5-field cron expression. interval: minutes between runs. once: ISO datetime.",
            },
            "schedule_value": {
                "type": "string",
                "description": "Cron expr (e.g. '0 9 * * 1-5'), interval minutes (e.g. '30'), or ISO datetime (e.g. '2026-04-01T15:00:00')",
            },
        },
        "required": ["name", "instruction", "schedule_type", "schedule_value"],
    },
}

LIST_TASKS_SCHEMA = {
    "name": "list_tasks",
    "description": "List all scheduled tasks with their status and schedule.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}

CANCEL_TASK_SCHEMA = {
    "name": "cancel_task",
    "description": "Cancel/stop a scheduled task by its ID.",
    "input_schema": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task ID to cancel"},
        },
        "required": ["task_id"],
    },
}

CREATE_RULE_SCHEMA = {
    "name": "create_rule",
    "description": (
        "Create an automation rule that triggers when new content matching a condition "
        "arrives from a connected service during sync."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Short descriptive name for the rule"},
            "service_type": {
                "type": "string",
                "enum": ["email", "github", "notion"],
                "description": "Which service to monitor",
            },
            "condition": {
                "type": "string",
                "description": "Keywords to match in new content (all must appear). E.g. 'urgent', 'bug report', 'deploy failed'",
            },
            "action": {
                "type": "string",
                "description": "Instruction to execute when triggered. E.g. 'Notify me about this urgent email with a summary'",
            },
        },
        "required": ["name", "service_type", "condition", "action"],
    },
}

LIST_RULES_SCHEMA = {
    "name": "list_rules",
    "description": "List all automation rules with their status and trigger count.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}

DELETE_RULE_SCHEMA = {
    "name": "delete_rule",
    "description": "Delete an automation rule by its ID.",
    "input_schema": {
        "type": "object",
        "properties": {
            "rule_id": {"type": "string", "description": "Rule ID to delete"},
        },
        "required": ["rule_id"],
    },
}

# --- General-purpose tool schemas ---

WEB_SEARCH_SCHEMA = {
    "name": "web_search",
    "description": "Search the web for current information. Returns a list of results with titles, snippets, and URLs.",
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Natural language search query"},
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results to return (default 5, max 10)",
            },
        },
        "required": ["query"],
    },
}

WEB_FETCH_SCHEMA = {
    "name": "web_fetch",
    "description": "Fetch and extract the text content of a web page. Returns readable text from the URL.",
    "input_schema": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "URL to fetch"},
            "max_chars": {
                "type": "integer",
                "description": "Maximum characters to return (default 50000)",
            },
        },
        "required": ["url"],
    },
}

FILE_READ_SCHEMA = {
    "name": "file_read",
    "description": "Read the contents of a text file from the workspace directory.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "File path relative to workspace (e.g., 'notes/report.md')",
            },
            "max_lines": {
                "type": "integer",
                "description": "Maximum number of lines to read from the start of the file",
            },
        },
        "required": ["path"],
    },
}

FILE_WRITE_SCHEMA = {
    "name": "file_write",
    "description": "Create or overwrite a text file in the workspace directory.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "File path relative to workspace (e.g., 'notes/report.md'). Parent directories are created automatically.",
            },
            "content": {"type": "string", "description": "Text content to write"},
        },
        "required": ["path", "content"],
    },
}

FILE_EDIT_SCHEMA = {
    "name": "file_edit",
    "description": "Edit an existing text file by replacing a specific string. The old_string must match exactly (including whitespace).",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "old_string": {"type": "string", "description": "Exact text to find and replace"},
            "new_string": {"type": "string", "description": "Replacement text"},
        },
        "required": ["path", "old_string", "new_string"],
    },
}

EXEC_SCHEMA = {
    "name": "exec",
    "description": "Execute a shell command in the workspace directory. HIGH RISK — requires owner confirmation before execution.",
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to execute"},
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 30, max 300)",
            },
        },
        "required": ["command"],
    },
}

SEARCH_KNOWLEDGE_SCHEMA = {
    "name": "search_knowledge",
    "description": "Search across all indexed content from connected services (email, GitHub, Notion) using hybrid semantic + keyword search.",
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Natural language search query"},
            "source_type": {
                "type": "string",
                "enum": ["email", "github", "notion"],
                "description": "Filter by source (optional)",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum results to return (default 5)",
            },
        },
        "required": ["query"],
    },
}


def get_base_schemas() -> list[dict]:
    """Return tool schemas for the base (always-available) tools."""
    return [
        LIST_CREDENTIALS_SCHEMA,
        LIST_USERS_SCHEMA,
        QUERY_AUDIT_LOG_SCHEMA,
        AUTHORIZE_USER_SCHEMA,
        REMOVE_USER_SCHEMA,
        ADD_CREDENTIALS_SCHEMA,
        REMOVE_CREDENTIALS_SCHEMA,
        EMAIL_SEND_SCHEMA,
        GITHUB_COMMENT_SCHEMA,
        NOTION_CREATE_PAGE_SCHEMA,
        SCHEDULE_TASK_SCHEMA,
        LIST_TASKS_SCHEMA,
        CANCEL_TASK_SCHEMA,
        CREATE_RULE_SCHEMA,
        LIST_RULES_SCHEMA,
        DELETE_RULE_SCHEMA,
        SEARCH_KNOWLEDGE_SCHEMA,
        WEB_SEARCH_SCHEMA,
        WEB_FETCH_SCHEMA,
        FILE_READ_SCHEMA,
        FILE_WRITE_SCHEMA,
        FILE_EDIT_SCHEMA,
        EXEC_SCHEMA,
    ]


async def _get_service_for_type(
    store: Store, vault: Vault, service_type: str
) -> tuple[Any, dict, dict]:
    """Return (service_instance_with_creds_set, creds, service_account_row) for the first active account of that type."""
    accounts = await store.get_service_accounts(status="active")
    for sa in accounts:
        if sa["service_type"] == service_type:
            creds = vault.decrypt(sa["encrypted_credentials"], sa["salt"])
            svc = _create_service(service_type)
            if svc:
                svc._credentials = creds
            return svc, creds, sa
    return None, {}, {}


def create_base_handlers(
    store: Store,
    vault: Vault,
    allowlist: Allowlist,
    audit: AuditLog,
    pipeline: Any = None,
    task_scheduler: Any = None,
    automation_engine: Any = None,
    workspace_dir: Any = None,
) -> dict[str, ToolHandler]:
    """Create handler functions for base tools."""
    from pathlib import Path
    from todero.agent import tools_general

    _workspace = Path(workspace_dir) if workspace_dir else Path(".")

    async def list_credentials(params: dict) -> dict:
        accounts = await store.get_service_accounts()
        items = [
            {"id": a["id"], "type": a["service_type"], "name": a["display_name"], "status": a["status"]}
            for a in accounts
        ]
        return {"status": "ok", "data": items}

    async def list_users(params: dict) -> dict:
        users = await allowlist.list_users()
        items = [
            {"id": u["platform_user_id"], "channel": u["channel_type"], "name": u["display_name"], "owner": bool(u["is_owner"])}
            for u in users
        ]
        return {"status": "ok", "data": items}

    async def query_audit_log(params: dict) -> dict:
        entries = await audit.query(
            limit=params.get("limit", 20),
            action_type=params.get("action_type"),
            since=params.get("since"),
        )
        formatted = await audit.format_entries(entries)
        return {"status": "ok", "data": formatted}

    async def authorize_user(params: dict) -> dict:
        user_id = await allowlist.authorize_user(
            params["platform_user_id"], params["channel_type"], params["display_name"]
        )
        await audit.log("auth_change", f"Authorized user {params['display_name']}")
        return {"status": "ok", "data": {"user_id": user_id}}

    async def remove_user(params: dict) -> dict:
        await allowlist.remove_user(params["platform_user_id"], params["channel_type"])
        await audit.log("auth_change", f"Removed user {params['platform_user_id']}")
        return {"status": "ok", "data": "User removed"}

    async def add_credentials(params: dict) -> dict:
        # The LLM may send credentials as a nested object or as flat fields
        creds = params.get("credentials")
        if not creds or not isinstance(creds, dict):
            known_keys = {"service_type", "display_name", "credentials"}
            creds = {k: v for k, v in params.items() if k not in known_keys}
        if not creds:
            return {"status": "error", "message": "No credentials provided"}

        service_type = params.get("service_type", "")
        display_name = params.get("display_name", creds.get("username", creds.get("token", service_type)))

        # Validate credentials against the actual service before storing
        svc = _create_service(service_type)
        if svc is None:
            return {"status": "error", "message": f"Unknown service type: {service_type}. Valid types: email, github, notion"}

        ok = await svc.connect(creds)
        await svc.disconnect()
        if not ok:
            await audit.log(
                "credential_change",
                f"Failed to add {service_type} account: {display_name} — authentication failed",
                service=service_type,
                status="failed",
            )
            return {"status": "error", "message": f"Could not authenticate with {service_type}. Please check your credentials and try again."}

        encrypted, salt = vault.encrypt(creds)
        sa_id = await store.create_service_account(
            service_type=service_type,
            display_name=display_name,
            encrypted_credentials=encrypted,
            salt=salt,
        )
        await audit.log(
            "credential_change",
            f"Added {service_type} account: {display_name}",
            service=service_type,
        )

        # Trigger initial indexing sync in the background (T028)
        if pipeline is not None:
            import asyncio
            asyncio.create_task(pipeline.sync_service(sa_id, full_sync=True))

        return {"status": "ok", "data": {"service_id": sa_id, "message": f"Credentials validated and stored for {display_name}. Starting initial sync."}}

    async def remove_credentials(params: dict) -> dict:
        await store.delete_service_account(params["service_id"])
        await audit.log("credential_change", f"Removed service account {params['service_id']}")
        return {"status": "ok", "data": "Service account disabled"}

    async def _handle_auth_error(service_type: str, sa: dict, error: AuthenticationError) -> dict:
        """Mark service as auth_failed and return error response."""
        logger.warning("service_auth_failed", service=service_type, error=str(error))
        await store.update_service_account_status(sa["id"], "auth_failed")
        await audit.log(
            "credential_change",
            f"{service_type} credentials expired/invalid — account disabled",
            service=service_type,
            status="failed",
        )
        return {
            "status": "error",
            "message": (
                f"{service_type.title()} authentication failed: credentials may be expired or revoked. "
                f"Use add_credentials to re-register the {service_type} account."
            ),
        }

    async def email_send(params: dict) -> dict:
        svc, creds, sa = await _get_service_for_type(store, vault, "email")
        if svc is None:
            return {"status": "error", "message": "No email account configured. Use add_credentials first."}
        # Refresh OAuth token before sending (Google tokens expire after ~1 hour)
        if creds.get("access_token"):
            refresh_token = creds.get("refresh_token", "")
            if not refresh_token:
                logger.warning("oauth_no_refresh_token", service="email",
                               msg="No refresh_token stored — re-authorization required")
                await store.update_service_account_status(sa["id"], "auth_failed")
                return {"status": "error",
                        "message": "Gmail OAuth token expired and no refresh token available. "
                                   "Restart Todero to re-authorize Gmail."}
            try:
                from todero.auth.oauth import refresh_google_token
                creds = await refresh_google_token(creds)
                svc._credentials = creds
                encrypted, salt = vault.encrypt(creds)
                await store.update_service_account_credentials(sa["id"], encrypted, salt)
                logger.info("oauth_token_refreshed", service="email")
            except Exception as e:
                logger.error("oauth_refresh_failed", service="email", error=str(e))
                await store.update_service_account_status(sa["id"], "auth_failed")
                return {"status": "error",
                        "message": "Gmail OAuth token expired and refresh failed. "
                                   "Restart Todero to re-authorize Gmail."}
        try:
            ok = await svc.send_email(params["to"], params["subject"], params["body"])
        except AuthenticationError as e:
            return await _handle_auth_error("email", sa, e)
        if ok:
            await audit.log("write_action", f"Sent email to {params['to']}", service="email")
            return {"status": "ok", "data": f"Email sent to {params['to']}"}
        return {"status": "error", "message": "Failed to send email. Check SMTP credentials."}

    async def github_comment(params: dict) -> dict:
        svc, _, sa = await _get_service_for_type(store, vault, "github")
        if svc is None:
            return {"status": "error", "message": "No GitHub account configured. Use add_credentials first."}
        await svc.connect(svc._credentials)
        try:
            ok = await svc.comment_on_pr(params["repo"], int(params["pr_number"]), params["body"])
        except AuthenticationError as e:
            await svc.disconnect()
            return await _handle_auth_error("github", sa, e)
        await svc.disconnect()
        if ok:
            await audit.log("write_action", f"Commented on {params['repo']}#{params['pr_number']}", service="github")
            return {"status": "ok", "data": f"Comment added to {params['repo']}#{params['pr_number']}"}
        return {"status": "error", "message": "Failed to post comment. Check repo name and PR number."}

    async def notion_create_page(params: dict) -> dict:
        svc, _, sa = await _get_service_for_type(store, vault, "notion")
        if svc is None:
            return {"status": "error", "message": "No Notion account configured. Use add_credentials first."}
        await svc.connect(svc._credentials)
        try:
            page = await svc.create_page(params["parent_id"], params["title"], params["content"])
        except AuthenticationError as e:
            await svc.disconnect()
            return await _handle_auth_error("notion", sa, e)
        await svc.disconnect()
        if page:
            await audit.log("write_action", f"Created Notion page: {params['title']}", service="notion")
            return {"status": "ok", "data": {"url": page.get("url", ""), "id": page.get("id", "")}}
        return {"status": "error", "message": "Failed to create Notion page. Check parent_id and API key."}

    async def schedule_task(params: dict) -> dict:
        if task_scheduler is None:
            return {"status": "error", "message": "Scheduler not available."}
        # We need the current conversation ID so the task can deliver results here.
        # The conversation_id is stored in the params by the agent core (injected below).
        conv_id = params.get("_conversation_id", "")
        if not conv_id:
            return {"status": "error", "message": "Cannot determine target conversation."}
        try:
            task_id = await task_scheduler.schedule(
                name=params["name"],
                instruction=params["instruction"],
                schedule_type=params["schedule_type"],
                schedule_value=params["schedule_value"],
                conversation_id=conv_id,
            )
            return {"status": "ok", "data": {"task_id": task_id, "message": f"Task '{params['name']}' scheduled."}}
        except Exception as e:
            return {"status": "error", "message": f"Failed to schedule: {e}"}

    async def list_tasks(params: dict) -> dict:
        if task_scheduler is None:
            return {"status": "error", "message": "Scheduler not available."}
        tasks = await task_scheduler.list_tasks()
        items = [
            {
                "id": t["id"],
                "name": t["name"],
                "instruction": t["instruction"][:80],
                "type": t["schedule_type"],
                "value": t["schedule_value"],
                "status": t["status"],
                "last_run": t.get("last_run_at", "never"),
            }
            for t in tasks
        ]
        return {"status": "ok", "data": items}

    async def cancel_task(params: dict) -> dict:
        if task_scheduler is None:
            return {"status": "error", "message": "Scheduler not available."}
        await task_scheduler.cancel(params["task_id"])
        return {"status": "ok", "data": f"Task {params['task_id']} cancelled."}

    async def create_rule(params: dict) -> dict:
        # Find service account for this service_type
        svc, _, sa = await _get_service_for_type(store, vault, params["service_type"])
        if svc is None:
            return {"status": "error", "message": f"No {params['service_type']} account configured."}
        conv_id = params.get("_conversation_id", "")
        if not conv_id:
            return {"status": "error", "message": "Cannot determine target conversation."}
        rule_id = await store.create_automation_rule(
            name=params["name"],
            trigger_service_id=sa["id"],
            trigger_condition=params["condition"],
            action_instruction=params["action"],
            notify_conversation_id=conv_id,
        )
        await audit.log("automation_trigger", f"Created rule: {params['name']}")
        return {"status": "ok", "data": {"rule_id": rule_id, "message": f"Rule '{params['name']}' created."}}

    async def list_rules(params: dict) -> dict:
        rules = await store.get_automation_rules()
        items = [
            {
                "id": r["id"],
                "name": r["name"],
                "condition": r["trigger_condition"],
                "action": r["action_instruction"][:80],
                "status": r["status"],
                "triggers": r["trigger_count"],
                "last_triggered": r.get("last_triggered_at", "never"),
            }
            for r in rules
        ]
        return {"status": "ok", "data": items}

    async def delete_rule(params: dict) -> dict:
        await store.delete_automation_rule(params["rule_id"])
        await audit.log("automation_trigger", f"Deleted rule {params['rule_id']}")
        return {"status": "ok", "data": f"Rule {params['rule_id']} deleted."}

    async def search_knowledge(params: dict) -> dict:
        if pipeline is None:
            return {"status": "error", "message": "Indexing is not available (Vespa not configured)."}
        query = params.get("query", "")
        if not query:
            return {"status": "error", "message": "query is required"}
        source_type = params.get("source_type")
        limit = int(params.get("limit", 5))
        try:
            # Embed the query
            from openai import AsyncOpenAI
            from todero import config as _cfg
            client = AsyncOpenAI(api_key=_cfg.OPENAI_API_KEY)
            resp = await client.embeddings.create(
                model=_cfg.EMBEDDING_MODEL,
                input=[query],
                dimensions=_cfg.EMBEDDING_DIMENSIONS,
            )
            dense = resp.data[0].embedding
        except Exception as e:
            return {"status": "error", "message": f"Embedding failed: {e}"}

        results = await pipeline._vespa.search(
            query=query,
            dense_embedding=dense,
            source_type=source_type,
            limit=limit,
        )
        if not results:
            return {"status": "ok", "data": "No results found."}

        formatted = []
        for r in results:
            source = r.get("source_type", "")
            title = r.get("title", "")
            snippet = r.get("content", "")[:300]
            url = r.get("url", "")
            line = f"[{source}] {title}"
            if url:
                line += f" ({url})"
            if snippet:
                line += f"\n  {snippet}"
            formatted.append(line)
        return {"status": "ok", "data": "\n\n".join(formatted)}

    return {
        "list_credentials": list_credentials,
        "list_users": list_users,
        "query_audit_log": query_audit_log,
        "authorize_user": authorize_user,
        "remove_user": remove_user,
        "add_credentials": add_credentials,
        "remove_credentials": remove_credentials,
        "email_send": email_send,
        "github_comment": github_comment,
        "notion_create_page": notion_create_page,
        "schedule_task": schedule_task,
        "list_tasks": list_tasks,
        "cancel_task": cancel_task,
        "create_rule": create_rule,
        "list_rules": list_rules,
        "delete_rule": delete_rule,
        "search_knowledge": search_knowledge,
        "web_search": tools_general.web_search,
        "web_fetch": tools_general.web_fetch,
        "file_read": lambda params: tools_general.file_read(params, _workspace),
        "file_write": lambda params: tools_general.file_write(params, _workspace),
        "file_edit": lambda params: tools_general.file_edit(params, _workspace),
        "exec": lambda params: tools_general.exec_command(params, _workspace),
    }
