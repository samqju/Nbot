"""Fail-closed preparation and conservative replay primitives for WSS quote windows.

This module is research-only. It never mutates PaperTrade or submits/closes orders.
It deliberately does not reconstruct tick order from one-minute OHLC summaries.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable


class QuoteReplayError(ValueError):
    """Quote evidence cannot support a defensible replay."""


@dataclass(frozen=True, slots=True)
class QuoteWindow:
    symbol: str
    stream_generation: int
    window_start_ms: int
    window_end_ms: int
    first_event_time_ms: int
    last_event_time_ms: int
    update_count: int
    bid_open: Decimal
    bid_high: Decimal
    bid_low: Decimal
    bid_close: Decimal
    ask_open: Decimal
    ask_high: Decimal
    ask_low: Decimal
    ask_close: Decimal
    minimum_bid_quantity: Decimal
    minimum_ask_quantity: Decimal
    complete: bool
    source_digest: str
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.symbol, str) or not self.symbol.strip()
            or not isinstance(self.source_digest, str) or not self.source_digest.strip()
        ):
            raise QuoteReplayError("symbol and source digest must be non-empty strings")
        ints = (self.stream_generation, self.window_start_ms, self.window_end_ms,
                self.first_event_time_ms, self.last_event_time_ms, self.update_count)
        if any(type(v) is not int or v < 0 for v in ints):
            raise QuoteReplayError("window integer fields must be non-negative integers")
        if self.window_end_ms - self.window_start_ms != 60_000:
            raise QuoteReplayError("quote window must cover exactly one minute")
        if not self.window_start_ms <= self.first_event_time_ms <= self.last_event_time_ms < self.window_end_ms:
            raise QuoteReplayError("event times fall outside the quote window")
        if self.update_count < 1:
            raise QuoteReplayError("quote window must contain at least one update")
        if type(self.complete) is not bool:
            raise QuoteReplayError("complete must be boolean")
        if self.reason_code is not None and (
            not isinstance(self.reason_code, str) or not self.reason_code.strip()
        ):
            raise QuoteReplayError("reason_code must be a non-empty string when supplied")
        for name in ("bid_open", "bid_high", "bid_low", "bid_close",
                     "ask_open", "ask_high", "ask_low", "ask_close",
                     "minimum_bid_quantity", "minimum_ask_quantity"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise QuoteReplayError(f"{name} must be a positive finite Decimal")
        if self.bid_low > min(self.bid_open, self.bid_close, self.bid_high) or self.bid_high < max(self.bid_open, self.bid_close, self.bid_low):
            raise QuoteReplayError("bid OHLC values are inconsistent")
        if self.ask_low > min(self.ask_open, self.ask_close, self.ask_high) or self.ask_high < max(self.ask_open, self.ask_close, self.ask_low):
            raise QuoteReplayError("ask OHLC values are inconsistent")
        if self.minimum_bid_quantity <= 0 or self.minimum_ask_quantity <= 0:
            raise QuoteReplayError("minimum displayed depth must be positive")
        if any(a >= b for a, b in ((self.bid_open, self.ask_open),
                                   (self.bid_high, self.ask_high),
                                   (self.bid_low, self.ask_low),
                                   (self.bid_close, self.ask_close))):
            raise QuoteReplayError("bid must remain below ask at each OHLC point")


@dataclass(frozen=True, slots=True)
class CoverageResult:
    eligible: bool
    reason_code: str
    windows_checked: int


def validate_quote_coverage(
    windows: Iterable[QuoteWindow],
    *,
    symbol: str,
    start_ms: int,
    end_ms: int,
    expected_generation: int | None = None,
    maximum_gap_ms: int = 0,
) -> CoverageResult:
    """Require complete, ordered, same-generation, contiguous one-minute windows."""
    if not symbol or type(start_ms) is not int or type(end_ms) is not int or end_ms <= start_ms:
        raise QuoteReplayError("invalid coverage request")
    if start_ms % 60_000 or end_ms % 60_000:
        raise QuoteReplayError("coverage boundaries must align to UTC minute boundaries")
    if type(maximum_gap_ms) is not int or maximum_gap_ms < 0:
        raise QuoteReplayError("maximum_gap_ms must be a non-negative integer")
    items = tuple(sorted(windows, key=lambda w: w.window_start_ms))
    if not items:
        return CoverageResult(False, "QUOTE_WINDOWS_MISSING", 0)
    if any(w.symbol != symbol for w in items):
        return CoverageResult(False, "QUOTE_WINDOW_SYMBOL_MISMATCH", len(items))
    if any(not w.complete for w in items):
        return CoverageResult(False, "QUOTE_WINDOW_INCOMPLETE", len(items))
    generations = {w.stream_generation for w in items}
    if len(generations) != 1 or (expected_generation is not None and generations != {expected_generation}):
        return CoverageResult(False, "QUOTE_STREAM_GENERATION_CHANGED", len(items))
    expected_starts = list(range(start_ms, end_ms, 60_000))
    actual_starts = [w.window_start_ms for w in items]
    if actual_starts != expected_starts:
        return CoverageResult(False, "QUOTE_WINDOW_GAP_OR_DUPLICATE", len(items))
    for left, right in zip(items, items[1:]):
        if right.window_start_ms - left.window_end_ms > maximum_gap_ms:
            return CoverageResult(False, "QUOTE_WINDOW_DISCONTINUITY", len(items))
    return CoverageResult(True, "COMPLETE", len(items))


@dataclass(frozen=True, slots=True)
class IntraminuteDecision:
    stop_touched: bool
    favorable_threshold_touched: bool
    conservative_result: str


def resolve_intraminute_ambiguity(
    *,
    stop_price: Decimal,
    favorable_price: Decimal,
    side: str,
    bid_high: Decimal,
    bid_low: Decimal,
    ask_high: Decimal,
    ask_low: Decimal,
) -> IntraminuteDecision:
    """Resolve OHLC ambiguity pessimistically; a stop wins if both barriers touched."""
    values = (stop_price, favorable_price, bid_high, bid_low, ask_high, ask_low)
    if any(not isinstance(v, Decimal) or not v.is_finite() or v <= 0 for v in values):
        raise QuoteReplayError("barrier and OHLC prices must be positive finite Decimals")
    if side == "LONG":
        stop = bid_low <= stop_price
        favorable = bid_high >= favorable_price
    elif side == "SHORT":
        stop = ask_high >= stop_price
        favorable = ask_low <= favorable_price
    else:
        raise QuoteReplayError("side must be LONG or SHORT")
    result = "STOP_FIRST" if stop else "FAVORABLE_ONLY" if favorable else "NEITHER"
    return IntraminuteDecision(stop, favorable, result)


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    train_start_ms: int
    train_end_ms: int
    test_start_ms: int
    test_end_ms: int


def chronological_walk_forward_folds(
    timestamps_ms: Iterable[int],
    *,
    train_observations: int,
    test_observations: int,
    embargo_ms: int,
    holding_horizon_ms: int,
) -> tuple[WalkForwardFold, ...]:
    """Build expanding chronological folds; overlapping trade horizons are purged."""
    values = tuple(sorted(timestamps_ms))
    if any(type(v) is not int or v < 0 for v in values):
        raise QuoteReplayError("timestamps must be non-negative integer milliseconds")
    if len(set(values)) != len(values):
        raise QuoteReplayError("timestamps must be unique")
    if (
        type(train_observations) is not int or type(test_observations) is not int
        or type(embargo_ms) is not int or type(holding_horizon_ms) is not int
        or min(train_observations, test_observations) <= 0
        or embargo_ms < 0 or holding_horizon_ms < 0
    ):
        raise QuoteReplayError("fold sizes must be positive integers and purge durations non-negative integers")
    folds = []
    train_end_index = train_observations
    while train_end_index + test_observations <= len(values):
        test_start_index = train_end_index
        test_start = values[test_start_index]
        cutoff = test_start - max(embargo_ms, holding_horizon_ms)
        train = tuple(v for v in values[:train_end_index] if v < cutoff)
        if len(train) >= train_observations:
            test = values[test_start_index:test_start_index + test_observations]
            folds.append(WalkForwardFold(train[0], train[-1], test[0], test[-1]))
        else:
            train_end_index += 1
            continue
        train_end_index += test_observations
    return tuple(folds)
