"""Tests for the V5 gross-only counterfactual shadow simulator."""
from dataclasses import asdict
import hashlib
import json
import unittest

from nbot.observation.models import Candle
from nbot.observation.v5_experience import DecisionBatch, DecisionRecord, INTERVAL_MS
from nbot.observation.v5_counterfactual_capture import (
    BARS_PER_HORIZON, build_counterfactual_candle_batch,
)
from nbot.observation.v5_counterfactual_simulator import (
    simulate_counterfactual_paths,
)


def digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


def make_batch(*, long_status="QUALIFIED", stop=99.0):
    event = 15_000_000
    universe, candles = "a" * 64, "b" * 64
    rows = []
    for side, status, side_stop in (
        ("LONG", long_status, stop),
        ("SHORT", "REJECTED", None),
    ):
        payload = {
            "decision_id": f"BTCUSDT-{side}", "event_open_ms": event,
            "symbol": "BTCUSDT", "side": side, "status": status,
            "reason": "fixture", "setup": "TEST" if status == "QUALIFIED" else None,
            "regime": "TREND", "feature_digest": "c" * 64,
            "cost_r_estimate": 0.1 if status == "QUALIFIED" else None,
            "initial_stop_price": side_stop, "selection_policy_id": "policy-v1",
            "universe_digest": universe, "candle_batch_digest": candles,
        }
        rows.append(DecisionRecord(
            payload["decision_id"], event, "BTCUSDT", side, status,
            payload["reason"], payload["setup"], payload["regime"],
            payload["feature_digest"], payload["cost_r_estimate"], side_stop,
            "policy-v1", universe, candles, digest(payload),
        ))
    payload = {
        "event_open_ms": event, "universe_digest": universe,
        "candle_batch_digest": candles, "policy_id": "policy-v1",
        "records": [asdict(row) for row in rows],
    }
    return DecisionBatch(event, universe, candles, "policy-v1", tuple(rows), digest(payload))


def make_candle(symbol, stamp, *, high=101.0, low=99.5, open_price=100.0, close=100.0):
    return Candle(
        symbol, stamp, stamp + INTERVAL_MS - 1, open_price, high, low, close,
        10.0, 1000.0, 20, 6.0, 600.0,
    )


def make_future(decisions, *, first_high=101.0, first_low=99.5, complete=True):
    asof = decisions.event_open_ms + INTERVAL_MS + 1000
    first = (asof // INTERVAL_MS + 1) * INTERVAL_MS
    stamps = tuple(first + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
    last_close = stamps[-1] + INTERVAL_MS - 1
    raw = {
        "BTCUSDT": {
            stamp: make_candle(
                "BTCUSDT", stamp,
                high=first_high if i == 0 else 101.0,
                low=first_low if i == 0 else 99.5,
            )
            for i, stamp in enumerate(stamps)
        }
    } if complete else {}
    return build_counterfactual_candle_batch(
        decision_batch=decisions, decision_as_of_ms=asof,
        started_at_ms=last_close, finished_at_ms=last_close + 10,
        server_time_before_ms=last_close, server_time_after_ms=last_close + 10,
        candles_by_symbol=raw,
        errors_by_symbol={} if complete else {"BTCUSDT": "fixture gap"},
    )


class V5CounterfactualSimulatorTests(unittest.TestCase):
    def test_target_path_is_gross_only_and_keeps_rejected_side(self):
        decisions = make_batch()
        future = make_future(decisions, first_high=102.5)
        result = simulate_counterfactual_paths(decisions, future)
        self.assertEqual(len(result.rows), 2)
        self.assertEqual(result.rows[0].status, "GROSS_ONLY_PENDING_COST_AND_FUNDING")
        self.assertAlmostEqual(result.rows[0].gross_r, 2.0)
        self.assertEqual(result.rows[0].reason, "TARGET_TOUCHED")
        self.assertEqual(result.rows[1].status, "NOT_SELECTED_NO_ENTRY")
        self.assertIsNone(result.rows[1].gross_r)
        self.assertEqual(result.training_examples, ())
        self.assertEqual(result.order_authority, "NONE")

    def test_same_bar_stop_and_target_is_unscorable(self):
        decisions = make_batch()
        future = make_future(decisions, first_high=102.5, first_low=98.5)
        result = simulate_counterfactual_paths(decisions, future)
        self.assertEqual(result.rows[0].status, "UNSCORABLE")
        self.assertEqual(result.rows[0].reason, "AMBIGUOUS_INTRABAR_STOP_AND_TARGET")
        self.assertIsNone(result.rows[0].gross_r)

    def test_missing_future_coverage_and_unqualified_decisions_are_not_losses(self):
        decisions = make_batch()
        future = make_future(decisions, complete=False)
        result = simulate_counterfactual_paths(decisions, future)
        self.assertEqual(result.rows[0].status, "NO_OUTCOME")
        self.assertEqual(result.rows[1].status, "NOT_SELECTED_NO_ENTRY")
        self.assertTrue(all(row.gross_r is None for row in result.rows))

    def test_missing_stop_plan_is_not_scored(self):
        decisions = make_batch(stop=None)
        future = make_future(decisions, first_high=102.5)
        result = simulate_counterfactual_paths(decisions, future)
        self.assertEqual(result.rows[0].status, "NO_ENTRY_PLAN")
        self.assertEqual(result.rows[0].reason, "INITIAL_STOP_MISSING")

    def test_tampered_candle_batch_is_rejected(self):
        decisions = make_batch()
        future = make_future(decisions)
        from dataclasses import replace
        tampered = replace(future, decision_as_of_ms=future.decision_as_of_ms + 1)
        with self.assertRaisesRegex(ValueError, "SOURCE_MISMATCH|DIGEST_INVALID"):
            simulate_counterfactual_paths(decisions, tampered)


if __name__ == "__main__":
    unittest.main()
