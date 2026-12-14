from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from nbot.context import (
    ContextPolicy, ContextQuality, Regime, classify_market_context,
)
from nbot.config import MarketConfig
from nbot.market import BinancePublicMarketAdapter, CoverageStatus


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


def book_ticker(name):
    return {
        "symbol": name, "bidPrice": "100.20", "bidQty": "10",
        "askPrice": "100.30", "askQty": "10", "time": NOW_MS - 1000,
    }


def ticker(name, change):
    return {
        "symbol": name, "lastPrice": "100.25", "quoteVolume": "123456.78",
        "priceChangePercent": change, "closeTime": NOW_MS - 1000,
    }


class FakeTransport:
    def __init__(self, exchange, tickers):
        self.exchange = exchange
        self.tickers = tickers

    def get_json(self, path):
        return {
            "/fapi/v1/exchangeInfo": self.exchange,
            "/fapi/v1/ticker/24hr": self.tickers,
            "/fapi/v1/ticker/bookTicker": [book_ticker(row["symbol"]) for row in self.exchange["symbols"]],
            "/fapi/v1/time": {"serverTime": NOW_MS},
        }[path]


def adapter(fake):
    return BinancePublicMarketAdapter(
        MarketConfig(), transport=fake, now_fn=lambda: NOW,
        sleep_fn=lambda _: None,
    )


def make_snapshot(btc_change="1.5", changes=("2", "3", "0.5", "-0.2")):
    names = ["BTCUSDT"] + [f"ALT{i}USDT" for i in range(len(changes))]
    exchange = {"symbols": [symbol(name) for name in names]}
    tickers = [ticker("BTCUSDT", btc_change)]
    tickers.extend(ticker(name, value) for name, value in zip(names[1:], changes))
    return adapter(FakeTransport(exchange=exchange, tickers=tickers)).capture_snapshot()


def test_btc_and_broad_market_bullish_context_is_deterministic():
    snapshot = make_snapshot()
    context = classify_market_context(snapshot)
    assert context.quality == ContextQuality.COMPLETE
    assert context.btc_regime == Regime.BULLISH
    assert context.broad_market_regime == Regime.BULLISH
    assert context.positive_symbols == 3
    assert context.negative_symbols == 1
    assert context.breadth_fraction == Decimal("0.75")
    assert context.context_id == classify_market_context(snapshot).context_id


def test_btc_bearish_and_broad_market_bearish_are_independent():
    snapshot = make_snapshot("-2.0", ("-2", "-3", "-0.5", "0.2"))
    context = classify_market_context(snapshot)
    assert context.btc_regime == Regime.BEARISH
    assert context.broad_market_regime == Regime.BEARISH


def test_small_btc_change_is_sideways_and_balanced_breadth_is_sideways():
    snapshot = make_snapshot("0.4", ("2", "-2", "0", "0"))
    context = classify_market_context(snapshot)
    assert context.btc_regime == Regime.SIDEWAYS
    assert context.broad_market_regime == Regime.SIDEWAYS
    assert context.flat_symbols == 2


def test_partial_coverage_below_75_percent_makes_context_unscorable():
    snapshot = make_snapshot()
    partial = replace(
        snapshot,
        coverage=replace(
            snapshot.coverage, status=CoverageStatus.PARTIAL, valid_count=3
        ),
    )
    context = classify_market_context(partial)
    assert context.quality == ContextQuality.UNSCORABLE
    assert context.btc_regime == Regime.BULLISH
    assert context.broad_market_regime == Regime.NEUTRAL
    assert context.reason_codes == ("MARKET_COVERAGE_BELOW_MINIMUM",)


def test_partial_coverage_at_or_above_75_percent_uses_fresh_symbols():
    from nbot.domain import DataStatus

    snapshot = make_snapshot(changes=("2", "3", "-0.2"))
    observations = tuple(
        replace(item, status=DataStatus.STALE, reason_code="BOOK_QUOTE_STALE")
        if item.symbol == "ALT2USDT" else item
        for item in snapshot.observations
    )
    partial = replace(
        snapshot,
        observations=observations,
        coverage=replace(
            snapshot.coverage, status=CoverageStatus.PARTIAL, valid_count=3
        ),
    )
    context = classify_market_context(partial)
    assert context.quality == ContextQuality.COMPLETE
    assert context.btc_regime == Regime.BULLISH
    assert context.positive_symbols == 2
    assert context.negative_symbols == 0


def test_missing_btc_keeps_broad_market_context_partial():
    snapshot = make_snapshot()
    altered = replace(
        snapshot,
        observations=tuple(item for item in snapshot.observations if item.symbol != "BTCUSDT"),
    )
    context = classify_market_context(altered)
    assert context.quality == ContextQuality.UNSCORABLE
    assert context.btc_regime == Regime.NEUTRAL
    assert context.broad_market_regime == Regime.BULLISH
    assert "BTC_CONTEXT_UNAVAILABLE" in context.reason_codes


def test_empty_broad_market_sample_is_not_called_sideways():
    snapshot = make_snapshot(changes=())
    context = classify_market_context(snapshot)
    assert context.quality == ContextQuality.PARTIAL
    assert context.broad_market_regime == Regime.NEUTRAL
    assert "BROAD_MARKET_SAMPLE_UNAVAILABLE" in context.reason_codes


def test_policy_thresholds_are_validated_and_versioned():
    import pytest

    with pytest.raises(ValueError):
        ContextPolicy(btc_direction_threshold_pct=Decimal("0"))
    with pytest.raises(ValueError):
        ContextPolicy(broad_market_breadth_threshold=Decimal("0.5"))
    first = classify_market_context(make_snapshot(), ContextPolicy())
    second = classify_market_context(make_snapshot(), ContextPolicy(version="context-baseline-v2"))
    assert first.context_id != second.context_id
