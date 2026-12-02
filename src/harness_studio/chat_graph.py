"""Editable chat graph definitions and validation for CLI export."""

import re

from .chat_types import AGENT_SYSTEM_TEMPLATE, CHAT_EFFECTS, agent_options
from .domain import EFFECTS, OPS, PORT_BASES, SUMS, TYPES
from .examples import chain, component, fold_cases, graph, node, same_instructions
from .kernel import Error, Kernel


GRAPH_KERNEL = Kernel(OPS, EFFECTS, TYPES, SUMS, {*CHAT_EFFECTS, "LanguageModel", "LLM"}, PORT_BASES)


def agent_graph(tool_graph, *, components=True):
    flow = graph("AttachedTurn", "Text",
        skills=node("Perform", "AgentSkills", next="memory"),
        memory=node("Perform", "AgentRecall", next="prepare"),
        prepare=node("Perform", "AgentPrepare", next="start"),
        start=node("Case", "AgentStart", model="model", preview="end"),
        model=node("Perform", "AgentModel", next="reply"),
        reply=node("Case", "AgentReply", tools="tool", answer="validate"),
        validate=node("Perform", "AgentValidate", next="end"),
        tool=node("Apply", tool_graph, next="after"),
        after=node("Case", "AfterTool", model="model", more="tool", limit="end"),
        end=node("Return"))
    if components:
        flow["nodes"]["prompt"] = dict(component("PromptTemplate", settings={
            "input_type": "AttachedTurn", "output_type": "AttachedTurn", "template": "{message}", "target": "model_prompt"},
            next="skills"), xy=[24, 185])
        flow["entry"] = "prompt"
    for key, xy in {"skills": [24, 24], "memory": [260, 24], "prepare": [508, 24], "start": [750, 24],
                    "model": [260, 185], "reply": [508, 185], "tool": [750, 185],
                    "after": [750, 345], "validate": [508, 345], "end": [990, 24]}.items():
        flow["nodes"][key]["xy"] = xy
    return dict(flow, agent_body=True)


def tool_graph():
    return graph("ToolQueue", "AfterTool",
        gate=node("Perform", "AgentToolGate", next="route"),
        route=node("Case", "ToolGate", ready="tool", confirm="approve"),
        approve=node("Perform", "AgentApproveTool", next="decision"),
        decision=node("Case", "ToolApproval", allow="tool", deny="skip"),
        tool=node("Perform", "AgentTool", next="end"),
        skip=node("Perform", "AgentSkipTool", next="end"),
        end=node("Return"))


def unused_name(existing, base):
    name, suffix = base, 2
    while name in existing:
        name = f"{base}_{suffix}"
        suffix += 1
    return name


def add_graph_tool_routing(graphs, dispatch):
    flow = graphs[dispatch]
    nodes = flow["nodes"]
    entry = flow["entry"]
    if nodes[entry].get("ref") == "route_agent_tool":
        return
    call = unused_name(graphs, "call_graph_tool")
    graphs[call] = dict(chain("ToolQueue", "Text", ("Apply", "make_graph_call"),
                              ("Perform", "CallGraphTool")), title="ノードツールを呼ぶ")
    end = unused_name(nodes, "node_tool_end")
    nodes[end] = dict(node("Return"), xy=[750, 350])
    result = unused_name(nodes, "node_result")
    nodes[result] = dict(node("Perform", "AgentNodeResult", next=end), xy=[505, 350])
    invoke = unused_name(nodes, "invoke_node")
    nodes[invoke] = dict(node("Apply", call, next=result), keep=True, xy=[260, 350])
    invalid = unused_name(nodes, "bad_node_args")
    nodes[invalid] = dict(node("Apply", "bad_graph_args", next=result), keep=True, xy=[260, 500])
    route = unused_name(nodes, "tool_route")
    nodes[route] = dict(node("Apply", "route_agent_tool", native=entry, graph=invoke, invalid=invalid),
                        branches=True, xy=[24, 350])
    flow["entry"] = route


def agent_nodes(graphs, conversation=None):
    if not isinstance(graphs, dict):
        raise Error("グラフ一覧が不正です")
    for key, flow in graphs.items():
        if flow.get("ai_agent") is True and (flow["in"], flow["out"]) == ("Text", "Text"):
            return {"main": key, "graphs": {}}
    added = {}
    if conversation is None:
        dispatch = unused_name(graphs, "agent_tool")
        added[dispatch] = fold_cases(tool_graph())
        combined = dict(graphs, **added)
        add_graph_tool_routing(combined, dispatch)
        added.update((key, flow) for key, flow in combined.items() if key not in graphs)
        conversation = unused_name(combined, "little_agent")
        flow = agent_graph(dispatch)
        flow["in"] = "Turn"
        flow["nodes"]["prompt"]["settings"].update(input_type="Turn", output_type="Turn", system=AGENT_SYSTEM_TEMPLATE)
        added[conversation] = fold_cases(flow)
    name = unused_name(graphs | added, "ai_agent")
    added[name] = dict(chain("Text", "Text", ("Apply", "text_to_turn"), ("Apply", conversation)),
                       title="AI エージェント", ai_agent=True)
    return {"main": name, "graphs": added}


def direct_tool_graph(dispatch):
    return graph("ToolRequest", "Text",
        call=node("Apply", "start_tool", next="dispatch"),
        dispatch=node("Apply", dispatch, next="route"),
        route=node("Case", "AfterTool", model="output", more="more", limit="end"),
        more=node("Apply", dispatch, next="route"),
        output=node("Apply", "tool_output", next="end"), end=node("Return"))


def tool_nodes(graphs, tool):
    if not isinstance(tool, str) or not tool.strip():
        raise Error("ツール名を指定してください")
    if not isinstance(graphs, dict):
        raise Error("グラフ一覧が不正です")

    used = set(graphs)

    def unique(base):
        name, suffix = base, 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        return name

    for key, existing in graphs.items():
        if existing.get("tool") == tool and existing.get("in") in ("JSON", "ToolArguments") and existing.get("out") == "Text":
            return {"main": key, "graphs": {}}

    added = {}
    bridge = next((key for key, item in graphs.items() if item.get("tool_bridge") is True
                   and (item.get("in"), item.get("out")) == ("ToolRequest", "Text")), None)
    if bridge is None:
        dispatch = unique("agent_tool")
        bridge = unique("call_tool")
        added[dispatch] = fold_cases(tool_graph())
        added[bridge] = dict(fold_cases(direct_tool_graph(dispatch)), tool_bridge=True)
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", tool).strip("_") or "request"
    name = unique(f"tool_{slug}")
    added[name] = dict(graph("JSON", "Text",
        request=dict(node("Apply", "@tool_request", next="call"), tool=tool),
        call=node("Apply", bridge, next="end"), end=node("Return")), tool=tool)
    return {"main": name, "graphs": added}


def command_graph():
    def match_text(input_type, field, *rules, otherwise, trim=False):
        return dict(node("MatchText", otherwise=otherwise, **{label: target for label, _, _, target in rules}),
                    input=input_type, field=field, trim=trim,
                    rules=[{"label": label, "mode": mode, "values": values}
                           for label, mode, values, _ in rules])

    flow = graph("Turn", "CommandReply",
        mode=node("Perform", "ReadCommandMode", next="enabled"),
        enabled=node("Case", "CommandMode", enabled="prefix", disabled="continue_chat"),
        prefix=match_text("Turn", "message",
            ("escaped", "prefix", ["//"], "escape"),
            ("slash", "prefix", ["/"], "parse"),
            otherwise="continue_chat", trim=True),
        escape=node("Apply", "escape_slash", next="continue_chat"),
        parse=node("Apply", "parse_slash", next="name"),
        name=match_text("CommandCall", "name",
            ("help", "exact", ["", "help", "?"], "builtin"),
            ("conversation", "exact", ["clear", "exit", "quit", "usage"], "builtin"),
            ("agent", "exact", ["agent", "agents", "config", "skills", "tools", "mcp"], "builtin"),
            ("memory", "exact", ["memory", "remember", "reload"], "builtin"),
            otherwise="custom"),
        builtin=node("Perform", "AgentBuiltinCommand", next="end"),
        custom=node("Perform", "AgentCustomCommand", next="found"),
        found=node("Case", "CustomCommand", found="end", missing="unknown"),
        unknown=node("Apply", "unknown_command", next="reply"),
        reply=dict(node("Tag", "CommandReply", next="end"), tag="result"),
        continue_chat=dict(node("Tag", "CommandReply", next="end"), tag="turn"),
        end=node("Return"))
    for key, xy in {"mode": [24, 24], "enabled": [244, 24], "prefix": [464, 24],
                    "escape": [684, 24], "continue_chat": [904, 24], "end": [1124, 24],
                    "parse": [464, 208], "name": [684, 208], "builtin": [904, 184],
                    "custom": [904, 334], "found": [1124, 334], "unknown": [904, 500],
                    "reply": [1124, 500]}.items():
        flow["nodes"][key]["xy"] = xy
    return dict(flow, title="会話コマンドの分岐")


def chat_graph():
    doc = {"main": "chat", "agent": agent_options({}), "graphs": {
        "chat": conversation_graph(),
        "little_agent": agent_graph("agent_tool"),
        "conversation_commands": command_graph(),
        "agent_tool": tool_graph(),
        "call_tool": dict(direct_tool_graph("agent_tool"), tool_bridge=True),
        "tool_catalog": chain("Text", "Text", ("Perform", "AgentToolCatalog")),
        "mcp_resources": chain("Text", "Text", ("Perform", "AgentMcpResources"))}}
    simplify_chat(doc["graphs"])
    install_ai_agent(doc["graphs"])
    return doc


def install_ai_agent(graphs):
    dispatch = graphs.get("agent_tool", {})
    if (dispatch.get("in"), dispatch.get("out")) == ("ToolQueue", "AfterTool"):
        add_graph_tool_routing(graphs, "agent_tool")
    conversation = graphs.get("little_agent", {})
    if (conversation.get("in"), conversation.get("out")) == ("Turn", "Text"):
        graphs.update(agent_nodes(graphs, "little_agent")["graphs"])


def simplify_chat(graphs):
    references = {"chat": conversation_graph(), "little_agent": agent_graph("agent_tool"),
                  "agent_tool": tool_graph(), "call_tool": direct_tool_graph("agent_tool"),
                  "conversation_commands": command_graph()}
    for name, reference in references.items():
        flow = graphs.get(name, {})
        if not same_instructions(flow, reference):
            continue
        nodes = flow["nodes"]
        if name == "chat":
            custom_reader = any(n.get("effect") == "ReadAttachment" or "ReadAttachment" in n.get("needs", ())
                                for g in graphs.values() for n in g["nodes"].values())
            flow["entry"] = "command"
            del nodes["input"], nodes["output"]
            nodes["route"]["edges"]["result"] = nodes["learn"]["edges"]["next"] = "end"
            if not custom_reader:
                nodes["attachment"].update(ref="ReadFileText", fields={"type": "Turn", "from": "file", "to": "attachment"})
        if name == "little_agent":
            flow["in"] = "Turn"
            nodes["prompt"]["settings"] = dict(nodes["prompt"]["settings"], input_type="Turn", output_type="Turn",
                                               system=AGENT_SYSTEM_TEMPLATE)
        fold_cases(flow)


def conversation_graph(*, components=True):
    add_io = {"input": component("ChatInput", settings={"output_type": "Turn"}, next="command")} if components else {}
    output = "output" if components else "end"
    flow = graph("Turn", "Text", **add_io,
        command=node("Apply", "conversation_commands", next="route"),
        route=node("Case", "CommandReply", turn="attachment", result=output),
        attachment=node("Perform", "ReadAttachment", next="agent"),
        agent=dict(node("Apply", "little_agent", next="learn"), keep=True),
        learn=node("Perform", "AgentRemember", next=output))
    if components:
        flow["nodes"]["output"] = component("ChatOutput", settings={"input_type": "Text", "output_type": "Text"},
                                            next="end")
    flow["nodes"]["end"] = node("Return")
    return flow


def upgrade_default_graphs(graphs):
    """Add the new stages to the original sample at its customary attachment points."""
    agent = graphs.get("little_agent", {})
    nodes = agent.get("nodes", {})
    tool = nodes.get("tool", {})
    if tool.get("op") != "Perform" or tool.get("ref") != "AgentTool" or "agent_tool" in graphs:
        return
    examples = chat_graph()["graphs"]
    for name in ("agent_tool", "call_tool", "tool_catalog", "mcp_resources"):
        graphs.setdefault(name, examples[name])
    tool.update(op="Apply", ref="agent_tool")

    if agent["entry"] == "prepare" and not {"skills", "memory"} & nodes.keys():
        nodes.update(skills=dict(node("Perform", "AgentSkills", next="memory"), xy=[24, 505]),
                     memory=dict(node("Perform", "AgentRecall", next="prepare"), xy=[260, 505]))
        agent["entry"] = "skills"
    reply = nodes.get("reply", {})
    if reply.get("op") == "Case" and reply.get("ref") == "AgentReply" and "validate" not in nodes:
        nodes["validate"] = dict(node("Perform", "AgentValidate", next=reply["edges"]["answer"]), xy=[24, 345])
        reply["edges"]["answer"] = "validate"

    chat = graphs.get("chat", {})
    main = chat.get("nodes", {})
    if (chat.get("entry") == "n0" and main.get("n0", {}).get("ref") == "ReadAttachment"
            and main.get("n1", {}).get("ref") == "little_agent" and main.get("n2", {}).get("op") == "Return"
            and main["n0"]["edges"].get("next") == "n1" and main["n1"]["edges"].get("next") == "n2"
            and not main["n1"].get("keep") and not {"command", "route", "learn"} & main.keys()):
        main["command"] = dict(node("Perform", "AgentCommand", next="route"), xy=[24, 200])
        main["route"] = dict(node("Case", "CommandReply", turn="n0", result="n2"), xy=[260, 200])
        main["learn"] = dict(node("Perform", "AgentRemember", next="n2"), xy=[500, 200])
        main["n1"].update(keep=True, edges={"next": "learn"})
        chat["entry"] = "command"


def open_chat_graph(doc):
    """Expand legacy calls in the editor copy while keeping saved runs intact."""
    graphs = doc["graphs"]
    upgrade_default_graphs(graphs)
    command = graphs.get("chat", {}).get("nodes", {}).get("command", {})
    if (command.get("op") == "Perform" and command.get("ref") == "AgentCommand"
            and not any(n.get("effect") == "AgentCommand" for g in graphs.values() for n in g["nodes"].values())):
        name, suffix = "conversation_commands", 2
        while name in graphs:
            name = f"conversation_commands_{suffix}"
            suffix += 1
        graphs[name] = command_graph()
        command.update(op="Apply", ref=name)
    call = graphs.get("call_tool")
    if call is not None and call.get("entry") == "call" and call.get("nodes", {}).get("call", {}).get("ref") == "start_tool":
        call.setdefault("tool_bridge", True)
    nodes = [n for g in graphs.values() for n in g["nodes"].values()]
    legacy = [n for n in nodes if n["op"] == "Perform" and n.get("ref") == "LittleAgent"]
    if legacy and not any(n["op"] == "Handle" and n.get("effect") == "LittleAgent" for n in nodes):
        name = "little_agent"
        suffix = 2
        while name in graphs:
            name = f"little_agent_{suffix}"
            suffix += 1
        dispatch = "agent_tool"
        suffix = 2
        while dispatch in graphs:
            dispatch = f"agent_tool_{suffix}"
            suffix += 1
        graphs[name] = agent_graph(dispatch)
        graphs[dispatch] = tool_graph()
        for n in legacy:
            n.update(op="Apply", ref=name)
    chat = graphs.get("chat", {})
    if same_instructions(chat, conversation_graph(components=False)):
        nodes = chat["nodes"]
        updated = conversation_graph()
        nodes["input"] = dict(updated["nodes"]["input"], xy=[32, 536])
        nodes["output"] = dict(updated["nodes"]["output"], xy=[528, 536])
        nodes["route"]["edges"]["result"] = "output"
        nodes["learn"]["edges"]["next"] = "output"
        chat["entry"] = "input"
    agent = graphs.get("little_agent", {})
    if same_instructions(agent, agent_graph("agent_tool", components=False)):
        agent["nodes"]["prompt"] = agent_graph("agent_tool")["nodes"]["prompt"]
        agent["entry"] = "prompt"
    doc["agent"] = agent_options(doc.get("agent", {}))
    for flow in graphs.values():
        if flow["in"] in ("Turn", "AttachedTurn") and any(
            n["op"] == "Perform" and n.get("ref") == "AgentPrepare" for n in flow["nodes"].values()
        ):
            flow.setdefault("agent_body", True)
    simplify_chat(graphs)
    install_ai_agent(graphs)
    return doc


def validate_cli_graph(doc):
    GRAPH_KERNEL.validate(doc)
    main = doc["graphs"][doc["main"]]
    if (main["in"], main["out"]) != ("Turn", "Text"):
        raise Error("チャットの開始グラフは Turn → Text で接続してください")
    return agent_options(doc.get("agent", {}))
