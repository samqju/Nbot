import unittest

from nbot.observation.v5_selection import Candidate
from nbot.observation.v5_universe_scan import (
    OpenVirtualPosition, plan_whole_universe_scan,
)

EVENT = 1_800_000


def candidate(symbol, side, qualified=True, reason="NO_SETUP"):
    return Candidate(
        decision_id=f"{symbol}-{side}", symbol=symbol, side=side,
        event_open_ms=EVENT, status="QUALIFIED" if qualified else "REJECTED",
        reason="CONFIRMED" if qualified else reason, setup="BREAKOUT" if qualified else None,
        regime="UPTREND", feature_digest="a" * 64, cost_r_estimate=0.1,
        initial_stop_price=90.0, sampling_probability=0.0, qualified=qualified,
        exploration_eligible=False, universe_rank=1,
    )


class WholeUniverseScanTests(unittest.TestCase):
    def setUp(self):
        self.symbols = [f"X{i}USDT" for i in range(30)]
        self.rows = [candidate(s, side) for s in self.symbols
                     for side in ("LONG", "SHORT")]
        self.scores = {(r.symbol, r.side): float(i)
                       for i, r in enumerate(self.rows)}

    def test_selects_at_most_twenty_from_complete_universe(self):
        plan = plan_whole_universe_scan(
            event_open_ms=EVENT, eligible_symbols=self.symbols,
            evaluations=self.rows, opportunity_scores=self.scores,
            universe_digest="universe-sha",
        )
        self.assertEqual(len(plan.eligible_symbols), 30)
        self.assertEqual(len(plan.selected_new), 20)
        self.assertEqual(len(plan.rows), 60)
        self.assertEqual(plan.order_authority, "NONE")

    def test_incomplete_scan_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "COVERAGE_INCOMPLETE"):
            plan_whole_universe_scan(
                event_open_ms=EVENT, eligible_symbols=self.symbols,
                evaluations=self.rows[:-1],
                opportunity_scores={k: v for k, v in self.scores.items()
                                    if k != (self.rows[-1].symbol, self.rows[-1].side)},
                universe_digest="universe-sha",
            )

    def test_open_positions_continue_after_leaving_top_twenty(self):
        opened = OpenVirtualPosition("X0USDT", "LONG", "paper-position-1")
        plan = plan_whole_universe_scan(
            event_open_ms=EVENT, eligible_symbols=self.symbols,
            evaluations=self.rows, opportunity_scores=self.scores,
            open_positions=[opened], universe_digest="universe-sha",
        )
        self.assertIn("paper-position-1", plan.open_positions_to_continue)
        self.assertNotIn(("X0USDT", "LONG"), plan.selected_new)

    def test_rejections_remain_in_full_audit_population(self):
        rejected = [candidate("X0USDT", "SHORT", False, "BAD_COST")]
        rows = [r for r in self.rows if (r.symbol, r.side) != ("X0USDT", "SHORT")] + rejected
        scores = {k: v for k, v in self.scores.items() if k != ("X0USDT", "SHORT")}
        plan = plan_whole_universe_scan(
            event_open_ms=EVENT, eligible_symbols=self.symbols,
            evaluations=rows, opportunity_scores=scores,
            universe_digest="universe-sha",
        )
        item = next(r for r in plan.rows if (r.symbol, r.side) == ("X0USDT", "SHORT"))
        self.assertEqual(item.status, "REJECTED")
        self.assertEqual(item.reason, "BAD_COST")

    def test_hysteresis_can_retain_previous_selection_near_cutoff(self):
        scores = dict(self.scores)
        previous = [("X0USDT", "LONG")]
        scores[("X0USDT", "LONG")] = scores[("X0USDT", "SHORT")] + 0.5
        plan = plan_whole_universe_scan(
            event_open_ms=EVENT, eligible_symbols=self.symbols,
            evaluations=self.rows, opportunity_scores=scores,
            previous_selection=previous, hysteresis_margin=2.0,
            universe_digest="universe-sha",
        )
        self.assertIn(("X0USDT", "LONG"), plan.selected_new)
        self.assertIn(("X0USDT", "LONG"), plan.retained_selection)


if __name__ == "__main__":
    unittest.main()
