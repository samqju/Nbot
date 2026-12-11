"""Append-only persistence for exact rejected-opportunity shadow sample manifests.

The store verifies the original persisted decision batch before accepting a
manifest. It records every decision disposition and the tracked-symbol set
used to compute the sample. It does not start feeds, simulate fills, or emit
training labels.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from .v5_experience import DecisionBatch
from .v5_counterfactual_outcomes import _verify_persisted_decisions
from .v5_shadow_sampling import (
    VERSION as SAMPLE_VERSION,
    ShadowSampleManifest,
    build_rejected_shadow_sample,
    ORDER_AUTHORITY,
)

VERSION = "NBOT_V5_SHADOW_SAMPLE_LEDGER_V1"
DEFAULT_LEDGER = Path("data/observation/v5/shadow_sampling.db")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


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


class V5ShadowSampleStore:
    """Immutable ledger for sampled and non-sampled decision rows."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_SHADOW_SAMPLE_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_shadow_sample_batches(
                    digest TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    policy_id TEXT NOT NULL,
                    cycle_id TEXT NOT NULL,
                    decision_batch_digest TEXT NOT NULL,
                    capacity_symbols INTEGER NOT NULL,
                    selected_symbol_count INTEGER NOT NULL,
                    row_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_shadow_sample_rows(
                    batch_digest TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                    decision_status TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    stratum TEXT,
                    stratum_population INTEGER NOT NULL,
                    stratum_sample_count INTEGER NOT NULL,
                    inclusion_probability REAL NOT NULL,
                    selection_rank_digest TEXT,
                    decision_digest TEXT NOT NULL,
                    context_link_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,decision_id),
                    FOREIGN KEY(batch_digest) REFERENCES v5_shadow_sample_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS v5_shadow_sample_batches_no_update
                  BEFORE UPDATE ON v5_shadow_sample_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_SAMPLE_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_shadow_sample_batches_no_delete
                  BEFORE DELETE ON v5_shadow_sample_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_SAMPLE_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_shadow_sample_rows_no_update
                  BEFORE UPDATE ON v5_shadow_sample_rows
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_SAMPLE_ROW'); END;
                CREATE TRIGGER IF NOT EXISTS v5_shadow_sample_rows_no_delete
                  BEFORE DELETE ON v5_shadow_sample_rows
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_SAMPLE_ROW'); END;
            """)

    def append(
        self, manifest: ShadowSampleManifest, *,
        decision_batch: DecisionBatch, experience_path: str | Path,
    ) -> str:
        if (not isinstance(manifest, ShadowSampleManifest)
                or manifest.version != SAMPLE_VERSION
                or manifest.order_authority != ORDER_AUTHORITY
                or manifest.decision_batch_digest != decision_batch.digest
                or not _valid_digest(manifest.digest)):
            raise ValueError("V5_SHADOW_SAMPLE_SOURCE_MISMATCH")
        # Validate the manifest itself before consulting external source state.
        # This gives altered manifests a deterministic failure independent of
        # whether the source ledger is available.
        recomputed = build_rejected_shadow_sample(
            decision_batch,
            cycle_id=manifest.cycle_id,
            already_tracked_symbols=manifest.already_tracked_symbols,
            capacity_symbols=manifest.capacity_symbols,
        )
        if recomputed != manifest:
            raise ValueError("V5_SHADOW_SAMPLE_MANIFEST_RECOMPUTE_MISMATCH")
        if not self.path.parent.is_dir() or not Path(experience_path).is_file():
            raise ValueError("V5_SHADOW_SAMPLE_DECISION_BATCH_NOT_PERSISTED")

        # The decision rows and their point-in-time context links must already
        # exist in the immutable experience store before the sample is durable.
        links = _verify_persisted_decisions(experience_path, decision_batch)
        if set(links) != {row.decision_id for row in decision_batch.records}:
            raise ValueError("V5_SHADOW_SAMPLE_CONTEXT_COVERAGE_INVALID")

        batch_payload = {
            "version": VERSION,
            "sample_version": manifest.version,
            "policy_id": manifest.policy_id,
            "cycle_id": manifest.cycle_id,
            "decision_batch_digest": decision_batch.digest,
            "capacity_symbols": manifest.capacity_symbols,
            "already_tracked_symbols": manifest.already_tracked_symbols,
            "selected_symbols": manifest.selected_symbols,
            "stratum_counts": manifest.stratum_counts,
            "manifest_digest": manifest.digest,
            "row_count": len(manifest.rows),
            "order_authority": ORDER_AUTHORITY,
        }
        batch_digest = _digest(batch_payload)
        batch_raw = _canonical(batch_payload)
        row_values = []
        for row in manifest.rows:
            link = links[row.decision_id]
            payload = asdict(row)
            row_digest = _digest({
                "batch_digest": batch_digest,
                "decision_batch_digest": decision_batch.digest,
                "decision_digest": next(
                    d.digest for d in decision_batch.records if d.decision_id == row.decision_id
                ),
                "context_link_digest": link["digest"],
                "row": payload,
            })
            decision_digest = next(
                d.digest for d in decision_batch.records if d.decision_id == row.decision_id
            )
            row_values.append((row, link["digest"], decision_digest, _canonical(payload), row_digest))

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO v5_shadow_sample_batches VALUES(?,?,?,?,?,?,?,?,?)",
                (batch_digest, VERSION, manifest.policy_id, manifest.cycle_id,
                 decision_batch.digest, manifest.capacity_symbols,
                 len(manifest.selected_symbols), len(manifest.rows), batch_raw),
            )
            saved_batch = db.execute(
                "SELECT payload_json FROM v5_shadow_sample_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if saved_batch is None or saved_batch["payload_json"] != batch_raw:
                raise ValueError("V5_SHADOW_SAMPLE_BATCH_ID_COLLISION")
            for row, context_link_digest, decision_digest, payload_raw, row_digest in row_values:
                values = (
                    batch_digest, row.decision_id, row.symbol, row.side,
                    row.decision_status, row.disposition, row.reason, row.stratum,
                    row.stratum_population, row.stratum_sample_count,
                    row.inclusion_probability, row.selection_rank_digest,
                    decision_digest, context_link_digest, payload_raw, row_digest,
                )
                db.execute(
                    "INSERT OR IGNORE INTO v5_shadow_sample_rows VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                saved = db.execute(
                    "SELECT decision_id,symbol,side,decision_status,disposition,reason,"
                    "stratum,stratum_population,stratum_sample_count,inclusion_probability,"
                    "selection_rank_digest,decision_digest,context_link_digest,payload_json,digest FROM v5_shadow_sample_rows "
                    "WHERE batch_digest=? AND decision_id=?",
                    (batch_digest, row.decision_id),
                ).fetchone()
                if saved is None or tuple(saved) != values[1:]:
                    raise ValueError("V5_SHADOW_SAMPLE_ROW_ID_COLLISION")
        return batch_digest

    def rows(self, batch_digest: str) -> tuple[dict, ...]:
        if not _valid_digest(batch_digest):
            raise ValueError("V5_SHADOW_SAMPLE_BATCH_DIGEST_INVALID")
        if not self.path.is_file():
            return ()
        with self._connect() as db:
            batch = db.execute(
                "SELECT payload_json FROM v5_shadow_sample_batches WHERE digest=?",
                (batch_digest,),
            ).fetchone()
            if batch is None:
                return ()
            payload = json.loads(batch["payload_json"])
            if _digest(payload) != batch_digest:
                raise ValueError("V5_SHADOW_SAMPLE_BATCH_DIGEST_INVALID")
            stored = db.execute(
                "SELECT decision_id,payload_json,digest,decision_digest,context_link_digest FROM v5_shadow_sample_rows "
                "WHERE batch_digest=? ORDER BY decision_id", (batch_digest,),
            ).fetchall()
        output = []
        for row in stored:
            item = json.loads(row["payload_json"])
            if item.get("decision_id") != row["decision_id"]:
                raise ValueError("V5_SHADOW_SAMPLE_ROW_ID_MISMATCH")
            if _digest({
                "batch_digest": batch_digest,
                "decision_batch_digest": payload["decision_batch_digest"],
                "decision_digest": row["decision_digest"],
                "context_link_digest": row["context_link_digest"],
                "row": item,
            }) != row["digest"]:
                raise ValueError("V5_SHADOW_SAMPLE_ROW_DIGEST_INVALID")
            output.append(item)
        if len(output) != payload["row_count"]:
            raise ValueError("V5_SHADOW_SAMPLE_ROW_COVERAGE_INVALID")
        return tuple(output)

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"batches": 0, "rows": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            batches = db.execute("SELECT COUNT(*) FROM v5_shadow_sample_batches").fetchone()[0]
            rows = db.execute("SELECT COUNT(*) FROM v5_shadow_sample_rows").fetchone()[0]
        return {"batches": batches, "rows": rows, "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_SHADOW_SAMPLE_STORE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_SHADOW_SAMPLE_STORE_HAS_NO_ORDER_AUTHORITY")
