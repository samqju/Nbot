from dataclasses import replace
import asyncio
import json
from decimal import Decimal
from datetime import datetime, timezone

import pytest

from nbot.config import MarketConfig
from nbot.market import (
    BinanceBookTickerStreamClient, BinancePublicMarketAdapter, CoverageStatus,
    BookQuote, MarketDataError, MarketStreamBook, MarketStreamStatus,
)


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


def ticker(name):
    return {
        "symbol": name, "lastPrice": "100", "quoteVolume": "100000",
        "priceChangePercent": "1", "closeTime": NOW_MS - 1000,
    }


def book(name):
    return {
        "symbol": name, "bidPrice": "100", "bidQty": "10",
        "askPrice": "100.1", "askQty": "10", "time": NOW_MS - 1000,
    }


class FakeTransport:
    def get_json(self, path):
        return {
            "/fapi/v1/exchangeInfo": {"symbols": [symbol("BTCUSDT"), symbol("ETHUSDT")]},
            "/fapi/v1/ticker/24hr": [ticker("BTCUSDT"), ticker("ETHUSDT")],
            "/fapi/v1/ticker/bookTicker": [book("BTCUSDT"), book("ETHUSDT")],
            "/fapi/v1/time": {"serverTime": NOW_MS},
        }[path]


def snapshot():
    return BinancePublicMarketAdapter(
        MarketConfig(), transport=FakeTransport(), now_fn=lambda: NOW,
        sleep_fn=lambda _: None,
    ).capture_snapshot()


def payload(name="BTCUSDT", update=100, event_time=NOW_MS + 1000, tx_time=NOW_MS + 1000, bid="100.1", ask="100.2", bid_qty="10", ask_qty="10"):
    return {
        "e": "bookTicker", "u": update, "E": event_time, "T": tx_time,
        "s": name, "b": bid, "B": bid_qty, "a": ask, "A": ask_qty,
    }


def reconciled_book(limit=30000):
    manager = MarketStreamBook(20, limit)
    manager.set_active_symbols(["BTCUSDT"])
    assert manager.reconcile(snapshot(), NOW_MS)
    return manager


def test_shortlist_stream_is_limited_to_twenty_unique_symbols():
    manager = MarketStreamBook(20, 30000)
    manager.set_active_symbols([f"ALT{i}USDT" for i in range(20)])
    assert len(manager.active_symbols) == 20
    with pytest.raises(MarketDataError, match="duplicate"):
        manager.set_active_symbols(["BTCUSDT", "BTCUSDT"])
    with pytest.raises(MarketDataError, match="limit"):
        manager.set_active_symbols([f"ALT{i}USDT" for i in range(21)])


def test_stream_events_are_blocked_until_rest_snapshot_reconciliation():
    manager = MarketStreamBook()
    manager.set_active_symbols(["BTCUSDT"])
    with pytest.raises(MarketDataError, match="reconciliation"):
        manager.ingest_payload(payload(), NOW_MS + 1000)
    assert manager.reconcile(snapshot(), NOW_MS)
    state = manager.ingest_payload(payload(), NOW_MS + 1000)
    assert state.status == MarketStreamStatus.LIVE
    assert manager.ready


def test_exact_duplicate_is_counted_without_breaking_live_state():
    manager = reconciled_book()
    first = payload()
    manager.ingest_payload(first, NOW_MS + 1000)
    duplicate = manager.ingest_payload(first, NOW_MS + 1000)
    assert duplicate.status == MarketStreamStatus.LIVE
    assert duplicate.duplicate_count == 1
    assert manager.ready


def test_same_update_id_with_different_quote_requires_reconciliation():
    manager = reconciled_book()
    manager.ingest_payload(payload(), NOW_MS + 1000)
    state = manager.ingest_payload(payload(bid="100.15"), NOW_MS + 1000)
    assert state.status == MarketStreamStatus.OUT_OF_ORDER
    assert manager.quote_for("BTCUSDT", NOW_MS + 1000) is None


def test_out_of_order_update_id_requires_rest_reconciliation():
    manager = reconciled_book()
    manager.ingest_payload(payload(update=105), NOW_MS + 1000)
    state = manager.ingest_payload(payload(update=104, event_time=NOW_MS + 2000, tx_time=NOW_MS + 2000), NOW_MS + 2000)
    assert state.status == MarketStreamStatus.OUT_OF_ORDER
    with pytest.raises(MarketDataError):
        manager.ingest_payload(payload(update=106, event_time=NOW_MS + 3000, tx_time=NOW_MS + 3000), NOW_MS + 3000)


def test_update_id_jump_without_event_time_gap_is_not_misclassified_as_loss():
    manager = reconciled_book()
    manager.ingest_payload(payload(update=105), NOW_MS + 1000)
    state = manager.ingest_payload(
        payload(update=112, event_time=NOW_MS + 2000, tx_time=NOW_MS + 2000),
        NOW_MS + 2000,
    )
    assert state.status == MarketStreamStatus.LIVE
    assert manager.ready


def test_large_event_time_gap_requires_resynchronization():
    manager = reconciled_book(limit=5000)
    manager.ingest_payload(payload(), NOW_MS + 1000)
    state = manager.ingest_payload(
        payload(update=101, event_time=NOW_MS + 7000, tx_time=NOW_MS + 7000),
        NOW_MS + 7000,
    )
    assert state.status == MarketStreamStatus.GAP
    with pytest.raises(MarketDataError):
        manager.ingest_payload(
            payload(update=102, event_time=NOW_MS + 8000, tx_time=NOW_MS + 8000),
            NOW_MS + 8000,
        )


def test_pre_snapshot_stream_event_is_ignored_without_invalidating_fresh_rest_quote():
    manager = reconciled_book(limit=5000)
    state = manager.ingest_payload(
        payload(event_time=NOW_MS - 2000, tx_time=NOW_MS - 2000),
        NOW_MS + 4000,
    )
    assert state.status == MarketStreamStatus.RECONCILED
    assert manager.quote_for("BTCUSDT", NOW_MS + 4000) is not None
    assert not manager.ready


def test_delayed_stale_frame_does_not_poison_an_already_live_quote():
    manager = reconciled_book(limit=5000)
    live = manager.ingest_payload(
        payload(update=100, event_time=NOW_MS + 1000, tx_time=NOW_MS + 1000),
        NOW_MS + 1000,
    )
    assert live.status == MarketStreamStatus.LIVE
    delayed = manager.ingest_payload(
        payload(update=99, event_time=NOW_MS - 2000, tx_time=NOW_MS - 2000),
        NOW_MS + 4000,
    )
    assert delayed.status == MarketStreamStatus.LIVE
    assert manager.quote_for("BTCUSDT", NOW_MS + 4000) == live.quote
    assert manager.ready


def test_quiet_market_can_refresh_unchanged_quote_without_trade_or_book_events():
    manager = MarketStreamBook(20, 30000)
    manager.set_active_symbols(["BTCUSDT"])
    unchanged = BookQuote(
        "BTCUSDT", Decimal("100"), Decimal("10"),
        Decimal("100.1"), Decimal("10"), NOW_MS,
    )
    # A quiet market lasting several minutes is valid when periodic REST
    # verification confirms the unchanged executable bid/ask.
    for minute in range(0, 5):
        verified_at = NOW_MS + minute * 60000
        quote = BookQuote(
            unchanged.symbol, unchanged.bid_price, unchanged.bid_quantity,
            unchanged.ask_price, unchanged.ask_quantity, verified_at,
        )
        assert manager.reconcile_quotes(
            {"BTCUSDT": quote}, verified_at,
        )
        assert manager.quote_for("BTCUSDT", verified_at + 1000) == quote
        assert manager.states[0].status == MarketStreamStatus.RECONCILED
        assert not manager.ready
    assert manager.quote_for("BTCUSDT", NOW_MS + 5 * 60000 + 1) is None


def test_unverified_quiet_quote_is_invalidated_after_freshness_deadline():
    manager = MarketStreamBook(20, 30000)
    manager.set_active_symbols(["BTCUSDT"])
    quote = BookQuote(
        "BTCUSDT", Decimal("100"), Decimal("10"),
        Decimal("100.1"), Decimal("10"), NOW_MS,
    )
    assert manager.reconcile_quotes({"BTCUSDT": quote}, NOW_MS)
    assert manager.expire_stale_quotes(NOW_MS + 30001) == ("BTCUSDT",)
    assert manager.states[0].status == MarketStreamStatus.STALE
    assert manager.states[0].quote is None
    assert not manager.ready


def test_rest_reconciliation_rejects_missing_future_and_stale_quotes():
    manager = MarketStreamBook(20, 30000)
    manager.set_active_symbols(["BTCUSDT"])
    valid = BookQuote(
        "BTCUSDT", Decimal("100"), Decimal("10"),
        Decimal("100.1"), Decimal("10"), NOW_MS,
    )
    assert not manager.reconcile_quotes({}, NOW_MS)
    assert manager.quote_for("BTCUSDT", NOW_MS) is None
    future = BookQuote(
        "BTCUSDT", valid.bid_price, valid.bid_quantity,
        valid.ask_price, valid.ask_quantity, NOW_MS + 5000,
    )
    assert not manager.reconcile_quotes({"BTCUSDT": future}, NOW_MS)
    stale = BookQuote(
        "BTCUSDT", valid.bid_price, valid.bid_quantity,
        valid.ask_price, valid.ask_quantity, NOW_MS - 60000,
    )
    assert not manager.reconcile_quotes({"BTCUSDT": stale}, NOW_MS)
    assert manager.quote_for("BTCUSDT", NOW_MS) is None


def test_disconnect_invalidates_quotes_until_fresh_rest_reconciliation():
    manager = reconciled_book()
    manager.ingest_payload(payload(), NOW_MS + 1000)
    manager.mark_disconnected()
    assert manager.states[0].status == MarketStreamStatus.SYNC_REQUIRED
    assert manager.quote_for("BTCUSDT", NOW_MS + 1000) is None
    with pytest.raises(MarketDataError):
        manager.ingest_payload(payload(update=101, event_time=NOW_MS + 2000, tx_time=NOW_MS + 2000), NOW_MS + 2000)
    assert manager.reconcile(snapshot(), NOW_MS)
    state = manager.ingest_payload(
        payload(update=120, event_time=NOW_MS + 2000, tx_time=NOW_MS + 2000),
        NOW_MS + 2000,
    )
    assert state.status == MarketStreamStatus.LIVE
    assert manager.ready


def test_partial_rest_snapshot_cannot_reconcile_stream():
    manager = reconciled_book()
    partial = replace(
        snapshot(),
        coverage=replace(snapshot().coverage, status=CoverageStatus.PARTIAL),
    )
    assert not manager.reconcile(partial, NOW_MS)
    assert all(item.status == MarketStreamStatus.SYNC_REQUIRED for item in manager.states)


def test_invalid_stream_payload_marks_symbol_invalid():
    manager = reconciled_book()
    bad = payload(ask="99")
    with pytest.raises(MarketDataError):
        manager.ingest_payload(bad, NOW_MS + 1000)
    assert manager.states[0].status == MarketStreamStatus.INVALID


def test_unknown_symbol_stream_event_is_rejected():
    manager = reconciled_book()
    with pytest.raises(MarketDataError, match="active shortlist"):
        manager.ingest_payload(payload(name="XRPUSDT"), NOW_MS + 1000)


def test_quote_for_marks_live_stream_stale_when_not_refreshed():
    manager = reconciled_book(limit=5000)
    manager.ingest_payload(payload(), NOW_MS + 1000)
    assert manager.quote_for("BTCUSDT", NOW_MS + 2000) is not None
    assert manager.quote_for("BTCUSDT", NOW_MS + 10000) is None
    assert manager.states[0].status == MarketStreamStatus.STALE


def test_pre_reconciliation_buffered_event_is_ignored_until_newer_live_event_arrives():
    stop = asyncio.Event()
    manager = MarketStreamBook(20, 30000)
    manager.set_active_symbols(["BTCUSDT"])
    quote = BookQuote(
        "BTCUSDT", Decimal("100"), Decimal("10"),
        Decimal("100.1"), Decimal("10"), NOW_MS,
    )
    buffered = payload(
        update=100, event_time=NOW_MS - 1, tx_time=NOW_MS - 1,
        bid="99.9", ask="100",
    )
    current = payload(
        update=101, event_time=NOW_MS + 1000, tx_time=NOW_MS + 1000,
        bid="100.1", ask="100.2",
    )
    connector = FakeConnector([
        FakeSocket([
            {"stream": "btcusdt@bookTicker", "data": buffered},
            {"stream": "btcusdt@bookTicker", "data": current},
        ])
    ])
    received = []
    disconnected = []

    def on_event(item):
        state = manager.ingest_payload(item, NOW_MS + 2000)
        received.append(state.status)
        if state.status == MarketStreamStatus.LIVE:
            stop.set()
        return state

    asyncio.run(BinanceBookTickerStreamClient(
        connector=connector, initial_backoff_seconds=0.001,
        maximum_backoff_seconds=0.001, stream_types=("bookTicker",),
    ).run(
        ["BTCUSDT"], on_event,
        lambda: manager.reconcile_quotes({"BTCUSDT": quote}, NOW_MS),
        lambda error: disconnected.append(error),
        stop, max_reconnects=0,
    ))

    assert received == [MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE]
    assert manager.ready
    assert manager.states[0].last_update_id == 101
    assert disconnected == [None]
    assert len(connector.urls) == 1


class FakeSocket:
    def __init__(self, messages=(), error=None):
        self.messages = list(messages)
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.messages:
            return json.dumps(self.messages.pop(0))
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        raise StopAsyncIteration


class FakeConnector:
    def __init__(self, sockets):
        self.sockets = list(sockets)
        self.urls = []
        self.kwargs = []

    def __call__(self, url, **kwargs):
        self.urls.append(url)
        self.kwargs.append(kwargs)
        return self.sockets.pop(0)


def test_websocket_client_consumes_combined_stream_and_stops_cleanly():
    stop = asyncio.Event()
    connector = FakeConnector([FakeSocket([{"stream": "btcusdt@bookTicker", "data": payload()}])])
    received = []
    reconnected = []
    disconnected = []

    def on_event(item):
        received.append(item)
        stop.set()
        return type("State", (), {"status": MarketStreamStatus.LIVE})()

    asyncio.run(BinanceBookTickerStreamClient(
        connector=connector, initial_backoff_seconds=0.001,
        maximum_backoff_seconds=0.001,
    ).run(
        ["BTCUSDT"], on_event,
        lambda: reconnected.append(True) or True,
        lambda error: disconnected.append(error),
        stop, max_reconnects=0,
    ))
    assert len(received) == 1
    assert reconnected == [True]
    assert disconnected == [None]
    assert connector.urls[0] == "wss://fstream.binance.com/public/stream?streams=btcusdt@bookTicker/btcusdt@aggTrade"
    assert connector.kwargs[0]["ping_interval"] == 20


def test_websocket_client_reconnects_and_requires_rest_reconciliation_each_time():
    stop = asyncio.Event()
    connector = FakeConnector([
        FakeSocket(error=ConnectionError("socket lost")),
        FakeSocket([{"stream": "btcusdt@bookTicker", "data": payload()}]),
    ])
    reconnect_count = []
    disconnect_count = []

    def on_event(_item):
        stop.set()
        return type("State", (), {"status": MarketStreamStatus.LIVE})()

    asyncio.run(BinanceBookTickerStreamClient(
        connector=connector, initial_backoff_seconds=0.001,
        maximum_backoff_seconds=0.001,
    ).run(
        ["BTCUSDT"], on_event,
        lambda: reconnect_count.append(True) or True,
        lambda error: disconnect_count.append(error),
        stop, max_reconnects=1,
    ))
    assert len(connector.urls) == 2
    assert len(reconnect_count) == 2
    assert len(disconnect_count) == 2


def test_websocket_client_fails_after_reconnect_budget_is_exhausted():
    connector = FakeConnector([FakeSocket(error=ConnectionError("offline"))])
    disconnected = []
    with pytest.raises(MarketDataError, match="exhausted"):
        asyncio.run(BinanceBookTickerStreamClient(
            connector=connector, initial_backoff_seconds=0.001,
            maximum_backoff_seconds=0.001,
        ).run(
            ["BTCUSDT"], lambda _item: None, lambda: True,
            lambda error: disconnected.append(error),
            asyncio.Event(), max_reconnects=0,
        ))
    assert len(disconnected) == 1


@pytest.mark.parametrize("symbols", [
    ["BTCUSDT", "BTCUSDT"],
    [f"ALT{i}USDT" for i in range(21)],
])
def test_websocket_client_rejects_duplicate_or_oversized_shortlists(symbols):
    with pytest.raises(MarketDataError):
        asyncio.run(BinanceBookTickerStreamClient(
            connector=FakeConnector([]),
        ).run(symbols, lambda _item: None, lambda: True, lambda _error: None, asyncio.Event()))



def test_websocket_client_stops_promptly_when_connection_is_idle():
    class IdleSocket(FakeSocket):
        async def __anext__(self):
            await asyncio.Future()

    async def scenario():
        stop = asyncio.Event()
        disconnected = []
        client = BinanceBookTickerStreamClient(
            connector=FakeConnector([IdleSocket()]),
            initial_backoff_seconds=0.001,
            maximum_backoff_seconds=0.001,
        )
        task = asyncio.create_task(client.run(
            ["BTCUSDT"], lambda _item: None, lambda: True,
            lambda error: disconnected.append(error), stop,
        ))
        await asyncio.sleep(0)
        stop.set()
        await asyncio.wait_for(task, timeout=0.2)
        assert disconnected == [None]

    asyncio.run(scenario())



def test_quote_window_aggregates_wss_ticks_and_flushes_at_minute_boundary():
    manager = reconciled_book()
    manager.ingest_payload(
        payload(update=100, event_time=NOW_MS + 1000, tx_time=NOW_MS + 1000, bid="100.1", ask="100.2"),
        NOW_MS + 1000,
    )
    manager.ingest_payload(
        payload(update=101, event_time=NOW_MS + 30000, tx_time=NOW_MS + 30000, bid="100.5", ask="100.6", bid_qty="5", ask_qty="6"),
        NOW_MS + 30000,
    )
    manager.ingest_payload(
        payload(update=102, event_time=NOW_MS + 59000, tx_time=NOW_MS + 59000, bid="101", ask="101.2"),
        NOW_MS + 59000,
    )
    # The boundary is exact: the previous minute is now complete and is emitted.
    windows = manager.flush_quote_windows(NOW_MS + 60000)
    assert len(windows) == 1
    window = windows[0]
    assert window.symbol == "BTCUSDT"
    assert window.window_start_ms == NOW_MS
    assert window.window_end_ms == NOW_MS + 60000
    assert window.update_count == 3
    assert window.first_update_id == 100
    assert window.last_update_id == 102
    assert window.bid_open == Decimal("100.1")
    assert window.bid_high == Decimal("101")
    assert window.bid_low == Decimal("100.1")
    assert window.bid_close == Decimal("101")
    assert window.ask_high == Decimal("101.2")
    assert window.minimum_bid_quantity == Decimal("5")
    assert window.maximum_bid_quantity == Decimal("10")
    assert window.minimum_ask_quantity == Decimal("6")
    assert window.maximum_ask_quantity == Decimal("10")
    assert window.complete
    assert window.reason_code is None
    assert len(window.source_digest) == 64


def test_disconnect_flushes_partial_quote_window_with_incomplete_marker():
    manager = reconciled_book()
    manager.ingest_payload(payload(), NOW_MS + 1000)
    manager.mark_disconnected()
    windows = manager.flush_quote_windows(NOW_MS + 2000)
    assert len(windows) == 1
    assert not windows[0].complete
    assert windows[0].reason_code == "CONNECTION_DISCONNECTED"



def test_completed_quote_windows_can_be_requeued_after_evidence_write_failure():
    manager = reconciled_book()
    manager.ingest_payload(
        payload(update=100, event_time=NOW_MS + 1000, tx_time=NOW_MS + 1000),
        NOW_MS + 1000,
    )
    manager.ingest_payload(
        payload(update=101, event_time=NOW_MS + 30000, tx_time=NOW_MS + 30000),
        NOW_MS + 30000,
    )
    manager.ingest_payload(
        payload(update=102, event_time=NOW_MS + 59000, tx_time=NOW_MS + 59000),
        NOW_MS + 59000,
    )
    first = manager.flush_quote_windows(NOW_MS + 60000)
    assert len(first) == 1
    manager.restore_completed_quote_windows(first)
    retried = manager.flush_quote_windows(NOW_MS + 60000)
    assert retried == first



def test_quote_window_flushed_too_late_is_marked_incomplete():
    manager = reconciled_book()
    for update, offset in ((100, 1000), (101, 30000), (102, 59000)):
        manager.ingest_payload(
            payload(update=update, event_time=NOW_MS + offset, tx_time=NOW_MS + offset),
            NOW_MS + offset,
        )
    windows = manager.flush_quote_windows(NOW_MS + 120000)
    assert len(windows) == 1
    assert not windows[0].complete
    assert windows[0].reason_code == "WINDOW_ENDED_WITH_GAP"
