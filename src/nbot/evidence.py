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


def archive_evidence_database(database_path: str | Path, archive_dir: str | Path) -> tuple[bool, str]:
    """Append newly committed evidence to immutable, independently verifiable archive segments.

    This operation never deletes or modifies live evidence. The archive manifest is
    published atomically only after the compressed segment has been written and hashed.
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
        temporary_segment = None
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

            previous_hash = _GENESIS_HASH
            checked = 0
            archived_sequence = int(manifest["last_sequence"])
            archived_hash = manifest["last_record_hash"]
            new_rows = []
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
                    new_rows.append({
                        "sequence": checked,
                        "fields": fields,
                        "previous_hash": previous_hash,
                        "record_hash": row["record_hash"],
                    })
                previous_hash = row["record_hash"]

            if archived_sequence > checked:
                return False, "archive is ahead of the live evidence database"
            if archived_sequence and checked < archived_sequence:
                return False, "live database is missing previously archived evidence"
            if not new_rows:
                return True, f"archive already current; records={checked}; no new segment required"
            if int(manifest["total_records"]) != archived_sequence:
                return False, "archive manifest count does not match its sequence anchor"

            start_sequence = new_rows[0]["sequence"]
            end_sequence = new_rows[-1]["sequence"]
            previous_anchor = new_rows[0]["previous_hash"]
            filename = f"segment-{start_sequence:020d}-{end_sequence:020d}.jsonl.gz"
            final_path = root / filename
            if final_path.exists():
                return False, f"refusing to overwrite existing archive segment: {filename}"
            handle = tempfile.NamedTemporaryFile(
                mode="wb", prefix=filename + ".", suffix=".tmp", dir=root, delete=False
            )
            temporary_segment = Path(handle.name)
            handle.close()
            with temporary_segment.open("wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as compressed:
                    for item in new_rows:
                        line = _archive_json(item).encode("utf-8") + b"\n"
                        compressed.write(line)
                raw.flush()
                os.fsync(raw.fileno())
            segment_hash = hashlib.sha256(temporary_segment.read_bytes()).hexdigest()
            os.replace(temporary_segment, final_path)
            temporary_segment = None

            segment_meta = {
                "file": filename,
                "sha256": segment_hash,
                "start_sequence": start_sequence,
                "end_sequence": end_sequence,
                "record_count": len(new_rows),
                "first_previous_hash": previous_anchor,
                "last_record_hash": new_rows[-1]["record_hash"],
            }
            updated = {
                "format": _ARCHIVE_FORMAT,
                "version": _ARCHIVE_VERSION,
                "schema_version": schema_version,
                "segments": list(manifest["segments"]) + [segment_meta],
                "total_records": checked,
                "last_sequence": end_sequence,
                "last_record_hash": new_rows[-1]["record_hash"],
            }
            manifest_temp = root / "manifest.json.tmp"
            with manifest_temp.open("w", encoding="utf-8") as stream:
                stream.write(_archive_json(updated))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(manifest_temp, manifest_path)
            return True, (
                f"archive updated; added={len(new_rows)}; total={checked}; "
                f"segment={filename}; final_hash={new_rows[-1]['record_hash']}"
            )
        finally:
            connection.rollback()
            connection.close()
            if temporary_segment is not None and temporary_segment.exists():
                temporary_segment.unlink()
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
