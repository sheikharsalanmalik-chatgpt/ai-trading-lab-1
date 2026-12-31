# AI Trading Lab Core Architecture v0.1

## Logical architecture

Independent intelligence engines (Crypto Intelligence, Rapid Gainers, future US equities and other domains)
  -> Common handoff envelope
  -> Source, identity and quality services
  -> Research and strategy services
  -> Challenge, decision and risk services
  -> Simulation and portfolio services
  -> Reporting, outcome and feedback

Cross-cutting control plane:
- Workflow run ledger and checkpoints
- Versioned contracts and provenance
- Orchestration DAG and recovery
- Human governance and authorization policy
- Audit trail and observability

## Integration principle
The shared contract standardizes metadata and lineage, not business logic. Each engine keeps its own universe, rules, thresholds, lifecycle and authoritative records. Consumers explicitly map engine-native states; no implicit state conversion is permitted.

## First implementation sequence
1. Common handoff envelope and canonical serialization.
2. Durable workflow ledger, append-only event history, idempotency and checkpoints.
3. Declarative orchestration DAG validation.
4. Fail-closed action policy.
5. Later: source registry, identity resolution, quality profiles, adapter interfaces and operator approval surface.

The first implementation is local and dependency-free. Production persistence and scheduling choices remain open until reliability and access requirements are demonstrated.
