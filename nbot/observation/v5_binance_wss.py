"""Read-only Binance USD-M combined bookTicker/aggTrade replay feed for V5.

The adapter emits paired, timestamped market ticks or explicit feed gaps. It
never authenticates, submits orders, or starts itself; callers own its lifecycle.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import math
import time
from typing import AsyncIterator

import websockets

from .v5_paired_exits import MAX_QUOTE_AGE_MS, PairedTick

VERSION = "NBOT_V5_BINANCE_USDM_WSS_V1"
ORDER_AUTHORITY = "NONE"
BASE_URL = "wss://fstream.binance.com/stream"


def _positive(value: object) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def _canonical_digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FeedGap:
    symbol: str
    at_ms: int
    reason: str


@dataclass(frozen=True)
class _Quote:
    symbol: str
    bid: float
    ask: float
    quote_time_ms: int
    update_id: int
    raw: dict


class BinanceUsdMReplayFeed:
    """Explicit async source for at most 20 symbols; no implicit background task."""

    def __init__(
        self,
        symbols: tuple[str, ...] | list[str],
        *,
        max_quote_age_ms: int = MAX_QUOTE_AGE_MS,
        reconnect_delay_seconds: float = 1.0,
    ) -> None:
        normalized = tuple(sorted(set(symbols)))
        if (not normalized or len(normalized) > 20
                or any(not isinstance(s, str) or not s or s != s.upper()
                       or not s.endswith("USDT") for s in normalized)
                or len(normalized) != len(symbols)):
            raise ValueError("V5_WSS_SYMBOL_UNIVERSE_INVALID")
        if type(max_quote_age_ms) is not int or max_quote_age_ms <= 0:
            raise ValueError("V5_WSS_QUOTE_AGE_INVALID")
        if (isinstance(reconnect_delay_seconds, bool)
                or not isinstance(reconnect_delay_seconds, (int, float))
                or not math.isfinite(float(reconnect_delay_seconds))
                or reconnect_delay_seconds <= 0):
            raise ValueError("V5_WSS_RECONNECT_DELAY_INVALID")
        self.symbols = normalized
        self._symbol_set = set(normalized)
        self.max_quote_age_ms = max_quote_age_ms
        self.reconnect_delay_seconds = float(reconnect_delay_seconds)
        self._quotes: dict[str, _Quote] = {}

    @property
    def url(self) -> str:
        streams = []
        for symbol in self.symbols:
            lower = symbol.lower()
            streams.extend((f"{lower}@bookTicker", f"{lower}@aggTrade"))
        return BASE_URL + "?streams=" + "/".join(streams)

    def reset_quotes(self) -> None:
        self._quotes.clear()

    def decode_message(
        self, raw_message: str | bytes, *, receipt_time_ms: int
    ) -> PairedTick | FeedGap | None:
        if type(receipt_time_ms) is not int or receipt_time_ms < 0:
            raise ValueError("V5_WSS_RECEIPT_TIME_INVALID")
        try:
            message = json.loads(raw_message)
        except (TypeError, ValueError) as exc:
            raise ValueError("V5_WSS_MESSAGE_JSON_INVALID") from exc
        if not isinstance(message, dict) or not isinstance(message.get("data"), dict):
            raise ValueError("V5_WSS_COMBINED_MESSAGE_INVALID")
        stream, data = message.get("stream"), message["data"]
        if not isinstance(stream, str):
            raise ValueError("V5_WSS_STREAM_NAME_INVALID")
        event = data.get("e")
        symbol = data.get("s")
        if (not isinstance(symbol, str) or symbol != symbol.upper()
                or symbol not in self._symbol_set):
            raise ValueError("V5_WSS_SYMBOL_UNEXPECTED")
        if event == "bookTicker" and stream.endswith("@bookTicker"):
            bid, ask = data.get("b"), data.get("a")
            quote_time = data.get("T", data.get("E"))
            update_id = data.get("u")
            if (not _positive(bid) or not _positive(ask) or float(ask) <= float(bid)
                    or type(quote_time) is not int or quote_time < 0
                    or type(update_id) is not int or update_id <= 0):
                self._quotes.pop(symbol, None)
                return FeedGap(symbol, receipt_time_ms, "QUOTE_GAP")
            self._quotes[symbol] = _Quote(
                symbol, float(bid), float(ask), quote_time, update_id, data
            )
            return None
        if event == "aggTrade" and stream.endswith("@aggTrade"):
            quote = self._quotes.get(symbol)
            trade_id, trade_time, trade_price = data.get("a"), data.get("T"), data.get("p")
            if (type(trade_id) is not int or trade_id < 0
                    or type(trade_time) is not int or trade_time < 0
                    or not _positive(trade_price)):
                return FeedGap(symbol, receipt_time_ms, "FEED_UNCERTAIN")
            if quote is None:
                return FeedGap(symbol, receipt_time_ms, "QUOTE_GAP")
            if (quote.quote_time_ms > trade_time
                    or trade_time - quote.quote_time_ms > self.max_quote_age_ms
                    or receipt_time_ms < trade_time):
                return FeedGap(symbol, receipt_time_ms, "QUOTE_GAP")
            source = {
                "version": VERSION, "stream": stream,
                "book_ticker": quote.raw, "agg_trade": data,
            }
            return PairedTick(
                symbol=symbol, agg_id=trade_id, trade_time_ms=trade_time,
                receipt_time_ms=receipt_time_ms, trade_price=float(trade_price),
                quote_time_ms=quote.quote_time_ms, quote_update_id=quote.update_id,
                bid=quote.bid, ask=quote.ask,
                source_digest=_canonical_digest(source),
            )
        raise ValueError("V5_WSS_EVENT_STREAM_MISMATCH")

    async def events(self) -> AsyncIterator[PairedTick | FeedGap]:
        """Yield ticks and explicit disconnect gaps until the caller cancels."""
        while True:
            try:
                self.reset_quotes()
                async with websockets.connect(
                    self.url, ping_interval=20, ping_timeout=20,
                    close_timeout=5, max_size=2**20,
                ) as socket:
                    async for raw in socket:
                        receipt_ms = time.time_ns() // 1_000_000
                        try:
                            event = self.decode_message(raw, receipt_time_ms=receipt_ms)
                        except ValueError:
                            for symbol in self.symbols:
                                yield FeedGap(symbol, receipt_ms, "FEED_UNCERTAIN")
                            continue
                        if event is not None:
                            yield event
                disconnected_at = time.time_ns() // 1_000_000
                self.reset_quotes()
                for symbol in self.symbols:
                    yield FeedGap(symbol, disconnected_at, "WSS_DISCONNECTED")
                await asyncio.sleep(self.reconnect_delay_seconds)
            except asyncio.CancelledError:
                raise
            except Exception:
                now_ms = time.time_ns() // 1_000_000
                self.reset_quotes()
                for symbol in self.symbols:
                    yield FeedGap(symbol, now_ms, "WSS_DISCONNECTED")
                await asyncio.sleep(self.reconnect_delay_seconds)


def consume_feed_event(engine, event: PairedTick | FeedGap) -> None:
    """Bridge one feed event to the research-only engine; no order path exists."""
    if isinstance(event, PairedTick):
        engine.ingest(event)
    elif isinstance(event, FeedGap):
        engine.invalidate_symbol(event.symbol, reason=event.reason, at_ms=event.at_ms)
    else:
        raise ValueError("V5_WSS_EVENT_TYPE_INVALID")


async def run_engine_feed(engine, feed: BinanceUsdMReplayFeed) -> None:
    """Explicitly run the read-only feed bridge until the caller cancels it."""
    if not isinstance(feed, BinanceUsdMReplayFeed):
        raise ValueError("V5_WSS_FEED_REQUIRED")
    async for event in feed.events():
        consume_feed_event(engine, event)
