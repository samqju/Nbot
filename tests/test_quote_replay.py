from decimal import Decimal as D
import pytest

from nbot.quote_replay import (
    QuoteReplayError, QuoteWindow, chronological_walk_forward_folds,
    resolve_intraminute_ambiguity, validate_quote_coverage,
)


def window(start=0, *, complete=True, generation=1, symbol="BTCUSDT"):
    return QuoteWindow(
        symbol, generation, start, start + 60_000, start + 1, start + 59_999, 10,
        D("100"), D("103"), D("98"), D("101"),
        D("100.1"), D("103.1"), D("98.1"), D("101.1"),
        D("5"), D("5"), complete, f"digest-{start}",
    )


def test_complete_contiguous_windows_are_eligible():
    result = validate_quote_coverage(
        [window(60_000), window(0)], symbol="BTCUSDT",
        start_ms=0, end_ms=120_000, expected_generation=1,
    )
    assert result.eligible
    assert result.reason_code == "COMPLETE"


@pytest.mark.parametrize("windows,reason", [
    ([window(0, complete=False)], "QUOTE_WINDOW_INCOMPLETE"),
    ([window(0), window(120_000)], "QUOTE_WINDOW_GAP_OR_DUPLICATE"),
    ([window(0), window(60_000, generation=2)], "QUOTE_STREAM_GENERATION_CHANGED"),
    ([window(0, symbol="ETHUSDT")], "QUOTE_WINDOW_SYMBOL_MISMATCH"),
    ([], "QUOTE_WINDOWS_MISSING"),
])
def test_coverage_fails_closed(windows, reason):
    result = validate_quote_coverage(
        windows, symbol="BTCUSDT", start_ms=0,
        end_ms=120_000 if windows and len(windows) == 2 else 60_000,
    )
    assert not result.eligible
    assert result.reason_code == reason


def test_long_stop_wins_when_stop_and_profit_both_touched_in_same_minute():
    result = resolve_intraminute_ambiguity(
        stop_price=D("99"), favorable_price=D("102"), side="LONG",
        bid_high=D("103"), bid_low=D("98"), ask_high=D("103.1"), ask_low=D("98.1"),
    )
    assert result.stop_touched and result.favorable_threshold_touched
    assert result.conservative_result == "STOP_FIRST"


def test_short_stop_wins_when_both_barriers_touched():
    result = resolve_intraminute_ambiguity(
        stop_price=D("101"), favorable_price=D("98"), side="SHORT",
        bid_high=D("102"), bid_low=D("97"), ask_high=D("102.1"), ask_low=D("97.1"),
    )
    assert result.conservative_result == "STOP_FIRST"


def test_bad_side_and_invalid_ohlc_are_rejected():
    with pytest.raises(QuoteReplayError):
        resolve_intraminute_ambiguity(
            stop_price=D("99"), favorable_price=D("102"), side="FLAT",
            bid_high=D("103"), bid_low=D("98"), ask_high=D("103.1"), ask_low=D("98.1"),
        )


def test_walk_forward_is_chronological_and_purges_overlapping_horizons():
    timestamps = [i * 3_600_000 for i in range(30)]
    folds = chronological_walk_forward_folds(
        timestamps, train_observations=5, test_observations=3,
        embargo_ms=0, holding_horizon_ms=3_600_000,
    )
    assert folds
    for fold in folds:
        assert fold.train_end_ms + 3_600_000 <= fold.test_start_ms
        assert fold.train_start_ms < fold.train_end_ms < fold.test_start_ms < fold.test_end_ms


def test_fold_rejects_duplicate_timestamps():
    with pytest.raises(QuoteReplayError):
        chronological_walk_forward_folds(
            [1, 1, 2], train_observations=1, test_observations=1,
            embargo_ms=0, holding_horizon_ms=0,
        )
