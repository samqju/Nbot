"""Uniform all-decision counterfactual entry-plan policy for V5.

This is a retrospective research policy, not the Nbot selector and not an
execution model. It applies the same first-future-open entry and one-ATR stop
anchored to the last completed decision candle to every directional decision,
including rejected opportunities. Gross OHLC outcomes remain separate from
fills, costs, funding and training labels.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math

from .models import Candle
from .v5_experience import (
    CandleBatch, DecisionBatch, DecisionRecord, INTERVAL_MS, LOOKBACK,
)
from .v5_counterfactual_capture import (
    CounterfactualCandleBatch, _decision_batch_symbols,
)
from .v5_counterfactual_simulator import _validate_candle_batch, ORDER_AUTHORITY

VERSION = "NBOT_V5_COUNTERFACTUAL_ENTRY_POLICY_V1"
POLICY_ID = "ALL_DECISIONS_FIRST_FUTURE_OPEN_DECISION_CLOSE_ATR1_FIXED2R_V1"
ATR_PERIODS = 14
TARGET_R = 2.0


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CounterfactualEntryPlan:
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
    risk_distance: float | None
    decision_digest: str
    decision_candle_coverage_digest: str | None
    future_candle_coverage_digest: str | None
    digest: str
    policy_id: str = POLICY_ID


@dataclass(frozen=True)
class CounterfactualEntryPlanBatch:
    version: str
    policy_id: str
    decision_batch_digest: str
    decision_candle_batch_digest: str
    future_candle_batch_digest: str
    decision_as_of_ms: int
    rows: tuple[CounterfactualEntryPlan, ...]
    digest: str
    order_authority: str = ORDER_AUTHORITY


def _validate_decision_candles(
    decisions: DecisionBatch, candles: CandleBatch,
) -> dict[str, object]:
    symbols = _decision_batch_symbols(decisions)
    for decision in decisions.records:
        decision_payload = {
            "decision_id": decision.decision_id,
            "event_open_ms": decision.event_open_ms,
            "symbol": decision.symbol, "side": decision.side,
            "status": decision.status, "reason": decision.reason,
            "setup": decision.setup, "regime": decision.regime,
            "feature_digest": decision.feature_digest,
            "cost_r_estimate": decision.cost_r_estimate,
            "initial_stop_price": decision.initial_stop_price,
            "selection_policy_id": decision.selection_policy_id,
            "universe_digest": decision.universe_digest,
            "candle_batch_digest": decision.candle_batch_digest,
        }
        if (_digest(decision_payload) != decision.digest
                or decision.event_open_ms != decisions.event_open_ms
                or decision.universe_digest != decisions.universe_digest
                or decision.candle_batch_digest != decisions.candle_batch_digest
                or decision.side not in ("LONG", "SHORT")
                or decision.status not in ("QUALIFIED", "REJECTED", "UNSCORABLE")):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_RECORD_INVALID")
    if (not isinstance(candles, CandleBatch)
            or candles.version != "NBOT_V5_FULL_CANDLE_EXPERIENCE_V1"
            or candles.order_authority != ORDER_AUTHORITY
            or candles.event_open_ms != decisions.event_open_ms
            or candles.universe_digest != decisions.universe_digest
            or candles.digest != decisions.candle_batch_digest
            or tuple(row.symbol for row in candles.coverage) != symbols):
        raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLES_MISMATCH")
    expected_times = tuple(
        decisions.event_open_ms - (LOOKBACK - 1) * INTERVAL_MS + i * INTERVAL_MS
        for i in range(LOOKBACK)
    )
    for row in candles.coverage:
        payload = {
            "symbol": row.symbol, "status": row.status, "reason": row.reason,
            "candles": [asdict(candle) for candle in row.candles],
        }
        if _digest(payload) != row.digest:
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_COVERAGE_DIGEST_INVALID")
        if row.status == "COMPLETE":
            if (row.reason is not None or len(row.candles) != LOOKBACK
                    or any(not isinstance(candle, Candle)
                           or candle.symbol != row.symbol
                           or candle.open_time_ms != stamp
                           for candle, stamp in zip(row.candles, expected_times))
                    or any(candle.close_time_ms > candles.finished_at_ms
                           for candle in row.candles)):
                raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_WINDOW_INVALID")
        elif row.status != "INCOMPLETE" or not row.reason or row.candles:
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_COVERAGE_INVALID")
    payload = {
        "version": candles.version,
        "event_open_ms": candles.event_open_ms,
        "universe_digest": candles.universe_digest,
        "started_at_ms": candles.started_at_ms,
        "finished_at_ms": candles.finished_at_ms,
        "source_capture": asdict(candles.source_capture),
        "coverage": [asdict(row) for row in candles.coverage],
    }
    if _digest(payload) != candles.digest:
        raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_BATCH_DIGEST_INVALID")
    return {row.symbol: row for row in candles.coverage}


def _atr(candles: tuple[Candle, ...]) -> float:
    if len(candles) < ATR_PERIODS + 1:
        return float("nan")
    ranges = []
    for previous, current in zip(
        candles[-(ATR_PERIODS + 1):-1], candles[-ATR_PERIODS:],
    ):
        ranges.append(max(
            current.high_price - current.low_price,
            abs(current.high_price - previous.close_price),
            abs(current.low_price - previous.close_price),
        ))
    return sum(ranges) / len(ranges)


def _build_one(
    decision: DecisionRecord, decision_coverage, future_coverage,
    *, first_future_open_ms: int,
) -> CounterfactualEntryPlan:
    past_digest = decision_coverage.digest if decision_coverage is not None else None
    future_digest = future_coverage.digest if future_coverage is not None else None
    base = {
        "decision_id": decision.decision_id, "symbol": decision.symbol,
        "side": decision.side, "decision_status": decision.status,
        "entry_time_ms": None, "entry_reference_price": None,
        "stop_reference_price": None, "target_reference_price": None,
        "risk_distance": None, "decision_digest": decision.digest,
        "decision_candle_coverage_digest": past_digest,
        "future_candle_coverage_digest": future_digest,
        "policy_id": POLICY_ID,
    }
    reason = None
    if decision_coverage is None or decision_coverage.status != "COMPLETE":
        reason = "DECISION_CANDLE_HISTORY_INCOMPLETE"
    elif future_coverage is None or future_coverage.status != "COMPLETE":
        reason = "FUTURE_CANDLE_COVERAGE_INCOMPLETE"
    else:
        atr = _atr(decision_coverage.candles)
        if not math.isfinite(atr) or atr <= 0:
            reason = "DECISION_ATR_INVALID"
        else:
            last_close = decision_coverage.candles[-1].close_price
            entry = future_coverage.candles[0].open_price
            direction = 1.0 if decision.side == "LONG" else -1.0
            stop = last_close - direction * atr
            if not math.isfinite(entry) or entry <= 0 or not math.isfinite(stop) or stop <= 0:
                reason = "ENTRY_OR_ATR_STOP_INVALID"
            elif (decision.side == "LONG" and stop >= entry) or (
                decision.side == "SHORT" and stop <= entry
            ):
                reason = "FUTURE_OPEN_GAPPED_THROUGH_DECISION_ATR_STOP"
            else:
                risk = abs(entry - stop)
                target = entry + direction * TARGET_R * risk
                payload = {
                    **base,
                    "entry_time_ms": first_future_open_ms,
                    "entry_reference_price": entry,
                    "stop_reference_price": stop,
                    "target_reference_price": target,
                    "risk_distance": risk,
                    "status": "PLANNED",
                    "reason": "UNIFORM_ONE_ATR_STOP_FROM_LAST_DECISION_CLOSE",
                }
                return CounterfactualEntryPlan(
                    decision.decision_id, decision.symbol, decision.side,
                    decision.status, "PLANNED",
                    "UNIFORM_ONE_ATR_STOP_FROM_LAST_DECISION_CLOSE",
                    first_future_open_ms, entry, stop, target, risk,
                    decision.digest, past_digest, future_digest,
                    _digest(payload),
                )
    payload = {**base, "status": "NO_PLAN", "reason": reason}
    return CounterfactualEntryPlan(
        decision.decision_id, decision.symbol, decision.side,
        decision.status, "NO_PLAN", reason,
        None, None, None, None, None, decision.digest,
        past_digest, future_digest, _digest(payload),
    )


def build_counterfactual_entry_plans(
    decision_batch: DecisionBatch,
    decision_candle_batch: CandleBatch,
    future_candle_batch: CounterfactualCandleBatch,
) -> CounterfactualEntryPlanBatch:
    """Build the same hypothetical entry/stop rule for every decision row."""
    _decision_batch_symbols(decision_batch)
    past = _validate_decision_candles(decision_batch, decision_candle_batch)
    _validate_candle_batch(decision_batch, future_candle_batch)
    if (future_candle_batch.decision_batch_digest != decision_batch.digest
            or future_candle_batch.universe_digest != decision_batch.universe_digest
            or future_candle_batch.event_open_ms != decision_batch.event_open_ms):
        raise ValueError("V5_COUNTERFACTUAL_POLICY_FUTURE_CANDLES_MISMATCH")
    future = {row.symbol: row for row in future_candle_batch.coverage}
    rows = tuple(
        _build_one(
            decision, past.get(decision.symbol), future.get(decision.symbol),
            first_future_open_ms=future_candle_batch.first_future_open_ms,
        )
        for decision in decision_batch.records
    )
    if (len(rows) != len(decision_batch.records)
            or len({row.decision_id for row in rows}) != len(rows)):
        raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_COVERAGE_INVALID")
    payload = {
        "version": VERSION, "policy_id": POLICY_ID,
        "decision_batch_digest": decision_batch.digest,
        "decision_candle_batch_digest": decision_candle_batch.digest,
        "future_candle_batch_digest": future_candle_batch.digest,
        "decision_as_of_ms": future_candle_batch.decision_as_of_ms,
        "rows": [asdict(row) for row in rows],
        "order_authority": ORDER_AUTHORITY,
    }
    return CounterfactualEntryPlanBatch(
        VERSION, POLICY_ID, decision_batch.digest, decision_candle_batch.digest,
        future_candle_batch.digest, future_candle_batch.decision_as_of_ms,
        rows, _digest(payload),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_ENTRY_POLICY_HAS_NO_ORDER_AUTHORITY")
