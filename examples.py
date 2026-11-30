"""Seed graphs are ordinary editable data, shared by the editor and engine."""
def node(op, ref=None, **edges):
    data = {"op": op, "edges": edges}
    if ref:
        data["ref"] = ref
    return data


def graph(a, b, **nodes):
    return {"in": a, "out": b, "entry": next(iter(nodes)), "nodes": nodes}


def chain(a, b, *steps):
    nodes = {}
    for i, (op, ref) in enumerate(steps):
        nodes[f"n{i}"] = node(op, ref, next=f"n{i+1}")
    nodes[f"n{len(steps)}"] = node("Return")
    return graph(a, b, **nodes)


def example():
    run = node("Handle", "work", next="end")
    run.update(effect="Judge", handler="fixed_policy")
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
    fallback = graph("Draft", "Decision",
        model=dict(node("Apply", "generate", next="parse"), keep=True),
        parse=node("Apply", "parse", next="case"),
        case=node("Case", "Parsed", valid="end", invalid="ask"),
        ask=node("Perform", "Human", next="end"), end=node("Return"))
    direct = {**fallback, "nodes": {**fallback["nodes"],
             "ask": node("Apply", "bad_model", next="stop"),
             "stop": node("Apply", "reject", next="end")}}
    return {"main": "harness", "graphs": {
        "harness": graph("Draft", "Outcome", bind=run, end=node("Return")),
        "work": work,
        "apply_plan": graph("Plan<Draft,Outcome>*Draft", "Outcome",
            apply=dict(node("Apply", "@plan", next="end"), arg="Draft", result="Outcome", needs=[]),
            end=node("Return")),
        "fixed_policy": chain("Draft", "Decision", ("Apply", "fixed")),
        "ask_policy": chain("Draft", "Decision", ("Perform", "Human")),
        "model_policy": direct, "fallback_policy": fallback,
        "generate": chain("Draft", "Text", ("Apply", "prompt"), ("Perform", "Model")),
        "with_memory": graph("Draft", "Text",
            recall=dict(node("Perform", "Recall", next="format"), keep=True),
            format=node("Apply", "remembered_prompt", next="model"),
            model=node("Perform", "Model", next="end"), end=node("Return"))
    }}
