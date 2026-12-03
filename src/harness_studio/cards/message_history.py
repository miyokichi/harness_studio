def run(value, settings):
    return [dict(row) for row in value.get("history", []) if not settings["role"] or row["role"] == settings["role"]]
