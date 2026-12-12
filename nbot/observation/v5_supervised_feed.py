"""Single read-only V5 feed coordinator for primary and shadow research.

The manager owns one fixed Binance USD-M subscription set. It routes every
paired event to both research paths and every feed gap to both paths. It does
not create a second feed, place orders, or claim restart recovery for the
in-memory rejected-shadow engine; restart invalidation remains explicit.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .v5_binance_wss import BinanceUsdMReplayFeed, FeedGap
from .v5_paired_exits import PairedTick
from .v5_shadow_replay import V5RejectedShadowReplay
from .v5_virtual_trade import V5VirtualTradeEngine

VERSION = "NBOT_V5_SUPERVISED_FEED_MANAGER_V1"
ORDER_AUTHORITY = "NONE"
MAX_SYMBOLS = 20


@dataclass(frozen=True)
class FeedManagerStatus:
    version: str
    subscribed_symbols: tuple[str, ...]
    primary_symbols: tuple[str, ...]
    shadow_symbols: tuple[str, ...]
    events_seen: int
    gaps_seen: int
    order_authority: str = ORDER_AUTHORITY


class V5SupervisedFeedManager:
    """Route one bounded stream to primary and rejected-shadow research."""

    def __init__(
        self, *, feed: BinanceUsdMReplayFeed,
        primary: V5VirtualTradeEngine,
        shadow: V5RejectedShadowReplay,
    ) -> None:
        if (not isinstance(feed, BinanceUsdMReplayFeed)
                or not isinstance(primary, V5VirtualTradeEngine)
                or not isinstance(shadow, V5RejectedShadowReplay)):
            raise ValueError("V5_SUPERVISED_FEED_COMPONENT_INVALID")
        if not primary.recovery_checked:
            raise RuntimeError("V5_PRIMARY_RECOVERY_CHECK_REQUIRED")
        required = set(primary.active_symbols) | set(shadow.active_symbols)
        subscribed = set(feed.symbols)
        if not required.issubset(subscribed):
            raise ValueError("V5_SUPERVISED_FEED_ACTIVE_SYMBOL_UNSUBSCRIBED")
        if len(subscribed) > MAX_SYMBOLS or len(required) > MAX_SYMBOLS:
            raise ValueError("V5_SUPERVISED_FEED_COMBINED_CAPACITY_EXCEEDED")
        self.feed, self.primary, self.shadow = feed, primary, shadow
        self._events_seen = 0
        self._gaps_seen = 0
        self._running = False

    def _assert_coverage(self) -> None:
        required = set(self.primary.active_symbols) | set(self.shadow.active_symbols)
        if len(required) > MAX_SYMBOLS or not required.issubset(set(self.feed.symbols)):
            for symbol in sorted(required):
                self.primary.invalidate_symbol(symbol, reason="FEED_UNCERTAIN")
                self.shadow.invalidate_symbol(symbol, reason="FEED_UNCERTAIN")
            raise RuntimeError("V5_SUPERVISED_FEED_ACTIVE_SYMBOL_UNSUBSCRIBED")

    def consume(self, event: PairedTick | FeedGap) -> None:
        if self._running is False:
            raise RuntimeError("V5_SUPERVISED_FEED_NOT_RUNNING")
        self._assert_coverage()
        if isinstance(event, PairedTick):
            if event.symbol not in self.feed.symbols:
                raise ValueError("V5_SUPERVISED_FEED_UNEXPECTED_SYMBOL")
            self.primary.ingest(event)
            self.shadow.ingest(event)
            self._events_seen += 1
            return
        if isinstance(event, FeedGap):
            if event.symbol not in self.feed.symbols:
                raise ValueError("V5_SUPERVISED_FEED_UNEXPECTED_GAP_SYMBOL")
            self.primary.invalidate_symbol(
                event.symbol, reason=event.reason, at_ms=event.at_ms,
            )
            self.shadow.invalidate_symbol(event.symbol, reason=event.reason)
            self._gaps_seen += 1
            return
        raise ValueError("V5_SUPERVISED_FEED_EVENT_INVALID")

    async def run(self) -> None:
        if self._running:
            raise RuntimeError("V5_SUPERVISED_FEED_ALREADY_RUNNING")
        self._running = True
        try:
            async for event in self.feed.events():
                self.consume(event)
        finally:
            self._running = False

    def status(self) -> FeedManagerStatus:
        return FeedManagerStatus(
            VERSION, self.feed.symbols, self.primary.active_symbols,
            self.shadow.active_symbols, self._events_seen, self._gaps_seen,
            ORDER_AUTHORITY,
        )

    def stop(self) -> None:
        """Stop routing; caller cancels the owning run task to close the socket."""
        self._running = False

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_SUPERVISED_FEED_MANAGER_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_SUPERVISED_FEED_MANAGER_HAS_NO_ORDER_AUTHORITY")
