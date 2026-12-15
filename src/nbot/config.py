"""Strict, immutable configuration contracts for the V6 application foundation."""

from dataclasses import asdict, dataclass, fields
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any, Mapping


class ConfigurationError(ValueError):
    """Raised when supplied application configuration is invalid."""


def _integer(value: object, field_name: str, minimum: int = 0, maximum: int | None = None) -> None:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f" and at most {maximum}" if maximum is not None else ""
        raise ConfigurationError(f"{field_name} must be an integer of at least {minimum}{bound}")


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
    if any(not isinstance(key, str) for key in raw):
        raise ConfigurationError(f"{section} keys must be strings")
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
    candle_intervals: tuple[str, ...] = ("1m", "5m", "15m", "1h", "4h")
    full_structure_intervals: tuple[str, ...] = ("1h", "4h")
    deep_structure_intervals: tuple[str, ...] = ("5m", "15m")
    deep_candidate_limit: int = 100
    candle_history_limit: int = 100
    freshness_limit_seconds: int = 30
    max_active_stream_symbols: int = 20

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v.strip() for v in (self.exchange, self.contract_type, self.quote_asset)):
            raise ConfigurationError("market identifiers must be non-empty strings")
        _integer(self.request_timeout_seconds, "request_timeout_seconds", 1)
        _integer(self.freshness_limit_seconds, "freshness_limit_seconds", 1)
        _integer(self.max_retries, "max_retries", 0)
        _integer(self.candle_history_limit, "candle_history_limit", 2, 1500)
        _integer(self.max_active_stream_symbols, "max_active_stream_symbols", 1, 20)
        value = self.candle_intervals
        if isinstance(value, str) or not isinstance(value, tuple) or not value or any(not isinstance(x, str) or not x for x in value):
            raise ConfigurationError("candle_intervals must be a non-empty tuple of interval strings")
        if len(set(value)) != len(value):
            raise ConfigurationError("candle_intervals must not contain duplicate intervals")
        for name in ("full_structure_intervals", "deep_structure_intervals"):
            value = getattr(self, name)
            if isinstance(value, str) or not isinstance(value, tuple) or any(not isinstance(x, str) or not x for x in value):
                raise ConfigurationError(f"{name} must be a tuple of interval strings")
            if len(set(value)) != len(value):
                raise ConfigurationError(f"{name} must not contain duplicate intervals")
        if not set(self.full_structure_intervals).issubset(self.candle_intervals):
            raise ConfigurationError("full_structure_intervals must be enabled in candle_intervals")
        if not set(self.deep_structure_intervals).issubset(self.candle_intervals):
            raise ConfigurationError("deep_structure_intervals must be enabled in candle_intervals")
        if set(self.full_structure_intervals) & set(self.deep_structure_intervals):
            raise ConfigurationError("full and deep structure intervals must not overlap")
        _integer(self.deep_candidate_limit, "deep_candidate_limit", 0, 1000)


@dataclass(frozen=True, slots=True)
class ScanConfig:
    interval_seconds: int = 600
    minimum_coverage_fraction: Decimal = Decimal("0.75")

    def __post_init__(self) -> None:
        object.__setattr__(self, "minimum_coverage_fraction", _decimal(self.minimum_coverage_fraction, "minimum_coverage_fraction"))
        _integer(self.interval_seconds, "scan interval_seconds", 300)
        if self.interval_seconds % 300 != 0:
            raise ConfigurationError("scan interval_seconds must be a multiple of the 5-minute candle interval")
        if not Decimal("0") < self.minimum_coverage_fraction <= Decimal("1"):
            raise ConfigurationError("minimum_coverage_fraction must be in (0, 1]")


@dataclass(frozen=True, slots=True)
class DecisionConfig:
    max_shortlist_symbols: int = 20
    minimum_quote_volume_usdt: Decimal = Decimal("0")
    tie_break_policy: str = "symbol_ascending"
    minimum_structure_score: Decimal = Decimal("2")
    minimum_directional_margin: Decimal = Decimal("0.5")
    scoring_policy_version: str = "structure-evidence-v1"

    def __post_init__(self) -> None:
        object.__setattr__(self, "minimum_quote_volume_usdt", _decimal(self.minimum_quote_volume_usdt, "minimum_quote_volume_usdt"))
        object.__setattr__(self, "minimum_structure_score", _decimal(self.minimum_structure_score, "minimum_structure_score"))
        object.__setattr__(self, "minimum_directional_margin", _decimal(self.minimum_directional_margin, "minimum_directional_margin"))
        _integer(self.max_shortlist_symbols, "max_shortlist_symbols", 0, 20)
        if self.minimum_quote_volume_usdt < 0:
            raise ConfigurationError("minimum_quote_volume_usdt cannot be negative")
        if self.minimum_structure_score < 0 or self.minimum_directional_margin < 0:
            raise ConfigurationError("structure score thresholds cannot be negative")
        if self.tie_break_policy != "symbol_ascending":
            raise ConfigurationError("unsupported tie_break_policy")
        if not isinstance(self.scoring_policy_version, str) or not self.scoring_policy_version.strip():
            raise ConfigurationError("scoring_policy_version must be non-empty")


@dataclass(frozen=True, slots=True)
class PaperConfig:
    starting_equity_usdt: Decimal = Decimal("20000")
    reset_enabled: bool = True
    reset_threshold_fraction: Decimal = Decimal("0.70")
    taker_fee_fraction: Decimal = Decimal("0.0005")
    adverse_slippage_fraction: Decimal = Decimal("0.0002")
    quote_freshness_limit_ms: int = 30000
    max_concurrent_positions: int = 20
    max_entry_deviation_fraction: Decimal = Decimal("0.0025")
    max_position_notional_usdt: Decimal = Decimal("20000")
    max_trade_risk_usdt: Decimal = Decimal("10")
    per_trade_risk_fraction: Decimal = Decimal("0.001")
    aggregate_open_risk_fraction: Decimal = Decimal("0.01")
    max_gross_leverage: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        for name in ("starting_equity_usdt", "reset_threshold_fraction", "taker_fee_fraction", "adverse_slippage_fraction", "max_entry_deviation_fraction", "max_position_notional_usdt", "max_trade_risk_usdt", "per_trade_risk_fraction", "aggregate_open_risk_fraction", "max_gross_leverage"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name))
        if type(self.reset_enabled) is not bool:
            raise ConfigurationError("reset_enabled must be a boolean")
        if not Decimal("0") < self.reset_threshold_fraction < Decimal("1"):
            raise ConfigurationError("reset_threshold_fraction must be between 0 and 1")
        if not Decimal("0") <= self.taker_fee_fraction < Decimal("1"):
            raise ConfigurationError("taker_fee_fraction must be in [0, 1)")
        if not Decimal("0") <= self.adverse_slippage_fraction < Decimal("1"):
            raise ConfigurationError("adverse_slippage_fraction must be in [0, 1)")
        _integer(self.quote_freshness_limit_ms, "quote_freshness_limit_ms", 1)
        if self.starting_equity_usdt <= 0:
            raise ConfigurationError("starting_equity_usdt must be positive")
        _integer(self.max_concurrent_positions, "max_concurrent_positions", 1, 20)
        if not Decimal("0") <= self.max_entry_deviation_fraction <= Decimal("0.01"):
            raise ConfigurationError("max_entry_deviation_fraction must be in [0, 0.01]")
        if self.max_position_notional_usdt <= 0 or self.max_trade_risk_usdt <= 0:
            raise ConfigurationError("position notional and per-trade risk caps must be positive")
        if not Decimal("0") < self.per_trade_risk_fraction <= Decimal("0.001"):
            raise ConfigurationError("per_trade_risk_fraction cannot exceed the new 0.10% account-equity baseline")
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
        if not isinstance(self.sqlite_path, str) or not self.sqlite_path.strip():
            raise ConfigurationError("sqlite_path must be non-empty")
        _integer(self.schema_version, "schema_version", 1)
        _integer(self.transaction_timeout_seconds, "transaction_timeout_seconds", 1)


@dataclass(frozen=True, slots=True)
class ResearchConfig:
    label_horizon_seconds: int = 3600
    purge_interval_seconds: int = 3600
    baseline_policy_version: str = "baseline-v1"

    def __post_init__(self) -> None:
        _integer(self.label_horizon_seconds, "label_horizon_seconds", 1)
        _integer(self.purge_interval_seconds, "purge_interval_seconds", 0)
        if not isinstance(self.baseline_policy_version, str) or not self.baseline_policy_version.strip():
            raise ConfigurationError("baseline_policy_version must be non-empty")


@dataclass(frozen=True, slots=True)
class OperationsConfig:
    log_level: str = "INFO"
    shutdown_grace_seconds: int = 10
    health_interval_seconds: int = 30

    def __post_init__(self) -> None:
        if not isinstance(self.log_level, str) or self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigurationError("unsupported log_level")
        _integer(self.shutdown_grace_seconds, "shutdown_grace_seconds", 0)
        _integer(self.health_interval_seconds, "health_interval_seconds", 1)


@dataclass(frozen=True, slots=True)
class AppConfig:
    market: MarketConfig = MarketConfig()
    scan: ScanConfig = ScanConfig()
    decision: DecisionConfig = DecisionConfig()
    paper: PaperConfig = PaperConfig()
    storage: StorageConfig = StorageConfig()
    research: ResearchConfig = ResearchConfig()
    operations: OperationsConfig = OperationsConfig()

    def __post_init__(self) -> None:
        expected = {
            "market": MarketConfig, "scan": ScanConfig, "decision": DecisionConfig,
            "paper": PaperConfig, "storage": StorageConfig, "research": ResearchConfig,
            "operations": OperationsConfig,
        }
        for name, kind in expected.items():
            if not isinstance(getattr(self, name), kind):
                raise ConfigurationError(f"{name} must be a {kind.__name__} instance")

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
        if any(not isinstance(key, str) for key in raw):
            raise ConfigurationError("application configuration keys must be strings")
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

    def legacy_five_slot_paper_digest(self) -> str:
        """Return the exact pre-cap paper digest for a legacy five-slot account.

        Only settings introduced or changed by the newer entry-cap policy are
        normalized back to their historical values. All unrelated effective
        configuration values remain part of the digest.
        """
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

        payload = normalize(self)
        payload["paper"].pop("max_entry_deviation_fraction", None)
        payload["paper"].pop("max_position_notional_usdt", None)
        payload["paper"].pop("max_trade_risk_usdt", None)
        payload["paper"]["max_concurrent_positions"] = 5
        payload["paper"]["per_trade_risk_fraction"] = "0.0025"
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
