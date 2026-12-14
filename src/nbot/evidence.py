"""Append-only, hash-chained SQLite evidence store for V6."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import sqlite3
from pathlib import Path
from collections.abc import Mapping
from typing import Iterator

from .clock import as_utc
from .config import StorageConfig
from .domain import DomainError, RecordEnvelope

_GENESIS_HASH = "0" * 64


class EvidenceError(RuntimeError):
    """Base error for evidence persistence failures."""


class EvidenceConflictError(EvidenceError):
    """An immutable record identifier was reused for different content."""


class EvidenceSafeHoldError(EvidenceError):
    """Writes are blocked because evidence integrity is uncertain."""


@dataclass(frozen=True, slots=True)
class AppendResult:
    sequence: int
    record_id: str
    record_hash: str
    inserted: bool


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    ok: bool
    records_checked: int
    error: str | None = None


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EvidenceError("evidence payload must contain only finite JSON-compatible values") from exc


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _record_fields(record: RecordEnvelope) -> dict[str, object]:
    return {
        "record_id": record.record_id,
        "record_type": record.record_type,
        "schema_version": record.schema_version,
        "occurred_at": as_utc(record.occurred_at).isoformat(timespec="microseconds"),
        "payload_json": _canonical_json(_thaw(record.payload)),
        "config_digest": record.config_digest,
    }


def _hash_record(previous_hash: str, fields: dict[str, object]) -> str:
    body = _canonical_json(fields)
    return hashlib.sha256(f"{previous_hash}\n{body}".encode("utf-8")).hexdigest()


class EvidenceStore:
    """Single-process SQLite evidence store with append-only hash-chain verification."""

    def __init__(self, config: StorageConfig) -> None:
        self._config = config
        self._safe_hold = False
        if config.sqlite_path != ":memory:":
            Path(config.sqlite_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            config.sqlite_path,
            timeout=config.transaction_timeout_seconds,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute(f"PRAGMA busy_timeout = {config.transaction_timeout_seconds * 1000}")
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = FULL")
        self._initialize_schema()
        report = self.verify_integrity()
        if not report.ok:
            self._safe_hold = True

    @property
    def safe_hold(self) -> bool:
        """Whether writes are blocked pending integrity/recovery review."""
        return self._safe_hold

    def _initialize_schema(self) -> None:
        version = self._connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, self._config.schema_version):
            raise EvidenceError(
                f"database schema version {version} does not match configured version {self._config.schema_version}"
            )
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS evidence_records (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                record_id TEXT NOT NULL UNIQUE,
                record_type TEXT NOT NULL,
                schema_version INTEGER NOT NULL CHECK (schema_version > 0),
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                config_digest TEXT,
                previous_hash TEXT NOT NULL,
                record_hash TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS candle_cache (
                symbol TEXT NOT NULL,
                interval TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                latest_close_time_ms INTEGER NOT NULL,
                fetched_at_ms INTEGER NOT NULL,
                PRIMARY KEY (symbol, interval)
            );
            CREATE INDEX IF NOT EXISTS candle_cache_fetched_idx
                ON candle_cache(fetched_at_ms);
            CREATE TRIGGER IF NOT EXISTS evidence_records_no_update
            BEFORE UPDATE ON evidence_records
            BEGIN
                SELECT RAISE(ABORT, 'evidence records are append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS evidence_records_no_delete
            BEFORE DELETE ON evidence_records
            BEGIN
                SELECT RAISE(ABORT, 'evidence records are append-only');
            END;
            """
        )
        if version == 0:
            self._connection.execute(f"PRAGMA user_version = {self._config.schema_version}")

    def _check_chain(self) -> IntegrityReport:
        sqlite_result = self._connection.execute("PRAGMA integrity_check").fetchone()[0]
        if sqlite_result != "ok":
            return IntegrityReport(False, 0, f"SQLite integrity check failed: {sqlite_result}")
        previous_hash = _GENESIS_HASH
        checked = 0
        rows = self._connection.execute(
            """SELECT sequence, record_id, record_type, schema_version, occurred_at,
                      payload_json, config_digest, previous_hash, record_hash
               FROM evidence_records ORDER BY sequence"""
        )
        for row in rows:
            checked += 1
            if row["previous_hash"] != previous_hash:
                return IntegrityReport(False, checked, f"hash-chain predecessor mismatch at sequence {row['sequence']}")
            fields = {
                "record_id": row["record_id"],
                "record_type": row["record_type"],
                "schema_version": row["schema_version"],
                "occurred_at": row["occurred_at"],
                "payload_json": row["payload_json"],
                "config_digest": row["config_digest"],
            }
            expected = _hash_record(previous_hash, fields)
            if row["record_hash"] != expected:
                return IntegrityReport(False, checked, f"record hash mismatch at sequence {row['sequence']}")
            previous_hash = row["record_hash"]
        return IntegrityReport(True, checked)

    def verify_integrity(self) -> IntegrityReport:
        """Verify SQLite pages and every link in the immutable evidence chain."""
        report = self._check_chain()
        if not report.ok:
            self._safe_hold = True
        return report

    def append(self, record: RecordEnvelope) -> AppendResult:
        """Atomically append a record; exact duplicate submissions are idempotent."""
        if self._safe_hold:
            raise EvidenceSafeHoldError("evidence store is on safe hold; writes are disabled")
        fields = _record_fields(record)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            report = self._check_chain()
            if not report.ok:
                self._safe_hold = True
                raise EvidenceSafeHoldError(report.error or "evidence integrity is uncertain")
            existing = self._connection.execute(
                "SELECT sequence, record_hash, record_type, schema_version, occurred_at, payload_json, config_digest "
                "FROM evidence_records WHERE record_id = ?",
                (record.record_id,),
            ).fetchone()
            if existing is not None:
                existing_fields = {
                    "record_id": record.record_id,
                    "record_type": existing["record_type"],
                    "schema_version": existing["schema_version"],
                    "occurred_at": existing["occurred_at"],
                    "payload_json": existing["payload_json"],
                    "config_digest": existing["config_digest"],
                }
                if existing_fields != fields:
                    raise EvidenceConflictError(f"record_id {record.record_id!r} already exists with different content")
                self._connection.execute("COMMIT")
                return AppendResult(existing["sequence"], record.record_id, existing["record_hash"], False)
            last = self._connection.execute(
                "SELECT sequence, record_hash FROM evidence_records ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous_hash = last["record_hash"] if last is not None else _GENESIS_HASH
            record_hash = _hash_record(previous_hash, fields)
            cursor = self._connection.execute(
                """INSERT INTO evidence_records
                   (record_id, record_type, schema_version, occurred_at, payload_json,
                    config_digest, previous_hash, record_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fields["record_id"], fields["record_type"], fields["schema_version"],
                    fields["occurred_at"], fields["payload_json"], fields["config_digest"],
                    previous_hash, record_hash,
                ),
            )
            self._connection.execute("COMMIT")
            return AppendResult(cursor.lastrowid, record.record_id, record_hash, True)
        except Exception:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

    def iter_records(self) -> Iterator[RecordEnvelope]:
        """Replay records in their committed sequence order."""
        rows = self._connection.execute(
            """SELECT record_id, record_type, schema_version, occurred_at, payload_json, config_digest
               FROM evidence_records ORDER BY sequence"""
        )
        for row in rows:
            occurred_at = datetime.fromisoformat(row["occurred_at"])
            yield RecordEnvelope(
                record_id=row["record_id"],
                record_type=row["record_type"],
                schema_version=row["schema_version"],
                occurred_at=as_utc(occurred_at),
                payload=json.loads(row["payload_json"]),
                config_digest=row["config_digest"],
            )


    def get_candle_cache(self, symbol: str, interval: str) -> dict[str, object] | None:
        """Return the latest bounded working snapshot for a symbol/interval."""
        row = self._connection.execute(
            "SELECT snapshot_json FROM candle_cache WHERE symbol = ? AND interval = ?",
            (symbol, interval),
        ).fetchone()
        return json.loads(row["snapshot_json"]) if row is not None else None

    def put_candle_cache(
        self,
        symbol: str,
        interval: str,
        snapshot: Mapping[str, object],
        latest_close_time_ms: int,
        fetched_at_ms: int,
    ) -> None:
        """Replace one working snapshot; historical decision evidence remains append-only."""
        if self._safe_hold:
            raise EvidenceSafeHoldError("evidence store is on safe hold; candle cache writes are disabled")
        if not symbol or not interval or type(latest_close_time_ms) is not int or type(fetched_at_ms) is not int:
            raise EvidenceError("invalid candle cache key or timestamps")
        payload = _canonical_json(_thaw(snapshot))
        self._connection.execute(
            """INSERT INTO candle_cache
               (symbol, interval, snapshot_json, latest_close_time_ms, fetched_at_ms)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(symbol, interval) DO UPDATE SET
                 snapshot_json=excluded.snapshot_json,
                 latest_close_time_ms=excluded.latest_close_time_ms,
                 fetched_at_ms=excluded.fetched_at_ms""",
            (symbol, interval, payload, latest_close_time_ms, fetched_at_ms),
        )

    def candle_cache_stats(self) -> tuple[int, int]:
        """Return cache row count and serialized bytes for bounded-storage monitoring."""
        row = self._connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(length(snapshot_json)), 0) FROM candle_cache"
        ).fetchone()
        return int(row[0]), int(row[1])

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "EvidenceStore":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
