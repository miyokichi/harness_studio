"""Run a Harness Studio chat graph with little-agent's active profile."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from harness_studio.chat_types import CHAT_EFFECTS, agent_options
from harness_studio.domain import EFFECTS, OPS, SUMS, TYPES
from harness_studio.kernel import Error, Kernel
from little_agent.agent import Agent, RunResult, _Execution
from little_agent.messages import Message, tool_image_message
from little_agent.tools import ReadFileTool, ToolContext


GRAPH_KERNEL = Kernel(OPS, EFFECTS, TYPES, SUMS, CHAT_EFFECTS)


def read_attachment(turn, context: ToolContext):
    content = ""
    if turn.get("file"):
        result = ReadFileTool().run(context, path=turn["file"])
        if not result.ok:
            raise Error(result.content)
        content = result.content
    return dict(turn, attachment=content)


def turn_prompt(turn, demo=False):
    file = turn.get("file")
    context = {"file": file, "text": turn["attachment"]} if file else None
    history = [Message(role=m["role"], content=m["content"]) for m in turn.get("history", [])]
    return ("list workspace" if demo else turn["message"]), context, history


class ChatEffects:
    """The operations exposed by chat graphs in the CLI and Studio preview."""

    def __init__(self, agent: Agent, options, *, demo=False, cli=False):
        self.agent = agent
        self.instructions = options["instructions"]
        self.tools = set(options["tools"])
        if cli:
            self.tools.update(options["cli_tools"])
        self.max_steps = min(options["max_steps"], max(agent.config.max_tool_steps, 1))
        self.demo = demo
        self.execution = _Execution()

    def dispatch(self, op, value):
        if op == "ReadAttachment":
            config = self.agent.config
            context = ToolContext(config.workspace, config.readable_paths, config.writable_paths)
            return read_attachment(value, context)
        if op == "AgentPrepare":
            return self.prepare(value)
        if op == "AgentModel":
            return self.model(value)
        if op == "AgentTool":
            return self.tool(value)
        raise Error(f"little-agent に登録されていないグラフ操作: {op}")

    def prepare(self, turn):
        if self.demo and turn.get("file"):
            return {"tag": "preview", "value": turn["attachment"]}
        instruction, context, history = turn_prompt(turn, self.demo)
        messages = self.agent.prepare_messages(instruction, context, history=history, tool_names=self.tools)
        if self.instructions:
            messages[0].content += "\n\n" + self.instructions
        state = {"step": 0, "messages": [asdict(m) for m in messages]}
        return {"tag": "model", "value": state}

    def model(self, value):
        step = value["step"] + 1
        if step > self.max_steps:
            raise Error("モデル呼び出しの上限に達しました")
        messages = [Message(**m) for m in value["messages"]]
        reply = self.agent.model_step(messages, step, tool_names=self.tools)
        if not reply.tool_calls:
            return {"tag": "answer", "value": reply.content or "(no response)"}
        state = {"step": step, "calls": reply.tool_calls, "messages": [*value["messages"], asdict(reply)]}
        return {"tag": "tools", "value": state}

    def tool(self, value):
        call, *remaining = value["calls"]
        reply, images = self.agent.tool_step(call, self.execution, tool_names=self.tools)
        batch_images = [*value.get("images", []), *([call["name"], uri] for uri in images)]
        state = {"step": value["step"], "messages": [*value["messages"], asdict(reply)]}
        if remaining:
            state["calls"] = remaining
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
        GRAPH_KERNEL.validate(doc)
        main = doc["graphs"][doc["main"]]
        if (main["in"], main["out"]) != ("Turn", "Text"):
            raise Error("チャットの開始グラフは Turn → Text で接続してください")
        self.options = agent_options(doc.get("agent", {}))
        self.doc = doc

    @classmethod
    def load(cls, path: Path):
        return cls(json.loads(path.read_text(encoding="utf-8-sig")))

    def run(self, agent: Agent, text: str, history: Sequence[Message]) -> RunResult:
        turn = {"message": text, "file": "", "history": [
            {"role": m.role, "content": m.content} for m in history
        ]}
        state = GRAPH_KERNEL.initial(self.doc, turn)
        effects = ChatEffects(agent, self.options, cli=True)
        agent.stop.reset()
        agent.stop.arm()
        try:
            while not agent.stop.triggered:
                GRAPH_KERNEL.drive(self.doc, state)
                if state["status"] == "done":
                    if agent.logger:
                        agent.logger.log_conversation("final_answer", content=state["value"])
                    return RunResult(state["value"])
                pending = state["pending"]
                answer = effects.dispatch(pending["op"], pending["input"])
                GRAPH_KERNEL.reply(self.doc, state, answer)
            return RunResult(agent._stop_message())
        finally:
            agent.stop.disarm()
