"""Run a locally authored node script in a separate Python process."""

import ast
from contextlib import redirect_stdout
import inspect
import json
from pathlib import Path
import subprocess
import sys
from textwrap import dedent
import traceback
from types import CodeType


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
    if not any(isinstance(statement, ast.FunctionDef) and statement.name in ("run", "prepare") for statement in tree.body):
        raise ValueError("def run(value): または def prepare(value): を定義してください")
    return code


def editable_script(function, *, component=False, branching=False, request=False, prepare=False):
    def global_names(code):
        names = set(code.co_names)
        for constant in code.co_consts:
            if isinstance(constant, CodeType):
                names.update(global_names(constant))
        return names

    names = sorted(global_names(function.__code__) & function.__globals__.keys())
    imports = f"from {function.__module__} import {', '.join(names)}\n\n" if names else ""
    name = function.__name__
    if name == "<lambda>":
        module = ast.parse(inspect.getsource(inspect.getmodule(function)))
        expression = next(node for node in ast.walk(module)
                          if isinstance(node, ast.Lambda) and node.lineno == function.__code__.co_firstlineno)
        name = "operation"
        implementation = f"{name} = {ast.unparse(expression)}"
    else:
        implementation = dedent(inspect.getsource(function)).rstrip()
        if name == "run":
            if component and not branching and not request and not prepare:
                return f"{imports}{implementation}\n"
            name = "operation"
            implementation = implementation.replace("def run(", "def operation(", 1)
    arguments = "value, settings" if component else "value"
    call = f"{name}({arguments})"
    if branching:
        result = f"    port, result = {call}\n    return {{\"port\": port, \"value\": result}}"
    elif request:
        result = f"    return request({call})"
    else:
        result = f"    return {call}"
    entry = "prepare" if prepare else "run"
    return f"{imports}{implementation}\n\ndef {entry}({arguments}):\n{result}\n"


def run_script(source, value, workspace=None, *, component=None, settings=None, readable_paths=None):
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            input=json.dumps({"source": source, "value": value, "component": component, "settings": settings,
                              "readable_paths": None if readable_paths is None else list(map(str, readable_paths))},
                             ensure_ascii=True),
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


class Request:
    def __init__(self, value):
        self.value = value


def worker():
    payload = json.load(sys.stdin)
    sys.path.insert(0, str(Path.cwd()))
    try:
        def component_settings(value):
            if config := payload.get("component"):
                from harness_studio.components import resolve
                from harness_studio.store import KERNEL

                item, settings, _, _ = resolve(config, KERNEL.known, argument=value)
                if item.file_input:
                    from harness_studio.cards.read_file import file_context

                    settings["files"] = file_context(Path.cwd(), payload.get("readable_paths"))
                return settings
            return payload.get("settings") or {}

        namespace = {"continue_with": ContinueWith, "request": Request,
                     "component_settings": component_settings, "__name__": "__studio_node__"}
        with redirect_stdout(sys.stderr):
            exec(compile_script(payload["source"]), namespace)
            prepare = "run" not in namespace
            run, value = namespace["prepare" if prepare else "run"], payload["value"]
            params = list(inspect.signature(run).parameters.values())
            if len(params) > 1 and params[1].name == "settings" and params[1].kind in (
                    inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
                value = run(value, component_settings(value))
            elif len(params) > 1 and params[1].name == "settings" and params[1].kind == inspect.Parameter.KEYWORD_ONLY:
                value = run(value, settings=component_settings(value))
            else:
                value = run(value)
        if isinstance(value, ContinueWith):
            answer = {"mode": "continue", "value": value.value}
        elif prepare or isinstance(value, Request):
            answer = {"mode": "request", "value": value.value if isinstance(value, Request) else value}
        else:
            answer = {"mode": "output", "value": value}
        reply = json.dumps({"answer": answer}, ensure_ascii=True, allow_nan=False)
    except BaseException as exc:
        frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == SCRIPT_FILE]
        location = f"{frames[-1].lineno}行目: " if frames else ""
        reply = json.dumps({"error": f"{location}{type(exc).__name__}: {exc}"}, ensure_ascii=True)
    sys.stdout.write(reply)


if __name__ == "__main__":
    worker()
