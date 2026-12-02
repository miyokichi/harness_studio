"""Each reply consumes a durable request and commits the next checkpoint atomically."""
import hashlib
from importlib.resources import files
import json
import sqlite3
import uuid
import time
from contextlib import contextmanager

from .adapters import dispatch
from .chat_types import agent_options, graph_tools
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
    def drive(r):
        try:
            KERNEL.drive(r["doc"], r["state"])
        except Error as exc:
            r["state"].update(status="error", error=str(exc))

    def start(self, doc, value, settings, *, dispatch=True):
        settings = {key: value for key, value in settings.items() if key not in ("_approved_tool", "_graph_tools")}
        if "agent" in doc:
            settings = dict(settings, agent=agent_options(doc["agent"]))
        r = {"id": uuid.uuid4().hex, "doc": doc, "revision": digest(doc), "build": BUILD,
             "input": value, "settings": settings, "state": KERNEL.initial(doc, value)}
        self.drive(r)
        with self.transaction() as db:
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
                if p["op"] == "AgentTool":
                    settings = dict(settings, _approved_tool=self.approved_tool(s["events"]))
                if p["op"] == "AgentModel":
                    program = s["programs"].get(s["bundle"], r["doc"])
                    settings = dict(settings, _graph_tools=graph_tools(program["graphs"]))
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
