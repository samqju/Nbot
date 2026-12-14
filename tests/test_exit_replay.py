from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from nbot.domain import RecordEnvelope
from nbot.exit_replay import (
    ExitReplayEvidenceError,
    funding_evidence_from_record,
    quote_windows_from_records,
)


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def envelope(record_type, payload, schema_version=1):
    return RecordEnvelope(
        record_id=f"{record_type}-{len(str(payload))}",
        record_type=record_type,
        schema_version=schema_version,
        occurred_at=NOW,
        payload=payload,
        config_digest="c" * 64,
    )


def raw_window(symbol="BTCUSDT", start=0, complete=True):
    return {
        "symbol": symbol,
        "stream_generation": 1,
        "window_start_ms": start,
        "window_end_ms": start + 60_000,
        "first_event_time_ms": start + 1,
        "last_event_time_ms": start + 59_999,
        "first_update_id": 1,
        "last_update_id": 10,
        "update_count": 10,
        "bid_open": "100",
        "bid_high": "103",
        "bid_low": "98",
        "bid_close": "101",
        "ask_open": "100.1",
        "ask_high": "103.1",
        "ask_low": "98.1",
        "ask_close": "101.1",
        "minimum_spread_bps": "5",
        "maximum_spread_bps": "20",
        "minimum_bid_quantity": "5",
        "maximum_bid_quantity": "10",
        "minimum_ask_quantity": "6",
        "maximum_ask_quantity": "11",
        "source_digest": f"digest-{symbol}-{start}",
        "complete": complete,
        "reason_code": None if complete else "TRADE_CLOSED",
    }


def test_quote_window_adapter_parses_batch_and_filters_symbol():
    record = envelope("market.stream_quote_window", {
        "as_of_ms": 120_000,
        "window_count": 3,
        "windows": [
            raw_window("BTCUSDT", 0),
            raw_window("ETHUSDT", 0),
            raw_window("BTCUSDT", 60_000),
        ],
    })

    windows = quote_windows_from_records([record], symbol="BTCUSDT")

    assert len(windows) == 2
    assert [item.window_start_ms for item in windows] == [0, 60_000]
    assert windows[0].bid_low == D("98")
    assert windows[1].complete is True


def test_quote_window_adapter_preserves_incomplete_final_window():
    record = envelope("market.stream_quote_window", {
        "as_of_ms": 60_000,
        "window_count": 1,
        "windows": [raw_window(complete=False)],
    })

    windows = quote_windows_from_records([record], symbol="BTCUSDT")

    assert len(windows) == 1
    assert windows[0].complete is False
    assert windows[0].reason_code == "TRADE_CLOSED"


def test_quote_window_adapter_rejects_batch_count_mismatch():
    record = envelope("market.stream_quote_window", {
        "as_of_ms": 60_000,
        "window_count": 2,
        "windows": [raw_window()],
    })

    with pytest.raises(ExitReplayEvidenceError, match="count"):
        quote_windows_from_records([record], symbol="BTCUSDT")


def test_quote_window_adapter_rejects_duplicate_symbol_minute_generation():
    first = raw_window()
    second = raw_window()
    record = envelope("market.stream_quote_window", {
        "as_of_ms": 60_000,
        "window_count": 2,
        "windows": [first, second],
    })

    with pytest.raises(ExitReplayEvidenceError, match="duplicate"):
        quote_windows_from_records([record], symbol="BTCUSDT")


def test_quote_window_adapter_rejects_invalid_decimal_and_spread():
    bad = raw_window()
    bad["bid_open"] = "NaN"
    record = envelope("market.stream_quote_window", {
        "as_of_ms": 60_000,
        "window_count": 1,
        "windows": [bad],
    })

    with pytest.raises(ExitReplayEvidenceError, match="invalid quote-window"):
        quote_windows_from_records([record], symbol="BTCUSDT")


def test_funding_adapter_reconstructs_persisted_funding_events():
    record = envelope("market.funding_history", {
        "symbol": "BTCUSDT",
        "coverage_start_ms": 100,
        "coverage_end_ms": 200,
        "source": "public-funding-history",
        "source_digest": "f" * 64,
        "events": [{
            "funding_time_ms": 150,
            "funding_rate": "0.0001",
            "mark_price": "100000",
            "rate_type": "Regular",
        }],
    })

    evidence = funding_evidence_from_record(record)

    assert evidence.symbol == "BTCUSDT"
    assert evidence.events[0].funding_time_ms == 150
    assert evidence.events[0].funding_rate == D("0.0001")
    assert evidence.source_digest == "f" * 64


def test_funding_adapter_rejects_duplicate_or_out_of_range_events():
    record = envelope("market.funding_history", {
        "symbol": "BTCUSDT",
        "coverage_start_ms": 100,
        "coverage_end_ms": 200,
        "source": "public-funding-history",
        "source_digest": "f" * 64,
        "events": [
            {"funding_time_ms": 150, "funding_rate": "0.0001", "mark_price": "100000"},
            {"funding_time_ms": 150, "funding_rate": "0.0002", "mark_price": "100001"},
        ],
    })

    with pytest.raises(ExitReplayEvidenceError, match="funding-history"):
        funding_evidence_from_record(record)

from nbot.config import PaperConfig
from nbot.context import Regime
from nbot.decision import Decision
from nbot.domain import DecisionStatus, Side
from nbot.market import BookQuote, MarketSymbol
from nbot.paper import ExitReason, FundingEvidence, PaperEngine, PaperExecutionPolicy
from nbot.exit_replay import build_trade_replay_evidence
from nbot.exit_replay_batch import build_trade_replay_evidence_batch
from nbot.exit_policy import ExitPolicyParameters
from nbot.exit_research import evaluate_exit_policy_records


def test_build_trade_replay_evidence_joins_exact_closed_trade_sources():
    now_ms = (1_765_000_000_000 // 60_000) * 60_000
    decision_time = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    item = Decision(
        decision_id="decision-replay-1",
        scan_id="scan-replay-1",
        decision_time=decision_time,
        exchange_time_ms=now_ms,
        symbol="BTCUSDT",
        side=Side.LONG,
        status=DecisionStatus.SELECTED,
        score=D("1"),
        rank=1,
        reason_codes=("TEST_FIXTURE",),
        context_id="context-replay-1",
        btc_regime=Regime.BULLISH,
        broad_market_regime=Regime.BULLISH,
        price_change_percent=D("1"),
        quote_volume_usdt=D("100000"),
        source_digest="d" * 64,
        policy_version="test-v1",
    )
    market_symbol = MarketSymbol(
        symbol="BTCUSDT",
        base_asset="BTC",
        quote_asset="USDT",
        margin_asset="USDT",
        onboard_date_ms=now_ms - 100_000,
        delivery_date_ms=now_ms + 100_000_000,
        price_tick_size=D("0.01"),
        quantity_step_size=D("0.001"),
        minimum_quantity=D("0.001"),
        market_quantity_step_size=D("0.001"),
        market_minimum_quantity=D("0.001"),
    )
    entry_quote = BookQuote(
        "BTCUSDT", D("100"), D("100"), D("100.1"), D("100"), now_ms - 1_000,
    )
    exit_time_ms = now_ms + 60_000
    exit_quote = BookQuote(
        "BTCUSDT", D("101"), D("100"), D("101.1"), D("100"), exit_time_ms - 1_000,
    )
    funding = FundingEvidence(
        "BTCUSDT", now_ms - 1_000, exit_time_ms, (),
        "test-public-funding", "f" * 64,
    )
    emitted = []
    policy = PaperExecutionPolicy(D("0.0005"), D("0.0002"), 30_000, "test-policy-v1")
    engine = PaperEngine(PaperConfig(), policy, "c" * 64, event_sink=emitted.append)
    opened = engine.open_trade(item, market_symbol, entry_quote, D("95"), now_ms)
    open_record = emitted.pop()
    closed = engine.close_trade(
        opened.trade_id, exit_quote, exit_time_ms, funding, ExitReason.TIME,
    )
    close_record = emitted.pop()

    first_start = now_ms // 60_000 * 60_000
    quote_record = envelope("market.stream_quote_window", {
        "as_of_ms": exit_time_ms,
        "window_count": 1,
        "windows": [raw_window(start=first_start)],
    })
    funding_record = envelope("market.funding_history", {
        "symbol": "BTCUSDT",
        "coverage_start_ms": now_ms - 1_000,
        "coverage_end_ms": exit_time_ms,
        "source": "test-public-funding",
        "source_digest": "f" * 64,
        "events": [],
    })
    evidence = build_trade_replay_evidence(
        [open_record, quote_record, funding_record, close_record],
        trade_id=opened.trade_id,
    )

    assert evidence.opened.trade_id == opened.trade_id
    assert evidence.closed.exit_time_ms == closed.exit_time_ms
    assert evidence.funding.source_digest == "f" * 64
    assert len(evidence.quote_windows) == 1

    records = [open_record, quote_record, funding_record, close_record]
    batch = build_trade_replay_evidence_batch(records)
    assert batch.trade_ids == (opened.trade_id,)
    assert len(batch.evidence_items) == 1
    assert batch.excluded_reasons == {}

    run = evaluate_exit_policy_records(
        records,
        ExitPolicyParameters(
            breakeven_activation_r=D("99"),
            partial_take_profit_r=D("99"),
            partial_close_fraction=D("0.5"),
            trailing_activation_r=D("99"),
            trailing_distance_r=D("1"),
            max_holding_seconds=3600,
        ),
        starting_equity_usdt=D("10000"),
        maximum_quote_age_ms=30_000,
        train_observations=2,
        test_observations=2,
        embargo_ms=0,
        bootstrap_samples=100,
        bootstrap_seed=7,
    )
    assert run.records_scanned == 4
    assert run.trade_ids_found == 1
    assert run.evidence_reconstructed_count == 1
    assert run.report.eligible_trade_count == 1
    assert run.report.coverage_fraction == D("1")
    assert run.report.out_of_sample_candidate is None

    excluded_run = evaluate_exit_policy_records(
        [open_record, funding_record, close_record],
        ExitPolicyParameters(
            breakeven_activation_r=D("99"),
            partial_take_profit_r=D("99"),
            partial_close_fraction=D("0.5"),
            trailing_activation_r=D("99"),
            trailing_distance_r=D("1"),
            max_holding_seconds=3600,
        ),
        starting_equity_usdt=D("10000"),
        maximum_quote_age_ms=30_000,
        train_observations=2,
        test_observations=2,
        embargo_ms=0,
        bootstrap_samples=100,
        bootstrap_seed=7,
    )
    assert excluded_run.report.input_trade_count == 1
    assert excluded_run.report.eligible_trade_count == 0
    assert excluded_run.report.excluded_trade_count == 1
    assert excluded_run.report.coverage_fraction == D("0")
    assert excluded_run.report.excluded_reasons == {"QUOTE_WINDOWS_MISSING_FOR_TRADE": 1}


def test_build_trade_replay_evidence_rejects_unresolved_lifecycle():
    with pytest.raises(ExitReplayEvidenceError, match="PAPER_TRADE_UNRESOLVED"):
        build_trade_replay_evidence(
            [envelope("paper.trade.unresolved", {"trade_id": "t", "status": "UNRESOLVED"})],
            trade_id="t",
        )
