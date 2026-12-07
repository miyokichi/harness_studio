"""Compile a model's card and connection proposal into a validated Studio graph."""

from collections import defaultdict, deque
from copy import deepcopy
import json

from . import json_schema
from .agent.backend import _parse_json
from .agent.messages import Message, text_content
from .agent.tools.base import ToolRegistry
from .components import COMPONENTS, INITIAL_COMPONENT_SETTINGS, LEGACY_CHOICES, LEGACY_COMPONENTS, catalog
from .execution_views import CONVERSATION_OUTPUTS, conversation_view
from .examples import service
from .kernel import Error
from .store import KERNEL


SERVICE_CARDS = {
    "LanguageModel": ("テキストとシステム指示をモデルに渡す", "Message", "Message"),
    "HumanInput": ("人の回答を待つ", "Question", "Text"),
}

NONEMPTY_TEXT = {"type": "string", "minLength": 1}
NODE_SCHEMA = {
    "type": "object",
    "properties": {"id": NONEMPTY_TEXT, "card": NONEMPTY_TEXT, "settings": {"type": "object"},
                   "edges": {"type": "object", "additionalProperties": NONEMPTY_TEXT}},
    "required": ["id", "card"],
    "additionalProperties": False,
}
DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"title": NONEMPTY_TEXT, "in": NONEMPTY_TEXT, "out": NONEMPTY_TEXT,
                   "entry": NONEMPTY_TEXT, "nodes": {"type": "array", "minItems": 1, "items": NODE_SCHEMA},
                   "view": {"enum": ["form", "conversation"]}},
    "required": ["title", "in", "out", "entry", "nodes"],
    "additionalProperties": False,
}
REPLY_SCHEMA = {
    "type": "object",
    "properties": {"message": NONEMPTY_TEXT, "draft": {"type": ["object", "null"]}},
    "required": ["message", "draft"],
    "additionalProperties": False,
}
HISTORY_SCHEMA = {
    "type": "array", "minItems": 1,
    "items": {"type": "object", "properties": {"role": {"enum": ["user", "assistant"]}, "content": NONEMPTY_TEXT},
              "required": ["role", "content"], "additionalProperties": False},
}
EDIT_SCHEMA = {
    "type": "object",
    "properties": {"title": NONEMPTY_TEXT, "entry": NONEMPTY_TEXT, "nodes": {"type": "array", "items": {
        "type": "object", "required": ["id"], "additionalProperties": False, "properties": {
            "id": NONEMPTY_TEXT, "card": NONEMPTY_TEXT, "remove": {"type": "boolean"},
            "settings": {"type": "object"}, "agent_settings": {"type": "object"},
            "parameter_bindings": {"type": "object", "additionalProperties": {"type": ["array", "null"]}},
            "edges": {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
        },
    }}},
    "additionalProperties": False,
}


def validate_schema(value, schema):
    if errors := json_schema.validate(value, schema):
        raise Error(" / ".join(errors[:3]))


def layout_graph(graph, *, require_complete=True):
    nodes, entry = graph["nodes"], graph["entry"]
    distance = {entry: 0}
    pending = deque([entry])
    while pending:
        key = pending.popleft()
        for target in nodes[key].get("edges", {}).values():
            if target not in distance:
                distance[target] = distance[key] + 1
                pending.append(target)
    if require_complete and distance.keys() != nodes.keys():
        raise Error("開始点から到達できないカードがあります")
    last_column = max(distance.values()) + 1
    for key in nodes:
        distance.setdefault(key, last_column)

    incoming = defaultdict(list)
    exits = [key for key, node in nodes.items() if node["op"] == "Return"]
    for key, node in nodes.items():
        for target in node.get("edges", {}).values():
            incoming[target].append(key)
    can_finish = set(exits)
    pending = deque(exits)
    while pending:
        for source in incoming[pending.popleft()]:
            if source not in can_finish:
                can_finish.add(source)
                pending.append(source)
    if require_complete and can_finish != nodes.keys():
        raise Error("グラフの出力に到達できないカードがあります")

    # Use the longest path for joins in a DAG. Cyclic graphs keep their distance from the entry.
    remaining = {key: len(incoming[key]) for key in nodes}
    pending = deque(key for key in nodes if not remaining[key])
    levels = {key: 0 for key in pending}
    visited = 0
    while pending:
        key = pending.popleft()
        visited += 1
        for target in nodes[key].get("edges", {}).values():
            levels[target] = max(levels.get(target, 0), levels[key] + 1)
            remaining[target] -= 1
            if not remaining[target]:
                pending.append(target)
    columns = levels if visited == len(nodes) else distance
    occupied = defaultdict(set)
    preferred = {entry: 0}
    for key, column in sorted(columns.items(), key=lambda item: item[1]):
        row = preferred.get(key, 0)
        while row in occupied[column]:
            row += 1
        occupied[column].add(row)
        nodes[key]["xy"] = [32 + column * 280, 32 + row * 340]
        # Route a direct edge to a later join along the main row.
        targets = sorted(dict.fromkeys(nodes[key].get("edges", {}).values()), key=columns.get, reverse=True)
        for offset, target in enumerate(targets):
            lane = row + offset
            preferred[target] = min(preferred.get(target, lane), lane)


def card_instruction(card, settings):
    if card in COMPONENTS and card not in LEGACY_COMPONENTS:
        if any(settings.get(key) in retired for key, retired in LEGACY_CHOICES.get(card, {}).items()):
            raise Error(f"{card}: この操作は専用のカードで指定してください")
        initial = INITIAL_COMPONENT_SETTINGS.get(card, {})
        if card == "PromptTemplate" and settings.get("target"):
            initial = {"output_type": settings.get("input_type", COMPONENTS[card].defaults["input_type"])}
        return {"op": "Apply", "ref": "@component", "component": card, "settings": {**initial, **settings}}
    if card in SERVICE_CARDS and not settings:
        return service(card)
    if card == "Return" and not settings:
        return {"op": "Return"}
    raise Error(f"{card}: このカードまたは設定は設計チャットで使えません")


def compile_draft(draft):
    validate_schema(draft, DRAFT_SCHEMA)
    title = draft["title"].strip()
    if not title:
        raise Error("グラフ名を入力してください")
    ids = {item["id"]: f"n{index + 1}" for index, item in enumerate(draft["nodes"])}
    if len(ids) != len(draft["nodes"]) or draft["entry"] not in ids:
        raise Error("カードのIDや開始点を確認してください")
    graph = {"title": title, "in": draft["in"], "out": draft["out"], "entry": ids[draft["entry"]], "nodes": {}}
    for item in draft["nodes"]:
        card = item["card"]
        settings = item.get("settings", {})
        edges = item.get("edges", {})
        if any(target not in ids for target in edges.values()):
            raise Error(f"{item['id']}: 存在しないカードに接続しています")
        instruction = card_instruction(card, settings)
        graph["nodes"][ids[item["id"]]] = dict(instruction, edges={port: ids[target] for port, target in edges.items()})
    if draft.get("view") == "conversation":
        outputs = CONVERSATION_OUTPUTS.get(graph["out"], {})
        graph["view"] = {"kind": "conversation", "input": graph["in"], "output": next(iter(outputs), None)}
        conversation_view(graph)
    KERNEL.validate({"main": "draft", "graphs": {"draft": graph}}, allow_python=False)
    layout_graph(graph)
    return graph


def model_reply(client, model, history, rules, latest, compile_reply):
    validate_schema(history, HISTORY_SCHEMA)
    if history[-1]["role"] != "user" or not history[-1]["content"].strip():
        raise Error("作りたいグラフを入力してください")
    messages = [Message(role="system", content=rules)]
    messages.extend(Message(**entry) for entry in history[:-1])
    messages.append(Message(role="user", content=json.dumps(
        dict(latest, request=history[-1]["content"]), ensure_ascii=False)))
    for _ in range(2):
        response = client.complete(model, messages, ToolRegistry())
        raw = text_content(response.get("content") or "")
        try:
            reply = _parse_json(raw)
            if not isinstance(reply, dict):
                raise Error("返答はJSONオブジェクトで指定してください")
            return compile_reply(reply)
        except Error as error:
            problem = str(error)
            messages.extend((Message(role="assistant", content=raw),
                             Message(role="user", content=f"Validation error: {problem}\nReturn a corrected JSON reply.")))
    raise Error("グラフ案を検査できませんでした。 " + problem)


def card_catalog():
    cards = {key: value for key, value in catalog().items() if key not in LEGACY_COMPONENTS}
    for spec in cards.values():
        retired = spec.pop("legacy_choices")
        spec.pop("legacy")
        spec["choices"] = {key: [value for value in values if value not in retired.get(key, [])]
                           for key, values in spec["choices"].items()}
    cards.update({key: {"label": label, "input": source, "outputs": {"next": target}}
                  for key, (label, source, target) in SERVICE_CARDS.items()})
    cards["Return"] = {"label": "グラフの出力", "input": "the graph's out type", "outputs": {}}
    return json.dumps(cards, ensure_ascii=False)


def design_graph(client, model, history, draft=None):
    if draft is not None:
        compile_draft(draft)
    rules = """You design one new editable graph for Harness Studio. Reply in the user's language.
Return only one JSON object {"message":"brief explanation or question","draft":null} or
{"message":"brief explanation","draft":{"title":"graph name","in":"Text","out":"Text",
"entry":"check","nodes":[
{"id":"check","card":"IfElse","settings":{"operator":"contains","match":"要確認"},"edges":{"true_result":"ask","false_result":"end"}},
{"id":"ask","card":"Question","edges":{"next":"wait"}},
{"id":"wait","card":"HumanInput","edges":{"next":"end"}},
{"id":"end","card":"Return"}]}}.
Use only catalog card IDs and settings. An input value of the graph's in type goes directly to entry.
Connect every output port using its exact key. A Return has no edges and must accept the graph's out type.
Use TypeConvert for type conversion and GetField or SetField to read or update a record field.
PromptTemplate defaults to Text for new cards. Set output_type to Message to send system instructions or connect to a Message input.
LanguageModel accepts and returns Message.
Use "view":"conversation" only for a conversational graph with Text, Message or Turn input and a supported text reply.
For a revision, return the entire revised draft. Keep the IDs of retained cards.
If a required decision still needs the user or the catalog cannot fulfill the request, explain and use null.
Never return source code, coordinates, or instructions to execute the draft. Card catalog:
"""
    def compile_reply(reply):
        validate_schema(reply, REPLY_SCHEMA)
        graph = compile_draft(reply["draft"]) if reply["draft"] is not None else None
        return dict(reply, graph=graph)

    return model_reply(client, model, history, rules + card_catalog(), {"current_draft": draft}, compile_reply)


def edit_graph(program, graph, patch):
    validate_schema(patch, EDIT_SCHEMA)
    graph = deepcopy(graph)
    nodes = graph["nodes"]
    name = program["main"]
    changes = patch.get("nodes", [])
    if len({item["id"] for item in changes}) != len(changes):
        raise Error("同じカードへの変更を1件にまとめてください")
    ids = {key: key for key in nodes}
    reserved = set(nodes) | program["graphs"][name]["nodes"].keys()
    new_ids = []
    index = 1
    for item in changes:
        key = item["id"]
        if "card" not in item:
            if key not in ids:
                raise Error(f"{key}: 編集対象のカードがありません")
            continue
        if key in ids or item.get("remove"):
            raise Error(f"{key}: 新しいカードには未使用のIDを指定してください")
        while f"ai_{index}" in reserved:
            index += 1
        ids[key] = f"ai_{index}"
        new_ids.append(ids[key])
        index += 1

    for item in changes:
        key = ids[item["id"]]
        if item.get("remove"):
            if item.keys() != {"id", "remove"}:
                raise Error(f"{key}: 削除と編集は同時に指定できません")
            del nodes[key]
            continue
        settings = item.get("settings", {})
        if "card" in item:
            card = item["card"]
            if (card not in COMPONENTS and card in program["graphs"] and card != name and not settings
                    and not program["graphs"][card].get("internal")):
                instruction = {"op": "Apply", "ref": card}
            else:
                instruction = card_instruction(card, settings)
            nodes[key] = dict(instruction, edges={})
        node = nodes[key]
        revised_settings = settings.keys() | item.get("agent_settings", {}).keys()
        bound = (revised_settings & node.get("parameter_bindings", {}).keys()) - item.get("parameter_bindings", {}).keys()
        if bound:
            raise Error(f"{key}: 入力に接続されている設定を変えるには接続元も指定してください ({', '.join(sorted(bound))})")
        if settings and "card" not in item:
            if node.get("ref") == "@component":
                node["settings"] = {**node.get("settings", {}), **settings}
            elif node["op"] == "MatchText" and settings.keys() <= {"field", "trim", "rules"}:
                node.update(settings)
            else:
                raise Error(f"{key}: このカードの設定は変更できません")
        if "agent_settings" in item:
            node["agent_settings"] = {**node.get("agent_settings", {}), **item["agent_settings"]}
        if "parameter_bindings" in item:
            bindings = node.setdefault("parameter_bindings", {})
            for param, path in item["parameter_bindings"].items():
                if path is None:
                    bindings.pop(param, None)
                else:
                    bindings[param] = path
        for port, target in item.get("edges", {}).items():
            if target is None:
                node.setdefault("edges", {}).pop(port, None)
            elif target in ids:
                node.setdefault("edges", {})[port] = ids[target]
            else:
                raise Error(f"{key}.{port}: 接続先のカードがありません")

    if "entry" in patch:
        graph["entry"] = ids.get(patch["entry"], patch["entry"])
    if "title" in patch:
        graph["title"] = patch["title"].strip()
        if not graph["title"]:
            raise Error("グラフ名を入力してください")
    # A subgraph can depend on a handler installed by its caller.
    KERNEL.validate({**program, "graphs": {**program["graphs"], name: graph}}, permitted=KERNEL.effects)
    right = max((node["xy"][0] for node in nodes.values() if node.get("xy")), default=528)
    for row, key in enumerate(new_ids):
        nodes[key]["xy"] = [max(right, 528) + 280, 32 + row * 340]
    return graph


def describe_graph(program, graph, labels):
    description = {key: graph[key] for key in ("in", "out", "entry")}
    description["title"] = graph.get("title", program["main"])
    description["nodes"] = {}
    for key, node in graph["nodes"].items():
        info = {part: node[part] for part in (
            "op", "ref", "component", "service", "settings", "agent_settings", "parameter_bindings", "edges",
            "effect", "handler", "keep", "save_as", "fields", "tag", "rules", "field", "trim",
        ) if part in node}
        info["label"] = labels.get(key, node.get("component", node.get("ref", node["op"])))
        if "python" in node or "row_python" in node:
            info["has_python"] = True
        try:
            info["input"], info["outputs"] = KERNEL.ports(node, program["graphs"], graph)
        except (ValueError, KeyError, TypeError):
            pass
        description["nodes"][key] = info
    return description


def design_edit(client, model, history, program, draft=None, labels=None):
    original = program["graphs"][program["main"]]
    patches = [] if draft is None else draft
    if not isinstance(patches, list):
        raise Error("編集の下書きが不正です")
    graph = original
    for patch in patches:
        graph = edit_graph(program, graph, patch)
    graphs = {key: {"in": item["in"], "out": item["out"]}
              for key, item in program["graphs"].items() if key != program["main"] and not item.get("internal")}
    rules = """Edit only the current graph of Harness Studio. Reply in the user's language.
Return one JSON object {"message":"explanation or question","draft":null},
or {"message":"explanation","draft":{"title":"optional title","entry":"optional node ID","nodes":[
{"id":"existing_id","settings":{"text":"revised text"},"edges":{"next":"new_alias"}},
{"id":"new_alias","card":"Question","settings":{"actions":["続ける","停止"]},"edges":{"next":"wait"}},
{"id":"wait","card":"HumanInput","edges":{"next":"end"}}
]}}. Every property of draft is optional. List only nodes and fields that need changes.
Preserve the graph's input and output types, graph ID, and the IDs of retained cards.
Use card only for a new node. For new cards, use a catalog ID or an available subgraph ID.
Use Question followed by HumanInput to ask a question and wait for a reply.
New PromptTemplate cards default to Text. Set output_type to Message to send system instructions or connect to a Message input.
To replace a card, add a new node, rewire its connections, and use {"id":"old","remove":true}.
Only supply the ports to change, using null to remove an obsolete port. All resulting ports must be connected.
Use settings for component settings or MatchText rules, field, and trim.
Use agent_settings for an existing agent card's configuration. A parameter binding takes precedence over a
static setting. To remove a binding, include "parameter_bindings":{"setting_name":null}.
Each patch applies to the current draft shown below. Do not output source code or edit other graphs.
If a required decision needs the user or the request cannot be fulfilled, explain and return draft:null.
Card catalog:
"""
    latest = {"current_graph": describe_graph(program, graph, labels or {}), "subgraphs": graphs}

    def compile_reply(reply):
        validate_schema(reply, REPLY_SCHEMA)
        patch = reply["draft"]
        if patch is None:
            return dict(reply, graph=None)
        edited = edit_graph(program, graph, patch)
        before, after = original["nodes"], edited["nodes"]
        diff = {"added": [key for key in after if key not in before],
                "changed": [key for key in after if key in before and after[key] != before[key]],
                "removed": [key for key in before if key not in after],
                "title": original.get("title") != edited.get("title"),
                "entry": original["entry"] != edited["entry"]}
        layout = {**edited, "nodes": {key: dict(node) for key, node in after.items()}}
        layout_graph(layout, require_complete=False)
        return dict(reply, draft=[*patches, patch], graph=edited, changes=diff,
                    positions={key: node["xy"] for key, node in layout["nodes"].items()})

    return model_reply(client, model, history, rules + card_catalog(), latest, compile_reply)
