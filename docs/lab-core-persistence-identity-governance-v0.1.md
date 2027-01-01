# Lab Core persistence, identity and governance hardening v0.1

**Status:** Local shared-file reference implementation under test. No external database or identity provider has been selected or connected.

## Shared persistence

The workflow ledger, source/evidence registry, approval store and message bus now use a common SQLite connection setup:

- Thread-shareable connections guarded by per-instance reentrant locks.
- WAL mode, FULL synchronous durability and a 30-second busy timeout for file-backed databases.
- Explicit write transactions using BEGIN IMMEDIATE for workflow events, source/profile updates, evidence insertion, approvals and message delivery claims.
- Multiple independent connections can use the same local database file. SQLite serializes writers; optimistic version checks prevent stale updates.
- The same file path can be supplied to each store to share the database on one host. The default \`:memory:\` option remains for tests and short-lived local use.

This is single-host shared-file persistence, not a multi-host database or high-availability service. Use a local filesystem; do not place a WAL database on an arbitrary network share. A managed PostgreSQL service or equivalent remains a separate provider decision and is not configured.

## Immutable configuration history and rollback

- Source records and freshness profiles keep immutable version snapshots with SHA-256 record hashes, timestamps and change notes.
- Updates use expected-version compare-and-swap.
- Rollback restores an earlier snapshot as a **new higher version**, preserving both the original history and the rollback action.
- Legacy current rows are backfilled into version history on store initialization.
- Evidence records remain immutable. Their hash is explicitly a hash of the canonical QualityEvidence descriptor, not the underlying raw market-data bytes.

## Authenticated approvals

- Approval creation requires a signed identity assertion verified by an injected IdentityVerifier.
- Approval scope is exact: \`approval:grant:{subject_id}:{action}:{scope}\`.
- The reference ApprovalStore accepts only verified MFA/WebAuthn-style auth_method claims by default.
- Assertions have issuer, audience, issued-at, expiry, unique assertion ID and explicit scopes. Expired, malformed, wrongly scoped or invalidly signed assertions are rejected.
- Each assertion ID is single-use; replaying the same assertion cannot create another approval.
- The approver is taken from the verified token subject, never from a caller-supplied display name.
- Approval and identity-audit rows are append-only. Revocation is a new authenticated REVOKED record. Approval expiry is evaluated using the store's own UTC clock, not a caller-supplied timestamp.
- Legacy approvals without verified identity provenance do not authorize anything.

### Identity-provider limitation

HMACIdentityVerifier is a local reference adapter. Its symmetric signing secret must remain inside a trusted identity-provider bridge; ordinary application callers must never receive token-issuance capability. The HMAC helper does not provide a login screen, user directory, MFA challenge or proof that a human completed MFA. A production deployment must integrate a selected OIDC/SAML identity provider and verify its signed assertions using an appropriate asymmetric/JWKS library. No identity provider is connected or selected in this phase.

## Security and operational boundaries

- The stores provide local thread/process coordination through SQLite transactions, not distributed consensus or multi-host locking.
- File-level administrators can still alter a SQLite database outside application triggers. Database backups, file permissions, encrypted storage, key rotation, signed external audit anchoring and restore drills remain deployment controls.
- Human identity is only as trustworthy as the configured assertion issuer and its signing-key custody.
- The runtime still uses trusted in-process worker handlers. Sandboxing and supervised process termination remain open.
- No external provider, cloud database, paid service, exchange/broker integration or trading execution is enabled.

## Verification required

Tests must verify file-backed restart persistence, concurrent writes from independent connections, single-winner task/message claims, stale-version conflicts, immutable historical snapshots, rollback as a new version, identity signature/scope/expiry/replay checks, authenticated adapter approvals, append-only approval audit and the complete repository CI suite.
