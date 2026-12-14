from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from nbot.config import DecisionConfig, MarketConfig
from nbot.context import ContextQuality, MarketContext, Regime, classify_market_context
from nbot.domain import DataStatus, DecisionStatus, Side
from nbot.decision import build_decision_cycle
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


def ticker(name, change, volume="100000"):
    return {
        "symbol": name, "lastPrice": "100.25", "highPrice": "105.00", "lowPrice": "95.00", "quoteVolume": volume,
        "priceChangePercent": change, "closeTime": NOW_MS - 1000,
    }


class FakeTransport:
    def __init__(self, exchange, tickers):
        self.exchange, self.tickers = exchange, tickers

    def get_json(self, path):
        return {
            "/fapi/v1/exchangeInfo": self.exchange,
            "/fapi/v1/ticker/24hr": self.tickers,
            "/fapi/v1/ticker/bookTicker": [book_ticker(row["symbol"]) for row in self.exchange["symbols"]],
            "/fapi/v1/time": {"serverTime": NOW_MS},
        }[path]


def make_snapshot(changes):
    names = list(changes)
    return BinancePublicMarketAdapter(
        MarketConfig(),
        transport=FakeTransport(
            {"symbols": [symbol(name) for name in names]},
            [ticker(name, value) for name, value in changes.items()],
        ),
        now_fn=lambda: NOW,
        sleep_fn=lambda _: None,
    ).capture_snapshot()


def make_context(snapshot):
    return classify_market_context(snapshot)


def test_each_symbol_gets_independent_long_and_short_decisions():
    snapshot = make_snapshot({"BTCUSDT": "2.0", "ETHUSDT": "-1.5"})
    result = build_decision_cycle(snapshot, make_context(snapshot), DecisionConfig())
    by_key = {(item.symbol, item.side): item for item in result.decisions}
    assert len(result.decisions) == 4
    assert by_key[("BTCUSDT", Side.LONG)].status == DecisionStatus.SELECTED
    assert by_key[("BTCUSDT", Side.SHORT)].status == DecisionStatus.REJECTED
    assert by_key[("ETHUSDT", Side.SHORT)].status == DecisionStatus.SELECTED
    assert by_key[("ETHUSDT", Side.LONG)].status == DecisionStatus.REJECTED


def test_shortlist_has_no_duplicate_symbols_and_never_exceeds_twenty():
    changes = {"BTCUSDT": "5"} | {f"ALT{i}USDT": str(i + 1) for i in range(25)}
    snapshot = make_snapshot(changes)
    result = build_decision_cycle(snapshot, make_context(snapshot), DecisionConfig())
    assert len(result.shortlist) == 20
    assert len({item.symbol for item in result.shortlist}) == 20
    assert result.selected_count == 20
    assert result.rejected_count == 2 * len(changes) - 20


def test_tie_breaking_is_deterministic_by_symbol():
    snapshot = make_snapshot({"BTCUSDT": "1", "ADAUSDT": "1", "ETHUSDT": "1"})
    result = build_decision_cycle(snapshot, make_context(snapshot), DecisionConfig(max_shortlist_symbols=2))
    assert [item.symbol for item in result.shortlist] == ["ADAUSDT", "BTCUSDT"]


def test_low_quote_volume_rejects_both_sides():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "-2"})
    low = replace(
        snapshot,
        observations=tuple(
            replace(item, ticker=replace(item.ticker, quote_volume=Decimal("10")))
            if item.symbol == "ETHUSDT" else item
            for item in snapshot.observations
        ),
    )
    result = build_decision_cycle(low, make_context(low), DecisionConfig(minimum_quote_volume_usdt=Decimal("100")))
    eth = [item for item in result.decisions if item.symbol == "ETHUSDT"]
    assert len(eth) == 2
    assert all(item.status == DecisionStatus.REJECTED for item in eth)
    assert all(item.reason_codes == ("BELOW_MINIMUM_QUOTE_VOLUME",) for item in eth)


def test_partial_coverage_above_threshold_does_not_block_fresh_symbols():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "-2"})
    partial = replace(snapshot, coverage=replace(snapshot.coverage, status=CoverageStatus.PARTIAL))
    result = build_decision_cycle(partial, make_context(partial), DecisionConfig())
    assert len(result.shortlist) == 2
    assert result.unscorable_count == 0
    assert any(item.status == DecisionStatus.SELECTED for item in result.decisions)


def test_context_from_another_snapshot_is_rejected():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "-2"})
    other = make_snapshot({"BTCUSDT": "3", "ETHUSDT": "-1"})
    context = make_context(other)
    result = build_decision_cycle(snapshot, context, DecisionConfig())
    assert result.shortlist == ()
    assert result.unscorable_count == 4
    assert all(item.reason_codes == ("CONTEXT_UNAVAILABLE_OR_MISMATCHED",) for item in result.decisions)


def test_zero_change_rejects_both_sides_without_fabricating_direction():
    snapshot = make_snapshot({"BTCUSDT": "0", "ETHUSDT": "0"})
    result = build_decision_cycle(snapshot, make_context(snapshot), DecisionConfig())
    assert len(result.decisions) == 4
    assert all(item.status == DecisionStatus.REJECTED for item in result.decisions)
    assert all(item.reason_codes == ("NO_DIRECTIONAL_CHANGE",) for item in result.decisions)


def test_zero_shortlist_limit_selects_nothing():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "-2"})
    result = build_decision_cycle(snapshot, make_context(snapshot), DecisionConfig(max_shortlist_symbols=0))
    assert result.shortlist == ()
    assert result.selected_count == 0
    assert result.rejected_count == 4
    assert sum("SHORTLIST_LIMIT" in item.reason_codes for item in result.decisions) == 2


def test_decision_ids_repeat_for_identical_inputs_and_change_with_policy_version():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "1"})
    context = make_context(snapshot)
    first = build_decision_cycle(snapshot, context, DecisionConfig())
    second = build_decision_cycle(snapshot, context, DecisionConfig())
    changed = build_decision_cycle(
        snapshot, context, DecisionConfig(scoring_policy_version="baseline-v2")
    )
    assert [item.decision_id for item in first.decisions] == [item.decision_id for item in second.decisions]
    assert first.decisions[0].decision_id != changed.decisions[0].decision_id


def test_usable_partial_context_does_not_block_fresh_symbols():
    snapshot = make_snapshot({"BTCUSDT": "2", "ETHUSDT": "1"})
    context = make_context(snapshot)
    partial = replace(context, quality=ContextQuality.PARTIAL)
    result = build_decision_cycle(snapshot, partial, DecisionConfig())
    assert len(result.shortlist) == 2
    assert result.unscorable_count == 0


def test_stale_symbol_stays_unscorable_when_75_percent_market_coverage_passes():
    snapshot = make_snapshot({
        "BTCUSDT": "2", "ETHUSDT": "-2", "XRPUSDT": "1.5", "SOLUSDT": "-1.0",
    })
    observations = tuple(
        replace(item, status=DataStatus.STALE, reason_code="BOOK_QUOTE_STALE")
        if item.symbol == "SOLUSDT" else item
        for item in snapshot.observations
    )
    partial = replace(
        snapshot,
        observations=observations,
        coverage=replace(
            snapshot.coverage, status=CoverageStatus.PARTIAL, valid_count=3
        ),
    )
    result = build_decision_cycle(partial, make_context(partial), DecisionConfig())
    stale = [item for item in result.decisions if item.symbol == "SOLUSDT"]
    fresh = [item for item in result.decisions if item.symbol != "SOLUSDT"]
    assert len(stale) == 2
    assert all(item.status == DecisionStatus.UNSCORABLE for item in stale)
    assert all(item.reason_codes == ("MARKET_DATA_STALE",) for item in stale)
    assert len(fresh) == 6
    assert all(item.status != DecisionStatus.UNSCORABLE for item in fresh)
