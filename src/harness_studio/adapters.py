import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

from .domain import SKILL, tagged

ROOT = Path(__file__).resolve().parent


def post(url, payload, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urlopen(req, timeout=90) as reply:
        return json.load(reply)


def dispatch(op, value, request_id, settings):
    if op == "Model":
        mode = settings.get("model", "fixture-invalid")
        if mode == "fixture-invalid":
            return "判断できません"
        if mode == "fixture-valid":
            return '{"decision":"Split"}'
        if mode != "local":
            raise ValueError("unknown model adapter")
        base = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
        response = post(base + "/chat/completions", {
            "model": os.getenv("LLM_MODEL", "local-model"), "temperature": 0,
            "messages": [{"role":"system", "content":settings.get("skill", SKILL) +
                          '\nReturn JSON only: {"decision":"Split"} or {"decision":"Stop"}.'},
                         {"role":"user","content":value}]}, os.getenv("LLM_API_KEY"))
        return response["choices"][0]["message"]["content"]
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
