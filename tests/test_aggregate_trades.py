from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from nbot.config import MarketConfig
from nbot.market import BinancePublicMarketAdapter, DataStatus


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def row(agg_id, time_ms, price="100", maker=False):
    return {
        "a": agg_id, "p": price, "q": "0.5",
        "f": agg_id * 10, "l": agg_id * 10,
        "T": time_ms, "m": maker,
    }


class QueueTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get_json(self, path):
        self.calls.append(path)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def adapter(responses):
    transport = QueueTransport(responses)
    client = BinancePublicMarketAdapter(
        MarketConfig(max_retries=0), transport=transport,
        now_fn=lambda: NOW, sleep_fn=lambda _: None,
    )
    return client, transport


def test_aggregate_trade_history_uses_short_time_window_and_validates_sequence():
    client, transport = adapter([[row(100, NOW_MS - 2000), row(101, NOW_MS - 1000, "100.1", True)]])
    result = client.fetch_aggregate_trades(
        "BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 5000, limit=10
    )
    assert result.status == DataStatus.COMPLETE
    assert [item.aggregate_trade_id for item in result.events] == [100, 101]
    assert result.events[1].buyer_is_maker is True
    query = parse_qs(urlparse(transport.calls[0]).query)
    assert query["startTime"] == [str(NOW_MS - 5000)]
    assert query["endTime"] == [str(NOW_MS)]
    assert "fromId" not in query


def test_aggregate_trade_history_paginates_by_id_without_mixing_time_parameters():
    first = [row(100, NOW_MS - 3000), row(101, NOW_MS - 2000)]
    second = [row(102, NOW_MS - 1000), row(103, NOW_MS)]
    client, transport = adapter([first, second])
    result = client.fetch_aggregate_trades(
        "BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 5000, limit=2
    )
    assert result.status == DataStatus.COMPLETE
    assert len(result.events) == 4
    assert len(transport.calls) == 2
    first_query = parse_qs(urlparse(transport.calls[0]).query)
    second_query = parse_qs(urlparse(transport.calls[1]).query)
    assert "startTime" in first_query and "endTime" in first_query
    assert second_query["fromId"] == ["102"]
    assert "startTime" not in second_query and "endTime" not in second_query


def test_aggregate_trade_recovery_uses_from_id_only():
    client, transport = adapter([[row(102, NOW_MS - 1000)]])
    result = client.fetch_aggregate_trades("BTCUSDT", NOW_MS, from_id=102, limit=10)
    assert result.status == DataStatus.COMPLETE
    query = parse_qs(urlparse(transport.calls[0]).query)
    assert query["fromId"] == ["102"]
    assert "startTime" not in query and "endTime" not in query


def test_aggregate_trade_id_gap_is_not_reported_as_complete():
    client, _ = adapter([[row(100, NOW_MS - 2000), row(102, NOW_MS - 1000)]])
    result = client.fetch_aggregate_trades("BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 5000)
    assert result.status == DataStatus.GAP
    assert result.error == "AGG_TRADE_ID_GAP"


@pytest.mark.parametrize("bad_row", [
    {"a": 1, "p": "0", "q": "1", "f": 1, "l": 1, "T": NOW_MS - 1, "m": False},
    {"a": 1, "p": "100", "q": "1", "f": 2, "l": 1, "T": NOW_MS - 1, "m": False},
    {"a": 1, "p": "100", "q": "1", "f": 1, "l": 1, "T": NOW_MS + 1000, "m": "false"},
])
def test_malformed_aggregate_trade_rows_are_invalid(bad_row):
    client, _ = adapter([[bad_row]])
    result = client.fetch_aggregate_trades("BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 5000)
    assert result.status == DataStatus.INVALID


def test_aggregate_trade_time_query_must_be_shorter_than_one_hour():
    client, _ = adapter([[]])
    with pytest.raises(Exception, match="shorter than one hour"):
        client.fetch_aggregate_trades(
            "BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 3_600_000
        )


def test_aggregate_trade_endpoint_failure_is_unavailable():
    client, _ = adapter([OSError("offline")])
    result = client.fetch_aggregate_trades("BTCUSDT", NOW_MS, start_time_ms=NOW_MS - 5000)
    assert result.status == DataStatus.UNAVAILABLE
