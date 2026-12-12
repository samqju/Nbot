"""Gross-only simulator for the uniform all-decision counterfactual policy.

Separate from the selector-based shadow simulator and actual virtual trades.
Every PLANNED decision is walked over the same future OHLC window. Ambiguous
intrabar stop/target ordering is UNSCORABLE. This emits no fills, costs,
funding, labels, or order authority.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math

from .v5_experience import DecisionBatch
from .v5_counterfactual_capture import CounterfactualCandleBatch
from .v5_counterfactual_policy import (
    CounterfactualEntryPlanBatch, POLICY_ID as ENTRY_POLICY_ID,
    build_counterfactual_entry_plans,
)
from .v5_counterfactual_simulator import ORDER_AUTHORITY
from .models import Candle

VERSION = "NBOT_V5_COUNTERFACTUAL_POLICY_SHADOW_V1"
SIMULATION_POLICY_ID = "ALL_DECISIONS_ATR1_FIXED2R_OHLC_GROSS_V1"


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CounterfactualPolicyPathResult:
    decision_id: str
    symbol: str
    side: str
    decision_status: str
    plan_status: str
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
    plan_digest: str
    decision_candle_coverage_digest: str | None
    future_candle_coverage_digest: str | None
    policy_id: str = SIMULATION_POLICY_ID


@dataclass(frozen=True)
class CounterfactualPolicySimulation:
    version: str
    policy_id: str
    entry_policy_id: str
    decision_batch_digest: str
    decision_candle_batch_digest: str
    future_candle_batch_digest: str
    decision_as_of_ms: int
    rows: tuple[CounterfactualPolicyPathResult, ...]
    digest: str
    training_examples: tuple = ()
    order_authority: str = ORDER_AUTHORITY


def _simulate_one(decision, plan, coverage):
    common = dict(
        decision_id=decision.decision_id, symbol=decision.symbol,
        side=decision.side, decision_status=decision.status,
        plan_status=plan.status, entry_time_ms=plan.entry_time_ms,
        entry_reference_price=plan.entry_reference_price,
        stop_reference_price=plan.stop_reference_price,
        target_reference_price=plan.target_reference_price,
        exit_time_ms=None, exit_reference_price=None, gross_r=None,
        bars_examined=0, decision_digest=decision.digest,
        plan_digest=plan.digest,
        decision_candle_coverage_digest=plan.decision_candle_coverage_digest,
        future_candle_coverage_digest=plan.future_candle_coverage_digest,
    )
    if plan.status != "PLANNED":
        return CounterfactualPolicyPathResult(
            **common, status="NO_PLAN", reason=plan.reason,
        )
    if coverage is None or coverage.status != "COMPLETE":
        return CounterfactualPolicyPathResult(
            **common, status="NO_OUTCOME",
            reason="FUTURE_CANDLE_COVERAGE_INCOMPLETE",
        )

    entry = float(plan.entry_reference_price)
    stop = float(plan.stop_reference_price)
    target = float(plan.target_reference_price)
    risk = float(plan.risk_distance)
    direction = 1.0 if decision.side == "LONG" else -1.0
    for index, candle in enumerate(coverage.candles):
        if not isinstance(candle, Candle):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_SIMULATION_CANDLE_INVALID")
        if decision.side == "LONG":
            if candle.open_price <= stop:
                exit_price, reason = candle.open_price, "STOP_GAP_AT_OPEN"
            elif candle.open_price >= target:
                exit_price, reason = target, "TARGET_GAP_AT_OPEN"
            else:
                stop_hit = candle.low_price <= stop
                target_hit = candle.high_price >= target
                if stop_hit and target_hit:
                    return CounterfactualPolicyPathResult(
                        **{**common, "bars_examined": index + 1},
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
                    return CounterfactualPolicyPathResult(
                        **{**common, "bars_examined": index + 1},
                        status="UNSCORABLE",
                        reason="AMBIGUOUS_INTRABAR_STOP_AND_TARGET",
                    )
                if stop_hit:
                    exit_price, reason = stop, "STOP_TOUCHED"
                elif target_hit:
                    exit_price, reason = target, "TARGET_TOUCHED"
                else:
                    continue
        gross_r = direction * (exit_price - entry) / risk
        return CounterfactualPolicyPathResult(
            **{
                **common, "exit_time_ms": candle.close_time_ms,
                "exit_reference_price": exit_price, "gross_r": gross_r,
                "bars_examined": index + 1,
            },
            status="GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY",
            reason=reason,
        )

    last = coverage.candles[-1]
    gross_r = direction * (last.close_price - entry) / risk
    return CounterfactualPolicyPathResult(
        **{
            **common, "exit_time_ms": last.close_time_ms,
            "exit_reference_price": last.close_price,
            "gross_r": gross_r, "bars_examined": len(coverage.candles),
        },
        status="GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY",
        reason="FOUR_HOUR_HORIZON_CLOSE",
    )


def simulate_counterfactual_policy_paths(
    decision_batch: DecisionBatch,
    decision_candle_batch,
    future_candle_batch: CounterfactualCandleBatch,
    plan_batch: CounterfactualEntryPlanBatch,
) -> CounterfactualPolicySimulation:
    """Rebuild plans from frozen sources, then simulate every directional row."""
    expected_plans = build_counterfactual_entry_plans(
        decision_batch, decision_candle_batch, future_candle_batch,
    )
    if plan_batch != expected_plans:
        raise ValueError("V5_COUNTERFACTUAL_POLICY_SIMULATION_PLAN_MISMATCH")
    by_decision = {row.decision_id: row for row in decision_batch.records}
    by_plan = {row.decision_id: row for row in plan_batch.rows}
    by_coverage = {row.symbol: row for row in future_candle_batch.coverage}
    if (len(by_decision) != len(decision_batch.records)
            or set(by_decision) != set(by_plan)):
        raise ValueError("V5_COUNTERFACTUAL_POLICY_SIMULATION_DECISION_COVERAGE_INVALID")
    rows = tuple(
        _simulate_one(
            decision, by_plan[decision.decision_id],
            by_coverage.get(decision.symbol),
        )
        for decision in decision_batch.records
    )
    payload = {
        "version": VERSION, "policy_id": SIMULATION_POLICY_ID,
        "entry_policy_id": ENTRY_POLICY_ID,
        "decision_batch_digest": decision_batch.digest,
        "decision_candle_batch_digest": decision_candle_batch.digest,
        "future_candle_batch_digest": future_candle_batch.digest,
        "plan_batch_digest": plan_batch.digest,
        "decision_as_of_ms": future_candle_batch.decision_as_of_ms,
        "rows": [asdict(row) for row in rows],
        "training_examples": [], "order_authority": ORDER_AUTHORITY,
    }
    return CounterfactualPolicySimulation(
        VERSION, SIMULATION_POLICY_ID, ENTRY_POLICY_ID,
        decision_batch.digest, decision_candle_batch.digest,
        future_candle_batch.digest, future_candle_batch.decision_as_of_ms,
        rows, _digest(payload),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_POLICY_SIMULATOR_HAS_NO_ORDER_AUTHORITY")
