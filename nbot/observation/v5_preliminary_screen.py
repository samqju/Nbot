"""Deterministic, evidence-first V5 preliminary cross-market shortlist.

This stage screens every eligible symbol and both directions before fresh depth
is requested. It does not claim profitability or order authority. Ranking is
lexicographic and fully explainable rather than an opaque weighted score.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Mapping

from .v5_accounting import ENTRY_FEE_RATE, EXIT_FEE_RATE, ENTRY_SLIPPAGE_RATE, EXIT_SLIPPAGE_RATE
from .v5_experience import CandleBatch, LOOKBACK
from .v5_selection import (
    FIVE_MINUTES_MS, Bar, Instrument, SelectionPolicy, _atr, _regime, _setup,
)
from .v5_universe_capture import UniverseSnapshot

VERSION = "NBOT_V5_PRELIMINARY_RANKER_V1"
ORDER_AUTHORITY = "NONE"
DEFAULT_SHORTLIST_CAP = 20


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PreliminaryCandidate:
    symbol: str
    side: str
    status: str
    reason: str
    setup: str | None
    symbol_regime: str
    btc_regime: str
    btc_alignment: str
    quote_volume_24h_usd: float | None
    relative_spread: float | None
    volume_multiple: float | None
    cost_r_estimate: float | None
    setup_strength_atr: float | None
    feature_digest: str
    shortlist_rank: int | None


@dataclass(frozen=True)
class PreliminaryScreenBatch:
    event_open_ms: int
    universe_digest: str
    candle_batch_digest: str
    instrument_source_digest: str
    policy_id: str
    btc_regime: str
    records: tuple[PreliminaryCandidate, ...]
    shortlist_symbols: tuple[str, ...]
    digest: str
    version: str = VERSION
    order_authority: str = ORDER_AUTHORITY


def _bars(row) -> tuple[Bar, ...]:
    return tuple(Bar(
        open_ms=c.open_time_ms, open=c.open_price, high=c.high_price,
        low=c.low_price, close=c.close_price, quote_volume=c.quote_volume,
    ) for c in row.candles)


def _alignment(side: str, btc_regime: str) -> str:
    if btc_regime == "RANGE":
        return "NEUTRAL"
    if (btc_regime == "UPTREND" and side == "LONG") or (
        btc_regime == "DOWNTREND" and side == "SHORT"
    ):
        return "ALIGNED"
    return "OPPOSING"


def _priority(candidate: PreliminaryCandidate) -> tuple:
    alignment = {"ALIGNED": 0, "NEUTRAL": 1, "OPPOSING": 2}.get(
        candidate.btc_alignment, 3
    )
    setup = {"LEVEL_BREAKOUT_V1": 0, "TREND_PULLBACK_V1": 1,
             "RANGE_REJECTION_V1": 2}.get(candidate.setup, 3)
    return (
        alignment, setup,
        -(candidate.volume_multiple if candidate.volume_multiple is not None else 0.0),
        candidate.cost_r_estimate if candidate.cost_r_estimate is not None else float("inf"),
        -(candidate.quote_volume_24h_usd if candidate.quote_volume_24h_usd is not None else 0.0),
        candidate.symbol, candidate.side,
    )


def build_preliminary_screen(
    *,
    universe: UniverseSnapshot,
    candles: CandleBatch,
    instruments: Mapping[str, Instrument],
    now_ms: int,
    policy: SelectionPolicy = SelectionPolicy(),
    max_shortlist: int = DEFAULT_SHORTLIST_CAP,
) -> PreliminaryScreenBatch:
    """Screen all eligible contracts and produce at most one depth request per symbol.

    BTC context is mandatory. Missing candles/rules are recorded as UNSCORABLE.
    The ranking is a frozen, deterministic priority tuple, not a learned score.
    """
    if (not isinstance(universe, UniverseSnapshot)
            or not isinstance(candles, CandleBatch)
            or candles.universe_digest != universe.digest
            or candles.event_open_ms != universe.event_open_ms):
        raise ValueError("V5_PRELIMINARY_SOURCE_LINEAGE_INVALID")
    if type(now_ms) is not int or now_ms < max(universe.captured_at_ms, candles.finished_at_ms):
        raise ValueError("V5_PRELIMINARY_CLOCK_INVALID")
    if type(max_shortlist) is not int or not 0 <= max_shortlist <= DEFAULT_SHORTLIST_CAP:
        raise ValueError("V5_PRELIMINARY_SHORTLIST_CAP_INVALID")
    eligible = set(universe.eligible_symbols)
    if set(instruments) - eligible:
        raise ValueError("V5_PRELIMINARY_INSTRUMENT_OUTSIDE_UNIVERSE")
    candle_rows = {row.symbol: row for row in candles.coverage}
    if set(candle_rows) != eligible:
        raise ValueError("V5_PRELIMINARY_CANDLE_COVERAGE_INCOMPLETE")
    instrument_map = dict(instruments)
    market_map = {row.symbol: row for row in universe.records if row.eligible}

    btc_row = candle_rows.get("BTCUSDT")
    btc_regime = "UNKNOWN"
    if btc_row is not None and btc_row.status == "COMPLETE":
        btc_bars = _bars(btc_row)
        btc_atr = _atr(btc_bars)
        if math.isfinite(btc_atr) and btc_atr > 0:
            btc_regime = _regime(btc_bars, btc_atr)

    instrument_digests = sorted({
        inst.source_digest for inst in instrument_map.values()
        if isinstance(inst, Instrument) and len(inst.source_digest) == 64
    })
    instrument_source_digest = _digest(instrument_digests)
    raw: list[PreliminaryCandidate] = []

    for symbol in universe.eligible_symbols:
        candle_row = candle_rows[symbol]
        market = market_map[symbol]
        inst = instrument_map.get(symbol)
        for side in ("LONG", "SHORT"):
            reasons: list[str] = []
            setup = None
            regime = "UNKNOWN"
            alignment = "UNKNOWN"
            volume_multiple = None
            spread = None
            cost_r = None
            strength = None
            if btc_regime == "UNKNOWN":
                reasons.append("BTC_CONTEXT_UNAVAILABLE")
            else:
                alignment = _alignment(side, btc_regime)
            if candle_row.status != "COMPLETE":
                reasons.append("CANDLE_HISTORY_INCOMPLETE")
            if not market.data_complete or market.bid_price is None or market.ask_price is None:
                reasons.append("UNIVERSE_MARKET_CONTEXT_INCOMPLETE")
            if inst is None or inst.symbol != symbol or not inst.trading or (
                not math.isfinite(inst.tick_size) or inst.tick_size <= 0
                or not math.isfinite(inst.quantity_step) or inst.quantity_step <= 0
                or not math.isfinite(inst.min_notional) or inst.min_notional < 0
                or len(inst.source_digest) != 64
                or inst.captured_at_ms < universe.captured_at_ms
                or inst.captured_at_ms > now_ms
                or now_ms - inst.captured_at_ms > policy.max_instrument_age_ms
            ):
                reasons.append("INSTRUMENT_RULES_MISSING_OR_INVALID")
            if market.quote_volume_24h_usd is None or (
                market.quote_volume_24h_usd < policy.min_24h_quote_volume_usd
            ):
                reasons.append("INSUFFICIENT_24H_LIQUIDITY")
            if market.funding_rate is None or abs(market.funding_rate) > policy.max_abs_snapshot_funding_rate:
                reasons.append("FUNDING_SNAPSHOT_MISSING_OR_EXTREME")
            if market.bid_price and market.ask_price and market.ask_price > market.bid_price:
                midpoint = (market.bid_price + market.ask_price) / 2.0
                spread = (market.ask_price - market.bid_price) / midpoint
                if spread > policy.max_relative_spread:
                    reasons.append("SPREAD_TOO_WIDE")
            else:
                reasons.append("INVALID_BID_ASK")

            if candle_row.status == "COMPLETE":
                bars = _bars(candle_row)
                atr = _atr(bars)
                if not math.isfinite(atr) or atr <= 0:
                    reasons.append("ATR_INVALID")
                else:
                    regime = _regime(bars, atr)
                    setup, near = _setup(bars, side, atr, regime)
                    if setup is None:
                        reasons.append("NO_CONFIRMED_DIRECTIONAL_SETUP")
                    previous_volume = [bar.quote_volume for bar in bars[-21:-1]]
                    median_volume = sorted(previous_volume)[len(previous_volume)//2]
                    volume_multiple = (
                        bars[-1].quote_volume / median_volume
                        if median_volume > 0 else None
                    )
                    if market.bid_price is not None and market.ask_price is not None:
                        mid = (market.bid_price + market.ask_price) / 2.0
                        distance = atr
                        cost_r = ((market.ask_price - market.bid_price) + mid * (
                            ENTRY_FEE_RATE + EXIT_FEE_RATE
                            + ENTRY_SLIPPAGE_RATE + EXIT_SLIPPAGE_RATE
                        )) / distance
                        if cost_r > policy.max_modeled_entry_cost_r:
                            reasons.append("ECONOMIC_COST_TOO_HIGH")
                        strength = abs(bars[-1].close - bars[-2].close) / atr

            status = "ELIGIBLE" if not reasons else (
                "UNSCORABLE" if any(x in reasons for x in (
                    "BTC_CONTEXT_UNAVAILABLE", "CANDLE_HISTORY_INCOMPLETE",
                    "UNIVERSE_MARKET_CONTEXT_INCOMPLETE",
                    "INSTRUMENT_RULES_MISSING_OR_INVALID",
                )) else "REJECTED"
            )
            payload = {
                "version": VERSION, "event": universe.event_open_ms,
                "universe": universe.digest, "candles": candles.digest,
                "symbol": symbol, "side": side, "status": status,
                "reasons": reasons, "setup": setup, "regime": regime,
                "btc_regime": btc_regime, "alignment": alignment,
                "volume": market.quote_volume_24h_usd, "spread": spread,
                "volume_multiple": volume_multiple, "cost_r": cost_r,
                "strength": strength, "instrument": None if inst is None else asdict(inst),
                "bars": [asdict(x) for x in candle_row.candles],
            }
            raw.append(PreliminaryCandidate(
                symbol, side, status, "|".join(reasons) if reasons else "RANK_PENDING",
                setup, regime, btc_regime, alignment, market.quote_volume_24h_usd,
                spread, volume_multiple, cost_r, strength, _digest(payload), None,
            ))

    by_symbol: dict[str, list[PreliminaryCandidate]] = {}
    for candidate in raw:
        if candidate.status == "ELIGIBLE":
            by_symbol.setdefault(candidate.symbol, []).append(candidate)
    symbol_winners = [
        sorted(options, key=_priority)[0] for options in by_symbol.values()
    ]
    ranked = sorted(symbol_winners, key=_priority)
    selected = ranked[:max_shortlist]
    selected_rank = {item.symbol: rank + 1 for rank, item in enumerate(selected)}
    final_records: list[PreliminaryCandidate] = []
    for candidate in raw:
        rank = selected_rank.get(candidate.symbol) if candidate.side == next(
            (x.side for x in selected if x.symbol == candidate.symbol), None
        ) else None
        if rank is not None:
            final_records.append(PreliminaryCandidate(
                **{**asdict(candidate), "status": "SHORTLISTED",
                   "reason": "PRELIMINARY_RANKED_FOR_FRESH_DEPTH",
                   "shortlist_rank": rank}
            ))
        elif candidate.status == "ELIGIBLE":
            final_records.append(PreliminaryCandidate(
                **{**asdict(candidate), "status": "NOT_SHORTLISTED",
                   "reason": "BELOW_SHORTLIST_CUTOFF_OR_OTHER_SIDE_WON",
                   "shortlist_rank": None}
            ))
        else:
            final_records.append(candidate)
    final_records.sort(key=lambda x: (x.symbol, x.side))
    shortlist = tuple(item.symbol for item in selected)
    payload = {
        "version": VERSION, "event": universe.event_open_ms,
        "universe": universe.digest, "candles": candles.digest,
        "instrument_source": instrument_source_digest,
        "policy": policy.version, "btc_regime": btc_regime,
        "records": [asdict(x) for x in final_records],
        "shortlist": shortlist,
    }
    return PreliminaryScreenBatch(
        universe.event_open_ms, universe.digest, candles.digest,
        instrument_source_digest, policy.version, btc_regime,
        tuple(final_records), shortlist, _digest(payload),
    )


class V5PreliminaryScreenLedger:
    """Append-only V5 preliminary ranking and considered/rejected evidence."""

    def __init__(self, path: str | Path = "data/observation/v5/preliminary_screen.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_PRELIMINARY_LEDGER_MUST_LIVE_IN_V5_DIRECTORY")

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self.path), timeout=30) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS screen_batches(
                    digest TEXT PRIMARY KEY, event_open_ms INTEGER NOT NULL,
                    universe_digest TEXT NOT NULL, candle_digest TEXT NOT NULL,
                    policy_id TEXT NOT NULL, btc_regime TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS screen_candidates(
                    batch_digest TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                    status TEXT NOT NULL, shortlist_rank INTEGER,
                    digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                    PRIMARY KEY(batch_digest,symbol,side),
                    FOREIGN KEY(batch_digest) REFERENCES screen_batches(digest)
                );
                CREATE TRIGGER IF NOT EXISTS screen_batches_no_update
                  BEFORE UPDATE ON screen_batches
                  BEGIN SELECT RAISE(ABORT,'V5_PRELIMINARY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS screen_batches_no_delete
                  BEFORE DELETE ON screen_batches
                  BEGIN SELECT RAISE(ABORT,'V5_PRELIMINARY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS screen_candidates_no_update
                  BEFORE UPDATE ON screen_candidates
                  BEGIN SELECT RAISE(ABORT,'V5_PRELIMINARY_APPEND_ONLY'); END;
                CREATE TRIGGER IF NOT EXISTS screen_candidates_no_delete
                  BEFORE DELETE ON screen_candidates
                  BEGIN SELECT RAISE(ABORT,'V5_PRELIMINARY_APPEND_ONLY'); END;
            """)

    def record(self, batch: PreliminaryScreenBatch) -> str:
        if (not isinstance(batch, PreliminaryScreenBatch) or batch.version != VERSION
                or batch.order_authority != ORDER_AUTHORITY):
            raise ValueError("V5_PRELIMINARY_BATCH_INVALID")
        if (batch.btc_regime not in {"UPTREND", "DOWNTREND", "RANGE", "UNKNOWN"}
                or not batch.records or len(batch.records) % 2):
            raise ValueError("V5_PRELIMINARY_BATCH_SHAPE_INVALID")
        pairs = {(row.symbol, row.side) for row in batch.records}
        symbols = {row.symbol for row in batch.records}
        if (len(pairs) != len(batch.records)
                or any((symbol, side) not in pairs
                       for symbol in symbols for side in ("LONG", "SHORT"))
                or len(batch.shortlist_symbols) > DEFAULT_SHORTLIST_CAP
                or len(set(batch.shortlist_symbols)) != len(batch.shortlist_symbols)):
            raise ValueError("V5_PRELIMINARY_CANDIDATE_COVERAGE_INVALID")
        selected = [row for row in batch.records if row.status == "SHORTLISTED"]
        if (len(selected) != len(batch.shortlist_symbols)
                or len({row.symbol for row in selected}) != len(selected)
                or tuple(row.symbol for row in sorted(
                    selected, key=lambda row: row.shortlist_rank or 0
                )) != batch.shortlist_symbols
                or sorted(row.shortlist_rank for row in selected)
                   != list(range(1, len(selected) + 1))
                or any(len(row.feature_digest) != 64 for row in batch.records)):
            raise ValueError("V5_PRELIMINARY_SHORTLIST_LINEAGE_INVALID")
        expected = _digest({
            "version": VERSION, "event": batch.event_open_ms,
            "universe": batch.universe_digest, "candles": batch.candle_batch_digest,
            "instrument_source": batch.instrument_source_digest,
            "policy": batch.policy_id, "btc_regime": batch.btc_regime,
            "records": [asdict(x) for x in batch.records],
            "shortlist": batch.shortlist_symbols,
        })
        if expected != batch.digest:
            raise ValueError("V5_PRELIMINARY_BATCH_DIGEST_INVALID")
        raw = json.dumps(asdict(batch), sort_keys=True, separators=(",", ":"), allow_nan=False)
        with sqlite3.connect(str(self.path), timeout=30) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("INSERT OR IGNORE INTO screen_batches VALUES(?,?,?,?,?,?,?)", (
                batch.digest, batch.event_open_ms, batch.universe_digest,
                batch.candle_batch_digest, batch.policy_id, batch.btc_regime, raw,
            ))
            old = db.execute("SELECT payload_json FROM screen_batches WHERE digest=?",
                             (batch.digest,)).fetchone()
            if old is None or old[0] != raw:
                raise ValueError("V5_PRELIMINARY_BATCH_COLLISION")
            for row in batch.records:
                encoded = json.dumps(asdict(row), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False)
                db.execute("INSERT OR IGNORE INTO screen_candidates VALUES(?,?,?,?,?,?,?)", (
                    batch.digest, row.symbol, row.side, row.status, row.shortlist_rank,
                    row.feature_digest, encoded,
                ))
                old_row = db.execute(
                    "SELECT digest,payload_json FROM screen_candidates "
                    "WHERE batch_digest=? AND symbol=? AND side=?",
                    (batch.digest, row.symbol, row.side),
                ).fetchone()
                if old_row != (row.feature_digest, encoded):
                    raise ValueError("V5_PRELIMINARY_CANDIDATE_COLLISION")
        return batch.digest

    def status(self) -> dict[str, int | str]:
        if not self.path.is_file():
            return {"version": VERSION, "batches": 0, "candidates": 0,
                    "order_authority": ORDER_AUTHORITY}
        with sqlite3.connect(str(self.path)) as db:
            batches = db.execute("SELECT COUNT(*) FROM screen_batches").fetchone()[0]
            rows = db.execute("SELECT COUNT(*) FROM screen_candidates").fetchone()[0]
        return {"version": VERSION, "batches": batches, "candidates": rows,
                "order_authority": ORDER_AUTHORITY}


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_PRELIMINARY_SCREEN_HAS_NO_ORDER_AUTHORITY")
