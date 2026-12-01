import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from shutil import copytree, ignore_patterns
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from harness_studio.adapters import dispatch
from harness_studio.domain import SAMPLE, SKILL, fits
from harness_studio.examples import example, graph, node
from harness_studio.kernel import Error
from harness_studio.store import Store, KERNEL


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.doc = example()

    def run_policy(self, name, **settings):
        self.doc["graphs"]["harness"]["nodes"]["bind"]["handler"] = name
        return self.store.start(self.doc, SAMPLE, settings)

    def test_fixed(self):
        r = self.run_policy("fixed_policy")
        self.assertEqual(r["state"]["value"]["value"]["pages"], [[0,1],[2,3]])
        self.assertEqual(self.store.replay(r["id"])["events"], 0)

    def test_python_overrides_branch_and_return_without_rerunning_on_replay(self):
        doc = {"main": "text", "graphs": {"text": graph("Text", "Text",
            choose=dict(node("MatchText", hit="hit", otherwise="miss"), input="Text",
                        rules=[{"label": "hit", "mode": "exact", "values": ["match"]}],
                        python='def run(value):\n    return {"port": "hit", "value": value.upper()}\n'),
            hit=dict(node("Return"), python='from pathlib import Path\n\n'
                     'def run(value):\n    with Path("calls.txt").open("a") as log:\n'
                     '        log.write("called\\n")\n    return value + "!"\n'),
            miss=node("Return"))}}
        settings = {"workspace": self.tmp.name}
        run = self.store.start(doc, "different", settings)
        self.assertEqual(run["state"]["value"], "DIFFERENT!")
        self.assertEqual(self.store.replay(run["id"])["value"], "DIFFERENT!")
        self.assertEqual((self.path.parent / "calls.txt").read_text(), "called\n")

        doc["graphs"]["text"]["nodes"]["hit"]["python"] = "def run(value):\n    return 42\n"
        self.assertIn("Text 型", self.store.start(doc, "different", settings)["state"]["error"])
        doc["graphs"]["text"]["nodes"]["hit"]["python"] = "def run(value)\n"
        with self.assertRaisesRegex(Error, "text/hit: 1行目"):
            KERNEL.validate(doc)

    def test_python_can_continue_to_a_durable_human_request(self):
        human = self.doc["graphs"]["ask_policy"]["nodes"]["n0"]
        human["python"] = 'def run(value):\n    return continue_with(dict(value, capacity=5))\n'
        run = self.run_policy("ask_policy")
        pending = run["state"]["pending"]
        self.assertEqual((pending["op"], pending["input"]["capacity"]), ("Human", 5))
        self.assertLess(run["state"]["events"][0]["step"], pending["step"])
        finished = Store(self.path).resume(run["id"], pending["step"], "Split")
        self.assertEqual(finished["state"]["value"]["tag"], "accepted")
        self.assertEqual(self.store.replay(run["id"])["events"], 2)

    def test_python_is_not_executed_from_an_input_plan(self):
        plan = example()
        plan["graphs"]["harness"]["nodes"]["bind"]["python"] = "def run(value):\n    return continue_with(value)\n"
        self.doc["main"] = "apply_plan"
        run = self.store.start(self.doc, [plan, SAMPLE], {})
        self.assertIn("データとして受け取った手順", run["state"]["error"])
        self.assertEqual(run["state"]["events"], [])

    def test_studio_without_little_agent(self):
        root = Path(self.tmp.name)
        source = Path(__file__).resolve().parents[1] / "src" / "harness_studio"
        copytree(source, root / source.name, ignore=ignore_patterns("__pycache__"))
        script = """
import json
import sys
from http.server import ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path.cwd()))
assert find_spec("little_agent") is None
from harness_studio.app import main
from harness_studio.domain import SAMPLE
from harness_studio.examples import chain
from harness_studio.store import KERNEL, Store

serve_forever = ThreadingHTTPServer.serve_forever

def check_standalone(server):
    base = f"http://127.0.0.1:{server.server_port}"

    def api(path, data=None):
        body = None if data is None else json.dumps(data).encode()
        request = Request(base + "/api/" + path, body, {"Content-Type": "application/json"})
        with urlopen(request, timeout=3) as response:
            return json.load(response)

    worker = Thread(target=serve_forever, args=(server,), daemon=True)
    worker.start()
    try:
        with urlopen(base, timeout=3) as response:
            assert response.geturl() == base
            assert b'id="view"' in response.read()
        harness = api("init")
        assert harness["agent_available"] is False
        run = api("start", {"doc": harness["doc"], "input": harness["sample"], "settings": {}})
        assert run["state"]["value"]["tag"] == "accepted", run["state"]
        assert api("replay", {"id": run["id"]})["value"] == run["state"]["value"]
        chat = api("init?project=2")
        assert chat["doc"]["graphs"]["chat"]["view"]["kind"] == "conversation"
        chat["doc"]["agent"]["instructions"] = "Updated instructions"
        chat["doc"]["graphs"]["chat"].pop("view")
        assert api("save?project=2", {"doc": chat["doc"]}) == {"ok": True}
        saved = api("init?project=2")["doc"]
        assert saved["graphs"]["chat"]["view"]["kind"] == "conversation"
        assert api("check?project=2", {"doc": saved}) == {"ok": True}
        assert api("export-graph", {"doc": saved})["agent"]["instructions"] == "Updated instructions"

        for title in ("  ", 123):
            try:
                api("projects", {"title": title})
            except HTTPError as error:
                assert error.code == 400
            else:
                raise AssertionError("Accepted an invalid project name")
        one = api("projects", {"title": "  First design  "})["project"]
        two = api("projects", {"title": "Second design"})["project"]
        assert one > 2 and two > one
        first = api(f"init?project={one}")
        assert first["projects"][str(one)] == "First design"
        assert first["doc"]["graphs"] == {"main": chain("Text", "Text")}
        first["doc"]["graphs"]["custom"] = chain("Text", "Text")
        first["doc"].pop("title")
        assert api(f"save?project={one}", {"doc": first["doc"]}) == {"ok": True}
        server.store = Store(server.store.path, server.workspace.effect)
        first = api(f"init?project={one}")
        second = api(f"init?project={two}")
        assert first["doc"]["title"] == "First design" and "custom" in first["doc"]["graphs"]
        assert second["doc"]["title"] == "Second design" and "custom" not in second["doc"]["graphs"]
        assert api("init?project=2")["doc"]["agent"]["instructions"] == "Updated instructions"
        assert api("replay", {"id": run["id"]})["value"] == run["state"]["value"]
        created_run = api(f"start?project={one}", {"doc": first["doc"], "input": "sample", "settings": {}})
        assert created_run["project"] == one and created_run["state"]["value"] == "sample"

        review = chain("Text", "Text", ("Apply", "test_draft"), ("Perform", "Human"), ("Apply", "test_text"))
        review["view"] = {"kind": "conversation", "input": "Text", "output": "value"}
        doc = {"main": "review", "graphs": {"review": review}}
        with patch.dict(KERNEL.ops, test_draft=("Text", "Draft", lambda _: SAMPLE),
                        test_text=("Decision", "Text", str)):
            assert api("check", {"doc": doc}) == {"ok": True}
            turn = api("start", {"doc": doc, "interaction": {"message": "review"}, "settings": {}})
            assert turn["state"]["status"] == "waiting"
            answer = api("resume", {"id": turn["id"], "step": turn["state"]["pending"]["step"], "answer": "Split"})
            assert answer["id"] == turn["id"] and answer["conversation"]["reply"] == "Split"
            assert api("replay", {"id": turn["id"]})["value"] == "Split"
            followup = api("start", {"doc": doc, "interaction": {"message": "again", "parent": turn["id"]}, "settings": {}})
            assert followup["id"] != turn["id"] and followup["input"] == "again"
            assert followup["conversation"]["history"] == [
                {"role": "user", "content": "review"}, {"role": "assistant", "content": "Split"}]
            assert api("run/" + turn["id"])["conversation"] == answer["conversation"]
            assert api("export-text", {"id": turn["id"], "file": "answer.txt"}) == {"file": "answer.txt"}
            assert (Path(harness["workspace"]) / "answer.txt").read_text(encoding="utf-8") == "Split"
        assert "little_agent" not in sys.modules
    finally:
        server.shutdown()
        worker.join()

sys.argv = ["harness-studio", "--port", "0"]
with patch("harness_studio.app.ThreadingHTTPServer.serve_forever", check_standalone):
    main()
"""
        result = subprocess.run([sys.executable, "-I", "-S", "-c", script], cwd=root,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_interpret_defers_function_and_state_changes_until_execution(self):
        self.doc["main"] = "fixed_policy"
        state = KERNEL.initial(self.doc, SAMPLE)
        before = copy.deepcopy(state)
        instruction = KERNEL.current_node(self.doc, state["programs"], state)
        arg, result, original = KERNEL.ops["fixed"]
        function = Mock(wraps=original)
        with patch.dict(KERNEL.ops, fixed=(arg, result, function)):
            transition = KERNEL.interpret(self.doc, state, instruction)
            function.assert_not_called()
            self.assertEqual(state, before)
            KERNEL.execute(state, instruction, transition)
        function.assert_called_once_with(SAMPLE)
        self.assertEqual(state["value"], "Split")
        self.assertEqual(state["pc"], instruction["edges"]["next"])

    def test_human_survives_restart_and_double_reply(self):
        r = self.run_policy("ask_policy")
        rid, step = r["id"], r["state"]["pending"]["step"]
        self.doc["graphs"]["work"]["nodes"].clear()
        def answer():
            try:
                return Store(self.path).resume(rid, step, "Split")["state"]["status"]
            except Error:
                return "stale"
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(answer) for _ in range(2)]
            self.assertCountEqual([f.result() for f in futures], ["done", "stale"])
        self.assertEqual(self.store.replay(rid)["events"], 1)

    def test_typed_human_answer(self):
        r = self.run_policy("ask_policy")
        with self.assertRaises(Error):
            self.store.resume(r["id"], r["state"]["pending"]["step"], {"answer":"yes"})
        self.assertEqual(self.store.get(r["id"])["state"]["status"], "waiting")

    def test_model_and_fallback(self):
        r = self.run_policy("fallback_policy", model="fixture-invalid")
        self.assertEqual(r["state"]["pending"]["op"], "Human")
        r = self.store.resume(r["id"], r["state"]["pending"]["step"], "Stop")
        self.assertEqual(r["state"]["value"]["tag"], "stopped")
        with patch.object(self.store, "adapter", side_effect=AssertionError):
            self.assertEqual(self.store.replay(r["id"])["events"], 2)
        good = self.run_policy("fallback_policy", model="fixture-valid")
        self.assertEqual(good["state"]["value"]["tag"], "accepted")
        self.assertEqual(self.run_policy("model_policy")["state"]["value"]["tag"], "stopped")

    def test_harness_created_on_canvas_equivalent(self):
        g = self.doc["graphs"]["model_policy"]
        g["nodes"]["ask"] = node("Perform","Human",next="end")
        result = self.run_policy("model_policy")
        self.assertEqual(result["state"]["status"], "waiting")

    def test_reject_invalid_connections_and_effect_scopes(self):
        for change in ("type", "arm", "handler", "unhandled"):
            doc = example()
            graph = doc["graphs"]["work"]["nodes"]
            if change == "type":
                graph["check"]["edges"]["next"] = "split"
            elif change == "arm":
                del graph["review"]["edges"]["ok"]
            elif change == "handler":
                doc["graphs"]["harness"]["nodes"]["bind"]["handler"] = "work"
            else:
                doc["main"] = "work"
            with self.subTest(change=change), self.assertRaises(Error):
                KERNEL.validate(doc)

    def test_dynamic_plan_keeps_caller_scope(self):
        prog = example()
        prog["main"] = "work"
        doc = self.doc
        a = doc["graphs"]["apply_plan"]
        a["nodes"]["apply"]["needs"] = ["Judge"]
        wrapper = copy.deepcopy(doc["graphs"]["harness"])
        wrapper["in"] = a["in"]
        wrapper["nodes"]["bind"].update(ref="apply_plan", handler="ask_policy")
        doc["graphs"]["wrapper"] = wrapper
        doc["main"] = "wrapper"
        r = self.store.start(doc, [prog,SAMPLE], {})
        self.assertEqual(r["state"]["pending"]["op"], "Human")
        r = self.store.resume(r["id"], r["state"]["pending"]["step"], "Split")
        self.assertEqual(self.store.replay(r["id"])["value"]["tag"], "accepted")

    def test_dynamic_invalid_plan(self):
        prog = example()
        del prog["graphs"]["work"]["nodes"]["review"]["edges"]["ok"]
        self.doc["main"] = "apply_plan"
        r = self.store.start(self.doc,[prog,SAMPLE],{})
        self.assertEqual(r["state"]["status"], "error")
        self.assertFalse(r["state"]["events"])

    def test_optional_adapters(self):
        with patch("harness_studio.adapters.post", return_value={"choices":[{"message":{"content":"raw"}}]}) as post:
            self.assertEqual(dispatch("Model","ctx","rid",{"model":"local","skill":"my skill"}),"raw")
            self.assertIn("my skill",post.call_args.args[1]["messages"][0]["content"])
        with patch("harness_studio.adapters.post", return_value={"results":[{"text":"prior"}]}) as post:
            self.assertIn("prior", dispatch("Recall",SAMPLE,"rid",{}))
            dispatch("Retain",{"tag":"stopped","value":"test"},"rid",{})
            self.assertEqual(post.call_args.args[1]["items"][0]["document_id"],"rid")

    def test_failed_adapter_retry_reuses_request_id(self):
        ids=[]
        def adapter(op, value, rid, settings):
            ids.append(rid)
            if len(ids)==1:
                raise OSError("offline")
            return '{"decision":"Split"}'
        self.store = Store(self.path, adapter)
        r = self.run_policy("model_policy")
        self.assertEqual(r["state"]["status"],"error")
        r = self.store.retry(r["id"], r["state"]["pending"]["step"])
        self.assertEqual(ids[0],ids[1])
        self.assertEqual(self.store.replay(r["id"])["value"]["tag"],"accepted")

    @unittest.skipUnless(os.getenv("TEST_LEAN"), "set TEST_LEAN=1 for Lean 4")
    def test_real_lean(self):
        self.doc["graphs"]["work"]["nodes"]["check"].update(op="Perform",ref="Lean")
        r = self.run_policy("fixed_policy")
        self.assertEqual([e["answer"]["tag"] for e in r["state"]["events"]],["invalid","ok"])
        self.assertEqual(self.store.replay(r["id"])["value"]["tag"],"accepted")


if __name__ == "__main__":
    unittest.main()
