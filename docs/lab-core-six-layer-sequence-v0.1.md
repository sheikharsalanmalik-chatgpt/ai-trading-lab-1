# Lab Core six-layer sequence v0.1

This increment is stacked on Lab Core foundation v0.1. It is a local reference/control-plane implementation, not production deployment.

## Six layers and current implementation

1. **Quality/freshness:** data-class-specific profiles can be versioned persistently. Observation, publication, or period-end anchors are explicit. Missing or malformed evidence is NOT_EVALUABLE; structural defects/conflicts are FAIL; quarantined records remain QUARANTINED. Future timestamps and stale observations fail closed. Retrieval-time freshness is separately configurable and has no arbitrary multiplier.
2. **Persistent registry/provenance:** SQLite source records use optimistic version checks. Freshness profiles are versioned. Evidence records are immutable and their canonical JSON SHA-256 is computed internally. Evidence insertion requires the source to be ACTIVE, permission PERMITTED, intended use allowed, data class covered, access available and any paid cost explicitly approved.
3. **Governance:** approval records are append-only, scoped to subject/action/versioned capability, carry approver/rationale/policy version and can expire or be revoked. Adapter enablement checks this approval store. Caller identity is not authenticated by this local library.
4. **Controlled runtime:** only explicitly registered in-process handlers for RESEARCH or SIMULATION can execute. Task identity is deterministic and idempotent. Completed tasks return their recorded result. A worker found started without a terminal event is marked recovery-required and is not automatically replayed. No shell, arbitrary tool, external-write or trade execution is exposed.
5. **Recovery/monitoring/reporting:** workflow events remain the durable run record. Reports project task states, outstanding/recovery-required tasks, event counts and hash-chain validity. Interrupted work is withheld for operator review; automated external-side-effect recovery is intentionally absent.
6. **Engine integration:** a tested, read-only adapter maps existing Stage 5 atl_replay v0.2 event records into the shared HandoffEnvelope. Adapter activation requires an explicit durable approval and record-type allowlist. No scanner, broker, exchange or paid provider is connected.

## Verified tests

- GitHub Actions run [53047956363](https://github.com/sheikharsalanmalik-chatgpt/ai-trading-lab-1/actions/runs/53047773462) completed successfully.
- 111 tests passed.
- Stage 5 OOS CLI smoke check passed.
- CI is synthetic/unit/contract verification. It does not mean historical replay data was ingested, strategy results were validated, or an autonomous production system is operational.

## Remaining production gates

- SQLite is a local reference backend, not selected production persistence or multi-worker transactional infrastructure.
- Approval identity is caller-supplied; production authentication, authorization, tamper-resistant audit and operator UI are not implemented.
- In-process workers are trusted code, not a sandbox. Only reviewed pure/local research and simulation handlers should be registered.
- Recovery is deliberately operator-directed. There is no automatic retry after an interrupted worker because exactly-once side effects cannot be guaranteed.
- No scheduler, cloud worker, notification delivery, model-agent loop, live data fetcher, provider-specific adapter, production observability backend or live trading exists.
- No real data sources are registered or activated. Provider terms, retention, data lineage and use permissions must be reviewed independently.
- The Rapid Gainers Scanner remains separate and untouched. Strategy research/backtesting remains deferred until the full Lab architecture is integrated and validated.

## Versioning

New branch: lab-core/six-layer-sequence-v0.1, stacked on lab-core/foundation-v0.1. Keep PR #5 and PR #6 unmerged until explicit user review. Existing source specifications and Stage 5 experiment artifacts are not edited.


## Technical review clarification — 2 Jan 2027

The reference stores use SQLite, but their constructors default to `:memory:`. They persist across process restarts only when the caller explicitly supplies a file-backed database path. No production or multi-worker database has been selected.

Source and freshness-profile updates use optimistic version numbers but overwrite the current row; they do not yet preserve a queryable historical version archive or rollback history. This must be addressed in the persistence/governance hardening step before production use.

The evidence `content_hash` is computed from the canonical serialized `QualityEvidence` descriptor. It is not a hash of the underlying raw market-data payload or an independently verified source file. Reports must not present it as proof of raw-data integrity.

Approval records are append-only within the selected SQLite database, but approver identity is caller-supplied and unauthenticated. The default in-memory store is not durable across process restarts.

## Step 1 technical review fixes — 2 Jan 2027

Review identified and corrected two fail-closed defects:

- Unknown source cost status, and inconsistent PAID access mode paired with a non-PAID cost status, could pass the source-use gate. Both are now rejected; only explicitly FREE/USAGE_LIMITED_FREE sources or explicitly cost-approved PAID sources pass.
- The controlled runtime accepted a caller-constructed Task object without proving it matched a durable task-submission event. Execution now requires the deterministic task ID and an exact matching `task.submitted` ledger record, including engine, operation, action, state and idempotency key.

Regression coverage was added for both defects. GitHub Actions PR validation run [53190407294](https://github.com/sheikharsalanmalik-chatgpt/ai-trading-lab-1/actions/runs/53190407294) completed successfully: **113 tests passed**, followed by a successful Stage 5 CLI help smoke check.

## Remaining planned implementation gates

- Step 2: durable shared message delivery, acknowledgement, retries, dead-letter handling and consumer progress are not implemented by the envelope contract.
- Step 3: DAG validation is not executable orchestration; worker scheduling, bounded parallelism, leases, timeout and cancellation remain open.
- Step 4: file-backed/shared persistence, historical version retention, authenticated approval identity and scoped permission enforcement remain open.
- Step 5: supervised recovery, safe retry policy, operational monitoring and phone notification delivery remain open.
- Step 6: full synthetic end-to-end integration and failure-injection validation remain open.

These are explicit scope gaps for the following steps, not production capabilities. PRs #5 and #6 remain draft, open and unmerged. No Stage 5 experiment rules, scanner behavior, external provider activation or trading permissions were changed.
