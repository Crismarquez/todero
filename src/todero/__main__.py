"""Todero entry point — two-phase startup with web gateway.

Phase A: Start FastAPI gateway immediately (no prompts).
Phase B: Initialize vault, DB, agent, channels, scheduler
         (triggered by web UI password submission or TODERO_MASTER_PASSWORD env var).
"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path.cwd() / ".env")

import structlog
import uvicorn
from apscheduler import AsyncScheduler
from apscheduler.triggers.interval import IntervalTrigger

from todero import config
from todero.agent.core import AgentCore
from todero.agent.prompt_builder import PromptConfig
from todero.agent.tools import create_base_handlers, get_base_schemas
from todero.agent.confirmation import ConfirmationManager
from todero.audit.log import AuditLog
from todero.auth.allowlist import Allowlist
from todero.channels.base import IncomingMessage
from todero.db.store import Store
from todero.automation.rules import AutomationEngine
from todero.gateway.app import create_app
from todero.gateway.channel_manager import ChannelManager
from todero.indexing.pipeline import IndexingPipeline
from todero.indexing.store import VespaStore
from todero.queue.message_queue import MessageQueue
from todero.scheduler.tasks import TaskScheduler
from todero.vault.credentials import Vault

# Structured JSON logging
_LEVEL_MAP = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_log_level = _LEVEL_MAP.get(config.LOG_LEVEL.upper(), 20)

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(_log_level),
    logger_factory=structlog.PrintLoggerFactory(),
)
logging.basicConfig(format="%(message)s", level=_log_level, handlers=[logging.StreamHandler()])
logger = structlog.get_logger()

_SHUTDOWN_TIMEOUT = 10


async def main() -> None:
    config.ensure_data_dirs()
    app = create_app()

    # Shared mutable state for Phase B
    scheduler_ctx = {"scheduler": None}
    channel_manager = ChannelManager()
    app.state.channel_manager = channel_manager

    async def boot_phase_b(master_password: str) -> None:
        """Initialize all Todero components after vault is unlocked."""
        if app.state.phase_b_done:
            return

        vault = Vault(master_password)
        if not vault.verify_password(config.VAULT_SALT_PATH):
            raise ValueError("Incorrect master password")

        store = Store(config.DB_PATH)
        await store.connect()
        logger.info("database_connected", path=str(config.DB_PATH))

        audit = AuditLog(store)
        allowlist = Allowlist(store)
        confirmation = ConfirmationManager()

        vespa = VespaStore(config.VESPA_URL)
        schema_ok = await vespa.ensure_schema()
        if schema_ok:
            logger.info("vespa_ready")
        else:
            logger.warning("vespa_unavailable")

        pipeline = IndexingPipeline(store=store, vault=vault, vespa=vespa)
        automation = AutomationEngine(store=store, audit=audit)
        pipeline.set_automation_engine(automation)

        # APScheduler
        scheduler = AsyncScheduler()
        await scheduler.__aenter__()
        scheduler_ctx["scheduler"] = scheduler
        task_scheduler = TaskScheduler(store=store, audit=audit, scheduler=scheduler)

        # Agent
        prompt_config = PromptConfig(
            soul_dir=config.SOUL_DIR,
            agent_model=config.AGENT_MODEL,
            user_timezone=config.TIMEZONE,
            max_file_chars=config.PROMPT_MAX_FILE_CHARS,
            max_total_chars=config.PROMPT_MAX_TOTAL_CHARS,
        )
        agent = AgentCore(store=store, audit=audit, prompt_config=prompt_config)
        agent.set_confirmation_manager(confirmation)
        schemas = get_base_schemas()
        handlers = create_base_handlers(
            store, vault, allowlist, audit,
            pipeline=pipeline,
            task_scheduler=task_scheduler,
            automation_engine=automation,
            workspace_dir=config.WORKSPACE_DIR,
        )
        agent.register_tools(schemas, handlers)

        task_scheduler.set_handler(agent.handle_message, None)
        automation.set_handler(agent.handle_message, None)

        # Message queue
        queue = MessageQueue(max_concurrent=config.MAX_CONCURRENT_AGENTS)

        async def handle_message(msg: IncomingMessage) -> None:
            if confirmation.try_resolve(msg.channel_id, msg.text):
                return
            if not await allowlist.is_authorized(msg.sender_id, msg.channel_type):
                users = await allowlist.list_users()
                if not users:
                    await allowlist.set_owner(msg.sender_id, msg.channel_type, msg.sender_name)
                    await audit.log("auth_change", f"Auto-registered owner: {msg.sender_name}")
                    logger.info("owner_registered", user=msg.sender_name)
                else:
                    return
            await agent.handle_message(msg)

        queue.set_handler(handle_message)

        # Store references in app state
        app.state.store = store
        app.state.vault = vault
        app.state.audit = audit
        app.state.allowlist = allowlist
        app.state.agent = agent
        app.state.pipeline = pipeline
        app.state.task_scheduler = task_scheduler
        app.state.automation = automation
        app.state.queue = queue
        app.state.confirmation = confirmation
        app.state.vespa = vespa
        app.state.scheduler = scheduler

        # Auto-start Telegram if token stored in config or env
        telegram_token = config.TELEGRAM_BOT_TOKEN or await store.get_config("telegram_bot_token")
        if telegram_token:
            try:
                await channel_manager.start_telegram(telegram_token)
                if channel_manager.telegram_channel:
                    channel_manager.telegram_channel.on_message(queue.enqueue)
                    agent.set_send_fn(channel_manager.telegram_channel.send_message)
                    task_scheduler.set_handler(agent.handle_message, channel_manager.telegram_channel.send_message)
                    automation.set_handler(agent.handle_message, channel_manager.telegram_channel.send_message)
            except Exception as e:
                logger.error("telegram_autostart_failed", error=str(e))

        # Start sync schedule
        if vespa.available:
            await scheduler.add_schedule(
                pipeline.sync_all,
                IntervalTrigger(minutes=config.SYNC_INTERVAL_MINUTES),
                id="periodic_sync",
            )

        await task_scheduler.load_tasks()
        await audit.log("system_event", "Todero started")
        app.state.phase_b_done = True
        logger.info("phase_b_complete")

    app.state.boot_phase_b = boot_phase_b

    # Phase A: Auto-boot if master password is in env
    if config.TODERO_MASTER_PASSWORD:
        try:
            await boot_phase_b(config.TODERO_MASTER_PASSWORD)
            logger.info("auto_unlocked_via_env")
        except Exception as e:
            logger.error("auto_unlock_failed", error=str(e))

    # Start uvicorn
    uv_config = uvicorn.Config(
        app, host=config.GATEWAY_BIND, port=config.GATEWAY_PORT,
        log_level="warning",
    )
    server = uvicorn.Server(uv_config)

    logger.info("gateway_starting", port=config.GATEWAY_PORT, bind=config.GATEWAY_BIND)
    print(f"Todero gateway running at http://localhost:{config.GATEWAY_PORT}")

    await server.serve()

    # Shutdown
    logger.info("todero_shutting_down")
    if app.state.channel_manager:
        try:
            await app.state.channel_manager.stop_telegram()
        except Exception:
            pass
    if app.state.queue:
        await app.state.queue.shutdown()
    if app.state.vespa:
        await app.state.vespa.close()
    if app.state.audit:
        await app.state.audit.log("system_event", "Todero stopped")
    if app.state.store:
        await app.state.store.close()
    if scheduler_ctx["scheduler"]:
        await scheduler_ctx["scheduler"].__aexit__(None, None, None)
    print("Todero stopped.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
