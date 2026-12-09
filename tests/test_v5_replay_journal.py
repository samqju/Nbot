"""Tests for the append-only V5 replay journal."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nbot.observation.v5_paired_exits import PairedTick
from nbot.observation.v5_replay_journal import V5ReplayJournal


def tick(agg_id=10):
    return PairedTick(
        "BTCUSDT", agg_id, 1000 + agg_id, 1010 + agg_id,
        100.0, 990 + agg_id, 200 + agg_id, 99.99, 100.01,
        source_digest=f"{agg_id:064x}",
    )


class V5ReplayJournalTests(unittest.TestCase):
    def test_append_and_verify_chronological_events_after_restart(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            self.assertEqual(journal.append_tick("d1", tick(10), expected_previous_agg_id=9), 1)
            self.assertEqual(journal.append_tick("d1", tick(11), expected_previous_agg_id=10), 2)
            self.assertEqual(journal.append_gap(
                "d1", "BTCUSDT", at_ms=2000, reason="WSS_DISCONNECTED"
            ), 3)
            recovered = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            events = recovered.replay("d1")
            self.assertEqual([x["kind"] for x in events], ["TICK", "TICK", "GAP"])
            self.assertEqual([x["agg_id"] for x in events[:2]], [10, 11])

    def test_exact_retry_is_idempotent_but_changed_retry_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            self.assertEqual(journal.append_tick("d1", tick(), expected_previous_agg_id=9), 1)
            self.assertEqual(journal.append_tick("d1", tick(), expected_previous_agg_id=9), 1)
            changed = PairedTick(
                "BTCUSDT", 10, 1010, 1020, 101.0, 1000, 210,
                100.99, 101.01, source_digest="f" * 64,
            )
            with self.assertRaisesRegex(ValueError, "DIFFERENT_PAYLOAD"):
                journal.append_tick("d1", changed, expected_previous_agg_id=9)

    def test_database_rejects_update_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            journal.append_tick("d1", tick(), expected_previous_agg_id=9)
            with sqlite3.connect(journal.path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "IMMUTABLE_V5_REPLAY_EVENT"):
                    db.execute("DELETE FROM v5_replay_events")

    def test_corrupted_chain_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            journal.append_tick("d1", tick(), expected_previous_agg_id=9)
            with sqlite3.connect(journal.path) as db:
                db.execute("DROP TRIGGER v5_replay_no_update")
                db.execute(
                    "UPDATE v5_replay_events SET payload_json=? WHERE decision_id='d1'",
                    ('{"tampered":true}',),
                )
            with self.assertRaisesRegex(ValueError, "CHAIN_DIGEST_INVALID"):
                journal.replay("d1")

    def test_bad_source_and_unknown_gap_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            bad = PairedTick(
                "BTCUSDT", 10, 1010, 1020, 100.0, 1000, 210,
                99.99, 100.01, source_digest="",
            )
            with self.assertRaisesRegex(ValueError, "SOURCE_DIGEST"):
                journal.append_tick("d1", bad, expected_previous_agg_id=9)
            with self.assertRaisesRegex(ValueError, "GAP_INVALID"):
                journal.append_gap("d1", "BTCUSDT", at_ms=2000, reason="UNKNOWN")

    def test_missing_aggregate_trade_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            journal.append_tick("d1", tick(10), expected_previous_agg_id=9)
            with self.assertRaisesRegex(ValueError, "AGG_ID_GAP"):
                journal.append_tick("d1", tick(12), expected_previous_agg_id=11)


if __name__ == "__main__":
    unittest.main()
