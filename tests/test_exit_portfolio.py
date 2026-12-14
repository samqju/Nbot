from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from nbot.domain import Side, TradeStatus
from nbot.exit_policy import ExitPolicyParameters
from nbot.exit_portfolio import evaluate_exit_policy_portfolio
from nbot.exit_replay import ExitReplayTradeEvidence
from nbot.paper import FundingEvidence, PaperTrade
from nbot.quote_replay import QuoteWindow


POLICY = ExitPolicyParameters(
    breakeven_activation_r=D("99"),
    partial_take_profit_r=D("99"),
    partial_close_fraction=D("0.5"),
    trailing_activation_r=D("99"),
    trailing_distance_r=D("1"),
    max_holding_seconds=9999,
)


def make_evidence(index, *, incomplete=False, trade_id=None):
    start = 86_400_000 * (index + 1)
    trade_id = trade_id or f"portfolio-trade-{index}"
    opened = PaperTrade(
        trade_id=trade_id,
        decision_id=f"decision-{index}",
        scan_id=f"scan-{index}",
        context_id=f"context-{index}",
        decision_source_digest="d" * 64,
        symbol="BTCUSDT",
        side=Side.LONG,
        status=TradeStatus.OPEN,
        quantity=D("1"),
        entry_bid=D("100"),
        entry_ask=D("100.1"),
        entry_bid_quantity=D("10"),
        entry_ask_quantity=D("10"),
        entry_price=D("100.1"),
        stop_price=D("95"),
        price_tick_size=D("0.1"),
        market_quantity_step_size=D("0.1"),
        market_minimum_quantity=D("0.1"),
        taker_fee_fraction=D("0.0005"),
        adverse_slippage_fraction=D("0.0002"),
        execution_policy_digest="e" * 64,
        gross_notional=D("100"),
        planned_stop_risk=D("5.2"),
        entry_fee=D("0.05"),
        entry_time_ms=start,
        entry_quote_time_ms=start,
        policy_version="portfolio-test",
        config_digest="c" * 64,
        initial_stop_price=D("95"),
    )
    closed = replace(
        opened,
        status=TradeStatus.CLOSED,
        exit_price=D("102.9"),
        exit_time_ms=start + 120_000,
        exit_quote_time_ms=start + 119_000,
        exit_bid=D("103"),
        exit_ask=D("103.1"),
        exit_bid_quantity=D("10"),
        exit_ask_quantity=D("10"),
        exit_fee=D("0.0515"),
        gross_pnl=D("2.9"),
        funding_cost=D("0"),
        net_pnl=D("2.7985"),
        funding_source="portfolio-funding",
        funding_source_digest="f" * 64,
    )

    def make_window(window_start, *, low, high, close, complete=True):
        return QuoteWindow(
            symbol="BTCUSDT",
            stream_generation=1,
            window_start_ms=window_start,
            window_end_ms=window_start + 60_000,
            first_event_time_ms=window_start + 1,
            last_event_time_ms=window_start + 59_999,
            update_count=20,
            bid_open=D("100"),
            bid_high=D(high),
            bid_low=D(low),
            bid_close=D(close),
            ask_open=D("100.1"),
            ask_high=D(high) + D("0.1"),
            ask_low=D(low) + D("0.1"),
            ask_close=D(close) + D("0.1"),
            minimum_bid_quantity=D("2"),
            minimum_ask_quantity=D("2"),
            complete=complete,
            source_digest=f"quote-{trade_id}-{window_start}",
        )

    windows = (
        make_window(start, low="99.5", high="102", close="101.5"),
        make_window(
            start + 60_000, low="101", high="103", close="102.9",
            complete=not incomplete,
        ),
    )
    funding = FundingEvidence(
        symbol="BTCUSDT",
        coverage_start_ms=start,
        coverage_end_ms=start + 120_000,
        events=(),
        source="portfolio-funding",
        source_digest="f" * 64,
    )
    return ExitReplayTradeEvidence(opened, closed, windows, funding)


def evaluate(items):
    return evaluate_exit_policy_portfolio(
        items,
        POLICY,
        starting_equity_usdt=D("10000"),
        maximum_quote_age_ms=30_000,
        train_observations=2,
        test_observations=2,
        embargo_ms=0,
        bootstrap_samples=200,
        bootstrap_seed=17,
    )


def test_portfolio_evaluator_reports_disjoint_chronological_oos_folds():
    report = evaluate([make_evidence(i) for i in range(10)])

    assert report.input_trade_count == 10
    assert report.eligible_trade_count == 10
    assert report.coverage_fraction == D("1")
    assert len(report.folds) == 4
    assert sum(fold.test_trade_count for fold in report.folds) == 8
    assert report.out_of_sample_candidate.trade_count == 8
    assert report.out_of_sample_baseline.trade_count == 8
    assert report.positive_fold_fraction == D("0")
    assert report.bootstrap_cluster_count == 8
    assert report.bootstrap_improvement_ci95_usdt_per_trade == (D("0"), D("0"))


def test_portfolio_evaluator_reports_excluded_quote_coverage_and_reason():
    items = [make_evidence(i) for i in range(10)]
    items.append(make_evidence(10, incomplete=True))

    report = evaluate(items)

    assert report.input_trade_count == 11
    assert report.eligible_trade_count == 10
    assert report.excluded_trade_count == 1
    assert report.coverage_fraction == D(10) / D(11)
    assert report.excluded_reasons == {"QUOTE_WINDOW_INCOMPLETE": 1}


def test_portfolio_evaluator_bootstrap_is_reproducible():
    items = [make_evidence(i) for i in range(10)]

    first = evaluate(items)
    second = evaluate(items)

    assert first.bootstrap_improvement_ci95_usdt_per_trade == second.bootstrap_improvement_ci95_usdt_per_trade
    assert first.folds == second.folds


def test_portfolio_evaluator_rejects_duplicate_trade_ids():
    duplicate = make_evidence(1, trade_id="duplicate")
    with pytest.raises(ValueError, match="duplicate trade IDs"):
        evaluate([make_evidence(0, trade_id="duplicate"), duplicate])


def test_portfolio_evaluator_reports_insufficient_data_without_fake_oos_metrics():
    report = evaluate([make_evidence(0), make_evidence(1)])

    assert report.eligible_trade_count == 2
    assert report.folds == ()
    assert report.out_of_sample_candidate is None
    assert report.bootstrap_improvement_ci95_usdt_per_trade is None
