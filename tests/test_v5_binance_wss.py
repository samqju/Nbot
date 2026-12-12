"""Pure decoder tests for the read-only Binance USD-M WSS adapter."""
import json
import unittest

from nbot.observation.v5_binance_wss import (
    BinanceUsdMReplayFeed, FeedGap, consume_feed_event,
)
from nbot.observation.v5_paired_exits import PairedTick


class BinanceUsdMReplayFeedTests(unittest.TestCase):
    def setUp(self):
        self.feed = BinanceUsdMReplayFeed(["BTCUSDT", "ETHUSDT"])

    def test_combined_book_and_aggtrade_become_digest_bound_tick(self):
        book = {
            "stream": "btcusdt@bookTicker",
            "data": {"e": "bookTicker", "s": "BTCUSDT", "u": 55,
                     "E": 1000, "T": 1000, "b": "99.9", "a": "100.1"},
        }
        trade = {
            "stream": "btcusdt@aggTrade",
            "data": {"e": "aggTrade", "s": "BTCUSDT", "a": 7,
                     "T": 1100, "p": "100.0", "q": "0.5", "m": False},
        }
        self.assertIsNone(self.feed.decode_message(json.dumps(book), receipt_time_ms=1010))
        tick = self.feed.decode_message(json.dumps(trade), receipt_time_ms=1110)
        self.assertIsInstance(tick, PairedTick)
        self.assertEqual(tick.agg_id, 7)
        self.assertEqual(tick.quote_update_id, 55)
        self.assertEqual(len(tick.source_digest), 64)

    def test_missing_or_stale_quote_emits_gap_and_not_a_tick(self):
        trade = {
            "stream": "btcusdt@aggTrade",
            "data": {"e": "aggTrade", "s": "BTCUSDT", "a": 7,
                     "T": 1100, "p": "100.0"},
        }
        gap = self.feed.decode_message(json.dumps(trade), receipt_time_ms=1110)
        self.assertEqual(gap, FeedGap("BTCUSDT", 1110, "QUOTE_GAP"))

    def test_bad_quote_is_explicit_gap_and_clears_previous_quote(self):
        self.feed._quotes["BTCUSDT"] = object()
        book = {
            "stream": "btcusdt@bookTicker",
            "data": {"e": "bookTicker", "s": "BTCUSDT", "u": 55,
                     "E": 1000, "T": 1000, "b": "100.2", "a": "100.1"},
        }
        gap = self.feed.decode_message(json.dumps(book), receipt_time_ms=1010)
        self.assertEqual(gap.reason, "QUOTE_GAP")
        self.assertNotIn("BTCUSDT", self.feed._quotes)

    def test_disconnect_reset_requires_new_quote(self):
        self.feed._quotes["BTCUSDT"] = object()
        self.feed.reset_quotes()
        self.assertEqual(self.feed._quotes, {})

    def test_stream_limit_and_orderless_bridge(self):
        with self.assertRaisesRegex(ValueError, "UNIVERSE_INVALID"):
            BinanceUsdMReplayFeed([f"COIN{i}USDT" for i in range(21)])
        class Engine:
            def __init__(self):
                self.gaps = []
                self.ticks = []
            def invalidate_symbol(self, symbol, *, reason, at_ms=None):
                self.gaps.append((symbol, reason, at_ms))
            def ingest(self, tick):
                self.ticks.append(tick)
        engine = Engine()
        consume_feed_event(engine, FeedGap("BTCUSDT", 1, "WSS_DISCONNECTED"))
        self.assertEqual(engine.gaps, [("BTCUSDT", "WSS_DISCONNECTED", 1)])


if __name__ == "__main__":
    unittest.main()
