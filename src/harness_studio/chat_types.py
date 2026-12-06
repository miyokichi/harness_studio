import re

from .components import parameter_paths, read_bound_parameters


STUDIO_TOOLS = ("list_dir", "read_file")
AGENT_SYSTEM_TEMPLATE = (
    "{opening} Use tools when they help. Keep actions inside the configured workspace and explicitly allowed paths. "
    "Prefer concise, practical answers.\n\nWorkspace: {workspace}\n\nReadable paths: {readable_paths}\n"
    "Writable paths: {writable_paths}\n\nAvailable tools:\n{tools}\n\nRelevant skills:\n{skills}"
    "{memory}{mcp}{schema}{instructions}"
)
CHAT_EFFECTS = {"ReadAttachment": ("Turn", "AttachedTurn"),
                "ReadFileText": ("Text", "Text"),
                "AgentSkills": ("Turn", "Turn"),
                "AgentSkillCatalog": ("Turn", "Turn"),
                "AgentSkillPrompt": ("Turn", "Turn"),
                "AgentSelectSkills": ("Turn", "Turn"),
                "AgentLoadSkills": ("Turn", "Turn"),
                "AgentRecall": ("Turn", "Turn"),
                "AgentPrepare": ("Turn", "AgentStart"),
                "AgentPreview": ("Turn", "AgentInput"),
                "AgentBuildMessages": ("Turn", "AgentState"),
                "AgentModel": ("AgentState", "AgentReply"),
                "AgentToolGate": ("ToolQueue", "ToolGate"),
                "AgentApproveTool": ("ToolQueue", "ToolApproval"),
                "AgentTool": ("ToolQueue", "AfterTool"),
                "AgentSkipTool": ("ToolQueue", "AfterTool"),
                "AgentNodeResult": ("ToolQueue*Text", "AfterTool"),
                "AgentRunTool": ("ToolQueue", "ToolResult"),
                "AgentRecordTool": ("ToolQueue*ToolResult", "ToolProgress"),
                "AgentCheckBudget": ("AgentState", "AgentBudget"),
                "AgentValidate": ("Text", "Text"),
                "AgentRemember": ("Turn*Text", "Text"),
                "AgentToolCatalog": ("Text", "Text"),
                "AgentMcpResources": ("Text", "Text"),
                "AgentCommand": ("Turn", "CommandReply"),
                "ReadCommandMode": ("Turn", "CommandMode"),
                "AgentBuiltinCommand": ("CommandCall", "CommandReply"),
                "AgentCustomCommand": ("CommandCall", "CustomCommand")}


def names_option(options, key, default=None):
    names = options.get(key, default)
    if names is None:
        return None
    if not isinstance(names, list) or any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError(f"{key} は名前の一覧で指定してください")
    return list(dict.fromkeys(name.strip() for name in names))


def agent_options(options):
    if not isinstance(options, dict):
        raise ValueError("little-agent の設定が不正です")
    prompt = options.get("instructions", "")
    limit = options.get("max_steps", 5)
    profile = options.get("profile", "")
    schema = options.get("output_schema")
    if not isinstance(prompt, str):
        raise ValueError("追加の指示はテキストで指定してください")
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("モデル呼び出しの上限は1〜32の整数で指定してください")
    if not isinstance(profile, str):
        raise ValueError("プロファイル名を指定してください")
    if schema is not None and not isinstance(schema, dict):
        raise ValueError("出力スキーマは JSON オブジェクトで指定してください")
    flags = {key: options.get(key, False) for key in ("profile_tools", "memory", "commands")}
    if any(type(value) is not bool for value in flags.values()):
        raise ValueError("エージェント機能の有効・無効を指定してください")
    model_settings = {}
    for name, label in (("prompt", "エージェントへの指示"), ("model", "モデルID")):
        if name in options:
            value = options[name]
            if not isinstance(value, str) or (name == "model" and any(c in value for c in "\r\n")):
                raise ValueError(f"{label}はテキストで指定してください")
            model_settings[name] = value.strip() if name == "model" else value
    return {"instructions": prompt, "max_steps": limit, "profile": profile.strip(),
            "tools": names_option(options, "tools", list(STUDIO_TOOLS)) or [],
            "cli_tools": names_option(options, "cli_tools", []) or [],
            "skills": names_option(options, "skills"), "mcp_servers": names_option(options, "mcp_servers"),
            "output_schema": schema, **flags, **model_settings}


def agent_card_call(node, graph, graphs):
    if node["op"] not in ("Apply", "Handle"):
        return False
    target = graphs.get(node.get("ref"), {})
    return target.get("ai_agent") is True or (
        target.get("agent_body") is True and graph.get("ai_agent") is not True
    )


def agent_card_options(overrides):
    allowed = {"instructions", "prompt", "model", "max_steps", "tools", "output_schema"}
    if not isinstance(overrides, dict) or overrides.keys() - allowed:
        raise ValueError("エージェントカードの設定が不正です")
    options = agent_options(overrides)
    return {key: options[key] for key in overrides}


AGENT_PARAMETER_BINDINGS = {"prompt", "instructions"}


def active_agent_card(doc, state):
    graphs = doc["graphs"]
    for frame in reversed(state["stack"]):
        # Only the authored graph may set the tool policy, including during a data-supplied plan.
        if frame["bundle"] != "root":
            continue
        graph = graphs[frame["graph"]]
        node = graph["nodes"][frame["pc"]]
        if agent_card_call(node, graph, graphs):
            settings = node.get("agent_settings", {})
            paths = parameter_paths(node, AGENT_PARAMETER_BINDINGS)
            if paths:
                values = read_bound_parameters(paths, frame["value"], AGENT_PARAMETER_BINDINGS)
                settings = dict(settings, **values)
            return frame, agent_card_options(settings)
    return None, {}


def agent_card_effect_settings(options, overrides):
    effective = dict(options, **overrides)
    if "prompt" in overrides:
        effective["instructions"] = ""
    if "tools" in overrides:
        effective.update(profile_tools=False, cli_tools=[])
    return effective


def agent_card_graph_tools(graphs, overrides):
    tools = graph_tools(graphs)
    if "tools" in overrides:
        return {name: graph for name, graph in tools.items() if name in overrides["tools"]}
    return tools


def agent_state(value):
    return (isinstance(value, dict) and type(value.get("step")) is int and value["step"] >= 0
            and isinstance(value.get("messages"), list) and bool(value["messages"])
            and all(isinstance(m, dict) and m.get("role") in ("system", "user", "assistant", "tool")
                    and (isinstance(m.get("content"), str)
                         or (isinstance(m.get("content"), list)
                             and all(isinstance(block, dict) for block in m["content"])))
                    for m in value["messages"])
            and isinstance(value.get("images", []), list)
            and all(isinstance(image, list) and len(image) == 2 and all(isinstance(s, str) for s in image)
                    for image in value.get("images", [])))


def tool_queue(value):
    return (agent_state(value) and isinstance(value.get("calls"), list) and bool(value["calls"])
            and all(isinstance(c, dict) and isinstance(c.get("id"), str)
                    and isinstance(c.get("name"), str) and isinstance(c.get("arguments"), dict)
                    for c in value["calls"]))


def tool_request(value):
    return (isinstance(value, dict) and isinstance(value.get("name"), str) and bool(value["name"].strip())
            and isinstance(value.get("arguments"), dict))


def tool_result(value):
    return (isinstance(value, dict) and isinstance(value.get("text"), str)
            and isinstance(value.get("images"), list) and all(isinstance(uri, str) for uri in value["images"]))


def skipped_tool(queue):
    return {"text": f"[{queue['calls'][0]['name']}]\nCancelled by user.", "images": []}


def node_tool_result(pair):
    queue, text = pair
    return [queue, {"text": text, "images": []}]


def start_tool(value):
    call = {"id": "direct", "name": value["name"], "arguments": value["arguments"]}
    return {"step": 0, "calls": [call], "messages": [
        {"role": "user", "content": "グラフからのツール呼び出し"},
        {"role": "assistant", "content": "", "tool_calls": [call]}]}


def tool_output(state):
    return next((message["content"] for message in reversed(state["messages"]) if message["role"] == "tool"), "")


def graph_tools(graphs):
    return {f"graph_{name}": name for name, graph in graphs.items() if graph.get("as_tool") is True}


def valid_graph_tool(name, graph):
    return re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,57}", name) and (graph["in"], graph["out"]) == ("Text", "Text")


def graph_call(value):
    return (isinstance(value, dict) and isinstance(value.get("name"), str)
            and isinstance(value.get("text"), str))


def route_tool(queue):
    call = queue["calls"][0]
    if call["name"] not in queue.get("graph_tools", ()):
        tag = "native"
    elif set(call["arguments"]) == {"text"} and isinstance(call["arguments"]["text"], str):
        tag = "graph"
    else:
        tag = "invalid"
    return {"tag": tag, "value": queue}


def make_graph_call(queue):
    call = queue["calls"][0]
    return {"name": call["name"], "text": call["arguments"]["text"]}


def chat_input(value):
    if not isinstance(value, dict):
        return False
    history = value.get("history", [])
    return (isinstance(value.get("message"), str) and bool(value["message"].strip())
            and isinstance(value.get("file", ""), str) and isinstance(value.get("attachment", ""), str) and isinstance(history, list)
            and all(isinstance(m, dict) and m.get("role") in ("user", "assistant")
                    and isinstance(m.get("content"), str) for m in history))


def command_call(value):
    return (isinstance(value, dict) and chat_input(value.get("turn"))
            and isinstance(value.get("name"), str) and isinstance(value.get("args"), str))


def parse_slash(turn):
    parts = turn["message"].strip()[1:].split(maxsplit=1)
    return {"turn": turn, "name": parts[0].lower() if parts else "", "args": parts[1] if len(parts) > 1 else ""}


def escape_slash(turn):
    return dict(turn, message=turn["message"].strip()[1:])


def unknown_command(call):
    return f"Unknown command: /{call['name']}\nType /help to see available commands."
