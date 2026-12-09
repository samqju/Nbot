"""Tests for V5 preliminary cross-market screening and ranking."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from nbot.observation.models import Candle, SourceCapture
from nbot.observation.v5_experience import LOOKBACK, build_candle_batch
from nbot.observation.v5_preliminary_screen import (
    V5PreliminaryScreenLedger, build_preliminary_screen, submit_order,
)
from nbot.observation.v5_selection import Instrument
from nbot.observation.v5_universe_capture import build_universe_snapshot


EVENT = 15_000_000
CAPTURED = 15_300_800
NOW = 15_302_000


def make_inputs(symbols=("BTCUSDT", "ETHUSDT"), *, incomplete=()):
    info = {"symbols": [
        {"symbol": s, "status": "TRADING", "contractType": "PERPETUAL",
         "quoteAsset": "USDT"} for s in symbols
    ]}
    tickers = [{"symbol": s, "quoteVolume": "50000000"} for s in symbols]
    books = [{"symbol": s, "bidPrice": "100", "askPrice": "100.01"}
             for s in symbols]
    premiums = [{"symbol": s, "markPrice": "100", "indexPrice": "100",
                 "lastFundingRate": "0.0001"} for s in symbols]
    sources = (
        SourceCapture("v5_full_exchange_info", 15_300_400, 15_300_500),
        SourceCapture("v5_full_ticker_24h", 15_300_510, 15_300_600),
        SourceCapture("v5_full_book_ticker", 15_300_610, 15_300_700),
        SourceCapture("v5_full_premium_index", 15_300_710, 15_300_800),
    )
    universe = build_universe_snapshot(
        event_open_ms=EVENT, captured_at_ms=CAPTURED,
        exchange_info=info, ticker_24h=tickers, book_ticker=books,
        premium_index=premiums, source_captures=sources,
    )
    first = EVENT - (LOOKBACK - 1) * 300_000
    candles_by_symbol = {}
    errors = {}
    for symbol in symbols:
        if symbol in incomplete:
            errors[symbol] = "fixture_history_missing"
            continue
        rows = {}
        for i in range(LOOKBACK):
            open_ms = first + i * 300_000
            opening = 100.0 + i * 0.2
            last = i == LOOKBACK - 1
            rows[open_ms] = Candle(
                symbol=symbol, open_time_ms=open_ms,
                close_time_ms=open_ms + 299_999,
                open_price=opening,
                high_price=opening + (0.70 if last else 0.40),
                low_price=opening - (0.10 if last else 0.40),
                close_price=opening + (0.65 if last else 0.20),
                base_volume=1000,
                quote_volume=200_000 if last else 100_000,
                trade_count=100, taker_buy_base_volume=600,
                taker_buy_quote_volume=60_000,
            )
        candles_by_symbol[symbol] = rows
    candle_batch = build_candle_batch(
        universe=universe, started_at_ms=CAPTURED, finished_at_ms=15_301_000,
        candles_by_symbol=candles_by_symbol, errors_by_symbol=errors,
    )
    instruments = {
        symbol: Instrument(
            symbol=symbol, tick_size=0.01, quantity_step=0.001,
            min_notional=5.0, trading=True, captured_at_ms=15_301_100,
            min_qty=0.001, max_qty=100000.0, source_digest="a" * 64,
        ) for symbol in symbols
    }
    return universe, candle_batch, instruments


class V5PreliminaryScreenTests(unittest.TestCase):
    def test_full_universe_both_sides_and_btc_context(self):
        universe, candles, instruments = make_inputs()
        batch = build_preliminary_screen(
            universe=universe, candles=candles, instruments=instruments,
            now_ms=NOW,
        )
        self.assertEqual(len(batch.records), 4)
        self.assertEqual(batch.btc_regime, "UPTREND")
        eth_long = next(x for x in batch.records
                        if x.symbol == "ETHUSDT" and x.side == "LONG")
        eth_short = next(x for x in batch.records
                         if x.symbol == "ETHUSDT" and x.side == "SHORT")
        self.assertEqual(eth_long.status, "SHORTLISTED")
        self.assertEqual(eth_long.btc_alignment, "ALIGNED")
        self.assertEqual(eth_long.setup, "LEVEL_BREAKOUT_V1")
        self.assertEqual(eth_short.status, "REJECTED")
        self.assertEqual(batch.shortlist_symbols, ("BTCUSDT", "ETHUSDT"))

    def test_missing_symbol_history_is_retained_as_unscorable(self):
        universe, candles, instruments = make_inputs(incomplete=("ETHUSDT",))
        batch = build_preliminary_screen(
            universe=universe, candles=candles, instruments=instruments,
            now_ms=NOW,
        )
        eth = [x for x in batch.records if x.symbol == "ETHUSDT"]
        self.assertEqual(len(eth), 2)
        self.assertTrue(all(x.status == "UNSCORABLE" for x in eth))
        self.assertTrue(all("CANDLE_HISTORY_INCOMPLETE" in x.reason for x in eth))

    def test_missing_btc_context_blocks_shortlist(self):
        universe, candles, instruments = make_inputs(incomplete=("BTCUSDT",))
        batch = build_preliminary_screen(
            universe=universe, candles=candles, instruments=instruments,
            now_ms=NOW,
        )
        self.assertEqual(batch.btc_regime, "UNKNOWN")
        self.assertEqual(batch.shortlist_symbols, ())
        self.assertTrue(all(x.status == "UNSCORABLE" for x in batch.records))

    def test_shortlist_never_exceeds_twenty(self):
        symbols = ("BTCUSDT",) + tuple(f"ALT{i:02d}USDT" for i in range(22))
        universe, candles, instruments = make_inputs(symbols)
        batch = build_preliminary_screen(
            universe=universe, candles=candles, instruments=instruments,
            now_ms=NOW,
        )
        self.assertLessEqual(len(batch.shortlist_symbols), 20)
        self.assertEqual(len(batch.records), len(symbols) * 2)
        self.assertEqual(len(set(batch.shortlist_symbols)), len(batch.shortlist_symbols))

    def test_ledger_is_idempotent_and_append_only(self):
        universe, candles, instruments = make_inputs()
        batch = build_preliminary_screen(
            universe=universe, candles=candles, instruments=instruments,
            now_ms=NOW,
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "v5" / "preliminary.db"
            ledger = V5PreliminaryScreenLedger(path)
            ledger.initialize()
            ledger.record(batch)
            ledger.record(batch)
            self.assertEqual(ledger.status()["batches"], 1)
            self.assertEqual(ledger.status()["candidates"], 4)
            with sqlite3.connect(path) as db:
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("DELETE FROM screen_candidates")
                with self.assertRaisesRegex(sqlite3.DatabaseError, "APPEND_ONLY"):
                    db.execute("UPDATE screen_batches SET btc_regime='RANGE'")

    def test_no_order_authority(self):
        with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
            submit_order("ETHUSDT", "BUY")


if __name__ == "__main__":
    unittest.main()
