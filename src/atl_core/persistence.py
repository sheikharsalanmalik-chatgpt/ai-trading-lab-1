"""File-backed SQLite registry with immutable version snapshots and evidence records."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from .quality import FreshnessProfile, QualityEvidence
from .registry import SourceRecord
from .sqlite_support import new_lock, open_sqlite, record_schema_version, serialized


def _canonical(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


class RegistryStore:
    """Shared local-file registry; pass one database path to all collaborating workers."""

    def __init__(self, database: str = ":memory:"):
        self._lock = new_lock()
        self.db = open_sqlite(database)
        self._initialize()

    def _initialize(self) -> None:
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(
            source_id TEXT PRIMARY KEY, record_json TEXT NOT NULL,
            version INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS freshness_profiles(
            profile_id TEXT PRIMARY KEY, record_json TEXT NOT NULL, version INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS source_versions(
            source_id TEXT NOT NULL REFERENCES sources(source_id),
            version INTEGER NOT NULL, record_json TEXT NOT NULL,
            change_note TEXT NOT NULL, record_hash TEXT NOT NULL,
            created_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(source_id,version)
        );
        CREATE TABLE IF NOT EXISTS freshness_profile_versions(
            profile_id TEXT NOT NULL REFERENCES freshness_profiles(profile_id),
            version INTEGER NOT NULL, record_json TEXT NOT NULL,
            change_note TEXT NOT NULL, record_hash TEXT NOT NULL,
            created_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(profile_id,version)
        );
        CREATE TABLE IF NOT EXISTS evidence(
            evidence_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id),
            record_json TEXT NOT NULL, content_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence
            BEGIN SELECT RAISE(ABORT,'evidence is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence
            BEGIN SELECT RAISE(ABORT,'evidence is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS source_versions_no_update BEFORE UPDATE ON source_versions
            BEGIN SELECT RAISE(ABORT,'source versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS source_versions_no_delete BEFORE DELETE ON source_versions
            BEGIN SELECT RAISE(ABORT,'source versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS freshness_versions_no_update BEFORE UPDATE ON freshness_profile_versions
            BEGIN SELECT RAISE(ABORT,'freshness profile versions are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS freshness_versions_no_delete BEFORE DELETE ON freshness_profile_versions
            BEGIN SELECT RAISE(ABORT,'freshness profile versions are immutable'); END;
        """)
        # Backfill version 1+ current rows from pre-history databases without rewriting them.
        for row in self.db.execute("SELECT source_id,record_json,version FROM sources").fetchall():
            self.db.execute("""
                INSERT OR IGNORE INTO source_versions
                    (source_id,version,record_json,change_note,record_hash)
                VALUES (?,?,?,?,?)
            """, (row["source_id"], row["version"], row["record_json"],
                  "legacy_current_snapshot", _digest(row["record_json"])))
        for row in self.db.execute("SELECT profile_id,record_json,version FROM freshness_profiles").fetchall():
            self.db.execute("""
                INSERT OR IGNORE INTO freshness_profile_versions
                    (profile_id,version,record_json,change_note,record_hash)
                VALUES (?,?,?,?,?)
            """, (row["profile_id"], row["version"], row["record_json"],
                  "legacy_current_snapshot", _digest(row["record_json"])))
        self.db.commit()
        record_schema_version(self.db, component="registry_store", version=2, description="immutable source and freshness profile version history with rollback")

    @serialized
    def close(self):
        self.db.close()

    @serialized
    def put_source(
        self,
        source: SourceRecord,
        *,
        expected_version: int | None = None,
        change_note: str = "update",
    ) -> int:
        if not isinstance(source, SourceRecord):
            raise TypeError("source must be a SourceRecord")
        if not isinstance(change_note, str) or not change_note.strip():
            raise ValueError("change_note is required")
        record = _canonical(asdict(source))
        record_hash = _digest(record)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT record_json,version FROM sources WHERE source_id=?", (source.source_id,)
            ).fetchone()
            if row is None:
                if expected_version not in (None, 0):
                    raise ValueError("source version conflict")
                version = 1
                self.db.execute(
                    "INSERT INTO sources(source_id,record_json,version) VALUES(?,?,?)",
                    (source.source_id, record, version),
                )
            else:
                if expected_version != row["version"]:
                    raise ValueError("source version conflict")
                version = row["version"] + 1
                self.db.execute(
                    "UPDATE sources SET record_json=?,version=?,updated_at=CURRENT_TIMESTAMP WHERE source_id=?",
                    (record, version, source.source_id),
                )
            self.db.execute("""
                INSERT INTO source_versions(source_id,version,record_json,change_note,record_hash)
                VALUES(?,?,?,?,?)
            """, (source.source_id, version, record, change_note, record_hash))
        return version

    @serialized
    def get_source_record(self, source_id: str) -> dict:
        row = self.db.execute(
            "SELECT record_json,version FROM sources WHERE source_id=?", (source_id,)
        ).fetchone()
        if row is None:
            raise KeyError(source_id)
        return {"record": json.loads(row["record_json"]), "version": row["version"]}

    @serialized
    def get_source_version(self, source_id: str, version: int) -> dict:
        row = self.db.execute("""
            SELECT record_json,version,change_note,record_hash,created_at_utc
            FROM source_versions WHERE source_id=? AND version=?
        """, (source_id, version)).fetchone()
        if row is None:
            raise KeyError((source_id, version))
        return {
            "record": json.loads(row["record_json"]), "version": row["version"],
            "change_note": row["change_note"], "record_hash": row["record_hash"],
            "created_at_utc": row["created_at_utc"],
        }

    @serialized
    def list_source_versions(self, source_id: str) -> list[dict]:
        rows = self.db.execute("""
            SELECT version,change_note,record_hash,created_at_utc
            FROM source_versions WHERE source_id=? ORDER BY version
        """, (source_id,)).fetchall()
        return [dict(row) for row in rows]

    @serialized
    def restore_source_version(
        self, source_id: str, version: int, *, expected_current_version: int,
        change_note: str | None = None,
    ) -> int:
        note = change_note or f"rollback_to_version:{version}"
        if not isinstance(note, str) or not note.strip():
            raise ValueError("change_note is required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.db.execute(
                "SELECT version FROM sources WHERE source_id=?", (source_id,)
            ).fetchone()
            if current is None:
                raise KeyError(source_id)
            if current["version"] != expected_current_version:
                raise ValueError("source version conflict")
            target = self.db.execute(
                "SELECT record_json FROM source_versions WHERE source_id=? AND version=?",
                (source_id, version),
            ).fetchone()
            if target is None:
                raise KeyError((source_id, version))
            new_version = current["version"] + 1
            record = target["record_json"]
            self.db.execute("""
                UPDATE sources SET record_json=?,version=?,updated_at=CURRENT_TIMESTAMP
                WHERE source_id=?
            """, (record, new_version, source_id))
            self.db.execute("""
                INSERT INTO source_versions(source_id,version,record_json,change_note,record_hash)
                VALUES(?,?,?,?,?)
            """, (source_id, new_version, record, note, _digest(record)))
        return new_version

    @serialized
    def put_freshness_profile(
        self,
        profile: FreshnessProfile,
        *,
        expected_version: int | None = None,
        change_note: str = "update",
    ) -> int:
        if not isinstance(profile, FreshnessProfile):
            raise TypeError("profile must be a FreshnessProfile")
        if not isinstance(change_note, str) or not change_note.strip():
            raise ValueError("change_note is required")
        record = _canonical(asdict(profile))
        record_hash = _digest(record)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT record_json,version FROM freshness_profiles WHERE profile_id=?",
                (profile.profile_id,),
            ).fetchone()
            if row is None:
                if expected_version not in (None, 0):
                    raise ValueError("freshness profile version conflict")
                version = 1
                self.db.execute(
                    "INSERT INTO freshness_profiles(profile_id,record_json,version) VALUES(?,?,?)",
                    (profile.profile_id, record, version),
                )
            else:
                if expected_version != row["version"]:
                    raise ValueError("freshness profile version conflict")
                version = row["version"] + 1
                self.db.execute(
                    "UPDATE freshness_profiles SET record_json=?,version=? WHERE profile_id=?",
                    (record, version, profile.profile_id),
                )
            self.db.execute("""
                INSERT INTO freshness_profile_versions
                    (profile_id,version,record_json,change_note,record_hash)
                VALUES(?,?,?,?,?)
            """, (profile.profile_id, version, record, change_note, record_hash))
        return version

    @serialized
    def get_freshness_profile(self, profile_id: str) -> dict:
        row = self.db.execute(
            "SELECT record_json,version FROM freshness_profiles WHERE profile_id=?", (profile_id,)
        ).fetchone()
        if row is None:
            raise KeyError(profile_id)
        return {"record": json.loads(row["record_json"]), "version": row["version"]}

    @serialized
    def get_freshness_profile_version(self, profile_id: str, version: int) -> dict:
        row = self.db.execute("""
            SELECT record_json,version,change_note,record_hash,created_at_utc
            FROM freshness_profile_versions WHERE profile_id=? AND version=?
        """, (profile_id, version)).fetchone()
        if row is None:
            raise KeyError((profile_id, version))
        return {
            "record": json.loads(row["record_json"]), "version": row["version"],
            "change_note": row["change_note"], "record_hash": row["record_hash"],
            "created_at_utc": row["created_at_utc"],
        }

    @serialized
    def restore_freshness_profile_version(
        self, profile_id: str, version: int, *, expected_current_version: int,
        change_note: str | None = None,
    ) -> int:
        note = change_note or f"rollback_to_version:{version}"
        if not isinstance(note, str) or not note.strip():
            raise ValueError("change_note is required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.db.execute(
                "SELECT version FROM freshness_profiles WHERE profile_id=?", (profile_id,)
            ).fetchone()
            if current is None:
                raise KeyError(profile_id)
            if current["version"] != expected_current_version:
                raise ValueError("freshness profile version conflict")
            target = self.db.execute("""
                SELECT record_json FROM freshness_profile_versions
                WHERE profile_id=? AND version=?
            """, (profile_id, version)).fetchone()
            if target is None:
                raise KeyError((profile_id, version))
            new_version = current["version"] + 1
            record = target["record_json"]
            self.db.execute("""
                UPDATE freshness_profiles SET record_json=?,version=? WHERE profile_id=?
            """, (record, new_version, profile_id))
            self.db.execute("""
                INSERT INTO freshness_profile_versions
                    (profile_id,version,record_json,change_note,record_hash)
                VALUES(?,?,?,?,?)
            """, (profile_id, new_version, record, note, _digest(record)))
        return new_version

    @serialized
    def source_permits(self, source_id: str, *, data_class: str, intended_use: str) -> bool:
        try:
            record = self.get_source_record(source_id)["record"]
        except KeyError:
            return False
        cost_status = record["cost_status"]
        access_mode = record["access_mode"]
        cost_permitted = (
            cost_status in ("FREE", "USAGE_LIMITED_FREE")
            or (cost_status == "PAID" and record["cost_approved"] is True)
        )
        access_cost_consistent = access_mode != "PAID" or cost_status == "PAID"
        return (
            record["lifecycle_status"] == "ACTIVE"
            and record["permission_status"] == "PERMITTED"
            and access_mode != "UNAVAILABLE"
            and data_class in record["data_classes"]
            and intended_use in record["permitted_uses"]
            and cost_permitted
            and access_cost_consistent
        )

    @serialized
    def add_evidence(
        self, evidence: QualityEvidence, *, intended_use: str,
        expected_content_hash: str | None = None,
    ) -> str:
        if not isinstance(evidence, QualityEvidence):
            raise TypeError("evidence must be a QualityEvidence record")
        if not evidence.evidence_id or not evidence.source_id:
            raise ValueError("evidence id and source id required")
        if not self.source_permits(
            evidence.source_id, data_class=evidence.data_class, intended_use=intended_use
        ):
            raise PermissionError("source is not approved for this data class and intended use")
        record = _canonical(asdict(evidence))
        digest = _digest(record)
        if expected_content_hash is not None and expected_content_hash != digest:
            raise ValueError("evidence content hash mismatch")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("""
                INSERT INTO evidence(evidence_id,source_id,record_json,content_hash)
                VALUES(?,?,?,?)
            """, (evidence.evidence_id, evidence.source_id, record, digest))
        return digest

    @serialized
    def get_evidence(self, evidence_id: str) -> dict:
        row = self.db.execute("""
            SELECT source_id,record_json,content_hash,created_at
            FROM evidence WHERE evidence_id=?
        """, (evidence_id,)).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        return {
            "source_id": row["source_id"], "record": json.loads(row["record_json"]),
            "content_hash": row["content_hash"], "hash_kind": "QUALITY_EVIDENCE_DESCRIPTOR",
            "created_at": row["created_at"],
        }
