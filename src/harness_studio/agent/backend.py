"""The agent runtime: one execution of the tool loop, start to finish.

This is the single runtime both front ends share::

                 Agent Runtime
                 /           \
              Chat            A2A

``Agent.run`` is one independent execution. It builds its messages from the
instruction, the caller-supplied context, any conversation ``history`` handed in
for this run, the profile's skills and tools, runs the multi-step tool loop and
returns the result. The agent itself keeps nothing between runs — whoever wants
continuity owns it and passes it back in (that is
:class:`~harness_studio.agent.session.ChatSession` for chat; an A2A task passes nothing,
so tasks never share context).

Persistence is likewise not the runtime's business: it holds a
:class:`~harness_studio.agent.memory.store.MemoryStore` and asks it for prompt sections
and tools. With the null store — ``chat --no-memory`` and every A2A task — that
is nothing at all, and no file is read or written.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from harness_studio.chat_types import AGENT_SYSTEM_TEMPLATE
from harness_studio.components import format_text
from harness_studio import json_schema
from harness_studio.agent.config import AgentConfig
from harness_studio.agent.control import StopController
from harness_studio.agent.llm import LLMClient, LocalRuleClient, OpenAICompatibleChatClient
from harness_studio.agent.logging import RunLogger, estimate_tokens
from harness_studio.agent.memory.store import MemoryStore, NullMemoryStore
from harness_studio.agent.messages import Message, text_content, tool_image_message
from harness_studio.agent.skills.loader import SkillLoader
from harness_studio.agent.tools import default_tools
from harness_studio.agent.tools.base import ToolContext, ToolRegistry

if TYPE_CHECKING:
    from harness_studio.agent.mcp.manager import McpView


ConfirmCallback = Callable[[str, dict[str, Any]], bool]


class StructuredOutputError(RuntimeError):
    """The final answer did not parse as JSON, or did not match ``output_schema``."""


@dataclass(slots=True)
class RunResult:
    """The outcome of one execution.

    ``text`` is always set (it is what a human or a text-only caller reads).
    ``data`` holds the validated JSON value when the caller asked for structured
    output with an ``output_schema``, and is ``None`` otherwise.
    """

    text: str
    data: Any | None = None

    def __str__(self) -> str:
        return self.text


@dataclass(slots=True)
class _Execution:
    """Per-run state. Created in ``run`` and discarded when it returns."""

    messages: list[Message] = field(default_factory=list)
    approved: bool = False


class Agent:
    def __init__(
        self,
        config: AgentConfig,
        skills: SkillLoader,
        tools: ToolRegistry | None = None,
        llm: LLMClient | None = None,
        confirm: ConfirmCallback | None = None,
        stop: StopController | None = None,
        core_tools: set[str] | None = None,
        memory: MemoryStore | None = None,
        mcp: "McpView | None" = None,
    ) -> None:
        self.config = config
        self.skills = skills
        # No store means "remember nothing" — never a silent fallback to disk.
        self.memory: MemoryStore = memory or NullMemoryStore()
        # ``core_tools`` is a per-agent allowlist for the built-in core tools.
        # Skill script tools are always registered.
        self.tools = tools or default_tools(core_tools)
        for tool in self.skills.load_tools():
            if tool.name not in self.tools.names():
                self.tools.register(tool)
        # Memory tools exist only when the store persists something.
        for tool in self.memory.tools():
            self.tools.register(tool)
        # MCP servers selected by the profile: their tools, plus the generic
        # resource tools when any of them offers resources.
        self.mcp = mcp
        self._mcp_tool_names: list[str] = []
        self._register_mcp_tools()
        self.llm = llm or self._default_llm(config)
        self.last_usage = {}
        self.confirm = confirm or (lambda _name, _args: True)
        self.stop = stop or StopController(config.stop_hotkey)
        self.logger = RunLogger(config.log_dir or (config.workspace / "logs")) if config.enable_logging else None

    def run(
        self,
        instruction: str,
        context: dict[str, Any] | None = None,
        output_schema: dict[str, Any] | None = None,
        history: Sequence[Message] | None = None,
    ) -> RunResult:
        """Execute one task and return its result.

        ``context`` is situational data supplied by the caller for this execution
        only; it is rendered into the prompt and never persisted. When
        ``output_schema`` is given the final answer must be JSON matching it, and
        ``StructuredOutputError`` is raised when it is not.

        ``history`` is earlier conversation the caller wants this run to see. The
        agent copies it, never mutates it, and keeps nothing afterwards: a caller
        that wants continuity (chat) owns the transcript and hands it back each
        turn, and a caller that wants isolation (an A2A task) simply passes
        nothing.
        """

        execution = _Execution(messages=self.prepare_messages(instruction, context, output_schema, history))
        final = self._loop(execution)
        if self.logger:
            self.logger.log_conversation("final_answer", content=final)
        if output_schema is None:
            return RunResult(final)
        return self._structured_result(final, output_schema)

    def prepare_messages(self, instruction, context=None, output_schema=None, history=None, *,
                         tool_names: set[str] | None = None, skill_prompts=None, memory_sections=None,
                         system_template=AGENT_SYSTEM_TEMPLATE, instructions="") -> list[Message]:
        """Build the initial conversation for either execution frontend."""
        if self.mcp is not None and self.mcp.refresh():
            self._register_mcp_tools()
        prompt = self._compose_prompt(instruction, context)
        if self.logger:
            self.logger.log_conversation("user_message", content=prompt)

        if skill_prompts is None:
            skill_prompts = [skill.as_prompt() for skill in self.skills.select_for_text(prompt)]
        messages = [self._system_prompt(skill_prompts, output_schema, conversational=bool(history),
                                        tool_names=tool_names, memory_sections=memory_sections,
                                        template=system_template, instructions=instructions)]
        # A system message inside the caller's history would fight the one above.
        messages.extend(
            message for message in (history or ()) if message.role != "system"
        )
        messages.append(Message(role="user", content=prompt))
        return messages

    def model_step(self, messages: list[Message], step: int, *, tool_names: set[str] | None = None,
                   extra_tools=(), model: str | None = None) -> Message:
        tools = self.tools if tool_names is None else self.tools.restricted_to(tool_names)
        if extra_tools:
            names = set(tools.names())
            if names.intersection(tool.name for tool in extra_tools):
                raise ValueError("ノードツールと既存ツールの名前が重複しています")
            if tools is self.tools:
                tools = tools.restricted_to(names)
            for tool in extra_tools:
                tools.register(tool)
        model = model or self.config.model
        response = self.llm.complete(model, messages, tools)
        calls = self._normalize_tool_calls(response.get("tool_calls", []))
        content = response.get("content", "").strip()
        self.last_usage = self._usage(response, messages, content, calls)
        if self.logger:
            self.logger.log_conversation("assistant_message", content=content, tool_calls=calls, step=step)
            self.logger.log_usage("llm_usage", self.last_usage,
                                  model=model, step=step)
        return Message(role="assistant", content=content, tool_calls=calls)

    def tool_step(self, call, execution=None, *, tool_names: set[str] | None = None):
        output, images = self._run_tool(execution or _Execution(), call["name"], call["arguments"], tool_names)
        return Message(role="tool", content=f"[{call['name']}]\n{output}", tool_call_id=call["id"]), images

    def _loop(self, execution: _Execution) -> str:
        """Run the multi-step tool loop and return the final assistant text."""

        messages = execution.messages
        final = ""
        self.stop.reset()
        self.stop.arm()
        try:
            for step in range(max(self.config.max_tool_steps, 1)):
                if self.stop.triggered:
                    return self._stop_message()
                try:
                    response = self.model_step(messages, step + 1)
                except RuntimeError as exc:
                    if self.logger:
                        self.logger.log_conversation("llm_error", error=str(exc))
                    return f"LLM request failed: {exc}"

                tool_calls = response.tool_calls
                content = response.content
                if not tool_calls:
                    final = content
                    break

                messages.append(response)
                pending_images: list[tuple[str, str]] = []
                stopped = False
                for call in tool_calls:
                    if stopped or self.stop.triggered:
                        # Fill remaining tool calls with a stop result so the
                        # conversation stays well-formed.
                        stopped = True
                        if self.logger:
                            self.logger.log_tool(
                                "tool_stopped", tool=call["name"], arguments=call.get("arguments", {})
                            )
                        messages.append(
                            Message(
                                role="tool",
                                content=f"[{call['name']}]\nStopped by user (hotkey {self.stop.hotkey}).",
                                tool_call_id=call["id"],
                            )
                        )
                        continue
                    reply, images = self.tool_step(call, execution)
                    messages.append(reply)
                    pending_images.extend((call["name"], uri) for uri in images)
                if stopped:
                    return self._stop_message()
                # Tool messages cannot carry images in the OpenAI chat format, so image
                # outputs are forwarded in a follow-up user message after all tool replies.
                if pending_images:
                    messages.append(tool_image_message(pending_images))
            else:
                final = f"Stopped after {self.config.max_tool_steps} tool step(s)."
        finally:
            self.stop.disarm()
        return final or "(no response)"

    # --- structured output ---------------------------------------------------

    def _structured_result(self, final: str, output_schema: dict[str, Any]) -> RunResult:
        parsed = _parse_json(final)
        if parsed is _INVALID:
            raise StructuredOutputError(
                "The agent's final answer was not valid JSON, but an output_schema was "
                f"requested. Answer: {final[:500]}"
            )
        errors = json_schema.validate(parsed, output_schema)
        if errors:
            raise StructuredOutputError(
                "The agent's final answer did not match output_schema: " + "; ".join(errors[:10])
            )
        return RunResult(json.dumps(parsed, ensure_ascii=False), data=parsed)

    # --- prompt assembly -----------------------------------------------------

    @staticmethod
    def _compose_prompt(instruction: str, context: dict[str, Any] | None) -> str:
        instruction = (instruction or "").strip()
        if not context:
            return instruction
        rendered = json.dumps(context, ensure_ascii=False, indent=2, default=str)
        return f"{instruction}\n\n## Context (JSON, provided for this task only)\n{rendered}"

    def _system_prompt(
        self,
        skill_prompts: list[str],
        output_schema: dict[str, Any] | None = None,
        conversational: bool = False,
        tool_names: set[str] | None = None,
        memory_sections=None,
        template=AGENT_SYSTEM_TEMPLATE,
        instructions="",
    ) -> Message:
        tools = self.tools if tool_names is None else self.tools.restricted_to(tool_names)
        skill_text = "\n\n".join(skill_prompts) or "(no matching skills)"
        opening = (
            "You are Little Agent. You are in a conversation: earlier turns are above, "
            "so resolve references against them."
            if conversational
            else "You are Little Agent, a task runner. You are given one task, with "
            "everything you need to do it."
        )
        memory = self.memory.sections() if memory_sections is None else memory_sections
        mcp = self.mcp.sections() if self.mcp is not None else ()
        schema = ""
        if output_schema is not None:
            schema = (
                "\n\n## Required output format\n"
                "Your FINAL message must be a single JSON value that validates against this "
                "JSON Schema. Output the JSON only: no prose, no explanation, no code fences.\n"
                + json.dumps(output_schema, ensure_ascii=False)
            )
        content = format_text(template, {
            "opening": opening, "workspace": str(self.config.workspace), "tools": tools.descriptions(),
            "readable_paths": _paths_text(self.config.readable_paths), "writable_paths": _paths_text(self.config.writable_paths),
            "skills": skill_text, "memory": "".join(f"\n\n## {h}\n{b}" for h, b in memory),
            "mcp": "".join(f"\n\n## {h}\n{b}" for h, b in mcp), "schema": schema,
            "instructions": "\n\n" + instructions if instructions else ""})
        return Message(role="system", content=content)

    # --- tools ---------------------------------------------------------------

    def _register_mcp_tools(self) -> None:
        for name in self._mcp_tool_names:
            self.tools.unregister(name)
        self._mcp_tool_names = []
        if self.mcp is None:
            return
        for tool in self.mcp.tools():
            if tool.name not in self.tools.names():
                self.tools.register(tool)
                self._mcp_tool_names.append(tool.name)

    def _run_tool(
        self, execution: _Execution, name: str, arguments: dict[str, Any], tool_names: set[str] | None = None
    ) -> tuple[str, tuple[str, ...]]:
        if (tool_names is not None and name not in tool_names) or name not in self.tools.names():
            if self.logger:
                self.logger.log_tool("tool_unknown", tool=name, arguments=arguments)
            return f"Unknown tool: {name}", ()
        tool = self.tools.get(name)
        if self.config.require_confirmation and tool.requires_confirmation and not execution.approved:
            if not self.confirm(name, arguments):
                if self.logger:
                    self.logger.log_tool("tool_cancelled", tool=name, arguments=arguments)
                return "Cancelled by user.", ()
            # Approval covers the rest of this execution only.
            execution.approved = True
        context = ToolContext(
            workspace=self.config.workspace,
            readable_paths=self.config.readable_paths,
            writable_paths=self.config.writable_paths,
            require_confirmation=self.config.require_confirmation,
        )
        try:
            result = tool.run(context, **arguments)
        except Exception as exc:  # noqa: BLE001 - surfaced to the model as tool failure text.
            if self.logger:
                self.logger.log_tool("tool_error", tool=name, arguments=arguments, error=str(exc))
            return f"Tool failed: {exc}", ()
        prefix = "OK" if result.ok else "ERROR"
        output = f"{prefix}: {result.content}"
        if self.logger:
            self.logger.log_tool(
                "tool_result",
                tool=name,
                arguments=arguments,
                ok=result.ok,
                content=result.content,
                images=len(result.images),
            )
        return output, result.images

    @staticmethod
    def _normalize_tool_calls(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized = []
        for index, call in enumerate(tool_calls, start=1):
            arguments = call.get("arguments") or {}
            normalized.append(
                {
                    "id": str(call.get("id") or f"call_{index}"),
                    "name": str(call.get("name") or ""),
                    "arguments": arguments if isinstance(arguments, dict) else {},
                }
            )
        return [call for call in normalized if call["name"]]

    def _stop_message(self) -> str:
        return f"Stopped by user (hotkey {self.stop.hotkey})."

    @staticmethod
    def _usage(
        response: dict[str, Any],
        messages: list[Message],
        content: str,
        tool_calls: list[dict[str, Any]],
    ) -> dict[str, object]:
        usage = response.get("usage") or {}
        if isinstance(usage, dict) and usage:
            try:
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                total_tokens = int(usage.get("total_tokens") or prompt_tokens + completion_tokens)
            except (TypeError, ValueError, OverflowError):
                pass
            else:
                return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens, "estimated": False}

        prompt_text = "\n".join(text_content(message.content) for message in messages)
        completion_text = content + "\n" + "\n".join(call["name"] for call in tool_calls)
        prompt_tokens = estimate_tokens(prompt_text)
        completion_tokens = estimate_tokens(completion_text)
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "estimated": True,
        }

    @staticmethod
    def _default_llm(config: AgentConfig) -> LLMClient:
        if config.openai_api_key:
            return OpenAICompatibleChatClient(
                api_key=config.openai_api_key,
                base_url=config.openai_base_url,
                timeout=config.llm_timeout_seconds,
            )
        return LocalRuleClient()


# Sentinel distinguishing "parsed to JSON null" from "did not parse".
_INVALID = object()


def _paths_text(paths: tuple[Any, ...]) -> str:
    return ", ".join(str(path) for path in paths) if paths else "(none)"


def _parse_json(raw: str) -> Any:
    """Strict JSON parse of a final answer, tolerating a fenced code block.

    Deliberately strict otherwise: a malformed answer must be rejected rather
    than repaired, so a caller asking for structured output never receives a
    guess about what the model meant.
    """

    text = (raw or "").strip()
    if text.startswith("```"):
        body = text[3:]
        if body.lower().startswith("json"):
            body = body[4:]
        end = body.rfind("```")
        text = (body[:end] if end != -1 else body).strip()
    if not text:
        return _INVALID
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return _INVALID
