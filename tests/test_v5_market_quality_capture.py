"""Tests for bounded full-universe V5 instrument and depth evidence."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nbot.observation.binance_public import BinanceUsdMPublicClient
from nbot.observation.models import SourceCapture
from nbot.observation.v5_market_quality_capture import (
    DEFAULT_MAX_DEPTH_SYMBOLS, V5MarketQualityLedger,
    capture_depth_for_shortlist, capture_full_universe_quality, submit_order,
)


def instrument(symbol):
    return {
        "symbol": symbol, "status": "TRADING",
        "quoteAsset": "USDT", "contractType": "PERPETUAL",
        "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "LOT_SIZE", "stepSize": "0.001",
             "minQty": "0.001", "maxQty": "100000"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ],
    }


def depth():
    return {
        "lastUpdateId": 123,
        "bids": [["99.99", "10"], ["99.98", "10"]],
        "asks": [["100.01", "10"], ["100.02", "10"]],
    }


class V5FullUniverseQualityCaptureTests(unittest.TestCase):
    def setUp(self):
        self.client = object.__new__(BinanceUsdMPublicClient)
        self.info_capture = SourceCapture(
            "v5_full_universe_exchange_info", 300_100, 300_200
        )
        self.depth_capture = SourceCapture("v5_depth", 300_210, 300_220)

    def run_capture(self, *, info=None, depth_payload=None, depth_symbols=("BTCUSDT",)):
        payloads = [
            ({"symbols": [instrument("BTCUSDT"), instrument("ETHUSDT")]}
             if info is None else info, self.info_capture),
        ]
        for symbol in sorted(set(depth_symbols)):
            payloads.append((depth() if depth_payload is None else depth_payload,
                             self.depth_capture))
        with patch.object(self.client, "_get_timed", side_effect=payloads):
            return capture_full_universe_quality(
                self.client, event_open_ms=0, market_captured_at_ms=300_000,
                eligible_symbols=("BTCUSDT", "ETHUSDT"),
                depth_symbols=depth_symbols,
            )

    def test_rules_cover_entire_eligible_universe_depth_is_explicitly_bounded(self):
        batch = self.run_capture()
        self.assertTrue(batch.instrument_complete)
        self.assertEqual({x.symbol for x in batch.instruments}, {"BTCUSDT", "ETHUSDT"})
        self.assertEqual({x.symbol for x in batch.depths}, {"BTCUSDT"})
        by_symbol = {x.symbol: x for x in batch.coverage}
        self.assertEqual(by_symbol["BTCUSDT"].depth_status, "CAPTURED")
        self.assertEqual(by_symbol["ETHUSDT"].depth_status, "NOT_REQUESTED")
        self.assertTrue(batch.depth_complete_for_requested)
        self.assertEqual(batch.order_authority, "NONE")

    def test_missing_instrument_rule_is_preserved_as_incomplete(self):
        info = {"symbols": [instrument("BTCUSDT")]}
        batch = self.run_capture(info=info)
        by_symbol = {x.symbol: x for x in batch.coverage}
        self.assertEqual(by_symbol["ETHUSDT"].instrument_status, "INCOMPLETE")
        self.assertEqual(by_symbol["ETHUSDT"].instrument_reason,
                         "EXCHANGE_INFO_SYMBOL_MISSING")

    def test_failed_depth_is_not_reported_as_not_requested_or_successful(self):
        batch = self.run_capture(depth_payload={"lastUpdateId": 1, "bids": [], "asks": []})
        btc = next(x for x in batch.coverage if x.symbol == "BTCUSDT")
        self.assertEqual(btc.depth_status, "FAILED")
        self.assertIsNotNone(btc.depth_reason)
        self.assertFalse(batch.depth_complete_for_requested)

    def test_depth_request_limit_and_universe_validation(self):
        with self.assertRaisesRegex(ValueError, "DEPTH_SCOPE_INVALID"):
            capture_full_universe_quality(
                self.client, event_open_ms=0, market_captured_at_ms=300_000,
                eligible_symbols=("BTCUSDT", "ETHUSDT"),
                depth_symbols=("BTCUSDT", "ETHUSDT"),
                max_depth_symbols=1,
            )
        with self.assertRaisesRegex(ValueError, "UNIVERSE_INVALID"):
            capture_full_universe_quality(
                self.client, event_open_ms=0, market_captured_at_ms=300_000,
                eligible_symbols=("BTCUSDT", "BTCUSDT"),
            )
        self.assertEqual(DEFAULT_MAX_DEPTH_SYMBOLS, 20)

    def test_capture_must_follow_market_snapshot(self):
        with patch.object(self.client, "_get_timed", return_value=(
            {"symbols": [instrument("BTCUSDT"), instrument("ETHUSDT")]},
            SourceCapture("v5_full_universe_exchange_info", 299_999, 300_000),
        )):
            with self.assertRaisesRegex(ValueError, "PRECEDES_MARKET"):
                capture_full_universe_quality(
                    self.client, event_open_ms=0, market_captured_at_ms=300_000,
                    eligible_symbols=("BTCUSDT", "ETHUSDT"),
                )

    def test_append_only_quality_ledger_records_full_coverage_idempotently(self):
        batch = self.run_capture()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "v5" / "quality.db"
            ledger = V5MarketQualityLedger(path)
            ledger.initialize()
            self.assertEqual(ledger.record(batch), batch.digest)
            self.assertEqual(ledger.record(batch), batch.digest)
            self.assertEqual(ledger.status()["batches"], 1)
            self.assertEqual(ledger.status()["coverage_rows"], 2)
            with sqlite3.connect(path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("DELETE FROM quality_coverage")
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("UPDATE quality_batches SET instrument_complete=1")

    def test_ledger_refuses_non_v5_directory(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "V5_DIRECTORY"):
                V5MarketQualityLedger(Path(td) / "v4" / "quality.db")

    def test_depth_shortlist_reuses_rules_and_is_captured_after_screen(self):
        rules_only = self.run_capture(depth_symbols=())
        timed = SourceCapture("v5_depth", 300_310, 300_320)
        with patch.object(self.client, "_get_timed", return_value=(depth(), timed)) as request:
            batch = capture_depth_for_shortlist(
                self.client, instrument_batch=rules_only,
                symbols=("BTCUSDT",), not_before_ms=300_300,
            )
        request.assert_called_once()
        self.assertEqual(batch.requested_depth_symbols, ("BTCUSDT",))
        by_symbol = {x.symbol: x for x in batch.coverage}
        self.assertEqual(by_symbol["BTCUSDT"].depth_status, "CAPTURED")
        self.assertEqual(by_symbol["ETHUSDT"].depth_status, "NOT_REQUESTED")
        self.assertEqual({x.symbol for x in batch.instruments}, {"BTCUSDT", "ETHUSDT"})

    def test_depth_shortlist_refuses_symbols_without_verified_instrument_rules(self):
        rules_only = self.run_capture(info={"symbols": [instrument("BTCUSDT")]},
                                      depth_symbols=())
        with self.assertRaisesRegex(ValueError, "NOT_RULES_VERIFIED"):
            capture_depth_for_shortlist(
                self.client, instrument_batch=rules_only,
                symbols=("ETHUSDT",), not_before_ms=300_300,
            )

    def test_no_order_authority(self):
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order("BTCUSDT", "BUY")


if __name__ == "__main__":
    unittest.main()
