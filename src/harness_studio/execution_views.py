"""Bindings between an execution panel and a graph's typed input and output."""

from .kernel import Error
from .python_nodes import PYTHON_EFFECT


CONVERSATION_INPUTS = {"Text": {"message": "入力全体"},
                       "Message": {"message": "text", "attachment": "file", "history": "history"},
                       "Turn": {"message": "message", "attachment": "file", "history": "history"}}
CONVERSATION_OUTPUTS = {"Text": {"value": "出力全体"},
                        "Message": {"text": "text"},
                        "Turn": {"message": "message"},
                        "AttachedTurn": {"message": "message", "attachment": "attachment"}}
TURN_VIEW = {"kind": "conversation", "input": "Turn", "output": "value",
             "attachment": True, "history": True}
USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "estimated_tokens")


def conversation_view(graph):
    view = graph.get("view", {"kind": "form"})
    if not isinstance(view, dict) or view.get("kind") not in ("form", "conversation"):
        raise Error("実行画面の表示形式が不正です")
    if view["kind"] == "form":
        return None
    input_type = view.get("input")
    if input_type != graph["in"] or input_type not in CONVERSATION_INPUTS:
        raise Error("会話の入力を Text、Message または Turn 型につないでください")
    if view.get("output") not in CONVERSATION_OUTPUTS.get(graph["out"], {}):
        raise Error("会話の返答をテキストの出力につないでください")
    for key in ("attachment", "history"):
        enabled = view.get(key, False)
        if type(enabled) is not bool or (enabled and key not in CONVERSATION_INPUTS[input_type]):
            raise Error("会話の添付と履歴を渡すには Message または Turn 型の入力が必要です")
    return view


def run_conversation(run):
    settings = run["settings"]
    conversation = settings.get("conversation")
    if conversation is None:
        if not settings.get("chat_turn"):
            return None
        # Runs written by the old chat screen already contain the transcript in their Turn input.
        value = run["input"]
        conversation = {"message": value["message"], "file": value.get("file", ""),
                        "history": value.get("history", []), "output": "value"}
    if run["state"]["status"] != "done":
        return conversation
    output = run["state"]["value"]
    binding = conversation["output"]
    control = next((event["answer"].get("control", {}) for event in reversed(run["state"]["events"])
                    if event["op"] in ("AgentCommand", "AgentBuiltinCommand") and event["answer"].get("control")), {})
    usage = {key: conversation.get("previous_usage", {}).get(key, 0) for key in USAGE_FIELDS}
    for event in run["state"]["events"]:
        field = {"AgentModel": "usage", "AgentSelectSkills": "skill_selection_usage"}.get(event["op"])
        if field and (measured := event["answer"].get(field)):
            for key in USAGE_FIELDS[:-1]:
                usage[key] += measured[key]
            if measured["estimated"]:
                usage["estimated_tokens"] += measured["total_tokens"]
    return dict(conversation, reply=output if binding == "value" else output[binding], control=control, usage=usage)


def conversation_attachment(run, path):
    graphs = run["doc"]["graphs"]
    for event in run["state"]["events"]:
        op, answer = event["op"], event["answer"]
        if op == "ReadAttachment" and "attachment" in answer:
            return answer["attachment"]
        if op == "ReadFileText" and event["input"] == path:
            return answer
        if op not in ("ReadFileText", PYTHON_EFFECT):
            continue
        node = graphs.get(event.get("graph"), {}).get("nodes", {}).get(event.get("node"), {})
        attachment_reader = (node.get("component") == "ReadChatAttachment" or
                             (node.get("ref") == "ReadFileText" and
                              node.get("fields") == {"type": "Turn", "from": "file", "to": "attachment"}))
        if op == PYTHON_EFFECT and node.get("component") == "ReadFileText" and event["input"] == path:
            if answer.get("mode") == "output":
                return answer["value"]
        if not attachment_reader:
            continue
        if op == "ReadFileText":
            return answer
        if answer.get("mode") == "output" and isinstance(answer["value"], dict) and "attachment" in answer["value"]:
            return answer["value"]["attachment"]


def conversation_input(doc, request, settings, load_run):
    name = doc["main"]
    view = conversation_view(doc["graphs"][name])
    if view is None:
        raise Error("このグラフの実行画面を「会話」に設定してください")
    message, file = request["message"], request.get("file", "")
    if not isinstance(message, str) or not message.strip():
        raise Error("メッセージを入力してください")
    if not isinstance(file, str) or (file and not view.get("attachment")):
        raise Error("このグラフの実行画面では添付を使えません")

    history = []
    profile = None
    usage = {}
    parent_id = request.get("parent")
    if parent_id:
        parent = load_run(parent_id)
        previous = run_conversation(parent)
        if (previous is None or "reply" not in previous
                or run_project(parent) != settings["project"] or parent["doc"]["main"] != name
                or parent["settings"].get("workspace") != settings["workspace"]):
            raise Error("同じ作業フォルダとグラフの完了した会話を選んでください")
        control = previous["control"]
        if not control.get("clear"):
            usage = previous["usage"]
            input_entry = {"role": "user", "content": previous["message"]}
            if previous["file"]:
                input_entry["file"] = previous["file"]
                if (attachment := conversation_attachment(parent, previous["file"])) is not None:
                    input_entry["attachment"] = attachment
            history = [*previous["history"], input_entry, {"role": "assistant", "content": previous["reply"]}]
        if doc.get("agent", {}).get("profile", "") == parent["doc"].get("agent", {}).get("profile", ""):
            profile = control.get("profile") or previous.get("active_profile")

    record = {"message": message, "file": file, "history": history, "output": view["output"],
              "active_profile": profile, "previous_usage": usage}
    if view["input"] == "Text":
        return message, record
    prompt_history = []
    if view.get("history"):
        for entry in history:
            content = entry["content"]
            if "attachment" in entry:
                content += "\n\n📎 " + entry["file"] + "\n" + entry["attachment"]
            prompt_history.append({"role": entry["role"], "content": content})
    if view["input"] == "Message":
        return {"text": message, "role": "user", "file": file, "history": prompt_history}, record
    return {"message": message, "file": file, "history": prompt_history}, record


def run_project(run):
    settings = run["settings"]
    return settings.get("project", 2 if settings.get("chat_turn") else None)
