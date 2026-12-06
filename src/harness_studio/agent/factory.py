"""Agent construction from a profile.

The one place an :class:`~harness_studio.agent.backend.Agent` is assembled, so the CLI and
the A2A server build the *same* runtime and differ only in what they pass:
chat supplies a memory store and a session, a served task supplies neither.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from harness_studio.agent.backend import Agent
from harness_studio.agent.profiles import AgentProfile
from harness_studio.agent.config import AgentConfig
from harness_studio.agent.control import StopController
from harness_studio.agent.memory.store import MemoryStore, NullMemoryStore
from harness_studio.agent.skills.loader import SkillLoader

if TYPE_CHECKING:
    from harness_studio.agent.mcp.manager import McpView


def build_agent(
    config: AgentConfig,
    profile: AgentProfile,
    confirm,
    stop: StopController,
    depth: int = 0,
    memory: MemoryStore | None = None,
    mcp: "McpView | None" = None,
    llm=None,
    skill_names=None,
    mcp_servers=None,
) -> Agent:
    """Construct an Agent for a profile (use agents.default_profile for the library).

    Profile overrides (model / max_tool_steps / require_confirmation) are layered
    onto the base config; ``core_tools`` filters the built-in core tools; and the
    skill loader is pointed at the skills the profile declares.

    ``memory`` is the persistence the agent gets. It defaults to
    :class:`~harness_studio.agent.memory.store.NullMemoryStore`, so an agent remembers
    nothing unless a caller deliberately hands it a store — which is what makes
    ``chat --no-memory`` and A2A serving safe by construction rather than by
    remembering to switch something off.

    ``depth`` is the A2A delegation depth of this agent. While it is below
    ``config.max_delegation_depth`` — and the profile allows the tools — the agent
    gets ``delegate_task``/``delegate_tasks`` so it can hand subtasks to peer
    agents over A2A; at the limit they are omitted.
    """

    effective = replace(
        config,
        model=profile.model or config.model,
        max_tool_steps=(
            profile.max_tool_steps if profile.max_tool_steps is not None else config.max_tool_steps
        ),
        require_confirmation=(
            profile.require_confirmation
            if profile.require_confirmation is not None
            else config.require_confirmation
        ),
    )
    names = profile.skill_names()
    if skill_names is not None:
        names = set(skill_names) if names is None else names.intersection(skill_names)
    skills = SkillLoader([root.resolve() for root in profile.skill_roots()], names=names)
    selected = profile.mcp_selection()
    if mcp_servers is not None:
        selected = list(mcp_servers) if selected is None else [name for name in selected if name in mcp_servers]
    if mcp is None and config.mcp_config_paths and selected != []:
        from harness_studio.agent.mcp.manager import shared_manager

        mcp = shared_manager(config).view(selected)
    agent = Agent(
        config=effective,
        skills=skills,
        confirm=confirm,
        stop=stop,
        core_tools=profile.core_tools_set(),
        memory=memory or NullMemoryStore(),
        mcp=mcp,
        llm=llm,
    )

    if depth < config.max_delegation_depth:
        # Imported lazily: the delegation tools pull in the A2A client stack,
        # which in turn may spawn servers that import this module.
        from harness_studio.agent.tools.delegation import DelegateTasksTool, DelegateTaskTool

        # ``stop`` is passed so a long delegation is abandoned (and the peer's
        # task cancelled) when the emergency-stop hotkey fires. The delegation
        # tools see ``effective`` so a granted workspace is what they can hand on.
        for tool in (
            DelegateTaskTool(config=effective, depth=depth, stop=stop),
            DelegateTasksTool(config=effective, depth=depth, stop=stop),
        ):
            if profile.tool_allowed(tool.name):
                agent.tools.register(tool)
    return agent
