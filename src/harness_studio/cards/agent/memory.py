"""Cards for reading and updating conversation memory."""

from ...agent.messages import Message


def recall(turn, memory):
    return dict(turn, memory_sections=[list(section) for section in memory.sections()])


def remember(value, agent, *, enabled):
    turn, answer = value
    if enabled and agent.memory.enabled:
        messages = [Message(role="user", content=turn["message"]), Message(role="assistant", content=answer)]
        agent.memory.learn(messages, agent.llm, agent.config.model)
    return answer
