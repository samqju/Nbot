"""V6 application orchestration: capture, classify, decide, persist, then publish."""

from dataclasses import dataclass
from decimal import Decimal

from .clock import as_utc
from .config import AppConfig
from .context import ContextPolicy, MarketContext, classify_market_context
from .decision import Decision, DecisionCycleResult, build_decision_cycle
from .domain import RecordEnvelope
from .evidence import EvidenceStore
from .identity import stable_id
from .market import BinancePublicMarketAdapter, BookQuote, MarketSnapshot
from .paper import (
    ExitReason, FundingEvidence, PaperEngine, PaperExecutionPolicy, PaperTrade,
)


@dataclass(frozen=True, slots=True)
class ObservationCycle:
    snapshot: MarketSnapshot
    context: MarketContext
    decisions: DecisionCycleResult


class V6Application:
    """Single-process composition root for the M1 public-data-to-paper workflow."""

    def __init__(
        self,
        config: AppConfig,
        evidence_store: EvidenceStore,
        market_adapter: BinancePublicMarketAdapter | None = None,
        context_policy: ContextPolicy = ContextPolicy(),
    ) -> None:
        self.config = config
        self.evidence_store = evidence_store
        self.market_adapter = market_adapter or BinancePublicMarketAdapter(config.market)
        self.context_policy = context_policy
        self.config_digest = config.digest()
        self._paper_engine: PaperEngine | None = None
        self._paper_policy_digest: str | None = None

    def _snapshot_record(self, snapshot: MarketSnapshot) -> RecordEnvelope:
        payload = {
            "snapshot_id": snapshot.snapshot_id,
            "source_digest": snapshot.source_digest,
            "exchange_time_ms": snapshot.exchange_time_ms,
            "local_receive_time": as_utc(snapshot.local_receive_time).isoformat(),
            "coverage": {
                "status": snapshot.coverage.status.value,
                "expected_count": snapshot.coverage.expected_count,
                "received_count": snapshot.coverage.received_count,
                "valid_count": snapshot.coverage.valid_count,
                "stale_count": snapshot.coverage.stale_count,
                "invalid_count": snapshot.coverage.invalid_count,
                "missing_symbols": list(snapshot.coverage.missing_symbols),
                "duplicate_symbols": list(snapshot.coverage.duplicate_symbols),
                "unexpected_symbols": list(snapshot.coverage.unexpected_symbols),
                "invalid_ticker_rows": snapshot.coverage.invalid_ticker_rows,
                "missing_quote_symbols": list(snapshot.coverage.missing_quote_symbols),
                "duplicate_quote_symbols": list(snapshot.coverage.duplicate_quote_symbols),
                "unexpected_quote_symbols": list(snapshot.coverage.unexpected_quote_symbols),
                "stale_quote_count": snapshot.coverage.stale_quote_count,
                "invalid_quote_count": snapshot.coverage.invalid_quote_count,
                "invalid_quote_rows": snapshot.coverage.invalid_quote_rows,
            },
            "eligible_symbols": [
                {
                    "symbol": item.symbol,
                    "base_asset": item.base_asset,
                    "quote_asset": item.quote_asset,
                    "margin_asset": item.margin_asset,
                    "onboard_date_ms": item.onboard_date_ms,
                    "delivery_date_ms": item.delivery_date_ms,
                    "price_tick_size": str(item.price_tick_size),
                    "quantity_step_size": str(item.quantity_step_size),
                    "minimum_quantity": str(item.minimum_quantity),
                    "market_quantity_step_size": str(item.market_quantity_step_size),
                    "market_minimum_quantity": str(item.market_minimum_quantity),
                }
                for item in snapshot.eligible_symbols
            ],
            "excluded_symbols": [
                {"symbol": item.symbol, "reason_code": item.reason_code}
                for item in snapshot.excluded_symbols
            ],
            "observations": [
                {
                    "symbol": item.symbol,
                    "status": item.status.value,
                    "reason_code": item.reason_code,
                    "ticker": None if item.ticker is None else {
                        "last_price": str(item.ticker.last_price),
                        "quote_volume": str(item.ticker.quote_volume),
                        "price_change_percent": str(item.ticker.price_change_percent),
                        "close_time_ms": item.ticker.close_time_ms,
                    },
                    "quote": None if item.quote is None else {
                        "bid_price": str(item.quote.bid_price),
                        "bid_quantity": str(item.quote.bid_quantity),
                        "ask_price": str(item.quote.ask_price),
                        "ask_quantity": str(item.quote.ask_quantity),
                        "time_ms": item.quote.time_ms,
                    },
                }
                for item in snapshot.observations
            ],
            "error": snapshot.error,
        }
        return RecordEnvelope(
            record_id=stable_id("v6-evidence", "market.snapshot", snapshot.snapshot_id),
            record_type="market.snapshot",
            schema_version=1,
            occurred_at=snapshot.local_receive_time,
            payload=payload,
            config_digest=self.config_digest,
        )

    def _context_record(self, context: MarketContext) -> RecordEnvelope:
        payload = {
            "context_id": context.context_id,
            "source_snapshot_id": context.source_snapshot_id,
            "source_digest": context.source_digest,
            "policy_version": context.policy_version,
            "quality": context.quality.value,
            "btc_regime": context.btc_regime.value,
            "broad_market_regime": context.broad_market_regime.value,
            "btc_change_percent": str(context.btc_change_percent) if context.btc_change_percent is not None else None,
            "positive_symbols": context.positive_symbols,
            "negative_symbols": context.negative_symbols,
            "flat_symbols": context.flat_symbols,
            "breadth_fraction": str(context.breadth_fraction) if context.breadth_fraction is not None else None,
            "reason_codes": list(context.reason_codes),
        }
        return RecordEnvelope(
            record_id=stable_id("v6-evidence", "market.context", context.context_id),
            record_type="market.context",
            schema_version=1,
            occurred_at=context.as_of,
            payload=payload,
            config_digest=self.config_digest,
        )

    def _decision_record(self, decision: Decision) -> RecordEnvelope:
        payload = {
            "decision_id": decision.decision_id,
            "scan_id": decision.scan_id,
            "decision_time": as_utc(decision.decision_time).isoformat(),
            "exchange_time_ms": decision.exchange_time_ms,
            "symbol": decision.symbol,
            "side": decision.side.value,
            "status": decision.status.value,
            "score": str(decision.score) if decision.score is not None else None,
            "rank": decision.rank,
            "reason_codes": list(decision.reason_codes),
            "context_id": decision.context_id,
            "btc_regime": decision.btc_regime.value,
            "broad_market_regime": decision.broad_market_regime.value,
            "price_change_percent": str(decision.price_change_percent) if decision.price_change_percent is not None else None,
            "quote_volume_usdt": str(decision.quote_volume_usdt) if decision.quote_volume_usdt is not None else None,
            "source_digest": decision.source_digest,
            "policy_version": decision.policy_version,
        }
        return RecordEnvelope(
            record_id=decision.decision_id,
            record_type="market.decision",
            schema_version=1,
            occurred_at=decision.decision_time,
            payload=payload,
            config_digest=self.config_digest,
        )

    def _shortlist_record(self, cycle: DecisionCycleResult, occurred_at) -> RecordEnvelope:
        payload = {
            "scan_id": cycle.scan_id,
            "context_id": cycle.context_id,
            "policy_version": cycle.policy_version,
            "selected_count": cycle.selected_count,
            "rejected_count": cycle.rejected_count,
            "unscorable_count": cycle.unscorable_count,
            "shortlist": [
                {
                    "symbol": item.symbol,
                    "side": item.side.value,
                    "decision_id": item.decision_id,
                    "rank": item.rank,
                    "score": str(item.score),
                }
                for item in cycle.shortlist
            ],
        }
        return RecordEnvelope(
            record_id=stable_id("v6-evidence", "market.shortlist", cycle.scan_id, cycle.policy_version),
            record_type="market.shortlist",
            schema_version=1,
            occurred_at=occurred_at,
            payload=payload,
            config_digest=self.config_digest,
        )

    def run_observation_cycle(self) -> ObservationCycle:
        """Persist the snapshot, context, and every side decision before returning the shortlist."""
        snapshot = self.market_adapter.capture_snapshot()
        self.evidence_store.append(self._snapshot_record(snapshot))

        context = classify_market_context(snapshot, self.context_policy)
        self.evidence_store.append(self._context_record(context))

        decisions = build_decision_cycle(snapshot, context, self.config.decision)
        for decision in decisions.decisions:
            self.evidence_store.append(self._decision_record(decision))

        # This record is deliberately last: a shortlist is not published before all decisions are durable.
        self.evidence_store.append(self._shortlist_record(decisions, snapshot.local_receive_time))
        return ObservationCycle(snapshot, context, decisions)

    def paper_engine(self, policy: PaperExecutionPolicy) -> PaperEngine:
        """Return the app-owned paper book, restoring it from evidence on first use."""
        if self._paper_engine is None:
            self._paper_engine = PaperEngine.restore_from_store(
                self.config.paper, policy, self.config_digest, self.evidence_store
            )
            self._paper_policy_digest = policy.digest
        elif self._paper_policy_digest != policy.digest:
            raise ValueError("execution policy changed while a paper book is active; restart and review required")
        return self._paper_engine

    def open_selected_paper_trade(
        self,
        cycle: ObservationCycle,
        decision_id: str,
        stop_price: Decimal,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        decision = next(
            (item for item in cycle.decisions.decisions if item.decision_id == decision_id),
            None,
        )
        if decision is None:
            raise ValueError("decision does not belong to this observation cycle")
        market_symbol = next(
            (item for item in cycle.snapshot.eligible_symbols if item.symbol == decision.symbol),
            None,
        )
        observation = next(
            (item for item in cycle.snapshot.observations if item.symbol == decision.symbol),
            None,
        )
        if market_symbol is None or observation is None or observation.quote is None:
            raise ValueError("selected decision has no complete exchange rules and executable quote")
        if cycle.snapshot.exchange_time_ms is None:
            raise ValueError("snapshot has no trustworthy exchange time")
        return self.paper_engine(policy).open_trade(
            decision, market_symbol, observation.quote, stop_price, cycle.snapshot.exchange_time_ms
        )

    def close_paper_trade(
        self,
        trade_id: str,
        quote: BookQuote,
        exit_time_ms: int,
        funding: FundingEvidence,
        exit_reason: ExitReason,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        return self.paper_engine(policy).close_trade(
            trade_id, quote, exit_time_ms, funding, exit_reason
        )

    def evaluate_paper_stop(
        self,
        trade_id: str,
        quote: BookQuote,
        reference_time_ms: int,
        funding: FundingEvidence,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        return self.paper_engine(policy).evaluate_stop(
            trade_id, quote, reference_time_ms, funding
        )
