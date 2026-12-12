"""Typed, deterministic outcome and dataset contracts for M2."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
import hashlib
import json
import re
from types import MappingProxyType
from typing import Mapping

from .context import Regime
from .domain import OutcomeStatus, RecordEnvelope, Side, TradeStatus
from .identity import stable_id


_HEX_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_LEAKAGE_FEATURE_KEYS = {
    "entry_price", "exit_price", "entry_bid", "entry_ask", "exit_bid", "exit_ask",
    "entry_fee", "exit_fee", "funding_cost", "gross_pnl", "net_pnl",
    "net_pnl_usdt", "net_return_fraction", "net_r_multiple",
    "profitable_after_costs", "exit_reason", "exit_time_ms",
    "entry_time_ms", "entry_quote_time_ms", "exit_quote_time_ms",
    "holding_duration_ms", "trade_duration_ms", "feature_as_of_ms",
    "stop_price", "planned_stop_risk", "gross_notional", "quantity",
    "risk_amount", "execution_policy_digest", "funding_source_digest",
    "trade_id", "decision_id", "scan_id", "context_id", "config_digest",
}


class DatasetContractError(ValueError):
    """An outcome, row, or manifest violates the frozen M2 contract."""


def _digest(value: object) -> str:
    try:
        encoded = json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise DatasetContractError("dataset content is not canonical JSON") from exc
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _jsonable(value: object) -> object:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise DatasetContractError("non-finite Decimal is not valid dataset content")
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise DatasetContractError("dataset mapping keys must be strings")
        return {key: _jsonable(value[key]) for key in sorted(value)}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        raise DatasetContractError("binary floating-point values are forbidden in dataset contracts")
    raise DatasetContractError(f"unsupported dataset value type: {type(value).__name__}")


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _require_text(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise DatasetContractError(f"{field} must be a non-empty string")


def _require_ms(value: int, field: str) -> None:
    if type(value) is not int or value < 0:
        raise DatasetContractError(f"{field} must be a non-negative integer millisecond timestamp")


def _require_digest(value: str, field: str) -> None:
    if not isinstance(value, str) or not _HEX_DIGEST.fullmatch(value):
        raise DatasetContractError(f"{field} must be a lowercase SHA-256 digest")


def _source_ids(values: tuple[str, ...], field: str) -> tuple[str, ...]:
    if not isinstance(values, tuple) or not values:
        raise DatasetContractError(f"{field} must be a non-empty tuple")
    if any(not isinstance(item, str) or not item.strip() for item in values):
        raise DatasetContractError(f"{field} contains an invalid record ID")
    if len(set(values)) != len(values):
        raise DatasetContractError(f"{field} contains duplicate record IDs")
    if values != tuple(sorted(values)):
        raise DatasetContractError(f"{field} must be sorted for deterministic identity")
    return values


def _utc_from_ms(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)


@dataclass(frozen=True, slots=True)
class OutcomeRecord:
    """Immutable outcome classification for one actual paper-trade lifecycle."""

    outcome_id: str
    trade_id: str
    decision_id: str
    status: OutcomeStatus
    observed_at_ms: int
    matured_at_ms: int | None
    net_pnl_usdt: Decimal | None
    net_return_fraction: Decimal | None
    net_r_multiple: Decimal | None
    profitable_after_costs: bool | None
    source_record_ids: tuple[str, ...]
    source_digest: str
    label_rule_version: str
    reason_codes: tuple[str, ...] = ()
    config_digest: str | None = None
    entry_gross_notional: Decimal | None = None
    planned_stop_risk: Decimal | None = None
    execution_policy_digest: str | None = None

    def __post_init__(self) -> None:
        for name in ("outcome_id", "trade_id", "decision_id", "label_rule_version"):
            _require_text(getattr(self, name), name)
        if not isinstance(self.status, OutcomeStatus):
            raise DatasetContractError("status must be an OutcomeStatus")
        _require_ms(self.observed_at_ms, "observed_at_ms")
        _require_digest(self.source_digest, "source_digest")
        _source_ids(self.source_record_ids, "source_record_ids")
        if self.config_digest is not None:
            _require_digest(self.config_digest, "config_digest")
        if self.execution_policy_digest is not None:
            _require_digest(self.execution_policy_digest, "execution_policy_digest")
        if not isinstance(self.reason_codes, tuple) or any(not isinstance(x, str) or not x for x in self.reason_codes):
            raise DatasetContractError("reason_codes must be a tuple of non-empty strings")
        if len(set(self.reason_codes)) != len(self.reason_codes) or self.reason_codes != tuple(sorted(self.reason_codes)):
            raise DatasetContractError("reason_codes must be sorted and unique")

        labels = (self.net_pnl_usdt, self.net_return_fraction, self.net_r_multiple)
        if self.status == OutcomeStatus.MATURE:
            if self.matured_at_ms is None:
                raise DatasetContractError("MATURE outcome requires matured_at_ms")
            _require_ms(self.matured_at_ms, "matured_at_ms")
            if self.matured_at_ms > self.observed_at_ms:
                raise DatasetContractError("outcome cannot mature after its observation cutoff")
            if any(not isinstance(x, Decimal) or not x.is_finite() for x in labels):
                raise DatasetContractError("MATURE outcome requires finite Decimal labels")
            if (
                not isinstance(self.entry_gross_notional, Decimal)
                or not self.entry_gross_notional.is_finite()
                or self.entry_gross_notional <= 0
                or not isinstance(self.planned_stop_risk, Decimal)
                or not self.planned_stop_risk.is_finite()
                or self.planned_stop_risk <= 0
            ):
                raise DatasetContractError("MATURE outcome requires positive entry notional and planned stop risk")
            _require_digest(self.config_digest, "config_digest")
            _require_digest(self.execution_policy_digest, "execution_policy_digest")
            if self.net_return_fraction != self.net_pnl_usdt / self.entry_gross_notional:
                raise DatasetContractError("net_return_fraction does not reconcile to entry notional")
            if self.net_r_multiple != self.net_pnl_usdt / self.planned_stop_risk:
                raise DatasetContractError("net_r_multiple does not reconcile to planned stop risk")
            if not isinstance(self.profitable_after_costs, bool):
                raise DatasetContractError("MATURE outcome requires profitable_after_costs")
            if self.profitable_after_costs != (self.net_pnl_usdt > 0):
                raise DatasetContractError("profitable_after_costs must agree with net PnL")
            if self.reason_codes:
                raise DatasetContractError("MATURE outcome cannot contain exclusion reason codes")
        else:
            if self.matured_at_ms is not None or any(x is not None for x in labels) or self.profitable_after_costs is not None:
                raise DatasetContractError("IMMATURE and EXCLUDED outcomes cannot contain training labels")
            if not self.reason_codes:
                raise DatasetContractError("IMMATURE and EXCLUDED outcomes require reason codes")

    @classmethod
    def identity(
        cls, trade_id: str, status: OutcomeStatus, label_rule_version: str, source_digest: str
    ) -> str:
        _require_text(trade_id, "trade_id")
        _require_text(label_rule_version, "label_rule_version")
        _require_digest(source_digest, "source_digest")
        if not isinstance(status, OutcomeStatus):
            raise DatasetContractError("status must be an OutcomeStatus")
        return stable_id("v6-outcome", trade_id, status.value, label_rule_version, source_digest)

    def to_record_envelope(self) -> RecordEnvelope:
        record_type = {
            OutcomeStatus.IMMATURE: "outcome.immature",
            OutcomeStatus.MATURE: "outcome.matured",
            OutcomeStatus.EXCLUDED: "outcome.excluded",
        }[self.status]
        payload = {
            "outcome_id": self.outcome_id,
            "trade_id": self.trade_id,
            "decision_id": self.decision_id,
            "status": self.status.value,
            "observed_at_ms": self.observed_at_ms,
            "matured_at_ms": self.matured_at_ms,
            "net_pnl_usdt": str(self.net_pnl_usdt) if self.net_pnl_usdt is not None else None,
            "net_return_fraction": str(self.net_return_fraction) if self.net_return_fraction is not None else None,
            "net_r_multiple": str(self.net_r_multiple) if self.net_r_multiple is not None else None,
            "profitable_after_costs": self.profitable_after_costs,
            "entry_gross_notional": str(self.entry_gross_notional) if self.entry_gross_notional is not None else None,
            "planned_stop_risk": str(self.planned_stop_risk) if self.planned_stop_risk is not None else None,
            "execution_policy_digest": self.execution_policy_digest,
            "source_record_ids": list(self.source_record_ids),
            "source_digest": self.source_digest,
            "label_rule_version": self.label_rule_version,
            "reason_codes": list(self.reason_codes),
        }
        return RecordEnvelope(
            record_id=stable_id("v6-outcome-event", self.outcome_id),
            record_type=record_type,
            schema_version=1,
            occurred_at=_utc_from_ms(self.observed_at_ms),
            payload=payload,
            config_digest=self.config_digest,
        )


@dataclass(frozen=True, slots=True)
class DatasetRow:
    """One mature actual-paper-trade sample with separate point-in-time features and labels."""

    sample_id: str
    outcome_id: str
    trade_id: str
    decision_id: str
    scan_id: str
    context_id: str
    symbol: str
    side: Side
    decision_time_ms: int
    entry_time_ms: int
    exit_time_ms: int
    feature_as_of_ms: int
    feature_schema_id: str
    features: Mapping[str, object]
    net_pnl_usdt: Decimal
    net_return_fraction: Decimal
    net_r_multiple: Decimal
    profitable_after_costs: bool
    source_record_ids: tuple[str, ...]
    source_digest: str
    schema_version: int
    status: OutcomeStatus
    btc_regime: Regime
    broad_market_regime: Regime
    entry_gross_notional: Decimal
    planned_stop_risk: Decimal
    execution_policy_digest: str
    config_digest: str
    row_lineage_digest: str

    @staticmethod
    def lineage_digest_for(
        sample_id: str,
        feature_schema_id: str,
        feature_as_of_ms: int,
        source_record_ids: tuple[str, ...],
        source_digest: str,
        features: Mapping[str, object],
        labels: Mapping[str, object],
    ) -> str:
        return _digest({
            "sample_id": sample_id,
            "feature_schema_id": feature_schema_id,
            "feature_as_of_ms": feature_as_of_ms,
            "features": features,
            "labels": labels,
            "source_record_ids": list(source_record_ids),
            "source_digest": source_digest,
        })

    def __post_init__(self) -> None:
        for name in ("sample_id", "outcome_id", "trade_id", "decision_id", "scan_id", "context_id", "symbol", "feature_schema_id"):
            _require_text(getattr(self, name), name)
        if not isinstance(self.side, Side):
            raise DatasetContractError("side must be LONG or SHORT")
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise DatasetContractError("unsupported dataset row schema_version")
        if self.status != OutcomeStatus.MATURE:
            raise DatasetContractError("only MATURE outcomes can become dataset rows")
        if not isinstance(self.btc_regime, Regime) or not isinstance(self.broad_market_regime, Regime):
            raise DatasetContractError("dataset row requires point-in-time BTC and broad-market regimes")
        for name in ("decision_time_ms", "entry_time_ms", "exit_time_ms", "feature_as_of_ms"):
            _require_ms(getattr(self, name), name)
        if self.entry_time_ms < self.decision_time_ms or self.exit_time_ms < self.entry_time_ms:
            raise DatasetContractError("decision, entry, and exit timestamps are not chronological")
        if self.feature_as_of_ms > self.decision_time_ms:
            raise DatasetContractError("feature data extends beyond the decision-time cutoff")
        if not isinstance(self.features, Mapping) or not self.features:
            raise DatasetContractError("features must be a non-empty mapping")
        keys = set(self.features)
        leaked = keys & _LEAKAGE_FEATURE_KEYS
        if leaked:
            raise DatasetContractError(f"post-decision label fields cannot be features: {', '.join(sorted(leaked))}")
        _jsonable(self.features)
        object.__setattr__(self, "features", _freeze(dict(self.features)))
        for name in ("net_pnl_usdt", "net_return_fraction", "net_r_multiple"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise DatasetContractError(f"{name} must be a finite Decimal")
        for name in ("entry_gross_notional", "planned_stop_risk"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise DatasetContractError(f"{name} must be a positive finite Decimal")
        _require_digest(self.execution_policy_digest, "execution_policy_digest")
        _require_digest(self.config_digest, "config_digest")
        _require_digest(self.row_lineage_digest, "row_lineage_digest")
        if self.net_return_fraction != self.net_pnl_usdt / self.entry_gross_notional:
            raise DatasetContractError("net_return_fraction does not reconcile to entry notional")
        if self.net_r_multiple != self.net_pnl_usdt / self.planned_stop_risk:
            raise DatasetContractError("net_r_multiple does not reconcile to planned stop risk")
        if not isinstance(self.profitable_after_costs, bool) or self.profitable_after_costs != (self.net_pnl_usdt > 0):
            raise DatasetContractError("profitable_after_costs must agree with net PnL")
        _source_ids(self.source_record_ids, "source_record_ids")
        _require_digest(self.source_digest, "source_digest")
        expected_id = stable_id("v6-dataset-row", self.outcome_id, self.feature_schema_id)
        if self.sample_id != expected_id:
            raise DatasetContractError("sample_id does not match its stable outcome/schema identity")
        expected_lineage = self.lineage_digest_for(
            self.sample_id, self.feature_schema_id, self.feature_as_of_ms,
            self.source_record_ids, self.source_digest, self.features,
            {
                "net_pnl_usdt": self.net_pnl_usdt,
                "net_return_fraction": self.net_return_fraction,
                "net_r_multiple": self.net_r_multiple,
                "profitable_after_costs": self.profitable_after_costs,
                "entry_gross_notional": self.entry_gross_notional,
                "planned_stop_risk": self.planned_stop_risk,
                "execution_policy_digest": self.execution_policy_digest,
                "config_digest": self.config_digest,
                "btc_regime": self.btc_regime.value,
                "broad_market_regime": self.broad_market_regime.value,
            },
        )
        if self.row_lineage_digest != expected_lineage:
            raise DatasetContractError("row_lineage_digest does not match ordered source lineage")

    @property
    def holding_duration_ms(self) -> int:
        return self.exit_time_ms - self.entry_time_ms

    def canonical_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "status": self.status.value,
            "sample_id": self.sample_id,
            "outcome_id": self.outcome_id,
            "trade_id": self.trade_id,
            "decision_id": self.decision_id,
            "scan_id": self.scan_id,
            "context_id": self.context_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "decision_time_ms": self.decision_time_ms,
            "entry_time_ms": self.entry_time_ms,
            "exit_time_ms": self.exit_time_ms,
            "holding_duration_ms": self.holding_duration_ms,
            "feature_as_of_ms": self.feature_as_of_ms,
            "feature_schema_id": self.feature_schema_id,
            "features": _jsonable(self.features),
            "btc_regime": self.btc_regime.value,
            "broad_market_regime": self.broad_market_regime.value,
            "entry_gross_notional": str(self.entry_gross_notional),
            "planned_stop_risk": str(self.planned_stop_risk),
            "execution_policy_digest": self.execution_policy_digest,
            "config_digest": self.config_digest,
            "row_lineage_digest": self.row_lineage_digest,
            "net_pnl_usdt": str(self.net_pnl_usdt),
            "net_return_fraction": str(self.net_return_fraction),
            "net_r_multiple": str(self.net_r_multiple),
            "profitable_after_costs": self.profitable_after_costs,
            "source_record_ids": list(self.source_record_ids),
            "source_digest": self.source_digest,
        }

    def to_record_envelope(self) -> RecordEnvelope:
        return RecordEnvelope(
            record_id=stable_id(
                "v6-dataset-row-record", self.sample_id, self.row_lineage_digest
            ),
            record_type="dataset.row",
            schema_version=self.schema_version,
            occurred_at=_utc_from_ms(self.exit_time_ms),
            payload=self.canonical_payload(),
            config_digest=self.config_digest,
        )


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Immutable population, lineage, and content digest for one dataset build."""

    dataset_id: str
    schema_version: int
    build_as_of_ms: int
    population_definition: str
    feature_schema_id: str
    label_rule_version: str
    maturity_rule_version: str
    code_revision: str
    config_digest: str
    execution_policy_digests: tuple[str, ...]
    decision_count: int
    selected_decision_count: int
    rejected_decision_count: int
    unscorable_decision_count: int
    actual_trade_count: int
    paper_trade_lifecycle_counts: Mapping[str, int]
    mature_trade_count: int
    immature_trade_count: int
    excluded_trade_count: int
    included_sample_ids: tuple[str, ...]
    included_row_digests: tuple[str, ...]
    immature_trade_ids: tuple[str, ...]
    excluded_trade_ids: tuple[str, ...]
    exclusion_reason_counts: Mapping[str, int]
    source_record_ids: tuple[str, ...]
    first_decision_time_ms: int | None
    last_decision_time_ms: int | None
    first_outcome_time_ms: int | None
    last_outcome_time_ms: int | None
    feature_coverage: Mapping[str, Decimal]
    source_population_digest: str
    content_digest: str

    def __post_init__(self) -> None:
        for name in ("dataset_id", "feature_schema_id", "label_rule_version", "maturity_rule_version", "code_revision"):
            _require_text(getattr(self, name), name)
        if type(self.schema_version) is not int or self.schema_version < 1:
            raise DatasetContractError("schema_version must be positive")
        _require_ms(self.build_as_of_ms, "build_as_of_ms")
        _require_text(self.population_definition, "population_definition")
        _require_digest(self.config_digest, "config_digest")
        _require_digest(self.source_population_digest, "source_population_digest")
        _require_digest(self.content_digest, "content_digest")
        for name in (
            "decision_count", "selected_decision_count", "rejected_decision_count",
            "unscorable_decision_count", "actual_trade_count", "mature_trade_count",
            "immature_trade_count", "excluded_trade_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise DatasetContractError(f"{name} must be a non-negative integer")
        if self.decision_count != self.selected_decision_count + self.rejected_decision_count + self.unscorable_decision_count:
            raise DatasetContractError("decision population counts do not reconcile")
        if not isinstance(self.paper_trade_lifecycle_counts, Mapping):
            raise DatasetContractError("paper_trade_lifecycle_counts must be a mapping")
        expected_lifecycle = {item.value for item in TradeStatus}
        if set(self.paper_trade_lifecycle_counts) != expected_lifecycle or any(
            type(value) is not int or value < 0 for value in self.paper_trade_lifecycle_counts.values()
        ):
            raise DatasetContractError("paper-trade lifecycle counts are invalid")
        if self.actual_trade_count != sum(self.paper_trade_lifecycle_counts.values()):
            raise DatasetContractError("actual trade count does not reconcile to lifecycle counts")
        if self.actual_trade_count != self.mature_trade_count + self.immature_trade_count + self.excluded_trade_count:
            raise DatasetContractError("paper-trade maturity population counts do not reconcile")
        if self.immature_trade_count > self.paper_trade_lifecycle_counts[TradeStatus.OPEN.value]:
            raise DatasetContractError("immature outcomes cannot exceed open paper trades")
        if self.mature_trade_count > self.paper_trade_lifecycle_counts[TradeStatus.CLOSED.value]:
            raise DatasetContractError("mature outcomes cannot exceed closed paper trades")
        if self.excluded_trade_count < (
            self.paper_trade_lifecycle_counts[TradeStatus.UNRESOLVED.value]
            + self.paper_trade_lifecycle_counts[TradeStatus.INVALID.value]
            + self.paper_trade_lifecycle_counts[TradeStatus.OPEN.value]
            - self.immature_trade_count
        ):
            raise DatasetContractError("unresolved and invalid paper trades must be excluded")
        if self.mature_trade_count != len(self.included_sample_ids):
            raise DatasetContractError("mature trade count must equal included sample count")
        if (
            not isinstance(self.included_row_digests, tuple)
            or len(self.included_row_digests) != len(self.included_sample_ids)
            or any(not isinstance(value, str) or not _HEX_DIGEST.fullmatch(value) for value in self.included_row_digests)
        ):
            raise DatasetContractError("included row digests must align with sample IDs")
        if self.immature_trade_count != len(self.immature_trade_ids):
            raise DatasetContractError("immature trade count does not match immature_trade_ids")
        if self.excluded_trade_count != len(self.excluded_trade_ids):
            raise DatasetContractError("excluded trade count does not match excluded_trade_ids")
        if not isinstance(self.execution_policy_digests, tuple):
            raise DatasetContractError("execution_policy_digests must be a tuple")
        if self.execution_policy_digests != tuple(sorted(set(self.execution_policy_digests))):
            raise DatasetContractError("execution_policy_digests must be sorted and unique")
        if self.mature_trade_count and not self.execution_policy_digests:
            raise DatasetContractError("mature rows require at least one execution policy digest")
        if any(not isinstance(x, str) or not _HEX_DIGEST.fullmatch(x) for x in self.execution_policy_digests):
            raise DatasetContractError("execution_policy_digests must contain SHA-256 digests")
        for name, values in (
            ("included_sample_ids", self.included_sample_ids),
            ("immature_trade_ids", self.immature_trade_ids),
            ("excluded_trade_ids", self.excluded_trade_ids),
            ("source_record_ids", self.source_record_ids),
        ):
            if not isinstance(values, tuple) or values != tuple(sorted(set(values))):
                raise DatasetContractError(f"{name} must be sorted and unique")
        if any(not isinstance(x, str) or not x for x in self.included_sample_ids + self.immature_trade_ids + self.excluded_trade_ids + self.source_record_ids):
            raise DatasetContractError("manifest identifier lists contain invalid values")
        if not self.source_record_ids:
            raise DatasetContractError("manifest source_record_ids cannot be empty")
        if not isinstance(self.exclusion_reason_counts, Mapping):
            raise DatasetContractError("exclusion_reason_counts must be a mapping")
        if any(not isinstance(k, str) or not k or type(v) is not int or v <= 0 for k, v in self.exclusion_reason_counts.items()):
            raise DatasetContractError("exclusion reason counts are invalid")
        if not isinstance(self.feature_coverage, Mapping):
            raise DatasetContractError("feature_coverage must be a mapping")
        for name, fraction in self.feature_coverage.items():
            if not isinstance(name, str) or not name or not isinstance(fraction, Decimal) or not fraction.is_finite() or not Decimal("0") <= fraction <= Decimal("1"):
                raise DatasetContractError("feature coverage values must be Decimal fractions in [0, 1]")
        object.__setattr__(self, "paper_trade_lifecycle_counts", _freeze(dict(self.paper_trade_lifecycle_counts)))
        object.__setattr__(self, "exclusion_reason_counts", _freeze(dict(self.exclusion_reason_counts)))
        object.__setattr__(self, "feature_coverage", _freeze(dict(self.feature_coverage)))
        for first, last, label in (
            (self.first_decision_time_ms, self.last_decision_time_ms, "decision"),
            (self.first_outcome_time_ms, self.last_outcome_time_ms, "outcome"),
        ):
            if (first is None) != (last is None):
                raise DatasetContractError(f"{label} time range must have both boundaries or neither")
            if first is not None:
                _require_ms(first, f"first_{label}_time_ms")
                _require_ms(last, f"last_{label}_time_ms")
                if first > last or last > self.build_as_of_ms:
                    raise DatasetContractError(f"{label} time range is invalid for the build cutoff")
        if self.dataset_id != stable_id("v6-dataset", self.content_digest):
            raise DatasetContractError("dataset_id does not match content_digest")
        if self.content_digest != _digest(self.content_payload()):
            raise DatasetContractError("content_digest does not match canonical manifest content")

    @classmethod
    def build(cls, **values) -> "DatasetManifest":
        payload = _jsonable(values)
        content_digest = _digest(payload)
        return cls(
            dataset_id=stable_id("v6-dataset", content_digest),
            content_digest=content_digest,
            **values,
        )

    def content_payload(self) -> dict[str, object]:
        return {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name not in {"dataset_id", "content_digest"}
        }

    def to_record_envelope(self) -> RecordEnvelope:
        payload = _jsonable(self.content_payload())
        payload["dataset_id"] = self.dataset_id
        payload["content_digest"] = self.content_digest
        return RecordEnvelope(
            record_id=stable_id("v6-dataset-manifest", self.dataset_id),
            record_type="dataset.manifest",
            schema_version=self.schema_version,
            occurred_at=_utc_from_ms(self.build_as_of_ms),
            payload=payload,
            config_digest=self.config_digest,
        )
