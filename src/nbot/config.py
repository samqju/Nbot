"""Strict, immutable configuration contracts for the V6 application foundation."""

from dataclasses import asdict, dataclass, fields
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any, Mapping


class ConfigurationError(ValueError):
    """Raised when supplied application configuration is invalid."""


def _decimal(value: Decimal | str | int, field_name: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise ConfigurationError(f"{field_name} must be Decimal, string, or integer; floats are forbidden")
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ConfigurationError(f"{field_name} must be a valid decimal") from exc
    if not result.is_finite():
        raise ConfigurationError(f"{field_name} must be finite")
    return result


def _strict_dataclass(cls: type, raw: Mapping[str, Any], section: str):
    if not isinstance(raw, Mapping):
        raise ConfigurationError(f"{section} must be a mapping")
    allowed = {item.name for item in fields(cls)}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigurationError(f"unknown {section} setting(s): {', '.join(sorted(unknown))}")
    try:
        return cls(**dict(raw))
    except TypeError as exc:
        raise ConfigurationError(f"invalid {section} settings: {exc}") from exc


@dataclass(frozen=True, slots=True)
class MarketConfig:
    exchange: str = "binance"
    contract_type: str = "USD_M_PERPETUAL"
    quote_asset: str = "USDT"
    request_timeout_seconds: int = 10
    max_retries: int = 3
    candle_intervals: tuple[str, ...] = ("1m", "5m", "15m", "1h")
    freshness_limit_seconds: int = 30
    max_active_stream_symbols: int = 20

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v.strip() for v in (self.exchange, self.contract_type, self.quote_asset)):
            raise ConfigurationError("market identifiers must be non-empty strings")
        if self.request_timeout_seconds <= 0 or self.freshness_limit_seconds <= 0:
            raise ConfigurationError("market time limits must be positive seconds")
        if self.max_retries < 0:
            raise ConfigurationError("max_retries cannot be negative")
        if not 1 <= self.max_active_stream_symbols <= 20:
            raise ConfigurationError("max_active_stream_symbols must be between 1 and 20")
        if not self.candle_intervals or any(not isinstance(x, str) or not x for x in self.candle_intervals):
            raise ConfigurationError("candle_intervals must contain non-empty interval strings")
        object.__setattr__(self, "candle_intervals", tuple(self.candle_intervals))


@dataclass(frozen=True, slots=True)
class ScanConfig:
    interval_seconds: int = 60
    minimum_coverage_fraction: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        object.__setattr__(self, "minimum_coverage_fraction", _decimal(self.minimum_coverage_fraction, "minimum_coverage_fraction"))
        if self.interval_seconds <= 0:
            raise ConfigurationError("scan interval_seconds must be positive")
        if not Decimal("0") < self.minimum_coverage_fraction <= Decimal("1"):
            raise ConfigurationError("minimum_coverage_fraction must be in (0, 1]")


@dataclass(frozen=True, slots=True)
class DecisionConfig:
    max_shortlist_symbols: int = 20
    minimum_quote_volume_usdt: Decimal = Decimal("0")
    tie_break_policy: str = "symbol_ascending"
    scoring_policy_version: str = "baseline-v1"

    def __post_init__(self) -> None:
        object.__setattr__(self, "minimum_quote_volume_usdt", _decimal(self.minimum_quote_volume_usdt, "minimum_quote_volume_usdt"))
        if not 0 <= self.max_shortlist_symbols <= 20:
            raise ConfigurationError("max_shortlist_symbols must be between 0 and 20")
        if self.minimum_quote_volume_usdt < 0:
            raise ConfigurationError("minimum_quote_volume_usdt cannot be negative")
        if self.tie_break_policy != "symbol_ascending":
            raise ConfigurationError("unsupported tie_break_policy")
        if not self.scoring_policy_version.strip():
            raise ConfigurationError("scoring_policy_version must be non-empty")


@dataclass(frozen=True, slots=True)
class PaperConfig:
    starting_equity_usdt: Decimal = Decimal("10000")
    max_concurrent_positions: int = 5
    per_trade_risk_fraction: Decimal = Decimal("0.0025")
    aggregate_open_risk_fraction: Decimal = Decimal("0.01")
    max_gross_leverage: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        for name in ("starting_equity_usdt", "per_trade_risk_fraction", "aggregate_open_risk_fraction", "max_gross_leverage"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name))
        if self.starting_equity_usdt <= 0:
            raise ConfigurationError("starting_equity_usdt must be positive")
        if self.max_concurrent_positions < 1:
            raise ConfigurationError("max_concurrent_positions must be positive")
        if not Decimal("0") < self.per_trade_risk_fraction <= Decimal("0.0025"):
            raise ConfigurationError("per_trade_risk_fraction cannot exceed the frozen 0.25% baseline")
        if not Decimal("0") < self.aggregate_open_risk_fraction <= Decimal("0.01"):
            raise ConfigurationError("aggregate_open_risk_fraction cannot exceed the frozen 1% baseline")
        if not Decimal("0") < self.max_gross_leverage <= Decimal("1.0"):
            raise ConfigurationError("max_gross_leverage cannot exceed the frozen 1.0x baseline")


@dataclass(frozen=True, slots=True)
class StorageConfig:
    sqlite_path: str = "data/nbot.sqlite3"
    schema_version: int = 1
    transaction_timeout_seconds: int = 5

    def __post_init__(self) -> None:
        if not self.sqlite_path.strip():
            raise ConfigurationError("sqlite_path must be non-empty")
        if self.schema_version < 1 or self.transaction_timeout_seconds <= 0:
            raise ConfigurationError("storage schema_version and timeout must be positive")


@dataclass(frozen=True, slots=True)
class ResearchConfig:
    label_horizon_seconds: int = 3600
    purge_interval_seconds: int = 3600
    baseline_policy_version: str = "baseline-v1"

    def __post_init__(self) -> None:
        if self.label_horizon_seconds <= 0 or self.purge_interval_seconds < 0:
            raise ConfigurationError("research durations must be valid seconds")
        if not self.baseline_policy_version.strip():
            raise ConfigurationError("baseline_policy_version must be non-empty")


@dataclass(frozen=True, slots=True)
class OperationsConfig:
    log_level: str = "INFO"
    shutdown_grace_seconds: int = 10
    health_interval_seconds: int = 30

    def __post_init__(self) -> None:
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigurationError("unsupported log_level")
        if self.shutdown_grace_seconds < 0 or self.health_interval_seconds <= 0:
            raise ConfigurationError("operations durations must be valid seconds")


@dataclass(frozen=True, slots=True)
class AppConfig:
    market: MarketConfig = MarketConfig()
    scan: ScanConfig = ScanConfig()
    decision: DecisionConfig = DecisionConfig()
    paper: PaperConfig = PaperConfig()
    storage: StorageConfig = StorageConfig()
    research: ResearchConfig = ResearchConfig()
    operations: OperationsConfig = OperationsConfig()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "AppConfig":
        if not isinstance(raw, Mapping):
            raise ConfigurationError("application configuration must be a mapping")
        groups = {
            "market": MarketConfig,
            "scan": ScanConfig,
            "decision": DecisionConfig,
            "paper": PaperConfig,
            "storage": StorageConfig,
            "research": ResearchConfig,
            "operations": OperationsConfig,
        }
        unknown = set(raw) - set(groups)
        if unknown:
            raise ConfigurationError(f"unknown application setting(s): {', '.join(sorted(unknown))}")
        values = {name: _strict_dataclass(kind, raw[name], name) for name, kind in groups.items() if name in raw}
        try:
            return cls(**values)
        except TypeError as exc:
            raise ConfigurationError(f"invalid application configuration: {exc}") from exc

    def digest(self) -> str:
        """Stable SHA-256 digest of the effective, validated configuration."""
        def normalize(value: Any) -> Any:
            if isinstance(value, Decimal):
                return str(value)
            if isinstance(value, tuple):
                return list(value)
            if isinstance(value, dict):
                return {key: normalize(item) for key, item in value.items()}
            if hasattr(value, "__dataclass_fields__"):
                return normalize(asdict(value))
            return value

        payload = json.dumps(normalize(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
