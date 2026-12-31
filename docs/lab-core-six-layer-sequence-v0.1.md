# Lab Core six-layer sequence v0.1

This increment is stacked on Lab Core foundation v0.1. It is not production deployment.

1. Quality/freshness: explicit per-data-class profiles; observation, publication, or period-end anchors; missing, malformed, stale, future-dated, conflicting, and quarantined evidence is not silently accepted.
2. Persistent registry/provenance: SQLite reference store with optimistic source versioning and immutable evidence rows. Provider terms and source permissions remain separately reviewed; no provider is pre-approved.
3. Governance: append-only scoped approvals with approver, rationale, policy version, and optional expiry. Approval does not override hard policy prohibitions.
4. Runtime: controlled task intake and policy decision recording only. No arbitrary tool invocation, shell, network dispatch, model-agent loop, or background worker.
5. Recovery/monitoring/reporting: workflow ledger remains source of run state; reports summarize event types and verify hash chain. Recovery remains operator-directed; no automatic replay of external side effects.
6. Engine integration: allowlisted adapter boundary using common handoff envelope. No existing scanner or engine is connected or modified in this increment.

## Limitations and gates
SQLite is a local reference backend, not production persistence. Hash chains are tamper-evident, not signed or attacker-proof. Approval identity is supplied by the caller and is not authenticated by this library. No UI, scheduler, cloud worker, notifications, external data fetch, real source registration, or live trading exists. No trade or external-write action is enabled. Production selection requires reliability, security, retention, and provider-terms review.

## Versioning
New branch is stacked on lab-core/foundation-v0.1. Keep PR #5 and this PR unmerged until explicit user review. Existing source specifications and Stage 5 artifacts are not edited.
