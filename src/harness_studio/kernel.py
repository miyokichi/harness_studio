"""A unary typed control-flow graph machine. State and stack contain only JSON."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Callable

from .cards import control, read_file, tool_request
from .chat_types import AGENT_PARAMETER_BINDINGS, agent_card_call, agent_card_options, graph_tools, valid_graph_tool
from .components import COMPONENTS, parameter_paths, resolve as resolve_component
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
class CallBranch:
    name: str
    function: Callable
    outputs: dict


@dataclass(frozen=True)
class PrepareRequest:
    prepare: Callable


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
    argument: Any


@dataclass(frozen=True)
class ReturnValue:
    caller_node: dict | None


Transition = CallFunction | CallBranch | PrepareRequest | EnterGraph | TakeBranch | AwaitReply | ReturnValue


TYPE_ALIASES = {"AttachedTurn": "Turn", "ToolArguments": "JSON"}
_ALIAS_PATTERN = re.compile(r"\b(?:" + "|".join(TYPE_ALIASES) + r")\b")


class Kernel:
    def __init__(self, ops, effects, types, sums, external, port_bases=None):
        self.ops, self.effects = ops, effects
        self.port_bases = port_bases or {}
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
                return self.same_type(t, f"Plan<{main['in']},{main['out']}>")
            except (KeyError, TypeError):
                return False
        if t in self.sums:
            return (isinstance(v, dict) and isinstance(v.get("tag"), str) and v["tag"] in self.sums[t] and "value" in v
                    and self.matches(self.sums[t][v["tag"]], v["value"]))
        return t in self.types and self.types[t](v)

    def component(self, node):
        try:
            return resolve_component(node, self.known)
        except (ValueError, re.error) as exc:
            raise Error(str(exc)) from exc

    @staticmethod
    def request_effect(node):
        if node["op"] == "Perform":
            return node["ref"]
        if node["op"] == "Apply" and node.get("ref") == "@service":
            return node["service"]
        if node["op"] == "Apply" and node.get("ref") == "@component":
            return COMPONENTS[node["component"]].effect
        return None

    def ports(self, n, graphs, g):
        op, ref = n["op"], n.get("ref")
        if "fields" in n and op != "Perform":
            raise Error("入力元と結果のフィールドはテキスト要求に指定してください")
        if "save_as" in n:
            names = n["save_as"]
            if (op not in ("Apply", "Handle", "Perform") or n.get("keep") or n.get("branches") or "fields" in n
                    or not isinstance(names, dict) or set(names) != {"input", "result"}
                    or not all(isinstance(v, str) and v.strip() for v in names.values())
                    or names["input"] == names["result"]):
                raise Error("入力と結果には異なるフィールド名を指定してください")
            inner = {k: v for k, v in n.items() if k != "save_as"}
            a, outputs = self.ports(inner, graphs, g)
            if set(outputs) != {"next"}:
                raise Error("入力と結果をまとめるには単一の出力が必要です")
            return a, {"next": "JSON"}
        if op == "Return":
            return g["out"], {}
        if op == "ForEach":
            if n.get("keep") or n.get("branches"):
                raise Error("各行を処理するカードの出力はテーブルです")
            if "row_python" in n:
                if ref is not None or not isinstance(n.get("row_settings", {}), dict):
                    raise Error("各行を処理するPythonには JSON オブジェクトの設定を指定してください")
            else:
                row = graphs.get(ref)
                if not row or not self.connects("JSON", row["in"]) or not self.connects(row["out"], "JSON"):
                    raise Error("各行を処理するサブグラフには JSON → JSON を指定してください")
            return "Table", {"next": "Table"}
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
            if "fields" in n:
                fields = n["fields"]
                if ((a, b) != ("Text", "Text") or n.get("keep") or n.get("branches")
                        or fields["type"] not in ("JSON", "Message", "Turn")
                        or not all(isinstance(fields[k], str) and fields[k] for k in ("from", "to"))):
                    raise Error("テキスト要求の入力元と結果のフィールドを指定してください")
                return fields["type"], {"next": fields["type"]}
        elif op == "Apply" and ref == "@plan":
            arg, b = n["arg"], n["result"]
            if arg not in (self.types | self.sums) or b not in (self.types | self.sums):
                raise Error("動的手順の入出力型が不正です")
            a = self.pair(f"Plan<{arg},{b}>", arg)
        elif op == "Apply" and ref == "@tool_request":
            if not isinstance(n.get("tool"), str) or not n["tool"].strip():
                raise Error("ツール名を指定してください")
            a, b = "JSON", "ToolRequest"
        elif op == "Apply" and ref == "@service":
            a, b = self.effects[n["service"]]
        elif op == "Apply" and ref == "@component":
            _, _, a, outputs = self.component(n)
            if "next" not in outputs:
                if n.get("keep"):
                    raise Error("Branching components return a value on one output port.")
                return a, outputs
            b = outputs["next"]
        elif op == "Apply" and ref in self.ops:
            a, b = self.ops[ref][:2]
        elif op in ("Apply", "Handle"):
            a, b = graphs[ref]["in"], graphs[ref]["out"]
            if op == "Handle":
                h = graphs[n["handler"]]
                if not all(self.same_type(x, y) for x, y in zip((h["in"], h["out"]), self.effects[n["effect"]])):
                    raise Error("ハンドラの入出力型が要求と一致しません")
        else:
            raise Error(f"unknown instruction {op}")
        if n.get("branches"):
            if b not in self.sums or n.get("keep"):
                raise Error("名前付きの分岐にはタグ付きの結果が必要です")
            return a, self.sums[b]
        return a, {"next": self.pair(a, b) if n.get("keep") else b}

    def validate(self, doc, permitted=None, *, allow_python=True):
        try:
            graphs = doc["graphs"]
            if not graphs or set(graphs) & self.ops.keys():
                raise Error("グラフ名が不正です")
            for name, g in graphs.items():
                if g.get("as_tool") is True and not valid_graph_tool(name, g):
                    raise Error(f"{name}: ノードツールには Text → Text と有効なグラフIDが必要です")
                if not self.known(g["in"]) or not self.known(g["out"]):
                    raise Error(f"{name}: 未登録の型です")
                nodes = g["nodes"]
                if g["entry"] not in nodes:
                    raise Error(f"{name}: 開始ノードを指定してください")
                ports = {i: self.ports(n, graphs, g) for i, n in nodes.items()}
                if not self.accepts_input(g["in"], nodes[g["entry"]], ports[g["entry"]][0]):
                    raise Error(f"{name}: 開始端子の型が違います")
                for i, (_, outputs) in ports.items():
                    if "parameter_bindings" in nodes[i] and nodes[i].get("ref") != "@component":
                        allowed = AGENT_PARAMETER_BINDINGS if agent_card_call(nodes[i], g, graphs) else ()
                        try:
                            parameter_paths(nodes[i], allowed)
                        except ValueError as exc:
                            raise Error(f"{name}/{i}: {exc}") from exc
                    if "agent_settings" in nodes[i]:
                        if not agent_card_call(nodes[i], g, graphs):
                            raise Error(f"{name}/{i}: エージェントカードに設定してください")
                        try:
                            agent_card_options(nodes[i]["agent_settings"])
                        except ValueError as exc:
                            raise Error(f"{name}/{i}: {exc}") from exc
                    for script_key in ("python", "row_python"):
                        if script_key not in nodes[i]:
                            continue
                        if not allow_python:
                            raise Error(f"{name}/{i}: データとして受け取った手順では Python スクリプトを実行できません")
                        try:
                            compile_script(nodes[i][script_key])
                        except ValueError as exc:
                            raise Error(f"{name}/{i}: {exc}") from exc
                    edges = nodes[i].get("edges", {})
                    if set(edges) != set(outputs):
                        raise Error(f"{name}/{i}: 出力端子の配線を確認してください")
                    for label, target in edges.items():
                        if target not in ports or not self.accepts_input(outputs[label], nodes[target], ports[target][0]):
                            raise Error(f"{name}/{i}.{label}: {outputs[label]} を受ける端子が必要です")
            # A legacy handler can satisfy only calls that use its dynamic scope.
            required = {k: set() for k in graphs}
            node_tools = graph_tools(graphs)
            while True:
                changed = False
                for name, g in graphs.items():
                    found = set()
                    for n in g["nodes"].values():
                        op, ref = n["op"], n.get("ref")
                        if effect := self.request_effect(n):
                            if effect == "CallGraphTool":
                                for target in node_tools.values():
                                    found |= required[target]
                            else:
                                found.add((effect, ref == "@service"))
                        elif op == "Apply" and ref == "@plan":
                            found.update((effect, False) for effect in n.get("needs", []))
                        elif op == "Handle":
                            found |= required[ref] - {(n["effect"], False)}
                            found |= required[n["handler"]]
                        elif op in ("Apply", "ForEach") and ref not in ("@tool_request", "@component") and ref in graphs:
                            found |= required[ref]
                    if found - required[name]:
                        required[name] |= found
                        changed = True
                if not changed:
                    break
            missing = {effect for effect, _ in required[doc["main"]]} - (
                self.external if permitted is None else set(permitted))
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
    def canonical_type(name):
        return _ALIAS_PATTERN.sub(lambda match: TYPE_ALIASES[match[0]], name)

    def same_type(self, a, b):
        return a == b or self.canonical_type(a) == self.canonical_type(b)

    def connects(self, output, input_type):
        output, input_type = self.canonical_type(output), self.canonical_type(input_type)
        return output == input_type or input_type in self.port_bases.get(output, ())

    @staticmethod
    def accepts_text_forms(node):
        return (node["op"] == "Apply" and node.get("ref") == "@component"
                and node.get("component") in ("ChatOutput", "HumanConfirmation", "Question") and not node.get("keep"))

    def accepts_input(self, output, node, input_type):
        if self.accepts_text_forms(node):
            return self.connects(output, "Text") or self.connects(output, "Message")
        return self.connects(output, input_type)

    def legacy_input(self, typ, value):
        if typ == "AttachedTurn":
            return {"attachment": "", **value}
        parts = self.parts(typ)
        if parts and "AttachedTurn" in typ:
            return [self.legacy_input(t, v) for t, v in zip(parts, value)]
        return value

    def advance(self, s, n, value):
        if "save_as" in n:
            names = n["save_as"]
            value = {names["input"]: s["value"], names["result"]: value}
        if "fields" in n:
            fields = n["fields"]
            value = {**s["value"], fields["to"]: value}
            if not self.matches(fields["type"], value):
                raise Error("フィールド更新後の値が入力型に合いません")
        if n.get("branches"):
            s.update(pc=n["edges"][value["tag"]], value=value["value"])
        else:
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

    def run_python(self, doc, s, workspace=None, *, readable_paths=None):
        node = self.current_node(doc, s["programs"], s)
        value = s["pending"]["input"]
        component, settings = None, node.get("python_settings")
        op = node["op"]
        if op == "Apply" and node.get("ref") == "@component":
            component = {key: node[key] for key in ("component", "settings", "parameter_bindings") if key in node}
            item = COMPONENTS[node["component"]]
            if item.file_input and ("python" not in node or s.get("python_continued")):
                context = read_file.file_context(workspace or Path.cwd(), readable_paths)
                return {"mode": "output", "value": item.run(value, {"files": context})}
        elif op == "Apply" and node.get("ref") == "@tool_request":
            settings = {"tool": node["tool"]}
        elif op == "Perform":
            settings = {**node.get("fields", {}), **(settings or {})}
        elif op in ("MatchText", "Tag"):
            options = {key: node[key] for key in ("field", "trim", "rules", "tag") if key in node}
            settings = {**options, **(settings or {})}
        return run_script(node["python"], value, workspace, component=component, settings=settings,
                          readable_paths=readable_paths)

    def reply_python(self, doc, s, node, answer):
        graphs = s["programs"].get(s["bundle"], doc)["graphs"]
        graph = graphs[s["graph"]]
        input_type, outputs = self.ports(node, graphs, graph)
        value = answer["value"]
        op = node["op"]
        branching = op in ("Case", "MatchText") or (bool(outputs) and "next" not in outputs)
        if answer["mode"] == "request":
            self.check_request(self.request_effect(node), value)
            s["prepared_request"] = value
            return
        if answer["mode"] == "continue":
            accepted = self.matches(input_type, value) or (
                self.accepts_text_forms(node) and (self.matches("Text", value) or self.matches("Message", value)))
            if not accepted:
                raise Error(f"continue_with に {input_type} 型の値を渡してください")
            s.update(value=value, python_continued=True)
            return
        s.pop("python_continued", None)
        if branching:
            port = value.get("port") if isinstance(value, dict) else None
            if node.get("branches") and port is None and isinstance(value, dict):
                port = value.get("tag")
            if not isinstance(port, str) or port not in outputs or "value" not in value:
                raise Error("分岐の戻り値には出力端子の port と value を指定してください")
            expected, value = outputs[port], value["value"]
        elif op == "Return":
            expected = graph["out"]
        elif "save_as" in node:
            inner = {k: v for k, v in node.items() if k != "save_as"}
            expected = self.ports(inner, graphs, graph)[1]["next"]
        else:
            expected = self.parts(outputs["next"])[1] if node.get("keep") else outputs["next"]
        if not self.matches(expected, value):
            raise Error(f"Python スクリプトは {expected} 型の値を返してください")
        if branching:
            s.update(pc=node["edges"][port], value=value)
        elif op == "Return":
            s["value"] = value
            self.execute(s, node, self.interpret(doc, s, node))
        elif "fields" in node:
            s.update(pc=node["edges"]["next"], value=value)
        else:
            self.advance(s, node, value)

    def check_request(self, effect, value):
        if effect is None:
            raise Error("request(value) は外部要求を実行するカードで使えます")
        expected = self.effects[effect][0]
        if not self.matches(expected, value):
            raise Error(f"{effect} の要求には {expected} 型の値が必要です")

    def request_transition(self, doc, s, effect, argument):
        bundle, scope = s["bundle"], s["scope"]
        for index in reversed(range(len(scope))):
            handled, handler, handler_bundle = scope[index]
            if handled == effect:
                graph = s["programs"].get(handler_bundle, doc)["graphs"][handler]
                return EnterGraph(handler_bundle, handler, graph["entry"], scope[:index], argument)
        return self.service_transition(doc, s, effect, argument)

    def service_transition(self, doc, s, effect, argument):
        bundle, scope = s["bundle"], s["scope"]
        if effect != "CallGraphTool":
            return AwaitReply(effect, argument)
        graphs = s["programs"].get(bundle, doc)["graphs"]
        target = graph_tools(graphs).get(argument["name"])
        if target is None:
            raise Error(f"許可されていないノードツール: {argument['name']}")
        return EnterGraph(bundle, target, graphs[target]["entry"], scope, argument["text"])

    def interpret(self, doc, s, node) -> Transition:
        """Resolve this instruction and its input without running it or changing state."""
        op, ref = node["op"], node.get("ref")
        value = s["value"]
        if op == "Return":
            caller = self.current_node(doc, s["programs"], s["stack"][-1]) if s["stack"] else None
            return ReturnValue(caller)
        if op == "Case":
            port, result = control.select_case(value)
            return TakeBranch(node["edges"][port], result)
        if op == "MatchText":
            try:
                port, result = control.match_text(value, node)
            except ValueError as exc:
                raise Error(str(exc)) from exc
            return TakeBranch(node["edges"][port], result)
        if op == "Tag":
            return CallFunction("Tag", lambda v: control.tag_value(v, node), ref)

        bundle, scope, target = s["bundle"], s["scope"], ref
        program = None
        if op == "ForEach":
            if not value:
                return TakeBranch(node["edges"]["next"], [])
            value = value[0]
            if "row_python" in node:
                # Run a synthetic single-row graph through the same checkpoint and replay path as a subgraph.
                target, entry = s["graph"], s["pc"]
                row_node = {"op": "Return", "edges": {}, "python": node["row_python"],
                            "python_settings": node.get("row_settings", {})}
                program = {"graphs": {target: {"in": "JSON", "out": "JSON", "entry": entry,
                                               "nodes": {entry: row_node}}}}
                bundle = digest(program)
        elif op == "Apply":
            if ref in self.ops:
                _, result_type, function = self.ops[ref]
                return CallFunction(ref, function, result_type)
            if ref == "@tool_request":
                return CallFunction(ref, lambda argument: tool_request.run(argument, {"tool": node["tool"]}),
                                    "ToolRequest")
            if ref == "@service":
                return self.service_transition(doc, s, node["service"], value)
            if ref == "@component":
                item, settings, _, outputs = self.component(node)

                def run_component(argument):
                    try:
                        effective = (resolve_component(node, self.known, argument=argument)[1]
                                     if node.get("parameter_bindings") else settings)
                        return item.run(argument, effective)
                    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                        raise Error(f"{item.label}: {exc}") from exc

                if item.effect:
                    def prepare(argument):
                        payload = run_component(argument)
                        self.check_request(item.effect, payload)
                        return self.request_transition(doc, s, item.effect, payload)

                    return PrepareRequest(prepare)
                if "next" in outputs:
                    return CallFunction(item.label, run_component, outputs["next"])
                return CallBranch(item.label, run_component, outputs)
            if ref == "@plan":
                program, value = value
                self.validate(program, self.external | set(node.get("needs", [])), allow_python=False)
                bundle, target = digest(program), program["main"]
        elif op == "Perform":
            try:
                value = control.request_input(value, node.get("fields", {}))
            except ValueError as exc:
                raise Error(str(exc)) from exc
            return self.request_transition(doc, s, ref, value)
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
            case CallBranch(name, function, outputs):
                port, payload = function(s["value"])
                if not self.matches(outputs[port], payload):
                    raise Error(f"{name}: {port} には {outputs[port]} 型の値が必要です")
                s.update(pc=node["edges"][port], value=payload)
            case PrepareRequest(prepare):
                self.execute(s, node, prepare(s["value"]))
            case EnterGraph():
                if transition.program is not None:
                    s["programs"][transition.bundle] = transition.program
                s["stack"].append({k: s[k] for k in ("graph", "pc", "value", "scope", "bundle")})
                if node["op"] == "ForEach":
                    s["stack"][-1]["results"] = []
                    s["stack"][-1]["entry"] = transition.entry
                s.update(bundle=transition.bundle, graph=transition.graph, pc=transition.entry,
                         scope=transition.scope, value=transition.argument)
            case TakeBranch(target, payload):
                s.update(pc=target, value=payload)
            case AwaitReply(effect, argument):
                s.update(status="waiting", pending={"op": effect, "input": argument,
                         "step": s["steps"], "graph": s["graph"], "node": s["pc"]})
            case ReturnValue(None):
                s.update(status="done")
            case ReturnValue(caller_node):
                result = s["value"]
                frame = s["stack"][-1]
                if caller_node["op"] == "ForEach":
                    results = frame["results"]
                    results.append(result)
                    if len(results) < len(frame["value"]):
                        s.update(pc=frame["entry"], value=frame["value"][len(results)])
                        return
                    result = results
                    del frame["results"], frame["entry"]
                s.update(s["stack"].pop())
                self.advance(s, caller_node, result)

    def drive(self, doc, s):
        while s["status"] == "running":
            node = self.current_node(doc, s["programs"], s)
            graphs = s["programs"].get(s["bundle"], doc)["graphs"]
            typ = self.ports(node, graphs, graphs[s["graph"]])[0]
            if "AttachedTurn" in typ:
                s["value"] = self.legacy_input(typ, s["value"])
            s["steps"] += 1
            if s["steps"] > 512 or len(s["stack"]) > 40:
                raise Error("実行ステップまたは呼び出し深さの上限に達しました")
            s["trace"].append([s["graph"], s["pc"]])
            if "prepared_request" in s:
                dispatch = self.service_transition if node.get("ref") == "@service" else self.request_transition
                transition = dispatch(doc, s, self.request_effect(node), s.pop("prepared_request"))
            elif node.get("ref") == "@component" and COMPONENTS[node["component"]].file_input:
                transition = AwaitReply(PYTHON_EFFECT, s["value"])
            elif "python" in node and not s.pop("python_continued", False):
                transition = AwaitReply(PYTHON_EFFECT, s["value"])
            else:
                transition = self.interpret(doc, s, node)
            self.execute(s, node, transition)
        return s
