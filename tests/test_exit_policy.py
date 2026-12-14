from decimal import Decimal

import pytest

from nbot.exit_policy import (
    ExitAction, ExitObservation, ExitPolicyParameters, assess_exit,
)


D = Decimal
POLICY = ExitPolicyParameters(
    breakeven_activation_r=D("1"),
    partial_take_profit_r=D("2"),
    partial_close_fraction=D("0.5"),
    trailing_activation_r=D("1.5"),
    trailing_distance_r=D("1"),
    max_holding_seconds=3600,
)


def observation(**overrides):
    values = dict(
        current_r=D("0.2"), best_favorable_r=D("0.5"),
        current_stop_r=D("-1"), holding_seconds=60,
        quote_healthy=True, exit_book_liquid=True,
    )
    values.update(overrides)
    return ExitObservation(**values)


def test_hard_stop_has_priority_over_all_other_exit_signals():
    result = assess_exit(observation(
        stop_triggered=True, structure_invalidated=True,
        strategy_exit_signal=True, holding_seconds=9999,
        quote_healthy=False, exit_book_liquid=False,
    ), POLICY)
    assert result.action == ExitAction.CLOSE_STOP


@pytest.mark.parametrize("bad", [
    {"quote_healthy": False}, {"exit_book_liquid": False},
])
def test_unsafe_exit_data_never_invents_an_executable_exit(bad):
    result = assess_exit(observation(**bad, structure_invalidated=True), POLICY)
    assert result.action == ExitAction.DATA_HOLD
    assert result.reason_code == "EXIT_DATA_OR_LIQUIDITY_UNSAFE"


def test_structure_invalidation_precedes_strategy_time_and_profit_exits():
    result = assess_exit(observation(
        structure_invalidated=True, strategy_exit_signal=True,
        holding_seconds=3600, current_r=D("3"),
    ), POLICY)
    assert result.action == ExitAction.CLOSE_STRUCTURE_INVALID


def test_strategy_exit_signal_is_honoured():
    assert assess_exit(observation(strategy_exit_signal=True), POLICY).action == ExitAction.CLOSE_STRATEGY_SIGNAL


def test_time_exit_occurs_at_strategy_holding_horizon():
    assert assess_exit(observation(holding_seconds=3600), POLICY).action == ExitAction.CLOSE_TIME


def test_partial_profit_is_one_shot_and_uses_explicit_fraction():
    result = assess_exit(observation(current_r=D("2")), POLICY)
    assert result.action == ExitAction.TAKE_PARTIAL
    assert result.partial_close_fraction == D("0.5")
    assert result.proposed_stop_r is None
    assert assess_exit(observation(current_r=D("2"), partial_already_taken=True), POLICY).action != ExitAction.TAKE_PARTIAL


def test_break_even_is_fee_aware_zero_net_r_and_precedes_trailing():
    result = assess_exit(observation(
        best_favorable_r=D("2"), current_stop_r=D("-1"),
    ), POLICY)
    assert result.action == ExitAction.MOVE_STOP_TO_BREAKEVEN
    assert result.proposed_stop_r == D("0")


def test_trailing_stop_only_moves_in_protective_direction():
    result = assess_exit(observation(
        best_favorable_r=D("3"), current_stop_r=D("0.5"),
    ), POLICY)
    assert result.action == ExitAction.RAISE_TRAILING_STOP
    assert result.proposed_stop_r == D("2")


def test_trailing_stop_never_moves_backwards():
    result = assess_exit(observation(
        best_favorable_r=D("2"), current_stop_r=D("1.5"),
    ), POLICY)
    assert result.action == ExitAction.HOLD


def test_invalid_candidate_parameters_are_rejected():
    with pytest.raises(ValueError):
        ExitPolicyParameters(
            D("1"), D("2"), D("1"), D("1.5"), D("1"), 3600,
        )
