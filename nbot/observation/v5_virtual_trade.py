"""Explicit, research-only admission and replay bridge for qualified V5 decisions.

The module consumes externally supplied, timestamped quote/trade anchors and
PairedTick events. It does not connect to Binance, schedule work, or place orders.
Uncheckpointed entries are marked unscorable on an explicit restart-recovery call.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_DOWN
import hashlib
import json
import math
import threading
from typing import Iterable

from .v5_accounting import FundingSettlement
from .v5_experience import DecisionRecord
from .v5_foundation import V5EvidenceStore
from .v5_paired_exits import (
    ArmResult, EXIT_POLICIES, HORIZON_MS, MAX_ENTRY_ANCHOR_AGE_MS,
    MAX_CONCURRENT, MAX_QUOTE_AGE_MS, MAX_RECEIPT_DELAY_MS,
    PairedEntry, PairedExitLab, PairedTick, persist_to_v5_ledger,
)
from .v5_selection import Instrument
from .v5_replay_journal import V5ReplayJournal

VERSION = "NBOT_V5_VIRTUAL_TRADE_BRIDGE_V1"
ORDER_AUTHORITY = "NONE"
MAX_VIRTUAL_ENTRIES_PER_EVENT = 20


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


def _valid_digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value.lower()))


def _positive(value: object) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


@dataclass(frozen=True)
class EntryAnchor:
    symbol: str
    quote_time_ms: int
    quote_update_id: int
    bid: float
    ask: float
    agg_id: int
    trade_time_ms: int
    trade_receipt_time_ms: int
    trade_price: float
    source_digest: str

    def __post_init__(self) -> None:
        if (not self.symbol or self.symbol != self.symbol.upper()
                or any(type(x) is not int for x in (
                    self.quote_time_ms, self.quote_update_id, self.agg_id,
                    self.trade_time_ms, self.trade_receipt_time_ms))
                or self.quote_time_ms < 0 or self.quote_update_id <= 0
                or self.agg_id < 0 or self.trade_time_ms < 0
                or self.trade_receipt_time_ms < self.trade_time_ms
                or not all(_positive(x) for x in (
                    self.bid, self.ask, self.trade_price))
                or self.ask <= self.bid or not _valid_digest(self.source_digest)):
            raise ValueError("V5_ENTRY_ANCHOR_INVALID")


@dataclass(frozen=True)
class VirtualEntryPolicy:
    version: str = "V5_VIRTUAL_ENTRY_POLICY_V1"
    max_decision_age_ms: int = 10_000
    max_quote_age_ms: int = MAX_QUOTE_AGE_MS
    max_anchor_age_ms: int = MAX_ENTRY_ANCHOR_AGE_MS
    max_receipt_delay_ms: int = MAX_RECEIPT_DELAY_MS
    max_instrument_age_ms: int = 86_400_000
    max_relative_spread: float = 0.002
    max_trade_quote_deviation_bps: float = 100.0
    min_stop_ticks: int = 3
    max_notional_quote: float | None = None

    def __post_init__(self) -> None:
        limits = (
            self.max_decision_age_ms, self.max_quote_age_ms,
            self.max_anchor_age_ms, self.max_receipt_delay_ms,
            self.max_instrument_age_ms, self.min_stop_ticks,
        )
        if (not self.version or any(type(x) is not int or x <= 0 for x in limits)
                or not _positive(self.max_relative_spread)
                or not _positive(self.max_trade_quote_deviation_bps)
                or (self.max_notional_quote is not None
                    and not _positive(self.max_notional_quote))):
            raise ValueError("V5_VIRTUAL_ENTRY_POLICY_INVALID")


@dataclass(frozen=True)
class FundingCoverageProof:
    symbol: str
    coverage_start_ms: int
    coverage_end_ms: int
    complete: bool
    gaps: tuple[str, ...]
    source_digest: str

    def __post_init__(self) -> None:
        if (not self.symbol or self.symbol != self.symbol.upper()
                or type(self.coverage_start_ms) is not int
                or type(self.coverage_end_ms) is not int
                or self.coverage_start_ms < 0
                or self.coverage_end_ms < self.coverage_start_ms
                or type(self.complete) is not bool
                or not isinstance(self.gaps, tuple)
                or any(not isinstance(x, str) or not x for x in self.gaps)
                or not _valid_digest(self.source_digest)):
            raise ValueError("V5_FUNDING_COVERAGE_PROOF_INVALID")


@dataclass(frozen=True)
class EntryAdmission:
    entry: PairedEntry
    decision_digest: str
    instrument_digest: str
    anchor_digest: str
    market_refresh_digest: str
    decision_as_of_ms: int
    risk_budget_quote: float
    risk_quote: float
    policy_id: str
    digest: str
    order_authority: str = ORDER_AUTHORITY


def build_virtual_entry(
    decision: DecisionRecord,
    instrument: Instrument,
    anchor: EntryAnchor,
    *,
    now_ms: int,
    decision_as_of_ms: int,
    market_refresh_digest: str,
    risk_budget_quote: float,
    policy: VirtualEntryPolicy = VirtualEntryPolicy(),
) -> EntryAdmission:
    """Build a virtual entry only from a qualified decision and fresh WSS anchor."""
    if (not isinstance(decision, DecisionRecord) or decision.status != "QUALIFIED"
            or decision.side not in ("LONG", "SHORT")
            or not decision.setup or not decision.initial_stop_price
            or not _valid_digest(decision.digest)
            or not _valid_digest(decision.feature_digest)
            or not isinstance(instrument, Instrument)
            or not isinstance(anchor, EntryAnchor)):
        raise ValueError("V5_VIRTUAL_ENTRY_DECISION_OR_EVIDENCE_INVALID")
    if (type(now_ms) is not int or type(decision_as_of_ms) is not int
            or now_ms < decision_as_of_ms
            or decision_as_of_ms < decision.event_open_ms + 300_000
            or now_ms - decision_as_of_ms > policy.max_decision_age_ms):
        raise ValueError("V5_VIRTUAL_ENTRY_DECISION_STALE")
    if (not _valid_digest(instrument.source_digest)
            or not _valid_digest(anchor.source_digest)
            or not _valid_digest(market_refresh_digest)):
        raise ValueError("V5_VIRTUAL_ENTRY_SOURCE_DIGEST_INVALID")
    if (instrument.symbol != decision.symbol or anchor.symbol != decision.symbol
            or not instrument.trading
            or type(instrument.captured_at_ms) is not int
            or instrument.captured_at_ms > now_ms
            or now_ms - instrument.captured_at_ms > policy.max_instrument_age_ms):
        raise ValueError("V5_VIRTUAL_ENTRY_INSTRUMENT_OR_SYMBOL_INVALID")
    if (any(type(x) is not int for x in (
            anchor.quote_time_ms, anchor.quote_update_id, anchor.agg_id,
            anchor.trade_time_ms, anchor.trade_receipt_time_ms))
            or anchor.quote_update_id <= 0 or anchor.agg_id < 0
            or anchor.quote_time_ms < decision_as_of_ms
            or anchor.trade_time_ms < decision_as_of_ms
            or anchor.quote_time_ms > now_ms or anchor.trade_time_ms > now_ms
            or anchor.trade_receipt_time_ms < anchor.trade_time_ms
            or anchor.trade_receipt_time_ms > now_ms
            or now_ms - anchor.quote_time_ms > policy.max_quote_age_ms
            or now_ms - anchor.trade_time_ms > policy.max_anchor_age_ms
            or anchor.trade_receipt_time_ms - anchor.trade_time_ms
                > policy.max_receipt_delay_ms):
        raise ValueError("V5_VIRTUAL_ENTRY_ANCHOR_STALE_OR_OUT_OF_ORDER")
    if (not all(_positive(x) for x in (
            anchor.bid, anchor.ask, anchor.trade_price, risk_budget_quote,
            instrument.tick_size, instrument.quantity_step, instrument.min_notional,
            decision.initial_stop_price))
            or not math.isfinite(float(instrument.min_qty))
            or instrument.min_qty < 0
            or (instrument.max_qty is not None
                and (not _positive(instrument.max_qty)
                     or instrument.max_qty < instrument.min_qty))
            or anchor.ask <= anchor.bid
            or not math.isfinite(float(risk_budget_quote))):
        raise ValueError("V5_VIRTUAL_ENTRY_PRICE_OR_SIZE_INVALID")

    mid = (anchor.bid + anchor.ask) / 2.0
    spread = (anchor.ask - anchor.bid) / mid
    trade_deviation_bps = abs(anchor.trade_price - mid) / mid * 10_000
    if (spread > policy.max_relative_spread
            or trade_deviation_bps > policy.max_trade_quote_deviation_bps):
        raise ValueError("V5_VIRTUAL_ENTRY_MARKET_QUALITY_FAILED")

    entry_price = anchor.ask if decision.side == "LONG" else anchor.bid
    stop = float(decision.initial_stop_price)
    if ((decision.side == "LONG" and stop >= entry_price)
            or (decision.side == "SHORT" and stop <= entry_price)):
        raise ValueError("V5_VIRTUAL_ENTRY_STOP_SIDE_INVALID")
    one_r_price = abs(entry_price - stop)
    if one_r_price < policy.min_stop_ticks * instrument.tick_size:
        raise ValueError("V5_VIRTUAL_ENTRY_STOP_TOO_CLOSE")

    step = Decimal(str(instrument.quantity_step))
    raw_qty = Decimal(str(risk_budget_quote)) / Decimal(str(one_r_price))
    qty_steps = (raw_qty / step).to_integral_value(rounding=ROUND_DOWN)
    qty = qty_steps * step
    if instrument.max_qty is not None:
        max_steps = (Decimal(str(instrument.max_qty)) / step).to_integral_value(
            rounding=ROUND_DOWN
        )
        qty = min(qty, max_steps * step)
    quantity = float(qty)
    if (not _positive(quantity) or quantity < instrument.min_qty
            or (instrument.max_qty is not None and quantity > instrument.max_qty)):
        raise ValueError("V5_VIRTUAL_ENTRY_QUANTITY_OUT_OF_RULES")
    notional = quantity * entry_price
    risk_quote = quantity * one_r_price
    if (notional < instrument.min_notional
            or (policy.max_notional_quote is not None
                and notional > policy.max_notional_quote)
            or risk_quote > float(risk_budget_quote) + 1e-9):
        raise ValueError("V5_VIRTUAL_ENTRY_NOTIONAL_OR_RISK_LIMIT")

    entry = PairedEntry(
        decision_id=decision.decision_id, symbol=decision.symbol, side=decision.side,
        entry_time_ms=now_ms, entry_bid=float(anchor.bid), entry_ask=float(anchor.ask),
        entry_quote_time_ms=anchor.quote_time_ms, quantity=quantity,
        initial_stop_price=stop, anchor_agg_id=anchor.agg_id,
        anchor_trade_time_ms=anchor.trade_time_ms, horizon_ms=HORIZON_MS,
        anchor_quote_update_id=anchor.quote_update_id,
    )
    payload = {
        "version": VERSION, "decision": decision.digest,
        "instrument": instrument.source_digest, "anchor": asdict(anchor),
        "market_refresh": market_refresh_digest, "decision_as_of_ms": decision_as_of_ms,
        "risk_budget_quote": float(risk_budget_quote), "risk_quote": risk_quote,
        "policy": asdict(policy), "entry": asdict(entry),
    }
    return EntryAdmission(
        entry, decision.digest, instrument.source_digest, anchor.source_digest,
        market_refresh_digest, decision_as_of_ms, float(risk_budget_quote),
        risk_quote, policy.version, _digest(payload),
    )


class V5VirtualTradeEngine:
    """Explicit bounded wrapper around the existing three-policy paired replay lab."""

    def __init__(
        self,
        store: V5EvidenceStore,
        *,
        policy: VirtualEntryPolicy = VirtualEntryPolicy(),
        replay_journal: V5ReplayJournal | None = None,
    ) -> None:
        if not isinstance(store, V5EvidenceStore):
            raise ValueError("V5_VIRTUAL_TRADE_LEDGER_REQUIRED")
        self.store = store
        if replay_journal is not None and not isinstance(replay_journal, V5ReplayJournal):
            raise ValueError("V5_VIRTUAL_REPLAY_JOURNAL_INVALID")
        self.policy = policy
        self.replay_journal = replay_journal
        self.lab = PairedExitLab()
        self._active: dict[str, EntryAdmission] = {}
        self._last_agg_ids: dict[str, int] = {}
        self._lock = threading.RLock()
        self._recovery_checked = False

    def recover_after_restart(self, *, now_ms: int) -> int:
        """Fail closed: uncheckpointed entries become unscorable, never disappear."""
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("V5_VIRTUAL_RECOVERY_TIME_INVALID")
        with self._lock:
            if self._recovery_checked:
                return 0
            if not self.store.path.is_file():
                raise RuntimeError("V5_VIRTUAL_LEDGER_NOT_INITIALIZED")
            recovered = 0
            for row in self.store.unresolved_entry_statuses():
                if row["outcome_count"] == len(EXIT_POLICIES):
                    continue
                if row["outcome_count"] != 0:
                    raise RuntimeError("V5_PARTIAL_PAIRED_OUTCOME_STATE_REQUIRES_REVIEW")
                if _digest(row["payload"]) != row["entry_digest"]:
                    raise RuntimeError("V5_VIRTUAL_ENTRY_LEDGER_DIGEST_INVALID")
                payload = row["payload"]
                entry = PairedEntry(**payload["entry"])
                if self.replay_journal is None:
                    evidence_digest = _digest({
                        "version": VERSION, "entry_digest": row["entry_digest"],
                        "restart_at_ms": now_ms,
                        "reason": "PROCESS_RESTART_NO_DURABLE_CHECKPOINT",
                    })
                    results = tuple(ArmResult(
                        entry.decision_id, policy_id, "UNSCORABLE",
                        "PROCESS_RESTART_NO_DURABLE_CHECKPOINT",
                        None, None, 0.0, 0.0, -1, 0, evidence_digest, None,
                    ) for policy_id in EXIT_POLICIES)
                    persist_to_v5_ledger(self.store, results)
                    recovered += 1
                    continue
                events = self.replay_journal.replay(
                    entry.decision_id, anchor_agg_id=entry.anchor_agg_id
                )
                self.lab.add(entry)
                last_agg_id = entry.anchor_agg_id
                for event in events:
                    if event["kind"] == "TICK":
                        tick = PairedTick(**event["payload"])
                        self.lab.ingest(tick)
                        last_agg_id = tick.agg_id
                    else:
                        self.lab.invalidate_symbol(
                            entry.symbol, reason=event["payload"]["reason"]
                        )
                self._last_agg_ids[entry.decision_id] = last_agg_id
                self._active[entry.decision_id] = EntryAdmission(
                    entry, payload["experience_decision_digest"],
                    payload["instrument_digest"], payload["anchor_digest"],
                    payload["market_refresh_digest"], payload["decision_as_of_ms"],
                    payload["risk_budget_quote"], payload["risk_quote"],
                    payload["admission_policy_id"], payload["admission_digest"],
                )
                recovered += 1
            self._recovery_checked = True
            return recovered

    def admit(
        self,
        decision: DecisionRecord,
        instrument: Instrument,
        anchor: EntryAnchor,
        *,
        now_ms: int,
        decision_as_of_ms: int,
        market_refresh_digest: str,
        risk_budget_quote: float,
    ) -> EntryAdmission:
        with self._lock:
            if not self._recovery_checked:
                raise RuntimeError("V5_VIRTUAL_RECOVERY_CHECK_REQUIRED")
            if not isinstance(decision, DecisionRecord):
                raise ValueError("V5_VIRTUAL_ENTRY_DECISION_REQUIRED")
            if len(self._active) >= MAX_CONCURRENT:
                raise RuntimeError("V5_VIRTUAL_ACTIVE_CAPACITY_EXCEEDED")
            if self.store.has_entry(decision.decision_id):
                raise ValueError("V5_VIRTUAL_DECISION_ALREADY_ENTERED")
            if self.store.has_symbol_entry_for_event(decision.symbol, decision.event_open_ms):
                raise ValueError("V5_VIRTUAL_SYMBOL_ALREADY_ENTERED_FOR_EVENT")
            if self.store.entry_count_for_event(decision.event_open_ms) >= MAX_VIRTUAL_ENTRIES_PER_EVENT:
                raise RuntimeError("V5_VIRTUAL_EVENT_ENTRY_CAPACITY_EXCEEDED")
            if any(a.entry.symbol == decision.symbol for a in self._active.values()):
                raise ValueError("V5_VIRTUAL_SYMBOL_ALREADY_ACTIVE")
            admission = build_virtual_entry(
                decision, instrument, anchor, now_ms=now_ms,
                decision_as_of_ms=decision_as_of_ms,
                market_refresh_digest=market_refresh_digest,
                risk_budget_quote=risk_budget_quote, policy=self.policy,
            )
            stored_decision_digest = self.store.record_decision(
                decision_id=decision.decision_id, event_open_ms=decision.event_open_ms,
                symbol=decision.symbol, side=decision.side, setup_id=decision.setup,
                qualified=True, reason=decision.reason,
                feature_digest=decision.feature_digest,
                selection_policy_id=decision.selection_policy_id,
            )
            self.store.record_entry(
                entry=admission.entry, decision_digest=stored_decision_digest,
                experience_decision_digest=decision.digest,
                instrument_digest=admission.instrument_digest,
                anchor_digest=admission.anchor_digest,
                market_refresh_digest=admission.market_refresh_digest,
                decision_as_of_ms=admission.decision_as_of_ms,
                risk_budget_quote=admission.risk_budget_quote,
                risk_quote=admission.risk_quote,
                admission_digest=admission.digest,
                admission_policy_id=admission.policy_id,
            )
            self.lab.add(admission.entry)
            self._active[decision.decision_id] = admission
            self._last_agg_ids[decision.decision_id] = admission.entry.anchor_agg_id
            return admission

    def ingest(self, tick: PairedTick) -> None:
        with self._lock:
            if not self._recovery_checked:
                raise RuntimeError("V5_VIRTUAL_RECOVERY_CHECK_REQUIRED")
            if not isinstance(tick, PairedTick):
                raise ValueError("V5_VIRTUAL_TICK_REQUIRED")
            if not _valid_digest(tick.source_digest):
                self.invalidate_symbol(tick.symbol, reason="FEED_UNCERTAIN")
                return
            apply_tick = True
            if self.replay_journal is not None:
                for decision_id, admission in tuple(self._active.items()):
                    if admission.entry.symbol != tick.symbol:
                        continue
                    expected = self._last_agg_ids[decision_id]
                    try:
                        self.replay_journal.append_tick(
                            decision_id, tick, expected_previous_agg_id=expected
                        )
                    except ValueError:
                        self.replay_journal.append_gap(
                            decision_id, tick.symbol, at_ms=max(0, tick.trade_time_ms),
                            reason="WSS_GAP",
                        )
                        self.lab.invalidate_symbol(tick.symbol, reason="WSS_GAP")
                        apply_tick = False
                        continue
                    if tick.agg_id <= expected:
                        apply_tick = False
                        continue
                    self._last_agg_ids[decision_id] = tick.agg_id
            if apply_tick:
                self.lab.ingest(tick)

    def invalidate_symbol(self, symbol: str, *, reason: str, at_ms: int | None = None) -> None:
        with self._lock:
            if not self._recovery_checked:
                raise RuntimeError("V5_VIRTUAL_RECOVERY_CHECK_REQUIRED")
            if self.replay_journal is not None:
                for decision_id, admission in tuple(self._active.items()):
                    if admission.entry.symbol == symbol:
                        self.replay_journal.append_gap(
                            decision_id, symbol, at_ms=(0 if at_ms is None else at_ms), reason=reason
                        )
            self.lab.invalidate_symbol(symbol, reason=reason)

    def finalize(
        self,
        decision_id: str,
        *,
        now_ms: int,
        funding_events: Iterable[FundingSettlement],
        funding_proof: FundingCoverageProof,
        funding_capture_digest: str | None = None,
    ) -> tuple[ArmResult, ...] | None:
        if not isinstance(funding_proof, FundingCoverageProof):
            raise ValueError("V5_FUNDING_COVERAGE_PROOF_REQUIRED")
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("V5_VIRTUAL_FINALIZE_TIME_INVALID")
        with self._lock:
            admission = self._active.get(decision_id)
            if admission is None:
                raise ValueError("V5_VIRTUAL_ENTRY_NOT_ACTIVE")
            entry = admission.entry
            proof_valid = (
                funding_proof.symbol == entry.symbol
                and funding_proof.complete is True
                and not funding_proof.gaps
                and funding_proof.coverage_start_ms <= entry.entry_time_ms
                and funding_proof.coverage_end_ms >= entry.entry_time_ms + HORIZON_MS
                and _valid_digest(funding_proof.source_digest)
                and now_ms >= funding_proof.coverage_end_ms
            )
            rows = self.lab.finalize(
                decision_id, now_ms=now_ms, funding_events=tuple(funding_events),
                funding_coverage_confirmed=proof_valid,
            )
            if rows is None:
                return None
            evidence_digest = _digest({
                "path_digest": rows[0].evidence_digest,
                "entry_admission_digest": admission.digest,
                "funding_proof": asdict(funding_proof),
                "coverage_accepted": proof_valid,
            })
            bound_rows = tuple(replace(row, evidence_digest=evidence_digest) for row in rows)
            persist_to_v5_ledger(self.store, bound_rows)
            if funding_capture_digest is not None:
                self.store.record_funding_capture_link(
                    decision_id=decision_id, capture_digest=funding_capture_digest,
                    proof=asdict(funding_proof), evidence_digest=evidence_digest,
                )
            self.lab.acknowledge_persisted(decision_id)
            del self._active[decision_id]
            return bound_rows

    def capture_funding_and_finalize(
        self,
        decision_id: str,
        *,
        client: object,
        funding_store: object,
        now_ms: int,
    ) -> tuple[ArmResult, ...] | None:
        """Capture verified public funding history, persist it, then score the path.

        The capture store must be initialized by the caller. A missing or failed
        capture is persisted as incomplete evidence and produces UNSCORABLE
        outcomes; this method never substitutes a zero-funding assumption.
        """
        from .v5_funding_capture import (
            V5FundingCaptureStore, capture_funding_for_trade,
        )
        if not isinstance(funding_store, V5FundingCaptureStore):
            raise ValueError("V5_FUNDING_CAPTURE_STORE_REQUIRED")
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("V5_VIRTUAL_FINALIZE_TIME_INVALID")
        with self._lock:
            admission = self._active.get(decision_id)
            if admission is None:
                raise ValueError("V5_VIRTUAL_ENTRY_NOT_ACTIVE")
            entry = admission.entry
            deadline_ms = entry.entry_time_ms + HORIZON_MS
            if now_ms < deadline_ms:
                return None
            capture = capture_funding_for_trade(
                client, entry.symbol, entry_time_ms=entry.entry_time_ms,
                exit_time_ms=deadline_ms,
            )
            funding_store.append(capture)
            return self.finalize(
                decision_id, now_ms=max(now_ms, capture.captured_at_ms),
                funding_events=capture.settlements, funding_proof=capture.proof,
                funding_capture_digest=capture.capture_digest,
            )

    @property
    def recovery_checked(self) -> bool:
        return self._recovery_checked

    @property
    def active_symbols(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted({row.entry.symbol for row in self._active.values()}))

    @property
    def active_count(self) -> int:
        return self.lab.active_count

    @property
    def pending_persistence(self) -> int:
        return self.lab.pending_persistence

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_VIRTUAL_TRADE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_VIRTUAL_TRADE_HAS_NO_ORDER_AUTHORITY")
