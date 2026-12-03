def run(value, settings):
    if len(value["rows"]) == len(value["results"]):
        return "done", value["results"]
    return "item", value
