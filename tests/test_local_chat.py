import json
import os
from pathlib import Path
from shutil import which
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

from harness_studio.examples import chain, node
from harness_studio.app import App
from harness_studio.chat_graph import chat_graph, open_chat_graph, tool_nodes
from harness_studio.execution_views import TURN_VIEW, conversation_input, run_conversation
from harness_studio.local_chat import Workspace
from harness_studio.model_config import LLM_ENV_NAMES, load_llm_env, model_config
from harness_studio.store import Store
from little_agent.agent import Agent
from little_agent.a2a.client import A2AClient
from little_agent.config import AgentConfig
from little_agent.graph import ChatGraph
from little_agent.mcp.client import McpClient
from little_agent.mcp.manager import shutdown_shared
from little_agent.mcp.transport import HttpTransport
from little_agent.session import ChatSession
from little_agent.skills.loader import SkillLoader
from little_agent.tools import ListDirTool, ToolRegistry, ToolResult, default_tools


class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "work"
        self.root.mkdir()
        self.workspace = Workspace(self.root)
        self.store = Store(Path(tmp.name) / "test.db", self.workspace.effect)
        self.settings = {"workspace": str(self.workspace.root), "chat_model": "demo"}
        (self.root / "メモ.md").write_text("決定：ローカル実行", encoding="utf-8")

    def run_chat(self, path, history=None):
        return self.store.start(chat_graph(), {"message":"内容を確認", "file":path, "history":history or []}, self.settings)

    def test_offline_record_and_replay(self):
        run = self.run_chat("メモ.md")
        self.assertEqual(run["state"]["value"], "決定：ローカル実行")
        (self.root / "メモ.md").unlink()
        self.assertEqual(self.store.replay(run["id"])["value"], "決定：ローカル実行")

    def test_edit_legacy_wiring_and_replay(self):
        legacy = chain("Turn", "Text", ("Perform", "ReadAttachment"), ("Perform", "LittleAgent"))
        legacy["nodes"]["n1"]["xy"] = [10, 20]
        doc = open_chat_graph({"main": "mine", "graphs": {"mine": legacy, "little_agent": chain("Text", "Text")}})
        call = legacy["nodes"]["n1"]
        self.assertEqual(call, dict(node("Apply", "little_agent_2", next="n2"), xy=[10, 20]))
        nodes = doc["graphs"][call["ref"]]["nodes"]
        nodes["reply"]["edges"]["tools"] = "decline"
        nodes["decline"] = node("Apply", "decline_tools", next="end")
        run = self.store.start(doc, {"message": "一覧"}, self.settings)
        self.assertIn("実行せず終了", run["state"]["value"])
        self.assertEqual([e["op"] for e in run["state"]["events"]],
                         ["ReadAttachment", "AgentSkills", "AgentRecall", "AgentPrepare", "AgentModel"])
        self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])

    def test_profile_and_multi_tool_limit(self):
        doc = chat_graph()
        doc["agent"].update(instructions="回答は箇条書きで。", tools=["read_file"], max_steps=1)
        calls = [{"id": "r1", "name": "list_dir", "arguments": {}},
                 {"id": "r2", "name": "read_file", "arguments": {"path": "メモ.md"}}]
        def model_step(model, messages, tools):
            self.assertIn("回答は箇条書きで。", messages[0].content)
            self.assertEqual(tools.names(), ["read_file"])
            return {"tool_calls": calls}
        with patch("little_agent.llm.LocalRuleClient.complete", side_effect=model_step):
            run = self.store.start(doc, {"message": "一覧"}, self.settings)
        events = run["state"]["events"]
        tool_events = [e for e in events if e["op"] == "AgentTool"]
        self.assertEqual([e["op"] for e in events if e["op"] in ("AgentToolGate", "AgentTool")],
                         ["AgentToolGate", "AgentTool"] * 2)
        self.assertIn("Unknown tool", tool_events[0]["answer"]["value"]["messages"][-1]["content"])
        self.assertEqual(tool_events[1]["input"]["calls"], calls[1:])
        self.assertEqual(run["state"]["value"], "Stopped after 1 tool step(s).")
        self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])
        for invalid in ({"tools": [1]}, {"max_steps": 0}):
            with self.assertRaises(ValueError):
                self.store.start(dict(doc, agent=invalid), {"message": "一覧"}, self.settings)

    def test_text_llm_and_agent_call_selected_graphs_through_same_model_client(self):
        doc = dict(chat_graph(), main="ai_agent")
        doc["agent"].update(profile="default", tools=["list_dir"], skills=["sample"])
        doc["graphs"]["selected"] = dict(chain("Text", "Text", ("Perform", "LLM")), as_tool=True)
        doc["graphs"]["hidden"] = chain("Text", "Text", ("Perform", "LLM"))
        library = self.root / "skills"
        skill = library / "sample"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "# sample\n\n## When to use\nSample tasks.\n\n## Instructions\nPurpose of the sample skill.\n",
            encoding="utf-8",
        )
        replies = []

        def complete(model, messages, tools):
            replies.append(tools.names())
            if not tools.names():
                self.assertEqual([(m.role, m.content) for m in messages], [("user", "subgraph prompt")])
                return {"content": "subgraph result"}
            self.assertEqual(tools.names(), ["graph_selected", "list_dir"])
            self.assertIn("Purpose of the sample skill.", messages[0].content)
            if messages[-1].role == "user":
                return {"tool_calls": [
                    {"id": "native", "name": "list_dir", "arguments": {"path": "."}},
                    {"id": "good", "name": "graph_selected", "arguments": {"text": "subgraph prompt"}},
                    {"id": "bad", "name": "graph_selected", "arguments": {"text": 42}},
                    {"id": "disabled", "name": "graph_hidden", "arguments": {"text": "hidden"}},
                ]}
            outputs = {m.tool_call_id: m.content for m in messages if m.role == "tool"}
            self.assertIn("メモ.md", outputs["native"])
            self.assertEqual(outputs["good"], "subgraph result")
            self.assertIn("文字列の text", outputs["bad"])
            self.assertIn("Unknown tool", outputs["disabled"])
            return {"content": "final answer"}

        env = {"LITTLE_AGENT_SKILL_LIBRARY_DIR": str(library), "LITTLE_AGENT_REQUIRE_CONFIRMATION": "false"}
        with patch.dict(os.environ, env), patch("little_agent.llm.OpenAICompatibleChatClient.complete", side_effect=complete):
            run = self.store.start(doc, "sample task", dict(self.settings, chat_model="local"))
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertEqual(run["state"]["value"], "final answer")
        self.assertEqual(replies, [["graph_selected", "list_dir"], [], ["graph_selected", "list_dir"]])
        self.assertIn(["selected", "n0"], run["state"]["trace"])
        self.assertNotIn(["hidden", "n0"], run["state"]["trace"])
        self.assertEqual(self.store.replay(run["id"])["value"], "final answer")

    def test_agent_card_settings_are_local_in_studio_and_exported_graphs(self):
        doc = chat_graph()
        doc["agent"].update(instructions="Shared instructions", tools=["list_dir"], max_steps=2)
        doc["graphs"]["workspace_lookup"] = dict(chain("Text", "Text"), as_tool=True)
        flow = chain("Turn", "Text", ("Apply", "little_agent"), ("Apply", "ai_agent"))
        doc["graphs"]["workflow"] = flow
        doc["main"] = "workflow"
        flow["nodes"]["n0"]["agent_settings"] = {
            "instructions": "Card instructions", "max_steps": 1, "tools": ["read_file"],
        }
        seen = []

        def complete(model, messages, tools):
            seen.append((messages[0].content, tools.names()))
            if len(seen) == 1:
                return {"tool_calls": [
                    {"id": "read", "name": "read_file", "arguments": {"path": "メモ.md"}}
                ]}
            return {"content": "finished"}

        def assert_scopes():
            first, second = seen
            self.assertIn("Card instructions", first[0])
            self.assertNotIn("Shared instructions", first[0])
            self.assertEqual(first[1], ["read_file"])
            self.assertIn("Shared instructions", second[0])
            self.assertNotIn("Card instructions", second[0])
            self.assertEqual(second[1], ["graph_workspace_lookup", "list_dir"])

        with patch("little_agent.llm.LocalRuleClient.complete", side_effect=complete):
            run = self.store.start(doc, {"message": "test"}, self.settings)
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertEqual([event["answer"]["tag"] for event in run["state"]["events"] if event["op"] == "AgentTool"],
                         ["limit"])
        assert_scopes()
        self.assertEqual(self.store.replay(run["id"])["value"], "finished")

        seen.clear()
        agent = Agent(AgentConfig("test", self.root, False, None, ""), SkillLoader([]),
                      tools=default_tools(), llm=Mock(complete=Mock(side_effect=complete)),
                      stop=Mock(triggered=False))
        self.assertEqual(ChatGraph(doc).run(agent, "test").text, "finished")
        assert_scopes()
        flow["nodes"]["n0"]["agent_settings"]["max_steps"] = 0
        with self.assertRaisesRegex(ValueError, r"workflow/n0"):
            ChatGraph(doc)

    def test_agent_card_can_disable_shared_output_schema(self):
        doc = chat_graph()
        doc["agent"]["output_schema"] = {"type": "object"}
        doc["graphs"]["chat"]["nodes"]["agent"]["agent_settings"] = {"output_schema": None}
        answer = {"content": "plain text"}

        with patch("little_agent.llm.LocalRuleClient.complete", return_value=answer):
            run = self.store.start(doc, {"message": "test"}, self.settings)
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertEqual(run["state"]["value"], "plain text")

        agent = Agent(AgentConfig("test", self.root, False, None, ""), SkillLoader([]),
                      tools=default_tools(), llm=Mock(complete=Mock(return_value=answer)),
                      stop=Mock(triggered=False))
        self.assertEqual(ChatGraph(doc).run(agent, "test").text, "plain text")

    def test_agent_card_reads_its_instruction_from_the_preceding_node(self):
        doc = chat_graph()
        doc["agent"]["instructions"] = "shared default"
        flow = chain("Turn", "Text", ("Apply", "little_agent"), ("Apply", "ai_agent"))
        doc["graphs"]["workflow"] = flow
        doc["main"] = "workflow"
        flow["nodes"]["n1"]["parameter_bindings"] = {"instructions": []}
        seen = []

        def complete(model, messages, tools):
            seen.append(messages[0].content)
            return {"content": "previous response" if len(seen) == 1 else "finished"}

        with patch("little_agent.llm.LocalRuleClient.complete", side_effect=complete):
            run = self.store.start(doc, {"message": "test"}, self.settings)
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertIn("shared default", seen[0])
        self.assertIn("previous response", seen[1])
        self.assertNotIn("shared default", seen[1])
        self.assertEqual(run["state"]["value"], "finished")

    def test_dotenv_model_connection_and_card_prompt_and_model(self):
        from harness_studio.agent_runtime import studio_config, studio_model_client

        requests = []
        token = "test-project-model-key"

        class ModelEndpoint(BaseHTTPRequestHandler):
            def respond(self, payload):
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization"), None))
                self.respond({"data": [{"id": "selected-model"}, {"id": "another-model"}]})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), payload))
                self.respond({"choices": [{"message": {"content": "finished"}}]})

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), ModelEndpoint)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/v1"
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in LLM_ENV_NAMES:
            os.environ.pop(name, None)
        env_path = self.root / ".env"
        env_path.write_text(f'LLM_BASE_URL="{url}"\nLLM_MODEL=default-model\nLLM_API_KEY={token}\n', encoding="utf-8")
        load_llm_env(env_path)
        client = studio_model_client(studio_config(self.root), "local")
        self.assertEqual(client.list_models(), ["another-model", "selected-model"])

        doc = chat_graph()
        doc["agent"]["instructions"] = "legacy system instructions"
        node = doc["graphs"]["chat"]["nodes"]["agent"]
        node["agent_settings"] = {"prompt": "prompt from the card", "model": "selected-model"}
        settings = dict(self.settings, project=2)
        run = self.store.start(doc, {"message": "original message"}, settings)
        self.assertEqual(run["state"]["status"], "done", run["state"].get("error"))
        self.assertEqual(run["state"]["value"], "finished")
        self.assertNotIn(token, json.dumps(self.store.get(run["id"])))
        self.assertEqual(requests[0][:2], ("/v1/models", "Bearer " + token))
        path, auth, body = requests[1]
        self.assertEqual((path, auth, body["model"]), ("/v1/chat/completions", "Bearer " + token, "selected-model"))
        self.assertNotIn("legacy system instructions", body["messages"][0]["content"])
        self.assertEqual(body["messages"][-1], {"role": "user", "content": "prompt from the card"})

        node["parameter_bindings"] = {"prompt": ["message"]}
        self.assertEqual(self.store.start(doc, {"message": "connected prompt"}, settings)["state"]["value"], "finished")
        self.assertEqual(requests[-1][2]["messages"][-1]["content"], "connected prompt")

        workflow = chain("Turn", "Text", ("Apply", "little_agent"), ("Apply", "ai_agent"))
        workflow["nodes"]["n0"]["agent_settings"] = {"model": "selected-model"}
        workflow["nodes"]["n1"]["agent_settings"] = {"model": "another-model"}
        doc["main"] = "workflow"
        doc["graphs"]["workflow"] = workflow
        self.assertEqual(self.store.start(doc, {"message": "two agents"}, settings)["state"]["value"], "finished")
        self.assertEqual([request[2]["model"] for request in requests[-2:]], ["selected-model", "another-model"])

        workflow["nodes"]["n1"].pop("agent_settings")
        self.assertEqual(self.store.start(doc, {"message": "default model"}, settings)["state"]["value"], "finished")
        self.assertEqual(requests[-1][2]["model"], "default-model")

    def test_dotenv_preserves_environment_overrides_and_blank_key(self):
        with patch.dict(os.environ, clear=True):
            os.environ["LLM_MODEL"] = "environment-model"
            os.environ["OPENAI_API_KEY"] = "unrelated-key"
            path = self.root / ".env"
            path.write_text(
                'LLM_BASE_URL="http://127.0.0.1:8080/v1/" # URL\n'
                'LLM_MODEL="file model"\nLLM_API_KEY=\nexport LLM_API=responses\n',
                encoding="utf-8-sig",
            )
            load_llm_env(path)
            config = model_config()
            self.assertEqual(config.base_url, "http://127.0.0.1:8080/v1")
            self.assertEqual(config.model, "environment-model")
            self.assertEqual(config.api_key, "")
            self.assertEqual(config.api, "responses")

    def test_exported_graph_uses_active_profile_tools_and_confirmation(self):
        doc = chat_graph()
        doc["graphs"]["little_agent"]["nodes"]["prompt"]["settings"]["template"] = "調査対象は「{message}」です。"
        doc["graphs"]["little_agent"]["nodes"]["prompt"]["settings"]["system"] = "Tools={tools}; Skills={skills}"
        doc["agent"]["tools"] = []
        doc["agent"]["cli_tools"] = ["mcp__docs__search", "missing_tool"]
        file = self.root / "little-agent.graph.json"
        file.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        search = Mock(name="mcp_tool", spec=["name", "description", "parameters", "requires_confirmation", "run"])
        search.name = "mcp__docs__search"
        search.description = "Search the local test catalog."
        search.parameters = {}
        search.requires_confirmation = True
        search.run.return_value = ToolResult(True, "検索結果", ("data:image/png;base64,eA==",))
        mcp = Mock()
        mcp.tools.return_value = [search]
        mcp.refresh.return_value = False
        mcp.sections.return_value = []
        tools = ToolRegistry()
        tools.register(ListDirTool())
        llm = Mock()

        def complete(model, messages, allowed):
            self.assertEqual(allowed.names(), [search.name])
            self.assertTrue(messages[0].content.startswith("Tools="))
            self.assertIn("Skills=", messages[0].content)
            if messages[-1].role == "user" and isinstance(messages[-1].content, str):
                self.assertIn("調査対象は「資料を検索」です。", messages[-1].content)
                return {"tool_calls": [{"id": str(i), "name": name}
                                       for i, name in enumerate((search.name, "list_dir", "missing_tool"))]}
            self.assertIn("検索結果", messages[-4].content)
            self.assertIn("Unknown tool: list_dir", messages[-3].content)
            self.assertIn("Unknown tool: missing_tool", messages[-2].content)
            self.assertEqual(messages[-1].content[-1]["image_url"]["url"], "data:image/png;base64,eA==")
            return {"content": "検索しました"}

        llm.complete.side_effect = complete
        confirm = Mock(return_value=True)
        agent = Agent(AgentConfig("test", self.root, True, None, ""), SkillLoader([]),
                      tools=tools, llm=llm, confirm=confirm, stop=Mock(triggered=False), mcp=mcp)
        session = ChatSession(agent, graph=ChatGraph.load(file))
        self.assertEqual(session.send("資料を検索"), "検索しました")
        confirm.assert_called_once_with(search.name, {})
        search.run.assert_called_once()
        self.assertEqual([m.role for m in session.history], ["user", "assistant"])

    def test_export_never_replaces(self):
        self.workspace.save_answer("out/result.md", "回答")
        with self.assertRaises(ValueError):
            self.workspace.save_answer("out/result.md", "変更")
        self.assertEqual((self.root / "out/result.md").read_text(encoding="utf-8"), "回答")

    def test_exported_graph_executes_embedded_python(self):
        doc = chat_graph()
        doc["graphs"]["chat"]["nodes"]["command"]["python"] = (
            'def run(value):\n    return {"tag": "result", "value": value["message"].upper()}\n'
        )
        exported = self.root / "chat.json"
        exported.write_text(json.dumps(doc), encoding="utf-8")
        agent = Mock(config=AgentConfig("test", self.root, False, None, ""), logger=None, stop=Mock(triggered=False))
        self.assertEqual(ChatGraph.load(exported).run(agent, "worker").text, "WORKER")

    def test_workspace_boundaries(self):
        self.assertEqual(self.run_chat("../test.db")["state"]["status"], "error")
        with self.assertRaises(ValueError):
            self.workspace.save_answer("../elsewhere.txt", "x")

    def test_workspace_profile_loads_skill_tools_and_memory_and_validates_output(self):
        skill = self.root / "skills" / "sample"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("# Sample\n\n## Instructions\nFollow the sample rule.", encoding="utf-8")
        (skill / "echo.py").write_text('print(\'{"ok":true,"content":"skill result"}\')', encoding="utf-8")
        (skill / "tools.json").write_text(json.dumps({"tools": [{"name": "skill_echo", "description": "Sample",
            "script": "echo.py", "requires_confirmation": True}]}), encoding="utf-8")
        (self.root / "memory.md").write_text("Workspace fact.", encoding="utf-8")
        doc = chat_graph()
        doc["agent"].update(profile="default", profile_tools=True, memory=True, skills=["sample"], mcp_servers=[],
                            output_schema={"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}})

        def complete(model, messages, tools):
            self.assertIn("Follow the sample rule", messages[0].content)
            self.assertIn("Workspace fact", messages[0].content)
            self.assertIn("Required output format", messages[0].content)
            self.assertIn("skill_echo", tools.names())
            if messages[-1].role == "tool":
                self.assertIn("skill result", messages[-1].content)
                return {"content": '{"ok":true}'}
            return {"tool_calls": [{"name": "skill_echo", "arguments": {}}]}

        env = {"LITTLE_AGENT_SKILL_LIBRARY_DIR": str(skill.parent), "LITTLE_AGENT_AUTO_LEARNING": "false",
               "LITTLE_AGENT_REQUIRE_CONFIRMATION": "true", "LITTLE_AGENT_ENABLE_LOGGING": "false",
               "LITTLE_AGENT_GLOBAL_MEMORY_PATH": str(self.root / "global_memory.md"),
               "LITTLE_AGENT_GLOBAL_PROFILE_PATH": str(self.root / "global_profile.md")}
        with patch.dict(os.environ, env), patch("little_agent.llm.OpenAICompatibleChatClient.complete", side_effect=complete):
            run = self.store.start(doc, {"message": "sample"}, dict(self.settings, chat_model="local"))
            pending = run["state"]["pending"]
            self.assertEqual(pending["op"], "AgentApproveTool")
            self.assertEqual(pending["input"]["calls"][0]["name"], "skill_echo")
            restarted = Store(self.store.path, Workspace(self.root).effect)
            completed = restarted.resume(run["id"], pending["step"], "allow")
        self.assertEqual(json.loads(completed["state"]["value"]), {"ok": True})
        self.assertEqual(restarted.replay(run["id"])["value"], completed["state"]["value"])

    def test_direct_tool_denial_and_cancel_prevent_side_effects(self):
        doc = dict(chat_graph(), main="call_tool")
        doc["agent"].update(profile="default", profile_tools=True)
        request = {"name": "write_file", "arguments": {"path": "new.txt", "content": "ok"}}
        with patch.dict(os.environ, {"LITTLE_AGENT_REQUIRE_CONFIRMATION": "true"}):
            run = self.store.start(doc, request, self.settings)
            pending = run["state"]["pending"]
            self.assertEqual(pending["op"], "AgentApproveTool")
            denied = self.store.resume(run["id"], pending["step"], "deny")
            self.assertIn("Cancelled by user", denied["state"]["value"])
            self.assertFalse((self.root / "new.txt").exists())
            run = self.store.start(doc, request, self.settings)
            pending = run["state"]["pending"]
            self.assertEqual(self.store.cancel(run["id"])["state"]["status"], "cancelled")
            with self.assertRaises(ValueError):
                self.store.resume(run["id"], pending["step"], "allow")
            self.assertFalse((self.root / "new.txt").exists())
            run = self.store.start(doc, request, self.settings)
            allowed = self.store.resume(run["id"], run["state"]["pending"]["step"], "allow")
            self.assertEqual(allowed["state"]["status"], "done")
            self.assertEqual((self.root / "new.txt").read_text(encoding="utf-8"), "ok")

    def test_named_original_tools_reuse_registry_and_approval(self):
        groups = {group["group"]: group["tools"] for group in self.workspace.tool_library()}
        self.assertEqual([tool["name"] for tool in groups["組み込み"]], default_tools().names())
        self.assertIn("get_datetime", {tool["name"] for tool in groups["同梱 Skill"]})
        doc = chat_graph()
        doc["agent"].update(profile="default", profile_tools=True)
        all_specs = {tool["name"]: tool for tool in groups["組み込み"]}

        def run_tool(name, arguments, expected):
            addition = tool_nodes(doc["graphs"], name)
            self.assertEqual(len(addition["graphs"]), 1)
            doc["graphs"].update(addition["graphs"])
            self.assertEqual(tool_nodes(doc["graphs"], name), {"main": addition["main"], "graphs": {}})
            run = self.store.start(dict(doc, main=addition["main"]), arguments, self.settings)
            if all_specs[name]["confirmation"]:
                pending = run["state"]["pending"]
                self.assertEqual(pending["op"], "AgentApproveTool")
                self.assertEqual(pending["input"]["calls"][0]["name"], name)
                run = self.store.resume(run["id"], pending["step"], "allow")
            self.assertEqual(run["state"]["status"], "done")
            self.assertIn(expected, run["state"]["value"])

        class TextEndpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = b"local tool fixture"
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), TextEndpoint)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with patch.dict(os.environ, {"LITTLE_AGENT_REQUIRE_CONFIRMATION": "true"}):
            run_tool("list_dir", {"path": "."}, "メモ.md")
            run_tool("write_file", {"path": "direct.txt", "content": "first"}, "Wrote direct.txt")
            run_tool("append_to_file", {"path": "direct.txt", "content": " second"}, "Appended to direct.txt")
            run_tool("read_file", {"path": "direct.txt"}, "first second")
            run_tool("search_files", {"path": ".", "query": "first second"}, "direct.txt:1: first second")
            run_tool("move_file", {"source": "direct.txt", "destination": "moved.txt"}, "Moved direct.txt -> moved.txt")
            run_tool("delete_file", {"path": "moved.txt"}, "Deleted moved.txt")
            run_tool("fetch_url", {"url": f"http://127.0.0.1:{server.server_port}/"}, "local tool fixture")
            if which("powershell"):
                run_tool("run_powershell", {"command": "Write-Output tool-ok"}, "tool-ok")
        self.assertFalse((self.root / "moved.txt").exists())

    def test_conversation_commands_keep_usage_and_clear_history(self):
        doc = chat_graph()
        doc["agent"]["commands"] = True
        doc["graphs"]["chat"]["view"] = TURN_VIEW
        settings = dict(self.settings, project=2)

        def send(message, parent=None):
            turn, conversation = conversation_input(doc, {"message": message, "parent": parent}, settings, self.store.get)
            return self.store.start(doc, turn, dict(settings, conversation=conversation))

        listing = send("list workspace")
        usage = send("/usage", listing["id"])
        self.assertIn("Conversation usage", usage["state"]["value"])
        self.assertGreater(run_conversation(usage)["usage"]["total_tokens"], 0)
        cleared = send("/clear", usage["id"])
        self.assertTrue(run_conversation(cleared)["control"]["clear"])
        fresh = send("list workspace", cleared["id"])
        self.assertEqual(fresh["input"]["history"], [])

    def test_command_subgraph_routes_and_replays_edited_rules(self):
        doc = dict(chat_graph(), main="conversation_commands")
        doc["agent"]["commands"] = True
        commands = self.root / "commands"
        commands.mkdir()
        template = commands / "greet.md"
        template.write_text("Hello $ARGUMENTS", encoding="utf-8")

        def send(message):
            return self.store.start(doc, {"message": message, "file": "メモ.md"}, self.settings)

        with patch.dict(os.environ, {"LITTLE_AGENT_COMMANDS_DIR": str(commands),
                                     "LITTLE_AGENT_GLOBAL_COMMANDS_DIR": str(self.root / "global_commands")}):
            for message, expected in (("ordinary", "ordinary"), ("  //help  ", "/help"), ("/GREET Ada", "Hello Ada")):
                with self.subTest(message=message):
                    self.assertEqual(send(message)["state"]["value"],
                                     {"tag": "turn", "value": {"message": expected, "file": "メモ.md"}})

            for message in ("/", "/HELP", "/?"):
                with self.subTest(message=message):
                    self.assertIn("Built-in commands:", send(message)["state"]["value"]["value"])
            self.assertIn("Unknown command: /no_such_command", send("/no_such_command")["state"]["value"]["value"])

            run = send("/greet Ada")
            template.unlink()
            self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])

            rules = doc["graphs"][doc["main"]]["nodes"]["prefix"]["rules"]
            rules[0]["values"] = ["///"]
            self.assertIn("Unknown command: //help", send("//help")["state"]["value"]["value"])
            doc["agent"]["commands"] = False
            self.assertEqual(send("/help")["state"]["value"]["value"]["message"], "/help")

    def test_command_graph_upgrade_keeps_saved_runs_and_existing_subgraph(self):
        doc = chat_graph()
        chat = doc["graphs"]["chat"]
        chat["nodes"]["command"] = dict(node("Perform", "AgentCommand", next="route"), xy=[15, 25])
        chat["nodes"]["route"] = node("Case", "CommandReply", turn="attachment", result="end")
        doc["graphs"]["conversation_commands"] = chain("Text", "Text")
        run = self.store.start(doc, {"message": "普通の会話"}, self.settings)
        original = doc["graphs"]["conversation_commands"]
        open_chat_graph(doc)
        self.assertIs(doc["graphs"]["conversation_commands"], original)
        self.assertEqual(chat["nodes"]["command"],
                         dict(node("Apply", "conversation_commands_2", next="route"), xy=[15, 25]))
        self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])

    def test_published_graphs_and_connected_mcp_tool(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), App)
        server.workspace, server.store = self.workspace, self.store
        server.publications, server.publication_lock = {}, threading.Lock()
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        def publish(protocol, doc=None):
            request = Request(base + "/api/publish", json.dumps({"protocol": protocol, "doc": doc, "model": "demo"}).encode(),
                              {"Content-Type": "application/json"})
            with urlopen(request, timeout=5) as response:
                return json.load(response)["published"]

        with patch.dict(os.environ, {"LITTLE_AGENT_A2A_TOKEN": "", "LITTLE_AGENT_MCP_TOKEN": ""}):
            self.assertEqual(publish("a2a", chat_graph())["a2a"], base + "/a2a")
            peer = A2AClient.connect(base, timeout=5)
            task = peer.run_task("list workspace", timeout=5)
            self.assertEqual(task["status"]["state"], "completed")
            self.assertIn("メモ.md", task["artifacts"][0]["parts"][0]["text"])
            self.assertEqual(publish("mcp", chat_graph())["mcp"], base + "/mcp")
            client = McpClient(HttpTransport(base + "/mcp"), "test", 5)
            client.connect()
            try:
                name = client.list_tools()[0]["name"]
                result = client.call_tool(name, {"instruction": "list workspace"})
                self.assertIn("メモ.md", result["content"][0]["text"])
            finally:
                client.close()

            (self.root / "mcp.json").write_text(json.dumps({"mcpServers": {"test": {"url": base + "/mcp"}}}), encoding="utf-8")
            doc = dict(chat_graph(), main="call_tool")
            doc["agent"].update(profile="default", profile_tools=True, mcp_servers=["test"])
            env = {"LITTLE_AGENT_GLOBAL_MCP_CONFIG": str(self.root / "missing.json"),
                   "LITTLE_AGENT_MCP_CONFIG": "mcp.json", "LITTLE_AGENT_REQUIRE_CONFIRMATION": "true"}
            with patch.dict(os.environ, env):
                try:
                    call = {"name": f"mcp__test__{name}", "arguments": {"instruction": "list workspace"}}
                    run = self.store.start(doc, call, dict(self.settings, chat_model="local"))
                    self.assertEqual(run["state"]["pending"]["op"], "AgentApproveTool")
                    done = self.store.resume(run["id"], run["state"]["pending"]["step"], "allow")
                    self.assertIn("メモ.md", done["state"]["value"])
                finally:
                    shutdown_shared()
            self.assertNotIn("mcp", publish("mcp"))
            self.assertNotIn("a2a", publish("a2a"))

    def test_local_llm_calls_little_agent_tool(self):
        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(payload)
                if len(requests) == 1:
                    message = {"role":"assistant","tool_calls":[{"id":"r1","type":"function",
                               "function":{"name":"read_file","arguments":json.dumps({"path":"メモ.md"})}}]}
                else:
                    message = {"role":"assistant","content":"確認済み"}
                raw = json.dumps({"choices":[{"message":message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.settings["chat_model"] = "local"
        with patch.dict(os.environ, {"LLM_BASE_URL":f"http://127.0.0.1:{server.server_port}/v1"}):
            run = self.run_chat("", [{"role":"assistant", "content":"前の回答"}])
        self.assertEqual(run["state"]["value"], "確認済み")
        self.assertEqual(requests[0]["messages"][1]["content"], "前の回答")
        self.assertIn("決定：ローカル実行", requests[1]["messages"][-1]["content"])
        self.assertEqual(requests[1]["messages"][-1]["role"], "tool")
