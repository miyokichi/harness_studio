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
from harness_studio.agent.workspace import Workspace
from harness_studio.app import node_script
from harness_studio.components import COMPONENTS
from harness_studio.domain import OPS, SAMPLE, SKILL, fits
from harness_studio.examples import component, example, graph, model_policies, node, service, upgrade_layout_graphs
from harness_studio.execution_views import conversation_attachment
from harness_studio.graph_designer import compile_draft
from harness_studio.kernel import Error
from harness_studio.python_nodes import compile_script, editable_script, run_script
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

    def test_domain_outputs_connect_to_basic_inputs(self):
        flow = graph("Checked", "Text",
                     choose=node("Apply", "fixed", next="end"), end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}
        checked = self.run_policy("fixed_policy")["state"]["value"]["value"]
        self.assertEqual(self.store.start(doc, checked, {})["state"]["value"], "Split")
        flow["in"] = "JSON"
        with self.assertRaises(Error):
            KERNEL.validate(doc)

        for original in ("ToolArguments", "JSON"):
            flow = graph(original, "JSON", request=dict(node("Apply", "@tool_request", next="end"), tool="read_file"),
                         end=node("Return"))
            run = self.store.start({"main": "main", "graphs": {"main": flow}}, {"path": "note.txt"}, {})
            self.assertEqual(run["state"]["value"], {"name": "read_file", "arguments": {"path": "note.txt"}})
        self.assertFalse(KERNEL.connects("JSON", "ToolRequest"))
        self.assertFalse(KERNEL.connects("Text", "Decision"))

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

    def test_editable_registration_scripts_run_with_current_parameters(self):
        for _, _, function in OPS.values():
            compile_script(editable_script(function))
        for item in COMPONENTS.values():
            compile_script(editable_script(item.run, component=True, branching="next" not in item.outputs))
        self.assertEqual(run_script(editable_script(OPS["route"][2]), [SAMPLE, "Split"])["value"]["tag"], "split")

        prompt = component("PromptTemplate", settings={"system": "カードの設定"}, next="end")
        prompt["parameter_bindings"] = {"template": ["template"]}
        script = editable_script(COMPONENTS["PromptTemplate"].run, component=True)
        prompt["python"] = script.replace("text = format_text(", 'text = "編集後 " + format_text(')
        flow = graph("JSON", "Message", prompt=prompt, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}
        result = self.store.start(doc, {"template": "接続 {name}", "name": "Aya"}, {})["state"]
        self.assertEqual(result["status"], "done", result.get("error"))
        self.assertEqual((result["value"]["text"], result["value"]["system"]), ("編集後 接続 Aya", "カードの設定"))
        branch = editable_script(COMPONENTS["IfElse"].run, component=True, branching=True)
        settings = {"input_type": "Text", "match": "本文"}
        answer = run_script(branch, "本文", component={"component": "IfElse", "settings": settings})
        self.assertEqual(answer["value"], {"port": "true_result", "value": "本文"})

        legacy = 'def run(value):\n    return {"text": component_settings(value)["template"]}\n'
        answer = run_script(legacy, {"template": "保存済み"},
                            component={"component": "PromptTemplate", "parameter_bindings": {"template": ["template"]}})
        self.assertEqual(answer["value"], {"text": "保存済み"})

    def test_component_reads_connected_parameters_and_restores_manual_values(self):
        prompt = dict(component("PromptTemplate", settings={"template": "手入力 {name}", "system": "manual"},
                                next="end"),
                      parameter_bindings={"template": ["options", "prompt"], "system": ["options", "system"]})
        flow = graph("JSON", "Message", previous=component("DataOperations", settings={"keys": ["options", "name"]},
                                                        next="prompt"),
                     prompt=prompt, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}
        value = {"name": "Aya", "options": {"prompt": "接続 {name}", "system": {"text": "from upstream"}}}
        run = self.store.start(doc, value, {})
        self.assertEqual(run["state"]["value"]["text"], "接続 Aya")
        self.assertEqual(run["state"]["value"]["system"], "from upstream")
        self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])

        broken = self.store.start(doc, {"name": "Aya", "options": {}}, {})
        self.assertIn("options.prompt", broken["state"]["error"])
        del prompt["parameter_bindings"]
        self.assertEqual(self.store.start(doc, value, {})["state"]["value"]["text"], "手入力 Aya")

    def test_prompt_template_can_send_plain_text_directly_to_llm(self):
        flow = compile_draft({"title": "要約", "in": "Text", "out": "Text", "entry": "prompt", "nodes": [
            {"id": "prompt", "card": "PromptTemplate", "settings": {"input_type": "Text", "template": "要約: {input}"},
             "edges": {"next": "llm"}},
            {"id": "llm", "card": "LLM", "edges": {"next": "end"}},
            {"id": "end", "card": "Return"},
        ]})
        doc = {"main": "main", "graphs": {"main": flow}}
        run = self.store.start(doc, "議事録", {})
        self.assertEqual(run["state"]["value"], "LLM デモ: 要約: 議事録")

    def test_text_cards_use_manual_or_connected_text(self):
        entry = component("TextInput", next="output")
        output = component("TextOutput", next="end")
        flow = graph("Text", "Text", entry=entry, output=output, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}

        self.assertEqual(self.store.start(doc, "渡された値", {})["state"]["value"], "渡された値")
        entry["settings"]["text"] = "カードの入力\n2行目"
        self.assertEqual(self.store.start(doc, "", {})["state"]["value"], "カードの入力\n2行目")
        output["settings"]["text"] = "カードの出力"
        self.assertEqual(self.store.start(doc, "", {})["state"]["value"], "カードの出力")
        output["parameter_bindings"] = {"text": []}
        self.assertEqual(self.store.start(doc, "", {})["state"]["value"], "カードの入力\n2行目")

    def test_chat_output_accepts_plain_text_and_message_outputs(self):
        output = component("ChatOutput", settings={"output_type": "Text"}, next="end")
        flow = graph("Text", "Text", output=output, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}
        self.assertEqual(self.store.start(doc, "本文", {})["state"]["value"], "本文")

        for upstream_type in ("Text", "Message"):
            flow["entry"] = "previous"
            flow["nodes"]["previous"] = component(
                "TypeConvert", settings={"input_type": "Text", "output_type": upstream_type}, next="output"
            )
            self.assertEqual(self.store.start(doc, "本文", {})["state"]["value"], "本文")

        output["settings"] = {}
        flow["out"] = "Message"
        self.assertEqual(self.store.start(doc, "本文", {})["state"]["value"], {"text": "本文", "role": "assistant"})
        flow["nodes"]["previous"]["settings"]["output_type"] = "Text"
        output["python"] = "def run(value):\n    return continue_with(value + '!')\n"
        self.assertEqual(self.store.start(doc, "本文", {})["state"]["value"], {"text": "本文!", "role": "assistant"})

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

    def test_studio_and_agent_cards_without_external_package(self):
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
        chat = api("init")
        assert chat["project"] == 2 and chat["projects"] == {"2": "little-agent"}
        harness = api("init?project=1")
        assert harness["project"] == 1 and harness["projects"]["1"] == "PPT レイアウト"
        run = api("start?project=1", {"doc": harness["doc"], "input": harness["sample"], "settings": {}})
        assert run["state"]["value"]["tag"] == "accepted", run["state"]
        assert api("replay", {"id": run["id"]})["value"] == run["state"]["value"]
        assert chat["doc"]["graphs"]["chat"]["view"]["kind"] == "conversation"
        chat["doc"]["agent"]["instructions"] = "Updated instructions"
        chat["doc"]["graphs"]["chat"].pop("view")
        assert api("save?project=2", {"doc": chat["doc"]}) == {"ok": True}
        saved = api("init?project=2")["doc"]
        assert saved["graphs"]["chat"]["view"]["kind"] == "conversation"
        assert api("check?project=2", {"doc": saved}) == {"ok": True}
        assert api("export-graph", {"doc": saved})["agent"]["instructions"] == "Updated instructions"
        agent_run = api("start?project=2", {"doc": saved, "interaction": {"message": "list workspace"},
                                           "settings": {"chat_model": "demo"}})
        assert agent_run["state"]["status"] == "done", agent_run["state"]
        assert "meeting.md" in agent_run["conversation"]["reply"]
        assert any(event["op"] == "AgentRunTool" for event in agent_run["state"]["events"])
        assert api("replay", {"id": agent_run["id"]})["value"] == agent_run["state"]["value"]
        registered = {tool["name"] for group in api("tool-library") for tool in group["tools"]}
        assert {"create_skill", "update_workspace_memory"} <= registered

        proposal = {"title": "確認フロー", "in": "Text", "out": "Text", "entry": "branch", "nodes": [
            {"id": "branch", "card": "IfElse", "settings": {"operator": "contains", "match": "要確認"},
             "edges": {"true_result": "ask", "false_result": "end"}},
            {"id": "ask", "card": "Question", "edges": {"next": "wait"}},
            {"id": "wait", "card": "HumanInput", "edges": {"next": "end"}},
            {"id": "end", "card": "Return"},
        ]}
        incomplete = dict(proposal, nodes=[dict(proposal["nodes"][0], edges={"true_result": "ask"}), *proposal["nodes"][1:]])
        revised = dict(proposal, nodes=[proposal["nodes"][0],
            dict(proposal["nodes"][1], settings={"actions": ["承認", "差し戻し"]}), *proposal["nodes"][2:]])
        messages = [{"role": "user", "content": "要確認なら人に確認するグラフを作って"}]
        prior_runs = api("runs")
        with patch("harness_studio.agent.runtime.studio_model_client") as model_factory:
            complete = model_factory.return_value.complete
            complete.side_effect = [{"content": json.dumps({"message": label, "draft": draft})} for label, draft in
                [("不足のある案", incomplete), ("確認フローを作成", proposal), ("確認の選択肢を変更", revised)]]
            draft = api("design-graph?project=2", {"messages": messages})
            assert complete.call_count == 2, complete.call_args_list
            assert "出力端子の配線" in complete.call_args.args[1][-1].content
            assert complete.call_args.args[2].names() == []
            messages += [{"role": "assistant", "content": draft["message"]},
                         {"role": "user", "content": "確認の選択肢を承認と差し戻しにして"}]
            updated = api("design-graph?project=2", {"messages": messages, "draft": draft["draft"]})
            assert json.loads(complete.call_args.args[1][-1].content)["current_draft"] == proposal
        assert api("runs") == prior_runs and api("init?project=2")["doc"] == saved
        designed = {"main": "generated", "graphs": {"generated": updated["graph"]}}
        assert api("check?project=2", {"doc": designed}) == {"ok": True}
        for text, status in (("通常の依頼", "done"), ("要確認の依頼", "waiting")):
            designed_run = api("start?project=2", {"doc": designed, "input": text, "settings": {}})
            state = designed_run["state"]
            assert state["status"] == status, state
        assert state["pending"]["input"]["actions"] == ["承認", "差し戻し"]
        resumed = api("resume", {"id": designed_run["id"], "step": state["pending"]["step"], "answer": "承認"})
        assert resumed["state"]["value"] == "承認"

        original = designed["graphs"]["generated"]
        original["nodes"]["n1"]["python"] = "def run(value):\\n    return continue_with(value)\\n"
        edit_messages = [{"role": "user", "content": "もう一方の分岐でも確認して"}]
        first_edit = {"nodes": [{"id": "n1", "edges": {"false_result": "confirm"}},
                                {"id": "confirm", "card": "Question", "edges": {"next": "n3"}}]}
        followup_edit = {"title": "共通の確認", "nodes": [
            {"id": "n1", "edges": {"true_result": "ai_1"}},
            {"id": "ai_1", "settings": {"actions": ["承認", "停止"]}},
            {"id": "n2", "remove": True},
        ]}
        with patch("harness_studio.agent.runtime.studio_model_client") as model_factory:
            complete = model_factory.return_value.complete
            complete.side_effect = [{"content": json.dumps({"message": "変更案", "draft": edit})}
                                    for edit in (first_edit, followup_edit)]
            edit = api("design-graph?project=2", {"program": designed, "messages": edit_messages})
            context = json.loads(complete.call_args.args[1][-1].content)["current_graph"]
            assert context["nodes"]["n1"]["has_python"] and "python" not in context["nodes"]["n1"]
            assert edit["changes"]["added"] == ["ai_1"] and edit["changes"]["changed"] == ["n1"]
            edit_messages += [{"role": "assistant", "content": edit["message"]},
                              {"role": "user", "content": "確認カードを共通にして選択肢を変更して"}]
            edited = api("design-graph?project=2", {"program": designed, "messages": edit_messages, "draft": edit["draft"]})
        assert edited["changes"] == {"added": ["ai_1"], "changed": ["n1"], "removed": ["n2"], "title": True, "entry": False}
        edited_graph = edited["graph"]
        assert edited_graph["nodes"]["n1"]["edges"] == {"true_result": "ai_1", "false_result": "ai_1"}
        assert edited_graph["nodes"]["n1"]["xy"] == original["nodes"]["n1"]["xy"]
        assert edited_graph["nodes"]["n1"]["python"] == original["nodes"]["n1"]["python"]
        assert edited_graph["nodes"]["n3"] == original["nodes"]["n3"]
        assert set(edited["positions"]) == set(edited_graph["nodes"])
        assert api("check?project=2", {"doc": {"main": "generated", "graphs": {"generated": edited_graph}}}) == {"ok": True}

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

        assert api("projects/delete", {"project": two}) == {"project": 2}
        server.store = Store(server.store.path, server.workspace.effect)
        loaded = api(f"init?project={two}")
        assert loaded["project"] == 2 and str(two) not in loaded["projects"]
        assert api(f"init?project={one}")["doc"] == first["doc"]
        for path, payload in (
            ("projects/delete", {}),
            ("projects/delete", {"project": two}),
            (f"save?project={two}", {"doc": second["doc"]}),
            (f"start?project={two}", {"doc": second["doc"], "input": "sample", "settings": {}}),
        ):
            try:
                api(path, payload)
            except HTTPError as error:
                assert error.code == 400
            else:
                raise AssertionError(f"Accepted an unavailable project at {path}")

        assert api("projects/delete", {"project": 1}) == {"project": 2}
        assert api("init?project=1")["project"] == 2
        assert api("projects/delete", {"project": 2}) == {"project": one}
        assert api("init")["project"] == one
        archived = api("run/" + turn["id"])
        assert archived["project"] == 2 and not archived["project_available"]
        assert archived["conversation"]["reply"] == "Split"
        assert api("replay", {"id": agent_run["id"]})["value"] == agent_run["state"]["value"]
        assert api("projects/delete", {"project": one}) == {"project": None}
        empty = api("init")
        assert empty["doc"] is None and empty["project"] is None and not empty["projects"]
        new = api("projects", {"title": "Fresh design"})["project"]
        assert new > two
        assert api("init")["projects"] == {str(new): "Fresh design"}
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
        self.assertEqual(good["state"]["events"][0]["op"], "LanguageModel")
        self.assertEqual(good["state"]["value"]["tag"], "accepted")
        self.assertEqual(self.run_policy("model_policy")["state"]["value"]["tag"], "stopped")

    def test_if_else_and_structured_output_route_typed_values(self):
        doc = {"main": "main", "graphs": {
            "main": graph("JSON", "Text",
                prompt=component("PromptTemplate", settings={"template": "{payload}"}, next="contains"),
                contains=component("IfElse", settings={"input_type": "Message", "operator": "contains", "match": "NAME"},
                                   true_result="structured", false_result="text"),
                structured=component("StructuredOutput", settings={"schema": {"required": ["name"]}},
                                     valid="parser", invalid="text"),
                parser=component("Parser", settings={"template": "name={name}"}, next="text"),
                text=component("TextOutput", next="end"), end=node("Return"))}}
        for payload, expected in [({"name": "Studio"}, "name=Studio"), ({"other": 2}, '{"other": 2}'),
                                  ("not valid JSON (name)", "not valid JSON (name)")]:
            with self.subTest(payload=payload):
                run = self.store.start(doc, {"payload": payload}, {})
                self.assertEqual((run["state"]["status"], run["state"]["value"]), ("done", expected))

    def test_loop_collects_transformed_rows_in_order(self):
        doc = {"main": "main", "graphs": {
            "main": graph("Text", "Table",
                table=component("TypeConvert", settings={"input_type": "Text", "output_type": "Table"}, next="start"),
                start=component("LoopStart", next="loop"), loop=component("Loop", item="row", done="end"),
                row=dict(node("Apply", "transform", next="collect"), keep=True),
                collect=component("LoopCollect", next="loop"), end=node("Return")),
            "transform": graph("LoopItem", "JSON",
                value=component("LoopValue", next="select"),
                select=component("DataOperations", settings={"keys": ["id"]}, next="end"), end=node("Return"))}}
        for raw, expected in [('[]', []), ('[{"id":2,"other":0},{"id":1}]', [{"id": 2}, {"id": 1}])]:
            with self.subTest(raw=raw):
                run = self.store.start(doc, raw, {})
                self.assertEqual(self.store.replay(run["id"])["value"], expected)

    def test_configured_human_input_replays_selected_action(self):
        doc = {"main": "main", "graphs": {"main": graph("Text", "Text",
            text=component("TextInput", next="question"),
            question=component("Question", settings={"actions": ["続ける", "中断"]}, next="ask"),
            ask=node("Perform", "HumanInput", next="end"), end=node("Return"))}}
        run = self.store.start(doc, "作業を続けますか？", {})
        pending = run["state"]["pending"]
        self.assertEqual(pending["op"], "HumanInput")
        with self.assertRaises(Error):
            self.store.resume(run["id"], pending["step"], "Split")
        finished = Store(self.path).resume(run["id"], pending["step"], "続ける")
        self.assertEqual(finished["state"]["value"], "続ける")
        self.assertEqual(self.store.replay(run["id"])["value"], "続ける")

    def test_confirmation_card_uses_settings_and_can_resume_after_restart(self):
        ask = component("HumanConfirmation", settings={"actions": ["実行", "中断"]}, next="end")
        doc = {"main": "main", "graphs": {"main": graph("Text", "Text", ask=ask, end=node("Return"))}}
        for script in (None, editable_script(COMPONENTS["HumanConfirmation"].run, component=True, request=True)):
            with self.subTest(script=bool(script)):
                if script:
                    ask["python"] = script.replace("return request(operation(value, settings))",
                                                   'return request(dict(operation(value, settings), text="要確認 " + settings["text"]))')
                    ask["settings"]["text"] = "手入力"
                    ask["parameter_bindings"] = {"text": []}
                run = self.store.start(doc, "続けますか？", {})
                pending = run["state"]["pending"]
                self.assertEqual(pending["op"], "HumanInput")
                expected_text = "要確認 続けますか？" if script else "続けますか？"
                self.assertEqual(pending["input"], {"text": expected_text, "actions": ["実行", "中断"]})
                restarted = Store(self.path)
                with self.assertRaises(Error):
                    restarted.resume(run["id"], pending["step"], "別の回答")
                result = restarted.resume(run["id"], pending["step"], "実行")
                self.assertEqual(result["state"]["value"], "実行")
                replay = restarted.replay(run["id"])
                self.assertEqual((replay["value"], replay["events"]), ("実行", 2 if script else 1))

    def test_python_request_runs_the_cards_declared_effect(self):
        llm = component("LLM", next="end")
        llm["python"] = 'def run(value, settings):\n    return request(value.upper())\n'
        doc = {"main": "main", "graphs": {"main": graph("Text", "Text", llm=llm, end=node("Return"))}}
        with self.assertRaisesRegex(Error, "未処理の要求: LLM"):
            KERNEL.validate(doc, permitted=())
        adapter = Mock(return_value="模型の応答")
        store = Store(self.path, adapter)
        run = store.start(doc, "hello", {})
        self.assertEqual(run["state"]["value"], "模型の応答")
        self.assertEqual(adapter.call_args.args[:2], ("LLM", "HELLO"))
        self.assertEqual(store.replay(run["id"])["value"], "模型の応答")
        self.assertEqual(adapter.call_count, 1)

        llm["python"] = 'def run(value, settings):\n    return request({"untyped": value})\n'
        invalid = store.start(doc, "hello", {})
        self.assertIn("LLM の要求には Text 型", invalid["state"]["error"])
        self.assertEqual(adapter.call_count, 1)

    def test_editable_file_request_uses_configured_field_and_records_the_read(self):
        (self.path.parent / "memo.txt").write_text("本文", encoding="utf-8")
        source = node_script("request", "ReadFileText", fields=True).replace("return path", "return path.strip()")
        reader = dict(node("Perform", "ReadFileText", next="end"), python=source,
                      fields={"type": "Turn", "from": "file", "to": "attachment"})
        flow = graph("Turn", "Turn", reader=reader, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": flow}}
        value = {"message": "メモを読む", "file": " memo.txt ", "history": []}
        store = Store(self.path, Workspace(self.path.parent).effect)
        run = store.start(doc, value, {"workspace": self.tmp.name})
        self.assertEqual(run["state"]["value"], {**value, "attachment": "本文"})
        self.assertEqual([event["op"] for event in run["state"]["events"]], ["@python", "ReadFileText"])
        self.assertEqual(conversation_attachment(run, value["file"]), "本文")
        (self.path.parent / "memo.txt").write_text("変更後", encoding="utf-8")
        self.assertEqual(store.replay(run["id"])["value"]["attachment"], "本文")

    def test_field_cards_compose_with_a_file_reader(self):
        (self.path.parent / "memo.txt").write_text("本文", encoding="utf-8")
        read = graph("Turn", "Text",
                     path=component("GetField", settings={"path": ["file"], "output_type": "Text"}, next="read"),
                     read=component("ReadFileText", next="end"), end=node("Return"))
        join = component("SetField", settings={"path": ["input"], "field": "attachment", "output_type": "Turn"},
                         next="end")
        join["parameter_bindings"] = {"value": ["result"]}
        main = graph("Turn", "Turn",
                     read=dict(node("Apply", "read", next="join"), save_as={"input": "input", "result": "result"}),
                     join=join, end=node("Return"))
        doc = {"main": "main", "graphs": {"main": main, "read": read}}
        value = {"message": "メモを読む", "file": "memo.txt", "history": []}
        run = Store(self.path, Workspace(self.path.parent).effect).start(doc, value, {"workspace": self.tmp.name})
        self.assertEqual(run["state"]["value"], {**value, "attachment": "本文"})
        self.assertEqual([event["op"] for event in run["state"]["events"]], ["@python"])

    def test_set_field_can_merge_a_record_from_the_input(self):
        patch = component("SetField", settings={"path": ["original"], "merge": True}, next="end")
        patch["parameter_bindings"] = {"value": ["updates"]}
        doc = {"main": "main", "graphs": {"main": graph("JSON", "JSON", patch=patch, end=node("Return"))}}
        result = self.store.start(doc, {"original": {"first": 0, "keep": True}, "updates": {"first": 1, "second": 2}}, {})
        self.assertEqual(result["state"]["value"], {"first": 1, "second": 2, "keep": True})

    def test_direct_service_does_not_use_a_legacy_handler(self):
        llm = dict(service("LLM", next="end"), python="def prepare(value):\n    return value.upper()\n")
        doc = {"main": "main", "graphs": {
            "main": graph("Text", "Text",
                          call=dict(node("Handle", "body", next="end"), effect="LLM", handler="fallback"),
                          end=node("Return")),
            "body": graph("Text", "Text", llm=llm, end=node("Return")),
            "fallback": graph("Text", "Text", end=node("Return")),
        }}
        with self.assertRaisesRegex(Error, "未処理の要求: LLM"):
            KERNEL.validate(doc, permitted=())
        adapter = Mock(return_value="模型の応答")
        store = Store(self.path, adapter)
        run = store.start(doc, "hello", {})
        self.assertEqual(run["state"]["value"], "模型の応答")
        self.assertEqual(adapter.call_args.args[:2], ("LLM", "HELLO"))

    def test_each_row_can_resume_and_replay_in_order(self):
        doc = {"main": "loop", "graphs": {
            "loop": graph("Table", "Table", rows=node("ForEach", "row", next="end"), end=node("Return")),
            "row": graph("JSON", "JSON", prompt=component("PromptTemplate", settings={"template": "{name}"}, next="question"),
                question=component("Question", settings={"actions": ["ok"]}, next="answer"),
                answer=dict(node("Perform", "HumanInput", next="end"), save_as={"input": "question", "result": "reply"}),
                end=node("Return"))}}
        self.assertEqual(self.store.start(doc, [], {})["state"]["value"], [])
        run = self.store.start(doc, [{"name": "A"}, {"name": "B"}], {})
        for name in ("A", "B"):
            pending = run["state"]["pending"]
            self.assertEqual(pending["input"]["text"], name)
            run = Store(self.path).resume(run["id"], pending["step"], "ok")
        rows = self.store.replay(run["id"])["value"]
        self.assertEqual([(r["question"]["text"], r["reply"]) for r in rows], [("A", "ok"), ("B", "ok")])

    def test_each_row_can_run_a_python_function_with_card_settings(self):
        rows = dict(node("ForEach", next="end"),
                    row_python='def run(row, settings):\n    return dict(row, total=row["price"] * settings["factor"])\n',
                    row_settings={"factor": 2})
        doc = {"main": "loop", "graphs": {
            "loop": graph("Table", "Table", rows=rows, end=node("Return"))}}
        empty = self.store.start(doc, [], {})["state"]
        self.assertEqual((empty["value"], empty["events"]), ([], []))

        values = [{"price": 7}, {"price": 3}]
        run = self.store.start(doc, values, {})
        expected = [{"price": 7, "total": 14}, {"price": 3, "total": 6}]
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertEqual(run["state"]["value"], expected)
        self.assertEqual([(e["graph"], e["node"], e["input"]) for e in run["state"]["events"]],
                         [("loop", "rows", row) for row in values])
        with patch.object(KERNEL, "run_python", side_effect=AssertionError("Executed during replay")):
            self.assertEqual(Store(self.path).replay(run["id"])["value"], expected)

    def test_python_row_code_is_validated_and_prohibited_in_input_plans(self):
        rows = dict(node("ForEach", next="end"),
                    row_python='def run(row, settings):\n    return row["price"]\n')
        doc = {"main": "loop", "graphs": {
            "loop": graph("Table", "Table", rows=rows, end=node("Return"))}}
        with self.assertRaisesRegex(Error, "データとして受け取った手順"):
            KERNEL.validate(doc, allow_python=False)
        with self.assertRaisesRegex(Error, "JSON オブジェクト"):
            rows["row_settings"] = []
            KERNEL.validate(doc)
        rows.pop("row_settings")
        run = self.store.start(doc, [{"price": 7}], {})
        self.assertIn("JSON 型の値", run["state"]["error"])

    def test_upgrade_layout_graphs_preserves_custom_instructions(self):
        self.doc["graphs"].update(model_policies(components=False))
        legacy = self.doc["graphs"]["model_policy"]["nodes"]["parse"]
        legacy["python"] = "def run(value):\n    return continue_with(value)\n"
        upgrade_layout_graphs(self.doc)
        self.assertEqual(self.doc["graphs"]["fallback_policy"]["nodes"]["parse"]["component"], "StructuredOutput")
        self.assertIs(self.doc["graphs"]["model_policy"]["nodes"]["parse"], legacy)
        KERNEL.validate(self.doc)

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
                del graph["check"]["edges"]["ok"]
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
        del prog["graphs"]["work"]["nodes"]["check"]["edges"]["ok"]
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

    def test_language_model_can_read_responses_api(self):
        with patch.dict(os.environ, LLM_API="responses"), patch("harness_studio.adapters.post") as post:
            post.return_value = {"status": "completed", "output": [
                {"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": "reply"}]}]}
            value = {"text": "question", "history": [{"role": "assistant", "content": "earlier"}]}
            self.assertEqual(dispatch("LanguageModel", value, "rid", {"model": "local"}),
                             {"text": "reply", "role": "assistant"})
            url, payload, _ = post.call_args.args
            self.assertTrue(url.endswith("/responses"))
            self.assertEqual([row["content"] for row in payload["input"]], ["earlier", "question"])

    def test_failed_adapter_retry_reuses_request_id(self):
        ids=[]
        def adapter(op, value, rid, settings):
            ids.append(rid)
            if len(ids)==1:
                raise OSError("offline")
            return {"text": '{"decision":"Split"}'}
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
