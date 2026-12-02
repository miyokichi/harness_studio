"""Run a Harness Studio chat graph with little-agent's active profile."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from harness_studio.chat_graph import GRAPH_KERNEL, validate_cli_graph
from harness_studio.components import model_messages
from harness_studio.chat_types import (
    AGENT_SYSTEM_TEMPLATE, active_agent_card, agent_card_effect_settings, agent_card_graph_tools,
)
from harness_studio.domain import SKILL
from harness_studio.kernel import Error
from harness_studio.python_nodes import PYTHON_EFFECT
from little_agent.agent import Agent, RunResult, _Execution
from little_agent.llm import complete_text
from little_agent.messages import Message, tool_image_message
from little_agent.tools import ReadFileTool, ToolContext


def read_file_text(path, context: ToolContext):
    if not path:
        return ""
    result = ReadFileTool().run(context, path=path)
    if not result.ok:
        raise Error(result.content)
    return result.content


def read_attachment(turn, context: ToolContext):
    return dict(turn, attachment=read_file_text(turn.get("file", ""), context))


def turn_prompt(turn, demo=False, prompt=""):
    file = turn.get("file")
    context = turn.get("context")
    if file:
        context = dict(context or {}, file=file, text=turn.get("attachment", ""))
    history = [Message(role=m["role"], content=m["content"]) for m in turn.get("history", [])]
    instruction = turn.get("model_prompt", turn["message"])
    return (prompt or ("list workspace" if demo else instruction)), context, history


@dataclass(frozen=True)
class GraphTool:
    name: str
    description: str
    requires_confirmation = False
    parameters = {"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"], "additionalProperties": False}

    def run(self, context, **kwargs):
        raise Error("ノードツールはグラフの配線から実行してください")


class ChatEffects:
    """The operations exposed by chat graphs in the CLI and Studio preview."""

    def __init__(self, agent: Agent, options, *, demo=False, cli=False, restore_approval=None, node_tools=None):
        self.agent = agent
        self.options = options
        self.instructions = options["instructions"]
        self.prompt = options.get("prompt", "")
        self.model_id = options.get("model") or agent.config.model
        self.tools = None if options.get("profile_tools") else set(options["tools"])
        if cli and self.tools is not None:
            self.tools.update(options["cli_tools"])
        self.max_steps = min(options["max_steps"], max(agent.config.max_tool_steps, 1))
        self.demo = demo
        self.execution = _Execution()
        self.restore_approval = restore_approval
        self.node_tools = node_tools or {}

    def dispatch(self, op, value):
        if op == "AgentCommand":
            # The CLI dispatches slash commands before sending the turn to its graph.
            return {"tag": "turn", "value": value}
        if op == "ReadCommandMode":
            return {"tag": "disabled", "value": value}
        if op in ("ReadAttachment", "ReadFileText"):
            config = self.agent.config
            context = ToolContext(config.workspace, config.readable_paths, config.writable_paths)
            return read_file_text(value, context) if op == "ReadFileText" else read_attachment(value, context)
        if op == "AgentSkills":
            instruction, context, _ = turn_prompt(value, self.demo, self.prompt)
            text = self.agent._compose_prompt(instruction, context)
            return dict(value, skill_prompts=[skill.as_prompt() for skill in self.agent.skills.select_for_text(text)])
        if op == "AgentRecall":
            return dict(value, memory_sections=[list(section) for section in self.agent.memory.sections()])
        if op == "AgentPrepare":
            return self.prepare(value)
        if op == "LLM":
            return complete_text(self.agent.llm, self.agent.config.model, value)
        if op == "LanguageModel":
            messages = [Message(**message) for message in model_messages(value, SKILL)]
            reply = self.agent.model_step(messages, 1, tool_names=set())
            return {"text": reply.content, "role": "assistant"}
        if op == "AgentModel":
            return self.model(value)
        if op == "AgentTool":
            return self.tool(value)
        if op == "AgentSkipTool":
            return self.tool(value, skip=True)
        if op == "AgentNodeResult":
            queue, output = value
            call = queue["calls"][0]
            reply = Message(role="tool", content=output, tool_call_id=call["id"])
            return self.finish_tool(queue, reply)
        if op == "AgentToolGate":
            return {"tag": "confirm" if self.needs_approval(value) else "ready", "value": value}
        if op == "AgentApproveTool":
            call = value["calls"][0]
            approved = self.agent.confirm(call["name"], call["arguments"])
            self.execution.approved |= approved
            return {"tag": "allow" if approved else "deny", "value": value}
        if op == "AgentValidate":
            return self.finish(value).text
        if op == "AgentRemember":
            turn, answer = value
            if self.options.get("memory") and self.agent.memory.enabled:
                messages = [Message(role="user", content=turn["message"]), Message(role="assistant", content=answer)]
                self.agent.memory.learn(messages, self.agent.llm, self.agent.config.model)
            return answer
        if op == "AgentToolCatalog":
            tools = self.agent.tools if self.tools is None else self.agent.tools.restricted_to(self.tools)
            return json.dumps(tools.openai_schemas(), ensure_ascii=False, indent=2)
        if op == "AgentMcpResources":
            if "list_mcp_resources" not in self.agent.tools.names():
                return "MCP リソースを提供する接続先がありません"
            call = {"id": "resources", "name": "list_mcp_resources", "arguments": {"server": value} if value else {}}
            reply, _ = self.agent.tool_step(call, self.execution, tool_names=self.tools)
            return reply.content
        raise Error(f"little-agent に登録されていないグラフ操作: {op}")

    def needs_approval(self, value):
        call = value["calls"][0]
        name = call["name"]
        return (self.agent.config.require_confirmation and not self.execution.approved
                and (self.tools is None or name in self.tools) and name in self.agent.tools.names()
                and self.agent.tools.get(name).requires_confirmation)

    def finish(self, answer, schema=None):
        if self.agent.logger:
            self.agent.logger.log_conversation("final_answer", content=answer)
        schema = self.options.get("output_schema") if schema is None else schema
        return RunResult(answer) if schema is None else self.agent._structured_result(answer, schema)

    def prepare(self, turn):
        if self.demo and turn.get("file") and not self.prompt:
            return {"tag": "preview", "value": turn.get("attachment", "")}
        instruction, context, history = turn_prompt(turn, self.demo, self.prompt)
        messages = self.agent.prepare_messages(instruction, context, self.options.get("output_schema"), history,
                                               tool_names=self.tools, skill_prompts=turn.get("skill_prompts"),
                                               memory_sections=turn.get("memory_sections"),
                                               system_template=turn.get("system_template", AGENT_SYSTEM_TEMPLATE),
                                               instructions=self.instructions)
        state = {"step": 0, "messages": [asdict(m) for m in messages]}
        return {"tag": "model", "value": state}

    def model(self, value):
        step = value["step"] + 1
        if step > self.max_steps:
            raise Error("モデル呼び出しの上限に達しました")
        messages = [Message(**m) for m in value["messages"]]
        extra = [GraphTool(name, f"ノード {target} にテキストを渡し、その結果を返す。")
                 for name, target in self.node_tools.items()]
        reply = self.agent.model_step(messages, step, tool_names=self.tools, extra_tools=extra, model=self.model_id)
        if not reply.tool_calls:
            return {"tag": "answer", "value": reply.content or "(no response)", "usage": self.agent.last_usage}
        state = {"step": step, "calls": reply.tool_calls, "messages": [*value["messages"], asdict(reply)]}
        if self.node_tools:
            state["graph_tools"] = list(self.node_tools)
        return {"tag": "tools", "value": state, "usage": self.agent.last_usage}

    def tool(self, value, skip=False):
        call = value["calls"][0]
        if skip:
            reply = Message(role="tool", content=f"[{call['name']}]\nCancelled by user.", tool_call_id=call["id"])
            images = ()
        else:
            if self.restore_approval is not None:
                self.execution.approved = call == self.restore_approval
            reply, images = self.agent.tool_step(call, self.execution, tool_names=self.tools)
        return self.finish_tool(value, reply, images)

    def finish_tool(self, value, reply, images=()):
        call, *remaining = value["calls"]
        batch_images = [*value.get("images", []), *([call["name"], uri] for uri in images)]
        state = {"step": value["step"], "messages": [*value["messages"], asdict(reply)]}
        if remaining:
            state["calls"] = remaining
            if "graph_tools" in value:
                state["graph_tools"] = value["graph_tools"]
            if batch_images:
                state["images"] = batch_images
            return {"tag": "more", "value": state}
        if state["step"] >= self.max_steps:
            return {"tag": "limit", "value": f"Stopped after {self.max_steps} tool step(s)."}
        if batch_images:
            state["messages"].append(asdict(tool_image_message(batch_images)))
        return {"tag": "model", "value": state}


class ChatGraph:
    def __init__(self, doc):
        self.options = validate_cli_graph(doc)
        self.doc = doc

    @classmethod
    def load(cls, path: Path):
        return cls(json.loads(path.read_text(encoding="utf-8-sig")))

    def capabilities(self):
        return {"skill_names": self.options["skills"], "mcp_servers": self.options["mcp_servers"]}

    def run(self, agent: Agent, text: str, history: Sequence[Message] = (), *, context=None, output_schema=None) -> RunResult:
        turn = {"message": text, "file": "", "context": context, "history": [
            {"role": m.role, "content": m.content} for m in history
        ]}
        state = GRAPH_KERNEL.initial(self.doc, turn)
        schema = self.options["output_schema"] if output_schema is None else output_schema
        options = dict(self.options, output_schema=schema)
        effects = ChatEffects(agent, options, cli=True)
        scoped_effects = {}
        last_validation = None
        agent.stop.reset()
        agent.stop.arm()
        try:
            while not agent.stop.triggered:
                GRAPH_KERNEL.drive(self.doc, state)
                if state["status"] == "done":
                    value = state["value"]
                    if last_validation is None:
                        return effects.finish(value)
                    final_schema = schema
                    if output_schema is None and last_validation[0] == value:
                        final_schema = last_validation[1]
                    return RunResult(value) if final_schema is None else agent._structured_result(value, final_schema)
                pending = state["pending"]
                if pending["op"] == PYTHON_EFFECT:
                    try:
                        answer = GRAPH_KERNEL.run_python(self.doc, state, agent.config.workspace)
                    except ValueError as exc:
                        raise Error(f"Python: {exc}") from exc
                else:
                    frame, overrides = active_agent_card(self.doc, state)
                    current_effects = effects
                    if overrides:
                        key = id(frame)
                        if key not in scoped_effects:
                            scoped_effects[key] = (frame, ChatEffects(
                                agent, agent_card_effect_settings(options, overrides), cli=True))
                        current_effects = scoped_effects[key][1]
                    if pending["op"] == "AgentModel":
                        program = state["programs"].get(state["bundle"], self.doc)
                        current_effects.node_tools = agent_card_graph_tools(program["graphs"], overrides)
                    answer = current_effects.dispatch(pending["op"], pending["input"])
                    if pending["op"] == "AgentValidate":
                        last_validation = (answer, current_effects.options["output_schema"])
                GRAPH_KERNEL.reply(self.doc, state, answer)
            return RunResult(agent._stop_message())
        finally:
            agent.stop.disarm()


class GraphAgent:
    """The task interface used by the A2A and MCP hosts, backed by a graph."""

    def __init__(self, agent, graph):
        self.agent = agent
        self.graph = graph

    def run(self, instruction, context=None, output_schema=None):
        return self.graph.run(self.agent, instruction, context=context, output_schema=output_schema)
