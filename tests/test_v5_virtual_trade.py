"""V5 qualified-decision admission and paired virtual replay bridge tests."""
from dataclasses import replace
from pathlib import Path
import tempfile
import sqlite3
import json
import unittest

from nbot.observation.v5_experience import DecisionRecord
from nbot.observation.v5_foundation import V5EvidenceStore
from nbot.observation.v5_paired_exits import HORIZON_MS, PairedTick
from nbot.observation.v5_selection import Instrument
from nbot.observation.v5_replay_journal import V5ReplayJournal
from nbot.observation.v5_funding_capture import V5FundingCaptureStore
from nbot.observation.v5_virtual_trade import (
    EntryAnchor, FundingCoverageProof, V5VirtualTradeEngine,
    build_virtual_entry, submit_order,
)

EVENT_OPEN = 300_000
DECISION_AS_OF = EVENT_OPEN + 300_000
ENTRY_TIME = DECISION_AS_OF + 500


def decision(*, decision_id="d1", symbol="BTCUSDT", side="LONG", stop=None):
    if stop is None:
        stop = 99.01 if side == "LONG" else 101.01
    return DecisionRecord(
        decision_id, EVENT_OPEN, symbol, side, "QUALIFIED",
        "SETUP_CONFIRMED", "LEVEL_BREAKOUT_V1", "UPTREND",
        "f" * 64, 0.08, stop, "SELECTOR_V5_V1",
        "u" * 64, "c" * 64, "d" * 64,
    )


def instrument(symbol="BTCUSDT"):
    return Instrument(
        symbol, 0.01, 0.001, 5.0, True, DECISION_AS_OF - 1_000,
        min_qty=0.001, max_qty=100.0, source_digest="b" * 64,
    )


def anchor(symbol="BTCUSDT"):
    return EntryAnchor(
        symbol, DECISION_AS_OF + 100, 200, 99.99, 100.01,
        100, DECISION_AS_OF + 200, DECISION_AS_OF + 300,
        100.00, "a" * 64,
    )


def proof(symbol="BTCUSDT", *, complete=True, gaps=()):
    return FundingCoverageProof(
        symbol, ENTRY_TIME - 1_000, ENTRY_TIME + HORIZON_MS,
        complete, tuple(gaps), "e" * 64,
    )


class V5VirtualTradeTests(unittest.TestCase):
    def test_virtual_entry_sizing_uses_actual_side_quote_and_frozen_stop(self):
        result = build_virtual_entry(
            decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
            decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
            risk_budget_quote=10.0,
        )
        self.assertEqual(result.entry.entry_price, 100.01)
        self.assertEqual(result.entry.initial_stop_price, 99.01)
        self.assertAlmostEqual(result.risk_quote, 10.0)
        self.assertAlmostEqual(result.entry.quantity, 10.0)
        self.assertEqual(result.entry.anchor_quote_update_id, 200)
        self.assertEqual(result.order_authority, "NONE")

    def test_short_entry_uses_bid_and_stop_above_entry(self):
        result = build_virtual_entry(
            decision(side="SHORT"), instrument(), anchor(), now_ms=ENTRY_TIME,
            decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
            risk_budget_quote=10.0,
        )
        self.assertEqual(result.entry.entry_price, 99.99)
        self.assertGreater(result.entry.initial_stop_price, result.entry.entry_price)

    def test_unqualified_stale_or_mismatched_evidence_cannot_create_entry(self):
        with self.assertRaisesRegex(ValueError, "DECISION_OR_EVIDENCE"):
            build_virtual_entry(
                replace(decision(), status="REJECTED"), instrument(), anchor(),
                now_ms=ENTRY_TIME, decision_as_of_ms=DECISION_AS_OF,
                market_refresh_digest="c" * 64, risk_budget_quote=10.0,
            )
        with self.assertRaisesRegex(ValueError, "ANCHOR_STALE"):
            build_virtual_entry(
                decision(), instrument(), replace(anchor(), quote_time_ms=DECISION_AS_OF - 1),
                now_ms=ENTRY_TIME, decision_as_of_ms=DECISION_AS_OF,
                market_refresh_digest="c" * 64, risk_budget_quote=10.0,
            )
        with self.assertRaisesRegex(ValueError, "INSTRUMENT_OR_SYMBOL"):
            build_virtual_entry(
                decision(), instrument("ETHUSDT"), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )

    def test_risk_and_notional_caps_fail_closed(self):
        from nbot.observation.v5_virtual_trade import VirtualEntryPolicy
        with self.assertRaisesRegex(ValueError, "NOTIONAL_OR_RISK"):
            build_virtual_entry(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
                policy=VirtualEntryPolicy(max_notional_quote=100.0),
            )

    def test_engine_admits_replays_persists_three_arms_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            engine = V5VirtualTradeEngine(store)
            self.assertEqual(engine.recover_after_restart(now_ms=ENTRY_TIME), 0)
            admission = engine.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            self.assertEqual(engine.active_count, 1)
            self.assertEqual(store.status()["entries"], 1)
            with self.assertRaisesRegex(ValueError, "SYMBOL_ALREADY_ENTERED_FOR_EVENT"):
                engine.admit(
                    decision(decision_id="d2", side="SHORT"), instrument(), anchor(),
                    now_ms=ENTRY_TIME, decision_as_of_ms=DECISION_AS_OF,
                    market_refresh_digest="c" * 64, risk_budget_quote=10.0,
                )
            entry_payload = store.entry_statuses()[0]["payload"]
            self.assertEqual(entry_payload["risk_budget_quote"], 10.0)
            self.assertAlmostEqual(entry_payload["risk_quote"], 10.0)
            self.assertEqual(entry_payload["entry"]["anchor_quote_update_id"], 200)
            deadline = ENTRY_TIME + HORIZON_MS
            engine.ingest(PairedTick(
                "BTCUSDT", 101, ENTRY_TIME + 1_000, ENTRY_TIME + 1_020,
                102.02, ENTRY_TIME + 900, 201, 102.01, 102.03,
                source_digest="1" * 64,
            ))
            engine.ingest(PairedTick(
                "BTCUSDT", 102, deadline, deadline + 20,
                101.41, deadline - 50, 202, 101.40, 101.42,
                source_digest="2" * 64,
            ))
            rows = engine.finalize(
                "d1", now_ms=deadline + 100, funding_events=(),
                funding_proof=proof(),
            )
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(row.status == "SCORED" for row in rows))
            self.assertEqual(engine.active_count, 0)
            self.assertEqual(store.status()["scored"], 3)
            self.assertEqual(store.entry_statuses()[0]["outcome_count"], 3)
            with self.assertRaisesRegex(ValueError, "ALREADY_ENTERED"):
                engine.admit(
                    decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                    decision_as_of_ms=DECISION_AS_OF,
                    market_refresh_digest="c" * 64, risk_budget_quote=10.0,
                )
            with sqlite3.connect(store.path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "IMMUTABLE_V5_ENTRY"):
                    db.execute("DELETE FROM v5_entries")
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                engine.submit_order()

    def test_incomplete_funding_proof_records_unscorable_not_zero_funding(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            engine = V5VirtualTradeEngine(store)
            engine.recover_after_restart(now_ms=ENTRY_TIME)
            engine.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            deadline = ENTRY_TIME + HORIZON_MS
            engine.ingest(PairedTick(
                "BTCUSDT", 101, deadline, deadline + 20,
                100.40, deadline - 50, 201, 100.39, 100.41,
                source_digest="3" * 64,
            ))
            rows = engine.finalize(
                "d1", now_ms=deadline + 100, funding_events=(),
                funding_proof=proof(complete=False, gaps=("FUNDING_RANGE_MISSING",)),
            )
            self.assertTrue(all(row.status == "UNSCORABLE" for row in rows))
            self.assertEqual({row.reason for row in rows}, {"FUNDING_COVERAGE_UNPROVEN"})
            self.assertEqual(store.status()["unscorable"], 3)

    def test_undigested_replay_event_invalidates_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            engine = V5VirtualTradeEngine(store)
            engine.recover_after_restart(now_ms=ENTRY_TIME)
            engine.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            deadline = ENTRY_TIME + HORIZON_MS
            engine.ingest(PairedTick(
                "BTCUSDT", 101, ENTRY_TIME + 1_000, ENTRY_TIME + 1_020,
                100.50, ENTRY_TIME + 900, 201, 100.49, 100.51,
                source_digest="",
            ))
            rows = engine.finalize(
                "d1", now_ms=deadline + 100, funding_events=(),
                funding_proof=proof(),
            )
            self.assertTrue(all(row.status == "UNSCORABLE" for row in rows))
            self.assertEqual({row.reason for row in rows}, {"FEED_UNCERTAIN"})

    def test_restart_marks_uncheckpointed_entry_unscorable(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            first = V5VirtualTradeEngine(store)
            first.recover_after_restart(now_ms=ENTRY_TIME)
            first.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            restarted = V5VirtualTradeEngine(store)
            self.assertEqual(restarted.recover_after_restart(now_ms=ENTRY_TIME + 1_000), 1)
            self.assertEqual(store.status()["unscorable"], 3)
            self.assertEqual(store.entry_statuses()[0]["outcome_count"], 3)

    def test_engine_caps_each_event_at_twenty_unique_symbols(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            engine = V5VirtualTradeEngine(store)
            engine.recover_after_restart(now_ms=ENTRY_TIME)
            for index in range(20):
                symbol = f"COIN{index}USDT"
                row = replace(
                    decision(decision_id=f"decision-{index}", symbol=symbol),
                    digest=f"{index + 1:064x}",
                )
                engine.admit(
                    row, instrument(symbol), anchor(symbol), now_ms=ENTRY_TIME,
                    decision_as_of_ms=DECISION_AS_OF,
                    market_refresh_digest="c" * 64, risk_budget_quote=10.0,
                )
            with self.assertRaisesRegex(RuntimeError, "EVENT_ENTRY_CAPACITY_EXCEEDED"):
                symbol = "COIN20USDT"
                row = replace(
                    decision(decision_id="decision-20", symbol=symbol),
                    digest=f"{21:064x}",
                )
                engine.admit(
                    row, instrument(symbol), anchor(symbol), now_ms=ENTRY_TIME,
                    decision_as_of_ms=DECISION_AS_OF,
                    market_refresh_digest="c" * 64, risk_budget_quote=10.0,
                )

    def test_engine_requires_explicit_restart_check_and_no_order_authority(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            engine = V5VirtualTradeEngine(store)
            with self.assertRaisesRegex(RuntimeError, "RECOVERY_CHECK_REQUIRED"):
                engine.admit(
                    decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                    decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                    risk_budget_quote=10.0,
                )
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order()


    def test_restart_rebuilds_virtual_path_from_durable_replay_events(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            first = V5VirtualTradeEngine(store, replay_journal=journal)
            self.assertEqual(first.recover_after_restart(now_ms=ENTRY_TIME), 0)
            first.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            deadline = ENTRY_TIME + HORIZON_MS
            first.ingest(PairedTick(
                "BTCUSDT", 101, ENTRY_TIME + 1_000, ENTRY_TIME + 1_020,
                102.02, ENTRY_TIME + 900, 201, 102.01, 102.03,
                source_digest="1" * 64,
            ))

            restarted = V5VirtualTradeEngine(store, replay_journal=journal)
            self.assertEqual(restarted.recover_after_restart(now_ms=ENTRY_TIME + 2_000), 1)
            self.assertEqual(restarted.active_count, 1)
            self.assertEqual(store.status()["unscorable"], 0)
            restarted.ingest(PairedTick(
                "BTCUSDT", 102, deadline, deadline + 20,
                101.41, deadline - 50, 202, 101.40, 101.42,
                source_digest="2" * 64,
            ))
            rows = restarted.finalize(
                "d1", now_ms=deadline + 100, funding_events=(),
                funding_proof=proof(),
            )
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(row.status == "SCORED" for row in rows))
            self.assertEqual(store.status()["scored"], 3)
            self.assertEqual(len(journal.replay("d1")), 2)

    def test_replay_journal_detects_feed_gap_and_invalidates_position(self):
        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            journal = V5ReplayJournal(Path(td) / "v5" / "replay.db")
            journal.initialize()
            engine = V5VirtualTradeEngine(store, replay_journal=journal)
            engine.recover_after_restart(now_ms=ENTRY_TIME)
            engine.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            engine.ingest(PairedTick(
                "BTCUSDT", 102, ENTRY_TIME + 1_000, ENTRY_TIME + 1_020,
                100.50, ENTRY_TIME + 900, 201, 100.49, 100.51,
                source_digest="3" * 64,
            ))
            events = journal.replay("d1")
            self.assertEqual([event["kind"] for event in events], ["GAP"])
            deadline = ENTRY_TIME + HORIZON_MS
            rows = engine.finalize(
                "d1", now_ms=deadline + 100, funding_events=(),
                funding_proof=proof(),
            )
            self.assertTrue(all(row.status == "UNSCORABLE" for row in rows))
            self.assertEqual({row.reason for row in rows}, {"WSS_GAP"})


    def test_engine_captures_public_funding_before_finalizing(self):
        class PublicFundingClient:
            def __init__(self, server_time):
                self.server_time = server_time
                self.requested = []
            def server_time_ms(self):
                return self.server_time
            def funding_history(self, start_ms, end_ms):
                self.requested.append((start_ms, end_ms))
                return ()

        with tempfile.TemporaryDirectory() as td:
            store = V5EvidenceStore(Path(td) / "v5" / "evidence.db")
            store.initialize()
            funding_store = V5FundingCaptureStore(Path(td) / "v5" / "funding.db")
            funding_store.initialize()
            engine = V5VirtualTradeEngine(store)
            engine.recover_after_restart(now_ms=ENTRY_TIME)
            engine.admit(
                decision(), instrument(), anchor(), now_ms=ENTRY_TIME,
                decision_as_of_ms=DECISION_AS_OF, market_refresh_digest="c" * 64,
                risk_budget_quote=10.0,
            )
            deadline = ENTRY_TIME + HORIZON_MS
            engine.ingest(PairedTick(
                "BTCUSDT", 101, ENTRY_TIME + 1_000, ENTRY_TIME + 1_020,
                102.02, ENTRY_TIME + 900, 201, 102.01, 102.03,
                source_digest="1" * 64,
            ))
            engine.ingest(PairedTick(
                "BTCUSDT", 102, deadline, deadline + 20,
                101.41, deadline - 50, 202, 101.40, 101.42,
                source_digest="2" * 64,
            ))
            client = PublicFundingClient(deadline + 2_000)
            rows = engine.capture_funding_and_finalize(
                "d1", client=client, funding_store=funding_store,
                now_ms=deadline + 100,
            )
            self.assertEqual(client.requested, [(ENTRY_TIME, deadline)])
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(row.status == "SCORED" for row in rows))
            self.assertEqual(funding_store.status()["captures"], 1)
            self.assertEqual(funding_store.status()["events"], 0)
            with sqlite3.connect(store.path) as db:
                link = db.execute(
                    "SELECT capture_digest,proof_json,evidence_digest "
                    "FROM v5_outcome_funding_links WHERE decision_id='d1'"
                ).fetchone()
            self.assertIsNotNone(link)
            with sqlite3.connect(funding_store.path) as db:
                capture = db.execute(
                    "SELECT capture_digest,proof_json FROM v5_funding_captures"
                ).fetchone()
            self.assertEqual(link[0], capture[0])
            self.assertEqual(json.loads(link[1]), json.loads(capture[1]))



if __name__ == "__main__":
    unittest.main()
