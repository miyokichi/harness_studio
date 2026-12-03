"""Shared model settings for Studio's OpenAI-compatible clients."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shlex


LLM_ENV_NAMES = {
    "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_API",
    "OPENAI_BASE_URL", "OPENAI_API_KEY", "LITTLE_AGENT_MODEL",
}
DEFAULT_BASE_URL = "http://127.0.0.1:8080/v1"


def load_llm_env(path: Path) -> None:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return
    values = {}
    for number, line in enumerate(lines, 1):
        name, separator, raw = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if name not in LLM_ENV_NAMES or name in os.environ:
            continue
        raw = raw.lstrip()
        try:
            if not separator:
                raise ValueError()
            if raw.startswith(("'", '"')):
                value, = shlex.split(raw, comments=True)
            else:
                value = "" if raw.startswith("#") else re.split(r"\s+#", raw, maxsplit=1)[0].rstrip()
        except ValueError:
            raise ValueError(f"{path.name} の{number}行目で {name} を NAME=value の形式で指定してください") from None
        values[name] = value
    for name, value in values.items():
        os.environ.setdefault(name, value)


@dataclass(frozen=True)
class ModelConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    api: str


def configured_model_server() -> bool:
    return bool(os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL"))


def model_config() -> ModelConfig:
    openai_url = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    base_url = (os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    key = os.getenv("LLM_API_KEY")
    if key is None and base_url == openai_url:
        key = os.getenv("OPENAI_API_KEY")
    return ModelConfig(
        base_url, os.getenv("LLM_MODEL") or os.getenv("LITTLE_AGENT_MODEL") or "local-model",
        key or "", os.getenv("LLM_API", "chat_completions"),
    )
