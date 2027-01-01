"""SQLite reference stores for versioned sources, freshness profiles and content-addressed evidence."""
from __future__ import annotations
import hashlib, json, sqlite3
from dataclasses import asdict
from .registry import SourceRecord
from .quality import QualityEvidence, FreshnessProfile

def _canonical(value: dict) -> str:
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)

class RegistryStore:
    def __init__(self,database: str=":memory:"):
        self.db=sqlite3.connect(database); self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(source_id TEXT PRIMARY KEY,record_json TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS freshness_profiles(profile_id TEXT PRIMARY KEY,record_json TEXT NOT NULL,version INTEGER NOT NULL);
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
    def put_freshness_profile(self,profile:FreshnessProfile,*,expected_version:int|None=None)->int:
        record=_canonical(asdict(profile))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute("SELECT version FROM freshness_profiles WHERE profile_id=?",(profile.profile_id,)).fetchone()
            if row is None:
                if expected_version not in (None,0): raise ValueError("freshness profile version conflict")
                version=1
                self.db.execute("INSERT INTO freshness_profiles(profile_id,record_json,version) VALUES(?,?,?)",(profile.profile_id,record,version))
            else:
                if expected_version!=row[0]: raise ValueError("freshness profile version conflict")
                version=row[0]+1
                self.db.execute("UPDATE freshness_profiles SET record_json=?,version=? WHERE profile_id=?",(record,version,profile.profile_id))
        return version
    def get_freshness_profile(self,profile_id:str)->dict:
        row=self.db.execute("SELECT record_json,version FROM freshness_profiles WHERE profile_id=?",(profile_id,)).fetchone()
        if row is None: raise KeyError(profile_id)
        return {"record":json.loads(row[0]),"version":row[1]}
    def source_permits(self,source_id:str,*,data_class:str,intended_use:str)->bool:
        try: record=self.get_source_record(source_id)["record"]
        except KeyError: return False
        cost_status=record["cost_status"]
        access_mode=record["access_mode"]
        cost_permitted=(
            cost_status in ("FREE","USAGE_LIMITED_FREE")
            or (cost_status=="PAID" and record["cost_approved"] is True)
        )
        access_cost_consistent=access_mode!="PAID" or cost_status=="PAID"
        return (record["lifecycle_status"]=="ACTIVE" and record["permission_status"]=="PERMITTED"
            and access_mode!="UNAVAILABLE" and data_class in record["data_classes"]
            and intended_use in record["permitted_uses"]
            and cost_permitted and access_cost_consistent)
    def add_evidence(self,evidence:QualityEvidence,*,intended_use:str,expected_content_hash:str|None=None)->str:
        if not evidence.evidence_id or not evidence.source_id: raise ValueError("evidence id and source id required")
        if not self.source_permits(evidence.source_id,data_class=evidence.data_class,intended_use=intended_use):
            raise PermissionError("source is not approved for this data class and intended use")
        record=_canonical(asdict(evidence))
        digest="sha256:"+hashlib.sha256(record.encode("utf-8")).hexdigest()
        if expected_content_hash is not None and expected_content_hash!=digest: raise ValueError("evidence content hash mismatch")
        with self.db:
            self.db.execute("INSERT INTO evidence(evidence_id,source_id,record_json,content_hash) VALUES(?,?,?,?)",(evidence.evidence_id,evidence.source_id,record,digest))
        return digest
    def get_evidence(self,evidence_id:str)->dict:
        row=self.db.execute("SELECT source_id,record_json,content_hash,created_at FROM evidence WHERE evidence_id=?",(evidence_id,)).fetchone()
        if row is None: raise KeyError(evidence_id)
        return {"source_id":row[0],"record":json.loads(row[1]),"content_hash":row[2],"created_at":row[3]}
