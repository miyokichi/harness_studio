import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

from .components import model_messages
from .domain import DECISION_PROMPT, SKILL, tagged

ROOT = Path(__file__).resolve().parent


def post(url, payload, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urlopen(req, timeout=90) as reply:
        return json.load(reply)


def language_model(message, settings, *, api=None):
    mode = settings.get("model", "fixture-invalid")
    if mode == "fixture-invalid":
        return "判断できません"
    if mode == "fixture-valid":
        return '{"decision":"Split"}'
    if mode != "local":
        raise ValueError("unknown model adapter")
    messages = model_messages(message, settings.get("skill", SKILL))
    base = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "local-model")
    key = os.getenv("LLM_API_KEY")
    api = api if api is not None else os.getenv("LLM_API", "chat_completions")
    if api == "chat_completions":
        response = post(base + "/chat/completions", {"model": model, "temperature": 0, "messages": messages}, key)
        return response["choices"][0]["message"]["content"]
    if api == "responses":
        response = post(base + "/responses", {"model": model, "input": messages}, key)
        if response.get("status") not in (None, "completed"):
            raise ValueError(f"Responses API: {response['status']}")
        return "".join(content["text"] for item in response["output"] if item["type"] == "message"
                       for content in item["content"] if content["type"] == "output_text")
    raise ValueError("LLM_API must be chat_completions or responses")


def dispatch(op, value, request_id, settings):
    if op == "LLM":
        if settings.get("chat_model") == "local" or settings.get("model") == "local":
            return language_model({"text": value}, dict(settings, model="local"), api="chat_completions")
        return f"LLM デモ: {value}"
    if op == "Model":
        return language_model({"text": value, "system": DECISION_PROMPT, "use_run_skill": True},
                              settings, api="chat_completions")
    if op == "LanguageModel":
        return {"text": language_model(value, settings), "role": "assistant"}
    if op in ("Recall", "Retain"):
        url = os.getenv("HINDSIGHT_URL", "http://127.0.0.1:8888").rstrip("/")
        bank = quote(os.getenv("HINDSIGHT_BANK", "harness-studio"), safe="")
        url += f"/v1/default/banks/{bank}/memories"
        key = os.getenv("HINDSIGHT_API_KEY")
        if op == "Recall":
            records = post(url + "/recall", {"query": "スライド構成の修復 " + repr(value["titles"])}, key)
            return json.dumps(records.get("results", []), ensure_ascii=False)
        post(url, {"items": [{"document_id": request_id, "content": json.dumps(value, ensure_ascii=False)}]}, key)
        return value
    if op == "Lean":
        base = (ROOT / "lean/Contracts.lean").read_text(encoding="utf8")
        term = " ".join(json.dumps(value[k]) for k in ("heights", "capacity", "pages"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Query.lean"
            path.write_text(base + "\n#reduce Harness.validLayout " + term, encoding="utf8")
            p = subprocess.run([os.getenv("LEAN_BIN", "lean"), str(path)], cwd=ROOT,
                               capture_output=True, text=True, encoding="utf8", timeout=60)
        if p.returncode or p.stdout.strip() not in ("true", "false"):
            raise ValueError("Lean: " + (p.stdout + p.stderr)[:1000])
        return tagged("ok" if p.stdout.strip() == "true" else "invalid", value)
    raise ValueError(f"unknown external operation {op}")
