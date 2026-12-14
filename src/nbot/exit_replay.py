"""Strict adapters from append-only V6 evidence into offline exit-replay inputs.

This module is research-only. It does not mutate the paper book or execute exits.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from .domain import RecordEnvelope, TradeStatus
from .paper import FundingEvidence, FundingEvent, PaperRecoveryError, PaperTrade
from .quote_replay import QuoteReplayError, QuoteWindow


class ExitReplayEvidenceError(ValueError):
    """Persisted evidence is insufficient or ambiguous for exit-policy replay."""


def _integer(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ExitReplayEvidenceError(f"{field} must be a non-negative integer")
    return value


def _decimal(value: object, field: str, *, positive: bool = False) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except Exception as exc:
        raise ExitReplayEvidenceError(f"{field} is not a valid decimal") from exc
    if not parsed.is_finite() or (positive and parsed <= 0):
        raise ExitReplayEvidenceError(f"{field} must be finite" + (" and positive" if positive else ""))
    return parsed


def quote_windows_from_records(
    records: Iterable[RecordEnvelope],
    *,
    symbol: str,
) -> tuple[QuoteWindow, ...]:
    """Parse matching symbol windows; malformed matching evidence fails closed."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol must be a non-empty string")
    parsed: list[QuoteWindow] = []
    seen: set[tuple[str, int, int]] = set()
    for record in records:
        if record.record_type != "market.stream_quote_window":
            continue
        if record.schema_version != 1 or not isinstance(record.payload, Mapping):
            raise ExitReplayEvidenceError("unsupported quote-window evidence schema")
        payload = record.payload
        windows = payload.get("windows")
        if not isinstance(windows, (list, tuple)):
            raise ExitReplayEvidenceError("quote-window batch has no windows array")
        if _integer(payload.get("window_count"), "window_count") != len(windows):
            raise ExitReplayEvidenceError("quote-window batch count does not match its payload")
        for raw in windows:
            if not isinstance(raw, Mapping):
                raise ExitReplayEvidenceError("quote-window item must be an object")
            item_symbol = raw.get("symbol")
            if not isinstance(item_symbol, str) or not item_symbol:
                raise ExitReplayEvidenceError("quote-window symbol is missing")
            if item_symbol != symbol:
                continue
            try:
                window = QuoteWindow(
                    symbol=item_symbol,
                    stream_generation=_integer(raw.get("stream_generation"), "stream_generation"),
                    window_start_ms=_integer(raw.get("window_start_ms"), "window_start_ms"),
                    window_end_ms=_integer(raw.get("window_end_ms"), "window_end_ms"),
                    first_event_time_ms=_integer(raw.get("first_event_time_ms"), "first_event_time_ms"),
                    last_event_time_ms=_integer(raw.get("last_event_time_ms"), "last_event_time_ms"),
                    update_count=_integer(raw.get("update_count"), "update_count"),
                    bid_open=_decimal(raw.get("bid_open"), "bid_open", positive=True),
                    bid_high=_decimal(raw.get("bid_high"), "bid_high", positive=True),
                    bid_low=_decimal(raw.get("bid_low"), "bid_low", positive=True),
                    bid_close=_decimal(raw.get("bid_close"), "bid_close", positive=True),
                    ask_open=_decimal(raw.get("ask_open"), "ask_open", positive=True),
                    ask_high=_decimal(raw.get("ask_high"), "ask_high", positive=True),
                    ask_low=_decimal(raw.get("ask_low"), "ask_low", positive=True),
                    ask_close=_decimal(raw.get("ask_close"), "ask_close", positive=True),
                    minimum_bid_quantity=_decimal(
                        raw.get("minimum_bid_quantity"), "minimum_bid_quantity", positive=True,
                    ),
                    minimum_ask_quantity=_decimal(
                        raw.get("minimum_ask_quantity"), "minimum_ask_quantity", positive=True,
                    ),
                    complete=raw.get("complete"),
                    source_digest=raw.get("source_digest"),
                    reason_code=raw.get("reason_code"),
                )
            except (QuoteReplayError, ExitReplayEvidenceError) as exc:
                raise ExitReplayEvidenceError("invalid quote-window evidence") from exc
            key = (window.symbol, window.window_start_ms, window.stream_generation)
            if key in seen:
                raise ExitReplayEvidenceError("duplicate quote-window evidence")
            seen.add(key)
            parsed.append(window)
    return tuple(sorted(parsed, key=lambda item: (item.window_start_ms, item.stream_generation)))


def funding_evidence_from_record(record: RecordEnvelope) -> FundingEvidence:
    """Reconstruct exactly the persisted funding evidence used by paper execution."""
    if record.record_type != "market.funding_history" or record.schema_version != 1:
        raise ExitReplayEvidenceError("record is not supported funding-history evidence")
    payload = record.payload
    if not isinstance(payload, Mapping):
        raise ExitReplayEvidenceError("funding-history payload must be an object")
    symbol = payload.get("symbol")
    source = payload.get("source")
    source_digest = payload.get("source_digest")
    if not all(isinstance(value, str) and value.strip() for value in (symbol, source, source_digest)):
        raise ExitReplayEvidenceError("funding-history identity fields are missing")
    raw_events = payload.get("events")
    if not isinstance(raw_events, (list, tuple)):
        raise ExitReplayEvidenceError("funding-history events must be an array")
    events = []
    for raw in raw_events:
        if not isinstance(raw, Mapping):
            raise ExitReplayEvidenceError("funding event must be an object")
        events.append(FundingEvent(
            symbol=symbol,
            funding_time_ms=_integer(raw.get("funding_time_ms"), "funding_time_ms"),
            funding_rate=_decimal(raw.get("funding_rate"), "funding_rate"),
            mark_price=_decimal(raw.get("mark_price"), "mark_price", positive=True),
            rate_type=raw.get("rate_type", "Regular"),
        ))
    try:
        return FundingEvidence(
            symbol=symbol,
            coverage_start_ms=_integer(payload.get("coverage_start_ms"), "coverage_start_ms"),
            coverage_end_ms=_integer(payload.get("coverage_end_ms"), "coverage_end_ms"),
            events=tuple(events),
            source=source,
            source_digest=source_digest,
        )
    except ValueError as exc:
        raise ExitReplayEvidenceError("funding-history evidence violates its contract") from exc


@dataclass(frozen=True, slots=True)
class ExitReplayTradeEvidence:
    opened: PaperTrade
    closed: PaperTrade
    quote_windows: tuple[QuoteWindow, ...]
    funding: FundingEvidence


def build_trade_replay_evidence(
    records: Iterable[RecordEnvelope],
    *,
    trade_id: str,
) -> ExitReplayTradeEvidence:
    """Join one closed trade to its quote windows and exact funding source.

    Partial-close and stop-amendment lifecycles are intentionally rejected until
    their intermediate quantities and effective-stop history are replayed too.
    """
    if not isinstance(trade_id, str) or not trade_id.strip():
        raise ValueError("trade_id must be non-empty")
    items = tuple(records)
    lifecycle = [
        item for item in items
        if item.record_type in {
            "paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved",
            "paper.trade.partially_closed", "paper.trade.stop_amended",
        }
        and item.payload.get("trade_id") == trade_id
    ]
    if any(item.record_type in {"paper.trade.partially_closed", "paper.trade.stop_amended"} for item in lifecycle):
        raise ExitReplayEvidenceError("UNSUPPORTED_INTERMEDIATE_LIFECYCLE")
    opens = [item for item in lifecycle if item.record_type == "paper.trade.opened"]
    terminals = [
        item for item in lifecycle
        if item.record_type in {"paper.trade.closed", "paper.trade.unresolved"}
    ]
    if terminals and terminals[0].record_type == "paper.trade.unresolved":
        raise ExitReplayEvidenceError("PAPER_TRADE_UNRESOLVED")
    if len(opens) != 1 or len(terminals) != 1 or lifecycle[0] != opens[0] or lifecycle[-1] != terminals[0]:
        raise ExitReplayEvidenceError("PAPER_LIFECYCLE_INCOMPLETE_OR_AMBIGUOUS")
    try:
        opened = PaperTrade.from_record_envelope(opens[0])
        closed = PaperTrade.from_record_envelope(terminals[0])
    except (PaperRecoveryError, KeyError, ValueError) as exc:
        raise ExitReplayEvidenceError("INVALID_PAPER_TRADE_EVENT") from exc
    if (
        opened.status != TradeStatus.OPEN
        or closed.status != TradeStatus.CLOSED
        or opened.trade_id != closed.trade_id
        or opened.symbol != closed.symbol
        or opened.side != closed.side
        or opened.decision_id != closed.decision_id
        or opened.config_digest != closed.config_digest
        or opened.execution_policy_digest != closed.execution_policy_digest
        or opened.initial_stop_price != closed.initial_stop_price
        or closed.exit_time_ms is None
        or closed.exit_time_ms <= opened.entry_time_ms
        or closed.exit_price is None
        or closed.funding_source is None
        or closed.funding_source_digest is None
    ):
        raise ExitReplayEvidenceError("PAPER_TRADE_IDENTITY_OR_TERMINAL_FIELDS_MISMATCH")

    all_windows = quote_windows_from_records(items, symbol=opened.symbol)
    quote_windows = tuple(
        window for window in all_windows
        if window.window_start_ms < closed.exit_time_ms
        and window.window_end_ms > opened.entry_time_ms
    )
    if not quote_windows:
        raise ExitReplayEvidenceError("QUOTE_WINDOWS_MISSING_FOR_TRADE")

    funding_matches = []
    funding_start_ms = opened.funding_accounted_through_ms or opened.entry_time_ms
    for item in items:
        if item.record_type != "market.funding_history":
            continue
        payload = item.payload
        if (
            payload.get("symbol") == opened.symbol
            and payload.get("source") == closed.funding_source
            and payload.get("source_digest") == closed.funding_source_digest
        ):
            evidence = funding_evidence_from_record(item)
            if (
                evidence.coverage_start_ms <= funding_start_ms
                and evidence.coverage_end_ms >= closed.exit_time_ms
            ):
                funding_matches.append(evidence)
    if len(funding_matches) != 1:
        raise ExitReplayEvidenceError("FUNDING_SOURCE_MISSING_OR_AMBIGUOUS")
    return ExitReplayTradeEvidence(opened, closed, quote_windows, funding_matches[0])
