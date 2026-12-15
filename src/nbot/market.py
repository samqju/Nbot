"""Public USD-M futures snapshots and full-universe coverage accounting."""

from __future__ import annotations

from collections import Counter, defaultdict
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum
import hashlib
import inspect
import json
import time
from typing import Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from .clock import as_utc, utc_now
from .config import MarketConfig
from .domain import DataStatus
from .identity import stable_id


BASE_URL = "https://fapi.binance.com"


class MarketDataError(RuntimeError):
    """Public market data could not be safely acquired or interpreted."""


class CoverageStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class ExcludedSymbol:
    symbol: str
    reason_code: str


@dataclass(frozen=True, slots=True)
class MarketSymbol:
    symbol: str
    base_asset: str
    quote_asset: str
    margin_asset: str
    onboard_date_ms: int
    delivery_date_ms: int
    price_tick_size: Decimal
    quantity_step_size: Decimal
    minimum_quantity: Decimal
    market_quantity_step_size: Decimal
    market_minimum_quantity: Decimal


@dataclass(frozen=True, slots=True)
class Ticker24h:
    symbol: str
    last_price: Decimal
    quote_volume: Decimal
    price_change_percent: Decimal
    close_time_ms: int
    high_price: Decimal | None = None
    low_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class BookQuote:
    symbol: str
    bid_price: Decimal
    bid_quantity: Decimal
    ask_price: Decimal
    ask_quantity: Decimal
    time_ms: int


@dataclass(frozen=True, slots=True)
class SymbolObservation:
    symbol: str
    status: DataStatus
    ticker: Ticker24h | None
    reason_code: str | None = None
    quote: BookQuote | None = None


@dataclass(frozen=True, slots=True)
class CoverageReport:
    status: CoverageStatus
    expected_count: int
    received_count: int
    valid_count: int
    stale_count: int
    invalid_count: int
    missing_symbols: tuple[str, ...]
    duplicate_symbols: tuple[str, ...]
    unexpected_symbols: tuple[str, ...]
    invalid_ticker_rows: int
    missing_quote_symbols: tuple[str, ...] = ()
    duplicate_quote_symbols: tuple[str, ...] = ()
    unexpected_quote_symbols: tuple[str, ...] = ()
    stale_quote_count: int = 0
    invalid_quote_count: int = 0
    invalid_quote_rows: int = 0


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    snapshot_id: str
    source_digest: str
    exchange_time_ms: int | None
    local_receive_time: datetime
    eligible_symbols: tuple[MarketSymbol, ...]
    excluded_symbols: tuple[ExcludedSymbol, ...]
    observations: tuple[SymbolObservation, ...]
    coverage: CoverageReport
    error: str | None = None


class JsonTransport(Protocol):
    def get_json(self, path: str) -> object:
        """Fetch a public JSON endpoint using GET only."""


class UrllibJsonTransport:
    """Small standard-library transport with no API key or signed-request support."""

    def __init__(self, timeout_seconds: int) -> None:
        self._timeout_seconds = timeout_seconds

    def get_json(self, path: str) -> object:
        endpoint = path.partition("?")[0]
        allowed_endpoints = {
            "/fapi/v1/exchangeInfo",
            "/fapi/v1/ticker/24hr",
            "/fapi/v1/ticker/bookTicker",
            "/fapi/v1/time",
            "/fapi/v1/klines",
            "/fapi/v1/aggTrades",
            "/fapi/v1/fundingRate",
        }
        if endpoint not in allowed_endpoints:
            raise MarketDataError("endpoint is not on the public market-data allowlist")
        request = Request(
            BASE_URL + path,
            headers={"Accept": "application/json", "User-Agent": "Nbot-V6/0.1"},
            method="GET",
        )
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MarketDataError(f"invalid JSON response from {path}") from exc


def _as_int(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise MarketDataError(f"{field} must be a non-negative integer")
    return value


def _as_decimal(value: object, field: str, *, positive: bool = False) -> Decimal:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise MarketDataError(f"{field} must be a decimal string or integer")
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise MarketDataError(f"{field} is not a valid decimal") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise MarketDataError(f"{field} must be finite" + (" and positive" if positive else ""))
    return result


def _digest(value: object) -> str:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise MarketDataError("source payload is not canonical JSON") from exc
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _utc_from_ms(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)



@dataclass(frozen=True, slots=True)
class CompletedCandle:
    open_time_ms: int
    close_time_ms: int
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    close_price: Decimal
    base_volume: Decimal
    quote_volume: Decimal
    trade_count: int
    taker_buy_base_volume: Decimal
    taker_buy_quote_volume: Decimal


@dataclass(frozen=True, slots=True)
class CandleSnapshot:
    snapshot_id: str
    symbol: str
    interval: str
    as_of_ms: int
    received_at: datetime
    status: DataStatus
    candles: tuple[CompletedCandle, ...]
    forming_candle_count: int
    source_digest: str
    error: str | None = None



@dataclass(frozen=True, slots=True)
class AggregateTradeEvent:
    symbol: str
    aggregate_trade_id: int
    first_trade_id: int
    last_trade_id: int
    price: Decimal
    quantity: Decimal
    trade_time_ms: int
    event_time_ms: int
    receive_time_ms: int
    buyer_is_maker: bool

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise MarketDataError("aggregate trade symbol must be non-empty")
        for name in ("aggregate_trade_id", "first_trade_id", "last_trade_id", "trade_time_ms", "event_time_ms", "receive_time_ms"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise MarketDataError(f"aggregate trade {name} must be a non-negative integer")
        if self.first_trade_id > self.last_trade_id:
            raise MarketDataError("aggregate trade first ID exceeds last ID")
        for name in ("price", "quantity"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise MarketDataError(f"aggregate trade {name} must be a positive finite Decimal")
        if type(self.buyer_is_maker) is not bool:
            raise MarketDataError("aggregate trade buyer_is_maker must be boolean")


@dataclass(frozen=True, slots=True)
class AggregateTradeHistorySnapshot:
    symbol: str
    as_of_ms: int
    start_time_ms: int | None
    from_id: int | None
    received_at: datetime
    status: DataStatus
    events: tuple[AggregateTradeEvent, ...]
    source_digest: str
    error: str | None = None

class BinancePublicMarketAdapter:
    """Captures broad REST snapshots; it never subscribes to streams or submits orders."""

    def __init__(
        self,
        config: MarketConfig,
        transport: JsonTransport | None = None,
        now_fn: Callable[[], datetime] = utc_now,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if config.exchange != "binance":
            raise MarketDataError("this adapter supports only the Binance USD-M public market")
        self._config = config
        self._transport = transport or UrllibJsonTransport(config.request_timeout_seconds)
        self._now_fn = now_fn
        self._sleep_fn = sleep_fn

    def current_time_ms(self) -> int:
        """Return the adapter's injected UTC clock as Unix milliseconds."""
        return int(as_utc(self._now_fn()).timestamp() * 1000)

    def fetch_book_quote(self, symbol: str) -> BookQuote:
        """Fetch one executable REST book quote and timestamp it conservatively.

        Binance bookTicker has no exchange event timestamp. Read server time
        first, then the symbol quote, so the stored timestamp cannot make a
        later quote appear newer than the conservative server-time boundary.
        """
        if not isinstance(symbol, str) or not symbol.isalnum() or symbol.upper() != symbol:
            raise MarketDataError("book quote symbol is invalid")
        time_payload = self._get("/fapi/v1/time")
        if not isinstance(time_payload, dict):
            raise MarketDataError("exchange server-time response is invalid")
        server_time_ms = _as_int(time_payload.get("serverTime"), "serverTime")
        payload = self._get(f"/fapi/v1/ticker/bookTicker?symbol={symbol}")
        if not isinstance(payload, dict) or payload.get("symbol") != symbol:
            raise MarketDataError("symbol book-ticker response is invalid")
        return BookQuote(
            symbol=symbol,
            bid_price=_as_decimal(payload.get("bidPrice"), f"{symbol}.bidPrice", positive=True),
            bid_quantity=_as_decimal(payload.get("bidQty"), f"{symbol}.bidQty", positive=True),
            ask_price=_as_decimal(payload.get("askPrice"), f"{symbol}.askPrice", positive=True),
            ask_quantity=_as_decimal(payload.get("askQty"), f"{symbol}.askQty", positive=True),
            time_ms=server_time_ms,
        )

    def fetch_book_quotes(self, symbols: tuple[str, ...] | list[str]) -> dict[str, BookQuote]:
        """Fetch one fresh REST book snapshot for a bounded set of open positions.

        Uses Binance's bulk bookTicker endpoint so fallback supervision does not
        issue one request per position. The exchange server time is captured
        before the quote request and is used conservatively for every result.
        """
        if not isinstance(symbols, (tuple, list)) or not symbols or len(symbols) > 20:
            raise MarketDataError("position quote request must contain 1 to 20 symbols")
        if any(
            not isinstance(symbol, str) or not symbol.isalnum() or symbol.upper() != symbol
            for symbol in symbols
        ):
            raise MarketDataError("position quote request contains an invalid symbol")
        if len(set(symbols)) != len(symbols):
            raise MarketDataError("position quote request contains duplicate symbols")

        time_payload = self._get("/fapi/v1/time")
        if not isinstance(time_payload, dict):
            raise MarketDataError("exchange server-time response is invalid")
        server_time_ms = _as_int(time_payload.get("serverTime"), "serverTime")
        payload = self._get("/fapi/v1/ticker/bookTicker")
        if not isinstance(payload, list):
            raise MarketDataError("bulk book-ticker response is invalid")

        requested = set(symbols)
        quotes: dict[str, BookQuote] = {}
        for row in payload:
            if not isinstance(row, dict):
                continue
            symbol = row.get("symbol")
            if symbol not in requested:
                continue
            if symbol in quotes:
                raise MarketDataError(f"bulk book-ticker response duplicated {symbol}")
            quotes[symbol] = BookQuote(
                symbol=symbol,
                bid_price=_as_decimal(row.get("bidPrice"), f"{symbol}.bidPrice", positive=True),
                bid_quantity=_as_decimal(row.get("bidQty"), f"{symbol}.bidQty", positive=True),
                ask_price=_as_decimal(row.get("askPrice"), f"{symbol}.askPrice", positive=True),
                ask_quantity=_as_decimal(row.get("askQty"), f"{symbol}.askQty", positive=True),
                time_ms=server_time_ms,
            )
        missing = sorted(requested - set(quotes))
        if missing:
            raise MarketDataError(
                "bulk book-ticker response omitted open positions: " + ",".join(missing)
            )
        return quotes

    def _get(self, path: str) -> object:
        for attempt in range(self._config.max_retries + 1):
            try:
                return self._transport.get_json(path)
            except HTTPError as exc:
                if exc.code in (418, 429) or exc.code < 500 or attempt >= self._config.max_retries:
                    raise MarketDataError(f"public endpoint {path} failed with HTTP {exc.code}") from exc
            except (URLError, TimeoutError, OSError) as exc:
                if attempt >= self._config.max_retries:
                    raise MarketDataError(f"public endpoint {path} is unavailable") from exc
            self._sleep_fn(min(0.25 * (2 ** attempt), 2.0))
        raise MarketDataError(f"public endpoint {path} exhausted retries")

    def _parse_universe(self, payload: object) -> tuple[tuple[MarketSymbol, ...], tuple[ExcludedSymbol, ...]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
            raise MarketDataError("exchange information response has no symbols array")
        eligible: list[MarketSymbol] = []
        excluded: list[ExcludedSymbol] = []
        seen: set[str] = set()
        for row in payload["symbols"]:
            if not isinstance(row, dict):
                raise MarketDataError("exchange information contains a malformed symbol row")
            symbol = row.get("symbol")
            if not isinstance(symbol, str) or not symbol.strip():
                raise MarketDataError("exchange information contains a symbol without a valid name")
            if symbol in seen:
                raise MarketDataError(f"exchange information contains duplicate symbol {symbol}")
            seen.add(symbol)
            reason = None
            for required_field in ("contractType", "quoteAsset", "marginAsset", "status"):
                if not isinstance(row.get(required_field), str) or not row[required_field]:
                    raise MarketDataError(f"exchange metadata for {symbol} has invalid {required_field}")
            if row["contractType"] != "PERPETUAL":
                reason = "NOT_PERPETUAL"
            elif row["quoteAsset"] != self._config.quote_asset:
                reason = "WRONG_QUOTE_ASSET"
            elif row["marginAsset"] != self._config.quote_asset:
                reason = "WRONG_MARGIN_ASSET"
            elif row["status"] != "TRADING":
                reason = "NOT_TRADING"
            if reason:
                excluded.append(ExcludedSymbol(symbol, reason))
                continue
            base_asset = row.get("baseAsset")
            filters = row.get("filters")
            if not isinstance(base_asset, str) or not base_asset or not isinstance(filters, list):
                raise MarketDataError(f"eligible symbol {symbol} has invalid baseAsset or filters")
            price_filter = next((item for item in filters if isinstance(item, dict) and item.get("filterType") == "PRICE_FILTER"), None)
            lot_filter = next((item for item in filters if isinstance(item, dict) and item.get("filterType") == "LOT_SIZE"), None)
            market_lot_filter = next((item for item in filters if isinstance(item, dict) and item.get("filterType") == "MARKET_LOT_SIZE"), None)
            if not isinstance(price_filter, dict) or not isinstance(lot_filter, dict) or not isinstance(market_lot_filter, dict):
                raise MarketDataError(f"eligible symbol {symbol} is missing required exchange precision filters")
            eligible.append(MarketSymbol(
                symbol=symbol,
                base_asset=base_asset,
                quote_asset=self._config.quote_asset,
                margin_asset=self._config.quote_asset,
                onboard_date_ms=_as_int(row.get("onboardDate"), f"{symbol}.onboardDate"),
                delivery_date_ms=_as_int(row.get("deliveryDate"), f"{symbol}.deliveryDate"),
                price_tick_size=_as_decimal(price_filter.get("tickSize"), f"{symbol}.tickSize", positive=True),
                quantity_step_size=_as_decimal(lot_filter.get("stepSize"), f"{symbol}.stepSize", positive=True),
                minimum_quantity=_as_decimal(lot_filter.get("minQty"), f"{symbol}.minQty", positive=True),
                market_quantity_step_size=_as_decimal(market_lot_filter.get("stepSize"), f"{symbol}.marketStepSize", positive=True),
                market_minimum_quantity=_as_decimal(market_lot_filter.get("minQty"), f"{symbol}.marketMinQty", positive=True),
            ))
        return tuple(sorted(eligible, key=lambda item: item.symbol)), tuple(sorted(excluded, key=lambda item: item.symbol))

    def _failed_snapshot(
        self,
        error: str,
        eligible: tuple[MarketSymbol, ...] = (),
        excluded: tuple[ExcludedSymbol, ...] = (),
        source_payloads: tuple[object, ...] = (),
    ) -> MarketSnapshot:
        received_at = as_utc(self._now_fn())
        source_digest = _digest(source_payloads)
        symbols = tuple(SymbolObservation(item.symbol, DataStatus.UNAVAILABLE, None, "SNAPSHOT_FAILED") for item in eligible)
        coverage = CoverageReport(
            status=CoverageStatus.FAILED,
            expected_count=len(eligible),
            received_count=0,
            valid_count=0,
            stale_count=0,
            invalid_count=0,
            missing_symbols=tuple(item.symbol for item in eligible),
            duplicate_symbols=(),
            unexpected_symbols=(),
            invalid_ticker_rows=0,
        )
        snapshot_id = stable_id("market-snapshot", "FAILED", source_digest, received_at.isoformat())
        return MarketSnapshot(snapshot_id, source_digest, None, received_at, eligible, excluded, symbols, coverage, error)

    def capture_snapshot(self) -> MarketSnapshot:
        """Fetch exchange metadata, all-symbol 24h tickers, and server time; account for every eligible symbol."""
        payloads: list[object] = []
        try:
            exchange_info = self._get("/fapi/v1/exchangeInfo")
            payloads.append(exchange_info)
            eligible, excluded = self._parse_universe(exchange_info)
            if not eligible:
                return self._failed_snapshot("eligible USDT perpetual universe is empty", eligible, excluded, tuple(payloads))
            ticker_payload = self._get("/fapi/v1/ticker/24hr")
            payloads.append(ticker_payload)
            if not isinstance(ticker_payload, list):
                return self._failed_snapshot("24hr ticker response is not an array", eligible, excluded, tuple(payloads))
            quote_payload = self._get("/fapi/v1/ticker/bookTicker")
            payloads.append(quote_payload)
            if not isinstance(quote_payload, list):
                return self._failed_snapshot("book ticker response is not an array", eligible, excluded, tuple(payloads))
            time_payload = self._get("/fapi/v1/time")
            payloads.append(time_payload)
            if not isinstance(time_payload, dict):
                return self._failed_snapshot("server time response is invalid", eligible, excluded, tuple(payloads))
            exchange_time_ms = _as_int(time_payload.get("serverTime"), "serverTime")
        except MarketDataError as exc:
            return self._failed_snapshot(str(exc), locals().get("eligible", ()), locals().get("excluded", ()), tuple(payloads))

        grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
        quote_grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
        unexpected: set[str] = set()
        unexpected_quotes: set[str] = set()
        invalid_rows = 0
        invalid_quote_rows = 0
        eligible_names = {item.symbol for item in eligible}
        known_names = eligible_names | {item.symbol for item in excluded}
        for row in ticker_payload:
            if not isinstance(row, dict) or not isinstance(row.get("symbol"), str) or not row["symbol"]:
                invalid_rows += 1
                continue
            symbol = row["symbol"]
            if symbol not in known_names:
                unexpected.add(symbol)
            elif symbol in eligible_names:
                grouped[symbol].append(row)
        for row in quote_payload:
            if not isinstance(row, dict) or not isinstance(row.get("symbol"), str) or not row["symbol"]:
                invalid_quote_rows += 1
                continue
            symbol = row["symbol"]
            if symbol not in known_names:
                unexpected_quotes.add(symbol)
            elif symbol in eligible_names:
                quote_grouped[symbol].append(row)

        duplicate_symbols = tuple(sorted(symbol for symbol, rows in grouped.items() if len(rows) > 1))
        duplicate_quote_symbols = tuple(sorted(symbol for symbol, rows in quote_grouped.items() if len(rows) > 1))
        observations: list[SymbolObservation] = []
        missing: list[str] = []
        missing_quotes: list[str] = []
        stale_count = 0
        invalid_count = invalid_rows
        stale_quote_count = 0
        invalid_quote_count = invalid_quote_rows
        valid_count = 0
        for item in eligible:
            reasons: list[str] = []
            status = DataStatus.COMPLETE
            ticker: Ticker24h | None = None
            quote: BookQuote | None = None
            rows = grouped.get(item.symbol, [])
            if not rows:
                missing.append(item.symbol)
                status = DataStatus.UNAVAILABLE
                reasons.append("TICKER_MISSING")
            elif len(rows) != 1:
                invalid_count += 1
                status = DataStatus.INVALID
                reasons.append("DUPLICATE_TICKER")
            else:
                row = rows[0]
                try:
                    ticker = Ticker24h(
                        symbol=item.symbol,
                        last_price=_as_decimal(row.get("lastPrice"), f"{item.symbol}.lastPrice", positive=True),
                        quote_volume=_as_decimal(row.get("quoteVolume"), f"{item.symbol}.quoteVolume"),
                        price_change_percent=_as_decimal(row.get("priceChangePercent"), f"{item.symbol}.priceChangePercent"),
                        close_time_ms=_as_int(row.get("closeTime"), f"{item.symbol}.closeTime"),
                        high_price=(
                            _as_decimal(row.get("highPrice"), f"{item.symbol}.highPrice", positive=True)
                            if row.get("highPrice") is not None else None
                        ),
                        low_price=(
                            _as_decimal(row.get("lowPrice"), f"{item.symbol}.lowPrice", positive=True)
                            if row.get("lowPrice") is not None else None
                        ),
                    )
                    if (ticker.high_price is None) != (ticker.low_price is None):
                        raise MarketDataError(f"{item.symbol}.24h high/low range is incomplete")
                    if ticker.high_price is not None and (
                        ticker.high_price < ticker.low_price
                        or ticker.last_price < ticker.low_price
                        or ticker.last_price > ticker.high_price
                    ):
                        raise MarketDataError(f"{item.symbol}.24h high/low range is inconsistent")
                    if ticker.quote_volume < 0:
                        raise MarketDataError(f"{item.symbol}.quoteVolume cannot be negative")
                    # 24h ticker closeTime is the rolling-window close/last-trade
                    # timestamp, not a per-symbol feed heartbeat. Quiet symbols
                    # can legitimately have an old value here while the REST
                    # response itself is current. Keep future-time validation,
                    # but use the timestamped bookTicker quote for execution
                    # freshness.
                    age_ms = exchange_time_ms - ticker.close_time_ms
                    if age_ms < -1000:
                        raise MarketDataError(f"{item.symbol}.closeTime is ahead of exchange time")
                except MarketDataError as exc:
                    invalid_count += 1
                    status = DataStatus.INVALID
                    reasons.append(str(exc))

            quote_rows = quote_grouped.get(item.symbol, [])
            if not quote_rows:
                missing_quotes.append(item.symbol)
                if status != DataStatus.INVALID:
                    status = DataStatus.UNAVAILABLE
                reasons.append("BOOK_QUOTE_MISSING")
            elif len(quote_rows) != 1:
                invalid_quote_count += 1
                status = DataStatus.INVALID
                reasons.append("DUPLICATE_BOOK_QUOTE")
            else:
                row = quote_rows[0]
                try:
                    quote = BookQuote(
                        symbol=item.symbol,
                        bid_price=_as_decimal(row.get("bidPrice"), f"{item.symbol}.bidPrice", positive=True),
                        bid_quantity=_as_decimal(row.get("bidQty"), f"{item.symbol}.bidQty", positive=True),
                        ask_price=_as_decimal(row.get("askPrice"), f"{item.symbol}.askPrice", positive=True),
                        ask_quantity=_as_decimal(row.get("askQty"), f"{item.symbol}.askQty", positive=True),
                        time_ms=_as_int(row.get("time"), f"{item.symbol}.bookTime"),
                    )
                    if quote.ask_price < quote.bid_price:
                        raise MarketDataError(f"{item.symbol} book ask is below bid")
                    age_ms = exchange_time_ms - quote.time_ms
                    if age_ms < -1000:
                        raise MarketDataError(f"{item.symbol} book time is ahead of exchange time")
                    if age_ms > self._config.freshness_limit_seconds * 1000:
                        stale_quote_count += 1
                        if status != DataStatus.INVALID:
                            status = DataStatus.STALE
                        reasons.append("BOOK_QUOTE_STALE")
                except MarketDataError as exc:
                    invalid_quote_count += 1
                    status = DataStatus.INVALID
                    reasons.append(str(exc))

            if status == DataStatus.COMPLETE and ticker is not None and quote is not None:
                valid_count += 1
            observations.append(SymbolObservation(
                item.symbol, status, ticker, ";".join(reasons) if reasons else None, quote,
            ))

        received_count = sum(1 for item in eligible if grouped.get(item.symbol))
        complete = (
            valid_count == len(eligible)
            and not missing
            and not duplicate_symbols
            and not unexpected
            and invalid_rows == 0
            and invalid_count == 0
            and not missing_quotes
            and not duplicate_quote_symbols
            and not unexpected_quotes
            and invalid_quote_rows == 0
            and invalid_quote_count == 0
            and stale_quote_count == 0
        )
        coverage = CoverageReport(
            status=CoverageStatus.COMPLETE if complete else CoverageStatus.PARTIAL,
            expected_count=len(eligible),
            received_count=received_count,
            valid_count=valid_count,
            stale_count=stale_count,
            invalid_count=invalid_count,
            missing_symbols=tuple(sorted(missing)),
            duplicate_symbols=duplicate_symbols,
            unexpected_symbols=tuple(sorted(unexpected)),
            invalid_ticker_rows=invalid_rows,
            missing_quote_symbols=tuple(sorted(missing_quotes)),
            duplicate_quote_symbols=duplicate_quote_symbols,
            unexpected_quote_symbols=tuple(sorted(unexpected_quotes)),
            stale_quote_count=stale_quote_count,
            invalid_quote_count=invalid_quote_count,
            invalid_quote_rows=invalid_quote_rows,
        )
        received_at = as_utc(self._now_fn())
        source_digest = _digest(tuple(payloads))
        snapshot_id = stable_id("market-snapshot", str(exchange_time_ms), source_digest, received_at.isoformat())
        return MarketSnapshot(
            snapshot_id=snapshot_id,
            source_digest=source_digest,
            exchange_time_ms=exchange_time_ms,
            local_receive_time=received_at,
            eligible_symbols=eligible,
            excluded_symbols=excluded,
            observations=tuple(observations),
            coverage=coverage,
        )



    def fetch_aggregate_trades(
        self,
        symbol: str,
        as_of_ms: int,
        start_time_ms: int | None = None,
        from_id: int | None = None,
        limit: int = 1000,
    ) -> AggregateTradeHistorySnapshot:
        """Backfill public aggregate trades by time or ID, never mixing the two cursor modes."""
        if not isinstance(symbol, str) or not symbol.strip():
            raise MarketDataError("aggregate trade symbol must be non-empty")
        if type(as_of_ms) is not int or as_of_ms < 0:
            raise MarketDataError("aggregate trade as_of_ms must be a non-negative integer")
        if (start_time_ms is None) == (from_id is None):
            raise MarketDataError("supply exactly one of start_time_ms or from_id")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise MarketDataError("aggregate trade limit must be between 1 and 1000")
        if start_time_ms is not None:
            if type(start_time_ms) is not int or start_time_ms < 0 or start_time_ms > as_of_ms:
                raise MarketDataError("aggregate trade time interval is invalid")
            if as_of_ms - start_time_ms >= 3_600_000:
                raise MarketDataError("aggregate trade time query must be shorter than one hour")
        if from_id is not None and (type(from_id) is not int or from_id < 0):
            raise MarketDataError("aggregate trade from_id must be a non-negative integer")

        received_at = as_utc(self._now_fn())
        received_ms = int(received_at.timestamp() * 1000)
        pages: list[object] = []
        events: dict[int, AggregateTradeEvent] = {}
        cursor = from_id
        page_count = 0
        error = None
        status = DataStatus.COMPLETE
        while page_count < 100:
            params = {"symbol": symbol, "limit": limit}
            if cursor is not None:
                params["fromId"] = cursor
            else:
                params["startTime"] = start_time_ms
                params["endTime"] = as_of_ms
            path = f"/fapi/v1/aggTrades?{urlencode(params)}"
            try:
                payload = self._get(path)
            except MarketDataError as exc:
                status, error = DataStatus.UNAVAILABLE, str(exc)
                pages.append({"request": path, "error": str(exc)})
                break
            pages.append(payload)
            if not isinstance(payload, list):
                status, error = DataStatus.INVALID, "AGG_TRADE_RESPONSE_NOT_ARRAY"
                break
            if not payload:
                break
            page_events: list[AggregateTradeEvent] = []
            try:
                for row in payload:
                    if not isinstance(row, dict):
                        raise MarketDataError("AGG_TRADE_ROW_MALFORMED")
                    trade_id = _as_int(row.get("a"), "aggTrade.id")
                    first_id = _as_int(row.get("f"), "aggTrade.firstId")
                    last_id = _as_int(row.get("l"), "aggTrade.lastId")
                    trade_time = _as_int(row.get("T"), "aggTrade.time")
                    if trade_time > as_of_ms:
                        raise MarketDataError("AGG_TRADE_AFTER_AS_OF_CUTOFF")
                    if start_time_ms is not None and trade_time < start_time_ms:
                        raise MarketDataError("AGG_TRADE_OUTSIDE_REQUESTED_INTERVAL")
                    if row.get("m") not in (True, False):
                        raise MarketDataError("AGG_TRADE_MAKER_FLAG_INVALID")
                    event = AggregateTradeEvent(
                        symbol=symbol,
                        aggregate_trade_id=trade_id,
                        first_trade_id=first_id,
                        last_trade_id=last_id,
                        price=_as_decimal(row.get("p"), "aggTrade.price", positive=True),
                        quantity=_as_decimal(row.get("q"), "aggTrade.quantity", positive=True),
                        trade_time_ms=trade_time,
                        event_time_ms=trade_time,
                        receive_time_ms=received_ms,
                        buyer_is_maker=row["m"],
                    )
                    if trade_id in events:
                        raise MarketDataError("AGG_TRADE_DUPLICATE_ID")
                    events[trade_id] = event
                    page_events.append(event)
            except MarketDataError as exc:
                status, error = DataStatus.INVALID, str(exc)
                break
            page_count += 1
            if len(payload) < limit:
                break
            if page_events and page_events[-1].trade_time_ms >= as_of_ms:
                break
            if not page_events:
                break
            next_cursor = page_events[-1].aggregate_trade_id + 1
            if cursor is not None and next_cursor <= cursor:
                status, error = DataStatus.INVALID, "AGG_TRADE_PAGINATION_NO_PROGRESS"
                break
            cursor = next_cursor
        else:
            status, error = DataStatus.GAP, "AGG_TRADE_PAGE_LIMIT_REACHED"

        ordered = tuple(events[key] for key in sorted(events))
        if status == DataStatus.COMPLETE and any(
            right.aggregate_trade_id != left.aggregate_trade_id + 1
            for left, right in zip(ordered, ordered[1:])
        ):
            status, error = DataStatus.GAP, "AGG_TRADE_ID_GAP"
        digest = _digest(tuple(pages))
        return AggregateTradeHistorySnapshot(
            symbol=symbol, as_of_ms=as_of_ms, start_time_ms=start_time_ms,
            from_id=from_id, received_at=received_at, status=status,
            events=ordered, source_digest=digest, error=error,
        )

    def fetch_completed_klines(
        self,
        symbol: str,
        interval: str,
        as_of_ms: int,
        limit: int | None = None,
    ) -> CandleSnapshot:
        """Fetch point-in-time candles and exclude the still-forming interval."""
        interval_ms = {
            "1m": 60_000, "3m": 180_000, "5m": 300_000,
            "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
            "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
            "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
        }
        if not isinstance(symbol, str) or not symbol.strip():
            raise MarketDataError("candle symbol must be non-empty")
        if interval not in self._config.candle_intervals or interval not in interval_ms:
            raise MarketDataError("candle interval is not enabled in configuration")
        if type(as_of_ms) is not int or as_of_ms < 0:
            raise MarketDataError("candle as_of_ms must be a non-negative integer")
        requested_limit = self._config.candle_history_limit if limit is None else limit
        if type(requested_limit) is not int or not 2 <= requested_limit <= 1500:
            raise MarketDataError("candle history limit must be between 2 and 1500")
        query = urlencode({"symbol": symbol, "interval": interval, "limit": requested_limit})
        path = f"/fapi/v1/klines?{query}"
        received_at = as_utc(self._now_fn())
        try:
            payload = self._get(path)
        except MarketDataError as exc:
            digest = _digest({"error": str(exc), "path": path})
            return CandleSnapshot(
                stable_id("candle-snapshot", symbol, interval, str(as_of_ms), digest),
                symbol, interval, as_of_ms, received_at, DataStatus.UNAVAILABLE,
                (), 0, digest, str(exc),
            )
        source_digest = _digest(payload)
        def result(status: DataStatus, candles=(), forming=0, error=None):
            snapshot_id = stable_id(
                "candle-snapshot", symbol, interval, str(as_of_ms),
                source_digest, received_at.isoformat(),
            )
            return CandleSnapshot(
                snapshot_id, symbol, interval, as_of_ms, received_at,
                status, tuple(candles), forming, source_digest, error,
            )
        if not isinstance(payload, list):
            return result(DataStatus.INVALID, error="KLINE_RESPONSE_NOT_ARRAY")
        if not payload:
            return result(DataStatus.UNAVAILABLE, error="NO_KLINE_ROWS")
        candles: list[CompletedCandle] = []
        forming_count = 0
        try:
            for row in payload:
                if not isinstance(row, list) or len(row) < 11:
                    return result(DataStatus.INVALID, candles, forming_count, "MALFORMED_KLINE_ROW")
                open_time = _as_int(row[0], "kline.openTime")
                open_price = _as_decimal(row[1], "kline.open")
                high_price = _as_decimal(row[2], "kline.high", positive=True)
                low_price = _as_decimal(row[3], "kline.low", positive=True)
                close_price = _as_decimal(row[4], "kline.close", positive=True)
                base_volume = _as_decimal(row[5], "kline.volume")
                close_time = _as_int(row[6], "kline.closeTime")
                quote_volume = _as_decimal(row[7], "kline.quoteVolume")
                trade_count = _as_int(row[8], "kline.numberOfTrades")
                taker_buy_base = _as_decimal(row[9], "kline.takerBuyBaseVolume")
                taker_buy_quote = _as_decimal(row[10], "kline.takerBuyQuoteVolume")
                if (
                    close_time < open_time or high_price < max(open_price, close_price, low_price)
                    or low_price > min(open_price, close_price, high_price)
                    or min(base_volume, quote_volume, taker_buy_base, taker_buy_quote) < 0
                    or taker_buy_base > base_volume or taker_buy_quote > quote_volume
                ):
                    return result(DataStatus.INVALID, candles, forming_count, "INVALID_KLINE_VALUES")
                if close_time >= as_of_ms:
                    forming_count += 1
                    continue
                candles.append(CompletedCandle(
                    open_time, close_time, open_price, high_price, low_price, close_price,
                    base_volume, quote_volume, trade_count, taker_buy_base, taker_buy_quote,
                ))
        except MarketDataError as exc:
            return result(DataStatus.INVALID, candles, forming_count, str(exc))
        if not candles:
            return result(DataStatus.UNAVAILABLE, (), forming_count, "NO_COMPLETED_CANDLES")
        open_times = [item.open_time_ms for item in candles]
        if open_times != sorted(open_times) or len(set(open_times)) != len(open_times):
            return result(DataStatus.INVALID, candles, forming_count, "KLINE_ORDER_OR_DUPLICATE")
        if any(
            right.open_time_ms - left.open_time_ms != interval_ms[interval]
            for left, right in zip(candles, candles[1:])
        ):
            return result(DataStatus.GAP, candles, forming_count, "KLINE_INTERVAL_GAP")
        return result(DataStatus.COMPLETE, candles, forming_count)



@dataclass(frozen=True, slots=True)
class FundingRateRecord:
    symbol: str
    funding_time_ms: int
    funding_rate: Decimal
    mark_price: Decimal
    rate_type: str


@dataclass(frozen=True, slots=True)
class FundingHistorySnapshot:
    symbol: str
    coverage_start_ms: int
    coverage_end_ms: int
    events: tuple[FundingRateRecord, ...]
    source: str
    source_digest: str


class BinanceFundingAdapter:
    """Reads public funding history with bounded pagination and no credentials."""

    def __init__(
        self,
        transport: JsonTransport | None = None,
        timeout_seconds: int = 10,
        max_retries: int = 3,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if type(timeout_seconds) is not int or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if type(max_retries) is not int or max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        self._transport = transport or UrllibJsonTransport(timeout_seconds)
        self._max_retries = max_retries
        self._sleep_fn = sleep_fn

    def _get(self, path: str) -> object:
        for attempt in range(self._max_retries + 1):
            try:
                return self._transport.get_json(path)
            except HTTPError as exc:
                if exc.code in (418, 429) or exc.code < 500 or attempt >= self._max_retries:
                    raise MarketDataError(f"funding endpoint failed with HTTP {exc.code}") from exc
            except (URLError, TimeoutError, OSError) as exc:
                if attempt >= self._max_retries:
                    raise MarketDataError("funding endpoint is unavailable") from exc
            self._sleep_fn(min(0.25 * (2 ** attempt), 2.0))
        raise MarketDataError("funding endpoint exhausted retries")

    def fetch_history(self, symbol: str, start_time_ms: int, end_time_ms: int) -> FundingHistorySnapshot:
        if not isinstance(symbol, str) or not symbol.strip():
            raise MarketDataError("funding symbol must be non-empty")
        if type(start_time_ms) is not int or type(end_time_ms) is not int:
            raise MarketDataError("funding time boundaries must be integer milliseconds")
        if start_time_ms < 0 or end_time_ms < start_time_ms:
            raise MarketDataError("funding history interval is invalid")
        cursor = start_time_ms
        pages: list[object] = []
        records: dict[int, FundingRateRecord] = {}
        while cursor <= end_time_ms:
            query = urlencode({
                "symbol": symbol, "startTime": cursor, "endTime": end_time_ms, "limit": 200,
            })
            payload = self._get(f"/fapi/v1/fundingRate?{query}")
            pages.append(payload)
            if not isinstance(payload, list):
                raise MarketDataError("funding history response is not an array")
            if not payload:
                break
            if len(payload) > 200:
                raise MarketDataError("funding history page exceeds requested limit")
            page_records: list[FundingRateRecord] = []
            for row in payload:
                if not isinstance(row, dict) or row.get("symbol") != symbol:
                    raise MarketDataError("funding history contains a malformed or mismatched row")
                funding_time = _as_int(row.get("fundingTime"), "fundingTime")
                rate_type = row.get("rateType")
                if rate_type not in {"Regular", "Special"}:
                    raise MarketDataError("funding history contains an unknown rateType")
                record = FundingRateRecord(
                    symbol=symbol,
                    funding_time_ms=funding_time,
                    funding_rate=_as_decimal(row.get("fundingRate"), "fundingRate"),
                    mark_price=_as_decimal(row.get("markPrice"), "markPrice", positive=True),
                    rate_type=rate_type,
                )
                if not cursor <= funding_time <= end_time_ms:
                    raise MarketDataError("funding history returned an event outside the current page coverage")
                if funding_time in records:
                    raise MarketDataError("funding history contains a duplicate funding timestamp")
                records[funding_time] = record
                page_records.append(record)
            if page_records != sorted(page_records, key=lambda item: item.funding_time_ms):
                raise MarketDataError("funding history page is not in ascending time order")
            if len(payload) < 200:
                break
            last_time = page_records[-1].funding_time_ms
            if last_time >= end_time_ms:
                break
            next_cursor = last_time + 1
            if next_cursor <= cursor:
                raise MarketDataError("funding history pagination made no progress")
            cursor = next_cursor
        ordered = tuple(records[key] for key in sorted(records))
        source_digest = _digest(tuple(pages))
        return FundingHistorySnapshot(
            symbol=symbol,
            coverage_start_ms=start_time_ms,
            coverage_end_ms=end_time_ms,
            events=ordered,
            source="binance_usdm_funding_rate_history",
            source_digest=source_digest,
        )



class MarketStreamStatus(StrEnum):
    SYNC_REQUIRED = "SYNC_REQUIRED"
    RECONCILED = "RECONCILED"
    LIVE = "LIVE"
    OUT_OF_ORDER = "OUT_OF_ORDER"
    GAP = "GAP"
    STALE = "STALE"
    INVALID = "INVALID"


@dataclass(frozen=True, slots=True)
class MarketStreamEvent:
    symbol: str
    update_id: int
    event_time_ms: int
    transaction_time_ms: int
    bid_price: Decimal
    bid_quantity: Decimal
    ask_price: Decimal
    ask_quantity: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise MarketDataError("stream event symbol must be non-empty")
        for name in ("update_id", "event_time_ms", "transaction_time_ms"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise MarketDataError(f"stream {name} must be a non-negative integer")
        for name in ("bid_price", "bid_quantity", "ask_price", "ask_quantity"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise MarketDataError(f"stream {name} must be a positive finite Decimal")
        if self.ask_price < self.bid_price:
            raise MarketDataError("stream ask price is below bid price")
        if self.transaction_time_ms > self.event_time_ms + 1000:
            raise MarketDataError("stream transaction time is ahead of event time")


@dataclass(frozen=True, slots=True)
class MarketStreamState:
    symbol: str
    status: MarketStreamStatus
    quote: BookQuote | None
    last_update_id: int | None
    last_event_time_ms: int | None
    duplicate_count: int
    generation: int
    snapshot_id: str | None
    reason_code: str | None


@dataclass(frozen=True, slots=True)
class QuoteWindowSummary:
    """Compact one-minute quote tape; raw updates are discarded after aggregation."""

    symbol: str
    stream_generation: int
    window_start_ms: int
    window_end_ms: int
    first_event_time_ms: int
    last_event_time_ms: int
    first_update_id: int
    last_update_id: int
    update_count: int
    bid_open: Decimal
    bid_high: Decimal
    bid_low: Decimal
    bid_close: Decimal
    ask_open: Decimal
    ask_high: Decimal
    ask_low: Decimal
    ask_close: Decimal
    minimum_spread_bps: Decimal
    maximum_spread_bps: Decimal
    minimum_bid_quantity: Decimal
    maximum_bid_quantity: Decimal
    minimum_ask_quantity: Decimal
    maximum_ask_quantity: Decimal
    source_digest: str
    complete: bool
    reason_code: str | None


class _QuoteWindowAccumulator:
    WINDOW_MS = 60_000

    def __init__(self, event: MarketStreamEvent, stream_generation: int) -> None:
        self.symbol = event.symbol
        self.stream_generation = stream_generation
        self.window_start_ms = event.event_time_ms // self.WINDOW_MS * self.WINDOW_MS
        self.window_end_ms = self.window_start_ms + self.WINDOW_MS
        self.first_event_time_ms = event.event_time_ms
        self.last_event_time_ms = event.event_time_ms
        self.first_update_id = event.update_id
        self.last_update_id = event.update_id
        self.update_count = 0
        self.bid_open = self.bid_high = self.bid_low = self.bid_close = event.bid_price
        self.ask_open = self.ask_high = self.ask_low = self.ask_close = event.ask_price
        self.minimum_spread_bps = self.maximum_spread_bps = self._spread_bps(event)
        self.minimum_bid_quantity = self.maximum_bid_quantity = event.bid_quantity
        self.minimum_ask_quantity = self.maximum_ask_quantity = event.ask_quantity
        self._digest = hashlib.sha256()
        self.add(event)

    @staticmethod
    def _spread_bps(event: MarketStreamEvent) -> Decimal:
        midpoint = (event.bid_price + event.ask_price) / Decimal("2")
        return (event.ask_price - event.bid_price) / midpoint * Decimal("10000")

    def add(self, event: MarketStreamEvent) -> None:
        if event.symbol != self.symbol:
            raise MarketDataError("quote-window symbol mismatch")
        if not self.window_start_ms <= event.event_time_ms < self.window_end_ms:
            raise MarketDataError("quote event falls outside its active minute window")
        if self.update_count and (
            event.event_time_ms < self.last_event_time_ms
            or event.update_id <= self.last_update_id
        ):
            raise MarketDataError("quote-window updates must be strictly ordered")
        spread = self._spread_bps(event)
        self.bid_high = max(self.bid_high, event.bid_price)
        self.bid_low = min(self.bid_low, event.bid_price)
        self.bid_close = event.bid_price
        self.ask_high = max(self.ask_high, event.ask_price)
        self.ask_low = min(self.ask_low, event.ask_price)
        self.ask_close = event.ask_price
        self.minimum_spread_bps = min(self.minimum_spread_bps, spread)
        self.maximum_spread_bps = max(self.maximum_spread_bps, spread)
        self.minimum_bid_quantity = min(self.minimum_bid_quantity, event.bid_quantity)
        self.maximum_bid_quantity = max(self.maximum_bid_quantity, event.bid_quantity)
        self.minimum_ask_quantity = min(self.minimum_ask_quantity, event.ask_quantity)
        self.maximum_ask_quantity = max(self.maximum_ask_quantity, event.ask_quantity)
        self.last_event_time_ms = event.event_time_ms
        self.last_update_id = event.update_id
        self.update_count += 1
        material = "|".join((
            event.symbol, str(event.update_id), str(event.event_time_ms),
            str(event.transaction_time_ms), str(event.bid_price),
            str(event.bid_quantity), str(event.ask_price), str(event.ask_quantity),
        )).encode("utf-8")
        self._digest.update(len(material).to_bytes(4, "big"))
        self._digest.update(material)

    def finish(self, complete: bool, reason_code: str | None) -> QuoteWindowSummary:
        return QuoteWindowSummary(
            symbol=self.symbol,
            stream_generation=self.stream_generation,
            window_start_ms=self.window_start_ms,
            window_end_ms=self.window_end_ms,
            first_event_time_ms=self.first_event_time_ms,
            last_event_time_ms=self.last_event_time_ms,
            first_update_id=self.first_update_id,
            last_update_id=self.last_update_id,
            update_count=self.update_count,
            bid_open=self.bid_open,
            bid_high=self.bid_high,
            bid_low=self.bid_low,
            bid_close=self.bid_close,
            ask_open=self.ask_open,
            ask_high=self.ask_high,
            ask_low=self.ask_low,
            ask_close=self.ask_close,
            minimum_spread_bps=self.minimum_spread_bps,
            maximum_spread_bps=self.maximum_spread_bps,
            minimum_bid_quantity=self.minimum_bid_quantity,
            maximum_bid_quantity=self.maximum_bid_quantity,
            minimum_ask_quantity=self.minimum_ask_quantity,
            maximum_ask_quantity=self.maximum_ask_quantity,
            source_digest=self._digest.hexdigest(),
            complete=complete,
            reason_code=reason_code,
        )


class MarketStreamBook:
    """Shortlist stream state; REST reconciliation is mandatory after reconnect."""

    def __init__(self, max_active_symbols: int = 20, freshness_limit_ms: int = 30000) -> None:
        if type(max_active_symbols) is not int or not 1 <= max_active_symbols <= 20:
            raise ValueError("max_active_symbols must be between 1 and 20")
        if type(freshness_limit_ms) is not int or freshness_limit_ms <= 0:
            raise ValueError("freshness_limit_ms must be positive")
        self._max_active_symbols = max_active_symbols
        self._freshness_limit_ms = freshness_limit_ms
        self._active_symbols: tuple[str, ...] = ()
        self._states: dict[str, MarketStreamState] = {}
        self._quote_windows: dict[str, _QuoteWindowAccumulator] = {}
        self._completed_quote_windows: list[QuoteWindowSummary] = []
        self._generation = 0

    @property
    def active_symbols(self) -> tuple[str, ...]:
        return self._active_symbols

    @property
    def states(self) -> tuple[MarketStreamState, ...]:
        return tuple(self._states[name] for name in self._active_symbols)

    @property
    def ready(self) -> bool:
        return bool(self._active_symbols) and all(
            self._states[name].status == MarketStreamStatus.LIVE for name in self._active_symbols
        )

    def set_active_symbols(self, symbols: list[str] | tuple[str, ...]) -> None:
        if not isinstance(symbols, (list, tuple)):
            raise MarketDataError("stream shortlist must be a list or tuple")
        if any(not isinstance(item, str) or not item.strip() for item in symbols):
            raise MarketDataError("stream shortlist contains an invalid symbol")
        if len(set(symbols)) != len(symbols):
            raise MarketDataError("stream shortlist contains duplicate symbols")
        if len(symbols) > self._max_active_symbols:
            raise MarketDataError("stream shortlist exceeds active-symbol limit")
        normalized = tuple(sorted(symbols))
        if normalized == self._active_symbols:
            return
        for symbol, accumulator in tuple(self._quote_windows.items()):
            self._completed_quote_windows.append(
                accumulator.finish(False, "SHORTLIST_CHANGED")
            )
        self._quote_windows.clear()
        self._generation += 1
        self._active_symbols = normalized
        self._states = {
            symbol: MarketStreamState(
                symbol, MarketStreamStatus.SYNC_REQUIRED, None, None, None, 0,
                self._generation, None, "SHORTLIST_CHANGED",
            )
            for symbol in normalized
        }

    def mark_disconnected(self) -> None:
        for accumulator in self._quote_windows.values():
            self._completed_quote_windows.append(
                accumulator.finish(False, "CONNECTION_DISCONNECTED")
            )
        self._quote_windows.clear()
        self._generation += 1
        self._states = {
            symbol: MarketStreamState(
                symbol, MarketStreamStatus.SYNC_REQUIRED, None, None, None,
                state.duplicate_count, self._generation, None, "CONNECTION_DISCONNECTED",
            )
            for symbol, state in self._states.items()
        }

    def reconcile(self, snapshot: MarketSnapshot, now_ms: int) -> bool:
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("reconciliation time must be non-negative integer milliseconds")
        snapshot_fresh = (
            snapshot.coverage.status == CoverageStatus.COMPLETE
            and snapshot.exchange_time_ms is not None
            and snapshot.exchange_time_ms <= now_ms + 1000
            and now_ms - snapshot.exchange_time_ms <= self._freshness_limit_ms
        )
        observations = {item.symbol: item for item in snapshot.observations}
        reconciled = True
        for symbol in self._active_symbols:
            observation = observations.get(symbol)
            if (
                not snapshot_fresh or observation is None
                or observation.status != DataStatus.COMPLETE or observation.quote is None
            ):
                self._states[symbol] = MarketStreamState(
                    symbol, MarketStreamStatus.SYNC_REQUIRED, None, None, None,
                    self._states[symbol].duplicate_count, self._generation,
                    snapshot.snapshot_id, "REST_RECONCILIATION_INCOMPLETE",
                )
                reconciled = False
                continue
            self._states[symbol] = MarketStreamState(
                symbol, MarketStreamStatus.RECONCILED, observation.quote, None,
                observation.quote.time_ms, self._states[symbol].duplicate_count,
                self._generation, snapshot.snapshot_id, None,
            )
        return reconciled

    def reconcile_quotes(
        self,
        quotes: dict[str, BookQuote],
        now_ms: int,
        snapshot_id: str = "position-rest-verification",
    ) -> bool:
        """Refresh active-symbol quote validity from a bounded REST book snapshot.

        This deliberately does not require a trade or a changed bookTicker event:
        unchanged bid/ask values are still a valid observation when the exchange
        server-time boundary is recent. Missing, malformed, future or old quotes
        invalidate that symbol rather than preserving an earlier quote.
        """
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("quote reconciliation time must be non-negative integer milliseconds")
        if not isinstance(quotes, dict):
            raise MarketDataError("quote reconciliation payload must be a symbol mapping")
        reconciled = True
        for symbol in self._active_symbols:
            quote = quotes.get(symbol)
            valid = (
                isinstance(quote, BookQuote)
                and quote.symbol == symbol
                and all(isinstance(value, Decimal) for value in (
                    quote.bid_price, quote.bid_quantity, quote.ask_price, quote.ask_quantity,
                ))
                and quote.bid_price.is_finite() and quote.bid_price > 0
                and quote.ask_price.is_finite() and quote.ask_price >= quote.bid_price
                and quote.bid_quantity.is_finite() and quote.bid_quantity > 0
                and quote.ask_quantity.is_finite() and quote.ask_quantity > 0
                and type(quote.time_ms) is int and quote.time_ms >= 0
                and quote.time_ms <= now_ms + 1000
                and now_ms - quote.time_ms <= self._freshness_limit_ms
            )
            previous = self._states[symbol]
            if not valid:
                self._states[symbol] = MarketStreamState(
                    symbol, MarketStreamStatus.SYNC_REQUIRED, None,
                    previous.last_update_id, previous.last_event_time_ms,
                    previous.duplicate_count, self._generation, snapshot_id,
                    "REST_QUOTE_RECONCILIATION_INVALID_OR_STALE",
                )
                reconciled = False
                continue
            self._states[symbol] = MarketStreamState(
                symbol, MarketStreamStatus.RECONCILED, quote,
                previous.last_update_id, None,
                previous.duplicate_count, self._generation, snapshot_id, None,
            )
        return reconciled

    @staticmethod
    def parse_payload(payload: object) -> MarketStreamEvent:
        if not isinstance(payload, dict) or payload.get("e") != "bookTicker":
            raise MarketDataError("invalid USD-M bookTicker stream payload")
        symbol = payload.get("s")
        if not isinstance(symbol, str) or not symbol:
            raise MarketDataError("bookTicker event has no valid symbol")
        return MarketStreamEvent(
            symbol=symbol,
            update_id=_as_int(payload.get("u"), "stream.updateId"),
            event_time_ms=_as_int(payload.get("E"), "stream.eventTime"),
            transaction_time_ms=_as_int(payload.get("T"), "stream.transactionTime"),
            bid_price=_as_decimal(payload.get("b"), "stream.bidPrice", positive=True),
            bid_quantity=_as_decimal(payload.get("B"), "stream.bidQty", positive=True),
            ask_price=_as_decimal(payload.get("a"), "stream.askPrice", positive=True),
            ask_quantity=_as_decimal(payload.get("A"), "stream.askQty", positive=True),
        )

    def ingest_payload(self, payload: object, now_ms: int) -> MarketStreamState:
        symbol = payload.get("s") if isinstance(payload, dict) else None
        try:
            event = self.parse_payload(payload)
        except MarketDataError:
            if isinstance(symbol, str) and symbol in self._states:
                state = self._states[symbol]
                self._states[symbol] = MarketStreamState(
                    symbol, MarketStreamStatus.INVALID, state.quote, state.last_update_id,
                    state.last_event_time_ms, state.duplicate_count, self._generation,
                    state.snapshot_id, "INVALID_STREAM_EVENT",
                )
            raise
        return self.ingest(event, now_ms)

    def ingest(self, event: MarketStreamEvent, now_ms: int) -> MarketStreamState:
        if event.symbol not in self._states:
            raise MarketDataError("stream event symbol is not in the active shortlist")
        state = self._states[event.symbol]
        if state.status not in {MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE}:
            raise MarketDataError("stream event rejected until REST reconciliation completes")
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("stream receive time must be non-negative integer milliseconds")
        # REST bookTicker snapshots are timestamped with a conservative server-time
        # boundary. Frames queued while the socket opens/reconciles can therefore
        # legitimately predate that snapshot. Drop those frames without poisoning
        # the reconciled state or forcing a reconnect; the next newer update will
        # establish the live stream sequence.
        if (
            state.status == MarketStreamStatus.RECONCILED and state.quote is not None
            and event.transaction_time_ms < state.quote.time_ms
        ):
            return state
        # A delayed frame is not evidence that the current REST-verified quote is
        # bad. Ignore it and let quote_for()/expire_stale_quotes enforce quote age.
        if event.event_time_ms > now_ms + 1000 or now_ms - event.event_time_ms > self._freshness_limit_ms:
            return state
        if state.last_event_time_ms is not None and event.event_time_ms < state.last_event_time_ms:
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "STREAM_EVENT_TIME_REGRESSION"
        elif state.last_update_id is not None and event.update_id < state.last_update_id:
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "STREAM_UPDATE_ID_REGRESSION"
        elif state.last_update_id == event.update_id:
            existing = state.quote
            same = existing is not None and (
                existing.bid_price == event.bid_price and existing.bid_quantity == event.bid_quantity
                and existing.ask_price == event.ask_price and existing.ask_quantity == event.ask_quantity
            )
            if same:
                duplicate = MarketStreamState(
                    event.symbol, MarketStreamStatus.LIVE, state.quote, state.last_update_id,
                    state.last_event_time_ms, state.duplicate_count + 1, self._generation,
                    state.snapshot_id, "DUPLICATE_STREAM_EVENT",
                )
                self._states[event.symbol] = duplicate
                return duplicate
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "DUPLICATE_UPDATE_ID_WITH_DIFFERENT_QUOTE"
        elif (
            state.last_event_time_ms is not None
            and event.event_time_ms - state.last_event_time_ms > self._freshness_limit_ms
        ):
            status, reason = MarketStreamStatus.GAP, "STREAM_EVENT_TIME_GAP"
        else:
            quote = BookQuote(
                event.symbol, event.bid_price, event.bid_quantity,
                event.ask_price, event.ask_quantity, event.transaction_time_ms,
            )
            live = MarketStreamState(
                event.symbol, MarketStreamStatus.LIVE, quote, event.update_id,
                event.event_time_ms, state.duplicate_count, self._generation,
                state.snapshot_id, None,
            )
            window_start = event.event_time_ms // _QuoteWindowAccumulator.WINDOW_MS * _QuoteWindowAccumulator.WINDOW_MS
            accumulator = self._quote_windows.get(event.symbol)
            if accumulator is not None and accumulator.window_start_ms != window_start:
                complete = (
                    state.status in {MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE}
                    and accumulator.last_event_time_ms >= accumulator.window_end_ms - self._freshness_limit_ms
                )
                self._completed_quote_windows.append(
                    accumulator.finish(complete, None if complete else "WINDOW_ENDED_WITH_GAP")
                )
                accumulator = None
            if accumulator is None:
                accumulator = _QuoteWindowAccumulator(event, self._generation)
                self._quote_windows[event.symbol] = accumulator
            else:
                accumulator.add(event)
            self._states[event.symbol] = live
            return live
        failed = MarketStreamState(
            event.symbol, status, state.quote, state.last_update_id,
            state.last_event_time_ms, state.duplicate_count, self._generation,
            state.snapshot_id, reason,
        )
        self._states[event.symbol] = failed
        return failed

    def flush_quote_windows(
        self,
        now_ms: int,
        finalize_symbols: tuple[str, ...] | list[str] = (),
        reason_code: str | None = None,
    ) -> tuple[QuoteWindowSummary, ...]:
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("quote-window flush time must be a non-negative integer")
        if not isinstance(finalize_symbols, (tuple, list)) or any(
            not isinstance(item, str) or not item
            for item in finalize_symbols
        ):
            raise MarketDataError("quote-window finalization symbols must be active")
        finalize = set(finalize_symbols)
        for symbol, accumulator in tuple(self._quote_windows.items()):
            if accumulator.window_end_ms > now_ms and symbol not in finalize:
                continue
            state = self._states.get(symbol)
            complete = (
                state is not None
                and state.status in {MarketStreamStatus.LIVE, MarketStreamStatus.RECONCILED}
                and accumulator.last_event_time_ms >= accumulator.window_end_ms - self._freshness_limit_ms
                and now_ms >= accumulator.window_end_ms
                and now_ms >= accumulator.last_event_time_ms
                and now_ms - accumulator.last_event_time_ms <= self._freshness_limit_ms
            )
            reason = None if complete else (
                reason_code or ("WINDOW_ENDED_WITH_GAP" if now_ms >= accumulator.window_end_ms else "WINDOW_FINALIZED_EARLY")
            )
            self._completed_quote_windows.append(accumulator.finish(complete, reason))
            del self._quote_windows[symbol]
        completed = tuple(self._completed_quote_windows)
        self._completed_quote_windows.clear()
        return completed

    def restore_completed_quote_windows(
        self, windows: tuple[QuoteWindowSummary, ...] | list[QuoteWindowSummary],
    ) -> None:
        """Requeue summaries when the durable evidence append fails."""
        if not isinstance(windows, (tuple, list)) or any(
            not isinstance(item, QuoteWindowSummary) for item in windows
        ):
            raise MarketDataError("completed quote-window summaries are invalid")
        self._completed_quote_windows = list(windows) + self._completed_quote_windows

    def expire_stale_quotes(self, now_ms: int) -> tuple[str, ...]:
        """Invalidate verified quotes whose exchange-time boundary has expired."""
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("quote expiry time must be non-negative integer milliseconds")
        expired: list[str] = []
        for symbol in self._active_symbols:
            state = self._states[symbol]
            quote = state.quote
            if quote is None:
                continue
            if quote.time_ms > now_ms + 1000 or now_ms - quote.time_ms > self._freshness_limit_ms:
                self._states[symbol] = MarketStreamState(
                    symbol, MarketStreamStatus.STALE, None, state.last_update_id,
                    state.last_event_time_ms, state.duplicate_count, self._generation,
                    state.snapshot_id, "VERIFIED_QUOTE_EXPIRED",
                )
                expired.append(symbol)
        return tuple(expired)

    def quote_for(self, symbol: str, now_ms: int) -> BookQuote | None:
        state = self._states.get(symbol)
        if state is None or state.status not in {MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE} or state.quote is None:
            return None
        if (
            type(now_ms) is not int or now_ms < 0
            or state.quote.time_ms > now_ms + 1000
            or now_ms - state.quote.time_ms > self._freshness_limit_ms
        ):
            self._states[symbol] = MarketStreamState(
                symbol, MarketStreamStatus.STALE, None, state.last_update_id,
                state.last_event_time_ms, state.duplicate_count, self._generation,
                state.snapshot_id, "STREAM_STATE_STALE",
            )
            return None
        return state.quote




@dataclass(frozen=True, slots=True)
class AggregateTradeState:
    symbol: str
    status: MarketStreamStatus
    last_aggregate_trade_id: int | None
    last_trade_time_ms: int | None
    last_event: AggregateTradeEvent | None
    duplicate_count: int
    generation: int
    source_digest: str | None
    reason_code: str | None


class AggregateTradeTracker:
    """Tracks per-symbol aggregate-trade sequence and requires REST backfill after reconnect."""

    def __init__(self, max_active_symbols: int = 20, freshness_limit_ms: int = 30000) -> None:
        if type(max_active_symbols) is not int or not 1 <= max_active_symbols <= 20:
            raise ValueError("max_active_symbols must be between 1 and 20")
        if type(freshness_limit_ms) is not int or freshness_limit_ms <= 0:
            raise ValueError("freshness_limit_ms must be positive")
        self._max_active_symbols = max_active_symbols
        self._freshness_limit_ms = freshness_limit_ms
        self._active_symbols: tuple[str, ...] = ()
        self._states: dict[str, AggregateTradeState] = {}
        self._generation = 0

    @property
    def active_symbols(self) -> tuple[str, ...]:
        return self._active_symbols

    @property
    def states(self) -> tuple[AggregateTradeState, ...]:
        return tuple(self._states[name] for name in self._active_symbols)

    @property
    def ready(self) -> bool:
        return bool(self._active_symbols) and all(
            self._states[name].status in {MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE}
            for name in self._active_symbols
        )

    def set_active_symbols(self, symbols: list[str] | tuple[str, ...]) -> None:
        if not isinstance(symbols, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in symbols
        ):
            raise MarketDataError("aggregate-trade shortlist is invalid")
        if len(set(symbols)) != len(symbols) or len(symbols) > self._max_active_symbols:
            raise MarketDataError("aggregate-trade shortlist must contain at most 20 unique symbols")
        normalized = tuple(sorted(symbols))
        if normalized == self._active_symbols:
            return
        self._generation += 1
        self._active_symbols = normalized
        self._states = {
            symbol: AggregateTradeState(
                symbol, MarketStreamStatus.SYNC_REQUIRED, None, None, None,
                0, self._generation, None, "SHORTLIST_CHANGED",
            )
            for symbol in normalized
        }

    def mark_disconnected(self) -> None:
        self._generation += 1
        self._states = {
            symbol: AggregateTradeState(
                symbol, MarketStreamStatus.SYNC_REQUIRED,
                state.last_aggregate_trade_id, state.last_trade_time_ms,
                state.last_event, state.duplicate_count, self._generation,
                state.source_digest, "CONNECTION_DISCONNECTED",
            )
            for symbol, state in self._states.items()
        }

    def recovery_from_id(self, symbol: str) -> int | None:
        state = self._states.get(symbol)
        if state is None:
            raise MarketDataError("aggregate-trade symbol is not active")
        return state.last_aggregate_trade_id + 1 if state.last_aggregate_trade_id is not None else None

    def last_trade_time_ms(self, symbol: str) -> int | None:
        state = self._states.get(symbol)
        if state is None:
            raise MarketDataError("aggregate-trade symbol is not active")
        return state.last_trade_time_ms

    @staticmethod
    def parse_payload(payload: object, receive_time_ms: int) -> AggregateTradeEvent:
        if not isinstance(payload, dict) or payload.get("e") != "aggTrade":
            raise MarketDataError("invalid USD-M aggregate-trade stream payload")
        symbol = payload.get("s")
        if not isinstance(symbol, str) or not symbol:
            raise MarketDataError("aggregate-trade event has no valid symbol")
        maker = payload.get("m")
        if type(maker) is not bool:
            raise MarketDataError("aggregate-trade maker flag is invalid")
        trade_time = _as_int(payload.get("T"), "aggTrade.tradeTime")
        return AggregateTradeEvent(
            symbol=symbol,
            aggregate_trade_id=_as_int(payload.get("a"), "aggTrade.aggregateTradeId"),
            first_trade_id=_as_int(payload.get("f"), "aggTrade.firstTradeId"),
            last_trade_id=_as_int(payload.get("l"), "aggTrade.lastTradeId"),
            price=_as_decimal(payload.get("p"), "aggTrade.price", positive=True),
            quantity=_as_decimal(payload.get("q"), "aggTrade.quantity", positive=True),
            trade_time_ms=trade_time,
            event_time_ms=_as_int(payload.get("E", trade_time), "aggTrade.eventTime"),
            receive_time_ms=receive_time_ms,
            buyer_is_maker=maker,
        )

    def reconcile(self, history: AggregateTradeHistorySnapshot) -> bool:
        state = self._states.get(history.symbol)
        if state is None:
            raise MarketDataError("aggregate-trade history symbol is not active")
        if history.status != DataStatus.COMPLETE:
            failed = MarketStreamStatus.GAP if history.status == DataStatus.GAP else MarketStreamStatus.INVALID
            self._states[history.symbol] = AggregateTradeState(
                history.symbol, failed, state.last_aggregate_trade_id,
                state.last_trade_time_ms, state.last_event, state.duplicate_count,
                self._generation, history.source_digest, history.error or "REST_BACKFILL_INCOMPLETE",
            )
            return False
        events = history.events
        if any(
            right.aggregate_trade_id != left.aggregate_trade_id + 1
            for left, right in zip(events, events[1:])
        ):
            self._states[history.symbol] = AggregateTradeState(
                history.symbol, MarketStreamStatus.GAP, state.last_aggregate_trade_id,
                state.last_trade_time_ms, state.last_event, state.duplicate_count,
                self._generation, history.source_digest, "REST_BACKFILL_ID_GAP",
            )
            return False
        if state.last_aggregate_trade_id is not None and events:
            expected = state.last_aggregate_trade_id + 1
            if events[0].aggregate_trade_id != expected:
                self._states[history.symbol] = AggregateTradeState(
                    history.symbol, MarketStreamStatus.GAP, state.last_aggregate_trade_id,
                    state.last_trade_time_ms, state.last_event, state.duplicate_count,
                    self._generation, history.source_digest, "REST_BACKFILL_DOES_NOT_CONTINUE_SEQUENCE",
                )
                return False
        last_event = events[-1] if events else state.last_event
        self._states[history.symbol] = AggregateTradeState(
            history.symbol, MarketStreamStatus.RECONCILED,
            last_event.aggregate_trade_id if last_event else state.last_aggregate_trade_id,
            last_event.trade_time_ms if last_event else state.last_trade_time_ms,
            last_event, state.duplicate_count, self._generation,
            history.source_digest, None,
        )
        return True

    def ingest(self, event: AggregateTradeEvent, now_ms: int) -> AggregateTradeState:
        state = self._states.get(event.symbol)
        if state is None:
            raise MarketDataError("aggregate-trade event symbol is not active")
        if state.status not in {MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE}:
            raise MarketDataError("aggregate-trade event rejected until REST backfill completes")
        if type(now_ms) is not int or now_ms < 0:
            raise MarketDataError("aggregate-trade receive time must be non-negative integer milliseconds")
        status = MarketStreamStatus.LIVE
        reason = None
        if event.event_time_ms > now_ms + 1000 or now_ms - event.event_time_ms > self._freshness_limit_ms:
            status, reason = MarketStreamStatus.STALE, "AGG_TRADE_EVENT_STALE_OR_FUTURE"
        elif state.last_trade_time_ms is not None and event.trade_time_ms < state.last_trade_time_ms:
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "AGG_TRADE_TIME_REGRESSION"
        elif state.last_aggregate_trade_id is not None and event.aggregate_trade_id < state.last_aggregate_trade_id:
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "AGG_TRADE_ID_REGRESSION"
        elif state.last_aggregate_trade_id == event.aggregate_trade_id:
            previous = state.last_event
            same = previous is not None and (
                previous.price == event.price and previous.quantity == event.quantity
                and previous.first_trade_id == event.first_trade_id
                and previous.last_trade_id == event.last_trade_id
                and previous.buyer_is_maker == event.buyer_is_maker
            )
            if same:
                duplicate = AggregateTradeState(
                    event.symbol, MarketStreamStatus.LIVE, state.last_aggregate_trade_id,
                    state.last_trade_time_ms, state.last_event, state.duplicate_count + 1,
                    self._generation, state.source_digest, "DUPLICATE_AGG_TRADE",
                )
                self._states[event.symbol] = duplicate
                return duplicate
            status, reason = MarketStreamStatus.OUT_OF_ORDER, "AGG_TRADE_DUPLICATE_ID_CONFLICT"
        elif (
            state.last_aggregate_trade_id is not None
            and event.aggregate_trade_id > state.last_aggregate_trade_id + 1
        ):
            status, reason = MarketStreamStatus.GAP, "AGG_TRADE_ID_GAP"
        if status != MarketStreamStatus.LIVE:
            failed = AggregateTradeState(
                event.symbol, status, state.last_aggregate_trade_id, state.last_trade_time_ms,
                state.last_event, state.duplicate_count, self._generation,
                state.source_digest, reason,
            )
            self._states[event.symbol] = failed
            return failed
        live = AggregateTradeState(
            event.symbol, MarketStreamStatus.LIVE, event.aggregate_trade_id,
            event.trade_time_ms, event, state.duplicate_count, self._generation,
            state.source_digest, None,
        )
        self._states[event.symbol] = live
        return live


class BinanceBookTickerStreamClient:
    """Reconnectable public USD-M combined bookTicker stream client."""

    def __init__(
        self,
        connector=None,
        initial_backoff_seconds: float = 1.0,
        maximum_backoff_seconds: float = 30.0,
        stream_types: tuple[str, ...] = ("bookTicker", "aggTrade"),
    ) -> None:
        if initial_backoff_seconds <= 0 or maximum_backoff_seconds < initial_backoff_seconds:
            raise ValueError("stream reconnect backoff settings are invalid")
        if (
            not isinstance(stream_types, tuple) or not stream_types
            or len(set(stream_types)) != len(stream_types)
            or any(item not in {"bookTicker", "aggTrade"} for item in stream_types)
        ):
            raise ValueError("stream_types must be a non-empty tuple of supported stream names")
        self._connector = connector or self._default_connector
        self._initial_backoff = initial_backoff_seconds
        self._maximum_backoff = maximum_backoff_seconds
        self._stream_types = stream_types

    @staticmethod
    def _default_connector(url: str, **kwargs):
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:
            raise MarketDataError("install the declared websockets dependency to use live market streams") from exc
        return connect(url, **kwargs)

    @staticmethod
    def _stream_url(
        symbols: tuple[str, ...],
        stream_types: tuple[str, ...] = ("bookTicker", "aggTrade"),
    ) -> str:
        streams = "/".join(
            f"{symbol.lower()}@{stream_type}"
            for symbol in symbols
            for stream_type in stream_types
        )
        return f"wss://fstream.binance.com/public/stream?streams={streams}"

    async def _call(self, callback, *args):
        result = callback(*args)
        if inspect.isawaitable(result):
            return await result
        return result

    async def run(
        self,
        symbols: list[str] | tuple[str, ...],
        on_event,
        on_reconnect,
        on_disconnect,
        stop_event: asyncio.Event,
        max_reconnects: int | None = None,
    ) -> None:
        if not isinstance(symbols, (list, tuple)) or not symbols:
            raise MarketDataError("stream client requires a non-empty symbol shortlist")
        if any(not isinstance(item, str) or not item.isalnum() or item.upper() != item for item in symbols):
            raise MarketDataError("stream shortlist contains an invalid Binance symbol")
        if len(set(symbols)) != len(symbols) or len(symbols) > 20:
            raise MarketDataError("stream shortlist must contain at most 20 unique symbols")
        if max_reconnects is not None and (type(max_reconnects) is not int or max_reconnects < 0):
            raise ValueError("max_reconnects must be a non-negative integer or None")
        if not isinstance(stop_event, asyncio.Event):
            raise ValueError("stop_event must be an asyncio.Event")

        normalized = tuple(sorted(symbols))
        url = self._stream_url(normalized, self._stream_types)
        attempts = 0
        while not stop_event.is_set():
            try:
                async with self._connector(
                    url, ping_interval=20, ping_timeout=20, close_timeout=10
                ) as websocket:
                    ready = await self._call(on_reconnect)
                    if not ready:
                        raise MarketDataError("REST reconciliation failed; stream remains paused")
                    iterator = websocket.__aiter__()
                    while not stop_event.is_set():
                        message_task = asyncio.create_task(anext(iterator))
                        stop_task = asyncio.create_task(stop_event.wait())
                        done, pending = await asyncio.wait(
                            {message_task, stop_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if stop_task in done:
                            message_task.cancel()
                            await asyncio.gather(message_task, return_exceptions=True)
                            break
                        stop_task.cancel()
                        await asyncio.gather(stop_task, return_exceptions=True)
                        try:
                            raw_message = message_task.result()
                        except StopAsyncIteration:
                            break
                        if isinstance(raw_message, bytes):
                            raw_message = raw_message.decode("utf-8")
                        try:
                            message = json.loads(raw_message)
                        except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                            raise MarketDataError("stream delivered invalid JSON") from exc
                        payload = message.get("data") if isinstance(message, dict) and "data" in message else message
                        if not isinstance(payload, dict) or payload.get("e") not in {"bookTicker", "aggTrade"}:
                            raise MarketDataError("stream delivered an unsupported market event")
                        if payload.get("s") not in normalized:
                            raise MarketDataError("stream delivered a symbol outside the active shortlist")
                        state = await self._call(on_event, payload)
                        status = getattr(state, "status", None)
                        if status is not None and status not in {
                            MarketStreamStatus.RECONCILED, MarketStreamStatus.LIVE,
                        }:
                            raise MarketDataError("stream state requires REST reconciliation")
                if stop_event.is_set():
                    await self._call(on_disconnect, None)
                    break
                raise ConnectionError("market stream closed without a stop request")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._call(on_disconnect, exc)
                if stop_event.is_set():
                    break
                attempts += 1
                if max_reconnects is not None and attempts > max_reconnects:
                    raise MarketDataError("market stream exhausted reconnect attempts") from exc
                delay = min(
                    self._initial_backoff * (2 ** (attempts - 1)),
                    self._maximum_backoff,
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

