"""Reusable typed components for editable Studio graphs."""

from dataclasses import dataclass
import json
import operator
import re
from string import Formatter
from typing import Callable

from . import json_schema


def is_message(value):
    return (isinstance(value, dict) and isinstance(value.get("text"), str)
            and isinstance(value.get("system", ""), str)
            and type(value.get("use_run_skill", False)) is bool
            and isinstance(value.get("history", []), list)
            and all(isinstance(row, dict) and row.get("role") in ("user", "assistant")
                    and isinstance(row.get("content"), str) for row in value.get("history", [])))


def is_table(value):
    return isinstance(value, list) and all(isinstance(row, dict) for row in value)


def is_loop_state(value):
    return (isinstance(value, dict) and is_table(value.get("rows")) and is_table(value.get("results"))
            and len(value["results"]) <= len(value["rows"]))


def is_loop_item(value):
    return is_loop_state(value) and len(value["results"]) < len(value["rows"])


def is_question(value):
    return (is_message(value) and isinstance(value.get("actions"), list) and bool(value["actions"])
            and all(isinstance(action, str) and action.strip() for action in value["actions"])
            and len(set(value["actions"])) == len(value["actions"]))


TYPES = {"Message": is_message, "JSON": lambda v: isinstance(v, dict), "Table": is_table,
         "LoopState": is_loop_state, "LoopItem": is_loop_item, "Question": is_question}


def as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def at(value, path):
    for key in path:
        value = value[key]
    return value


def parameter_paths(node, allowed):
    paths = node.get("parameter_bindings", {})
    if not isinstance(paths, dict) or paths.keys() - set(allowed):
        raise ValueError("接続できないパラメータが指定されています")
    for key, path in paths.items():
        if not isinstance(path, list) or any(type(part) not in (str, int) for part in path):
            raise ValueError(f"{key}: 受け取るフィールドの指定が不正です")
    return paths


def read_bound_parameters(paths, argument, text_parameters):
    values = {}
    for key, path in paths.items():
        value = argument
        try:
            for part in path:
                value = value[int(part) if isinstance(value, list) else part]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            name = ".".join(map(str, path))
            raise ValueError(f"{key}: 前のノードから「{name}」を受け取れません") from exc
        values[key] = value["text"] if key in text_parameters and is_message(value) else value
    return values


def template_parts(template):
    parts = list(Formatter().parse(template))
    if any(spec or conversion for _, _, spec, conversion in parts):
        raise ValueError("Use a named field such as {name}, or {input}.")
    return parts


def format_text(template, value, *, message=False):
    fields = {**value, "input": value} if isinstance(value, dict) else {"input": value}
    if message:
        fields["input"] = value["text"]
    return "".join(literal + (as_text(fields[key]) if key is not None else "")
                   for literal, key, _, _ in template_parts(template))


def chat_input(value, settings):
    turn = {"file": "", "history": [], **value}
    if settings["output_type"] == "Turn":
        return turn
    return {"text": turn["message"], "role": "user", "file": turn["file"], "history": turn["history"]}


def chat_output(value, settings):
    result = {"text": value} if isinstance(value, str) else value
    return result["text"] if settings["output_type"] == "Text" else dict(result, role="assistant")


def model_messages(message, skill):
    system = message.get("system", "")
    if message.get("use_run_skill"):
        system = skill + "\n" + system
    messages = [{"role": "system", "content": system}] if system else []
    messages.extend({key: row[key] for key in ("role", "content")} for row in message.get("history", []))
    messages.append({"role": "user", "content": message["text"]})
    return messages


def prompt(value, settings):
    text = format_text(settings["template"], value, message=settings["input_type"] == "Message")
    if settings["target"]:
        record = {**value, settings["target"]: text}
        if settings["input_type"] in ("Turn", "AttachedTurn") and settings["system"]:
            record["system_template"] = settings["system"]
        return record
    metadata = value if settings["input_type"] == "Message" else {}
    return {**metadata, "text": text, "system": settings["system"], "use_run_skill": settings["use_run_skill"]}


def parser(value, settings):
    if settings["mode"] == "stringify":
        return {"text": as_text(value)}
    rows = value if isinstance(value, list) else [value]
    return {"text": settings["separator"].join(format_text(settings["template"], row) for row in rows)}


def convert(value, settings):
    source, target = settings["input_type"], settings["output_type"]
    if source == target:
        return value
    if source == "Message":
        value = value["text"]
    if target in ("Text", "Message"):
        text = as_text(value)
        return {"text": text} if target == "Message" else text
    if isinstance(value, str):
        value = json.loads(value)
    if target == "Table" and isinstance(value, dict):
        return [value]
    if target == "JSON" and isinstance(value, list):
        return {"rows": value}
    return value


def data_operations(value, settings):
    operation = settings["operation"]
    if operation == "get":
        return at(value, settings["path"])
    if operation == "map":
        return {key: at(value, path) for key, path in settings["fields"].items()}
    if operation == "update":
        return {**value, **settings["fields"]}
    if operation == "filter":
        return [row for row in value if settings["field"] in row and row[settings["field"]] == settings["value"]]
    keys = settings["keys"]
    return {key: item for key, item in value.items() if (key in keys) == (operation == "select")}


COMPARISONS = {"equals": operator.eq, "not equals": operator.ne, "contains": operator.contains,
               "starts with": str.startswith, "ends with": str.endswith}


def compare_text(subject, comparison, method, *, case_sensitive):
    if method == "regex":
        return re.search(comparison, subject) is not None
    if not case_sensitive:
        subject, comparison = subject.casefold(), comparison.casefold()
    return COMPARISONS[method](subject, comparison)


def if_else(value, settings):
    subject = at(value, settings["path"])
    subject = subject["text"] if is_message(subject) else subject
    if not isinstance(subject, str):
        raise ValueError("The comparison field must contain text.")
    if settings["trim"]:
        subject = subject.strip()
    result = compare_text(subject, settings["match"], settings["operator"], case_sensitive=settings["case_sensitive"])
    port = "true_result" if result else "false_result"
    override = settings[port]
    if override is not None:
        value = override if settings["input_type"] == "Text" else dict(value, text=override)
    return port, value


def decode_structured(text, schema, output_type):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not TYPES[output_type](value) or json_schema.validate(value, schema):
        return None
    return value


def structured_output(value, settings):
    raw = at(value, settings["path"])
    raw = raw["text"] if is_message(raw) else raw
    result = decode_structured(raw, settings["schema"], settings["output_type"])
    port, payload = ("invalid", value) if result is None else ("valid", result)
    return port, at(payload, settings["ports"].get(port, {}).get("path", []))


def message_history(value, settings):
    return [dict(row) for row in value.get("history", []) if not settings["role"] or row["role"] == settings["role"]]


def step_loop(value, settings):
    if len(value["rows"]) == len(value["results"]):
        return "done", value["results"]
    return "item", value


def collect_loop(pair, settings):
    state, result = pair
    return dict(state, results=[*state["results"], result])


def question(value, settings):
    return {"text": value["text"], "actions": settings["actions"]}


@dataclass(frozen=True)
class Component:
    label: str
    input: str
    outputs: dict
    run: Callable
    defaults: dict
    choices: dict


def component(label, input_type, output, run, /, *, choices=None, **defaults):
    outputs = output if isinstance(output, dict) else {"next": output}
    return Component(label, input_type, outputs, run, defaults, choices or {})


DATA_TYPES = ["Text", "Message", "JSON", "Table"]
COMPONENTS = {
    "TextInput": component("Text Input · テキスト入力", "Text", "Message",
                           lambda v, s: {"text": v if s["text"] is None else s["text"]}, text=None),
    "TextOutput": component("Text Output · テキスト出力", "Message", "Text",
                            lambda v, s: v["text"] if s["text"] is None else s["text"], text=None),
    "ChatInput": component("Chat Input · 会話入力", "Turn", "$output_type", chat_input, output_type="Message",
                           choices={"output_type": ["Message", "Turn"]}),
    "ChatOutput": component("Chat Output · 会話出力", "$input_type", "$output_type", chat_output,
                            input_type="Message", output_type="Message",
                            choices={"input_type": ["Message", "Text"], "output_type": ["Message", "Text"]}),
    "MessageHistory": component("Message History · 会話履歴", "$input_type", "Table", message_history,
                                input_type="Turn", role="", choices={"input_type": ["Turn", "Message"],
                                                                    "role": ["", "user", "assistant"]}),
    "PromptTemplate": component("Prompt Template · プロンプト", "$input_type", "$output_type", prompt,
                                input_type="JSON", output_type="Message", template="{input}", system="",
                                use_run_skill=False, target=""),
    "Parser": component("Parser · データをテキストに変換", "$input_type", "Message", parser,
                        input_type="JSON", mode="template", template="{input}", separator="\n",
                        choices={"input_type": ["JSON", "Table"], "mode": ["template", "stringify"]}),
    "TypeConvert": component("Type Convert · 型変換", "$input_type", "$output_type", convert,
                             input_type="Message", output_type="Text",
                             choices={"input_type": DATA_TYPES, "output_type": DATA_TYPES}),
    "DataOperations": component("Data Operations · データ操作", "$input_type", "$output_type", data_operations,
                                input_type="JSON", output_type="JSON", operation="select", path=[], keys=[],
                                fields={}, field="", value=None,
                                choices={"operation": ["select", "remove", "update", "filter", "get", "map"]}),
    "IfElse": component("If-Else · 条件分岐", "$input_type",
                        {"true_result": "$input_type", "false_result": "$input_type"}, if_else,
                        input_type="Text", operator="equals", match="", path=[], trim=False, case_sensitive=False,
                        true_result=None, false_result=None, choices={"operator": [*COMPARISONS, "regex"]}),
    "StructuredOutput": component("Structured Output · 構造化出力", "$input_type",
                                  {"valid": "$output_type", "invalid": "$input_type"}, structured_output,
                                  input_type="Message", output_type="JSON", schema={}, path=[], ports={},
                                  choices={"output_type": ["JSON", "Table"]}),
    "LoopStart": component("Loop · 一覧を開始", "Table", "LoopState", lambda v, s: {"rows": v, "results": []}),
    "Loop": component("Loop · 項目に分岐", "LoopState", {"item": "LoopItem", "done": "Table"}, step_loop),
    "LoopValue": component("Loop · 項目を取り出す", "LoopItem", "JSON", lambda v, s: v["rows"][len(v["results"])]),
    "LoopCollect": component("Loop · 結果を集める", "LoopItem*JSON", "LoopState", collect_loop),
    "Question": component("Human Input · 質問と選択肢", "Message", "Question", question, actions=["続ける", "停止"]),
}


STATIC_PARAMETERS = {"input_type", "output_type", "ports", "target"}
_NO_ARGUMENT = object()


def catalog():
    return {key: {"label": item.label, "input": item.input, "outputs": item.outputs,
                  "defaults": item.defaults, "choices": item.choices,
                  "bindable": [name for name in item.defaults if name not in STATIC_PARAMETERS]}
            for key, item in COMPONENTS.items()}


def resolve(node, known, *, argument=_NO_ARGUMENT):
    item = COMPONENTS[node["component"]]
    options = node.get("settings", {})
    if not isinstance(options, dict) or options.keys() - item.defaults.keys():
        raise ValueError(f"{item.label}: unknown settings")
    settings = {**item.defaults, **options}
    paths = parameter_paths(node, item.defaults.keys() - STATIC_PARAMETERS)
    if paths:
        if argument is _NO_ARGUMENT:
            # Port validation needs a valid setting of the right shape before any value is available.
            settings.update((key, item.defaults[key]) for key in paths)
        else:
            text_parameters = {key for key in paths if isinstance(item.defaults[key], str)
                               or key in ("text", "true_result", "false_result")}
            settings.update(read_bound_parameters(paths, argument, text_parameters))
    for key, value in settings.items():
        default = item.defaults[key]
        if default is not None and type(value) is not type(default):
            raise ValueError(f"{item.label}: invalid setting {key}")
        if key == "text" and not isinstance(value, str):
            if value is not None or (key in paths and argument is not _NO_ARGUMENT):
                raise ValueError(f"{item.label}: text には文字列が必要です")
        if key in item.choices and value not in item.choices[key]:
            raise ValueError(f"{item.label}: invalid choice for {key}")
    if node["component"] == "PromptTemplate":
        if settings["output_type"] != ("Message" if not settings["target"] else settings["input_type"]):
            raise ValueError("Prompt Template must return Message or write a field of its input type.")
    if "template" in settings:
        template_parts(settings["template"])
    if "path" in settings and any(type(key) not in (str, int) for key in settings["path"]):
        raise ValueError("A field path must contain keys or array indexes.")
    if settings.get("operation") == "map" and any(
        not isinstance(path, list) or any(type(key) not in (str, int) for key in path)
        for path in settings["fields"].values()
    ):
        raise ValueError("Each mapped field needs a path with keys or array indexes.")
    if node["component"] == "IfElse":
        if settings["operator"] == "regex":
            re.compile(settings["match"])
        for key in item.outputs:
            if settings[key] is not None and (not isinstance(settings[key], str)
                                             or settings["input_type"] not in ("Text", "Message")):
                raise ValueError("If-Else output text can be set for Text or Message input.")
    if node["component"] == "Question" and not is_question({"text": "", "actions": settings["actions"]}):
        raise ValueError("Human Input needs distinct, non-empty choices.")

    def port_type(type_name):
        result = settings[type_name[1:]] if type_name.startswith("$") else type_name
        if not known(result):
            raise ValueError(f"{item.label}: unknown type {result}")
        return result

    outputs = {key: port_type(typ) for key, typ in item.outputs.items()}
    for key, binding in settings.get("ports", {}).items():
        if (key not in outputs or not isinstance(binding, dict) or not known(binding.get("type"))
                or not isinstance(binding.get("path"), list)
                or any(type(part) not in (str, int) for part in binding["path"])):
            raise ValueError("分岐の出力には端子名・型・フィールドのパスを指定してください")
        outputs[key] = binding["type"]
    return item, settings, port_type(item.input), outputs
