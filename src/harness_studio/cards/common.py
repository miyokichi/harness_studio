import json
import operator
import re
from string import Formatter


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


def as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def at(value, path):
    for key in path:
        value = value[key]
    return value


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


def model_messages(message, skill):
    system = message.get("system", "")
    if message.get("use_run_skill"):
        system = skill + "\n" + system
    messages = [{"role": "system", "content": system}] if system else []
    messages.extend({key: row[key] for key in ("role", "content")} for row in message.get("history", []))
    messages.append({"role": "user", "content": message["text"]})
    return messages


def compare_text(subject, comparison, method, *, case_sensitive):
    if method == "regex":
        return re.search(comparison, subject) is not None
    if not case_sensitive:
        subject, comparison = subject.casefold(), comparison.casefold()
    return COMPARISONS[method](subject, comparison)


TYPES = {"Message": is_message, "JSON": lambda v: isinstance(v, dict), "Table": is_table,
         "LoopState": is_loop_state, "LoopItem": is_loop_item, "Question": is_question}


COMPARISONS = {"equals": operator.eq, "not equals": operator.ne, "contains": operator.contains,
               "starts with": str.startswith, "ends with": str.endswith}
