"""Connect Studio graph effects to little-agent profiles and capabilities."""

from dataclasses import replace
import os

from little_agent import agents
from little_agent.commands import CommandContext, CommandRegistry
from little_agent.config import AgentConfig, builtin_skills_dir
from little_agent.control import StopController
from little_agent.factory import build_agent
from little_agent.llm import LocalRuleClient, OpenAICompatibleChatClient
from little_agent.logging import UsageTotals
from little_agent.mcp.config import load_mcp_config
from little_agent.mcp.tools import ListMcpResourcesTool, ReadMcpResourceTool
from little_agent.memory.store import FileMemoryStore
from little_agent.messages import Message
from little_agent.session import ChatSession
from little_agent.skills.loader import SkillLoader
from little_agent.tools import DelegateTaskTool, DelegateTasksTool, default_tools

from .chat_types import STUDIO_TOOLS, unknown_command
from .kernel import Error


def studio_config(workspace, connection=None):
    base_url = os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "http://127.0.0.1:8080/v1"
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "local"
    if connection is not None:
        base_url, api_key = connection["base_url"], connection["api_key"]
    return replace(AgentConfig.from_env(workspace),
                   model=os.getenv("LLM_MODEL") or os.getenv("LITTLE_AGENT_MODEL") or "local-model",
                   openai_base_url=base_url, openai_api_key=api_key,
                   enable_logging=os.getenv("LITTLE_AGENT_ENABLE_LOGGING", "").lower() in {"1", "true", "yes", "on"})


def studio_profile(config, options):
    requested = options["profile"] or config.active_agent
    if not requested:
        # Existing Studio designs used these two workspace tools without loading any Skill or MCP files.
        return replace(agents.default_profile(config), skills=[], core_tools=list(STUDIO_TOOLS))
    profile = agents.resolve_active(config, requested)
    available = profile.enabled_skills()
    wanted = options["skills"]
    if wanted is not None:
        # Load the library only where the original profile already used it.
        if not profile.builtin and profile.skills is None:
            profile = replace(profile, library_dir=profile.own_skills_dir)
        profile = replace(profile, skills=[name for name in wanted if name in available])
    return profile


def configured_servers(config, profile, options):
    if not (options["profile"] or config.active_agent):
        return []
    selected = profile.mcp_selection()
    requested = options["mcp_servers"]
    if requested is None:
        return selected
    return requested if selected is None else [name for name in requested if name in selected]


def studio_model_client(config, mode):
    if mode == "demo":
        return LocalRuleClient()
    if mode == "local":
        return OpenAICompatibleChatClient(config.openai_api_key, config.openai_base_url,
                                          timeout=config.llm_timeout_seconds)
    raise Error("モデル設定が不正です")


def studio_agent(config, options, mode, stop=None):
    profile = studio_profile(config, options)
    config = replace(config, model=options.get("model") or config.model, max_tool_steps=options["max_steps"])
    client = studio_model_client(config, mode)
    if mode == "demo":
        config = replace(config, mcp_config_paths=(), enable_logging=False)
    selected = configured_servers(config, profile, options)
    mcp = None
    if config.mcp_config_paths and selected != []:
        from little_agent.mcp.manager import shared_manager

        mcp = shared_manager(config).view(selected)
    # Control the selected MCP view here. An empty selection must not fall back to the factory default.
    if mcp is None:
        config = replace(config, mcp_config_paths=())
    memory = FileMemoryStore.from_config(config) if options["memory"] else None
    stop = stop or StopController(config.stop_hotkey)
    agent = build_agent(config, profile, lambda _name, _args: False, stop, memory=memory, mcp=mcp, llm=client)
    return agent, profile


def catalog(config, options):
    profile = studio_profile(config, options)
    servers = load_mcp_config(config.mcp_config_paths, config.workspace)
    return {"profiles": ["default", *agents.list_agents(config.agents_dir)],
            "skills": (agents.resolve_active(config, options["profile"]).enabled_skills()
                       if options["profile"] or config.active_agent else []),
            "tools": default_tools(profile.core_tools_set()).names(),
            "servers": [{"name": name, "disabled": server.disabled,
                         "transport": server.transport} for name, server in servers.items()]}


def tool_library(config):
    core = default_tools()
    groups = (
        ("組み込み", [core.get(name) for name in core.names()]),
        ("A2A 委譲", [DelegateTaskTool(config), DelegateTasksTool(config)]),
        ("永続メモリ", FileMemoryStore.from_config(config).tools()),
        ("MCP リソース", [ListMcpResourcesTool([]), ReadMcpResourceTool([])]),
        ("同梱 Skill", SkillLoader(builtin_skills_dir()).load_tools()),
    )
    return [{"group": group, "tools": [
        {"name": tool.name, "description": tool.description, "parameters": tool.parameters,
         "confirmation": tool.requires_confirmation} for tool in tools]}
        for group, tools in groups]


def agent_command(agent, profile, turn, options, usage, *, call=None):
    text = turn["message"].strip()
    if not options["profile_tools"]:
        agent.tools = agent.tools.restricted_to(set(options["tools"]))
    session = ChatSession(agent)
    session.history.extend(Message(role=entry["role"], content=entry["content"]) for entry in turn.get("history", []))
    registry = CommandRegistry(agent.config.commands_dir, agent.config.global_commands_dir)
    context = CommandContext(session=session, registry=registry, active_agent=profile.name, usage=UsageTotals(**usage))
    control = {}

    def activate(name):
        agents.resolve_active(agent.config, name)
        control["profile"] = name
        return f"プロファイルを {name} に切り替えました"

    context.activate = activate
    if call is None:
        result = registry.dispatch(context, text)
        name = (text[1:].split(maxsplit=1) or [""])[0].lower()
    else:
        name = call["name"]
        command = registry.builtins.get(registry.aliases.get(name, name) or "help")
        if command is None:
            return {"tag": "result", "value": unknown_command(call)}
        result = command.handler(context, call["args"])
    if result.agent_prompt:
        return {"tag": "turn", "value": dict(turn, message=result.agent_prompt)}
    if result.should_exit or name == "clear":
        control["clear"] = True
    return {"tag": "result", "value": result.output or "会話を終了しました", "control": control}


def custom_command(config, call):
    registry = CommandRegistry(config.commands_dir, config.global_commands_dir)
    command = registry.custom.get(call["name"])
    if command is None:
        return {"tag": "missing", "value": call}
    prompt = command.render(call["args"])
    reply = ({"tag": "turn", "value": dict(call["turn"], message=prompt)} if prompt
             else {"tag": "result", "value": "会話を終了しました"})
    return {"tag": "found", "value": reply}
