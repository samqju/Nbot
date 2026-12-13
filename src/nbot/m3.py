"""Reproducible, chronological candidate research and evaluation for M3.

This module is deliberately dependency-light. It trains one frozen ridge-regression
candidate on mature structural-schema paper outcomes and evaluates it once on a
later purged holdout. It never changes the paper decision policy or grants authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import platform
import random
from typing import Mapping, Sequence

from .dataset import DatasetRow
from .domain import EvaluationStatus, RecordEnvelope
from .identity import stable_id


class M3Error(RuntimeError):
    """M3 input, integrity, or model-contract failure."""


def _canonical(value: object) -> object:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise M3Error("non-finite Decimal in M3 artifact")
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _canonical(value[k]) for k in sorted(value)}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    raise M3Error(f"unsupported M3 artifact value: {type(value).__name__}")


def _digest(value: object) -> str:
    raw = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _utc(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


@dataclass(frozen=True, slots=True)
class M3Policy:
    """Frozen evaluation gates; changing any value changes the policy digest."""

    minimum_total_rows: int = 250
    minimum_training_rows: int = 150
    minimum_holdout_rows: int = 50
    minimum_candidate_rows: int = 30
    minimum_side_holdout_rows: int = 15
    minimum_regime_holdout_rows: int = 10
    holdout_fraction: Decimal = Decimal("0.20")
    purge_gap_ms: int = 86_400_000
    minimum_feature_coverage: Decimal = Decimal("1.0")
    minimum_candidate_coverage: Decimal = Decimal("0.25")
    minimum_bootstrap_lower_r: Decimal = Decimal("0")
    additional_cost_stress_bps: Decimal = Decimal("5")
    bootstrap_samples: int = 500
    bootstrap_block_size: int = 5
    maximum_numeric_features: int = 12
    ridge_lambda: Decimal = Decimal("1.0")
    version: str = "m3-evaluation-policy-v1"

    def __post_init__(self) -> None:
        for name in (
            "minimum_total_rows", "minimum_training_rows", "minimum_holdout_rows",
            "minimum_candidate_rows", "minimum_side_holdout_rows", "minimum_regime_holdout_rows",
            "purge_gap_ms", "bootstrap_samples", "bootstrap_block_size",
            "maximum_numeric_features",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.minimum_total_rows < self.minimum_training_rows + self.minimum_holdout_rows:
            raise ValueError("minimum_total_rows must cover minimum training and holdout rows")
        if self.minimum_candidate_rows > self.minimum_holdout_rows:
            raise ValueError("minimum_candidate_rows cannot exceed minimum_holdout_rows")
        if self.bootstrap_samples < 100:
            raise ValueError("bootstrap_samples must be at least 100 for uncertainty reporting")
        if not isinstance(self.holdout_fraction, Decimal) or not Decimal("0.10") <= self.holdout_fraction <= Decimal("0.40"):
            raise ValueError("holdout_fraction must be a Decimal between 0.10 and 0.40")
        for name in ("minimum_feature_coverage", "minimum_candidate_coverage"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not Decimal("0") < value <= Decimal("1"):
                raise ValueError(f"{name} must be a Decimal fraction in (0, 1]")
        if not isinstance(self.minimum_bootstrap_lower_r, Decimal) or not self.minimum_bootstrap_lower_r.is_finite():
            raise ValueError("minimum_bootstrap_lower_r must be a finite Decimal")
        if not isinstance(self.additional_cost_stress_bps, Decimal) or not self.additional_cost_stress_bps.is_finite() or self.additional_cost_stress_bps < 0:
            raise ValueError("additional_cost_stress_bps must be a non-negative finite Decimal")
        if not isinstance(self.ridge_lambda, Decimal) or not self.ridge_lambda.is_finite() or self.ridge_lambda <= 0:
            raise ValueError("ridge_lambda must be a positive finite Decimal")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("version must be non-empty")

    def canonical(self) -> dict[str, object]:
        return {
            "minimum_total_rows": self.minimum_total_rows,
            "minimum_training_rows": self.minimum_training_rows,
            "minimum_holdout_rows": self.minimum_holdout_rows,
            "minimum_candidate_rows": self.minimum_candidate_rows,
            "minimum_side_holdout_rows": self.minimum_side_holdout_rows,
            "minimum_regime_holdout_rows": self.minimum_regime_holdout_rows,
            "holdout_fraction": self.holdout_fraction,
            "purge_gap_ms": self.purge_gap_ms,
            "minimum_feature_coverage": self.minimum_feature_coverage,
            "minimum_candidate_coverage": self.minimum_candidate_coverage,
            "minimum_bootstrap_lower_r": self.minimum_bootstrap_lower_r,
            "additional_cost_stress_bps": self.additional_cost_stress_bps,
            "bootstrap_samples": self.bootstrap_samples,
            "bootstrap_block_size": self.bootstrap_block_size,
            "maximum_numeric_features": self.maximum_numeric_features,
            "ridge_lambda": self.ridge_lambda,
            "version": self.version,
        }

    @property
    def digest(self) -> str:
        return _digest(self.canonical())


@dataclass(frozen=True, slots=True)
class ModelArtifact:
    model_id: str
    family: str
    research_scope: str
    feature_schema_id: str
    feature_names: tuple[str, ...]
    means: tuple[Decimal, ...]
    scales: tuple[Decimal, ...]
    coefficients: tuple[Decimal, ...]
    dataset_id: str
    dataset_digest: str
    training_sample_ids: tuple[str, ...]
    training_start_ms: int
    training_end_ms: int
    holdout_start_ms: int
    code_revision: str
    runtime_version: str
    config_digest: str
    policy_digest: str
    artifact_digest: str

    def __post_init__(self) -> None:
        n = len(self.feature_names)
        if not n or len(self.means) != n or len(self.scales) != n or len(self.coefficients) != n + 1:
            raise M3Error("model feature, normalization, and coefficient dimensions do not agree")
        if len(set(self.feature_names)) != n or tuple(sorted(set(self.training_sample_ids))) != self.training_sample_ids:
            raise M3Error("model feature names or training sample IDs are not canonical")
        if any(not x.is_finite() for x in self.means + self.scales + self.coefficients):
            raise M3Error("model parameters must be finite")
        if any(x <= 0 for x in self.scales):
            raise M3Error("model feature scales must be positive")
        if self.training_start_ms > self.training_end_ms or self.training_end_ms >= self.holdout_start_ms:
            raise M3Error("model training interval must precede the holdout")
        if self.artifact_digest != _digest(self.content_payload()):
            raise M3Error("model artifact digest mismatch")
        if self.model_id != stable_id("v6-model", self.artifact_digest):
            raise M3Error("model identity does not match artifact digest")

    def content_payload(self) -> dict[str, object]:
        return {
            "family": self.family,
            "research_scope": self.research_scope,
            "feature_schema_id": self.feature_schema_id,
            "feature_names": self.feature_names,
            "means": self.means,
            "scales": self.scales,
            "coefficients": self.coefficients,
            "dataset_id": self.dataset_id,
            "dataset_digest": self.dataset_digest,
            "training_sample_ids": self.training_sample_ids,
            "training_start_ms": self.training_start_ms,
            "training_end_ms": self.training_end_ms,
            "holdout_start_ms": self.holdout_start_ms,
            "code_revision": self.code_revision,
            "runtime_version": self.runtime_version,
            "config_digest": self.config_digest,
            "policy_digest": self.policy_digest,
        }

    def predict(self, row: DatasetRow) -> Decimal:
        if row.feature_schema_id != self.feature_schema_id:
            raise M3Error("candidate cannot score a different feature schema")
        values = _feature_vector(row, self.feature_names)
        return self.coefficients[0] + sum(
            (weight * ((value - mean) / scale)
             for weight, value, mean, scale in zip(self.coefficients[1:], values, self.means, self.scales)),
            Decimal("0"),
        )

    def to_record_envelope(self) -> RecordEnvelope:
        return RecordEnvelope(
            stable_id("v6-model-artifact-record", self.model_id),
            "model.candidate", 1, _utc(self.training_end_ms),
            _canonical({**self.content_payload(), "model_id": self.model_id, "artifact_digest": self.artifact_digest}),
            self.config_digest,
        )


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    evaluation_id: str
    status: EvaluationStatus
    reasons: tuple[str, ...]
    model_id: str | None
    dataset_id: str
    dataset_digest: str
    population_definition: str
    research_scope: str
    policy_digest: str
    split_cutoff_ms: int | None
    holdout_start_ms: int | None
    training_row_count: int
    purged_row_count: int
    holdout_row_count: int
    candidate_trade_count: int
    candidate_coverage: Decimal
    holdout_duration_ms: int
    baseline_trades_per_30d: Decimal
    candidate_trades_per_30d: Decimal
    baseline_metrics: Mapping[str, object]
    candidate_metrics: Mapping[str, object]
    no_trade_metrics: Mapping[str, object]
    baseline_stress_metrics: Mapping[str, object]
    candidate_stress_metrics: Mapping[str, object]
    prediction_metrics: Mapping[str, object]
    additional_cost_stress_bps: Decimal
    side_metrics: Mapping[str, object]
    regime_metrics: Mapping[str, object]
    bootstrap_mean_r_lower_95: Decimal | None
    bootstrap_mean_r_upper_95: Decimal | None
    holdout_sample_ids: tuple[str, ...]
    report_digest: str

    def content_payload(self) -> dict[str, object]:
        return {
            "status": self.status.value, "reasons": self.reasons, "model_id": self.model_id,
            "dataset_id": self.dataset_id, "dataset_digest": self.dataset_digest,
            "population_definition": self.population_definition, "research_scope": self.research_scope,
            "policy_digest": self.policy_digest, "split_cutoff_ms": self.split_cutoff_ms,
            "holdout_start_ms": self.holdout_start_ms, "training_row_count": self.training_row_count,
            "purged_row_count": self.purged_row_count, "holdout_row_count": self.holdout_row_count,
            "candidate_trade_count": self.candidate_trade_count, "candidate_coverage": self.candidate_coverage,
            "holdout_duration_ms": self.holdout_duration_ms,
            "baseline_trades_per_30d": self.baseline_trades_per_30d,
            "candidate_trades_per_30d": self.candidate_trades_per_30d,
            "baseline_metrics": self.baseline_metrics, "candidate_metrics": self.candidate_metrics,
            "no_trade_metrics": self.no_trade_metrics,
            "baseline_stress_metrics": self.baseline_stress_metrics,
            "candidate_stress_metrics": self.candidate_stress_metrics,
            "prediction_metrics": self.prediction_metrics,
            "additional_cost_stress_bps": self.additional_cost_stress_bps,
            "side_metrics": self.side_metrics, "regime_metrics": self.regime_metrics,
            "bootstrap_mean_r_lower_95": self.bootstrap_mean_r_lower_95,
            "bootstrap_mean_r_upper_95": self.bootstrap_mean_r_upper_95,
            "holdout_sample_ids": self.holdout_sample_ids,
        }

    def to_record_envelope(self, config_digest: str, occurred_at_ms: int) -> RecordEnvelope:
        return RecordEnvelope(
            stable_id("v6-model-evaluation-record", self.evaluation_id),
            "model.evaluation", 1, _utc(occurred_at_ms),
            _canonical({**self.content_payload(), "evaluation_id": self.evaluation_id, "report_digest": self.report_digest}),
            config_digest,
        )


@dataclass(frozen=True, slots=True)
class M3Result:
    model: ModelArtifact | None
    report: EvaluationReport


_NUMERIC_FEATURES = (
    "price_change_24h_pct", "quote_volume_usdt", "btc_change_percent",
    "market_breadth_fraction", "decision_spread_bps", "decision_book_imbalance",
    "decision_quote_age_ms", "structure_long_score", "structure_short_score",
    "atr_pct_1h", "atr_pct_4h", "volume_ratio_1h", "volume_ratio_4h",
    "support_distance_atr_1h", "resistance_distance_atr_1h",
    "support_distance_atr_4h", "resistance_distance_atr_4h",
)


def _feature_vector(row: DatasetRow, names: Sequence[str]) -> tuple[Decimal, ...]:
    result: list[Decimal] = []
    f = row.features
    for name in names:
        if name == "side_is_short":
            result.append(Decimal("1") if row.side.value == "SHORT" else Decimal("0"))
        elif name.startswith("btc_regime_"):
            result.append(Decimal("1") if row.btc_regime.value == name.removeprefix("btc_regime_") else Decimal("0"))
        elif name.startswith("market_regime_"):
            result.append(Decimal("1") if row.broad_market_regime.value == name.removeprefix("market_regime_") else Decimal("0"))
        elif name == "side_adjusted_structure_edge":
            long_score, short_score = f.get("structure_long_score"), f.get("structure_short_score")
            if not isinstance(long_score, Decimal) or not isinstance(short_score, Decimal):
                raise M3Error("structural score features are required for the candidate")
            result.append(long_score - short_score if row.side.value == "LONG" else short_score - long_score)
        elif name == "side_adjusted_price_change":
            change = f.get("price_change_24h_pct")
            if not isinstance(change, Decimal):
                raise M3Error("24-hour change feature is required for the candidate")
            result.append(change if row.side.value == "LONG" else -change)
        else:
            value = f.get(name.removeprefix("numeric:"))
            if not isinstance(value, (Decimal, int)) or isinstance(value, bool):
                raise M3Error(f"numeric model feature is missing or invalid: {name}")
            result.append(Decimal(value))
    return tuple(result)


def _solve(matrix: list[list[Decimal]], vector: list[Decimal]) -> tuple[Decimal, ...]:
    n = len(vector)
    a = [list(matrix[i]) + [vector[i]] for i in range(n)]
    with localcontext() as ctx:
        ctx.prec = 32
        for col in range(n):
            pivot = max(range(col, n), key=lambda row: abs(a[row][col]))
            if abs(a[pivot][col]) < Decimal("1e-24"):
                raise M3Error("candidate fit is singular; WAIT for more varied data")
            a[col], a[pivot] = a[pivot], a[col]
            divisor = a[col][col]
            a[col] = [value / divisor for value in a[col]]
            for row in range(n):
                if row == col:
                    continue
                factor = a[row][col]
                if factor:
                    a[row] = [x - factor * y for x, y in zip(a[row], a[col])]
        return tuple(a[i][-1] for i in range(n))


def _metrics(rows: Sequence[DatasetRow], returns: Sequence[Decimal] | None = None) -> dict[str, object]:
    returns = list(returns) if returns is not None else [row.net_r_multiple for row in rows]
    if not returns:
        return {"trade_count": 0, "total_r": Decimal("0"), "mean_r": Decimal("0"),
                "win_rate": Decimal("0"), "max_drawdown_r": Decimal("0"),
                "worst_trade_r": Decimal("0"), "cvar_5_r": Decimal("0")}
    equity = Decimal("0")
    peak = Decimal("0")
    drawdown = Decimal("0")
    for value in returns:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    ordered = sorted(returns)
    tail_count = max(1, (len(ordered) + 19) // 20)
    return {
        "trade_count": len(returns),
        "total_r": sum(returns, Decimal("0")),
        "mean_r": sum(returns, Decimal("0")) / Decimal(len(returns)),
        "win_rate": Decimal(sum(value > 0 for value in returns)) / Decimal(len(returns)),
        "max_drawdown_r": drawdown,
        "worst_trade_r": ordered[0],
        "cvar_5_r": sum(ordered[:tail_count], Decimal("0")) / Decimal(tail_count),
    }


class M3Engine:
    """One-shot, deterministic model generation and purged chronological evaluation."""

    FEATURE_SCHEMA_ID = "decision-structure-v1"
    MODEL_FAMILY = "ridge-net-r-v1"

    def __init__(self, policy: M3Policy | None = None, evidence_store=None) -> None:
        self.policy = policy or M3Policy()
        self._store = evidence_store

    def run(self, dataset, build_as_of_ms: int) -> M3Result:
        if type(build_as_of_ms) is not int or build_as_of_ms < 0:
            raise M3Error("build_as_of_ms must be a non-negative integer")
        if dataset.manifest.feature_schema_id != self.FEATURE_SCHEMA_ID:
            raise M3Error("M3 accepts only the verified structural feature schema")
        if dataset.manifest.population_definition != "actual-paper-trades-only-v1":
            raise M3Error("M3 requires the declared actual-paper-trades-only population")
        if len(dataset.rows) != dataset.manifest.mature_trade_count:
            raise M3Error("M3 rows do not reconcile to the dataset mature-trade count")
        if tuple(sorted(row.sample_id for row in dataset.rows)) != dataset.manifest.included_sample_ids:
            raise M3Error("M3 rows do not match the manifest sample population")
        row_digests = {row.sample_id: row.row_lineage_digest for row in dataset.rows}
        if tuple(row_digests[item] for item in dataset.manifest.included_sample_ids) != dataset.manifest.included_row_digests:
            raise M3Error("M3 rows do not match the manifest lineage digests")
        if self._store is not None:
            integrity = self._store.verify_integrity()
            if not integrity.ok or self._store.safe_hold:
                raise M3Error("evidence store integrity is not verified")
        rows = tuple(sorted(dataset.rows, key=lambda row: (row.decision_time_ms, row.sample_id)))
        if any(row.status.value != "MATURE" or row.feature_schema_id != self.FEATURE_SCHEMA_ID
               or row.feature_as_of_ms > row.decision_time_ms for row in rows):
            raise M3Error("M3 input contains an immature, wrong-schema, or leaky row")
        if len({row.sample_id for row in rows}) != len(rows):
            raise M3Error("M3 input contains duplicate sample IDs")
        if any(row.exit_time_ms > build_as_of_ms for row in rows):
            raise M3Error("M3 input includes outcomes beyond the evaluation cutoff")

        reasons: list[str] = []
        if len(rows) < self.policy.minimum_total_rows:
            reasons.append("INSUFFICIENT_MATURE_STRUCTURAL_ROWS")
        if len(rows) < 2:
            return self._wait(dataset, build_as_of_ms, reasons or ["INSUFFICIENT_ROWS"], 0, 0, 0, None, ())
        split_index = max(1, min(len(rows) - 1, int(len(rows) * (1 - self.policy.holdout_fraction))))
        cutoff = rows[split_index].decision_time_ms
        holdout = tuple(row for row in rows if row.decision_time_ms >= cutoff)
        pre_split = tuple(row for row in rows if row.decision_time_ms < cutoff)
        purge_before = cutoff - self.policy.purge_gap_ms
        training = tuple(row for row in pre_split if row.exit_time_ms < purge_before)
        purged = len(pre_split) - len(training)
        if len(training) < self.policy.minimum_training_rows:
            reasons.append("INSUFFICIENT_PURGED_TRAINING_ROWS")
        if len(holdout) < self.policy.minimum_holdout_rows:
            reasons.append("INSUFFICIENT_CHRONOLOGICAL_HOLDOUT_ROWS")
        if reasons:
            return self._wait(dataset, build_as_of_ms, reasons, len(training), purged, len(holdout), cutoff, holdout)

        try:
            feature_names, means, scales, coefficients = self._fit(training)
        except M3Error as exc:
            return self._wait(dataset, build_as_of_ms, ["CANDIDATE_FIT_UNAVAILABLE", str(exc)], len(training), purged, len(holdout), cutoff, holdout)
        artifact_values = {
            "family": self.MODEL_FAMILY, "research_scope": "rerank-existing-selected-paper-trades-only",
            "feature_schema_id": self.FEATURE_SCHEMA_ID,
            "feature_names": feature_names, "means": means, "scales": scales,
            "coefficients": coefficients, "dataset_id": dataset.manifest.dataset_id,
            "dataset_digest": dataset.manifest.content_digest,
            "training_sample_ids": tuple(sorted(row.sample_id for row in training)),
            "training_start_ms": training[0].decision_time_ms,
            "training_end_ms": training[-1].decision_time_ms, "holdout_start_ms": cutoff,
            "code_revision": dataset.manifest.code_revision, "runtime_version": platform.python_version(),
            "config_digest": dataset.manifest.config_digest, "policy_digest": self.policy.digest,
        }
        artifact_digest = _digest(artifact_values)
        model_id = stable_id("v6-model", artifact_digest)
        model = ModelArtifact(model_id=model_id, artifact_digest=artifact_digest, **artifact_values)
        predictions = tuple((row, model.predict(row)) for row in holdout)
        candidate = tuple(row for row, prediction in predictions if prediction > 0)
        baseline_metrics = _metrics(holdout)
        no_trade_metrics = _metrics(())
        candidate_metrics = _metrics(candidate)
        stress_r_by_id = {
            row.sample_id: row.net_r_multiple - (
                row.entry_gross_notional * self.policy.additional_cost_stress_bps
                / Decimal("10000") / row.planned_stop_risk
            ) for row in holdout
        }
        baseline_stress_metrics = _metrics(holdout, [stress_r_by_id[row.sample_id] for row in holdout])
        candidate_stress_metrics = _metrics(candidate, [stress_r_by_id[row.sample_id] for row in candidate])
        prediction_errors = [prediction - row.net_r_multiple for row, prediction in predictions]
        prediction_metrics = {
            "mae_r": sum((abs(value) for value in prediction_errors), Decimal("0")) / Decimal(len(prediction_errors)),
            "rmse_r": (sum((value * value for value in prediction_errors), Decimal("0")) / Decimal(len(prediction_errors))).sqrt(),
            "mean_predicted_r": sum((prediction for _, prediction in predictions), Decimal("0")) / Decimal(len(predictions)),
            "mean_realized_r": baseline_metrics["mean_r"],
            "positive_prediction_precision": candidate_metrics["win_rate"],
        }
        coverage = Decimal(len(candidate)) / Decimal(len(holdout))
        holdout_duration_ms = max(1, holdout[-1].decision_time_ms - holdout[0].decision_time_ms)
        thirty_days_ms = Decimal(30 * 86_400_000)
        baseline_trades_per_30d = Decimal(len(holdout)) * thirty_days_ms / Decimal(holdout_duration_ms)
        candidate_trades_per_30d = Decimal(len(candidate)) * thirty_days_ms / Decimal(holdout_duration_ms)
        side_metrics = {
            side: _metrics(tuple(row for row in candidate if row.side.value == side))
            for side in ("LONG", "SHORT")
        }
        regime_metrics = {
            regime: _metrics(tuple(row for row in candidate if row.broad_market_regime.value == regime))
            for regime in ("BULLISH", "BEARISH", "SIDEWAYS", "NEUTRAL")
        }
        lower, upper = self._bootstrap(
            candidate, dataset.manifest.content_digest,
            [stress_r_by_id[row.sample_id] for row in candidate],
        )
        wait_reasons = []
        if len(candidate) < self.policy.minimum_candidate_rows:
            wait_reasons.append("INSUFFICIENT_CANDIDATE_HOLDOUT_TRADES")
        for side, metrics in side_metrics.items():
            if metrics["trade_count"] < self.policy.minimum_side_holdout_rows:
                wait_reasons.append(f"INSUFFICIENT_{side}_HOLDOUT_TRADES")
        populated_regimes = [value for value in regime_metrics.values() if value["trade_count"]]
        if len(populated_regimes) < 2 or any(
            value["trade_count"] < self.policy.minimum_regime_holdout_rows for value in populated_regimes
        ):
            wait_reasons.append("INSUFFICIENT_REGIME_STABILITY_SAMPLE")
        if coverage < self.policy.minimum_candidate_coverage:
            wait_reasons.append("CANDIDATE_COVERAGE_BELOW_MINIMUM")

        failures = []
        if candidate_metrics["mean_r"] <= 0:
            failures.append("CANDIDATE_AFTER_COST_MEAN_R_NOT_POSITIVE")
        if lower is None or lower <= self.policy.minimum_bootstrap_lower_r:
            failures.append("BOOTSTRAP_LOWER_BOUND_NOT_POSITIVE")
        if candidate_metrics["total_r"] <= baseline_metrics["total_r"]:
            failures.append("CANDIDATE_TOTAL_R_DID_NOT_BEAT_BASELINE")
        if candidate_metrics["mean_r"] <= baseline_metrics["mean_r"]:
            failures.append("CANDIDATE_MEAN_R_DID_NOT_BEAT_BASELINE")
        if candidate_metrics["max_drawdown_r"] > baseline_metrics["max_drawdown_r"]:
            failures.append("CANDIDATE_DRAWDOWN_WORSE_THAN_BASELINE")
        if candidate_stress_metrics["mean_r"] <= 0:
            failures.append("CANDIDATE_NOT_POSITIVE_UNDER_ADDITIONAL_COST_STRESS")
        if candidate_stress_metrics["total_r"] <= baseline_stress_metrics["total_r"]:
            failures.append("CANDIDATE_STRESSED_TOTAL_R_DID_NOT_BEAT_BASELINE")
        if candidate_stress_metrics["max_drawdown_r"] > baseline_stress_metrics["max_drawdown_r"]:
            failures.append("CANDIDATE_STRESSED_DRAWDOWN_WORSE_THAN_BASELINE")
        if any(metrics["trade_count"] >= self.policy.minimum_side_holdout_rows and metrics["mean_r"] <= 0
               for metrics in side_metrics.values()):
            failures.append("SIDE_STABILITY_GATE_FAILED")
        if any(metrics["trade_count"] >= self.policy.minimum_regime_holdout_rows and metrics["mean_r"] <= 0
               for metrics in regime_metrics.values()):
            failures.append("REGIME_STABILITY_GATE_FAILED")

        status = EvaluationStatus.WAIT if wait_reasons else (
            EvaluationStatus.PASS if not failures else EvaluationStatus.FAIL
        )
        final_reasons = tuple(sorted(set(wait_reasons if wait_reasons else failures)))
        report_values = {
            "status": status, "reasons": final_reasons, "model_id": model.model_id,
            "dataset_id": dataset.manifest.dataset_id, "dataset_digest": dataset.manifest.content_digest,
            "population_definition": dataset.manifest.population_definition,
            "research_scope": "rerank-existing-selected-paper-trades-only",
            "policy_digest": self.policy.digest, "split_cutoff_ms": cutoff, "holdout_start_ms": cutoff,
            "training_row_count": len(training), "purged_row_count": purged, "holdout_row_count": len(holdout),
            "candidate_trade_count": len(candidate), "candidate_coverage": coverage,
            "holdout_duration_ms": holdout_duration_ms,
            "baseline_trades_per_30d": baseline_trades_per_30d,
            "candidate_trades_per_30d": candidate_trades_per_30d,
            "baseline_metrics": baseline_metrics, "candidate_metrics": candidate_metrics,
            "no_trade_metrics": no_trade_metrics,
            "baseline_stress_metrics": baseline_stress_metrics,
            "candidate_stress_metrics": candidate_stress_metrics,
            "prediction_metrics": prediction_metrics,
            "additional_cost_stress_bps": self.policy.additional_cost_stress_bps,
            "side_metrics": side_metrics, "regime_metrics": regime_metrics,
            "bootstrap_mean_r_lower_95": lower, "bootstrap_mean_r_upper_95": upper,
            "holdout_sample_ids": tuple(sorted(row.sample_id for row in holdout)),
        }
        report_digest = _digest(report_values)
        evaluation_id = stable_id("v6-evaluation", model.model_id, report_digest)
        report = EvaluationReport(evaluation_id, report_digest=report_digest, **report_values)
        self._persist(model, report, dataset.manifest.config_digest, build_as_of_ms)
        return M3Result(model, report)

    def _fit(self, rows: Sequence[DatasetRow]):
        available = []
        for key in _NUMERIC_FEATURES:
            values = [row.features.get(key) for row in rows]
            valid = [value for value in values if isinstance(value, (Decimal, int)) and not isinstance(value, bool)]
            coverage = Decimal(len(valid)) / Decimal(len(rows))
            if coverage == Decimal("1") and coverage >= self.policy.minimum_feature_coverage and (len({Decimal(value) for value in valid}) > 1 or key in {"structure_long_score", "structure_short_score"}):
                available.append(key)
        available = available[:self.policy.maximum_numeric_features]
        if ("structure_long_score" not in available or "structure_short_score" not in available
                or "price_change_24h_pct" not in available):
            raise M3Error("STRUCTURAL_DIRECTIONAL_OR_PRICE_FEATURES_UNAVAILABLE")
        numeric_names = ["numeric:" + key for key in available]
        names = tuple(numeric_names + ["side_is_short"] +
                      [f"btc_regime_{value}" for value in ("BEARISH", "SIDEWAYS", "NEUTRAL")] +
                      [f"market_regime_{value}" for value in ("BEARISH", "SIDEWAYS", "NEUTRAL")] +
                      ["side_adjusted_structure_edge", "side_adjusted_price_change"])
        raw = [_feature_vector(row, names) for row in rows]
        means = tuple(sum((values[i] for values in raw), Decimal("0")) / Decimal(len(raw))
                      for i in range(len(names)))
        scales = tuple(max(Decimal("1e-12"), (
            sum(((values[i] - means[i]) ** 2 for values in raw), Decimal("0")) / Decimal(len(raw))
        ).sqrt()) for i in range(len(names)))
        matrix_rows = [[Decimal("1")] + [(value - mean) / scale for value, mean, scale in zip(values, means, scales)]
                       for values in raw]
        targets = [row.net_r_multiple for row in rows]
        width = len(names) + 1
        gram = [[sum((x[i] * x[j] for x in matrix_rows), Decimal("0")) for j in range(width)]
                for i in range(width)]
        rhs = [sum((x[i] * y for x, y in zip(matrix_rows, targets)), Decimal("0")) for i in range(width)]
        for i in range(1, width):
            gram[i][i] += self.policy.ridge_lambda
        coefficients = _solve(gram, rhs)
        return names, means, scales, coefficients

    def _bootstrap(self, rows: Sequence[DatasetRow], dataset_digest: str, returns: Sequence[Decimal] | None = None):
        if not rows:
            return None, None
        values = list(returns) if returns is not None else [row.net_r_multiple for row in rows]
        seed = int(dataset_digest[:16], 16)
        rng = random.Random(seed)
        means = []
        n = len(values)
        block = min(self.policy.bootstrap_block_size, n)
        for _ in range(self.policy.bootstrap_samples):
            sample = []
            while len(sample) < n:
                start = rng.randrange(n)
                sample.extend(values[(start + offset) % n] for offset in range(block))
            sample = sample[:n]
            means.append(sum(sample, Decimal("0")) / Decimal(n))
        means.sort()
        return means[int(0.05 * (len(means) - 1))], means[int(0.95 * (len(means) - 1))]

    def _wait(self, dataset, as_of, reasons, train_count, purged, holdout_count, cutoff, holdout):
        reasons = tuple(sorted(set(reasons)))
        values = {
            "status": EvaluationStatus.WAIT, "reasons": reasons, "model_id": None,
            "dataset_id": dataset.manifest.dataset_id, "dataset_digest": dataset.manifest.content_digest,
            "population_definition": dataset.manifest.population_definition,
            "research_scope": "rerank-existing-selected-paper-trades-only",
            "policy_digest": self.policy.digest, "split_cutoff_ms": cutoff, "holdout_start_ms": cutoff,
            "training_row_count": train_count, "purged_row_count": purged, "holdout_row_count": holdout_count,
            "candidate_trade_count": 0, "candidate_coverage": Decimal("0"),
            "holdout_duration_ms": 0, "baseline_trades_per_30d": Decimal("0"),
            "candidate_trades_per_30d": Decimal("0"),
            "baseline_metrics": {}, "candidate_metrics": {}, "no_trade_metrics": {},
            "baseline_stress_metrics": {}, "candidate_stress_metrics": {}, "prediction_metrics": {},
            "additional_cost_stress_bps": self.policy.additional_cost_stress_bps,
            "side_metrics": {}, "regime_metrics": {},
            "bootstrap_mean_r_lower_95": None, "bootstrap_mean_r_upper_95": None,
            "holdout_sample_ids": tuple(sorted(row.sample_id for row in holdout)),
        }
        digest = _digest(values)
        report = EvaluationReport(
            stable_id("v6-evaluation", dataset.manifest.dataset_id, digest),
            report_digest=digest, **values,
        )
        self._persist(None, report, dataset.manifest.config_digest, as_of)
        return M3Result(None, report)

    def _persist(self, model, report, config_digest, as_of):
        if self._store is None:
            return
        if model is not None:
            self._store.append(model.to_record_envelope())
        self._store.append(report.to_record_envelope(config_digest, as_of))
        integrity = self._store.verify_integrity()
        if not integrity.ok or self._store.safe_hold:
            raise M3Error("evidence integrity failed after M3 persistence")
