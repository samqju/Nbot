"""Tests for deterministic, bounded rejected-opportunity shadow sampling."""
from dataclasses import asdict
import hashlib
import json
import unittest

from nbot.observation.v5_experience import DecisionBatch, DecisionRecord
from nbot.observation.v5_shadow_sampling import (
    MAX_SYMBOLS, build_rejected_shadow_sample, submit_order,
)


def digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()


def batch(symbol_count=27):
    rows = []
    for i in range(symbol_count):
        symbol = f"COIN{i:02d}USDT"
        for side in ("LONG", "SHORT"):
            payload = {
                "decision_id": f"{symbol}-{side}", "event_open_ms": 1000,
                "symbol": symbol, "side": side, "status": "REJECTED",
                "reason": "SCREENED_OUT", "setup": None, "regime": "SIDEWAYS",
                "feature_digest": "a" * 64, "cost_r_estimate": None,
                "initial_stop_price": None, "selection_policy_id": "screen-v1",
                "universe_digest": "b" * 64, "candle_batch_digest": "c" * 64,
            }
            rows.append(DecisionRecord(
                payload["decision_id"], payload["event_open_ms"], symbol, side,
                payload["status"], payload["reason"], payload["setup"],
                payload["regime"], payload["feature_digest"],
                payload["cost_r_estimate"], payload["initial_stop_price"],
                payload["selection_policy_id"], payload["universe_digest"],
                payload["candle_batch_digest"], digest(payload),
            ))
    payload = {
        "event_open_ms": 1000, "universe_digest": "b" * 64,
        "candle_batch_digest": "c" * 64, "policy_id": "screen-v1",
        "records": [asdict(row) for row in rows],
    }
    return DecisionBatch(1000, "b" * 64, "c" * 64, "screen-v1",
                         tuple(rows), digest(payload))


class V5RejectedShadowSampleTests(unittest.TestCase):
    def test_cap_is_unique_symbols_and_both_sides_share_one_slot(self):
        result = build_rejected_shadow_sample(batch(), cycle_id="cycle-1")
        self.assertLessEqual(len(result.selected_symbols), MAX_SYMBOLS)
        self.assertEqual(len(result.selected_symbols), 20)
        sampled = [r for r in result.rows if r.disposition == "SAMPLED"]
        self.assertEqual(len({r.symbol for r in sampled}), 20)
        self.assertEqual(len(sampled), 40)
        self.assertTrue(all(r.inclusion_probability > 0 for r in sampled))
        self.assertEqual(result.order_authority, "NONE")

    def test_deterministic_and_cycle_bound(self):
        source = batch()
        a = build_rejected_shadow_sample(source, cycle_id="cycle-1")
        b = build_rejected_shadow_sample(source, cycle_id="cycle-1")
        c = build_rejected_shadow_sample(source, cycle_id="cycle-2")
        self.assertEqual(a, b)
        self.assertNotEqual(a.digest, c.digest)

    def test_every_rejected_row_is_accounted_and_primary_symbols_excluded(self):
        source = batch(8)
        result = build_rejected_shadow_sample(
            source, cycle_id="cycle-1", already_tracked_symbols=["COIN00USDT"],
            capacity_symbols=4,
        )
        rejected = [r for r in result.rows if r.decision_status == "REJECTED"]
        self.assertEqual(len(rejected), 16)
        primary = [r for r in rejected if r.symbol == "COIN00USDT"]
        self.assertTrue(all(r.disposition == "NOT_SAMPLED" for r in primary))
        self.assertEqual(len(result.selected_symbols), 3)
        self.assertEqual(len(set(result.selected_symbols) | {"COIN00USDT"}), 4)
        self.assertTrue(all(r.disposition in {"SAMPLED", "NOT_SAMPLED"} for r in rejected))

    def test_non_rejected_rows_are_never_sampled(self):
        source = batch(1)
        changed_row = {**asdict(source.records[0]), "status": "QUALIFIED"}
        changed_payload = {
            "decision_id": changed_row["decision_id"],
            "event_open_ms": changed_row["event_open_ms"],
            "symbol": changed_row["symbol"], "side": changed_row["side"],
            "status": changed_row["status"], "reason": changed_row["reason"],
            "setup": changed_row["setup"], "regime": changed_row["regime"],
            "feature_digest": changed_row["feature_digest"],
            "cost_r_estimate": changed_row["cost_r_estimate"],
            "initial_stop_price": changed_row["initial_stop_price"],
            "selection_policy_id": changed_row["selection_policy_id"],
            "universe_digest": changed_row["universe_digest"],
            "candle_batch_digest": changed_row["candle_batch_digest"],
        }
        changed_row["digest"] = digest(changed_payload)
        qualified = source.records[0].__class__(**changed_row)
        rows = (qualified,) + source.records[1:]
        payload = {
            "event_open_ms": source.event_open_ms,
            "universe_digest": source.universe_digest,
            "candle_batch_digest": source.candle_batch_digest,
            "policy_id": source.policy_id, "records": [asdict(row) for row in rows],
        }
        changed = DecisionBatch(
            source.event_open_ms, source.universe_digest,
            source.candle_batch_digest, source.policy_id, rows, digest(payload),
        )
        result = build_rejected_shadow_sample(changed, cycle_id="cycle-1")
        self.assertEqual(result.rows[0].disposition, "NOT_ELIGIBLE")

    def test_capacity_and_order_authority_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "CAPACITY_INVALID"):
            build_rejected_shadow_sample(batch(), cycle_id="x", capacity_symbols=21)
        with self.assertRaisesRegex(ValueError, "COMBINED_CAPACITY"):
            build_rejected_shadow_sample(
                batch(8), cycle_id="cycle-2",
                already_tracked_symbols=[f"COIN{i:02d}USDT" for i in range(21)],
            )
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order()


if __name__ == "__main__":
    unittest.main()
