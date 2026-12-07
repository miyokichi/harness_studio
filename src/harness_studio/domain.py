"""Application vocabulary. The evaluator never imports slide-specific operations."""
import json

from .components import TYPES as COMPONENT_TYPES

CHOICES = ("Split", "Stop")
DECISION_PROMPT = 'Return JSON only: {"decision":"Split"} or {"decision":"Stop"}.'
DECISION_SCHEMA = {"type": "object", "properties": {"decision": {"enum": list(CHOICES)}},
                   "required": ["decision"]}
SKILL = "全項目を元の順番で保持する。各項目が1枚に収まるなら Split、単一項目が上限を超えるなら Stop。"
SAMPLE = {"titles": ["目的", "判断基準", "検証", "再利用"], "heights": [2, 2, 2, 1],
          "capacity": 4, "pages": [[0, 1, 2, 3]]}


def valid_draft(d):
    if not isinstance(d, dict):
        return False
    h, titles, pages = (d.get(k) for k in ("heights", "titles", "pages"))
    return (type(d.get("capacity")) is int and d["capacity"] > 0
            and isinstance(h, list) and bool(h) and all(type(i) is int and i > 0 for i in h)
            and isinstance(titles, list) and len(titles) == len(h) and all(isinstance(t, str) for t in titles)
            and isinstance(pages, list) and all(isinstance(p, list) for p in pages)
            and all(type(i) is int and 0 <= i < len(h) for p in pages for i in p))


def fits(d):
    return ([i for p in d["pages"] for i in p] == list(range(len(d["heights"])))
            and all(p and sum(d["heights"][i] for i in p) <= d["capacity"] for p in d["pages"]))


def tagged(tag, value):
    return {"tag": tag, "value": value}


def review(d):
    return tagged("ok" if fits(d) else "invalid", d)


def split(d):
    pages, page, used = [], [], 0
    for i in range(len(d["titles"])):
        h = d["heights"][i]
        if page and used + h > d["capacity"]:
            pages.append(page)
            page, used = [], 0
        page.append(i)
        used += h
    return dict(d, pages=pages + [page])


def parse_model(pair):
    draft, raw = pair
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("decision") in CHOICES:
        return tagged("valid", parsed["decision"])
    return tagged("invalid", draft)


def fixed(draft):
    return "Split" if max(draft["heights"]) <= draft["capacity"] else "Stop"


# Nominal types have JSON validators. Sums and products are checked recursively.
from .chat_types import (CHAT_EFFECTS, agent_state, chat_input, command_call, escape_slash, graph_call,
                         make_graph_call, node_tool_result, parse_slash, route_tool, skipped_tool, start_tool,
                         tool_output, tool_queue, tool_request, tool_result, unknown_command)

TYPES = {"AgentState": agent_state, "ToolQueue": tool_queue, "ToolRequest": tool_request, "ToolArguments": COMPONENT_TYPES["JSON"],
         "Turn": chat_input, "AttachedTurn": lambda v: chat_input(v) and isinstance(v.get("attachment"), str), "Draft": valid_draft, "Checked": lambda d: valid_draft(d) and fits(d),
         "Text": lambda s: isinstance(s, str), "Decision": lambda s: s in CHOICES, "CommandCall": command_call,
         "GraphCall": graph_call, "ToolResult": tool_result, **COMPONENT_TYPES}
SUMS = {"AgentStart": {"model": "AgentState", "preview": "Text"},
        "AgentInput": {"model": "Turn", "preview": "Text"},
        "AgentReply": {"tools": "ToolQueue", "answer": "Text"},
        "ToolGate": {"ready": "ToolQueue", "confirm": "ToolQueue"},
        "ToolApproval": {"allow": "ToolQueue", "deny": "ToolQueue"},
        "CommandReply": {"turn": "Turn", "result": "Text"},
        "CommandMode": {"enabled": "Turn", "disabled": "Turn"},
        "CustomCommand": {"found": "CommandReply", "missing": "CommandCall"},
        "AfterTool": {"model": "AgentState", "more": "ToolQueue", "limit": "Text"},
        "ToolProgress": {"more": "ToolQueue", "complete": "AgentState"},
        "AgentBudget": {"model": "AgentState", "limit": "Text"},
        "ToolRoute": {"native": "ToolQueue", "graph": "ToolQueue", "invalid": "ToolQueue"},
        "Review": {"ok": "Checked", "invalid": "Draft"},
        "Parsed": {"valid": "Decision", "invalid": "Draft"},
        "Action": {"split": "Draft", "stop": "Text"},
        "Outcome": {"accepted": "Checked", "stopped": "Text"}}

# Guaranteed representations. Edges may pass these values to a more general input.
PORT_BASES = {t: ("JSON",) for t in (
    "Draft", "Turn", "AgentState", "ToolQueue", "ToolRequest", "ToolResult", "CommandCall", "GraphCall", "LoopState", "LoopItem", "Message", *SUMS)}
PORT_BASES.update(Decision=("Text",), Checked=("Draft", "JSON"), Question=("Message", "JSON"))

OPS = {
    "start_tool": ("ToolRequest", "ToolQueue", start_tool),
    "tool_output": ("AgentState", "Text", tool_output),
    "skipped_tool": ("ToolQueue", "ToolResult", skipped_tool),
    "node_tool_result": ("ToolQueue*Text", "ToolQueue*ToolResult", node_tool_result),
    "decline_tools": ("ToolQueue", "Text", lambda q: "ツール要求を実行せず終了しました（" + q["calls"][0]["name"] + "）"),
    "layout": ("Draft", "Review", review),
    "split": ("Draft", "Draft", split),
    "fixed": ("Draft", "Decision", fixed),
    "parse": ("Draft*Text", "Parsed", parse_model),
    "stop_decision": ("Draft", "Decision", lambda draft: "Stop"),
    "route": ("Draft*Decision", "Action", lambda p: tagged("split", p[0]) if p[1] == "Split"
              else tagged("stop", "修復を停止しました")),
    "accept": ("Checked", "Outcome", lambda d: tagged("accepted", d)),
    "stop": ("Text", "Outcome", lambda s: tagged("stopped", s)),
    "bad_model": ("Draft", "Text", lambda d: "モデルの回答形式が不正です"),
    "reject": ("Text", "Decision", lambda s: "Stop"),
    "prompt": ("Draft", "Text", lambda d: json.dumps(d, ensure_ascii=False)),
    "remembered_prompt": ("Draft*Text", "Text", lambda p: json.dumps({"draft": p[0], "past_cases": p[1]}, ensure_ascii=False)),
    "parse_slash": ("Turn", "CommandCall", parse_slash),
    "escape_slash": ("Turn", "Turn", escape_slash),
    "unknown_command": ("CommandCall", "Text", unknown_command),
    "text_to_turn": ("Text", "Turn", lambda text: {"message": text if text.strip() else "内容なし"}),
    "route_agent_tool": ("ToolQueue", "ToolRoute", route_tool),
    "make_graph_call": ("ToolQueue", "GraphCall", make_graph_call),
    "bad_graph_args": ("ToolQueue", "Text", lambda queue: "ノードの引数には文字列の text を指定してください。"),
}
EFFECTS = {**CHAT_EFFECTS, "LittleAgent": ("AttachedTurn", "Text"), "Judge": ("Draft", "Decision"), "Human": ("Draft", "Decision"),
           "LLM": ("Text", "Text"), "CallGraphTool": ("GraphCall", "Text"),
           "LanguageModel": ("Message", "Message"), "HumanInput": ("Question", "Text"),
           "Model": ("Text", "Text"), "Recall": ("Draft", "Text"),
           "Retain": ("Outcome", "Outcome"), "Lean": ("Draft", "Review")}
LEGACY_SERVICES = {"Judge", "LittleAgent", "ReadFileText", "ReadAttachment", "LLM", "Model",
                   "AgentSkills", "AgentPrepare", "AgentTool", "AgentSkipTool", "AgentNodeResult", "AgentCommand"}
