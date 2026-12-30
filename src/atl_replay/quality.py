"""Fail-closed, point-in-time market-quality evidence gates.

This module does not fetch or invent liquidity/token metadata. Callers must supply
source-backed snapshots and an explicit policy. A missing or non-point-in-time
field is NOT_EVALUABLE, never an implicit pass.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Optional, Sequence


@dataclass(frozen=True)
class MarketQualityPolicy:
    min_quote_turnover_usd_24h: float
    max_spread_bps: float
    min_bid_depth_usd: float
    min_ask_depth_usd: float
    max_snapshot_age_seconds: int
    max_next_30d_unlock_pct_circulating: float
    require_verified_token_identity: bool = True
    require_supply_and_unlock_data: bool = True

    def __post_init__(self) -> None:
        numeric = (
            self.min_quote_turnover_usd_24h,
            self.max_spread_bps,
            self.min_bid_depth_usd,
            self.min_ask_depth_usd,
            self.max_next_30d_unlock_pct_circulating,
        )
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0 for value in numeric):
            raise ValueError("quality thresholds must be finite nonnegative numbers")
        if type(self.max_snapshot_age_seconds) is not int or self.max_snapshot_age_seconds < 0:
            raise ValueError("max_snapshot_age_seconds must be a nonnegative integer")


@dataclass(frozen=True)
class MarketQualityEvidence:
    symbol: str
    signal_time_ms: int
    snapshot_as_of_ms: Optional[int]
    available_at_ms: Optional[int]
    quote_turnover_usd_24h: Optional[float]
    spread_bps: Optional[float]
    bid_depth_usd: Optional[float]
    ask_depth_usd: Optional[float]
    token_identity_verified: Optional[bool]
    circulating_supply: Optional[float]
    next_30d_unlock_pct_circulating: Optional[float]
    point_in_time_universe_member: Optional[bool]
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class QualityGateResult:
    symbol: str
    status: str
    reasons: tuple[str, ...]
    evidence_as_of_ms: Optional[int]
    source_ids: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return self.status == "PASS"


def evaluate_market_quality(
    evidence: MarketQualityEvidence,
    policy: MarketQualityPolicy,
) -> QualityGateResult:
    """Evaluate evidence strictly as it was available at the signal timestamp.

    FAIL means a measured policy breach. NOT_EVALUABLE means required evidence
    is missing, stale, future-dated, or lacks provenance. Both block eligibility.
    """
    missing: list[str] = []
    failures: list[str] = []

    if not isinstance(evidence.symbol, str) or not evidence.symbol.strip() or type(evidence.signal_time_ms) is not int or evidence.signal_time_ms < 0:
        raise ValueError("symbol and nonnegative integer signal_time_ms are required")
    if evidence.token_identity_verified is not None and type(evidence.token_identity_verified) is not bool:
        raise ValueError("token_identity_verified must be boolean or None")
    if evidence.point_in_time_universe_member is not None and type(evidence.point_in_time_universe_member) is not bool:
        raise ValueError("point_in_time_universe_member must be boolean or None")

    required = {
        "snapshot_as_of_ms": evidence.snapshot_as_of_ms,
        "available_at_ms": evidence.available_at_ms,
        "quote_turnover_usd_24h": evidence.quote_turnover_usd_24h,
        "spread_bps": evidence.spread_bps,
        "bid_depth_usd": evidence.bid_depth_usd,
        "ask_depth_usd": evidence.ask_depth_usd,
        "point_in_time_universe_member": evidence.point_in_time_universe_member,
    }
    for name, value in required.items():
        if value is None:
            missing.append(name)
    for name in ("snapshot_as_of_ms", "available_at_ms"):
        value = getattr(evidence, name)
        if value is not None and (type(value) is not int or value < 0):
            missing.append(f"{name}_invalid")
    numeric_evidence = (
        "quote_turnover_usd_24h", "spread_bps", "bid_depth_usd",
        "ask_depth_usd", "circulating_supply",
        "next_30d_unlock_pct_circulating",
    )
    for name in numeric_evidence:
        value = getattr(evidence, name)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
        ):
            missing.append(f"{name}_invalid")

    if policy.require_verified_token_identity and evidence.token_identity_verified is None:
        missing.append("token_identity_verified")
    if policy.require_supply_and_unlock_data:
        if evidence.circulating_supply is None:
            missing.append("circulating_supply")
        if evidence.next_30d_unlock_pct_circulating is None:
            missing.append("next_30d_unlock_pct_circulating")

    if evidence.snapshot_as_of_ms is not None:
        if evidence.snapshot_as_of_ms > evidence.signal_time_ms:
            missing.append("snapshot_is_after_signal_time")
        elif evidence.signal_time_ms - evidence.snapshot_as_of_ms > policy.max_snapshot_age_seconds * 1000:
            missing.append("snapshot_stale_at_signal_time")

    if evidence.available_at_ms is not None and evidence.available_at_ms > evidence.signal_time_ms:
        missing.append("evidence_not_yet_public_at_signal_time")

    if not evidence.source_ids or any(not isinstance(item, str) or not item.strip() for item in evidence.source_ids):
        missing.append("source_provenance")

    if evidence.point_in_time_universe_member is False:
        failures.append("not_in_point_in_time_universe")
    if evidence.quote_turnover_usd_24h is not None:
        if evidence.quote_turnover_usd_24h < policy.min_quote_turnover_usd_24h:
            failures.append("quote_turnover_below_minimum")
        if evidence.quote_turnover_usd_24h < 0:
            failures.append("negative_quote_turnover")
    if evidence.spread_bps is not None:
        if evidence.spread_bps > policy.max_spread_bps:
            failures.append("spread_above_maximum")
        if evidence.spread_bps < 0:
            failures.append("negative_spread")
    if evidence.bid_depth_usd is not None:
        if evidence.bid_depth_usd < policy.min_bid_depth_usd:
            failures.append("bid_depth_below_minimum")
        if evidence.bid_depth_usd < 0:
            failures.append("negative_bid_depth")
    if evidence.ask_depth_usd is not None:
        if evidence.ask_depth_usd < policy.min_ask_depth_usd:
            failures.append("ask_depth_below_minimum")
        if evidence.ask_depth_usd < 0:
            failures.append("negative_ask_depth")
    if policy.require_verified_token_identity and evidence.token_identity_verified is False:
        failures.append("token_identity_not_verified")
    if evidence.circulating_supply is not None and evidence.circulating_supply <= 0:
        failures.append("circulating_supply_not_positive")
    if evidence.next_30d_unlock_pct_circulating is not None:
        if evidence.next_30d_unlock_pct_circulating < 0:
            failures.append("negative_unlock_percentage")
        elif evidence.next_30d_unlock_pct_circulating > policy.max_next_30d_unlock_pct_circulating:
            failures.append("next_30d_unlock_above_maximum")

    if failures:
        status = "FAIL"
    elif missing:
        status = "NOT_EVALUABLE"
    else:
        status = "PASS"

    return QualityGateResult(
        symbol=evidence.symbol,
        status=status,
        reasons=tuple(sorted(set(failures + missing))),
        evidence_as_of_ms=evidence.snapshot_as_of_ms,
        source_ids=tuple(sorted(set(evidence.source_ids))),
    )


def evaluate_quality_batch(
    evidence_rows: Sequence[MarketQualityEvidence],
    policy: MarketQualityPolicy,
) -> tuple[QualityGateResult, ...]:
    """Evaluate a batch without allowing one symbol's evidence to fill another's."""
    symbols = [row.symbol for row in evidence_rows]
    if len(symbols) != len(set(symbols)):
        raise ValueError("quality evidence batch must contain one row per symbol")
    return tuple(evaluate_market_quality(row, policy) for row in evidence_rows)



def evaluate_signal_quality(
    signals: Sequence,
    evidence_by_signal: dict[tuple[str, int], MarketQualityEvidence],
    policy: MarketQualityPolicy,
) -> tuple[tuple, dict[tuple[str, int], QualityGateResult]]:
    """Evaluate each raw signal independently; missing evidence never passes."""
    passed = []
    results: dict[tuple[str, int], QualityGateResult] = {}
    for signal in signals:
        key = (signal.symbol, signal.signal_time_ms)
        if key in results:
            if results[key].eligible:
                passed.append(signal)
            continue
        evidence = evidence_by_signal.get(key)
        if evidence is None:
            result = QualityGateResult(
                symbol=signal.symbol,
                status="NOT_EVALUABLE",
                reasons=("evidence_missing_for_signal_time",),
                evidence_as_of_ms=None,
                source_ids=(),
            )
        else:
            result = evaluate_market_quality(evidence, policy)
        results[key] = result
        if result.eligible:
            passed.append(signal)
    return tuple(passed), results


def load_quality_evidence(payload: dict) -> dict[tuple[str, int], MarketQualityEvidence]:
    """Parse a source-backed evidence payload keyed by symbol and signal time."""
    if not isinstance(payload, dict) or not isinstance(payload.get("evidence"), list):
        raise ValueError("quality evidence file must be an object with an evidence array")
    rows = {}
    for index, raw in enumerate(payload["evidence"]):
        if not isinstance(raw, dict):
            raise ValueError(f"quality evidence row {index} must be an object")
        try:
            evidence = MarketQualityEvidence(**raw)
        except TypeError as exc:
            raise ValueError(f"quality evidence row {index} does not match schema: {exc}") from exc
        key = (evidence.symbol, evidence.signal_time_ms)
        if key in rows:
            raise ValueError(f"duplicate quality evidence for {key[0]} at {key[1]}")
        rows[key] = evidence
    return rows
