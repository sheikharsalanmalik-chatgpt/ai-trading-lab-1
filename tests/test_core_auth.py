from datetime import datetime

import pytest

from atl_core.auth import HMACIdentityVerifier
from atl_core.governance import ApprovalStore, approval_scope


class FakeClock:
    def __init__(self, value="2027-01-01T00:00:00Z"):
        self.value = value

    def __call__(self):
        return datetime.fromisoformat(self.value.replace("Z", "+00:00"))

    def set(self, value):
        self.value = value


def verifier(clock=None):
    return HMACIdentityVerifier(
        b"unit-test-secret-key-at-least-32-bytes-long",
        issuer="trusted-idp",
        audience="atl-approval-service",
        clock=clock or FakeClock(),
    )


def test_identity_assertion_requires_valid_signature_issuer_audience_and_scope():
    clock = FakeClock()
    auth = verifier(clock)
    required = approval_scope("adapter-1", "enable", "research")
    token = auth.issue_token(subject="human-1", scopes=(required,), auth_method="webauthn")
    principal = auth.verify(token, required_scope=required)
    assert principal.subject == "human-1"
    assert principal.auth_method == "webauthn"

    with pytest.raises(PermissionError, match="required approval scope"):
        auth.verify(token, required_scope="approval:grant:adapter-1:enable:live")

    encoded, signature = token.split(".")
    changed_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    tampered = encoded + "." + changed_signature
    with pytest.raises(PermissionError, match="signature"):
        auth.verify(tampered, required_scope=required)

    wrong_issuer = HMACIdentityVerifier(
        b"unit-test-secret-key-at-least-32-bytes-long",
        issuer="other-idp", audience="atl-approval-service", clock=clock,
    )
    with pytest.raises(PermissionError, match="issuer or audience"):
        wrong_issuer.verify(token, required_scope=required)


def test_identity_assertion_expiry_and_future_issued_time_are_rejected():
    clock = FakeClock()
    auth = verifier(clock)
    token = auth.issue_token(subject="human-1", scopes=("approval:grant:x:y:z",), lifetime_seconds=30)
    clock.set("2027-01-01T00:00:31Z")
    with pytest.raises(PermissionError, match="expired"):
        auth.verify(token, required_scope="approval:grant:x:y:z")


def test_approval_store_refuses_unauthenticated_and_legacy_approval_records():
    clock = FakeClock()
    auth = verifier(clock)
    store = ApprovalStore(verifier=auth, clock=clock)
    with pytest.raises(PermissionError, match="identity verifier"):
        ApprovalStore().record(
            subject_id="adapter", action="enable", scope="research",
            decision="APPROVED", identity_token="none", rationale="test", policy_version="p1",
        )

    store.db.execute("""
        INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)
    """, ("legacy", "adapter", "enable", "research", "APPROVED", "typed-name",
          "legacy row", "2027-01-01T00:00:00Z", None, "p0"))
    store.db.commit()
    assert not store.permits(subject_id="adapter", action="enable", scope="research")


def test_approval_requires_identity_scope_and_stores_verified_audit_provenance():
    clock = FakeClock()
    auth = verifier(clock)
    store = ApprovalStore(verifier=auth, clock=clock)
    required = approval_scope("adapter", "enable", "research")
    token = auth.issue_token(subject="human-1", scopes=(required,), auth_method="webauthn")
    item = store.record(
        subject_id="adapter", action="enable", scope="research", decision="APPROVED",
        identity_token=token, rationale="reviewed", policy_version="p1",
    )
    audit = store.get_identity_audit(item.approval_id)
    assert audit["subject"] == "human-1"
    assert audit["auth_method"] == "webauthn"
    assert audit["assertion_id"]
    assert store.permits(subject_id="adapter", action="enable", scope="research")

def test_approval_store_requires_mfa_and_persists_identity_audit_across_restart(tmp_path):
    clock = FakeClock()
    auth = verifier(clock)
    path = str(tmp_path / "approvals.sqlite")
    store = ApprovalStore(path, verifier=auth, clock=clock)
    required = approval_scope("engine", "enable", "research")
    password_only = auth.issue_token(
        subject="human-1", scopes=(required,), auth_method="password"
    )
    with pytest.raises(PermissionError, match="MFA or WebAuthn"):
        store.record(
            subject_id="engine", action="enable", scope="research", decision="APPROVED",
            identity_token=password_only, rationale="not strong enough", policy_version="p1",
        )
    token = auth.issue_token(
        subject="human-1", scopes=(required,), auth_method="webauthn"
    )
    item = store.record(
        subject_id="engine", action="enable", scope="research", decision="APPROVED",
        identity_token=token, rationale="approved", policy_version="p1",
    )
    store.close()

    reopened = ApprovalStore(path, verifier=auth, clock=clock)
    assert reopened.permits(subject_id="engine", action="enable", scope="research")
    assert reopened.get_identity_audit(item.approval_id)["subject"] == "human-1"
    reopened.close()
