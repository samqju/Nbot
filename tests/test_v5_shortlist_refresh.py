"""Tests for point-in-time V5 shortlist market-context refresh."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nbot.observation.binance_public import BinanceUsdMPublicClient
from nbot.observation.models import SourceCapture
from nbot.observation.v5_preliminary_screen import (
    PreliminaryScreenBatch, PreliminaryCandidate,
)
from nbot.observation.v5_shortlist_refresh import (
    capture_shortlist_market_refresh, submit_order,
)


def screen(symbols=("BTCUSDT", "ETHUSDT")):
    return PreliminaryScreenBatch(
        event_open_ms=0, universe_digest="u" * 64,
        candle_batch_digest="c" * 64, instrument_source_digest="i" * 64,
        policy_id="policy", btc_regime="UPTREND", records=(),
        shortlist_symbols=symbols, digest="s" * 64,
    )


class V5ShortlistMarketRefreshTests(unittest.TestCase):
    def setUp(self):
        self.client = object.__new__(BinanceUsdMPublicClient)
        self.client.config = SimpleNamespace(max_server_clock_skew_ms=1_000)
        self.client.local_time_ms = lambda: 300_400
        self.client.server_time_ms = lambda: 300_400

    def payloads(self, symbol):
        return [
            ({"symbol": symbol, "quoteVolume": "50000000"},
             SourceCapture("v5_shortlist_ticker_24h", 300_310, 300_320)),
            ({"symbol": symbol, "bidPrice": "99.99", "askPrice": "100.01"},
             SourceCapture("v5_shortlist_book_ticker", 300_321, 300_330)),
            ({"symbol": symbol, "lastFundingRate": "0.0001"},
             SourceCapture("v5_shortlist_premium_index", 300_331, 300_340)),
            ({"lastUpdateId": 1, "bids": [["99.99", "2"]], "asks": [["100.01", "2"]]},
             SourceCapture("v5_shortlist_depth", 300_341, 300_350)),
        ]

    def test_refresh_covers_each_shortlisted_symbol_and_three_sources(self):
        responses = self.payloads("BTCUSDT") + self.payloads("ETHUSDT")
        with patch.object(self.client, "_get_timed", side_effect=responses) as request:
            result = capture_shortlist_market_refresh(
                self.client, screen=screen(), screen_finished_at_ms=300_250,
            )
        self.assertEqual(request.call_count, 8)
        self.assertEqual(result.complete_symbols, ("BTCUSDT", "ETHUSDT"))
        self.assertEqual(result.incomplete_symbols, ())
        self.assertEqual(result.records[0].quote_volume_24h_usd, 50_000_000)
        self.assertEqual(result.records[0].bid_price, 99.99)
        self.assertEqual(result.records[0].ask_price, 100.01)
        self.assertEqual(result.records[0].funding_rate, 0.0001)
        self.assertIsNotNone(result.records[0].depth)
        self.assertEqual(result.depth_complete_symbols, ("BTCUSDT", "ETHUSDT"))
        self.assertEqual(result.order_authority, "NONE")

    def test_missing_endpoint_is_explicit_incomplete_not_silently_dropped(self):
        responses = self.payloads("BTCUSDT")
        responses[1] = ({"symbol": "WRONG", "bidPrice": "99", "askPrice": "101"},
                        SourceCapture("v5_shortlist_book_ticker", 300_321, 300_330))
        with patch.object(self.client, "_get_timed", side_effect=responses):
            result = capture_shortlist_market_refresh(
                self.client, screen=screen(("BTCUSDT",)), screen_finished_at_ms=300_250,
            )
        self.assertEqual(result.incomplete_symbols, ("BTCUSDT",))
        self.assertIn("BOOK_REFRESH_FAILED", result.records[0].reason)

    def test_refresh_rejects_more_than_twenty_or_pre_screen_capture(self):
        too_many = screen(tuple(f"S{i:02d}USDT" for i in range(21)))
        with self.assertRaisesRegex(ValueError, "SCOPE_INVALID"):
            capture_shortlist_market_refresh(
                self.client, screen=too_many, screen_finished_at_ms=300_250,
            )
        with patch.object(self.client, "_get_timed", return_value=(
            {"symbol": "BTCUSDT", "quoteVolume": "100"},
            SourceCapture("v5_shortlist_ticker_24h", 300_200, 300_210),
        )):
            result = capture_shortlist_market_refresh(
                self.client, screen=screen(("BTCUSDT",)),
                screen_finished_at_ms=300_250,
            )
        self.assertEqual(result.incomplete_symbols, ("BTCUSDT",))
        self.assertIn("REFRESH_CAPTURE_PRECEDES_SCREEN", result.records[0].reason)

    def test_depth_must_start_after_latest_refreshed_quote_source(self):
        responses = self.payloads("BTCUSDT")
        responses[-1] = (
            {"lastUpdateId": 1, "bids": [["99.99", "2"]], "asks": [["100.01", "2"]]},
            SourceCapture("v5_shortlist_depth", 300_339, 300_350),
        )
        with patch.object(self.client, "_get_timed", side_effect=responses):
            result = capture_shortlist_market_refresh(
                self.client, screen=screen(("BTCUSDT",)), screen_finished_at_ms=300_250,
            )
        self.assertEqual(result.incomplete_symbols, ("BTCUSDT",))
        self.assertEqual(result.depth_complete_symbols, ())
        self.assertIn("DEPTH_REFRESH_FAILED", result.records[0].reason)

    def test_no_order_authority(self):
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order("BTCUSDT", "BUY")


if __name__ == "__main__":
    unittest.main()
