def run(value, settings):
    text = settings.get("text")
    if text is None:
        text = value if isinstance(value, str) else value["text"]
    return {"text": text, "actions": settings["actions"]}
