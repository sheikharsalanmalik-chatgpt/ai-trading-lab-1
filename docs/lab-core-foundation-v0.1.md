# AI Trading Lab Core Foundation v0.1

**Status:** Implementation proposal under test. Not a production deployment and not approval to activate paper trading or external execution.

## Purpose
A small, platform-neutral control-plane foundation shared by independent Lab engines and specialist tools. It does not replace specialist strategy builders/backtesters, change engine rules or contain trading strategies.

## Included
1. Versioned handoff envelope with event/run identity, source engine, record type, UTC timestamps, instrument identity, source snapshot, rule version, evidence, warnings, lineage and engine-specific payload.
2. SQLite workflow ledger with run-state projection, append-only event stream, per-run hash chain, idempotency keys and checkpoint events.
3. Declarative workflow DAG validation and deterministic topological ordering. No agent dispatch or task execution yet.
4. Fail-closed authorization: research and simulation allowed by default; external reads require source/use approval and explicit policy enablement; external writes and trading execution denied.

## Boundaries
- Engine-specific universes, candidate states, thresholds and specifications remain authoritative and separate.
- Rapid Gainers Scanner is not imported or modified.
- Stage 5 remains a separate historical validation subsystem.
- No provider, exchange, broker, paid service, cloud processor or production database is selected.
- No credentials, exchange connection or order path is implemented.
- A hash chain detects mutation when verified; it is not a digital signature, secure timestamp, access-control system or proof against an attacker able to rewrite the whole database and recompute it.
- SQLite is a local reference implementation, not a production persistence decision.
- Checkpoints identify completed units supplied by a worker; safe resume requires future workers to define idempotent side-effect boundaries.

## Not included
Agent runtime/model invocation, parallel scheduling, cloud orchestration, multi-user persistence, source registry, canonical identity resolver, approval UI, notification delivery, strategy discovery, backtesting or execution.

## Acceptance tests
- Envelopes reject missing identity and invalid/non-UTC timestamps.
- Payloads reject unsupported/non-finite values.
- Workflow DAG rejects missing dependencies, duplicate IDs and cycles.
- Workflow runs enforce explicit state transitions.
- Identical idempotency retries return the original event; changed content conflicts.
- Events are append-only and hash-chain verifiable.
- External writes and execution remain denied even if a caller supplies a human-approval flag.

## Versioning
Package atl_core 0.1.0; schema contract 0.1.0. Additive and separate from frozen Stage 5 v0.2. Later changes require a new version, tests, before/after record and rollback path.
