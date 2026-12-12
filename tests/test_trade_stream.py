from datetime import datetime, timezone

from nbot.market import (
    AggregateTradeEvent, AggregateTradeHistorySnapshot, AggregateTradeTracker,
    DataStatus, MarketStreamStatus,
)


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def trade(agg_id, time_ms, price="100", quantity="0.5", maker=False, receive=None):
    return AggregateTradeEvent(
        symbol="BTCUSDT", aggregate_trade_id=agg_id,
        first_trade_id=agg_id * 10, last_trade_id=agg_id * 10,
        price=__import__("decimal").Decimal(price),
        quantity=__import__("decimal").Decimal(quantity),
        trade_time_ms=time_ms, event_time_ms=time_ms,
        receive_time_ms=receive if receive is not None else time_ms,
        buyer_is_maker=maker,
    )


def history(events, as_of=NOW_MS, from_id=None, status=DataStatus.COMPLETE):
    return AggregateTradeHistorySnapshot(
        symbol="BTCUSDT", as_of_ms=as_of, start_time_ms=NOW_MS - 60000 if from_id is None else None,
        from_id=from_id, received_at=NOW, status=status, events=tuple(events),
        source_digest="a" * 64,
    )


def tracker():
    manager = AggregateTradeTracker(20, 30000)
    manager.set_active_symbols(["BTCUSDT"])
    assert manager.reconcile(history([trade(100, NOW_MS - 2000), trade(101, NOW_MS - 1000)]))
    return manager


def test_trade_stream_accepts_next_sequence_after_rest_baseline():
    manager = tracker()
    state = manager.ingest(trade(102, NOW_MS + 1000), NOW_MS + 1000)
    assert state.status == MarketStreamStatus.LIVE
    assert state.last_aggregate_trade_id == 102
    assert manager.ready


def test_exact_duplicate_trade_is_counted_without_breaking_stream():
    manager = tracker()
    manager.ingest(trade(102, NOW_MS + 1000), NOW_MS + 1000)
    state = manager.ingest(trade(102, NOW_MS + 1000), NOW_MS + 1000)
    assert state.status == MarketStreamStatus.LIVE
    assert state.duplicate_count == 1


def test_conflicting_duplicate_and_out_of_order_trade_are_rejected():
    manager = tracker()
    manager.ingest(trade(102, NOW_MS + 1000), NOW_MS + 1000)
    conflict = manager.ingest(trade(102, NOW_MS + 1000, price="101"), NOW_MS + 1000)
    assert conflict.status == MarketStreamStatus.OUT_OF_ORDER


def test_trade_sequence_gap_requires_rest_backfill():
    manager = tracker()
    state = manager.ingest(trade(104, NOW_MS + 1000), NOW_MS + 1000)
    assert state.status == MarketStreamStatus.GAP


def test_trade_event_stale_or_time_regression_fails_closed():
    manager = tracker()
    stale = manager.ingest(trade(102, NOW_MS - 60000), NOW_MS + 1000)
    assert stale.status == MarketStreamStatus.STALE


def test_disconnect_preserves_cursor_and_rest_backfill_reconciles_missing_trades():
    manager = tracker()
    manager.mark_disconnected()
    assert manager.recovery_from_id("BTCUSDT") == 102
    assert not manager.ready
    assert manager.reconcile(history(
        [trade(102, NOW_MS + 1000), trade(103, NOW_MS + 2000)],
        as_of=NOW_MS + 2000, from_id=102,
    ))
    assert manager.recovery_from_id("BTCUSDT") == 104
    state = manager.ingest(trade(104, NOW_MS + 3000), NOW_MS + 3000)
    assert state.status == MarketStreamStatus.LIVE


def test_incomplete_rest_backfill_does_not_mark_symbol_healthy():
    manager = tracker()
    manager.mark_disconnected()
    assert not manager.reconcile(history(
        [], from_id=102, status=DataStatus.GAP,
    ))
    assert manager.states[0].status == MarketStreamStatus.GAP
