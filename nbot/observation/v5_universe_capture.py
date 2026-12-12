"""Full point-in-time Binance USD-M USDT perpetual universe capture for V5.

This is a read-only public-data bridge. It captures every exchangeInfo contract
row, explicitly classifies exclusions, and marks eligible instruments with
missing market context as incomplete rather than silently dropping them.
No private endpoints, credentials, orders, or import-time I/O.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from .binance_public import BinanceUsdMPublicClient
from .models import SourceCapture

VERSION = "NBOT_V5_FULL_UNIVERSE_CAPTURE_V1"
ORDER_AUTHORITY = "NONE"
FIVE_MINUTES_MS = 300_000


def _sha(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


@dataclass(frozen=True)
class UniverseInstrument:
    symbol: str
    status: str
    contract_type: str
    quote_asset: str
    eligible: bool
    exclusion_reason: str | None
    data_complete: bool
    data_reason: str | None
    quote_volume_24h_usd: float | None
    bid_price: float | None
    ask_price: float | None
    mark_price: float | None
    index_price: float | None
    funding_rate: float | None


@dataclass(frozen=True)
class UniverseSnapshot:
    event_open_ms: int
    captured_at_ms: int
    exchange_info_digest: str
    ticker_digest: str
    book_digest: str
    premium_digest: str
    source_captures: tuple[SourceCapture, ...]
    records: tuple[UniverseInstrument, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY

    @property
    def eligible_symbols(self) -> tuple[str, ...]:
        return tuple(sorted(x.symbol for x in self.records if x.eligible))

    @property
    def scan_ready_symbols(self) -> tuple[str, ...]:
        return tuple(sorted(x.symbol for x in self.records if x.eligible and x.data_complete))

    @property
    def incomplete_symbols(self) -> tuple[str, ...]:
        return tuple(sorted(x.symbol for x in self.records if x.eligible and not x.data_complete))

    @property
    def complete(self) -> bool:
        return bool(self.eligible_symbols) and not self.incomplete_symbols


def _index(rows: object, label: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(rows, list):
        raise ValueError("V5_UNIVERSE_" + label + "_PAYLOAD_INVALID")
    result: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("V5_UNIVERSE_" + label + "_ROW_INVALID")
        symbol = row.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
            raise ValueError("V5_UNIVERSE_SYMBOL_INVALID")
        if symbol in result:
            raise ValueError("V5_UNIVERSE_DUPLICATE_SYMBOL")
        result[symbol] = row
    return result


def build_universe_snapshot(
    *,
    event_open_ms: int,
    captured_at_ms: int,
    exchange_info: object,
    ticker_24h: object,
    book_ticker: object,
    premium_index: object,
    source_captures: tuple[SourceCapture, ...],
) -> UniverseSnapshot:
    """Build a complete exchange-contract inventory with explicit data gaps."""
    if (type(event_open_ms) is not int or event_open_ms < 0
            or event_open_ms % FIVE_MINUTES_MS
            or type(captured_at_ms) is not int
            or captured_at_ms < event_open_ms + FIVE_MINUTES_MS):
        raise ValueError("V5_UNIVERSE_EVENT_OR_CAPTURE_TIME_INVALID")
    if not isinstance(exchange_info, dict) or not isinstance(exchange_info.get("symbols"), list):
        raise ValueError("V5_UNIVERSE_EXCHANGE_INFO_INVALID")
    required_sources = {"v5_full_exchange_info", "v5_full_ticker_24h",
                        "v5_full_book_ticker", "v5_full_premium_index"}
    if (len(source_captures) != 4
            or {x.source for x in source_captures if isinstance(x, SourceCapture)} != required_sources
            or any(not isinstance(x, SourceCapture) for x in source_captures)
            or min(x.started_at_ms for x in source_captures) < event_open_ms + FIVE_MINUTES_MS - 1
            or max(x.finished_at_ms for x in source_captures) > captured_at_ms):
        raise ValueError("V5_UNIVERSE_SOURCE_PROVENANCE_INVALID")

    tickers = _index(ticker_24h, "TICKER")
    books = _index(book_ticker, "BOOK")
    premiums = _index(premium_index, "PREMIUM")
    seen: set[str] = set()
    records: list[UniverseInstrument] = []

    for row in exchange_info["symbols"]:
        if not isinstance(row, dict):
            raise ValueError("V5_UNIVERSE_EXCHANGE_ROW_INVALID")
        symbol = row.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
            raise ValueError("V5_UNIVERSE_SYMBOL_INVALID")
        if symbol in seen:
            raise ValueError("V5_UNIVERSE_DUPLICATE_SYMBOL")
        seen.add(symbol)

        status = str(row.get("status") or "")
        contract_type = str(row.get("contractType") or "")
        quote_asset = str(row.get("quoteAsset") or "")
        eligible = status == "TRADING" and contract_type == "PERPETUAL" and quote_asset == "USDT"
        reason = None
        if not eligible:
            if status != "TRADING":
                reason = "CONTRACT_NOT_TRADING"
            elif contract_type != "PERPETUAL":
                reason = "CONTRACT_NOT_PERPETUAL"
            else:
                reason = "QUOTE_ASSET_NOT_USDT"

        ticker = tickers.get(symbol)
        book = books.get(symbol)
        premium = premiums.get(symbol)
        volume = _finite(ticker.get("quoteVolume")) if ticker else None
        bid = _finite(book.get("bidPrice")) if book else None
        ask = _finite(book.get("askPrice")) if book else None
        mark = _finite(premium.get("markPrice")) if premium else None
        index_price = _finite(premium.get("indexPrice")) if premium else None
        funding = _finite(premium.get("lastFundingRate")) if premium else None

        gaps: list[str] = []
        if ticker is None or volume is None or volume < 0:
            gaps.append("TICKER_24H_MISSING_OR_INVALID")
        if book is None or bid is None or ask is None or bid <= 0 or ask < bid or ask <= 0:
            gaps.append("BOOK_TICKER_MISSING_OR_INVALID")
        if premium is None or mark is None or mark <= 0 or index_price is None or index_price <= 0 or funding is None:
            gaps.append("PREMIUM_INDEX_MISSING_OR_INVALID")

        records.append(UniverseInstrument(
            symbol=symbol, status=status, contract_type=contract_type,
            quote_asset=quote_asset, eligible=eligible,
            exclusion_reason=reason, data_complete=(not gaps),
            data_reason=";".join(gaps) if gaps else None,
            quote_volume_24h_usd=volume, bid_price=bid, ask_price=ask,
            mark_price=mark, index_price=index_price, funding_rate=funding,
        ))

    if not records:
        raise ValueError("V5_UNIVERSE_EMPTY_EXCHANGE_INFO")
    records.sort(key=lambda item: item.symbol)
    payload = {
        "version": VERSION, "event_open_ms": event_open_ms,
        "captured_at_ms": captured_at_ms,
        "exchange_info": exchange_info, "ticker_24h": ticker_24h,
        "book_ticker": book_ticker, "premium_index": premium_index,
        "source_captures": [asdict(x) for x in source_captures],
        "records": [asdict(x) for x in records],
    }
    return UniverseSnapshot(
        event_open_ms=event_open_ms, captured_at_ms=captured_at_ms,
        exchange_info_digest=_sha(exchange_info), ticker_digest=_sha(ticker_24h),
        book_digest=_sha(book_ticker), premium_digest=_sha(premium_index),
        source_captures=tuple(source_captures),
        records=tuple(records), digest=_sha(payload),
    )


def capture_full_universe(
    client: BinanceUsdMPublicClient, *, event_open_ms: int
) -> UniverseSnapshot:
    """Capture exchange-wide public context; never applies a top-N truncation."""
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_UNIVERSE_PUBLIC_BINANCE_CLIENT_REQUIRED")
    if type(event_open_ms) is not int or event_open_ms < 0 or event_open_ms % FIVE_MINUTES_MS:
        raise ValueError("V5_UNIVERSE_EVENT_INVALID")
    local_before = client.local_time_ms()
    server_before = client.server_time_ms()
    if (abs(local_before - server_before) > client.config.max_server_clock_skew_ms
            or server_before < event_open_ms + FIVE_MINUTES_MS - 1):
        raise ValueError("V5_UNIVERSE_CLOCK_OR_EVENT_NOT_READY")
    info, info_capture = client._get_timed("v5_full_exchange_info", "/fapi/v1/exchangeInfo")
    ticker, ticker_capture = client._get_timed("v5_full_ticker_24h", "/fapi/v1/ticker/24hr")
    book, book_capture = client._get_timed("v5_full_book_ticker", "/fapi/v1/ticker/bookTicker")
    premium, premium_capture = client._get_timed("v5_full_premium_index", "/fapi/v1/premiumIndex")
    server_after = client.server_time_ms()
    local_after = client.local_time_ms()
    captures = (info_capture, ticker_capture, book_capture, premium_capture)
    if any(not isinstance(x, SourceCapture) for x in captures):
        raise ValueError("V5_UNIVERSE_CAPTURE_PROVENANCE_INVALID")
    start = min(x.started_at_ms for x in captures)
    finish = max(local_after, *(x.finished_at_ms for x in captures))
    if (server_after < server_before or local_after < local_before
            or abs(local_after - server_after) > client.config.max_server_clock_skew_ms
            or start < event_open_ms + FIVE_MINUTES_MS - 1
            or finish < start or server_after < event_open_ms + FIVE_MINUTES_MS - 1):
        raise ValueError("V5_UNIVERSE_CONTEXT_OR_CLOCK_INVALID")
    return build_universe_snapshot(
        event_open_ms=event_open_ms, captured_at_ms=finish,
        exchange_info=info, ticker_24h=ticker, book_ticker=book,
        premium_index=premium, source_captures=captures,
    )


class V5UniverseLedger:
    """Append-only V5-only ledger of every contract and its capture quality."""

    def __init__(self, path: str | Path = "data/observation/v5/universe.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_UNIVERSE_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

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
                CREATE TABLE IF NOT EXISTS universe_scans(
                    digest TEXT PRIMARY KEY,
                    event_open_ms INTEGER NOT NULL,
                    captured_at_ms INTEGER NOT NULL,
                    version TEXT NOT NULL,
                    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
                    eligible_count INTEGER NOT NULL,
                    ready_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS universe_instruments(
                    scan_digest TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    eligible INTEGER NOT NULL CHECK(eligible IN (0,1)),
                    data_complete INTEGER NOT NULL CHECK(data_complete IN (0,1)),
                    exclusion_reason TEXT,
                    data_reason TEXT,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(scan_digest,symbol),
                    FOREIGN KEY(scan_digest) REFERENCES universe_scans(digest)
                );
                CREATE TRIGGER IF NOT EXISTS universe_scans_no_update
                BEFORE UPDATE ON universe_scans
                BEGIN SELECT RAISE(ABORT,'V5_UNIVERSE_SCANS_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS universe_scans_no_delete
                BEFORE DELETE ON universe_scans
                BEGIN SELECT RAISE(ABORT,'V5_UNIVERSE_SCANS_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS universe_instruments_no_update
                BEFORE UPDATE ON universe_instruments
                BEGIN SELECT RAISE(ABORT,'V5_UNIVERSE_INSTRUMENTS_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS universe_instruments_no_delete
                BEFORE DELETE ON universe_instruments
                BEGIN SELECT RAISE(ABORT,'V5_UNIVERSE_INSTRUMENTS_APPEND_ONLY'); END;
            """)

    def record(self, snapshot: UniverseSnapshot) -> str:
        if not isinstance(snapshot, UniverseSnapshot) or snapshot.version != VERSION:
            raise ValueError("V5_UNIVERSE_SNAPSHOT_INVALID")
        summary = {
            "version": snapshot.version, "event_open_ms": snapshot.event_open_ms,
            "captured_at_ms": snapshot.captured_at_ms, "digest": snapshot.digest,
            "exchange_info_digest": snapshot.exchange_info_digest,
            "ticker_digest": snapshot.ticker_digest, "book_digest": snapshot.book_digest,
            "premium_digest": snapshot.premium_digest,
            "source_captures": [asdict(x) for x in snapshot.source_captures],
            "eligible_count": len(snapshot.eligible_symbols),
            "ready_count": len(snapshot.scan_ready_symbols),
            "complete": snapshot.complete,
        }
        raw = json.dumps(summary, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO universe_scans VALUES(?,?,?,?,?,?,?,?)", (
                snapshot.digest, snapshot.event_open_ms, snapshot.captured_at_ms,
                snapshot.version, int(snapshot.complete), len(snapshot.eligible_symbols),
                len(snapshot.scan_ready_symbols), raw,
            ))
            existing = db.execute(
                "SELECT payload_json FROM universe_scans WHERE digest=?", (snapshot.digest,)
            ).fetchone()
            if existing is None or existing[0] != raw:
                raise ValueError("V5_UNIVERSE_SCAN_DIGEST_COLLISION")
            for item in snapshot.records:
                payload = json.dumps(asdict(item), sort_keys=True, separators=(",", ":"), allow_nan=False)
                db.execute("INSERT OR IGNORE INTO universe_instruments VALUES(?,?,?,?,?,?,?)", (
                    snapshot.digest, item.symbol, int(item.eligible), int(item.data_complete),
                    item.exclusion_reason, item.data_reason, payload,
                ))
                stored = db.execute(
                    "SELECT payload_json FROM universe_instruments WHERE scan_digest=? AND symbol=?",
                    (snapshot.digest, item.symbol),
                ).fetchone()
                if stored is None or stored[0] != payload:
                    raise ValueError("V5_UNIVERSE_INSTRUMENT_DIGEST_COLLISION")
        return snapshot.digest

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"version": VERSION, "scans": 0, "contracts": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            scans = db.execute("SELECT COUNT(*) FROM universe_scans").fetchone()[0]
            contracts = db.execute("SELECT COUNT(*) FROM universe_instruments").fetchone()[0]
        return {"version": VERSION, "scans": scans, "contracts": contracts, "order_authority": ORDER_AUTHORITY}


def submit_order(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("V5_UNIVERSE_CAPTURE_HAS_NO_ORDER_AUTHORITY")
