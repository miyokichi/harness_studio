def run(value, settings):
    return value["text"] if settings["text"] is None else settings["text"]
