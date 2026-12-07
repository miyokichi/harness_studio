"""Python functions for request inputs and graph control cards."""

from .common import compare_text


def request_input(value, settings):
    """Read a configured field or use the whole input as the request."""
    if "from" not in settings:
        return value
    path = value.get(settings["from"], "")
    if not isinstance(path, str):
        raise ValueError("入力元フィールドにテキストが必要です")
    return path


def select_case(value):
    return value["tag"], value["value"]


def match_text(value, settings):
    field = settings.get("field")
    subject = value
    if field:
        subject = value.get(field) if isinstance(value, dict) else None
    if not isinstance(subject, str):
        raise ValueError(f"文字列フィールドを取得できません: {field or '入力'}")
    if settings.get("trim"):
        subject = subject.strip()
    for rule in settings["rules"]:
        method = "equals" if rule["mode"] == "exact" else "starts with"
        if any(compare_text(subject, text, method, case_sensitive=True) for text in rule["values"]):
            return rule["label"], value
    return "otherwise", value


def tag_value(value, settings):
    return {"tag": settings["tag"], "value": value}
