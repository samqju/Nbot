"""Indexed batch reconstruction of closed paper-trade evidence from one ledger scan."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .domain import RecordEnvelope, TradeStatus
from .exit_replay import (
    ExitReplayEvidenceError,
    ExitReplayTradeEvidence,
    funding_evidence_from_record,
    quote_windows_from_records,
)
from .paper import PaperRecoveryError, PaperTrade, FundingEvidence
from .quote_replay import QuoteWindow


@dataclass(frozen=True, slots=True)
class ExitReplayEvidenceBatch:
    trade_ids: tuple[str, ...]
    evidence_items: tuple[ExitReplayTradeEvidence, ...]
    excluded_reasons: dict[str, int]


def build_trade_replay_evidence_batch(
    records: Iterable[RecordEnvelope],
) -> ExitReplayEvidenceBatch:
    """Index lifecycle, quote, and funding records once for all paper trades.

    Quote windows are parsed once per symbol and funding records once per exact
    source identity. Bad symbol-specific evidence excludes that symbol's trades;
    lifecycle failures are counted per trade instead of aborting the batch.
    """
    items = tuple(records)
    lifecycle_types = {
        "paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved",
        "paper.trade.partially_closed", "paper.trade.stop_amended",
    }
    lifecycle_by_trade: dict[str, list[RecordEnvelope]] = defaultdict(list)
    quote_records_by_symbol: dict[str, list[RecordEnvelope]] = defaultdict(list)
    funding_records_by_identity: dict[tuple[str, str, str], list[RecordEnvelope]] = defaultdict(list)
    global_quote_error: str | None = None

    for item in items:
        payload = item.payload
        if item.record_type in lifecycle_types and isinstance(payload, Mapping):
            trade_id = payload.get("trade_id")
            if isinstance(trade_id, str) and trade_id.strip():
                lifecycle_by_trade[trade_id].append(item)
        elif item.record_type == "market.stream_quote_window":
            if item.schema_version != 1 or not isinstance(payload, Mapping):
                global_quote_error = "unsupported quote-window evidence schema"
                continue
            raw_windows = payload.get("windows")
            if not isinstance(raw_windows, (list, tuple)):
                global_quote_error = "quote-window batch has no windows array"
                continue
            symbols: set[str] = set()
            for raw in raw_windows:
                if not isinstance(raw, Mapping):
                    global_quote_error = "quote-window item must be an object"
                    continue
                symbol = raw.get("symbol")
                if not isinstance(symbol, str) or not symbol.strip():
                    global_quote_error = "quote-window symbol is missing"
                    continue
                symbols.add(symbol)
            for symbol in symbols:
                quote_records_by_symbol[symbol].append(item)
        elif item.record_type == "market.funding_history" and isinstance(payload, Mapping):
            symbol, source, digest = (
                payload.get("symbol"), payload.get("source"), payload.get("source_digest"),
            )
            if all(isinstance(value, str) and value.strip() for value in (symbol, source, digest)):
                funding_records_by_identity[(symbol, source, digest)].append(item)

    quote_windows_by_symbol: dict[str, tuple[QuoteWindow, ...]] = {}
    quote_errors_by_symbol: dict[str, str] = {}
    for symbol, quote_records in quote_records_by_symbol.items():
        try:
            quote_windows_by_symbol[symbol] = quote_windows_from_records(
                quote_records, symbol=symbol,
            )
        except ExitReplayEvidenceError as exc:
            quote_errors_by_symbol[symbol] = str(exc)

    funding_by_identity: dict[tuple[str, str, str], list[FundingEvidence]] = defaultdict(list)
    funding_errors_by_identity: dict[tuple[str, str, str], str] = {}
    for identity, funding_records in funding_records_by_identity.items():
        for record in funding_records:
            try:
                funding_by_identity[identity].append(funding_evidence_from_record(record))
            except ExitReplayEvidenceError as exc:
                funding_errors_by_identity[identity] = str(exc)

    evidence_items: list[ExitReplayTradeEvidence] = []
    excluded: dict[str, int] = defaultdict(int)
    trade_ids = tuple(sorted(lifecycle_by_trade))
    for trade_id in trade_ids:
        lifecycle = lifecycle_by_trade[trade_id]
        try:
            if any(item.record_type in {
                "paper.trade.partially_closed", "paper.trade.stop_amended",
            } for item in lifecycle):
                raise ExitReplayEvidenceError("UNSUPPORTED_INTERMEDIATE_LIFECYCLE")
            opens = [item for item in lifecycle if item.record_type == "paper.trade.opened"]
            terminals = [
                item for item in lifecycle
                if item.record_type in {"paper.trade.closed", "paper.trade.unresolved"}
            ]
            if terminals and terminals[0].record_type == "paper.trade.unresolved":
                raise ExitReplayEvidenceError("PAPER_TRADE_UNRESOLVED")
            if (
                len(opens) != 1 or len(terminals) != 1
                or lifecycle[0] != opens[0] or lifecycle[-1] != terminals[0]
            ):
                raise ExitReplayEvidenceError("PAPER_LIFECYCLE_INCOMPLETE_OR_AMBIGUOUS")
            try:
                opened = PaperTrade.from_record_envelope(opens[0])
                closed = PaperTrade.from_record_envelope(terminals[0])
            except (PaperRecoveryError, KeyError, TypeError, ValueError) as exc:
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

            if global_quote_error is not None:
                raise ExitReplayEvidenceError(global_quote_error)
            if opened.symbol in quote_errors_by_symbol:
                raise ExitReplayEvidenceError(quote_errors_by_symbol[opened.symbol])
            all_windows = quote_windows_by_symbol.get(opened.symbol, ())
            trade_windows = tuple(
                window for window in all_windows
                if window.window_start_ms < closed.exit_time_ms
                and window.window_end_ms > opened.entry_time_ms
            )
            if not trade_windows:
                raise ExitReplayEvidenceError("QUOTE_WINDOWS_MISSING_FOR_TRADE")

            funding_identity = (
                opened.symbol, closed.funding_source, closed.funding_source_digest,
            )
            if funding_identity in funding_errors_by_identity:
                raise ExitReplayEvidenceError(funding_errors_by_identity[funding_identity])
            funding_start_ms = opened.funding_accounted_through_ms or opened.entry_time_ms
            funding_matches = [
                evidence for evidence in funding_by_identity.get(funding_identity, ())
                if (
                    evidence.coverage_start_ms <= funding_start_ms
                    and evidence.coverage_end_ms >= closed.exit_time_ms
                )
            ]
            if len(funding_matches) != 1:
                raise ExitReplayEvidenceError("FUNDING_SOURCE_MISSING_OR_AMBIGUOUS")
            evidence_items.append(ExitReplayTradeEvidence(
                opened, closed, trade_windows, funding_matches[0],
            ))
        except ExitReplayEvidenceError as exc:
            excluded[str(exc)] += 1

    evidence_items.sort(key=lambda item: (item.opened.entry_time_ms, item.opened.trade_id))
    return ExitReplayEvidenceBatch(
        trade_ids=trade_ids,
        evidence_items=tuple(evidence_items),
        excluded_reasons=dict(sorted(excluded.items())),
    )
