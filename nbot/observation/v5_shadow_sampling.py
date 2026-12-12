"""Deterministic, bounded sampling plan for rejected V5 shadow observations.

This module selects at most 20 unique symbols for prospective quote/tick capture.
It records every decision's sampling disposition and per-stratum inclusion
probability. It does not capture market data, simulate fills, or create labels.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json

from .v5_experience import DecisionBatch

VERSION = "NBOT_V5_REJECTED_SHADOW_SAMPLE_V1"
POLICY_ID = "STRATIFIED_REGIME_SYMBOL_HASH_HAMILTON_V1"
MAX_SYMBOLS = 20
ORDER_AUTHORITY = "NONE"


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ShadowSampleRow:
    decision_id: str
    symbol: str
    side: str
    decision_status: str
    disposition: str
    reason: str
    stratum: str | None
    stratum_population: int
    stratum_sample_count: int
    inclusion_probability: float
    selection_rank_digest: str | None


@dataclass(frozen=True)
class ShadowSampleManifest:
    version: str
    policy_id: str
    cycle_id: str
    decision_batch_digest: str
    capacity_symbols: int
    already_tracked_symbols: tuple[str, ...]
    selected_symbols: tuple[str, ...]
    rows: tuple[ShadowSampleRow, ...]
    stratum_counts: tuple[tuple[str, int, int], ...]
    digest: str
    order_authority: str = ORDER_AUTHORITY


def _allocation(populations: dict[str, int], capacity: int) -> dict[str, int]:
    """Hamilton proportional allocation with deterministic lexical tie breaks."""
    total = sum(populations.values())
    if total == 0 or capacity == 0:
        return {key: 0 for key in populations}
    if capacity >= total:
        return dict(populations)
    quotas = {key: capacity * count / total for key, count in populations.items()}
    result = {key: min(populations[key], int(quotas[key])) for key in populations}
    remaining = capacity - sum(result.values())
    order = sorted(
        populations,
        key=lambda key: (-(quotas[key] - int(quotas[key])), key),
    )
    for key in order:
        if remaining == 0:
            break
        if result[key] < populations[key]:
            result[key] += 1
            remaining -= 1
    return result


def build_rejected_shadow_sample(
    decision_batch: DecisionBatch,
    *,
    cycle_id: str,
    already_tracked_symbols: tuple[str, ...] | list[str] = (),
    capacity_symbols: int = MAX_SYMBOLS,
) -> ShadowSampleManifest:
    """Plan prospective quote capture for a stratified sample of rejected symbols.

    Sampling units are symbols, not directional rows, so a selected symbol may
    retain both LONG and SHORT decision rows while consuming one WSS slot.
    Qualified/Unscorable rows are never reclassified as rejected shadow data.
    """
    if (not isinstance(decision_batch, DecisionBatch)
            or not isinstance(cycle_id, str) or not cycle_id.strip()):
        raise ValueError("V5_SHADOW_SAMPLE_SOURCE_INVALID")
    if type(capacity_symbols) is not int or not 1 <= capacity_symbols <= MAX_SYMBOLS:
        raise ValueError("V5_SHADOW_SAMPLE_CAPACITY_INVALID")
    tracked = set(already_tracked_symbols)
    if (len(tracked) != len(already_tracked_symbols)
            or any(not isinstance(s, str) or not s or s != s.upper()
                   for s in tracked)):
        raise ValueError("V5_SHADOW_SAMPLE_TRACKED_SYMBOLS_INVALID")
    if len(tracked) > capacity_symbols:
        raise ValueError("V5_SHADOW_SAMPLE_COMBINED_CAPACITY_EXCEEDED")
    shadow_capacity = capacity_symbols - len(tracked)

    records = tuple(decision_batch.records)
    batch_payload = {
        "event_open_ms": decision_batch.event_open_ms,
        "universe_digest": decision_batch.universe_digest,
        "candle_batch_digest": decision_batch.candle_batch_digest,
        "policy_id": decision_batch.policy_id,
        "records": [asdict(row) for row in records],
    }
    if _digest(batch_payload) != decision_batch.digest:
        raise ValueError("V5_SHADOW_SAMPLE_DECISION_BATCH_DIGEST_INVALID")
    ids = [row.decision_id for row in records]
    if len(ids) != len(set(ids)):
        raise ValueError("V5_SHADOW_SAMPLE_DECISION_IDS_DUPLICATE")
    for row in records:
        decision_payload = {
            "decision_id": row.decision_id, "event_open_ms": row.event_open_ms,
            "symbol": row.symbol, "side": row.side, "status": row.status,
            "reason": row.reason, "setup": row.setup, "regime": row.regime,
            "feature_digest": row.feature_digest,
            "cost_r_estimate": row.cost_r_estimate,
            "initial_stop_price": row.initial_stop_price,
            "selection_policy_id": row.selection_policy_id,
            "universe_digest": row.universe_digest,
            "candle_batch_digest": row.candle_batch_digest,
        }
        if (not row.decision_id or not row.symbol or row.symbol != row.symbol.upper()
                or row.side not in ("LONG", "SHORT")
                or row.status not in ("QUALIFIED", "REJECTED", "UNSCORABLE")
                or not isinstance(row.regime, str) or not row.regime
                or _digest(decision_payload) != row.digest
                or row.universe_digest != decision_batch.universe_digest
                or row.candle_batch_digest != decision_batch.candle_batch_digest
                or row.event_open_ms != decision_batch.event_open_ms):
            raise ValueError("V5_SHADOW_SAMPLE_DECISION_INVALID")

    by_symbol: dict[str, list] = {}
    for row in records:
        if row.status == "REJECTED" and row.symbol not in tracked:
            by_symbol.setdefault(row.symbol, []).append(row)

    # A symbol belongs to one deterministic regime stratum. Mixed directional
    # regime labels are kept together rather than double-counting the symbol.
    strata: dict[str, list[str]] = {}
    symbol_stratum: dict[str, str] = {}
    for symbol, rows in by_symbol.items():
        regimes = sorted({str(row.regime) for row in rows})
        stratum = "|".join(regimes) if len(regimes) <= 3 else "MIXED_REGIMES"
        symbol_stratum[symbol] = stratum
        strata.setdefault(stratum, []).append(symbol)

    populations = {key: len(values) for key, values in strata.items()}
    allocations = _allocation(populations, shadow_capacity)
    selected: set[str] = set()
    rank_digests: dict[str, str] = {}
    for stratum, symbols in strata.items():
        ranked = []
        for symbol in symbols:
            rank = _digest({
                "policy_id": POLICY_ID, "cycle_id": cycle_id,
                "decision_batch_digest": decision_batch.digest,
                "stratum": stratum, "symbol": symbol,
            })
            ranked.append((rank, symbol))
            rank_digests[symbol] = rank
        ranked.sort()
        selected.update(symbol for _, symbol in ranked[:allocations[stratum]])

    rows_out = []
    for row in records:
        stratum = symbol_stratum.get(row.symbol)
        population = populations.get(stratum, 0) if stratum else 0
        sample_count = allocations.get(stratum, 0) if stratum else 0
        probability = sample_count / population if population else 0.0
        if row.status != "REJECTED":
            disposition, reason = "NOT_ELIGIBLE", "DECISION_NOT_REJECTED"
            stratum_value, pop, count, p, rank = None, 0, 0, 0.0, None
        elif row.symbol in tracked:
            disposition, reason = "NOT_SAMPLED", "ALREADY_TRACKED_BY_PRIMARY_CAPTURE"
            stratum_value, pop, count, p, rank = None, 0, 0, 0.0, None
        elif row.symbol in selected:
            disposition, reason = "SAMPLED", "SELECTED_BY_STRATIFIED_HASH"
            stratum_value, pop, count, p, rank = (
                stratum, population, sample_count, probability, rank_digests[row.symbol]
            )
        else:
            disposition, reason = "NOT_SAMPLED", "STRATUM_CAPACITY_EXHAUSTED"
            stratum_value, pop, count, p, rank = (
                stratum, population, sample_count, probability, rank_digests[row.symbol]
            )
        rows_out.append(ShadowSampleRow(
            row.decision_id, row.symbol, row.side, row.status, disposition,
            reason, stratum_value, pop, count, p, rank,
        ))

    selected_symbols = tuple(sorted(selected))
    if len(set(selected_symbols) | tracked) > capacity_symbols:
        raise ValueError("V5_SHADOW_SAMPLE_CAPACITY_BREACH")
    stratum_counts = tuple(
        (key, populations[key], allocations[key]) for key in sorted(populations)
    )
    payload = {
        "version": VERSION, "policy_id": POLICY_ID, "cycle_id": cycle_id,
        "decision_batch_digest": decision_batch.digest,
        "capacity_symbols": capacity_symbols,
        "already_tracked_symbols": tuple(sorted(tracked)),
        "selected_symbols": selected_symbols,
        "rows": [asdict(row) for row in rows_out],
        "stratum_counts": stratum_counts, "order_authority": ORDER_AUTHORITY,
    }
    return ShadowSampleManifest(
        VERSION, POLICY_ID, cycle_id, decision_batch.digest, capacity_symbols,
        tuple(sorted(tracked)), selected_symbols, tuple(rows_out), stratum_counts, _digest(payload),
    )


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_SHADOW_SAMPLE_HAS_NO_ORDER_AUTHORITY")
