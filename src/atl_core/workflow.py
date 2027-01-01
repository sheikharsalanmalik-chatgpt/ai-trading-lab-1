"""SQLite-backed workflow state projection and append-only event hash chain."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib, json
from typing import Any
from .sqlite_support import new_lock, open_sqlite, record_schema_version, serialized
from uuid import uuid4

class WorkflowStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_WARNINGS = "COMPLETED_WITH_WARNINGS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"

TRANSITIONS = {
    WorkflowStatus.QUEUED: {WorkflowStatus.RUNNING, WorkflowStatus.CANCELLED},
    WorkflowStatus.RUNNING: {WorkflowStatus.COMPLETED, WorkflowStatus.COMPLETED_WITH_WARNINGS,
        WorkflowStatus.PARTIAL, WorkflowStatus.FAILED, WorkflowStatus.CANCELLED, WorkflowStatus.RECOVERY_REQUIRED},
    WorkflowStatus.RECOVERY_REQUIRED: {WorkflowStatus.RUNNING, WorkflowStatus.CANCELLED},
}

@dataclass(frozen=True)
class WorkflowRun:
    run_id: str
    workflow_name: str
    status: WorkflowStatus
    created_at_utc: str
    updated_at_utc: str

class IdempotencyConflict(ValueError):
    pass

def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

def _json(payload: dict[str, Any]) -> str:
    try: return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc: raise ValueError("event payload must be finite JSON data") from exc

class WorkflowLedger:
    """Local durable ledger. Events are immutable; run status is a rebuildable projection."""
    def __init__(self, database: str = ":memory:") -> None:
        self._lock = new_lock()
        self._db = open_sqlite(database)
        self._initialize()

    @serialized
    def close(self) -> None: self._db.close()

    def _initialize(self) -> None:
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_runs (
            run_id TEXT PRIMARY KEY, workflow_name TEXT NOT NULL, status TEXT NOT NULL,
            created_at_utc TEXT NOT NULL, updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS workflow_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id), event_type TEXT NOT NULL,
            created_at_utc TEXT NOT NULL, idempotency_key TEXT NOT NULL, payload_json TEXT NOT NULL,
            previous_hash TEXT, event_hash TEXT NOT NULL, UNIQUE(run_id, idempotency_key)
        );
        CREATE TRIGGER IF NOT EXISTS workflow_events_no_update BEFORE UPDATE ON workflow_events
        BEGIN SELECT RAISE(ABORT, 'workflow events are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS workflow_events_no_delete BEFORE DELETE ON workflow_events
        BEGIN SELECT RAISE(ABORT, 'workflow events are append-only'); END;
        """)
        self._db.commit()
        record_schema_version(self._db, component="workflow_ledger", version=1, description="append-only workflow events and hash chain")

    @serialized
    def create_run(self, workflow_name: str, *, run_id: str | None = None) -> WorkflowRun:
        if not workflow_name: raise ValueError("workflow_name is required")
        run_id = run_id or str(uuid4()); now = _now()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute("INSERT INTO workflow_runs VALUES (?, ?, ?, ?, ?)",
                (run_id, workflow_name, WorkflowStatus.QUEUED.value, now, now))
            self._append_event(run_id, "run.created", {"workflow_name": workflow_name}, idempotency_key="run.created")
        return self.get_run(run_id)

    @serialized
    def get_run(self, run_id: str) -> WorkflowRun:
        row = self._db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None: raise KeyError(run_id)
        return WorkflowRun(row["run_id"], row["workflow_name"], WorkflowStatus(row["status"]),
                           row["created_at_utc"], row["updated_at_utc"])

    @serialized
    def list_runs(self, *, status: WorkflowStatus | None = None, limit: int = 100) -> list[WorkflowRun]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if status is not None and not isinstance(status, WorkflowStatus):
            raise ValueError("status must be a WorkflowStatus")
        if status is None:
            rows = self._db.execute(
                "SELECT * FROM workflow_runs ORDER BY updated_at_utc DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT * FROM workflow_runs WHERE status=? ORDER BY created_at_utc DESC, rowid DESC LIMIT ?",
                (status.value, limit),
            ).fetchall()
        return [
            WorkflowRun(row["run_id"], row["workflow_name"], WorkflowStatus(row["status"]),
                        row["created_at_utc"], row["updated_at_utc"])
            for row in rows
        ]

    @serialized
    def transition(self, run_id: str, target: WorkflowStatus, *, idempotency_key: str,
                   reason: str | None = None) -> WorkflowRun:
        if not idempotency_key: raise ValueError("idempotency_key is required")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            current = self.get_run(run_id)
            existing = self._db.execute(
                "SELECT event_type, payload_json FROM workflow_events WHERE run_id=? AND idempotency_key=?",
                (run_id, idempotency_key)).fetchone()
            if existing:
                expected = json.loads(existing["payload_json"])
                if existing["event_type"] != "run.transitioned" or expected.get("to") != target.value or expected.get("reason") != reason:
                    raise IdempotencyConflict("transition idempotency key already exists with different content")
                return current
            if target not in TRANSITIONS.get(current.status, set()):
                raise ValueError(f"invalid workflow transition: {current.status.value} -> {target.value}")
            self._append_event(run_id, "run.transitioned",
                {"from": current.status.value, "to": target.value, "reason": reason},
                idempotency_key=idempotency_key)
            self._db.execute("UPDATE workflow_runs SET status=?, updated_at_utc=? WHERE run_id=?",
                             (target.value, _now(), run_id))
        return self.get_run(run_id)

    @serialized
    def append_event(self, run_id: str, event_type: str, payload: dict[str, Any], *,
                     idempotency_key: str) -> str:
        if not event_type or not idempotency_key: raise ValueError("event_type and idempotency_key are required")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self.get_run(run_id)
            return self._append_event(run_id, event_type, payload, idempotency_key=idempotency_key)

    @serialized
    def record_checkpoint(self, run_id: str, completed_unit: str, *, idempotency_key: str,
                          cursor: str | None = None) -> str:
        if not completed_unit: raise ValueError("completed_unit is required")
        return self.append_event(run_id, "workflow.checkpoint",
            {"completed_unit": completed_unit, "cursor": cursor}, idempotency_key=idempotency_key)

    def _append_event(self, run_id: str, event_type: str, payload: dict[str, Any], *,
                      idempotency_key: str) -> str:
        payload_json = _json(payload)
        existing = self._db.execute(
            "SELECT event_id, payload_json, event_type FROM workflow_events WHERE run_id=? AND idempotency_key=?",
            (run_id, idempotency_key)).fetchone()
        if existing:
            if existing["payload_json"] != payload_json or existing["event_type"] != event_type:
                raise IdempotencyConflict("idempotency key already exists with different content")
            return existing["event_id"]
        previous = self._db.execute(
            "SELECT event_hash FROM workflow_events WHERE run_id=? ORDER BY sequence DESC LIMIT 1",
            (run_id,)).fetchone()
        previous_hash = previous["event_hash"] if previous else None
        event_id = str(uuid4()); created_at = _now()
        material = {"event_id": event_id, "run_id": run_id, "event_type": event_type,
            "created_at_utc": created_at, "idempotency_key": idempotency_key,
            "payload_json": payload_json, "previous_hash": previous_hash}
        event_hash = hashlib.sha256(_json(material).encode("utf-8")).hexdigest()
        self._db.execute("""INSERT INTO workflow_events
            (event_id, run_id, event_type, created_at_utc, idempotency_key, payload_json, previous_hash, event_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_id, run_id, event_type, created_at, idempotency_key, payload_json, previous_hash, event_hash))
        self._db.execute(
            "UPDATE workflow_runs SET updated_at_utc=? WHERE run_id=?",
            (created_at, run_id),
        )
        return event_id

    @serialized
    def events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM workflow_events WHERE run_id=? ORDER BY sequence", (run_id,)).fetchall()
        return [dict(row) for row in rows]

    @serialized
    def verify_chain(self, run_id: str) -> bool:
        previous_hash = None
        for row in self.events(run_id):
            material = {"event_id": row["event_id"], "run_id": row["run_id"],
                "event_type": row["event_type"], "created_at_utc": row["created_at_utc"],
                "idempotency_key": row["idempotency_key"], "payload_json": row["payload_json"],
                "previous_hash": previous_hash}
            expected = hashlib.sha256(_json(material).encode("utf-8")).hexdigest()
            if row["previous_hash"] != previous_hash or row["event_hash"] != expected: return False
            previous_hash = row["event_hash"]
        return True
