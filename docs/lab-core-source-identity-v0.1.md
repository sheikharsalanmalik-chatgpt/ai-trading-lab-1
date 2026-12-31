# Lab Core Source Registry and Identity Contracts v0.1

**Status:** Additive implementation under test. Registration is not blanket source approval.

## Source Registry
Each source record captures a stable internal ID, operator, source type, canonical URL, coverage, data classes, access mode, permission status, cost status, lifecycle, permitted uses, freshness profile, adapter identity/version and known limitations.

Use is scoped. A source passes the current gate only when it is ACTIVE, permission is PERMITTED, access is available, the requested data class is listed and the intended use is explicitly permitted. Paid sources additionally require a separate explicit cost approval. An ACTIVE record must identify its adapter and version. This does not independently verify provider terms; an authorized human must establish the permission record.

## Canonical identity
Entities have opaque stable internal IDs and distinct types: project, organization, network, asset, contract deployment, wallet, venue, instrument and attributed identity label. External identifiers are namespaced aliases with source and confidence, not primary keys.

Confidence states are CONFIRMED, PROBABLE, AMBIGUOUS, DISPUTED and UNRESOLVED. Only CONFIRMED identities are decision-eligible by default. No entity merge is performed by matching names or tickers.

A tradable instrument identity includes venue, market type, native symbol, base asset, quote asset and product type. Thus identical ticker strings on different venues are different instrument keys. Wallet addresses are namespaced by chain.

## Boundaries and open work
- These are typed contracts, not yet a persistent source registry or identity-resolution service.
- No real sources are registered or approved by this package.
- No universal freshness threshold is introduced; freshness profiles remain data-class and consumer specific.
- Alias verification, merge/split governance and evidence-backed identity resolution remain future work.
- Existing engine universes and source-specific policies remain authoritative.
