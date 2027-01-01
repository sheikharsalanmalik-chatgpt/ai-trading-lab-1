"""Workflow health monitoring and phone-only notification outbox."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
import math
from typing import Protocol, Callable
from uuid import uuid4

from .observability import build_run_report
from .sqlite_support import new_lock, open_sqlite, record_schema_version, serialized
from .workflow import WorkflowLedger, WorkflowStatus


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("monitor clock must return an explicitly UTC datetime")
    return value.astimezone(timezone.utc)


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass(frozen=True)
class RunHealthSnapshot:
    run_id: str
    workflow_name: str
    status: str
    created_at_utc: str
    updated_at_utc: str
    last_event_at_utc: str
    duration_seconds: float
    event_count: int
    task_state_counts: dict[str, int]
    failed_task_messages: tuple[str, ...]
    recovery_required_task_ids: tuple[str, ...]
    expired_lease_count: int
    abandoned_lease_count: int
    chain_valid: bool


@dataclass(frozen=True)
class OperationalSummary:
    run_count: int
    status_counts: dict[str, int]
    task_state_counts: dict[str, int]
    failed_task_count: int
    recovery_required_task_count: int
    stale_running_run_ids: tuple[str, ...]
    average_duration_seconds: float
    stale_worker_instance_ids: tuple[str, ...]


class PhoneNotificationSink(Protocol):
    def send_phone_notification(
        self, notification_id: str, *, title: str, body: str, severity: str
    ) -> None: ...


class PhoneNotificationOutbox:
    """Durable phone-only outbox; no email or other channel is accepted."""

    def __init__(self, database: str = ":memory:", *, clock: Callable[[], datetime] | None = None):
        self._lock = new_lock()
        self.db = open_sqlite(database)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS atl_phone_notification_outbox(
            notification_id TEXT PRIMARY KEY,
            dedupe_key TEXT NOT NULL UNIQUE,
            run_id TEXT NOT NULL,
            channel TEXT NOT NULL CHECK(channel='PHONE'),
            severity TEXT NOT NULL CHECK(severity IN ('INFO','WARNING','ERROR','CRITICAL')),
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('PENDING','DELIVERED','FAILED')),
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at_utc TEXT NOT NULL,
            delivered_at_utc TEXT,
            last_error TEXT
        );
        CREATE TABLE IF NOT EXISTS atl_phone_notification_events(
            event_id TEXT PRIMARY KEY,
            notification_id TEXT NOT NULL REFERENCES atl_phone_notification_outbox(notification_id),
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at_utc TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS phone_notification_events_no_update
            BEFORE UPDATE ON atl_phone_notification_events
            BEGIN SELECT RAISE(ABORT,'notification events are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS phone_notification_events_no_delete
            BEFORE DELETE ON atl_phone_notification_events
            BEGIN SELECT RAISE(ABORT,'notification events are append-only'); END;
        """)
        self.db.commit()
        record_schema_version(
            self.db, component="phone_notification_outbox", version=1,
            description="durable phone-only notification outbox and append-only delivery events",
        )

    def _now(self) -> str:
        return _utc(self.clock()).isoformat().replace("+00:00", "Z")

    def _event(self, notification_id: str, event_type: str, payload: dict) -> None:
        self.db.execute("""
            INSERT INTO atl_phone_notification_events
                (event_id,notification_id,event_type,payload_json,created_at_utc)
            VALUES(?,?,?,?,?)
        """, (str(uuid4()), notification_id, event_type,
              json.dumps(payload, sort_keys=True, separators=(",", ":")), self._now()))

    @serialized
    def close(self) -> None:
        self.db.close()

    @serialized
    def enqueue(
        self, *, dedupe_key: str, run_id: str, severity: str, title: str, body: str
    ) -> str:
        if not all(isinstance(value, str) and value.strip() for value in (dedupe_key, run_id, title, body)):
            raise ValueError("notification identity and content are required")
        if severity not in ("INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError("invalid notification severity")
        notification_id = str(uuid4())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cursor = self.db.execute("""
                INSERT OR IGNORE INTO atl_phone_notification_outbox
                    (notification_id,dedupe_key,run_id,channel,severity,title,body,status,created_at_utc)
                VALUES(?,?,?,'PHONE',?,?,?,'PENDING',?)
            """, (notification_id, dedupe_key, run_id, severity, title, body, self._now()))
            row = self.db.execute(
                "SELECT notification_id FROM atl_phone_notification_outbox WHERE dedupe_key=?",
                (dedupe_key,),
            ).fetchone()
            actual_id = row["notification_id"]
            if cursor.rowcount == 1:
                self._event(actual_id, "ENQUEUED", {"severity": severity, "channel": "PHONE"})
        return actual_id

    @serialized
    def pending(self, *, limit: int = 100) -> list[dict]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        rows = self.db.execute("""
            SELECT notification_id,dedupe_key,run_id,channel,severity,title,body,status,attempts,created_at_utc
            FROM atl_phone_notification_outbox
            WHERE status='PENDING' ORDER BY created_at_utc, rowid LIMIT ?
        """, (limit,)).fetchall()
        return [dict(row) for row in rows]

    @serialized
    def mark_delivered(self, notification_id: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT status FROM atl_phone_notification_outbox WHERE notification_id=?",
                (notification_id,),
            ).fetchone()
            if row is None:
                raise KeyError(notification_id)
            if row["status"] == "DELIVERED":
                return
            if row["status"] != "PENDING":
                raise ValueError("only pending phone notifications can be marked delivered")
            now = self._now()
            self.db.execute("""
                UPDATE atl_phone_notification_outbox
                SET status='DELIVERED',delivered_at_utc=?,attempts=attempts+1
                WHERE notification_id=?
            """, (now, notification_id))
            self._event(notification_id, "DELIVERED", {"delivered_at_utc": now})

    @serialized
    def mark_failed(self, notification_id: str, error: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT status FROM atl_phone_notification_outbox WHERE notification_id=?",
                (notification_id,),
            ).fetchone()
            if row is None:
                raise KeyError(notification_id)
            if row["status"] != "PENDING":
                raise ValueError("only pending phone notifications can be marked failed")
            self.db.execute("""
                UPDATE atl_phone_notification_outbox
                SET status='FAILED',attempts=attempts+1,last_error=?
                WHERE notification_id=?
            """, (str(error)[:1000], notification_id))
            self._event(notification_id, "FAILED", {"error": str(error)[:1000]})

    @serialized
    def retry_failed(self, notification_id: str, *, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("retry reason is required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT status FROM atl_phone_notification_outbox WHERE notification_id=?",
                (notification_id,),
            ).fetchone()
            if row is None:
                raise KeyError(notification_id)
            if row["status"] != "FAILED":
                raise ValueError("only failed phone notifications can be retried")
            self.db.execute("""
                UPDATE atl_phone_notification_outbox SET status='PENDING',last_error=NULL
                WHERE notification_id=?
            """, (notification_id,))
            self._event(notification_id, "RETRY_REQUESTED", {"reason": reason})

    @serialized
    def dispatch_pending(self, sink: PhoneNotificationSink, *, limit: int = 100) -> dict[str, int]:
        delivered = failed = 0
        for item in self.pending(limit=limit):
            try:
                sink.send_phone_notification(
                    item["notification_id"], title=item["title"],
                    body=item["body"], severity=item["severity"],
                )
            except Exception as exc:
                self.mark_failed(item["notification_id"], f"{type(exc).__name__}: {exc}")
                failed += 1
            else:
                self.mark_delivered(item["notification_id"])
                delivered += 1
        return {"delivered": delivered, "failed": failed}

    @serialized
    def get(self, notification_id: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM atl_phone_notification_outbox WHERE notification_id=?",
            (notification_id,),
        ).fetchone()
        if row is None:
            raise KeyError(notification_id)
        return dict(row)

    @serialized
    def events(self, notification_id: str) -> list[dict]:
        rows = self.db.execute("""
            SELECT event_id,event_type,payload_json,created_at_utc
            FROM atl_phone_notification_events WHERE notification_id=? ORDER BY rowid
        """, (notification_id,)).fetchall()
        return [
            {"event_id": row["event_id"], "event_type": row["event_type"],
             "payload": json.loads(row["payload_json"]), "created_at_utc": row["created_at_utc"]}
            for row in rows
        ]


class WorkerHeartbeatRegistry:
    """Durable worker-instance heartbeat registry; workers must call heartbeat periodically."""

    def __init__(self, database: str = ":memory:", *, clock: Callable[[], datetime] | None = None):
        self._lock = new_lock()
        self.db = open_sqlite(database)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS atl_worker_heartbeats(
            worker_id TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('RUNNING','STOPPED')),
            last_seen_at_utc TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            PRIMARY KEY(worker_id,instance_id)
        );
        CREATE TABLE IF NOT EXISTS atl_worker_heartbeat_events(
            event_id TEXT PRIMARY KEY,
            worker_id TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at_utc TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS worker_heartbeat_events_no_update
            BEFORE UPDATE ON atl_worker_heartbeat_events
            BEGIN SELECT RAISE(ABORT,'worker heartbeat events are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS worker_heartbeat_events_no_delete
            BEFORE DELETE ON atl_worker_heartbeat_events
            BEGIN SELECT RAISE(ABORT,'worker heartbeat events are append-only'); END;
        """)
        self.db.commit()
        record_schema_version(
            self.db, component="worker_heartbeat_registry", version=1,
            description="durable worker-instance heartbeat state and append-only events",
        )

    def _now(self) -> str:
        return _utc(self.clock()).isoformat().replace("+00:00", "Z")

    @serialized
    def close(self) -> None:
        self.db.close()

    @serialized
    def heartbeat(
        self, worker_id: str, instance_id: str, *, metadata: dict | None = None
    ) -> None:
        if not all(isinstance(value, str) and value.strip() for value in (worker_id, instance_id)):
            raise ValueError("worker_id and instance_id are required")
        metadata = metadata or {}
        if not isinstance(metadata, dict):
            raise ValueError("worker heartbeat metadata must be an object")
        encoded = json.dumps(metadata, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > 16 * 1024:
            raise ValueError("worker heartbeat metadata exceeds 16 KiB")
        now = self._now()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.db.execute(
                "SELECT status FROM atl_worker_heartbeats WHERE worker_id=? AND instance_id=?",
                (worker_id, instance_id),
            ).fetchone()
            self.db.execute("""
                INSERT INTO atl_worker_heartbeats
                    (worker_id,instance_id,status,last_seen_at_utc,metadata_json)
                VALUES(?,?,'RUNNING',?,?)
                ON CONFLICT(worker_id,instance_id) DO UPDATE SET
                    status='RUNNING',last_seen_at_utc=excluded.last_seen_at_utc,
                    metadata_json=excluded.metadata_json
            """, (worker_id, instance_id, now, encoded))
            event_type = "STARTED" if previous is None or previous["status"] == "STOPPED" else "HEARTBEAT"
            self.db.execute("""
                INSERT INTO atl_worker_heartbeat_events
                    (event_id,worker_id,instance_id,event_type,payload_json,created_at_utc)
                VALUES(?,?,?,?,?,?)
            """, (str(uuid4()), worker_id, instance_id, event_type, encoded, now))

    @serialized
    def mark_stopped(self, worker_id: str, instance_id: str, *, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("stop reason is required")
        now = self._now()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cursor = self.db.execute("""
                UPDATE atl_worker_heartbeats SET status='STOPPED',last_seen_at_utc=?
                WHERE worker_id=? AND instance_id=? AND status='RUNNING'
            """, (now, worker_id, instance_id))
            if cursor.rowcount == 0:
                raise KeyError(f"running worker instance not found: {worker_id}/{instance_id}")
            self.db.execute("""
                INSERT INTO atl_worker_heartbeat_events
                    (event_id,worker_id,instance_id,event_type,payload_json,created_at_utc)
                VALUES(?,?,?,'STOPPED',?,?)
            """, (str(uuid4()), worker_id, instance_id,
                  json.dumps({"reason": reason}, sort_keys=True), now))

    @serialized
    def stale_instances(self, *, older_than_seconds: float = 60) -> list[dict]:
        if (
            not isinstance(older_than_seconds, (int, float))
            or isinstance(older_than_seconds, bool)
            or not math.isfinite(float(older_than_seconds))
            or older_than_seconds <= 0
        ):
            raise ValueError("older_than_seconds must be a finite positive number")
        now = _utc(self.clock())
        rows = self.db.execute("""
            SELECT worker_id,instance_id,status,last_seen_at_utc,metadata_json
            FROM atl_worker_heartbeats WHERE status='RUNNING'
            ORDER BY last_seen_at_utc
        """).fetchall()
        result = []
        for row in rows:
            age = (now - _parse(row["last_seen_at_utc"])).total_seconds()
            if age >= older_than_seconds:
                result.append({
                    "worker_id": row["worker_id"], "instance_id": row["instance_id"],
                    "status": row["status"], "last_seen_at_utc": row["last_seen_at_utc"],
                    "age_seconds": age, "metadata": json.loads(row["metadata_json"]),
                })
        return result

    @serialized
    def list_instances(self) -> list[dict]:
        rows = self.db.execute("""
            SELECT worker_id,instance_id,status,last_seen_at_utc,metadata_json
            FROM atl_worker_heartbeats ORDER BY worker_id,instance_id
        """).fetchall()
        return [{
            "worker_id": row["worker_id"], "instance_id": row["instance_id"],
            "status": row["status"], "last_seen_at_utc": row["last_seen_at_utc"],
            "metadata": json.loads(row["metadata_json"]),
        } for row in rows]


class WorkflowMonitor:
    """Health snapshots, stale-run detection and phone-only alert generation."""

    def __init__(
        self,
        ledger: WorkflowLedger,
        outbox: PhoneNotificationOutbox,
        *,
        clock: Callable[[], datetime] | None = None,
        worker_heartbeats: WorkerHeartbeatRegistry | None = None,
    ) -> None:
        self.ledger = ledger
        self.outbox = outbox
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.worker_heartbeats = worker_heartbeats

    def snapshot(self, run_id: str) -> RunHealthSnapshot:
        run = self.ledger.get_run(run_id)
        events = self.ledger.events(run_id)
        report = build_run_report(self.ledger, run_id)
        now = _utc(self.clock())
        created = _parse(run.created_at_utc)
        updated = _parse(run.updated_at_utc)
        last_event = events[-1]["created_at_utc"] if events else run.updated_at_utc
        duration_end = updated if run.status is not WorkflowStatus.RUNNING else now
        failures = tuple(
            f"{payload.get('error_type','Error')}: {payload.get('message','')}"
            for event in events if event["event_type"] == "task.failed"
            for payload in (json.loads(event["payload_json"]),)
        )
        recovery_ids = tuple(sorted({
            json.loads(event["payload_json"]).get("task_id")
            for event in events if (
                event["event_type"] in ("task.recovery_required", "recovery.manual_review_required")
                or (
                    event["event_type"] == "recovery.decision"
                    and json.loads(event["payload_json"]).get("action") == "MANUAL_REVIEW"
                )
            )
        } - {None}))
        return RunHealthSnapshot(
            run_id=run.run_id, workflow_name=run.workflow_name, status=run.status.value,
            created_at_utc=run.created_at_utc, updated_at_utc=run.updated_at_utc,
            last_event_at_utc=last_event,
            duration_seconds=max(0.0, (duration_end - created).total_seconds()),
            event_count=report.event_count, task_state_counts=report.task_states,
            failed_task_messages=failures, recovery_required_task_ids=recovery_ids,
            expired_lease_count=report.event_types.get("task.lease_expired", 0),
            abandoned_lease_count=report.event_types.get("task.lease_abandoned", 0),
            chain_valid=report.chain_valid,
        )

    def stale_runs(self, *, older_than_seconds: float = 300) -> tuple[str, ...]:
        if (
            not isinstance(older_than_seconds, (int, float))
            or isinstance(older_than_seconds, bool)
            or not math.isfinite(float(older_than_seconds))
            or older_than_seconds <= 0
        ):
            raise ValueError("older_than_seconds must be a finite positive number")
        now = _utc(self.clock())
        return tuple(
            run.run_id for run in self.ledger.list_runs(status=WorkflowStatus.RUNNING, limit=1000)
            if (now - _parse(run.updated_at_utc)).total_seconds() >= older_than_seconds
        )

    def stale_worker_instances(self, *, older_than_seconds: float = 60) -> tuple[str, ...]:
        if self.worker_heartbeats is None:
            return ()
        return tuple(
            f"{item['worker_id']}/{item['instance_id']}"
            for item in self.worker_heartbeats.stale_instances(older_than_seconds=older_than_seconds)
        )

    def summary(
        self, *, limit: int = 100, stale_after_seconds: float = 300,
        stale_worker_after_seconds: float = 60,
    ) -> OperationalSummary:
        runs = self.ledger.list_runs(limit=limit)
        status_counts: dict[str, int] = {}
        task_counts: dict[str, int] = {}
        failed = recovery = 0
        durations = []
        for run in runs:
            status_counts[run.status.value] = status_counts.get(run.status.value, 0) + 1
            snap = self.snapshot(run.run_id)
            durations.append(snap.duration_seconds)
            for state, count in snap.task_state_counts.items():
                task_counts[state] = task_counts.get(state, 0) + count
            failed += snap.task_state_counts.get("FAILED", 0)
            recovery += (
                snap.task_state_counts.get("RECOVERY_REQUIRED", 0)
                + snap.task_state_counts.get("MANUAL_REVIEW", 0)
            )
        average = sum(durations) / len(durations) if durations else 0.0
        return OperationalSummary(
            run_count=len(runs), status_counts=status_counts, task_state_counts=task_counts,
            failed_task_count=failed, recovery_required_task_count=recovery,
            stale_running_run_ids=self.stale_runs(older_than_seconds=stale_after_seconds),
            average_duration_seconds=average,
            stale_worker_instance_ids=self.stale_worker_instances(
                older_than_seconds=stale_worker_after_seconds
            ),
        )

    def enqueue_phone_alerts(
        self, *, limit: int = 100, stale_after_seconds: float = 300,
        stale_worker_after_seconds: float = 60,
    ) -> tuple[str, ...]:
        created = []
        stale_ids = set(self.stale_runs(older_than_seconds=stale_after_seconds))
        stale_workers = (
            self.worker_heartbeats.stale_instances(older_than_seconds=stale_worker_after_seconds)
            if self.worker_heartbeats is not None else []
        )
        for worker in stale_workers:
            worker_ref = f"{worker['worker_id']}/{worker['instance_id']}"
            created.append(self.outbox.enqueue(
                dedupe_key=f"worker-stale:{worker_ref}:{worker['last_seen_at_utc']}",
                run_id=f"worker:{worker_ref}", severity="CRITICAL",
                title="AI Trading Lab worker heartbeat missing",
                body=(
                    f"worker={worker['worker_id']} | instance={worker['instance_id']} | "
                    f"last_seen={worker['last_seen_at_utc']} | age_seconds={int(worker['age_seconds'])}"
                ),
            ))
        for run in self.ledger.list_runs(limit=limit):
            snapshot = self.snapshot(run.run_id)
            lease_problem = snapshot.expired_lease_count > 0 or snapshot.abandoned_lease_count > 0
            stale = run.run_id in stale_ids
            if snapshot.status not in ("FAILED", "PARTIAL", "RECOVERY_REQUIRED") and not lease_problem and not stale:
                continue
            severity = (
                "CRITICAL" if snapshot.status == "RECOVERY_REQUIRED" or lease_problem
                else "ERROR" if snapshot.status == "FAILED"
                else "WARNING"
            )
            title = "AI Trading Lab workflow needs attention"
            body = (
                f"{snapshot.workflow_name} | run={snapshot.run_id} | status={snapshot.status} | "
                f"failed_tasks={snapshot.task_state_counts.get('FAILED',0)} | "
                f"recovery_required={len(snapshot.recovery_required_task_ids)} | "
                f"expired_leases={snapshot.expired_lease_count} | abandoned_leases={snapshot.abandoned_lease_count} | stale_running={stale}"
            )
            latest_event_id = self.ledger.events(run.run_id)[-1]["event_id"]
            notification_id = self.outbox.enqueue(
                dedupe_key=f"{run.run_id}:{latest_event_id}:{snapshot.status}",
                run_id=run.run_id, severity=severity, title=title, body=body,
            )
            created.append(notification_id)
        return tuple(created)
