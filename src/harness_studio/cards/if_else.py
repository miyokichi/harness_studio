from .common import at, compare_text, is_message


def run(value, settings):
    subject = at(value, settings["path"])
    subject = subject["text"] if is_message(subject) else subject
    if not isinstance(subject, str):
        raise ValueError("The comparison field must contain text.")
    if settings["trim"]:
        subject = subject.strip()
    result = compare_text(subject, settings["match"], settings["operator"], case_sensitive=settings["case_sensitive"])
    port = "true_result" if result else "false_result"
    override = settings[port]
    if override is not None:
        value = override if settings["input_type"] == "Text" else dict(value, text=override)
    return port, value
