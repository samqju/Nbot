import pytest
from dataclasses import replace
from datetime import datetime, timezone
import asyncio
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from nbot.app import V6Application
from nbot.context import ContextQuality
from nbot.decision import build_decision_cycle
from nbot.dataset_builder import DatasetBuilder
from nbot.m3 import M3Engine
from nbot.domain import RecordEnvelope
from nbot.config import AppConfig, StorageConfig
from nbot.evidence import EvidenceStore
from nbot.market import BinanceFundingAdapter, BinancePublicMarketAdapter
from nbot.paper import ExitReason, FundingEvidence, PaperExecutionPolicy, PaperTradeRejected


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def symbol(name):
    return {
        "symbol": name, "baseAsset": name.removesuffix("USDT"),
        "quoteAsset": "USDT", "marginAsset": "USDT",
        "contractType": "PERPETUAL", "status": "TRADING",
        "onboardDate": NOW_MS - 100000, "deliveryDate": NOW_MS + 100000000,
        "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
            {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
        ],
    }


def ticker(name, change):
    return {
        "symbol": name, "lastPrice": "100.25", "highPrice": "105.00", "lowPrice": "95.00", "quoteVolume": "123456.78",
        "priceChangePercent": change, "closeTime": NOW_MS - 1000,
    }


def book(name, bid="100.20", ask="100.30", time_ms=NOW_MS - 1000):
    return {
        "symbol": name, "bidPrice": bid, "bidQty": "100",
        "askPrice": ask, "askQty": "100", "time": time_ms,
    }


class FakeTransport:
    def __init__(self, missing_quote=False):
        self.calls = []
        self.exchange = {"symbols": [symbol("BTCUSDT"), symbol("ETHUSDT")]}
        self.tickers = [ticker("BTCUSDT", "2.0"), ticker("ETHUSDT", "-1.5")]
        self.books = [book("BTCUSDT")] if missing_quote else [book("BTCUSDT"), book("ETHUSDT")]
        self.funding_rows = [
            {"symbol": "BTCUSDT", "fundingRate": "0.001", "fundingTime": NOW_MS + 30000,
             "markPrice": "100", "rateType": "Regular"},
            {"symbol": "ETHUSDT", "fundingRate": "0.001", "fundingTime": NOW_MS + 30000,
             "markPrice": "100", "rateType": "Regular"},
        ]
        self.aggregate_trade_rows = [
            {"a": 100, "p": "100", "q": "0.5", "f": 1000, "l": 1000, "T": NOW_MS - 30000, "m": False},
            {"a": 101, "p": "100.1", "q": "0.7", "f": 1001, "l": 1001, "T": NOW_MS - 20000, "m": True},
        ]

    def get_json(self, path):
        self.calls.append(path)
        if path.startswith("/fapi/v1/ticker/bookTicker?"):
            query = parse_qs(urlparse(path).query)
            symbol_name = query["symbol"][0]
            return next((row for row in self.books if row["symbol"] == symbol_name), None)
        if path.startswith("/fapi/v1/fundingRate?"):
            query = parse_qs(urlparse(path).query)
            symbol_name = query["symbol"][0]
            start = int(query["startTime"][0])
            end = int(query["endTime"][0])
            return [
                row for row in self.funding_rows
                if row["symbol"] == symbol_name and start <= row["fundingTime"] <= end
            ]
        if path.startswith("/fapi/v1/aggTrades?"):
            query = parse_qs(urlparse(path).query)
            rows = self.aggregate_trade_rows
            if "fromId" in query:
                start_id = int(query["fromId"][0])
                return [row for row in rows if row["a"] >= start_id]
            start = int(query["startTime"][0])
            end = int(query["endTime"][0])
            return [row for row in rows if start <= row["T"] <= end]
        if path.startswith("/fapi/v1/klines?"):
            query = parse_qs(urlparse(path).query)
            symbol_name = query["symbol"][0]
            interval = query["interval"][0]
            duration = {"1m": 60000, "5m": 300000, "15m": 900000, "1h": 3600000, "4h": 14400000}[interval]
            base_as_of = NOW_MS - (NOW_MS % duration)
            rows = []
            direction_up = symbol_name == "BTCUSDT"
            # Binance returns the currently-forming interval as the final row.
            # A 60-row response therefore contains 59 closed candles plus this row.
            for index in range(59):
                base = 80 + index * 0.3 if direction_up else 120 - index * 0.3
                phase = index % 6
                if phase == 2:
                    high, low, close = base + 3, base - 0.5, base + 0.5
                elif phase == 5:
                    high, low, close = base + 0.5, base - 3, base - 0.5
                else:
                    high, low, close = base + 1, base - 1, base + 0.1
                open_price = base
                quote_volume = 100000
                if index == 58:
                    if direction_up:
                        close, high, low = base + 5, base + 6, base - 1
                    else:
                        close, high, low = base - 5, base + 1, base - 6
                    quote_volume = 300000
                open_time = base_as_of - (59 - index) * duration
                rows.append([
                    open_time, str(open_price), str(high), str(low), str(close), "1000",
                    open_time + duration - 1, str(quote_volume), 10, "500", "50000", "0",
                ])
            forming_open = base_as_of
            forming_price = 100 if direction_up else 200
            rows.append([
                forming_open, str(forming_price), str(forming_price + 1),
                str(forming_price - 1), str(forming_price), "0",
                forming_open + duration - 1, "0", 0, "0", "0", "0",
            ])
            return rows[:int(query.get("limit", ["60"])[0])]
        return {
            "/fapi/v1/exchangeInfo": self.exchange,
            "/fapi/v1/ticker/24hr": self.tickers,
            "/fapi/v1/ticker/bookTicker": self.books,
            "/fapi/v1/time": {"serverTime": NOW_MS},
        }[path]


def make_app(path, missing_quote=False):
    config = AppConfig()
    store = EvidenceStore(StorageConfig(sqlite_path=str(path)))
    transport = FakeTransport(missing_quote)
    adapter = BinancePublicMarketAdapter(
        config.market, transport=transport,
        now_fn=lambda: NOW, sleep_fn=lambda _: None,
    )
    funding_adapter = BinanceFundingAdapter(
        transport=transport, timeout_seconds=10, max_retries=0, sleep_fn=lambda _: None,
    )
    return V6Application(config, store, adapter, funding_adapter=funding_adapter), store, config


def policy():
    return PaperExecutionPolicy(
        taker_fee_fraction=Decimal("0.0005"),
        adverse_slippage_fraction=Decimal("0.0002"),
        quote_freshness_limit_ms=30000,
        version="paper-cost-baseline-test-v1",
    )


def test_cycle_persists_snapshot_context_all_decisions_then_shortlist(tmp_path):
    app, store, config = make_app(tmp_path / "app.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        records = list(store.iter_records())
        types = [item.record_type for item in records]
        assert types[0] == "market.snapshot"
        assert types[1] == "market.context"
        assert types.count("market.candles") == 8
        assert types.count("market.structure") == 2
        assert types.count("market.decision") == 4
        first_decision = types.index("market.decision")
        last_predecision_evidence = max(
            index for index, value in enumerate(types)
            if value in {"market.candles", "market.structure"}
        )
        assert last_predecision_evidence < first_decision < types.index("market.shortlist")
        assert types[-1] == "market.shortlist"
        assert all(item.config_digest == config.digest() for item in records)
        assert cycle.decisions.shortlist
        assert len({item.symbol for item in cycle.decisions.shortlist}) == len(cycle.decisions.shortlist)
    finally:
        store.close()


def test_structural_decisions_accept_matching_partial_context_but_reject_digest_mismatch(tmp_path):
    app, store, config = make_app(tmp_path / "partial-context.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        partial_context = replace(cycle.context, quality=ContextQuality.PARTIAL)
        structure_by_symbol = {item.symbol: item for item in cycle.structure_evidence}
        decision_time = cycle.decisions.decisions[0].decision_time

        result = build_decision_cycle(
            cycle.snapshot, partial_context, config.decision,
            structure_by_symbol, decision_time=decision_time,
        )
        assert result.unscorable_count == 0
        assert result.shortlist
        assert len({item.symbol for item in result.shortlist}) == len(result.shortlist)

        mismatched_context = replace(partial_context, source_digest="f" * 64)
        mismatched = build_decision_cycle(
            cycle.snapshot, mismatched_context, config.decision,
            structure_by_symbol, decision_time=decision_time,
        )
        assert mismatched.shortlist == ()
        assert mismatched.unscorable_count == len(cycle.snapshot.eligible_symbols) * 2
        assert all(
            item.reason_codes == ("CONTEXT_UNAVAILABLE_OR_MISMATCHED",)
            for item in mismatched.decisions
        )
    finally:
        store.close()


def test_same_cycle_replay_is_idempotent_in_evidence_store(tmp_path):
    app, store, _ = make_app(tmp_path / "app.sqlite3")
    try:
        first = app.run_observation_cycle()
        first_count = len(list(store.iter_records()))
        second = app.run_observation_cycle()
        assert first.snapshot.snapshot_id == second.snapshot.snapshot_id
        assert len(list(store.iter_records())) == first_count
    finally:
        store.close()


def test_incomplete_quote_coverage_persists_unscorable_decisions_and_empty_shortlist(tmp_path):
    app, store, _ = make_app(tmp_path / "app.sqlite3", missing_quote=True)
    try:
        cycle = app.run_observation_cycle()
        assert cycle.decisions.shortlist == ()
        assert cycle.decisions.unscorable_count == 4
        records = list(store.iter_records())
        shortlist_record = records[-1]
        assert shortlist_record.record_type == "market.shortlist"
        assert shortlist_record.payload["shortlist"] == ()
    finally:
        store.close()


def test_paper_entry_derives_protective_stop_from_confirmed_structure(tmp_path):
    app, store, _ = make_app(tmp_path / "automatic-structural-stop.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, None, policy())
        if trade.side.value == "LONG":
            assert trade.stop_price < trade.entry_price
            assert any(
                isinstance(item.features.get("last_swing_low_1h"), Decimal)
                or isinstance(item.features.get("last_swing_low_4h"), Decimal)
                for item in cycle.structure_evidence if item.symbol == trade.symbol
            )
        else:
            assert trade.stop_price > trade.entry_price
            assert any(
                isinstance(item.features.get("last_swing_high_1h"), Decimal)
                or isinstance(item.features.get("last_swing_high_4h"), Decimal)
                for item in cycle.structure_evidence if item.symbol == trade.symbol
            )
        assert trade.stop_price % trade.price_tick_size == 0
    finally:
        store.close()


def test_selected_decision_opens_durable_paper_trade_and_restart_recovers_it(tmp_path):
    path = tmp_path / "app.sqlite3"
    app, store, config = make_app(path)
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, Decimal("95"), policy())
        assert trade.status.value == "OPEN"
        assert list(store.iter_records())[-1].record_type == "paper.trade.opened"
        restored = V6Application(
            config,
            store,
            BinancePublicMarketAdapter(config.market, transport=FakeTransport(), now_fn=lambda: NOW),
        ).paper_engine(policy())
        assert restored.open_trades[0].trade_id == trade.trade_id
        assert not restored.safe_hold
    finally:
        store.close()


def test_paper_close_is_durable_and_replay_restores_realized_equity(tmp_path):
    path = tmp_path / "app.sqlite3"
    app, store, config = make_app(path)
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, Decimal("95"), policy())
        exit_time = NOW_MS + 60000
        closed = app.close_paper_trade(
            trade.trade_id,
            # A fresh quote from the same symbol, with sufficient top-of-book quantity.
            type(cycle.snapshot.observations[0].quote)(
                symbol=trade.symbol, bid_price=Decimal("102"), bid_quantity=Decimal("100"),
                ask_price=Decimal("102.1"), ask_quantity=Decimal("100"), time_ms=exit_time - 1000,
            ),
            exit_time,
            FundingEvidence(
                symbol=trade.symbol, coverage_start_ms=NOW_MS - 1000,
                coverage_end_ms=exit_time, events=(),
                source="test-complete-funding-feed", source_digest="e" * 64,
            ),
            ExitReason.TIME,
            policy(),
        )
        assert closed.status.value == "CLOSED"
        restored = V6Application(config, store).paper_engine(policy())
        assert restored.trades[0].status.value == "CLOSED"
        assert restored.equity == Decimal("10000") + closed.net_pnl
        assert restored.open_trades == ()
    finally:
        store.close()


def test_app_fetches_and_persists_funding_history_before_paper_close(tmp_path):
    app, store, _ = make_app(tmp_path / "app.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, Decimal("95"), policy())
        exit_time = NOW_MS + 60000
        quote_type = type(cycle.snapshot.observations[0].quote)
        exit_quote = quote_type(
            symbol=trade.symbol, bid_price=Decimal("102"), bid_quantity=Decimal("100"),
            ask_price=Decimal("102.1"), ask_quantity=Decimal("100"), time_ms=exit_time - 1000,
        )
        closed = app.close_paper_trade(
            trade.trade_id, exit_quote, exit_time, None, ExitReason.TIME, policy()
        )
        assert closed.status.value == "CLOSED"
        assert closed.funding_cost > 0
        assert closed.funding_source == "binance_usdm_funding_rate_history"
        record_types = [item.record_type for item in store.iter_records()]
        assert record_types[-3:] == [
            "market.funding_history", "market.snapshot", "paper.trade.closed"
        ]
    finally:
        store.close()


def test_complete_m1_vertical_slice_replays_identical_paper_outcome(tmp_path):
    path = tmp_path / "vertical-slice.sqlite3"
    app, store, config = make_app(path)
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        exit_time = NOW_MS + 60000
        quote_type = type(cycle.snapshot.observations[0].quote)
        exit_quote = quote_type(
            symbol=trade.symbol, bid_price=Decimal("102"), bid_quantity=Decimal("100"),
            ask_price=Decimal("102.1"), ask_quantity=Decimal("100"), time_ms=exit_time - 1000,
        )
        closed = app.close_paper_trade(
            trade.trade_id, exit_quote, exit_time, None, ExitReason.TIME, policy()
        )
        assert closed.status.value == "CLOSED"
        assert [item.record_type for item in store.iter_records()][-3:] == [
            "market.funding_history", "market.snapshot", "paper.trade.closed"
        ]
        expected_equity = Decimal("10000") + closed.net_pnl
        restarted = V6Application(config, store).paper_engine(policy())
        assert restarted.trades[0].trade_id == trade.trade_id
        assert restarted.trades[0].net_pnl == closed.net_pnl
        assert restarted.equity == expected_equity
        assert not restarted.safe_hold
    finally:
        store.close()


def test_market_adapter_uses_public_get_endpoints_only(tmp_path):
    app, store, _ = make_app(tmp_path / "public-only.sqlite3")
    try:
        app.run_observation_cycle()
        assert all(path.startswith("/fapi/v1/") for path in app.market_adapter._transport.calls)
        assert not any("order" in path.lower() or "account" in path.lower() for path in app.market_adapter._transport.calls)
    finally:
        store.close()


def test_application_stream_is_limited_to_open_positions_and_reconciles_after_disconnect(tmp_path):
    app, store, _ = make_app(tmp_path / "stream-app.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        expected = tuple(sorted({trade.symbol for trade in app.paper_engine(policy()).open_trades}))
        assert app.market_stream.active_symbols == expected
        assert not app.market_stream.ready
        for index, name in enumerate(expected):
            event = {
                "e": "bookTicker", "u": 100 + index, "E": NOW_MS + 1000,
                "T": NOW_MS + 1000, "s": name, "b": "100.20", "B": "10",
                "a": "100.30", "A": "10",
            }
            app.ingest_market_stream_event(event, NOW_MS + 1000)
        assert app.market_stream.ready
        app.mark_market_stream_disconnected()
        assert not app.market_stream.ready
        assert app.market_stream_quote(expected[0], NOW_MS + 1000) is None
        assert app.activate_stream_shortlist(cycle)
        for index, name in enumerate(expected):
            event = {
                "e": "bookTicker", "u": 200 + index, "E": NOW_MS + 2000,
                "T": NOW_MS + 2000, "s": name, "b": "100.21", "B": "10",
                "a": "100.31", "A": "10",
            }
            app.ingest_market_stream_event(event, NOW_MS + 2000)
        assert app.market_stream.ready
    finally:
        store.close()



def test_application_rejects_stale_rest_snapshot_for_stream_reconciliation(tmp_path):
    from dataclasses import replace

    app, store, _ = make_app(tmp_path / "stale-stream-app.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        stale_snapshot = replace(
            cycle.snapshot,
            exchange_time_ms=NOW_MS - 120000,
        )
        stale_cycle = replace(cycle, snapshot=stale_snapshot)
        assert not app.activate_stream_shortlist(stale_cycle)
        assert not app.market_stream.ready
        assert all(state.quote is None for state in app.market_stream.states)
    finally:
        store.close()


def test_application_runs_open_position_stream_with_rest_reconciliation_callback(tmp_path, monkeypatch):
    app, store, _ = make_app(tmp_path / "app-stream-run.sqlite3")
    class FakeStreamClient:
        async def run(self, symbols, on_event, on_reconnect, on_disconnect, stop_event, max_reconnects=None):
            assert await on_reconnect()
            for index, name in enumerate(symbols):
                state = on_event({
                    "e": "bookTicker", "u": 300 + index,
                    "E": NOW_MS + 1000, "T": NOW_MS + 1000,
                    "s": name, "b": "100.20", "B": "10",
                    "a": "100.30", "A": "10",
                })
                assert state.status.value == "LIVE"
                trade_state = on_event({
                    "e": "aggTrade", "a": 102, "f": 1002, "l": 1002,
                    "p": "100.25", "q": "0.2", "T": NOW_MS + 1000,
                    "E": NOW_MS + 1000, "m": False, "s": name,
                })
                assert trade_state.status.value == "LIVE"
            stop_event.set()

    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop_price = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        app.open_selected_paper_trade(cycle, selected.decision_id, stop_price, policy())
        # Position reconnect must not depend on the unrelated full-universe snapshot.
        monkeypatch.setattr(
            app.market_adapter, "capture_snapshot",
            lambda: pytest.fail("position reconnect must use scoped open-position quotes"),
        )
        stop = asyncio.Event()
        received_quotes = []
        asyncio.run(app.run_market_stream(
            cycle, stop, client=FakeStreamClient(),
            now_ms_fn=lambda: NOW_MS + 1000,
            on_quote=lambda quote, received_at: received_quotes.append((quote, received_at)),
        ))
        assert app.market_stream.ready
        assert app.trade_stream.ready
        assert app.market_stream.active_symbols == (selected.symbol,)
        assert len(received_quotes) == 1
        assert all(received_at == NOW_MS + 1000 for _, received_at in received_quotes)
    finally:
        store.close()



def test_paper_entry_uses_fresh_symbol_specific_rest_quote(tmp_path):
    app, store, _ = make_app(tmp_path / "rest-entry.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        assert trade.entry_bid == Decimal("100.20")
        assert trade.entry_ask == Decimal("100.30")
        assert trade.entry_time_ms == NOW_MS
        assert f"/fapi/v1/ticker/bookTicker?symbol={selected.symbol}" in app.market_adapter._transport.calls
    finally:
        store.close()


def test_market_stream_keeps_open_paper_position_when_it_leaves_shortlist(tmp_path):
    app, store, _ = make_app(tmp_path / "open-position-stream.sqlite3")
    class CapturingStreamClient:
        async def run(self, symbols, on_event, on_reconnect, on_disconnect, stop_event, max_reconnects=None):
            self.symbols = tuple(symbols)
            assert await on_reconnect()
            for index, name in enumerate(symbols):
                on_event({
                    "e": "bookTicker", "u": 900 + index,
                    "E": NOW_MS + 1000, "T": NOW_MS + 1000,
                    "s": name, "b": "100.20", "B": "10",
                    "a": "100.30", "A": "10",
                })
                on_event({
                    "e": "aggTrade", "a": 902 + index, "f": 1002 + index,
                    "l": 1002 + index, "p": "100.25", "q": "0.2",
                    "T": NOW_MS + 1000, "E": NOW_MS + 1000,
                    "m": False, "s": name,
                })
            stop_event.set()

    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        reduced = replace(
            cycle,
            decisions=replace(
                cycle.decisions,
                shortlist=tuple(item for item in cycle.decisions.shortlist if item.symbol != selected.symbol),
            ),
        )
        client = CapturingStreamClient()
        asyncio.run(app.run_market_stream(
            reduced, asyncio.Event(), client=client,
            now_ms_fn=lambda: NOW_MS + 1000,
        ))
        assert selected.symbol in client.symbols
        assert selected.symbol in app.market_stream.active_symbols
    finally:
        store.close()


def test_paper_entry_does_not_require_a_shortlist_stream(tmp_path):
    app, store, _ = make_app(tmp_path / "rest-entry-no-stream.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        trade = app.open_selected_paper_trade(
            cycle, selected.decision_id, stop, policy(), require_live_stream=True
        )
        assert trade.status.value == "OPEN"
        assert trade.entry_bid == Decimal("100.20")
        assert trade.entry_ask == Decimal("100.30")
    finally:
        store.close()


def test_paper_entry_rejects_stale_execution_quote(tmp_path, monkeypatch):
    app, store, _ = make_app(tmp_path / "stale-entry.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        observation = next(item for item in cycle.snapshot.observations if item.symbol == selected.symbol)
        monkeypatch.setattr(app.market_adapter, "current_time_ms", lambda: NOW_MS + 120000)
        monkeypatch.setattr(
            app.market_adapter, "fetch_book_quote",
            lambda _symbol: replace(observation.quote, time_ms=NOW_MS - 60000),
        )
        with pytest.raises(PaperTradeRejected, match="QUOTE_STALE"):
            app.open_selected_paper_trade(cycle, selected.decision_id, None, policy())
    finally:
        store.close()


def test_paper_entry_accepts_fresh_quote_after_slow_scan_when_price_is_stable(tmp_path, monkeypatch):
    app, store, _ = make_app(tmp_path / "slow-entry-fresh-quote.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        observation = next(item for item in cycle.snapshot.observations if item.symbol == selected.symbol)
        monkeypatch.setattr(app.market_adapter, "current_time_ms", lambda: NOW_MS + 120000)
        monkeypatch.setattr(
            app.market_adapter, "fetch_book_quote",
            lambda _symbol: replace(observation.quote, time_ms=NOW_MS + 119500),
        )
        trade = app.open_selected_paper_trade(
            cycle, selected.decision_id, None, policy()
        )
        assert trade.status.value == "OPEN"
        assert trade.entry_time_ms == NOW_MS + 120000
        assert trade.entry_quote_time_ms == NOW_MS + 119500
    finally:
        store.close()


def test_deep_confirmation_pool_is_bounded_and_direction_neutral(tmp_path):
    app, store, config = make_app(tmp_path / "deep-pool.sqlite3")
    try:
        snapshot = app.market_adapter.capture_snapshot()
        original = app._deep_candidate_symbols(snapshot)
        assert len(original) == 2

        market = replace(config.market, deep_candidate_limit=1)
        bounded_config = replace(config, market=market)
        bounded_app = V6Application(
            bounded_config, store,
            BinancePublicMarketAdapter(market, transport=FakeTransport(), now_fn=lambda: NOW),
        )
        bounded = bounded_app._deep_candidate_symbols(snapshot)
        assert len(bounded) == 1

        reversed_observations = tuple(
            replace(
                item,
                ticker=replace(
                    item.ticker,
                    price_change_percent=-item.ticker.price_change_percent,
                ),
            )
            if item.ticker is not None else item
            for item in snapshot.observations
        )
        direction_reversed = replace(snapshot, observations=reversed_observations)
        assert bounded_app._deep_candidate_symbols(direction_reversed) == bounded
    finally:
        store.close()


def test_m2_structural_dataset_flows_into_m3_wait_gate(tmp_path):
    app, store, config = make_app(tmp_path / "m2-to-m3.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        trade = app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        exit_time = NOW_MS + 60000
        quote_type = type(cycle.snapshot.observations[0].quote)
        exit_quote = quote_type(
            symbol=trade.symbol, bid_price=Decimal("102"), bid_quantity=Decimal("100"),
            ask_price=Decimal("102.1"), ask_quantity=Decimal("100"), time_ms=exit_time - 1000,
        )
        store.append(RecordEnvelope(
            "m2-to-m3-exit-quote", "market.snapshot", 1,
            datetime.fromtimestamp((exit_time - 1000) / 1000, timezone.utc),
            {
                "snapshot_id": "m2-to-m3-exit-quote",
                "source_digest": "e" * 64,
                "exchange_time_ms": exit_time - 1000,
                "observations": [{
                    "symbol": trade.symbol,
                    "quote": {
                        "bid_price": str(exit_quote.bid_price),
                        "bid_quantity": str(exit_quote.bid_quantity),
                        "ask_price": str(exit_quote.ask_price),
                        "ask_quantity": str(exit_quote.ask_quantity),
                        "time_ms": exit_quote.time_ms,
                    },
                }],
            },
            config.digest(),
        ))
        closed = app.close_paper_trade(
            trade.trade_id, exit_quote, exit_time, None, ExitReason.TIME, policy()
        )
        assert closed.status.value == "CLOSED"
        dataset = DatasetBuilder(
            store, code_revision="m2-to-m3-test", config_digest=config.digest(),
            feature_schema_id=DatasetBuilder.STRUCTURE_FEATURE_SCHEMA_ID,
        ).build(exit_time)
        assert dataset.manifest.mature_trade_count == 1, dataset.outcomes[0].reason_codes if dataset.outcomes else ()
        research = M3Engine().run(dataset, exit_time)
        assert research.model is None
        assert research.report.status.value == "WAIT"
        assert "INSUFFICIENT_MATURE_STRUCTURAL_ROWS" in research.report.reasons
    finally:
        store.close()


def test_app_persists_completed_candle_history_before_decisions(tmp_path):
    app, store, _ = make_app(tmp_path / "candles.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        records = list(store.iter_records())
        types = [item.record_type for item in records]
        decision_index = types.index("market.decision")
        candle_records = [item for item in records[:decision_index] if item.record_type == "market.candles"]
        assert len(cycle.candle_snapshots) == 8
        assert len(candle_records) == 8
        assert len(cycle.structure_evidence) == 2
        assert all(item.status.value == "COMPLETE" for item in cycle.candle_snapshots)
        assert all(item.forming_candle_count == 1 for item in cycle.candle_snapshots)
        assert all(
            candle.close_time_ms < item.as_of_ms
            for item in cycle.candle_snapshots
            for candle in item.candles
        )
        assert all(item.config_digest == app.config_digest for item in candle_records)
    finally:
        store.close()



def test_raw_wss_updates_stay_in_memory_and_are_not_persisted(tmp_path):
    app, store, _ = make_app(tmp_path / "stream-ephemeral.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        stop = Decimal("95") if selected.side.value == "LONG" else Decimal("105")
        app.open_selected_paper_trade(cycle, selected.decision_id, stop, policy())
        assert app.activate_stream_shortlist(cycle)
        symbol = cycle.decisions.shortlist[0].symbol
        before = len(tuple(store.iter_records()))
        receive_time_ms = NOW_MS + 250
        state = app.ingest_market_stream_event({
            "e": "bookTicker", "u": 991, "E": NOW_MS, "T": NOW_MS,
            "s": symbol, "b": "100.00", "B": "10",
            "a": "100.10", "A": "10",
        }, receive_time_ms)
        assert state.quote is not None
        assert app.market_stream_quote(symbol, receive_time_ms) == state.quote
        records = tuple(store.iter_records())
        assert len(records) == before
        assert not any(item.record_type in {"market.stream_quote", "market.stream_trade"} for item in records)
    finally:
        store.close()

def test_persistent_candle_cache_survives_application_restart(tmp_path):
    path = tmp_path / "persistent-candles.sqlite3"
    app, store, config = make_app(path)
    try:
        first = app.run_observation_cycle()
        candle_count = sum(1 for item in store.iter_records() if item.record_type == "market.candles")
        assert candle_count == 8
        rows, payload_bytes = store.candle_cache_stats()
        assert rows == 8
        assert payload_bytes > 0

        restarted_transport = FakeTransport()
        restarted_adapter = BinancePublicMarketAdapter(
            config.market, transport=restarted_transport,
            now_fn=lambda: NOW, sleep_fn=lambda _: None,
        )
        restarted = V6Application(config, store, restarted_adapter)
        second = restarted.run_observation_cycle()
        after_count = sum(1 for item in store.iter_records() if item.record_type == "market.candles")
        assert second.snapshot.snapshot_id == first.snapshot.snapshot_id
        assert after_count == candle_count
        assert not any(path.startswith("/fapi/v1/klines?") for path in restarted_transport.calls)
    finally:
        store.close()


def test_candle_lookback_windows_are_bounded():
    app, store, _ = make_app(":memory:")
    try:
        assert app._candle_limit_for_interval("1m") == 240
        assert app._candle_limit_for_interval("5m") == 144
        assert app._candle_limit_for_interval("15m") == 96
        assert app._candle_limit_for_interval("1h") == 72
        assert app._candle_limit_for_interval("4h") == 60
    finally:
        store.close()




def test_paper_capacity_skip_is_persisted_without_rewriting_selected_decision(tmp_path):
    app, store, _ = make_app(tmp_path / "paper-capacity-skip.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = cycle.decisions.shortlist[0]
        record = app.record_paper_entry_skip(
            cycle, selected.decision_id, "MAX_CONCURRENT_POSITIONS",
            open_position_count=20,
        )
        assert record.record_type == "paper.entry.skipped"
        assert record.payload["reason_code"] == "MAX_CONCURRENT_POSITIONS"
        assert record.payload["entry_status"] == "SKIPPED"
        assert record.payload["open_position_count"] == 20
        original = next(
            item for item in cycle.decisions.decisions
            if item.decision_id == selected.decision_id
        )
        assert original.status.value == "SELECTED"
        persisted = [item for item in store.iter_records()
                     if item.record_type == "paper.entry.skipped"]
        assert len(persisted) == 1
        assert persisted[0].record_id == record.record_id
    finally:
        store.close()



def test_app_partial_close_and_stop_amendment_persist_quote_sources_and_recover(tmp_path):
    app, store, config = make_app(tmp_path / "paper-lifecycle-wrappers.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(
            cycle, selected.decision_id,
            Decimal("95") if selected.side.value == "LONG" else Decimal("105"),
            policy(),
        )
        partial_time = NOW_MS + 60000
        quote_type = type(next(
            item.quote for item in cycle.snapshot.observations
            if item.symbol == trade.symbol
        ))
        partial_quote = quote_type(
            symbol=trade.symbol, bid_price=Decimal("102"), bid_quantity=Decimal("100"),
            ask_price=Decimal("102.1"), ask_quantity=Decimal("100"),
            time_ms=partial_time - 500,
        )
        units = int(trade.quantity / Decimal("0.001"))
        close_quantity = Decimal(units // 2) * Decimal("0.001")
        remaining = app.partially_close_paper_trade(
            trade.trade_id, close_quantity, partial_quote, partial_time,
            FundingEvidence(
                trade.symbol, trade.entry_time_ms - 1000, partial_time, (),
                "test-funding-feed", "f" * 64,
            ), policy(),
        )
        assert remaining.quantity == trade.quantity - close_quantity
        assert [item.record_type for item in store.iter_records()][-3:] == [
            "market.funding_history", "market.snapshot", "paper.trade.partially_closed"
        ]

        amend_time = NOW_MS + 66000
        amend_quote = quote_type(
            symbol=trade.symbol, bid_price=Decimal("103"), bid_quantity=Decimal("100"),
            ask_price=Decimal("103.1"), ask_quantity=Decimal("100"),
            time_ms=amend_time - 500,
        )
        new_stop = (
            remaining.stop_price + Decimal("1")
            if trade.side.value == "LONG"
            else remaining.stop_price - Decimal("1")
        )
        amended = app.amend_paper_stop(
            trade.trade_id, new_stop, amend_quote, amend_time, policy(),
        )
        assert amended.initial_stop_price == trade.initial_stop_price
        assert amended.stop_price == new_stop
        assert [item.record_type for item in store.iter_records()][-2:] == [
            "market.snapshot", "paper.trade.stop_amended"
        ]
        restored = V6Application(config, store).paper_engine(policy())
        assert not restored.safe_hold
        recovered = restored.open_trades[0]
        assert recovered.quantity == remaining.quantity
        assert recovered.stop_price == amended.stop_price
        assert recovered.initial_stop_price == trade.initial_stop_price
    finally:
        store.close()



def test_app_persists_batched_wss_quote_windows_and_flushes_on_trade_close(tmp_path):
    app, store, _ = make_app(tmp_path / "stream-window-evidence.sqlite3")
    try:
        cycle = app.run_observation_cycle()
        selected = next(item for item in cycle.decisions.decisions if item.status.value == "SELECTED")
        trade = app.open_selected_paper_trade(
            cycle, selected.decision_id,
            Decimal("95") if selected.side.value == "LONG" else Decimal("105"),
            policy(),
        )
        app.activate_stream_shortlist(cycle)

        def stream_quote(update, event_time, bid, ask):
            return {
                "e": "bookTicker", "u": update, "E": event_time, "T": event_time,
                "s": trade.symbol, "b": bid, "B": "100", "a": ask, "A": "100",
            }

        app.ingest_market_stream_event(
            stream_quote(100, NOW_MS + 1000, "100.1", "100.2"), NOW_MS + 1000,
        )
        app.ingest_market_stream_event(
            stream_quote(101, NOW_MS + 30000, "100.5", "100.6"), NOW_MS + 30000,
        )
        app.ingest_market_stream_event(
            stream_quote(102, NOW_MS + 59000, "101", "101.2"), NOW_MS + 59000,
        )
        assert not any(
            item.record_type == "market.stream_quote_window"
            for item in store.iter_records()
        )
        complete_record = app.flush_stream_quote_windows(NOW_MS + 60000)
        assert complete_record is not None
        complete_window = complete_record.payload["windows"][0]
        assert complete_window["symbol"] == trade.symbol
        assert complete_window["update_count"] == 3
        assert complete_window["bid_high"] == "101"
        assert complete_window["complete"] is True

        app.ingest_market_stream_event(
            stream_quote(103, NOW_MS + 61000, "102", "102.1"), NOW_MS + 61000,
        )
        app.ingest_market_stream_event(
            stream_quote(104, NOW_MS + 61500, "102.2", "102.3"), NOW_MS + 61500,
        )
        close_time = NOW_MS + 62000
        quote_type = type(next(
            item.quote for item in cycle.snapshot.observations
            if item.symbol == trade.symbol
        ))
        closed = app.close_paper_trade(
            trade.trade_id,
            quote_type(
                symbol=trade.symbol, bid_price=Decimal("102.2"), bid_quantity=Decimal("100"),
                ask_price=Decimal("102.3"), ask_quantity=Decimal("100"),
                time_ms=NOW_MS + 61500,
            ),
            close_time,
            FundingEvidence(
                trade.symbol, trade.entry_time_ms - 1000, close_time, (),
                "test-funding-feed", "e" * 64,
            ),
            ExitReason.TIME,
            policy(),
        )
        assert closed.status.value == "CLOSED"
        window_records = [
            item for item in store.iter_records()
            if item.record_type == "market.stream_quote_window"
        ]
        assert len(window_records) == 2
        final_window = window_records[-1].payload["windows"][0]
        assert final_window["complete"] is False
        assert final_window["reason_code"] == "TRADE_CLOSED"
        assert final_window["update_count"] == 2
    finally:
        store.close()
