"""V5 full-universe closed-candle acquisition and immutable experience ledger.

Read-only public market data only. This module records complete and incomplete
coverage per eligible contract, then creates two directional decision records
per contract. Missing instrument/depth evidence is explicitly rejected by the
existing frozen selector; missing candles are UNscorable, never silently
omitted. No scheduling, private API, or order authority is exposed here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Mapping

from .binance_public import BinanceUsdMPublicClient
from .models import Candle, SourceCapture
from .v5_market_quality_capture import (
    V5MarketQualityLedger, capture_full_universe_quality, attach_shortlist_depths,
)
from .v5_selection import (
    Bar, Candidate, DepthSnapshot, Instrument, Observation, SelectionPolicy, evaluate,
)
from .v5_universe_capture import (
    UniverseSnapshot, V5UniverseLedger, capture_full_universe,
    VERSION as UNIVERSE_VERSION,
)

VERSION = "NBOT_V5_FULL_CANDLE_EXPERIENCE_V1"
ORDER_AUTHORITY = "NONE"
INTERVAL_MS = 300_000
LOOKBACK = 49


def _digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CandleCoverage:
    symbol: str
    status: str
    reason: str | None
    candles: tuple[Candle, ...]
    digest: str


@dataclass(frozen=True)
class CandleBatch:
    event_open_ms: int
    universe_digest: str
    started_at_ms: int
    finished_at_ms: int
    source_capture: SourceCapture
    coverage: tuple[CandleCoverage, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY

    @property
    def complete(self) -> bool:
        return bool(self.coverage) and all(row.status == "COMPLETE" for row in self.coverage)

    @property
    def complete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.coverage if row.status == "COMPLETE")

    @property
    def incomplete_symbols(self) -> tuple[str, ...]:
        return tuple(row.symbol for row in self.coverage if row.status != "COMPLETE")


@dataclass(frozen=True)
class DecisionRecord:
    decision_id: str
    event_open_ms: int
    symbol: str
    side: str
    status: str
    reason: str
    setup: str | None
    regime: str
    feature_digest: str
    cost_r_estimate: float | None
    initial_stop_price: float | None
    selection_policy_id: str
    universe_digest: str
    candle_batch_digest: str
    digest: str


@dataclass(frozen=True)
class DecisionBatch:
    event_open_ms: int
    universe_digest: str
    candle_batch_digest: str
    policy_id: str
    records: tuple[DecisionRecord, ...]
    digest: str
    order_authority: str = ORDER_AUTHORITY

    @property
    def qualified(self) -> tuple[DecisionRecord, ...]:
        return tuple(row for row in self.records if row.status == "QUALIFIED")

    @property
    def rejected(self) -> tuple[DecisionRecord, ...]:
        return tuple(row for row in self.records if row.status == "REJECTED")

    @property
    def unscorable(self) -> tuple[DecisionRecord, ...]:
        return tuple(row for row in self.records if row.status == "UNSCORABLE")


def build_candle_batch(
    *,
    universe: UniverseSnapshot,
    started_at_ms: int,
    finished_at_ms: int,
    candles_by_symbol: Mapping[str, Mapping[int, Candle]],
    errors_by_symbol: Mapping[str, str],
) -> CandleBatch:
    if not isinstance(universe, UniverseSnapshot) or universe.version != UNIVERSE_VERSION:
        raise ValueError("V5_CANDLE_UNIVERSE_INVALID")
    event = universe.event_open_ms
    if (type(started_at_ms) is not int or type(finished_at_ms) is not int
            or started_at_ms < event + INTERVAL_MS - 1
            or started_at_ms < universe.captured_at_ms
            or finished_at_ms < started_at_ms):
        raise ValueError("V5_CANDLE_CAPTURE_WINDOW_INVALID")
    eligible = set(universe.eligible_symbols)
    if set(candles_by_symbol) - eligible or set(errors_by_symbol) - eligible:
        raise ValueError("V5_CANDLE_SYMBOL_OUTSIDE_UNIVERSE")
    if set(candles_by_symbol) & set(errors_by_symbol):
        raise ValueError("V5_CANDLE_SYMBOL_HAS_DATA_AND_ERROR")

    first_open = event - (LOOKBACK - 1) * INTERVAL_MS
    expected_times = tuple(first_open + i * INTERVAL_MS for i in range(LOOKBACK))
    rows: list[CandleCoverage] = []
    for symbol in sorted(eligible):
        raw = candles_by_symbol.get(symbol)
        error = errors_by_symbol.get(symbol)
        if error:
            if not isinstance(error, str) or not error.strip():
                raise ValueError("V5_CANDLE_ERROR_REASON_INVALID")
            status, reason, accepted = "INCOMPLETE", error[:1000], ()
        elif raw is None:
            status, reason, accepted = "INCOMPLETE", "CANDLE_HISTORY_NOT_RETURNED", ()
        else:
            accepted = tuple(raw.get(t) for t in expected_times)
            if (len(raw) != LOOKBACK or any(not isinstance(c, Candle) for c in accepted)
                    or any(c.symbol != symbol or c.open_time_ms != t
                           for c, t in zip(accepted, expected_times))):
                status, reason, accepted = "INCOMPLETE", "CANDLE_HISTORY_GAP_OR_INVALID", ()
            elif any(c.close_time_ms > finished_at_ms for c in accepted):
                status, reason, accepted = "INCOMPLETE", "CANDLE_NOT_CLOSED_AT_CAPTURE", ()
            else:
                status, reason = "COMPLETE", None
        row_payload = {
            "symbol": symbol, "status": status, "reason": reason,
            "candles": [asdict(c) for c in accepted],
        }
        rows.append(CandleCoverage(symbol, status, reason, accepted, _digest(row_payload)))

    source = SourceCapture("v5_full_universe_49_closed_5m_candles",
                           started_at_ms, finished_at_ms)
    payload = {
        "version": VERSION, "event_open_ms": event,
        "universe_digest": universe.digest,
        "started_at_ms": started_at_ms, "finished_at_ms": finished_at_ms,
        "source_capture": asdict(source),
        "coverage": [asdict(row) for row in rows],
    }
    return CandleBatch(event, universe.digest, started_at_ms, finished_at_ms,
                       source, tuple(rows), _digest(payload))


def capture_full_universe_candles(
    client: BinanceUsdMPublicClient, *, universe: UniverseSnapshot
) -> CandleBatch:
    """Fetch 49 closed 5m bars for every eligible contract using the shared
    rate-limited public client. All missing symbols remain in the batch ledger.
    """
    if not isinstance(client, BinanceUsdMPublicClient):
        raise ValueError("V5_CANDLE_PUBLIC_BINANCE_CLIENT_REQUIRED")
    if not isinstance(universe, UniverseSnapshot):
        raise ValueError("V5_CANDLE_UNIVERSE_INVALID")
    local_before = client.local_time_ms()
    server_before = client.server_time_ms()
    started_at_ms = max(local_before, server_before)
    if (abs(local_before - server_before) > client.config.max_server_clock_skew_ms
            or server_before < universe.event_open_ms + INTERVAL_MS - 1):
        raise ValueError("V5_CANDLE_CLOCK_OR_EVENT_NOT_READY")
    first_open = universe.event_open_ms - (LOOKBACK - 1) * INTERVAL_MS
    if first_open < 0:
        raise ValueError("V5_CANDLE_HISTORY_START_INVALID")
    candles, errors = client.historical_candles_for_symbols(
        universe.eligible_symbols,
        tuple(first_open + i * INTERVAL_MS for i in range(LOOKBACK)),
    )
    local_after = client.local_time_ms()
    server_after = client.server_time_ms()
    if (local_after < local_before or server_after < server_before
            or abs(local_after - server_after) > client.config.max_server_clock_skew_ms
            or server_after < universe.event_open_ms + INTERVAL_MS - 1):
        raise ValueError("V5_CANDLE_CLOCK_CHANGED_DURING_CAPTURE")
    return build_candle_batch(
        universe=universe, started_at_ms=started_at_ms,
        finished_at_ms=max(local_after, server_after),
        candles_by_symbol=candles, errors_by_symbol=errors,
    )


def build_decision_batch(
    *,
    universe: UniverseSnapshot,
    candles: CandleBatch,
    policy: SelectionPolicy = SelectionPolicy(),
    instruments: Mapping[str, Instrument] | None = None,
    depths: Mapping[str, DepthSnapshot] | None = None,
    screen_batch: PreliminaryScreenBatch | None = None,
    market_refresh: ShortlistMarketRefresh | None = None,
) -> DecisionBatch:
    """Create exactly LONG+SHORT records for every eligible symbol.

    With a screen and refresh batch, only shortlisted symbols with fresh quote,
    funding and depth evidence reach the frozen selector. Others remain recorded.
    """
    from .v5_preliminary_screen import PreliminaryScreenBatch
    from .v5_shortlist_refresh import ShortlistMarketRefresh

    if (candles.universe_digest != universe.digest
            or candles.event_open_ms != universe.event_open_ms):
        raise ValueError("V5_DECISION_SOURCE_MISMATCH")
    if (screen_batch is None) != (market_refresh is None):
        raise ValueError("V5_DECISION_SHORTLIST_REFRESH_PAIR_REQUIRED")
    if screen_batch is not None and (
        not isinstance(screen_batch, PreliminaryScreenBatch)
        or not isinstance(market_refresh, ShortlistMarketRefresh)
        or screen_batch.event_open_ms != universe.event_open_ms
        or market_refresh.event_open_ms != universe.event_open_ms
        or market_refresh.screen_digest != screen_batch.digest
        or market_refresh.order_authority != ORDER_AUTHORITY
    ):
        raise ValueError("V5_DECISION_SHORTLIST_LINEAGE_INVALID")
    by_symbol = {row.symbol: row for row in candles.coverage}
    market = {row.symbol: row for row in universe.records if row.eligible}
    instruments = {} if instruments is None else dict(instruments)
    depths = {} if depths is None else dict(depths)
    eligible = set(universe.eligible_symbols)
    if set(instruments) - eligible or set(depths) - eligible:
        raise ValueError("V5_DECISION_QUALITY_SYMBOL_OUTSIDE_UNIVERSE")
    if any(value.symbol != symbol for symbol, value in instruments.items()):
        raise ValueError("V5_DECISION_INSTRUMENT_SYMBOL_MISMATCH")
    if any(value.symbol != symbol for symbol, value in depths.items()):
        raise ValueError("V5_DECISION_DEPTH_SYMBOL_MISMATCH")
    refreshed = ({row.symbol: row for row in market_refresh.records}
                 if market_refresh is not None else {})
    screen_ranks = ({row.symbol: row.shortlist_rank for row in screen_batch.records
                     if row.shortlist_rank is not None}
                    if screen_batch is not None else {})
    screen_sides = ({row.symbol: row.side for row in screen_batch.records
                     if row.shortlist_rank is not None}
                    if screen_batch is not None else {})
    shortlist = set(screen_batch.shortlist_symbols) if screen_batch is not None else set()
    records: list[DecisionRecord] = []
    rank_by_symbol = {symbol: index + 1
                      for index, symbol in enumerate(universe.eligible_symbols)}

    for symbol in universe.eligible_symbols:
        coverage = by_symbol[symbol]
        instrument_market = market[symbol]
        for side in ("LONG", "SHORT"):
            refresh_row = refreshed.get(symbol)
            if coverage.status != "COMPLETE":
                status, reason, setup, regime = (
                    "UNSCORABLE", coverage.reason or "CANDLE_HISTORY_INCOMPLETE",
                    None, "UNKNOWN",
                )
                decision_id = _digest([VERSION, universe.event_open_ms, symbol, side])[:32]
                feature_digest = _digest([
                    VERSION, "UNSCORABLE_CANDLES", universe.digest,
                    candles.digest, symbol, side,
                ])
                cost_r, stop = None, None
            elif screen_batch is not None and symbol not in shortlist:
                status, reason, setup, regime = (
                    "REJECTED", "NOT_SHORTLISTED_FOR_FINAL_DEPTH", None, "NOT_EVALUATED",
                )
                decision_id = _digest([
                    VERSION, universe.event_open_ms, symbol, side, screen_batch.digest,
                ])[:32]
                feature_digest = _digest([
                    VERSION, "NOT_SHORTLISTED", screen_batch.digest, symbol, side,
                ])
                cost_r, stop = None, None
            elif screen_batch is not None and side != screen_sides.get(symbol):
                status, reason, setup, regime = (
                    "REJECTED", "OTHER_SIDE_WON_PRELIMINARY_RANKING", None, "NOT_EVALUATED",
                )
                decision_id = _digest([
                    VERSION, universe.event_open_ms, symbol, side, screen_batch.digest,
                ])[:32]
                feature_digest = _digest([
                    VERSION, "OTHER_SIDE_NOT_SHORTLISTED", screen_batch.digest, symbol, side,
                ])
                cost_r, stop = None, None
            elif screen_batch is not None and (
                refresh_row is None or refresh_row.status != "COMPLETE"
                or refresh_row.depth is None or refresh_row.decision_as_of_ms is None
                or symbol not in instruments
            ):
                status, reason, setup, regime = (
                    "REJECTED", "SHORTLIST_REFRESH_OR_DEPTH_INCOMPLETE", None, "NOT_EVALUATED",
                )
                decision_id = _digest([
                    VERSION, universe.event_open_ms, symbol, side,
                    screen_batch.digest, market_refresh.digest,
                ])[:32]
                feature_digest = _digest([
                    VERSION, "SHORTLIST_REFRESH_INCOMPLETE", market_refresh.digest,
                    None if refresh_row is None else refresh_row.digest, symbol, side,
                ])
                cost_r, stop = None, None
            else:
                bars = tuple(Bar(
                    open_ms=c.open_time_ms, open=c.open_price, high=c.high_price,
                    low=c.low_price, close=c.close_price, quote_volume=c.quote_volume,
                ) for c in coverage.candles)
                if screen_batch is not None:
                    captured_at_ms = max(
                        refresh_row.ticker_capture.finished_at_ms,
                        refresh_row.book_capture.finished_at_ms,
                        refresh_row.premium_capture.finished_at_ms,
                    )
                    bid, ask = refresh_row.bid_price, refresh_row.ask_price
                    volume, funding = (
                        refresh_row.quote_volume_24h_usd, refresh_row.funding_rate,
                    )
                    depth = refresh_row.depth
                    as_of_ms = refresh_row.decision_as_of_ms
                    selection_rank = screen_ranks[symbol]
                else:
                    captured_at_ms = universe.captured_at_ms
                    bid = instrument_market.bid_price if instrument_market.bid_price is not None else 0.0
                    ask = instrument_market.ask_price if instrument_market.ask_price is not None else 0.0
                    volume = (instrument_market.quote_volume_24h_usd
                              if instrument_market.quote_volume_24h_usd is not None else 0.0)
                    funding = instrument_market.funding_rate
                    depth = depths.get(symbol)
                    as_of_ms = max(universe.captured_at_ms, candles.finished_at_ms)
                    selection_rank = rank_by_symbol[symbol]
                observation = Observation(
                    symbol=symbol, event_open_ms=universe.event_open_ms,
                    event_close_ms=universe.event_open_ms + INTERVAL_MS - 1,
                    captured_at_ms=captured_at_ms,
                    bid=bid if bid is not None else 0.0,
                    ask=ask if ask is not None else 0.0,
                    quote_volume_24h_usd=volume if volume is not None else 0.0,
                    funding_rate=funding, selection_rank=selection_rank,
                    bars=bars, provenance_ok=True,
                    instrument=instruments.get(symbol), depth=depth,
                )
                candidate = evaluate(observation, side, now_ms=as_of_ms, policy=policy)
                status = "QUALIFIED" if candidate.qualified else "REJECTED"
                reason, setup, regime = candidate.reason, candidate.setup, candidate.regime
                decision_id = _digest([
                    candidate.decision_id, universe.digest, candles.digest,
                    market_refresh.digest if market_refresh is not None else None,
                ])[:32]
                feature_digest = (
                    _digest([candidate.feature_digest, refresh_row.digest,
                             market_refresh.digest, screen_batch.digest])
                    if market_refresh is not None else candidate.feature_digest
                )
                cost_r, stop = candidate.cost_r_estimate, candidate.initial_stop_price

            payload = {
                "decision_id": decision_id, "event_open_ms": universe.event_open_ms,
                "symbol": symbol, "side": side, "status": status, "reason": reason,
                "setup": setup, "regime": regime, "feature_digest": feature_digest,
                "cost_r_estimate": cost_r, "initial_stop_price": stop,
                "selection_policy_id": policy.version,
                "universe_digest": universe.digest, "candle_batch_digest": candles.digest,
            }
            records.append(DecisionRecord(
                decision_id, universe.event_open_ms, symbol, side, status, reason,
                setup, regime, feature_digest, cost_r, stop, policy.version,
                universe.digest, candles.digest, _digest(payload),
            ))

    payload = {
        "event_open_ms": universe.event_open_ms, "universe_digest": universe.digest,
        "candle_batch_digest": candles.digest, "policy_id": policy.version,
        "records": [asdict(x) for x in records],
    }
    return DecisionBatch(universe.event_open_ms, universe.digest, candles.digest,
                         policy.version, tuple(records), _digest(payload))


@dataclass(frozen=True)
class ExperienceCycleResult:
    event_open_ms: int
    universe_digest: str
    candle_batch_digest: str
    preliminary_screen_digest: str
    market_refresh_digest: str
    decision_batch_digest: str
    eligible_symbols: int
    complete_candle_symbols: int
    incomplete_candle_symbols: int
    shortlisted_symbols: int
    refreshed_symbols: int
    depth_captured_symbols: int
    qualified_decisions: int
    rejected_decisions: int
    unscorable_decisions: int
    order_authority: str = ORDER_AUTHORITY


def run_v5_experience_cycle(
    client: BinanceUsdMPublicClient,
    *,
    event_open_ms: int,
    universe_ledger: V5UniverseLedger | None = None,
    experience_ledger: "V5ExperienceLedger | None" = None,
    market_quality_ledger: V5MarketQualityLedger | None = None,
    preliminary_ledger: V5PreliminaryScreenLedger | None = None,
    policy: SelectionPolicy = SelectionPolicy(),
) -> ExperienceCycleResult:
    """Run one explicit, read-only full-universe-to-decision cycle; never schedules itself."""
    from .v5_preliminary_screen import V5PreliminaryScreenLedger, build_preliminary_screen
    from .v5_shortlist_refresh import capture_shortlist_market_refresh

    universe_store = universe_ledger or V5UniverseLedger()
    experience_store = experience_ledger or V5ExperienceLedger()
    quality_store = market_quality_ledger or V5MarketQualityLedger()
    preliminary_store = preliminary_ledger or V5PreliminaryScreenLedger()
    universe_store.initialize()
    experience_store.initialize()
    quality_store.initialize()
    preliminary_store.initialize()

    universe = capture_full_universe(client, event_open_ms=event_open_ms)
    universe_store.record(universe)

    candles = capture_full_universe_candles(client, universe=universe)
    experience_store.record_candles(candles)

    instrument_batch = capture_full_universe_quality(
        client, event_open_ms=event_open_ms,
        market_captured_at_ms=universe.captured_at_ms,
        eligible_symbols=universe.eligible_symbols,
    )
    quality_store.record(instrument_batch)
    instruments = {row.symbol: row for row in instrument_batch.instruments}

    screen_now_ms = max(candles.finished_at_ms, instrument_batch.instrument_capture.finished_at_ms)
    screen = build_preliminary_screen(
        universe=universe, candles=candles, instruments=instruments,
        now_ms=screen_now_ms, policy=policy,
    )
    preliminary_store.record(screen)

    screen_finished_at_ms = max(client.local_time_ms(), client.server_time_ms())
    refresh = capture_shortlist_market_refresh(
        client, screen=screen, screen_finished_at_ms=screen_finished_at_ms,
    )
    experience_store.record_shortlist_refresh(refresh)

    quality_with_depth = attach_shortlist_depths(instrument_batch, refresh)
    quality_store.record(quality_with_depth)

    decisions = build_decision_batch(
        universe=universe, candles=candles, policy=policy,
        instruments=instruments, screen_batch=screen, market_refresh=refresh,
    )
    experience_store.record_decisions(decisions, universe=universe, market_refresh=refresh)

    return ExperienceCycleResult(
        event_open_ms=event_open_ms, universe_digest=universe.digest,
        candle_batch_digest=candles.digest,
        preliminary_screen_digest=screen.digest,
        market_refresh_digest=refresh.digest,
        decision_batch_digest=decisions.digest,
        eligible_symbols=len(universe.eligible_symbols),
        complete_candle_symbols=len(candles.complete_symbols),
        incomplete_candle_symbols=len(candles.incomplete_symbols),
        shortlisted_symbols=len(screen.shortlist_symbols),
        refreshed_symbols=len(refresh.complete_symbols),
        depth_captured_symbols=len(refresh.depth_complete_symbols),
        qualified_decisions=len(decisions.qualified),
        rejected_decisions=len(decisions.rejected),
        unscorable_decisions=len(decisions.unscorable),
    )


class V5ExperienceLedger:
    """Append-only, V5-only storage for candle coverage and directional decisions."""

    def __init__(self, path: str | Path = "data/observation/v5/experience.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_EXPERIENCE_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def _connect(self):
        db = sqlite3.connect(str(self.path), timeout=30)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS v5_experience_metadata(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candle_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    universe_digest TEXT NOT NULL, started_at_ms INTEGER NOT NULL,
                    finished_at_ms INTEGER NOT NULL, complete INTEGER NOT NULL,
                    expected_symbols INTEGER NOT NULL, complete_symbols INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candle_coverage(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('COMPLETE','INCOMPLETE')),
                    reason TEXT, digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol),
                    FOREIGN KEY(batch_digest) REFERENCES candle_batches(digest)
                );
                CREATE TABLE IF NOT EXISTS candle_rows(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    open_time_ms INTEGER NOT NULL, digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol,open_time_ms),
                    FOREIGN KEY(batch_digest,symbol)
                      REFERENCES candle_coverage(batch_digest,symbol)
                );
                CREATE TABLE IF NOT EXISTS decision_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    universe_digest TEXT NOT NULL, candle_batch_digest TEXT NOT NULL,
                    policy_id TEXT NOT NULL, record_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    FOREIGN KEY(candle_batch_digest) REFERENCES candle_batches(digest)
                );
                CREATE TABLE IF NOT EXISTS decision_records(
                    batch_digest TEXT NOT NULL, decision_id TEXT NOT NULL,
                    symbol TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('LONG','SHORT')),
                    status TEXT NOT NULL CHECK(status IN ('QUALIFIED','REJECTED','UNSCORABLE')),
                    digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,decision_id),
                    FOREIGN KEY(batch_digest) REFERENCES decision_batches(digest)
                );
                CREATE TABLE IF NOT EXISTS decision_context_links(
                    batch_digest TEXT NOT NULL, decision_id TEXT NOT NULL,
                    context_kind TEXT NOT NULL CHECK(context_kind IN ('SHORTLIST_REFRESH','UNIVERSE_SNAPSHOT')),
                    context_batch_digest TEXT NOT NULL,
                    context_record_digest TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,decision_id),
                    FOREIGN KEY(batch_digest,decision_id)
                      REFERENCES decision_records(batch_digest,decision_id)
                );
                CREATE TABLE IF NOT EXISTS market_refresh_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    screen_digest TEXT NOT NULL, record_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS market_refresh_records(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('COMPLETE','INCOMPLETE')),
                    digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol),
                    FOREIGN KEY(batch_digest) REFERENCES market_refresh_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS experience_metadata_no_update
                  BEFORE UPDATE ON v5_experience_metadata
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS experience_metadata_no_delete
                  BEFORE DELETE ON v5_experience_metadata
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_batches_no_update BEFORE UPDATE ON candle_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_batches_no_delete BEFORE DELETE ON candle_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_coverage_no_update BEFORE UPDATE ON candle_coverage
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_coverage_no_delete BEFORE DELETE ON candle_coverage
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_rows_no_update BEFORE UPDATE ON candle_rows
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS candle_rows_no_delete BEFORE DELETE ON candle_rows
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_batches_no_update BEFORE UPDATE ON decision_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_batches_no_delete BEFORE DELETE ON decision_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_records_no_update BEFORE UPDATE ON decision_records
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_records_no_delete BEFORE DELETE ON decision_records
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_context_links_no_update
                  BEFORE UPDATE ON decision_context_links
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS decision_context_links_no_delete
                  BEFORE DELETE ON decision_context_links
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS market_refresh_batches_no_update
                  BEFORE UPDATE ON market_refresh_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS market_refresh_batches_no_delete
                  BEFORE DELETE ON market_refresh_batches
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS market_refresh_records_no_update
                  BEFORE UPDATE ON market_refresh_records
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS market_refresh_records_no_delete
                  BEFORE DELETE ON market_refresh_records
                  BEGIN SELECT RAISE(ABORT,'V5_EXPERIENCE_APPEND_ONLY'); END;
            """)
            for key, value in (("version", VERSION), ("order_authority", ORDER_AUTHORITY)):
                db.execute("INSERT OR IGNORE INTO v5_experience_metadata(key,value) VALUES (?,?)",
                           (key,value))
            metadata = dict(db.execute("SELECT key,value FROM v5_experience_metadata"))
            if metadata.get("version") != VERSION or metadata.get("order_authority") != ORDER_AUTHORITY:
                raise ValueError("V5_EXPERIENCE_SCHEMA_CONTRACT_MISMATCH")

    @staticmethod
    def _insert_exact(db, table: str, columns: tuple[str, ...], values: tuple,
                      where_columns: tuple[str, ...], where_values: tuple,
                      expected_digest: str) -> None:
        if table not in {"candle_batches","candle_coverage","candle_rows",
                         "decision_batches","decision_records"}:
            raise ValueError("V5_EXPERIENCE_TABLE_INVALID")
        db.execute(
            f"INSERT OR IGNORE INTO {table} ({','.join(columns)}) VALUES "
            f"({','.join('?' for _ in columns)})", values,
        )
        where = " AND ".join(f"{name}=?" for name in where_columns)
        row = db.execute(f"SELECT digest FROM {table} WHERE {where}", where_values).fetchone()
        if row is None:
            raise ValueError("V5_EXPERIENCE_INSERT_NOT_PERSISTED")
        if row[0] != expected_digest:
            raise ValueError("V5_EXPERIENCE_ID_REUSED_WITH_DIFFERENT_PAYLOAD")

    def record_candles(self, batch: CandleBatch) -> str:
        if not isinstance(batch, CandleBatch) or batch.version != VERSION:
            raise ValueError("V5_CANDLE_BATCH_INVALID")
        expected_batch_digest = _digest({
            "version": VERSION, "event_open_ms": batch.event_open_ms,
            "universe_digest": batch.universe_digest,
            "started_at_ms": batch.started_at_ms, "finished_at_ms": batch.finished_at_ms,
            "source_capture": asdict(batch.source_capture),
            "coverage": [asdict(row) for row in batch.coverage],
        })
        if expected_batch_digest != batch.digest:
            raise ValueError("V5_CANDLE_BATCH_DIGEST_INVALID")
        if len({row.symbol for row in batch.coverage}) != len(batch.coverage):
            raise ValueError("V5_CANDLE_COVERAGE_DUPLICATE")
        for row in batch.coverage:
            expected_row_digest = _digest({
                "symbol": row.symbol, "status": row.status, "reason": row.reason,
                "candles": [asdict(c) for c in row.candles],
            })
            if expected_row_digest != row.digest:
                raise ValueError("V5_CANDLE_COVERAGE_DIGEST_INVALID")
        summary = {
            "event_open_ms": batch.event_open_ms, "universe_digest": batch.universe_digest,
            "started_at_ms": batch.started_at_ms, "finished_at_ms": batch.finished_at_ms,
            "source_capture": asdict(batch.source_capture), "digest": batch.digest,
            "complete": batch.complete, "expected_symbols": len(batch.coverage),
            "complete_symbols": len(batch.complete_symbols),
        }
        raw = json.dumps(summary, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            self._insert_exact(db, "candle_batches",
                ("digest","event_open_ms","universe_digest","started_at_ms","finished_at_ms",
                 "complete","expected_symbols","complete_symbols","payload_json"),
                (batch.digest,batch.event_open_ms,batch.universe_digest,batch.started_at_ms,
                 batch.finished_at_ms,int(batch.complete),len(batch.coverage),
                 len(batch.complete_symbols),raw),
                ("digest",),(batch.digest,),batch.digest)
            for row in batch.coverage:
                payload = json.dumps({
                    "symbol": row.symbol, "status": row.status, "reason": row.reason,
                    "digest": row.digest,
                }, sort_keys=True, separators=(",", ":"), allow_nan=False)
                self._insert_exact(db,"candle_coverage",
                    ("batch_digest","symbol","status","reason","digest","payload_json"),
                    (batch.digest,row.symbol,row.status,row.reason,row.digest,payload),
                    ("batch_digest","symbol"),(batch.digest,row.symbol),row.digest)
                for candle in row.candles:
                    candle_payload = json.dumps(asdict(candle),sort_keys=True,separators=(",",":"),allow_nan=False)
                    candle_digest = _digest(candle_payload)
                    self._insert_exact(db,"candle_rows",
                        ("batch_digest","symbol","open_time_ms","digest","payload_json"),
                        (batch.digest,row.symbol,candle.open_time_ms,candle_digest,candle_payload),
                        ("batch_digest","symbol","open_time_ms"),
                        (batch.digest,row.symbol,candle.open_time_ms),candle_digest)
        return batch.digest

    def record_shortlist_refresh(self, batch) -> str:
        from .v5_shortlist_refresh import ShortlistMarketRefresh
        if (not isinstance(batch, ShortlistMarketRefresh)
                or batch.version != "NBOT_V5_SHORTLIST_MARKET_REFRESH_V1"
                or batch.order_authority != ORDER_AUTHORITY):
            raise ValueError("V5_SHORTLIST_REFRESH_BATCH_INVALID")
        symbols = [row.symbol for row in batch.records]
        if len(symbols) != len(set(symbols)) or len(symbols) > 20:
            raise ValueError("V5_SHORTLIST_REFRESH_COVERAGE_INVALID")
        expected = _digest({
            "version": batch.version, "event": batch.event_open_ms,
            "screen_digest": batch.screen_digest,
            "screen_finished_at_ms": batch.screen_finished_at_ms,
            "finished_at_ms": batch.finished_at_ms,
            "records": [asdict(row) for row in batch.records],
        })
        if expected != batch.digest:
            raise ValueError("V5_SHORTLIST_REFRESH_DIGEST_INVALID")
        for row in batch.records:
            if row.status not in ("COMPLETE", "INCOMPLETE"):
                raise ValueError("V5_SHORTLIST_REFRESH_STATUS_INVALID")
            if row.status == "COMPLETE" and (
                row.depth is None or row.decision_as_of_ms is None
                or row.ticker_capture is None or row.book_capture is None
                or row.premium_capture is None or row.bid_price is None
                or row.ask_price is None or row.quote_volume_24h_usd is None
                or row.funding_rate is None
            ):
                raise ValueError("V5_SHORTLIST_REFRESH_COMPLETE_EVIDENCE_MISSING")
            payload = json.dumps(asdict(row), sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
            if not row.digest or len(row.digest) != 64:
                raise ValueError("V5_SHORTLIST_REFRESH_ROW_DIGEST_INVALID")
        summary = {
            "version": batch.version, "event_open_ms": batch.event_open_ms,
            "screen_digest": batch.screen_digest,
            "screen_finished_at_ms": batch.screen_finished_at_ms,
            "finished_at_ms": batch.finished_at_ms, "digest": batch.digest,
            "record_count": len(batch.records), "order_authority": batch.order_authority,
        }
        encoded = json.dumps(summary, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO market_refresh_batches VALUES(?,?,?,?,?)", (
                batch.digest, batch.event_open_ms, batch.screen_digest,
                len(batch.records), encoded,
            ))
            stored = db.execute(
                "SELECT payload_json FROM market_refresh_batches WHERE digest=?",
                (batch.digest,),
            ).fetchone()
            if stored is None or stored[0] != encoded:
                raise ValueError("V5_SHORTLIST_REFRESH_BATCH_COLLISION")
            for row in batch.records:
                payload = json.dumps(asdict(row), sort_keys=True,
                                     separators=(",", ":"), allow_nan=False)
                db.execute("INSERT OR IGNORE INTO market_refresh_records VALUES(?,?,?,?,?)", (
                    batch.digest, row.symbol, row.status, row.digest, payload,
                ))
                stored_row = db.execute(
                    "SELECT digest,payload_json FROM market_refresh_records "
                    "WHERE batch_digest=? AND symbol=?",
                    (batch.digest, row.symbol),
                ).fetchone()
                if stored_row != (row.digest, payload):
                    raise ValueError("V5_SHORTLIST_REFRESH_RECORD_COLLISION")
        return batch.digest

    def record_decisions(
        self, batch: DecisionBatch, *,
        universe: UniverseSnapshot | None = None,
        market_refresh=None,
    ) -> str:
        if not isinstance(batch, DecisionBatch):
            raise ValueError("V5_DECISION_BATCH_INVALID")
        expected_batch_digest = _digest({
            "event_open_ms": batch.event_open_ms, "universe_digest": batch.universe_digest,
            "candle_batch_digest": batch.candle_batch_digest, "policy_id": batch.policy_id,
            "records": [asdict(row) for row in batch.records],
        })
        if expected_batch_digest != batch.digest:
            raise ValueError("V5_DECISION_BATCH_DIGEST_INVALID")
        if len({row.decision_id for row in batch.records}) != len(batch.records):
            raise ValueError("V5_DECISION_ID_DUPLICATE")
        for row in batch.records:
            if (row.event_open_ms != batch.event_open_ms
                    or row.universe_digest != batch.universe_digest
                    or row.candle_batch_digest != batch.candle_batch_digest
                    or row.selection_policy_id != batch.policy_id
                    or row.side not in ("LONG","SHORT")
                    or row.status not in ("QUALIFIED","REJECTED","UNSCORABLE")):
                raise ValueError("V5_DECISION_RECORD_PROVENANCE_MISMATCH")
            row_payload = {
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
            if _digest(row_payload) != row.digest:
                raise ValueError("V5_DECISION_RECORD_DIGEST_INVALID")
        context_by_symbol = {}
        if (universe is None) != (market_refresh is None):
            raise ValueError("V5_DECISION_CONTEXT_LINK_PAIR_REQUIRED")
        if universe is not None:
            from .v5_shortlist_refresh import ShortlistMarketRefresh
            if (not isinstance(universe, UniverseSnapshot)
                    or universe.digest != batch.universe_digest
                    or universe.event_open_ms != batch.event_open_ms
                    or not isinstance(market_refresh, ShortlistMarketRefresh)
                    or market_refresh.event_open_ms != batch.event_open_ms
                    or market_refresh.order_authority != ORDER_AUTHORITY):
                raise ValueError("V5_DECISION_CONTEXT_SOURCE_MISMATCH")
            context_by_symbol = {row.symbol: row for row in universe.records}
            refresh_by_symbol = {row.symbol: row for row in market_refresh.records}
            if len(refresh_by_symbol) != len(market_refresh.records):
                raise ValueError("V5_DECISION_CONTEXT_REFRESH_DUPLICATE")
        summary = {
            "event_open_ms": batch.event_open_ms, "universe_digest": batch.universe_digest,
            "candle_batch_digest": batch.candle_batch_digest, "policy_id": batch.policy_id,
            "digest": batch.digest, "record_count": len(batch.records),
        }
        raw = json.dumps(summary, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            source = db.execute(
                "SELECT event_open_ms,universe_digest FROM candle_batches WHERE digest=?",
                (batch.candle_batch_digest,),
            ).fetchone()
            if source is None or source != (batch.event_open_ms,batch.universe_digest):
                raise ValueError("V5_DECISION_CANDLE_LINEAGE_INVALID")
            coverage_symbols = {row[0] for row in db.execute(
                "SELECT symbol FROM candle_coverage WHERE batch_digest=?",
                (batch.candle_batch_digest,),
            )}
            pairs = {(row.symbol,row.side) for row in batch.records}
            expected_pairs = {(symbol,side) for symbol in coverage_symbols
                              for side in ("LONG","SHORT")}
            if pairs != expected_pairs:
                raise ValueError("V5_DECISION_UNIVERSE_COVERAGE_INVALID")
            self._insert_exact(db,"decision_batches",
                ("digest","event_open_ms","universe_digest","candle_batch_digest",
                 "policy_id","record_count","payload_json"),
                (batch.digest,batch.event_open_ms,batch.universe_digest,
                 batch.candle_batch_digest,batch.policy_id,len(batch.records),raw),
                ("digest",),(batch.digest,),batch.digest)
            for row in batch.records:
                payload = json.dumps(asdict(row),sort_keys=True,separators=(",",":"),allow_nan=False)
                self._insert_exact(db,"decision_records",
                    ("batch_digest","decision_id","symbol","side","status","digest","payload_json"),
                    (batch.digest,row.decision_id,row.symbol,row.side,row.status,row.digest,payload),
                    ("batch_digest","decision_id"),(batch.digest,row.decision_id),row.digest)
            if universe is not None:
                stored_refresh = db.execute(
                    "SELECT 1 FROM market_refresh_batches WHERE digest=?",
                    (market_refresh.digest,),
                ).fetchone()
                if stored_refresh is None:
                    raise ValueError("V5_DECISION_CONTEXT_REFRESH_NOT_PERSISTED")
                for row in batch.records:
                    refresh_row = refresh_by_symbol.get(row.symbol)
                    if row.status == "QUALIFIED" and refresh_row is None:
                        raise ValueError("V5_QUALIFIED_DECISION_WITHOUT_REFRESH_LINK")
                    if refresh_row is not None:
                        stored_context = db.execute(
                            "SELECT digest FROM market_refresh_records "
                            "WHERE batch_digest=? AND symbol=?",
                            (market_refresh.digest,row.symbol),
                        ).fetchone()
                        if stored_context is None or stored_context[0] != refresh_row.digest:
                            raise ValueError("V5_DECISION_CONTEXT_REFRESH_RECORD_MISMATCH")
                        context_kind = "SHORTLIST_REFRESH"
                        context_batch_digest = market_refresh.digest
                        context_record_digest = refresh_row.digest
                    else:
                        universe_row = context_by_symbol.get(row.symbol)
                        if universe_row is None:
                            raise ValueError("V5_DECISION_CONTEXT_UNIVERSE_SYMBOL_MISSING")
                        context_kind = "UNIVERSE_SNAPSHOT"
                        context_batch_digest = universe.digest
                        context_record_digest = _digest(asdict(universe_row))
                    link_payload = {
                        "decision_batch_digest": batch.digest,
                        "decision_id": row.decision_id,
                        "event_open_ms": row.event_open_ms,
                        "symbol": row.symbol,
                        "side": row.side,
                        "decision_digest": row.digest,
                        "context_kind": context_kind,
                        "context_batch_digest": context_batch_digest,
                        "context_record_digest": context_record_digest,
                    }
                    link_digest = _digest(link_payload)
                    link_raw = json.dumps(
                        link_payload, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO decision_context_links "
                        "(batch_digest,decision_id,context_kind,context_batch_digest,"
                        "context_record_digest,digest,payload_json) VALUES (?,?,?,?,?,?,?)",
                        (batch.digest,row.decision_id,context_kind,context_batch_digest,
                         context_record_digest,link_digest,link_raw),
                    )
                    stored_link = db.execute(
                        "SELECT digest,payload_json FROM decision_context_links "
                        "WHERE batch_digest=? AND decision_id=?",
                        (batch.digest,row.decision_id),
                    ).fetchone()
                    if stored_link != (link_digest,link_raw):
                        raise ValueError("V5_DECISION_CONTEXT_LINK_COLLISION")
        return batch.digest

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"version": VERSION, "candle_batches": 0, "candle_rows": 0,
                    "decisions": 0, "order_authority": ORDER_AUTHORITY}
        with self._connect() as db:
            batches = db.execute("SELECT COUNT(*) FROM candle_batches").fetchone()[0]
            candles = db.execute("SELECT COUNT(*) FROM candle_rows").fetchone()[0]
            decisions = db.execute("SELECT COUNT(*) FROM decision_records").fetchone()[0]
        return {"version": VERSION, "candle_batches": batches,
                "candle_rows": candles, "decisions": decisions,
                "order_authority": ORDER_AUTHORITY}


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_EXPERIENCE_HAS_NO_ORDER_AUTHORITY")
