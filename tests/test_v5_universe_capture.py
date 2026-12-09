"""Tests for full V5 universe inventory and persistent coverage evidence."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nbot.observation.v5_universe_capture import (
    V5UniverseLedger, build_universe_snapshot, submit_order,
)
from nbot.observation.models import SourceCapture


def instrument(symbol, status="TRADING", contract="PERPETUAL", quote="USDT"):
    return {"symbol": symbol, "status": status, "contractType": contract, "quoteAsset": quote}


def payloads():
    info = {"symbols": [
        instrument("BTCUSDT"),
        instrument("ETHUSDT"),
        instrument("BNBUSDT", quote="BUSD"),
    ]}
    ticker = [
        {"symbol": "BTCUSDT", "quoteVolume": "100000000"},
        {"symbol": "ETHUSDT", "quoteVolume": "50000000"},
    ]
    book = [
        {"symbol": "BTCUSDT", "bidPrice": "99999", "askPrice": "100001"},
        # ETH deliberately missing: it remains eligible but scan coverage is incomplete.
    ]
    premium = [
        {"symbol": "BTCUSDT", "markPrice": "100000", "indexPrice": "100000", "lastFundingRate": "0.0001"},
    ]
    return info, ticker, book, premium


class V5FullUniverseTests(unittest.TestCase):
    @staticmethod
    def sources():
        return (
            SourceCapture("v5_full_exchange_info", 600_000, 600_100),
            SourceCapture("v5_full_ticker_24h", 600_110, 600_200),
            SourceCapture("v5_full_book_ticker", 600_210, 600_300),
            SourceCapture("v5_full_premium_index", 600_310, 600_400),
        )

    def snapshot(self):
        info, ticker, book, premium = payloads()
        return build_universe_snapshot(
            event_open_ms=300_000, captured_at_ms=600_400,
            exchange_info=info, ticker_24h=ticker,
            book_ticker=book, premium_index=premium,
            source_captures=self.sources(),
        )

    def test_inventory_does_not_truncate_and_preserves_gaps(self):
        snap = self.snapshot()
        self.assertEqual(len(snap.records), 3)
        self.assertEqual(snap.eligible_symbols, ("BTCUSDT", "ETHUSDT"))
        self.assertEqual(snap.scan_ready_symbols, ("BTCUSDT",))
        self.assertEqual(snap.incomplete_symbols, ("ETHUSDT",))
        self.assertFalse(snap.complete)
        bnb = next(x for x in snap.records if x.symbol == "BNBUSDT")
        self.assertFalse(bnb.eligible)
        self.assertEqual(bnb.exclusion_reason, "QUOTE_ASSET_NOT_USDT")
        eth = next(x for x in snap.records if x.symbol == "ETHUSDT")
        self.assertFalse(eth.data_complete)
        self.assertIn("BOOK_TICKER_MISSING", eth.data_reason)

    def test_append_only_ledger_is_idempotent_and_keeps_all_contracts(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "v5" / "universe.db"
            ledger = V5UniverseLedger(path)
            snap = self.snapshot()
            self.assertFalse(path.exists())
            ledger.initialize()
            self.assertEqual(ledger.record(snap), snap.digest)
            self.assertEqual(ledger.record(snap), snap.digest)
            self.assertEqual(ledger.status()["scans"], 1)
            self.assertEqual(ledger.status()["contracts"], 3)
            with sqlite3.connect(path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("DELETE FROM universe_instruments")
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("UPDATE universe_scans SET complete=1")

    def test_bad_exchange_contract_inventory_fails_closed(self):
        info, ticker, book, premium = payloads()
        info["symbols"].append(instrument("BTCUSDT"))
        with self.assertRaisesRegex(ValueError, "DUPLICATE_SYMBOL"):
            build_universe_snapshot(
                event_open_ms=300_000, captured_at_ms=600_400,
                exchange_info=info, ticker_24h=ticker,
                book_ticker=book, premium_index=premium,
                source_captures=self.sources(),
            )

    def test_time_alignment_and_data_validation(self):
        info, ticker, book, premium = payloads()
        with self.assertRaisesRegex(ValueError, "EVENT_OR_CAPTURE_TIME"):
            build_universe_snapshot(
                event_open_ms=1, captured_at_ms=600_400,
                exchange_info=info, ticker_24h=ticker,
                book_ticker=book, premium_index=premium,
                source_captures=self.sources(),
            )
        book[0]["askPrice"] = "NaN"
        snap = build_universe_snapshot(
            event_open_ms=300_000, captured_at_ms=600_400,
            exchange_info=info, ticker_24h=ticker,
            book_ticker=book, premium_index=premium,
            source_captures=self.sources(),
        )
        self.assertIn("BTCUSDT", snap.incomplete_symbols)

    def test_ledger_path_and_order_authority_are_restricted(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "V5_DIRECTORY"):
                V5UniverseLedger(Path(td) / "v4" / "universe.db")
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order()


if __name__ == "__main__":
    unittest.main()
