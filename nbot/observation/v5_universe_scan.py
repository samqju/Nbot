"""Whole-universe V5 scan planner; pure planning only, no network or orders.

The caller must supply a complete point-in-time eligible universe and exactly
two directional evaluations per symbol. Incomplete coverage fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Mapping

from .v5_selection import Candidate

VERSION = "NBOT_V5_WHOLE_UNIVERSE_SCAN_V1"
MAX_NEW_OPPORTUNITIES = 20
ORDER_AUTHORITY = "NONE"


@dataclass(frozen=True)
class OpenVirtualPosition:
    symbol: str
    side: str
    position_id: str


@dataclass(frozen=True)
class ScanRow:
    symbol: str
    side: str
    status: str
    reason: str
    score: float | None
    decision_id: str


@dataclass(frozen=True)
class ScanPlan:
    event_open_ms: int
    universe_digest: str
    eligible_symbols: tuple[str, ...]
    rows: tuple[ScanRow, ...]
    selected_new: tuple[tuple[str, str], ...]
    retained_selection: tuple[tuple[str, str], ...]
    open_positions_to_continue: tuple[str, ...]
    removed_from_selection: tuple[tuple[str, str], ...]
    order_authority: str = ORDER_AUTHORITY


def plan_whole_universe_scan(
    *,
    event_open_ms: int,
    eligible_symbols: Iterable[str],
    evaluations: Iterable[Candidate],
    opportunity_scores: Mapping[tuple[str, str], float],
    previous_selection: Iterable[tuple[str, str]] = (),
    open_positions: Iterable[OpenVirtualPosition] = (),
    max_new: int = MAX_NEW_OPPORTUNITIES,
    hysteresis_margin: float = 0.0,
    universe_digest: str,
) -> ScanPlan:
    """Rank a complete scan, retaining stable incumbents near the cutoff.

    Scores must be produced by a separately versioned, point-in-time ranking
    policy. This function does not invent or train a profitability score.
    Open positions are never removed by a change in the new-entry shortlist.
    """
    if (type(event_open_ms) is not int or event_open_ms < 0
            or event_open_ms % 300_000 or not universe_digest
            or not 1 <= max_new <= MAX_NEW_OPPORTUNITIES
            or not math.isfinite(hysteresis_margin) or hysteresis_margin < 0):
        raise ValueError("V5_WHOLE_SCAN_ARGUMENT_INVALID")

    raw_universe = tuple(eligible_symbols)
    universe = tuple(sorted(set(raw_universe)))
    if not universe or len(universe) != len(raw_universe):
        raise ValueError("V5_UNIVERSE_EMPTY_OR_DUPLICATE")
    if any(not s or s != s.upper() for s in universe):
        raise ValueError("V5_UNIVERSE_SYMBOL_INVALID")

    rows = tuple(evaluations)
    by_pair = {(r.symbol, r.side): r for r in rows}
    expected = {(s, side) for s in universe for side in ("LONG", "SHORT")}
    if len(by_pair) != len(rows) or set(by_pair) != expected:
        raise ValueError("V5_WHOLE_UNIVERSE_COVERAGE_INCOMPLETE")
    if any(r.event_open_ms != event_open_ms for r in rows):
        raise ValueError("V5_WHOLE_UNIVERSE_EVENT_MISMATCH")

    qualified = {pair: row for pair, row in by_pair.items() if row.qualified}
    if set(opportunity_scores) != set(qualified):
        raise ValueError("V5_OPPORTUNITY_SCORE_COVERAGE_MISMATCH")
    if any(not math.isfinite(float(score)) for score in opportunity_scores.values()):
        raise ValueError("V5_OPPORTUNITY_SCORE_INVALID")

    previous = set(previous_selection)
    if any(pair not in expected for pair in previous):
        raise ValueError("V5_PREVIOUS_SELECTION_OUTSIDE_UNIVERSE")
    open_rows = tuple(open_positions)
    if any(p.side not in ("LONG", "SHORT") or not p.position_id for p in open_rows):
        raise ValueError("V5_OPEN_POSITION_INVALID")
    open_ids = [p.position_id for p in open_rows]
    if len(open_ids) != len(set(open_ids)):
        raise ValueError("V5_OPEN_POSITION_DUPLICATE")
    open_pairs = {(p.symbol, p.side) for p in open_rows}

    def priority(pair):
        row = qualified[pair]
        return (-float(opportunity_scores[pair]),
                row.cost_r_estimate if row.cost_r_estimate is not None else float("inf"),
                pair[0], pair[1])

    ranked = sorted((p for p in qualified if p not in open_pairs), key=priority)
    cutoff = (float(opportunity_scores[ranked[max_new - 1]])
              if len(ranked) >= max_new else float("-inf"))

    retained = []
    if hysteresis_margin > 0 and math.isfinite(cutoff):
        retained = sorted(
            (p for p in previous if p in qualified and p not in open_pairs
             and float(opportunity_scores[p]) >= cutoff - hysteresis_margin),
            key=priority,
        )[:max_new]
    elif hysteresis_margin > 0 and ranked:
        retained = sorted(
            (p for p in previous if p in qualified and p not in open_pairs),
            key=priority,
        )[:max_new]

    chosen = list(retained)
    for pair in ranked:
        if pair not in chosen and len(chosen) < max_new:
            chosen.append(pair)
    chosen_set = set(chosen)
    previous_new = previous - open_pairs
    removed = tuple(sorted(previous_new - chosen_set))

    output_rows = []
    for pair, row in sorted(by_pair.items()):
        if pair in chosen_set:
            status = "SELECTED"
            reason = "RETAINED_BY_HYSTERESIS" if pair in retained else "TOP_RANKED"
        elif pair in open_pairs:
            status, reason = "OPEN_POSITION_TRACKED", "POSITION_LIFECYCLE_INDEPENDENT_OF_SHORTLIST"
        elif not row.qualified:
            status, reason = "REJECTED", row.reason
        else:
            status, reason = "NOT_SELECTED", "RANK_BELOW_SELECTION_CUTOFF"
        output_rows.append(ScanRow(row.symbol, row.side, status, reason,
                                   opportunity_scores.get(pair), row.decision_id))

    return ScanPlan(
        event_open_ms=event_open_ms,
        universe_digest=universe_digest,
        eligible_symbols=universe,
        rows=tuple(output_rows),
        selected_new=tuple(chosen),
        retained_selection=tuple(sorted(retained)),
        open_positions_to_continue=tuple(sorted(open_ids)),
        removed_from_selection=removed,
    )
