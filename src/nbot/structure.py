"""Deterministic, point-in-time multi-timeframe market-structure evidence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from types import MappingProxyType

from .dataset import _digest, _jsonable
from .domain import DataStatus, RecordEnvelope, Side
from .identity import stable_id
from .market import CandleSnapshot, CompletedCandle


class StructureError(ValueError):
    """Invalid structural scanner policy or evidence."""


@dataclass(frozen=True, slots=True)
class StructurePolicy:
    version: str = "structure-evidence-v1"
    required_intervals: tuple[str, ...] = ("1h", "4h")
    deep_intervals: tuple[str, ...] = ("5m", "15m")
    minimum_candles: int = 40
    pivot_left: int = 2
    pivot_right: int = 2
    atr_period: int = 14
    volume_lookback: int = 20
    range_lookback: int = 20
    swing_tolerance_fraction: Decimal = Decimal("0.005")

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise StructureError("structure policy version must be non-empty")
        if not isinstance(self.required_intervals, tuple) or not self.required_intervals or len(set(self.required_intervals)) != len(self.required_intervals):
            raise StructureError("required_intervals must be a non-empty unique tuple")
        if not isinstance(self.deep_intervals, tuple) or len(set(self.deep_intervals)) != len(self.deep_intervals):
            raise StructureError("deep_intervals must be a unique tuple")
        if set(self.required_intervals) & set(self.deep_intervals):
            raise StructureError("required and deep intervals must not overlap")
        for name in ("minimum_candles", "pivot_left", "pivot_right", "atr_period", "volume_lookback", "range_lookback"):
            value = getattr(self, name)
            if type(value) is not int or value < 2:
                raise StructureError(f"{name} must be an integer >= 2")
        if not isinstance(self.swing_tolerance_fraction, Decimal) or not (
            self.swing_tolerance_fraction.is_finite()
            and Decimal("0") < self.swing_tolerance_fraction < Decimal("0.1")
        ):
            raise StructureError("swing_tolerance_fraction must be a Decimal in (0, 0.1)")


@dataclass(frozen=True, slots=True)
class _Pivot:
    index: int
    price: Decimal


@dataclass(frozen=True, slots=True)
class StructureEvidence:
    symbol: str
    decision_time_ms: int
    as_of_ms: int
    received_at_ms: int
    status: DataStatus
    deep_confirmation_status: DataStatus
    features: Mapping[str, object]
    long_score: Decimal | None
    short_score: Decimal | None
    quality_reason_codes: tuple[str, ...]
    long_reason_codes: tuple[str, ...]
    short_reason_codes: tuple[str, ...]
    source_record_ids: tuple[str, ...]
    source_digest: str
    policy_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise StructureError("structure evidence symbol must be non-empty")
        for name in ("decision_time_ms", "as_of_ms", "received_at_ms"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise StructureError(f"{name} must be a non-negative integer")
        if self.as_of_ms > self.decision_time_ms or self.received_at_ms > self.decision_time_ms:
            raise StructureError("structure evidence cannot use future or late data")
        if not isinstance(self.status, DataStatus) or not isinstance(self.deep_confirmation_status, DataStatus):
            raise StructureError("structure statuses must use DataStatus")
        for name in ("long_score", "short_score"):
            value = getattr(self, name)
            if self.status == DataStatus.COMPLETE:
                if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                    raise StructureError(f"{name} must be a non-negative finite Decimal for complete evidence")
            elif value is not None:
                raise StructureError(f"{name} must be None when evidence is not complete")
        for name in ("quality_reason_codes", "long_reason_codes", "short_reason_codes", "source_record_ids"):
            value = getattr(self, name)
            if not isinstance(value, tuple) or any(not isinstance(item, str) or not item for item in value):
                raise StructureError(f"{name} must be a tuple of non-empty strings")
        if self.source_record_ids != tuple(sorted(set(self.source_record_ids))):
            raise StructureError("source_record_ids must be sorted and unique")
        if len(self.source_digest) != 64 or any(ch not in "0123456789abcdef" for ch in self.source_digest):
            raise StructureError("source_digest must be a lowercase SHA-256 digest")
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise StructureError("policy_version must be non-empty")
        if not isinstance(self.features, Mapping):
            raise StructureError("features must be a mapping")
        object.__setattr__(self, "features", MappingProxyType(dict(self.features)))

    @property
    def record_id(self) -> str:
        return stable_id(
            "v6-structure-evidence", self.symbol, str(self.decision_time_ms),
            self.source_digest, self.policy_version,
        )

    def to_record_envelope(self, config_digest: str) -> RecordEnvelope:
        return RecordEnvelope(
            record_id=self.record_id,
            record_type="market.structure",
            schema_version=1,
            occurred_at=datetime.fromtimestamp(self.decision_time_ms / 1000, timezone.utc),
            payload={
                "symbol": self.symbol,
                "decision_time_ms": self.decision_time_ms,
                "as_of_ms": self.as_of_ms,
                "received_at_ms": self.received_at_ms,
                "status": self.status.value,
                "deep_confirmation_status": self.deep_confirmation_status.value,
                "features": _jsonable(self.features),
                "long_score": None if self.long_score is None else str(self.long_score),
                "short_score": None if self.short_score is None else str(self.short_score),
                "quality_reason_codes": list(self.quality_reason_codes),
                "long_reason_codes": list(self.long_reason_codes),
                "short_reason_codes": list(self.short_reason_codes),
                "source_record_ids": list(self.source_record_ids),
                "source_digest": self.source_digest,
                "policy_version": self.policy_version,
            },
            config_digest=config_digest,
        )


class StructureScanner:
    """Builds deterministic multi-timeframe evidence without model fitting."""

    _INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}

    def __init__(self, policy: StructurePolicy | None = None) -> None:
        self.policy = policy or StructurePolicy()

    def derive_protective_stop(
        self,
        evidence: StructureEvidence,
        side: Side,
        reference_entry_price: Decimal,
        tick_size: Decimal,
    ) -> Decimal:
        """Derive a conservative stop from a confirmed 1h/4h swing and ATR buffer."""
        if evidence.status != DataStatus.COMPLETE:
            raise StructureError("structural stop requires complete evidence")
        if not isinstance(side, Side):
            raise StructureError("structural stop side is invalid")
        if (
            not isinstance(reference_entry_price, Decimal)
            or not reference_entry_price.is_finite()
            or reference_entry_price <= 0
            or not isinstance(tick_size, Decimal)
            or not tick_size.is_finite()
            or tick_size <= 0
        ):
            raise StructureError("structural stop reference price and tick must be positive")
        candidates: list[Decimal] = []
        for interval in self.policy.required_intervals:
            if interval not in {"1h", "4h"}:
                continue
            if side == Side.LONG:
                swing = evidence.features.get(f"last_swing_low_{interval}")
                atr = evidence.features.get(f"atr_{interval}")
                if not isinstance(swing, Decimal) or not isinstance(atr, Decimal):
                    continue
                raw_stop = swing - atr * Decimal("0.25")
                if raw_stop > 0 and raw_stop < reference_entry_price:
                    rounded = (raw_stop / tick_size).to_integral_value(rounding=ROUND_DOWN) * tick_size
                    if rounded > 0 and rounded < reference_entry_price:
                        candidates.append(rounded)
            else:
                swing = evidence.features.get(f"last_swing_high_{interval}")
                atr = evidence.features.get(f"atr_{interval}")
                if not isinstance(swing, Decimal) or not isinstance(atr, Decimal):
                    continue
                raw_stop = swing + atr * Decimal("0.25")
                if raw_stop > reference_entry_price:
                    rounded = (raw_stop / tick_size).to_integral_value(rounding=ROUND_UP) * tick_size
                    if rounded > reference_entry_price:
                        candidates.append(rounded)
        if not candidates:
            raise StructureError("no valid confirmed swing and ATR combination for protective stop")
        return max(candidates) if side == Side.LONG else min(candidates)

    def analyze(
        self,
        symbol: str,
        snapshots: Mapping[str, CandleSnapshot],
        source_record_ids: Mapping[str, str],
        decision_time_ms: int,
    ) -> StructureEvidence:
        if not isinstance(symbol, str) or not symbol.strip():
            raise StructureError("symbol must be non-empty")
        if type(decision_time_ms) is not int or decision_time_ms < 0:
            raise StructureError("decision_time_ms must be a non-negative integer")

        required: dict[str, CandleSnapshot] = {}
        reasons: list[str] = []
        for interval in self.policy.required_intervals:
            snapshot = snapshots.get(interval)
            if snapshot is None:
                reasons.append(f"REQUIRED_INTERVAL_MISSING_{interval.upper()}")
                continue
            status_reason = self._validate_snapshot(symbol, interval, snapshot, decision_time_ms)
            if status_reason:
                reasons.append(status_reason)
                continue
            if interval not in source_record_ids:
                reasons.append(f"CANDLE_SOURCE_RECORD_MISSING_{interval.upper()}")
                continue
            required[interval] = snapshot

        if reasons:
            return self._unscorable(symbol, snapshots, source_record_ids, decision_time_ms, reasons)

        deep: dict[str, CandleSnapshot] = {}
        deep_reasons = []
        for interval in self.policy.deep_intervals:
            snapshot = snapshots.get(interval)
            if snapshot is None:
                continue
            status_reason = self._validate_snapshot(symbol, interval, snapshot, decision_time_ms)
            if status_reason or interval not in source_record_ids:
                deep_reasons.append(status_reason or f"CANDLE_SOURCE_RECORD_MISSING_{interval.upper()}")
                continue
            deep[interval] = snapshot

        features: dict[str, object] = {
            "deep_confirmation_available": False,
        }
        interval_results = {}
        for interval, snapshot in {**required, **deep}.items():
            result = self._analyze_interval(snapshot.candles)
            interval_results[interval] = result
            features.update({f"{key}_{interval}": value for key, value in result.items()})

        long_score = Decimal("0")
        short_score = Decimal("0")
        long_reasons: list[str] = []
        short_reasons: list[str] = []
        for interval in self.policy.required_intervals:
            result = interval_results[interval]
            weight = Decimal("2") if interval == "1h" else Decimal("1.5")
            if result["trend"] == "BULLISH":
                long_score += weight
                long_reasons.append(f"TREND_BULLISH_{interval.upper()}")
            elif result["trend"] == "BEARISH":
                short_score += weight
                short_reasons.append(f"TREND_BEARISH_{interval.upper()}")
            if result["bos_up"]:
                long_score += Decimal("2")
                long_reasons.append(f"BREAK_OF_STRUCTURE_UP_{interval.upper()}")
            if result["bos_down"]:
                short_score += Decimal("2")
                short_reasons.append(f"BREAK_OF_STRUCTURE_DOWN_{interval.upper()}")
            if result["range_breakout_up"]:
                long_score += Decimal("1")
                long_reasons.append(f"RANGE_BREAKOUT_UP_{interval.upper()}")
            if result["range_breakout_down"]:
                short_score += Decimal("1")
                short_reasons.append(f"RANGE_BREAKOUT_DOWN_{interval.upper()}")
            if result["double_bottom"] == "CONFIRMED":
                long_score += Decimal("1")
                long_reasons.append(f"DOUBLE_BOTTOM_CONFIRMED_{interval.upper()}")
            if result["double_top"] == "CONFIRMED":
                short_score += Decimal("1")
                short_reasons.append(f"DOUBLE_TOP_CONFIRMED_{interval.upper()}")
            if result["ascending_triangle"] == "CONFIRMED":
                long_score += Decimal("1")
                long_reasons.append(f"ASCENDING_TRIANGLE_CONFIRMED_{interval.upper()}")
            if result["descending_triangle"] == "CONFIRMED":
                short_score += Decimal("1")
                short_reasons.append(f"DESCENDING_TRIANGLE_CONFIRMED_{interval.upper()}")

        if "1h" in interval_results and "4h" in interval_results:
            trend_1h = interval_results["1h"]["trend"]
            trend_4h = interval_results["4h"]["trend"]
            if trend_1h == trend_4h == "BULLISH":
                long_score += Decimal("1")
                long_reasons.append("MULTI_TIMEFRAME_BULLISH_ALIGNMENT")
            elif trend_1h == trend_4h == "BEARISH":
                short_score += Decimal("1")
                short_reasons.append("MULTI_TIMEFRAME_BEARISH_ALIGNMENT")

        for interval in self.policy.deep_intervals:
            result = interval_results.get(interval)
            if result is None:
                continue
            deep_weight = Decimal("1") if interval == "15m" else Decimal("0.5")
            if result["engulfing_bullish"]:
                long_score += deep_weight
                long_reasons.append(f"BULLISH_ENGULFING_{interval.upper()}")
            if result["engulfing_bearish"]:
                short_score += deep_weight
                short_reasons.append(f"BEARISH_ENGULFING_{interval.upper()}")
            if result["range_breakout_up"]:
                long_score += deep_weight
                long_reasons.append(f"DEEP_RANGE_BREAKOUT_UP_{interval.upper()}")
            if result["range_breakout_down"]:
                short_score += deep_weight
                short_reasons.append(f"DEEP_RANGE_BREAKOUT_DOWN_{interval.upper()}")
            if result["volume_ratio"] is not None and result["volume_ratio"] >= Decimal("1.5"):
                if result["range_breakout_up"] or result["engulfing_bullish"]:
                    long_score += Decimal("0.5")
                    long_reasons.append(f"VOLUME_CONFIRMATION_{interval.upper()}")
                if result["range_breakout_down"] or result["engulfing_bearish"]:
                    short_score += Decimal("0.5")
                    short_reasons.append(f"VOLUME_CONFIRMATION_{interval.upper()}")

        all_snapshots = {**required, **deep}
        source_ids = tuple(sorted({source_record_ids[key] for key in all_snapshots}))
        as_of_ms = max(item.as_of_ms for item in all_snapshots.values())
        received_at_ms = max(self._datetime_ms(item.received_at) for item in all_snapshots.values())
        deep_status = (
            DataStatus.COMPLETE if self.policy.deep_intervals and len(deep) == len(self.policy.deep_intervals)
            else DataStatus.PARTIAL if deep or deep_reasons
            else DataStatus.UNAVAILABLE
        )
        features["deep_confirmation_available"] = deep_status == DataStatus.COMPLETE
        digest = _digest({
            "symbol": symbol,
            "decision_time_ms": decision_time_ms,
            "policy_version": self.policy.version,
            "snapshot_digests": {key: value.source_digest for key, value in sorted(all_snapshots.items())},
            "source_record_ids": list(source_ids),
            "features": features,
            "long_score": str(long_score),
            "short_score": str(short_score),
        })
        return StructureEvidence(
            symbol=symbol,
            decision_time_ms=decision_time_ms,
            as_of_ms=as_of_ms,
            received_at_ms=received_at_ms,
            status=DataStatus.COMPLETE,
            deep_confirmation_status=deep_status,
            features=features,
            long_score=long_score,
            short_score=short_score,
            quality_reason_codes=(),
            long_reason_codes=tuple(sorted(set(long_reasons))),
            short_reason_codes=tuple(sorted(set(short_reasons))),
            source_record_ids=source_ids,
            source_digest=digest,
            policy_version=self.policy.version,
        )

    def _unscorable(self, symbol, snapshots, source_record_ids, decision_time_ms, reasons):
        usable = {
            key: value for key, value in snapshots.items()
            if key in source_record_ids and value.symbol == symbol
            and self._datetime_ms(value.received_at) <= decision_time_ms
            and value.as_of_ms <= decision_time_ms
        }
        source_ids = tuple(sorted({source_record_ids[key] for key in usable}))
        as_of_ms = max((item.as_of_ms for item in usable.values()), default=0)
        received_at_ms = max((self._datetime_ms(item.received_at) for item in usable.values()), default=0)
        digest = _digest({
            "symbol": symbol, "decision_time_ms": decision_time_ms,
            "policy_version": self.policy.version,
            "reasons": sorted(set(reasons)),
            "snapshot_digests": {key: value.source_digest for key, value in sorted(usable.items())},
            "source_record_ids": list(source_ids),
        })
        return StructureEvidence(
            symbol=symbol, decision_time_ms=decision_time_ms, as_of_ms=as_of_ms,
            received_at_ms=received_at_ms, status=DataStatus.UNAVAILABLE,
            deep_confirmation_status=DataStatus.UNAVAILABLE, features={},
            long_score=None, short_score=None,
            quality_reason_codes=tuple(sorted(set(reasons))),
            long_reason_codes=(), short_reason_codes=(),
            source_record_ids=source_ids, source_digest=digest,
            policy_version=self.policy.version,
        )

    def _validate_snapshot(self, symbol, interval, snapshot, decision_time_ms):
        if snapshot.symbol != symbol or snapshot.interval != interval:
            return f"CANDLE_IDENTITY_MISMATCH_{interval.upper()}"
        if snapshot.status != DataStatus.COMPLETE:
            return f"CANDLE_DATA_NOT_COMPLETE_{interval.upper()}"
        if snapshot.as_of_ms > decision_time_ms or self._datetime_ms(snapshot.received_at) > decision_time_ms:
            return f"CANDLE_DATA_RECEIVED_AFTER_DECISION_{interval.upper()}"
        interval_ms = self._INTERVAL_MS.get(interval)
        if interval_ms is None:
            return f"CANDLE_INTERVAL_UNSUPPORTED_{interval.upper()}"
        candles = snapshot.candles
        if len(candles) < self.policy.minimum_candles:
            return f"CANDLE_HISTORY_TOO_SHORT_{interval.upper()}"
        previous_open = None
        if snapshot.received_at.tzinfo is None:
            return f"CANDLE_RECEIVE_TIME_INVALID_{interval.upper()}"
        for candle in candles:
            if (
                not self._valid_candle(candle)
                or candle.open_time_ms % interval_ms != 0
                or candle.close_time_ms - candle.open_time_ms != interval_ms - 1
            ):
                return f"CANDLE_ROW_INVALID_{interval.upper()}"
            if candle.close_time_ms >= snapshot.as_of_ms or candle.close_time_ms >= decision_time_ms:
                return f"FORMING_OR_FUTURE_CANDLE_{interval.upper()}"
            if previous_open is not None and candle.open_time_ms - previous_open != interval_ms:
                return f"CANDLE_SEQUENCE_GAP_{interval.upper()}"
            previous_open = candle.open_time_ms
        return None

    @staticmethod
    def _valid_candle(candle: CompletedCandle) -> bool:
        prices = (candle.open_price, candle.high_price, candle.low_price, candle.close_price)
        volumes = (candle.base_volume, candle.quote_volume, candle.taker_buy_base_volume, candle.taker_buy_quote_volume)
        return (
            type(candle.open_time_ms) is int and type(candle.close_time_ms) is int
            and candle.open_time_ms >= 0 and candle.close_time_ms > candle.open_time_ms
            and all(isinstance(value, Decimal) and value.is_finite() and value > 0 for value in prices)
            and candle.high_price >= max(candle.open_price, candle.close_price, candle.low_price)
            and candle.low_price <= min(candle.open_price, candle.close_price, candle.high_price)
            and all(isinstance(value, Decimal) and value.is_finite() and value >= 0 for value in volumes)
            and type(candle.trade_count) is int and candle.trade_count >= 0
        )

    def _analyze_interval(self, candles: tuple[CompletedCandle, ...]) -> dict[str, object]:
        highs = [_Pivot(i, candle.high_price) for i, candle in enumerate(candles) if self._is_pivot(candles, i, high=True)]
        lows = [_Pivot(i, candle.low_price) for i, candle in enumerate(candles) if self._is_pivot(candles, i, high=False)]
        last = candles[-1]
        atr = self._atr(candles, self.policy.atr_period)
        trend = self._trend(highs, lows)
        last_swing_high = highs[-1].price if highs else None
        last_swing_low = lows[-1].price if lows else None
        previous = candles[-self.policy.range_lookback - 1:-1]
        range_high = max((item.high_price for item in previous), default=None)
        range_low = min((item.low_price for item in previous), default=None)
        bos_up = last_swing_high is not None and last.close_price > last_swing_high
        bos_down = last_swing_low is not None and last.close_price < last_swing_low
        breakout_up = range_high is not None and last.close_price > range_high
        breakout_down = range_low is not None and last.close_price < range_low
        volume_average = sum((item.quote_volume for item in candles[-self.policy.volume_lookback - 1:-1]), Decimal("0")) / Decimal(self.policy.volume_lookback)
        volume_ratio = last.quote_volume / volume_average if volume_average > 0 else None
        double_top = self._double_pattern(highs, candles, top=True)
        double_bottom = self._double_pattern(lows, candles, top=False)
        ascending_triangle, descending_triangle = self._triangles(highs, lows, candles)
        engulfing_bullish, engulfing_bearish = self._engulfing(candles)
        close = last.close_price
        return {
            "trend": trend,
            "atr": atr,
            "atr_pct": atr / close * Decimal("100") if atr is not None and close > 0 else None,
            "swing_high_count": len(highs),
            "swing_low_count": len(lows),
            "last_swing_high": last_swing_high,
            "last_swing_low": last_swing_low,
            "bos_up": bos_up,
            "bos_down": bos_down,
            "range_breakout_up": breakout_up,
            "range_breakout_down": breakout_down,
            "double_top": double_top,
            "double_bottom": double_bottom,
            "ascending_triangle": ascending_triangle,
            "descending_triangle": descending_triangle,
            "engulfing_bullish": engulfing_bullish,
            "engulfing_bearish": engulfing_bearish,
            "volume_ratio": volume_ratio,
            "support_distance_atr": (
                (close - last_swing_low) / atr
                if last_swing_low is not None and atr is not None and atr > 0 and last_swing_low < close
                else None
            ),
            "resistance_distance_atr": (
                (last_swing_high - close) / atr
                if last_swing_high is not None and atr is not None and atr > 0 and last_swing_high > close
                else None
            ),
        }

    def _is_pivot(self, candles, index, *, high: bool) -> bool:
        left = self.policy.pivot_left
        right = self.policy.pivot_right
        if index < left or index + right >= len(candles):
            return False
        value = candles[index].high_price if high else candles[index].low_price
        left_values = [
            item.high_price if high else item.low_price
            for item in candles[index - left:index]
        ]
        right_values = [
            item.high_price if high else item.low_price
            for item in candles[index + 1:index + right + 1]
        ]
        if high:
            return all(value > other for other in left_values) and all(value >= other for other in right_values)
        return all(value < other for other in left_values) and all(value <= other for other in right_values)

    @staticmethod
    def _trend(highs: list[_Pivot], lows: list[_Pivot]) -> str:
        if len(highs) < 2 or len(lows) < 2:
            return "UNKNOWN"
        higher_highs = highs[-1].price > highs[-2].price
        higher_lows = lows[-1].price > lows[-2].price
        lower_highs = highs[-1].price < highs[-2].price
        lower_lows = lows[-1].price < lows[-2].price
        if higher_highs and higher_lows:
            return "BULLISH"
        if lower_highs and lower_lows:
            return "BEARISH"
        return "RANGE"

    def _atr(self, candles, period):
        if len(candles) < period + 1:
            return None
        ranges = []
        for previous, current in zip(candles[-period - 1:-1], candles[-period:]):
            ranges.append(max(
                current.high_price - current.low_price,
                abs(current.high_price - previous.close_price),
                abs(current.low_price - previous.close_price),
            ))
        return sum(ranges, Decimal("0")) / Decimal(period)

    def _double_pattern(self, pivots, candles, *, top: bool) -> str:
        if len(pivots) < 2:
            return "UNRESOLVED"
        first, second = pivots[-2], pivots[-1]
        mean = (first.price + second.price) / Decimal("2")
        if mean <= 0 or abs(first.price - second.price) / mean > self.policy.swing_tolerance_fraction:
            return "ABSENT"
        between = candles[first.index + 1:second.index]
        if not between:
            return "CANDIDATE"
        if top:
            neckline = min(item.low_price for item in between)
            return "CONFIRMED" if candles[-1].close_price < neckline else "CANDIDATE"
        neckline = max(item.high_price for item in between)
        return "CONFIRMED" if candles[-1].close_price > neckline else "CANDIDATE"

    def _triangles(self, highs, lows, candles):
        if len(highs) < 3 or len(lows) < 3:
            return "UNRESOLVED", "UNRESOLVED"
        high3 = highs[-3:]
        low3 = lows[-3:]
        high_flat = max(item.price for item in high3) - min(item.price for item in high3)
        high_mean = sum((item.price for item in high3), Decimal("0")) / Decimal("3")
        low_flat = max(item.price for item in low3) - min(item.price for item in low3)
        low_mean = sum((item.price for item in low3), Decimal("0")) / Decimal("3")
        flat_high = high_mean > 0 and high_flat / high_mean <= self.policy.swing_tolerance_fraction
        flat_low = low_mean > 0 and low_flat / low_mean <= self.policy.swing_tolerance_fraction
        rising_lows = low3[0].price < low3[1].price < low3[2].price
        falling_highs = high3[0].price > high3[1].price > high3[2].price
        close = candles[-1].close_price
        if flat_high and rising_lows:
            return ("CONFIRMED" if close > high3[-1].price else "CANDIDATE"), "ABSENT"
        if flat_low and falling_highs:
            return "ABSENT", ("CONFIRMED" if close < low3[-1].price else "CANDIDATE")
        if falling_highs and rising_lows:
            return (
                "CONFIRMED" if close > high3[-1].price else "CANDIDATE",
                "CONFIRMED" if close < low3[-1].price else "CANDIDATE",
            )
        return "ABSENT", "ABSENT"

    @staticmethod
    def _engulfing(candles):
        previous, current = candles[-2], candles[-1]
        bullish = (
            previous.close_price < previous.open_price
            and current.close_price > current.open_price
            and current.open_price <= previous.close_price
            and current.close_price >= previous.open_price
        )
        bearish = (
            previous.close_price > previous.open_price
            and current.close_price < current.open_price
            and current.open_price >= previous.close_price
            and current.close_price <= previous.open_price
        )
        return bullish, bearish

    @staticmethod
    def _datetime_ms(value: datetime) -> int:
        return int(value.astimezone(timezone.utc).timestamp() * 1000)
