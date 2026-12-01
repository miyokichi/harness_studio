"""A unary typed control-flow graph machine. State and stack contain only JSON."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Any, Callable

from .python_nodes import PYTHON_EFFECT, compile_script, run_script


class Error(ValueError):
    pass


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# Ephemeral results of interpretation. Only the machine state is checkpointed.
@dataclass(frozen=True)
class CallFunction:
    name: str
    function: Callable
    result_type: str


@dataclass(frozen=True)
class EnterGraph:
    bundle: str
    graph: str
    entry: str
    scope: list
    argument: Any
    program: dict | None = None


@dataclass(frozen=True)
class TakeBranch:
    target: str
    payload: Any


@dataclass(frozen=True)
class AwaitReply:
    effect: str


@dataclass(frozen=True)
class ReturnValue:
    caller_node: dict | None


Transition = CallFunction | EnterGraph | TakeBranch | AwaitReply | ReturnValue


class Kernel:
    def __init__(self, ops, effects, types, sums, external):
        self.ops, self.effects = ops, effects
        self.types, self.sums, self.external = types, sums, set(external)

    @staticmethod
    def pair(a, b):
        return ("(" + a + ")" if "*" in a else a) + "*" + b

    def known(self, t):
        if not isinstance(t, str) or not t:
            return False
        if t in self.types or t in self.sums:
            return True
        if t.startswith("Plan<") and t.endswith(">") and "*" not in t:
            items = t[5:-1].split(",")
            return len(items) == 2 and all(x in self.types or x in self.sums for x in items)
        parts = self.parts(t)
        return bool(parts and all(self.known(x) for x in parts))

    @staticmethod
    def parts(t):
        depth = 0
        for i, ch in enumerate(t):
            if ch == "*" and depth == 0:
                left = t[:i]
                return (left[1:-1] if left.startswith("(") and left.endswith(")") else left, t[i+1:])
            depth += (ch == "(") - (ch == ")")
        return None

    def matches(self, t, v):
        if self.parts(t):
            a, b = self.parts(t)
            return isinstance(v, list) and len(v) == 2 and self.matches(a, v[0]) and self.matches(b, v[1])
        if t.startswith("Plan<"):
            try:
                main = v["graphs"][v["main"]]
                return t == f"Plan<{main['in']},{main['out']}>"
            except (KeyError, TypeError):
                return False
        if t in self.sums:
            return (isinstance(v, dict) and isinstance(v.get("tag"), str) and v["tag"] in self.sums[t] and "value" in v
                    and self.matches(self.sums[t][v["tag"]], v["value"]))
        return t in self.types and self.types[t](v)

    def ports(self, n, graphs, g):
        op, ref = n["op"], n.get("ref")
        if op == "Return":
            return g["out"], {}
        if op == "Case":
            return ref, self.sums[ref]
        if op == "MatchText":
            a, rules = n["input"], n["rules"]
            field = n.get("field", "")
            if not self.known(a) or not isinstance(field, str) or type(n.get("trim", False)) is not bool:
                raise Error("文字列分岐の入力を確認してください")
            if bool(field) == (a == "Text"):
                raise Error("Text は入力全体を比較します。レコードの入力には文字列フィールドを指定してください")
            if not isinstance(rules, list) or not rules:
                raise Error("文字列分岐に条件を追加してください")
            outputs = {}
            for rule in rules:
                label, mode, values = rule["label"], rule["mode"], rule["values"]
                if (not isinstance(label, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", label)
                        or label == "otherwise" or label in outputs
                        or mode not in ("exact", "prefix")
                        or not isinstance(values, list) or not values or any(not isinstance(v, str) for v in values)):
                    raise Error("文字列分岐の条件と出力名を確認してください")
                outputs[label] = a
            return a, dict(outputs, otherwise=a)
        if op == "Tag":
            b = ref
            a = self.sums[b][n["tag"]]
        elif op == "Perform":
            a, b = self.effects[ref]
        elif op == "Apply" and ref == "@plan":
            arg, b = n["arg"], n["result"]
            if arg not in (self.types | self.sums) or b not in (self.types | self.sums):
                raise Error("動的手順の入出力型が不正です")
            a = self.pair(f"Plan<{arg},{b}>", arg)
        elif op == "Apply" and ref == "@tool_request":
            if not isinstance(n.get("tool"), str) or not n["tool"].strip():
                raise Error("ツール名を指定してください")
            a, b = "ToolArguments", "ToolRequest"
        elif op == "Apply" and ref in self.ops:
            a, b = self.ops[ref][:2]
        elif op in ("Apply", "Handle"):
            a, b = graphs[ref]["in"], graphs[ref]["out"]
            if op == "Handle":
                h = graphs[n["handler"]]
                if (h["in"], h["out"]) != self.effects[n["effect"]]:
                    raise Error("ハンドラの入出力型が要求と一致しません")
        else:
            raise Error(f"unknown instruction {op}")
        return a, {"next": self.pair(a, b) if n.get("keep") else b}

    def validate(self, doc, permitted=None, *, allow_python=True):
        try:
            graphs = doc["graphs"]
            if not graphs or set(graphs) & self.ops.keys():
                raise Error("グラフ名が不正です")
            for name, g in graphs.items():
                if not self.known(g["in"]) or not self.known(g["out"]):
                    raise Error(f"{name}: 未登録の型です")
                nodes = g["nodes"]
                if g["entry"] not in nodes:
                    raise Error(f"{name}: 開始ノードを指定してください")
                ports = {i: self.ports(n, graphs, g) for i, n in nodes.items()}
                if ports[g["entry"]][0] != g["in"]:
                    raise Error(f"{name}: 開始端子の型が違います")
                for i, (_, outputs) in ports.items():
                    if "python" in nodes[i]:
                        if not allow_python:
                            raise Error(f"{name}/{i}: データとして受け取った手順では Python スクリプトを実行できません")
                        try:
                            compile_script(nodes[i]["python"])
                        except ValueError as exc:
                            raise Error(f"{name}/{i}: {exc}") from exc
                    edges = nodes[i].get("edges", {})
                    if set(edges) != set(outputs):
                        raise Error(f"{name}/{i}: 出力端子の配線を確認してください")
                    for label, target in edges.items():
                        if target not in ports or ports[target][0] != outputs[label]:
                            raise Error(f"{name}/{i}.{label}: {outputs[label]} を受ける端子が必要です")
            # Infer unhandled effects as a least fixed point over graph calls.
            required = {k: set() for k in graphs}
            while True:
                changed = False
                for name, g in graphs.items():
                    found = set()
                    for n in g["nodes"].values():
                        op, ref = n["op"], n.get("ref")
                        if op == "Perform":
                            found.add(ref)
                        elif op == "Apply" and ref == "@plan":
                            found.update(n.get("needs", []))
                        elif op == "Handle":
                            found |= required[ref] - {n["effect"]}
                            found |= required[n["handler"]]
                        elif op == "Apply" and ref != "@tool_request" and ref in graphs:
                            found |= required[ref]
                    if found - required[name]:
                        required[name] |= found
                        changed = True
                if not changed:
                    break
            missing = required[doc["main"]] - (self.external if permitted is None else set(permitted))
            if missing:
                raise Error(f"未処理の要求: {', '.join(sorted(missing))}")
        except (KeyError, TypeError, AttributeError) as exc:
            raise Error(f"グラフ定義が不正です: {exc}") from exc

    def initial(self, doc, value):
        self.validate(doc)
        name = doc["main"]
        g = doc["graphs"][name]
        if not self.matches(g["in"], value):
            raise Error("入力データの型が違います")
        return {"graph": name, "pc": g["entry"], "value": value, "stack": [], "scope": [],
                "bundle":"root", "programs":{}, "steps": 0, "status": "running", "events": [], "trace": []}

    @staticmethod
    def advance(s, n, value):
        s.update(pc=n["edges"]["next"], value=[s["value"], value] if n.get("keep") else value)

    @staticmethod
    def current_node(doc, programs, location):
        graphs = programs.get(location["bundle"], doc)["graphs"]
        return graphs[location["graph"]]["nodes"][location["pc"]]

    def reply(self, doc, s, answer):
        p = s["pending"]
        n = self.current_node(doc, s["programs"], s)
        if p["op"] == PYTHON_EFFECT:
            self.reply_python(doc, s, n, answer)
        else:
            if not self.matches(self.effects[p["op"]][1], answer):
                raise Error("回答が要求の型に合いません")
            self.advance(s, n, answer)
        s["events"].append(dict(p, answer=answer))
        s.pop("pending")
        if s["status"] == "waiting" or s["status"] == "dispatching":
            s.update(status="running")

    def run_python(self, doc, s, workspace=None):
        node = self.current_node(doc, s["programs"], s)
        return run_script(node["python"], s["pending"]["input"], workspace)

    def reply_python(self, doc, s, node, answer):
        graphs = s["programs"].get(s["bundle"], doc)["graphs"]
        graph = graphs[s["graph"]]
        input_type, outputs = self.ports(node, graphs, graph)
        value = answer["value"]
        op = node["op"]
        if answer["mode"] == "continue":
            if not self.matches(input_type, value):
                raise Error(f"continue_with に {input_type} 型の値を渡してください")
            s.update(value=value, python_continued=True)
            return
        if op in ("Case", "MatchText"):
            port = value.get("port") if isinstance(value, dict) else None
            if not isinstance(port, str) or port not in outputs or "value" not in value:
                raise Error("分岐の戻り値には出力端子の port と value を指定してください")
            expected, value = outputs[port], value["value"]
        elif op == "Return":
            expected = graph["out"]
        else:
            expected = self.parts(outputs["next"])[1] if node.get("keep") else outputs["next"]
        if not self.matches(expected, value):
            raise Error(f"Python スクリプトは {expected} 型の値を返してください")
        if op in ("Case", "MatchText"):
            s.update(pc=node["edges"][port], value=value)
        elif op == "Return":
            s["value"] = value
            self.execute(s, node, self.interpret(doc, s, node))
        else:
            self.advance(s, node, value)

    def interpret(self, doc, s, node) -> Transition:
        """Resolve this instruction and its input without running it or changing state."""
        op, ref = node["op"], node.get("ref")
        value = s["value"]
        if op == "Return":
            caller = self.current_node(doc, s["programs"], s["stack"][-1]) if s["stack"] else None
            return ReturnValue(caller)
        if op == "Case":
            return TakeBranch(node["edges"][value["tag"]], value["value"])
        if op == "MatchText":
            field = node.get("field")
            subject = value
            if field:
                subject = value.get(field) if isinstance(value, dict) else None
            if not isinstance(subject, str):
                raise Error(f"文字列フィールドを取得できません: {field or '入力'}")
            if node.get("trim"):
                subject = subject.strip()
            for rule in node["rules"]:
                matches = subject in rule["values"] if rule["mode"] == "exact" else subject.startswith(tuple(rule["values"]))
                if matches:
                    return TakeBranch(node["edges"][rule["label"]], value)
            return TakeBranch(node["edges"]["otherwise"], value)
        if op == "Tag":
            return CallFunction("Tag", lambda v: {"tag": node["tag"], "value": v}, ref)

        bundle, scope, target = s["bundle"], s["scope"], ref
        program = None
        if op == "Apply":
            if ref in self.ops:
                _, result_type, function = self.ops[ref]
                return CallFunction(ref, function, result_type)
            if ref == "@tool_request":
                return CallFunction(ref, lambda arguments: {"name": node["tool"], "arguments": arguments}, "ToolRequest")
            if ref == "@plan":
                program, value = value
                self.validate(program, self.external | set(node.get("needs", [])), allow_python=False)
                bundle, target = digest(program), program["main"]
        elif op == "Perform":
            for index in reversed(range(len(scope))):
                effect, handler, handler_bundle = scope[index]
                if effect == ref:
                    target, bundle, scope = handler, handler_bundle, scope[:index]
                    break
            else:
                return AwaitReply(ref)
        elif op == "Handle":
            scope = scope + [[node["effect"], node["handler"], bundle]]
        else:
            raise Error(f"unknown instruction {op}")

        target_doc = program if program is not None else s["programs"].get(bundle, doc)
        entry = target_doc["graphs"][target]["entry"]
        return EnterGraph(bundle, target, entry, scope, value, program)

    def execute(self, s, node, transition: Transition):
        """Apply a resolved transition to the current checkpoint."""
        match transition:
            case CallFunction(name, function, result_type):
                result = function(s["value"])
                if not self.matches(result_type, result):
                    raise Error(f"{name}: 関数の戻り値が型に合いません")
                self.advance(s, node, result)
            case EnterGraph():
                if transition.program is not None:
                    s["programs"][transition.bundle] = transition.program
                s["stack"].append({k: s[k] for k in ("graph", "pc", "value", "scope", "bundle")})
                s.update(bundle=transition.bundle, graph=transition.graph, pc=transition.entry,
                         scope=transition.scope, value=transition.argument)
            case TakeBranch(target, payload):
                s.update(pc=target, value=payload)
            case AwaitReply(effect):
                s.update(status="waiting", pending={"op": effect, "input": s["value"],
                         "step": s["steps"], "graph": s["graph"], "node": s["pc"]})
            case ReturnValue(None):
                s.update(status="done")
            case ReturnValue(caller_node):
                result = s["value"]
                s.update(s["stack"].pop())
                self.advance(s, caller_node, result)

    def drive(self, doc, s):
        while s["status"] == "running":
            node = self.current_node(doc, s["programs"], s)
            s["steps"] += 1
            if s["steps"] > 512 or len(s["stack"]) > 40:
                raise Error("実行ステップまたは呼び出し深さの上限に達しました")
            s["trace"].append([s["graph"], s["pc"]])
            if "python" in node and not s.pop("python_continued", False):
                transition = AwaitReply(PYTHON_EFFECT)
            else:
                transition = self.interpret(doc, s, node)
            self.execute(s, node, transition)
        return s
