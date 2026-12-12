"""Deterministic two-sided baseline decisions and unique-symbol shortlist."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .config import DecisionConfig
from .context import ContextQuality, MarketContext, Regime
from .domain import DataStatus, DecisionStatus, Side
from .identity import stable_id
from .market import CoverageStatus, MarketSnapshot


@dataclass(frozen=True, slots=True)
class Decision:
    decision_id: str
    scan_id: str
    decision_time: datetime
    exchange_time_ms: int | None
    symbol: str
    side: Side
    status: DecisionStatus
    score: Decimal | None
    rank: int | None
    reason_codes: tuple[str, ...]
    context_id: str
    btc_regime: Regime
    broad_market_regime: Regime
    price_change_percent: Decimal | None
    quote_volume_usdt: Decimal | None
    source_digest: str
    policy_version: str


@dataclass(frozen=True, slots=True)
class ShortlistEntry:
    symbol: str
    side: Side
    decision_id: str
    rank: int
    score: Decimal


@dataclass(frozen=True, slots=True)
class DecisionCycleResult:
    scan_id: str
    context_id: str
    policy_version: str
    decisions: tuple[Decision, ...]
    shortlist: tuple[ShortlistEntry, ...]

    @property
    def selected_count(self) -> int:
        return sum(item.status == DecisionStatus.SELECTED for item in self.decisions)

    @property
    def rejected_count(self) -> int:
        return sum(item.status == DecisionStatus.REJECTED for item in self.decisions)

    @property
    def unscorable_count(self) -> int:
        return sum(item.status == DecisionStatus.UNSCORABLE for item in self.decisions)


def _make_decision(
    snapshot: MarketSnapshot,
    context: MarketContext,
    config: DecisionConfig,
    symbol: str,
    side: Side,
    status: DecisionStatus,
    score: Decimal | None,
    rank: int | None,
    reasons: tuple[str, ...],
    price_change: Decimal | None,
    quote_volume: Decimal | None,
) -> Decision:
    decision_id = stable_id(
        "market-decision",
        snapshot.snapshot_id,
        context.context_id,
        symbol,
        side.value,
        config.scoring_policy_version,
    )
    return Decision(
        decision_id=decision_id,
        scan_id=snapshot.snapshot_id,
        decision_time=snapshot.local_receive_time,
        exchange_time_ms=snapshot.exchange_time_ms,
        symbol=symbol,
        side=side,
        status=status,
        score=score,
        rank=rank,
        reason_codes=reasons,
        context_id=context.context_id,
        btc_regime=context.btc_regime,
        broad_market_regime=context.broad_market_regime,
        price_change_percent=price_change,
        quote_volume_usdt=quote_volume,
        source_digest=snapshot.source_digest,
        policy_version=config.scoring_policy_version,
    )


def build_decision_cycle(
    snapshot: MarketSnapshot,
    context: MarketContext,
    config: DecisionConfig,
) -> DecisionCycleResult:
    """Evaluate both directions for every eligible symbol and select at most 20 unique pairs.

    The initial, explicitly versioned baseline uses the sign of the 24-hour price
    change as a simple directional score. It is a deterministic research baseline,
    not a claim that this signal is profitable or a substitute for later structure
    and pattern research.
    """
    decisions: list[Decision] = []
    candidates: list[tuple[str, Side, Decimal, Decimal, Decimal]] = []
    observations = {item.symbol: item for item in snapshot.observations}
    coverage_complete = (
        snapshot.coverage.status == CoverageStatus.COMPLETE
        and snapshot.coverage.expected_count == len(snapshot.eligible_symbols)
        and len(observations) == len(snapshot.eligible_symbols)
    )
    context_complete = (
        context.quality == ContextQuality.COMPLETE
        and context.source_snapshot_id == snapshot.snapshot_id
        and context.source_digest == snapshot.source_digest
    )

    for item in snapshot.eligible_symbols:
        observation = observations.get(item.symbol)
        price_change = observation.ticker.price_change_percent if observation and observation.ticker else None
        quote_volume = observation.ticker.quote_volume if observation and observation.ticker else None
        base_reason: str | None = None
        if not coverage_complete:
            base_reason = "MARKET_COVERAGE_INCOMPLETE"
        elif not context_complete:
            base_reason = "CONTEXT_UNAVAILABLE_OR_MISMATCHED"
        elif observation is None or observation.status != DataStatus.COMPLETE or observation.ticker is None:
            status_value = observation.status.value if observation else "MISSING"
            base_reason = f"MARKET_DATA_{status_value}"

        if base_reason is not None:
            for side in (Side.LONG, Side.SHORT):
                decisions.append(_make_decision(
                    snapshot, context, config, item.symbol, side,
                    DecisionStatus.UNSCORABLE, None, None, (base_reason,),
                    price_change, quote_volume,
                ))
            continue

        assert price_change is not None and quote_volume is not None
        if quote_volume < config.minimum_quote_volume_usdt:
            for side in (Side.LONG, Side.SHORT):
                decisions.append(_make_decision(
                    snapshot, context, config, item.symbol, side,
                    DecisionStatus.REJECTED, None, None, ("BELOW_MINIMUM_QUOTE_VOLUME",),
                    price_change, quote_volume,
                ))
            continue

        long_score = price_change
        short_score = -price_change
        if long_score > 0:
            candidates.append((item.symbol, Side.LONG, long_score, price_change, quote_volume))
            decisions.append(_make_decision(
                snapshot, context, config, item.symbol, Side.LONG,
                DecisionStatus.REJECTED, long_score, None, ("PENDING_SHORTLIST_RANKING",),
                price_change, quote_volume,
            ))
            decisions.append(_make_decision(
                snapshot, context, config, item.symbol, Side.SHORT,
                DecisionStatus.REJECTED, short_score, None, ("NO_SHORT_DIRECTIONAL_MOMENTUM",),
                price_change, quote_volume,
            ))
        elif short_score > 0:
            candidates.append((item.symbol, Side.SHORT, short_score, price_change, quote_volume))
            decisions.append(_make_decision(
                snapshot, context, config, item.symbol, Side.SHORT,
                DecisionStatus.REJECTED, short_score, None, ("PENDING_SHORTLIST_RANKING",),
                price_change, quote_volume,
            ))
            decisions.append(_make_decision(
                snapshot, context, config, item.symbol, Side.LONG,
                DecisionStatus.REJECTED, long_score, None, ("NO_LONG_DIRECTIONAL_MOMENTUM",),
                price_change, quote_volume,
            ))
        else:
            for side, score in ((Side.LONG, long_score), (Side.SHORT, short_score)):
                decisions.append(_make_decision(
                    snapshot, context, config, item.symbol, side,
                    DecisionStatus.REJECTED, score, None, ("NO_DIRECTIONAL_CHANGE",),
                    price_change, quote_volume,
                ))

    ordered_candidates = sorted(candidates, key=lambda value: (-value[2], value[0], value[1].value))
    shortlist: list[ShortlistEntry] = []
    candidate_decisions: dict[tuple[str, Side], Decision] = {}
    for rank, (symbol, side, score, _, _) in enumerate(ordered_candidates, start=1):
        candidate_decisions[(symbol, side)] = next(
            decision for decision in decisions if decision.symbol == symbol and decision.side == side
        )
        status = DecisionStatus.SELECTED if rank <= config.max_shortlist_symbols else DecisionStatus.REJECTED
        reasons = ("BASELINE_DIRECTIONAL_MOMENTUM",) if status == DecisionStatus.SELECTED else ("SHORTLIST_LIMIT",)
        replacement = _make_decision(
            snapshot, context, config, symbol, side, status, score, rank, reasons,
            candidate_decisions[(symbol, side)].price_change_percent,
            candidate_decisions[(symbol, side)].quote_volume_usdt,
        )
        old = candidate_decisions[(symbol, side)]
        decisions[decisions.index(old)] = replacement
        candidate_decisions[(symbol, side)] = replacement
        if status == DecisionStatus.SELECTED:
            shortlist.append(ShortlistEntry(symbol, side, replacement.decision_id, rank, score))

    decisions.sort(key=lambda item: (item.symbol, item.side.value))
    return DecisionCycleResult(
        scan_id=snapshot.snapshot_id,
        context_id=context.context_id,
        policy_version=config.scoring_policy_version,
        decisions=tuple(decisions),
        shortlist=tuple(shortlist),
    )
