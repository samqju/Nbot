"""Conservative OHLC counterfactual shadow simulation for V5.

This is a research-only gross-path simulator. It is deliberately NOT an
execution/fill simulator and never emits training examples. OHLC bars cannot
prove intrabar ordering or bid/ask fills; ambiguous stop/target bars are
UNSCORABLE. Fees, slippage, spread and funding remain unverified.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math

from .models import Candle
from .v5_experience import DecisionBatch, DecisionRecord, INTERVAL_MS
from .v5_counterfactual_capture import (
    BARS_PER_HORIZON, CounterfactualCandleBatch, _decision_batch_symbols,
)

VERSION = "NBOT_V5_COUNTERFACTUAL_SHADOW_V1"
POLICY_ID = "FIRST_FUTURE_OPEN_FIXED_2R_OHLC_GROSS_V1"
ORDER_AUTHORITY = "NONE"
EXIT_R_MULTIPLE = 2.0


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CounterfactualPathResult:
    decision_id: str
    symbol: str
    side: str
    decision_status: str
    status: str
    reason: str
    entry_time_ms: int | None
    entry_reference_price: float | None
    stop_reference_price: float | None
    target_reference_price: float | None
    exit_time_ms: int | None
    exit_reference_price: float | None
    gross_r: float | None
    bars_examined: int
    decision_digest: str
    candle_coverage_digest: str | None
    policy_id: str = POLICY_ID


@dataclass(frozen=True)
class CounterfactualSimulation:
    version: str
    policy_id: str
    decision_batch_digest: str
    candle_batch_digest: str
    decision_as_of_ms: int
    rows: tuple[CounterfactualPathResult, ...]
    digest: str
    training_examples: tuple = ()
    order_authority: str = ORDER_AUTHORITY


def _validate_candle_batch(
    decisions: DecisionBatch, candles: CounterfactualCandleBatch,
) -> None:
    symbols = _decision_batch_symbols(decisions)
    if (not isinstance(candles, CounterfactualCandleBatch)
            or candles.version != "NBOT_V5_COUNTERFACTUAL_CANDLES_V1"
            or candles.order_authority != ORDER_AUTHORITY
            or candles.decision_batch_digest != decisions.digest
            or candles.event_open_ms != decisions.event_open_ms
            or candles.universe_digest != decisions.universe_digest
            or tuple(row.symbol for row in candles.coverage) != symbols
            or candles.first_future_open_ms != (
                candles.decision_as_of_ms // INTERVAL_MS + 1
            ) * INTERVAL_MS
            or type(candles.decision_as_of_ms) is not int
            or candles.decision_as_of_ms < decisions.event_open_ms + INTERVAL_MS):
        raise ValueError("V5_COUNTERFACTUAL_SIMULATION_SOURCE_MISMATCH")
    expected = {
        "version": candles.version,
        "event_open_ms": candles.event_open_ms,
        "decision_as_of_ms": candles.decision_as_of_ms,
        "first_future_open_ms": candles.first_future_open_ms,
        "decision_batch_digest": candles.decision_batch_digest,
        "universe_digest": candles.universe_digest,
        "started_at_ms": candles.started_at_ms,
        "finished_at_ms": candles.finished_at_ms,
        "server_time_before_ms": candles.server_time_before_ms,
        "server_time_after_ms": candles.server_time_after_ms,
        "coverage": [asdict(row) for row in candles.coverage],
    }
    if _digest(expected) != candles.digest:
        raise ValueError("V5_COUNTERFACTUAL_SIMULATION_CANDLE_DIGEST_INVALID")
    expected_times = tuple(
        candles.first_future_open_ms + i * INTERVAL_MS
        for i in range(BARS_PER_HORIZON)
    )
    for coverage in candles.coverage:
        payload = {
            "symbol": coverage.symbol, "status": coverage.status,
            "reason": coverage.reason,
            "candles": [asdict(candle) for candle in coverage.candles],
        }
        if _digest(payload) != coverage.digest:
            raise ValueError("V5_COUNTERFACTUAL_SIMULATION_COVERAGE_DIGEST_INVALID")
        if coverage.status == "COMPLETE":
            if (coverage.reason is not None
                    or len(coverage.candles) != BARS_PER_HORIZON
                    or any(not isinstance(candle, Candle)
                           or candle.symbol != coverage.symbol
                           or candle.open_time_ms != stamp
                           for candle, stamp in zip(coverage.candles, expected_times))):
                raise ValueError("V5_COUNTERFACTUAL_SIMULATION_CANDLE_WINDOW_INVALID")
        elif coverage.status != "INCOMPLETE" or not coverage.reason or coverage.candles:
            raise ValueError("V5_COUNTERFACTUAL_SIMULATION_COVERAGE_INVALID")


def _simulate_one(
    decision: DecisionRecord, coverage, *, first_open_ms: int,
) -> CounterfactualPathResult:
    base = dict(
        decision_id=decision.decision_id, symbol=decision.symbol, side=decision.side,
        decision_status=decision.status, entry_time_ms=None,
        entry_reference_price=None, stop_reference_price=decision.initial_stop_price,
        target_reference_price=None, exit_time_ms=None, exit_reference_price=None,
        gross_r=None, bars_examined=0, decision_digest=decision.digest,
        candle_coverage_digest=coverage.digest if coverage is not None else None,
    )
    if decision.status != "QUALIFIED":
        return CounterfactualPathResult(
            **base, status="NOT_SELECTED_NO_ENTRY",
            reason="DECISION_WAS_NOT_QUALIFIED; NOT COUNTED AS A LOSS",
        )
    if coverage is None or coverage.status != "COMPLETE":
        return CounterfactualPathResult(
            **base, status="NO_OUTCOME",
            reason=(coverage.reason if coverage is not None else "SYMBOL_COVERAGE_MISSING"),
        )
    if decision.initial_stop_price is None:
        return CounterfactualPathResult(
            **base, status="NO_ENTRY_PLAN", reason="INITIAL_STOP_MISSING",
        )

    bars = coverage.candles
    entry = bars[0].open_price
    stop = float(decision.initial_stop_price)
    if not math.isfinite(stop) or stop <= 0:
        return CounterfactualPathResult(
            **base, status="NO_ENTRY_PLAN", reason="INITIAL_STOP_INVALID",
        )
    if ((decision.side == "LONG" and stop >= entry)
            or (decision.side == "SHORT" and stop <= entry)):
        return CounterfactualPathResult(
            **base, status="NO_ENTRY_PLAN",
            reason="STOP_NOT_ON_LOSS_SIDE_OF_FIRST_FUTURE_OPEN",
        )
    risk = abs(entry - stop)
    direction = 1.0 if decision.side == "LONG" else -1.0
    target = entry + direction * EXIT_R_MULTIPLE * risk
    result_base = dict(
        base, entry_time_ms=first_open_ms, entry_reference_price=entry,
        target_reference_price=target,
    )

    for index, candle in enumerate(bars):
        # First candle includes the hypothetical entry at its open. A gap
        # through the stop is conservatively marked at the worse opening price.
        if decision.side == "LONG":
            if candle.open_price <= stop:
                exit_price, reason = candle.open_price, "STOP_GAP_AT_OPEN"
            elif candle.open_price >= target:
                exit_price, reason = target, "TARGET_GAP_AT_OPEN"
            else:
                stop_hit = candle.low_price <= stop
                target_hit = candle.high_price >= target
                if stop_hit and target_hit:
                    return CounterfactualPathResult(
                        **{**result_base, "bars_examined": index + 1},
                        status="UNSCORABLE",
                        reason="AMBIGUOUS_INTRABAR_STOP_AND_TARGET",
                    )
                if stop_hit:
                    exit_price, reason = stop, "STOP_TOUCHED"
                elif target_hit:
                    exit_price, reason = target, "TARGET_TOUCHED"
                else:
                    continue
        else:
            if candle.open_price >= stop:
                exit_price, reason = candle.open_price, "STOP_GAP_AT_OPEN"
            elif candle.open_price <= target:
                exit_price, reason = target, "TARGET_GAP_AT_OPEN"
            else:
                stop_hit = candle.high_price >= stop
                target_hit = candle.low_price <= target
                if stop_hit and target_hit:
                    return CounterfactualPathResult(
                        **result_base, status="UNSCORABLE",
                        reason="AMBIGUOUS_INTRABAR_STOP_AND_TARGET",
                        bars_examined=index + 1,
                    )
                if stop_hit:
                    exit_price, reason = stop, "STOP_TOUCHED"
                elif target_hit:
                    exit_price, reason = target, "TARGET_TOUCHED"
                else:
                    continue
        gross_r = direction * (exit_price - entry) / risk
        return CounterfactualPathResult(
            **{
                **result_base,
                "exit_time_ms": candle.close_time_ms,
                "exit_reference_price": exit_price,
                "gross_r": gross_r,
                "bars_examined": index + 1,
            },
            status="GROSS_ONLY_PENDING_COST_AND_FUNDING",
            reason=reason,
        )

    last = bars[-1]
    gross_r = direction * (last.close_price - entry) / risk
    return CounterfactualPathResult(
        **{
            **result_base,
            "exit_time_ms": last.close_time_ms,
            "exit_reference_price": last.close_price,
            "gross_r": gross_r,
            "bars_examined": len(bars),
        },
        status="GROSS_ONLY_PENDING_COST_AND_FUNDING",
        reason="FOUR_HOUR_HORIZON_CLOSE",
    )


def simulate_counterfactual_paths(
    decision_batch: DecisionBatch,
    candle_batch: CounterfactualCandleBatch,
) -> CounterfactualSimulation:
    """Create one manifest row per decision; no fees/funding/training labels.

    The caller-supplied decision_as_of_ms is carried from the candle-capture
    batch and must be bound to the authoritative persisted decision context by
    the orchestration layer before this function is called. This pure function
    can verify source-batch equality, but cannot independently prove that
    context linkage. Results are gross reference-price paths only.
    """
    _validate_candle_batch(decision_batch, candle_batch)
    by_symbol = {row.symbol: row for row in candle_batch.coverage}
    rows = tuple(
        _simulate_one(
            decision, by_symbol.get(decision.symbol),
            first_open_ms=candle_batch.first_future_open_ms,
        )
        for decision in decision_batch.records
    )
    if len(rows) != len(decision_batch.records) or len({
        row.decision_id for row in rows
    }) != len(rows):
        raise ValueError("V5_COUNTERFACTUAL_SIMULATION_DECISION_COVERAGE_INVALID")
    payload = {
        "version": VERSION, "policy_id": POLICY_ID,
        "decision_batch_digest": decision_batch.digest,
        "candle_batch_digest": candle_batch.digest,
        "decision_as_of_ms": candle_batch.decision_as_of_ms,
        "rows": [asdict(row) for row in rows],
        "training_examples": [],
        "order_authority": ORDER_AUTHORITY,
    }
    return CounterfactualSimulation(
        VERSION, POLICY_ID, decision_batch.digest, candle_batch.digest,
        candle_batch.decision_as_of_ms, rows, _digest(payload),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_SIMULATOR_HAS_NO_ORDER_AUTHORITY")
