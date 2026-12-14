"""Mature-outcome projection from verified V6 paper and decision evidence."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from collections.abc import Mapping

from .dataset import DatasetContractError, OutcomeRecord, _digest
from .domain import OutcomeStatus
from .evidence import EvidenceStore, EvidenceSafeHoldError
from .paper import PaperRecoveryError, PaperTrade


class OutcomeProjectionError(RuntimeError):
    """Outcome projection cannot proceed from the available evidence."""


def _record_time_ms(record) -> int:
    delta = record.occurred_at.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000


def _decision_time_ms(value: object) -> int:
    if not isinstance(value, str):
        raise OutcomeProjectionError("decision timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise OutcomeProjectionError("decision timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise OutcomeProjectionError("decision timestamp must include a timezone")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def _record_content(record) -> dict[str, object]:
    return {
        "record_id": record.record_id,
        "record_type": record.record_type,
        "schema_version": record.schema_version,
        "occurred_at": record.occurred_at.isoformat(),
        "payload": record.payload,
        "config_digest": record.config_digest,
    }


class OutcomeProjector:
    """Classifies actual paper trades; rejected decisions never become losing labels."""

    def __init__(
        self,
        evidence_store: EvidenceStore,
        label_rule_version: str = "realized-after-cost-v1",
        archive_dir: str | None = None,
    ) -> None:
        if not isinstance(label_rule_version, str) or not label_rule_version.strip():
            raise ValueError("label_rule_version must be non-empty")
        self._store = evidence_store
        self._label_rule_version = label_rule_version
        self._archive_dir = archive_dir

    def project(self, build_as_of_ms: int) -> tuple[OutcomeRecord, ...]:
        if type(build_as_of_ms) is not int or build_as_of_ms < 0:
            raise ValueError("build_as_of_ms must be a non-negative integer")
        report = self._store.verify_integrity()
        if not report.ok or self._store.safe_hold:
            raise OutcomeProjectionError("evidence store integrity is not verified")

        records = [
            record for record in (
                self._store.iter_records_with_archive(self._archive_dir)
                if self._archive_dir is not None else self._store.iter_records()
            )
            if _record_time_ms(record) <= build_as_of_ms
            and not record.record_type.startswith("outcome.")
            and record.record_type != "dataset.manifest"
        ]
        by_id = {record.record_id: record for record in records}
        decisions = {
            record.payload.get("decision_id"): record
            for record in records if record.record_type == "market.decision"
        }
        snapshots = {
            record.payload.get("snapshot_id"): record
            for record in records if record.record_type == "market.snapshot"
        }
        contexts = {
            record.payload.get("context_id"): record
            for record in records if record.record_type == "market.context"
        }
        funding_records = [
            record for record in records if record.record_type == "market.funding_history"
        ]

        paper_events: dict[str, list] = defaultdict(list)
        for record in records:
            if record.record_type not in {
                "paper.trade.opened", "paper.trade.closed", "paper.trade.unresolved",
                "paper.trade.partially_closed", "paper.trade.stop_amended",
            }:
                continue
            trade_id = record.payload.get("trade_id")
            if not isinstance(trade_id, str) or not trade_id:
                raise OutcomeProjectionError("paper event has no stable trade_id")
            paper_events[trade_id].append(record)

        outcomes: list[OutcomeRecord] = []
        for trade_id in sorted(paper_events):
            # EvidenceStore iteration is append order. Preserve it: sorting equal-time
            # lifecycle events by ID can silently reorder state transitions.
            events = paper_events[trade_id]
            opens = [item for item in events if item.record_type == "paper.trade.opened"]
            terminals = [
                item for item in events
                if item.record_type in {"paper.trade.closed", "paper.trade.unresolved"}
            ]
            seed = opens[0] if opens else events[0]
            decision_id = seed.payload.get("decision_id")
            if not isinstance(decision_id, str) or not decision_id:
                raise OutcomeProjectionError(f"paper lifecycle for {trade_id} has no decision_id")

            if (
                len(opens) != 1 or len(terminals) > 1
                or not events or events[0].record_type != "paper.trade.opened"
                or (terminals and events[-1].record_id != terminals[0].record_id)
            ):
                outcome = self._excluded(
                    trade_id, decision_id, events, (), build_as_of_ms,
                    ("PAPER_LIFECYCLE_CONFLICT",), seed.payload,
                )
                outcomes.append(outcome)
                continue

            try:
                opened = PaperTrade.from_record_envelope(opens[0])
            except PaperRecoveryError:
                outcome = self._excluded(
                    trade_id, decision_id, events, (), build_as_of_ms,
                    ("INVALID_PAPER_OPEN_EVENT",), seed.payload,
                )
                outcomes.append(outcome)
                continue

            linked, link_reasons = self._linked_decision_sources(
                opened, decisions, snapshots, contexts, by_id,
            )
            quote_sources, quote_reasons = self._quote_source_records(
                opened, records, include_exit=False,
            )
            source_records = list(events) + linked + quote_sources
            if link_reasons or quote_reasons:
                outcomes.append(self._excluded(
                    trade_id, opened.decision_id, source_records, (), build_as_of_ms,
                    tuple(sorted(set(link_reasons + quote_reasons))), opens[0].payload,
                ))
                continue

            current = opened
            partial_realized = Decimal("0")
            funding_start_ms = opened.entry_time_ms
            lifecycle_error = None
            previous_event_time = _record_time_ms(opens[0])
            for lifecycle_record in events[1:]:
                event_time_ms = _record_time_ms(lifecycle_record)
                if event_time_ms < previous_event_time:
                    lifecycle_error = "PAPER_EVENT_TIME_REGRESSION"
                    break
                previous_event_time = event_time_ms
                if lifecycle_record.record_type in {"paper.trade.closed", "paper.trade.unresolved"}:
                    break
                try:
                    updated = PaperTrade.from_record_envelope(lifecycle_record)
                except PaperRecoveryError:
                    lifecycle_error = "INVALID_PAPER_LIFECYCLE_EVENT"
                    break
                if not self._same_trade(current, updated):
                    lifecycle_error = "PAPER_LIFECYCLE_IDENTITY_MISMATCH"
                    break
                if lifecycle_record.record_type == "paper.trade.partially_closed":
                    quote_record, quote_reason = self._partial_quote_source(
                        lifecycle_record, current, records,
                    )
                    if quote_reason:
                        lifecycle_error = quote_reason
                        break
                    reason, funding_record, realized = self._verify_partial_close(
                        current, updated, lifecycle_record, funding_records,
                    )
                    if reason:
                        lifecycle_error = reason
                        break
                    assert funding_record is not None and realized is not None
                    source_records.extend((quote_record, funding_record))
                    partial_realized += realized
                    funding_start_ms = updated.funding_accounted_through_ms or updated.entry_time_ms
                    current = updated
                elif lifecycle_record.record_type == "paper.trade.stop_amended":
                    details = lifecycle_record.payload.get("event_details")
                    quote_record, quote_reason = self._stop_amendment_quote_source(
                        lifecycle_record, current, records,
                    )
                    if quote_reason:
                        lifecycle_error = quote_reason
                        break
                    try:
                        quote_bid = Decimal(str(details["quote_bid"]))
                        quote_ask = Decimal(str(details["quote_ask"]))
                    except (KeyError, TypeError, ValueError, ArithmeticError):
                        lifecycle_error = "STOP_AMENDMENT_QUOTE_FIELDS_INVALID"
                        break
                    if not isinstance(details, Mapping) or (
                        lifecycle_record.schema_version != 2
                        or not quote_bid.is_finite() or not quote_ask.is_finite()
                        or quote_bid <= 0 or quote_ask <= quote_bid
                        or int(details.get("quote_time_ms", 0)) <= current.entry_quote_time_ms
                        or updated.status.value != "OPEN"
                        or updated.quantity != current.quantity
                        or updated.entry_fee != current.entry_fee
                        or updated.gross_notional != current.gross_notional
                        or updated.partial_close_count != current.partial_close_count
                        or updated.stop_version != current.stop_version + 1
                        or updated.initial_stop_price != current.initial_stop_price
                        or updated.planned_stop_risk > current.planned_stop_risk
                        or details.get("previous_stop_price") != str(current.stop_price)
                        or details.get("new_stop_price") != str(updated.stop_price)
                        or details.get("stop_version") != updated.stop_version
                        or (updated.side.value == "LONG" and updated.stop_price >= quote_bid)
                        or (updated.side.value == "SHORT" and updated.stop_price <= quote_ask)
                        or (
                            updated.side.value == "LONG"
                            and updated.stop_price <= current.stop_price
                        )
                        or (
                            updated.side.value == "SHORT"
                            and updated.stop_price >= current.stop_price
                        )
                    ):
                        lifecycle_error = "PAPER_STOP_AMENDMENT_TRANSITION_INVALID"
                        break
                    source_records.append(quote_record)
                    current = updated
                else:
                    lifecycle_error = "UNKNOWN_PAPER_LIFECYCLE_EVENT"
                    break

            if lifecycle_error:
                outcomes.append(self._excluded(
                    trade_id, opened.decision_id, source_records, (), build_as_of_ms,
                    (lifecycle_error,), seed.payload,
                ))
                continue

            if not terminals:
                outcomes.append(self._immature(opened, source_records))
                continue

            terminal_record = terminals[0]
            try:
                terminal = PaperTrade.from_record_envelope(terminal_record)
            except PaperRecoveryError:
                outcomes.append(self._excluded(
                    trade_id, opened.decision_id, source_records, (), build_as_of_ms,
                    ("INVALID_PAPER_TERMINAL_EVENT",), terminal_record.payload,
                ))
                continue
            if (
                not self._same_trade(opened, terminal)
                or terminal.quantity != current.quantity
                or terminal.stop_price != current.stop_price
                or terminal.entry_fee != current.entry_fee
                or terminal.gross_notional != current.gross_notional
                or terminal.planned_stop_risk != current.planned_stop_risk
                or terminal.partial_close_count != current.partial_close_count
                or terminal.stop_version != current.stop_version
                or terminal.initial_stop_price != current.initial_stop_price
                or (
                    terminal.status.value == "UNRESOLVED"
                    and terminal.funding_accounted_through_ms != current.funding_accounted_through_ms
                )
            ):
                outcomes.append(self._excluded(
                    trade_id, opened.decision_id, source_records, (), build_as_of_ms,
                    ("PAPER_LIFECYCLE_STATE_MISMATCH",), terminal_record.payload,
                ))
                continue
            if terminal.status.value == "CLOSED":
                terminal_quote_sources, terminal_quote_reasons = self._quote_source_records(
                    terminal, records, include_exit=True,
                )
                source_records.extend(terminal_quote_sources)
                if terminal_quote_reasons:
                    outcomes.append(self._excluded(
                        trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                        tuple(sorted(set(terminal_quote_reasons))), terminal_record.payload,
                    ))
                    continue
            if terminal.status.value == "UNRESOLVED":
                reason = terminal.unresolved_reason or "TRADE_UNRESOLVED"
                outcomes.append(self._excluded(
                    trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                    (reason,), terminal_record.payload,
                ))
                continue
            if terminal.status.value != "CLOSED":
                outcomes.append(self._excluded(
                    trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                    ("INVALID_TERMINAL_TRADE_STATUS",), terminal_record.payload,
                ))
                continue

            funding, funding_reason = self._funding_source(
                terminal, funding_records, funding_start_ms,
            )
            if funding_reason:
                outcomes.append(self._excluded(
                    trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                    (funding_reason,), terminal_record.payload,
                ))
                continue
            assert funding is not None
            source_records.append(funding)
            accounting_reason = self._verify_closed_accounting(terminal, funding, funding_start_ms)
            if accounting_reason:
                outcomes.append(self._excluded(
                    trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                    (accounting_reason,), terminal_record.payload,
                ))
                continue

            source_ids = tuple(sorted({item.record_id for item in source_records}))
            source_digest = _digest([_record_content(by_id[item]) for item in source_ids])
            assert terminal.exit_time_ms is not None
            gross_notional = opened.gross_notional
            planned_risk = opened.planned_stop_risk
            if gross_notional <= 0 or planned_risk <= 0:
                outcomes.append(self._excluded(
                    trade_id, terminal.decision_id, source_records, (), build_as_of_ms,
                    ("INVALID_LABEL_DENOMINATOR",), terminal_record.payload,
                ))
                continue
            net_pnl = partial_realized + (terminal.net_pnl or Decimal("0"))
            if terminal.net_pnl is None:
                raise OutcomeProjectionError("closed paper trade has no final net P&L")
            observed_at = max(_record_time_ms(item) for item in source_records)
            outcomes.append(OutcomeRecord(
                outcome_id=OutcomeRecord.identity(
                    trade_id, OutcomeStatus.MATURE, self._label_rule_version, source_digest
                ),
                trade_id=trade_id,
                decision_id=terminal.decision_id,
                status=OutcomeStatus.MATURE,
                observed_at_ms=observed_at,
                matured_at_ms=terminal.exit_time_ms,
                net_pnl_usdt=net_pnl,
                net_return_fraction=net_pnl / gross_notional,
                net_r_multiple=net_pnl / planned_risk,
                profitable_after_costs=net_pnl > 0,
                source_record_ids=source_ids,
                source_digest=source_digest,
                label_rule_version=self._label_rule_version,
                config_digest=terminal.config_digest,
                entry_gross_notional=gross_notional,
                planned_stop_risk=planned_risk,
                execution_policy_digest=terminal.execution_policy_digest,
            ))

        for outcome in outcomes:
            self._store.append(outcome.to_record_envelope())
        if not self._store.verify_integrity().ok or self._store.safe_hold:
            raise OutcomeProjectionError("evidence integrity failed after outcome projection")
        return tuple(outcomes)

    @staticmethod
    def _partial_quote_source(event_record, trade: PaperTrade, records):
        details = event_record.payload.get("event_details")
        if not isinstance(details, Mapping):
            return None, "PARTIAL_CLOSE_DETAILS_MISSING"
        try:
            quote_time = int(details["exit_quote_time_ms"])
            bid = Decimal(str(details["exit_bid"]))
            ask = Decimal(str(details["exit_ask"]))
            close_quantity = Decimal(str(details["quantity_closed"]))
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return None, "PARTIAL_CLOSE_QUOTE_FIELDS_INVALID"
        matches = []
        for record in records:
            payload = record.payload
            receive_time = _record_time_ms(record)
            if record.record_type == "market.stream_quote":
                if payload.get("symbol") != trade.symbol:
                    continue
                if receive_time > _record_time_ms(event_record):
                    continue
                if quote_time not in (payload.get("event_time_ms"), payload.get("transaction_time_ms")):
                    continue
                candidate = (
                    payload.get("bid_price"), payload.get("bid_quantity"),
                    payload.get("ask_price"), payload.get("ask_quantity"),
                )
            elif record.record_type == "market.snapshot":
                candidate = None
                if receive_time > _record_time_ms(event_record):
                    continue
                for observation in payload.get("observations", []):
                    if not isinstance(observation, Mapping) or observation.get("symbol") != trade.symbol:
                        continue
                    quote = observation.get("quote")
                    if not isinstance(quote, Mapping) or quote.get("time_ms") != quote_time:
                        continue
                    candidate = (
                        quote.get("bid_price"), quote.get("bid_quantity"),
                        quote.get("ask_price"), quote.get("ask_quantity"),
                    )
                    break
                if candidate is None:
                    continue
            else:
                continue
            try:
                if (
                    Decimal(str(candidate[0])) == bid
                    and Decimal(str(candidate[2])) == ask
                    and Decimal(str(candidate[1])) > 0
                    and Decimal(str(candidate[3])) > 0
                    and Decimal(str(candidate[1] if trade.side.value == "LONG" else candidate[3])) >= close_quantity
                ):
                    matches.append((receive_time, record.record_id, record))
            except (TypeError, ValueError, ArithmeticError):
                continue
        if not matches:
            return None, "PARTIAL_CLOSE_QUOTE_SOURCE_MISSING_OR_INSUFFICIENT"
        matches.sort(key=lambda item: (item[0], item[1]))
        return matches[0][2], None

    @staticmethod
    def _stop_amendment_quote_source(event_record, trade: PaperTrade, records):
        details = event_record.payload.get("event_details")
        if not isinstance(details, Mapping):
            return None, "STOP_AMENDMENT_DETAILS_MISSING"
        try:
            quote_time = int(details["quote_time_ms"])
            bid = Decimal(str(details["quote_bid"]))
            bid_quantity = Decimal(str(details["quote_bid_quantity"]))
            ask = Decimal(str(details["quote_ask"]))
            ask_quantity = Decimal(str(details["quote_ask_quantity"]))
            if any(not item.is_finite() or item <= 0 for item in (
                bid, bid_quantity, ask, ask_quantity,
            )) or ask <= bid:
                raise ValueError("invalid quote values")
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return None, "STOP_AMENDMENT_QUOTE_FIELDS_INVALID"
        matches = []
        for record in records:
            payload = record.payload
            receive_time = _record_time_ms(record)
            if receive_time > _record_time_ms(event_record):
                continue
            candidate = None
            if record.record_type == "market.stream_quote":
                if payload.get("symbol") != trade.symbol:
                    continue
                if quote_time not in (payload.get("event_time_ms"), payload.get("transaction_time_ms")):
                    continue
                candidate = (
                    payload.get("bid_price"), payload.get("bid_quantity"),
                    payload.get("ask_price"), payload.get("ask_quantity"),
                )
            elif record.record_type == "market.snapshot":
                for observation in payload.get("observations", []):
                    if not isinstance(observation, Mapping) or observation.get("symbol") != trade.symbol:
                        continue
                    quote = observation.get("quote")
                    if isinstance(quote, Mapping) and quote.get("time_ms") == quote_time:
                        candidate = (
                            quote.get("bid_price"), quote.get("bid_quantity"),
                            quote.get("ask_price"), quote.get("ask_quantity"),
                        )
                        break
            if candidate is None:
                continue
            try:
                if (
                    Decimal(str(candidate[0])) == bid
                    and Decimal(str(candidate[1])) == bid_quantity
                    and Decimal(str(candidate[2])) == ask
                    and Decimal(str(candidate[3])) == ask_quantity
                ):
                    matches.append((receive_time, record.record_id, record))
            except (TypeError, ValueError, ArithmeticError):
                continue
        if not matches:
            return None, "STOP_AMENDMENT_QUOTE_SOURCE_MISSING"
        matches.sort(key=lambda item: (item[0], item[1]))
        return matches[0][2], None

    @staticmethod
    def _verify_partial_close(
        current: PaperTrade, updated: PaperTrade, event_record, funding_records,
    ):
        details = event_record.payload.get("event_details")
        if not isinstance(details, Mapping) or event_record.schema_version != 2:
            return "PARTIAL_CLOSE_EVENT_SCHEMA_OR_DETAILS_INVALID", None, None
        try:
            event_time_ms = _record_time_ms(event_record)
            close_quantity = Decimal(str(details["quantity_closed"]))
            remaining_quantity = Decimal(str(details["quantity_remaining"]))
            exit_price = Decimal(str(details["exit_price"]))
            bid = Decimal(str(details["exit_bid"]))
            ask = Decimal(str(details["exit_ask"]))
            quote_time_ms = int(details["exit_quote_time_ms"])
            entry_fee_allocated = Decimal(str(details["entry_fee_allocated"]))
            exit_fee = Decimal(str(details["exit_fee"]))
            gross_pnl = Decimal(str(details["gross_pnl"]))
            funding_cost = Decimal(str(details["funding_cost"]))
            realized = Decimal(str(details["realized_net_pnl"]))
            decimals = (
                close_quantity, remaining_quantity, exit_price, bid, ask,
                entry_fee_allocated, exit_fee, gross_pnl, funding_cost, realized,
            )
            if any(not value.is_finite() for value in decimals):
                raise ValueError("non-finite partial close accounting")
            funding_source = details["funding_coverage_source"]
            funding_digest = details["funding_source_digest"]
            if not isinstance(funding_source, str) or not funding_source:
                raise ValueError("funding source missing")
            if not isinstance(funding_digest, str) or not funding_digest:
                raise ValueError("funding digest missing")
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return "PARTIAL_CLOSE_ACCOUNTING_FIELDS_INVALID", None, None

        funding_start = current.funding_accounted_through_ms or current.entry_time_ms
        matches = [
            record for record in funding_records
            if record.payload.get("symbol") == current.symbol
            and record.payload.get("source") == funding_source
            and record.payload.get("source_digest") == funding_digest
            and record.payload.get("coverage_start_ms", event_time_ms + 1) <= funding_start
            and record.payload.get("coverage_end_ms", -1) >= event_time_ms
        ]
        if len(matches) != 1:
            return "PARTIAL_CLOSE_FUNDING_SOURCE_MISSING_OR_AMBIGUOUS", None, None
        funding_record = matches[0]
        funding_payload = funding_record.payload
        try:
            funding_events = funding_payload.get("events", [])
            times = [int(item["funding_time_ms"]) for item in funding_events]
            if times != sorted(set(times)):
                return "PARTIAL_CLOSE_FUNDING_EVENTS_NOT_ORDERED", None, None
            sign = Decimal("1") if current.side.value == "LONG" else Decimal("-1")
            expected_funding = Decimal("0")
            for item in funding_events:
                when = int(item["funding_time_ms"])
                if funding_start < when <= event_time_ms:
                    mark = Decimal(str(item["mark_price"]))
                    rate = Decimal(str(item["funding_rate"]))
                    if not mark.is_finite() or not rate.is_finite() or mark <= 0:
                        return "PARTIAL_CLOSE_FUNDING_EVENT_INVALID", None, None
                    expected_funding += current.quantity * mark * rate * sign
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return "PARTIAL_CLOSE_FUNDING_EVENT_INVALID", None, None

        if (
            event_time_ms <= current.entry_time_ms
            or quote_time_ms > event_time_ms
            or bid <= 0 or ask <= bid
            or close_quantity <= 0 or close_quantity >= current.quantity
            or close_quantity % current.market_quantity_step_size != 0
            or remaining_quantity != current.quantity - close_quantity
            or updated.quantity != remaining_quantity
            or updated.status.value != "OPEN"
            or updated.partial_close_count != current.partial_close_count + 1
            or updated.partial_close_count != 1
            or updated.stop_version != current.stop_version
            or updated.stop_price != current.stop_price
            or updated.initial_stop_price != current.initial_stop_price
            or updated.entry_fee + entry_fee_allocated != current.entry_fee
            or entry_fee_allocated != current.entry_fee * close_quantity / current.quantity
            or updated.gross_notional != updated.entry_price * remaining_quantity
            or updated.funding_accounted_through_ms != event_time_ms
            or funding_cost != expected_funding
        ):
            return "PARTIAL_CLOSE_POSITION_TRANSITION_INVALID", None, None

        if current.side.value == "LONG":
            expected_exit = (
                bid * (Decimal("1") - current.adverse_slippage_fraction)
                / current.price_tick_size
            ).to_integral_value(rounding=ROUND_DOWN) * current.price_tick_size
            expected_gross = (expected_exit - current.entry_price) * close_quantity
        else:
            expected_exit = (
                ask * (Decimal("1") + current.adverse_slippage_fraction)
                / current.price_tick_size
            ).to_integral_value(rounding=ROUND_UP) * current.price_tick_size
            expected_gross = (current.entry_price - expected_exit) * close_quantity
        expected_exit_fee = expected_exit * close_quantity * current.taker_fee_fraction
        expected_net = expected_gross - entry_fee_allocated - expected_exit_fee - expected_funding
        if (
            exit_price != expected_exit
            or gross_pnl != expected_gross
            or exit_fee != expected_exit_fee
            or realized != expected_net
        ):
            return "PARTIAL_CLOSE_ACCOUNTING_RECONCILIATION_FAILED", None, None

        stop_exit = (
            (updated.stop_price * (Decimal("1") - updated.adverse_slippage_fraction)
             / updated.price_tick_size).to_integral_value(rounding=ROUND_DOWN)
            * updated.price_tick_size
            if updated.side.value == "LONG" else
            (updated.stop_price * (Decimal("1") + updated.adverse_slippage_fraction)
             / updated.price_tick_size).to_integral_value(rounding=ROUND_UP)
            * updated.price_tick_size
        )
        risk_per_unit = (
            updated.entry_price - stop_exit
            + updated.entry_price * updated.taker_fee_fraction
            + stop_exit * updated.taker_fee_fraction
            if updated.side.value == "LONG" else
            stop_exit - updated.entry_price
            + updated.entry_price * updated.taker_fee_fraction
            + stop_exit * updated.taker_fee_fraction
        )
        if updated.planned_stop_risk != max(Decimal("0"), risk_per_unit) * remaining_quantity:
            return "PARTIAL_CLOSE_REMAINING_RISK_INVALID", None, None
        return None, funding_record, realized

    @staticmethod
    def _quote_source_records(trade: PaperTrade, records, *, include_exit: bool):
        requirements = [
            (
                "entry", trade.entry_quote_time_ms, trade.entry_bid, trade.entry_bid_quantity,
                trade.entry_ask, trade.entry_ask_quantity, trade.entry_time_ms,
            )
        ]
        if include_exit:
            requirements.append((
                "exit", trade.exit_quote_time_ms, trade.exit_bid, trade.exit_bid_quantity,
                trade.exit_ask, trade.exit_ask_quantity, trade.exit_time_ms,
            ))
        selected = []
        reasons = []
        for label, quote_time, bid, bid_qty, ask, ask_qty, fill_time in requirements:
            if any(value is None for value in (quote_time, bid, bid_qty, ask, ask_qty, fill_time)):
                reasons.append(f"{label.upper()}_QUOTE_FIELDS_INCOMPLETE")
                continue
            matches = []
            for record in records:
                payload = record.payload
                if record.record_type == "market.stream_quote":
                    if payload.get("symbol") != trade.symbol:
                        continue
                    event_times = (payload.get("event_time_ms"), payload.get("transaction_time_ms"))
                    receive_time = payload.get("receive_time_ms", _record_time_ms(record))
                    if receive_time > fill_time or quote_time not in event_times:
                        continue
                    candidate = (
                        payload.get("bid_price"), payload.get("bid_quantity"),
                        payload.get("ask_price"), payload.get("ask_quantity"),
                    )
                elif record.record_type == "market.snapshot":
                    candidate = None
                    receive_time = _record_time_ms(record)
                    if receive_time > fill_time:
                        continue
                    for observation in payload.get("observations", []):
                        if not isinstance(observation, Mapping) or observation.get("symbol") != trade.symbol:
                            continue
                        quote = observation.get("quote")
                        if not isinstance(quote, Mapping) or quote.get("time_ms") != quote_time:
                            continue
                        candidate = (
                            quote.get("bid_price"), quote.get("bid_quantity"),
                            quote.get("ask_price"), quote.get("ask_quantity"),
                        )
                        break
                    if candidate is None:
                        continue
                else:
                    continue
                try:
                    matches_quote = (
                        Decimal(candidate[0]) == bid
                        and Decimal(candidate[1]) == bid_qty
                        and Decimal(candidate[2]) == ask
                        and Decimal(candidate[3]) == ask_qty
                    )
                except Exception:
                    matches_quote = False
                if matches_quote:
                    matches.append((receive_time, record.record_id, record))
            if not matches:
                reasons.append(f"{label.upper()}_QUOTE_SOURCE_MISSING")
                continue
            matches.sort(key=lambda item: (item[0], item[1]))
            selected.append(matches[0][2])
        return selected, reasons

    def _linked_decision_sources(self, trade, decisions, snapshots, contexts, by_id):
        linked = []
        reasons = []
        decision = decisions.get(trade.decision_id)
        snapshot = snapshots.get(trade.scan_id)
        context = contexts.get(trade.context_id)
        for record, reason in (
            (decision, "DECISION_SOURCE_MISSING"),
            (snapshot, "MARKET_SNAPSHOT_MISSING"),
            (context, "MARKET_CONTEXT_MISSING"),
        ):
            if record is None:
                reasons.append(reason)
            else:
                linked.append(record)
        if reasons:
            return linked, reasons

        decision_payload = decision.payload
        snapshot_payload = snapshot.payload
        context_payload = context.payload
        try:
            decision_time = _decision_time_ms(decision_payload.get("decision_time"))
        except OutcomeProjectionError:
            return linked, ["INVALID_DECISION_TIME"]
        if (
            decision_payload.get("status") != "SELECTED"
            or decision_payload.get("scan_id") != trade.scan_id
            or decision_payload.get("context_id") != trade.context_id
            or decision_payload.get("symbol") != trade.symbol
            or decision_payload.get("side") != trade.side.value
            or decision_payload.get("source_digest") != trade.decision_source_digest
        ):
            reasons.append("DECISION_TRADE_LINK_MISMATCH")
        if (
            snapshot_payload.get("snapshot_id") != trade.scan_id
            or snapshot_payload.get("coverage", {}).get("status") != "COMPLETE"
            or snapshot_payload.get("exchange_time_ms") is None
            or snapshot_payload.get("exchange_time_ms") > decision_time
            or _record_time_ms(snapshot) > decision_time
            or decision_payload.get("exchange_time_ms") != snapshot_payload.get("exchange_time_ms")
            or not any(
                isinstance(item, Mapping) and item.get("symbol") == trade.symbol
                for item in snapshot_payload.get("eligible_symbols", [])
            )
        ):
            reasons.append("MARKET_SNAPSHOT_NOT_POINT_IN_TIME_COMPLETE")
        if any(
            source.config_digest != trade.config_digest
            for source in (decision, snapshot, context)
        ):
            reasons.append("SOURCE_CONFIG_DIGEST_MISMATCH")
        if (
            context_payload.get("context_id") != trade.context_id
            or context_payload.get("source_snapshot_id") != trade.scan_id
            or context_payload.get("quality") != "COMPLETE"
            or _record_time_ms(context) > decision_time
            or context_payload.get("btc_regime") != decision_payload.get("btc_regime")
            or context_payload.get("broad_market_regime") != decision_payload.get("broad_market_regime")
        ):
            reasons.append("MARKET_CONTEXT_LINK_MISMATCH")
        observation = next(
            (
                item for item in snapshot_payload.get("observations", [])
                if isinstance(item, Mapping) and item.get("symbol") == trade.symbol
            ),
            None,
        )
        if (
            observation is None or observation.get("status") != "COMPLETE"
            or not isinstance(observation.get("ticker"), Mapping)
            or not isinstance(observation.get("quote"), Mapping)
            or observation["quote"].get("time_ms", decision_time + 1) > decision_time
            or observation["ticker"].get("close_time_ms", decision_time + 1) > decision_time
        ):
            reasons.append("DECISION_MARKET_OBSERVATION_INVALID")

        structure_id = decision_payload.get("structure_evidence_id")
        decision_source_ids = decision_payload.get("source_record_ids", ())
        if not isinstance(decision_source_ids, (list, tuple)):
            reasons.append("DECISION_SOURCE_LINEAGE_INVALID")
            decision_source_ids = ()
        if structure_id is None:
            if decision_source_ids:
                reasons.append("DECISION_SOURCE_LINEAGE_INVALID")
        else:
            if (
                not isinstance(decision_source_ids, (list, tuple))
                or any(not isinstance(item, str) or not item for item in decision_source_ids)
                or tuple(decision_source_ids) != tuple(sorted(set(decision_source_ids)))
            ):
                reasons.append("DECISION_SOURCE_LINEAGE_INVALID")
            else:
                structure_record = by_id.get(structure_id)
                snapshot_id = snapshot.record_id
                context_id = context.record_id
                if structure_record is None or structure_record.record_type != "market.structure":
                    reasons.append("STRUCTURE_EVIDENCE_RECORD_MISSING")
                else:
                    structure_payload = structure_record.payload
                    candle_ids = structure_payload.get("source_record_ids", ())
                    if (
                        not isinstance(candle_ids, (list, tuple))
                        or any(not isinstance(item, str) or not item for item in candle_ids)
                        or tuple(candle_ids) != tuple(sorted(set(candle_ids)))
                    ):
                        reasons.append("STRUCTURE_CANDLE_LINEAGE_INVALID")
                        candle_ids = ()
                    expected_ids = sorted({snapshot_id, context_id, structure_id, *candle_ids})
                    if tuple(decision_source_ids) != tuple(expected_ids):
                        reasons.append("DECISION_SOURCE_LINEAGE_MISMATCH")
                    candle_records = []
                    interval_digests = {}
                    for candle_id in candle_ids:
                        candle_record = by_id.get(candle_id)
                        if candle_record is None or candle_record.record_type != "market.candles":
                            reasons.append("STRUCTURE_CANDLE_SOURCE_MISSING")
                            continue
                        candle_payload = candle_record.payload
                        interval = candle_payload.get("interval")
                        if (
                            candle_payload.get("symbol") != trade.symbol
                            or candle_payload.get("status") != "COMPLETE"
                            or candle_payload.get("as_of_ms", decision_time + 1) > snapshot_payload.get("exchange_time_ms", -1)
                            or _record_time_ms(candle_record) > decision_time
                            or not isinstance(interval, str)
                            or interval in interval_digests
                            or not isinstance(candle_payload.get("source_digest"), str)
                        ):
                            reasons.append("STRUCTURE_CANDLE_NOT_POINT_IN_TIME_COMPLETE")
                            continue
                        candles = candle_payload.get("candles", [])
                        if not isinstance(candles, (list, tuple)) or any(
                            not isinstance(item, Mapping)
                            or item.get("close_time_ms", decision_time + 1) >= candle_payload.get("as_of_ms", -1)
                            or item.get("close_time_ms", decision_time + 1) >= decision_time
                            for item in candles
                        ):
                            reasons.append("STRUCTURE_CANDLE_FINALITY_INVALID")
                            continue
                        interval_digests[interval] = candle_payload["source_digest"]
                        candle_records.append(candle_record)
                    if structure_record not in linked:
                        linked.append(structure_record)
                    linked.extend(item for item in candle_records if item not in linked)
                    if (
                        structure_payload.get("symbol") != trade.symbol
                        or structure_payload.get("status") != "COMPLETE"
                        or structure_payload.get("decision_time_ms") != decision_time
                        or structure_payload.get("as_of_ms", decision_time + 1) > snapshot_payload.get("exchange_time_ms", -1)
                        or structure_payload.get("received_at_ms", decision_time + 1) > decision_time
                        or _record_time_ms(structure_record) > decision_time
                    ):
                        reasons.append("STRUCTURE_EVIDENCE_NOT_POINT_IN_TIME_COMPLETE")
                    expected_structure_digest = _digest({
                        "symbol": trade.symbol,
                        "decision_time_ms": structure_payload.get("decision_time_ms"),
                        "policy_version": structure_payload.get("policy_version"),
                        "snapshot_digests": dict(sorted(interval_digests.items())),
                        "source_record_ids": candle_ids,
                        "features": structure_payload.get("features"),
                        "long_score": structure_payload.get("long_score"),
                        "short_score": structure_payload.get("short_score"),
                    })
                    if expected_structure_digest != structure_payload.get("source_digest"):
                        reasons.append("STRUCTURE_EVIDENCE_DIGEST_MISMATCH")
                    expected_decision_digest = _digest({
                        "snapshot_source_digest": snapshot_payload.get("source_digest"),
                        "context_source_digest": context_payload.get("source_digest"),
                        "structure_source_digest": structure_payload.get("source_digest"),
                        "source_record_ids": decision_source_ids,
                        "decision_policy_version": decision_payload.get("policy_version"),
                    })
                    if expected_decision_digest != decision_payload.get("source_digest"):
                        reasons.append("DECISION_SOURCE_DIGEST_MISMATCH")
            if any(
                source_id not in by_id or by_id[source_id].config_digest != trade.config_digest
                for source_id in decision_source_ids if isinstance(source_id, str)
            ):
                reasons.append("SOURCE_CONFIG_DIGEST_MISMATCH")
        if trade.entry_time_ms < decision_time:
            reasons.append("PAPER_ENTRY_PRECEDES_DECISION")
        return linked, reasons

    @staticmethod
    def _same_trade(opened: PaperTrade, updated: PaperTrade) -> bool:
        # These fields define the immutable entry identity. Quantity, current
        # stop, remaining fees/notional/risk are intentionally mutable.
        return all((
            opened.trade_id == updated.trade_id,
            opened.decision_id == updated.decision_id,
            opened.scan_id == updated.scan_id,
            opened.context_id == updated.context_id,
            opened.symbol == updated.symbol,
            opened.side == updated.side,
            opened.entry_bid == updated.entry_bid,
            opened.entry_ask == updated.entry_ask,
            opened.entry_bid_quantity == updated.entry_bid_quantity,
            opened.entry_ask_quantity == updated.entry_ask_quantity,
            opened.entry_price == updated.entry_price,
            opened.initial_stop_price == updated.initial_stop_price,
            opened.price_tick_size == updated.price_tick_size,
            opened.market_quantity_step_size == updated.market_quantity_step_size,
            opened.market_minimum_quantity == updated.market_minimum_quantity,
            opened.taker_fee_fraction == updated.taker_fee_fraction,
            opened.adverse_slippage_fraction == updated.adverse_slippage_fraction,
            opened.entry_time_ms == updated.entry_time_ms,
            opened.entry_quote_time_ms == updated.entry_quote_time_ms,
            opened.execution_policy_digest == updated.execution_policy_digest,
            opened.config_digest == updated.config_digest,
        ))

    def _funding_source(self, trade: PaperTrade, records, funding_start_ms: int | None = None):
        if not trade.funding_source_digest:
            return None, "FUNDING_SOURCE_DIGEST_MISSING"
        funding_start = funding_start_ms if funding_start_ms is not None else trade.entry_time_ms
        matches = [
            record for record in records
            if record.payload.get("symbol") == trade.symbol
            and record.payload.get("source_digest") == trade.funding_source_digest
            and record.payload.get("source") == trade.funding_source
            and record.payload.get("coverage_start_ms", funding_start + 1) <= funding_start
            and record.payload.get("coverage_end_ms", -1) >= (trade.exit_time_ms or 0)
        ]
        if len(matches) != 1:
            return None, "FUNDING_EVIDENCE_MISSING_OR_AMBIGUOUS"
        return matches[0], None

    @staticmethod
    def _verify_closed_accounting(
        trade: PaperTrade, funding_record, funding_start_ms: int | None = None,
    ) -> str | None:
        if any(value is None for value in (
            trade.exit_price, trade.exit_time_ms, trade.exit_fee, trade.gross_pnl,
            trade.funding_cost, trade.net_pnl, trade.exit_bid, trade.exit_ask,
            trade.exit_bid_quantity, trade.exit_ask_quantity, trade.initial_stop_price,
        )):
            return "CLOSED_TRADE_ACCOUNTING_INCOMPLETE"
        payload = funding_record.payload
        funding_start = funding_start_ms if funding_start_ms is not None else trade.entry_time_ms
        if (
            payload.get("coverage_start_ms", funding_start + 1) > funding_start
            or payload.get("coverage_end_ms", -1) < trade.exit_time_ms
        ):
            return "FUNDING_COVERAGE_INCOMPLETE"
        if (
            trade.exit_time_ms <= trade.entry_time_ms
            or trade.entry_quote_time_ms > trade.entry_time_ms
            or trade.exit_quote_time_ms > trade.exit_time_ms
            or trade.quantity <= 0 or trade.entry_price <= 0 or trade.exit_price <= 0
            or trade.stop_price <= 0 or trade.initial_stop_price <= 0
            or trade.taker_fee_fraction < 0 or trade.adverse_slippage_fraction < 0
            or trade.entry_bid <= 0 or trade.entry_ask <= trade.entry_bid
            or trade.exit_bid <= 0 or trade.exit_ask <= trade.exit_bid
            or trade.entry_bid_quantity < trade.quantity
            or trade.entry_ask_quantity < trade.quantity
            or trade.exit_bid_quantity < trade.quantity
            or trade.exit_ask_quantity < trade.quantity
        ):
            return "PAPER_EXECUTION_QUOTE_INVALID"
        if trade.side.value == "LONG":
            conservative_fills = (
                trade.entry_price >= trade.entry_ask
                and trade.exit_price <= trade.exit_bid
                and trade.initial_stop_price < trade.entry_price
            )
        else:
            conservative_fills = (
                trade.entry_price <= trade.entry_bid
                and trade.exit_price >= trade.exit_ask
                and trade.initial_stop_price > trade.entry_price
            )
        if not conservative_fills:
            return "PAPER_EXECUTION_FILL_NOT_CONSERVATIVE"
        if trade.side.value == "LONG":
            stop_exit_estimate = (
                (trade.stop_price * (Decimal("1") - trade.adverse_slippage_fraction)
                 / trade.price_tick_size).to_integral_value(rounding=ROUND_DOWN)
                * trade.price_tick_size
            )
            risk_per_unit = (
                trade.entry_price - stop_exit_estimate
                + trade.entry_price * trade.taker_fee_fraction
                + stop_exit_estimate * trade.taker_fee_fraction
            )
        else:
            stop_exit_estimate = (
                (trade.stop_price * (Decimal("1") + trade.adverse_slippage_fraction)
                 / trade.price_tick_size).to_integral_value(rounding=ROUND_UP)
                * trade.price_tick_size
            )
            risk_per_unit = (
                stop_exit_estimate - trade.entry_price
                + trade.entry_price * trade.taker_fee_fraction
                + stop_exit_estimate * trade.taker_fee_fraction
            )
        if trade.planned_stop_risk != max(Decimal("0"), risk_per_unit) * trade.quantity:
            return "PAPER_PLANNED_RISK_RECONCILIATION_FAILED"
        funding_cost = Decimal("0")
        sign = Decimal("1") if trade.side.value == "LONG" else Decimal("-1")
        try:
            funding_times = [int(item["funding_time_ms"]) for item in payload.get("events", [])]
            if funding_times != sorted(set(funding_times)):
                return "FUNDING_EVENTS_NOT_UNIQUE_AND_ORDERED"
            for item in payload.get("events", []):
                funding_time = int(item["funding_time_ms"])
                if funding_start < funding_time <= trade.exit_time_ms:
                    funding_cost += (
                        trade.quantity * Decimal(item["mark_price"])
                        * Decimal(item["funding_rate"]) * sign
                    )
            expected_gross = (
                (trade.exit_price - trade.entry_price) * trade.quantity
                if trade.side.value == "LONG"
                else (trade.entry_price - trade.exit_price) * trade.quantity
            )
            expected_entry_fee = trade.entry_price * trade.quantity * trade.taker_fee_fraction
            expected_exit_fee = trade.exit_price * trade.quantity * trade.taker_fee_fraction
            expected_net = expected_gross - expected_entry_fee - expected_exit_fee - funding_cost
            expected_notional = trade.entry_price * trade.quantity
        except Exception:
            return "FUNDING_OR_PAPER_ACCOUNTING_INVALID"
        if (
            trade.funding_cost != funding_cost
            or trade.gross_pnl != expected_gross
            or trade.entry_fee != expected_entry_fee
            or trade.exit_fee != expected_exit_fee
            or trade.net_pnl != expected_net
            or trade.gross_notional != expected_notional
        ):
            return "PAPER_ACCOUNTING_RECONCILIATION_FAILED"
        return None

    def _immature(self, trade: PaperTrade, source_records) -> OutcomeRecord:
        source_ids = tuple(sorted({item.record_id for item in source_records}))
        source_digest = _digest([_record_content(item) for item in sorted(source_records, key=lambda x: x.record_id)])
        observed_at = max(_record_time_ms(item) for item in source_records)
        return OutcomeRecord(
            outcome_id=OutcomeRecord.identity(
                trade.trade_id, OutcomeStatus.IMMATURE, self._label_rule_version, source_digest
            ),
            trade_id=trade.trade_id,
            decision_id=trade.decision_id,
            status=OutcomeStatus.IMMATURE,
            observed_at_ms=observed_at,
            matured_at_ms=None,
            net_pnl_usdt=None,
            net_return_fraction=None,
            net_r_multiple=None,
            profitable_after_costs=None,
            source_record_ids=source_ids,
            source_digest=source_digest,
            label_rule_version=self._label_rule_version,
            reason_codes=("TRADE_STILL_OPEN",),
            config_digest=trade.config_digest,
            entry_gross_notional=trade.gross_notional,
            planned_stop_risk=trade.planned_stop_risk,
            execution_policy_digest=trade.execution_policy_digest,
        )

    def _excluded(self, trade_id, decision_id, event_records, linked_records, build_as_of_ms, reasons, payload):
        source_records = list(event_records) + list(linked_records)
        source_ids = tuple(sorted({item.record_id for item in source_records}))
        if not source_ids:
            raise OutcomeProjectionError(f"excluded trade {trade_id} has no source record")
        source_digest = _digest([
            _record_content(item) for item in sorted(source_records, key=lambda x: x.record_id)
        ])
        observed_at = max(_record_time_ms(item) for item in source_records)
        config_digest = payload.get("config_digest")
        if config_digest is None:
            config_digest = next((item.config_digest for item in source_records if item.config_digest), None)
        execution_digest = payload.get("execution_policy_digest")
        notional = payload.get("gross_notional")
        risk = payload.get("planned_stop_risk")
        try:
            notional = Decimal(notional) if notional is not None else None
            risk = Decimal(risk) if risk is not None else None
        except Exception:
            notional = risk = None
        return OutcomeRecord(
            outcome_id=OutcomeRecord.identity(
                trade_id, OutcomeStatus.EXCLUDED, self._label_rule_version, source_digest
            ),
            trade_id=trade_id,
            decision_id=decision_id,
            status=OutcomeStatus.EXCLUDED,
            observed_at_ms=observed_at,
            matured_at_ms=None,
            net_pnl_usdt=None,
            net_return_fraction=None,
            net_r_multiple=None,
            profitable_after_costs=None,
            source_record_ids=source_ids,
            source_digest=source_digest,
            label_rule_version=self._label_rule_version,
            reason_codes=tuple(sorted(set(reasons))),
            config_digest=config_digest,
            entry_gross_notional=notional,
            planned_stop_risk=risk,
            execution_policy_digest=execution_digest,
        )
