"""Tests for V5 funding capture completeness and immutable evidence."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nbot.observation.models import FundingEvent
from nbot.observation.v5_funding_capture import (
    V5FundingCaptureStore, capture_funding_for_trade,
)


class FakePublicClient:
    def __init__(self, rows=(), *, before=20_000, after=20_000, error=None):
        self.rows = tuple(rows)
        self.times = [before, after]
        self.error = error
        self.calls = []

    def server_time_ms(self):
        return self.times.pop(0) if self.times else 20_000

    def funding_history(self, start, end):
        self.calls.append((start, end))
        if self.error:
            raise self.error
        return self.rows


class V5FundingCaptureTests(unittest.TestCase):
    def test_complete_capture_converts_and_binds_symbol_events(self):
        client = FakePublicClient([
            FundingEvent("BTCUSDT", 12_000, 0.0001, 60_000.0),
            FundingEvent("ETHUSDT", 12_000, 0.0002, 3_000.0),
        ])
        capture = capture_funding_for_trade(
            client, "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000
        )
        self.assertTrue(capture.proof.complete)
        self.assertEqual(capture.proof.gaps, ())
        self.assertEqual(len(capture.settlements), 1)
        self.assertEqual(capture.settlements[0].symbol, "BTCUSDT")
        self.assertEqual(client.calls, [(10_000, 15_000)])
        self.assertEqual(len(capture.proof.source_digest), 64)

    def test_empty_authoritative_response_is_not_replaced_with_zero_event(self):
        capture = capture_funding_for_trade(
            FakePublicClient([]), "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000
        )
        self.assertTrue(capture.proof.complete)
        self.assertEqual(capture.settlements, ())
        self.assertEqual(capture.raw_event_count, 0)

    def test_missing_mark_price_makes_coverage_incomplete(self):
        capture = capture_funding_for_trade(
            FakePublicClient([FundingEvent("BTCUSDT", 12_000, 0.0001, None)]),
            "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
        )
        self.assertFalse(capture.proof.complete)
        self.assertIn("MARK_PRICE_MISSING:12000", capture.proof.gaps)
        self.assertEqual(capture.settlements, ())

    def test_window_not_closed_and_api_failure_fail_closed(self):
        early = capture_funding_for_trade(
            FakePublicClient([], before=12_000, after=14_000),
            "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
        )
        self.assertFalse(early.proof.complete)
        self.assertIn("COVERAGE_WINDOW_NOT_CLOSED", early.proof.gaps)
        failed = capture_funding_for_trade(
            FakePublicClient(error=RuntimeError("network")),
            "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
        )
        self.assertFalse(failed.proof.complete)
        self.assertTrue(any(g.startswith("PUBLIC_FUNDING_CAPTURE_FAILED") for g in failed.proof.gaps))

    def test_invalid_and_duplicate_events_are_not_scored(self):
        invalid = capture_funding_for_trade(
            FakePublicClient([FundingEvent("BTCUSDT", 12_000, 0.0001, None)]),
            "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
        )
        self.assertFalse(invalid.proof.complete)
        duplicate = capture_funding_for_trade(
            FakePublicClient([
                FundingEvent("BTCUSDT", 12_000, 0.0001, 60_000.0),
                FundingEvent("BTCUSDT", 12_000, 0.0001, 60_000.0),
            ]),
            "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
        )
        self.assertFalse(duplicate.proof.complete)
        self.assertIn("FUNDING_SETTLEMENT_DUPLICATE_TIMESTAMP", duplicate.proof.gaps)

    def test_append_only_ledger_is_idempotent_and_immutable(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5FundingCaptureStore(Path(td) / "v5" / "funding.db")
            store.initialize()
            capture = capture_funding_for_trade(
                FakePublicClient([FundingEvent("BTCUSDT", 12_000, 0.0001, 60_000.0)]),
                "BTCUSDT", entry_time_ms=10_000, exit_time_ms=15_000,
            )
            store.append(capture)
            store.append(capture)
            self.assertEqual(store.status(), {
                "captures": 1, "events": 1, "order_authority": "NONE"
            })
            with sqlite3.connect(store.path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "IMMUTABLE_V5_FUNDING_CAPTURE"):
                    db.execute("DELETE FROM v5_funding_captures")


if __name__ == "__main__":
    unittest.main()
