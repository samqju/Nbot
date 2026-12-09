import tempfile
import unittest
from pathlib import Path

from nbot.observation.v5_governance import (
    Evaluation, GovernanceLedger, PaperResult,
)


class V5GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = GovernanceLedger(Path(self.tmp.name) / "v5" / "governance.db")
        self.ledger.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    def test_candidate_requires_provenance_and_offline_pass(self):
        self.ledger.register_candidate("m1", "model-sha", "train-sha",
                                       "features-v1", "commit-1", 1000)
        bad = Evaluation("m1", "model-sha", "eval-sha", "baseline", 99, 30,
                         2.0, 3.0, -2.0, 1.0, True, True)
        with self.assertRaisesRegex(ValueError, "OFFLINE_EVALUATION_GATE_FAILED"):
            self.ledger.record_offline_evaluation(bad, 2000)
        good = Evaluation("m1", "model-sha", "eval-sha", "baseline", 100, 30,
                          2.0, 3.0, -2.0, 1.0, True, True)
        self.ledger.record_offline_evaluation(good, 2000)

    def test_paper_and_human_approval_are_separate(self):
        self.ledger.register_candidate("m1", "model-sha", "train-sha",
                                       "features-v1", "commit-1", 1000)
        ev = Evaluation("m1", "model-sha", "eval-sha", "baseline", 100, 30,
                        2.0, 3.0, -2.0, 1.0, True, True)
        ev_digest = self.ledger.record_offline_evaluation(ev, 2000)
        self.ledger.start_paper_probation("m1", "model-sha", ev_digest, 3000)
        paper = PaperResult("m1", "model-sha", 3000, 9000, 100, 30,
                            1.0, 2.0, 1.0, True)
        paper_digest = self.ledger.record_paper_result(paper, 10000)
        with self.assertRaisesRegex(ValueError, "EXPLICIT_SCOPED_UNEXPIRED_APPROVAL_REQUIRED"):
            self.ledger.authorise_live("m1", "model-sha", paper_digest, "operator",
                                       "USDT_PERPETUAL", "risk-sha", 20000, 11000, False)
        self.ledger.authorise_live("m1", "model-sha", paper_digest, "operator",
                                   "USDT_PERPETUAL", "risk-sha", 20000, 11000, True)
        self.assertIsNotNone(self.ledger.current_live_authorisation("m1", 12000))
        self.assertIsNone(self.ledger.current_live_authorisation("m1", 20000))

    def test_suspension_revokes_authority_and_no_order_path(self):
        self.ledger.register_candidate("m1", "model-sha", "train-sha",
                                       "features-v1", "commit-1", 1000)
        ev = Evaluation("m1", "model-sha", "eval-sha", "baseline", 100, 30,
                        2.0, 3.0, -2.0, 1.0, True, True)
        ed = self.ledger.record_offline_evaluation(ev, 2000)
        self.ledger.start_paper_probation("m1", "model-sha", ed, 3000)
        paper = PaperResult("m1", "model-sha", 3000, 9000, 100, 30,
                            1.0, 2.0, 1.0, True)
        pd = self.ledger.record_paper_result(paper, 10000)
        self.ledger.authorise_live("m1", "model-sha", pd, "operator",
                                   "scope", "risk", 30000, 11000, True)
        self.ledger.record_live_health("m1", "model-sha", "SUSPENDED",
                                       {"reason": "risk_limit"}, 12000)
        self.assertIsNone(self.ledger.current_live_authorisation("m1", 13000))
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            self.ledger.submit_order("BTCUSDT", "BUY")

    def test_scope_is_bound_and_approval_digest_is_model_specific(self):
        with self.assertRaisesRegex(ValueError, "CANDIDATE_PROVENANCE_REQUIRED"):
            self.ledger.register_candidate("m1", "", "train", "features", "commit", 1000)
        with self.assertRaisesRegex(ValueError, "EXPLICIT_SCOPED_UNEXPIRED_APPROVAL_REQUIRED"):
            self.ledger.authorise_live("m1", "sha", "paper", "operator", "", "risk",
                                       2000, 1000, True)


if __name__ == "__main__":
    unittest.main()
