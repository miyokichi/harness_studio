from .common import format_text


def run(value, settings):
    text = format_text(settings["template"], value, message=settings["input_type"] == "Message")
    if settings["target"]:
        record = {**value, settings["target"]: text}
        if settings["input_type"] in ("Turn", "AttachedTurn") and settings["system"]:
            record["system_template"] = settings["system"]
        return record
    if settings["output_type"] == "Text":
        return text
    metadata = value if settings["input_type"] == "Message" else {}
    return {**metadata, "text": text, "system": settings["system"], "use_run_skill": settings["use_run_skill"]}
