"""Types, parameters and registration for the Studio card library."""

from dataclasses import dataclass
import json  # Imported by saved Python scripts generated before cards had their own modules.
import re
from typing import Callable

from .cards import (
    chat_input, chat_output, data_operations, fields, human_confirmation, if_else, llm, loop, loop_collect,
    loop_start, loop_value, message_history, parser, prompt_template, question, read_file, structured_output,
    text_input, text_output, type_convert,
)
from .cards.common import (
    COMPARISONS, TYPES, as_text, at, compare_text, format_text, is_message, is_question,
    model_messages, template_parts,
)
from .cards.structured_output import decode_structured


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


@dataclass(frozen=True)
class Component:
    label: str
    input: str
    outputs: dict
    run: Callable
    defaults: dict
    choices: dict
    effect: str | None
    file_input: bool = False


def component(label, input_type, output, run, /, *, choices=None, effect=None, file_input=False, **defaults):
    outputs = output if isinstance(output, dict) else {"next": output}
    return Component(label, input_type, outputs, run, defaults, choices or {}, effect, file_input)


DATA_TYPES = ["Text", "Message", "JSON", "Table"]
COMPONENTS = {
    "TextInput": component("Text Input · テキスト入力", "Text", "Message",
                           text_input.run, text=None),
    "TextOutput": component("Text Output · テキスト出力", "Message", "Text",
                            text_output.run, text=None),
    "ReadFileText": component("ファイルの本文を読む", "Text", "Text", read_file.run, file_input=True),
    "ReadChatAttachment": component("添付ファイルを読む", "Turn", "Turn", read_file.read_attachment, file_input=True),
    "ChatInput": component("Chat Input · 会話入力", "Turn", "$output_type", chat_input.run, output_type="Message",
                           choices={"output_type": ["Message", "Turn"]}),
    "ChatOutput": component("Chat Output · 会話出力", "$input_type", "$output_type", chat_output.run,
                            input_type="Message", output_type="Message",
                            choices={"input_type": ["Message", "Text"], "output_type": ["Message", "Text"]}),
    "MessageHistory": component("Message History · 会話履歴", "$input_type", "Table", message_history.run,
                                input_type="Turn", role="", choices={"input_type": ["Turn", "Message"],
                                                                    "role": ["", "user", "assistant"]}),
    "PromptTemplate": component("Prompt Template · プロンプト", "$input_type", "$output_type", prompt_template.run,
                                input_type="JSON", output_type="Message", template="{input}", system="",
                                use_run_skill=False, target=""),
    "Parser": component("Parser · データをテキストに変換", "$input_type", "Message", parser.run,
                        input_type="JSON", mode="template", template="{input}", separator="\n",
                        choices={"input_type": ["JSON", "Table"], "mode": ["template", "stringify"]}),
    "TypeConvert": component("Type Convert · 型変換", "$input_type", "$output_type", type_convert.run,
                             input_type="Message", output_type="Text",
                             choices={"input_type": DATA_TYPES, "output_type": DATA_TYPES}),
    "DataOperations": component("Data Operations · データ操作", "$input_type", "$output_type", data_operations.run,
                                input_type="JSON", output_type="JSON", operation="select", path=[], keys=[],
                                fields={}, field="", value=None,
                                choices={"operation": ["select", "remove", "update", "filter", "get", "map"]}),
    "GetField": component("フィールドを取り出す", "$input_type", "$output_type", fields.get_value,
                          input_type="JSON", output_type="JSON", path=[], fallback=None),
    "SetField": component("フィールドに書き込む", "JSON", "$output_type", fields.set_value,
                          output_type="JSON", path=[], field="value", value=None, merge=False),
    "IfElse": component("If-Else · 条件分岐", "$input_type",
                        {"true_result": "$input_type", "false_result": "$input_type"}, if_else.run,
                        input_type="Text", operator="equals", match="", path=[], trim=False, case_sensitive=False,
                        true_result=None, false_result=None, choices={"operator": [*COMPARISONS, "regex"]}),
    "StructuredOutput": component("Structured Output · 構造化出力", "$input_type",
                                  {"valid": "$output_type", "invalid": "$input_type"}, structured_output.run,
                                  input_type="Message", output_type="JSON", schema={}, path=[], ports={},
                                  choices={"output_type": ["JSON", "Table"]}),
    "LoopStart": component("Loop · 一覧を開始", "Table", "LoopState", loop_start.run),
    "Loop": component("Loop · 項目に分岐", "LoopState", {"item": "LoopItem", "done": "Table"}, loop.run),
    "LoopValue": component("Loop · 項目を取り出す", "LoopItem", "JSON", loop_value.run),
    "LoopCollect": component("Loop · 結果を集める", "LoopItem*JSON", "LoopState", loop_collect.run),
    "Question": component("Human Input · 質問と選択肢", "Message", "Question", question.run,
                          text=None, actions=["続ける", "停止"]),
    "HumanConfirmation": component("人に確認", "Text", "Text", human_confirmation.run,
                                   effect="HumanInput", text=None, actions=["続ける", "停止"]),
    "LLM": component("LLM", "Text", "Text", llm.run, effect="LLM"),
}


STATIC_PARAMETERS = {"input_type", "output_type", "ports", "target"}
LEGACY_COMPONENTS = {"ReadChatAttachment", "TextInput", "TextOutput", "ChatOutput", "HumanConfirmation",
                     "Parser", "LoopStart", "Loop", "LoopValue", "LoopCollect"}
LEGACY_CHOICES = {"DataOperations": {"operation": ["get", "update"]}}
# Stored graphs can omit output_type and rely on the original Message default.
INITIAL_COMPONENT_SETTINGS = {"PromptTemplate": {"output_type": "Text"}}
_NO_ARGUMENT = object()


def catalog():
    return {key: {"label": item.label, "input": item.input, "outputs": item.outputs,
                  "defaults": item.defaults, "choices": item.choices, "effect": item.effect,
                  "initial_settings": INITIAL_COMPONENT_SETTINGS.get(key, {}), "legacy": key in LEGACY_COMPONENTS,
                  "legacy_choices": LEGACY_CHOICES.get(key, {}),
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
        allowed = (settings["input_type"],) if settings["target"] else ("Text", "Message")
        if settings["output_type"] not in allowed:
            raise ValueError("Prompt Template must return Text or Message, or write a field of its input type.")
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
    if "actions" in item.defaults and not is_question({"text": "", "actions": settings["actions"]}):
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
