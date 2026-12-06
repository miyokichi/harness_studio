"""Cards for a single model call, its budget, and final-answer validation."""

from dataclasses import asdict

from ...agent.backend import RunResult
from ...agent.messages import Message
from ...components import model_messages
from ...domain import SKILL
from ...kernel import Error
from .tools import GraphTool


def language_model(value, agent):
    messages = [Message(**message) for message in model_messages(value, SKILL)]
    reply = agent.model_step(messages, 1, tool_names=set())
    return {"text": reply.content, "role": "assistant"}


def call_model(value, agent, *, model_id, tools, node_tools, max_steps):
    step = value["step"] + 1
    if step > max_steps:
        raise Error("モデル呼び出しの上限に達しました")
    messages = [Message(**message) for message in value["messages"]]
    extra = [GraphTool(name, f"ノード {target} にテキストを渡し、その結果を返す。")
             for name, target in node_tools.items()]
    reply = agent.model_step(messages, step, tool_names=tools, extra_tools=extra, model=model_id)
    if not reply.tool_calls:
        return {"tag": "answer", "value": reply.content or "(no response)", "usage": agent.last_usage}
    state = {"step": step, "calls": reply.tool_calls, "messages": [*value["messages"], asdict(reply)]}
    if node_tools:
        state["graph_tools"] = list(node_tools)
    return {"tag": "tools", "value": state, "usage": agent.last_usage}


def check_budget(state, max_steps):
    if state["step"] >= max_steps:
        return {"tag": "limit", "value": f"Stopped after {max_steps} tool step(s)."}
    return {"tag": "model", "value": state}


def validate_answer(answer, agent, schema):
    if agent.logger:
        agent.logger.log_conversation("final_answer", content=answer)
    return RunResult(answer) if schema is None else agent._structured_result(answer, schema)
