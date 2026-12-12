"""Tests for durable V5 counterfactual outcomes and evidence lineage."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nbot.observation.models import Candle
from nbot.observation.v5_experience import (
    CandleBatch, CandleCoverage, DecisionBatch, DecisionRecord,
    INTERVAL_MS, LOOKBACK,
)
from nbot.observation.models import SourceCapture
from nbot.observation.v5_counterfactual_capture import (
    BARS_PER_HORIZON, build_counterfactual_candle_batch,
)
from nbot.observation.v5_counterfactual_simulator import simulate_counterfactual_paths
from nbot.observation.v5_counterfactual_outcomes import V5CounterfactualOutcomeStore
from nbot.observation.v5_counterfactual_policy import build_counterfactual_entry_plans
from nbot.observation.v5_counterfactual_policy_simulator import simulate_counterfactual_policy_paths
from nbot.observation.v5_counterfactual_policy_outcomes import V5CounterfactualPolicyOutcomeStore


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def fixtures():
    event = 15_000_000
    universe_digest = "a" * 64
    first_past = event - (LOOKBACK - 1) * INTERVAL_MS
    past_rows = tuple(
        Candle("BTCUSDT", first_past + i * INTERVAL_MS,
               first_past + i * INTERVAL_MS + INTERVAL_MS - 1,
               100.0, 101.0, 99.0, 100.0, 10.0, 1000.0, 20, 6.0, 600.0)
        for i in range(LOOKBACK)
    )
    coverage_payload = {
        "symbol": "BTCUSDT", "status": "COMPLETE", "reason": None,
        "candles": [asdict(row) for row in past_rows],
    }
    past_coverage = CandleCoverage(
        "BTCUSDT", "COMPLETE", None, past_rows, digest(coverage_payload),
    )
    capture_time = event + INTERVAL_MS - 1
    source = SourceCapture("fixture", capture_time, capture_time)
    past_payload = {
        "version": "NBOT_V5_FULL_CANDLE_EXPERIENCE_V1",
        "event_open_ms": event, "universe_digest": universe_digest,
        "started_at_ms": capture_time, "finished_at_ms": capture_time,
        "source_capture": asdict(source), "coverage": [asdict(past_coverage)],
    }
    candle_digest = digest(past_payload)
    records = []
    for side, status, stop in (("LONG", "QUALIFIED", 99.0), ("SHORT", "REJECTED", None)):
        payload = {
            "decision_id": f"BTCUSDT-{side}", "event_open_ms": event,
            "symbol": "BTCUSDT", "side": side, "status": status,
            "reason": "fixture", "setup": "TEST" if status == "QUALIFIED" else None,
            "regime": "TREND", "feature_digest": "c" * 64,
            "cost_r_estimate": 0.1 if status == "QUALIFIED" else None,
            "initial_stop_price": stop, "selection_policy_id": "policy-v1",
            "universe_digest": universe_digest, "candle_batch_digest": candle_digest,
        }
        records.append(DecisionRecord(
            payload["decision_id"], event, "BTCUSDT", side, status, payload["reason"],
            payload["setup"], payload["regime"], payload["feature_digest"],
            payload["cost_r_estimate"], stop, "policy-v1", universe_digest,
            candle_digest, digest(payload),
        ))
    batch_payload = {
        "event_open_ms": event, "universe_digest": universe_digest,
        "candle_batch_digest": candle_digest, "policy_id": "policy-v1",
        "records": [asdict(row) for row in records],
    }
    decisions = DecisionBatch(
        event, universe_digest, candle_digest, "policy-v1",
        tuple(records), digest(batch_payload),
    )

    asof = event + INTERVAL_MS + 1000
    first = (asof // INTERVAL_MS + 1) * INTERVAL_MS
    stamps = [first + i * INTERVAL_MS for i in range(BARS_PER_HORIZON)]
    last_close = stamps[-1] + INTERVAL_MS - 1
    future = {
        stamp: Candle(
            "BTCUSDT", stamp, stamp + INTERVAL_MS - 1, 100.0,
            102.5 if i == 0 else 101.0, 99.5, 100.0,
            10.0, 1000.0, 20, 6.0, 600.0,
        )
        for i, stamp in enumerate(stamps)
    }
    candles = build_counterfactual_candle_batch(
        decision_batch=decisions, decision_as_of_ms=asof,
        started_at_ms=last_close, finished_at_ms=last_close + 10,
        server_time_before_ms=last_close, server_time_after_ms=last_close + 10,
        candles_by_symbol={"BTCUSDT": future}, errors_by_symbol={},
    )
    simulation = simulate_counterfactual_paths(decisions, candles)
    return decisions, candles, simulation


def persist_sources(root, decisions, candles):
    experience = root / "experience.db"
    with sqlite3.connect(experience) as db:
        db.executescript("""
            CREATE TABLE candle_batches(
                digest TEXT PRIMARY KEY,event_open_ms INTEGER,universe_digest TEXT,
                started_at_ms INTEGER,finished_at_ms INTEGER,complete INTEGER,
                expected_symbols INTEGER,complete_symbols INTEGER,payload_json TEXT
            );
            CREATE TABLE candle_coverage(
                batch_digest TEXT,symbol TEXT,status TEXT,reason TEXT,digest TEXT,payload_json TEXT,
                PRIMARY KEY(batch_digest,symbol)
            );
            CREATE TABLE candle_rows(
                batch_digest TEXT,symbol TEXT,open_time_ms INTEGER,digest TEXT,payload_json TEXT,
                PRIMARY KEY(batch_digest,symbol,open_time_ms)
            );
            CREATE TABLE decision_batches(
                digest TEXT PRIMARY KEY,event_open_ms INTEGER,universe_digest TEXT,
                candle_batch_digest TEXT,policy_id TEXT,record_count INTEGER,payload_json TEXT
            );
            CREATE TABLE decision_records(
                batch_digest TEXT,decision_id TEXT,symbol TEXT,side TEXT,status TEXT,
                digest TEXT,payload_json TEXT,PRIMARY KEY(batch_digest,decision_id)
            );
            CREATE TABLE decision_context_links(
                batch_digest TEXT,decision_id TEXT,context_kind TEXT,
                context_batch_digest TEXT,context_record_digest TEXT,digest TEXT,payload_json TEXT,
                PRIMARY KEY(batch_digest,decision_id)
            );
        """)
        event = decisions.event_open_ms
        first_past = event - (LOOKBACK - 1) * INTERVAL_MS
        past_rows = tuple(
            Candle("BTCUSDT", first_past + i * INTERVAL_MS,
                   first_past + i * INTERVAL_MS + INTERVAL_MS - 1,
                   100.0, 101.0, 99.0, 100.0, 10.0, 1000.0, 20, 6.0, 600.0)
            for i in range(LOOKBACK)
        )
        cov_payload = {"symbol":"BTCUSDT","status":"COMPLETE","reason":None,
                       "candles":[asdict(row) for row in past_rows]}
        past_cov = CandleCoverage("BTCUSDT","COMPLETE",None,past_rows,digest(cov_payload))
        stamp = event + INTERVAL_MS - 1
        source = SourceCapture("fixture",stamp,stamp)
        past_payload = {
            "version":"NBOT_V5_FULL_CANDLE_EXPERIENCE_V1",
            "event_open_ms":event,"universe_digest":decisions.universe_digest,
            "started_at_ms":stamp,"finished_at_ms":stamp,
            "source_capture":asdict(source),"coverage":[asdict(past_cov)],
        }
        past_digest = digest(past_payload)
        assert past_digest == decisions.candle_batch_digest
        past_summary = {
            "event_open_ms":event,"universe_digest":decisions.universe_digest,
            "started_at_ms":stamp,"finished_at_ms":stamp,
            "source_capture":asdict(source),"digest":past_digest,
            "complete":True,"expected_symbols":1,"complete_symbols":1,
        }
        db.execute("INSERT INTO candle_batches VALUES(?,?,?,?,?,?,?,?,?)",(
            past_digest,event,decisions.universe_digest,stamp,stamp,1,1,1,
            canonical(past_summary),
        ))
        db.execute("INSERT INTO candle_coverage VALUES(?,?,?,?,?,?)",(
            past_digest,"BTCUSDT","COMPLETE",None,past_cov.digest,
            canonical({"symbol":"BTCUSDT","status":"COMPLETE","reason":None,
                       "digest":past_cov.digest}),
        ))
        for candle in past_rows:
            db.execute("INSERT INTO candle_rows VALUES(?,?,?,?,?)",(
                past_digest,"BTCUSDT",candle.open_time_ms,digest(canonical(asdict(candle))),
                canonical(asdict(candle)),
            ))
        summary = {
            "event_open_ms": decisions.event_open_ms,
            "universe_digest": decisions.universe_digest,
            "candle_batch_digest": decisions.candle_batch_digest,
            "policy_id": decisions.policy_id, "digest": decisions.digest,
            "record_count": len(decisions.records),
        }
        db.execute(
            "INSERT INTO decision_batches VALUES(?,?,?,?,?,?,?)",
            (decisions.digest, decisions.event_open_ms, decisions.universe_digest,
             decisions.candle_batch_digest, decisions.policy_id, len(decisions.records),
             canonical(summary)),
        )
        for decision in decisions.records:
            db.execute(
                "INSERT INTO decision_records VALUES(?,?,?,?,?,?,?)",
                (decisions.digest, decision.decision_id, decision.symbol, decision.side,
                 decision.status, decision.digest, canonical(asdict(decision))),
            )
            link_payload = {
                "decision_batch_digest": decisions.digest,
                "decision_id": decision.decision_id,
                "event_open_ms": decision.event_open_ms,
                "symbol": decision.symbol, "side": decision.side,
                "decision_digest": decision.digest,
                "context_kind": "UNIVERSE_SNAPSHOT",
                "context_batch_digest": decisions.universe_digest,
                "context_record_digest": "d" * 64,
            }
            db.execute(
                "INSERT INTO decision_context_links VALUES(?,?,?,?,?,?,?)",
                (decisions.digest, decision.decision_id, "UNIVERSE_SNAPSHOT",
                 decisions.universe_digest, "d" * 64, digest(link_payload),
                 canonical(link_payload)),
            )

    candle_path = root / "counterfactual.db"
    with sqlite3.connect(candle_path) as db:
        db.executescript("""
            CREATE TABLE v5_counterfactual_batches(
                digest TEXT PRIMARY KEY,event_open_ms INTEGER,decision_batch_digest TEXT,
                universe_digest TEXT,payload_json TEXT
            );
            CREATE TABLE v5_counterfactual_coverage(
                batch_digest TEXT,symbol TEXT,status TEXT,reason TEXT,digest TEXT,payload_json TEXT,
                PRIMARY KEY(batch_digest,symbol)
            );
            CREATE TABLE v5_counterfactual_candles(
                batch_digest TEXT,symbol TEXT,open_time_ms INTEGER,digest TEXT,payload_json TEXT,
                PRIMARY KEY(batch_digest,symbol,open_time_ms)
            );
        """)
        summary = {
            "version": candles.version, "event_open_ms": candles.event_open_ms,
            "decision_as_of_ms": candles.decision_as_of_ms,
            "first_future_open_ms": candles.first_future_open_ms,
            "decision_batch_digest": candles.decision_batch_digest,
            "universe_digest": candles.universe_digest,
            "started_at_ms": candles.started_at_ms, "finished_at_ms": candles.finished_at_ms,
            "server_time_before_ms": candles.server_time_before_ms,
            "server_time_after_ms": candles.server_time_after_ms,
            "digest": candles.digest, "record_count": len(candles.coverage),
        }
        db.execute(
            "INSERT INTO v5_counterfactual_batches VALUES(?,?,?,?,?)",
            (candles.digest, candles.event_open_ms, candles.decision_batch_digest,
             candles.universe_digest, canonical(summary)),
        )
        for coverage in candles.coverage:
            coverage_summary = {
                "symbol": coverage.symbol, "status": coverage.status,
                "reason": coverage.reason, "digest": coverage.digest,
                "candle_count": len(coverage.candles),
            }
            db.execute(
                "INSERT INTO v5_counterfactual_coverage VALUES(?,?,?,?,?,?)",
                (candles.digest, coverage.symbol, coverage.status, coverage.reason,
                 coverage.digest, canonical(coverage_summary)),
            )
            for candle in coverage.candles:
                db.execute(
                    "INSERT INTO v5_counterfactual_candles VALUES(?,?,?,?,?)",
                    (candles.digest, candle.symbol, candle.open_time_ms,
                     digest(asdict(candle)), canonical(asdict(candle))),
                )
    return experience, candle_path


class V5CounterfactualOutcomeStoreTests(unittest.TestCase):
    def test_persists_one_immutable_lineage_bound_row_per_decision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "v5"
            root.mkdir()
            decisions, candles, simulation = fixtures()
            experience, candle_path = persist_sources(root, decisions, candles)
            store = V5CounterfactualOutcomeStore(root / "outcomes.db")
            store.initialize()
            batch_digest = store.append(
                simulation, decision_batch=decisions, candle_batch=candles,
                experience_path=experience, candle_path=candle_path,
            )
            self.assertEqual(len(store.rows(batch_digest)), len(decisions.records))
            self.assertEqual(store.status()["outcomes"], 2)
            self.assertEqual(store.append(
                simulation, decision_batch=decisions, candle_batch=candles,
                experience_path=experience, candle_path=candle_path,
            ), batch_digest)
            self.assertEqual(store.status()["batches"], 1)
            with sqlite3.connect(store.path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "IMMUTABLE_V5_CF_OUTCOME"):
                    db.execute("DELETE FROM v5_cf_outcomes")
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                store.submit_order()

    def test_missing_decision_context_link_blocks_persistence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "v5"
            root.mkdir()
            decisions, candles, simulation = fixtures()
            experience, candle_path = persist_sources(root, decisions, candles)
            with sqlite3.connect(experience) as db:
                db.execute("DELETE FROM decision_context_links WHERE decision_id=?",
                           (decisions.records[0].decision_id,))
            store = V5CounterfactualOutcomeStore(root / "outcomes.db")
            store.initialize()
            with self.assertRaisesRegex(ValueError, "CONTEXT_LINK_MISSING"):
                store.append(
                    simulation, decision_batch=decisions, candle_batch=candles,
                    experience_path=experience, candle_path=candle_path,
                )

    def test_tampered_simulation_and_missing_persisted_candles_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "v5"
            root.mkdir()
            decisions, candles, simulation = fixtures()
            experience, candle_path = persist_sources(root, decisions, candles)
            store = V5CounterfactualOutcomeStore(root / "outcomes.db")
            store.initialize()
            altered_row = replace(simulation.rows[0], reason="tampered")
            altered = replace(simulation, rows=(altered_row,) + simulation.rows[1:])
            with self.assertRaisesRegex(ValueError, "SIMULATION_DIGEST_INVALID"):
                store.append(
                    altered, decision_batch=decisions, candle_batch=candles,
                    experience_path=experience, candle_path=candle_path,
                )
            with sqlite3.connect(candle_path) as db:
                db.execute("DELETE FROM v5_counterfactual_candles WHERE symbol='BTCUSDT' "
                           "AND open_time_ms=(SELECT MIN(open_time_ms) "
                           "FROM v5_counterfactual_candles)")
            with self.assertRaisesRegex(ValueError, "CANDLE_ROWS_LINEAGE_MISMATCH"):
                store.append(
                    simulation, decision_batch=decisions, candle_batch=candles,
                    experience_path=experience, candle_path=candle_path,
                )


    def test_separate_policy_outcome_store_persists_every_decision_immutably(self):
        from nbot.observation.v5_experience import CandleBatch
        decisions, candles, _ = fixtures()
        event = decisions.event_open_ms
        first_past = event - (LOOKBACK - 1) * INTERVAL_MS
        past_rows = tuple(
            Candle("BTCUSDT", first_past + i * INTERVAL_MS,
                   first_past + i * INTERVAL_MS + INTERVAL_MS - 1,
                   100.0, 101.0, 99.0, 100.0, 10.0, 1000.0, 20, 6.0, 600.0)
            for i in range(LOOKBACK)
        )
        cov_payload = {"symbol":"BTCUSDT","status":"COMPLETE","reason":None,
                       "candles":[asdict(row) for row in past_rows]}
        past_cov = CandleCoverage("BTCUSDT","COMPLETE",None,past_rows,digest(cov_payload))
        stamp = event + INTERVAL_MS - 1
        source = SourceCapture("fixture",stamp,stamp)
        past_payload = {
            "version":"NBOT_V5_FULL_CANDLE_EXPERIENCE_V1",
            "event_open_ms":event,"universe_digest":decisions.universe_digest,
            "started_at_ms":stamp,"finished_at_ms":stamp,
            "source_capture":asdict(source),"coverage":[asdict(past_cov)],
        }
        past = CandleBatch(event,decisions.universe_digest,stamp,stamp,source,
                           (past_cov,),digest(past_payload))
        plans = build_counterfactual_entry_plans(decisions,past,candles)
        simulation = simulate_counterfactual_policy_paths(decisions,past,candles,plans)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "v5"
            root.mkdir()
            experience, candle_path = persist_sources(root, decisions, candles)
            store = V5CounterfactualPolicyOutcomeStore(root / "policy_outcomes.db")
            store.initialize()
            batch = store.append(
                simulation, decision_batch=decisions, decision_candle_batch=past,
                future_candle_batch=candles, plan_batch=plans,
                experience_path=experience, candle_path=candle_path,
            )
            rows = store.rows(batch)
            self.assertEqual(len(rows), len(decisions.records))
            self.assertEqual({row["decision_status"] for row in rows},
                             {"QUALIFIED", "REJECTED"})
            self.assertEqual(store.status()["outcomes"], 2)
            self.assertEqual(store.append(
                simulation, decision_batch=decisions, decision_candle_batch=past,
                future_candle_batch=candles, plan_batch=plans,
                experience_path=experience, candle_path=candle_path,
            ), batch)
            with sqlite3.connect(store.path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError,"IMMUTABLE_V5_CF_POLICY_OUTCOME"):
                    db.execute("DELETE FROM v5_cf_policy_outcomes")
            with self.assertRaisesRegex(RuntimeError,"NO_ORDER_AUTHORITY"):
                store.submit_order()


if __name__ == "__main__":
    unittest.main()
