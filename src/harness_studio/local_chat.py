"""Workspace operations and the optional little-agent runtime adapter."""
from importlib.util import find_spec
import os
import tempfile
from pathlib import Path
from threading import Lock

from .adapters import dispatch
from .chat_types import CHAT_EFFECTS, agent_options
from .kernel import Error


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("作業フォルダを指定してください")
        self.agent_available = find_spec("little_agent") is not None
        self._hotkey_available = find_spec("pynput") is not None
        self.cancelled = None
        self.cancel_run = None
        self._active = {}
        self._lock = Lock()

    def require_agent(self):
        if not self.agent_available:
            raise Error("チャットの実行には little_agent が必要です")

    def effect(self, op, value, request_id, settings):
        if (op == "LLM" and self.agent_available
                and (settings.get("chat_model") == "local" or settings.get("model") == "local")):
            from little_agent.llm import complete_text
            from .agent_runtime import studio_config, studio_model_client

            config = studio_config(self.root)
            return complete_text(studio_model_client(config, "local"), config.model, value)
        if op not in CHAT_EFFECTS and op != "LittleAgent":
            return dispatch(op, value, request_id, settings)
        if settings.get("workspace") != str(self.root):
            raise ValueError("この実行を開始した作業フォルダで開いてください")
        self.require_agent()
        options = agent_options(settings.get("agent", {}))
        profile_name = settings.get("conversation", {}).get("active_profile")
        if profile_name:
            options["profile"] = profile_name
        if op == "AgentCommand" and (not options["commands"] or not value["message"].lstrip().startswith("/")):
            return {"tag": "turn", "value": value}
        if op == "ReadCommandMode":
            return {"tag": "enabled" if options["commands"] else "disabled", "value": value}
        if op == "AgentRemember" and not options["memory"]:
            return value[1]

        from little_agent.control import StopController
        from little_agent.graph import ChatEffects, read_attachment, read_file_text, turn_prompt
        from little_agent.tools import ToolContext

        from .agent_runtime import agent_command, custom_command, studio_agent, studio_config

        config = studio_config(self.root, settings.get("_model_connection"))
        if op == "AgentCustomCommand":
            return custom_command(config, value)
        if op in ("ReadAttachment", "ReadFileText"):
            context = ToolContext(self.root, config.readable_paths, config.writable_paths)
            return read_file_text(value, context) if op == "ReadFileText" else read_attachment(value, context)
        rid = request_id.rsplit("-", 1)[0]
        stop = StopController(config.stop_hotkey)
        with self._lock:
            self._active.setdefault(rid, set()).add(stop)
        mode = settings.get("chat_model", "demo")
        try:
            if self.cancelled is not None and self.cancelled(rid):
                raise Error("実行を停止しました")
            if self._hotkey_available and op in {"AgentModel", "AgentTool", "AgentRemember", "AgentMcpResources"}:
                stop.arm()
            agent, profile = studio_agent(config, options, mode, stop)
            if agent.logger is not None:
                agent.logger.session_id = f"studio-{rid}"
            if stop.triggered:
                raise Error("実行を停止しました")
            if op in ("AgentCommand", "AgentBuiltinCommand"):
                usage = settings.get("conversation", {}).get("previous_usage", {})
                call = value if op == "AgentBuiltinCommand" else None
                return agent_command(agent, profile, call["turn"] if call else value, options, usage, call=call)
            if op == "LittleAgent":
                if mode == "demo" and value.get("file") and not options.get("prompt"):
                    return value["attachment"]
                instruction, context, history = turn_prompt(value, mode == "demo", options.get("prompt", ""))
                result = agent.run(instruction, context=context, history=history)
                if result.text.startswith("LLM request failed:"):
                    raise ValueError(result.text)
                return result.text
            return ChatEffects(agent, options, demo=mode == "demo",
                               restore_approval=settings.get("_approved_tool"),
                               node_tools=settings.get("_graph_tools")).dispatch(op, value)
        finally:
            if stop.triggered and self.cancel_run is not None:
                self.cancel_run(rid)
            stop.disarm()
            with self._lock:
                self._active[rid].discard(stop)
                if not self._active[rid]:
                    del self._active[rid]

    def stop(self, rid):
        with self._lock:
            for stop in self._active.get(rid, ()):
                stop.request_stop()

    def catalog(self, settings, connect):
        self.require_agent()
        from .agent_runtime import catalog, studio_agent, studio_config

        options = agent_options(settings)
        config = studio_config(self.root)
        result = catalog(config, options)
        if connect:
            agent, _ = studio_agent(config, options, "local")
            result["tools"] = agent.tools.names()
            result["status"] = agent.mcp.describe() if agent.mcp is not None else "なし"
            result["warnings"] = agent.mcp.warnings() if agent.mcp is not None else []
        return result

    def tool_library(self):
        self.require_agent()
        from .agent_runtime import studio_config, tool_library

        return tool_library(studio_config(self.root))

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
