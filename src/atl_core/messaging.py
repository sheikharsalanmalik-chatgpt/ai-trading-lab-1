"""SQLite reference message bus with fan-out, leases, retries and dead letters.

Delivery is at-least-once. Consumers must make their own processing idempotent.
Pass a file-backed database path for persistence across process restarts; the
default in-memory database is intended for tests and short-lived local use.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
from typing import Iterable
from .sqlite_support import new_lock, open_sqlite, record_schema_version, serialized

from .contracts import HandoffEnvelope, canonical_json


class MessageConflict(ValueError):
    """An idempotency key or event identity was reused for different content."""


class DeliveryStatus(str, Enum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    DEAD_LETTERED = "DEAD_LETTERED"


@dataclass(frozen=True)
class Delivery:
    message_id: str
    consumer_id: str
    sequence: int
    status: DeliveryStatus
    attempt_count: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at_utc: str | None
    available_at_utc: str
    last_error: str | None
    envelope: HandoffEnvelope


def _parse_utc(value: str, field: str = "timestamp") -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field} must be explicitly UTC")
    return parsed.astimezone(timezone.utc)


def _format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _decode_envelope(value: str) -> HandoffEnvelope:
    data = json.loads(value)
    for field in ("evidence_refs", "warnings", "lineage_refs"):
        data[field] = tuple(data.get(field) or ())
    return HandoffEnvelope(**data)


class MessageBus:
    """Durable-in-process fan-out queue; SQLite is a local reference backend."""

    def __init__(self, database: str = ":memory:", *, clock=None) -> None:
        self._lock = new_lock()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._db = open_sqlite(database)
        self._initialize()

    @serialized
    def close(self) -> None:
        self._db.close()

    def _now_datetime(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("bus clock must return an explicitly UTC datetime")
        return value.astimezone(timezone.utc)

    def _now_utc(self) -> str:
        return _format_utc(self._now_datetime())

    def _initialize(self) -> None:
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS bus_messages (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL UNIQUE,
            producer_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            envelope_json TEXT NOT NULL,
            published_at_utc TEXT NOT NULL,
            UNIQUE(producer_id, idempotency_key)
        );
        CREATE TABLE IF NOT EXISTS bus_subscriptions (
            consumer_id TEXT PRIMARY KEY,
            record_types_json TEXT NOT NULL,
            source_engines_json TEXT NOT NULL,
            max_attempts INTEGER NOT NULL CHECK(max_attempts > 0),
            created_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bus_deliveries (
            delivery_id TEXT PRIMARY KEY,
            consumer_id TEXT NOT NULL REFERENCES bus_subscriptions(consumer_id),
            message_id TEXT NOT NULL REFERENCES bus_messages(message_id),
            status TEXT NOT NULL CHECK(status IN ('PENDING','IN_FLIGHT','ACKNOWLEDGED','DEAD_LETTERED')),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
            max_attempts INTEGER NOT NULL CHECK(max_attempts > 0),
            available_at_utc TEXT NOT NULL,
            lease_owner TEXT,
            lease_expires_at_utc TEXT,
            last_error TEXT,
            acknowledged_at_utc TEXT,
            UNIQUE(consumer_id, message_id)
        );
        CREATE INDEX IF NOT EXISTS bus_deliveries_ready
            ON bus_deliveries(consumer_id, status, available_at_utc);
        CREATE TABLE IF NOT EXISTS bus_delivery_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            consumer_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            worker_id TEXT,
            details_json TEXT NOT NULL,
            FOREIGN KEY(consumer_id, message_id)
                REFERENCES bus_deliveries(consumer_id, message_id)
        );
        CREATE TRIGGER IF NOT EXISTS bus_messages_no_update
            BEFORE UPDATE ON bus_messages BEGIN SELECT RAISE(ABORT,'messages are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS bus_messages_no_delete
            BEFORE DELETE ON bus_messages BEGIN SELECT RAISE(ABORT,'messages are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS bus_delivery_events_no_update
            BEFORE UPDATE ON bus_delivery_events BEGIN SELECT RAISE(ABORT,'delivery events are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS bus_delivery_events_no_delete
            BEFORE DELETE ON bus_delivery_events BEGIN SELECT RAISE(ABORT,'delivery events are append-only'); END;
        """)
        self._db.commit()
        record_schema_version(self._db, component="message_bus", version=1, description="fan-out delivery leases, retries and dead-letter queue")

    @staticmethod
    def _matches(record_types: tuple[str, ...], source_engines: tuple[str, ...],
                 envelope: HandoffEnvelope) -> bool:
        return (
            (not record_types or envelope.record_type in record_types)
            and (not source_engines or envelope.source_engine in source_engines)
        )

    @serialized
    def subscribe(
        self,
        consumer_id: str,
        *,
        record_types: Iterable[str] = (),
        source_engines: Iterable[str] = (),
        replay_from_sequence: int | None = None,
        max_attempts: int = 5,
    ) -> int:
        if not isinstance(consumer_id, str) or not consumer_id.strip():
            raise ValueError("consumer_id is required")
        if isinstance(record_types, str) or isinstance(source_engines, str):
            raise ValueError("subscription filters must be iterables of strings, not a single string")
        types = tuple(sorted(set(record_types)))
        engines = tuple(sorted(set(source_engines)))
        if any(not isinstance(x, str) or not x.strip() for x in types + engines):
            raise ValueError("subscription filters must contain non-empty strings")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        now = self._now_utc()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if replay_from_sequence is None:
                row = self._db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM bus_messages").fetchone()
                start_sequence = int(row[0])
            else:
                if not isinstance(replay_from_sequence, int) or isinstance(replay_from_sequence, bool) or replay_from_sequence < 1:
                    raise ValueError("replay_from_sequence must be a positive integer")
                start_sequence = replay_from_sequence
            self._db.execute("""
                INSERT INTO bus_subscriptions
                    (consumer_id,record_types_json,source_engines_json,max_attempts,created_at_utc)
                VALUES (?,?,?,?,?)
                ON CONFLICT(consumer_id) DO UPDATE SET
                    record_types_json=excluded.record_types_json,
                    source_engines_json=excluded.source_engines_json,
                    max_attempts=excluded.max_attempts
            """, (consumer_id, json.dumps(types), json.dumps(engines), max_attempts, now))
            rows = self._db.execute(
                "SELECT message_id,envelope_json FROM bus_messages WHERE sequence>=? ORDER BY sequence",
                (start_sequence,),
            ).fetchall()
            for row in rows:
                envelope = _decode_envelope(row["envelope_json"])
                if self._matches(types, engines, envelope):
                    self._insert_delivery(consumer_id, row["message_id"], max_attempts, now)
        return start_sequence

    @serialized
    def publish(self, envelope: HandoffEnvelope, *, idempotency_key: str) -> str:
        if not isinstance(envelope, HandoffEnvelope):
            raise TypeError("publish accepts only HandoffEnvelope records")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key is required")
        published = self._now_utc()
        encoded = canonical_json(envelope)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = self._db.execute("""
                SELECT message_id,envelope_json FROM bus_messages
                WHERE producer_id=? AND idempotency_key=?
            """, (envelope.source_engine, idempotency_key)).fetchone()
            if existing:
                if existing["message_id"] != envelope.event_id or existing["envelope_json"] != encoded:
                    raise MessageConflict("producer idempotency key already exists with different content")
                return existing["message_id"]
            same_id = self._db.execute(
                "SELECT envelope_json FROM bus_messages WHERE message_id=?", (envelope.event_id,)
            ).fetchone()
            if same_id:
                raise MessageConflict("message_id already exists under a different publish identity")
            self._db.execute("""
                INSERT INTO bus_messages(message_id,producer_id,idempotency_key,envelope_json,published_at_utc)
                VALUES (?,?,?,?,?)
            """, (envelope.event_id, envelope.source_engine, idempotency_key, encoded, published))
            subscriptions = self._db.execute("SELECT * FROM bus_subscriptions ORDER BY consumer_id").fetchall()
            for subscription in subscriptions:
                types = tuple(json.loads(subscription["record_types_json"]))
                engines = tuple(json.loads(subscription["source_engines_json"]))
                if self._matches(types, engines, envelope):
                    self._insert_delivery(
                        subscription["consumer_id"], envelope.event_id,
                        subscription["max_attempts"], published,
                    )
        return envelope.event_id

    def _insert_delivery(self, consumer_id: str, message_id: str,
                         max_attempts: int, available_at_utc: str) -> None:
        import uuid
        self._db.execute("""
            INSERT OR IGNORE INTO bus_deliveries
                (delivery_id,consumer_id,message_id,status,attempts,max_attempts,available_at_utc)
            VALUES (?,?,?,'PENDING',0,?,?)
        """, (str(uuid.uuid4()), consumer_id, message_id, max_attempts, available_at_utc))
        row = self._db.execute(
            "SELECT 1 FROM bus_delivery_events WHERE consumer_id=? AND message_id=? LIMIT 1",
            (consumer_id, message_id),
        ).fetchone()
        if row is None:
            self._record_event(consumer_id, message_id, "DELIVERY_QUEUED", available_at_utc, None, {})

    def _record_event(self, consumer_id: str, message_id: str, event_type: str,
                      at_utc: str, worker_id: str | None, details: dict) -> None:
        self._db.execute("""
            INSERT INTO bus_delivery_events
                (consumer_id,message_id,event_type,created_at_utc,worker_id,details_json)
            VALUES (?,?,?,?,?,?)
        """, (consumer_id, message_id, event_type, at_utc, worker_id,
              json.dumps(details, sort_keys=True, separators=(",", ":"), allow_nan=False)))

    @serialized
    def claim(
        self,
        consumer_id: str,
        *,
        worker_id: str,
        lease_seconds: int = 60,
        limit: int = 1,
    ) -> list[Delivery]:
        if not consumer_id or not worker_id:
            raise ValueError("consumer_id and worker_id are required")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds < 1:
            raise ValueError("lease_seconds must be a positive integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        now_dt = self._now_datetime()
        now = _format_utc(now_dt)
        expires = _format_utc(now_dt + timedelta(seconds=lease_seconds))
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            sub = self._db.execute(
                "SELECT 1 FROM bus_subscriptions WHERE consumer_id=?", (consumer_id,)
            ).fetchone()
            if sub is None:
                raise KeyError(consumer_id)
            expired = self._db.execute("""
                SELECT message_id,attempts,max_attempts FROM bus_deliveries
                WHERE consumer_id=? AND status='IN_FLIGHT' AND lease_expires_at_utc<=?
            """, (consumer_id, now)).fetchall()
            for row in expired:
                if row["attempts"] >= row["max_attempts"]:
                    self._db.execute("""
                        UPDATE bus_deliveries SET status='DEAD_LETTERED',lease_owner=NULL,
                            lease_expires_at_utc=NULL,last_error=COALESCE(last_error,'lease_expired')
                        WHERE consumer_id=? AND message_id=?
                    """, (consumer_id, row["message_id"]))
                    event_type = "DELIVERY_DEAD_LETTERED"
                else:
                    self._db.execute("""
                        UPDATE bus_deliveries SET status='PENDING',available_at_utc=?,
                            lease_owner=NULL,lease_expires_at_utc=NULL,last_error='lease_expired'
                        WHERE consumer_id=? AND message_id=?
                    """, (now, consumer_id, row["message_id"]))
                    event_type = "LEASE_EXPIRED_REQUEUED"
                self._record_event(consumer_id, row["message_id"], event_type, now, None,
                                   {"attempts": row["attempts"]})
            rows = self._db.execute("""
                SELECT d.message_id,d.attempts,d.max_attempts
                FROM bus_deliveries d JOIN bus_messages m ON m.message_id=d.message_id
                WHERE d.consumer_id=? AND d.status='PENDING' AND d.available_at_utc<=?
                ORDER BY m.sequence ASC LIMIT ?
            """, (consumer_id, now, limit)).fetchall()
            claimed = []
            for row in rows:
                attempts = row["attempts"] + 1
                self._db.execute("""
                    UPDATE bus_deliveries SET status='IN_FLIGHT',attempts=?,
                        lease_owner=?,lease_expires_at_utc=?,last_error=NULL
                    WHERE consumer_id=? AND message_id=? AND status='PENDING'
                """, (attempts, worker_id, expires, consumer_id, row["message_id"]))
                self._record_event(consumer_id, row["message_id"], "DELIVERY_CLAIMED",
                                   now, worker_id, {"attempt": attempts, "lease_expires_at_utc": expires})
                claimed.append(row["message_id"])
            return [self._get_delivery(consumer_id, message_id) for message_id in claimed]

    @serialized
    def acknowledge(self, consumer_id: str, message_id: str, *, worker_id: str) -> bool:
        now = self._now_utc()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._delivery_row(consumer_id, message_id)
            if row["status"] == DeliveryStatus.ACKNOWLEDGED.value:
                return True
            self._assert_active_lease(row, worker_id, now)
            self._db.execute("""
                UPDATE bus_deliveries SET status='ACKNOWLEDGED',acknowledged_at_utc=?,
                    lease_owner=NULL,lease_expires_at_utc=NULL
                WHERE consumer_id=? AND message_id=?
            """, (now, consumer_id, message_id))
            self._record_event(consumer_id, message_id, "DELIVERY_ACKNOWLEDGED", now,
                               worker_id, {"attempts": row["attempts"]})
        return True

    @serialized
    def reject(
        self,
        consumer_id: str,
        message_id: str,
        *,
        worker_id: str,
        error: str,
        retry_delay_seconds: int = 0,
    ) -> DeliveryStatus:
        if not isinstance(error, str) or not error.strip():
            raise ValueError("error is required")
        if not isinstance(retry_delay_seconds, int) or isinstance(retry_delay_seconds, bool) or retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must be a non-negative integer")
        now_dt = self._now_datetime()
        now = _format_utc(now_dt)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._delivery_row(consumer_id, message_id)
            self._assert_active_lease(row, worker_id, now)
            if row["attempts"] >= row["max_attempts"]:
                status = DeliveryStatus.DEAD_LETTERED
                available = row["available_at_utc"]
                owner = None
                expiry = None
                event_type = "DELIVERY_DEAD_LETTERED"
            else:
                status = DeliveryStatus.PENDING
                available = _format_utc(now_dt + timedelta(seconds=retry_delay_seconds))
                owner = None
                expiry = None
                event_type = "DELIVERY_RETRY_SCHEDULED"
            self._db.execute("""
                UPDATE bus_deliveries SET status=?,available_at_utc=?,lease_owner=?,
                    lease_expires_at_utc=?,last_error=?
                WHERE consumer_id=? AND message_id=?
            """, (status.value, available, owner, expiry, error, consumer_id, message_id))
            self._record_event(consumer_id, message_id, event_type, now, worker_id,
                               {"attempts": row["attempts"], "error": error,
                                "available_at_utc": available})
        return status

    @serialized
    def redrive(self, consumer_id: str, message_id: str, *, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("redrive reason is required")
        now = self._now_utc()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._delivery_row(consumer_id, message_id)
            if row["status"] != DeliveryStatus.DEAD_LETTERED.value:
                raise ValueError("only dead-lettered deliveries can be redriven")
            self._db.execute("""
                UPDATE bus_deliveries SET status='PENDING',attempts=0,available_at_utc=?,
                    lease_owner=NULL,lease_expires_at_utc=NULL,last_error=NULL,acknowledged_at_utc=NULL
                WHERE consumer_id=? AND message_id=?
            """, (now, consumer_id, message_id))
            self._record_event(consumer_id, message_id, "DELIVERY_REDRIVEN", now, None,
                               {"reason": reason})
    
    @serialized
    def dead_letters(self, consumer_id: str | None = None) -> list[Delivery]:
        if consumer_id is None:
            rows = self._db.execute("""
                SELECT consumer_id,message_id FROM bus_deliveries
                WHERE status='DEAD_LETTERED' ORDER BY rowid
            """).fetchall()
        else:
            rows = self._db.execute("""
                SELECT consumer_id,message_id FROM bus_deliveries
                WHERE consumer_id=? AND status='DEAD_LETTERED' ORDER BY rowid
            """, (consumer_id,)).fetchall()
        return [self._get_delivery(row["consumer_id"], row["message_id"]) for row in rows]

    @serialized
    def delivery_events(self, consumer_id: str, message_id: str) -> list[dict]:
        rows = self._db.execute("""
            SELECT * FROM bus_delivery_events
            WHERE consumer_id=? AND message_id=? ORDER BY sequence
        """, (consumer_id, message_id)).fetchall()
        return [dict(row) for row in rows]

    def _delivery_row(self, consumer_id: str, message_id: str):
        row = self._db.execute("""
            SELECT d.*,m.sequence,m.envelope_json FROM bus_deliveries d
            JOIN bus_messages m ON m.message_id=d.message_id
            WHERE d.consumer_id=? AND d.message_id=?
        """, (consumer_id, message_id)).fetchone()
        if row is None:
            raise KeyError((consumer_id, message_id))
        return row

    def _assert_active_lease(self, row, worker_id: str, now_utc: str) -> None:
        if row["status"] != DeliveryStatus.IN_FLIGHT.value:
            raise ValueError("delivery is not in flight")
        if row["lease_owner"] != worker_id:
            raise PermissionError("worker does not own this delivery lease")
        expiry = _parse_utc(row["lease_expires_at_utc"], "lease_expires_at_utc")
        if expiry <= _parse_utc(now_utc, "now_utc"):
            raise TimeoutError("delivery lease has expired")

    def _get_delivery(self, consumer_id: str, message_id: str) -> Delivery:
        row = self._delivery_row(consumer_id, message_id)
        return Delivery(
            message_id=row["message_id"],
            consumer_id=row["consumer_id"],
            sequence=row["sequence"],
            status=DeliveryStatus(row["status"]),
            attempt_count=row["attempts"],
            max_attempts=row["max_attempts"],
            lease_owner=row["lease_owner"],
            lease_expires_at_utc=row["lease_expires_at_utc"],
            available_at_utc=row["available_at_utc"],
            last_error=row["last_error"],
            envelope=_decode_envelope(row["envelope_json"]),
        )
