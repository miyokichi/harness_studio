"""Cards for tool approval, running one tool, and recording its result."""

from dataclasses import asdict, dataclass
import json

from ...agent.messages import Message, tool_image_message
from ...kernel import Error


@dataclass(frozen=True)
class GraphTool:
    name: str
    description: str
    requires_confirmation = False
    parameters = {"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"], "additionalProperties": False}

    def run(self, context, **kwargs):
        raise Error("ノードツールはグラフの配線から実行してください")


def approval_gate(queue, agent, execution, tools):
    name = queue["calls"][0]["name"]
    needs_approval = (agent.config.require_confirmation and not execution.approved
                      and (tools is None or name in tools) and name in agent.tools.names()
                      and agent.tools.get(name).requires_confirmation)
    return {"tag": "confirm" if needs_approval else "ready", "value": queue}


def ask_approval(queue, agent, execution):
    call = queue["calls"][0]
    approved = agent.confirm(call["name"], call["arguments"])
    execution.approved |= approved
    return {"tag": "allow" if approved else "deny", "value": queue}


def run_tool(queue, agent, execution, tools, approval):
    call = queue["calls"][0]
    if approval is not None:
        execution.approved = call == approval
    reply, images = agent.tool_step(call, execution, tool_names=tools)
    return {"text": reply.content, "images": list(images)}


def record_tool(queue, result):
    call, *remaining = queue["calls"]
    reply = Message(role="tool", content=result["text"], tool_call_id=call["id"])
    batch_images = [*queue.get("images", []), *([call["name"], uri] for uri in result["images"])]
    state = {"step": queue["step"], "messages": [*queue["messages"], asdict(reply)]}
    if remaining:
        state["calls"] = remaining
        if "graph_tools" in queue:
            state["graph_tools"] = queue["graph_tools"]
        if batch_images:
            state["images"] = batch_images
        return {"tag": "more", "value": state}
    if batch_images:
        state["messages"].append(asdict(tool_image_message(batch_images)))
    return {"tag": "complete", "value": state}


def catalog(registry, tool_names):
    tools = registry if tool_names is None else registry.restricted_to(tool_names)
    return json.dumps(tools.openai_schemas(), ensure_ascii=False, indent=2)


def mcp_resources(server, agent, execution, tools):
    if "list_mcp_resources" not in agent.tools.names():
        return "MCP リソースを提供する接続先がありません"
    call = {"id": "resources", "name": "list_mcp_resources", "arguments": {"server": server} if server else {}}
    reply, _ = agent.tool_step(call, execution, tool_names=tools)
    return reply.content
