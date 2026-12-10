"""V5 read-only Binance funding settlement capture and evidence ledger.

This module uses the existing credential-free public market client. It does not
assume zero funding, infer missing settlements, or grant order authority.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from typing import Iterable

from .models import FundingEvent
from .v5_accounting import FundingSettlement
from .v5_virtual_trade import FundingCoverageProof

VERSION = "NBOT_V5_FUNDING_CAPTURE_V1"
ORDER_AUTHORITY = "NONE"
DEFAULT_LEDGER = Path("data/observation/v5/funding.db")


def _encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_encode(value).encode("utf-8")).hexdigest()


def _valid_symbol(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip().upper()


@dataclass(frozen=True)
class FundingCapture:
    symbol: str
    coverage_start_ms: int
    coverage_end_ms: int
    captured_at_ms: int
    settlements: tuple[FundingSettlement, ...]
    proof: FundingCoverageProof
    capture_digest: str
    raw_event_count: int


class V5FundingCaptureStore:
    """Append-only storage for captured funding evidence and its proof."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER) -> None:
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_FUNDING_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS v5_funding_metadata (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_funding_captures (
                    capture_digest TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    coverage_start_ms INTEGER NOT NULL,
                    coverage_end_ms INTEGER NOT NULL,
                    captured_at_ms INTEGER NOT NULL,
                    proof_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_funding_events (
                    symbol TEXT NOT NULL,
                    funding_time_ms INTEGER NOT NULL,
                    capture_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(symbol, funding_time_ms, capture_digest),
                    FOREIGN KEY(capture_digest)
                      REFERENCES v5_funding_captures(capture_digest)
                );
                CREATE TRIGGER IF NOT EXISTS v5_funding_captures_no_update
                BEFORE UPDATE ON v5_funding_captures
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_CAPTURE'); END;
                CREATE TRIGGER IF NOT EXISTS v5_funding_captures_no_delete
                BEFORE DELETE ON v5_funding_captures
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_CAPTURE'); END;
                CREATE TRIGGER IF NOT EXISTS v5_funding_events_no_update
                BEFORE UPDATE ON v5_funding_events
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_EVENT'); END;
                CREATE TRIGGER IF NOT EXISTS v5_funding_events_no_delete
                BEFORE DELETE ON v5_funding_events
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_FUNDING_EVENT'); END;
            """)
            for key, value in (("version", VERSION), ("order_authority", ORDER_AUTHORITY)):
                conn.execute(
                    "INSERT OR IGNORE INTO v5_funding_metadata(key,value) VALUES (?,?)",
                    (key, value),
                )
            metadata = dict(conn.execute("SELECT key,value FROM v5_funding_metadata"))
            if metadata.get("version") != VERSION or metadata.get("order_authority") != ORDER_AUTHORITY:
                raise ValueError("V5_FUNDING_LEDGER_CONTRACT_MISMATCH")

    def append(self, capture: FundingCapture) -> None:
        if not isinstance(capture, FundingCapture):
            raise ValueError("V5_FUNDING_CAPTURE_REQUIRED")
        payload = {
            "version": VERSION,
            "symbol": capture.symbol,
            "coverage_start_ms": capture.coverage_start_ms,
            "coverage_end_ms": capture.coverage_end_ms,
            "captured_at_ms": capture.captured_at_ms,
            "raw_event_count": capture.raw_event_count,
            "settlements": [asdict(event) for event in capture.settlements],
            "proof": asdict(capture.proof),
        }
        raw = _encode(payload)
        if _digest(payload) != capture.capture_digest:
            raise ValueError("V5_FUNDING_CAPTURE_DIGEST_INVALID")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO v5_funding_captures "
                "(capture_digest,symbol,coverage_start_ms,coverage_end_ms,captured_at_ms,proof_json,payload_json) "
                "VALUES (?,?,?,?,?,?,?)",
                (capture.capture_digest, capture.symbol, capture.coverage_start_ms,
                 capture.coverage_end_ms, capture.captured_at_ms,
                 _encode(asdict(capture.proof)), raw),
            )
            row = conn.execute(
                "SELECT payload_json FROM v5_funding_captures WHERE capture_digest=?",
                (capture.capture_digest,),
            ).fetchone()
            if row is None or row[0] != raw:
                raise ValueError("V5_FUNDING_CAPTURE_ID_REUSED")
            for event in capture.settlements:
                event_raw = _encode(asdict(event))
                conn.execute(
                    "INSERT OR IGNORE INTO v5_funding_events "
                    "(symbol,funding_time_ms,capture_digest,payload_json) VALUES (?,?,?,?)",
                    (event.symbol, event.time_ms, capture.capture_digest, event_raw),
                )
                stored = conn.execute(
                    "SELECT payload_json FROM v5_funding_events "
                    "WHERE symbol=? AND funding_time_ms=? AND capture_digest=?",
                    (event.symbol, event.time_ms, capture.capture_digest),
                ).fetchone()
                if stored is None or stored[0] != event_raw:
                    raise ValueError("V5_FUNDING_EVENT_ID_REUSED")

    def status(self) -> dict:
        if not self.path.is_file():
            return {"captures": 0, "events": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as conn:
            captures = conn.execute("SELECT COUNT(*) FROM v5_funding_captures").fetchone()[0]
            events = conn.execute("SELECT COUNT(*) FROM v5_funding_events").fetchone()[0]
        return {"captures": captures, "events": events, "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_FUNDING_CAPTURE_HAS_NO_ORDER_AUTHORITY")


def capture_funding_for_trade(
    client: object,
    symbol: str,
    *,
    entry_time_ms: int,
    exit_time_ms: int,
    captured_at_ms: int | None = None,
) -> FundingCapture:
    """Capture exact trade-window settlements through Binance's public history API.

    The existing public client recursively splits dense pages below Binance's
    1,000-row limit. Any API, parsing, ordering, mark-price, or clock failure
    produces an incomplete proof. A successful empty response is retained as
    an empty authoritative response, not silently replaced with zero funding.
    """
    if (not _valid_symbol(symbol) or type(entry_time_ms) is not int
            or type(exit_time_ms) is not int or entry_time_ms < 0
            or exit_time_ms <= entry_time_ms):
        raise ValueError("V5_FUNDING_CAPTURE_RANGE_INVALID")
    if not callable(getattr(client, "funding_history", None)) or not callable(
        getattr(client, "server_time_ms", None)
    ):
        raise ValueError("V5_FUNDING_PUBLIC_CLIENT_REQUIRED")

    gaps: list[str] = []
    settlements: list[FundingSettlement] = []
    raw_rows: list[dict] = []
    start_server_ms = -1
    end_server_ms = -1
    try:
        start_server_ms = int(client.server_time_ms())
        if start_server_ms < 0:
            raise ValueError("SERVER_TIME_INVALID")
        rows = tuple(client.funding_history(entry_time_ms, exit_time_ms))
        for row in rows:
            if not isinstance(row, FundingEvent):
                gaps.append("FUNDING_EVENT_TYPE_INVALID")
                continue
            if row.symbol != symbol:
                continue
            if not entry_time_ms <= row.funding_time_ms <= exit_time_ms:
                gaps.append("FUNDING_EVENT_OUTSIDE_REQUESTED_RANGE")
                continue
            raw_rows.append(asdict(row))
            if row.mark_price is None or not math.isfinite(float(row.mark_price)) or row.mark_price <= 0:
                gaps.append(f"MARK_PRICE_MISSING:{row.funding_time_ms}")
                continue
            try:
                settlements.append(FundingSettlement(
                    symbol=row.symbol, time_ms=row.funding_time_ms,
                    rate=float(row.funding_rate), mark_price=float(row.mark_price),
                ))
            except (TypeError, ValueError):
                gaps.append(f"FUNDING_EVENT_INVALID:{row.funding_time_ms}")
        ordered = sorted(settlements, key=lambda event: event.time_ms)
        if len({event.time_ms for event in ordered}) != len(ordered):
            gaps.append("FUNDING_SETTLEMENT_DUPLICATE_TIMESTAMP")
        settlements = ordered
        end_server_ms = int(client.server_time_ms())
        if end_server_ms < start_server_ms:
            gaps.append("SERVER_CLOCK_MOVED_BACKWARDS")
        if end_server_ms < exit_time_ms:
            gaps.append("COVERAGE_WINDOW_NOT_CLOSED")
    except Exception as exc:
        gaps.append(f"PUBLIC_FUNDING_CAPTURE_FAILED:{type(exc).__name__}")
        try:
            end_server_ms = int(client.server_time_ms())
        except Exception:
            end_server_ms = -1

    final_capture_ms = (
        end_server_ms if captured_at_ms is None else captured_at_ms
    )
    if type(final_capture_ms) is not int or final_capture_ms < 0:
        raise ValueError("V5_FUNDING_CAPTURE_TIME_INVALID")
    if end_server_ms < 0:
        gaps.append("SERVER_TIME_UNAVAILABLE")
    payload = {
        "version": VERSION, "source": "BINANCE_USDM_PUBLIC_FUNDING_RATE",
        "symbol": symbol, "coverage_start_ms": entry_time_ms,
        "coverage_end_ms": exit_time_ms, "captured_at_ms": final_capture_ms,
        "server_time_before_ms": start_server_ms,
        "server_time_after_ms": end_server_ms,
        "raw_rows": raw_rows, "settlements": [asdict(event) for event in settlements],
        "gaps": sorted(set(gaps)),
    }
    source_digest = _digest(payload)
    proof = FundingCoverageProof(
        symbol=symbol, coverage_start_ms=entry_time_ms,
        coverage_end_ms=exit_time_ms,
        complete=not gaps and end_server_ms >= exit_time_ms,
        gaps=tuple(sorted(set(gaps))), source_digest=source_digest,
    )
    capture_payload = {
        "version": VERSION, "symbol": symbol,
        "coverage_start_ms": entry_time_ms, "coverage_end_ms": exit_time_ms,
        "captured_at_ms": final_capture_ms,
        "raw_event_count": len(raw_rows),
        "settlements": [asdict(event) for event in settlements],
        "proof": asdict(proof),
    }
    return FundingCapture(
        symbol, entry_time_ms, exit_time_ms, final_capture_ms,
        tuple(settlements), proof, _digest(capture_payload), len(raw_rows),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_FUNDING_CAPTURE_HAS_NO_ORDER_AUTHORITY")
