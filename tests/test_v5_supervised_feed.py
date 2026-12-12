"""Tests for the single shared V5 primary/shadow feed coordinator."""
import unittest

from nbot.observation.v5_binance_wss import BinanceUsdMReplayFeed, FeedGap
from nbot.observation.v5_paired_exits import PairedTick
from nbot.observation.v5_supervised_feed import V5SupervisedFeedManager


class FakePrimary:
    def __init__(self, symbols):
        self.recovery_checked = True
        self.active_symbols = tuple(sorted(symbols))
        self.ticks = []
        self.gaps = []
    def ingest(self, tick):
        self.ticks.append(tick)
    def invalidate_symbol(self, symbol, *, reason, at_ms=None):
        self.gaps.append((symbol, reason, at_ms))
    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("NO_ORDER_AUTHORITY")


class FakeShadow:
    def __init__(self, symbols):
        self.active_symbols = tuple(sorted(symbols))
        self.ticks = []
        self.gaps = []
    def ingest(self, tick):
        self.ticks.append(tick)
    def invalidate_symbol(self, symbol, *, reason):
        self.gaps.append((symbol, reason))
    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("NO_ORDER_AUTHORITY")


def tick(symbol="BTCUSDT"):
    return PairedTick(
        symbol, 10, 1000, 1010, 100.0, 990, 1,
        99.9, 100.1, "a" * 64,
    )


class V5SupervisedFeedManagerTests(unittest.TestCase):
    def make(self, primary=("BTCUSDT",), shadow=("ETHUSDT",), feed=None):
        primary_engine, shadow_engine = FakePrimary(primary), FakeShadow(shadow)
        if feed is None:
            feed = BinanceUsdMReplayFeed(sorted(set(primary) | set(shadow)))
        manager = V5SupervisedFeedManager(
            feed=feed, primary=primary_engine, shadow=shadow_engine,
        )
        return manager, primary_engine, shadow_engine

    def test_one_event_is_routed_to_both_paths(self):
        manager, primary, shadow = self.make(
            primary=("BTCUSDT",), shadow=("BTCUSDT",),
        )
        event = tick()
        manager.consume(event)
        self.assertEqual(primary.ticks, [event])
        self.assertEqual(shadow.ticks, [event])
        self.assertEqual(manager.status().events_seen, 1)
        self.assertEqual(manager.status().order_authority, "NONE")

    def test_feed_gap_invalidates_both_paths(self):
        manager, primary, shadow = self.make()
        gap = FeedGap("BTCUSDT", 1234, "WSS_DISCONNECTED")
        manager.consume(gap)
        self.assertEqual(primary.gaps, [("BTCUSDT", "WSS_DISCONNECTED", 1234)])
        self.assertEqual(shadow.gaps, [("BTCUSDT", "WSS_DISCONNECTED")])
        self.assertEqual(manager.status().gaps_seen, 1)

    def test_rejects_unsubscribed_active_symbol(self):
        primary, shadow = FakePrimary(("BTCUSDT",)), FakeShadow(("ETHUSDT",))
        feed = BinanceUsdMReplayFeed(["BTCUSDT"])
        with self.assertRaisesRegex(ValueError, "ACTIVE_SYMBOL_UNSUBSCRIBED"):
            V5SupervisedFeedManager(feed=feed, primary=primary, shadow=shadow)

    def test_rejects_combined_symbol_budget_over_twenty(self):
        symbols = tuple(f"COIN{i:02d}USDT" for i in range(21))
        primary, shadow = FakePrimary(symbols[:11]), FakeShadow(symbols[11:])
        with self.assertRaisesRegex(ValueError, "SYMBOL_UNIVERSE_INVALID"):
            feed = BinanceUsdMReplayFeed(symbols)
            V5SupervisedFeedManager(feed=feed, primary=primary, shadow=shadow)

    def test_requires_primary_recovery_before_feed_start(self):
        primary, shadow = FakePrimary(("BTCUSDT",)), FakeShadow(())
        primary.recovery_checked = False
        with self.assertRaisesRegex(RuntimeError, "PRIMARY_RECOVERY_CHECK_REQUIRED"):
            V5SupervisedFeedManager(
                feed=BinanceUsdMReplayFeed(["BTCUSDT"]),
                primary=primary, shadow=shadow,
            )

    def test_rejects_unexpected_event_symbol(self):
        manager, _, _ = self.make()
        with self.assertRaisesRegex(ValueError, "UNEXPECTED_SYMBOL"):
            manager.consume(tick("SOLUSDT"))

    def test_no_order_authority(self):
        manager, _, _ = self.make()
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            manager.submit_order()


if __name__ == "__main__":
    unittest.main()
