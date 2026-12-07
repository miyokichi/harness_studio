"""Run an exported Studio graph with the active agent profile."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ..chat_types import active_agent_card, agent_card_effect_settings, agent_card_graph_tools
from ..kernel import Error
from ..python_nodes import PYTHON_EFFECT
from .backend import Agent, RunResult
from .effects import AgentCardEffects
from .graphs import GRAPH_KERNEL, validate_cli_graph
from .messages import Message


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
        effects = AgentCardEffects(agent, options, cli=True)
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
                        answer = GRAPH_KERNEL.run_python(self.doc, state, agent.config.workspace,
                                                         readable_paths=(*agent.config.readable_paths,
                                                                         *agent.config.writable_paths))
                    except ValueError as exc:
                        raise Error(f"Python: {exc}") from exc
                else:
                    frame, overrides = active_agent_card(self.doc, state)
                    current_effects = effects
                    if overrides:
                        key = id(frame)
                        if key not in scoped_effects:
                            scoped_effects[key] = (frame, AgentCardEffects(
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
