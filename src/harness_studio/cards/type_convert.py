import json

from .common import as_text


def run(value, settings):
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
