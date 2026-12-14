"""Offline candidate-vs-initial-stop replay over complete WSS quote windows.

Research-only: no paper-book mutation, order execution, or runtime integration.
The evaluator is intentionally strict: only minute-aligned, fully covered trades
without intermediate lifecycle events are accepted by the evidence adapter.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN, ROUND_UP

from .exit_policy import ExitAction, ExitPolicyParameters
from .exit_replay import ExitReplayTradeEvidence
from .paper import FundingEvent, PaperTrade
from .quote_replay import QuoteWindow


D0 = Decimal("0")
D1 = Decimal("1")


class ExitSimulationError(ValueError):
    """A trade cannot be simulated without unsupported assumptions."""


@dataclass(frozen=True, slots=True)
class SimulatedOutcome:
    trade_id: str
    exit_time_ms: int
    exit_reason: str
    exit_reference_price: Decimal
    exit_execution_price: Decimal
    remaining_quantity: Decimal
    partial_close_count: int
    gross_pnl: Decimal
    entry_fees: Decimal
    exit_fees: Decimal
    funding_cost: Decimal
    net_pnl: Decimal
    net_r: Decimal


@dataclass(frozen=True, slots=True)
class CandidateComparison:
    trade_id: str
    baseline: SimulatedOutcome
    candidate: SimulatedOutcome
    improvement_usdt: Decimal
    improvement_r: Decimal


def _round_tick(value: Decimal, tick: Decimal, rounding: str) -> Decimal:
    return (value / tick).to_integral_value(rounding=rounding) * tick


def _funding_due(
    events: tuple[FundingEvent, ...],
    *,
    after_ms: int,
    through_ms: int,
    quantity: Decimal,
    side_sign: Decimal,
) -> Decimal:
    """Conservative funding: debit positive costs, never assume funding credits."""
    total = D0
    for event in events:
        if after_ms < event.funding_time_ms <= through_ms:
            raw_cost = quantity * event.mark_price * event.funding_rate * side_sign
            total += max(raw_cost, D0)
    return total


def _execution_price(
    trade: PaperTrade,
    reference_price: Decimal,
) -> Decimal:
    if trade.side.value == "LONG":
        return _round_tick(
            reference_price * (D1 - trade.adverse_slippage_fraction),
            trade.price_tick_size,
            ROUND_DOWN,
        )
    return _round_tick(
        reference_price * (D1 + trade.adverse_slippage_fraction),
        trade.price_tick_size,
        ROUND_UP,
    )


def _gross_pnl(trade: PaperTrade, execution_price: Decimal, quantity: Decimal) -> Decimal:
    if trade.side.value == "LONG":
        return (execution_price - trade.entry_price) * quantity
    return (trade.entry_price - execution_price) * quantity


def _mark_net_r(
    trade: PaperTrade,
    *,
    reference_price: Decimal,
    quantity: Decimal,
    entry_fee_remaining: Decimal,
    accrued_funding: Decimal,
    realized_net: Decimal,
) -> Decimal:
    execution = _execution_price(trade, reference_price)
    exit_fee = execution * quantity * trade.taker_fee_fraction
    net = (
        realized_net
        + _gross_pnl(trade, execution, quantity)
        - entry_fee_remaining
        - exit_fee
        - accrued_funding
    )
    return net / trade.planned_stop_risk


def _reference_for_net_r(
    trade: PaperTrade,
    *,
    target_r: Decimal,
    quantity: Decimal,
    entry_fee_remaining: Decimal,
    accrued_funding: Decimal,
    realized_net: Decimal,
) -> Decimal:
    """Solve approximate quote-side barrier whose slipped fill reaches target net R."""
    if quantity <= 0:
        raise ExitSimulationError("no remaining quantity")
    target_net_per_unit = (
        target_r * trade.planned_stop_risk
        - realized_net
        + entry_fee_remaining
        + accrued_funding
    ) / quantity
    fee = trade.taker_fee_fraction
    if trade.side.value == "LONG":
        execution_target = (trade.entry_price + target_net_per_unit) / (D1 - fee)
        return execution_target / (D1 - trade.adverse_slippage_fraction)
    execution_target = (trade.entry_price - target_net_per_unit) / (D1 + fee)
    return execution_target / (D1 + trade.adverse_slippage_fraction)


def _funding_cost_until(
    trade: PaperTrade,
    events: tuple[FundingEvent, ...],
    *,
    through_ms: int,
    quantity: Decimal,
) -> Decimal:
    start = trade.funding_accounted_through_ms or trade.entry_time_ms
    sign = D1 if trade.side.value == "LONG" else Decimal("-1")
    return _funding_due(
        events,
        after_ms=start,
        through_ms=through_ms,
        quantity=quantity,
        side_sign=sign,
    )



def _prepare_trade_windows(
    evidence: ExitReplayTradeEvidence,
    *,
    maximum_quote_age_ms: int,
) -> tuple[QuoteWindow, ...]:
    """Validate partial trade-boundary windows and splice exact entry/exit quotes."""
    trade = evidence.opened
    terminal = evidence.closed
    assert terminal.exit_time_ms is not None
    entry_ms = trade.entry_time_ms
    exit_ms = terminal.exit_time_ms
    if (
        trade.entry_quote_time_ms > entry_ms + 1000
        or entry_ms - trade.entry_quote_time_ms > maximum_quote_age_ms
    ):
        raise ExitSimulationError("ENTRY_QUOTE_STALE_OR_FUTURE")
    first_start = entry_ms // 60_000 * 60_000
    last_start = (exit_ms - 1) // 60_000 * 60_000
    expected_starts = tuple(range(first_start, last_start + 1, 60_000))
    windows = tuple(sorted(evidence.quote_windows, key=lambda item: item.window_start_ms))
    actual_starts = tuple(item.window_start_ms for item in windows)
    if actual_starts != expected_starts:
        raise ExitSimulationError("QUOTE_WINDOW_GAP_OR_DUPLICATE")
    if not windows:
        raise ExitSimulationError("QUOTE_WINDOWS_MISSING")
    if any(item.symbol != trade.symbol for item in windows):
        raise ExitSimulationError("QUOTE_WINDOW_SYMBOL_MISMATCH")
    if len({item.stream_generation for item in windows}) != 1:
        raise ExitSimulationError("QUOTE_STREAM_GENERATION_CHANGED")

    first = windows[0]
    if first.first_event_time_ms < entry_ms:
        raise ExitSimulationError("QUOTE_WINDOW_CONTAINS_PRE_ENTRY_UPDATES")
    if first.first_event_time_ms - entry_ms > maximum_quote_age_ms:
        raise ExitSimulationError("ENTRY_TO_FIRST_STREAM_UPDATE_GAP")
    if first.last_event_time_ms > exit_ms + 1000:
        raise ExitSimulationError("QUOTE_WINDOW_CONTAINS_POST_EXIT_UPDATES")

    last = windows[-1]
    if last.last_event_time_ms > exit_ms + 1000:
        raise ExitSimulationError("QUOTE_WINDOW_CONTAINS_POST_EXIT_UPDATES")
    if exit_ms - last.last_event_time_ms > maximum_quote_age_ms:
        raise ExitSimulationError("QUOTE_FINAL_UPDATE_STALE")

    for index, window in enumerate(windows):
        is_final = index == len(windows) - 1
        if is_final and window.window_end_ms > exit_ms and window.complete:
            raise ExitSimulationError("FINAL_WINDOW_EXTENDS_PAST_TRADE_CLOSE")
        if is_final and not window.complete:
            if window.reason_code != "TRADE_CLOSED":
                raise ExitSimulationError("QUOTE_WINDOW_INCOMPLETE")
        elif not window.complete:
            raise ExitSimulationError("QUOTE_WINDOW_INCOMPLETE")
        if window.complete and window.reason_code is not None:
            raise ExitSimulationError("COMPLETE_QUOTE_WINDOW_HAS_FAILURE_REASON")
        period_end = min(window.window_end_ms, exit_ms)
        if not is_final or window.complete:
            if period_end - window.last_event_time_ms > maximum_quote_age_ms:
                raise ExitSimulationError("QUOTE_WINDOW_LAST_UPDATE_STALE")
        elif window.reason_code == "TRADE_CLOSED" and window.window_end_ms <= exit_ms:
            # A trade closed exactly at the boundary can race the minute flush.
            if exit_ms - window.last_event_time_ms > maximum_quote_age_ms:
                raise ExitSimulationError("QUOTE_FINAL_UPDATE_STALE")

    # The accumulator begins with the first WSS update after the position opens.
    # Add the exact persisted entry quote as the opening observation so the
    # partial first minute starts at the real trade boundary, not minute zero.
    first = replace(
        first,
        bid_open=trade.entry_bid,
        bid_high=max(first.bid_high, trade.entry_bid),
        bid_low=min(first.bid_low, trade.entry_bid),
        ask_open=trade.entry_ask,
        ask_high=max(first.ask_high, trade.entry_ask),
        ask_low=min(first.ask_low, trade.entry_ask),
        minimum_bid_quantity=min(first.minimum_bid_quantity, trade.entry_bid_quantity),
        minimum_ask_quantity=min(first.minimum_ask_quantity, trade.entry_ask_quantity),
    )
    # The terminal paper event stores the exact executable quote used for the
    # close. Include it in the final partial minute rather than discarding that
    # minute or pretending it covers the remainder of the clock minute.
    last = replace(
        last,
        bid_high=max(last.bid_high, terminal.exit_bid),
        bid_low=min(last.bid_low, terminal.exit_bid),
        bid_close=terminal.exit_bid,
        ask_high=max(last.ask_high, terminal.exit_ask),
        ask_low=min(last.ask_low, terminal.exit_ask),
        ask_close=terminal.exit_ask,
        minimum_bid_quantity=min(last.minimum_bid_quantity, terminal.exit_bid_quantity),
        minimum_ask_quantity=min(last.minimum_ask_quantity, terminal.exit_ask_quantity),
    )
    if len(windows) == 1:
        return (replace(
            first,
            bid_high=max(first.bid_high, terminal.exit_bid),
            bid_low=min(first.bid_low, terminal.exit_bid),
            bid_close=terminal.exit_bid,
            ask_high=max(first.ask_high, terminal.exit_ask),
            ask_low=min(first.ask_low, terminal.exit_ask),
            ask_close=terminal.exit_ask,
            minimum_bid_quantity=min(first.minimum_bid_quantity, terminal.exit_bid_quantity),
            minimum_ask_quantity=min(first.minimum_ask_quantity, terminal.exit_ask_quantity),
        ),)
    return (first, *windows[1:-1], last)


def _simulate(
    evidence: ExitReplayTradeEvidence,
    *,
    parameters: ExitPolicyParameters | None,
    maximum_quote_age_ms: int,
) -> SimulatedOutcome:
    trade = evidence.opened
    terminal = evidence.closed
    if type(maximum_quote_age_ms) is not int or maximum_quote_age_ms <= 0:
        raise ValueError("maximum_quote_age_ms must be a positive integer")
    if trade.partial_close_count or trade.stop_version or terminal.partial_close_count or terminal.stop_version:
        raise ExitSimulationError("intermediate lifecycle events are not supported")
    if (
        trade.status.value != "OPEN" or terminal.status.value != "CLOSED"
        or trade.trade_id != terminal.trade_id
        or trade.symbol != terminal.symbol or trade.side != terminal.side
        or trade.decision_id != terminal.decision_id
        or trade.config_digest != terminal.config_digest
        or trade.execution_policy_digest != terminal.execution_policy_digest
        or trade.initial_stop_price != terminal.initial_stop_price
        or trade.quantity != terminal.quantity
    ):
        raise ExitSimulationError("opening and terminal trade identities do not match")
    if trade.planned_stop_risk <= 0 or trade.quantity <= 0:
        raise ExitSimulationError("trade has invalid original risk or quantity")
    if terminal.exit_time_ms is None:
        raise ExitSimulationError("closed trade has no terminal timestamp")
    if (
        terminal.exit_quote_time_ms is None
        or terminal.exit_quote_time_ms <= trade.entry_quote_time_ms
        or terminal.exit_quote_time_ms > terminal.exit_time_ms + 1000
        or terminal.exit_bid is None or terminal.exit_ask is None
        or terminal.exit_bid_quantity is None or terminal.exit_ask_quantity is None
        or terminal.exit_bid <= 0 or terminal.exit_ask < terminal.exit_bid
        or terminal.exit_bid_quantity < trade.market_minimum_quantity
        or terminal.exit_ask_quantity < trade.market_minimum_quantity
        or (
            terminal.exit_bid_quantity < trade.quantity if trade.side.value == "LONG"
            else terminal.exit_ask_quantity < trade.quantity
        )
    ):
        raise ExitSimulationError("terminal executable quote evidence is incomplete or invalid")
    if (
        terminal.exit_quote_time_ms is None
        or terminal.exit_time_ms - terminal.exit_quote_time_ms > maximum_quote_age_ms
    ):
        raise ExitSimulationError("TERMINAL_EXIT_QUOTE_STALE")
    replay_windows = _prepare_trade_windows(
        evidence, maximum_quote_age_ms=maximum_quote_age_ms,
    )
    if (
        evidence.funding.symbol != trade.symbol
        or evidence.funding.source != terminal.funding_source
        or evidence.funding.source_digest != terminal.funding_source_digest
    ):
        raise ExitSimulationError("funding source identity does not match terminal trade")
    if (
        evidence.funding.coverage_start_ms > (trade.funding_accounted_through_ms or trade.entry_time_ms)
        or evidence.funding.coverage_end_ms < terminal.exit_time_ms
    ):
        raise ExitSimulationError("funding coverage does not span replay interval")

    quantity = trade.quantity
    entry_fee_remaining = trade.entry_fee
    realized_net = D0
    realized_gross = D0
    entry_fees_realized = D0
    exit_fees = D0
    accrued_funding = D0
    last_funding_ms = trade.funding_accounted_through_ms or trade.entry_time_ms
    stop_reference = trade.initial_stop_price or trade.stop_price
    partial_count = 0
    exit_reason = "INITIAL_STOP_ONLY" if parameters is None else "TERMINAL_BOUNDARY"
    exit_reference = terminal.exit_bid if trade.side.value == "LONG" else terminal.exit_ask
    exit_time = terminal.exit_time_ms

    side_long = trade.side.value == "LONG"
    for window in replay_windows:
        # The first and final windows can be partial trade-boundary minutes.
        # Never charge funding or holding time beyond the actual trade close.
        period_end_ms = min(window.window_end_ms, terminal.exit_time_ms)
        accrued_funding += _funding_due(
            evidence.funding.events,
            after_ms=last_funding_ms,
            through_ms=period_end_ms,
            quantity=quantity,
            side_sign=D1 if side_long else Decimal("-1"),
        )
        last_funding_ms = period_end_ms

        stop_touched = (
            window.bid_low <= stop_reference if side_long
            else window.ask_high >= stop_reference
        )
        favorable_price = window.bid_high if side_long else window.ask_low
        close_reference = window.bid_close if side_long else window.ask_close

        if stop_touched:
            # OHLC has no tick ordering or stop-fill price. Use the adverse
            # extreme of the touched side, not the stop trigger, to model gaps.
            exit_reference = window.bid_low if side_long else window.ask_high
            available_stop_depth = (
                window.minimum_bid_quantity if side_long
                else window.minimum_ask_quantity
            )
            if available_stop_depth < quantity:
                raise ExitSimulationError("stop window lacks executable displayed depth")
            exit_time = period_end_ms
            exit_reason = "PROTECTIVE_STOP"
            break

        if parameters is not None:
            best_favorable_r = _mark_net_r(
                trade,
                reference_price=favorable_price,
                quantity=quantity,
                entry_fee_remaining=entry_fee_remaining,
                accrued_funding=accrued_funding,
                realized_net=realized_net,
            )
            current_r = _mark_net_r(
                trade,
                reference_price=close_reference,
                quantity=quantity,
                entry_fee_remaining=entry_fee_remaining,
                accrued_funding=accrued_funding,
                realized_net=realized_net,
            )
            current_stop_r = _mark_net_r(
                trade,
                reference_price=stop_reference,
                quantity=quantity,
                entry_fee_remaining=entry_fee_remaining,
                accrued_funding=accrued_funding,
                realized_net=realized_net,
            )
            holding_seconds = max(0, (period_end_ms - trade.entry_time_ms) // 1000)
            # assess_exit uses current_r for the one-shot partial threshold.
            # Feed the best observed R there so a wick cannot be silently lost.
            from .exit_policy import ExitObservation, assess_exit
            assessment = assess_exit(
                ExitObservation(
                    current_r=max(current_r, best_favorable_r),
                    best_favorable_r=max(D0, best_favorable_r),
                    current_stop_r=current_stop_r,
                    holding_seconds=holding_seconds,
                    quote_healthy=True,
                    exit_book_liquid=(
                        window.minimum_bid_quantity >= quantity if side_long
                        else window.minimum_ask_quantity >= quantity
                    ),
                    stop_triggered=False,
                    partial_already_taken=partial_count > 0,
                ),
                parameters,
            )
            if assessment.action == ExitAction.DATA_HOLD:
                raise ExitSimulationError("quote depth insufficient for executable simulated exit")
            if assessment.action == ExitAction.TAKE_PARTIAL:
                if assessment.partial_close_fraction is None:
                    raise ExitSimulationError("partial action has no explicit fraction")
                close_quantity = quantity * assessment.partial_close_fraction
                close_quantity = (
                    close_quantity / trade.market_quantity_step_size
                ).to_integral_value(rounding=ROUND_DOWN) * trade.market_quantity_step_size
                if (
                    close_quantity < trade.market_minimum_quantity
                    or quantity - close_quantity < trade.market_minimum_quantity
                ):
                    raise ExitSimulationError("partial quantity violates exchange step/minimum")
                barrier = _reference_for_net_r(
                    trade,
                    target_r=parameters.partial_take_profit_r,
                    quantity=quantity,
                    entry_fee_remaining=entry_fee_remaining,
                    accrued_funding=accrued_funding,
                    realized_net=realized_net,
                )
                if side_long and favorable_price >= barrier:
                    partial_reference = barrier
                elif not side_long and favorable_price <= barrier:
                    partial_reference = barrier
                else:
                    # The close did not confirm the intraminute threshold; don't
                    # assume a favorable touch that the conservative OHLC cannot order.
                    partial_reference = None
                if partial_reference is not None:
                    execution = _execution_price(trade, partial_reference)
                    allocated_entry_fee = entry_fee_remaining * close_quantity / quantity
                    partial_exit_fee = execution * close_quantity * trade.taker_fee_fraction
                    partial_gross = _gross_pnl(trade, execution, close_quantity)
                    partial_net = partial_gross - allocated_entry_fee - partial_exit_fee
                    realized_net += partial_net
                    realized_gross += partial_gross
                    entry_fees_realized += allocated_entry_fee
                    exit_fees += partial_exit_fee
                    quantity -= close_quantity
                    entry_fee_remaining -= allocated_entry_fee
                    partial_count += 1
                    exit_reason = "PARTIAL_THEN_TERMINAL"
                    continue
            if assessment.action in {
                ExitAction.MOVE_STOP_TO_BREAKEVEN,
                ExitAction.RAISE_TRAILING_STOP,
            }:
                if assessment.proposed_stop_r is None:
                    raise ExitSimulationError("stop amendment has no proposed R")
                proposed = _reference_for_net_r(
                    trade,
                    target_r=assessment.proposed_stop_r,
                    quantity=quantity,
                    entry_fee_remaining=entry_fee_remaining,
                    accrued_funding=accrued_funding,
                    realized_net=realized_net,
                )
                if side_long:
                    stop_reference = max(stop_reference, proposed)
                    stop_touched_after_amendment = window.bid_low <= stop_reference
                else:
                    stop_reference = min(stop_reference, proposed)
                    stop_touched_after_amendment = window.ask_high >= stop_reference
                if stop_touched_after_amendment:
                    # The OHLC cannot tell whether the favorable activation
                    # preceded the adverse move. Resolve the ambiguity against
                    # the candidate: the newly raised stop is considered hit.
                    exit_reference = window.bid_low if side_long else window.ask_high
                    exit_time = window.window_end_ms
                    exit_reason = "PROTECTIVE_STOP_AFTER_AMENDMENT"
                    break
                continue
            if assessment.action == ExitAction.CLOSE_TIME:
                exit_reference = close_reference
                exit_time = window.window_end_ms
                exit_reason = "MAX_HOLDING_TIME"
                break

    if quantity <= 0:
        raise ExitSimulationError("simulator exhausted quantity before terminal exit")
    if exit_time == terminal.exit_time_ms and exit_reason == "TERMINAL_BOUNDARY":
        if exit_reference is None:
            raise ExitSimulationError("terminal executable quote is missing")
    execution = _execution_price(trade, exit_reference)
    remaining_exit_fee = execution * quantity * trade.taker_fee_fraction
    remaining_gross = _gross_pnl(trade, execution, quantity)
    # Funding events after the last full window but before the terminal timestamp
    # are charged on the remaining quantity. No funding credit is assumed.
    if exit_time > last_funding_ms:
        accrued_funding += _funding_due(
            evidence.funding.events,
            after_ms=last_funding_ms,
            through_ms=exit_time,
            quantity=quantity,
            side_sign=D1 if side_long else Decimal("-1"),
        )
    total_gross = realized_gross + remaining_gross
    total_entry_fees = entry_fees_realized + entry_fee_remaining
    total_exit_fees = exit_fees + remaining_exit_fee
    total_net = (
        realized_net
        + remaining_gross
        - entry_fee_remaining
        - remaining_exit_fee
        - accrued_funding
    )
    return SimulatedOutcome(
        trade_id=trade.trade_id,
        exit_time_ms=exit_time,
        exit_reason=exit_reason,
        exit_reference_price=exit_reference,
        exit_execution_price=execution,
        remaining_quantity=quantity,
        partial_close_count=partial_count,
        gross_pnl=total_gross,
        entry_fees=total_entry_fees,
        exit_fees=total_exit_fees,
        funding_cost=accrued_funding,
        net_pnl=total_net,
        net_r=total_net / trade.planned_stop_risk,
    )


def compare_candidate_to_initial_stop(
    evidence: ExitReplayTradeEvidence,
    parameters: ExitPolicyParameters,
    *,
    maximum_quote_age_ms: int,
) -> CandidateComparison:
    """Replay identical complete evidence with initial-stop and candidate exits."""
    if not isinstance(parameters, ExitPolicyParameters):
        raise TypeError("parameters must be explicit ExitPolicyParameters")
    baseline = _simulate(
        evidence, parameters=None, maximum_quote_age_ms=maximum_quote_age_ms,
    )
    candidate = _simulate(
        evidence, parameters=parameters, maximum_quote_age_ms=maximum_quote_age_ms,
    )
    return CandidateComparison(
        trade_id=evidence.opened.trade_id,
        baseline=baseline,
        candidate=candidate,
        improvement_usdt=candidate.net_pnl - baseline.net_pnl,
        improvement_r=candidate.net_r - baseline.net_r,
    )
