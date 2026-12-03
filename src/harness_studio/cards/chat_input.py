def run(value, settings):
    turn = {"file": "", "history": [], **value}
    if settings["output_type"] == "Turn":
        return turn
    return {"text": turn["message"], "role": "user", "file": turn["file"], "history": turn["history"]}
