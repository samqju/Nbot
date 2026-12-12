"""Point-in-time refresh of shortlisted market quotes before depth and decisions.

The initial full-universe snapshot is used only to screen. This adapter refreshes
bid/ask, 24h quote volume and funding for the preliminary shortlist, immediately
before depth capture. Every requested symbol receives explicit coverage.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any
import math

from .binance_public import BinanceUsdMPublicClient
from .models import SourceCapture
from .v5_market_quality import parse_depth
from .v5_selection import DepthSnapshot
from .v5_preliminary_screen import PreliminaryScreenBatch, VERSION as SCREEN_VERSION

VERSION = "NBOT_V5_SHORTLIST_MARKET_REFRESH_V1"
ORDER_AUTHORITY = "NONE"


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


def _number(value: Any, *, positive: bool = False) -> float:
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0):
        raise ValueError("V5_SHORTLIST_MARKET_NUMBER_INVALID")
    return number


@dataclass(frozen=True)
class RefreshedMarketSymbol:
    symbol: str
    status: str
    reason: str | None
    quote_volume_24h_usd: float | None
    bid_price: float | None
    ask_price: float | None
    funding_rate: float | None
    ticker_capture: SourceCapture | None
    book_capture: SourceCapture | None
    premium_capture: SourceCapture | None
    digest: str
    depth: DepthSnapshot | None = None
    decision_as_of_ms: int | None = None


@dataclass(frozen=True)
class ShortlistMarketRefresh:
    event_open_ms: int
    screen_digest: str
    screen_finished_at_ms: int
    finished_at_ms: int
    records: tuple[RefreshedMarketSymbol, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY

    @property
    def complete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.records if row.status == "COMPLETE")

    @property
    def incomplete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.records if row.status != "COMPLETE")

    @property
    def depth_complete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.records if row.depth is not None)


def _single_symbol(payload: object, symbol: str, source: str) -> dict[str, Any]:
    if isinstance(payload, dict):
        rows = [payload]
    elif isinstance(payload, list):
        rows = [row for row in payload if isinstance(row, dict)]
    else:
        rows = []
    matches = [row for row in rows if row.get("symbol") == symbol]
    if len(matches) != 1:
        raise ValueError("V5_SHORTLIST_" + source + "_SYMBOL_MISSING_OR_DUPLICATE")
    return matches[0]


def capture_shortlist_market_refresh(
    client: BinanceUsdMPublicClient,
    *,
    screen: PreliminaryScreenBatch,
    screen_finished_at_ms: int,
) -> ShortlistMarketRefresh:
    """Refresh three market-context endpoints then depth per shortlisted symbol."""
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_SHORTLIST_MARKET_PUBLIC_CLIENT_REQUIRED")
    if (not isinstance(screen, PreliminaryScreenBatch)
            or screen.version != SCREEN_VERSION
            or screen.order_authority != ORDER_AUTHORITY):
        raise ValueError("V5_SHORTLIST_SCREEN_INVALID")
    if (type(screen_finished_at_ms) is not int
            or screen_finished_at_ms < 0):
        raise ValueError("V5_SHORTLIST_SCREEN_TIME_INVALID")
    local_before = client.local_time_ms()
    server_before = client.server_time_ms()
    started = max(local_before, server_before)
    if (abs(local_before - server_before) > client.config.max_server_clock_skew_ms
            or started < screen_finished_at_ms):
        raise ValueError("V5_SHORTLIST_MARKET_REFRESH_PRECEDES_SCREEN")
    if (len(screen.shortlist_symbols) > 20
            or any(not isinstance(s, str) or not s or s != s.strip().upper()
                   for s in screen.shortlist_symbols)
            or len(set(screen.shortlist_symbols)) != len(screen.shortlist_symbols)):
        raise ValueError("V5_SHORTLIST_MARKET_SCOPE_INVALID")

    records: list[RefreshedMarketSymbol] = []
    for symbol in screen.shortlist_symbols:
        ticker_capture = book_capture = premium_capture = None
        volume = bid = ask = funding = None
        reasons: list[str] = []
        try:
            ticker_raw, ticker_capture = client._get_timed(
                "v5_shortlist_ticker_24h", "/fapi/v1/ticker/24hr", {"symbol": symbol}
            )
            ticker = _single_symbol(ticker_raw, symbol, "TICKER")
            volume = _number(ticker.get("quoteVolume"))
            if volume < 0:
                raise ValueError("V5_SHORTLIST_TICKER_VOLUME_INVALID")
        except Exception as exc:
            reasons.append("TICKER_REFRESH_FAILED:" + type(exc).__name__ + ":" + str(exc))
        try:
            book_raw, book_capture = client._get_timed(
                "v5_shortlist_book_ticker", "/fapi/v1/ticker/bookTicker", {"symbol": symbol}
            )
            book = _single_symbol(book_raw, symbol, "BOOK")
            bid = _number(book.get("bidPrice"), positive=True)
            ask = _number(book.get("askPrice"), positive=True)
            if ask <= bid:
                raise ValueError("V5_SHORTLIST_BOOK_NOT_TWO_SIDED")
        except Exception as exc:
            reasons.append("BOOK_REFRESH_FAILED:" + type(exc).__name__ + ":" + str(exc))
        try:
            premium_raw, premium_capture = client._get_timed(
                "v5_shortlist_premium_index", "/fapi/v1/premiumIndex", {"symbol": symbol}
            )
            premium = _single_symbol(premium_raw, symbol, "PREMIUM")
            funding = _number(premium.get("lastFundingRate"))
        except Exception as exc:
            reasons.append("PREMIUM_REFRESH_FAILED:" + type(exc).__name__ + ":" + str(exc))
        captures = (ticker_capture, book_capture, premium_capture)
        expected_sources = (
            "v5_shortlist_ticker_24h", "v5_shortlist_book_ticker",
            "v5_shortlist_premium_index",
        )
        if any(c is not None and c.started_at_ms < screen_finished_at_ms for c in captures):
            reasons.append("REFRESH_CAPTURE_PRECEDES_SCREEN")
        if any(c is not None and c.source != expected
               for c, expected in zip(captures, expected_sources)):
            reasons.append("REFRESH_SOURCE_PROVENANCE_INVALID")
        depth = None
        decision_as_of_ms = None
        if all(c is not None for c in captures) and not reasons:
            context_captured_at_ms = max(c.finished_at_ms for c in captures)
            try:
                depth_raw, depth_capture = client._get_timed(
                    "v5_shortlist_depth", "/fapi/v1/depth",
                    {"symbol": symbol, "limit": 20},
                )
                if (depth_capture.source != "v5_shortlist_depth"
                        or depth_capture.started_at_ms < context_captured_at_ms
                        or depth_capture.started_at_ms < screen_finished_at_ms
                        or depth_capture.finished_at_ms < depth_capture.started_at_ms):
                    raise ValueError("V5_SHORTLIST_DEPTH_PRECEDES_OR_INVALID")
                depth = parse_depth(depth_raw, depth_capture, symbol=symbol)
                decision_as_of_ms = client.local_time_ms()
                if decision_as_of_ms < depth.captured_at_ms:
                    raise ValueError("V5_SHORTLIST_DECISION_CLOCK_INVALID")
            except Exception as exc:
                reasons.append("DEPTH_REFRESH_FAILED:" + type(exc).__name__ + ":" + str(exc))
        status = "COMPLETE" if all(c is not None for c in captures) and depth is not None and not reasons else "INCOMPLETE"
        payload = {
            "version": VERSION, "event": screen.event_open_ms,
            "screen_digest": screen.digest, "symbol": symbol,
            "status": status, "reasons": reasons, "volume": volume,
            "bid": bid, "ask": ask, "funding": funding,
            "captures": [None if c is None else asdict(c) for c in captures],
            "depth": None if depth is None else asdict(depth),
            "decision_as_of_ms": decision_as_of_ms,
        }
        records.append(RefreshedMarketSymbol(
            symbol, status, "|".join(reasons) if reasons else None,
            volume, bid, ask, funding, ticker_capture, book_capture,
            premium_capture, _digest(payload), depth, decision_as_of_ms,
        ))

    local_after = client.local_time_ms()
    server_after = client.server_time_ms()
    finished = max(local_after, server_after)
    if (local_after < local_before or server_after < server_before
            or abs(local_after - server_after) > client.config.max_server_clock_skew_ms
            or finished < started):
        raise ValueError("V5_SHORTLIST_MARKET_REFRESH_CLOCK_CHANGED")
    payload = {
        "version": VERSION, "event": screen.event_open_ms,
        "screen_digest": screen.digest, "screen_finished_at_ms": screen_finished_at_ms,
        "finished_at_ms": finished, "records": [asdict(row) for row in records],
    }
    return ShortlistMarketRefresh(
        screen.event_open_ms, screen.digest, screen_finished_at_ms,
        finished, tuple(records), _digest(payload),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_SHORTLIST_MARKET_REFRESH_HAS_NO_ORDER_AUTHORITY")
