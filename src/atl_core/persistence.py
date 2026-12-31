"""SQLite reference stores for versioned sources and content-addressed evidence provenance."""
from __future__ import annotations
import hashlib, json, sqlite3
from dataclasses import asdict
from .registry import SourceRecord
from .quality import QualityEvidence

def _canonical(value: dict) -> str:
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)

class RegistryStore:
    def __init__(self,database: str=":memory:"):
        self.db=sqlite3.connect(database); self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(source_id TEXT PRIMARY KEY,record_json TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS evidence(evidence_id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(source_id),record_json TEXT NOT NULL,content_hash TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence BEGIN SELECT RAISE(ABORT,'evidence is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence BEGIN SELECT RAISE(ABORT,'evidence is immutable'); END;
        """); self.db.commit()
    def close(self): self.db.close()
    def put_source(self,source: SourceRecord,*,expected_version: int|None=None)->int:
        record=_canonical(asdict(source))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute("SELECT version FROM sources WHERE source_id=?",(source.source_id,)).fetchone()
            if row is None:
                if expected_version not in (None,0): raise ValueError("source version conflict")
                version=1
                self.db.execute("INSERT INTO sources(source_id,record_json,version) VALUES(?,?,?)",(source.source_id,record,version))
            else:
                if expected_version != row[0]: raise ValueError("source version conflict")
                version=row[0]+1
                self.db.execute("UPDATE sources SET record_json=?,version=?,updated_at=CURRENT_TIMESTAMP WHERE source_id=?",(record,version,source.source_id))
        return version
    def get_source_record(self,source_id: str)->dict:
        row=self.db.execute("SELECT record_json,version FROM sources WHERE source_id=?",(source_id,)).fetchone()
        if row is None: raise KeyError(source_id)
        return {"record":json.loads(row[0]),"version":row[1]}
    def add_evidence(self,evidence: QualityEvidence,*,expected_content_hash: str|None=None)->str:
        if not evidence.evidence_id or not evidence.source_id: raise ValueError("evidence id and source id required")
        record=_canonical(asdict(evidence))
        digest="sha256:"+hashlib.sha256(record.encode("utf-8")).hexdigest()
        if expected_content_hash is not None and expected_content_hash != digest:
            raise ValueError("evidence content hash mismatch")
        with self.db:
            self.db.execute("INSERT INTO evidence(evidence_id,source_id,record_json,content_hash) VALUES(?,?,?,?)",
                (evidence.evidence_id,evidence.source_id,record,digest))
        return digest
    def get_evidence(self,evidence_id: str)->dict:
        row=self.db.execute("SELECT source_id,record_json,content_hash,created_at FROM evidence WHERE evidence_id=?",(evidence_id,)).fetchone()
        if row is None: raise KeyError(evidence_id)
        return {"source_id":row[0],"record":json.loads(row[1]),"content_hash":row[2],"created_at":row[3]}
