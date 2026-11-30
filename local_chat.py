"""Editable chat graphs and the little_agent operations behind their nodes."""
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from little_agent.agent import Agent
from little_agent.config import AgentConfig
from little_agent.llm import LocalRuleClient, OpenAICompatibleChatClient
from little_agent.messages import Message
from little_agent.skills.loader import SkillLoader
from little_agent.tools import ReadFileTool, ToolContext

from adapters import dispatch
from chat_types import agent_options
from examples import chain, graph, node


def agent_graph():
    flow = graph("AttachedTurn", "Text",
        prepare=node("Perform", "AgentPrepare", next="start"),
        start=node("Case", "AgentStart", model="model", preview="end"),
        model=node("Perform", "AgentModel", next="reply"),
        reply=node("Case", "AgentReply", tools="tool", answer="end"),
        tool=node("Perform", "AgentTool", next="after"),
        after=node("Case", "AfterTool", model="model", more="tool", limit="end"),
        end=node("Return"))
    for key, xy in {"prepare": [24, 24], "start": [260, 24], "end": [508, 24],
                    "model": [24, 185], "reply": [260, 185], "tool": [508, 185],
                    "after": [260, 345]}.items():
        flow["nodes"][key]["xy"] = xy
    return flow


def chat_graph():
    return {"main": "chat", "agent": agent_options({}), "graphs": {
        "chat": chain("Turn", "Text", ("Perform", "ReadAttachment"), ("Apply", "little_agent")),
        "little_agent": agent_graph()}}


def open_chat_graph(doc):
    """Expand legacy calls in the editor copy while keeping saved runs intact."""
    graphs = doc["graphs"]
    nodes = [n for g in graphs.values() for n in g["nodes"].values()]
    legacy = [n for n in nodes if n["op"] == "Perform" and n.get("ref") == "LittleAgent"]
    if legacy and not any(n["op"] == "Handle" and n.get("effect") == "LittleAgent" for n in nodes):
        name = "little_agent"
        suffix = 2
        while name in graphs:
            name = f"little_agent_{suffix}"
            suffix += 1
        graphs[name] = agent_graph()
        for n in legacy:
            n.update(op="Apply", ref=name)
    doc["agent"] = agent_options(doc.get("agent", {}))
    return doc


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("作業フォルダを指定してください")
        self.context = ToolContext(self.root)

    def effect(self, op, value, request_id, settings):
        if op not in ("ReadAttachment", "LittleAgent", "AgentPrepare", "AgentModel", "AgentTool"):
            return dispatch(op, value, request_id, settings)
        if settings.get("workspace") != str(self.root):
            raise ValueError("この実行を開始した作業フォルダで開いてください")
        if op == "ReadAttachment":
            content = ""
            if value.get("file"):
                result = ReadFileTool().run(self.context, path=value["file"])
                if not result.ok:
                    raise ValueError(result.content)
                content = result.content
            return dict(value, attachment=content)
        model = os.getenv("LLM_MODEL", "local-model")
        base = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
        key = os.getenv("LLM_API_KEY", "local")
        options = agent_options(settings.get("agent", {}))
        config = AgentConfig(model, self.root, True, key, base, max_tool_steps=options["max_steps"])
        mode = settings.get("chat_model", "demo")
        if mode == "demo":
            client = LocalRuleClient()
        elif mode == "local":
            client = OpenAICompatibleChatClient(key, base, timeout=90)
        else:
            raise ValueError("モデル設定が不正です")
        agent = Agent(config, SkillLoader([]), llm=client, core_tools=set(options["tools"]))
        if op in ("AgentPrepare", "LittleAgent"):
            if mode == "demo" and value.get("file"):
                preview = value["attachment"]
                return preview if op == "LittleAgent" else {"tag": "preview", "value": preview}
            instruction = "list workspace" if mode == "demo" else value["message"]
            context = {"file": value["file"], "text": value["attachment"]} if value.get("file") else None
            history = [Message(role=m["role"], content=m["content"]) for m in value.get("history", [])]
            if op == "LittleAgent":
                result = agent.run(instruction, context=context, history=history)
                if result.text.startswith("LLM request failed:"):
                    raise ValueError(result.text)
                return result.text
            messages = agent.prepare_messages(instruction, context, history=history)
            if options["instructions"]:
                messages[0].content += "\n\n" + options["instructions"]
            return {"tag": "model", "value": {"step": 0, "messages": [asdict(m) for m in messages]}}

        if op == "AgentModel":
            step = value["step"] + 1
            if step > config.max_tool_steps:
                raise ValueError("モデル呼び出しの上限に達しました")
            reply = agent.model_step([Message(**m) for m in value["messages"]], step)
            if not reply.tool_calls:
                return {"tag": "answer", "value": reply.content or "(no response)"}
            return {"tag": "tools", "value": {"step": step, "calls": reply.tool_calls,
                    "messages": [*value["messages"], asdict(reply)]}}

        call, *remaining = value["calls"]
        reply, _ = agent.tool_step(call)
        state = {"step": value["step"], "messages": [*value["messages"], asdict(reply)]}
        if remaining:
            return {"tag": "more", "value": dict(state, calls=remaining)}
        if state["step"] >= config.max_tool_steps:
            return {"tag": "limit", "value": f"Stopped after {config.max_tool_steps} tool step(s)."}
        return {"tag": "model", "value": state}

    def save_answer(self, name, answer):
        if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
            raise ValueError("作業フォルダからの相対パスを指定してください")
        path = (self.root / name).resolve()
        if self.root not in path.parents:
            raise ValueError("作業フォルダ内の保存先を指定してください")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Publish a complete new file atomically. A racing save cannot overwrite it.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            tmp_path.write_text(answer, encoding="utf-8")
            os.link(tmp_path, path)
        except FileExistsError:
            raise ValueError("同名のファイルがあります。別の名前を指定してください") from None
        finally:
            tmp_path.unlink(missing_ok=True)
        return str(path.relative_to(self.root))
