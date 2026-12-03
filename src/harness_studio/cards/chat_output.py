def run(value, settings):
    result = {"text": value} if isinstance(value, str) else value
    return result["text"] if settings["output_type"] == "Text" else dict(result, role="assistant")
