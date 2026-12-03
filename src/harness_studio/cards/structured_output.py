import json

from .. import json_schema
from .common import TYPES, at, is_message


def decode_structured(text, schema, output_type):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not TYPES[output_type](value) or json_schema.validate(value, schema):
        return None
    return value


def run(value, settings):
    raw = at(value, settings["path"])
    raw = raw["text"] if is_message(raw) else raw
    result = decode_structured(raw, settings["schema"], settings["output_type"])
    port, payload = ("invalid", value) if result is None else ("valid", result)
    return port, at(payload, settings["ports"].get(port, {}).get("path", []))
