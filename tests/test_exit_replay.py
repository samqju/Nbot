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
