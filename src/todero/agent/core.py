"""LLM agent core loop.

Translated from NanoClaw's container/agent-runner/src/index.ts.
Message → OpenAI tool-use → execute tool → respond. In-process.
"""

from __future__ import annotations

import json
import structlog
from typing import Any

from todero.agent.loop_detection import DetectionLevel, LoopDetector
from todero.agent.prompt_builder import PromptConfig, PromptMode, build_system_prompt
from todero.agent.result_processing import truncate_result

from openai import AsyncOpenAI

from todero import config
from todero.agent.confirmation import ConfirmationManager
from todero.channels.base import IncomingMessage
from todero.db.store import Store
from todero.audit.log import AuditLog

logger = structlog.get_logger()


def _to_openai_tools(schemas: list[dict]) -> list[dict]:
    """Convert Anthropic-style tool schemas to OpenAI function-calling format."""
    tools = []
    for s in schemas:
        tools.append({
            "type": "function",
            "function": {
                "name": s["name"],
                "description": s.get("description", ""),
                "parameters": s.get("input_schema", {"type": "object", "properties": {}}),
            },
        })
    return tools


class AgentCore:
    """LLM-powered agent that processes messages using OpenAI tool-use."""

    def __init__(
        self,
        store: Store,
        audit: AuditLog,
        prompt_config: PromptConfig | None = None,
        tools: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        self._audit = audit
        self._prompt_config = prompt_config or PromptConfig(soul_dir=config.SOUL_DIR)
        self._client = AsyncOpenAI(api_key=config.OPENAI_API_KEY)
        self._tool_handlers: dict[str, Any] = tools or {}
        self._tool_schemas: list[dict] = []
        self._openai_tools: list[dict] = []
        self._send_fn: Any = None
        self._confirmation: ConfirmationManager | None = None

    def set_send_fn(self, fn: Any) -> None:
        """Set the function to send messages back to the user."""
        self._send_fn = fn

    def set_confirmation_manager(self, cm: ConfirmationManager) -> None:
        self._confirmation = cm

    def register_tools(self, schemas: list[dict], handlers: dict[str, Any]) -> None:
        """Register tool schemas and handler functions."""
        self._tool_schemas = schemas
        self._openai_tools = _to_openai_tools(schemas)
        self._tool_handlers = handlers
        self._prompt_config.tool_names = [s["name"] for s in schemas]

    async def handle_message(self, message: IncomingMessage) -> None:
        """Process an incoming message through the agent loop."""
        conv = await self._store.get_or_create_conversation(
            message.channel_type, message.channel_id, message.sender_name
        )
        conv_id = conv["id"]

        # Store incoming message
        await self._store.store_message(
            conv_id, message.sender_id, message.sender_name, "user", message.text
        )

        # Build conversation history
        recent = await self._store.get_recent_messages(conv_id, limit=20)
        system_prompt = build_system_prompt(self._prompt_config, PromptMode.FULL)
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        for m in recent:
            messages.append({
                "role": "user" if m["role"] == "user" else "assistant",
                "content": m["content"],
            })

        # Agent loop: call LLM, handle tool use, repeat until text response
        try:
            response_text = await self._run_agent_loop(messages, conv_id, message.channel_id)
        except Exception as e:
            logger.error("agent_error", error=str(e))
            response_text = f"Sorry, I encountered an error: {str(e)}"

        # Store and send response
        await self._store.store_message(conv_id, "todero", "Todero", "agent", response_text)
        if self._send_fn:
            await self._send_fn(message.channel_id, response_text)

        # Audit
        await self._audit.log(
            action_type="read_query",
            summary=f"Responded to: {message.text[:100]}",
            conversation_id=conv_id,
        )

    async def _run_agent_loop(self, messages: list[dict], conv_id: str, channel_id: str) -> str:
        """Run the agent loop with tool use until we get a text response."""
        max_iterations = 10

        detector = LoopDetector(
            repeat_warn=config.LOOP_REPEAT_WARN,
            repeat_block=config.LOOP_REPEAT_BLOCK,
            repeat_warn_write=config.LOOP_REPEAT_WARN_WRITE,
            repeat_block_write=config.LOOP_REPEAT_BLOCK_WRITE,
            pingpong_warn=config.LOOP_PINGPONG_WARN,
            pingpong_block=config.LOOP_PINGPONG_BLOCK,
            circuit_breaker_limit=config.LOOP_CIRCUIT_BREAKER,
        )

        for _ in range(max_iterations):
            kwargs: dict[str, Any] = {
                "model": config.AGENT_MODEL,
                "max_tokens": 4096,
                "messages": messages,
            }
            if self._openai_tools:
                kwargs["tools"] = self._openai_tools

            response = await self._client.chat.completions.create(**kwargs)
            choice = response.choices[0]
            message = choice.message

            logger.debug(
                "llm_response",
                finish_reason=choice.finish_reason,
                tool_calls=[tc.function.name for tc in message.tool_calls] if message.tool_calls else None,
                content_snippet=(message.content or "")[:200],
            )

            # No tool calls — return text
            if not message.tool_calls:
                return message.content or ""

            # Append assistant message with tool calls
            messages.append(message.model_dump(exclude_none=True))

            # Execute each tool call and append results
            loop_warnings: list[str] = []

            for tool_call in message.tool_calls:
                fn = tool_call.function
                try:
                    args = json.loads(fn.arguments) if fn.arguments else {}
                except json.JSONDecodeError:
                    args = {}

                # Loop detection — check BEFORE execution
                detection = detector.check(fn.name, args)

                if detection.level == DetectionLevel.BLOCK:
                    logger.warning("loop_blocked", tool=fn.name, reason=detection.reason)
                    result = {"status": "error", "message": detection.reason}
                else:
                    if detection.level == DetectionLevel.WARN:
                        loop_warnings.append(detection.reason)
                        logger.info("loop_warning", tool=fn.name, reason=detection.reason)

                    # Inject conversation context for tools that need it
                    if fn.name in ("schedule_task", "create_rule"):
                        args["_conversation_id"] = conv_id

                    result = await self._execute_tool(fn.name, args, conv_id, channel_id)
                    detector.record_result(fn.name, args, result)

                # Truncate result before serialization
                result = truncate_result(
                    result,
                    max_data_chars=config.RESULT_MAX_DATA_CHARS,
                    max_error_chars=config.RESULT_MAX_ERROR_CHARS,
                )

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(result),
                })

            # Append loop warnings after all tool results (OpenAI API ordering)
            if loop_warnings:
                messages.append({
                    "role": "system",
                    "content": "[Loop detection] " + " | ".join(loop_warnings),
                })

        return "I've reached the maximum number of steps for this request."

    def _describe_tool(self, tool_name: str, tool_input: dict) -> str:
        """Human-readable description of a tool call for the confirmation prompt."""
        if tool_name == "email_send":
            preview = str(tool_input.get("body", ""))[:200]
            return (
                f"Send email\n"
                f"**To:** {tool_input.get('to', '?')}\n"
                f"**Subject:** {tool_input.get('subject', '?')}\n"
                f"**Preview:** {preview}"
            )
        return f"Execute **{tool_name}**\nParameters: {tool_input}"

    async def _execute_tool(
        self, tool_name: str, tool_input: dict, conv_id: str, channel_id: str
    ) -> dict:
        """Execute a tool, requesting confirmation for HIGH_RISK actions (T032)."""
        handler = self._tool_handlers.get(tool_name)
        if not handler:
            return {"status": "error", "message": f"Unknown tool: {tool_name}"}

        # T032: HIGH_RISK confirmation gate
        if self._confirmation and self._confirmation.is_high_risk(tool_name):
            description = self._describe_tool(tool_name, tool_input)
            await self._audit.log(
                action_type="write_action",
                summary=f"Confirmation requested for: {tool_name}",
                conversation_id=conv_id,
                details={"tool": tool_name, "input": tool_input},
                status="pending_confirmation",
            )
            confirmed = await self._confirmation.request_confirmation(
                channel_id, tool_name, description, self._send_fn
            )
            if not confirmed:
                await self._audit.log(
                    action_type="write_action",
                    summary=f"Owner rejected: {tool_name}",
                    conversation_id=conv_id,
                    details={"tool": tool_name},
                    status="rejected",
                )
                return {"status": "cancelled", "message": "Action cancelled by owner."}

            await self._audit.log(
                action_type="write_action",
                summary=f"Owner confirmed: {tool_name}",
                conversation_id=conv_id,
                status="confirmed",
            )

        # Execute the tool
        try:
            result = await handler(tool_input)
            is_read = any(k in tool_name for k in ("read", "list", "search", "query"))
            await self._audit.log(
                action_type="read_query" if is_read else "write_action",
                summary=f"Tool: {tool_name}",
                conversation_id=conv_id,
                details={"tool": tool_name, "input": tool_input},
                status="success" if result.get("status") == "ok" else "failed",
            )
            return result
        except Exception as e:
            logger.error("tool_error", tool=tool_name, error=str(e))
            await self._audit.log(
                action_type="write_action",
                summary=f"Tool error: {tool_name}",
                conversation_id=conv_id,
                details={"error": str(e)},
                status="failed",
            )
            return {"status": "error", "message": str(e)}

    def build_prompt(self, mode: PromptMode, **kwargs: Any) -> str:
        """Build a system prompt for the given mode. Convenience for external callers."""
        return build_system_prompt(self._prompt_config, mode, **kwargs)

    async def run_heartbeat(self, system_prompt: str, heartbeat_prompt: str) -> str:
        """Run a heartbeat invocation. Returns raw response text.

        Unlike handle_message, this does not store messages or send responses.
        The caller (HeartbeatRunner) handles delivery and persistence.
        """
        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": heartbeat_prompt},
        ]
        return await self._run_agent_loop(messages, conv_id="__heartbeat__", channel_id="")
