"""V5 full-universe counterfactual future-candle capture tests."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from nbot.observation.models import Candle
from nbot.observation.v5_experience import DecisionBatch, DecisionRecord
from nbot.observation.v5_counterfactual_capture import (
    BARS_PER_HORIZON, HORIZON_MS, INTERVAL_MS,
    V5CounterfactualCandleStore, build_counterfactual_candle_batch,
)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def make_decisions():
    event = 15_000_000
    universe_digest, candle_digest = "a" * 64, "b" * 64
    rows = []
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for side in ("LONG", "SHORT"):
            payload = {
                "decision_id": f"{symbol}-{side}", "event_open_ms": event,
                "symbol": symbol, "side": side, "status": "REJECTED",
                "reason": "fixture", "setup": None, "regime": "NOT_EVALUATED",
                "feature_digest": "c" * 64, "cost_r_estimate": None,
                "initial_stop_price": None, "selection_policy_id": "policy-v1",
                "universe_digest": universe_digest, "candle_batch_digest": candle_digest,
            }
            rows.append(DecisionRecord(
                payload["decision_id"], event, symbol, side, "REJECTED",
                "fixture", None, "NOT_EVALUATED", "c" * 64, None, None,
                "policy-v1", universe_digest, candle_digest, digest(payload),
            ))
    payload = {
        "event_open_ms": event, "universe_digest": universe_digest,
        "candle_batch_digest": candle_digest, "policy_id": "policy-v1",
        "records": [asdict(row) for row in rows],
    }
    return DecisionBatch(event, universe_digest, candle_digest, "policy-v1",
                         tuple(rows), digest(payload))


def make_candle(symbol, open_ms):
    return Candle(
        symbol, open_ms, open_ms + INTERVAL_MS - 1,
        100.0, 101.0, 99.0, 100.5, 10.0, 1000.0,
        20, 6.0, 600.0,
    )


class V5CounterfactualCaptureTests(unittest.TestCase):
    def test_full_universe_future_window_and_incomplete_symbol_are_preserved(self):
        decisions = make_decisions()
        decision_as_of = decisions.event_open_ms + INTERVAL_MS + 1_000
        first = (decision_as_of // INTERVAL_MS + 1) * INTERVAL_MS
        times = tuple(first + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
        last_close = times[-1] + INTERVAL_MS - 1
        rows = {
            "BTCUSDT": {stamp: make_candle("BTCUSDT", stamp) for stamp in times},
        }
        batch = build_counterfactual_candle_batch(
            decision_batch=decisions, decision_as_of_ms=decision_as_of,
            started_at_ms=last_close, finished_at_ms=last_close + 10,
            server_time_before_ms=last_close, server_time_after_ms=last_close + 10,
            candles_by_symbol=rows, errors_by_symbol={"ETHUSDT": "simulated fetch failure"},
        )
        self.assertEqual(batch.complete_symbols, ("BTCUSDT",))
        self.assertEqual(batch.incomplete_symbols, ("ETHUSDT",))
        self.assertEqual(len(batch.coverage[0].candles), 48)
        self.assertGreater(batch.first_future_open_ms, decision_as_of)

        with tempfile.TemporaryDirectory() as td:
            store = V5CounterfactualCandleStore(Path(td) / "v5" / "counterfactual.db")
            store.initialize()
            self.assertEqual(store.append(batch, decision_batch=decisions), batch.digest)
            status = store.status()
            self.assertEqual(status["batches"], 1)
            self.assertEqual(status["coverage_rows"], 2)
            self.assertEqual(status["candles"], 48)
            self.assertEqual(status["order_authority"], "NONE")

    def test_capture_rejects_immature_window_and_wrong_symbol_rows(self):
        decisions = make_decisions()
        decision_as_of = decisions.event_open_ms + INTERVAL_MS + 1_000
        first = (decision_as_of // INTERVAL_MS + 1) * INTERVAL_MS
        times = tuple(first + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
        last_close = times[-1] + INTERVAL_MS - 1
        good = {stamp: make_candle("BTCUSDT", stamp) for stamp in times}
        with self.assertRaisesRegex(ValueError, "CAPTURE_WINDOW"):
            build_counterfactual_candle_batch(
                decision_batch=decisions, decision_as_of_ms=decision_as_of,
                started_at_ms=last_close - 1, finished_at_ms=last_close,
                server_time_before_ms=last_close - 1, server_time_after_ms=last_close,
                candles_by_symbol={"BTCUSDT": good}, errors_by_symbol={"ETHUSDT": "gap"},
            )
        wrong = dict(good)
        wrong[times[0]] = make_candle("ETHUSDT", times[0])
        batch = build_counterfactual_candle_batch(
            decision_batch=decisions, decision_as_of_ms=decision_as_of,
            started_at_ms=last_close, finished_at_ms=last_close + 1,
            server_time_before_ms=last_close, server_time_after_ms=last_close + 1,
            candles_by_symbol={"BTCUSDT": wrong}, errors_by_symbol={"ETHUSDT": "gap"},
        )
        self.assertEqual(batch.coverage[0].status, "INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
