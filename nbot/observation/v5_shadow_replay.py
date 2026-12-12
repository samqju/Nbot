"""Quote-anchored replay for sampled rejected V5 opportunities.

This is a separate diagnostic path: it never creates exchange orders or
primary paper trades. It records executable-side quote observations, not
claims of real fills. Gross R is diagnostic only; fees/slippage-adjusted
training labels are deliberately not emitted.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import threading
from typing import Iterable

from .v5_experience import DecisionBatch, DecisionRecord, INTERVAL_MS
from .v5_funding_capture import FundingCapture
from .v5_paired_exits import MAX_QUOTE_AGE_MS, MAX_RECEIPT_DELAY_MS, PairedTick
from .v5_shadow_sampling import (
    ORDER_AUTHORITY, ShadowSampleManifest, ShadowSampleRow,
)
from .v5_shadow_sample_store import V5ShadowSampleStore

VERSION = "NBOT_V5_REJECTED_QUOTE_SHADOW_REPLAY_V1"
STORE_VERSION = "NBOT_V5_REJECTED_QUOTE_SHADOW_LEDGER_V1"
HORIZON_MS = 4 * 60 * 60 * 1000
HORIZON_CLOSE_GRACE_MS = 5_000
TARGET_R = 2.0


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _positive(value: object) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


@dataclass(frozen=True)
class ShadowReplayOutcome:
    decision_id: str
    symbol: str
    side: str
    status: str
    reason: str
    sample_batch_digest: str
    sample_manifest_digest: str
    decision_batch_digest: str
    decision_digest: str
    sample_row_digest: str
    decision_time_ms: int
    entry_time_ms: int | None
    entry_bid: float | None
    entry_ask: float | None
    entry_price: float | None
    initial_stop_price: float | None
    target_price: float | None
    exit_time_ms: int | None
    exit_bid: float | None
    exit_ask: float | None
    exit_price: float | None
    exit_reason: str | None
    gross_r: float | None
    quote_event_count: int
    quote_path_digest: str
    funding_capture_digest: str | None
    funding_proof_digest: str | None
    funding_event_count: int
    fees_adjusted_r: float | None = None
    training_label: str | None = None
    order_authority: str = ORDER_AUTHORITY


@dataclass
class _Path:
    decision: DecisionRecord
    sample_row: ShadowSampleRow
    sample_batch_digest: str
    manifest_digest: str
    decision_batch_digest: str
    last_agg_id: int | None = None
    last_trade_time_ms: int | None = None
    last_quote_update_id: int | None = None
    entry_time_ms: int | None = None
    entry_bid: float | None = None
    entry_ask: float | None = None
    entry_price: float | None = None
    stop_price: float | None = None
    target_price: float | None = None
    exit_time_ms: int | None = None
    exit_bid: float | None = None
    exit_ask: float | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    reason: str | None = None
    events: list[dict] = field(default_factory=list)

    @property
    def decision_time_ms(self) -> int:
        return self.decision.event_open_ms

    @property
    def deadline_ms(self) -> int:
        return self.decision_time_ms + HORIZON_MS

    @property
    def active(self) -> bool:
        return self.reason is None and self.exit_time_ms is None

    def invalidate(self, reason: str) -> None:
        if self.reason is None and self.exit_time_ms is None:
            self.reason = reason

    def ingest(self, tick: PairedTick) -> None:
        if not self.active:
            return
        if tick.symbol != self.decision.symbol:
            self.invalidate("SYMBOL_MISMATCH")
            return
        if (type(tick.agg_id) is not int or tick.agg_id < 0
                or type(tick.trade_time_ms) is not int or tick.trade_time_ms < 0
                or type(tick.receipt_time_ms) is not int or tick.receipt_time_ms < 0
                or type(tick.quote_time_ms) is not int or tick.quote_time_ms < 0
                or type(tick.quote_update_id) is not int or tick.quote_update_id <= 0
                or not all(_positive(x) for x in
                           (tick.trade_price, tick.bid, tick.ask))
                or tick.ask <= tick.bid
                or not isinstance(tick.source_digest, str)
                or len(tick.source_digest) != 64
                or any(c not in "0123456789abcdef" for c in tick.source_digest)):
            self.invalidate("TICK_MALFORMED_OR_UNDIGESTED")
            return
        if (tick.receipt_time_ms < tick.trade_time_ms
                or tick.receipt_time_ms - tick.trade_time_ms > MAX_RECEIPT_DELAY_MS
                or tick.quote_time_ms > tick.trade_time_ms
                or tick.trade_time_ms - tick.quote_time_ms > MAX_QUOTE_AGE_MS):
            self.invalidate("STALE_OR_LATE_QUOTE")
            return
        if self.entry_time_ms is None:
            if tick.trade_time_ms < self.decision_time_ms:
                return
            if tick.quote_time_ms < self.decision_time_ms:
                self.invalidate("ENTRY_QUOTE_PREDATES_DECISION")
                return
            if tick.trade_time_ms > self.deadline_ms + HORIZON_CLOSE_GRACE_MS:
                self.invalidate("ENTRY_WINDOW_MISSED")
                return
            entry = tick.ask if self.decision.side == "LONG" else tick.bid
            stop = self.decision.initial_stop_price
            if not _positive(stop):
                self.invalidate("DECISION_STOP_MISSING")
                return
            risk = entry - float(stop) if self.decision.side == "LONG" else float(stop) - entry
            if not _positive(risk):
                self.invalidate("STOP_WRONG_SIDE_OF_ENTRY")
                return
            self.entry_time_ms = tick.trade_time_ms
            self.entry_bid, self.entry_ask = tick.bid, tick.ask
            self.entry_price, self.stop_price = entry, float(stop)
            self.target_price = (
                entry + TARGET_R * risk if self.decision.side == "LONG"
                else entry - TARGET_R * risk
            )
            self.last_agg_id = tick.agg_id
            self.last_trade_time_ms = tick.trade_time_ms
            self.last_quote_update_id = tick.quote_update_id
            self.events.append(asdict(tick))
            return
        if (tick.agg_id != self.last_agg_id + 1
                or tick.trade_time_ms < self.last_trade_time_ms
                or tick.trade_time_ms <= self.entry_time_ms
                or tick.quote_time_ms < self.entry_time_ms
                or tick.quote_update_id < self.last_quote_update_id):
            self.invalidate("AGGTRADE_OR_QUOTE_SEQUENCE_GAP")
            return
        if tick.trade_time_ms > self.deadline_ms + HORIZON_CLOSE_GRACE_MS:
            self.invalidate("HORIZON_WITNESS_MISSING")
            return
        self.last_agg_id = tick.agg_id
        self.last_trade_time_ms = tick.trade_time_ms
        self.last_quote_update_id = tick.quote_update_id
        self.events.append(asdict(tick))
        executable = tick.bid if self.decision.side == "LONG" else tick.ask
        if self.decision.side == "LONG":
            if executable <= self.stop_price:
                self.exit_reason = "STOP"
            elif executable >= self.target_price:
                self.exit_reason = "TARGET"
        else:
            if executable >= self.stop_price:
                self.exit_reason = "STOP"
            elif executable <= self.target_price:
                self.exit_reason = "TARGET"
        if self.exit_reason is None and tick.trade_time_ms >= self.deadline_ms:
            self.exit_reason = "HORIZON"
        if self.exit_reason is not None:
            self.exit_time_ms = tick.trade_time_ms
            self.exit_bid, self.exit_ask = tick.bid, tick.ask
            self.exit_price = executable

    def outcome(
        self, *, sample_row_digest: str, funding: FundingCapture | None,
    ) -> ShadowReplayOutcome:
        status, reason, gross_r = "UNSCORABLE", self.reason or "FUNDING_COVERAGE_UNPROVEN", None
        capture_digest = proof_digest = None
        event_count = 0
        if self.reason is None and self.exit_time_ms is None:
            reason = "EXIT_OR_HORIZON_NOT_OBSERVED"
        elif self.reason is None and funding is not None:
            proof = funding.proof
            expected_start = self.entry_time_ms
            expected_end = self.exit_time_ms
            funding_payload = {
                "version": "NBOT_V5_FUNDING_CAPTURE_V1",
                "symbol": funding.symbol,
                "coverage_start_ms": funding.coverage_start_ms,
                "coverage_end_ms": funding.coverage_end_ms,
                "captured_at_ms": funding.captured_at_ms,
                "raw_event_count": funding.raw_event_count,
                "settlements": [asdict(event) for event in funding.settlements],
                "proof": asdict(proof),
            }
            if (funding.symbol != self.decision.symbol
                    or funding.coverage_start_ms != expected_start
                    or funding.coverage_end_ms != expected_end
                    or proof.symbol != self.decision.symbol
                    or proof.coverage_start_ms != expected_start
                    or proof.coverage_end_ms != expected_end
                    or not proof.complete or proof.gaps
                    or not isinstance(proof.source_digest, str)
                    or len(proof.source_digest) != 64
                    or _digest(funding_payload) != funding.capture_digest
                    or funding.captured_at_ms < expected_end):
                reason = "FUNDING_PROOF_INCOMPLETE_OR_MISMATCHED"
            else:
                status, reason = "OBSERVED_GROSS_ONLY", "QUOTE_PATH_AND_FUNDING_VERIFIED"
                risk = abs(self.entry_price - self.stop_price)
                direction = 1.0 if self.decision.side == "LONG" else -1.0
                gross_r = direction * (self.exit_price - self.entry_price) / risk
                capture_digest = funding.capture_digest
                proof_digest = _digest(asdict(proof))
                event_count = len(funding.settlements)
        quote_digest = _digest({
            "version": VERSION, "decision_id": self.decision.decision_id,
            "entry": {
                "time_ms": self.entry_time_ms, "bid": self.entry_bid,
                "ask": self.entry_ask, "price": self.entry_price,
            },
            "events": self.events,
            "exit": {
                "time_ms": self.exit_time_ms, "bid": self.exit_bid,
                "ask": self.exit_ask, "price": self.exit_price,
                "reason": self.exit_reason,
            },
            "invalid_reason": self.reason,
        })
        return ShadowReplayOutcome(
            decision_id=self.decision.decision_id, symbol=self.decision.symbol,
            side=self.decision.side, status=status, reason=reason,
            sample_batch_digest=self.sample_batch_digest,
            sample_manifest_digest=self.manifest_digest,
            decision_batch_digest=self.decision_batch_digest,
            decision_digest=self.decision.digest,
            sample_row_digest=sample_row_digest,
            decision_time_ms=self.decision_time_ms,
            entry_time_ms=self.entry_time_ms, entry_bid=self.entry_bid,
            entry_ask=self.entry_ask, entry_price=self.entry_price,
            initial_stop_price=self.stop_price, target_price=self.target_price,
            exit_time_ms=self.exit_time_ms, exit_bid=self.exit_bid,
            exit_ask=self.exit_ask, exit_price=self.exit_price,
            exit_reason=self.exit_reason, gross_r=gross_r,
            quote_event_count=len(self.events), quote_path_digest=quote_digest,
            funding_capture_digest=capture_digest,
            funding_proof_digest=proof_digest, funding_event_count=event_count,
        )


class V5RejectedShadowReplay:
    """Bounded in-memory quote replay; caller explicitly supplies every event."""

    def __init__(
        self, *, sample_store: V5ShadowSampleStore,
        sample_batch_digest: str, manifest: ShadowSampleManifest,
        decision_batch: DecisionBatch,
    ) -> None:
        if (not isinstance(sample_store, V5ShadowSampleStore)
                or not isinstance(manifest, ShadowSampleManifest)
                or not isinstance(decision_batch, DecisionBatch)
                or manifest.decision_batch_digest != decision_batch.digest
                or manifest.order_authority != ORDER_AUTHORITY):
            raise ValueError("V5_SHADOW_REPLAY_SOURCE_INVALID")
        persisted = sample_store.rows(sample_batch_digest)
        expected = {row.decision_id: asdict(row) for row in manifest.rows}
        if {row["decision_id"]: row for row in persisted} != expected:
            raise ValueError("V5_SHADOW_REPLAY_SAMPLE_LEDGER_MISMATCH")
        if manifest.digest != _digest({
            "version": manifest.version, "policy_id": manifest.policy_id,
            "cycle_id": manifest.cycle_id,
            "decision_batch_digest": manifest.decision_batch_digest,
            "capacity_symbols": manifest.capacity_symbols,
            "already_tracked_symbols": manifest.already_tracked_symbols,
            "selected_symbols": manifest.selected_symbols,
            "rows": [asdict(row) for row in manifest.rows],
            "stratum_counts": manifest.stratum_counts,
            "order_authority": manifest.order_authority,
        }):
            # The planner owns its canonical digest construction; its equality
            # is rechecked by the store on append. This guards accidental drift.
            from .v5_shadow_sampling import build_rejected_shadow_sample
            if build_rejected_shadow_sample(
                decision_batch, cycle_id=manifest.cycle_id,
                already_tracked_symbols=manifest.already_tracked_symbols,
                capacity_symbols=manifest.capacity_symbols,
            ) != manifest:
                raise ValueError("V5_SHADOW_REPLAY_MANIFEST_INVALID")
        decisions = {row.decision_id: row for row in decision_batch.records}
        self._paths: dict[str, _Path] = {}
        self._sample_rows: dict[str, ShadowSampleRow] = {}
        self._completed: dict[str, ShadowReplayOutcome] = {}
        self._lock = threading.RLock()
        for sample in manifest.rows:
            if sample.disposition != "SAMPLED":
                continue
            decision = decisions.get(sample.decision_id)
            if (decision is None or decision.status != "REJECTED"
                    or decision.symbol != sample.symbol or decision.side != sample.side
                    or sample.decision_status != "REJECTED"):
                raise ValueError("V5_SHADOW_REPLAY_DECISION_LINEAGE_INVALID")
            self._sample_rows[decision.decision_id] = sample
            path = _Path(
                decision, sample, sample_batch_digest, manifest.digest,
                decision_batch.digest,
            )
            if not _positive(decision.initial_stop_price):
                path.invalidate("DECISION_STOP_MISSING")
                self._completed[decision.decision_id] = path.outcome(
                    sample_row_digest=_digest(asdict(sample)), funding=None,
                )
            else:
                self._paths[decision.decision_id] = path
        if len({p.decision.symbol for p in self._paths.values()}) > manifest.capacity_symbols:
            raise ValueError("V5_SHADOW_REPLAY_SYMBOL_CAPACITY_INVALID")

    @property
    def active_count(self) -> int:
        return len(self._paths)

    @property
    def active_symbols(self) -> tuple[str, ...]:
        return tuple(sorted({p.decision.symbol for p in self._paths.values()}))

    def ingest(self, tick: PairedTick) -> None:
        if not isinstance(tick, PairedTick):
            raise ValueError("V5_SHADOW_REPLAY_TICK_REQUIRED")
        with self._lock:
            for path in self._paths.values():
                if path.decision.symbol == tick.symbol:
                    path.ingest(tick)

    def invalidate_symbol(self, symbol: str, *, reason: str) -> None:
        if reason not in ("WSS_DISCONNECTED", "WSS_GAP", "PROCESS_RESTART",
                          "QUOTE_GAP", "FEED_UNCERTAIN"):
            raise ValueError("V5_SHADOW_REPLAY_GAP_REASON_INVALID")
        with self._lock:
            for path in self._paths.values():
                if path.decision.symbol == symbol:
                    path.invalidate(reason)

    def finalize(
        self, decision_id: str, *, funding: FundingCapture | None = None,
        now_ms: int,
    ) -> ShadowReplayOutcome | None:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("V5_SHADOW_REPLAY_NOW_INVALID")
        with self._lock:
            if decision_id in self._completed:
                return self._completed[decision_id]
            path = self._paths.get(decision_id)
            if path is None:
                raise KeyError(decision_id)
            if path.reason is None and path.exit_time_ms is None:
                if now_ms <= path.deadline_ms + HORIZON_CLOSE_GRACE_MS:
                    return None
                path.invalidate("HORIZON_WITNESS_MISSING")
            outcome = path.outcome(
                sample_row_digest=_digest(asdict(path.sample_row)), funding=funding,
            )
            self._completed[decision_id] = outcome
            del self._paths[decision_id]
            return outcome

    def outcomes(self) -> tuple[ShadowReplayOutcome, ...]:
        with self._lock:
            return tuple(self._completed[key] for key in sorted(self._completed))

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_REJECTED_SHADOW_REPLAY_HAS_NO_ORDER_AUTHORITY")


class V5ShadowReplayStore:
    """Append-only persistence for quote-shadow outcomes; never training labels."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_SHADOW_REPLAY_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self.path), timeout=30) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_shadow_replay_metadata(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v5_shadow_replay_outcomes(
                    decision_id TEXT PRIMARY KEY,
                    sample_batch_digest TEXT NOT NULL,
                    decision_batch_digest TEXT NOT NULL,
                    outcome_digest TEXT NOT NULL UNIQUE,
                    payload_json TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS v5_shadow_replay_no_update
                  BEFORE UPDATE ON v5_shadow_replay_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_REPLAY'); END;
                CREATE TRIGGER IF NOT EXISTS v5_shadow_replay_no_delete
                  BEFORE DELETE ON v5_shadow_replay_outcomes
                  BEGIN SELECT RAISE(ABORT,'IMMUTABLE_V5_SHADOW_REPLAY'); END;
            """)
            for key, value in (("version", STORE_VERSION), ("order_authority", ORDER_AUTHORITY)):
                db.execute("INSERT OR IGNORE INTO v5_shadow_replay_metadata VALUES(?,?)",
                           (key, value))
            metadata = dict(db.execute("SELECT key,value FROM v5_shadow_replay_metadata"))
            if metadata != {"version": STORE_VERSION, "order_authority": ORDER_AUTHORITY}:
                raise ValueError("V5_SHADOW_REPLAY_LEDGER_CONTRACT_MISMATCH")

    def append(self, outcome: ShadowReplayOutcome) -> str:
        if (not isinstance(outcome, ShadowReplayOutcome)
                or outcome.order_authority != ORDER_AUTHORITY
                or outcome.training_label is not None
                or outcome.fees_adjusted_r is not None
                or outcome.status not in ("OBSERVED_GROSS_ONLY", "UNSCORABLE")
                or (outcome.status == "OBSERVED_GROSS_ONLY") != (outcome.gross_r is not None)
                or len(outcome.quote_path_digest) != 64
                or any(c not in "0123456789abcdef" for c in outcome.quote_path_digest)
                or (outcome.gross_r is not None and not math.isfinite(outcome.gross_r))):
            raise ValueError("V5_SHADOW_REPLAY_OUTCOME_INVALID")
        payload = asdict(outcome)
        raw = _canonical(payload)
        digest = _digest(payload)
        with sqlite3.connect(str(self.path), timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO v5_shadow_replay_outcomes VALUES(?,?,?,?,?)",
                (outcome.decision_id, outcome.sample_batch_digest,
                 outcome.decision_batch_digest, digest, raw),
            )
            saved = db.execute(
                "SELECT outcome_digest,payload_json FROM v5_shadow_replay_outcomes WHERE decision_id=?",
                (outcome.decision_id,),
            ).fetchone()
            if saved != (digest, raw):
                raise ValueError("V5_SHADOW_REPLAY_DECISION_ID_COLLISION")
        return digest

    def rows(self) -> tuple[dict, ...]:
        if not self.path.is_file():
            return ()
        with sqlite3.connect(str(self.path)) as db:
            stored = db.execute(
                "SELECT outcome_digest,payload_json FROM v5_shadow_replay_outcomes ORDER BY decision_id"
            ).fetchall()
        rows = []
        for digest, raw in stored:
            payload = json.loads(raw)
            if _digest(payload) != digest:
                raise ValueError("V5_SHADOW_REPLAY_OUTCOME_DIGEST_INVALID")
            rows.append(payload)
        return tuple(rows)

    def status(self) -> dict[str, int | str]:
        return {"outcomes": len(self.rows()), "order_authority": ORDER_AUTHORITY}

    def submit_order(self, *_args, **_kwargs):
        raise RuntimeError("V5_SHADOW_REPLAY_STORE_HAS_NO_ORDER_AUTHORITY")


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_REJECTED_SHADOW_REPLAY_HAS_NO_ORDER_AUTHORITY")
