"""Append-only durable store for uniform all-decision counterfactual paths.

This ledger is intentionally separate from the selector-based counterfactual
outcome ledger and all actual virtual-trade stores. It persists gross-only
research paths; it never creates fills, net labels, funding assumptions or
order authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from .v5_experience import DecisionBatch
from .v5_counterfactual_capture import CounterfactualCandleBatch
from .v5_counterfactual_policy import CounterfactualEntryPlanBatch
from .v5_counterfactual_policy_simulator import (
    CounterfactualPolicySimulation, VERSION as SIM_VERSION,
    SIMULATION_POLICY_ID, simulate_counterfactual_policy_paths,
)
from .v5_counterfactual_outcomes import (
    _verify_persisted_decisions, _verify_persisted_candles,
)
from .v5_counterfactual_simulator import ORDER_AUTHORITY

VERSION = "NBOT_V5_COUNTERFACTUAL_POLICY_OUTCOMES_V1"
DEFAULT_LEDGER = Path("data/observation/v5/counterfactual_policy_outcomes.db")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@contextmanager
def _read_only(path: str | Path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        yield db
    finally:
        db.close()


def _valid_digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))



def _verify_persisted_decision_candles(
    experience_path: str | Path, candles,
) -> None:
    """Require the exact decision-time candle batch in the experience ledger."""
    from .v5_experience import CandleBatch
    if not isinstance(candles, CandleBatch):
        raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_BATCH_INVALID")
    with _read_only(experience_path) as db:
        batch = db.execute(
            "SELECT event_open_ms,universe_digest,started_at_ms,finished_at_ms,"
            "complete,expected_symbols,complete_symbols,payload_json "
            "FROM candle_batches WHERE digest=?", (candles.digest,),
        ).fetchone()
        summary = {
            "event_open_ms": candles.event_open_ms,
            "universe_digest": candles.universe_digest,
            "started_at_ms": candles.started_at_ms,
            "finished_at_ms": candles.finished_at_ms,
            "source_capture": asdict(candles.source_capture),
            "digest": candles.digest, "complete": candles.complete,
            "expected_symbols": len(candles.coverage),
            "complete_symbols": len(candles.complete_symbols),
        }
        if (batch is None or batch["event_open_ms"] != candles.event_open_ms
                or batch["universe_digest"] != candles.universe_digest
                or batch["started_at_ms"] != candles.started_at_ms
                or batch["finished_at_ms"] != candles.finished_at_ms
                or batch["complete"] != int(candles.complete)
                or batch["expected_symbols"] != len(candles.coverage)
                or batch["complete_symbols"] != len(candles.complete_symbols)
                or json.loads(batch["payload_json"]) != summary):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_BATCH_NOT_PERSISTED")
        for coverage in candles.coverage:
            saved = db.execute(
                "SELECT status,reason,digest,payload_json FROM candle_coverage "
                "WHERE batch_digest=? AND symbol=?",
                (candles.digest, coverage.symbol),
            ).fetchone()
            expected_summary = {
                "symbol": coverage.symbol, "status": coverage.status,
                "reason": coverage.reason, "digest": coverage.digest,
            }
            if (saved is None or saved["status"] != coverage.status
                    or saved["reason"] != coverage.reason
                    or saved["digest"] != coverage.digest
                    or json.loads(saved["payload_json"]) != expected_summary):
                raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_COVERAGE_MISMATCH")
            rows = db.execute(
                "SELECT open_time_ms,digest,payload_json FROM candle_rows "
                "WHERE batch_digest=? AND symbol=? ORDER BY open_time_ms",
                (candles.digest, coverage.symbol),
            ).fetchall()
            expected_rows = [
                (row.open_time_ms, _digest(_canonical(asdict(row))), _canonical(asdict(row)))
                for row in coverage.candles
            ]
            if [(row["open_time_ms"], row["digest"], row["payload_json"])
                    for row in rows] != expected_rows:
                raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_ROWS_MISMATCH")
        count = db.execute(
            "SELECT COUNT(*) FROM candle_coverage WHERE batch_digest=?",
            (candles.digest,),
        ).fetchone()[0]
        if count != len(candles.coverage):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_CANDLE_COVERAGE_INVALID")

class V5CounterfactualPolicyOutcomeStore:
    """Immutable one-row-per-decision store for the all-decision policy."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_COUNTERFACTUAL_POLICY_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_cf_policy_batches(
                    digest TEXT PRIMARY KEY, version TEXT NOT NULL,
                    policy_id TEXT NOT NULL, decision_batch_digest TEXT NOT NULL,
                    decision_candle_batch_digest TEXT NOT NULL,
                    future_candle_batch_digest TEXT NOT NULL,
                    plan_batch_digest TEXT NOT NULL, decision_as_of_ms INTEGER NOT NULL,
                    row_count INTEGER NOT NULL, payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_cf_policy_outcomes(
                    batch_digest TEXT NOT NULL, decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                    decision_status TEXT NOT NULL, plan_status TEXT NOT NULL,
                    status TEXT NOT NULL, reason TEXT NOT NULL,
                    decision_digest TEXT NOT NULL, plan_digest TEXT NOT NULL,
                    context_link_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,decision_id),
                    FOREIGN KEY(batch_digest) REFERENCES v5_cf_policy_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS v5_cf_policy_batches_no_update
                  BEFORE UPDATE ON v5_cf_policy_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_POLICY_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_policy_batches_no_delete
                  BEFORE DELETE ON v5_cf_policy_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_POLICY_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_policy_outcomes_no_update
                  BEFORE UPDATE ON v5_cf_policy_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_POLICY_OUTCOME'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_policy_outcomes_no_delete
                  BEFORE DELETE ON v5_cf_policy_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_POLICY_OUTCOME'); END;
            """)

    def append(
        self, simulation: CounterfactualPolicySimulation, *,
        decision_batch: DecisionBatch, decision_candle_batch,
        future_candle_batch: CounterfactualCandleBatch,
        plan_batch: CounterfactualEntryPlanBatch,
        experience_path: str | Path, candle_path: str | Path,
    ) -> str:
        if (not isinstance(simulation, CounterfactualPolicySimulation)
                or simulation.version != SIM_VERSION
                or simulation.policy_id != SIMULATION_POLICY_ID
                or simulation.order_authority != ORDER_AUTHORITY
                or simulation.training_examples
                or simulation.decision_batch_digest != decision_batch.digest
                or simulation.decision_candle_batch_digest != decision_candle_batch.digest
                or simulation.future_candle_batch_digest != future_candle_batch.digest
                or simulation.decision_as_of_ms != future_candle_batch.decision_as_of_ms
                or not _valid_digest(plan_batch.digest)):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_OUTCOME_SOURCE_MISMATCH")
        if (not self.path.parent.is_dir() or not Path(experience_path).is_file()
                or not Path(candle_path).is_file()):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_SOURCE_LEDGER_MISSING")

        verified = simulate_counterfactual_policy_paths(
            decision_batch, decision_candle_batch, future_candle_batch, plan_batch,
        )
        if verified != simulation:
            raise ValueError("V5_COUNTERFACTUAL_POLICY_SIMULATION_RECOMPUTE_MISMATCH")
        expected_batch = {
            "version": simulation.version, "policy_id": simulation.policy_id,
            "entry_policy_id": simulation.entry_policy_id,
            "decision_batch_digest": simulation.decision_batch_digest,
            "decision_candle_batch_digest": simulation.decision_candle_batch_digest,
            "future_candle_batch_digest": simulation.future_candle_batch_digest,
            "plan_batch_digest": plan_batch.digest,
            "decision_as_of_ms": simulation.decision_as_of_ms,
            "rows": [asdict(row) for row in simulation.rows],
            "training_examples": [], "order_authority": ORDER_AUTHORITY,
        }
        if _digest(expected_batch) != simulation.digest:
            raise ValueError("V5_COUNTERFACTUAL_POLICY_SIMULATION_DIGEST_INVALID")

        _verify_persisted_decision_candles(experience_path, decision_candle_batch)
        links = _verify_persisted_decisions(experience_path, decision_batch)
        _verify_persisted_candles(candle_path, future_candle_batch)
        decisions = {row.decision_id: row for row in decision_batch.records}
        plans = {row.decision_id: row for row in plan_batch.rows}
        if (len(simulation.rows) != len(decisions)
                or {row.decision_id for row in simulation.rows} != set(decisions)):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_DECISION_COVERAGE_INVALID")

        batch_payload = {
            "version": VERSION, "simulation_version": simulation.version,
            "policy_id": simulation.policy_id,
            "decision_batch_digest": decision_batch.digest,
            "decision_candle_batch_digest": decision_candle_batch.digest,
            "future_candle_batch_digest": future_candle_batch.digest,
            "plan_batch_digest": plan_batch.digest,
            "simulation_digest": simulation.digest,
            "decision_as_of_ms": simulation.decision_as_of_ms,
            "row_count": len(simulation.rows), "order_authority": ORDER_AUTHORITY,
        }
        batch_digest = _digest(batch_payload)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            raw = _canonical(batch_payload)
            db.execute(
                "INSERT OR IGNORE INTO v5_cf_policy_batches VALUES(?,?,?,?,?,?,?,?,?,?)",
                (batch_digest, simulation.version, simulation.policy_id,
                 decision_batch.digest, decision_candle_batch.digest,
                 future_candle_batch.digest, plan_batch.digest,
                 simulation.decision_as_of_ms, len(simulation.rows), raw),
            )
            saved_batch = db.execute(
                "SELECT payload_json FROM v5_cf_policy_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if saved_batch is None or saved_batch["payload_json"] != raw:
                raise ValueError("V5_COUNTERFACTUAL_POLICY_BATCH_COLLISION")
            for result in simulation.rows:
                decision = decisions[result.decision_id]
                plan = plans[result.decision_id]
                link = links[result.decision_id]
                if (result.symbol != decision.symbol or result.side != decision.side
                        or result.decision_status != decision.status
                        or result.decision_digest != decision.digest
                        or result.plan_digest != plan.digest
                        or result.plan_status != plan.status):
                    raise ValueError("V5_COUNTERFACTUAL_POLICY_ROW_LINEAGE_MISMATCH")
                payload = asdict(result)
                row_digest = _digest({
                    "batch_digest": batch_digest,
                    "context_link_digest": link["digest"], "result": payload,
                })
                row_raw = _canonical(payload)
                values = (
                    batch_digest, result.decision_id, result.symbol, result.side,
                    result.decision_status, result.plan_status, result.status,
                    result.reason, result.decision_digest, result.plan_digest,
                    link["digest"], row_raw, row_digest,
                )
                db.execute(
                    "INSERT OR IGNORE INTO v5_cf_policy_outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                saved = db.execute(
                    "SELECT * FROM v5_cf_policy_outcomes WHERE batch_digest=? AND decision_id=?",
                    (batch_digest, result.decision_id),
                ).fetchone()
                if saved is None or tuple(saved) != values:
                    raise ValueError("V5_COUNTERFACTUAL_POLICY_OUTCOME_COLLISION")
        return batch_digest

    def rows(self, batch_digest: str) -> tuple[dict, ...]:
        if not _valid_digest(batch_digest):
            raise ValueError("V5_COUNTERFACTUAL_POLICY_BATCH_DIGEST_INVALID")
        if not self.path.is_file():
            return ()
        with self._connect() as db:
            batch = db.execute(
                "SELECT payload_json FROM v5_cf_policy_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if batch is None:
                return ()
            batch_payload = json.loads(batch["payload_json"])
            if _digest(batch_payload) != batch_digest:
                raise ValueError("V5_COUNTERFACTUAL_POLICY_BATCH_DIGEST_INVALID")
            rows = db.execute(
                "SELECT decision_id,payload_json,digest,context_link_digest "
                "FROM v5_cf_policy_outcomes WHERE batch_digest=? ORDER BY decision_id",
                (batch_digest,),
            ).fetchall()
        output = []
        for row in rows:
            result = json.loads(row["payload_json"])
            if (_digest({
                    "batch_digest": batch_digest,
                    "context_link_digest": row["context_link_digest"],
                    "result": result,
                }) != row["digest"] or result.get("decision_id") != row["decision_id"]):
                raise ValueError("V5_COUNTERFACTUAL_POLICY_ROW_DIGEST_INVALID")
            output.append(result)
        if len(output) != batch_payload["row_count"]:
            raise ValueError("V5_COUNTERFACTUAL_POLICY_ROW_COVERAGE_INVALID")
        return tuple(output)

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"batches": 0, "outcomes": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            batches = db.execute("SELECT COUNT(*) FROM v5_cf_policy_batches").fetchone()[0]
            outcomes = db.execute("SELECT COUNT(*) FROM v5_cf_policy_outcomes").fetchone()[0]
        return {"batches": batches, "outcomes": outcomes, "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_COUNTERFACTUAL_POLICY_OUTCOME_STORE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_POLICY_OUTCOME_STORE_HAS_NO_ORDER_AUTHORITY")
