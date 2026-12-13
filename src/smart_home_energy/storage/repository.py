"""SQLite persistence. One connection per operation/thread; nested work shares a transaction."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import ApprovalEnvelope, LogicalClock, Plan, TaskConstraints, WashProgram, Tariff, decode, encode, utcnow, validate_plan, number
from smart_home_energy.devices.ac.domain import ACConstraints, ACPlan, ACApproval, validate_ac

TERMINAL = {"completed", "cancelled", "aborted", "resolved"}
MAX_METERED_SPREAD = timedelta(hours=24)


def hourly_split(start, end, energy_kwh: float) -> list[tuple[str, float]]:
    """Spread energy used over [start, end) across UTC hour buckets, proportional to time."""
    from datetime import UTC
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    total = (end - start).total_seconds()
    if total <= 0:
        return []
    parts, cursor = [], start
    while cursor < end:
        bucket = cursor.replace(minute=0, second=0, microsecond=0)
        stop = min(end, bucket + timedelta(hours=1))
        parts.append((bucket.isoformat(), energy_kwh * (stop - cursor).total_seconds() / total))
        cursor = stop
    return parts


@dataclass(frozen=True)
class Task:
    task_id: str
    version: int
    status: str
    constraints: TaskConstraints | None = None
    program: WashProgram = WashProgram()
    tariff: Tariff = Tariff()
    plan: Plan | None = None
    approval: ApprovalEnvelope | None = None
    message: str = ""
    run_id: str | None = None
    device_id: str = "washer-1"
    kind: str = "washer"
    ac_constraints: ACConstraints | None = None
    ac_plan: ACPlan | None = None
    ac_approval: ACApproval | None = None


@dataclass(frozen=True)
class AgentEvent:
    event_id: str
    key: str
    task_id: str | None
    payload: dict


@dataclass(frozen=True)
class AgentRun:
    run_id: str
    event_id: str
    status: str
    provider: str
    requests: int
    elapsed: float
    message: str
    parent_id: str | None = None
    device_id: str | None = None
    role: str = "main"


class Repository:
    def __init__(self, path: str | Path):
        self.path = str(Path(path).resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.local = threading.local()
        with self.transaction() as db:
            old_version = db.execute("PRAGMA user_version").fetchone()[0]
            if old_version > 5:
                raise ValueError("資料庫版本較新，拒絕降版")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                    active INTEGER NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, task_id TEXT, version INTEGER, data TEXT);
                CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, kind TEXT, payload TEXT,
                    status TEXT DEFAULT 'pending', result TEXT, created TEXT);
                CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, key TEXT, task_id TEXT,
                    payload TEXT, status TEXT DEFAULT 'pending');
                CREATE UNIQUE INDEX IF NOT EXISTS open_event ON events(key) WHERE status IN ('pending','running');
                CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, data TEXT, result TEXT, created TEXT);
                CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY, device_id TEXT, data TEXT);
                CREATE TABLE IF NOT EXISTS agent_runs(id TEXT PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS tool_logs(id INTEGER PRIMARY KEY, run_id TEXT, data TEXT);
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, time TEXT, kind TEXT, data TEXT);
            """)
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
            if "device_id" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN device_id TEXT NOT NULL DEFAULT 'washer-1'")
            db.execute("DROP INDEX IF EXISTS single_active")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_per_device ON tasks(device_id) WHERE active=1")
            db.execute("CREATE TABLE IF NOT EXISTS delegations(id TEXT PRIMARY KEY, root_id TEXT NOT NULL, device_id TEXT NOT NULL, task_id TEXT, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS energy_segments(device_id TEXT, boot_id TEXT, sequence INTEGER, task_id TEXT, run_id TEXT, start TEXT, end TEXT, power_w REAL, PRIMARY KEY(device_id,boot_id,sequence))")
            # Hourly buckets of non-task device energy; the earlier per-state layout grew one row per second.
            if "boot_id" in {r[1] for r in db.execute("PRAGMA table_info(device_energy)")}:
                db.execute("DROP TABLE device_energy")
            db.execute("CREATE TABLE IF NOT EXISTS device_energy(device_id TEXT NOT NULL, bucket_start TEXT NOT NULL, energy_kwh REAL NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(device_id,bucket_start))")
            db.execute("CREATE INDEX IF NOT EXISTS device_energy_bucket ON device_energy(bucket_start)")
            db.execute("CREATE TABLE IF NOT EXISTS bulb_actions(id TEXT PRIMARY KEY, request_id TEXT UNIQUE, status TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS device_actions(id TEXT PRIMARY KEY, device_id TEXT NOT NULL, request_id TEXT UNIQUE, status TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS device_actions_device ON device_actions(device_id, status)")
            db.execute("CREATE TABLE IF NOT EXISTS assistant_messages(id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS assistant_messages_thread ON assistant_messages(thread_id, created)")
            db.execute("CREATE TABLE IF NOT EXISTS assistant_runs(id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, message_id TEXT NOT NULL, root_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, response TEXT, created TEXT NOT NULL, updated TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS assistant_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS assistant_events_run ON assistant_events(run_id, sequence)")
            if old_version < 4:
                self._import_legacy_conversation(db)
            db.execute("PRAGMA user_version=5")

    @staticmethod
    def _import_legacy_conversation(db):
        """Recover the old Streamlit transcript from durable request/run records once."""
        from datetime import datetime, timedelta
        rows = db.execute("SELECT id,kind,payload,status,result,created FROM requests WHERE kind IN ('create_household','details') ORDER BY rowid").fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload"])
            except (TypeError, json.JSONDecodeError):
                continue
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            if row["kind"] == "create_household":
                root_id = str(payload.get("root_id") or row["id"])
                key = "household:" + root_id
            else:
                root_id = "legacy-" + str(row["id"])
                key = f"requirement:{payload.get('task_id')}:{int(payload.get('expected_version', 0)) + 1}"
            event = db.execute("SELECT id,status,payload FROM events WHERE key=? ORDER BY rowid DESC LIMIT 1", (key,)).fetchone()
            run = db.execute("SELECT data FROM agent_runs WHERE id IN (SELECT id FROM agent_runs) ORDER BY rowid DESC").fetchall()
            match = None
            for agent_row in run:
                try:
                    candidate = json.loads(agent_row[0])
                except (TypeError, json.JSONDecodeError):
                    continue
                if event and candidate.get("event_id") == event["id"] and not candidate.get("parent_id"):
                    match = candidate
                    break
            run_id = "legacy:" + str(row["id"])
            message_id = "legacy-user:" + str(row["id"])
            created = row["created"] or utcnow().isoformat()
            db.execute("INSERT OR IGNORE INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)", (message_id, "home", "user", text.strip(), created))
            event_pending = bool(event and event["status"] in {"pending", "running"})
            status = "running" if event and event["status"] == "running" else "pending" if row["status"] == "pending" or event_pending else (match or {}).get("status", "failed")
            db.execute("INSERT OR IGNORE INTO assistant_runs(id,thread_id,message_id,root_id,status,response,created,updated) VALUES (?,?,?,?,?,?,?,?)",
                       (run_id, "home", message_id, root_id, status, (match or {}).get("message"), created, created))
            if match and isinstance(match.get("message"), str) and match["message"]:
                db.execute("INSERT OR IGNORE INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)",
                           ("legacy-assistant:" + str(row["id"]), "home", "assistant", match["message"], (datetime.fromisoformat(created) + timedelta(microseconds=1)).isoformat()))
            if event and row["kind"] == "details" and event_pending:
                try:
                    event_payload = json.loads(event["payload"] or "{}")
                    event_payload.setdefault("root_id", root_id)
                    db.execute("UPDATE events SET payload=? WHERE id=?", (json.dumps(event_payload, ensure_ascii=False), event["id"]))
                except (TypeError, json.JSONDecodeError):
                    pass

    @contextmanager
    def transaction(self):
        existing = getattr(self.local, "db", None)
        if existing is not None:
            yield existing
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=15000")
        self.local.db = db
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            self.local.db = None
            db.close()

    def meta(self, key: str, default: Any = None) -> Any:
        with self.transaction() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(encode(value), ensure_ascii=False, allow_nan=False)))

    def clock(self) -> LogicalClock:
        with self.transaction():
            value = self.meta("clock")
            if value is None:
                clock = LogicalClock.create()
                self.set_meta("clock", clock)
                return clock
            return decode(LogicalClock, value)

    def switch_clock(self, speed: float) -> LogicalClock:
        with self.transaction():
            if self.active_tasks():
                raise ValueError("有未完成任務時不能切換時間模式")
            clock = LogicalClock.create(speed)
            self.set_meta("clock", clock)
            self.audit("clock_changed", clock)
            return clock

    def task(self, task_id: str) -> Task:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise ValueError("找不到任務")
            return decode(Task, json.loads(row[0]))

    def active_task(self, device_id: str = "washer-1") -> Task | None:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM tasks WHERE active=1 AND device_id=?", (device_id,)).fetchone()
            return decode(Task, json.loads(row[0])) if row else None

    def active_tasks(self) -> list[Task]:
        with self.transaction() as db:
            return [decode(Task, json.loads(r[0])) for r in db.execute("SELECT data FROM tasks WHERE active=1 ORDER BY rowid")]

    def recent_tasks(self) -> list[dict]:
        with self.transaction() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM tasks ORDER BY rowid DESC LIMIT 20")]

    def latest_task(self, device_id: str) -> Task | None:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM tasks WHERE device_id=? ORDER BY rowid DESC LIMIT 1", (device_id,)).fetchone()
            return decode(Task, json.loads(row[0])) if row else None

    def request(self, request_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT id,kind,payload,status,result,created FROM requests WHERE id=?", (request_id,)).fetchone()
            return dict(row) if row else None

    def create_task(self, constraints: TaskConstraints | None, program: WashProgram, tariff: Tariff,
                    message: str = "") -> Task:
        with self.transaction() as db:
            if self.active_task():
                raise ValueError("已有未完成任務（故障或未知狀態須先人工處理）")
            task = Task(uuid4().hex, 1, "needs_details" if constraints is None else "pending", constraints, program, tariff, message=message)
            db.execute("INSERT INTO tasks(id,version,active,data,device_id) VALUES (?,?,1,?,?)", (task.task_id, 1, json.dumps(encode(task), ensure_ascii=False), task.device_id))
            self.audit("task_created", task)
            return task

    def update_task(self, task_id: str, expected: int, **changes) -> Task:
        from dataclasses import replace
        if type(expected) is not int or expected < 1:
            raise ValueError("預期版本必須為正整數")
        with self.transaction() as db:
            current = self.task(task_id)
            if current.version != expected:
                raise ValueError("任務版本已改變，請刷新後重試")
            if {"task_id", "version", "device_id", "kind"} & changes.keys():
                raise ValueError("不可修改任務識別碼／版本")
            updated = replace(current, version=expected + 1, **changes)
            db.execute("UPDATE tasks SET version=?,active=?,data=? WHERE id=? AND version=?",
                       (updated.version, int(updated.status not in TERMINAL), json.dumps(encode(updated), ensure_ascii=False), task_id, expected))
            if "plan" in changes and updated.plan:
                db.execute("INSERT INTO plans(task_id,version,data) VALUES (?,?,?)",
                           (task_id, updated.version, json.dumps(encode(updated.plan), ensure_ascii=False)))
            self.audit("task_updated", updated)
            return updated

    def create_ac_task(self, constraints: ACConstraints | None, tariff: Tariff, message: str = "") -> Task:
        with self.transaction() as db:
            if self.active_task("ac-1"):
                raise ValueError("冷氣已有未完成任務")
            task = Task(uuid4().hex, 1, "needs_details" if constraints is None else "pending", tariff=tariff,
                        message=message, device_id="ac-1", kind="ac", ac_constraints=constraints)
            db.execute("INSERT INTO tasks(id,version,active,data,device_id) VALUES (?,?,1,?,?)", (task.task_id, 1, json.dumps(encode(task), ensure_ascii=False), task.device_id))
            self.audit("task_created", task)
            return task

    def propose_ac(self, task_id: str, expected: int, plan: ACPlan) -> Task:
        with self.transaction() as db:
            task = self.task(task_id)
            if task.kind != "ac" or task.status not in {"needs_details", "pending", "scheduled"} or task.tariff != plan.tariff:
                raise ValueError("冷氣目前狀態或費率快照不符")
            clock = self.clock()
            validate_ac(plan, clock.now(), clock.clock_id)
            approval, status = None if plan.start_on_approval else task.ac_approval, "pending"
            if approval:
                try:
                    validate_ac(plan, clock.now(), clock.clock_id, approval)
                    status = "scheduled"
                except ValueError:
                    approval = None
            updated = self.update_task(task_id, expected, ac_constraints=plan.constraints, ac_plan=plan,
                                       ac_approval=approval, status=status, message="冷氣計畫已驗證；費用為估算，舒適優先")
            db.execute("INSERT INTO plans(task_id,version,data) VALUES (?,?,?)", (task_id, updated.version, json.dumps(encode(plan), ensure_ascii=False)))
            return updated

    def approve_ac(self, task_id: str, expected: int) -> Task:
        with self.transaction():
            task = self.task(task_id)
            if task.kind != "ac" or task.status != "pending" or not task.ac_plan:
                raise ValueError("只能核准完整冷氣提案")
            p, clock = task.ac_plan, self.clock()
            if p.start_on_approval:
                from dataclasses import replace
                from datetime import datetime, timedelta
                from smart_home_energy.devices.ac.domain import make_ac_plan
                state = self.device("ac-1")
                if not state or not -2 <= (utcnow() - datetime.fromisoformat(state["observed_at"])).total_seconds() <= 10:
                    raise ValueError("冷氣回報過期，請等待重新連線後確認")
                if state["status"] not in {"idle", "completed", "aborted"} or state["clock_id"] != clock.clock_id:
                    raise ValueError("冷氣目前無法啟動，請先查核設備狀態")
                start = clock.now() + timedelta(seconds=2 * clock.speed)
                duration = p.constraints.end - p.constraints.start
                p = make_ac_plan(replace(p.constraints, start=start, end=start + duration), state["temperature_c"], p.tariff, clock.clock_id)
            validate_ac(p, clock.now(), clock.clock_id)
            self.check_quote(task)
            if task.ac_plan.start_on_approval:
                with self.transaction() as db:
                    db.execute("INSERT INTO plans(task_id,version,data) VALUES (?,?,?)", (task_id, expected + 1, json.dumps(encode(p), ensure_ascii=False)))
            return self.update_task(task_id, expected, ac_plan=p, ac_constraints=p.constraints,
                                    ac_approval=ACApproval(p.constraints, p.clock_id, p.tariff), status="scheduled")

    def check_quote(self, task: Task):
        if task.tariff.official:
            from smart_home_energy.core.tariffs import selected_tariff
            current = selected_tariff(self, exclude_task=task.task_id)
            if current != task.tariff:
                raise ValueError("用電基準、費率或已核准負載已改變，請重新計算計畫再核准")

    def propose(self, task_id: str, expected: int, constraints: TaskConstraints, plan: Plan,
                reschedule: bool = False, reason: str = "") -> Task:
        with self.transaction():
            task = self.task(task_id)
            if task.status not in {"needs_details", "pending", "scheduled"}:
                raise ValueError("目前狀態不可提案或改排")
            if plan.program != task.program or plan.tariff != task.tariff:
                raise ValueError("計畫必須使用任務行程與費率快照")
            clock = self.clock()
            validate_plan(plan, constraints, clock.now(), clock.clock_id)
            status = "pending"
            approval = task.approval
            if reschedule and approval:
                try:
                    validate_plan(plan, constraints, clock.now(), clock.clock_id, approval)
                    status = "scheduled"
                except ValueError:
                    approval = None
                    reason = f"{reason}；超出原核准範圍，等待重新核准"
            else:
                approval = None
            return self.update_task(task_id, expected, constraints=constraints, plan=plan, approval=approval,
                                    status=status, message=reason)

    def approve(self, task_id: str, expected: int, max_cost: float) -> Task:
        with self.transaction():
            task = self.task(task_id)
            if task.status != "pending" or task.plan is None or task.constraints is None:
                raise ValueError("只能核准完整的待核准計畫")
            number(max_cost, "費用上限")
            self.check_quote(task)
            envelope = ApprovalEnvelope(task.constraints, task.plan.program, task.plan.tariff, task.plan.clock_id, max_cost)
            clock = self.clock()
            validate_plan(task.plan, task.constraints, clock.now(), clock.clock_id, envelope)
            return self.update_task(task_id, expected, approval=envelope, status="scheduled", message="使用者已核准")

    def submit(self, request_id: str, kind: str, payload: dict) -> None:
        with self.transaction() as db:
            previous = db.execute("SELECT kind,payload FROM requests WHERE id=?", (request_id,)).fetchone()
            serialized = json.dumps(payload, sort_keys=True, allow_nan=False)
            if previous and (previous[0] != kind or previous[1] != serialized):
                raise ValueError("請求識別碼已用於其他內容")
            db.execute("INSERT OR IGNORE INTO requests(id,kind,payload,created) VALUES (?,?,?,?)",
                       (request_id, kind, serialized, utcnow().isoformat()))

    def pending_requests(self) -> list[dict]:
        with self.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM requests WHERE status='pending' ORDER BY rowid")]

    def finish_request(self, request_id: str, status: str, result: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE requests SET status=?,result=? WHERE id=?", (status, result, request_id))

    def assistant_messages(self, thread_id: str = "home") -> list[dict]:
        with self.transaction() as db:
            rows = db.execute("SELECT id,role,content,created FROM assistant_messages WHERE thread_id=? ORDER BY created,rowid", (thread_id,)).fetchall()
            return [dict(row) for row in rows]

    def assistant_run(self, run_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM assistant_runs WHERE id=?", (run_id,)).fetchone()
            return dict(row) if row else None

    def assistant_run_for_message(self, thread_id: str, message_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM assistant_runs WHERE thread_id=? AND message_id=?", (thread_id, message_id)).fetchone()
            return dict(row) if row else None

    def create_assistant_run(self, run_id: str, thread_id: str, message_id: str, root_id: str, text: str) -> None:
        now = utcnow().isoformat()
        with self.transaction() as db:
            db.execute("INSERT INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)", (message_id, thread_id, "user", text, now))
            db.execute("INSERT INTO assistant_runs(id,thread_id,message_id,root_id,status,created,updated) VALUES (?,?,?,?,?,?,?)", (run_id, thread_id, message_id, root_id, "pending", now, now))

    def append_assistant_event(self, run_id: str, payload: dict) -> int:
        with self.transaction() as db:
            cur = db.execute("INSERT INTO assistant_events(run_id,payload,created) VALUES (?,?,?)", (run_id, json.dumps(encode(payload), ensure_ascii=False, allow_nan=False), utcnow().isoformat()))
            return int(cur.lastrowid)

    def append_assistant_frames(self, run_id: str, payloads: list[dict]) -> list[int]:
        """Persist one or more AG-UI frame payloads with distinct monotonic sequence cursors."""
        sequences: list[int] = []
        now = utcnow().isoformat()
        with self.transaction() as db:
            for payload in payloads:
                cur = db.execute(
                    "INSERT INTO assistant_events(run_id,payload,created) VALUES (?,?,?)",
                    (run_id, json.dumps(encode(payload), ensure_ascii=False, allow_nan=False), now),
                )
                sequences.append(int(cur.lastrowid))
        return sequences

    def complete_assistant_run(
        self,
        run_id: str,
        event_id: str | None,
        status: str,
        reply_text: str,
        events: list[dict],
    ) -> None:
        """Atomically persist assistant reply, terminal/card events, run status, and event completion."""
        now = utcnow().isoformat()
        with self.transaction() as db:
            row = db.execute("SELECT thread_id, status FROM assistant_runs WHERE id=?", (run_id,)).fetchone()
            if row and row["status"] not in {"completed", "needs_details", "partial_success", "failed"}:
                db.execute(
                    "INSERT OR IGNORE INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)",
                    (f"assistant:{run_id}", row["thread_id"], "assistant", reply_text, now),
                )
                for payload in events:
                    db.execute(
                        "INSERT INTO assistant_events(run_id,payload,created) VALUES (?,?,?)",
                        (run_id, json.dumps(encode(payload), ensure_ascii=False, allow_nan=False), now),
                    )
                db.execute(
                    "UPDATE assistant_runs SET status=?,response=COALESCE(?,response),updated=? WHERE id=?",
                    (status, reply_text, now, run_id),
                )
            if event_id:
                db.execute("UPDATE events SET status='done' WHERE id=?", (event_id,))

    def assistant_events(self, run_id: str, after: int = 0) -> list[dict]:
        with self.transaction() as db:
            return [{"sequence": row[0], "payload": json.loads(row[1]), "created": row[2]} for row in db.execute("SELECT sequence,payload,created FROM assistant_events WHERE run_id=? AND sequence>? ORDER BY sequence", (run_id, after))]

    def update_assistant_run(self, run_id: str, status: str, response: str | None = None) -> None:
        with self.transaction() as db:
            db.execute("UPDATE assistant_runs SET status=?,response=COALESCE(?,response),updated=? WHERE id=?", (status, response, utcnow().isoformat(), run_id))

    def add_assistant_reply(self, run_id: str, response: str) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT thread_id FROM assistant_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            db.execute("INSERT OR IGNORE INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)", (f"assistant:{run_id}", row[0], "assistant", response, utcnow().isoformat()))

    def assistant_run_by_root(self, root_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM assistant_runs WHERE root_id=?", (root_id,)).fetchone()
            return dict(row) if row else None

    def bulb_action(self, request_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM bulb_actions WHERE request_id=?", (request_id,)).fetchone()
            return {**dict(row), "data": json.loads(row["data"])} if row else None

    def active_bulb_action(self) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM bulb_actions WHERE status IN ('dispatched','accepted') ORDER BY rowid LIMIT 1").fetchone()
            return {**dict(row), "data": json.loads(row["data"])} if row else None

    def save_bulb_action(self, request_id: str, status: str, data: dict) -> None:
        with self.transaction() as db:
            now = utcnow().isoformat()
            db.execute("INSERT INTO bulb_actions(id,request_id,status,data,created,updated) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(request_id) DO UPDATE SET status=excluded.status,data=excluded.data,updated=excluded.updated",
                       (request_id, request_id, status, json.dumps(encode(data), ensure_ascii=False, allow_nan=False), now, now))

    def device_action(self, request_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM device_actions WHERE request_id=?", (request_id,)).fetchone()
            return {**dict(row), "data": json.loads(row["data"])} if row else None

    def active_device_action(self, device_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM device_actions WHERE device_id=? AND status IN ('dispatched','accepted') ORDER BY rowid LIMIT 1",
                (device_id,),
            ).fetchone()
            return {**dict(row), "data": json.loads(row["data"])} if row else None

    def save_device_action(self, device_id: str, request_id: str, status: str, data: dict) -> None:
        with self.transaction() as db:
            now = utcnow().isoformat()
            db.execute(
                "INSERT INTO device_actions(id,device_id,request_id,status,data,created,updated) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(request_id) DO UPDATE SET status=excluded.status,data=excluded.data,updated=excluded.updated",
                (request_id, device_id, request_id, status, json.dumps(encode(data), ensure_ascii=False, allow_nan=False), now, now),
            )

    def event(self, key: str, task_id: str | None, payload: dict) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO events(id,key,task_id,payload) VALUES (?,?,?,?)",
                       (uuid4().hex, key, task_id, json.dumps(payload, ensure_ascii=False)))

    def claim_event(self) -> AgentEvent | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM events WHERE status='pending' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE events SET status='running' WHERE id=?", (row["id"],))
            return AgentEvent(row["id"], row["key"], row["task_id"], json.loads(row["payload"]))

    def finish_event(self, event_id: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE events SET status='done' WHERE id=?", (event_id,))

    def recover_events(self) -> None:
        """Recover interrupted events and stranded assistant runs on controller startup."""
        now = utcnow().isoformat()
        with self.transaction() as db:
            db.execute("UPDATE events SET status='pending' WHERE status='running'")
            stranded = db.execute(
                "SELECT id, thread_id, root_id, status FROM assistant_runs WHERE status IN ('pending','running')"
            ).fetchall()
            for run in stranded:
                run_id = run["id"]
                root_id = run["root_id"]
                event_key = f"household:{root_id}"
                event_row = db.execute(
                    "SELECT id, status FROM events WHERE key=? ORDER BY rowid DESC LIMIT 1",
                    (event_key,),
                ).fetchone()
                req_row = db.execute(
                    "SELECT status FROM requests WHERE id=?",
                    (f"assistant:{root_id}",),
                ).fetchone()
                if event_row and event_row["status"] == "pending":
                    # Interrupted mid-execution; worker will idempotently resume.
                    db.execute("UPDATE assistant_runs SET status='pending', updated=? WHERE id=?", (now, run_id))
                    continue
                if req_row and req_row["status"] == "pending":
                    # Request not yet converted to event by controller; safe to stay pending.
                    db.execute("UPDATE assistant_runs SET status='pending', updated=? WHERE id=?", (now, run_id))
                    continue
                # Event already finished (or missing) before assistant_runs finalized -> reconcile to terminal state.
                final_status = "failed"
                reply_text = "服務重啟導致上一筆對話中斷，請重新送出需求或查看診斷紀錄。"
                if event_row:
                    agent_rows = db.execute("SELECT data FROM agent_runs ORDER BY rowid DESC LIMIT 50").fetchall()
                    for agent_row in agent_rows:
                        try:
                            info = json.loads(agent_row["data"])
                        except (TypeError, json.JSONDecodeError):
                            continue
                        if info.get("event_id") == event_row["id"] and not info.get("parent_id"):
                            cand_status = info.get("status")
                            if cand_status in {"completed", "needs_details", "partial_success", "failed"}:
                                final_status = cand_status
                            if isinstance(info.get("message"), str) and info["message"].strip():
                                reply_text = info["message"]
                            break
                db.execute(
                    "INSERT OR IGNORE INTO assistant_messages(id,thread_id,role,content,created) VALUES (?,?,?,?,?)",
                    (f"assistant:{run_id}", run["thread_id"], "assistant", reply_text, now),
                )
                existing_events = db.execute(
                    "SELECT payload FROM assistant_events WHERE run_id=? ORDER BY sequence",
                    (run_id,),
                ).fetchall()
                existing_kinds = set()
                for er in existing_events:
                    try:
                        existing_kinds.add(json.loads(er["payload"]).get("kind"))
                    except (TypeError, json.JSONDecodeError):
                        pass
                tail: list[dict] = []
                if "finished" not in existing_kinds:
                    tail.append({"kind": "finished"})
                if "content" not in existing_kinds:
                    tail.append({"kind": "content", "text": reply_text})
                if "message_end" not in existing_kinds:
                    tail.append({"kind": "message_end"})
                if "done" not in existing_kinds and "error" not in existing_kinds:
                    tail.append({"kind": "error" if final_status == "failed" else "done", "text": reply_text})
                for payload in tail:
                    db.execute(
                        "INSERT INTO assistant_events(run_id,payload,created) VALUES (?,?,?)",
                        (run_id, json.dumps(encode(payload), ensure_ascii=False, allow_nan=False), now),
                    )
                db.execute(
                    "UPDATE assistant_runs SET status=?, response=COALESCE(?,response), updated=? WHERE id=?",
                    (final_status, reply_text, now, run_id),
                )

    def audit(self, kind: str, data: Any) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO audit(time,kind,data) VALUES (?,?,?)", (utcnow().isoformat(), kind, json.dumps(encode(data), ensure_ascii=False)))

    def save_device(self, state: Any) -> None:
        with self.transaction() as db:
            from datetime import datetime
            previous = self.device(state.device_id)
            if getattr(state, "task_id", None) and state.run_id and state.energy_kwh > 0:
                same = previous and previous.get("run_id") == state.run_id and previous.get("boot_id") == state.boot_id
                before = previous["energy_kwh"] if same else 0
                start = datetime.fromisoformat(previous["logical_at"]) if same else None
                if start is None:
                    row = db.execute("SELECT data FROM tasks WHERE id=?", (state.task_id,)).fetchone()
                    task = decode(Task, json.loads(row[0])) if row else None
                    start = task.plan.start if task and task.plan else task.ac_plan.constraints.start if task and task.ac_plan else state.logical_at
                elapsed = (state.logical_at - start).total_seconds()
                delta = state.energy_kwh - before
                if elapsed > 0 and delta > 0:
                    db.execute("INSERT OR IGNORE INTO energy_segments VALUES (?,?,?,?,?,?,?,?)", (state.device_id, state.boot_id,
                        state.sequence, state.task_id, state.run_id, start.isoformat(), state.logical_at.isoformat(), delta * 3_600_000 / elapsed))
            elif not getattr(state, "task_id", None) and getattr(state, "energy_kwh", None) is not None:
                # Measure deltas from a metering baseline that only moves forward, separate from the
                # `devices` row (which callers may rewrite), so a late report can't inflate the next delta.
                meter_key = "energy_meter:" + state.device_id
                meter = self.meta(meter_key) or previous
                stale = bool(meter and meter.get("boot_id") == state.boot_id
                             and state.sequence <= meter.get("sequence", -1))
                if not stale:
                    if meter and meter.get("observed_at"):
                        before = float(meter.get("energy_kwh") or 0.0)
                        # After a long HEMS outage, attribute the delta to at most the last day
                        # instead of smearing it across weeks of hourly buckets.
                        start = max(datetime.fromisoformat(meter["observed_at"]), state.observed_at - MAX_METERED_SPREAD)
                        elapsed = (state.observed_at - start).total_seconds()
                        delta = float(state.energy_kwh) - before
                        if elapsed > 0 and delta > 0:
                            for bucket, kwh in hourly_split(start, state.observed_at, delta):
                                db.execute(
                                    "INSERT INTO device_energy VALUES (?,?,?,?) ON CONFLICT(device_id,bucket_start) "
                                    "DO UPDATE SET energy_kwh=energy_kwh+excluded.energy_kwh, updated=excluded.updated",
                                    (state.device_id, bucket, kwh, state.observed_at.isoformat()),
                                )
                    self.set_meta(meter_key, {"boot_id": state.boot_id, "sequence": state.sequence,
                                              "observed_at": state.observed_at.isoformat(), "energy_kwh": float(state.energy_kwh)})
            payload = json.dumps(encode(state), ensure_ascii=False)
            db.execute("INSERT OR REPLACE INTO devices VALUES (?,?)", (state.device_id, payload))
            db.execute("INSERT INTO samples(device_id,data) VALUES (?,?)", (state.device_id, payload))
            db.execute("DELETE FROM samples WHERE device_id=? AND id NOT IN (SELECT id FROM samples WHERE device_id=? ORDER BY id DESC LIMIT 900)", (state.device_id, state.device_id))

    def device(self, device_id: str = "washer-1") -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM devices WHERE id=?", (device_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def save_command(self, command: Any) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO commands(id,data,created) VALUES (?,?,?)",
                       (command.command_id, json.dumps(encode(command), ensure_ascii=False), utcnow().isoformat()))

    def command_result(self, result: Any) -> None:
        with self.transaction() as db:
            db.execute("UPDATE commands SET result=? WHERE id=?", (json.dumps(encode(result), ensure_ascii=False), result.command_id))

    def record_run(self, run: AgentRun) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO agent_runs VALUES (?,?)", (run.run_id, json.dumps(encode(run), ensure_ascii=False)))

    def log_tool(self, run_id: str, data: dict) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO tool_logs(run_id,data) VALUES (?,?)", (run_id, json.dumps(encode(data), ensure_ascii=False, allow_nan=False)))

    @staticmethod
    def _decode_json_value(value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    return json.loads(value)
                except ValueError:
                    return value
        return value

    def records(self, table: str, limit: int = 50, *, decode_json: bool = False) -> list[dict]:
        if table not in {"agent_runs", "tool_logs", "samples", "audit", "requests", "commands", "plans", "delegations", "energy_segments", "device_energy", "bulb_actions", "device_actions"}:
            raise ValueError("不允許的紀錄查詢")
        with self.transaction() as db:
            rows = db.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
            if not decode_json:
                return [dict(r) for r in rows]
            return [{k: self._decode_json_value(v) for k, v in dict(r).items()} for r in rows]
