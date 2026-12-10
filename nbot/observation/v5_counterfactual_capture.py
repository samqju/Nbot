"""Full-universe future-candle capture for V5 counterfactual replay.

This module captures a matured 4-hour forward window for every symbol represented
in a frozen V5 decision batch. It is data acquisition only: it does not infer
fills, stops, outcomes, funding, or training labels. Missing symbols remain
explicitly incomplete. No scheduler, private API, or order authority.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Mapping

from .binance_public import BinanceUsdMPublicClient
from .models import Candle
from .v5_experience import DecisionBatch, INTERVAL_MS

VERSION = "NBOT_V5_COUNTERFACTUAL_CANDLES_V1"
ORDER_AUTHORITY = "NONE"
HORIZON_MS = 4 * 60 * 60 * 1000
BARS_PER_HORIZON = HORIZON_MS // INTERVAL_MS
DEFAULT_LEDGER = Path("data/observation/v5/counterfactual.db")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CounterfactualSymbolCoverage:
    symbol: str
    status: str
    reason: str | None
    candles: tuple[Candle, ...]
    digest: str


@dataclass(frozen=True)
class CounterfactualCandleBatch:
    event_open_ms: int
    decision_as_of_ms: int
    first_future_open_ms: int
    decision_batch_digest: str
    universe_digest: str
    started_at_ms: int
    finished_at_ms: int
    server_time_before_ms: int
    server_time_after_ms: int
    coverage: tuple[CounterfactualSymbolCoverage, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY

    @property
    def complete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.coverage if row.status == "COMPLETE")

    @property
    def incomplete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.coverage if row.status != "COMPLETE")


def _decision_batch_symbols(batch: DecisionBatch) -> tuple[str, ...]:
    if not isinstance(batch, DecisionBatch) or batch.order_authority != ORDER_AUTHORITY:
        raise ValueError("V5_COUNTERFACTUAL_DECISION_BATCH_INVALID")
    symbols = tuple(sorted({row.symbol for row in batch.records}))
    pairs = {(row.symbol, row.side) for row in batch.records}
    expected = {(symbol, side) for symbol in symbols for side in ("LONG", "SHORT")}
    if not symbols or pairs != expected or len(batch.records) != len(expected):
        raise ValueError("V5_COUNTERFACTUAL_DECISION_COVERAGE_INVALID")
    payload = {
        "event_open_ms": batch.event_open_ms,
        "universe_digest": batch.universe_digest,
        "candle_batch_digest": batch.candle_batch_digest,
        "policy_id": batch.policy_id,
        "records": [asdict(row) for row in batch.records],
    }
    if _digest(payload) != batch.digest:
        raise ValueError("V5_COUNTERFACTUAL_DECISION_BATCH_DIGEST_INVALID")
    return symbols


def build_counterfactual_candle_batch(
    *,
    decision_batch: DecisionBatch,
    decision_as_of_ms: int,
    started_at_ms: int,
    finished_at_ms: int,
    server_time_before_ms: int,
    server_time_after_ms: int,
    candles_by_symbol: Mapping[str, Mapping[int, Candle]],
    errors_by_symbol: Mapping[str, str],
) -> CounterfactualCandleBatch:
    symbols = _decision_batch_symbols(decision_batch)
    if type(decision_as_of_ms) is not int or decision_as_of_ms < decision_batch.event_open_ms + INTERVAL_MS:
        raise ValueError("V5_COUNTERFACTUAL_DECISION_AS_OF_INVALID")
    first_open = (decision_as_of_ms // INTERVAL_MS + 1) * INTERVAL_MS
    expected_times = tuple(first_open + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
    last_close = expected_times[-1] + INTERVAL_MS - 1
    if (any(type(x) is not int or x < 0 for x in (
            started_at_ms, finished_at_ms, server_time_before_ms, server_time_after_ms))
            or started_at_ms < last_close or finished_at_ms < started_at_ms
            or server_time_before_ms < last_close
            or started_at_ms < server_time_before_ms
            or server_time_after_ms < server_time_before_ms
            or finished_at_ms < server_time_after_ms
            or set(candles_by_symbol) - set(symbols)
            or set(errors_by_symbol) - set(symbols)
            or set(candles_by_symbol) & set(errors_by_symbol)):
        raise ValueError("V5_COUNTERFACTUAL_CAPTURE_WINDOW_OR_SCOPE_INVALID")

    rows = []
    for symbol in symbols:
        raw = candles_by_symbol.get(symbol)
        error = errors_by_symbol.get(symbol)
        if error is not None:
            status, reason, candles = "INCOMPLETE", (str(error).strip()[:500] or "FUTURE_CANDLE_FETCH_FAILED"), ()
        elif raw is None:
            status, reason, candles = "INCOMPLETE", "FUTURE_CANDLE_RESPONSE_MISSING", ()
        else:
            if set(raw) != set(expected_times):
                status, reason, candles = "INCOMPLETE", "FUTURE_CANDLE_WINDOW_INCOMPLETE", ()
            else:
                candles = tuple(raw[stamp] for stamp in expected_times)
                if any(not isinstance(c, Candle) or c.symbol != symbol
                       or c.open_time_ms != stamp
                       for c, stamp in zip(candles, expected_times)):
                    status, reason, candles = "INCOMPLETE", "FUTURE_CANDLE_ROW_INVALID", ()
                else:
                    status, reason = "COMPLETE", None
        payload = {
            "symbol": symbol, "status": status, "reason": reason,
            "candles": [asdict(c) for c in candles],
        }
        rows.append(CounterfactualSymbolCoverage(
            symbol, status, reason, tuple(candles), _digest(payload),
        ))

    payload = {
        "version": VERSION, "event_open_ms": decision_batch.event_open_ms,
        "decision_as_of_ms": decision_as_of_ms, "first_future_open_ms": first_open,
        "decision_batch_digest": decision_batch.digest,
        "universe_digest": decision_batch.universe_digest,
        "started_at_ms": started_at_ms, "finished_at_ms": finished_at_ms,
        "server_time_before_ms": server_time_before_ms,
        "server_time_after_ms": server_time_after_ms,
        "coverage": [asdict(row) for row in rows],
    }
    return CounterfactualCandleBatch(
        decision_batch.event_open_ms, decision_as_of_ms, first_open,
        decision_batch.digest, decision_batch.universe_digest,
        started_at_ms, finished_at_ms, server_time_before_ms, server_time_after_ms,
        tuple(rows), _digest(payload),
    )


def capture_counterfactual_horizon(
    client: BinanceUsdMPublicClient, *, decision_batch: DecisionBatch,
    decision_as_of_ms: int,
) -> CounterfactualCandleBatch:
    """Fetch 48 completed 5m bars after the common decision-time boundary."""
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_COUNTERFACTUAL_PUBLIC_CLIENT_REQUIRED")
    symbols = _decision_batch_symbols(decision_batch)
    if type(decision_as_of_ms) is not int or decision_as_of_ms < decision_batch.event_open_ms + INTERVAL_MS:
        raise ValueError("V5_COUNTERFACTUAL_DECISION_AS_OF_INVALID")
    first_open = (decision_as_of_ms // INTERVAL_MS + 1) * INTERVAL_MS
    open_times = tuple(first_open + i * INTERVAL_MS for i in range(BARS_PER_HORIZON))
    last_close = open_times[-1] + INTERVAL_MS - 1
    local_before = client.local_time_ms()
    server_before = client.server_time_ms()
    if (abs(local_before - server_before) > client.config.max_server_clock_skew_ms
            or server_before < last_close):
        raise ValueError("V5_COUNTERFACTUAL_HORIZON_NOT_MATURE_OR_CLOCK_UNSAFE")
    candles, errors = client.historical_candles_for_symbols(symbols, open_times)
    local_after = client.local_time_ms()
    server_after = client.server_time_ms()
    if (local_after < local_before or server_after < server_before
            or abs(local_after - server_after) > client.config.max_server_clock_skew_ms
            or server_after < last_close):
        raise ValueError("V5_COUNTERFACTUAL_CLOCK_CHANGED_DURING_CAPTURE")
    return build_counterfactual_candle_batch(
        decision_batch=decision_batch,
        decision_as_of_ms=decision_as_of_ms,
        started_at_ms=max(local_before, server_before),
        finished_at_ms=max(local_after, server_after),
        server_time_before_ms=server_before,
        server_time_after_ms=server_after,
        candles_by_symbol=candles,
        errors_by_symbol=errors,
    )


class V5CounterfactualCandleStore:
    """Append-only isolated ledger for matured future-candle coverage."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER) -> None:
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_COUNTERFACTUAL_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS v5_counterfactual_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    decision_batch_digest TEXT NOT NULL, universe_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_counterfactual_coverage(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('COMPLETE','INCOMPLETE')),
                    reason TEXT, digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol),
                    FOREIGN KEY(batch_digest) REFERENCES v5_counterfactual_batches(digest)
                );
                CREATE TABLE IF NOT EXISTS v5_counterfactual_candles(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    open_time_ms INTEGER NOT NULL, digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol,open_time_ms),
                    FOREIGN KEY(batch_digest,symbol)
                      REFERENCES v5_counterfactual_coverage(batch_digest,symbol)
                );
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_batches_no_update
                  BEFORE UPDATE ON v5_counterfactual_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_batches_no_delete
                  BEFORE DELETE ON v5_counterfactual_batches
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_BATCH'); END;
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_coverage_no_update
                  BEFORE UPDATE ON v5_counterfactual_coverage
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_COVERAGE'); END;
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_coverage_no_delete
                  BEFORE DELETE ON v5_counterfactual_coverage
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_COVERAGE'); END;
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_candles_no_update
                  BEFORE UPDATE ON v5_counterfactual_candles
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_CANDLE'); END;
                CREATE TRIGGER IF NOT EXISTS v5_counterfactual_candles_no_delete
                  BEFORE DELETE ON v5_counterfactual_candles
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_COUNTERFACTUAL_CANDLE'); END;
            """)

    def append(
        self, batch: CounterfactualCandleBatch, *,
        decision_batch: DecisionBatch,
    ) -> str:
        source_symbols = _decision_batch_symbols(decision_batch)
        symbols = tuple(row.symbol for row in batch.coverage)
        if (not isinstance(batch, CounterfactualCandleBatch)
                or batch.version != VERSION or batch.order_authority != ORDER_AUTHORITY
                or batch.decision_batch_digest != decision_batch.digest
                or batch.event_open_ms != decision_batch.event_open_ms
                or batch.universe_digest != decision_batch.universe_digest
                or symbols != source_symbols
                or len(set(symbols)) != len(symbols) or not symbols
                or symbols != tuple(sorted(symbols))
                or any(not isinstance(value, str) or len(value) != 64
                       or any(char not in "0123456789abcdef" for char in value)
                       for value in (batch.decision_batch_digest, batch.universe_digest))
                or type(batch.decision_as_of_ms) is not int
                or batch.first_future_open_ms != (
                    batch.decision_as_of_ms // INTERVAL_MS + 1
                ) * INTERVAL_MS):
            raise ValueError("V5_COUNTERFACTUAL_BATCH_INVALID")
        expected_times = tuple(
            batch.first_future_open_ms + i * INTERVAL_MS
            for i in range(BARS_PER_HORIZON)
        )
        last_close = expected_times[-1] + INTERVAL_MS - 1
        if (batch.started_at_ms < last_close
                or batch.server_time_before_ms < last_close
                or batch.finished_at_ms < batch.started_at_ms
                or batch.server_time_after_ms < batch.server_time_before_ms):
            raise ValueError("V5_COUNTERFACTUAL_BATCH_TIME_INVALID")
        for row in batch.coverage:
            if row.status == "COMPLETE":
                if (row.reason is not None or len(row.candles) != BARS_PER_HORIZON
                        or any(not isinstance(candle, Candle)
                               or candle.symbol != row.symbol
                               or candle.open_time_ms != stamp
                               for candle, stamp in zip(row.candles, expected_times))):
                    raise ValueError("V5_COUNTERFACTUAL_COMPLETE_COVERAGE_INVALID")
            elif row.status == "INCOMPLETE":
                if not row.reason or row.candles:
                    raise ValueError("V5_COUNTERFACTUAL_INCOMPLETE_COVERAGE_INVALID")
            else:
                raise ValueError("V5_COUNTERFACTUAL_COVERAGE_STATUS_INVALID")
        payload = {
            "version": VERSION, "event_open_ms": batch.event_open_ms,
            "decision_as_of_ms": batch.decision_as_of_ms,
            "first_future_open_ms": batch.first_future_open_ms,
            "decision_batch_digest": batch.decision_batch_digest,
            "universe_digest": batch.universe_digest,
            "started_at_ms": batch.started_at_ms, "finished_at_ms": batch.finished_at_ms,
            "server_time_before_ms": batch.server_time_before_ms,
            "server_time_after_ms": batch.server_time_after_ms,
            "coverage": [asdict(row) for row in batch.coverage],
        }
        if _digest(payload) != batch.digest:
            raise ValueError("V5_COUNTERFACTUAL_BATCH_DIGEST_INVALID")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            raw = _canonical({
                "version": VERSION, "event_open_ms": batch.event_open_ms,
                "decision_as_of_ms": batch.decision_as_of_ms,
                "first_future_open_ms": batch.first_future_open_ms,
                "decision_batch_digest": batch.decision_batch_digest,
                "universe_digest": batch.universe_digest,
                "started_at_ms": batch.started_at_ms, "finished_at_ms": batch.finished_at_ms,
                "server_time_before_ms": batch.server_time_before_ms,
                "server_time_after_ms": batch.server_time_after_ms,
                "digest": batch.digest, "record_count": len(batch.coverage),
            })
            conn.execute(
                "INSERT OR IGNORE INTO v5_counterfactual_batches VALUES(?,?,?,?,?)",
                (batch.digest,batch.event_open_ms,batch.decision_batch_digest,
                 batch.universe_digest,raw),
            )
            stored = conn.execute(
                "SELECT payload_json FROM v5_counterfactual_batches WHERE digest=?",
                (batch.digest,),
            ).fetchone()
            if stored is None or stored[0] != raw:
                raise ValueError("V5_COUNTERFACTUAL_BATCH_ID_REUSED")
            for row in batch.coverage:
                row_payload = {
                    "symbol": row.symbol, "status": row.status, "reason": row.reason,
                    "candles": [asdict(c) for c in row.candles],
                }
                if _digest(row_payload) != row.digest:
                    raise ValueError("V5_COUNTERFACTUAL_ROW_DIGEST_INVALID")
                row_raw = _canonical({
                    "symbol": row.symbol, "status": row.status, "reason": row.reason,
                    "digest": row.digest, "candle_count": len(row.candles),
                })
                conn.execute(
                    "INSERT OR IGNORE INTO v5_counterfactual_coverage VALUES(?,?,?,?,?,?)",
                    (batch.digest,row.symbol,row.status,row.reason,row.digest,row_raw),
                )
                saved = conn.execute(
                    "SELECT digest,payload_json FROM v5_counterfactual_coverage "
                    "WHERE batch_digest=? AND symbol=?",
                    (batch.digest,row.symbol),
                ).fetchone()
                if saved != (row.digest,row_raw):
                    raise ValueError("V5_COUNTERFACTUAL_COVERAGE_ID_REUSED")
                for candle in row.candles:
                    candle_raw = _canonical(asdict(candle))
                    candle_digest = _digest(asdict(candle))
                    conn.execute(
                        "INSERT OR IGNORE INTO v5_counterfactual_candles VALUES(?,?,?,?,?)",
                        (batch.digest,row.symbol,candle.open_time_ms,candle_digest,candle_raw),
                    )
                    saved_candle = conn.execute(
                        "SELECT digest,payload_json FROM v5_counterfactual_candles "
                        "WHERE batch_digest=? AND symbol=? AND open_time_ms=?",
                        (batch.digest,row.symbol,candle.open_time_ms),
                    ).fetchone()
                    if saved_candle != (candle_digest,candle_raw):
                        raise ValueError("V5_COUNTERFACTUAL_CANDLE_ID_REUSED")
        return batch.digest

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"batches": 0, "coverage_rows": 0, "candles": 0,
                    "order_authority": ORDER_AUTHORITY}
        with self._connect() as conn:
            batches = conn.execute("SELECT COUNT(*) FROM v5_counterfactual_batches").fetchone()[0]
            coverage = conn.execute("SELECT COUNT(*) FROM v5_counterfactual_coverage").fetchone()[0]
            candles = conn.execute("SELECT COUNT(*) FROM v5_counterfactual_candles").fetchone()[0]
        return {"batches": batches, "coverage_rows": coverage, "candles": candles,
                "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_COUNTERFACTUAL_CAPTURE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_COUNTERFACTUAL_CAPTURE_HAS_NO_ORDER_AUTHORITY")
