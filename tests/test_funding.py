from decimal import Decimal
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from nbot.market import BinanceFundingAdapter, MarketDataError


def event(symbol, time, rate="0.001", mark="100", kind="Regular"):
    return {
        "symbol": symbol, "fundingTime": time, "fundingRate": rate,
        "markPrice": mark, "rateType": kind,
    }


class FundingTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get_json(self, path):
        self.calls.append(path)
        if not self.responses:
            return []
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_fetches_ordered_regular_and_special_funding_events():
    transport = FundingTransport([[
        event("BTCUSDT", 2000, "0.001", "100", "Regular"),
        event("BTCUSDT", 3000, "-0.002", "101", "Special"),
    ]])
    result = BinanceFundingAdapter(transport, max_retries=0).fetch_history("BTCUSDT", 1000, 3000)
    assert [item.funding_time_ms for item in result.events] == [2000, 3000]
    assert result.events[1].rate_type == "Special"
    assert result.coverage_start_ms == 1000
    assert result.coverage_end_ms == 3000
    assert len(result.source_digest) == 64
    query = parse_qs(urlparse(transport.calls[0]).query)
    assert query["limit"] == ["200"]


def test_funding_history_paginates_without_duplicate_boundary_events():
    first = [event("BTCUSDT", 1000 + index) for index in range(200)]
    second = [event("BTCUSDT", 1200), event("BTCUSDT", 1201)]
    transport = FundingTransport([first, second])
    result = BinanceFundingAdapter(transport, max_retries=0).fetch_history("BTCUSDT", 1000, 1300)
    assert len(result.events) == 202
    assert len(transport.calls) == 2
    next_query = parse_qs(urlparse(transport.calls[1]).query)
    assert next_query["startTime"] == ["1200"]


def test_empty_funding_history_is_a_valid_complete_coverage_result():
    result = BinanceFundingAdapter(FundingTransport([[]]), max_retries=0).fetch_history("BTCUSDT", 1000, 2000)
    assert result.events == ()
    assert result.coverage_start_ms == 1000
    assert result.coverage_end_ms == 2000


@pytest.mark.parametrize("bad_row", [
    {"symbol": "ETHUSDT", "fundingTime": 2000, "fundingRate": "0.1", "markPrice": "100", "rateType": "Regular"},
    {"symbol": "BTCUSDT", "fundingTime": 4000, "fundingRate": "0.1", "markPrice": "100", "rateType": "Regular"},
    {"symbol": "BTCUSDT", "fundingTime": 2000, "fundingRate": "NaN", "markPrice": "100", "rateType": "Regular"},
    {"symbol": "BTCUSDT", "fundingTime": 2000, "fundingRate": "0.1", "markPrice": "0", "rateType": "Regular"},
    {"symbol": "BTCUSDT", "fundingTime": 2000, "fundingRate": "0.1", "markPrice": "100", "rateType": "Unknown"},
])
def test_malformed_or_out_of_range_funding_rows_fail_closed(bad_row):
    with pytest.raises(MarketDataError):
        BinanceFundingAdapter(FundingTransport([[bad_row]]), max_retries=0).fetch_history("BTCUSDT", 1000, 3000)


def test_duplicate_funding_timestamp_fails_closed():
    rows = [event("BTCUSDT", 2000), event("BTCUSDT", 2000)]
    with pytest.raises(MarketDataError, match="duplicate"):
        BinanceFundingAdapter(FundingTransport([rows]), max_retries=0).fetch_history("BTCUSDT", 1000, 3000)


def test_rate_limit_is_not_retried():
    error = HTTPError("https://fapi.binance.com/fapi/v1/fundingRate", 429, "rate limited", {}, None)
    transport = FundingTransport([error])
    with pytest.raises(MarketDataError, match="HTTP 429"):
        BinanceFundingAdapter(transport, max_retries=3, sleep_fn=lambda _: None).fetch_history("BTCUSDT", 1000, 3000)
    assert len(transport.calls) == 1


@pytest.mark.parametrize("start,end", [(-1, 2), (3, 2), (True, 2)])
def test_invalid_funding_query_interval_is_rejected(start, end):
    with pytest.raises(MarketDataError):
        BinanceFundingAdapter(FundingTransport([])).fetch_history("BTCUSDT", start, end)
