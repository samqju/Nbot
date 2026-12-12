"""Append-only, hash-chained journal for V5 virtual-trade replay events.

The journal stores market events before they are applied to the in-memory
paired-exit engine. It has no exchange connection and no order authority.
Recovery consumers must replay verified rows in order and fail closed on gaps.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from .v5_paired_exits import PairedTick

VERSION = "NBOT_V5_REPLAY_JOURNAL_V1"
ORDER_AUTHORITY = "NONE"
GENESIS = "0" * 64
_GAP_REASONS = {
    "WSS_DISCONNECTED", "WSS_GAP", "PROCESS_RESTART",
    "QUOTE_GAP", "FEED_UNCERTAIN",
}


def _encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_encode(value).encode("utf-8")).hexdigest()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value.lower()))


class V5ReplayJournal:
    """Durable per-position event journal with an independently verifiable chain."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_REPLAY_JOURNAL_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS v5_replay_metadata (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_replay_events (
                    decision_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    event_kind TEXT NOT NULL CHECK(event_kind IN ('TICK','GAP')),
                    symbol TEXT NOT NULL,
                    agg_id INTEGER,
                    payload_json TEXT NOT NULL,
                    previous_digest TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    PRIMARY KEY(decision_id, sequence),
                    UNIQUE(decision_id, symbol, agg_id)
                );
                CREATE TRIGGER IF NOT EXISTS v5_replay_no_update
                BEFORE UPDATE ON v5_replay_events
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_REPLAY_EVENT'); END;
                CREATE TRIGGER IF NOT EXISTS v5_replay_no_delete
                BEFORE DELETE ON v5_replay_events
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_REPLAY_EVENT'); END;
            """)
            for key, value in (("version", VERSION), ("order_authority", ORDER_AUTHORITY)):
                conn.execute(
                    "INSERT OR IGNORE INTO v5_replay_metadata(key,value) VALUES (?,?)",
                    (key, value),
                )
            metadata = dict(conn.execute("SELECT key,value FROM v5_replay_metadata"))
            if metadata.get("version") != VERSION or metadata.get("order_authority") != ORDER_AUTHORITY:
                raise ValueError("V5_REPLAY_JOURNAL_CONTRACT_MISMATCH")

    def _append(self, decision_id: str, kind: str, symbol: str,
                agg_id: int | None, payload: dict,
                expected_previous_agg_id: int | None = None) -> int:
        if not decision_id or not symbol or symbol != symbol.upper():
            raise ValueError("V5_REPLAY_EVENT_IDENTITY_INVALID")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute(
                "SELECT sequence,event_kind,agg_id,digest FROM v5_replay_events "
                "WHERE decision_id=? ORDER BY sequence DESC LIMIT 1",
                (decision_id,),
            ).fetchone()
            if agg_id is not None:
                duplicate = conn.execute(
                    "SELECT sequence,payload_json FROM v5_replay_events "
                    "WHERE decision_id=? AND symbol=? AND agg_id=?",
                    (decision_id, symbol, agg_id),
                ).fetchone()
                raw = _encode(payload)
                if duplicate is not None:
                    if duplicate[1] != raw:
                        raise ValueError("V5_REPLAY_EVENT_ID_REUSED_WITH_DIFFERENT_PAYLOAD")
                    return int(duplicate[0])
                if prior is None:
                    if (type(expected_previous_agg_id) is not int
                            or agg_id != expected_previous_agg_id + 1):
                        raise ValueError("V5_REPLAY_INITIAL_AGG_ID_NOT_CONTIGUOUS")
                elif prior[1] != "TICK" or agg_id != int(prior[2]) + 1:
                    raise ValueError("V5_REPLAY_AGG_ID_GAP_OR_EVENT_AFTER_GAP")
            sequence = 1 if prior is None else int(prior[0]) + 1
            previous = GENESIS if prior is None else prior[3]
            envelope = {
                "version": VERSION, "decision_id": decision_id,
                "sequence": sequence, "kind": kind, "symbol": symbol,
                "agg_id": agg_id, "payload": payload, "previous_digest": previous,
            }
            digest = _digest(envelope)
            conn.execute(
                "INSERT INTO v5_replay_events "
                "(decision_id,sequence,event_kind,symbol,agg_id,payload_json,previous_digest,digest) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (decision_id, sequence, kind, symbol, agg_id, _encode(payload), previous, digest),
            )
            return sequence

    def append_tick(self, decision_id: str, tick: PairedTick, *,
                    expected_previous_agg_id: int) -> int:
        if not isinstance(tick, PairedTick) or not _valid_digest(tick.source_digest):
            raise ValueError("V5_REPLAY_TICK_OR_SOURCE_DIGEST_INVALID")
        if (not tick.symbol or tick.symbol != tick.symbol.upper()
                or type(tick.agg_id) is not int or tick.agg_id < 0
                or type(tick.trade_time_ms) is not int or type(tick.receipt_time_ms) is not int
                or type(tick.quote_time_ms) is not int or type(tick.quote_update_id) is not int
                or tick.quote_update_id <= 0
                or type(expected_previous_agg_id) is not int
                or expected_previous_agg_id < 0):
            raise ValueError("V5_REPLAY_TICK_INVALID")
        return self._append(
            decision_id, "TICK", tick.symbol, tick.agg_id, asdict(tick),
            expected_previous_agg_id,
        )

    def append_gap(self, decision_id: str, symbol: str, *, at_ms: int, reason: str) -> int:
        if (reason not in _GAP_REASONS or type(at_ms) is not int or at_ms < 0
                or not symbol or symbol != symbol.upper()):
            raise ValueError("V5_REPLAY_GAP_INVALID")
        return self._append(
            decision_id, "GAP", symbol, None,
            {"at_ms": at_ms, "reason": reason},
        )

    def replay(self, decision_id: str, *, anchor_agg_id: int | None = None) -> tuple[dict, ...]:
        """Return events only after verifying sequence, payload and hash chain."""
        if not decision_id:
            raise ValueError("V5_REPLAY_DECISION_ID_REQUIRED")
        if not self.path.is_file():
            return ()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT sequence,event_kind,symbol,agg_id,payload_json,previous_digest,digest "
                "FROM v5_replay_events WHERE decision_id=? ORDER BY sequence",
                (decision_id,),
            ).fetchall()
        if anchor_agg_id is not None and (type(anchor_agg_id) is not int or anchor_agg_id < 0):
            raise ValueError("V5_REPLAY_ANCHOR_AGG_ID_INVALID")
        previous = GENESIS
        verified = []
        last_agg_id = anchor_agg_id
        last_kind = None
        for expected, row in enumerate(rows, start=1):
            sequence, kind, symbol, agg_id, raw, previous_digest, stored_digest = row
            if sequence != expected or previous_digest != previous:
                raise ValueError("V5_REPLAY_CHAIN_SEQUENCE_OR_LINK_INVALID")
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError("V5_REPLAY_PAYLOAD_INVALID") from exc
            envelope = {
                "version": VERSION, "decision_id": decision_id,
                "sequence": sequence, "kind": kind, "symbol": symbol,
                "agg_id": agg_id, "payload": payload, "previous_digest": previous,
            }
            if _digest(envelope) != stored_digest:
                raise ValueError("V5_REPLAY_CHAIN_DIGEST_INVALID")
            if kind == "TICK":
                tick = PairedTick(**payload)
                if (not _valid_digest(tick.source_digest) or tick.symbol != symbol
                        or tick.agg_id != agg_id
                        or (last_agg_id is not None and tick.agg_id != last_agg_id + 1)
                        or last_kind == "GAP"):
                    raise ValueError("V5_REPLAY_TICK_PROVENANCE_OR_SEQUENCE_INVALID")
                last_agg_id, last_kind = tick.agg_id, "TICK"
            elif kind == "GAP":
                if payload.get("reason") not in _GAP_REASONS:
                    raise ValueError("V5_REPLAY_GAP_PROVENANCE_INVALID")
                last_kind = "GAP"
            else:
                raise ValueError("V5_REPLAY_EVENT_KIND_INVALID")
            verified.append({
                "sequence": sequence, "kind": kind, "symbol": symbol,
                "agg_id": agg_id, "payload": payload, "digest": stored_digest,
            })
            previous = stored_digest
        return tuple(verified)

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_REPLAY_JOURNAL_HAS_NO_ORDER_AUTHORITY")
