"""Local-only server for the visual harness editor."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlsplit
import webbrowser

from little_agent.graph import ChatGraph

from .chat_types import STUDIO_TOOLS, agent_options
from .domain import CHOICES, EFFECTS, OPS, SAMPLE, SKILL, SUMS, TYPES
from .examples import example
from .kernel import Error
from .local_chat import Workspace, chat_graph, open_chat_graph
from .slides import pptx_bytes
from .store import KERNEL, Store

PACKAGE_DIR = Path(__file__).resolve().parent


class App(BaseHTTPRequestHandler):
    def send_data(self, raw, mime, code=200):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def json(self, obj, code=200):
        self.send_data(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

    def local(self):
        return self.headers.get("Host") in {f"{name}:{self.server.server_port}" for name in ("127.0.0.1","localhost")}

    def graph_doc(self, chat):
        with self.server.store.transaction() as db:
            row = db.execute("select doc from project where id=?", (2 if chat else 1,)).fetchone()
        if row:
            doc = json.loads(row[0])
            return open_chat_graph(doc) if chat else doc
        return chat_graph() if chat else example()

    def chat_run(self, rid, completed=False):
        run = self.server.store.get(rid)
        if (run["settings"].get("workspace") != str(self.server.workspace.root)
                or not run["settings"].get("chat_turn")):
            raise Error("この作業フォルダの会話を選んでください")
        if completed and run["state"]["status"] != "done":
            raise Error("回答が完了していません")
        return run

    def do_GET(self):
        if not self.local():
            return self.json({"error":"local only"}, 403)
        path = urlsplit(self.path).path
        store = self.server.store
        if path == "/api/init":
            chat = urlsplit(self.path).query == "chat"
            return self.json({"doc": self.graph_doc(chat),
                              "agent_tools": STUDIO_TOOLS,
                              "workspace": str(self.server.workspace.root),
                              "sample": {"message":"ファイル一覧", "file":"", "history":[]} if chat else SAMPLE,
                              "skill": SKILL, "ops": {k:v[:2] for k,v in OPS.items()},
                              "effects": EFFECTS,"sums":SUMS,"types":list(TYPES)+list(SUMS), "choices": CHOICES})
        if path.startswith("/api/chat/"):
            try:
                return self.json(self.chat_run(path.split("/")[-1]))
            except Error as exc:
                return self.json({"error": str(exc)}, 404)
        if path == "/api/runs":
            return self.json(store.history())
        if path.startswith("/exports/") and path.endswith(".pptx"):
            try:
                run = store.get(path.split("/")[-1][:-5])
                state = run["state"]
                if state["status"] != "done" or not KERNEL.matches("Outcome", state["value"]) or state["value"]["tag"] != "accepted":
                    raise Error("受理済みのレイアウトが必要です")
                return self.send_data(pptx_bytes(state["value"]["value"]),
                                      "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            except ImportError:
                return self.json({"error":"PPTX出力には python-pptx が必要です。uv run --extra pptx harness-studio --open で起動できます。"}, 400)
            except Error as exc:
                return self.json({"error":str(exc)}, 400)
        if path.startswith("/api/run/"):
            try:
                return self.json(store.get(path.split("/")[-1]))
            except Error as exc:
                return self.json({"error":str(exc)},404)
        files = {"/":("chat.html","text/html"), "/chat.js":("chat.js","application/javascript"),
                 "/editor":("index.html","text/html"), "/ui.js":("ui.js","application/javascript"), "/style.css":("style.css","text/css")}
        if path not in files:
            return self.json({"error":"not found"},404)
        name, mime = files[path]
        self.send_data((PACKAGE_DIR / "static" / name).read_bytes(), mime + "; charset=utf-8")

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self.local() or (origin and origin != "http://" + self.headers["Host"]):
            return self.json({"error":"local only"},403)
        store = self.server.store
        try:
            length = int(self.headers.get("Content-Length",0))
            if not 0 < length <= 2000000 or self.headers.get_content_type() != "application/json":
                raise Error("JSONリクエストが必要です")
            data = json.loads(self.rfile.read(length))
            path = urlsplit(self.path).path
            if path == "/api/chat":
                history = []
                if data.get("parent"):
                    parent = self.chat_run(data["parent"], completed=True)
                    old = parent["input"]
                    previous = old["message"]
                    if old.get("file"):
                        for event in parent["state"]["events"]:
                            if event["op"] == "ReadAttachment" and "attachment" in event["answer"]:
                                previous += "\n\n📎 " + old["file"] + "\n" + event["answer"]["attachment"]
                                break
                    history = [*old.get("history", []), {"role":"user","content":previous},
                               {"role":"assistant","content":parent["state"]["value"]}]
                value = {"message": data["message"], "file": data.get("file", ""), "history": history}
                doc = self.graph_doc(True)
                result = store.start(doc, value, {"chat_turn": True, "workspace": str(self.server.workspace.root),
                                                  "chat_model": data.get("model", "demo")})
            elif path == "/api/export-answer":
                run = self.chat_run(data["id"], completed=True)
                result = {"file": self.server.workspace.save_answer(data["file"], run["state"]["value"])}
            elif path == "/api/export-graph":
                graph = ChatGraph(data["doc"])
                result = dict(graph.doc, agent=graph.options)
            elif path in ("/api/save", "/api/check"):
                KERNEL.validate(data["doc"])
                chat = urlsplit(self.path).query == "chat"
                if chat:
                    agent_options(data["doc"].get("agent", {}))
                    main = data["doc"]["graphs"][data["doc"]["main"]]
                    if (main["in"], main["out"]) != ("Turn", "Text"):
                        raise Error("チャットの開始グラフは Turn → Text で接続してください")
                if path.endswith("save"):
                    with store.transaction() as db:
                        db.execute("insert or replace into project values (?,?)", (2 if chat else 1, json.dumps(data["doc"])))
                result = {"ok": True}
            elif self.path == "/api/start":
                result = store.start(data["doc"], data["input"], dict(data["settings"], chat_turn=False, workspace=str(self.server.workspace.root)))
            elif self.path == "/api/resume":
                result = store.resume(data["id"],data["step"],data["answer"])
            elif self.path == "/api/retry":
                result = store.retry(data["id"], data["step"])
            elif self.path == "/api/replay":
                result = store.replay(data["id"])
            else:
                return self.json({"error":"not found"},404)
            self.json(result)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.json({"error":str(exc)},400)


def default_workspace():
    root = Path.cwd() / "demo_workspace"
    if not root.exists():
        root.mkdir(exist_ok=True)
        sample = (PACKAGE_DIR / "demo_workspace" / "meeting.md").read_bytes()
        try:
            with (root / "meeting.md").open("xb") as file:
                file.write(sample)
        except FileExistsError:
            pass
    return root


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=Path("studio.sqlite3"))
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), App)
    server.workspace = Workspace(args.workspace if args.workspace is not None else default_workspace())
    server.store = Store(args.db, server.workspace.effect)
    url = f"http://127.0.0.1:{server.server_port}"
    print(url, flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
