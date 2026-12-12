"""Rate-budgeted V5 instrument and shortlisted depth capture.

Instrument rules are captured once for the complete eligible universe. Fresh
order-book depth is captured only for a bounded candidate subset: the Binance
request-weight budget and the selector's strict depth-freshness contract make
a whole-market depth burst unsafe. Every eligible symbol receives explicit
coverage status. No orders, scheduler, private endpoints or import-time I/O.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable

from .binance_public import BinanceUsdMPublicClient
from .models import SourceCapture
from .v5_selection import DepthSnapshot, Instrument
from .v5_market_quality import parse_depth

VERSION = "NBOT_V5_MARKET_QUALITY_CAPTURE_V1"
ORDER_AUTHORITY = "NONE"
DEFAULT_MAX_DEPTH_SYMBOLS = 20


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SymbolQualityCoverage:
    symbol: str
    instrument_status: str
    instrument_reason: str | None
    instrument_digest: str | None
    depth_status: str
    depth_reason: str | None
    depth_digest: str | None


@dataclass(frozen=True)
class FullUniverseQualityBatch:
    event_open_ms: int
    market_captured_at_ms: int
    instrument_capture: SourceCapture
    instruments: tuple[Instrument, ...]
    depths: tuple[DepthSnapshot, ...]
    coverage: tuple[SymbolQualityCoverage, ...]
    requested_depth_symbols: tuple[str, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY

    @property
    def instrument_complete(self) -> bool:
        return bool(self.coverage) and all(
            row.instrument_status == "CAPTURED" for row in self.coverage
        )

    @property
    def depth_complete_for_requested(self) -> bool:
        requested = set(self.requested_depth_symbols)
        return all(
            row.depth_status == "CAPTURED"
            for row in self.coverage if row.symbol in requested
        )


def _parse_instrument(row: object, captured_at_ms: int, source_digest: str) -> Instrument:
    if not isinstance(row, dict):
        raise ValueError("INSTRUMENT_ROW_INVALID")
    symbol = row.get("symbol")
    if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
        raise ValueError("INSTRUMENT_SYMBOL_INVALID")
    if row.get("quoteAsset") != "USDT" or row.get("contractType") != "PERPETUAL":
        raise ValueError("INSTRUMENT_CONTRACT_INVALID")
    filters = row.get("filters")
    if not isinstance(filters, list):
        raise ValueError("INSTRUMENT_FILTERS_MISSING")
    by_type: dict[str, dict[str, Any]] = {}
    for item in filters:
        if not isinstance(item, dict):
            raise ValueError("INSTRUMENT_FILTER_INVALID")
        kind = item.get("filterType")
        if not isinstance(kind, str) or kind in by_type:
            raise ValueError("INSTRUMENT_FILTER_DUPLICATE_OR_INVALID")
        by_type[kind] = item
    try:
        tick = float(by_type["PRICE_FILTER"]["tickSize"])
        lot = by_type["LOT_SIZE"]
        step = float(lot["stepSize"])
        minimum = float(lot["minQty"])
        maximum = float(lot["maxQty"])
        notional = float(by_type["MIN_NOTIONAL"]["notional"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("INSTRUMENT_FILTERS_MISSING_OR_INVALID") from exc
    import math
    if not all(math.isfinite(x) and x > 0 for x in (tick, step, minimum, maximum, notional)):
        raise ValueError("INSTRUMENT_FILTER_VALUES_INVALID")
    if minimum > maximum:
        raise ValueError("INSTRUMENT_LOT_RANGE_INVALID")
    return Instrument(
        symbol=symbol, tick_size=tick, quantity_step=step,
        min_notional=notional, trading=row.get("status") == "TRADING",
        captured_at_ms=captured_at_ms, min_qty=minimum, max_qty=maximum,
        source_digest=source_digest,
    )


def capture_full_universe_quality(
    client: BinanceUsdMPublicClient,
    *,
    event_open_ms: int,
    market_captured_at_ms: int,
    eligible_symbols: Iterable[str],
    depth_symbols: Iterable[str] = (),
    max_depth_symbols: int = DEFAULT_MAX_DEPTH_SYMBOLS,
) -> FullUniverseQualityBatch:
    """Capture rules for every eligible symbol and fresh depth for a bounded subset.

    Non-shortlisted depth is recorded as NOT_REQUESTED, not missing or healthy.
    Callers must provide a complete eligible universe from the V5 inventory.
    """
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_MARKET_QUALITY_PUBLIC_CLIENT_REQUIRED")
    if (type(event_open_ms) is not int or event_open_ms < 0
            or event_open_ms % 300_000 or type(market_captured_at_ms) is not int
            or market_captured_at_ms < event_open_ms + 300_000 - 1):
        raise ValueError("V5_MARKET_QUALITY_EVENT_WINDOW_INVALID")
    raw_eligible = tuple(eligible_symbols)
    raw_requested = tuple(depth_symbols)
    if (not raw_eligible or any(not isinstance(s, str) or not s or s != s.strip().upper()
                                for s in raw_eligible)):
        raise ValueError("V5_MARKET_QUALITY_UNIVERSE_INVALID")
    if any(not isinstance(s, str) or not s or s != s.strip().upper()
           for s in raw_requested):
        raise ValueError("V5_MARKET_QUALITY_DEPTH_SCOPE_INVALID")
    eligible = tuple(sorted(set(raw_eligible)))
    requested = tuple(sorted(set(raw_requested)))
    if len(eligible) != len(raw_eligible):
        raise ValueError("V5_MARKET_QUALITY_UNIVERSE_INVALID")
    if (type(max_depth_symbols) is not int or max_depth_symbols <= 0
            or len(requested) > max_depth_symbols
            or not set(requested).issubset(eligible)
            or len(requested) != len(raw_requested)):
        raise ValueError("V5_MARKET_QUALITY_DEPTH_SCOPE_INVALID")
    if len(requested) > DEFAULT_MAX_DEPTH_SYMBOLS:
        raise ValueError("V5_MARKET_QUALITY_DEPTH_BURST_TOO_LARGE")

    payload, capture = client._get_timed(
        "v5_full_universe_exchange_info", "/fapi/v1/exchangeInfo"
    )
    if capture.started_at_ms < market_captured_at_ms:
        raise ValueError("V5_MARKET_QUALITY_INSTRUMENT_CAPTURE_PRECEDES_MARKET")
    if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
        raise ValueError("V5_MARKET_QUALITY_EXCHANGE_INFO_INVALID")
    payload_digest = _digest({
        "payload": payload, "capture": asdict(capture),
        "source": "BINANCE_USDM_EXCHANGE_INFO", "version": VERSION,
    })

    exchange_rows: dict[str, object] = {}
    duplicate_symbols: set[str] = set()
    for row in payload["symbols"]:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol")
        if not isinstance(symbol, str):
            continue
        if symbol in exchange_rows:
            duplicate_symbols.add(symbol)
        else:
            exchange_rows[symbol] = row

    instruments: dict[str, Instrument] = {}
    instrument_errors: dict[str, str] = {}
    for symbol in eligible:
        if symbol in duplicate_symbols:
            instrument_errors[symbol] = "EXCHANGE_INFO_DUPLICATE_SYMBOL"
            continue
        row = exchange_rows.get(symbol)
        if row is None:
            instrument_errors[symbol] = "EXCHANGE_INFO_SYMBOL_MISSING"
            continue
        try:
            instruments[symbol] = _parse_instrument(row, capture.finished_at_ms, payload_digest)
        except (TypeError, ValueError) as exc:
            instrument_errors[symbol] = str(exc)

    depths: dict[str, DepthSnapshot] = {}
    depth_errors: dict[str, str] = {}
    for symbol in requested:
        try:
            body, timed = client._get_timed(
                "v5_depth", "/fapi/v1/depth", {"symbol": symbol, "limit": 20}
            )
            if timed.started_at_ms < market_captured_at_ms:
                raise ValueError("DEPTH_CAPTURE_PRECEDES_MARKET")
            depths[symbol] = parse_depth(body, timed, symbol=symbol)
        except Exception as exc:
            depth_errors[symbol] = f"{type(exc).__name__}:{exc}"

    coverage = tuple(
        SymbolQualityCoverage(
            symbol=symbol,
            instrument_status="CAPTURED" if symbol in instruments else "INCOMPLETE",
            instrument_reason=instrument_errors.get(symbol),
            instrument_digest=instruments[symbol].source_digest if symbol in instruments else None,
            depth_status=("CAPTURED" if symbol in depths else
                          "FAILED" if symbol in depth_errors else "NOT_REQUESTED"),
            depth_reason=depth_errors.get(symbol),
            depth_digest=depths[symbol].source_digest if symbol in depths else None,
        )
        for symbol in eligible
    )
    depth_tuple = tuple(depths[s] for s in sorted(depths))
    instrument_tuple = tuple(instruments[s] for s in sorted(instruments))
    requested_final = tuple(sorted(requested))
    digest = _digest({
        "version": VERSION, "event": event_open_ms,
        "market_capture": market_captured_at_ms, "instrument_capture": asdict(capture),
        "instruments": [asdict(x) for x in instrument_tuple],
        "depths": [asdict(x) for x in depth_tuple],
        "coverage": [asdict(x) for x in coverage],
        "requested_depth_symbols": requested_final,
    })
    return FullUniverseQualityBatch(
        event_open_ms, market_captured_at_ms, capture, instrument_tuple,
        depth_tuple, coverage, requested_final, digest,
    )



def capture_depth_for_shortlist(
    client: BinanceUsdMPublicClient,
    *,
    instrument_batch: FullUniverseQualityBatch,
    symbols: Iterable[str],
    not_before_ms: int,
    max_depth_symbols: int = DEFAULT_MAX_DEPTH_SYMBOLS,
) -> FullUniverseQualityBatch:
    """Capture fresh books after preliminary screening without refetching rules."""
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_MARKET_QUALITY_PUBLIC_CLIENT_REQUIRED")
    if (not isinstance(instrument_batch, FullUniverseQualityBatch)
            or instrument_batch.version != VERSION
            or instrument_batch.order_authority != ORDER_AUTHORITY):
        raise ValueError("V5_MARKET_QUALITY_INSTRUMENT_BATCH_INVALID")
    raw = tuple(symbols)
    requested = tuple(sorted(set(raw)))
    if (type(not_before_ms) is not int
            or not_before_ms < instrument_batch.market_captured_at_ms
            or type(max_depth_symbols) is not int or max_depth_symbols <= 0
            or len(requested) > min(max_depth_symbols, DEFAULT_MAX_DEPTH_SYMBOLS)
            or len(requested) != len(raw)
            or any(not isinstance(s, str) or not s or s != s.strip().upper()
                   for s in raw)):
        raise ValueError("V5_MARKET_QUALITY_DEPTH_SCOPE_INVALID")
    eligible = {row.symbol for row in instrument_batch.coverage}
    instruments = {row.symbol: row for row in instrument_batch.instruments}
    if not set(requested).issubset(eligible) or not set(requested).issubset(instruments):
        raise ValueError("V5_MARKET_QUALITY_DEPTH_SYMBOL_NOT_RULES_VERIFIED")

    depths: dict[str, DepthSnapshot] = {}
    errors: dict[str, str] = {}
    for symbol in requested:
        try:
            body, timed = client._get_timed(
                "v5_depth", "/fapi/v1/depth", {"symbol": symbol, "limit": 20}
            )
            if timed.started_at_ms < not_before_ms:
                raise ValueError("DEPTH_CAPTURE_PRECEDES_SCREEN_COMPLETION")
            if timed.finished_at_ms < timed.started_at_ms:
                raise ValueError("DEPTH_CAPTURE_TIME_INVALID")
            depths[symbol] = parse_depth(body, timed, symbol=symbol)
        except Exception as exc:
            errors[symbol] = f"{type(exc).__name__}:{exc}"

    coverage = tuple(
        SymbolQualityCoverage(
            symbol=row.symbol,
            instrument_status=row.instrument_status,
            instrument_reason=row.instrument_reason,
            instrument_digest=row.instrument_digest,
            depth_status=("CAPTURED" if symbol in depths else
                          "FAILED" if symbol in errors else "NOT_REQUESTED"),
            depth_reason=errors.get(symbol),
            depth_digest=depths[symbol].source_digest if symbol in depths else None,
        )
        for row in instrument_batch.coverage
        for symbol in (row.symbol,)
    )
    depth_tuple = tuple(depths[s] for s in sorted(depths))
    requested_final = tuple(sorted(requested))
    digest = _digest({
        "version": VERSION, "event": instrument_batch.event_open_ms,
        "market_capture": instrument_batch.market_captured_at_ms,
        "instrument_capture": asdict(instrument_batch.instrument_capture),
        "instruments": [asdict(x) for x in instrument_batch.instruments],
        "depths": [asdict(x) for x in depth_tuple],
        "coverage": [asdict(x) for x in coverage],
        "requested_depth_symbols": requested_final,
    })
    return FullUniverseQualityBatch(
        instrument_batch.event_open_ms, instrument_batch.market_captured_at_ms,
        instrument_batch.instrument_capture, instrument_batch.instruments,
        depth_tuple, coverage, requested_final, digest,
    )


def attach_shortlist_depths(
    instrument_batch: FullUniverseQualityBatch,
    refresh_batch: object,
) -> FullUniverseQualityBatch:
    """Bind per-symbol refreshed depth to the full-universe instrument coverage."""
    if (not isinstance(instrument_batch, FullUniverseQualityBatch)
            or instrument_batch.order_authority != ORDER_AUTHORITY
            or getattr(refresh_batch, "order_authority", None) != ORDER_AUTHORITY
            or getattr(refresh_batch, "event_open_ms", None) != instrument_batch.event_open_ms):
        raise ValueError("V5_QUALITY_SHORTLIST_REFRESH_LINEAGE_INVALID")
    records = tuple(getattr(refresh_batch, "records", ()))
    requested = tuple(row.symbol for row in records)
    if (len(requested) != len(set(requested))
            or len(requested) > DEFAULT_MAX_DEPTH_SYMBOLS):
        raise ValueError("V5_QUALITY_SHORTLIST_REFRESH_SCOPE_INVALID")
    eligible = {row.symbol for row in instrument_batch.coverage}
    if not set(requested).issubset(eligible):
        raise ValueError("V5_QUALITY_SHORTLIST_REFRESH_OUTSIDE_UNIVERSE")
    depths = {
        row.symbol: row.depth for row in records
        if getattr(row, "depth", None) is not None
    }
    errors = {
        row.symbol: (row.reason or "SHORTLIST_REFRESH_OR_DEPTH_INCOMPLETE")
        for row in records if getattr(row, "depth", None) is None
    }
    coverage = tuple(
        SymbolQualityCoverage(
            symbol=row.symbol,
            instrument_status=row.instrument_status,
            instrument_reason=row.instrument_reason,
            instrument_digest=row.instrument_digest,
            depth_status=("CAPTURED" if row.symbol in depths else
                          "FAILED" if row.symbol in requested else "NOT_REQUESTED"),
            depth_reason=errors.get(row.symbol),
            depth_digest=depths[row.symbol].source_digest if row.symbol in depths else None,
        )
        for row in instrument_batch.coverage
    )
    depth_tuple = tuple(depths[s] for s in sorted(depths))
    requested_final = tuple(sorted(requested))
    digest = _digest({
        "version": VERSION, "event": instrument_batch.event_open_ms,
        "market_capture": instrument_batch.market_captured_at_ms,
        "instrument_capture": asdict(instrument_batch.instrument_capture),
        "instruments": [asdict(x) for x in instrument_batch.instruments],
        "depths": [asdict(x) for x in depth_tuple],
        "coverage": [asdict(x) for x in coverage],
        "requested_depth_symbols": requested_final,
    })
    return FullUniverseQualityBatch(
        instrument_batch.event_open_ms, instrument_batch.market_captured_at_ms,
        instrument_batch.instrument_capture, instrument_batch.instruments,
        depth_tuple, coverage, requested_final, digest,
    )


def submit_order(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("V5_MARKET_QUALITY_CAPTURE_HAS_NO_ORDER_AUTHORITY")


class V5MarketQualityLedger:
    """Append-only V5-only persistence for full-universe quality coverage."""

    def __init__(self, path: str | Path = "data/observation/v5/market_quality.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_MARKET_QUALITY_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS quality_metadata(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quality_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    market_captured_at_ms INTEGER NOT NULL, version TEXT NOT NULL,
                    instrument_complete INTEGER NOT NULL,
                    expected_symbols INTEGER NOT NULL,
                    requested_depth_symbols INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quality_coverage(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol),
                    FOREIGN KEY(batch_digest) REFERENCES quality_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS quality_metadata_no_update
                  BEFORE UPDATE ON quality_metadata
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS quality_metadata_no_delete
                  BEFORE DELETE ON quality_metadata
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS quality_batches_no_update
                  BEFORE UPDATE ON quality_batches
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS quality_batches_no_delete
                  BEFORE DELETE ON quality_batches
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS quality_coverage_no_update
                  BEFORE UPDATE ON quality_coverage
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS quality_coverage_no_delete
                  BEFORE DELETE ON quality_coverage
                  BEGIN SELECT RAISE(ABORT,'V5_QUALITY_APPEND_ONLY'); END;
            """)
            db.execute("INSERT OR IGNORE INTO quality_metadata VALUES('version',?)", (VERSION,))
            db.execute("INSERT OR IGNORE INTO quality_metadata VALUES('order_authority',?)",
                       (ORDER_AUTHORITY,))
            metadata = dict(db.execute("SELECT key,value FROM quality_metadata"))
            if metadata != {"version": VERSION, "order_authority": ORDER_AUTHORITY}:
                raise ValueError("V5_QUALITY_SCHEMA_CONTRACT_MISMATCH")

    def record(self, batch: FullUniverseQualityBatch) -> str:
        if (not isinstance(batch, FullUniverseQualityBatch) or batch.version != VERSION
                or batch.order_authority != ORDER_AUTHORITY):
            raise ValueError("V5_QUALITY_BATCH_INVALID")
        symbols = tuple(row.symbol for row in batch.coverage)
        if not symbols or len(symbols) != len(set(symbols)):
            raise ValueError("V5_QUALITY_COVERAGE_UNIVERSE_INVALID")
        coverage_symbols = set(symbols)
        requested = set(batch.requested_depth_symbols)
        instruments = {x.symbol: x for x in batch.instruments}
        depths = {x.symbol: x for x in batch.depths}
        if (len(instruments) != len(batch.instruments)
                or len(depths) != len(batch.depths)
                or not set(instruments).issubset(coverage_symbols)
                or not set(depths).issubset(coverage_symbols)
                or not requested.issubset(coverage_symbols)):
            raise ValueError("V5_QUALITY_EVIDENCE_SCOPE_INVALID")
        for row in batch.coverage:
            if row.instrument_status not in {"CAPTURED", "INCOMPLETE"}:
                raise ValueError("V5_QUALITY_INSTRUMENT_STATUS_INVALID")
            if ((row.instrument_status == "CAPTURED") != (row.symbol in instruments)):
                raise ValueError("V5_QUALITY_INSTRUMENT_COVERAGE_MISMATCH")
            if row.instrument_status == "CAPTURED":
                if (row.instrument_reason is not None
                        or row.instrument_digest != instruments[row.symbol].source_digest
                        or len(row.instrument_digest) != 64):
                    raise ValueError("V5_QUALITY_INSTRUMENT_PROVENANCE_MISMATCH")
            elif not row.instrument_reason or row.instrument_digest is not None:
                raise ValueError("V5_QUALITY_INSTRUMENT_FAILURE_REASON_MISSING")
            expected_depth_status = (
                "CAPTURED" if row.symbol in depths else
                "FAILED" if row.symbol in requested else "NOT_REQUESTED"
            )
            if row.depth_status != expected_depth_status:
                raise ValueError("V5_QUALITY_DEPTH_COVERAGE_MISMATCH")
            if row.depth_status == "CAPTURED":
                if (row.depth_reason is not None
                        or row.depth_digest != depths[row.symbol].source_digest
                        or len(row.depth_digest) != 64):
                    raise ValueError("V5_QUALITY_DEPTH_PROVENANCE_MISMATCH")
            elif row.depth_status == "FAILED":
                if not row.depth_reason or row.depth_digest is not None:
                    raise ValueError("V5_QUALITY_DEPTH_FAILURE_REASON_MISSING")
            elif row.depth_reason is not None or row.depth_digest is not None:
                raise ValueError("V5_QUALITY_UNREQUESTED_DEPTH_HAS_EVIDENCE")
        expected_digest = _digest({
            "version": VERSION, "event": batch.event_open_ms,
            "market_capture": batch.market_captured_at_ms,
            "instrument_capture": asdict(batch.instrument_capture),
            "instruments": [asdict(x) for x in batch.instruments],
            "depths": [asdict(x) for x in batch.depths],
            "coverage": [asdict(x) for x in batch.coverage],
            "requested_depth_symbols": batch.requested_depth_symbols,
        })
        if expected_digest != batch.digest:
            raise ValueError("V5_QUALITY_BATCH_DIGEST_INVALID")
        summary = {
            "event_open_ms": batch.event_open_ms,
            "market_captured_at_ms": batch.market_captured_at_ms,
            "instrument_capture": asdict(batch.instrument_capture),
            "instrument_complete": batch.instrument_complete,
            "expected_symbols": len(batch.coverage),
            "requested_depth_symbols": len(batch.requested_depth_symbols),
            "requested_depth": batch.requested_depth_symbols,
            "digest": batch.digest, "version": batch.version,
            "order_authority": batch.order_authority,
        }
        raw = json.dumps(summary, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO quality_batches VALUES(?,?,?,?,?,?,?,?)", (
                batch.digest, batch.event_open_ms, batch.market_captured_at_ms,
                batch.version, int(batch.instrument_complete), len(batch.coverage),
                len(batch.requested_depth_symbols), raw,
            ))
            existing = db.execute(
                "SELECT payload_json FROM quality_batches WHERE digest=?", (batch.digest,)
            ).fetchone()
            if existing is None or existing[0] != raw:
                raise ValueError("V5_QUALITY_BATCH_DIGEST_COLLISION")
            instruments = {x.symbol: x for x in batch.instruments}
            depths = {x.symbol: x for x in batch.depths}
            for coverage in batch.coverage:
                payload = {
                    "coverage": asdict(coverage),
                    "instrument": asdict(instruments[coverage.symbol])
                        if coverage.symbol in instruments else None,
                    "depth": asdict(depths[coverage.symbol])
                        if coverage.symbol in depths else None,
                }
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False)
                row_digest = _digest(payload)
                db.execute("INSERT OR IGNORE INTO quality_coverage VALUES(?,?,?,?)", (
                    batch.digest, coverage.symbol, row_digest, encoded,
                ))
                stored = db.execute(
                    "SELECT digest,payload_json FROM quality_coverage "
                    "WHERE batch_digest=? AND symbol=?",
                    (batch.digest, coverage.symbol),
                ).fetchone()
                if stored != (row_digest, encoded):
                    raise ValueError("V5_QUALITY_COVERAGE_DIGEST_COLLISION")
        return batch.digest

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"version": VERSION, "batches": 0, "coverage_rows": 0,
                    "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            batches = db.execute("SELECT COUNT(*) FROM quality_batches").fetchone()[0]
            rows = db.execute("SELECT COUNT(*) FROM quality_coverage").fetchone()[0]
        return {"version": VERSION, "batches": batches, "coverage_rows": rows,
                "order_authority": ORDER_AUTHORITY}
