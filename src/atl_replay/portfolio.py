"""Event-driven, simulation-only portfolio sizing and risk accounting.

This module intentionally does not infer an equity curve by compounding isolated
trade returns. It schedules concurrent positions, sizes them from stop distance,
enforces explicit exposure/risk limits, and realizes P&L when each trade exits.

Drawdown is realized-equity drawdown only. Intratrade mark-to-market drawdown
cannot be calculated without a synchronized price path for every open position.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Sequence

from .ledger import ReplayEvent


@dataclass(frozen=True)
class PortfolioRiskPolicy:
    starting_equity: float
    risk_per_trade_pct: float
    max_total_open_risk_pct: float
    max_positions: int
    max_position_notional_pct: float = 100.0
    max_total_notional_pct: float = 100.0

    def __post_init__(self) -> None:
        numbers = (
            self.starting_equity,
            self.risk_per_trade_pct,
            self.max_total_open_risk_pct,
            self.max_position_notional_pct,
            self.max_total_notional_pct,
        )
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in numbers):
            raise ValueError("portfolio policy values must be finite numbers")
        if self.starting_equity <= 0:
            raise ValueError("starting_equity must be positive")
        if not 0 < self.risk_per_trade_pct <= 100:
            raise ValueError("risk_per_trade_pct must be in (0, 100]")
        if not 0 < self.max_total_open_risk_pct <= 100:
            raise ValueError("max_total_open_risk_pct must be in (0, 100]")
        if type(self.max_positions) is not int or self.max_positions < 1:
            raise ValueError("max_positions must be a positive integer")
        if not 0 < self.max_position_notional_pct <= 100:
            raise ValueError("max_position_notional_pct must be in (0, 100]")
        if not 0 < self.max_total_notional_pct <= 100:
            raise ValueError("max_total_notional_pct must be in (0, 100]")


@dataclass(frozen=True)
class PortfolioTrade:
    symbol: str
    family: str
    signal_time_ms: int
    entry_time_ms: int
    exit_time_ms: int
    entry_price: float
    stop_price: float
    net_return: float
    dataset_hash: str


@dataclass(frozen=True)
class PortfolioDecision:
    symbol: str
    family: str
    entry_time_ms: int
    exit_time_ms: int
    status: str
    reason: str | None
    equity_at_entry: float | None
    position_notional: float | None
    planned_risk_amount: float | None
    realized_pnl: float | None
    equity_after_exit: float | None


@dataclass(frozen=True)
class PortfolioSimulationResult:
    starting_equity: float
    ending_equity: float
    total_return: float
    realized_max_drawdown_pct: float
    peak_equity: float
    accepted_trades: int
    rejected_trades: int
    pending_events: int
    decisions: tuple[PortfolioDecision, ...]
    equity_curve: tuple[dict, ...]
    drawdown_basis: str = "REALIZED_EQUITY_ONLY_NO_INTRATRADE_MARK_TO_MARKET"

    @property
    def complete(self) -> bool:
        return self.pending_events == 0


def _trade_from_event(event: ReplayEvent) -> PortfolioTrade:
    if event.status != "CLOSED":
        raise ValueError("only CLOSED replay events can be portfolio candidates")
    if (
        event.entry_time_ms is None or event.exit_time_ms is None
        or event.raw_entry is None or event.stop is None
        or event.net_return is None or not isinstance(event.dataset_hash, str)
        or not event.dataset_hash.strip()
    ):
        raise ValueError("closed event lacks required portfolio sizing/exit fields")
    timestamps = (event.signal_time_ms, event.entry_time_ms, event.exit_time_ms)
    if any(type(value) is not int or value < 0 for value in timestamps):
        raise ValueError("closed event has invalid timestamps")
    if any(not isinstance(value, str) or not value.strip() for value in (event.symbol, event.family)):
        raise ValueError("closed event has invalid symbol or family")
    values = (event.raw_entry, event.stop, event.net_return)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) for value in values):
        raise ValueError("closed event has invalid numeric trade fields")
    if event.raw_entry <= 0 or event.stop <= 0 or event.stop >= event.raw_entry:
        raise ValueError("long trade requires positive stop below entry")
    if event.net_return < -1.0:
        raise ValueError("spot-long net return cannot be below -100%")
    if event.exit_time_ms <= event.entry_time_ms:
        raise ValueError("trade exit must occur after entry")
    return PortfolioTrade(
        symbol=event.symbol,
        family=event.family,
        signal_time_ms=event.signal_time_ms,
        entry_time_ms=event.entry_time_ms,
        exit_time_ms=event.exit_time_ms,
        entry_price=float(event.raw_entry),
        stop_price=float(event.stop),
        net_return=float(event.net_return),
        dataset_hash=event.dataset_hash,
    )


def simulate_portfolio(
    events: Sequence[ReplayEvent],
    policy: PortfolioRiskPolicy,
) -> PortfolioSimulationResult:
    """Run a deterministic long-only portfolio simulation from closed events.

    At a shared timestamp, exits are processed before new entries. New entries
    are ordered by (entry timestamp, family, symbol). Position notional is
    bounded by both per-trade stop risk and a no-leverage notional cap.
    """
    trades = []
    pending = 0
    for event in events:
        if event.status == "MATURITY_PENDING":
            pending += 1
        elif event.status == "CLOSED":
            trades.append(_trade_from_event(event))
        elif event.status in {"REJECTED", "SIGNAL_ONLY"}:
            continue
        else:
            raise ValueError(f"unsupported event status: {event.status}")

    trades.sort(key=lambda t: (t.entry_time_ms, t.family, t.symbol, t.exit_time_ms))
    equity = float(policy.starting_equity)
    peak = equity
    max_drawdown = 0.0
    open_positions: dict[int, dict] = {}
    decisions: list[PortfolioDecision] = []
    curve = [{"time_ms": trades[0].entry_time_ms if trades else 0, "equity": equity, "event": "START"}]
    accepted = rejected = 0
    next_id = 0

    # Exit queue is represented by open positions; at each entry timestamp,
    # settle every position whose exit timestamp is <= that timestamp.
    for trade in trades:
        due = sorted(
            ((pid, pos) for pid, pos in open_positions.items()
             if pos["trade"].exit_time_ms <= trade.entry_time_ms),
            key=lambda item: (item[1]["trade"].exit_time_ms, item[1]["trade"].family,
                              item[1]["trade"].symbol, item[0]),
        )
        for pid, pos in due:
            pnl = pos["notional"] * pos["trade"].net_return
            equity += pnl
            del open_positions[pid]
            peak = max(peak, equity)
            dd = (peak - equity) / peak if peak > 0 else 1.0
            max_drawdown = max(max_drawdown, dd)
            decisions.append(PortfolioDecision(
                symbol=pos["trade"].symbol, family=pos["trade"].family,
                entry_time_ms=pos["trade"].entry_time_ms,
                exit_time_ms=pos["trade"].exit_time_ms, status="CLOSED",
                reason=None, equity_at_entry=pos["equity_at_entry"],
                position_notional=pos["notional"], planned_risk_amount=pos["risk"],
                realized_pnl=pnl, equity_after_exit=equity,
            ))
            curve.append({"time_ms": pos["trade"].exit_time_ms, "equity": equity, "event": "EXIT"})

        stop_distance_pct = (trade.entry_price - trade.stop_price) / trade.entry_price
        if len(open_positions) >= policy.max_positions:
            reason = "MAX_OPEN_POSITIONS"
        else:
            committed_risk = sum(pos["risk"] for pos in open_positions.values())
            risk_budget = equity * policy.max_total_open_risk_pct / 100.0
            desired_risk = equity * policy.risk_per_trade_pct / 100.0
            available_risk = risk_budget - committed_risk
            if available_risk <= 0:
                reason = "TOTAL_OPEN_RISK_LIMIT"
            elif stop_distance_pct <= 0:
                reason = "INVALID_STOP_DISTANCE"
            else:
                risk = min(desired_risk, available_risk)
                open_notional = sum(pos["notional"] for pos in open_positions.values())
                total_notional_cap = equity * policy.max_total_notional_pct / 100.0
                available_notional = total_notional_cap - open_notional
                notional = min(
                    risk / stop_distance_pct,
                    equity * policy.max_position_notional_pct / 100.0,
                    available_notional,
                )
                if notional <= 0:
                    reason = "TOTAL_NOTIONAL_LIMIT"
                elif notional * stop_distance_pct <= 0:
                    reason = "POSITION_SIZE_ZERO"
                else:
                    reason = None

        if reason is not None:
            rejected += 1
            decisions.append(PortfolioDecision(
                symbol=trade.symbol, family=trade.family,
                entry_time_ms=trade.entry_time_ms, exit_time_ms=trade.exit_time_ms,
                status="REJECTED", reason=reason, equity_at_entry=None,
                position_notional=None, planned_risk_amount=None,
                realized_pnl=None, equity_after_exit=None,
            ))
            continue

        # If the notional cap binds, actual planned risk is lower than desired.
        actual_risk = notional * stop_distance_pct
        open_positions[next_id] = {
            "trade": trade, "notional": notional, "risk": actual_risk,
            "equity_at_entry": equity,
        }
        next_id += 1
        accepted += 1
        curve.append({"time_ms": trade.entry_time_ms, "equity": equity, "event": "ENTRY"})

    for pid, pos in sorted(
        open_positions.items(),
        key=lambda item: (item[1]["trade"].exit_time_ms, item[1]["trade"].family,
                          item[1]["trade"].symbol, item[0]),
    ):
        pnl = pos["notional"] * pos["trade"].net_return
        equity += pnl
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 1.0
        max_drawdown = max(max_drawdown, dd)
        decisions.append(PortfolioDecision(
            symbol=pos["trade"].symbol, family=pos["trade"].family,
            entry_time_ms=pos["trade"].entry_time_ms,
            exit_time_ms=pos["trade"].exit_time_ms, status="CLOSED",
            reason=None, equity_at_entry=pos["equity_at_entry"],
            position_notional=pos["notional"], planned_risk_amount=pos["risk"],
            realized_pnl=pnl, equity_after_exit=equity,
        ))
        curve.append({"time_ms": pos["trade"].exit_time_ms, "equity": equity, "event": "EXIT"})

    return PortfolioSimulationResult(
        starting_equity=policy.starting_equity,
        ending_equity=equity,
        total_return=equity / policy.starting_equity - 1.0,
        realized_max_drawdown_pct=max_drawdown * 100.0,
        peak_equity=peak,
        accepted_trades=accepted,
        rejected_trades=rejected,
        pending_events=pending,
        decisions=tuple(decisions),
        equity_curve=tuple(curve),
    )
