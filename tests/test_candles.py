from datetime import datetime, timezone

import pytest

from nbot.config import MarketConfig
from nbot.market import BinancePublicMarketAdapter, DataStatus


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
INTERVAL_MS = 60_000


def row(open_time, high="101", low="99", close="100.5"):
    return [
        open_time, "100", high, low, close, "1000",
        open_time + INTERVAL_MS - 1, "100000", 10, "500", "50000", "0",
    ]


class KlineTransport:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get_json(self, path):
        self.calls.append(path)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def adapter(response):
    transport = KlineTransport(response)
    config = MarketConfig(candle_intervals=("1m",), full_structure_intervals=(), deep_structure_intervals=(), candle_history_limit=10, max_retries=0)
    return BinancePublicMarketAdapter(
        config, transport=transport, now_fn=lambda: NOW, sleep_fn=lambda _: None,
    ), transport


def complete_rows():
    return [
        row(NOW_MS - 3 * INTERVAL_MS),
        row(NOW_MS - 2 * INTERVAL_MS),
        row(NOW_MS - INTERVAL_MS),
        row(NOW_MS),  # Current, still-forming candle.
    ]


def test_completed_candle_fetch_excludes_current_forming_candle():
    client, transport = adapter(complete_rows())
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.COMPLETE
    assert len(result.candles) == 3
    assert result.forming_candle_count == 1
    assert all(item.close_time_ms < NOW_MS for item in result.candles)
    assert "limit=10" in transport.calls[0]


def test_missing_interval_is_reported_as_gap_not_filled():
    rows = [row(NOW_MS - 3 * INTERVAL_MS), row(NOW_MS - INTERVAL_MS), row(NOW_MS)]
    client, _ = adapter(rows)
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.GAP
    assert result.error == "KLINE_INTERVAL_GAP"
    assert len(result.candles) == 2


def test_out_of_order_and_duplicate_candles_are_invalid():
    rows = complete_rows()[:3]
    client, _ = adapter(list(reversed(rows)))
    assert client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS).status == DataStatus.INVALID
    client, _ = adapter([rows[0], rows[0]])
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.INVALID
    assert result.error == "KLINE_ORDER_OR_DUPLICATE"


@pytest.mark.parametrize("bad", [
    row(NOW_MS - INTERVAL_MS, high="98"),
    row(NOW_MS - INTERVAL_MS, low="102"),
    row(NOW_MS - INTERVAL_MS, close="-1"),
])
def test_invalid_ohlc_values_are_not_accepted(bad):
    client, _ = adapter([bad])
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.INVALID


def test_no_completed_candles_is_unavailable_not_a_zero_price_label():
    client, _ = adapter([row(NOW_MS)])
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.UNAVAILABLE
    assert result.candles == ()


def test_public_endpoint_failure_is_recorded_as_unavailable():
    client, _ = adapter(OSError("network unavailable"))
    result = client.fetch_completed_klines("BTCUSDT", "1m", NOW_MS)
    assert result.status == DataStatus.UNAVAILABLE
    assert result.error


def test_unconfigured_candle_interval_is_rejected():
    client, _ = adapter(complete_rows())
    with pytest.raises(Exception, match="not enabled"):
        client.fetch_completed_klines("BTCUSDT", "5m", NOW_MS)
