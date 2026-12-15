"""V6 application orchestration: capture, classify, decide, persist, then publish."""

from dataclasses import dataclass
import logging
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import time

from .clock import as_utc, utc_now
from .config import AppConfig
from .context import ContextPolicy, MarketContext, classify_market_context
from .decision import Decision, DecisionCycleResult, build_decision_cycle
from .domain import DataStatus, RecordEnvelope
from .evidence import EvidenceStore
from .identity import stable_id
from .market import (
    AggregateTradeEvent, AggregateTradeHistorySnapshot, AggregateTradeTracker,
    BinanceBookTickerStreamClient, BinanceFundingAdapter, BinancePublicMarketAdapter,
    BookQuote, CandleSnapshot, CompletedCandle, MarketDataError, MarketSnapshot,
    MarketStreamBook, MarketStreamState, UrllibJsonTransport,
)
from .structure import StructureEvidence, StructurePolicy, StructureScanner
from .paper import (
    ExitReason, FundingEvidence, FundingEvent, PaperEngine, PaperExecutionPolicy, PaperTrade, PaperTradeRejected,
)


LOG = logging.getLogger("nbot.app")


@dataclass(frozen=True, slots=True)
class ObservationCycle:
    snapshot: MarketSnapshot
    context: MarketContext
    decisions: DecisionCycleResult
    candle_snapshots: tuple[CandleSnapshot, ...]
    structure_evidence: tuple[StructureEvidence, ...] = ()


class V6Application:
    """Single-process composition root for the M1 public-data-to-paper workflow."""

    def __init__(
        self,
        config: AppConfig,
        evidence_store: EvidenceStore,
        market_adapter: BinancePublicMarketAdapter | None = None,
        context_policy: ContextPolicy = ContextPolicy(),
        funding_adapter: BinanceFundingAdapter | None = None,
    ) -> None:
        self.config = config
        self.evidence_store = evidence_store
        self.market_adapter = market_adapter or BinancePublicMarketAdapter(config.market)
        self.funding_adapter = funding_adapter or BinanceFundingAdapter(
            transport=UrllibJsonTransport(config.market.request_timeout_seconds),
            timeout_seconds=config.market.request_timeout_seconds,
            max_retries=config.market.max_retries,
        )
        self.context_policy = context_policy
        if not config.market.full_structure_intervals:
            raise ValueError("the application requires full-universe structure intervals")
        self.structure_scanner = StructureScanner(StructurePolicy(
            required_intervals=config.market.full_structure_intervals,
            deep_intervals=config.market.deep_structure_intervals,
        ))
        self._candle_cache: dict[tuple[str, str], tuple[CandleSnapshot, str]] = {}
        self.market_stream = MarketStreamBook(
            config.market.max_active_stream_symbols,
            config.market.freshness_limit_seconds * 1000,
        )
        self.trade_stream = AggregateTradeTracker(
            config.market.max_active_stream_symbols,
            config.market.freshness_limit_seconds * 1000,
        )
        self.config_digest = config.digest()
        self._paper_engine: PaperEngine | None = None
        self._paper_policy_digest: str | None = None
        self.progress_callback = None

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

    def _candle_record(self, snapshot: CandleSnapshot) -> RecordEnvelope:
        payload = {
            "candle_snapshot_id": snapshot.snapshot_id,
            "symbol": snapshot.symbol,
            "interval": snapshot.interval,
            "as_of_ms": snapshot.as_of_ms,
            "received_at": as_utc(snapshot.received_at).isoformat(),
            "status": snapshot.status.value,
            "forming_candle_count": snapshot.forming_candle_count,
            "source_digest": snapshot.source_digest,
            "error": snapshot.error,
            "candles": [
                {
                    "open_time_ms": item.open_time_ms,
                    "close_time_ms": item.close_time_ms,
                    "open": str(item.open_price),
                    "high": str(item.high_price),
                    "low": str(item.low_price),
                    "close": str(item.close_price),
                    "base_volume": str(item.base_volume),
                    "quote_volume": str(item.quote_volume),
                    "trade_count": item.trade_count,
                    "taker_buy_base_volume": str(item.taker_buy_base_volume),
                    "taker_buy_quote_volume": str(item.taker_buy_quote_volume),
                }
                for item in snapshot.candles
            ],
        }
        return RecordEnvelope(
            record_id=stable_id("v6-evidence", "market.candles", snapshot.snapshot_id),
            record_type="market.candles",
            schema_version=1,
            occurred_at=snapshot.received_at,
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
            "source_record_ids": list(decision.source_record_ids),
            "structure_evidence_id": decision.structure_evidence_id,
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

    def _deep_candidate_symbols(self, snapshot: MarketSnapshot) -> tuple[str, ...]:
        limit = self.config.market.deep_candidate_limit
        if limit == 0:
            return ()
        observations = {item.symbol: item for item in snapshot.observations}
        ranked = []
        for eligible in snapshot.eligible_symbols:
            observation = observations.get(eligible.symbol)
            if (
                observation is None or observation.status != DataStatus.COMPLETE
                or observation.ticker is None or observation.quote is None
            ):
                continue
            ticker, quote = observation.ticker, observation.quote
            if ticker.quote_volume < self.config.decision.minimum_quote_volume_usdt:
                continue
            mid = (quote.bid_price + quote.ask_price) / Decimal("2")
            if mid <= 0 or quote.ask_price <= quote.bid_price:
                continue
            spread_bps = (quote.ask_price - quote.bid_price) / mid * Decimal("10000")
            depth_usdt = (
                quote.bid_price * quote.bid_quantity
                + quote.ask_price * quote.ask_quantity
            )
            # Non-directional capacity score: volume and depth, penalized by spread.
            quality = (ticker.quote_volume + depth_usdt) / (Decimal("1") + spread_bps)
            ranked.append((quality, depth_usdt, eligible.symbol))
        ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return tuple(item[2] for item in ranked[:limit])

    @staticmethod
    def _interval_ms(interval: str) -> int:
        values = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}
        if interval not in values:
            raise ValueError(f"unsupported candle interval: {interval}")
        return values[interval]

    @staticmethod
    def _candle_cache_payload(snapshot: CandleSnapshot, record_id: str) -> dict[str, object]:
        return {
            "record_id": record_id,
            "snapshot_id": snapshot.snapshot_id,
            "symbol": snapshot.symbol,
            "interval": snapshot.interval,
            "as_of_ms": snapshot.as_of_ms,
            "received_at": as_utc(snapshot.received_at).isoformat(),
            "status": snapshot.status.value,
            "forming_candle_count": snapshot.forming_candle_count,
            "source_digest": snapshot.source_digest,
            "error": snapshot.error,
            "candles": [{
                "open_time_ms": item.open_time_ms,
                "close_time_ms": item.close_time_ms,
                "open_price": str(item.open_price),
                "high_price": str(item.high_price),
                "low_price": str(item.low_price),
                "close_price": str(item.close_price),
                "base_volume": str(item.base_volume),
                "quote_volume": str(item.quote_volume),
                "trade_count": item.trade_count,
                "taker_buy_base_volume": str(item.taker_buy_base_volume),
                "taker_buy_quote_volume": str(item.taker_buy_quote_volume),
            } for item in snapshot.candles],
        }

    @staticmethod
    def _candle_from_cache(payload: dict[str, object]) -> CandleSnapshot:
        rows = payload.get("candles")
        if not isinstance(rows, list):
            raise ValueError("cached candle rows are invalid")
        candles = tuple(CompletedCandle(
            open_time_ms=int(row["open_time_ms"]),
            close_time_ms=int(row["close_time_ms"]),
            open_price=Decimal(row["open_price"]),
            high_price=Decimal(row["high_price"]),
            low_price=Decimal(row["low_price"]),
            close_price=Decimal(row["close_price"]),
            base_volume=Decimal(row["base_volume"]),
            quote_volume=Decimal(row["quote_volume"]),
            trade_count=int(row["trade_count"]),
            taker_buy_base_volume=Decimal(row["taker_buy_base_volume"]),
            taker_buy_quote_volume=Decimal(row["taker_buy_quote_volume"]),
        ) for row in rows)
        return CandleSnapshot(
            snapshot_id=str(payload["snapshot_id"]),
            symbol=str(payload["symbol"]),
            interval=str(payload["interval"]),
            as_of_ms=int(payload["as_of_ms"]),
            received_at=as_utc(datetime.fromisoformat(str(payload["received_at"]))),
            status=DataStatus(str(payload["status"])),
            candles=candles,
            forming_candle_count=int(payload["forming_candle_count"]),
            source_digest=str(payload["source_digest"]),
            error=payload.get("error"),
        )

    def _candle_limit_for_interval(self, interval: str) -> int:
        # Bounded history windows: 4h/12h/24h/72h/10d respectively.
        limits = {"1m": 240, "5m": 144, "15m": 96, "1h": 72, "4h": 60}
        requested = limits.get(interval, self.config.market.candle_history_limit)
        return min(1500, max(2, requested))

    def _fetch_or_reuse_candle(
        self, symbol: str, interval: str, as_of_ms: int
    ) -> tuple[CandleSnapshot, str]:
        key = (symbol, interval)
        interval_ms = self._interval_ms(interval)
        expected_last_close = (as_of_ms // interval_ms) * interval_ms - 1
        cached = self._candle_cache.get(key)
        if cached is None:
            payload = self.evidence_store.get_candle_cache(symbol, interval)
            if payload is not None:
                try:
                    cached = (self._candle_from_cache(payload), str(payload["record_id"]))
                    self._candle_cache[key] = cached
                except (KeyError, TypeError, ValueError):
                    cached = None
        if cached is not None:
            cached_snapshot, cached_record_id = cached
            if (
                cached_snapshot.status == DataStatus.COMPLETE
                and cached_snapshot.as_of_ms <= as_of_ms
                and cached_snapshot.candles
                and cached_snapshot.candles[-1].close_time_ms == expected_last_close
            ):
                return cached_snapshot, cached_record_id

        candle_snapshot = self.market_adapter.fetch_completed_klines(
            symbol, interval, as_of_ms, self._candle_limit_for_interval(interval),
        )
        record = self._candle_record(candle_snapshot)
        self.evidence_store.append(record)
        if (
            candle_snapshot.status == DataStatus.COMPLETE
            and candle_snapshot.candles
            and candle_snapshot.candles[-1].close_time_ms == expected_last_close
        ):
            self._candle_cache[key] = (candle_snapshot, record.record_id)
            self.evidence_store.put_candle_cache(
                symbol, interval,
                self._candle_cache_payload(candle_snapshot, record.record_id),
                candle_snapshot.candles[-1].close_time_ms,
                int(as_utc(candle_snapshot.received_at).timestamp() * 1000),
            )
        else:
            self._candle_cache.pop(key, None)
        return candle_snapshot, record.record_id

    def _fetch_or_reuse_candles(
        self, requests: list[tuple[str, str]], as_of_ms: int
    ) -> dict[tuple[str, str], tuple[CandleSnapshot, str]]:
        """Reuse durable snapshots and fetch only missing/stale windows with bounded concurrency."""
        resolved: dict[tuple[str, str], tuple[CandleSnapshot, str]] = {}
        missing: list[tuple[str, str]] = []
        for symbol, interval in requests:
            key = (symbol, interval)
            interval_ms = self._interval_ms(interval)
            expected_last_close = (as_of_ms // interval_ms) * interval_ms - 1
            cached = self._candle_cache.get(key)
            if cached is None:
                payload = self.evidence_store.get_candle_cache(symbol, interval)
                if payload is not None:
                    try:
                        cached = (self._candle_from_cache(payload), str(payload["record_id"]))
                        self._candle_cache[key] = cached
                    except (KeyError, TypeError, ValueError):
                        cached = None
            if cached is not None:
                snapshot, record_id = cached
                if (
                    snapshot.status == DataStatus.COMPLETE
                    and snapshot.as_of_ms <= as_of_ms
                    and snapshot.candles
                    and snapshot.candles[-1].close_time_ms == expected_last_close
                ):
                    resolved[key] = (snapshot, record_id)
                    continue
            missing.append(key)

        fetched: dict[tuple[str, str], CandleSnapshot] = {}
        if missing:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="nbot-candles") as pool:
                futures = {}
                for index, (symbol, interval) in enumerate(missing):
                    future = pool.submit(
                        self.market_adapter.fetch_completed_klines,
                        symbol, interval, as_of_ms, self._candle_limit_for_interval(interval),
                    )
                    futures[future] = (symbol, interval)
                    # Eight request starts/second; with the selected limits this stays
                    # comfortably below the USD-M REST request-weight budget.
                    if index + 1 < len(missing):
                        time.sleep(0.125)
                completed = 0
                for future in as_completed(futures):
                    key = futures[future]
                    fetched[key] = future.result()
                    completed += 1
                    if self.progress_callback is not None:
                        self.progress_callback(completed, len(missing))

        # Persist in deterministic symbol/interval request order, never from worker threads.
        for key in missing:
            snapshot = fetched[key]
            record = self._candle_record(snapshot)
            self.evidence_store.append(record)
            interval_ms = self._interval_ms(key[1])
            expected_last_close = (as_of_ms // interval_ms) * interval_ms - 1
            if (
                snapshot.status == DataStatus.COMPLETE
                and snapshot.candles
                and snapshot.candles[-1].close_time_ms == expected_last_close
            ):
                self._candle_cache[key] = (snapshot, record.record_id)
                self.evidence_store.put_candle_cache(
                    key[0], key[1],
                    self._candle_cache_payload(snapshot, record.record_id),
                    snapshot.candles[-1].close_time_ms,
                    int(as_utc(snapshot.received_at).timestamp() * 1000),
                )
            else:
                self._candle_cache.pop(key, None)
            resolved[key] = (snapshot, record.record_id)
        return resolved

    def _capture_predecision_evidence(
        self, snapshot: MarketSnapshot
    ) -> tuple[tuple[CandleSnapshot, ...], dict[str, StructureEvidence], datetime]:
        decision_time = as_utc(snapshot.local_receive_time)
        snapshots_by_symbol: dict[str, dict[str, CandleSnapshot]] = {}
        record_ids_by_symbol: dict[str, dict[str, str]] = {}
        captured: list[CandleSnapshot] = []
        if snapshot.exchange_time_ms is not None:
            deep_symbols = set(self._deep_candidate_symbols(snapshot))
            requests: list[tuple[str, str]] = []
            intervals_by_symbol: dict[str, list[str]] = {}
            for eligible in snapshot.eligible_symbols:
                intervals = list(self.config.market.full_structure_intervals)
                if eligible.symbol in deep_symbols:
                    intervals.extend(self.config.market.deep_structure_intervals)
                intervals_by_symbol[eligible.symbol] = intervals
                requests.extend((eligible.symbol, interval) for interval in intervals)
            fetched = self._fetch_or_reuse_candles(requests, snapshot.exchange_time_ms)
            for eligible in snapshot.eligible_symbols:
                symbol = eligible.symbol
                symbol_snapshots: dict[str, CandleSnapshot] = {}
                symbol_record_ids: dict[str, str] = {}
                for interval in intervals_by_symbol[symbol]:
                    candle_snapshot, record_id = fetched[(symbol, interval)]
                    symbol_snapshots[interval] = candle_snapshot
                    symbol_record_ids[interval] = record_id
                    captured.append(candle_snapshot)
                    if as_utc(candle_snapshot.received_at) > decision_time:
                        decision_time = as_utc(candle_snapshot.received_at)
                snapshots_by_symbol[symbol] = symbol_snapshots
                record_ids_by_symbol[symbol] = symbol_record_ids

        decision_time_ms = int(decision_time.timestamp() * 1000)
        evidence_by_symbol: dict[str, StructureEvidence] = {}
        for eligible in snapshot.eligible_symbols:
            symbol = eligible.symbol
            evidence = self.structure_scanner.analyze(
                symbol,
                snapshots_by_symbol.get(symbol, {}),
                record_ids_by_symbol.get(symbol, {}),
                decision_time_ms,
            )
            self.evidence_store.append(evidence.to_record_envelope(self.config_digest))
            evidence_by_symbol[symbol] = evidence
        return tuple(captured), evidence_by_symbol, decision_time

    def run_observation_cycle(self) -> ObservationCycle:
        """Capture all required pre-decision evidence before persisting side decisions."""
        snapshot = self.market_adapter.capture_snapshot()
        self.evidence_store.append(self._snapshot_record(snapshot))

        context = classify_market_context(
            snapshot, self.context_policy, self.config.scan.minimum_coverage_fraction
        )
        self.evidence_store.append(self._context_record(context))

        candle_snapshots, structure_by_symbol, decision_time = self._capture_predecision_evidence(snapshot)
        decisions = build_decision_cycle(
            snapshot, context, self.config.decision, structure_by_symbol, decision_time,
        )
        for decision in decisions.decisions:
            self.evidence_store.append(self._decision_record(decision))

        # Publish only after every LONG/SHORT decision and its evidence have been persisted.
        self.evidence_store.append(self._shortlist_record(decisions, decision_time))
        return ObservationCycle(
            snapshot, context, decisions, candle_snapshots,
            tuple(structure_by_symbol[key] for key in sorted(structure_by_symbol)),
        )

    def activate_stream_shortlist(self, cycle: ObservationCycle) -> bool:
        """Restrict stream state to open paper positions and reconcile via REST."""
        symbols = list(dict.fromkeys(
            trade.symbol for trade in (
                self._paper_engine.open_trades if self._paper_engine is not None else ()
            )
        ))[:20]
        if not symbols:
            self.market_stream.set_active_symbols(())
            self.trade_stream.set_active_symbols(())
            self.flush_stream_quote_windows(self.market_adapter.current_time_ms())
            return False
        self.market_stream.set_active_symbols(symbols)
        self.trade_stream.set_active_symbols(symbols)
        self.flush_stream_quote_windows(self.market_adapter.current_time_ms())
        if cycle.snapshot.exchange_time_ms is None:
            return False
        return self.market_stream.reconcile(
            cycle.snapshot,
            self.market_adapter.current_time_ms(),
        )

    def flush_stream_quote_windows(
        self,
        now_ms: int,
        finalize_symbols: tuple[str, ...] | list[str] = (),
        reason_code: str | None = None,
    ) -> RecordEnvelope | None:
        """Persist compact completed quote windows; raw WSS updates stay in bounded RAM only."""
        windows = self.market_stream.flush_quote_windows(
            now_ms, finalize_symbols=finalize_symbols, reason_code=reason_code,
        )
        if not windows:
            return None
        ordered = tuple(sorted(
            windows, key=lambda item: (item.window_start_ms, item.symbol),
        ))
        record_id = stable_id(
            "v6-evidence", "market.stream_quote_window.batch",
            *(
                f"{item.symbol}:{item.window_start_ms}:{item.stream_generation}:{item.source_digest}:{int(item.complete)}"
                for item in ordered
            ),
        )
        record = RecordEnvelope(
            record_id=record_id,
            record_type="market.stream_quote_window",
            schema_version=1,
            occurred_at=datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=now_ms),
            payload={
                "as_of_ms": now_ms,
                "window_count": len(ordered),
                "windows": [{
                    "symbol": item.symbol,
                    "stream_generation": item.stream_generation,
                    "window_start_ms": item.window_start_ms,
                    "window_end_ms": item.window_end_ms,
                    "first_event_time_ms": item.first_event_time_ms,
                    "last_event_time_ms": item.last_event_time_ms,
                    "first_update_id": item.first_update_id,
                    "last_update_id": item.last_update_id,
                    "update_count": item.update_count,
                    "bid_open": str(item.bid_open),
                    "bid_high": str(item.bid_high),
                    "bid_low": str(item.bid_low),
                    "bid_close": str(item.bid_close),
                    "ask_open": str(item.ask_open),
                    "ask_high": str(item.ask_high),
                    "ask_low": str(item.ask_low),
                    "ask_close": str(item.ask_close),
                    "minimum_spread_bps": str(item.minimum_spread_bps),
                    "maximum_spread_bps": str(item.maximum_spread_bps),
                    "minimum_bid_quantity": str(item.minimum_bid_quantity),
                    "maximum_bid_quantity": str(item.maximum_bid_quantity),
                    "minimum_ask_quantity": str(item.minimum_ask_quantity),
                    "maximum_ask_quantity": str(item.maximum_ask_quantity),
                    "source_digest": item.source_digest,
                    "complete": item.complete,
                    "reason_code": item.reason_code,
                } for item in ordered],
            },
            config_digest=self.config_digest,
        )
        try:
            self.evidence_store.append(record)
        except Exception:
            self.market_stream.restore_completed_quote_windows(ordered)
            raise
        return record

    def mark_market_stream_disconnected(self) -> None:
        self.market_stream.mark_disconnected()
        self.trade_stream.mark_disconnected()
        self.flush_stream_quote_windows(
            int(utc_now().timestamp() * 1000),
            reason_code="CONNECTION_DISCONNECTED",
        )

    def ingest_market_stream_event(self, payload: object, now_ms: int):
        """Update bounded in-memory stream state; raw WSS ticks are intentionally not persisted."""
        if not isinstance(payload, dict):
            raise MarketDataError("market stream payload must be an object")
        try:
            if payload.get("e") == "bookTicker":
                event = MarketStreamBook.parse_payload(payload)
                state = self.market_stream.ingest(event, now_ms)
                self.flush_stream_quote_windows(now_ms)
                return state
            if payload.get("e") == "aggTrade":
                event = AggregateTradeTracker.parse_payload(payload, now_ms)
                state = self.trade_stream.ingest(event, now_ms)
                self.flush_stream_quote_windows(now_ms)
                return state
            raise MarketDataError("unsupported market stream event type")
        except Exception:
            self.mark_market_stream_disconnected()
            raise

    def _aggregate_trade_history_record(self, history: AggregateTradeHistorySnapshot) -> RecordEnvelope:
        """Persist backfill coverage/lineage only, never the raw aggregate-trade tape."""
        payload = {
            "symbol": history.symbol,
            "as_of_ms": history.as_of_ms,
            "start_time_ms": history.start_time_ms,
            "from_id": history.from_id,
            "status": history.status.value,
            "source_digest": history.source_digest,
            "error": history.error,
            "received_at": as_utc(history.received_at).isoformat(),
            "event_count": len(history.events),
            "first_aggregate_trade_id": (
                history.events[0].aggregate_trade_id if history.events else None
            ),
            "last_aggregate_trade_id": (
                history.events[-1].aggregate_trade_id if history.events else None
            ),
            "first_trade_time_ms": (
                history.events[0].trade_time_ms if history.events else None
            ),
            "last_trade_time_ms": (
                history.events[-1].trade_time_ms if history.events else None
            ),
        }
        return RecordEnvelope(
            record_id=stable_id(
                "v6-evidence", "market.aggregate_trade_backfill", history.symbol,
                str(history.as_of_ms), str(history.from_id), history.source_digest,
            ),
            record_type="market.aggregate_trade_backfill",
            schema_version=1,
            occurred_at=history.received_at,
            payload=payload,
            config_digest=self.config_digest,
        )

    def market_stream_quote(self, symbol: str, now_ms: int) -> BookQuote | None:
        return self.market_stream.quote_for(symbol, now_ms)

    async def run_market_stream(
        self,
        cycle: ObservationCycle,
        stop_event: asyncio.Event,
        client: BinanceBookTickerStreamClient | None = None,
        max_reconnects: int | None = None,
        now_ms_fn=None,
        on_quote=None,
    ) -> None:
        """Run open-position bookTicker streams; reconnects reconcile a REST snapshot."""
        # WSS is reserved exclusively for existing open paper positions.
        # Candidate entries use one-shot REST bookTicker requests instead.
        open_symbols = (
            [trade.symbol for trade in self._paper_engine.open_trades]
            if self._paper_engine is not None else []
        )
        symbols = list(dict.fromkeys(open_symbols))[:20]
        if not symbols:
            raise MarketDataError("cannot start a market stream without open paper positions")
        self.market_stream.set_active_symbols(symbols)
        self.trade_stream.set_active_symbols(symbols)
        stream_client = client or BinanceBookTickerStreamClient(stream_types=("bookTicker",))

        def current_time_ms() -> int:
            if now_ms_fn is not None:
                return now_ms_fn()
            return self.market_adapter.current_time_ms()

        def on_disconnect(error) -> None:
            self.mark_market_stream_disconnected()
            if error is None:
                LOG.info("position WebSocket stream stopped")
            else:
                LOG.warning(
                    "position WebSocket disconnected; reconnect will be attempted: %s: %s",
                    type(error).__name__, error,
                )

        async def on_reconnect() -> bool:
            # Reconcile only the symbols with open positions. A full-universe
            # scan is unrelated to restoring executable quotes and can pause
            # position protection when an unrelated market-data endpoint fails.
            quotes = await asyncio.to_thread(
                self.market_adapter.fetch_book_quotes, tuple(symbols)
            )
            if not self.market_stream.reconcile_quotes(
                quotes, current_time_ms(), snapshot_id="position-wss-reconnect",
            ):
                return False
            # Position protection depends only on executable book quotes.
            # Aggregate-trade history is research evidence and must never gate
            # the safety-critical bookTicker subscription/reconnect path.
            LOG.info(
                "position WSS connected; book quotes reconciled symbols=%s",
                ",".join(sorted(symbols)),
            )
            return True

        live_quote_symbols: set[str] = set()

        def on_event(payload):
            received_at_ms = current_time_ms()
            state = self.ingest_market_stream_event(payload, received_at_ms)
            if (
                payload.get("e") == "bookTicker"
                and getattr(state.status, "value", None) == "LIVE"
                and state.quote is not None
            ):
                if state.symbol not in live_quote_symbols:
                    live_quote_symbols.add(state.symbol)
                    LOG.info(
                        "position WSS first live quote received symbol=%s generation=%s",
                        state.symbol, state.generation,
                    )
                if on_quote is not None:
                    on_quote(state.quote, received_at_ms)
            return state

        try:
            await stream_client.run(
                symbols, on_event, on_reconnect, on_disconnect, stop_event,
                max_reconnects=max_reconnects,
            )
        finally:
            if stop_event.is_set():
                self.flush_stream_quote_windows(
                    current_time_ms(), finalize_symbols=tuple(symbols),
                    reason_code="STREAM_STOPPED",
                )
            else:
                self.mark_market_stream_disconnected()

    def paper_engine(self, policy: PaperExecutionPolicy) -> PaperEngine:
        """Return the app-owned paper book, restoring it from evidence on first use."""
        if self._paper_engine is None:
            self._paper_engine = PaperEngine.restore_from_store(
                self.config.paper, policy, self.config_digest, self.evidence_store,
                compatible_config_digests=(self.config.legacy_five_slot_paper_digest(),),
            )
            self._paper_policy_digest = policy.digest
        elif self._paper_policy_digest != policy.digest:
            raise ValueError("execution policy changed while a paper book is active; restart and review required")
        if self.evidence_store.safe_hold:
            self._paper_engine.enter_safe_hold()
        return self._paper_engine

    def open_selected_paper_trade(
        self,
        cycle: ObservationCycle,
        decision_id: str,
        stop_price: Decimal | None,
        policy: PaperExecutionPolicy,
        require_live_stream: bool = False,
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
        # Entries use a dedicated, symbol-specific REST book quote. A
        # shortlist snapshot may be minutes old by the time execution is
        # considered; never silently reuse that observation quote.
        executable_quote = self.market_adapter.fetch_book_quote(decision.symbol)
        reference_time_ms = self.market_adapter.current_time_ms()
        quote_snapshot_id = stable_id(
            "v6-evidence", "paper.entry_quote", decision.decision_id,
            str(executable_quote.time_ms), str(executable_quote.bid_price),
            str(executable_quote.ask_price),
        )
        self.evidence_store.append(RecordEnvelope(
            record_id=quote_snapshot_id,
            record_type="market.snapshot",
            schema_version=1,
            occurred_at=datetime.fromtimestamp(
                executable_quote.time_ms / 1000, tz=timezone.utc
            ),
            payload={
                "snapshot_id": quote_snapshot_id,
                "source_digest": stable_id(
                    "v6-evidence", "paper.entry_quote.digest", decision.decision_id,
                    str(executable_quote.time_ms), str(executable_quote.bid_price),
                    str(executable_quote.ask_price),
                ),
                "exchange_time_ms": executable_quote.time_ms,
                "observations": [{
                    "symbol": decision.symbol,
                    "quote": {
                        "bid_price": str(executable_quote.bid_price),
                        "bid_quantity": str(executable_quote.bid_quantity),
                        "ask_price": str(executable_quote.ask_price),
                        "ask_quantity": str(executable_quote.ask_quantity),
                        "time_ms": executable_quote.time_ms,
                    },
                }],
            },
            config_digest=self.config_digest,
        ))
        if stop_price is None:
            evidence = next(
                (item for item in cycle.structure_evidence if item.symbol == decision.symbol),
                None,
            )
            if evidence is None:
                raise PaperTradeRejected("STRUCTURE_STOP_EVIDENCE_MISSING")
            # Freeze the protective level from the original decision snapshot.
            # The fresh execution quote is validated separately against that reference.
            reference_entry = (
                observation.quote.ask_price * (Decimal("1") + policy.adverse_slippage_fraction)
                if decision.side.value == "LONG"
                else observation.quote.bid_price * (Decimal("1") - policy.adverse_slippage_fraction)
            )
            try:
                stop_price = self.structure_scanner.derive_protective_stop(
                    evidence, decision.side, reference_entry, market_symbol.price_tick_size,
                )
            except ValueError as exc:
                raise PaperTradeRejected("STRUCTURAL_STOP_UNAVAILABLE") from exc
        trade = self.paper_engine(policy).open_trade(
            decision, market_symbol, executable_quote, stop_price, reference_time_ms,
            decision_reference_quote=observation.quote,
        )
        # Reconcile the newly opened position into the WSS subscription set.
        self.activate_stream_shortlist(cycle)
        return trade

    def record_paper_entry_skip(
        self, cycle: ObservationCycle, decision_id: str, reason_code: str,
        open_position_count: int | None = None,
    ) -> RecordEnvelope:
        """Persist an entry-attempt skip without rewriting the underlying market decision."""
        decision = next(
            (item for item in cycle.decisions.decisions if item.decision_id == decision_id),
            None,
        )
        if decision is None:
            raise ValueError("decision does not belong to this observation cycle")
        if not isinstance(reason_code, str) or not reason_code.strip():
            raise ValueError("paper entry skip reason must be explicit")
        recorded_at_ms = self.market_adapter.current_time_ms()
        record = RecordEnvelope(
            record_id=stable_id(
                "paper-entry-skipped", decision.decision_id, reason_code,
                str(recorded_at_ms),
            ),
            record_type="paper.entry.skipped",
            schema_version=1,
            occurred_at=datetime.fromtimestamp(recorded_at_ms / 1000, tz=timezone.utc),
            payload={
                "decision_id": decision.decision_id,
                "scan_id": decision.scan_id,
                "context_id": decision.context_id,
                "symbol": decision.symbol,
                "side": decision.side.value,
                "decision_status": decision.status.value,
                "entry_status": "SKIPPED",
                "reason_code": reason_code,
                "recorded_at_ms": recorded_at_ms,
                "open_position_count": open_position_count,
                "max_concurrent_positions": self.config.paper.max_concurrent_positions,
            },
            config_digest=self.config_digest,
        )
        self.evidence_store.append(record)
        return record

    def _paper_execution_quote_record(
        self, trade_id: str, quote: BookQuote, received_at_ms: int, purpose: str,
    ) -> RecordEnvelope:
        """Persist the exact executable book quote used for a paper lifecycle action."""
        if type(received_at_ms) is not int or received_at_ms < 0:
            raise ValueError("quote receive time must be a non-negative integer")
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError("paper quote purpose must be explicit")
        record_id = stable_id(
            "v6-evidence", "paper.execution_quote", trade_id, purpose,
            str(received_at_ms), str(quote.time_ms), str(quote.bid_price),
            str(quote.ask_price), str(quote.bid_quantity), str(quote.ask_quantity),
        )
        return RecordEnvelope(
            record_id=record_id,
            record_type="market.snapshot",
            schema_version=1,
            occurred_at=datetime.fromtimestamp(received_at_ms / 1000, tz=timezone.utc),
            payload={
                "snapshot_id": record_id,
                "source_digest": stable_id(
                    "v6-evidence", "paper.execution_quote.digest", trade_id,
                    purpose, str(quote.time_ms), str(quote.bid_price),
                    str(quote.ask_price), str(quote.bid_quantity), str(quote.ask_quantity),
                ),
                "exchange_time_ms": quote.time_ms,
                "observations": [{
                    "symbol": quote.symbol,
                    "status": "COMPLETE",
                    "quote": {
                        "bid_price": str(quote.bid_price),
                        "bid_quantity": str(quote.bid_quantity),
                        "ask_price": str(quote.ask_price),
                        "ask_quantity": str(quote.ask_quantity),
                        "time_ms": quote.time_ms,
                    },
                }],
            },
            config_digest=self.config_digest,
        )

    def _persist_funding_evidence(self, evidence: FundingEvidence, end_time_ms: int) -> RecordEnvelope:
        occurred_at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=end_time_ms)
        record = RecordEnvelope(
            record_id=stable_id(
                "v6-evidence", "market.funding_history", evidence.symbol,
                str(evidence.coverage_start_ms), str(evidence.coverage_end_ms),
                evidence.source_digest,
            ),
            record_type="market.funding_history",
            schema_version=1,
            occurred_at=occurred_at,
            payload={
                "symbol": evidence.symbol,
                "coverage_start_ms": evidence.coverage_start_ms,
                "coverage_end_ms": evidence.coverage_end_ms,
                "source": evidence.source,
                "source_digest": evidence.source_digest,
                "events": [{
                    "funding_time_ms": item.funding_time_ms,
                    "funding_rate": str(item.funding_rate),
                    "mark_price": str(item.mark_price),
                    "rate_type": item.rate_type,
                } for item in evidence.events],
            },
            config_digest=self.config_digest,
        )
        self.evidence_store.append(record)
        return record

    def fetch_funding_evidence(self, symbol: str, start_time_ms: int, end_time_ms: int) -> FundingEvidence:
        """Fetch and durably record the complete public funding history for a trade interval."""
        history = self.funding_adapter.fetch_history(symbol, start_time_ms, end_time_ms)
        evidence = FundingEvidence(
            symbol=history.symbol,
            coverage_start_ms=history.coverage_start_ms,
            coverage_end_ms=history.coverage_end_ms,
            events=tuple(
                FundingEvent(
                    symbol=item.symbol,
                    funding_time_ms=item.funding_time_ms,
                    funding_rate=item.funding_rate,
                    mark_price=item.mark_price,
                    rate_type=item.rate_type,
                )
                for item in history.events
            ),
            source=history.source,
            source_digest=history.source_digest,
        )
        self._persist_funding_evidence(evidence, end_time_ms)
        return evidence

    def partially_close_paper_trade(
        self,
        trade_id: str,
        close_quantity: Decimal,
        quote: BookQuote,
        exit_time_ms: int,
        funding: FundingEvidence | None,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        engine = self.paper_engine(policy)
        trade = next((item for item in engine.open_trades if item.trade_id == trade_id), None)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        funding_start = trade.funding_accounted_through_ms or trade.entry_time_ms
        if funding is None:
            try:
                funding = self.fetch_funding_evidence(trade.symbol, funding_start, exit_time_ms)
            except MarketDataError:
                funding = None
            except Exception:
                engine.enter_safe_hold()
                raise
        else:
            self._persist_funding_evidence(funding, exit_time_ms)
        self.evidence_store.append(
            self._paper_execution_quote_record(trade_id, quote, exit_time_ms, "partial-close")
        )
        return engine.partially_close_trade(
            trade_id, close_quantity, quote, exit_time_ms, funding,
        )

    def amend_paper_stop(
        self,
        trade_id: str,
        new_stop_price: Decimal,
        quote: BookQuote,
        reference_time_ms: int,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        engine = self.paper_engine(policy)
        if not any(item.trade_id == trade_id for item in engine.open_trades):
            raise PaperTradeRejected("UNKNOWN_TRADE")
        self.evidence_store.append(
            self._paper_execution_quote_record(
                trade_id, quote, reference_time_ms, "stop-amendment",
            )
        )
        return engine.amend_protective_stop(
            trade_id, new_stop_price, quote, reference_time_ms,
        )

    def close_paper_trade(
        self,
        trade_id: str,
        quote: BookQuote,
        exit_time_ms: int,
        funding: FundingEvidence | None,
        exit_reason: ExitReason,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        engine = self.paper_engine(policy)
        trade = next((item for item in engine.open_trades if item.trade_id == trade_id), None)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        funding_start = trade.funding_accounted_through_ms or trade.entry_time_ms
        if funding is None:
            try:
                funding = self.fetch_funding_evidence(
                    trade.symbol, funding_start, exit_time_ms
                )
            except MarketDataError:
                funding = None
            except Exception:
                engine.enter_safe_hold()
                raise
        else:
            self._persist_funding_evidence(funding, exit_time_ms)
        self.flush_stream_quote_windows(
            exit_time_ms, finalize_symbols=(trade.symbol,), reason_code="TRADE_CLOSED",
        )
        self.evidence_store.append(
            self._paper_execution_quote_record(trade_id, quote, exit_time_ms, "final-close")
        )
        return engine.close_trade(trade_id, quote, exit_time_ms, funding, exit_reason)

    def evaluate_paper_stop(
        self,
        trade_id: str,
        quote: BookQuote,
        reference_time_ms: int,
        funding: FundingEvidence | None,
        policy: PaperExecutionPolicy,
    ) -> PaperTrade:
        engine = self.paper_engine(policy)
        trade = next((item for item in engine.open_trades if item.trade_id == trade_id), None)
        if trade is None:
            raise PaperTradeRejected("UNKNOWN_TRADE")
        triggered = (
            quote.bid_price <= trade.stop_price
            if trade.side.value == "LONG"
            else quote.ask_price >= trade.stop_price
        )
        if triggered:
            return self.close_paper_trade(
                trade_id, quote, reference_time_ms, funding, ExitReason.STOP, policy,
            )
        return engine.evaluate_stop(trade_id, quote, reference_time_ms, funding)
