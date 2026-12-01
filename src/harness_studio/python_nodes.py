"""Run a locally authored node script in a separate Python process."""

import ast
from contextlib import redirect_stdout
import json
from pathlib import Path
import subprocess
import sys
import traceback


PYTHON_EFFECT = "@python"
SCRIPT_FILE = "<node script>"


def compile_script(source):
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Python スクリプトを入力してください")
    try:
        tree = ast.parse(source, filename=SCRIPT_FILE)
        code = compile(tree, SCRIPT_FILE, "exec")
    except SyntaxError as exc:
        raise ValueError(f"{exc.lineno}行目: {exc.msg}") from exc
    if not any(isinstance(statement, ast.FunctionDef) and statement.name == "run" for statement in tree.body):
        raise ValueError("def run(value): を定義してください")
    return code


def run_script(source, value, workspace=None):
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            input=json.dumps({"source": source, "value": value}, ensure_ascii=True),
            encoding="utf-8", capture_output=True, cwd=workspace, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Python スクリプトが30秒以内に終了しませんでした") from exc
    if result.returncode:
        raise ValueError(f"Python プロセスが終了しました（終了コード {result.returncode}）")
    reply = json.loads(result.stdout)
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply["answer"]


class ContinueWith:
    def __init__(self, value):
        self.value = value


def worker():
    request = json.load(sys.stdin)
    sys.path.insert(0, str(Path.cwd()))
    try:
        namespace = {"continue_with": ContinueWith, "__name__": "__studio_node__"}
        with redirect_stdout(sys.stderr):
            exec(compile_script(request["source"]), namespace)
            value = namespace["run"](request["value"])
        answer = ({"mode": "continue", "value": value.value} if isinstance(value, ContinueWith)
                  else {"mode": "output", "value": value})
        reply = json.dumps({"answer": answer}, ensure_ascii=True, allow_nan=False)
    except BaseException as exc:
        frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == SCRIPT_FILE]
        location = f"{frames[-1].lineno}行目: " if frames else ""
        reply = json.dumps({"error": f"{location}{type(exc).__name__}: {exc}"}, ensure_ascii=True)
    sys.stdout.write(reply)


if __name__ == "__main__":
    worker()
