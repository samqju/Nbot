from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from nbot.config import PaperConfig, StorageConfig
from nbot.evidence import EvidenceStore
from nbot.context import Regime
from nbot.decision import Decision
from nbot.domain import DecisionStatus, Side, TradeStatus
from nbot.market import BookQuote, MarketSymbol
from nbot.paper import (
    ExitReason, FundingEvidence, FundingEvent, PaperEngine,
    PaperExecutionPolicy, PaperRecoveryError, PaperSafeHoldError, PaperTradeRejected,
)


NOW_MS = 1_765_000_000_000
CONFIG_DIGEST = "c" * 64


def rules(name="BTCUSDT"):
    return MarketSymbol(
        symbol=name, base_asset=name.removesuffix("USDT"),
        quote_asset="USDT", margin_asset="USDT",
        onboard_date_ms=NOW_MS - 100000, delivery_date_ms=NOW_MS + 100000000,
        price_tick_size=Decimal("0.01"),
        quantity_step_size=Decimal("0.001"), minimum_quantity=Decimal("0.001"),
        market_quantity_step_size=Decimal("0.001"), market_minimum_quantity=Decimal("0.001"),
    )


def quote(name="BTCUSDT", bid="100.00", ask="100.10", bid_qty="100", ask_qty="100", time_ms=NOW_MS - 1000):
    return BookQuote(
        symbol=name, bid_price=Decimal(bid), bid_quantity=Decimal(bid_qty),
        ask_price=Decimal(ask), ask_quantity=Decimal(ask_qty), time_ms=time_ms,
    )


def decision(name="BTCUSDT", side=Side.LONG, status=DecisionStatus.SELECTED):
    return Decision(
        decision_id=f"decision-{name}-{side.value}",
        scan_id="scan-1",
        decision_time=datetime.fromtimestamp(NOW_MS / 1000, timezone.utc),
        exchange_time_ms=NOW_MS,
        symbol=name, side=side, status=status, score=Decimal("1"), rank=1,
        reason_codes=("BASELINE_DIRECTIONAL_MOMENTUM",),
        context_id="context-1", btc_regime=Regime.BULLISH,
        broad_market_regime=Regime.BULLISH,
        price_change_percent=Decimal("1"), quote_volume_usdt=Decimal("100000"),
        source_digest="d" * 64, policy_version="baseline-v1",
    )


def funding(name="BTCUSDT", start=NOW_MS - 1000, end=NOW_MS + 200000, events=()):
    return FundingEvidence(
        symbol=name, coverage_start_ms=start, coverage_end_ms=end,
        events=tuple(events), source="binance_public_funding_history",
        source_digest="f" * 64,
    )


def engine(config=None, policy=None):
    return PaperEngine(
        config or PaperConfig(),
        policy or PaperExecutionPolicy(
            taker_fee_fraction=Decimal("0.0005"),
            adverse_slippage_fraction=Decimal("0.0002"),
            quote_freshness_limit_ms=30000,
            version="paper-cost-baseline-test-v1",
        ),
        CONFIG_DIGEST,
    )


def test_long_entry_uses_ask_adverse_slippage_and_market_lot_rounding():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    assert trade.entry_price > trade.entry_ask
    assert trade.quantity % Decimal("0.001") == 0
    assert trade.quantity <= Decimal("100")
    assert trade.planned_stop_risk <= Decimal("10")
    assert trade.entry_fee > 0
    assert trade.status == TradeStatus.OPEN
    assert len(book.events) == 1
    assert book.events[0].record_type == "paper.trade.opened"
    assert book.events[0].config_digest == CONFIG_DIGEST


def test_short_entry_uses_bid_adverse_slippage_and_stop_above_entry():
    book = engine()
    trade = book.open_trade(
        decision(side=Side.SHORT), rules(), quote(), Decimal("105"), NOW_MS
    )
    assert trade.entry_price < trade.entry_bid
    assert trade.stop_price > trade.entry_price
    assert trade.planned_stop_risk <= Decimal("10")


def test_each_position_is_capped_at_1000_notional_and_10_dollars_risk():
    config = PaperConfig(
        max_position_notional_usdt=Decimal("1000"),
        max_trade_risk_usdt=Decimal("10"),
        per_trade_risk_fraction=Decimal("0.001"),
    )
    trade = engine(config=config).open_trade(
        decision(), rules(), quote(), Decimal("95"), NOW_MS
    )
    assert trade.gross_notional <= Decimal("1000")
    assert trade.planned_stop_risk <= Decimal("10")


def test_tight_stop_keeps_full_risk_when_portfolio_notional_allows_it():
    trade = engine().open_trade(
        decision(), rules(), quote(), Decimal("99.90"), NOW_MS
    )
    assert trade.gross_notional > Decimal("1000")
    assert trade.planned_stop_risk <= Decimal("10")
    assert trade.planned_stop_risk >= Decimal("9.9")


def test_unselected_decision_cannot_open_a_paper_trade():
    with pytest.raises(PaperTradeRejected, match="DECISION_NOT_SELECTED"):
        engine().open_trade(
            decision(status=DecisionStatus.REJECTED), rules(), quote(), Decimal("95"), NOW_MS
        )


@pytest.mark.parametrize("side,stop", [(Side.LONG, "101"), (Side.SHORT, "99")])
def test_wrong_side_stop_is_rejected(side, stop):
    with pytest.raises(PaperTradeRejected):
        engine().open_trade(decision(side=side), rules(), quote(), Decimal(stop), NOW_MS)


def test_stale_execution_quote_is_rejected():
    with pytest.raises(PaperTradeRejected, match="QUOTE_STALE"):
        engine().open_trade(
            decision(), rules(), quote(time_ms=NOW_MS - 60000), Decimal("95"), NOW_MS
        )


def test_fresh_execution_quote_can_follow_a_slow_scan_when_entry_has_not_drifted():
    reference = quote(time_ms=NOW_MS)
    execution_time = NOW_MS + 120000
    current = quote(
        bid="100.10", ask="100.20", time_ms=execution_time - 500,
    )
    trade = engine().open_trade(
        decision(), rules(), current, Decimal("95"), execution_time,
        decision_reference_quote=reference,
    )
    assert trade.entry_quote_time_ms == execution_time - 500
    assert trade.entry_time_ms == execution_time


def test_entry_with_excessive_adverse_price_deviation_is_rejected():
    reference = quote(time_ms=NOW_MS)
    execution_time = NOW_MS + 120000
    current = quote(
        bid="100.40", ask="100.50", time_ms=execution_time - 500,
    )
    with pytest.raises(PaperTradeRejected, match="ENTRY_PRICE_DEVIATION_EXCEEDED"):
        engine().open_trade(
            decision(), rules(), current, Decimal("95"), execution_time,
            decision_reference_quote=reference,
        )


def test_short_entry_with_excessive_adverse_price_deviation_is_rejected():
    reference = quote(time_ms=NOW_MS)
    execution_time = NOW_MS + 120000
    current = quote(
        bid="99.70", ask="99.80", time_ms=execution_time - 500,
    )
    with pytest.raises(PaperTradeRejected, match="ENTRY_PRICE_DEVIATION_EXCEEDED"):
        engine().open_trade(
            decision(side=Side.SHORT), rules(), current, Decimal("105"), execution_time,
            decision_reference_quote=reference,
        )


def test_book_quantity_below_market_minimum_is_rejected():
    with pytest.raises(PaperTradeRejected, match="BELOW_MARKET_MINIMUM_QUANTITY"):
        engine().open_trade(
            decision(), rules(), quote(ask_qty="0.0005"), Decimal("95"), NOW_MS
        )


def test_duplicate_symbol_position_is_rejected():
    book = engine()
    book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    with pytest.raises(PaperTradeRejected, match="SYMBOL_ALREADY_OPEN"):
        book.open_trade(
            decision(name="BTCUSDT"), rules(), quote(), Decimal("95"), NOW_MS + 1000
        )


def test_aggregate_open_risk_limit_rejects_instead_of_diluting_per_trade_risk():
    book = engine(config=PaperConfig(aggregate_open_risk_fraction=Decimal("0.0045")))
    for index in range(20):
        name = f"ALT{index}USDT"
        try:
            book.open_trade(
                decision(name=name), rules(name), quote(name), Decimal("50"), NOW_MS
            )
        except PaperTradeRejected as exc:
            if exc.reason_code not in {
                "AGGREGATE_OPEN_RISK_LIMIT", "BELOW_MARKET_MINIMUM_QUANTITY"
            }:
                raise
            break

    aggregate_risk = sum(
        (trade.planned_stop_risk for trade in book.open_trades), Decimal("0")
    )
    assert aggregate_risk <= Decimal("90")
    assert aggregate_risk > Decimal("0")
    assert len(book.open_trades) == 9
    assert all(trade.planned_stop_risk >= Decimal("9.9") for trade in book.open_trades)


def test_twenty_full_risk_positions_fit_the_new_200_usdt_budget():
    book = engine()
    for index in range(20):
        name = f"FULLRISK{index}USDT"
        trade = book.open_trade(
            decision(name=name), rules(name), quote(name), Decimal("50"), NOW_MS
        )
        assert trade.planned_stop_risk >= Decimal("9.9")
        assert trade.planned_stop_risk <= Decimal("10")
    assert len(book.open_trades) == 20
    aggregate_risk = sum(
        (trade.planned_stop_risk for trade in book.open_trades), Decimal("0")
    )
    assert Decimal("198") <= aggregate_risk <= Decimal("200")


def test_per_position_starting_risk_stays_ten_after_equity_drawdown():
    book = engine()
    book._equity = Decimal("15000")
    trade = book.open_trade(
        decision(), rules(), quote(), Decimal("95"), NOW_MS
    )
    assert trade.planned_stop_risk >= Decimal("9.9")
    assert trade.planned_stop_risk <= Decimal("10")


def test_gross_exposure_never_exceeds_virtual_equity():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("99.90"), NOW_MS)
    assert trade.gross_notional <= Decimal("20000")


def test_concurrent_position_limit_allows_twenty_positions():
    config = PaperConfig(
        max_concurrent_positions=20,
        per_trade_risk_fraction=Decimal("0.0001"),
    )
    book = engine(config=config)
    for index in range(20):
        name = f"ALT{index}USDT"
        book.open_trade(
            decision(name=name), rules(name), quote(name), Decimal("50"), NOW_MS
        )
    assert len(book.open_trades) == 20
    with pytest.raises(PaperTradeRejected, match="MAX_CONCURRENT_POSITIONS"):
        book.open_trade(
            decision(name="ALT20USDT"), rules("ALT20USDT"), quote("ALT20USDT"),
            Decimal("50"), NOW_MS,
        )


def test_long_close_uses_bid_slippage_fees_and_funding_evidence():
    book = engine()
    opened = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    closed = book.close_trade(
        opened.trade_id,
        quote(bid="102.00", ask="102.10", time_ms=exit_time - 1000),
        exit_time,
        funding(end=exit_time),
        ExitReason.TIME,
    )
    assert closed.status == TradeStatus.CLOSED
    assert closed.exit_price < Decimal("102.00")
    assert closed.exit_fee > 0
    assert closed.net_pnl == closed.gross_pnl - closed.entry_fee - closed.exit_fee - closed.funding_cost
    assert book.equity == Decimal("20000") + closed.net_pnl
    assert len(book.events) == 2
    assert book.events[-1].record_type == "paper.trade.closed"


def test_short_close_uses_ask_adverse_slippage():
    book = engine()
    opened = book.open_trade(
        decision(side=Side.SHORT), rules(), quote(), Decimal("105"), NOW_MS
    )
    exit_time = NOW_MS + 60000
    closed = book.close_trade(
        opened.trade_id,
        quote(bid="98.00", ask="98.10", time_ms=exit_time - 1000),
        exit_time, funding(end=exit_time), ExitReason.TIME,
    )
    assert closed.status == TradeStatus.CLOSED
    assert closed.exit_price > Decimal("98.10")


def test_positive_funding_is_cost_for_long_and_credit_for_short():
    event = FundingEvent("BTCUSDT", NOW_MS + 30000, Decimal("0.001"), Decimal("100"))
    exit_time = NOW_MS + 60000
    long_book = engine()
    long_trade = long_book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    long_closed = long_book.close_trade(
        long_trade.trade_id, quote(time_ms=exit_time - 1000), exit_time,
        funding(end=exit_time, events=(event,)), ExitReason.TIME,
    )
    assert long_closed.funding_cost > 0

    short_book = engine()
    short_trade = short_book.open_trade(
        decision(side=Side.SHORT), rules(), quote(), Decimal("105"), NOW_MS
    )
    short_closed = short_book.close_trade(
        short_trade.trade_id, quote(time_ms=exit_time - 1000), exit_time,
        funding(end=exit_time, events=(event,)), ExitReason.TIME,
    )
    assert short_closed.funding_cost < 0


def test_negative_funding_reverses_long_and_short_cashflow():
    event = FundingEvent("BTCUSDT", NOW_MS + 30000, Decimal("-0.001"), Decimal("100"))
    exit_time = NOW_MS + 60000
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    closed = book.close_trade(
        trade.trade_id, quote(time_ms=exit_time - 1000), exit_time,
        funding(end=exit_time, events=(event,)), ExitReason.TIME,
    )
    assert closed.funding_cost < 0


def test_missing_funding_coverage_marks_trade_unresolved_and_safe_holds_book():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    unresolved = book.close_trade(
        trade.trade_id, quote(time_ms=exit_time - 1000), exit_time,
        funding(end=exit_time - 1), ExitReason.TIME,
    )
    assert unresolved.status == TradeStatus.UNRESOLVED
    assert book.safe_hold
    assert book.equity == Decimal("20000")
    with pytest.raises(PaperSafeHoldError):
        book.open_trade(
            decision(name="ETHUSDT"), rules("ETHUSDT"), quote("ETHUSDT"),
            Decimal("95"), exit_time,
        )


def test_exit_quote_with_insufficient_depth_marks_trade_unresolved():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    unresolved = book.close_trade(
        trade.trade_id,
        quote(bid_qty="0.001", time_ms=exit_time - 1000),
        exit_time, funding(end=exit_time), ExitReason.TIME,
    )
    assert unresolved.status == TradeStatus.UNRESOLVED
    assert unresolved.unresolved_reason == "INSUFFICIENT_EXIT_BOOK_QUANTITY"
    assert book.safe_hold


def test_execution_policy_requires_explicit_valid_cost_assumptions():
    with pytest.raises(ValueError):
        PaperExecutionPolicy(Decimal("-0.1"), Decimal("0"), 1000, "x")
    with pytest.raises(ValueError):
        PaperExecutionPolicy(Decimal("0.001"), Decimal("1"), 1000, "x")
    with pytest.raises(ValueError):
        PaperExecutionPolicy(Decimal("0.001"), Decimal("0"), 0, "x")


def test_paper_events_include_application_config_digest():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    record = trade.to_record_envelope("paper.trade.opened", NOW_MS)
    assert record.config_digest == CONFIG_DIGEST
    assert record.record_type == "paper.trade.opened"


def test_missing_funding_evidence_marks_position_unresolved():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    unresolved = book.close_trade(
        trade.trade_id, quote(time_ms=exit_time - 1000), exit_time,
        None, ExitReason.TIME,
    )
    assert unresolved.status == TradeStatus.UNRESOLVED
    assert unresolved.unresolved_reason == "FUNDING_EVIDENCE_UNAVAILABLE"
    assert book.safe_hold


def test_execution_policy_digest_changes_with_cost_assumptions():
    first = PaperExecutionPolicy(Decimal("0.0005"), Decimal("0.0002"), 30000, "v1")
    changed = PaperExecutionPolicy(Decimal("0.0006"), Decimal("0.0002"), 30000, "v1")
    assert first.digest != changed.digest


def test_trade_record_contains_cost_and_precision_lineage():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    record = trade.to_record_envelope("paper.trade.opened", NOW_MS)
    assert record.payload["taker_fee_fraction"] == "0.0005"
    assert record.payload["adverse_slippage_fraction"] == "0.0002"
    assert record.payload["price_tick_size"] == "0.01"
    assert record.payload["market_quantity_step_size"] == "0.001"
    assert record.payload["execution_policy_digest"] == book.events[0].payload["execution_policy_digest"]


def test_long_protective_stop_triggers_on_bid_not_mid_or_ask():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    closed = book.evaluate_stop(
        trade.trade_id,
        quote(bid="94.90", ask="95.00", time_ms=exit_time - 1000),
        exit_time,
        funding(end=exit_time),
    )
    assert closed.status == TradeStatus.CLOSED
    assert closed.exit_reason == ExitReason.STOP
    assert closed.exit_price < Decimal("94.90")


def test_short_protective_stop_triggers_on_ask():
    book = engine()
    trade = book.open_trade(
        decision(side=Side.SHORT), rules(), quote(), Decimal("105"), NOW_MS
    )
    exit_time = NOW_MS + 60000
    closed = book.evaluate_stop(
        trade.trade_id,
        quote(bid="105.00", ask="105.10", time_ms=exit_time - 1000),
        exit_time,
        funding(end=exit_time),
    )
    assert closed.status == TradeStatus.CLOSED
    assert closed.exit_reason == ExitReason.STOP
    assert closed.exit_price > Decimal("105.10")


def test_untriggered_stop_leaves_position_open_without_emitting_close():
    book = engine()
    trade = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    exit_time = NOW_MS + 60000
    unchanged = book.evaluate_stop(
        trade.trade_id,
        quote(bid="99.90", ask="100.00", time_ms=exit_time - 1000),
        exit_time,
        funding(end=exit_time),
    )
    assert unchanged.status == TradeStatus.OPEN
    assert len(book.events) == 1


def test_paper_events_persist_before_state_and_restore_open_position(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        original = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = original.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        assert len(list(store.iter_records())) == 1
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades[0].trade_id == opened.trade_id
        assert restored.equity == Decimal("20000")
        assert restored.open_trades[0].planned_stop_risk == opened.planned_stop_risk


def test_closed_paper_trade_replay_restores_equity_and_history(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        original = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = original.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        exit_time = NOW_MS + 60000
        closed = original.close_trade(
            opened.trade_id, quote(bid="102", ask="102.1", time_ms=exit_time - 1000),
            exit_time, funding(end=exit_time), ExitReason.TIME,
        )
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades == ()
        assert restored.trades[0].status == TradeStatus.CLOSED
        assert restored.equity == Decimal("10000") + closed.net_pnl
        assert len(restored.events) == 2


def test_drawdown_reset_waits_for_closed_positions_and_replays_permanently(tmp_path):
    config = PaperConfig(reset_threshold_fraction=Decimal("0.9999"))
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper-reset.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        original = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        first = original.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        second = original.open_trade(
            decision(name="ETHUSDT"), rules("ETHUSDT"), quote("ETHUSDT"),
            Decimal("95"), NOW_MS,
        )
        first_exit = NOW_MS + 60000
        original.close_trade(
            first.trade_id,
            quote(bid="99.00", ask="99.10", time_ms=first_exit - 1000),
            first_exit, funding(end=first_exit), ExitReason.TIME,
        )
        assert original.reset_pending
        assert original.reset_count == 0
        with pytest.raises(PaperTradeRejected, match="PAPER_ACCOUNT_RESET_PENDING"):
            original.open_trade(
                decision(name="SOLUSDT"), rules("SOLUSDT"), quote("SOLUSDT"),
                Decimal("95"), first_exit + 1,
            )
        second_exit = NOW_MS + 120000
        original.close_trade(
            second.trade_id,
            quote("ETHUSDT", bid="99.00", ask="99.10", time_ms=second_exit - 1000),
            second_exit, funding("ETHUSDT", end=second_exit), ExitReason.TIME,
        )
        assert original.open_trades == ()
        assert original.equity == config.starting_equity_usdt
        assert original.reset_count == 1
        records = tuple(store.iter_records())
        assert records[-1].record_type == "paper.account.reset"
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.equity == config.starting_equity_usdt
        assert restored.reset_count == 1
        assert len(restored.trades) == 2


def test_restart_recovers_reset_if_process_stopped_after_final_close(tmp_path):
    config = PaperConfig(reset_threshold_fraction=Decimal("0.9999"))
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "paper-reset-crash.sqlite3"))) as store:
        def fail_only_reset(record):
            if record.record_type == "paper.account.reset":
                raise RuntimeError("simulated process interruption")
            store.append(record)

        original = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=fail_only_reset)
        opened = original.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        exit_time = NOW_MS + 60000
        with pytest.raises(RuntimeError, match="simulated process interruption"):
            original.close_trade(
                opened.trade_id,
                quote(bid="99.00", ask="99.10", time_ms=exit_time - 1000),
                exit_time, funding(end=exit_time), ExitReason.TIME,
            )
        assert original.safe_hold
        assert [item.record_type for item in store.iter_records()][-1] == "paper.trade.closed"
        recovered = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not recovered.safe_hold
        assert recovered.equity == config.starting_equity_usdt
        assert recovered.reset_count == 1
        assert [item.record_type for item in store.iter_records()][-1] == "paper.account.reset"


def test_open_position_with_changed_execution_policy_restores_to_safe_hold(tmp_path):
    config = PaperConfig()
    original_policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "policy-v1"
    )
    changed_policy = PaperExecutionPolicy(
        Decimal("0.0006"), Decimal("0.0002"), 30000, "policy-v1"
    )
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "paper.sqlite3"))) as store:
        original = PaperEngine(config, original_policy, CONFIG_DIGEST, event_sink=store.append)
        original.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        restored = PaperEngine.restore_from_store(config, changed_policy, CONFIG_DIGEST, store)
        assert restored.safe_hold
        with pytest.raises(PaperSafeHoldError):
            restored.open_trade(
                decision(name="ETHUSDT"), rules("ETHUSDT"), quote("ETHUSDT"),
                Decimal("95"), NOW_MS,
            )


def test_failed_event_persistence_does_not_mutate_paper_book():
    def fail(_record):
        raise OSError("evidence database unavailable")

    book = PaperEngine(
        PaperConfig(),
        PaperExecutionPolicy(Decimal("0.0005"), Decimal("0.0002"), 30000, "policy-v1"),
        CONFIG_DIGEST,
        event_sink=fail,
    )
    with pytest.raises(PaperSafeHoldError):
        book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
    assert book.trades == ()
    assert book.safe_hold


def test_paper_replay_rejects_close_event_without_open_event(tmp_path):
    from nbot.domain import RecordEnvelope

    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "paper.sqlite3"))) as store:
        malformed = RecordEnvelope(
            "orphan-close", "paper.trade.closed", 1,
            datetime.fromtimestamp(NOW_MS / 1000, timezone.utc),
            {"status": "CLOSED"},
            CONFIG_DIGEST,
        )
        store.append(malformed)
        with pytest.raises(PaperRecoveryError):
            PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)



def test_restore_accepts_only_explicitly_compatible_legacy_config_for_open_positions(tmp_path):
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "legacy-paper-config.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        legacy = PaperEngine(
            PaperConfig(max_concurrent_positions=5), policy, "legacy-config",
            event_sink=store.append,
        )
        opened = legacy.open_trade(
            decision(), rules(), quote(), Decimal("95"), NOW_MS
        )

        restored = PaperEngine.restore_from_store(
            PaperConfig(max_concurrent_positions=20), policy, "new-config", store,
            compatible_config_digests=("legacy-config",),
        )
        assert not restored.safe_hold
        assert len(restored.open_trades) == 1
        assert restored.open_trades[0].trade_id == opened.trade_id

        strict = PaperEngine.restore_from_store(
            PaperConfig(max_concurrent_positions=20), policy, "new-config", store,
        )
        assert strict.safe_hold


def test_partial_close_persists_remaining_quantity_and_realised_accounting(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper-partial.sqlite3"
    event = FundingEvent("BTCUSDT", NOW_MS + 30000, Decimal("0.001"), Decimal("100"))
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        book = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        units = int(opened.quantity / Decimal("0.001"))
        close_quantity = Decimal(units // 2) * Decimal("0.001")
        partial_time = NOW_MS + 60000
        partial_quote = quote(bid="102", ask="102.1", time_ms=partial_time - 500)
        remaining = book.partially_close_trade(
            opened.trade_id, close_quantity, partial_quote, partial_time,
            funding(end=partial_time, events=(event,)),
        )
        assert remaining.quantity == opened.quantity - close_quantity
        assert remaining.entry_fee < opened.entry_fee
        assert remaining.partial_close_count == 1
        assert remaining.funding_accounted_through_ms == partial_time
        assert book.equity != config.starting_equity_usdt
        assert store.verify_integrity().ok
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades[0].quantity == remaining.quantity
        assert restored.open_trades[0].entry_fee == remaining.entry_fee
        assert restored.equity == book.equity
        assert len(restored.events) == 2
        with pytest.raises(PaperTradeRejected, match="PARTIAL_CLOSE_ALREADY_TAKEN"):
            book.partially_close_trade(
                opened.trade_id, close_quantity,
                quote(bid="103", ask="103.1", time_ms=partial_time + 500),
                partial_time + 1000, funding(end=partial_time + 1000),
            )


def test_protective_stop_amendment_is_monotonic_and_restart_safe(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper-stop-amend.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        book = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        amended = book.amend_protective_stop(
            opened.trade_id, Decimal("97"),
            quote(bid="100", ask="100.1", time_ms=NOW_MS + 500),
            NOW_MS + 1000,
        )
        assert amended.stop_price == Decimal("97")
        assert amended.initial_stop_price == opened.stop_price
        assert amended.stop_version == 1
        assert amended.planned_stop_risk < opened.planned_stop_risk
        with pytest.raises(PaperTradeRejected, match="STOP_AMENDMENT_NOT_MORE_PROTECTIVE"):
            book.amend_protective_stop(
                opened.trade_id, Decimal("96"),
                quote(bid="100", ask="100.1", time_ms=NOW_MS + 1500),
                NOW_MS + 2000,
            )
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades[0].stop_price == Decimal("97")
        assert restored.open_trades[0].initial_stop_price == opened.stop_price
        assert restored.open_trades[0].stop_version == 1
        assert restored.open_trades[0].planned_stop_risk == amended.planned_stop_risk


def test_partial_close_then_final_close_does_not_double_count_funding(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper-partial-final.sqlite3"
    event = FundingEvent("BTCUSDT", NOW_MS + 30000, Decimal("0.001"), Decimal("100"))
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        book = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = book.open_trade(decision(), rules(), quote(), Decimal("95"), NOW_MS)
        units = int(opened.quantity / Decimal("0.001"))
        close_quantity = Decimal(units // 2) * Decimal("0.001")
        partial_time = NOW_MS + 60000
        book.partially_close_trade(
            opened.trade_id, close_quantity,
            quote(bid="102", ask="102.1", time_ms=partial_time - 500),
            partial_time, funding(end=partial_time, events=(event,)),
        )
        final_time = NOW_MS + 120000
        closed = book.close_trade(
            opened.trade_id,
            quote(bid="103", ask="103.1", time_ms=final_time - 500),
            final_time, funding(end=final_time, events=(event,)), ExitReason.TIME,
        )
        assert closed.status == TradeStatus.CLOSED
        assert closed.funding_cost == 0
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades == ()
        assert restored.equity == book.equity
        assert len(restored.events) == 3



def test_short_protective_stop_moves_down_without_changing_initial_stop(tmp_path):
    config = PaperConfig()
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "paper-cost-baseline-test-v1"
    )
    path = tmp_path / "paper-short-stop-amend.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        book = PaperEngine(config, policy, CONFIG_DIGEST, event_sink=store.append)
        opened = book.open_trade(
            decision(side=Side.SHORT), rules(), quote(), Decimal("105"), NOW_MS
        )
        amended = book.amend_protective_stop(
            opened.trade_id, Decimal("103"),
            quote(bid="100", ask="100.1", time_ms=NOW_MS + 500),
            NOW_MS + 1000,
        )
        assert amended.stop_price == Decimal("103")
        assert amended.initial_stop_price == opened.stop_price
        restored = PaperEngine.restore_from_store(config, policy, CONFIG_DIGEST, store)
        assert not restored.safe_hold
        assert restored.open_trades[0].stop_price == Decimal("103")
        assert restored.open_trades[0].initial_stop_price == opened.stop_price
