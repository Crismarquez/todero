"""Task scheduler: APScheduler wrapper for user-defined scheduled tasks.

Supports cron, interval, and one-time triggers.
Tasks are persisted in SQLite and restored on startup.
When a task fires, a synthetic agent invocation runs the instruction
and delivers the result to the target conversation.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog
from apscheduler import AsyncScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from todero.channels.base import IncomingMessage
from todero.db.store import Store
from todero.audit.log import AuditLog

logger = structlog.get_logger()


def _parse_trigger(schedule_type: str, schedule_value: str) -> Any:
    """Parse schedule_type + value into an APScheduler trigger."""
    if schedule_type == "cron":
        parts = schedule_value.split()
        if len(parts) != 5:
            raise ValueError(f"Cron needs 5 fields (min hour dom mon dow), got: {schedule_value}")
        return CronTrigger(
            minute=parts[0], hour=parts[1], day=parts[2],
            month=parts[3], day_of_week=parts[4],
        )
    if schedule_type == "interval":
        return IntervalTrigger(minutes=int(schedule_value))
    if schedule_type == "once":
        return DateTrigger(run_date=datetime.fromisoformat(schedule_value))
    raise ValueError(f"Unknown schedule type: {schedule_type}")


class TaskScheduler:
    """Wraps APScheduler for user-defined scheduled tasks."""

    def __init__(
        self,
        store: Store,
        audit: AuditLog,
        scheduler: AsyncScheduler,
    ) -> None:
        self._store = store
        self._audit = audit
        self._scheduler = scheduler
        self._agent_fn: Any = None  # set after agent is created
        self._send_fn: Any = None

    def set_handler(self, agent_fn: Any, send_fn: Any) -> None:
        """Set the agent message handler and channel send function."""
        self._agent_fn = agent_fn
        self._send_fn = send_fn

    async def load_tasks(self) -> int:
        """Restore persisted active tasks into APScheduler. Returns count loaded."""
        tasks = await self._store.get_scheduled_tasks(status="active")
        count = 0
        for task in tasks:
            try:
                trigger = _parse_trigger(task["schedule_type"], task["schedule_value"])
                await self._scheduler.add_schedule(
                    self._run_task,
                    trigger,
                    id=f"task_{task['id']}",
                    kwargs={"task_id": task["id"]},
                )
                count += 1
            except Exception as e:
                logger.error("load_task_failed", task_id=task["id"], error=str(e))
        if count:
            logger.info("tasks_loaded", count=count)
        return count

    async def schedule(
        self,
        name: str,
        instruction: str,
        schedule_type: str,
        schedule_value: str,
        conversation_id: str,
    ) -> str:
        """Create and schedule a new task. Returns task ID."""
        trigger = _parse_trigger(schedule_type, schedule_value)
        task_id = await self._store.create_scheduled_task(
            name=name,
            instruction=instruction,
            schedule_type=schedule_type,
            schedule_value=schedule_value,
            target_conversation_id=conversation_id,
        )
        await self._scheduler.add_schedule(
            self._run_task,
            trigger,
            id=f"task_{task_id}",
            kwargs={"task_id": task_id},
        )
        await self._audit.log("scheduled_task", f"Created task: {name} ({schedule_type}: {schedule_value})")
        logger.info("task_scheduled", id=task_id, name=name)
        return task_id

    async def cancel(self, task_id: str) -> None:
        """Cancel a scheduled task."""
        try:
            await self._scheduler.remove_schedule(f"task_{task_id}")
        except Exception:
            pass
        await self._store.update_scheduled_task_status(task_id, "completed")
        await self._audit.log("scheduled_task", f"Cancelled task {task_id}")

    async def list_tasks(self) -> list[dict]:
        return await self._store.get_scheduled_tasks()

    async def _run_task(self, task_id: str) -> None:
        """Callback fired by APScheduler when a task is due."""
        tasks = await self._store.get_scheduled_tasks()
        task = next((t for t in tasks if t["id"] == task_id), None)
        if not task or task["status"] != "active":
            return
        if not self._agent_fn:
            logger.warning("task_no_handler", task_id=task_id)
            return

        conv = await self._store.get_conversation(task["target_conversation_id"])
        if not conv:
            logger.error("task_conv_not_found", task_id=task_id)
            await self._store.update_scheduled_task_run(task_id, "error: conversation not found")
            return

        msg = IncomingMessage(
            channel_type=conv["channel_type"],
            channel_id=conv["channel_id"],
            sender_id="scheduler",
            sender_name="Scheduled Task",
            text=task["instruction"],
        )

        try:
            await self._agent_fn(msg)
            await self._store.update_scheduled_task_run(task_id, "success")
            await self._audit.log("scheduled_task", f"Executed: {task['name']}")
        except Exception as e:
            logger.error("task_execution_failed", task_id=task_id, error=str(e))
            await self._store.update_scheduled_task_run(task_id, f"error: {e}")
            await self._audit.log("scheduled_task", f"Task failed: {task['name']}: {e}", status="failed")
            if self._send_fn:
                await self._send_fn(
                    conv["channel_id"],
                    f"Scheduled task **{task['name']}** failed: {e}",
                )
