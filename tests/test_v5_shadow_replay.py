"""Tests for isolated quote-anchored rejected-opportunity replay."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_v5_counterfactual_outcomes import fixtures, persist_sources
from nbot.observation.v5_experience import DecisionBatch
from nbot.observation.v5_funding_capture import FundingCapture
from nbot.observation.v5_paired_exits import PairedTick
from nbot.observation.v5_shadow_sampling import build_rejected_shadow_sample
from nbot.observation.v5_shadow_sample_store import V5ShadowSampleStore
from nbot.observation.v5_shadow_replay import (
    V5RejectedShadowReplay, V5ShadowReplayStore,
)
from nbot.observation.v5_virtual_trade import FundingCoverageProof


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def rejected_batch():
    original, candles, _ = fixtures()
    records = []
    for row in original.records:
        status = "REJECTED"
        stop = 99.0 if row.side == "LONG" else 101.0
        payload = {
            "decision_id": row.decision_id, "event_open_ms": row.event_open_ms,
            "symbol": row.symbol, "side": row.side, "status": status,
            "reason": "SHADOW_TEST_REJECTED", "setup": None, "regime": row.regime,
            "feature_digest": row.feature_digest, "cost_r_estimate": None,
            "initial_stop_price": stop, "selection_policy_id": row.selection_policy_id,
            "universe_digest": row.universe_digest,
            "candle_batch_digest": row.candle_batch_digest,
        }
        from nbot.observation.v5_experience import DecisionRecord
        records.append(DecisionRecord(
            payload["decision_id"], payload["event_open_ms"], payload["symbol"],
            payload["side"], status, payload["reason"], None, payload["regime"],
            payload["feature_digest"], None, stop, payload["selection_policy_id"],
            payload["universe_digest"], payload["candle_batch_digest"], digest(payload),
        ))
    batch_payload = {
        "event_open_ms": original.event_open_ms,
        "universe_digest": original.universe_digest,
        "candle_batch_digest": original.candle_batch_digest,
        "policy_id": original.policy_id,
        "records": [asdict(row) for row in records],
    }
    batch = DecisionBatch(
        original.event_open_ms, original.universe_digest,
        original.candle_batch_digest, original.policy_id,
        tuple(records), digest(batch_payload),
    )
    return batch, candles


def tick(symbol, agg, when, bid, ask, update):
    return PairedTick(
        symbol, agg, when, when + 10, (bid + ask) / 2,
        when, update, bid, ask, f"{agg:064x}",
    )


def funding(symbol, start, end, *, complete=True):
    proof = FundingCoverageProof(
        symbol, start, end, complete, () if complete else ("FUNDING_GAP",), "a" * 64,
    )
    payload = {
        "version": "NBOT_V5_FUNDING_CAPTURE_V1", "symbol": symbol,
        "coverage_start_ms": start, "coverage_end_ms": end,
        "captured_at_ms": end + 100, "raw_event_count": 0,
        "settlements": [], "proof": asdict(proof),
    }
    return FundingCapture(
        symbol, start, end, end + 100, (), proof, digest(payload), 0,
    )


class V5RejectedShadowReplayTests(unittest.TestCase):
    def setup_replay(self, root):
        decisions, candles = rejected_batch()
        experience, _ = persist_sources(root, decisions, candles)
        sample_store = V5ShadowSampleStore(root / "v5" / "sample.db")
        sample_store.initialize()
        manifest = build_rejected_shadow_sample(decisions, cycle_id="shadow-cycle-1")
        batch_digest = sample_store.append(
            manifest, decision_batch=decisions, experience_path=experience,
        )
        replay = V5RejectedShadowReplay(
            sample_store=sample_store, sample_batch_digest=batch_digest,
            manifest=manifest, decision_batch=decisions,
        )
        return decisions, manifest, batch_digest, replay

    def test_quote_anchored_long_and_short_use_executable_sides_and_funding(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            decisions, manifest, batch_digest, replay = self.setup_replay(root)
            event = decisions.event_open_ms
            replay.ingest(tick("BTCUSDT", 10, event + 100, 99.9, 100.1, 1))
            replay.ingest(tick("BTCUSDT", 11, event + 200, 102.3, 102.5, 2))
            rows = {}
            for decision in decisions.records:
                rows[decision.side] = replay.finalize(
                    decision.decision_id,
                    funding=funding("BTCUSDT", event + 100, event + 200),
                    now_ms=event + 300,
                )
            long, short = rows["LONG"], rows["SHORT"]
            self.assertEqual(long.status, "OBSERVED_GROSS_ONLY")
            self.assertEqual(long.entry_price, 100.1)  # LONG enters at ask
            self.assertEqual(long.exit_price, 102.3)   # LONG exits at bid
            self.assertEqual(long.exit_reason, "TARGET")
            self.assertGreaterEqual(long.gross_r, 2.0)
            self.assertEqual(short.status, "OBSERVED_GROSS_ONLY")
            self.assertEqual(short.entry_price, 99.9)  # SHORT enters at bid
            self.assertEqual(short.exit_price, 102.5)  # SHORT exits at ask
            self.assertEqual(short.exit_reason, "STOP")
            self.assertLess(short.gross_r, 0)
            self.assertIsNone(long.fees_adjusted_r)
            self.assertIsNone(long.training_label)
            self.assertEqual(long.sample_batch_digest, batch_digest)
            self.assertEqual(long.sample_manifest_digest, manifest.digest)

            ledger = V5ShadowReplayStore(root / "v5" / "shadow_replay.db")
            ledger.initialize()
            ledger.append(long)
            ledger.append(short)
            self.assertEqual(ledger.status()["outcomes"], 2)
            self.assertEqual(len(ledger.rows()), 2)
            with sqlite3.connect(ledger.path) as db:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM v5_shadow_replay_outcomes")
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                replay.submit_order()

    def test_feed_gap_makes_sampled_shadow_path_unscorable(self):
        with tempfile.TemporaryDirectory() as td:
            decisions, _, _, replay = self.setup_replay(Path(td))
            event = decisions.event_open_ms
            replay.ingest(tick("BTCUSDT", 10, event + 100, 99.9, 100.1, 1))
            replay.invalidate_symbol("BTCUSDT", reason="WSS_DISCONNECTED")
            result = replay.finalize(
                decisions.records[0].decision_id, now_ms=event + 200,
            )
            self.assertEqual(result.status, "UNSCORABLE")
            self.assertEqual(result.reason, "WSS_DISCONNECTED")
            self.assertIsNone(result.gross_r)

    def test_aggtrade_gap_and_stale_quote_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            decisions, _, _, replay = self.setup_replay(Path(td))
            event = decisions.event_open_ms
            replay.ingest(tick("BTCUSDT", 10, event + 100, 99.9, 100.1, 1))
            replay.ingest(tick("BTCUSDT", 12, event + 200, 99.8, 100.0, 2))
            result = replay.finalize(
                decisions.records[0].decision_id, now_ms=event + 300,
            )
            self.assertEqual(result.status, "UNSCORABLE")
            self.assertEqual(result.reason, "AGGTRADE_OR_QUOTE_SEQUENCE_GAP")

    def test_missing_funding_is_not_zero_and_never_scores(self):
        with tempfile.TemporaryDirectory() as td:
            decisions, _, _, replay = self.setup_replay(Path(td))
            event = decisions.event_open_ms
            replay.ingest(tick("BTCUSDT", 10, event + 100, 99.9, 100.1, 1))
            replay.ingest(tick("BTCUSDT", 11, event + 200, 102.3, 102.5, 2))
            result = replay.finalize(
                decisions.records[0].decision_id,
                funding=funding("BTCUSDT", event + 100, event + 200, complete=False),
                now_ms=event + 300,
            )
            self.assertEqual(result.status, "UNSCORABLE")
            self.assertEqual(result.reason, "FUNDING_PROOF_INCOMPLETE_OR_MISMATCHED")
            self.assertIsNone(result.gross_r)

    def test_quote_before_decision_cannot_anchor_entry(self):
        with tempfile.TemporaryDirectory() as td:
            decisions, _, _, replay = self.setup_replay(Path(td))
            event = decisions.event_open_ms
            bad = PairedTick(
                "BTCUSDT", 10, event + 100, event + 110, 100.0,
                event - 1, 1, 99.9, 100.1, "1" * 64,
            )
            replay.ingest(bad)
            result = replay.finalize(
                decisions.records[0].decision_id, now_ms=event + 200,
            )
            self.assertEqual(result.status, "UNSCORABLE")
            self.assertEqual(result.reason, "ENTRY_QUOTE_PREDATES_DECISION")

    def test_sample_store_and_replay_store_have_no_order_authority(self):
        with tempfile.TemporaryDirectory() as td:
            decisions, _, _, replay = self.setup_replay(Path(td))
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                replay.submit_order()
            ledger = V5ShadowReplayStore(Path(td) / "v5" / "shadow_replay.db")
            ledger.initialize()
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                ledger.submit_order()


if __name__ == "__main__":
    unittest.main()
