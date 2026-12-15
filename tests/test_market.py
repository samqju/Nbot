from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from nbot.config import MarketConfig
from nbot.domain import DataStatus
from nbot.market import BinanceBookTickerStreamClient, BinancePublicMarketAdapter, CoverageStatus, MarketDataError


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def symbol(name, **overrides):
    row = {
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
    row.update(overrides)
    return row


def book_ticker(name, **overrides):
    row = {
        "symbol": name, "bidPrice": "100.20", "bidQty": "10",
        "askPrice": "100.30", "askQty": "10", "time": NOW_MS - 1000,
    }
    row.update(overrides)
    return row


def ticker(name, **overrides):
    row = {
        "symbol": name, "lastPrice": "100.25", "highPrice": "105.00", "lowPrice": "95.00", "quoteVolume": "123456.78",
        "priceChangePercent": "1.25", "closeTime": NOW_MS - 1000,
    }
    row.update(overrides)
    return row


class FakeTransport:
    def __init__(self, exchange=None, tickers=None, server_time=None, errors=None, book_tickers=None):
        self.exchange = exchange if exchange is not None else {"symbols": [symbol("BTCUSDT"), symbol("ETHUSDT")]}
        self.tickers = tickers if tickers is not None else [ticker("BTCUSDT"), ticker("ETHUSDT")]
        exchange_symbols = self.exchange.get("symbols", []) if isinstance(self.exchange, dict) else []
        self.book_tickers = book_tickers if book_tickers is not None else [
            book_ticker(row["symbol"]) for row in exchange_symbols
            if isinstance(row, dict) and isinstance(row.get("symbol"), str)
        ]
        self.server_time = server_time if server_time is not None else {"serverTime": NOW_MS}
        self.errors = errors or {}
        self.calls = []

    def get_json(self, path):
        self.calls.append(path)
        if path in self.errors:
            error = self.errors[path]
            if isinstance(error, list):
                next_error = error.pop(0)
                if not error:
                    del self.errors[path]
                raise next_error
            raise error
        return {
            "/fapi/v1/exchangeInfo": self.exchange,
            "/fapi/v1/ticker/24hr": self.tickers,
            "/fapi/v1/ticker/bookTicker": self.book_tickers,
            "/fapi/v1/time": self.server_time,
        }[path]


def adapter(fake, **config_overrides):
    return BinancePublicMarketAdapter(
        MarketConfig(**config_overrides),
        transport=fake,
        now_fn=lambda: NOW,
        sleep_fn=lambda _: None,
    )


def test_complete_snapshot_accounts_for_full_eligible_universe():
    fake = FakeTransport(exchange={"symbols": [
        symbol("BTCUSDT"), symbol("ETHUSDT"),
        symbol("BTCUSD", quoteAsset="USD", marginAsset="BTC"),
        symbol("ETHUSDT_260101", contractType="CURRENT_QUARTER"),
        symbol("XRPUSDT", status="BREAK"),
    ]}, tickers=[ticker("BTCUSDT"), ticker("ETHUSDT")])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.COMPLETE
    assert snapshot.coverage.expected_count == 2
    assert snapshot.coverage.received_count == 2
    assert snapshot.coverage.valid_count == 2
    assert [x.symbol for x in snapshot.eligible_symbols] == ["BTCUSDT", "ETHUSDT"]
    assert {x.reason_code for x in snapshot.excluded_symbols} == {
        "WRONG_QUOTE_ASSET", "NOT_PERPETUAL", "NOT_TRADING"
    }


def test_shortlist_is_not_used_as_universe_coverage():
    names = [f"COIN{i}USDT" for i in range(27)]
    fake = FakeTransport(
        exchange={"symbols": [symbol(name) for name in names]},
        tickers=[ticker(name) for name in names],
    )
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.COMPLETE
    assert snapshot.coverage.expected_count == 27
    assert len(snapshot.observations) == 27


def test_missing_symbol_makes_snapshot_partial_not_complete():
    fake = FakeTransport(tickers=[ticker("BTCUSDT")])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.missing_symbols == ("ETHUSDT",)
    assert snapshot.observations[1].status == DataStatus.UNAVAILABLE


def test_old_24h_ticker_close_time_does_not_mark_fresh_book_quote_stale():
    fake = FakeTransport(tickers=[
        ticker("BTCUSDT", closeTime=NOW_MS - 60000),
        ticker("ETHUSDT"),
    ])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.COMPLETE
    assert snapshot.coverage.valid_count == 2
    assert snapshot.observations[0].status == DataStatus.COMPLETE


def test_duplicate_ticker_symbol_is_invalid():
    fake = FakeTransport(tickers=[ticker("BTCUSDT"), ticker("BTCUSDT"), ticker("ETHUSDT")])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.duplicate_symbols == ("BTCUSDT",)
    assert snapshot.observations[0].status == DataStatus.INVALID


def test_unexpected_and_malformed_ticker_rows_are_reported():
    fake = FakeTransport(tickers=[
        ticker("BTCUSDT"), ticker("ETHUSDT"), ticker("OTHERUSDT"), {"lastPrice": "2"},
    ])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.unexpected_symbols == ("OTHERUSDT",)
    assert snapshot.coverage.invalid_ticker_rows == 1


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1", "0"])
def test_invalid_last_price_is_unscorable(bad):
    fake = FakeTransport(tickers=[ticker("BTCUSDT", lastPrice=bad), ticker("ETHUSDT")])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.observations[0].status == DataStatus.INVALID


def test_invalid_exchange_metadata_fails_closed():
    fake = FakeTransport(exchange={"symbols": "not-an-array"})
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED
    assert snapshot.error


def test_transport_failure_produces_failed_snapshot_and_no_false_coverage():
    fake = FakeTransport(errors={"/fapi/v1/ticker/24hr": [OSError("offline")]})
    snapshot = adapter(fake, max_retries=0).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED
    assert snapshot.coverage.expected_count == 2
    assert snapshot.coverage.valid_count == 0
    assert snapshot.error


def test_retry_is_bounded_and_retries_transient_transport_errors():
    fake = FakeTransport(errors={"/fapi/v1/time": [OSError("temporary")]})
    snapshot = adapter(fake, max_retries=1).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.COMPLETE
    assert fake.calls.count("/fapi/v1/time") == 2


def test_duplicate_exchange_metadata_is_a_failed_snapshot():
    fake = FakeTransport(exchange={"symbols": [symbol("BTCUSDT"), symbol("BTCUSDT")]})
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED
    assert "duplicate symbol" in snapshot.error


def test_no_eligible_symbols_is_failed_not_empty_complete():
    fake = FakeTransport(exchange={"symbols": [symbol("BTCUSD", quoteAsset="USD", marginAsset="BTC")]}, tickers=[])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED


def test_snapshot_id_and_source_digest_are_deterministic_for_same_inputs():
    first = adapter(FakeTransport()).capture_snapshot()
    second = adapter(FakeTransport()).capture_snapshot()
    assert first.snapshot_id == second.snapshot_id
    assert first.source_digest == second.source_digest


def test_adapter_calls_only_public_market_data_get_endpoints():
    fake = FakeTransport()
    adapter(fake).capture_snapshot()
    assert fake.calls == [
        "/fapi/v1/exchangeInfo", "/fapi/v1/ticker/24hr",
        "/fapi/v1/ticker/bookTicker", "/fapi/v1/time",
    ]


def test_negative_quote_volume_is_invalid():
    fake = FakeTransport(tickers=[
        ticker("BTCUSDT", quoteVolume="-1"), ticker("ETHUSDT"),
    ])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.observations[0].status == DataStatus.INVALID


def test_missing_required_exchange_metadata_fails_closed():
    malformed = symbol("BTCUSDT")
    malformed.pop("status")
    fake = FakeTransport(exchange={"symbols": [malformed]})
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED
    assert "status" in snapshot.error


def test_market_snapshot_contains_exchange_precision_and_side_correct_quote():
    snapshot = adapter(FakeTransport()).capture_snapshot()
    btc = next(item for item in snapshot.observations if item.symbol == "BTCUSDT")
    rules = next(item for item in snapshot.eligible_symbols if item.symbol == "BTCUSDT")
    assert btc.quote.bid_price == Decimal("100.20")
    assert btc.quote.ask_price == Decimal("100.30")
    assert rules.price_tick_size == Decimal("0.01")
    assert rules.market_quantity_step_size == Decimal("0.001")
    assert rules.market_minimum_quantity == Decimal("0.001")


def test_missing_book_quote_makes_coverage_partial():
    fake = FakeTransport(book_tickers=[book_ticker("BTCUSDT")])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.missing_quote_symbols == ("ETHUSDT",)
    assert snapshot.observations[1].status == DataStatus.UNAVAILABLE


def test_stale_book_quote_is_not_valid_execution_evidence():
    fake = FakeTransport(book_tickers=[
        book_ticker("BTCUSDT", time=NOW_MS - 60000), book_ticker("ETHUSDT"),
    ])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.stale_quote_count == 1
    assert snapshot.observations[0].status == DataStatus.STALE


def test_crossed_book_quote_is_invalid():
    fake = FakeTransport(book_tickers=[
        book_ticker("BTCUSDT", bidPrice="101", askPrice="100"), book_ticker("ETHUSDT"),
    ])
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.PARTIAL
    assert snapshot.coverage.invalid_quote_count == 1
    assert snapshot.observations[0].status == DataStatus.INVALID


def test_missing_exchange_precision_filters_fail_closed():
    malformed = symbol("BTCUSDT")
    malformed["filters"] = []
    fake = FakeTransport(exchange={"symbols": [malformed]})
    snapshot = adapter(fake).capture_snapshot()
    assert snapshot.coverage.status == CoverageStatus.FAILED
    assert "precision filters" in snapshot.error



def test_public_transport_rejects_account_and_order_endpoints_before_network_access():
    from nbot.market import MarketDataError, UrllibJsonTransport

    transport = UrllibJsonTransport(timeout_seconds=1)
    for path in (
        "/fapi/v1/order",
        "/fapi/v1/openOrders",
        "/fapi/v1/account",
        "/fapi/v1/leverage",
        "/fapi/v1/positionRisk",
        "/fapi/v1/unknownPublicLookingEndpoint",
    ):
        with pytest.raises(MarketDataError, match="allowlist"):
            transport.get_json(path)


def test_public_transport_allows_candles_and_aggregate_trade_backfill(monkeypatch):
    from nbot.market import UrllibJsonTransport

    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"[]"

    def fake_urlopen(request, timeout):
        seen.append((request.full_url, request.get_method(), timeout))
        return Response()

    monkeypatch.setattr("nbot.market.urlopen", fake_urlopen)
    transport = UrllibJsonTransport(7)
    assert transport.get_json("/fapi/v1/klines?symbol=BTCUSDT&interval=1h&limit=100") == []
    assert transport.get_json("/fapi/v1/aggTrades?symbol=BTCUSDT&limit=1000") == []
    assert all(method == "GET" and timeout == 7 for _, method, timeout in seen)
    assert len(seen) == 2


def test_public_transport_still_rejects_private_order_endpoints():
    from nbot.market import UrllibJsonTransport

    transport = UrllibJsonTransport(7)
    with pytest.raises(MarketDataError, match="allowlist"):
        transport.get_json("/fapi/v1/order?symbol=BTCUSDT")


def test_ticker_24h_range_is_parsed_and_validated():
    market = adapter(FakeTransport(tickers=[ticker("BTCUSDT")]))
    snapshot = market.capture_snapshot()
    observation = next(item for item in snapshot.observations if item.symbol == "BTCUSDT")
    assert observation.ticker.high_price == Decimal("105.00")
    assert observation.ticker.low_price == Decimal("95.00")


def test_inconsistent_ticker_24h_range_is_invalid():
    row = ticker("BTCUSDT", highPrice="99", lowPrice="101")
    market = adapter(FakeTransport(tickers=[row]))
    snapshot = market.capture_snapshot()
    observation = next(item for item in snapshot.observations if item.symbol == "BTCUSDT")
    assert observation.status.value == "INVALID"
    assert "24h high/low range is inconsistent" in observation.reason_code


def test_bulk_position_book_quotes_return_only_requested_symbols_with_server_time():
    fake = FakeTransport()
    quotes = adapter(fake).fetch_book_quotes(("BTCUSDT", "ETHUSDT"))
    assert set(quotes) == {"BTCUSDT", "ETHUSDT"}
    assert quotes["BTCUSDT"].bid_price == Decimal("100.20")
    assert quotes["ETHUSDT"].ask_price == Decimal("100.30")
    assert all(quote.time_ms == NOW_MS for quote in quotes.values())
    assert fake.calls == ["/fapi/v1/time", "/fapi/v1/ticker/bookTicker"]


def test_bulk_position_book_quotes_fail_closed_when_an_open_symbol_is_missing():
    fake = FakeTransport(book_tickers=[book_ticker("BTCUSDT")])
    with pytest.raises(MarketDataError, match="omitted open positions"):
        adapter(fake).fetch_book_quotes(("BTCUSDT", "ETHUSDT"))


@pytest.mark.parametrize("symbols", [(), ("BTCUSDT", "BTCUSDT"), ("bad-symbol",), tuple(f"X{i}USDT" for i in range(21))])
def test_bulk_position_book_quotes_reject_invalid_symbol_sets(symbols):
    with pytest.raises(MarketDataError):
        adapter(FakeTransport()).fetch_book_quotes(symbols)


def test_position_stream_url_subscribes_to_book_ticker_only():
    client = BinanceBookTickerStreamClient(
        connector=lambda *_args, **_kwargs: None,
        stream_types=("bookTicker",),
    )
    assert client._stream_url(("BTCUSDT", "ETHUSDT"), client._stream_types) == (
        "wss://fstream.binance.com/public/stream?"
        "streams=btcusdt@bookTicker/ethusdt@bookTicker"
    )


def test_stream_client_rejects_unknown_or_empty_stream_types():
    with pytest.raises(ValueError, match="stream_types"):
        BinanceBookTickerStreamClient(stream_types=())
    with pytest.raises(ValueError, match="stream_types"):
        BinanceBookTickerStreamClient(stream_types=("bookTicker", "unknown"))
