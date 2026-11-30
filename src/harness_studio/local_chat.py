"""Editable chat graphs and the little_agent operations behind their nodes."""
import os
import tempfile
from pathlib import Path

from little_agent.agent import Agent
from little_agent.config import AgentConfig
from little_agent.graph import ChatEffects, read_attachment, turn_prompt
from little_agent.llm import LocalRuleClient, OpenAICompatibleChatClient
from little_agent.skills.loader import SkillLoader
from little_agent.tools import ToolContext

from .adapters import dispatch
from .chat_types import CHAT_EFFECTS, agent_options
from .examples import chain, graph, node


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
        if op not in CHAT_EFFECTS and op != "LittleAgent":
            return dispatch(op, value, request_id, settings)
        if settings.get("workspace") != str(self.root):
            raise ValueError("この実行を開始した作業フォルダで開いてください")
        if op == "ReadAttachment":
            return read_attachment(value, self.context)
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
        if op == "LittleAgent":
            if mode == "demo" and value.get("file"):
                return value["attachment"]
            instruction, context, history = turn_prompt(value, mode == "demo")
            result = agent.run(instruction, context=context, history=history)
            if result.text.startswith("LLM request failed:"):
                raise ValueError(result.text)
            return result.text
        return ChatEffects(agent, options, demo=mode == "demo").dispatch(op, value)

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
