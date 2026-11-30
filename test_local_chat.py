import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from examples import chain, node
from local_chat import Workspace, chat_graph, open_chat_graph
from store import Store


class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "work"
        self.root.mkdir()
        self.workspace = Workspace(self.root)
        self.store = Store(Path(tmp.name) / "test.db", self.workspace.effect)
        self.settings = {"workspace": str(self.root), "chat_model": "demo"}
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
        self.assertEqual([e["op"] for e in run["state"]["events"]], ["ReadAttachment", "AgentPrepare", "AgentModel"])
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
        with patch("local_chat.LocalRuleClient.complete", side_effect=model_step):
            run = self.store.start(doc, {"message": "一覧"}, self.settings)
        events = run["state"]["events"]
        self.assertEqual([e["op"] for e in events], ["ReadAttachment", "AgentPrepare", "AgentModel", "AgentTool", "AgentTool"])
        self.assertIn("Unknown tool", events[-2]["answer"]["value"]["messages"][-1]["content"])
        self.assertEqual(events[-1]["input"]["calls"], calls[1:])
        self.assertEqual(run["state"]["value"], "Stopped after 1 tool step(s).")
        self.assertEqual(self.store.replay(run["id"])["value"], run["state"]["value"])
        for invalid in ({"tools": ["write_file"]}, {"max_steps": 0}):
            with self.assertRaises(ValueError):
                self.store.start(dict(doc, agent=invalid), {"message": "一覧"}, self.settings)

    def test_export_never_replaces(self):
        self.workspace.save_answer("out/result.md", "回答")
        with self.assertRaises(ValueError):
            self.workspace.save_answer("out/result.md", "変更")
        self.assertEqual((self.root / "out/result.md").read_text(encoding="utf-8"), "回答")

    def test_workspace_boundaries(self):
        self.assertEqual(self.run_chat("../test.db")["state"]["status"], "error")
        with self.assertRaises(ValueError):
            self.workspace.save_answer("../elsewhere.txt", "x")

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
