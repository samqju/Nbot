"""Point-in-time BTC and broad-market regime classification."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from .identity import stable_id
from .market import CoverageStatus, MarketSnapshot


class Regime(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    SIDEWAYS = "SIDEWAYS"
    NEUTRAL = "NEUTRAL"


class ContextQuality(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    UNSCORABLE = "UNSCORABLE"


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    """Versioned, deliberately simple baseline thresholds; values are percent points."""

    btc_direction_threshold_pct: Decimal = Decimal("1.0")
    broad_market_breadth_threshold: Decimal = Decimal("0.60")
    version: str = "context-baseline-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.btc_direction_threshold_pct, Decimal):
            raise ValueError("btc_direction_threshold_pct must be Decimal")
        if not self.btc_direction_threshold_pct.is_finite() or self.btc_direction_threshold_pct <= 0:
            raise ValueError("btc_direction_threshold_pct must be finite and positive")
        if not isinstance(self.broad_market_breadth_threshold, Decimal):
            raise ValueError("broad_market_breadth_threshold must be Decimal")
        if not Decimal("0.5") < self.broad_market_breadth_threshold <= Decimal("1"):
            raise ValueError("broad_market_breadth_threshold must be in (0.5, 1]")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("context policy version must be non-empty")


@dataclass(frozen=True, slots=True)
class MarketContext:
    context_id: str
    source_snapshot_id: str
    source_digest: str
    policy_version: str
    as_of: datetime
    quality: ContextQuality
    btc_regime: Regime
    broad_market_regime: Regime
    btc_change_percent: Decimal | None
    positive_symbols: int
    negative_symbols: int
    flat_symbols: int
    breadth_fraction: Decimal | None
    reason_codes: tuple[str, ...]


def _directional_regime(value: Decimal, threshold: Decimal) -> Regime:
    if value > threshold:
        return Regime.BULLISH
    if value < -threshold:
        return Regime.BEARISH
    return Regime.SIDEWAYS


def classify_market_context(
    snapshot: MarketSnapshot,
    policy: ContextPolicy = ContextPolicy(),
) -> MarketContext:
    """Classify BTC and the broad eligible market from one complete immutable snapshot."""
    reasons: list[str] = []
    if snapshot.coverage.status != CoverageStatus.COMPLETE:
        reasons.append("MARKET_COVERAGE_INCOMPLETE")
        quality = ContextQuality.UNSCORABLE
        btc_regime = Regime.NEUTRAL
        broad_regime = Regime.NEUTRAL
        btc_change = None
        positive = negative = flat = 0
        breadth = None
    else:
        observations = {item.symbol: item for item in snapshot.observations}
        btc = observations.get("BTCUSDT")
        if btc is None or btc.ticker is None:
            reasons.append("BTC_CONTEXT_UNAVAILABLE")
            btc_regime = Regime.NEUTRAL
            btc_change = None
        else:
            btc_change = btc.ticker.price_change_percent
            btc_regime = _directional_regime(btc_change, policy.btc_direction_threshold_pct)

        market_changes = [
            item.ticker.price_change_percent
            for item in snapshot.observations
            if item.symbol != "BTCUSDT" and item.ticker is not None
        ]
        positive = sum(value > 0 for value in market_changes)
        negative = sum(value < 0 for value in market_changes)
        flat = sum(value == 0 for value in market_changes)
        total = len(market_changes)
        if total == 0:
            reasons.append("BROAD_MARKET_SAMPLE_UNAVAILABLE")
            broad_regime = Regime.NEUTRAL
            breadth = None
        else:
            breadth = Decimal(positive) / Decimal(total)
            negative_breadth = Decimal(negative) / Decimal(total)
            if breadth >= policy.broad_market_breadth_threshold:
                broad_regime = Regime.BULLISH
            elif negative_breadth >= policy.broad_market_breadth_threshold:
                broad_regime = Regime.BEARISH
            else:
                broad_regime = Regime.SIDEWAYS

        quality = ContextQuality.COMPLETE if not reasons else ContextQuality.PARTIAL

    context_id = stable_id(
        "market-context",
        snapshot.snapshot_id,
        policy.version,
        str(policy.btc_direction_threshold_pct),
        str(policy.broad_market_breadth_threshold),
    )
    return MarketContext(
        context_id=context_id,
        source_snapshot_id=snapshot.snapshot_id,
        source_digest=snapshot.source_digest,
        policy_version=policy.version,
        as_of=snapshot.local_receive_time,
        quality=quality,
        btc_regime=btc_regime,
        broad_market_regime=broad_regime,
        btc_change_percent=btc_change,
        positive_symbols=positive,
        negative_symbols=negative,
        flat_symbols=flat,
        breadth_fraction=breadth,
        reason_codes=tuple(reasons),
    )
