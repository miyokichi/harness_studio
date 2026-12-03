from .common import at


def run(value, settings):
    operation = settings["operation"]
    if operation == "get":
        return at(value, settings["path"])
    if operation == "map":
        return {key: at(value, path) for key, path in settings["fields"].items()}
    if operation == "update":
        return {**value, **settings["fields"]}
    if operation == "filter":
        return [row for row in value if settings["field"] in row and row[settings["field"]] == settings["value"]]
    keys = settings["keys"]
    return {key: item for key, item in value.items() if (key in keys) == (operation == "select")}
