"""Durable, append-only, scoped human approval records."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime,timezone
import sqlite3
from uuid import uuid4

def _aware_utc(value: str) -> datetime:
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None: raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)

@dataclass(frozen=True)
class Approval:
    approval_id:str
    subject_id:str
    action:str
    scope:str
    decision:str
    approver:str
    rationale:str
    created_at_utc:str
    expires_at_utc:str|None
    policy_version:str

class ApprovalStore:
    def __init__(self,database: str=":memory:"):
        self.db=sqlite3.connect(database)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS approvals(approval_id TEXT PRIMARY KEY,subject_id TEXT NOT NULL,action TEXT NOT NULL,scope TEXT NOT NULL,decision TEXT NOT NULL CHECK(decision IN ('APPROVED','REJECTED','REVOKED')),approver TEXT NOT NULL,rationale TEXT NOT NULL,created_at_utc TEXT NOT NULL,expires_at_utc TEXT,policy_version TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS approvals_scope_latest ON approvals(subject_id,action,scope);
        CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        """); self.db.commit()
    def close(self): self.db.close()
    def record(self,*,subject_id:str,action:str,scope:str,decision:str,approver:str,rationale:str,policy_version:str,expires_at_utc:str|None=None)->Approval:
        if decision not in ("APPROVED","REJECTED","REVOKED"): raise ValueError("invalid decision")
        if not all(isinstance(x,str) and x.strip() for x in (subject_id,action,scope,approver,rationale,policy_version)): raise ValueError("approval fields required")
        now_dt=datetime.now(timezone.utc)
        now=now_dt.isoformat().replace("+00:00","Z")
        if expires_at_utc:
            expiry=_aware_utc(expires_at_utc)
            if expiry<=now_dt: raise ValueError("expiry must be in the future")
        item=Approval(str(uuid4()),subject_id,action,scope,decision,approver,rationale,now,expires_at_utc,policy_version)
        with self.db: self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)",tuple(item.__dict__.values()))
        return item
    def permits(self,*,subject_id:str,action:str,scope:str,now_utc:str)->bool:
        now=_aware_utc(now_utc)
        row=self.db.execute("SELECT decision,expires_at_utc FROM approvals WHERE subject_id=? AND action=? AND scope=? ORDER BY rowid DESC LIMIT 1",(subject_id,action,scope)).fetchone()
        if row is None: return False
        decision,expiry=row
        if expiry and _aware_utc(expiry)<=now: return False
        return decision=="APPROVED"
