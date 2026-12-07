"""Workspace file input used by graph cards and older attachment graphs."""

from pathlib import Path

from ..agent.config import AgentConfig
from ..agent.tools import ReadFileTool, ToolContext


def file_context(workspace, readable_paths=None):
    root = Path(workspace)
    if readable_paths is None:
        config = AgentConfig.from_env(root, read_dotenv=False)
        return ToolContext(root, config.readable_paths, config.writable_paths)
    return ToolContext(root, tuple(map(Path, readable_paths)))


def read_file_text(path, context):
    if not path:
        return ""
    result = ReadFileTool().run(context, path=path)
    if not result.ok:
        raise ValueError(result.content)
    return result.content


def run(path, settings):
    return read_file_text(path, settings["files"])


def read_attachment(turn, settings):
    return dict(turn, attachment=run(turn.get("file", ""), settings))
