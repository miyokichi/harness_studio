"""Each reply consumes a durable request and commits the next checkpoint atomically."""
import hashlib
from importlib.resources import files
import json
import sqlite3
import uuid
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from .adapters import dispatch
from .chat_types import (
    CHAT_EFFECTS, active_agent_card, agent_card_effect_settings, agent_card_graph_tools, agent_options,
)
from .domain import EFFECTS, OPS, PORT_BASES, TYPES, SUMS
from .kernel import Error, Kernel, digest
from .python_nodes import PYTHON_EFFECT

KERNEL = Kernel(OPS, EFFECTS, TYPES, SUMS, set(EFFECTS) - {"Judge"}, PORT_BASES)
BUILD = hashlib.sha256(b"".join(
    files(__package__).joinpath(name).read_bytes()
    for name in ("kernel.py", "domain.py", "adapters.py", "store.py", "local_chat.py",
                 "chat_graph.py", "chat_types.py", "agent_runtime.py", "python_nodes.py", "components.py",
                 "json_schema.py", "lean/Contracts.lean")
)).hexdigest()
HUMAN_EFFECTS = {"Human", "AgentApproveTool", "HumanInput"}


class Store:
    def __init__(self, path, adapter=dispatch):
        self.path, self.adapter = path, adapter
        with self.transaction() as db:
            db.execute("create table if not exists runs(id text primary key, payload text not null)")
            db.execute("create table if not exists project(id integer primary key, doc text)")
            db.execute("""create table if not exists project_model(
                project integer primary key, base_url text not null, api_key text not null, version text not null
            )""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("begin immediate")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def load(db, rid):
        row = db.execute("select payload from runs where id=?", (rid,)).fetchone()
        if not row:
            raise Error("実行が見つかりません")
        return json.loads(row[0])

    @staticmethod
    def save(db, run):
        db.execute("insert or replace into runs values (?,?)", (run["id"], json.dumps(run, ensure_ascii=False)))

    def get(self, rid):
        with self.transaction() as db:
            return self.load(db, rid)

    def history(self):
        with self.transaction() as db:
            rows = db.execute("select payload from runs order by rowid desc limit 50")
            return [{"id": r["id"], "status": r["state"]["status"]} for (raw,) in rows if (r := json.loads(raw))]

    @staticmethod
    def read_model_connection(db, project):
        row = db.execute("select base_url, api_key, version from project_model where project=?", (project,)).fetchone()
        return dict(zip(("base_url", "api_key", "version"), row)) if row else None

    def model_connection(self, project):
        with self.transaction() as db:
            return self.read_model_connection(db, project)

    def set_model_connection(self, project, base_url, api_key=None):
        if not isinstance(base_url, str) or (api_key is not None and not isinstance(api_key, str)):
            raise Error("サーバーURLとAPIキーはテキストで指定してください")
        base_url = base_url.strip().rstrip("/")
        if base_url:
            parts = urlsplit(base_url)
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                    or parts.query or parts.fragment or any(char.isspace() for char in base_url)):
                raise Error("OpenAI互換サーバーのURLを指定してください")
            _ = parts.port  # Reject invalid ports before saving the connection.
        elif api_key:
            raise Error("APIキーを保存するにはサーバーURLを指定してください")
        if api_key is not None and any(not 33 <= ord(char) <= 126 for char in api_key):
            raise Error("APIキーは空白を含まない半角文字で入力してください")
        with self.transaction() as db:
            current = self.read_model_connection(db, project)
            if not base_url:
                db.execute("delete from project_model where project=?", (project,))
                return None
            if api_key is None:
                api_key = current["api_key"] if current and current["base_url"] == base_url else ""
            if current and current["base_url"] == base_url and current["api_key"] == api_key:
                return current
            version = uuid.uuid4().hex
            db.execute("""insert into project_model values (?, ?, ?, ?)
                on conflict(project) do update set base_url=excluded.base_url, api_key=excluded.api_key,
                version=excluded.version""", (project, base_url, api_key, version))
            return {"base_url": base_url, "api_key": api_key, "version": version}

    @staticmethod
    def drive(r):
        try:
            KERNEL.drive(r["doc"], r["state"])
        except Error as exc:
            r["state"].update(status="error", error=str(exc))

    def start(self, doc, value, settings, *, dispatch=True):
        private = {"_approved_tool", "_graph_tools", "_model_connection", "project_model_version"}
        settings = {key: value for key, value in settings.items() if key not in private}
        if "agent" in doc:
            settings = dict(settings, agent=agent_options(doc["agent"]))
        r = {"id": uuid.uuid4().hex, "doc": doc, "revision": digest(doc), "build": BUILD,
             "input": value, "settings": settings, "state": KERNEL.initial(doc, value)}
        self.drive(r)
        with self.transaction() as db:
            if connection := self.read_model_connection(db, settings.get("project")):
                settings["project_model_version"] = connection["version"]
            self.save(db, r)
        return self.pump(r["id"]) if dispatch else r

    def consume(self, rid, step, answer, human=True, claim=None):
        with self.transaction() as db:
            r = self.load(db, rid)
            s, p = r["state"], r["state"].get("pending", {})
            expected = "waiting" if human else "dispatching"
            if r["build"] != BUILD or s["status"] != expected or p.get("step") != step or (p["op"] in HUMAN_EFFECTS) != human:
                raise Error("この要求は再開できません（処理済み、または版の不一致）")
            if not human and r.get("claim") != claim:
                raise Error("外部要求の実行権が更新されました")
            if p["op"] == "AgentApproveTool":
                if answer not in ("allow", "deny"):
                    raise Error("ツールの許可または拒否を選んでください")
                answer = {"tag": answer, "value": p["input"]}
            if p["op"] == "HumanInput" and answer not in p["input"]["actions"]:
                raise Error("質問に表示された選択肢を選んでください")
            KERNEL.reply(r["doc"], s, answer)
            r.pop("claim", None)
            r.pop("claimed_at", None)
            self.drive(r)
            self.save(db, r)
        return r

    def pump(self, rid):
        while True:
            with self.transaction() as db:
                r = self.load(db, rid)
                s, p = r["state"], r["state"].get("pending")
                if s["status"] != "waiting" or p["op"] in HUMAN_EFFECTS:
                    return r
                claim = uuid.uuid4().hex
                r.update(claim=claim, claimed_at=time.time())
                s["status"] = "dispatching"
                self.save(db, r)
            try:
                settings = r["settings"]
                overrides = {}
                if p["op"] in CHAT_EFFECTS or p["op"] == "LittleAgent":
                    _, overrides = active_agent_card(r["doc"], s)
                    if overrides:
                        options = agent_card_effect_settings(agent_options(settings.get("agent", {})), overrides)
                        settings = dict(settings, agent=options)
                    if version := settings.get("project_model_version"):
                        connection = self.model_connection(settings["project"])
                        if connection is None or connection["version"] != version:
                            raise Error("モデルの接続設定が変わりました。新しい実行を開始してください")
                        settings = dict(settings, _model_connection=connection, chat_model="local")
                    elif overrides.get("model"):
                        settings = dict(settings, chat_model="local")
                if p["op"] == "AgentTool":
                    settings = dict(settings, _approved_tool=self.approved_tool(s["events"]))
                if p["op"] == "AgentModel":
                    program = s["programs"].get(s["bundle"], r["doc"])
                    settings = dict(settings, _graph_tools=agent_card_graph_tools(program["graphs"], overrides))
                if p["op"] == PYTHON_EFFECT:
                    answer = KERNEL.run_python(r["doc"], s, settings.get("workspace"))
                else:
                    answer = self.adapter(p["op"], p["input"], f"{rid}-{p['step']}", settings)
                self.consume(rid, p["step"], answer, human=False, claim=claim)
            except Exception as exc:
                with self.transaction() as db:
                    r = self.load(db, rid)
                    if r.get("claim") != claim:
                        return r
                    label = "Python" if p["op"] == PYTHON_EFFECT else p["op"]
                    r["state"].update(status="error", error=f"{label}: {exc}")
                    self.save(db, r)
                return r

    @staticmethod
    def approved_tool(events):
        for event in reversed(events):
            if event["op"] in ("AgentTool", "AgentSkipTool"):
                return None
            if event["op"] == "AgentApproveTool":
                return event["input"]["calls"][0] if event["answer"]["tag"] == "allow" else None
        return None

    def retry(self, rid, step, *, dispatch=True):
        with self.transaction() as db:
            r = self.load(db, rid)
            s = r["state"]
            pending = s.get("pending", {})
            expired = s["status"] == "dispatching" and time.time() - r.get("claimed_at", 0) > 180
            if (r["build"] != BUILD or pending.get("step") != step or pending.get("op") in HUMAN_EFFECTS
                    or not (s["status"] in ("waiting", "error") or expired)):
                raise Error("再送できません。通信処理中の場合は3分後に確認してください")
            s.update(status="waiting")
            s.pop("error", None)
            self.save(db, r)
        return self.pump(rid) if dispatch else r

    def resume(self, rid, step, answer, *, dispatch=True):
        run = self.consume(rid, step, answer)
        return self.pump(rid) if dispatch else run

    def cancel(self, rid):
        with self.transaction() as db:
            run = self.load(db, rid)
            if run["state"]["status"] in ("waiting", "dispatching"):
                run["state"].update(status="cancelled")
                run.pop("claim", None)
                run.pop("claimed_at", None)
                self.save(db, run)
        return run

    def replay(self, rid):
        old = self.get(rid)
        if old["build"] != BUILD or old["state"]["status"] != "done":
            raise Error("完了済みで、同じランタイム版の実行を選んでください")
        doc = old["doc"]
        s = KERNEL.initial(doc, old["input"])
        for event in old["state"]["events"]:
            KERNEL.drive(doc, s)
            if s.get("pending") != {k:v for k,v in event.items() if k != "answer"}:
                raise Error("記録と要求が一致しません")
            KERNEL.reply(doc, s, event["answer"])
        KERNEL.drive(doc, s)
        if s != old["state"]:
            raise Error("再生結果が記録と一致しません")
        return {"steps": s["steps"], "events": len(s["events"]), "value": s["value"]}
