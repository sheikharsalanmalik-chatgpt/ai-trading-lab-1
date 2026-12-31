"""SQLite reference stores for source registry and evidence provenance."""
from __future__ import annotations
import json, sqlite3
from dataclasses import asdict
from .registry import SourceRecord
from .quality import QualityEvidence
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
        row=self.db.execute("SELECT version FROM sources WHERE source_id=?",(source.source_id,)).fetchone()
        if row is None:
            if expected_version not in (None,0): raise ValueError("source version conflict")
            version=1
            self.db.execute("INSERT INTO sources(source_id,record_json,version) VALUES(?,?,?)",(source.source_id,json.dumps(asdict(source),default=lambda x:x.value,sort_keys=True),version))
        else:
            if expected_version != row[0]: raise ValueError("source version conflict")
            version=row[0]+1
            self.db.execute("UPDATE sources SET record_json=?,version=?,updated_at=CURRENT_TIMESTAMP WHERE source_id=?",(json.dumps(asdict(source),default=lambda x:x.value,sort_keys=True),version,source.source_id))
        self.db.commit(); return version
    def get_source_record(self,source_id: str)->dict:
        row=self.db.execute("SELECT record_json,version FROM sources WHERE source_id=?",(source_id,)).fetchone()
        if row is None: raise KeyError(source_id)
        return {"record":json.loads(row[0]),"version":row[1]}
    def add_evidence(self,evidence: QualityEvidence,*,content_hash: str)->None:
        if not evidence.evidence_id or not evidence.source_id or not content_hash: raise ValueError("evidence id, source id and content hash required")
        self.db.execute("INSERT INTO evidence(evidence_id,source_id,record_json,content_hash) VALUES(?,?,?,?)",(evidence.evidence_id,evidence.source_id,json.dumps(asdict(evidence),sort_keys=True),content_hash)); self.db.commit()
    def get_evidence(self,evidence_id: str)->dict:
        row=self.db.execute("SELECT source_id,record_json,content_hash,created_at FROM evidence WHERE evidence_id=?",(evidence_id,)).fetchone()
        if row is None: raise KeyError(evidence_id)
        return {"source_id":row[0],"record":json.loads(row[1]),"content_hash":row[2],"created_at":row[3]}
