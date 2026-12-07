"""Local-only server for the visual harness editor."""
import argparse
import inspect
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .agent.graphs import (agent_nodes, chat_graph, open_chat_graph, tool_nodes, upgrade_skill_selection,
                           use_direct_cards, validate_cli_graph)
from .agent.workspace import Workspace
from .cards import control, tool_request
from .chat_types import AGENT_PARAMETER_BINDINGS, STUDIO_TOOLS, agent_options
from .components import COMPONENTS, catalog, model_messages
from .domain import CHOICES, EFFECTS, LEGACY_SERVICES, OPS, PORT_BASES, SAMPLE, SKILL, SUMS, TYPES
from .examples import chain, example, upgrade_layout_graphs
from .execution_views import (CONVERSATION_INPUTS, CONVERSATION_OUTPUTS, TURN_VIEW,
                              conversation_input, conversation_view, run_conversation, run_project)
from .kernel import Error, TYPE_ALIASES
from .model_config import configured_model_server, load_llm_env
from .python_nodes import compile_script, editable_script
from .slides import pptx_bytes
from .store import HUMAN_EFFECTS, KERNEL, Store

PACKAGE_DIR = Path(__file__).resolve().parent
PPT_SAMPLE_PROJECT = 1
CHAT_PROJECT = 2
BUILTIN_PROJECTS = {PPT_SAMPLE_PROJECT: ("PPT レイアウト", example), CHAT_PROJECT: ("little-agent", chat_graph)}
TURN_SAMPLE = {"message": "ファイル一覧", "file": "", "history": []}
SAMPLES = {"Draft": SAMPLE, "Text": "", "Turn": TURN_SAMPLE, "AttachedTurn": dict(TURN_SAMPLE, attachment=""),
           "Message": {"text": ""}, "JSON": {}, "Table": [],
           "Question": {"text": "処理を続けますか？", "actions": ["続ける", "停止"]},
           "ToolArguments": {}, "ToolRequest": {"name": "list_dir", "arguments": {"path": "."}}}


def node_source(kind, key):
    if kind == "service":
        kind = "request"
    if kind == "function":
        functions = [OPS[key][2]]
    elif kind == "component":
        functions = [COMPONENTS[key].run]
    elif kind == "tool_request":
        functions = [tool_request.run]
    elif kind == "request" and key in HUMAN_EFFECTS:
        functions = [Store.consume]
    elif kind == "request" and key == "LLM":
        from .agent.llm import OpenAICompatibleChatClient, complete_text
        functions = [complete_text, OpenAICompatibleChatClient.complete]
    elif kind == "request" and key in ("Model", "LanguageModel", "Recall", "Retain", "Lean"):
        from .adapters import dispatch, language_model
        functions = [language_model, model_messages] if key == "LanguageModel" else [dispatch]
    elif kind == "request" and key in ("Judge", "CallGraphTool"):
        functions = [KERNEL.interpret.__func__]
    elif kind == "request" and key in EFFECTS:
        from .agent.backend import Agent
        from .agent.effects import AgentCardEffects
        from .agent.runtime import agent_command, custom_command
        from .agent.skills.loader import SkillLoader
        from .agent.tools import ReadFileTool
        from .cards.agent import context, memory, model, skills, tools
        methods = {
            "AgentPrepare": [AgentCardEffects.prepare_legacy, context.build_messages],
            "AgentPreview": [context.preview], "AgentSkills": [context.select_skills],
            "AgentSkillCatalog": [skills.catalog, SkillLoader.catalog],
            "AgentSkillPrompt": [skills.selection_prompt],
            "AgentSelectSkills": [skills.select, Agent.model_step],
            "AgentLoadSkills": [skills.load, SkillLoader.documents],
            "AgentRecall": [memory.recall], "AgentRemember": [memory.remember],
            "AgentBuildMessages": [context.build_messages, Agent.prepare_messages,
                                   Agent._compose_prompt, Agent._system_prompt],
            "AgentModel": [model.call_model, Agent.model_step],
            "AgentToolGate": [tools.approval_gate], "AgentTool": [tools.run_tool, AgentCardEffects.finish_tool_legacy],
            "AgentSkipTool": [AgentCardEffects.finish_tool_legacy], "AgentValidate": [model.validate_answer, Agent._structured_result],
            "AgentRunTool": [tools.run_tool, Agent.tool_step], "AgentRecordTool": [tools.record_tool],
            "AgentCheckBudget": [model.check_budget], "AgentToolCatalog": [tools.catalog],
            "AgentMcpResources": [tools.mcp_resources],
            "AgentBuiltinCommand": [agent_command], "AgentCustomCommand": [custom_command],
            "ReadFileText": [context.read_file_text, ReadFileTool.run], "ReadAttachment": [context.read_attachment, ReadFileTool.run]}
        functions = methods.get(key, [Workspace.effect, AgentCardEffects.dispatch])
    else:
        raise Error("この処理には表示できる登録関数がありません")
    for fn in functions:
        for name in fn.__code__.co_names:
            helper = fn.__globals__.get(name)
            if inspect.isfunction(helper) and helper.__module__ == fn.__module__ and helper not in functions:
                functions.append(helper)
    return "\n\n".join(inspect.getsource(fn).strip() for fn in functions)


def node_script(kind, key=None, *, fields=False):
    if kind == "function":
        return editable_script(OPS[key][2])
    if kind == "component" or (kind == "request" and key == "LLM" and not fields):
        item = COMPONENTS[key]
        return editable_script(item.run, component=True, branching="next" not in item.outputs,
                               request=kind == "request", prepare=kind == "component" and item.effect is not None)
    if kind == "tool_request":
        return editable_script(tool_request.run, component=True)
    if kind == "request" and key in EFFECTS:
        return editable_script(control.request_input, component=True, request=True)
    if kind == "service" and key in EFFECTS:
        return "def prepare(value):\n    return value\n"
    if kind == "tags":
        return editable_script(control.select_case, branching=True)
    if kind == "match_text":
        return editable_script(control.match_text, component=True, branching=True)
    if kind == "tag":
        return editable_script(control.tag_value, component=True)
    if kind == "exit":
        return "def run(value):\n    return value\n"
    if kind in ("each", "graph", "plan"):
        return "def run(value):\n    return continue_with(value)\n"
    raise Error("この処理には編集用の登録関数がありません")


class App(BaseHTTPRequestHandler):
    def send_data(self, raw, mime, code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def json(self, obj, code=200, headers=None):
        raw = b"" if code == 202 and obj is None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_data(raw, "application/json; charset=utf-8", code, headers)

    def local(self):
        return self.headers.get("Host") in {f"{name}:{self.server.server_port}" for name in ("127.0.0.1","localhost")}

    def local_action(self):
        origin = self.headers.get("Origin")
        return self.local() and (not origin or origin == "http://" + self.headers["Host"])

    @staticmethod
    def project_deleted(db, project):
        return db.execute("select 1 from project where id=? and doc is null", (str(project),)).fetchone() is not None

    @classmethod
    def project_exists(cls, db, project):
        if project in BUILTIN_PROJECTS:
            return not cls.project_deleted(db, project)
        return db.execute("select 1 from project where id=? and doc is not null", (str(project),)).fetchone() is not None

    def project_id(self, db, *, open_editor=False):
        query = parse_qs(urlsplit(self.path).query)
        if "project" in query:
            project = int(query["project"][0])
            if self.project_exists(db, project):
                return project
            if not open_editor or not self.project_deleted(db, project):
                raise Error("プロジェクトが見つかりません")
        project = next(iter(self.project_titles(db)), None)
        if project is None and not open_editor:
            raise Error("プロジェクトを作成してください")
        return project

    def project_titles(self, db, selected=None):
        titles = {i: title for i, (title, _) in BUILTIN_PROJECTS.items()
                  if (i != PPT_SAMPLE_PROJECT or i == selected) and not self.project_deleted(db, i)}
        for project, raw in db.execute("select id, doc from project where id>? and doc is not null order by id",
                                       (max(BUILTIN_PROJECTS),)):
            titles[project] = json.loads(raw)["title"]
        return titles

    def create_project(self, title):
        if not isinstance(title, str) or not title.strip():
            raise Error("プロジェクト名を入力してください")
        doc = {"title": title.strip(), "main": "main", "graphs": {"main": chain("Text", "Text")}}
        with self.server.store.transaction() as db:
            highest = db.execute("select coalesce(max(id), 0) from project").fetchone()[0]
            project = max(max(BUILTIN_PROJECTS), highest) + 1
            db.execute("insert into project(id, doc) values (?, ?)", (project, json.dumps(doc)))
        return {"project": project}

    def delete_project(self, project):
        with self.server.store.transaction() as db:
            if type(project) is not int or not self.project_exists(db, project):
                raise Error("プロジェクトが見つかりません")
            # Keep the ID reserved for history links and for deleted built-in projects.
            db.execute("insert into project(id, doc) values (?, null) on conflict(id) do update set doc=null",
                       (project,))
            return {"project": next(iter(self.project_titles(db)), None)}

    def save_project(self, doc):
        with self.server.store.transaction() as db:
            project = self.project_id(db)
            if project not in BUILTIN_PROJECTS:
                raw = db.execute("select doc from project where id=?", (project,)).fetchone()[0]
                doc = dict(doc, title=json.loads(raw)["title"])
            db.execute("insert into project(id, doc) values (?, ?) on conflict(id) do update set doc=excluded.doc",
                       (project, json.dumps(doc)))

    def graph_doc(self, db, project):
        row = db.execute("select doc from project where id=?", (project,)).fetchone()
        doc = json.loads(row[0]) if row else BUILTIN_PROJECTS[project][1]()
        if project == CHAT_PROJECT:
            open_chat_graph(doc)
            main = doc["graphs"][doc["main"]]
            if (main["in"], main["out"]) == ("Turn", "Text") and not any("view" in g for g in doc["graphs"].values()):
                main["view"] = dict(TURN_VIEW)
        if project == PPT_SAMPLE_PROJECT and row:
            upgrade_layout_graphs(doc)
        if project != CHAT_PROJECT:
            if "agent" in doc:
                doc["agent"] = agent_options(doc["agent"])
            upgrade_skill_selection(doc["graphs"])
        if project not in (PPT_SAMPLE_PROJECT, CHAT_PROJECT):
            use_direct_cards(doc["graphs"], doc.get("node_definitions"))
        return doc

    def publication(self, data):
        protocol = data["protocol"]
        if protocol not in ("a2a", "mcp"):
            raise Error("A2A または MCP を選んでください")
        service = None
        if data.get("doc") is not None:
            from .agent.publication import publish

            service = publish(self.server.workspace.root, protocol, data["doc"], data.get("model", "local"),
                              self.server.server_port)
        with self.server.publication_lock:
            previous = self.server.publications.pop(protocol, None)
            if service is not None:
                self.server.publications[protocol] = service
        if previous is not None and hasattr(previous, "close"):
            previous.close()
        return {"published": self.published_urls()}

    def published_urls(self):
        return {name: f"http://127.0.0.1:{self.server.server_port}/{name}"
                for name in getattr(self.server, "publications", {}).copy()}

    def protocol_request(self, path, payload):
        service = getattr(self.server, "publications", {}).get(path[1:])
        if service is None:
            return self.json({"error": "このアドレスで公開中のグラフがありません"}, 404)
        if not service.authorized(self.headers.get("Authorization")):
            return self.json({"error": "unauthorized"}, 401)
        if path == "/a2a":
            return self.json(service.handle(payload))
        status, result, session = service.request(payload, self.headers.get("Mcp-Session-Id"))
        return self.json(result, status, {"Mcp-Session-Id": session} if session else None)

    def do_DELETE(self):
        if not self.local_action():
            return self.json({"error": "local only"}, 403)
        service = getattr(self.server, "publications", {}).get("mcp")
        if urlsplit(self.path).path != "/mcp" or service is None:
            return self.json({"error": "not found"}, 404)
        if not service.authorized(self.headers.get("Authorization")):
            return self.json({"error": "unauthorized"}, 401)
        session = self.headers.get("Mcp-Session-Id")
        if not session or not service.close(session):
            return self.json({"error": "MCP session not found"}, 404)
        return self.json(None, 202)

    def run_data(self, run):
        calls = []
        for event in run["state"]["events"]:
            if event["op"] == "AgentModel":
                messages = event["input"]["messages"]
            elif event["op"] == "AgentSelectSkills" and event["answer"].get("skill_selection_usage"):
                messages = event["input"]["skill_selection_messages"]
            elif event["op"] == "LanguageModel":
                messages = model_messages(event["input"], run["settings"].get("skill", SKILL))
            elif event["op"] == "LLM":
                messages = [{"role": "user", "content": event["input"]}]
            else:
                continue
            calls.append({"graph": event["graph"], "node": event["node"], "messages": messages})
        project = run_project(run)
        with self.server.store.transaction() as db:
            project_available = project is not None and self.project_exists(db, project)
        return dict(run, project=project, project_available=project_available,
                    conversation=run_conversation(run), model_calls=calls)

    def start_run(self, data):
        doc = data["doc"]
        with self.server.store.transaction() as db:
            project = self.project_id(db)
        settings = dict(data["settings"], project=project, workspace=str(self.server.workspace.root))
        settings.pop("chat_turn", None)
        settings.pop("conversation", None)
        if "interaction" in data:
            value, settings["conversation"] = conversation_input(doc, data["interaction"], settings, self.server.store.get)
        else:
            value = data["input"]
        run = self.server.store.start(doc, value, settings, dispatch=not data.get("background"))
        return self.schedule(run) if data.get("background") else self.run_data(run)

    def schedule(self, run):
        state = run["state"]
        if state["status"] == "waiting" and state["pending"]["op"] not in HUMAN_EFFECTS:
            Thread(target=self.server.store.pump, args=(run["id"],), daemon=True).start()
        return self.run_data(run)

    def export_text(self, data):
        run = self.server.store.get(data["id"])
        if run["settings"].get("workspace") != str(self.server.workspace.root):
            raise Error("この作業フォルダの実行を選んでください")
        if run["state"]["status"] != "done":
            raise Error("実行が完了していません")
        conversation = run_conversation(run)
        value = conversation["reply"] if conversation is not None else run["state"]["value"]
        if not isinstance(value, str):
            raise Error("保存するテキスト出力がありません")
        return {"file": self.server.workspace.save_answer(data["file"], value)}

    def do_GET(self):
        if not self.local():
            return self.json({"error":"local only"}, 403)
        path = urlsplit(self.path).path
        store = self.server.store
        if path in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
            service = getattr(self.server, "publications", {}).get("a2a")
            return self.json(service.card) if service is not None else self.json({"error": "not found"}, 404)
        if path == "/api/init":
            try:
                with store.transaction() as db:
                    project = self.project_id(db, open_editor=True)
                    doc = self.graph_doc(db, project) if project is not None else None
                    projects = self.project_titles(db, project)
            except ValueError as exc:
                return self.json({"error": str(exc)}, 400)
            return self.json({"doc": doc, "project": project,
                              "projects": projects,
                              "agent_tools": STUDIO_TOOLS, "agent_defaults": agent_options({}),
                              "agent_parameter_bindings": sorted(AGENT_PARAMETER_BINDINGS),
                              "model_server_configured": configured_model_server(),
                              "workspace": str(self.server.workspace.root),
                              "sample": SAMPLES.get(doc["graphs"][doc["main"]]["in"]) if doc else None, "samples": SAMPLES,
                              "conversation_inputs": CONVERSATION_INPUTS, "conversation_outputs": CONVERSATION_OUTPUTS,
                              "ops": {k:v[:2] for k,v in OPS.items()},
                              "components": catalog(),
                              "services": {name: types for name, types in EFFECTS.items() if name not in LEGACY_SERVICES},
                              "effects": EFFECTS,"sums":SUMS,"types":list(TYPES)+list(SUMS), "choices": CHOICES,
                              "port_bases": PORT_BASES, "type_aliases": TYPE_ALIASES,
                              "human_effects": sorted(HUMAN_EFFECTS), "published": self.published_urls()})
        if path == "/api/runs":
            return self.json(store.history())
        if path == "/api/tool-library":
            try:
                return self.json(self.server.workspace.tool_library())
            except (OSError, ValueError) as exc:
                return self.json({"error": str(exc)}, 400)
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
                return self.json(self.run_data(store.get(path.split("/")[-1])))
            except Error as exc:
                return self.json({"error":str(exc)},404)
        files = {"/": ("index.html", "text/html"), "/editor": ("index.html", "text/html"),
                 "/ui.js": ("ui.js", "application/javascript"), "/conversation.js": ("conversation.js", "application/javascript"),
                 "/graph-designer.js": ("graph-designer.js", "application/javascript"),
                 "/style.css": ("style.css", "text/css")}
        if path not in files:
            return self.json({"error":"not found"},404)
        name, mime = files[path]
        self.send_data((PACKAGE_DIR / "static" / name).read_bytes(), mime + "; charset=utf-8")

    def do_POST(self):
        if not self.local_action():
            return self.json({"error":"local only"},403)
        store = self.server.store
        try:
            length = int(self.headers.get("Content-Length",0))
            if not 0 < length <= 2000000 or self.headers.get_content_type() != "application/json":
                raise Error("JSONリクエストが必要です")
            data = json.loads(self.rfile.read(length))
            path = urlsplit(self.path).path
            if path in ("/a2a", "/mcp"):
                return self.protocol_request(path, data)
            if path == "/api/publish":
                result = self.publication(data)
            elif path == "/api/export-text":
                result = self.export_text(data)
            elif path == "/api/agent-catalog":
                result = self.server.workspace.catalog(data["agent"], data.get("connect", False))
            elif path == "/api/agent-models":
                from .agent.runtime import studio_config, studio_model_client

                config = studio_config(self.server.workspace.root)
                try:
                    models = studio_model_client(config, "local").list_models()
                except RuntimeError as exc:
                    raise Error(str(exc)) from exc
                result = {"models": models, "default_model": config.model}
            elif path == "/api/tool-node":
                result = tool_nodes(data["graphs"], data["tool"])
                use_direct_cards(result["graphs"])
            elif path == "/api/agent-node":
                result = agent_nodes(data["graphs"])
                use_direct_cards(result["graphs"])
            elif path == "/api/design-graph":
                from .agent.runtime import studio_config, studio_model_client
                from .graph_designer import design_edit, design_graph

                with store.transaction() as db:
                    self.project_id(db)
                config = studio_config(self.server.workspace.root)
                try:
                    client = studio_model_client(config, "local")
                    if data.get("program") is None:
                        result = design_graph(client, config.model, data.get("messages"), data.get("draft"))
                    else:
                        result = design_edit(client, config.model, data.get("messages"), data["program"],
                                             data.get("draft"), data.get("labels"))
                except RuntimeError as exc:
                    raise Error(f"グラフ作成用のLLMに接続できません。{exc}") from exc
            elif path == "/api/projects":
                return self.json(self.create_project(data.get("title")), 201)
            elif path == "/api/projects/delete":
                result = self.delete_project(data.get("project"))
            elif path == "/api/export-graph":
                doc = data["doc"]
                result = dict(doc, agent=validate_cli_graph(doc))
            elif path == "/api/check-python":
                compile_script(data["source"])
                result = {"ok": True}
            elif path == "/api/check-component":
                KERNEL.component(data["node"])
                result = {"ok": True}
            elif path == "/api/node-source":
                result = {"code": node_source(data["source"], data["target"])}
            elif path == "/api/node-script":
                result = {"code": node_script(data["source"], data.get("target"), fields=bool(data.get("fields")))}
            elif path in ("/api/save", "/api/check"):
                doc = data["doc"]
                KERNEL.validate(doc)
                if "agent" in doc:
                    agent_options(doc["agent"])
                for graph in doc["graphs"].values():
                    conversation_view(graph)
                if path.endswith("save"):
                    self.save_project(doc)
                result = {"ok": True}
            elif path == "/api/start":
                result = self.start_run(data)
            elif path == "/api/resume":
                run = store.resume(data["id"], data["step"], data["answer"], dispatch=not data.get("background"))
                result = self.schedule(run) if data.get("background") else self.run_data(run)
            elif path == "/api/retry":
                run = store.retry(data["id"], data["step"], dispatch=not data.get("background"))
                result = self.schedule(run) if data.get("background") else self.run_data(run)
            elif path == "/api/cancel":
                run = store.cancel(data["id"])
                self.server.workspace.stop(run["id"])
                result = self.run_data(run)
            elif path == "/api/replay":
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
    try:
        load_llm_env(Path.cwd() / ".env")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), App)
    server.publications = {}
    server.publication_lock = Lock()
    server.workspace = Workspace(args.workspace if args.workspace is not None else default_workspace())
    server.store = Store(args.db, server.workspace.effect)
    server.workspace.cancelled = lambda rid: server.store.get(rid)["state"]["status"] == "cancelled"
    server.workspace.cancel_run = server.store.cancel
    url = f"http://127.0.0.1:{server.server_port}"
    print(url, flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for service in server.publications.copy().values():
            if hasattr(service, "close"):
                service.close()
        server.server_close()
