"""Conservative virtual execution, risk sizing, and trade lifecycle accounting."""

from dataclasses import dataclass, replace
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import hashlib
from typing import Callable
from enum import StrEnum

from .config import PaperConfig
from .domain import DecisionStatus, RecordEnvelope, Side, TradeStatus
from .identity import stable_id
from .market import BookQuote, MarketSymbol


class PaperExecutionError(ValueError):
    """Base error for rejected or unsafe virtual execution."""


class PaperTradeRejected(PaperExecutionError):
    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


class PaperSafeHoldError(PaperExecutionError):
    """Paper book is held because an open position cannot be reconciled."""


class PaperRecoveryError(PaperExecutionError):
    """Persisted paper events cannot be replayed into a trustworthy book."""


class ExitReason(StrEnum):
    STOP = "STOP"
    TARGET = "TARGET"
    TIME = "TIME"
    PAPER_REVIEW = "PAPER_REVIEW"


@dataclass(frozen=True, slots=True)
class PaperExecutionPolicy:
    """Explicit cost assumptions; no fee or slippage defaults are invented."""

    taker_fee_fraction: Decimal
    adverse_slippage_fraction: Decimal
    quote_freshness_limit_ms: int
    version: str

    @property
    def digest(self) -> str:
        value = "|".join((
            self.version, str(self.taker_fee_fraction),
            str(self.adverse_slippage_fraction), str(self.quote_freshness_limit_ms),
        ))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def __post_init__(self) -> None:
        for name in ("taker_fee_fraction", "adverse_slippage_fraction"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value < Decimal("1"):
                raise ValueError(f"{name} must be a finite Decimal in [0, 1)")
        if type(self.quote_freshness_limit_ms) is not int or self.quote_freshness_limit_ms <= 0:
            raise ValueError("quote_freshness_limit_ms must be a positive integer")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("execution policy version must be non-empty")


@dataclass(frozen=True, slots=True)
class FundingEvent:
    symbol: str
    funding_time_ms: int
    funding_rate: Decimal
    mark_price: Decimal
    rate_type: str = "Regular"

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol:
            raise ValueError("funding event symbol must be non-empty")
        if type(self.funding_time_ms) is not int or self.funding_time_ms < 0:
            raise ValueError("funding_time_ms must be a non-negative integer")
        if not isinstance(self.funding_rate, Decimal) or not self.funding_rate.is_finite():
            raise ValueError("funding_rate must be a finite Decimal")
        if not isinstance(self.mark_price, Decimal) or not self.mark_price.is_finite() or self.mark_price <= 0:
            raise ValueError("funding mark_price must be a positive finite Decimal")
        if not isinstance(self.rate_type, str) or self.rate_type not in {"Regular", "Special"}:
            raise ValueError("funding rate_type must be Regular or Special")


@dataclass(frozen=True, slots=True)
class FundingEvidence:
    symbol: str
    coverage_start_ms: int
    coverage_end_ms: int
    events: tuple[FundingEvent, ...]
    source: str
    source_digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol:
            raise ValueError("funding evidence symbol must be non-empty")
        if type(self.coverage_start_ms) is not int or type(self.coverage_end_ms) is not int:
            raise ValueError("funding coverage boundaries must be integer milliseconds")
        if self.coverage_start_ms < 0 or self.coverage_end_ms < self.coverage_start_ms:
            raise ValueError("funding coverage interval is invalid")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("funding evidence source must be explicit")
        if not isinstance(self.source_digest, str) or not self.source_digest.strip():
            raise ValueError("funding evidence source digest must be explicit")
        ordered = tuple(sorted(self.events, key=lambda item: item.funding_time_ms))
        if ordered != self.events:
            raise ValueError("funding events must be ordered by funding time")
        if len({item.funding_time_ms for item in self.events}) != len(self.events):
            raise ValueError("funding event timestamps must be unique")
        if any(item.symbol != self.symbol for item in self.events):
            raise ValueError("funding event symbol does not match evidence symbol")
        if any(not self.coverage_start_ms <= item.funding_time_ms <= self.coverage_end_ms for item in self.events):
            raise ValueError("funding event falls outside its declared coverage interval")


@dataclass(frozen=True, slots=True)
class PaperTrade:
    trade_id: str
    decision_id: str
    scan_id: str
    context_id: str
    decision_source_digest: str
    symbol: str
    side: Side
    status: TradeStatus
    quantity: Decimal
    entry_bid: Decimal
    entry_ask: Decimal
    entry_bid_quantity: Decimal
    entry_ask_quantity: Decimal
    entry_price: Decimal
    stop_price: Decimal
    price_tick_size: Decimal
    market_quantity_step_size: Decimal
    market_minimum_quantity: Decimal
    taker_fee_fraction: Decimal
    adverse_slippage_fraction: Decimal
    execution_policy_digest: str
    gross_notional: Decimal
    planned_stop_risk: Decimal
    entry_fee: Decimal
    entry_time_ms: int
    entry_quote_time_ms: int
    policy_version: str
    config_digest: str
    exit_price: Decimal | None = None
    exit_time_ms: int | None = None
    exit_quote_time_ms: int | None = None
    exit_bid: Decimal | None = None
    exit_ask: Decimal | None = None
    exit_bid_quantity: Decimal | None = None
    exit_ask_quantity: Decimal | None = None
    exit_fee: Decimal | None = None
    gross_pnl: Decimal | None = None
    funding_cost: Decimal | None = None
    net_pnl: Decimal | None = None
    exit_reason: ExitReason | None = None
    funding_source: str | None = None
    funding_source_digest: str | None = None
    unresolved_reason: str | None = None
    initial_stop_price: Decimal | None = None
    funding_accounted_through_ms: int | None = None
    partial_close_count: int = 0
    stop_version: int = 0

    def to_record_envelope(self, event_type: str, occurred_at_ms: int, event_details: dict[str, object] | None = None) -> RecordEnvelope:
        allowed = {"paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved", "paper.trade.partially_closed", "paper.trade.stop_amended"}
        if event_type not in allowed:
            raise ValueError("unsupported paper event type")
        if type(occurred_at_ms) is not int or occurred_at_ms < 0:
            raise ValueError("occurred_at_ms must be a non-negative integer")
        occurred_at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=occurred_at_ms)
        payload = {
            "trade_id": self.trade_id,
            "decision_id": self.decision_id,
            "scan_id": self.scan_id,
            "context_id": self.context_id,
            "decision_source_digest": self.decision_source_digest,
            "symbol": self.symbol,
            "side": self.side.value,
            "status": self.status.value,
            "quantity": str(self.quantity),
            "entry_bid": str(self.entry_bid),
            "entry_ask": str(self.entry_ask),
            "entry_bid_quantity": str(self.entry_bid_quantity),
            "entry_ask_quantity": str(self.entry_ask_quantity),
            "entry_price": str(self.entry_price),
            "stop_price": str(self.stop_price),
            "initial_stop_price": str(self.initial_stop_price or self.stop_price),
            "price_tick_size": str(self.price_tick_size),
            "market_quantity_step_size": str(self.market_quantity_step_size),
            "market_minimum_quantity": str(self.market_minimum_quantity),
            "taker_fee_fraction": str(self.taker_fee_fraction),
            "adverse_slippage_fraction": str(self.adverse_slippage_fraction),
            "execution_policy_digest": self.execution_policy_digest,
            "gross_notional": str(self.gross_notional),
            "planned_stop_risk": str(self.planned_stop_risk),
            "entry_fee": str(self.entry_fee),
            "entry_time_ms": self.entry_time_ms,
            "entry_quote_time_ms": self.entry_quote_time_ms,
            "exit_price": str(self.exit_price) if self.exit_price is not None else None,
            "exit_time_ms": self.exit_time_ms,
            "exit_quote_time_ms": self.exit_quote_time_ms,
            "exit_bid": str(self.exit_bid) if self.exit_bid is not None else None,
            "exit_ask": str(self.exit_ask) if self.exit_ask is not None else None,
            "exit_bid_quantity": str(self.exit_bid_quantity) if self.exit_bid_quantity is not None else None,
            "exit_ask_quantity": str(self.exit_ask_quantity) if self.exit_ask_quantity is not None else None,
            "exit_fee": str(self.exit_fee) if self.exit_fee is not None else None,
            "gross_pnl": str(self.gross_pnl) if self.gross_pnl is not None else None,
            "funding_cost": str(self.funding_cost) if self.funding_cost is not None else None,
            "net_pnl": str(self.net_pnl) if self.net_pnl is not None else None,
            "exit_reason": self.exit_reason.value if self.exit_reason else None,
            "funding_source": self.funding_source,
            "funding_source_digest": self.funding_source_digest,
            "unresolved_reason": self.unresolved_reason,
            "funding_accounted_through_ms": self.funding_accounted_through_ms,
            "partial_close_count": self.partial_close_count,
            "stop_version": self.stop_version,
            "event_details": event_details or {},
            "execution_policy_version": self.policy_version,
        }
        return RecordEnvelope(
            record_id=stable_id("paper-event", self.trade_id, event_type) if event_type in {"paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved"} else stable_id("paper-event", self.trade_id, event_type, str(self.partial_close_count if event_type == "paper.trade.partially_closed" else self.stop_version)),
            record_type=event_type,
            schema_version=2,
            occurred_at=occurred_at,
            payload=payload,
            config_digest=self.config_digest,
        )


    @classmethod
    def from_record_envelope(cls, record: RecordEnvelope) -> "PaperTrade":
        payload = record.payload
        if record.schema_version not in (1, 2):
            raise PaperRecoveryError("unsupported paper event schema version")
        if record.schema_version == 1 and record.record_type in {
            "paper.trade.partially_closed", "paper.trade.stop_amended"
        }:
            raise PaperRecoveryError("lifecycle events require schema version 2")
        status = TradeStatus(payload["status"])
        expected = {
            "paper.trade.opened": TradeStatus.OPEN,
            "paper.trade.closed": TradeStatus.CLOSED,
            "paper.trade.unresolved": TradeStatus.UNRESOLVED,
            "paper.trade.partially_closed": TradeStatus.OPEN,
            "paper.trade.stop_amended": TradeStatus.OPEN,
        }.get(record.record_type)
        if expected is None or status != expected or record.config_digest is None:
            raise PaperRecoveryError("paper event type, status, or config digest is invalid")

        def dec(name: str, optional: bool = False):
            value = payload.get(name)
            if value is None and optional:
                return None
            try:
                result = Decimal(value)
            except Exception as exc:
                raise PaperRecoveryError(f"invalid paper decimal field: {name}") from exc
            if not result.is_finite():
                raise PaperRecoveryError(f"non-finite paper decimal field: {name}")
            return result

        def integer(name: str, optional: bool = False):
            value = payload.get(name)
            if value is None and optional:
                return None
            if type(value) is not int or value < 0:
                raise PaperRecoveryError(f"invalid paper integer field: {name}")
            return value

        try:
            trade = cls(
                trade_id=payload["trade_id"], decision_id=payload["decision_id"],
                scan_id=payload["scan_id"], context_id=payload["context_id"],
                decision_source_digest=payload["decision_source_digest"],
                symbol=payload["symbol"], side=Side(payload["side"]), status=status,
                quantity=dec("quantity"), entry_bid=dec("entry_bid"), entry_ask=dec("entry_ask"),
                entry_bid_quantity=dec("entry_bid_quantity"), entry_ask_quantity=dec("entry_ask_quantity"),
                entry_price=dec("entry_price"), stop_price=dec("stop_price"),
                initial_stop_price=dec("initial_stop_price") if "initial_stop_price" in payload else dec("stop_price"),
                price_tick_size=dec("price_tick_size"),
                market_quantity_step_size=dec("market_quantity_step_size"),
                market_minimum_quantity=dec("market_minimum_quantity"),
                taker_fee_fraction=dec("taker_fee_fraction"),
                adverse_slippage_fraction=dec("adverse_slippage_fraction"),
                execution_policy_digest=payload["execution_policy_digest"],
                gross_notional=dec("gross_notional"), planned_stop_risk=dec("planned_stop_risk"),
                entry_fee=dec("entry_fee"), entry_time_ms=integer("entry_time_ms"),
                entry_quote_time_ms=integer("entry_quote_time_ms"),
                policy_version=payload["execution_policy_version"], config_digest=record.config_digest,
                exit_price=dec("exit_price", True), exit_time_ms=integer("exit_time_ms", True),
                exit_quote_time_ms=integer("exit_quote_time_ms", True),
                exit_bid=dec("exit_bid", True), exit_ask=dec("exit_ask", True),
                exit_bid_quantity=dec("exit_bid_quantity", True),
                exit_ask_quantity=dec("exit_ask_quantity", True),
                exit_fee=dec("exit_fee", True), gross_pnl=dec("gross_pnl", True),
                funding_cost=dec("funding_cost", True), net_pnl=dec("net_pnl", True),
                exit_reason=ExitReason(payload["exit_reason"]) if payload.get("exit_reason") else None,
                funding_source=payload.get("funding_source"),
                funding_source_digest=payload.get("funding_source_digest"),
                unresolved_reason=payload.get("unresolved_reason"),
                funding_accounted_through_ms=integer("funding_accounted_through_ms", True),
                partial_close_count=integer("partial_close_count") if "partial_close_count" in payload else 0,
                stop_version=integer("stop_version") if "stop_version" in payload else 0,
            )
            required_strings = (
                trade.trade_id, trade.decision_id, trade.scan_id, trade.context_id,
                trade.decision_source_digest, trade.symbol, trade.policy_version,
                trade.execution_policy_digest, trade.config_digest,
            )
            if any(not isinstance(value, str) or not value.strip() for value in required_strings):
                raise PaperRecoveryError("paper event contains an empty identity or policy field")
            if (
                trade.quantity <= 0 or trade.price_tick_size <= 0
                or trade.initial_stop_price is None or trade.initial_stop_price <= 0
                or trade.market_quantity_step_size <= 0
                or trade.partial_close_count < 0 or trade.stop_version < 0
                or (trade.funding_accounted_through_ms is not None
                    and trade.funding_accounted_through_ms < trade.entry_time_ms)
            ):
                raise PaperRecoveryError("paper event contains invalid quantity, precision, or lifecycle version")
            if status == TradeStatus.OPEN and any(value is not None for value in (
                trade.exit_price, trade.exit_time_ms, trade.exit_fee, trade.net_pnl,
            )):
                raise PaperRecoveryError("open paper event contains exit accounting fields")
            if status == TradeStatus.CLOSED and any(value is None for value in (
                trade.exit_price, trade.exit_time_ms, trade.exit_quote_time_ms,
                trade.exit_fee, trade.gross_pnl, trade.funding_cost, trade.net_pnl,
                trade.exit_reason, trade.funding_source, trade.funding_source_digest,
            )):
                raise PaperRecoveryError("closed paper event is missing final accounting fields")
            if status == TradeStatus.UNRESOLVED and (
                trade.exit_time_ms is None or not trade.unresolved_reason
            ):
                raise PaperRecoveryError("unresolved paper event is missing its reason or time")
            return trade
        except (KeyError, ValueError, TypeError) as exc:
            if isinstance(exc, PaperRecoveryError):
                raise
            raise PaperRecoveryError("paper event has invalid or missing fields") from exc

def _round_to_tick(value: Decimal, tick: Decimal, rounding: str) -> Decimal:
    return (value / tick).to_integral_value(rounding=rounding) * tick


def _round_quantity(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _require_positive_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise PaperTradeRejected(f"INVALID_{name.upper()}")
    return value


class PaperEngine:
    """In-memory paper book; transitions emit immutable records for the evidence owner."""

    def __init__(
        self,
        config: PaperConfig,
        policy: PaperExecutionPolicy,
        config_digest: str,
        event_sink: Callable[[RecordEnvelope], object] | None = None,
    ) -> None:
        if not isinstance(config_digest, str) or not config_digest.strip():
            raise ValueError("validated application config digest is required")
        self._config = config
        self._policy = policy
        self._config_digest = config_digest
        self._event_sink = event_sink
        self._equity = config.starting_equity_usdt
        self._trades: dict[str, PaperTrade] = {}
        self._events: list[RecordEnvelope] = []
        self._safe_hold = False
        self._reset_count = 0

    @property
    def equity(self) -> Decimal:
        return self._equity

    @property
    def reset_count(self) -> int:
        return self._reset_count

    @property
    def reset_pending(self) -> bool:
        return (
            self._config.reset_enabled
            and self._equity <= self._config.starting_equity_usdt * self._config.reset_threshold_fraction
        )

    @property
    def safe_hold(self) -> bool:
        return self._safe_hold

    def enter_safe_hold(self) -> None:
        """Block new paper risk when the evidence or recovery boundary is uncertain."""
        self._safe_hold = True

    @property
    def trades(self) -> tuple[PaperTrade, ...]:
        return tuple(self._trades.values())

    @property
    def open_trades(self) -> tuple[PaperTrade, ...]:
        return tuple(
            item for item in self._trades.values()
            if item.status in (TradeStatus.OPEN, TradeStatus.UNRESOLVED)
        )

    @property
    def events(self) -> tuple[RecordEnvelope, ...]:
        return tuple(self._events)

    def _emit(self, trade: PaperTrade, event_type: str, occurred_at_ms: int, event_details: dict[str, object] | None = None) -> None:
        record = trade.to_record_envelope(event_type, occurred_at_ms, event_details)
        if self._event_sink is not None:
            try:
                self._event_sink(record)
            except Exception as exc:
                self._safe_hold = True
                raise PaperSafeHoldError("paper transition was not durably recorded; book held") from exc
        self._events.append(record)

    def _active_risk(self) -> Decimal:
        return sum((item.planned_stop_risk for item in self.open_trades), Decimal("0"))

    def _active_gross(self) -> Decimal:
        return sum((item.gross_notional for item in self.open_trades), Decimal("0"))

    def _validate_quote(self, quote: BookQuote, symbol: str, reference_time_ms: int) -> None:
        if quote.symbol != symbol:
            raise PaperTradeRejected("QUOTE_SYMBOL_MISMATCH")
        if type(reference_time_ms) is not int or reference_time_ms < 0:
            raise PaperTradeRejected("INVALID_REFERENCE_TIME")
        for name in ("bid_price", "ask_price", "bid_quantity", "ask_quantity"):
            value = getattr(quote, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise PaperTradeRejected("INVALID_EXECUTABLE_QUOTE")
        if type(quote.time_ms) is not int or quote.time_ms < 0:
            raise PaperTradeRejected("INVALID_QUOTE_TIME")
        if quote.time_ms > reference_time_ms + 1000:
            raise PaperTradeRejected("QUOTE_FROM_FUTURE")
        if reference_time_ms - quote.time_ms > self._policy.quote_freshness_limit_ms:
            raise PaperTradeRejected("QUOTE_STALE")
        if (
            quote.bid_price <= 0 or quote.ask_price <= 0
            or quote.bid_quantity <= 0 or quote.ask_quantity <= 0
            or quote.ask_price < quote.bid_price
        ):
            raise PaperTradeRejected("INVALID_EXECUTABLE_QUOTE")

    def _mark_unresolved(self, trade: PaperTrade, exit_time_ms: int, reason: str) -> PaperTrade:
        unresolved = replace(
            trade,
            status=TradeStatus.UNRESOLVED,
            exit_time_ms=exit_time_ms,
            unresolved_reason=reason,
        )
        self._emit(unresolved, "paper.trade.unresolved", exit_time_ms)
        self._trades[trade.trade_id] = unresolved
        self._safe_hold = True
        return unresolved

    def open_trade(
        self,
        decision,
        market_symbol: MarketSymbol,
        quote: BookQuote,
        stop_price: Decimal,
        reference_time_ms: int,
        decision_reference_quote: BookQuote | None = None,
    ) -> PaperTrade:
        if self._safe_hold:
            raise PaperSafeHoldError("paper book is on safe hold")
        if self.reset_pending:
            raise PaperTradeRejected("PAPER_ACCOUNT_RESET_PENDING")
        if type(reference_time_ms) is not int or reference_time_ms < 0:
            raise PaperTradeRejected("INVALID_REFERENCE_TIME")
        if decision.status != DecisionStatus.SELECTED:
            raise PaperTradeRejected("DECISION_NOT_SELECTED")
        if decision.symbol != market_symbol.symbol or quote.symbol != decision.symbol:
            raise PaperTradeRejected("TRADE_SYMBOL_MISMATCH")
        if market_symbol.quote_asset != "USDT" or market_symbol.margin_asset != "USDT":
            raise PaperTradeRejected("INELIGIBLE_CONTRACT_ASSET")
        if decision.exchange_time_ms is None:
            raise PaperTradeRejected("DECISION_EXCHANGE_TIME_MISSING")
        self._validate_quote(quote, decision.symbol, reference_time_ms)
        reference_quote = decision_reference_quote or quote
        if reference_quote.symbol != decision.symbol:
            raise PaperTradeRejected("DECISION_REFERENCE_QUOTE_SYMBOL_MISMATCH")
        if (
            not isinstance(reference_quote.ask_price, Decimal)
            or not reference_quote.ask_price.is_finite()
            or reference_quote.ask_price <= 0
            or not isinstance(reference_quote.bid_price, Decimal)
            or not reference_quote.bid_price.is_finite()
            or reference_quote.bid_price <= 0
        ):
            raise PaperTradeRejected("INVALID_DECISION_REFERENCE_QUOTE")
        if decision.side == Side.LONG:
            adverse_move = max(
                Decimal("0"),
                (quote.ask_price - reference_quote.ask_price) / reference_quote.ask_price,
            )
        elif decision.side == Side.SHORT:
            adverse_move = max(
                Decimal("0"),
                (reference_quote.bid_price - quote.bid_price) / reference_quote.bid_price,
            )
        else:
            raise PaperTradeRejected("INVALID_TRADE_SIDE")
        if adverse_move > self._config.max_entry_deviation_fraction:
            raise PaperTradeRejected("ENTRY_PRICE_DEVIATION_EXCEEDED")
        if any(item.symbol == decision.symbol for item in self.open_trades):
            raise PaperTradeRejected("SYMBOL_ALREADY_OPEN")
        if len(self.open_trades) >= self._config.max_concurrent_positions:
            raise PaperTradeRejected("MAX_CONCURRENT_POSITIONS")
        stop_price = _require_positive_decimal(stop_price, "stop_price")

        tick = market_symbol.price_tick_size
        step = market_symbol.market_quantity_step_size
        minimum_quantity = market_symbol.market_minimum_quantity
        if any(
            not isinstance(value, Decimal) or not value.is_finite() or value <= 0
            for value in (tick, step, minimum_quantity)
        ):
            raise PaperTradeRejected("INVALID_EXCHANGE_PRECISION_METADATA")
        slippage = self._policy.adverse_slippage_fraction
        fee_rate = self._policy.taker_fee_fraction

        if decision.side == Side.LONG:
            if stop_price >= quote.ask_price:
                raise PaperTradeRejected("LONG_STOP_MUST_BE_BELOW_ENTRY")
            entry_price = _round_to_tick(quote.ask_price * (Decimal("1") + slippage), tick, ROUND_UP)
            stop_price = _round_to_tick(stop_price, tick, ROUND_DOWN)
            stop_exit_estimate = _round_to_tick(stop_price * (Decimal("1") - slippage), tick, ROUND_DOWN)
            risk_per_unit = (
                entry_price - stop_exit_estimate
                + entry_price * fee_rate + stop_exit_estimate * fee_rate
            )
            available_quote_quantity = quote.ask_quantity
        elif decision.side == Side.SHORT:
            if stop_price <= quote.bid_price:
                raise PaperTradeRejected("SHORT_STOP_MUST_BE_ABOVE_ENTRY")
            entry_price = _round_to_tick(quote.bid_price * (Decimal("1") - slippage), tick, ROUND_DOWN)
            stop_price = _round_to_tick(stop_price, tick, ROUND_UP)
            stop_exit_estimate = _round_to_tick(stop_price * (Decimal("1") + slippage), tick, ROUND_UP)
            risk_per_unit = (
                stop_exit_estimate - entry_price
                + entry_price * fee_rate + stop_exit_estimate * fee_rate
            )
            available_quote_quantity = quote.bid_quantity
        else:
            raise PaperTradeRejected("INVALID_TRADE_SIDE")

        if risk_per_unit <= 0:
            raise PaperTradeRejected("INVALID_STOP_RISK")
        if self._equity <= 0:
            raise PaperTradeRejected("NON_POSITIVE_VIRTUAL_EQUITY")

        per_trade_budget = min(
            self._config.starting_equity_usdt * self._config.per_trade_risk_fraction,
            self._config.max_trade_risk_usdt,
        )
        aggregate_remaining = (
            self._config.starting_equity_usdt * self._config.aggregate_open_risk_fraction - self._active_risk()
        )
        # A trade is either opened at its full configured risk budget or rejected.
        # Never dilute an individual position to consume the portfolio's remainder.
        if aggregate_remaining < per_trade_budget:
            raise PaperTradeRejected("AGGREGATE_OPEN_RISK_LIMIT")
        risk_budget = per_trade_budget
        gross_remaining = (
            self._equity * self._config.max_gross_leverage - self._active_gross()
        )
        if risk_budget <= 0 or risk_budget < risk_per_unit * minimum_quantity:
            raise PaperTradeRejected("INVALID_OR_UNTRADABLE_POSITION_RISK")
        if gross_remaining <= 0:
            raise PaperTradeRejected("GROSS_EXPOSURE_LIMIT")

        quantity_by_risk = risk_budget / risk_per_unit
        quantity_by_gross = gross_remaining / entry_price
        quantity_by_position_cap = self._config.max_position_notional_usdt / entry_price
        if quantity_by_gross < quantity_by_risk:
            raise PaperTradeRejected("GROSS_EXPOSURE_LIMIT")
        if quantity_by_position_cap < quantity_by_risk:
            raise PaperTradeRejected("POSITION_NOTIONAL_LIMIT")
        if available_quote_quantity < minimum_quantity:
            raise PaperTradeRejected("BELOW_MARKET_MINIMUM_QUANTITY")
        if available_quote_quantity < quantity_by_risk:
            raise PaperTradeRejected("INSUFFICIENT_BOOK_DEPTH")
        raw_quantity = quantity_by_risk
        quantity = _round_quantity(raw_quantity, step)
        if quantity < minimum_quantity:
            raise PaperTradeRejected("BELOW_MARKET_MINIMUM_QUANTITY")

        gross_notional = entry_price * quantity
        planned_stop_risk = risk_per_unit * quantity
        if (
            planned_stop_risk > risk_budget
            or gross_notional > gross_remaining
            or gross_notional > self._config.max_position_notional_usdt
        ):
            raise PaperTradeRejected("ROUNDED_SIZE_EXCEEDS_RISK_OR_EXPOSURE")
        entry_fee = gross_notional * fee_rate
        trade_id = stable_id(
            "paper-trade",
            decision.decision_id,
            self._policy.version,
            str(reference_time_ms),
            str(stop_price),
        )
        if trade_id in self._trades:
            raise PaperTradeRejected("DUPLICATE_TRADE_ID")
        trade = PaperTrade(
            trade_id=trade_id,
            decision_id=decision.decision_id,
            scan_id=decision.scan_id,
            context_id=decision.context_id,
            decision_source_digest=decision.source_digest,
            symbol=decision.symbol,
            side=decision.side,
            status=TradeStatus.OPEN,
            quantity=quantity,
            entry_bid=quote.bid_price,
            entry_ask=quote.ask_price,
            entry_bid_quantity=quote.bid_quantity,
            entry_ask_quantity=quote.ask_quantity,
            entry_price=entry_price,
            stop_price=stop_price,
            initial_stop_price=stop_price,
            price_tick_size=tick,
            market_quantity_step_size=step,
            market_minimum_quantity=minimum_quantity,
            taker_fee_fraction=fee_rate,
            adverse_slippage_fraction=slippage,
            execution_policy_digest=self._policy.digest,
            gross_notional=gross_notional,
            planned_stop_risk=planned_stop_risk,
            entry_fee=entry_fee,
            entry_time_ms=reference_time_ms,
            entry_quote_time_ms=quote.time_ms,
            policy_version=self._policy.version,
            config_digest=self._config_digest,
        )
        self._emit(trade, "paper.trade.opened", reference_time_ms)
        self._trades[trade_id] = trade
        return trade


    def partially_close_trade(
        self,
        trade_id: str,
        close_quantity: Decimal,
        quote: BookQuote,
        exit_time_ms: int,
        funding: FundingEvidence,
    ) -> PaperTrade:
        """Realise one partial close and persist the remaining position atomically."""
        if self._safe_hold:
            raise PaperSafeHoldError("paper book is on safe hold")
        trade = self._trades.get(trade_id)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        if trade.status != TradeStatus.OPEN:
            raise PaperTradeRejected("TRADE_NOT_OPEN")
        if trade.partial_close_count >= 1:
            raise PaperTradeRejected("PARTIAL_CLOSE_ALREADY_TAKEN")
        if not isinstance(close_quantity, Decimal) or not close_quantity.is_finite():
            raise PaperTradeRejected("INVALID_PARTIAL_CLOSE_QUANTITY")
        if close_quantity <= 0 or close_quantity >= trade.quantity:
            raise PaperTradeRejected("PARTIAL_CLOSE_MUST_LEAVE_REMAINDER")
        if close_quantity % trade.market_quantity_step_size != 0:
            raise PaperTradeRejected("PARTIAL_CLOSE_QUANTITY_STEP_MISMATCH")
        remaining_quantity = trade.quantity - close_quantity
        if remaining_quantity < trade.market_minimum_quantity:
            raise PaperTradeRejected("PARTIAL_REMAINDER_BELOW_MARKET_MINIMUM")
        if type(exit_time_ms) is not int or exit_time_ms <= trade.entry_time_ms:
            raise PaperTradeRejected("INVALID_EXIT_TIME")
        try:
            self._validate_quote(quote, trade.symbol, exit_time_ms)
        except PaperTradeRejected as exc:
            return self._mark_unresolved(trade, exit_time_ms, exc.reason_code)
        if quote.time_ms <= trade.entry_quote_time_ms:
            return self._mark_unresolved(trade, exit_time_ms, "EXIT_QUOTE_NOT_NEWER_THAN_ENTRY")
        if not isinstance(funding, FundingEvidence):
            return self._mark_unresolved(trade, exit_time_ms, "FUNDING_EVIDENCE_UNAVAILABLE")
        funding_start = trade.funding_accounted_through_ms or trade.entry_time_ms
        if (
            funding.symbol != trade.symbol
            or funding.coverage_start_ms > funding_start
            or funding.coverage_end_ms < exit_time_ms
        ):
            return self._mark_unresolved(trade, exit_time_ms, "FUNDING_COVERAGE_INCOMPLETE")
        available_exit_quantity = quote.bid_quantity if trade.side == Side.LONG else quote.ask_quantity
        if available_exit_quantity < close_quantity:
            return self._mark_unresolved(trade, exit_time_ms, "INSUFFICIENT_EXIT_BOOK_QUANTITY")

        direction_sign = Decimal("1") if trade.side == Side.LONG else Decimal("-1")
        funding_cost = sum((
            trade.quantity * event.mark_price * event.funding_rate * direction_sign
            for event in funding.events
            if funding_start < event.funding_time_ms <= exit_time_ms
        ), Decimal("0"))
        if trade.side == Side.LONG:
            exit_price = _round_to_tick(
                quote.bid_price * (Decimal("1") - self._policy.adverse_slippage_fraction),
                trade.price_tick_size, ROUND_DOWN,
            )
            gross_pnl = (exit_price - trade.entry_price) * close_quantity
        else:
            exit_price = _round_to_tick(
                quote.ask_price * (Decimal("1") + self._policy.adverse_slippage_fraction),
                trade.price_tick_size, ROUND_UP,
            )
            gross_pnl = (trade.entry_price - exit_price) * close_quantity
        entry_fee_allocated = trade.entry_fee * close_quantity / trade.quantity
        exit_fee = exit_price * close_quantity * self._policy.taker_fee_fraction
        net_pnl = gross_pnl - entry_fee_allocated - exit_fee - funding_cost
        remaining_entry_fee = trade.entry_fee - entry_fee_allocated

        stop_exit_estimate = (
            _round_to_tick(trade.stop_price * (Decimal("1") - self._policy.adverse_slippage_fraction),
                           trade.price_tick_size, ROUND_DOWN)
            if trade.side == Side.LONG else
            _round_to_tick(trade.stop_price * (Decimal("1") + self._policy.adverse_slippage_fraction),
                           trade.price_tick_size, ROUND_UP)
        )
        risk_per_unit = (
            trade.entry_price - stop_exit_estimate + trade.entry_price * trade.taker_fee_fraction
            + stop_exit_estimate * trade.taker_fee_fraction
            if trade.side == Side.LONG else
            stop_exit_estimate - trade.entry_price + trade.entry_price * trade.taker_fee_fraction
            + stop_exit_estimate * trade.taker_fee_fraction
        )
        remaining = replace(
            trade,
            quantity=remaining_quantity,
            gross_notional=trade.entry_price * remaining_quantity,
            planned_stop_risk=max(Decimal("0"), risk_per_unit) * remaining_quantity,
            entry_fee=remaining_entry_fee,
            funding_accounted_through_ms=exit_time_ms,
            partial_close_count=trade.partial_close_count + 1,
        )
        details = {
            "quantity_closed": str(close_quantity),
            "quantity_remaining": str(remaining_quantity),
            "exit_price": str(exit_price),
            "exit_quote_time_ms": quote.time_ms,
            "exit_bid": str(quote.bid_price),
            "exit_ask": str(quote.ask_price),
            "entry_fee_allocated": str(entry_fee_allocated),
            "exit_fee": str(exit_fee),
            "gross_pnl": str(gross_pnl),
            "funding_cost": str(funding_cost),
            "realized_net_pnl": str(net_pnl),
            "funding_coverage_source": funding.source,
            "funding_source_digest": funding.source_digest,
        }
        self._emit(remaining, "paper.trade.partially_closed", exit_time_ms, details)
        self._trades[trade_id] = remaining
        self._equity += net_pnl
        self._maybe_reset_account(exit_time_ms)
        return remaining

    def amend_protective_stop(
        self,
        trade_id: str,
        new_stop_price: Decimal,
        quote: BookQuote,
        reference_time_ms: int,
    ) -> PaperTrade:
        """Persist a strictly more protective stop; loosening is never permitted."""
        if self._safe_hold:
            raise PaperSafeHoldError("paper book is on safe hold")
        trade = self._trades.get(trade_id)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        if trade.status != TradeStatus.OPEN:
            raise PaperTradeRejected("TRADE_NOT_OPEN")
        self._validate_quote(quote, trade.symbol, reference_time_ms)
        if quote.time_ms <= trade.entry_quote_time_ms:
            raise PaperTradeRejected("STOP_AMENDMENT_QUOTE_NOT_NEWER_THAN_ENTRY")
        stop = _require_positive_decimal(new_stop_price, "stop_price")
        if trade.side == Side.LONG:
            stop = _round_to_tick(stop, trade.price_tick_size, ROUND_UP)
            if stop <= trade.stop_price:
                raise PaperTradeRejected("STOP_AMENDMENT_NOT_MORE_PROTECTIVE")
            if stop >= quote.bid_price:
                raise PaperTradeRejected("LONG_STOP_NOT_BELOW_EXECUTABLE_BID")
            stop_exit = _round_to_tick(
                stop * (Decimal("1") - self._policy.adverse_slippage_fraction),
                trade.price_tick_size, ROUND_DOWN,
            )
            risk_per_unit = (
                trade.entry_price - stop_exit
                + trade.entry_price * trade.taker_fee_fraction
                + stop_exit * trade.taker_fee_fraction
            )
        else:
            stop = _round_to_tick(stop, trade.price_tick_size, ROUND_DOWN)
            if stop >= trade.stop_price:
                raise PaperTradeRejected("STOP_AMENDMENT_NOT_MORE_PROTECTIVE")
            if stop <= quote.ask_price:
                raise PaperTradeRejected("SHORT_STOP_NOT_ABOVE_EXECUTABLE_ASK")
            stop_exit = _round_to_tick(
                stop * (Decimal("1") + self._policy.adverse_slippage_fraction),
                trade.price_tick_size, ROUND_UP,
            )
            risk_per_unit = (
                stop_exit - trade.entry_price
                + trade.entry_price * trade.taker_fee_fraction
                + stop_exit * trade.taker_fee_fraction
            )
        amended = replace(
            trade,
            stop_price=stop,
            planned_stop_risk=max(Decimal("0"), risk_per_unit) * trade.quantity,
            stop_version=trade.stop_version + 1,
        )
        details = {
            "previous_stop_price": str(trade.stop_price),
            "new_stop_price": str(stop),
            "quote_time_ms": quote.time_ms,
            "quote_bid": str(quote.bid_price),
            "quote_bid_quantity": str(quote.bid_quantity),
            "quote_ask": str(quote.ask_price),
            "quote_ask_quantity": str(quote.ask_quantity),
            "stop_version": amended.stop_version,
        }
        self._emit(amended, "paper.trade.stop_amended", reference_time_ms, details)
        self._trades[trade_id] = amended
        return amended

    def close_trade(
        self,
        trade_id: str,
        quote: BookQuote,
        exit_time_ms: int,
        funding: FundingEvidence,
        exit_reason: ExitReason,
    ) -> PaperTrade:
        if self._safe_hold:
            raise PaperSafeHoldError("paper book is on safe hold")
        trade = self._trades.get(trade_id)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        if trade.status != TradeStatus.OPEN:
            raise PaperTradeRejected("TRADE_NOT_OPEN")
        if quote.symbol != trade.symbol:
            raise PaperTradeRejected("QUOTE_SYMBOL_MISMATCH")
        if type(exit_time_ms) is not int or exit_time_ms <= trade.entry_time_ms:
            raise PaperTradeRejected("INVALID_EXIT_TIME")
        try:
            self._validate_quote(quote, trade.symbol, exit_time_ms)
        except PaperTradeRejected as exc:
            return self._mark_unresolved(trade, exit_time_ms, exc.reason_code)
        if quote.time_ms <= trade.entry_quote_time_ms:
            return self._mark_unresolved(trade, exit_time_ms, "EXIT_QUOTE_NOT_NEWER_THAN_ENTRY")
        if not isinstance(funding, FundingEvidence):
            return self._mark_unresolved(trade, exit_time_ms, "FUNDING_EVIDENCE_UNAVAILABLE")
        if not isinstance(exit_reason, ExitReason):
            raise PaperTradeRejected("INVALID_EXIT_REASON")
        available_exit_quantity = quote.bid_quantity if trade.side == Side.LONG else quote.ask_quantity
        if available_exit_quantity < trade.quantity:
            return self._mark_unresolved(trade, exit_time_ms, "INSUFFICIENT_EXIT_BOOK_QUANTITY")
        if (
            funding.symbol != trade.symbol
            or funding.coverage_start_ms > (trade.funding_accounted_through_ms or trade.entry_time_ms)
            or funding.coverage_end_ms < exit_time_ms
        ):
            return self._mark_unresolved(trade, exit_time_ms, "FUNDING_COVERAGE_INCOMPLETE")

        funding_cost = Decimal("0")
        direction_sign = Decimal("1") if trade.side == Side.LONG else Decimal("-1")
        for event in funding.events:
            if (trade.funding_accounted_through_ms or trade.entry_time_ms) < event.funding_time_ms <= exit_time_ms:
                funding_cost += trade.quantity * event.mark_price * event.funding_rate * direction_sign

        if trade.side == Side.LONG:
            exit_price = _round_to_tick(
                quote.bid_price * (Decimal("1") - self._policy.adverse_slippage_fraction),
                # The quote is tied to the symbol tick captured at entry by the same market rules.
                self._tick_for_trade(trade),
                ROUND_DOWN,
            )
            gross_pnl = (exit_price - trade.entry_price) * trade.quantity
        else:
            exit_price = _round_to_tick(
                quote.ask_price * (Decimal("1") + self._policy.adverse_slippage_fraction),
                self._tick_for_trade(trade),
                ROUND_UP,
            )
            gross_pnl = (trade.entry_price - exit_price) * trade.quantity
        exit_fee = exit_price * trade.quantity * self._policy.taker_fee_fraction
        net_pnl = gross_pnl - trade.entry_fee - exit_fee - funding_cost
        closed = replace(
            trade,
            status=TradeStatus.CLOSED,
            exit_price=exit_price,
            exit_time_ms=exit_time_ms,
            exit_quote_time_ms=quote.time_ms,
            exit_bid=quote.bid_price,
            exit_ask=quote.ask_price,
            exit_bid_quantity=quote.bid_quantity,
            exit_ask_quantity=quote.ask_quantity,
            exit_fee=exit_fee,
            gross_pnl=gross_pnl,
            funding_cost=funding_cost,
            net_pnl=net_pnl,
            exit_reason=exit_reason,
            funding_source=funding.source,
            funding_source_digest=funding.source_digest,
            funding_accounted_through_ms=exit_time_ms,
        )
        self._emit(closed, "paper.trade.closed", exit_time_ms)
        self._trades[trade_id] = closed
        self._equity += net_pnl
        self._maybe_reset_account(exit_time_ms)
        return closed

    def _maybe_reset_account(self, occurred_at_ms: int) -> bool:
        """Reset only after the drawdown threshold is reached and every position is closed."""
        if not self.reset_pending or self.open_trades:
            return False
        next_count = self._reset_count + 1
        record = RecordEnvelope(
            record_id=stable_id(
                "paper-account-reset", self._config_digest, str(next_count),
                str(occurred_at_ms), str(self._equity),
            ),
            record_type="paper.account.reset",
            schema_version=1,
            occurred_at=datetime.fromtimestamp(occurred_at_ms / 1000, timezone.utc),
            payload={
                "reset_number": next_count,
                "equity_before_reset": str(self._equity),
                "equity_after_reset": str(self._config.starting_equity_usdt),
                "threshold_equity": str(
                    self._config.starting_equity_usdt * self._config.reset_threshold_fraction
                ),
                "reason_code": "DRAWDOWN_RESET_THRESHOLD_REACHED",
            },
            config_digest=self._config_digest,
        )
        if self._event_sink is not None:
            try:
                self._event_sink(record)
            except Exception:
                self._safe_hold = True
                raise
        self._events.append(record)
        self._reset_count = next_count
        self._equity = self._config.starting_equity_usdt
        return True

    @classmethod
    def restore_from_store(
        cls,
        config: PaperConfig,
        policy: PaperExecutionPolicy,
        config_digest: str,
        evidence_store,
        compatible_config_digests: tuple[str, ...] = (),
    ) -> "PaperEngine":
        """Rebuild the virtual book only from verified evidence and explicit config compatibility."""
        engine = cls(config, policy, config_digest, event_sink=evidence_store.append)
        report = evidence_store.verify_integrity()
        if not report.ok or evidence_store.safe_hold:
            engine._safe_hold = True
            return engine
        try:
            for record in evidence_store.iter_records():
                if record.record_type == "paper.account.reset":
                    if engine.open_trades:
                        raise PaperRecoveryError("paper account reset occurred with open positions")
                    payload = record.payload
                    try:
                        reset_number = int(payload["reset_number"])
                        before = Decimal(str(payload["equity_before_reset"]))
                        after = Decimal(str(payload["equity_after_reset"]))
                    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                        raise PaperRecoveryError("paper account reset event is malformed") from exc
                    if (
                        reset_number != engine._reset_count + 1
                        or before != engine._equity
                        or after != config.starting_equity_usdt
                        or before > config.starting_equity_usdt * config.reset_threshold_fraction
                        or not config.reset_enabled
                    ):
                        raise PaperRecoveryError("paper account reset event violates configured policy")
                    engine._reset_count = reset_number
                    engine._equity = after
                    engine._events.append(record)
                    continue
                if record.record_type not in {
                    "paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved",
                    "paper.trade.partially_closed", "paper.trade.stop_amended",
                }:
                    continue
                trade = PaperTrade.from_record_envelope(record)
                existing = engine._trades.get(trade.trade_id)
                if record.record_type == "paper.trade.opened":
                    if existing is not None or trade.status != TradeStatus.OPEN:
                        raise PaperRecoveryError("duplicate or invalid paper open event")
                    engine._trades[trade.trade_id] = trade
                else:
                    if existing is None or existing.status != TradeStatus.OPEN:
                        raise PaperRecoveryError("paper lifecycle event has no matching open position")
                    if (
                        existing.decision_id != trade.decision_id
                        or existing.symbol != trade.symbol
                        or existing.side != trade.side
                        or existing.config_digest != trade.config_digest
                        or existing.execution_policy_digest != trade.execution_policy_digest
                        or existing.initial_stop_price != trade.initial_stop_price
                    ):
                        raise PaperRecoveryError("paper lifecycle event conflicts with its opening event")
                    if record.record_type == "paper.trade.partially_closed":
                        details = record.payload.get("event_details")
                        if not isinstance(details, Mapping):
                            raise PaperRecoveryError("partial-close event details are missing")
                        try:
                            closed_quantity = Decimal(str(details["quantity_closed"]))
                            remaining_quantity = Decimal(str(details["quantity_remaining"]))
                            entry_fee_allocated = Decimal(str(details["entry_fee_allocated"]))
                            exit_fee = Decimal(str(details["exit_fee"]))
                            gross_pnl = Decimal(str(details["gross_pnl"]))
                            funding_cost = Decimal(str(details["funding_cost"]))
                            realized = Decimal(str(details["realized_net_pnl"]))
                            decimals = (
                                closed_quantity, remaining_quantity, entry_fee_allocated,
                                exit_fee, gross_pnl, funding_cost, realized,
                            )
                            if any(not value.is_finite() for value in decimals):
                                raise ValueError("non-finite partial-close accounting")
                            occurred_delta = record.occurred_at - datetime(1970, 1, 1, tzinfo=timezone.utc)
                            event_time_ms = (
                                occurred_delta.days * 86_400_000
                                + occurred_delta.seconds * 1000
                                + occurred_delta.microseconds // 1000
                            )
                        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                            raise PaperRecoveryError("partial-close accounting is malformed") from exc
                        if (
                            record.schema_version != 2
                            or trade.status != TradeStatus.OPEN
                            or closed_quantity <= 0
                            or remaining_quantity != trade.quantity
                            or trade.quantity != existing.quantity - closed_quantity
                            or trade.partial_close_count != existing.partial_close_count + 1
                            or trade.partial_close_count != 1
                            or entry_fee_allocated < 0
                            or trade.entry_fee + entry_fee_allocated != existing.entry_fee
                            or realized != gross_pnl - entry_fee_allocated - exit_fee - funding_cost
                            or trade.gross_notional != trade.entry_price * trade.quantity
                            or trade.funding_accounted_through_ms != event_time_ms
                            or trade.funding_accounted_through_ms <= existing.entry_time_ms
                            or not isinstance(details.get("funding_source_digest"), str)
                            or not details.get("funding_source_digest")
                        ):
                            raise PaperRecoveryError("partial-close transition violates position invariants")
                        engine._equity += realized
                    elif record.record_type == "paper.trade.stop_amended":
                        details = record.payload.get("event_details")
                        if not isinstance(details, Mapping):
                            raise PaperRecoveryError("stop-amendment event details are missing")
                        if (
                            record.schema_version != 2
                            or trade.status != TradeStatus.OPEN
                            or trade.quantity != existing.quantity
                            or trade.stop_version != existing.stop_version + 1
                            or trade.initial_stop_price != existing.initial_stop_price
                            or trade.planned_stop_risk > existing.planned_stop_risk
                            or details.get("previous_stop_price") != str(existing.stop_price)
                            or details.get("new_stop_price") != str(trade.stop_price)
                            or details.get("stop_version") != trade.stop_version
                            or (
                                trade.side == Side.LONG and trade.stop_price <= existing.stop_price
                            )
                            or (
                                trade.side == Side.SHORT and trade.stop_price >= existing.stop_price
                            )
                        ):
                            raise PaperRecoveryError("stop-amendment transition is not protective or sequential")
                    else:
                        if trade.quantity != existing.quantity:
                            raise PaperRecoveryError("final paper event quantity conflicts with remaining position")
                        if trade.status == TradeStatus.UNRESOLVED and (
                            trade.partial_close_count != existing.partial_close_count
                            or trade.stop_version != existing.stop_version
                        ):
                            raise PaperRecoveryError("unresolved event changes lifecycle versions")
                        if trade.status == TradeStatus.CLOSED:
                            engine._equity += trade.net_pnl or Decimal("0")
                        if trade.status == TradeStatus.UNRESOLVED:
                            engine._safe_hold = True
                    engine._trades[trade.trade_id] = trade
                engine._events.append(record)
        except Exception as exc:
            engine._safe_hold = True
            if isinstance(exc, PaperRecoveryError):
                raise
            raise PaperRecoveryError("paper evidence replay failed") from exc

        accepted_config_digests = {config_digest, *compatible_config_digests}
        for trade in engine.open_trades:
            if (
                trade.config_digest not in accepted_config_digests
                or trade.execution_policy_digest != policy.digest
            ):
                engine._safe_hold = True
        # Recover a crash between the final close event and its reset event.
        if not engine._safe_hold and engine.reset_pending and not engine.open_trades:
            recovery_time_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            engine._maybe_reset_account(recovery_time_ms)
        return engine

    def evaluate_stop(
        self,
        trade_id: str,
        quote: BookQuote,
        reference_time_ms: int,
        funding: FundingEvidence,
    ) -> PaperTrade:
        """Close only when the executable side reaches the frozen protective stop."""
        if self._safe_hold:
            raise PaperSafeHoldError("paper book is on safe hold")
        trade = self._trades.get(trade_id)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        if trade.status != TradeStatus.OPEN:
            raise PaperTradeRejected("TRADE_NOT_OPEN")
        self._validate_quote(quote, trade.symbol, reference_time_ms)
        stop_triggered = (
            quote.bid_price <= trade.stop_price
            if trade.side == Side.LONG
            else quote.ask_price >= trade.stop_price
        )
        if not stop_triggered:
            return trade
        return self.close_trade(
            trade_id=trade_id,
            quote=quote,
            exit_time_ms=reference_time_ms,
            funding=funding,
            exit_reason=ExitReason.STOP,
        )

    def _tick_for_trade(self, trade: PaperTrade) -> Decimal:
        return trade.price_tick_size
