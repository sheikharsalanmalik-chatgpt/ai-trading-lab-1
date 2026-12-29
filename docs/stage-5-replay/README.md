# Stage 5 Independent Replay

This directory is reserved for the versioned deterministic independent replay implementation governed by the approved Notion contract:

**Deterministic Independent Replay Contract v0.2 — Approved — 29 Dec 2026**

## Current status

- Contract: approved.
- Replay implementation: not yet committed.
- Independent replay execution: not yet performed.
- Strategy qualification / paper-trading gate: closed.

## Required implementation controls

1. Preserve the original strategy rules and frozen aggregate experiment records.
2. Record dataset source, retrieval time, coverage, gaps, and checksums in a manifest.
3. Keep signal events, simulated trades, and audit outputs reproducible and separately identifiable.
4. Apply the approved costs, cooldown, execution ordering, maturity handling, and acceptance gates exactly as specified in the contract.
5. Keep missing or unrecoverable historical inputs explicit. Never fabricate data or results.

Research and historical simulation only. No live trading, exchange account connections, or order execution.
