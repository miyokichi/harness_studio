"""Cards for attachments, Skill selection, and assembling model messages."""

from dataclasses import asdict

from ...agent.messages import Message
from ...agent.tools import ReadFileTool, ToolContext
from ...chat_types import AGENT_SYSTEM_TEMPLATE
from ...kernel import Error


def read_file_text(path, context: ToolContext):
    if not path:
        return ""
    result = ReadFileTool().run(context, path=path)
    if not result.ok:
        raise Error(result.content)
    return result.content


def read_attachment(turn, context: ToolContext):
    return dict(turn, attachment=read_file_text(turn.get("file", ""), context))


def turn_prompt(turn, demo=False, prompt=""):
    file = turn.get("file")
    context = turn.get("context")
    if file:
        context = dict(context or {}, file=file, text=turn.get("attachment", ""))
    history = [Message(role=m["role"], content=m["content"]) for m in turn.get("history", [])]
    instruction = turn.get("model_prompt", turn["message"])
    return prompt or ("list workspace" if demo else instruction), context, history


def select_skills(turn, agent, *, demo, prompt):
    instruction, context, _ = turn_prompt(turn, demo, prompt)
    text = agent._compose_prompt(instruction, context)
    return dict(turn, skill_prompts=[skill.as_prompt() for skill in agent.skills.select_for_text(text)])


def preview(turn, *, demo, prompt):
    if demo and turn.get("file") and not prompt:
        return {"tag": "preview", "value": turn.get("attachment", "")}
    return {"tag": "model", "value": turn}


def build_messages(turn, agent, options, *, demo, tools, legacy_context=False):
    instruction, context, history = turn_prompt(turn, demo, options.get("prompt", ""))
    skill_prompts, memory_sections = turn.get("skill_prompts"), turn.get("memory_sections")
    if not legacy_context:
        skill_prompts, memory_sections = skill_prompts or [], memory_sections or []
    messages = agent.prepare_messages(instruction, context, options.get("output_schema"), history,
                                     tool_names=tools, skill_prompts=skill_prompts, memory_sections=memory_sections,
                                     system_template=turn.get("system_template", AGENT_SYSTEM_TEMPLATE),
                                     instructions=options["instructions"])
    return {"step": 0, "messages": [asdict(message) for message in messages]}
