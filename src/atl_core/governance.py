"""Durable, append-only, scoped human approval records."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime,timezone
import sqlite3
from uuid import uuid4
@dataclass(frozen=True)
class Approval:
    approval_id:str; subject_id:str; action:str; scope:str; decision:str; approver:str; rationale:str; created_at_utc:str; expires_at_utc:str|None; policy_version:str
class ApprovalStore:
    def __init__(self,database: str=":memory:"):
        self.db=sqlite3.connect(database)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS approvals(approval_id TEXT PRIMARY KEY,subject_id TEXT NOT NULL,action TEXT NOT NULL,scope TEXT NOT NULL,decision TEXT NOT NULL CHECK(decision IN ('APPROVED','REJECTED','REVOKED')),approver TEXT NOT NULL,rationale TEXT NOT NULL,created_at_utc TEXT NOT NULL,expires_at_utc TEXT,policy_version TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        """); self.db.commit()
    def close(self): self.db.close()
    def record(self,*,subject_id:str,action:str,scope:str,decision:str,approver:str,rationale:str,policy_version:str,expires_at_utc:str|None=None)->Approval:
        if decision not in ("APPROVED","REJECTED","REVOKED"): raise ValueError("invalid decision")
        if not all(isinstance(x,str) and x.strip() for x in (subject_id,action,scope,approver,rationale,policy_version)): raise ValueError("approval fields required")
        now=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
        if expires_at_utc:
            expiry=datetime.fromisoformat(expires_at_utc.replace("Z","+00:00"))
            if expiry.tzinfo is None or expiry<=datetime.now(timezone.utc): raise ValueError("expiry must be future-aware UTC")
        item=Approval(str(uuid4()),subject_id,action,scope,decision,approver,rationale,now,expires_at_utc,policy_version)
        self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)",tuple(item.__dict__.values())); self.db.commit(); return item
    def permits(self,*,subject_id:str,action:str,scope:str,now_utc:str)->bool:
        rows=self.db.execute("SELECT decision,scope,expires_at_utc FROM approvals WHERE subject_id=? AND action=? ORDER BY rowid DESC",(subject_id,action)).fetchall()
        now=datetime.fromisoformat(now_utc.replace("Z","+00:00"))
        for decision,approved_scope,expiry in rows:
            if approved_scope!=scope: continue
            if expiry and datetime.fromisoformat(expiry.replace("Z","+00:00"))<=now: continue
            return decision=="APPROVED"
        return False
