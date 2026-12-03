from .common import as_text, format_text


def run(value, settings):
    if settings["mode"] == "stringify":
        return {"text": as_text(value)}
    rows = value if isinstance(value, list) else [value]
    return {"text": settings["separator"].join(format_text(settings["template"], row) for row in rows)}
