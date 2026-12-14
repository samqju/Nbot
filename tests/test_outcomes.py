from datetime import datetime, timezone
from decimal import Decimal

import pytest

from nbot.config import PaperConfig, StorageConfig
from nbot.context import Regime
from nbot.decision import Decision
from nbot.domain import DecisionStatus, RecordEnvelope, Side
from nbot.evidence import EvidenceStore
from nbot.market import BookQuote, MarketSymbol
from nbot.outcomes import OutcomeProjectionError, OutcomeProjector
from nbot.paper import (
    ExitReason, FundingEvidence, FundingEvent, PaperEngine, PaperExecutionPolicy,
)


NOW_MS = 1_765_000_000_000
CONFIG_DIGEST = "c" * 64
SOURCE_DIGEST = "d" * 64
FUNDING_DIGEST = "f" * 64


def symbol():
    return MarketSymbol(
        symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT",
        onboard_date_ms=NOW_MS - 100000, delivery_date_ms=NOW_MS + 100000000,
        price_tick_size=Decimal("0.01"), quantity_step_size=Decimal("0.001"),
        minimum_quantity=Decimal("0.001"), market_quantity_step_size=Decimal("0.001"),
        market_minimum_quantity=Decimal("0.001"),
    )


def quote(bid="100.00", ask="100.10", bid_qty="100", ask_qty="100", time_ms=NOW_MS - 1000):
    return BookQuote(
        symbol="BTCUSDT", bid_price=Decimal(bid), bid_quantity=Decimal(bid_qty),
        ask_price=Decimal(ask), ask_quantity=Decimal(ask_qty), time_ms=time_ms,
    )


def decision(status=DecisionStatus.SELECTED):
    return Decision(
        decision_id="decision-1", scan_id="scan-1",
        decision_time=datetime.fromtimestamp(NOW_MS / 1000, timezone.utc),
        exchange_time_ms=NOW_MS, symbol="BTCUSDT", side=Side.LONG, status=status,
        score=Decimal("1"), rank=1, reason_codes=("BASELINE_DIRECTIONAL_MOMENTUM",),
        context_id="context-1", btc_regime=Regime.BULLISH,
        broad_market_regime=Regime.BULLISH, price_change_percent=Decimal("1"),
        quote_volume_usdt=Decimal("100000"), source_digest=SOURCE_DIGEST,
        policy_version="baseline-v1",
    )


def append_sources(store, item, include_funding=True, snapshot_received_at_ms=NOW_MS, source_config_digest=CONFIG_DIGEST):
    decision_record = RecordEnvelope(
        "decision-1", "market.decision", 1, item.decision_time,
        {
            "decision_id": "decision-1", "scan_id": "scan-1",
            "decision_time": item.decision_time.isoformat(), "exchange_time_ms": NOW_MS,
            "symbol": "BTCUSDT", "side": "LONG", "status": item.status.value,
            "context_id": "context-1", "btc_regime": "BULLISH",
            "broad_market_regime": "BULLISH", "source_digest": SOURCE_DIGEST,
            "price_change_percent": "1", "quote_volume_usdt": "100000",
        }, CONFIG_DIGEST,
    )
    snapshot_record = RecordEnvelope(
        "snapshot-record", "market.snapshot", 1, datetime.fromtimestamp(snapshot_received_at_ms / 1000, timezone.utc),
        {
            "snapshot_id": "scan-1", "source_digest": SOURCE_DIGEST,
            "exchange_time_ms": NOW_MS, "eligible_symbols": [{"symbol": "BTCUSDT"}], "coverage": {"status": "COMPLETE"},
            "observations": [{
                "symbol": "BTCUSDT", "status": "COMPLETE",
                "ticker": {"close_time_ms": NOW_MS - 1, "last_price": "100", "quote_volume": "100000"},
                "quote": {"bid_price": "100", "bid_quantity": "100", "ask_price": "100.1", "ask_quantity": "100", "time_ms": NOW_MS - 1000},
            }],
        }, source_config_digest,
    )
    context_record = RecordEnvelope(
        "context-record", "market.context", 1, item.decision_time,
        {
            "context_id": "context-1", "source_snapshot_id": "scan-1",
            "quality": "COMPLETE", "btc_regime": "BULLISH",
            "broad_market_regime": "BULLISH", "btc_change_percent": "1",
            "breadth_fraction": "0.7", "positive_symbols": 7,
            "negative_symbols": 2, "flat_symbols": 1,
        }, source_config_digest,
    )
    store.append(snapshot_record)
    store.append(context_record)
    store.append(decision_record)
    if include_funding:
        store.append(RecordEnvelope(
            "funding-record", "market.funding_history", 1,
            datetime.fromtimestamp((NOW_MS + 60000) / 1000, timezone.utc),
            {
                "symbol": "BTCUSDT", "coverage_start_ms": NOW_MS - 1000,
                "coverage_end_ms": NOW_MS + 60000, "source": "public-funding-history",
                "source_digest": FUNDING_DIGEST, "events": [],
            }, CONFIG_DIGEST,
        ))


def make_trade(store, status="closed", include_funding=True, selected=True, mutate_pnl=False, favorable_exit=False, stream_entry=False, stream_receive_delay_ms=100, snapshot_received_at_ms=NOW_MS, persist_stream_entry_source=True, include_exit_quote_source=True):
    item = decision(DecisionStatus.SELECTED if selected else DecisionStatus.REJECTED)
    append_sources(store, item, include_funding=include_funding, snapshot_received_at_ms=snapshot_received_at_ms)
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "test-policy-v1"
    )
    emitted = []
    engine = PaperEngine(PaperConfig(), policy, CONFIG_DIGEST, event_sink=emitted.append)
    entry_quote = quote()
    entry_time_ms = NOW_MS
    if stream_entry:
        entry_quote = quote(time_ms=NOW_MS + 500)
        receive_time_ms = NOW_MS + stream_receive_delay_ms
        stream_record = RecordEnvelope(
            "stream-entry-quote", "market.stream_quote", 1,
            datetime.fromtimestamp(receive_time_ms / 1000, timezone.utc),
            {
                "symbol": "BTCUSDT", "update_id": 777,
                "event_time_ms": NOW_MS + 500, "transaction_time_ms": NOW_MS + 500,
                "receive_time_ms": receive_time_ms,
                "bid_price": str(entry_quote.bid_price), "bid_quantity": str(entry_quote.bid_quantity),
                "ask_price": str(entry_quote.ask_price), "ask_quantity": str(entry_quote.ask_quantity),
            }, CONFIG_DIGEST,
        )
        if persist_stream_entry_source:
            store.append(stream_record)
        entry_time_ms = NOW_MS + 1000
    opened = engine.open_trade(item, symbol(), entry_quote, Decimal("95"), entry_time_ms)
    store.append(emitted.pop(0))
    if status == "open":
        return opened
    if status == "unresolved":
        closed = engine.close_trade(
            opened.trade_id, quote(bid_qty="0.0001", time_ms=NOW_MS + 59000),
            NOW_MS + 60000,
            FundingEvidence("BTCUSDT", NOW_MS - 1000, NOW_MS + 60000, (), "public-funding-history", FUNDING_DIGEST),
            ExitReason.TIME,
        )
        store.append(emitted.pop(0))
        return closed
    funding = FundingEvidence(
        "BTCUSDT", NOW_MS - 1000, NOW_MS + 60000, (),
        "public-funding-history", FUNDING_DIGEST,
    )
    closed = engine.close_trade(
        opened.trade_id, quote(bid="101", ask="101.1", time_ms=NOW_MS + 59000),
        NOW_MS + 60000, funding, ExitReason.TIME,
    )
    terminal_record = emitted.pop(0)
    if mutate_pnl or favorable_exit:
        payload = dict(terminal_record.payload)
        if mutate_pnl:
            payload["net_pnl"] = "999999"
        if favorable_exit:
            payload["exit_price"] = "102"
        terminal_record = RecordEnvelope(
            terminal_record.record_id, terminal_record.record_type,
            terminal_record.schema_version, terminal_record.occurred_at,
            payload, terminal_record.config_digest,
        )
    if status == "closed" and include_exit_quote_source:
        exit_quote = quote(bid="101", ask="101.1", time_ms=NOW_MS + 59000)
        store.append(RecordEnvelope(
            "exit-snapshot", "market.snapshot", 1,
            datetime.fromtimestamp((NOW_MS + 59000) / 1000, timezone.utc),
            {
                "snapshot_id": "exit-scan", "source_digest": "e" * 64,
                "exchange_time_ms": NOW_MS + 59000, "eligible_symbols": [{"symbol": "BTCUSDT"}],
                "coverage": {"status": "COMPLETE"},
                "observations": [{
                    "symbol": "BTCUSDT", "status": "COMPLETE",
                    "ticker": {"close_time_ms": NOW_MS + 58999, "last_price": "101", "quote_volume": "100000"},
                    "quote": {
                        "bid_price": str(exit_quote.bid_price), "bid_quantity": str(exit_quote.bid_quantity),
                        "ask_price": str(exit_quote.ask_price), "ask_quantity": str(exit_quote.ask_quantity),
                        "time_ms": exit_quote.time_ms,
                    },
                }],
            }, CONFIG_DIGEST,
        ))
    store.append(terminal_record)
    return closed




def make_partial_closed_trade(store, amend_stop=True):
    item = decision()
    append_sources(store, item, include_funding=False)
    policy = PaperExecutionPolicy(
        Decimal("0.0005"), Decimal("0.0002"), 30000, "test-policy-v1"
    )
    engine = PaperEngine(PaperConfig(), policy, CONFIG_DIGEST, event_sink=store.append)
    opened = engine.open_trade(item, symbol(), quote(), Decimal("95"), NOW_MS)
    units = int(opened.quantity / Decimal("0.001"))
    close_quantity = Decimal(units // 2) * Decimal("0.001")
    funding_event = FundingEvent(
        "BTCUSDT", NOW_MS + 30000, Decimal("0.001"), Decimal("100")
    )
    partial_time = NOW_MS + 60000
    store.append(RecordEnvelope(
        "partial-funding-record", "market.funding_history", 1,
        datetime.fromtimestamp(partial_time / 1000, timezone.utc),
        {
            "symbol": "BTCUSDT", "coverage_start_ms": NOW_MS - 1000,
            "coverage_end_ms": partial_time, "source": "public-funding-history",
            "source_digest": FUNDING_DIGEST,
            "events": [{
                "funding_time_ms": funding_event.funding_time_ms,
                "funding_rate": str(funding_event.funding_rate),
                "mark_price": str(funding_event.mark_price),
            }],
        }, CONFIG_DIGEST,
    ))
    partial_quote = quote(
        bid="102", ask="102.1", time_ms=partial_time - 500,
    )
    store.append(RecordEnvelope(
        "partial-exit-snapshot", "market.snapshot", 1,
        datetime.fromtimestamp(partial_quote.time_ms / 1000, timezone.utc),
        {
            "snapshot_id": "partial-exit-snapshot", "exchange_time_ms": partial_quote.time_ms,
            "observations": [{
                "symbol": "BTCUSDT",
                "quote": {
                    "bid_price": str(partial_quote.bid_price),
                    "bid_quantity": str(partial_quote.bid_quantity),
                    "ask_price": str(partial_quote.ask_price),
                    "ask_quantity": str(partial_quote.ask_quantity),
                    "time_ms": partial_quote.time_ms,
                },
            }],
        }, CONFIG_DIGEST,
    ))
    partial_funding = FundingEvidence(
        "BTCUSDT", NOW_MS - 1000, partial_time, (funding_event,),
        "public-funding-history", FUNDING_DIGEST,
    )
    remaining = engine.partially_close_trade(
        opened.trade_id, close_quantity, partial_quote, partial_time, partial_funding,
    )
    partial_record = next(
        record for record in reversed(tuple(store.iter_records()))
        if record.record_type == "paper.trade.partially_closed"
    )
    if amend_stop:
        stop_quote = quote(bid="103", ask="103.1", time_ms=NOW_MS + 90000)
        store.append(RecordEnvelope(
            "stop-amendment-snapshot", "market.snapshot", 1,
            datetime.fromtimestamp((NOW_MS + 90500) / 1000, timezone.utc),
            {
                "snapshot_id": "stop-amendment-snapshot",
                "observations": [{
                    "symbol": "BTCUSDT",
                    "quote": {
                        "bid_price": str(stop_quote.bid_price),
                        "bid_quantity": str(stop_quote.bid_quantity),
                        "ask_price": str(stop_quote.ask_price),
                        "ask_quantity": str(stop_quote.ask_quantity),
                        "time_ms": stop_quote.time_ms,
                    },
                }],
            }, CONFIG_DIGEST,
        ))
        remaining = engine.amend_protective_stop(
            opened.trade_id, Decimal("97"), stop_quote, NOW_MS + 90500,
        )
    final_time = NOW_MS + 120000
    final_quote = quote(bid="103", ask="103.1", time_ms=final_time - 500)
    store.append(RecordEnvelope(
        "final-exit-snapshot", "market.snapshot", 1,
        datetime.fromtimestamp(final_quote.time_ms / 1000, timezone.utc),
        {
            "snapshot_id": "final-exit-snapshot", "exchange_time_ms": final_quote.time_ms,
            "observations": [{
                "symbol": "BTCUSDT",
                "quote": {
                    "bid_price": str(final_quote.bid_price),
                    "bid_quantity": str(final_quote.bid_quantity),
                    "ask_price": str(final_quote.ask_price),
                    "ask_quantity": str(final_quote.ask_quantity),
                    "time_ms": final_quote.time_ms,
                },
            }],
        }, CONFIG_DIGEST,
    ))
    final_digest = "g" * 64
    store.append(RecordEnvelope(
        "final-funding-record", "market.funding_history", 1,
        datetime.fromtimestamp(final_time / 1000, timezone.utc),
        {
            "symbol": "BTCUSDT", "coverage_start_ms": NOW_MS - 1000,
            "coverage_end_ms": final_time, "source": "public-funding-history",
            "source_digest": final_digest,
            "events": [{
                "funding_time_ms": funding_event.funding_time_ms,
                "funding_rate": str(funding_event.funding_rate),
                "mark_price": str(funding_event.mark_price),
            }],
        }, CONFIG_DIGEST,
    ))
    final_funding = FundingEvidence(
        "BTCUSDT", NOW_MS - 1000, final_time, (funding_event,),
        "public-funding-history", final_digest,
    )
    closed = engine.close_trade(
        opened.trade_id, final_quote, final_time, final_funding, ExitReason.TIME,
    )
    return opened, partial_record, closed

def projector(store):
    return OutcomeProjector(store)


def test_closed_trade_projects_mature_outcome_and_persists_idempotently(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "outcomes.sqlite3"))) as store:
        make_trade(store)
        first = projector(store).project(NOW_MS + 60000)
        second = projector(store).project(NOW_MS + 60000)
        assert len(first) == 1
        assert first[0].status.value == "MATURE"
        assert first[0].net_pnl_usdt is not None
        assert first[0].net_return_fraction == first[0].net_pnl_usdt / first[0].entry_gross_notional
        assert second[0].outcome_id == first[0].outcome_id
        assert len([r for r in store.iter_records() if r.record_type == "outcome.matured"]) == 1


def test_open_trade_projects_immature_without_labels(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "open.sqlite3"))) as store:
        make_trade(store, status="open")
        outcome = projector(store).project(NOW_MS + 1000)[0]
        assert outcome.status.value == "IMMATURE"
        assert outcome.net_pnl_usdt is None


def test_unresolved_trade_is_excluded_not_a_loss(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "unresolved.sqlite3"))) as store:
        make_trade(store, status="unresolved")
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert outcome.net_pnl_usdt is None
        assert outcome.reason_codes


def test_missing_funding_record_excludes_closed_trade(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "funding-missing.sqlite3"))) as store:
        make_trade(store, include_funding=False)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "FUNDING_EVIDENCE_MISSING_OR_AMBIGUOUS" in outcome.reason_codes


def test_rejected_decision_without_paper_entry_does_not_create_outcome(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "rejected.sqlite3"))) as store:
        item = decision(DecisionStatus.REJECTED)
        append_sources(store, item)
        assert projector(store).project(NOW_MS + 60000) == ()


def test_accounting_mismatch_excludes_closed_trade(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "accounting.sqlite3"))) as store:
        make_trade(store, mutate_pnl=True)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "PAPER_ACCOUNTING_RECONCILIATION_FAILED" in outcome.reason_codes


def test_evidence_integrity_failure_blocks_outcome_projection(tmp_path):
    path = tmp_path / "corrupt.sqlite3"
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        make_trade(store)
    import sqlite3
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}' WHERE record_type='paper.trade.closed'")
    connection.commit()
    connection.close()
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as corrupted:
        with pytest.raises(OutcomeProjectionError, match="integrity"):
            projector(corrupted).project(NOW_MS + 60000)



def test_snapshot_received_after_decision_is_excluded_from_outcome(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "late-snapshot.sqlite3"))) as store:
        item = decision()
        append_sources(store, item, snapshot_received_at_ms=NOW_MS + 1)
        policy = PaperExecutionPolicy(Decimal("0.0005"), Decimal("0.0002"), 30000, "test-policy-v1")
        emitted = []
        engine = PaperEngine(PaperConfig(), policy, CONFIG_DIGEST, event_sink=emitted.append)
        engine.open_trade(item, symbol(), quote(), Decimal("95"), NOW_MS)
        store.append(emitted.pop(0))
        outcome = projector(store).project(NOW_MS + 1000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "MARKET_SNAPSHOT_NOT_POINT_IN_TIME_COMPLETE" in outcome.reason_codes


def test_source_configuration_mismatch_excludes_outcome(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "config-mismatch.sqlite3"))) as store:
        item = decision()
        append_sources(store, item, source_config_digest="e" * 64)
        policy = PaperExecutionPolicy(Decimal("0.0005"), Decimal("0.0002"), 30000, "test-policy-v1")
        emitted = []
        engine = PaperEngine(PaperConfig(), policy, CONFIG_DIGEST, event_sink=emitted.append)
        engine.open_trade(item, symbol(), quote(), Decimal("95"), NOW_MS)
        store.append(emitted.pop(0))
        outcome = projector(store).project(NOW_MS + 1000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "SOURCE_CONFIG_DIGEST_MISMATCH" in outcome.reason_codes



def test_favorable_exit_fill_is_excluded_even_when_trade_record_is_immutable(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "favorable-exit.sqlite3"))) as store:
        make_trade(store, favorable_exit=True)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "PAPER_EXECUTION_FILL_NOT_CONSERVATIVE" in outcome.reason_codes



def test_stream_quote_source_is_linked_to_mature_paper_entry(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "stream-source.sqlite3"))) as store:
        make_trade(store, stream_entry=True)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "MATURE"
        assert "stream-entry-quote" in outcome.source_record_ids


def test_stream_quote_received_after_fill_cannot_support_paper_outcome(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "late-stream-source.sqlite3"))) as store:
        make_trade(store, stream_entry=True, stream_receive_delay_ms=1500)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "ENTRY_QUOTE_SOURCE_MISSING" in outcome.reason_codes



def test_missing_entry_quote_source_excludes_closed_trade(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "missing-entry-quote.sqlite3"))) as store:
        make_trade(store, stream_entry=True, persist_stream_entry_source=False)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "ENTRY_QUOTE_SOURCE_MISSING" in outcome.reason_codes


def test_missing_exit_quote_source_excludes_closed_trade(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "missing-exit-quote.sqlite3"))) as store:
        make_trade(store, include_exit_quote_source=False)
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "EXIT_QUOTE_SOURCE_MISSING" in outcome.reason_codes


def test_conflicting_paper_lifecycle_is_excluded(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "conflicting-lifecycle.sqlite3"))) as store:
        make_trade(store)
        opened = next(item for item in store.iter_records() if item.record_type == "paper.trade.opened")
        store.append(RecordEnvelope(
            "duplicate-paper-open", opened.record_type, opened.schema_version,
            opened.occurred_at, opened.payload, opened.config_digest,
        ))
        outcome = projector(store).project(NOW_MS + 60000)[0]
        assert outcome.status.value == "EXCLUDED"
        assert "PAPER_LIFECYCLE_CONFLICT" in outcome.reason_codes


def test_partial_close_and_stop_amendment_project_full_trade_pnl_and_initial_risk(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "partial-outcome.sqlite3"))) as store:
        opened, partial_record, closed = make_partial_closed_trade(store)
        outcome = projector(store).project(NOW_MS + 120000)[0]
        partial_pnl = Decimal(partial_record.payload["event_details"]["realized_net_pnl"])
        assert outcome.status.value == "MATURE", outcome.reason_codes
        assert outcome.net_pnl_usdt == partial_pnl + closed.net_pnl
        assert outcome.entry_gross_notional == opened.gross_notional
        assert outcome.planned_stop_risk == opened.planned_stop_risk
        assert outcome.net_return_fraction == outcome.net_pnl_usdt / opened.gross_notional
        assert outcome.net_r_multiple == outcome.net_pnl_usdt / opened.planned_stop_risk
        assert partial_record.record_id in outcome.source_record_ids
