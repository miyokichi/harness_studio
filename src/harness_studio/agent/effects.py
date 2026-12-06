"""Bind agent cards to the services and policy for the current graph scope."""

from ..cards.agent import context, memory, model, skills, tools
from ..chat_types import node_tool_result, skipped_tool
from ..kernel import Error
from .backend import Agent, _Execution
from .llm import complete_text
from .tools import ToolContext


class AgentCardEffects:
    def __init__(self, agent: Agent, options, *, demo=False, cli=False, restore_approval=None, node_tools=None):
        self.agent = agent
        self.options = options
        self.prompt = options.get("prompt", "")
        self.model_id = options.get("model") or agent.config.model
        self.tools = None if options.get("profile_tools") else set(options["tools"])
        if cli and self.tools is not None:
            self.tools.update(options["cli_tools"])
        self.max_steps = min(options["max_steps"], max(agent.config.max_tool_steps, 1))
        self.demo = demo
        self.execution = _Execution()
        self.restore_approval = restore_approval
        self.node_tools = node_tools or {}

    def dispatch(self, op, value):
        if op == "AgentCommand":
            # The CLI dispatches slash commands before handing the turn to its graph.
            return {"tag": "turn", "value": value}
        if op == "ReadCommandMode":
            return {"tag": "disabled", "value": value}
        if op in ("ReadAttachment", "ReadFileText"):
            config = self.agent.config
            access = ToolContext(config.workspace, config.readable_paths, config.writable_paths)
            return context.read_file_text(value, access) if op == "ReadFileText" else context.read_attachment(value, access)
        if op == "AgentSkills":
            return context.select_skills(value, self.agent, demo=self.demo, prompt=self.prompt)
        if op == "AgentSkillCatalog":
            return skills.catalog(value, self.agent.skills)
        if op == "AgentSkillPrompt":
            return skills.selection_prompt(value, self.agent, model_id=self.model_id, demo=self.demo, prompt=self.prompt)
        if op == "AgentSelectSkills":
            return skills.select(value, self.agent, model_id=self.model_id)
        if op == "AgentLoadSkills":
            return skills.load(value, self.agent.skills)
        if op == "AgentRecall":
            return memory.recall(value, self.agent.memory)
        if op == "AgentPrepare":
            return self.prepare_legacy(value)
        if op == "AgentPreview":
            return context.preview(value, demo=self.demo, prompt=self.prompt)
        if op == "AgentBuildMessages":
            return context.build_messages(value, self.agent, self.options, demo=self.demo, tools=self.tools)
        if op == "LLM":
            return complete_text(self.agent.llm, self.agent.config.model, value)
        if op == "LanguageModel":
            return model.language_model(value, self.agent)
        if op == "AgentModel":
            return model.call_model(value, self.agent, model_id=self.model_id, tools=self.tools,
                                    node_tools=self.node_tools, max_steps=self.max_steps)
        if op in ("AgentTool", "AgentRunTool"):
            result = tools.run_tool(value, self.agent, self.execution, self.tools, self.restore_approval)
            return result if op == "AgentRunTool" else self.finish_tool_legacy(value, result)
        if op == "AgentSkipTool":
            return self.finish_tool_legacy(value, skipped_tool(value))
        if op == "AgentNodeResult":
            return self.finish_tool_legacy(*node_tool_result(value))
        if op == "AgentRecordTool":
            return tools.record_tool(*value)
        if op == "AgentCheckBudget":
            return model.check_budget(value, self.max_steps)
        if op == "AgentToolGate":
            return tools.approval_gate(value, self.agent, self.execution, self.tools)
        if op == "AgentApproveTool":
            return tools.ask_approval(value, self.agent, self.execution)
        if op == "AgentValidate":
            return self.finish(value).text
        if op == "AgentRemember":
            return memory.remember(value, self.agent, enabled=self.options.get("memory"))
        if op == "AgentToolCatalog":
            return tools.catalog(self.agent.tools, self.tools)
        if op == "AgentMcpResources":
            return tools.mcp_resources(value, self.agent, self.execution, self.tools)
        raise Error(f"登録されていないエージェントカード: {op}")

    def finish(self, answer):
        return model.validate_answer(answer, self.agent, self.options.get("output_schema"))

    def prepare_legacy(self, turn):
        preview = context.preview(turn, demo=self.demo, prompt=self.prompt)
        if preview["tag"] == "preview":
            return preview
        state = context.build_messages(turn, self.agent, self.options, demo=self.demo, tools=self.tools,
                                       legacy_context=True)
        return {"tag": "model", "value": state}

    def finish_tool_legacy(self, queue, result):
        progress = tools.record_tool(queue, result)
        return progress if progress["tag"] == "more" else model.check_budget(progress["value"], self.max_steps)
