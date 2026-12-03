def run(value, settings):
    return {"text": value if settings["text"] is None else settings["text"]}
