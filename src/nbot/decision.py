"""Deterministic two-sided decisions and a unique-symbol shortlist."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from collections.abc import Mapping

from .config import DecisionConfig
from .context import ContextQuality, MarketContext, Regime
from .dataset import _digest
from .domain import DataStatus, DecisionStatus, Side
from .identity import stable_id
from .market import CoverageStatus, MarketSnapshot
from .structure import StructureEvidence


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
    source_record_ids: tuple[str, ...] = ()
    structure_evidence_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source_record_ids, tuple):
            raise ValueError("decision source_record_ids must be a tuple")
        if self.source_record_ids != tuple(sorted(set(self.source_record_ids))):
            raise ValueError("decision source_record_ids must be sorted and unique")
        if self.structure_evidence_id is not None and self.structure_evidence_id not in self.source_record_ids:
            raise ValueError("structure evidence identity must be in decision source lineage")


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
    *,
    decision_time: datetime | None = None,
    source_digest: str | None = None,
    source_record_ids: tuple[str, ...] = (),
    structure_evidence_id: str | None = None,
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
        decision_time=(decision_time or snapshot.local_receive_time).astimezone(timezone.utc),
        exchange_time_ms=snapshot.exchange_time_ms,
        symbol=symbol,
        side=side,
        status=status,
        score=score,
        rank=rank,
        reason_codes=tuple(sorted(set(reasons))),
        context_id=context.context_id,
        btc_regime=context.btc_regime,
        broad_market_regime=context.broad_market_regime,
        price_change_percent=price_change,
        quote_volume_usdt=quote_volume,
        source_digest=source_digest or snapshot.source_digest,
        policy_version=config.scoring_policy_version,
        source_record_ids=source_record_ids,
        structure_evidence_id=structure_evidence_id,
    )


def build_decision_cycle(
    snapshot: MarketSnapshot,
    context: MarketContext,
    config: DecisionConfig,
    structure_evidence: Mapping[str, StructureEvidence] | None = None,
    decision_time: datetime | None = None,
) -> DecisionCycleResult:
    """Use structural evidence when supplied; retain the transparent baseline for pipeline tests."""
    if structure_evidence is None:
        return _build_baseline_decision_cycle(snapshot, context, config)
    return _build_structure_decision_cycle(
        snapshot, context, config, structure_evidence, decision_time
    )


def _build_baseline_decision_cycle(
    snapshot: MarketSnapshot,
    context: MarketContext,
    config: DecisionConfig,
) -> DecisionCycleResult:
    """Temporary 24-hour-change baseline; never used by the integrated application."""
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
        base_reason = None
        if not coverage_complete:
            base_reason = "MARKET_COVERAGE_INCOMPLETE"
        elif not context_complete:
            base_reason = "CONTEXT_UNAVAILABLE_OR_MISMATCHED"
        elif observation is None or observation.status != DataStatus.COMPLETE or observation.ticker is None:
            base_reason = f"MARKET_DATA_{observation.status.value if observation else 'MISSING'}"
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
        long_score, short_score = price_change, -price_change
        if long_score > 0:
            candidates.append((item.symbol, Side.LONG, long_score, price_change, quote_volume))
            decisions.append(_make_decision(snapshot, context, config, item.symbol, Side.LONG,
                DecisionStatus.REJECTED, long_score, None, ("PENDING_SHORTLIST_RANKING",), price_change, quote_volume))
            decisions.append(_make_decision(snapshot, context, config, item.symbol, Side.SHORT,
                DecisionStatus.REJECTED, short_score, None, ("NO_SHORT_DIRECTIONAL_MOMENTUM",), price_change, quote_volume))
        elif short_score > 0:
            candidates.append((item.symbol, Side.SHORT, short_score, price_change, quote_volume))
            decisions.append(_make_decision(snapshot, context, config, item.symbol, Side.SHORT,
                DecisionStatus.REJECTED, short_score, None, ("PENDING_SHORTLIST_RANKING",), price_change, quote_volume))
            decisions.append(_make_decision(snapshot, context, config, item.symbol, Side.LONG,
                DecisionStatus.REJECTED, long_score, None, ("NO_LONG_DIRECTIONAL_MOMENTUM",), price_change, quote_volume))
        else:
            for side, score in ((Side.LONG, long_score), (Side.SHORT, short_score)):
                decisions.append(_make_decision(snapshot, context, config, item.symbol, side,
                    DecisionStatus.REJECTED, score, None, ("NO_DIRECTIONAL_CHANGE",), price_change, quote_volume))
    ordered = sorted(candidates, key=lambda value: (-value[2], value[0], value[1].value))
    shortlist: list[ShortlistEntry] = []
    for rank, (symbol, side, score, _, _) in enumerate(ordered, start=1):
        old = next(d for d in decisions if d.symbol == symbol and d.side == side)
        status = DecisionStatus.SELECTED if rank <= config.max_shortlist_symbols else DecisionStatus.REJECTED
        reasons = ("BASELINE_DIRECTIONAL_MOMENTUM",) if status == DecisionStatus.SELECTED else ("SHORTLIST_LIMIT",)
        replacement = _make_decision(snapshot, context, config, symbol, side, status, score, rank,
            reasons, old.price_change_percent, old.quote_volume_usdt)
        decisions[decisions.index(old)] = replacement
        if status == DecisionStatus.SELECTED:
            shortlist.append(ShortlistEntry(symbol, side, replacement.decision_id, rank, score))
    decisions.sort(key=lambda item: (item.symbol, item.side.value))
    return DecisionCycleResult(snapshot.snapshot_id, context.context_id, config.scoring_policy_version,
        tuple(decisions), tuple(shortlist))


def _build_structure_decision_cycle(
    snapshot: MarketSnapshot,
    context: MarketContext,
    config: DecisionConfig,
    structure_evidence: Mapping[str, StructureEvidence],
    decision_time: datetime | None,
) -> DecisionCycleResult:
    if decision_time is None or decision_time.tzinfo is None:
        raise ValueError("structural decisions require an aware decision_time")
    decision_time = decision_time.astimezone(timezone.utc)
    decision_time_ms = int(decision_time.timestamp() * 1000)
    decisions: list[Decision] = []
    candidates: list[tuple[str, Side, Decimal, Decimal | None, Decimal | None, tuple[str, ...], str, tuple[str, ...]]] = []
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
    snapshot_record_id = stable_id("v6-evidence", "market.snapshot", snapshot.snapshot_id)
    context_record_id = stable_id("v6-evidence", "market.context", context.context_id)

    for eligible in snapshot.eligible_symbols:
        symbol = eligible.symbol
        observation = observations.get(symbol)
        price_change = observation.ticker.price_change_percent if observation and observation.ticker else None
        quote_volume = observation.ticker.quote_volume if observation and observation.ticker else None
        evidence = structure_evidence.get(symbol)
        base_reason = None
        if not coverage_complete:
            base_reason = "MARKET_COVERAGE_INCOMPLETE"
        elif not context_complete:
            base_reason = "CONTEXT_UNAVAILABLE_OR_MISMATCHED"
        elif observation is None or observation.status != DataStatus.COMPLETE or observation.ticker is None or observation.quote is None:
            base_reason = f"MARKET_DATA_{observation.status.value if observation else 'MISSING'}"
        elif evidence is None:
            base_reason = "STRUCTURE_EVIDENCE_MISSING"
        elif evidence.status != DataStatus.COMPLETE or evidence.long_score is None or evidence.short_score is None:
            base_reason = "STRUCTURE_EVIDENCE_UNSCORABLE"
        elif evidence.symbol != symbol or evidence.decision_time_ms != decision_time_ms:
            base_reason = "STRUCTURE_EVIDENCE_IDENTITY_MISMATCH"
        elif evidence.received_at_ms > decision_time_ms or evidence.as_of_ms > snapshot.exchange_time_ms:
            base_reason = "STRUCTURE_EVIDENCE_AFTER_DECISION"
        if base_reason is not None:
            for side in (Side.LONG, Side.SHORT):
                decisions.append(_make_decision(
                    snapshot, context, config, symbol, side, DecisionStatus.UNSCORABLE,
                    None, None, (base_reason,), price_change, quote_volume,
                    decision_time=decision_time,
                ))
            continue

        assert evidence is not None and evidence.long_score is not None and evidence.short_score is not None
        assert quote_volume is not None
        structure_record_id = evidence.record_id
        source_ids = tuple(sorted({
            snapshot_record_id, context_record_id, structure_record_id, *evidence.source_record_ids
        }))
        source_digest = _digest({
            "snapshot_source_digest": snapshot.source_digest,
            "context_source_digest": context.source_digest,
            "structure_source_digest": evidence.source_digest,
            "source_record_ids": list(source_ids),
            "decision_policy_version": config.scoring_policy_version,
        })
        context_reasons = (
            f"BTC_REGIME_{context.btc_regime.value}",
            f"BROAD_MARKET_REGIME_{context.broad_market_regime.value}",
        )
        if quote_volume < config.minimum_quote_volume_usdt:
            for side, score, evidence_reasons in (
                (Side.LONG, evidence.long_score, evidence.long_reason_codes),
                (Side.SHORT, evidence.short_score, evidence.short_reason_codes),
            ):
                decisions.append(_make_decision(
                    snapshot, context, config, symbol, side, DecisionStatus.REJECTED,
                    score, None, (*evidence_reasons, "BELOW_MINIMUM_QUOTE_VOLUME"),
                    price_change, quote_volume, decision_time=decision_time,
                    source_digest=source_digest, source_record_ids=source_ids,
                    structure_evidence_id=structure_record_id,
                ))
            continue

        long_score, short_score = evidence.long_score, evidence.short_score
        minimum = config.minimum_structure_score
        margin = config.minimum_directional_margin
        if max(long_score, short_score) < minimum:
            for side, score, evidence_reasons in (
                (Side.LONG, long_score, evidence.long_reason_codes),
                (Side.SHORT, short_score, evidence.short_reason_codes),
            ):
                decisions.append(_make_decision(
                    snapshot, context, config, symbol, side, DecisionStatus.REJECTED,
                    score, None, (*evidence_reasons, "INSUFFICIENT_STRUCTURE_EVIDENCE"),
                    price_change, quote_volume, decision_time=decision_time,
                    source_digest=source_digest, source_record_ids=source_ids,
                    structure_evidence_id=structure_record_id,
                ))
            continue
        if long_score >= minimum and short_score >= minimum and abs(long_score - short_score) < margin:
            for side, score, evidence_reasons in (
                (Side.LONG, long_score, evidence.long_reason_codes),
                (Side.SHORT, short_score, evidence.short_reason_codes),
            ):
                decisions.append(_make_decision(
                    snapshot, context, config, symbol, side, DecisionStatus.UNSCORABLE,
                    score, None, (*evidence_reasons, "CONFLICTING_DIRECTIONAL_EVIDENCE"),
                    price_change, quote_volume, decision_time=decision_time,
                    source_digest=source_digest, source_record_ids=source_ids,
                    structure_evidence_id=structure_record_id,
                ))
            continue

        selected_side = Side.LONG if long_score > short_score else Side.SHORT
        selected_score = long_score if selected_side == Side.LONG else short_score
        opposite_side = Side.SHORT if selected_side == Side.LONG else Side.LONG
        opposite_score = short_score if opposite_side == Side.SHORT else long_score
        selected_reasons = (
            evidence.long_reason_codes if selected_side == Side.LONG else evidence.short_reason_codes
        )
        opposite_reasons = (
            evidence.long_reason_codes if opposite_side == Side.LONG else evidence.short_reason_codes
        )
        candidates.append((
            symbol, selected_side, selected_score, price_change, quote_volume,
            (*selected_reasons, *context_reasons, "STRUCTURE_SCORE_THRESHOLD_MET"),
            source_digest, source_ids, structure_record_id,
        ))
        decisions.append(_make_decision(
            snapshot, context, config, symbol, selected_side, DecisionStatus.REJECTED,
            selected_score, None, ("PENDING_SHORTLIST_RANKING",),
            price_change, quote_volume, decision_time=decision_time,
            source_digest=source_digest, source_record_ids=source_ids,
            structure_evidence_id=structure_record_id,
        ))
        decisions.append(_make_decision(
            snapshot, context, config, symbol, opposite_side, DecisionStatus.REJECTED,
            opposite_score, None, (*opposite_reasons, "OPPOSITE_SIDE_LOWER_SCORE"),
            price_change, quote_volume, decision_time=decision_time,
            source_digest=source_digest, source_record_ids=source_ids,
            structure_evidence_id=structure_record_id,
        ))

    ordered = sorted(candidates, key=lambda value: (-value[2], value[0], value[1].value))
    shortlist: list[ShortlistEntry] = []
    for rank, candidate in enumerate(ordered, start=1):
        symbol, side, score, price_change, quote_volume, base_reasons, source_digest, source_ids, structure_id = candidate
        old = next(d for d in decisions if d.symbol == symbol and d.side == side)
        status = DecisionStatus.SELECTED if rank <= config.max_shortlist_symbols else DecisionStatus.REJECTED
        reasons = (*base_reasons, "SHORTLIST_SELECTED") if status == DecisionStatus.SELECTED else ("SHORTLIST_LIMIT",)
        replacement = _make_decision(
            snapshot, context, config, symbol, side, status, score, rank, reasons,
            price_change, quote_volume, decision_time=decision_time,
            source_digest=source_digest, source_record_ids=source_ids,
            structure_evidence_id=structure_id,
        )
        decisions[decisions.index(old)] = replacement
        if status == DecisionStatus.SELECTED:
            shortlist.append(ShortlistEntry(symbol, side, replacement.decision_id, rank, score))
    decisions.sort(key=lambda item: (item.symbol, item.side.value))
    return DecisionCycleResult(
        snapshot.snapshot_id, context.context_id, config.scoring_policy_version,
        tuple(decisions), tuple(shortlist),
    )
