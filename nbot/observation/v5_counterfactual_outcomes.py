"""Durable, lineage-checked ledger for V5 counterfactual shadow outcomes.

The ledger is research-only. It accepts only simulations whose complete decision
batch and future-candle batch are already persisted, and requires an immutable
point-in-time context link for every decision. It does not create fills, costs,
funding evidence, labels, or order authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from .v5_counterfactual_capture import CounterfactualCandleBatch
from .v5_counterfactual_simulator import (
    CounterfactualSimulation, ORDER_AUTHORITY,
    POLICY_ID, VERSION as SIMULATOR_VERSION,
)
from .v5_experience import DecisionBatch

VERSION = "NBOT_V5_COUNTERFACTUAL_OUTCOMES_V1"
DEFAULT_LEDGER = Path("data/observation/v5/counterfactual_outcomes.db")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@contextmanager
def _read_only(path: str | Path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _verify_persisted_decisions(
    experience_path: str | Path, decisions: DecisionBatch,
) -> dict[str, sqlite3.Row]:
    with _read_only(experience_path) as db:
        batch = db.execute(
            "SELECT event_open_ms,universe_digest,candle_batch_digest,policy_id,"
            "record_count,payload_json FROM decision_batches WHERE digest=?",
            (decisions.digest,),
        ).fetchone()
        if batch is None:
            raise ValueError("V5_COUNTERFACTUAL_DECISION_BATCH_NOT_PERSISTED")
        persisted_record_count = db.execute(
            "SELECT COUNT(*) FROM decision_records WHERE batch_digest=?",
            (decisions.digest,),
        ).fetchone()[0]
        if persisted_record_count != len(decisions.records):
            raise ValueError("V5_COUNTERFACTUAL_DECISION_RECORD_COVERAGE_INVALID")
        expected_summary = {
            "event_open_ms": decisions.event_open_ms,
            "universe_digest": decisions.universe_digest,
            "candle_batch_digest": decisions.candle_batch_digest,
            "policy_id": decisions.policy_id,
            "digest": decisions.digest,
            "record_count": len(decisions.records),
        }
        if (batch["event_open_ms"] != decisions.event_open_ms
                or batch["universe_digest"] != decisions.universe_digest
                or batch["candle_batch_digest"] != decisions.candle_batch_digest
                or batch["policy_id"] != decisions.policy_id
                or batch["record_count"] != len(decisions.records)
                or json.loads(batch["payload_json"]) != expected_summary):
            raise ValueError("V5_COUNTERFACTUAL_DECISION_BATCH_LINEAGE_MISMATCH")

        stored = {}
        for decision in decisions.records:
            row = db.execute(
                "SELECT symbol,side,status,digest,payload_json FROM decision_records "
                "WHERE batch_digest=? AND decision_id=?",
                (decisions.digest, decision.decision_id),
            ).fetchone()
            if row is None:
                raise ValueError("V5_COUNTERFACTUAL_DECISION_RECORD_MISSING")
            stored_decision = json.loads(row["payload_json"])
            digest_payload = {key: value for key, value in stored_decision.items()
                              if key != "digest"}
            if (row["symbol"] != decision.symbol or row["side"] != decision.side
                    or row["status"] != decision.status or row["digest"] != decision.digest
                    or stored_decision != asdict(decision)
                    or _digest(digest_payload) != decision.digest):
                raise ValueError("V5_COUNTERFACTUAL_DECISION_RECORD_MISMATCH")

            link = db.execute(
                "SELECT context_kind,context_batch_digest,context_record_digest,digest,"
                "payload_json FROM decision_context_links "
                "WHERE batch_digest=? AND decision_id=?",
                (decisions.digest, decision.decision_id),
            ).fetchone()
            if link is None:
                raise ValueError("V5_COUNTERFACTUAL_DECISION_CONTEXT_LINK_MISSING")
            link_payload = {
                "decision_batch_digest": decisions.digest,
                "decision_id": decision.decision_id,
                "event_open_ms": decision.event_open_ms,
                "symbol": decision.symbol,
                "side": decision.side,
                "decision_digest": decision.digest,
                "context_kind": link["context_kind"],
                "context_batch_digest": link["context_batch_digest"],
                "context_record_digest": link["context_record_digest"],
            }
            if (link["context_kind"] not in ("SHORTLIST_REFRESH", "UNIVERSE_SNAPSHOT")
                    or not _valid_digest(link["context_batch_digest"])
                    or not _valid_digest(link["context_record_digest"])
                    or _digest(link_payload) != link["digest"]
                    or json.loads(link["payload_json"]) != link_payload):
                raise ValueError("V5_COUNTERFACTUAL_DECISION_CONTEXT_LINK_INVALID")
            if link["context_kind"] == "SHORTLIST_REFRESH":
                source = db.execute(
                    "SELECT digest FROM market_refresh_records "
                    "WHERE batch_digest=? AND symbol=?",
                    (link["context_batch_digest"], decision.symbol),
                ).fetchone()
                if source is None or source["digest"] != link["context_record_digest"]:
                    raise ValueError("V5_COUNTERFACTUAL_MARKET_CONTEXT_SOURCE_MISMATCH")
            stored[decision.decision_id] = link
        link_count = db.execute(
            "SELECT COUNT(*) FROM decision_context_links WHERE batch_digest=?",
            (decisions.digest,),
        ).fetchone()[0]
        if link_count != len(decisions.records):
            raise ValueError("V5_COUNTERFACTUAL_DECISION_CONTEXT_COVERAGE_INVALID")
        return stored


def _verify_persisted_candles(
    candle_path: str | Path, candles: CounterfactualCandleBatch,
) -> None:
    with _read_only(candle_path) as db:
        batch = db.execute(
            "SELECT event_open_ms,decision_batch_digest,universe_digest,payload_json "
            "FROM v5_counterfactual_batches WHERE digest=?",
            (candles.digest,),
        ).fetchone()
        if batch is None:
            raise ValueError("V5_COUNTERFACTUAL_CANDLE_BATCH_NOT_PERSISTED")
        summary = {
            "version": candles.version,
            "event_open_ms": candles.event_open_ms,
            "decision_as_of_ms": candles.decision_as_of_ms,
            "first_future_open_ms": candles.first_future_open_ms,
            "decision_batch_digest": candles.decision_batch_digest,
            "universe_digest": candles.universe_digest,
            "started_at_ms": candles.started_at_ms,
            "finished_at_ms": candles.finished_at_ms,
            "server_time_before_ms": candles.server_time_before_ms,
            "server_time_after_ms": candles.server_time_after_ms,
            "digest": candles.digest,
            "record_count": len(candles.coverage),
        }
        if (batch["event_open_ms"] != candles.event_open_ms
                or batch["decision_batch_digest"] != candles.decision_batch_digest
                or batch["universe_digest"] != candles.universe_digest
                or json.loads(batch["payload_json"]) != summary):
            raise ValueError("V5_COUNTERFACTUAL_CANDLE_BATCH_LINEAGE_MISMATCH")

        for coverage in candles.coverage:
            saved = db.execute(
                "SELECT status,reason,digest,payload_json FROM v5_counterfactual_coverage "
                "WHERE batch_digest=? AND symbol=?",
                (candles.digest, coverage.symbol),
            ).fetchone()
            coverage_summary = {
                "symbol": coverage.symbol, "status": coverage.status,
                "reason": coverage.reason, "digest": coverage.digest,
                "candle_count": len(coverage.candles),
            }
            if (saved is None or saved["status"] != coverage.status
                    or saved["reason"] != coverage.reason
                    or saved["digest"] != coverage.digest
                    or json.loads(saved["payload_json"]) != coverage_summary):
                raise ValueError("V5_COUNTERFACTUAL_CANDLE_COVERAGE_LINEAGE_MISMATCH")
            rows = db.execute(
                "SELECT open_time_ms,digest,payload_json FROM v5_counterfactual_candles "
                "WHERE batch_digest=? AND symbol=? ORDER BY open_time_ms",
                (candles.digest, coverage.symbol),
            ).fetchall()
            expected = [
                (c.open_time_ms, _digest(asdict(c)), _canonical(asdict(c)))
                for c in coverage.candles
            ]
            actual = [(r["open_time_ms"], r["digest"], r["payload_json"]) for r in rows]
            if actual != expected:
                raise ValueError("V5_COUNTERFACTUAL_CANDLE_ROWS_LINEAGE_MISMATCH")


class V5CounterfactualOutcomeStore:
    """Append-only ledger for gross-only counterfactual results and source links."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER) -> None:
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_cf_outcome_batches(
                    digest TEXT PRIMARY KEY,
                    simulator_version TEXT NOT NULL,
                    policy_id TEXT NOT NULL,
                    decision_batch_digest TEXT NOT NULL,
                    candle_batch_digest TEXT NOT NULL,
                    decision_as_of_ms INTEGER NOT NULL,
                    row_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_cf_outcomes(
                    batch_digest TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                    decision_status TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    decision_digest TEXT NOT NULL,
                    context_kind TEXT NOT NULL,
                    context_batch_digest TEXT NOT NULL,
                    context_record_digest TEXT NOT NULL,
                    context_link_digest TEXT NOT NULL,
                    candle_coverage_digest TEXT,
                    payload_json TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,decision_id),
                    FOREIGN KEY(batch_digest) REFERENCES v5_cf_outcome_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS v5_cf_outcome_batches_no_update
                  BEFORE UPDATE ON v5_cf_outcome_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_OUTCOME_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_outcome_batches_no_delete
                  BEFORE DELETE ON v5_cf_outcome_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_OUTCOME_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_outcomes_no_update
                  BEFORE UPDATE ON v5_cf_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_OUTCOME'); END;
                CREATE TRIGGER IF NOT EXISTS v5_cf_outcomes_no_delete
                  BEFORE DELETE ON v5_cf_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_CF_OUTCOME'); END;
            """)

    def append(
        self, simulation: CounterfactualSimulation, *,
        decision_batch: DecisionBatch,
        candle_batch: CounterfactualCandleBatch,
        experience_path: str | Path,
        candle_path: str | Path,
    ) -> str:
        if (not isinstance(simulation, CounterfactualSimulation)
                or simulation.version != SIMULATOR_VERSION
                or simulation.policy_id != POLICY_ID
                or simulation.order_authority != ORDER_AUTHORITY
                or simulation.training_examples
                or simulation.decision_batch_digest != decision_batch.digest
                or simulation.candle_batch_digest != candle_batch.digest
                or simulation.decision_as_of_ms != candle_batch.decision_as_of_ms
                or candle_batch.decision_batch_digest != decision_batch.digest
                or candle_batch.event_open_ms != decision_batch.event_open_ms
                or candle_batch.universe_digest != decision_batch.universe_digest):
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_SOURCE_MISMATCH")
        if (not self.path.parent.is_dir()
                or not Path(experience_path).is_file()
                or not Path(candle_path).is_file()):
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_SOURCE_LEDGER_MISSING")

        expected_simulation = {
            "version": simulation.version,
            "policy_id": simulation.policy_id,
            "decision_batch_digest": simulation.decision_batch_digest,
            "candle_batch_digest": simulation.candle_batch_digest,
            "decision_as_of_ms": simulation.decision_as_of_ms,
            "rows": [asdict(row) for row in simulation.rows],
            "training_examples": [],
            "order_authority": ORDER_AUTHORITY,
        }
        if _digest(expected_simulation) != simulation.digest:
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_SIMULATION_DIGEST_INVALID")

        # Re-run the pure simulator from the supplied frozen sources. This
        # independently validates their internal digests, coverage and the
        # complete deterministic result before anything is persisted.
        from .v5_counterfactual_simulator import simulate_counterfactual_paths
        verified_simulation = simulate_counterfactual_paths(decision_batch, candle_batch)
        if verified_simulation != simulation:
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_SIMULATION_RECOMPUTE_MISMATCH")

        expected_rows = {row.decision_id: row for row in decision_batch.records}
        if (len(simulation.rows) != len(expected_rows)
                or {row.decision_id for row in simulation.rows} != set(expected_rows)):
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_DECISION_COVERAGE_INVALID")

        links = _verify_persisted_decisions(experience_path, decision_batch)
        _verify_persisted_candles(candle_path, candle_batch)
        coverage = {row.symbol: row for row in candle_batch.coverage}
        row_payloads = []
        for result in simulation.rows:
            decision = expected_rows[result.decision_id]
            source_coverage = coverage.get(result.symbol)
            link = links[result.decision_id]
            if (result.symbol != decision.symbol or result.side != decision.side
                    or result.decision_status != decision.status
                    or result.decision_digest != decision.digest
                    or result.candle_coverage_digest != (
                        source_coverage.digest if source_coverage is not None else None)):
                raise ValueError("V5_COUNTERFACTUAL_OUTCOME_ROW_LINEAGE_MISMATCH")
            payload = asdict(result)
            row_digest = _digest({
                "simulation_digest": simulation.digest,
                "decision_batch_digest": decision_batch.digest,
                "candle_batch_digest": candle_batch.digest,
                "decision_context_link_digest": link["digest"],
                "result": payload,
            })
            row_payloads.append((
                result, link, _canonical(payload), row_digest,
            ))

        batch_payload = {
            "version": VERSION,
            "simulator_version": simulation.version,
            "policy_id": simulation.policy_id,
            "decision_batch_digest": decision_batch.digest,
            "candle_batch_digest": candle_batch.digest,
            "simulation_digest": simulation.digest,
            "decision_as_of_ms": simulation.decision_as_of_ms,
            "row_count": len(row_payloads),
            "order_authority": ORDER_AUTHORITY,
        }
        batch_digest = _digest(batch_payload)
        batch_raw = _canonical(batch_payload)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO v5_cf_outcome_batches VALUES(?,?,?,?,?,?,?,?)",
                (batch_digest, simulation.version, simulation.policy_id,
                 decision_batch.digest, candle_batch.digest,
                 simulation.decision_as_of_ms, len(row_payloads), batch_raw),
            )
            saved_batch = db.execute(
                "SELECT payload_json FROM v5_cf_outcome_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if saved_batch is None or saved_batch[0] != batch_raw:
                raise ValueError("V5_COUNTERFACTUAL_OUTCOME_BATCH_ID_COLLISION")
            for result, link, payload_raw, row_digest in row_payloads:
                values = (
                    batch_digest, result.decision_id, result.symbol, result.side,
                    result.decision_status, result.status, result.reason,
                    result.decision_digest, link["context_kind"],
                    link["context_batch_digest"], link["context_record_digest"],
                    link["digest"], result.candle_coverage_digest,
                    payload_raw, row_digest,
                )
                db.execute(
                    "INSERT OR IGNORE INTO v5_cf_outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                saved = db.execute(
                    "SELECT symbol,side,decision_status,status,reason,decision_digest,"
                    "context_kind,context_batch_digest,context_record_digest,"
                    "context_link_digest,candle_coverage_digest,payload_json,digest "
                    "FROM v5_cf_outcomes WHERE batch_digest=? AND decision_id=?",
                    (batch_digest, result.decision_id),
                ).fetchone()
                if saved is None or tuple(saved) != values[2:]:
                    raise ValueError("V5_COUNTERFACTUAL_OUTCOME_ID_COLLISION")
        return batch_digest

    def rows(self, batch_digest: str) -> tuple[dict, ...]:
        if not _valid_digest(batch_digest):
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_BATCH_DIGEST_INVALID")
        if not self.path.is_file():
            return ()
        with self._connect() as db:
            batch = db.execute(
                "SELECT payload_json FROM v5_cf_outcome_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if batch is None:
                return ()
            payload = json.loads(batch[0])
            if _digest(payload) != batch_digest:
                raise ValueError("V5_COUNTERFACTUAL_OUTCOME_BATCH_DIGEST_INVALID")
            stored = db.execute(
                "SELECT decision_id,payload_json,digest,context_link_digest "
                "FROM v5_cf_outcomes WHERE batch_digest=? ORDER BY decision_id",
                (batch_digest,),
            ).fetchall()
        output = []
        for row in stored:
            result = json.loads(row["payload_json"])
            if _digest({
                "simulation_digest": payload["simulation_digest"],
                "decision_batch_digest": payload["decision_batch_digest"],
                "candle_batch_digest": payload["candle_batch_digest"],
                "decision_context_link_digest": row["context_link_digest"],
                "result": result,
            }) != row["digest"]:
                raise ValueError("V5_COUNTERFACTUAL_OUTCOME_ROW_DIGEST_INVALID")
            if result.get("decision_id") != row["decision_id"]:
                raise ValueError("V5_COUNTERFACTUAL_OUTCOME_ROW_ID_MISMATCH")
            output.append(result)
        if len(output) != payload["row_count"]:
            raise ValueError("V5_COUNTERFACTUAL_OUTCOME_COVERAGE_INVALID")
        return tuple(output)

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"batches": 0, "outcomes": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            batches = db.execute("SELECT COUNT(*) FROM v5_cf_outcome_batches").fetchone()[0]
            outcomes = db.execute("SELECT COUNT(*) FROM v5_cf_outcomes").fetchone()[0]
        return {"batches": batches, "outcomes": outcomes, "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_COUNTERFACTUAL_OUTCOME_STORE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_OUTCOME_STORE_HAS_NO_ORDER_AUTHORITY")
