"""Deterministic, non-executing exit-policy evaluator for paper-trade research.

This module proposes exit actions from point-in-time observations. It never
changes a PaperTrade, moves a stop, submits an order, or closes a position.
Candidate parameters must be evaluated out-of-sample before runtime activation.
"""
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class ExitAction(StrEnum):
    HOLD = "HOLD"
    DATA_HOLD = "DATA_HOLD"
    CLOSE_STOP = "CLOSE_STOP"
    CLOSE_STRUCTURE_INVALID = "CLOSE_STRUCTURE_INVALID"
    CLOSE_STRATEGY_SIGNAL = "CLOSE_STRATEGY_SIGNAL"
    CLOSE_TIME = "CLOSE_TIME"
    TAKE_PARTIAL = "TAKE_PARTIAL"
    MOVE_STOP_TO_BREAKEVEN = "MOVE_STOP_TO_BREAKEVEN"
    RAISE_TRAILING_STOP = "RAISE_TRAILING_STOP"


@dataclass(frozen=True, slots=True)
class ExitPolicyParameters:
    """Candidate thresholds are explicit; there are deliberately no defaults."""

    breakeven_activation_r: Decimal
    partial_take_profit_r: Decimal
    partial_close_fraction: Decimal
    trailing_activation_r: Decimal
    trailing_distance_r: Decimal
    max_holding_seconds: int

    def __post_init__(self) -> None:
        for name in (
            "breakeven_activation_r", "partial_take_profit_r",
            "partial_close_fraction", "trailing_activation_r",
            "trailing_distance_r",
        ):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.breakeven_activation_r <= 0 or self.partial_take_profit_r <= 0:
            raise ValueError("profit activation thresholds must be positive")
        if self.trailing_activation_r <= 0 or self.trailing_distance_r <= 0:
            raise ValueError("trailing thresholds must be positive")
        if not Decimal("0") < self.partial_close_fraction < Decimal("1"):
            raise ValueError("partial_close_fraction must be between zero and one")
        if type(self.max_holding_seconds) is not int or self.max_holding_seconds <= 0:
            raise ValueError("max_holding_seconds must be a positive integer")


@dataclass(frozen=True, slots=True)
class ExitObservation:
    """One point-in-time evaluation, with R measured after estimated costs."""

    current_r: Decimal
    best_favorable_r: Decimal
    current_stop_r: Decimal
    holding_seconds: int
    quote_healthy: bool
    exit_book_liquid: bool
    stop_triggered: bool = False
    structure_invalidated: bool = False
    strategy_exit_signal: bool = False
    partial_already_taken: bool = False

    def __post_init__(self) -> None:
        for name in ("current_r", "best_favorable_r", "current_stop_r"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.best_favorable_r < 0:
            raise ValueError("best_favorable_r cannot be negative")
        if type(self.holding_seconds) is not int or self.holding_seconds < 0:
            raise ValueError("holding_seconds must be a non-negative integer")
        for name in (
            "quote_healthy", "exit_book_liquid", "stop_triggered",
            "structure_invalidated", "strategy_exit_signal",
            "partial_already_taken",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be boolean")


@dataclass(frozen=True, slots=True)
class ExitAssessment:
    action: ExitAction
    reason_code: str
    proposed_stop_r: Decimal | None = None
    partial_close_fraction: Decimal | None = None


def assess_exit(
    observation: ExitObservation,
    parameters: ExitPolicyParameters,
) -> ExitAssessment:
    """Return one prioritized exit proposal; caller owns persistence/execution."""
    if not isinstance(observation, ExitObservation):
        raise TypeError("observation must be ExitObservation")
    if not isinstance(parameters, ExitPolicyParameters):
        raise TypeError("parameters must be ExitPolicyParameters")

    # A confirmed protective stop remains the highest-priority exit.
    if observation.stop_triggered:
        return ExitAssessment(ExitAction.CLOSE_STOP, "PROTECTIVE_STOP_TRIGGERED")

    # Never manufacture an exit price from stale or insufficient book data.
    if not observation.quote_healthy or not observation.exit_book_liquid:
        return ExitAssessment(ExitAction.DATA_HOLD, "EXIT_DATA_OR_LIQUIDITY_UNSAFE")

    if observation.structure_invalidated:
        return ExitAssessment(
            ExitAction.CLOSE_STRUCTURE_INVALID, "ENTRY_STRUCTURE_INVALIDATED"
        )
    if observation.strategy_exit_signal:
        return ExitAssessment(
            ExitAction.CLOSE_STRATEGY_SIGNAL, "STRATEGY_EXIT_SIGNAL"
        )
    if observation.holding_seconds >= parameters.max_holding_seconds:
        return ExitAssessment(ExitAction.CLOSE_TIME, "MAX_HOLDING_HORIZON_REACHED")

    if (
        not observation.partial_already_taken
        and observation.current_r >= parameters.partial_take_profit_r
    ):
        return ExitAssessment(
            ExitAction.TAKE_PARTIAL,
            "PARTIAL_PROFIT_THRESHOLD_REACHED",
            partial_close_fraction=parameters.partial_close_fraction,
        )

    # R values are net-of-estimated-costs. A zero-R stop is therefore the
    # fee/slippage-aware break-even boundary, not simply the entry price.
    if (
        observation.best_favorable_r >= parameters.breakeven_activation_r
        and observation.current_stop_r < Decimal("0")
    ):
        return ExitAssessment(
            ExitAction.MOVE_STOP_TO_BREAKEVEN,
            "BREAKEVEN_PROTECTION_ACTIVATED",
            proposed_stop_r=Decimal("0"),
        )

    if observation.best_favorable_r >= parameters.trailing_activation_r:
        candidate = observation.best_favorable_r - parameters.trailing_distance_r
        if candidate > observation.current_stop_r:
            return ExitAssessment(
                ExitAction.RAISE_TRAILING_STOP,
                "FAVORABLE_MOVE_TRAILING_STOP",
                proposed_stop_r=candidate,
            )

    return ExitAssessment(ExitAction.HOLD, "NO_EXIT_CONDITION_MET")
