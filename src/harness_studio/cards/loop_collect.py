def run(pair, settings):
    state, result = pair
    return dict(state, results=[*state["results"], result])
