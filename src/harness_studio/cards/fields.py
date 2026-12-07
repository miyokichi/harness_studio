"""Read or set one field independently of the data source."""

from .common import at


def get_value(value, settings):
    try:
        return at(value, settings["path"])
    except (KeyError, IndexError):
        if settings.get("fallback") is None:
            raise
        return settings["fallback"]


def set_value(value, settings):
    record = at(value, settings["path"])
    if not isinstance(record, dict):
        raise ValueError("書き込み先には JSON オブジェクトが必要です")
    result = settings["value"]
    if settings.get("merge"):
        if not isinstance(result, dict):
            raise ValueError("複数フィールドを書き込む場合、値には JSON オブジェクトが必要です")
        return {**record, **result}
    return {**record, settings["field"]: result}
