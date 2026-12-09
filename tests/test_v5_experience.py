"""Full-universe V5 candle coverage and decision ledger tests."""
from pathlib import Path
import hashlib
import json
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from nbot.observation.models import Candle, SourceCapture
from nbot.observation.v5_selection import Instrument
from nbot.observation.v5_market_quality_capture import (
    FullUniverseQualityBatch, SymbolQualityCoverage,
)
from nbot.observation.v5_preliminary_screen import PreliminaryScreenBatch
from nbot.observation.v5_shortlist_refresh import ShortlistMarketRefresh
from nbot.observation.v5_experience import (
    LOOKBACK, V5ExperienceLedger, build_candle_batch, build_decision_batch,
    run_v5_experience_cycle, submit_order,
)
from nbot.observation.v5_universe_capture import V5UniverseLedger
from nbot.observation.v5_universe_capture import build_universe_snapshot


def source_captures():
    return (
        SourceCapture("v5_full_exchange_info", 15_300_400, 15_300_500),
        SourceCapture("v5_full_ticker_24h", 15_300_510, 15_300_600),
        SourceCapture("v5_full_book_ticker", 15_300_610, 15_300_700),
        SourceCapture("v5_full_premium_index", 15_300_710, 15_300_800),
    )


def make_universe():
    info = {"symbols": [
        {"symbol":"BTCUSDT","status":"TRADING","contractType":"PERPETUAL","quoteAsset":"USDT"},
        {"symbol":"ETHUSDT","status":"TRADING","contractType":"PERPETUAL","quoteAsset":"USDT"},
    ]}
    tickers = [
        {"symbol":s,"quoteVolume":"50000000"} for s in ("BTCUSDT","ETHUSDT")
    ]
    books = [
        {"symbol":s,"bidPrice":"99","askPrice":"101"} for s in ("BTCUSDT","ETHUSDT")
    ]
    premiums = [
        {"symbol":s,"markPrice":"100","indexPrice":"100","lastFundingRate":"0.0001"}
        for s in ("BTCUSDT","ETHUSDT")
    ]
    return build_universe_snapshot(
        event_open_ms=15_000_000, captured_at_ms=15_300_800,
        exchange_info=info, ticker_24h=tickers, book_ticker=books,
        premium_index=premiums, source_captures=source_captures(),
    )


def candle(symbol, open_ms, close):
    return Candle(
        symbol=symbol, open_time_ms=open_ms, close_time_ms=open_ms+299_999,
        open_price=close, high_price=close+1, low_price=close-1,
        close_price=close+0.2, base_volume=100, quote_volume=100_000,
        trade_count=50, taker_buy_base_volume=55, taker_buy_quote_volume=55_000,
    )


class V5ExperienceTests(unittest.TestCase):
    def make_batch(self):
        universe = make_universe()
        first = universe.event_open_ms - (LOOKBACK-1)*300_000
        candles = {
            "BTCUSDT": {
                first+i*300_000: candle("BTCUSDT",first+i*300_000,100+i*0.1)
                for i in range(LOOKBACK)
            }
        }
        batch = build_candle_batch(
            universe=universe, started_at_ms=15_300_800,
            finished_at_ms=15_301_000, candles_by_symbol=candles,
            errors_by_symbol={"ETHUSDT":"simulated temporary public endpoint failure"},
        )
        return universe, batch

    def test_full_universe_candle_coverage_and_missing_symbol_retained(self):
        universe, batch = self.make_batch()
        self.assertEqual(set(batch.complete_symbols), {"BTCUSDT"})
        self.assertEqual(set(batch.incomplete_symbols), {"ETHUSDT"})
        self.assertFalse(batch.complete)
        eth = next(x for x in batch.coverage if x.symbol=="ETHUSDT")
        self.assertIn("temporary public endpoint failure", eth.reason)
        btc = next(x for x in batch.coverage if x.symbol=="BTCUSDT")
        self.assertEqual(len(btc.candles), LOOKBACK)

    def test_missing_or_wrong_candle_window_fails_closed(self):
        universe = make_universe()
        first = universe.event_open_ms - (LOOKBACK-1)*300_000
        partial = {"BTCUSDT": {first: candle("BTCUSDT",first,100)}}
        batch = build_candle_batch(
            universe=universe, started_at_ms=15_300_800,
            finished_at_ms=15_301_000, candles_by_symbol=partial,
            errors_by_symbol={},
        )
        self.assertEqual(batch.complete_symbols, ())
        self.assertEqual(set(batch.incomplete_symbols), {"BTCUSDT","ETHUSDT"})

    def test_decision_batch_has_both_sides_for_every_eligible_symbol(self):
        universe, candles = self.make_batch()
        decisions = build_decision_batch(universe=universe,candles=candles)
        self.assertEqual(len(decisions.records), 4)
        self.assertEqual(
            {(x.symbol,x.side) for x in decisions.records},
            {(s,side) for s in ("BTCUSDT","ETHUSDT") for side in ("LONG","SHORT")},
        )
        self.assertEqual(len(decisions.unscorable), 2)
        self.assertEqual(len(decisions.rejected), 2)
        # Even with valid candles, no candidate passes without instrument and depth.
        self.assertTrue(all("INSTRUMENT_RULES_MISSING_OR_INVALID" in x.reason
                            for x in decisions.rejected))
        self.assertFalse(decisions.qualified)

    def test_append_only_ledger_records_all_bars_and_decisions_idempotently(self):
        universe, candles = self.make_batch()
        decisions = build_decision_batch(universe=universe,candles=candles)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"v5"/"experience.db"
            ledger = V5ExperienceLedger(path)
            ledger.initialize()
            ledger.record_candles(candles)
            ledger.record_candles(candles)
            ledger.record_decisions(decisions)
            ledger.record_decisions(decisions)
            status = ledger.status()
            self.assertEqual(status["candle_batches"],1)
            self.assertEqual(status["candle_rows"],LOOKBACK)
            self.assertEqual(status["decisions"],4)
            with sqlite3.connect(path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError,"APPEND_ONLY"):
                    db.execute("DELETE FROM candle_rows")
                with self.assertRaisesRegex(sqlite3.DatabaseError,"APPEND_ONLY"):
                    db.execute("UPDATE decision_records SET status='QUALIFIED'")

    def test_decision_batch_cannot_be_recorded_without_candle_batch(self):
        universe, candles = self.make_batch()
        decisions = build_decision_batch(universe=universe,candles=candles)
        with tempfile.TemporaryDirectory() as td:
            ledger = V5ExperienceLedger(Path(td)/"v5"/"experience.db")
            ledger.initialize()
            with self.assertRaisesRegex(ValueError,"CANDLE_LINEAGE_INVALID"):
                ledger.record_decisions(decisions)

    def test_explicit_cycle_persists_inventory_candles_and_decisions(self):
        universe, candles = self.make_batch()
        instrument_capture = SourceCapture("v5_full_universe_exchange_info", 15_301_100, 15_301_200)
        instruments = tuple(
            Instrument(s, 0.01, 0.001, 5.0, True, 15_301_200,
                       min_qty=0.001, max_qty=1_000_000, source_digest=("a" if s=="BTCUSDT" else "b")*64)
            for s in ("BTCUSDT", "ETHUSDT")
        )
        quality = FullUniverseQualityBatch(
            universe.event_open_ms, universe.captured_at_ms, instrument_capture,
            instruments, (), tuple(SymbolQualityCoverage(
                s, "CAPTURED", None, instruments[i].source_digest,
                "NOT_REQUESTED", None, None,
            ) for i, s in enumerate(("BTCUSDT", "ETHUSDT"))),
            (), "q"*64,
        )
        screen = PreliminaryScreenBatch(
            universe.event_open_ms, universe.digest, candles.digest, "i"*64,
            "policy", "UPTREND", (), (), "s"*64,
        )
        refresh_payload = {
            "version": "NBOT_V5_SHORTLIST_MARKET_REFRESH_V1",
            "event": universe.event_open_ms, "screen_digest": screen.digest,
            "screen_finished_at_ms": 15_301_300, "finished_at_ms": 15_301_400,
            "records": [],
        }
        refresh_digest = hashlib.sha256(json.dumps(
            refresh_payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()
        refresh = ShortlistMarketRefresh(
            universe.event_open_ms, screen.digest, 15_301_300, 15_301_400,
            (), refresh_digest,
        )
        class DummyStore:
            def initialize(self): pass
            def record(self, *_args): pass
        client = SimpleNamespace(
            local_time_ms=lambda: 15_301_300,
            server_time_ms=lambda: 15_301_300,
        )
        with tempfile.TemporaryDirectory() as td:
            universe_store = V5UniverseLedger(Path(td)/"v5"/"universe.db")
            experience_store = V5ExperienceLedger(Path(td)/"v5"/"experience.db")
            with patch("nbot.observation.v5_experience.capture_full_universe",
                       return_value=universe), patch(
                "nbot.observation.v5_experience.capture_full_universe_candles",
                return_value=candles,
            ), patch(
                "nbot.observation.v5_experience.capture_full_universe_quality",
                return_value=quality,
            ), patch(
                "nbot.observation.v5_preliminary_screen.build_preliminary_screen",
                return_value=screen,
            ), patch(
                "nbot.observation.v5_shortlist_refresh.capture_shortlist_market_refresh",
                return_value=refresh,
            ), patch(
                "nbot.observation.v5_experience.attach_shortlist_depths",
                return_value=quality,
            ):
                result = run_v5_experience_cycle(
                    client, event_open_ms=universe.event_open_ms,
                    universe_ledger=universe_store,
                    experience_ledger=experience_store,
                    market_quality_ledger=DummyStore(),
                    preliminary_ledger=DummyStore(),
                )
            self.assertEqual(result.eligible_symbols, 2)
            self.assertEqual(result.complete_candle_symbols, 1)
            self.assertEqual(result.incomplete_candle_symbols, 1)
            self.assertEqual(result.shortlisted_symbols, 0)
            self.assertEqual(result.rejected_decisions, 2)
            self.assertEqual(result.unscorable_decisions, 2)
            self.assertEqual(universe_store.status()["scans"], 1)
            self.assertEqual(experience_store.status()["decisions"], 4)

    def test_path_and_order_authority_are_restricted(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,"V5_DIRECTORY"):
                V5ExperienceLedger(Path(td)/"v4"/"experience.db")
        with self.assertRaisesRegex(RuntimeError,"NO_ORDER_AUTHORITY"):
            submit_order()


if __name__ == "__main__":
    unittest.main()
