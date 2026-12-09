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
    eligible = tuple(sorted(set(raw_eligible)))
    requested = tuple(sorted(set(raw_requested)))
    if (not eligible or len(eligible) != len(raw_eligible)
            or any(not isinstance(s, str) or not s or s != s.strip().upper()
                   for s in eligible)):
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


def submit_order(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("V5_MARKET_QUALITY_CAPTURE_HAS_NO_ORDER_AUTHORITY")
