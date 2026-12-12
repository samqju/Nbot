"""Tests for the uniform all-decision counterfactual entry-plan policy."""
from dataclasses import asdict, replace
import hashlib
import json
import unittest

from nbot.observation.models import Candle, SourceCapture
from nbot.observation.v5_experience import (
    CandleBatch, CandleCoverage, DecisionBatch, DecisionRecord,
    INTERVAL_MS, LOOKBACK,
)
from nbot.observation.v5_counterfactual_capture import (
    BARS_PER_HORIZON, build_counterfactual_candle_batch,
)
from nbot.observation.v5_counterfactual_policy import (
    POLICY_ID, build_counterfactual_entry_plans,
)


def digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


def make_past(event, universe):
    first = event - (LOOKBACK - 1) * INTERVAL_MS
    candles = tuple(
        Candle("BTCUSDT", first + i * INTERVAL_MS,
               first + i * INTERVAL_MS + INTERVAL_MS - 1,
               100.0, 101.0, 99.0, 100.0, 10.0, 1000.0, 20, 6.0, 600.0)
        for i in range(LOOKBACK)
    )
    row_payload = {
        "symbol": "BTCUSDT", "status": "COMPLETE", "reason": None,
        "candles": [asdict(c) for c in candles],
    }
    coverage = CandleCoverage("BTCUSDT", "COMPLETE", None, candles, digest(row_payload))
    started = event + INTERVAL_MS - 1
    source = SourceCapture("fixture", started, started)
    payload = {
        "version": "NBOT_V5_FULL_CANDLE_EXPERIENCE_V1",
        "event_open_ms": event, "universe_digest": universe,
        "started_at_ms": started, "finished_at_ms": started,
        "source_capture": asdict(source), "coverage": [asdict(coverage)],
    }
    return CandleBatch(event, universe, started, started, source, (coverage,), digest(payload))


def make_decisions(event, universe, candle_digest):
    records = []
    for side, status in (("LONG", "QUALIFIED"), ("SHORT", "REJECTED")):
        payload = {
            "decision_id": f"BTCUSDT-{side}", "event_open_ms": event,
            "symbol": "BTCUSDT", "side": side, "status": status,
            "reason": "fixture", "setup": "TEST" if status == "QUALIFIED" else None,
            "regime": "TREND", "feature_digest": "c" * 64,
            "cost_r_estimate": 0.1 if status == "QUALIFIED" else None,
            "initial_stop_price": 99.0 if status == "QUALIFIED" else None,
            "selection_policy_id": "policy-v1", "universe_digest": universe,
            "candle_batch_digest": candle_digest,
        }
        records.append(DecisionRecord(
            payload["decision_id"], event, "BTCUSDT", side, status,
            payload["reason"], payload["setup"], payload["regime"],
            payload["feature_digest"], payload["cost_r_estimate"],
            payload["initial_stop_price"], "policy-v1", universe,
            candle_digest, digest(payload),
        ))
    payload = {
        "event_open_ms": event, "universe_digest": universe,
        "candle_batch_digest": candle_digest, "policy_id": "policy-v1",
        "records": [asdict(row) for row in records],
    }
    return DecisionBatch(event, universe, candle_digest, "policy-v1",
                         tuple(records), digest(payload))


def make_future(decisions, *, first_open=100.0, complete=True):
    asof = decisions.event_open_ms + INTERVAL_MS + 1000
    first = (asof // INTERVAL_MS + 1) * INTERVAL_MS
    stamps = tuple(first + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
    last_close = stamps[-1] + INTERVAL_MS - 1
    candles = {
        "BTCUSDT": {
            stamp: Candle(
                "BTCUSDT", stamp, stamp + INTERVAL_MS - 1,
                first_open if i == 0 else 100.0,
                max(first_open, 100.0) + 2.5,
                (95.0 if i == 0 else min(first_open, 100.0) - 0.5),
                first_open if i == 0 else 100.0,
                10.0, 1000.0, 20, 6.0, 600.0,
            )
            for i, stamp in enumerate(stamps)
        }
    } if complete else {}
    return build_counterfactual_candle_batch(
        decision_batch=decisions, decision_as_of_ms=asof,
        started_at_ms=last_close, finished_at_ms=last_close + 10,
        server_time_before_ms=last_close, server_time_after_ms=last_close + 10,
        candles_by_symbol=candles,
        errors_by_symbol={} if complete else {"BTCUSDT": "fixture missing future bars"},
    )


class V5CounterfactualEntryPolicyTests(unittest.TestCase):
    def fixtures(self, *, future_open=100.0, complete=True):
        event, universe = 15_000_000, "a" * 64
        past = make_past(event, universe)
        decisions = make_decisions(event, universe, past.digest)
        future = make_future(decisions, first_open=future_open, complete=complete)
        return decisions, past, future

    def test_same_atr_rule_creates_plans_for_qualified_and_rejected_decisions(self):
        decisions, past, future = self.fixtures()
        plans = build_counterfactual_entry_plans(decisions, past, future)
        self.assertEqual(plans.policy_id, POLICY_ID)
        self.assertEqual(len(plans.rows), 2)
        self.assertTrue(all(row.status == "PLANNED" for row in plans.rows))
        self.assertEqual([row.decision_status for row in plans.rows], ["QUALIFIED", "REJECTED"])
        self.assertEqual(plans.rows[0].entry_reference_price, plans.rows[1].entry_reference_price)
        self.assertEqual(plans.rows[0].risk_distance, plans.rows[1].risk_distance)
        self.assertAlmostEqual(plans.rows[0].stop_reference_price, 98.0)
        self.assertAlmostEqual(plans.rows[1].stop_reference_price, 102.0)
        self.assertAlmostEqual(plans.rows[0].target_reference_price, 104.0)
        self.assertAlmostEqual(plans.rows[1].target_reference_price, 96.0)
        self.assertEqual(plans.order_authority, "NONE")

    def test_gap_through_atr_stop_is_not_forced_into_a_plan(self):
        decisions, past, future = self.fixtures(future_open=97.0)
        plans = build_counterfactual_entry_plans(decisions, past, future)
        self.assertEqual([row.status for row in plans.rows], ["NO_PLAN", "PLANNED"])
        self.assertEqual(
            plans.rows[0].reason, "FUTURE_OPEN_GAPPED_THROUGH_DECISION_ATR_STOP"
        )

    def test_missing_future_coverage_remains_explicit_for_every_decision(self):
        decisions, past, future = self.fixtures(complete=False)
        plans = build_counterfactual_entry_plans(decisions, past, future)
        self.assertTrue(all(row.status == "NO_PLAN" for row in plans.rows))
        self.assertTrue(all(
            row.reason == "FUTURE_CANDLE_COVERAGE_INCOMPLETE"
            for row in plans.rows
        ))

    def test_tampered_decision_candles_or_decision_record_are_rejected(self):
        decisions, past, future = self.fixtures()
        with self.assertRaisesRegex(ValueError, "DECISION_CANDLES_MISMATCH"):
            build_counterfactual_entry_plans(decisions, replace(past, digest="f" * 64), future)
        altered_record = replace(decisions.records[0], feature_digest="9" * 64)
        altered_records = (altered_record,) + decisions.records[1:]
        payload = {
            "event_open_ms": decisions.event_open_ms,
            "universe_digest": decisions.universe_digest,
            "candle_batch_digest": decisions.candle_batch_digest,
            "policy_id": decisions.policy_id,
            "records": [asdict(row) for row in altered_records],
        }
        tampered = replace(decisions, records=altered_records, digest=digest(payload))
        with self.assertRaisesRegex(ValueError, "DECISION_RECORD_INVALID"):
            build_counterfactual_entry_plans(tampered, past, future)

    def test_no_order_authority(self):
        from nbot.observation.v5_counterfactual_policy import submit_order
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order()


    def test_all_decision_policy_simulator_walks_planned_qualified_and_rejected_rows(self):
        from nbot.observation.v5_counterfactual_policy_simulator import (
            SIMULATION_POLICY_ID, simulate_counterfactual_policy_paths,
        )
        decisions, past, future = self.fixtures()
        plans = build_counterfactual_entry_plans(decisions, past, future)
        simulation = simulate_counterfactual_policy_paths(decisions, past, future, plans)
        self.assertEqual(simulation.policy_id, SIMULATION_POLICY_ID)
        self.assertEqual(len(simulation.rows), len(decisions.records))
        self.assertEqual([row.decision_status for row in simulation.rows],
                         ["QUALIFIED", "REJECTED"])
        self.assertEqual([row.status for row in simulation.rows],
                         ["GROSS_ONLY_PENDING_COST_FUNDING_AND_MATURITY", "UNSCORABLE"])
        self.assertEqual(simulation.rows[0].gross_r, -1.0)
        self.assertEqual(simulation.rows[1].reason,
                         "AMBIGUOUS_INTRABAR_STOP_AND_TARGET")
        self.assertEqual(simulation.training_examples, ())
        self.assertEqual(simulation.order_authority, "NONE")

    def test_policy_simulator_rejects_substituted_plan_and_has_no_order_authority(self):
        from dataclasses import replace
        from nbot.observation.v5_counterfactual_policy_simulator import (
            simulate_counterfactual_policy_paths, submit_order,
        )
        decisions, past, future = self.fixtures()
        plans = build_counterfactual_entry_plans(decisions, past, future)
        changed = replace(plans.rows[0], reason="tampered")
        bad_batch = replace(plans, rows=(changed,) + plans.rows[1:])
        with self.assertRaisesRegex(ValueError, "PLAN_MISMATCH"):
            simulate_counterfactual_policy_paths(decisions, past, future, bad_batch)
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order()


if __name__ == "__main__":
    unittest.main()
