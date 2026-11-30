import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from harness_studio.adapters import dispatch
from harness_studio.domain import SAMPLE, SKILL, fits
from harness_studio.examples import example, node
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
