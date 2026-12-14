from decimal import Decimal as D

import pytest

from nbot.domain import Side, TradeStatus
from nbot.exit_policy import ExitPolicyParameters
from nbot.exit_replay import ExitReplayTradeEvidence
from nbot.exit_simulator import ExitSimulationError, compare_candidate_to_initial_stop
from nbot.paper import FundingEvidence, PaperTrade
from nbot.quote_replay import QuoteWindow


def make_trade(*, side=Side.LONG, initial_stop=None):
    initial_stop = initial_stop or (D("95") if side == Side.LONG else D("105"))
    return PaperTrade(
        trade_id="replay-trade-1",
        decision_id="decision-1",
        scan_id="scan-1",
        context_id="context-1",
        decision_source_digest="d" * 64,
        symbol="BTCUSDT",
        side=side,
        status=TradeStatus.OPEN,
        quantity=D("1"),
        entry_bid=D("100"),
        entry_ask=D("100.1"),
        entry_bid_quantity=D("10"),
        entry_ask_quantity=D("10"),
        entry_price=D("100.1") if side == Side.LONG else D("99.9"),
        stop_price=initial_stop,
        price_tick_size=D("0.1"),
        market_quantity_step_size=D("0.1"),
        market_minimum_quantity=D("0.1"),
        taker_fee_fraction=D("0.0005"),
        adverse_slippage_fraction=D("0.0002"),
        execution_policy_digest="e" * 64,
        gross_notional=D("100"),
        planned_stop_risk=D("5.2"),
        entry_fee=D("0.05"),
        entry_time_ms=60_000,
        entry_quote_time_ms=60_000,
        policy_version="test-policy",
        config_digest="c" * 64,
        initial_stop_price=initial_stop,
    )


def window(start, *, bid_open, bid_high, bid_low, bid_close,
           ask_open, ask_high, ask_low, ask_close):
    return QuoteWindow(
        symbol="BTCUSDT",
        stream_generation=1,
        window_start_ms=start,
        window_end_ms=start + 60_000,
        first_event_time_ms=start + 1,
        last_event_time_ms=start + 59_999,
        update_count=10,
        bid_open=D(bid_open),
        bid_high=D(bid_high),
        bid_low=D(bid_low),
        bid_close=D(bid_close),
        ask_open=D(ask_open),
        ask_high=D(ask_high),
        ask_low=D(ask_low),
        ask_close=D(ask_close),
        minimum_bid_quantity=D("2"),
        minimum_ask_quantity=D("2"),
        complete=True,
        source_digest=f"window-{start}",
    )


def evidence(*, side=Side.LONG, windows=None):
    trade = make_trade(side=side)
    closed = __import__("dataclasses").replace(
        trade,
        status=TradeStatus.CLOSED,
        exit_price=D("103"),
        exit_time_ms=180_000,
        exit_quote_time_ms=179_000,
        exit_bid=D("103"),
        exit_ask=D("103.1"),
        exit_bid_quantity=D("10"),
        exit_ask_quantity=D("10"),
        exit_fee=D("0.0515"),
        gross_pnl=D("2.9") if side == Side.LONG else D("-3.1"),
        funding_cost=D("0"),
        net_pnl=D("2.7985") if side == Side.LONG else D("-3.2015"),
        funding_source="test-funding",
        funding_source_digest="f" * 64,
    )
    selected = windows or (
        window(60_000, bid_open="100", bid_high="105", bid_low="99.5", bid_close="104",
               ask_open="100.1", ask_high="105.1", ask_low="99.6", ask_close="104.1"),
        window(120_000, bid_open="104", bid_high="104.5", bid_low="102", bid_close="103",
               ask_open="104.1", ask_high="104.6", ask_low="102.1", ask_close="103.1"),
    )
    funding = FundingEvidence(
        symbol="BTCUSDT",
        coverage_start_ms=60_000,
        coverage_end_ms=180_000,
        events=(),
        source="test-funding",
        source_digest="f" * 64,
    )
    return ExitReplayTradeEvidence(trade, closed, tuple(selected), funding)


POLICY = ExitPolicyParameters(
    breakeven_activation_r=D("1"),
    partial_take_profit_r=D("0.5"),
    partial_close_fraction=D("0.5"),
    trailing_activation_r=D("1.5"),
    trailing_distance_r=D("1"),
    max_holding_seconds=3600,
)


def test_candidate_replay_accounts_partial_close_and_remaining_position():
    result = compare_candidate_to_initial_stop(evidence(), POLICY, maximum_quote_age_ms=30_000)

    assert result.baseline.trade_id == "replay-trade-1"
    assert result.candidate.partial_close_count == 1
    assert result.candidate.remaining_quantity == D("0.5")
    assert result.candidate.entry_fees == D("0.05")
    assert result.candidate.exit_fees > D("0")
    assert result.candidate.net_pnl.is_finite()
    assert result.improvement_usdt == result.candidate.net_pnl - result.baseline.net_pnl


def test_initial_stop_baseline_uses_stop_first_when_both_barriers_touch():
    both = (
        window(60_000, bid_open="100", bid_high="110", bid_low="94", bid_close="105",
               ask_open="100.1", ask_high="110.1", ask_low="94.1", ask_close="105.1"),
        window(120_000, bid_open="105", bid_high="106", bid_low="104", bid_close="105",
               ask_open="105.1", ask_high="106.1", ask_low="104.1", ask_close="105.1"),
    )
    result = compare_candidate_to_initial_stop(evidence(windows=both), POLICY, maximum_quote_age_ms=30_000)

    assert result.baseline.exit_reason == "PROTECTIVE_STOP"
    assert result.candidate.exit_reason == "PROTECTIVE_STOP"
    assert result.baseline.exit_reference_price == D("94")


def test_replay_rejects_incomplete_quote_windows():
    incomplete = (
        window(60_000, bid_open="100", bid_high="105", bid_low="99.5", bid_close="104",
               ask_open="100.1", ask_high="105.1", ask_low="99.6", ask_close="104.1"),
        QuoteWindow(
            symbol="BTCUSDT", stream_generation=1,
            window_start_ms=120_000, window_end_ms=180_000,
            first_event_time_ms=120_001, last_event_time_ms=179_999,
            update_count=10,
            bid_open=D("104"), bid_high=D("104.5"), bid_low=D("102"), bid_close=D("103"),
            ask_open=D("104.1"), ask_high=D("104.6"), ask_low=D("102.1"), ask_close=D("103.1"),
            minimum_bid_quantity=D("2"), minimum_ask_quantity=D("2"),
            complete=False, source_digest="incomplete",
        ),
    )
    with pytest.raises(ExitSimulationError, match="QUOTE_WINDOW_INCOMPLETE"):
        compare_candidate_to_initial_stop(evidence(windows=incomplete), POLICY, maximum_quote_age_ms=30_000)


def test_replay_rejects_quote_updates_that_precede_the_trade_entry():
    from dataclasses import replace

    ev = evidence()
    changed = replace(ev.opened, entry_time_ms=60_010, entry_quote_time_ms=60_000)
    first = replace(ev.quote_windows[0], first_event_time_ms=60_001)
    ev = replace(ev, opened=changed, quote_windows=(first, *ev.quote_windows[1:]))
    with pytest.raises(ExitSimulationError, match="PRE_ENTRY"):
        compare_candidate_to_initial_stop(ev, POLICY, maximum_quote_age_ms=30_000)


def test_replay_accepts_partial_entry_and_trade_close_minutes_with_exact_boundary_quotes():
    from dataclasses import replace

    ev = evidence()
    opened = replace(ev.opened, entry_time_ms=60_015, entry_quote_time_ms=60_010)
    first = replace(ev.quote_windows[0], first_event_time_ms=60_020)
    final = QuoteWindow(
        symbol="BTCUSDT", stream_generation=1,
        window_start_ms=180_000, window_end_ms=240_000,
        first_event_time_ms=180_020, last_event_time_ms=180_025,
        update_count=2,
        bid_open=D("102.8"), bid_high=D("103.2"), bid_low=D("102.7"), bid_close=D("103"),
        ask_open=D("102.9"), ask_high=D("103.3"), ask_low=D("102.8"), ask_close=D("103.1"),
        minimum_bid_quantity=D("2"), minimum_ask_quantity=D("2"),
        complete=False, source_digest="trade-close-window", reason_code="TRADE_CLOSED",
    )
    closed = replace(
        ev.closed,
        exit_time_ms=180_030,
        exit_quote_time_ms=180_028,
        exit_bid=D("103"),
        exit_ask=D("103.1"),
    )
    funding = replace(ev.funding, coverage_end_ms=180_030)
    ev = replace(
        ev,
        opened=opened,
        closed=closed,
        quote_windows=(first, ev.quote_windows[1], final),
        funding=funding,
    )

    result = compare_candidate_to_initial_stop(ev, POLICY, maximum_quote_age_ms=30_000)

    assert result.baseline.exit_time_ms == 180_030
    assert result.candidate.exit_time_ms == 180_030
    assert result.baseline.exit_reference_price == D("103")



def test_same_minute_trailing_stop_activation_and_touch_resolves_as_stop():
    trailing_only = ExitPolicyParameters(
        breakeven_activation_r=D("99"),
        partial_take_profit_r=D("99"),
        partial_close_fraction=D("0.5"),
        trailing_activation_r=D("1.5"),
        trailing_distance_r=D("1"),
        max_holding_seconds=3600,
    )
    one_bar = (
        window(60_000, bid_open="100", bid_high="110", bid_low="99.5", bid_close="105",
               ask_open="100.1", ask_high="110.1", ask_low="99.6", ask_close="105.1"),
        window(120_000, bid_open="105", bid_high="105.5", bid_low="104", bid_close="105",
               ask_open="105.1", ask_high="105.6", ask_low="104.1", ask_close="105.1"),
    )
    result = compare_candidate_to_initial_stop(
        evidence(windows=one_bar), trailing_only, maximum_quote_age_ms=30_000,
    )

    assert result.baseline.exit_reason == "INITIAL_STOP_ONLY"
    assert result.candidate.exit_reason == "PROTECTIVE_STOP_AFTER_AMENDMENT"
    assert result.candidate.exit_reference_price == D("99.5")
