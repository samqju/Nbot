"""Public USD-M futures snapshots and full-universe coverage accounting."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum
import hashlib
import json
import time
from typing import Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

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


@dataclass(frozen=True, slots=True)
class Ticker24h:
    symbol: str
    last_price: Decimal
    quote_volume: Decimal
    price_change_percent: Decimal
    close_time_ms: int


@dataclass(frozen=True, slots=True)
class SymbolObservation:
    symbol: str
    status: DataStatus
    ticker: Ticker24h | None
    reason_code: str | None = None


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
        if not path.startswith("/fapi/v1/"):
            raise MarketDataError("only public USD-M market-data endpoints are allowed")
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
            if not isinstance(base_asset, str) or not base_asset:
                raise MarketDataError(f"eligible symbol {symbol} has invalid baseAsset")
            eligible.append(MarketSymbol(
                symbol=symbol,
                base_asset=base_asset,
                quote_asset=self._config.quote_asset,
                margin_asset=self._config.quote_asset,
                onboard_date_ms=_as_int(row.get("onboardDate"), f"{symbol}.onboardDate"),
                delivery_date_ms=_as_int(row.get("deliveryDate"), f"{symbol}.deliveryDate"),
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
            time_payload = self._get("/fapi/v1/time")
            payloads.append(time_payload)
            if not isinstance(time_payload, dict):
                return self._failed_snapshot("server time response is invalid", eligible, excluded, tuple(payloads))
            exchange_time_ms = _as_int(time_payload.get("serverTime"), "serverTime")
        except MarketDataError as exc:
            return self._failed_snapshot(str(exc), locals().get("eligible", ()), locals().get("excluded", ()), tuple(payloads))

        grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
        unexpected: set[str] = set()
        invalid_rows = 0
        eligible_names = {item.symbol for item in eligible}
        for row in ticker_payload:
            if not isinstance(row, dict) or not isinstance(row.get("symbol"), str) or not row["symbol"]:
                invalid_rows += 1
                continue
            symbol = row["symbol"]
            if symbol not in eligible_names:
                unexpected.add(symbol)
            else:
                grouped[symbol].append(row)

        duplicate_symbols = tuple(sorted(symbol for symbol, rows in grouped.items() if len(rows) > 1))
        observations: list[SymbolObservation] = []
        missing: list[str] = []
        stale_count = 0
        invalid_count = invalid_rows
        valid_count = 0
        for item in eligible:
            rows = grouped.get(item.symbol, [])
            if not rows:
                missing.append(item.symbol)
                observations.append(SymbolObservation(item.symbol, DataStatus.UNAVAILABLE, None, "TICKER_MISSING"))
                continue
            if len(rows) != 1:
                invalid_count += 1
                observations.append(SymbolObservation(item.symbol, DataStatus.INVALID, None, "DUPLICATE_TICKER"))
                continue
            row = rows[0]
            try:
                ticker = Ticker24h(
                    symbol=item.symbol,
                    last_price=_as_decimal(row.get("lastPrice"), f"{item.symbol}.lastPrice", positive=True),
                    quote_volume=_as_decimal(row.get("quoteVolume"), f"{item.symbol}.quoteVolume"),
                    price_change_percent=_as_decimal(row.get("priceChangePercent"), f"{item.symbol}.priceChangePercent"),
                    close_time_ms=_as_int(row.get("closeTime"), f"{item.symbol}.closeTime"),
                )
                if ticker.quote_volume < 0:
                    raise MarketDataError(f"{item.symbol}.quoteVolume cannot be negative")
                age_ms = exchange_time_ms - ticker.close_time_ms
                if age_ms < -1000:
                    raise MarketDataError(f"{item.symbol}.closeTime is ahead of exchange time")
                if age_ms > self._config.freshness_limit_seconds * 1000:
                    stale_count += 1
                    observations.append(SymbolObservation(item.symbol, DataStatus.STALE, ticker, "TICKER_STALE"))
                else:
                    valid_count += 1
                    observations.append(SymbolObservation(item.symbol, DataStatus.COMPLETE, ticker))
            except MarketDataError as exc:
                invalid_count += 1
                observations.append(SymbolObservation(item.symbol, DataStatus.INVALID, None, str(exc)))

        received_count = sum(1 for item in eligible if grouped.get(item.symbol))
        complete = (
            valid_count == len(eligible)
            and not missing
            and not duplicate_symbols
            and not unexpected
            and invalid_rows == 0
            and invalid_count == 0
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
        )
        received_at = as_utc(self._now_fn())
        source_digest = _digest(tuple(payloads))
        snapshot_id = stable_id("market-snapshot", str(exchange_time_ms), source_digest)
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
