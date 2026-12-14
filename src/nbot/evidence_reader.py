"""Append-only, hash-chained SQLite evidence store for V6."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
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
            # Full SQLite + chain verification is performed at open and by explicit
            # verify_integrity() audits. Repeating it for every append makes a cycle
            # quadratic in ledger size. Here verify the touched duplicate or current
            # tail row before extending the chain; the transaction serializes writers.
            existing = self._connection.execute(
                "SELECT sequence, record_hash, previous_hash, record_type, schema_version, occurred_at, payload_json, config_digest "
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
                # Validate the stored row before classifying a different payload as
                # an ordinary ID collision. A modified row is ledger corruption.
                if existing["record_hash"] != _hash_record(existing["previous_hash"], existing_fields):
                    self._safe_hold = True
                    raise EvidenceSafeHoldError("existing evidence record failed its hash check")
                if existing_fields != fields:
                    raise EvidenceConflictError(f"record_id {record.record_id!r} already exists with different content")
                self._connection.execute("COMMIT")
                return AppendResult(existing["sequence"], record.record_id, existing["record_hash"], False)
            last = self._connection.execute(
                """SELECT sequence, record_id, record_type, schema_version, occurred_at,
                          payload_json, config_digest, previous_hash, record_hash
                   FROM evidence_records ORDER BY sequence DESC LIMIT 1"""
            ).fetchone()
            if last is None:
                previous_hash = _GENESIS_HASH
            else:
                tail_fields = {
                    "record_id": last["record_id"],
                    "record_type": last["record_type"],
                    "schema_version": last["schema_version"],
                    "occurred_at": last["occurred_at"],
                    "payload_json": last["payload_json"],
                    "config_digest": last["config_digest"],
                }
                if (
                    last["record_hash"] != _hash_record(last["previous_hash"], tail_fields)
                    or len(last["record_hash"]) != 64
                    or last["sequence"] < 1
                ):
                    self._safe_hold = True
                    raise EvidenceSafeHoldError("evidence ledger tail failed its hash check")

                # Check the newest chain edge as well as the tail's self-hash.
                # Otherwise a coherently rewritten tail (new previous_hash and
                # matching record_hash) could extend a forked chain while the
                # service is already running. Startup/full audits still verify
                # the complete history; this keeps each append O(1).
                predecessor = self._connection.execute(
                    """SELECT sequence, record_id, record_type, schema_version,
                              occurred_at, payload_json, config_digest,
                              previous_hash, record_hash
                       FROM evidence_records
                       WHERE sequence < ?
                       ORDER BY sequence DESC LIMIT 1""",
                    (last["sequence"],),
                ).fetchone()
                if predecessor is None:
                    predecessor_hash = _GENESIS_HASH
                else:
                    predecessor_fields = {
                        "record_id": predecessor["record_id"],
                        "record_type": predecessor["record_type"],
                        "schema_version": predecessor["schema_version"],
                        "occurred_at": predecessor["occurred_at"],
                        "payload_json": predecessor["payload_json"],
                        "config_digest": predecessor["config_digest"],
                    }
                    if (
                        predecessor["record_hash"]
                        != _hash_record(predecessor["previous_hash"], predecessor_fields)
                        or len(predecessor["record_hash"]) != 64
                    ):
                        self._safe_hold = True
                        raise EvidenceSafeHoldError(
                            "evidence ledger predecessor failed its hash check"
                        )
                    predecessor_hash = predecessor["record_hash"]
                if last["previous_hash"] != predecessor_hash:
                    self._safe_hold = True
                    raise EvidenceSafeHoldError(
                        "evidence ledger tail does not link to its predecessor"
                    )
                previous_hash = last["record_hash"]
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


    def iter_records_with_archive(self, archive_dir: str | Path) -> Iterator[RecordEnvelope]:
        """Replay a verified archive prefix followed by the live database suffix.

        Until a separately versioned pruning/checkpoint migration exists, the live
        database must still contain the archived prefix. Each archived envelope is
        compared to its corresponding live row before it is yielded. This makes
        archives useful as a verified replay source without pretending that a
        pruned ledger is already supported.
        """
        valid, message = verify_evidence_archive(archive_dir)
        if not valid:
            raise EvidenceError("evidence archive is not verified: " + message)
        manifest = json.loads(
            (Path(archive_dir).expanduser() / "manifest.json").read_text(encoding="utf-8")
        )
        archived_count = int(manifest["total_records"])
        live_rows = self._connection.execute(
            """SELECT sequence, record_id, record_type, schema_version, occurred_at,
                      payload_json, config_digest, previous_hash, record_hash
               FROM evidence_records ORDER BY sequence"""
        )
        live_iter = iter(live_rows)
        previous_hash = _GENESIS_HASH
        archived_seen = 0
        for segment in manifest["segments"]:
            with gzip.open(
                Path(archive_dir).expanduser() / segment["file"],
                "rt", encoding="utf-8",
            ) as stream:
                for line in stream:
                    item = json.loads(line)
                    row = next(live_iter, None)
                    sequence = item["sequence"]
                    if row is None or int(row["sequence"]) != sequence:
                        raise EvidenceError(
                            f"live database does not retain archived prefix at sequence {sequence}; "
                            "pruning requires a separately verified checkpoint migration"
                        )
                    fields = item["fields"]
                    live_fields = {
                        "record_id": row["record_id"],
                        "record_type": row["record_type"],
                        "schema_version": row["schema_version"],
                        "occurred_at": row["occurred_at"],
                        "payload_json": row["payload_json"],
                        "config_digest": row["config_digest"],
                    }
                    if (
                        fields != live_fields
                        or item["previous_hash"] != previous_hash
                        or row["previous_hash"] != previous_hash
                        or item["record_hash"] != row["record_hash"]
                        or item["record_hash"] != _hash_record(previous_hash, fields)
                    ):
                        raise EvidenceError(
                            f"archive/live evidence divergence at sequence {sequence}"
                        )
                    yield RecordEnvelope(
                        record_id=fields["record_id"],
                        record_type=fields["record_type"],
                        schema_version=fields["schema_version"],
                        occurred_at=as_utc(datetime.fromisoformat(fields["occurred_at"])),
                        payload=json.loads(fields["payload_json"]),
                        config_digest=fields["config_digest"],
                    )
                    previous_hash = item["record_hash"]
                    archived_seen += 1
        if archived_seen != archived_count:
            raise EvidenceError("archive replay count does not match its manifest")
        expected_sequence = archived_count + 1
        for row in live_iter:
            if int(row["sequence"]) != expected_sequence:
                raise EvidenceError(
                    f"live evidence sequence gap after archived prefix at {expected_sequence}"
                )
            fields = {
                "record_id": row["record_id"],
                "record_type": row["record_type"],
                "schema_version": row["schema_version"],
                "occurred_at": row["occurred_at"],
                "payload_json": row["payload_json"],
                "config_digest": row["config_digest"],
            }
            if row["previous_hash"] != previous_hash or row["record_hash"] != _hash_record(previous_hash, fields):
                raise EvidenceError(
                    f"live evidence hash-chain mismatch after archive at sequence {expected_sequence}"
                )
            yield RecordEnvelope(
                record_id=fields["record_id"],
                record_type=fields["record_type"],
                schema_version=fields["schema_version"],
                occurred_at=as_utc(datetime.fromisoformat(fields["occurred_at"])),
                payload=json.loads(fields["payload_json"]),
                config_digest=fields["config_digest"],
            )
            previous_hash = row["record_hash"]
            expected_sequence += 1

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


_ARCHIVE_FORMAT = "nbot-evidence-archive"
_ARCHIVE_VERSION = 1


def _archive_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def verify_evidence_archive(archive_dir: str | Path) -> tuple[bool, str]:
    """Verify every archived segment, record hash, and cross-segment chain link."""
    root = Path(archive_dir).expanduser()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return False, f"archive manifest does not exist: {manifest_path}"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format") != _ARCHIVE_FORMAT:
            return False, "unsupported evidence archive manifest"
        if manifest.get("version") != _ARCHIVE_VERSION:
            return False, "unsupported evidence archive version"
        segments = manifest.get("segments")
        if not isinstance(segments, list):
            return False, "archive manifest segments must be a list"
        expected_sequence = 1
        previous_hash = _GENESIS_HASH
        total = 0
        for segment in segments:
            if not isinstance(segment, dict):
                return False, "invalid archive segment metadata"
            filename = segment.get("file")
            if not isinstance(filename, str) or Path(filename).name != filename:
                return False, "invalid archive segment filename"
            path = root / filename
            if not path.is_file():
                return False, f"archive segment is missing: {filename}"
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != segment.get("sha256"):
                return False, f"archive segment checksum mismatch: {filename}"
            if segment.get("start_sequence") != expected_sequence:
                return False, f"archive sequence gap before {filename}"
            if segment.get("first_previous_hash") != previous_hash:
                return False, f"archive predecessor anchor mismatch: {filename}"
            count = 0
            first_sequence = None
            last_sequence = None
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        return False, f"blank record line in {filename}"
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        return False, f"invalid record envelope in {filename}"
                    sequence = item.get("sequence")
                    fields = item.get("fields")
                    prior = item.get("previous_hash")
                    record_hash = item.get("record_hash")
                    if type(sequence) is not int or sequence != expected_sequence:
                        return False, f"non-contiguous sequence in {filename}"
                    if not isinstance(fields, dict) or prior != previous_hash:
                        return False, f"invalid record predecessor at sequence {sequence}"
                    expected_hash = _hash_record(previous_hash, fields)
                    if record_hash != expected_hash:
                        return False, f"record hash mismatch at sequence {sequence}"
                    if set(fields) != {
                        "record_id", "record_type", "schema_version",
                        "occurred_at", "payload_json", "config_digest",
                    }:
                        return False, f"invalid record fields at sequence {sequence}"
                    if not isinstance(fields.get("payload_json"), str):
                        return False, f"invalid payload encoding at sequence {sequence}"
                    json.loads(fields["payload_json"])
                    if first_sequence is None:
                        first_sequence = sequence
                    last_sequence = sequence
                    previous_hash = record_hash
                    expected_sequence += 1
                    count += 1
            if count != segment.get("record_count"):
                return False, f"archive record count mismatch: {filename}"
            if count == 0 or first_sequence != segment.get("start_sequence") or last_sequence != segment.get("end_sequence"):
                return False, f"archive sequence bounds mismatch: {filename}"
            if previous_hash != segment.get("last_record_hash"):
                return False, f"archive final hash mismatch: {filename}"
            total += count
        if manifest.get("total_records") != total:
            return False, "archive total record count mismatch"
        if manifest.get("last_sequence") != total:
            return False, "archive manifest last sequence mismatch"
        if manifest.get("last_record_hash") != previous_hash:
            return False, "archive manifest final hash mismatch"
        return True, f"archive verified; segments={len(segments)}; records={total}; last_hash={previous_hash}"
    except (OSError, ValueError, TypeError, KeyError, gzip.BadGzipFile, EOFError) as exc:
        return False, f"archive verification failed: {exc}"



def _publish_archive_segment(root: Path, records: list[dict[str, object]]) -> dict[str, object]:
    start_sequence = int(records[0]["sequence"])
    end_sequence = int(records[-1]["sequence"])
    temporary = tempfile.NamedTemporaryFile(
        mode="wb", prefix="nbot-segment-", suffix=".tmp", dir=root, delete=False
    )
    temporary_path = Path(temporary.name)
    temporary.close()
    try:
        with temporary_path.open("wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as compressed:
                for item in records:
                    compressed.write(_archive_json(item).encode("utf-8") + b"\n")
            raw.flush()
            os.fsync(raw.fileno())
        digest = hashlib.sha256(temporary_path.read_bytes()).hexdigest()
        filename = (
            f"segment-{start_sequence:020d}-{end_sequence:020d}-"
            f"{digest[:12]}.jsonl.gz"
        )
        final_path = root / filename
        if final_path.exists():
            if hashlib.sha256(final_path.read_bytes()).hexdigest() != digest:
                raise EvidenceError(f"refusing to overwrite conflicting segment {filename}")
            temporary_path.unlink()
        else:
            os.replace(temporary_path, final_path)
        return {
            "file": filename,
            "sha256": digest,
            "start_sequence": start_sequence,
            "end_sequence": end_sequence,
            "record_count": len(records),
            "first_previous_hash": records[0]["previous_hash"],
            "last_record_hash": records[-1]["record_hash"],
        }
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def archive_evidence_database(database_path: str | Path, archive_dir: str | Path) -> tuple[bool, str]:
    """Append newly committed evidence to immutable, independently verifiable archive segments.

    Segments are capped to bound memory. This operation never deletes or modifies
    live evidence. The manifest is published only after every new segment is durable.
    """
    database = Path(database_path).expanduser()
    root = Path(archive_dir).expanduser()
    if not database.is_file():
        return False, f"evidence database does not exist: {database}"
    try:
        root.mkdir(parents=True, exist_ok=True)
        manifest_path = root / "manifest.json"
        if manifest_path.exists():
            valid, message = verify_evidence_archive(root)
            if not valid:
                return False, "existing archive is invalid; refusing to extend it: " + message
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            manifest = {
                "format": _ARCHIVE_FORMAT,
                "version": _ARCHIVE_VERSION,
                "schema_version": None,
                "segments": [],
                "total_records": 0,
                "last_sequence": 0,
                "last_record_hash": _GENESIS_HASH,
            }

        connection = sqlite3.connect(
            f"file:{database}?mode=ro", uri=True, timeout=10
        )
        connection.row_factory = sqlite3.Row
        new_segments: list[dict[str, object]] = []
        batch: list[dict[str, object]] = []
        archived_sequence = int(manifest["last_sequence"])
        archived_hash = manifest["last_record_hash"]
        schema_version = None
        checked = 0
        previous_hash = _GENESIS_HASH

        def publish_batch() -> None:
            nonlocal batch
            if batch:
                new_segments.append(_publish_archive_segment(root, batch))
                batch = []

        try:
            connection.execute("BEGIN")
            schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if schema_version < 1:
                return False, "evidence database has no initialized schema"
            if manifest["schema_version"] not in (None, schema_version):
                return False, "archive schema version does not match evidence database"
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                return False, f"SQLite integrity check failed: {integrity}"

            cursor = connection.execute(
                """SELECT sequence, record_id, record_type, schema_version, occurred_at,
                          payload_json, config_digest, previous_hash, record_hash
                   FROM evidence_records ORDER BY sequence"""
            )
            for row in cursor:
                checked += 1
                if int(row["sequence"]) != checked:
                    return False, f"evidence sequence gap at {row['sequence']}"
                if row["previous_hash"] != previous_hash:
                    return False, f"evidence predecessor mismatch at sequence {checked}"
                fields = {
                    "record_id": row["record_id"],
                    "record_type": row["record_type"],
                    "schema_version": row["schema_version"],
                    "occurred_at": row["occurred_at"],
                    "payload_json": row["payload_json"],
                    "config_digest": row["config_digest"],
                }
                if row["record_hash"] != _hash_record(previous_hash, fields):
                    return False, f"evidence hash mismatch at sequence {checked}"
                if checked == archived_sequence and row["record_hash"] != archived_hash:
                    return False, "live database does not match the archive's last verified anchor"
                if checked > archived_sequence:
                    batch.append({
                        "sequence": checked,
                        "fields": fields,
                        "previous_hash": previous_hash,
                        "record_hash": row["record_hash"],
                    })
                    if len(batch) >= 5000:
                        publish_batch()
                previous_hash = row["record_hash"]

            if archived_sequence > checked:
                return False, "archive is ahead of the live evidence database"
            if int(manifest["total_records"]) != archived_sequence:
                return False, "archive manifest count does not match its sequence anchor"
            publish_batch()
            if not new_segments:
                return True, f"archive already current; records={checked}; no new segment required"

            updated = {
                "format": _ARCHIVE_FORMAT,
                "version": _ARCHIVE_VERSION,
                "schema_version": schema_version,
                "segments": list(manifest["segments"]) + new_segments,
                "total_records": checked,
                "last_sequence": checked,
                "last_record_hash": previous_hash,
            }
            manifest_temp = root / "manifest.json.tmp"
            with manifest_temp.open("w", encoding="utf-8") as stream:
                stream.write(_archive_json(updated))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(manifest_temp, manifest_path)
            return (
                True,
                f"archive updated; added={checked - archived_sequence}; total={checked}; "
                f"segments_added={len(new_segments)}; final_hash={previous_hash}",
            )
        finally:
            connection.rollback()
            connection.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        return False, f"archive failed safely: {exc}"

def restore_evidence_archive(archive_dir: str | Path, destination: str | Path) -> tuple[bool, str]:
    """Rebuild a new evidence database from a fully verified archive; never overwrite."""
    root = Path(archive_dir).expanduser()
    target = Path(destination).expanduser()
    if target.exists():
        return False, f"restore destination already exists; refusing to overwrite: {target}"
    valid, message = verify_evidence_archive(root)
    if not valid:
        return False, "archive restore refused: " + message
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    schema_version = manifest.get("schema_version")
    if type(schema_version) is not int or schema_version < 1:
        return False, "archive has no valid evidence schema version"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".archive-restore.tmp", dir=target.parent
    )
    os.close(fd)
    os.unlink(temporary_name)
    temporary = Path(temporary_name)
    store = None
    try:
        store = EvidenceStore(StorageConfig(
            sqlite_path=str(temporary),
            schema_version=schema_version,
        ))
        restored = 0
        store._connection.execute("BEGIN IMMEDIATE")
        try:
            for segment in manifest["segments"]:
                with gzip.open(root / segment["file"], "rt", encoding="utf-8") as stream:
                    for line in stream:
                        item = json.loads(line)
                        fields = item["fields"]
                        previous_hash = item["previous_hash"]
                        record_hash = item["record_hash"]
                        if record_hash != _hash_record(previous_hash, fields):
                            raise EvidenceError(
                                f"archive record hash mismatch at sequence {item['sequence']}"
                            )
                        store._connection.execute(
                            """INSERT INTO evidence_records
                               (sequence, record_id, record_type, schema_version, occurred_at,
                                payload_json, config_digest, previous_hash, record_hash)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                item["sequence"], fields["record_id"], fields["record_type"],
                                fields["schema_version"], fields["occurred_at"],
                                fields["payload_json"], fields["config_digest"],
                                previous_hash, record_hash,
                            ),
                        )
                        restored += 1
            store._connection.execute("COMMIT")
        except Exception:
            if store._connection.in_transaction:
                store._connection.execute("ROLLBACK")
            raise
        report = store.verify_integrity()
        if store.safe_hold or not report.ok or restored != manifest["total_records"]:
            raise EvidenceError("restored evidence database failed final verification")
        store.close()
        store = None
        check = sqlite3.connect(temporary)
        try:
            checkpoint = check.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if int(checkpoint[0]):
                raise EvidenceError("restored database WAL checkpoint remained busy")
            integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise EvidenceError(f"restored SQLite integrity check failed: {integrity}")
        finally:
            check.close()
        if target.exists():
            raise EvidenceError("restore destination appeared during restore; refusing to overwrite")
        os.replace(temporary, target)
        return True, f"archive restored and verified; records={restored}; destination={target}"
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError) as exc:
        return False, f"archive restore failed safely: {exc}"
    finally:
        if store is not None:
            store.close()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(temporary) + suffix)
            if candidate.exists():
                candidate.unlink()



def read_verified_evidence_records(
    path: str | Path,
    *,
    schema_version: int = 1,
) -> tuple[RecordEnvelope, ...]:
    """Read and verify a ledger through SQLite read-only mode; never initializes or writes it."""
    database = Path(path).expanduser()
    if not database.is_file():
        raise EvidenceError(f"evidence database does not exist: {database}")
    if type(schema_version) is not int or schema_version < 1:
        raise EvidenceError("expected evidence schema version must be positive")
    connection = sqlite3.connect(
        database.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=5,
    )
    connection.row_factory = sqlite3.Row
    try:
        sqlite_result = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if sqlite_result != "ok":
            raise EvidenceError(f"SQLite integrity check failed: {sqlite_result}")
        actual_schema = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if actual_schema != schema_version:
            raise EvidenceError(
                f"evidence schema version {actual_schema} does not match expected {schema_version}"
            )
        previous_hash = _GENESIS_HASH
        expected_sequence = 1
        records: list[RecordEnvelope] = []
        rows = connection.execute(
            """SELECT sequence, record_id, record_type, schema_version, occurred_at,
                      payload_json, config_digest, previous_hash, record_hash
               FROM evidence_records ORDER BY sequence"""
        )
        for row in rows:
            sequence = int(row["sequence"])
            if sequence != expected_sequence:
                raise EvidenceError(
                    f"evidence sequence gap: expected {expected_sequence}, found {sequence}"
                )
            fields = {
                "record_id": row["record_id"],
                "record_type": row["record_type"],
                "schema_version": row["schema_version"],
                "occurred_at": row["occurred_at"],
                "payload_json": row["payload_json"],
                "config_digest": row["config_digest"],
            }
            if row["previous_hash"] != previous_hash:
                raise EvidenceError(f"hash-chain predecessor mismatch at sequence {sequence}")
            expected_hash = _hash_record(previous_hash, fields)
            if row["record_hash"] != expected_hash:
                raise EvidenceError(f"record hash mismatch at sequence {sequence}")
            try:
                occurred_at = as_utc(datetime.fromisoformat(row["occurred_at"]))
                payload = json.loads(row["payload_json"])
                record = RecordEnvelope(
                    record_id=row["record_id"],
                    record_type=row["record_type"],
                    schema_version=row["schema_version"],
                    occurred_at=occurred_at,
                    payload=payload,
                    config_digest=row["config_digest"],
                )
            except (DomainError, TypeError, ValueError, KeyError) as exc:
                raise EvidenceError(f"invalid evidence envelope at sequence {sequence}") from exc
            records.append(record)
            previous_hash = row["record_hash"]
            expected_sequence += 1
        return tuple(records)
    except sqlite3.Error as exc:
        raise EvidenceError(f"read-only evidence verification failed: {exc}") from exc
    finally:
        connection.close()
