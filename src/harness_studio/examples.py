"""Seed graphs are ordinary editable data, shared by the editor and engine."""
from .domain import DECISION_PROMPT, DECISION_SCHEMA


def node(op, ref=None, **edges):
    data = {"op": op, "edges": edges}
    if ref:
        data["ref"] = ref
    return data


def component(name, *, settings=None, **edges):
    return dict(node("Apply", "@component", **edges), component=name, settings=settings or {})


def service(name, **edges):
    return dict(node("Apply", "@service", **edges), service=name)


def graph(a, b, **nodes):
    return {"in": a, "out": b, "entry": next(iter(nodes)), "nodes": nodes}


def chain(a, b, *steps):
    nodes = {}
    for i, (op, ref) in enumerate(steps):
        nodes[f"n{i}"] = node(op, ref, next=f"n{i+1}")
    nodes[f"n{len(steps)}"] = node("Return")
    return graph(a, b, **nodes)


def decision_policy(*, ask, components):
    if components:
        policy = graph("Draft", "Decision",
            model=dict(node("Apply", "generate", next="parse"), keep=True),
            parse=component("StructuredOutput", settings={"input_type": "Draft*Text", "path": [1],
                            "schema": DECISION_SCHEMA}, valid="decision", invalid="draft"),
            decision=component("DataOperations", settings={"operation": "get", "path": ["decision"],
                               "output_type": "Decision"}, next="end"),
            draft=component("DataOperations", settings={"operation": "get", "input_type": "Draft*Text", "path": [0],
                            "output_type": "Draft"}, next="ask"),
            ask=node("Perform", "Human", next="end"), end=node("Return"))
    else:
        policy = graph("Draft", "Decision",
            model=dict(node("Apply", "generate", next="parse"), keep=True),
            parse=node("Apply", "parse", next="case"),
            case=node("Case", "Parsed", valid="end", invalid="ask"),
            ask=node("Perform", "Human", next="end"), end=node("Return"))
    if not ask:
        policy["nodes"].update(ask=node("Apply", "bad_model", next="stop"), stop=node("Apply", "reject", next="end"))
    return policy


def model_graphs(*, components):
    if components:
        prompt = {"input_type": "Draft", "system": DECISION_PROMPT, "use_run_skill": True}
        memory_prompt = dict(prompt, input_type="JSON")
        return {
            "generate": graph("Draft", "Text",
                n0=component("PromptTemplate", settings=prompt, next="n1"),
                n1=node("Perform", "LanguageModel", next="text"),
                text=component("TextOutput", next="n2"), n2=node("Return")),
            "with_memory": graph("Draft", "Text",
                recall=dict(node("Perform", "Recall", next="format"), keep=True),
                format=component("DataOperations", settings={"input_type": "Draft*Text", "operation": "map",
                                 "fields": {"draft": [0], "past_cases": [1]}}, next="prompt"),
                prompt=component("PromptTemplate", settings=memory_prompt, next="model"),
                model=node("Perform", "LanguageModel", next="text"),
                text=component("TextOutput", next="end"), end=node("Return"))}
    return {
        "generate": chain("Draft", "Text", ("Apply", "prompt"), ("Perform", "Model")),
        "with_memory": graph("Draft", "Text",
            recall=dict(node("Perform", "Recall", next="format"), keep=True),
            format=node("Apply", "remembered_prompt", next="model"),
            model=node("Perform", "Model", next="end"), end=node("Return"))}


def model_policies(*, components):
    return {"model_policy": decision_policy(ask=False, components=components),
            "fallback_policy": decision_policy(ask=True, components=components),
            **model_graphs(components=components)}


def same_instructions(graph, reference):
    """Match a shipped graph while allowing ordinary editor presentation settings."""
    if any(graph.get(key) != reference[key] for key in ("in", "out", "entry")):
        return False
    nodes = graph.get("nodes", {})
    return nodes.keys() == reference["nodes"].keys() and all(
        {key: value for key, value in nodes[name].items() if key not in ("xy", "definition")} ==
        {key: value for key, value in node.items() if key not in ("xy", "definition")}
        for name, node in reference["nodes"].items())


def fold_cases(flow):
    """Give producers the named outputs of their immediately following Case."""
    nodes = flow["nodes"]
    for key, case in list(nodes.items()):
        if key == flow["entry"] or case["op"] != "Case":
            continue
        users = [n for n in nodes.values() if key in n["edges"].values()]
        if users and all(n["op"] in ("Apply", "Perform", "Handle") and n["edges"] == {"next": key}
                         and not n.get("keep") for n in users):
            for n in users:
                n.update(branches=True, edges=dict(case["edges"]))
            del nodes[key]
    return flow


def simple_policy(ask):
    return graph("Draft", "Decision",
        model=dict(node("Apply", "generate", next="parse"), save_as={"input": "draft", "result": "response"}),
        parse=component("StructuredOutput", settings={"input_type": "JSON", "path": ["response"], "schema": DECISION_SCHEMA,
            "ports": {"valid": {"type": "Decision", "path": ["decision"]}, "invalid": {"type": "Draft", "path": ["draft"]}}},
            valid="end", invalid="ask"),
        ask=node("Perform", "Human", next="end") if ask else node("Apply", "stop_decision", next="end"),
        end=node("Return"))


def upgrade_layout_graphs(doc):
    graphs = doc["graphs"]
    if same_instructions(graphs.get("work", {}), work_graph()):
        fold_cases(graphs["work"])
    legacy, updated = model_policies(components=False), model_policies(components=True)
    handles_model = any(n.get("effect") == "Model" or "Model" in n.get("needs", ())
                        for flow in graphs.values() for n in flow["nodes"].values())
    for name, reference in legacy.items():
        if handles_model and name in ("generate", "with_memory"):
            continue
        old = graphs.get(name, {})
        if same_instructions(old, reference):
            new = updated[name]
            for key, n in new["nodes"].items():
                previous = old["nodes"].get(key, {})
                if previous.get("xy") is not None:
                    n["xy"] = previous["xy"]
                if "definition" in previous:
                    n["definition"] = previous["definition"]
            old.update(entry=new["entry"], nodes=new["nodes"])
    for name, ask in (("fallback_policy", True), ("model_policy", False)):
        old = graphs.get(name, {})
        if same_instructions(old, updated[name]):
            new = simple_policy(ask)
            for key, n in new["nodes"].items():
                if old["nodes"][key].get("xy"):
                    n["xy"] = old["nodes"][key]["xy"]
            old["nodes"] = new["nodes"]


def work_graph():
    work = graph("Draft", "Outcome",
        check=node("Apply", "layout", next="review"),
        review=node("Case", "Review", ok="accept", invalid="judge"),
        judge=dict(node("Perform", "Judge", next="route"), keep=True),
        route=node("Apply", "route", next="action"),
        action=node("Case", "Action", split="split", stop="stop"),
        split=node("Apply", "split", next="check"),
        stop=node("Apply", "stop", next="end"),
        accept=node("Apply", "accept", next="end"), end=node("Return"))
    for k, xy in {"check":(40,40),"review":(290,40),"accept":(540,40),"end":(820,40),
                  "judge":(290,220),"route":(540,220),"action":(540,410),
                  "split":(40,410),"stop":(820,410)}.items():
        work["nodes"][k]["xy"] = xy
    return work


def example():
    run = node("Handle", "work", next="end")
    run.update(effect="Judge", handler="fixed_policy")
    return {"main": "harness", "graphs": {
        "harness": graph("Draft", "Outcome", bind=run, end=node("Return")),
        "work": fold_cases(work_graph()),
        "apply_plan": graph("Plan<Draft,Outcome>*Draft", "Outcome",
            apply=dict(node("Apply", "@plan", next="end"), arg="Draft", result="Outcome", needs=[]),
            end=node("Return")),
        "fixed_policy": chain("Draft", "Decision", ("Apply", "fixed")),
        "ask_policy": chain("Draft", "Decision", ("Perform", "Human")),
        **model_graphs(components=True),
        "fallback_policy": simple_policy(True), "model_policy": simple_policy(False)
    }}
