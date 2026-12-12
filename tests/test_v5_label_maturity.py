from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nbot.observation.v5_accounting import FundingSettlement
from nbot.observation.v5_funding_capture import (
    FundingCapture, V5FundingCaptureStore,
)
from nbot.observation.v5_virtual_trade import FundingCoverageProof
from nbot.observation.v5_label_maturity import (
    FINALITY_DELAY_MS, V5LabelMaturityStore, build_label_maturity_proof,
)


def digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


class V5LabelMaturityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.v5 = self.root / "v5"
        self.v5.mkdir()
        self.funding_path = self.v5 / "funding.db"
        self.capture_store = V5FundingCaptureStore(self.funding_path)
        self.capture_store.initialize()
        self.entry_ms = 1_000_000
        self.exit_ms = 2_000_000
        self.captured_ms = 2_100_000
        self.proof = FundingCoverageProof(
            symbol="BTCUSDT", coverage_start_ms=self.entry_ms,
            coverage_end_ms=self.exit_ms, complete=True, gaps=(),
            source_digest="a" * 64,
        )
        self.settlements = (
            FundingSettlement("BTCUSDT", 1_500_000, 0.0001, 50000.0),
        )
        payload = {
            "version": "NBOT_V5_FUNDING_CAPTURE_V1",
            "symbol": "BTCUSDT",
            "coverage_start_ms": self.entry_ms,
            "coverage_end_ms": self.exit_ms,
            "captured_at_ms": self.captured_ms,
            "raw_event_count": len(self.settlements),
            "settlements": [
                {"symbol": e.symbol, "time_ms": e.time_ms,
                 "rate": e.rate, "mark_price": e.mark_price}
                for e in self.settlements
            ],
            "proof": {
                "symbol": self.proof.symbol,
                "coverage_start_ms": self.proof.coverage_start_ms,
                "coverage_end_ms": self.proof.coverage_end_ms,
                "complete": self.proof.complete, "gaps": [],
                "source_digest": self.proof.source_digest,
            },
        }
        capture = FundingCapture(
            "BTCUSDT", self.entry_ms, self.exit_ms, self.captured_ms,
            self.settlements, self.proof, digest(payload), len(self.settlements),
        )
        self.capture_store.append(capture)
        self.capture_digest = capture.capture_digest
        self.accounting_digest = "b" * 64
        self.outcome_evidence_digest = "c" * 64
        self.decision_id = "decision-btc-long"

    def tearDown(self):
        self.tmp.cleanup()

    class Clock:
        def __init__(self, now_ms):
            self.values = [now_ms, now_ms]
        def server_time_ms(self):
            return self.values.pop(0)

    def build(self, now_ms):
        return build_label_maturity_proof(
            self.funding_path, self.capture_digest,
            symbol="BTCUSDT", entry_time_ms=self.entry_ms,
            exit_time_ms=self.exit_ms,
            accounting_digest=self.accounting_digest,
            outcome_evidence_digest=self.outcome_evidence_digest,
            decision_id=self.decision_id, clock_client=self.Clock(now_ms),
        )

    def test_exact_funding_capture_can_mature_after_policy_delay(self):
        proof = self.build(self.captured_ms + FINALITY_DELAY_MS)
        self.assertEqual(proof.symbol, "BTCUSDT")
        self.assertEqual(proof.decision_id, self.decision_id)
        self.assertEqual(proof.outcome_evidence_digest, self.outcome_evidence_digest)
        self.assertEqual(proof.funding_capture_digest, self.capture_digest)
        self.assertEqual(proof.mature_at_ms, self.captured_ms + FINALITY_DELAY_MS)
        self.assertEqual(proof.order_authority, "NONE")

    def test_early_label_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "V5_LABEL_NOT_MATURE"):
            self.build(self.captured_ms + FINALITY_DELAY_MS - 1)

    def test_incomplete_funding_coverage_is_rejected(self):
        bad_proof = FundingCoverageProof(
            symbol="BTCUSDT", coverage_start_ms=self.entry_ms,
            coverage_end_ms=self.exit_ms, complete=False,
            gaps=("PUBLIC_FUNDING_CAPTURE_FAILED:TimeoutError",),
            source_digest="d" * 64,
        )
        payload = {
            "version": "NBOT_V5_FUNDING_CAPTURE_V1",
            "symbol": "BTCUSDT", "coverage_start_ms": self.entry_ms,
            "coverage_end_ms": self.exit_ms, "captured_at_ms": self.captured_ms,
            "raw_event_count": 0, "settlements": [],
            "proof": {
                "symbol": bad_proof.symbol,
                "coverage_start_ms": bad_proof.coverage_start_ms,
                "coverage_end_ms": bad_proof.coverage_end_ms,
                "complete": False, "gaps": list(bad_proof.gaps),
                "source_digest": bad_proof.source_digest,
            },
        }
        bad_capture = FundingCapture(
            "BTCUSDT", self.entry_ms, self.exit_ms, self.captured_ms,
            (), bad_proof, digest(payload), 0,
        )
        self.capture_store.append(bad_capture)
        with self.assertRaisesRegex(ValueError, "V5_MATURITY_FUNDING_CAPTURE_PROOF_INVALID"):
            build_label_maturity_proof(
                self.funding_path, bad_capture.capture_digest,
                symbol="BTCUSDT", entry_time_ms=self.entry_ms,
                exit_time_ms=self.exit_ms, accounting_digest=self.accounting_digest,
                outcome_evidence_digest=self.outcome_evidence_digest,
                decision_id=self.decision_id,
                clock_client=self.Clock(self.captured_ms + FINALITY_DELAY_MS),
            )

    def test_capture_for_another_symbol_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "V5_MATURITY_FUNDING_CAPTURE_PROOF_INVALID"):
            build_label_maturity_proof(
                self.funding_path, self.capture_digest,
                symbol="ETHUSDT", entry_time_ms=self.entry_ms,
                exit_time_ms=self.exit_ms, accounting_digest=self.accounting_digest,
                outcome_evidence_digest=self.outcome_evidence_digest,
                decision_id=self.decision_id,
                clock_client=self.Clock(self.captured_ms + FINALITY_DELAY_MS),
            )

    def test_maturity_store_is_append_only_and_idempotent(self):
        proof = self.build(self.captured_ms + FINALITY_DELAY_MS)
        store = V5LabelMaturityStore(self.v5 / "maturity.db")
        store.initialize()
        self.assertEqual(store.append(proof), proof.digest)
        self.assertEqual(store.append(proof), proof.digest)
        with sqlite3.connect(store.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE v5_label_maturity_proofs SET symbol='ETHUSDT' WHERE digest=?",
                    (proof.digest,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM v5_label_maturity_proofs WHERE digest=?",
                    (proof.digest,),
                )

    def test_proof_cannot_be_stored_with_changed_digest(self):
        from dataclasses import replace
        proof = self.build(self.captured_ms + FINALITY_DELAY_MS)
        store = V5LabelMaturityStore(self.v5 / "maturity.db")
        store.initialize()
        changed = replace(proof, outcome_evidence_digest="e" * 64)
        with self.assertRaisesRegex(ValueError, "V5_MATURITY_PROOF_DIGEST_INVALID"):
            store.append(changed)


if __name__ == "__main__":
    unittest.main()
