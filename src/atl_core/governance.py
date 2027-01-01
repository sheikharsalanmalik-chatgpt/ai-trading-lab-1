"""Append-only scoped approvals bound to verified signed identities."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Callable
import json
import sqlite3
from uuid import uuid4

from .auth import IdentityVerifier, VerifiedPrincipal
from .sqlite_support import new_lock, open_sqlite, record_schema_version, serialized


def _aware_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("timestamp must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _now_utc(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("approval clock must return an explicitly UTC datetime")
    return value.astimezone(timezone.utc)


def approval_scope(subject_id: str, action: str, scope: str) -> str:
    return f"approval:grant:{subject_id}:{action}:{scope}"


@dataclass(frozen=True)
class Approval:
    approval_id: str
    subject_id: str
    action: str
    scope: str
    decision: str
    approver: str
    rationale: str
    created_at_utc: str
    expires_at_utc: str | None
    policy_version: str


class ApprovalStore:
    """File-backed append-only approvals; an approval is valid only with verified identity provenance."""

    def __init__(
        self,
        database: str = ":memory:",
        *,
        verifier: IdentityVerifier | None = None,
        clock: Callable[[], datetime] | None = None,
        allowed_auth_methods: tuple[str, ...] = ("mfa", "webauthn", "oidc-mfa"),
    ):
        self._lock = new_lock()
        self.db = open_sqlite(database)
        self.verifier = verifier
        if not isinstance(allowed_auth_methods, tuple) or not allowed_auth_methods or any(
            not isinstance(value, str) or not value.strip() for value in allowed_auth_methods
        ):
            raise ValueError("allowed_auth_methods must be a non-empty tuple")
        self.allowed_auth_methods = frozenset(allowed_auth_methods)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS approvals(
            approval_id TEXT PRIMARY KEY,subject_id TEXT NOT NULL,action TEXT NOT NULL,
            scope TEXT NOT NULL,decision TEXT NOT NULL CHECK(decision IN ('APPROVED','REJECTED','REVOKED')),
            approver TEXT NOT NULL,rationale TEXT NOT NULL,created_at_utc TEXT NOT NULL,
            expires_at_utc TEXT,policy_version TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS approvals_scope_latest ON approvals(subject_id,action,scope);
        CREATE TABLE IF NOT EXISTS approval_identities(
            approval_id TEXT PRIMARY KEY REFERENCES approvals(approval_id),
            issuer TEXT NOT NULL,subject TEXT NOT NULL,audience TEXT NOT NULL,
            auth_method TEXT NOT NULL,assertion_id TEXT NOT NULL UNIQUE,
            authenticated_at_utc TEXT NOT NULL,assertion_expires_at_utc TEXT NOT NULL,
            scopes_json TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals
            BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals
            BEGIN SELECT RAISE(ABORT,'approval records are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS approval_identities_no_update BEFORE UPDATE ON approval_identities
            BEGIN SELECT RAISE(ABORT,'approval identity records are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS approval_identities_no_delete BEFORE DELETE ON approval_identities
            BEGIN SELECT RAISE(ABORT,'approval identity records are append-only'); END;
        """)
        self.db.commit()
        record_schema_version(self.db, component="approval_store", version=2, description="signed identity provenance, scoped approvals and append-only revocation history")

    @serialized
    def close(self):
        self.db.close()

    @serialized
    def record(
        self,
        *,
        subject_id: str,
        action: str,
        scope: str,
        decision: str,
        identity_token: str,
        rationale: str,
        policy_version: str,
        expires_at_utc: str | None = None,
    ) -> Approval:
        if decision not in ("APPROVED", "REJECTED", "REVOKED"):
            raise ValueError("invalid decision")
        if not all(isinstance(x, str) and x.strip() for x in (subject_id, action, scope, rationale, policy_version)):
            raise ValueError("approval fields required")
        if self.verifier is None:
            raise PermissionError("an authenticated identity verifier is required to record approvals")
        principal: VerifiedPrincipal = self.verifier.verify(
            identity_token, required_scope=approval_scope(subject_id, action, scope)
        )
        if principal.auth_method not in self.allowed_auth_methods:
            raise PermissionError("approval requires a verified MFA or WebAuthn identity assertion")
        now_dt = _now_utc(self.clock)
        now = now_dt.isoformat().replace("+00:00", "Z")
        if expires_at_utc is not None:
            expiry = _aware_utc(expires_at_utc)
            if expiry <= now_dt:
                raise ValueError("expiry must be in the future")
        item = Approval(
            approval_id=uuid4().hex,
            subject_id=subject_id,
            action=action,
            scope=scope,
            decision=decision,
            approver=principal.subject,
            rationale=rationale,
            created_at_utc=now,
            expires_at_utc=expires_at_utc,
            policy_version=policy_version,
        )
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("""
                INSERT INTO approvals
                    (approval_id,subject_id,action,scope,decision,approver,rationale,
                     created_at_utc,expires_at_utc,policy_version)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (
                item.approval_id,item.subject_id,item.action,item.scope,item.decision,
                item.approver,item.rationale,item.created_at_utc,item.expires_at_utc,item.policy_version
            ))
                self.db.execute("""
                    INSERT INTO approval_identities
                        (approval_id,issuer,subject,audience,auth_method,assertion_id,
                         authenticated_at_utc,assertion_expires_at_utc,scopes_json)
                    VALUES(?,?,?,?,?,?,?,?,?)
                """, (
                    item.approval_id,principal.issuer,principal.subject,principal.audience,
                    principal.auth_method,principal.assertion_id,principal.issued_at_utc,
                    principal.expires_at_utc,json.dumps(principal.scopes,separators=(",",":"))
                ))
        except sqlite3.IntegrityError as exc:
            if "approval_identities.assertion_id" in str(exc):
                raise PermissionError("identity assertion has already been consumed") from exc
            raise
        return item

    @serialized
    def permits(self, *, subject_id: str, action: str, scope: str) -> bool:
        now = _now_utc(self.clock)
        row = self.db.execute("""
            SELECT approval_id,decision,expires_at_utc FROM approvals
            WHERE subject_id=? AND action=? AND scope=? ORDER BY rowid DESC LIMIT 1
        """, (subject_id, action, scope)).fetchone()
        if row is None:
            return False
        # Legacy approvals without a verified identity assertion are never authorization.
        identity = self.db.execute(
            "SELECT 1 FROM approval_identities WHERE approval_id=?", (row["approval_id"],)
        ).fetchone()
        if identity is None:
            return False
        if row["expires_at_utc"] and _aware_utc(row["expires_at_utc"]) <= now:
            return False
        return row["decision"] == "APPROVED"

    @serialized
    def get_identity_audit(self, approval_id: str) -> dict:
        row = self.db.execute("""
            SELECT issuer,subject,audience,auth_method,assertion_id,
                   authenticated_at_utc,assertion_expires_at_utc,scopes_json
            FROM approval_identities WHERE approval_id=?
        """, (approval_id,)).fetchone()
        if row is None:
            raise KeyError(approval_id)
        result = dict(row)
        result["scopes"] = json.loads(result.pop("scopes_json"))
        return result
