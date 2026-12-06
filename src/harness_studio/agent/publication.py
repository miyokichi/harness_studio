"""Local A2A and MCP entry points for a published Studio graph."""

from dataclasses import replace
from queue import Empty, Queue
from secrets import compare_digest
from threading import Lock
from uuid import uuid4
import os

from harness_studio.agent.a2a.serve import build_service
from harness_studio.agent.graph_runner import ChatGraph
from harness_studio.agent.mcp.server import McpAgentServer

from ..kernel import Error
from ..model_config import configured_model_server
from .runtime import configured_servers, studio_config, studio_model_client, studio_profile


class McpSession(McpAgentServer):
    def __init__(self, config, profile, graph, client):
        super().__init__(config, profile, None, graph=graph, model_client=client)
        self.responses = {}
        self.responses_lock = Lock()
        limits = [graph.options["max_steps"]]
        limits.extend(node.get("agent_settings", {}).get("max_steps", 0)
                      for flow in graph.doc["graphs"].values() for node in flow["nodes"].values())
        self.timeout = (max(limits) + 1) * config.llm_timeout_seconds

    def _send(self, message):
        with self.responses_lock:
            response = self.responses.get(message["id"])
            if response is not None:
                response.put(message)

    def request(self, message):
        if "id" not in message:
            self.handle(message)
            if message.get("method") == "notifications/cancelled":
                with self.responses_lock:
                    response = self.responses.get((message.get("params") or {}).get("requestId"))
                    if response is not None:
                        response.put(None)
            return 202, None
        request_id = message["id"]
        if not isinstance(request_id, (str, int)):
            return 400, {"error": "MCP request IDs must be strings or integers"}
        response = Queue()
        with self.responses_lock:
            if request_id in self.responses:
                return 409, {"error": "MCP request ID is already in use"}
            self.responses[request_id] = response
        try:
            self.handle(message)
            body = response.get(timeout=self.timeout)
            return (200, body) if body is not None else (202, None)
        except Empty:
            self.cancel_request(request_id)
            return 504, {"error": "MCP request timed out"}
        finally:
            with self.responses_lock:
                self.responses.pop(request_id, None)

    def cancel_request(self, request_id):
        self.request({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": request_id}})

    def close(self):
        with self.responses_lock:
            pending = list(self.responses)
        for request_id in pending:
            self.cancel_request(request_id)


class McpGraphHost:
    def __init__(self, config, profile, graph, client):
        self.arguments = (config, profile, graph, client)
        self.sessions = {}
        self.lock = Lock()
        self.token = os.getenv("LITTLE_AGENT_MCP_TOKEN")

    def authorized(self, header):
        return not self.token or compare_digest((header or "").encode(), f"Bearer {self.token}".encode())

    def request(self, payload, session_id):
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return 400, {"error": "A JSON-RPC message is required"}, None
        if payload.get("method") == "initialize" and not session_id:
            if "id" not in payload:
                return 400, {"error": "Initialization requires a request ID"}, None
            session = McpSession(*self.arguments)
            status, result = session.request(payload)
            if status != 200:
                return status, result, None
            session_id = uuid4().hex
            with self.lock:
                self.sessions[session_id] = session
            return status, result, session_id
        with self.lock:
            session = self.sessions.get(session_id)
        if session is None:
            return 404, {"error": "MCP session not found"}, None
        status, result = session.request(payload)
        return status, result, None

    def close(self, session_id=None):
        with self.lock:
            if session_id is None:
                sessions = list(self.sessions.values())
                self.sessions.clear()
            else:
                session = self.sessions.pop(session_id, None)
                sessions = [session] if session is not None else []
        for session in sessions:
            session.close()
        return bool(sessions)


def publish(workspace, protocol, doc, mode, port):
    graph = ChatGraph(doc)
    if configured_model_server() or any(node.get("agent_settings", {}).get("model")
                                         for flow in doc["graphs"].values() for node in flow["nodes"].values()):
        mode = "local"
    config = studio_config(workspace)
    profile = studio_profile(config, graph.options)
    if configured_servers(config, profile, graph.options) == []:
        config = replace(config, mcp_config_paths=())
    if mode == "demo":
        config = replace(config, mcp_config_paths=(), enable_logging=False)
    client = studio_model_client(config, mode)
    if protocol == "a2a":
        return build_service(config, profile, "127.0.0.1", port, token=os.getenv("LITTLE_AGENT_A2A_TOKEN"),
                             graph=graph, model_client=client, endpoint=f"http://127.0.0.1:{port}/a2a")
    if protocol == "mcp":
        return McpGraphHost(config, profile, graph, client)
    raise Error("A2A または MCP を選んでください")
