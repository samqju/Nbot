from datetime import datetime, timezone
from decimal import Decimal

from nbot.domain import DataStatus
from nbot.market import CandleSnapshot, CompletedCandle
from nbot.structure import StructurePolicy, StructureScanner


INTERVALS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}
AS_OF_MS = 1_440_000_000 + 1000
DECISION_MS = AS_OF_MS + 5000


def candles(interval, direction="up", count=60, breakout=True):
    step = INTERVALS[interval]
    last_open = 1_440_000_000 - step
    first_open = last_open - (count - 1) * step
    rows = []
    for i in range(count):
        base = Decimal("100") + Decimal(i) * Decimal("0.3") if direction == "up" else Decimal("200") - Decimal(i) * Decimal("0.3")
        phase = i % 6
        if phase == 2:
            high, low, close = base + 3, base - Decimal("0.5"), base + Decimal("0.5")
        elif phase == 5:
            high, low, close = base + Decimal("0.5"), base - 3, base - Decimal("0.5")
        else:
            high, low, close = base + 1, base - 1, base + Decimal("0.1")
        open_price = base
        quote_volume = Decimal("10000")
        if i == count - 1 and breakout:
            if direction == "up":
                close, high, low = base + 5, base + 6, base - 1
            else:
                close, high, low = base - 5, base + 1, base - 6
            quote_volume = Decimal("30000")
        open_time = first_open + i * step
        rows.append(CompletedCandle(
            open_time_ms=open_time,
            close_time_ms=open_time + step - 1,
            open_price=open_price,
            high_price=high,
            low_price=low,
            close_price=close,
            base_volume=Decimal("100"),
            quote_volume=quote_volume,
            trade_count=10,
            taker_buy_base_volume=Decimal("50"),
            taker_buy_quote_volume=Decimal("5000"),
        ))
    return tuple(rows)


def snapshot(interval, direction="up", received_at_ms=AS_OF_MS + 500, status=DataStatus.COMPLETE, rows=None):
    return CandleSnapshot(
        snapshot_id=f"{interval}-snapshot",
        symbol="BTCUSDT",
        interval=interval,
        as_of_ms=AS_OF_MS,
        received_at=datetime.fromtimestamp(received_at_ms / 1000, timezone.utc),
        status=status,
        candles=rows if rows is not None else candles(interval, direction),
        forming_candle_count=1,
        source_digest=(interval[0] * 64),
    )


def scanner():
    return StructureScanner(StructurePolicy())


def test_full_structure_evidence_is_deterministic_and_two_sided():
    snapshots = {
        "1h": snapshot("1h", "up"),
        "4h": snapshot("4h", "up"),
        "5m": snapshot("5m", "up"),
        "15m": snapshot("15m", "up"),
    }
    source_ids = {key: f"record-{key}" for key in snapshots}
    result = scanner().analyze("BTCUSDT", snapshots, source_ids, DECISION_MS)
    repeated = scanner().analyze("BTCUSDT", snapshots, source_ids, DECISION_MS)
    assert result.status == DataStatus.COMPLETE
    assert result.deep_confirmation_status == DataStatus.COMPLETE
    assert result.long_score is not None and result.long_score > result.short_score
    assert result.features["trend_1h"] == "BULLISH"
    assert result.features["trend_4h"] == "BULLISH"
    assert result.features["bos_up_1h"] is True
    assert result.features["deep_confirmation_available"] is True
    assert result.source_digest == repeated.source_digest
    assert result.source_record_ids == tuple(sorted(source_ids.values()))


def test_bearish_structure_is_scored_independently_for_short():
    snapshots = {"1h": snapshot("1h", "down"), "4h": snapshot("4h", "down")}
    result = scanner().analyze(
        "BTCUSDT", snapshots, {"1h": "record-1h", "4h": "record-4h"}, DECISION_MS
    )
    assert result.status == DataStatus.COMPLETE
    assert result.short_score is not None and result.short_score > result.long_score
    assert "TREND_BEARISH_1H" in result.short_reason_codes


def test_missing_required_interval_is_unscorable_not_zero_score():
    result = scanner().analyze(
        "BTCUSDT", {"1h": snapshot("1h")},
        {"1h": "record-1h"}, DECISION_MS,
    )
    assert result.status == DataStatus.UNAVAILABLE
    assert result.long_score is None
    assert result.short_score is None
    assert "REQUIRED_INTERVAL_MISSING_4H" in result.quality_reason_codes


def test_late_candle_receive_time_is_unscorable():
    snapshots = {
        "1h": snapshot("1h"),
        "4h": snapshot("4h", received_at_ms=DECISION_MS + 1),
    }
    result = scanner().analyze(
        "BTCUSDT", snapshots, {"1h": "record-1h", "4h": "record-4h"}, DECISION_MS
    )
    assert result.status == DataStatus.UNAVAILABLE
    assert "CANDLE_DATA_RECEIVED_AFTER_DECISION_4H" in result.quality_reason_codes


def test_candle_sequence_gap_is_unscorable():
    rows = list(candles("1h"))
    rows[30] = CompletedCandle(
        **{
            **rows[30].__dict__,
            "open_time_ms": rows[30].open_time_ms + INTERVALS["1h"],
            "close_time_ms": rows[30].close_time_ms + INTERVALS["1h"],
        }
    )
    snapshots = {"1h": snapshot("1h", rows=tuple(rows)), "4h": snapshot("4h")}
    result = scanner().analyze(
        "BTCUSDT", snapshots, {"1h": "record-1h", "4h": "record-4h"}, DECISION_MS
    )
    assert result.status == DataStatus.UNAVAILABLE
    assert "CANDLE_SEQUENCE_GAP_1H" in result.quality_reason_codes


def test_deep_confirmation_can_be_partial_without_invalidating_full_structure():
    snapshots = {
        "1h": snapshot("1h"),
        "4h": snapshot("4h"),
        "15m": snapshot("15m"),
    }
    result = scanner().analyze(
        "BTCUSDT", snapshots,
        {"1h": "record-1h", "4h": "record-4h", "15m": "record-15m"},
        DECISION_MS,
    )
    assert result.status == DataStatus.COMPLETE
    assert result.deep_confirmation_status == DataStatus.PARTIAL
    assert result.features["deep_confirmation_available"] is False


def test_completed_candles_are_usable_even_when_forming_candles_were_seen():
    snapshots = {"1h": snapshot("1h"), "4h": snapshot("4h")}
    result = scanner().analyze(
        "BTCUSDT", snapshots, {"1h": "record-1h", "4h": "record-4h"}, DECISION_MS
    )
    assert result.status == DataStatus.COMPLETE


def test_structure_evidence_persists_source_lineage():
    snapshots = {"1h": snapshot("1h"), "4h": snapshot("4h")}
    result = scanner().analyze(
        "BTCUSDT", snapshots, {"1h": "record-1h", "4h": "record-4h"}, DECISION_MS
    )
    record = result.to_record_envelope("a" * 64)
    assert record.record_type == "market.structure"
    assert set(record.payload["source_record_ids"]) == {"record-1h", "record-4h"}
    assert record.payload["long_score"] is not None
