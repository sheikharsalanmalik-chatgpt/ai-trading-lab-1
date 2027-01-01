# Lab Core shared message bus v0.1

**Status:** Additive reference implementation under test. Stacked on the Lab Core six-layer sequence. Not a production message broker.

## Purpose

Provide a common publish/subscribe handoff service so independent engines and future specialist workers can exchange versioned HandoffEnvelope records without direct point-to-point coupling.

## Contract

- Producers publish a validated HandoffEnvelope with a producer-scoped idempotency key.
- Repeating the same producer/key with identical envelope content returns the original message ID. Reusing it with changed content is rejected.
- Messages are immutable and receive a monotonic local sequence number.
- Consumers subscribe by consumer ID with optional record-type and source-engine filters.
- New subscriptions start with future messages by default. Explicit replay_from_sequence backfills retained messages from the requested sequence.
- Matching messages create one independent delivery per consumer (fan-out).
- Consumers claim deliveries using a worker ID and a bounded lease. Claim order follows message sequence.
- Lease creation, expiry checks, publication timestamps and delivery audit timestamps use the bus-controlled UTC clock. Production callers cannot extend or bypass a lease by supplying their own timestamp. Tests may inject a deterministic clock at construction.
- Acknowledgement is accepted only from the current lease owner before lease expiry.
- Rejection schedules a retry or moves the delivery to the dead-letter queue after max_attempts.
- Expired leases are requeued, or dead-lettered when the attempt limit has already been reached.
- Dead-lettered deliveries can be manually redriven with a required audit reason.
- Delivery lifecycle events are append-only and include queue, claim, lease-expiry, retry, acknowledgement, dead-letter and redrive records.

## Delivery semantics

The bus provides **at-least-once delivery**, not exactly-once processing. A worker may complete its work and fail before acknowledging; the lease can expire and the message can be delivered again. Consumers must therefore make their own processing idempotent, using the message ID or a domain-specific idempotency key. The bus does not claim that an external side effect happened exactly once.

Sequence numbers define queue/claim order. Multiple workers may process claimed messages concurrently, so completion order is not guaranteed. Causal relationships should be carried in envelope lineage references rather than inferred from processing order.

## Storage and security boundaries

- SQLite is the local reference backend. The default \`:memory:\` database is ephemeral; pass a file-backed path to persist across process restarts.
- This implementation is not a shared multi-host or production broker. Multi-process concurrency, high availability, backup/restore, retention, schema migrations and operational monitoring require later hardening.
- Consumer and worker IDs are labels, not authenticated identities. Authentication, scoped consumer permissions and operator authorization belong in the governance hardening step.
- No external tool execution, model invocation, trading execution, source acquisition or provider connection is performed by the bus.
- No automatic message deletion or retention policy is applied. Dead-letter redrive is explicit and audited.
- The bus stores the handoff envelope and delivery metadata. It does not copy raw evidence files; evidence references remain provenance pointers owned by the producing system.

## Verification

Synthetic tests cover fan-out/filtering, idempotent publication, changed-content conflicts, replay, ordered claims, lease ownership, expiry/requeue, retry limits, dead letters, manual redrive, immutable message/audit records, file-backed persistence and invalid inputs. CI must pass the full repository suite and Stage 5 CLI smoke check before this increment is accepted.

## Versioning and boundaries

- Package/API: additive Lab Core v0.1 reference module.
- No change to frozen Stage 5 experiment definitions, historical data, strategy rules or Rapid Gainers Scanner.
- PR #5 and #6 remain unmerged. This increment is stacked on PR #6 and remains a draft pending review.
- No production database, paid provider, notification delivery, broker/exchange connection, paper-trading activation or live execution is authorized.
