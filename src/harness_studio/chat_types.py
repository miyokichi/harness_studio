STUDIO_TOOLS = ("list_dir", "read_file")
CHAT_EFFECTS = {"ReadAttachment": ("Turn", "AttachedTurn"),
                "AgentPrepare": ("AttachedTurn", "AgentStart"),
                "AgentModel": ("AgentState", "AgentReply"),
                "AgentTool": ("ToolQueue", "AfterTool")}


def agent_options(options):
    if not isinstance(options, dict):
        raise ValueError("little-agent の設定が不正です")
    prompt = options.get("instructions", "")
    tools = options.get("tools", list(STUDIO_TOOLS))
    cli_tools = options.get("cli_tools", [])
    limit = options.get("max_steps", 5)
    if not isinstance(prompt, str):
        raise ValueError("追加の指示はテキストで指定してください")
    if not isinstance(tools, list) or any(t not in STUDIO_TOOLS for t in tools):
        raise ValueError("使用できるツールは list_dir と read_file です")
    if not isinstance(cli_tools, list) or any(not isinstance(t, str) or not t.strip() for t in cli_tools):
        raise ValueError("CLI の追加ツールは名前の一覧で指定してください")
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("モデル呼び出しの上限は1〜32の整数で指定してください")
    return {"instructions": prompt, "tools": list(dict.fromkeys(tools)),
            "cli_tools": list(dict.fromkeys(t.strip() for t in cli_tools)), "max_steps": limit}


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


def chat_input(value):
    if not isinstance(value, dict):
        return False
    history = value.get("history", [])
    return (isinstance(value.get("message"), str) and bool(value["message"].strip())
            and isinstance(value.get("file", ""), str) and isinstance(history, list)
            and all(isinstance(m, dict) and m.get("role") in ("user", "assistant")
                    and isinstance(m.get("content"), str) for m in history))
