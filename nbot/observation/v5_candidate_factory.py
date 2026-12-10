"""V5 isolated candidate training and offline evaluation.

Consumes frozen, point-in-time feature/label rows supplied by the V5 evidence
exporter. It never reads V3/V4 stores, performs exchange IO, starts paper trades,
or grants order authority. Candidate generation and evaluation are separate
calls over disjoint chronological datasets.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from typing import Iterable

VERSION = "NBOT_V5_CANDIDATE_FACTORY_V1"
FEATURE_VERSION = "NBOT_V5_FEATURES_V1"
ORDER_AUTHORITY = "NONE"
PURGE_HORIZON_MS = 4 * 60 * 60 * 1000
FEATURE_NAMES = (
    "ret_5m_side", "ret_15m_side", "ret_30m_side", "ret_1h_side",
    "ret_2h_side", "ret_4h_side", "realized_vol_1h", "realized_vol_4h",
    "atr14_frac", "range_frac", "relative_volume", "taker_buy_imbalance",
    "quote_volume_log", "spread_bps", "funding_rate_side",
    "utc_hour_sin", "utc_hour_cos",
)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _sha(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _evaluation_payload(result: "OfflineEvaluation") -> dict:
    return {
        "candidate_digest": result.model_digest,
        "training_digest": result.training_digest,
        "evaluation_digest": result.dataset_digest,
        "baseline_id": result.baseline_id,
        "selected": list(result.selected_decision_ids),
        "net_r": result.net_r,
        "baseline_net_r": result.baseline_net_r,
        "max_drawdown_r": result.max_drawdown_r,
        "worst_trade_r": result.worst_trade_r,
        "positive_rate": result.positive_rate,
        "cost_coverage": result.cost_coverage,
    }


@dataclass(frozen=True)
class TrainingExample:
    decision_id: str
    event_open_ms: int
    matured_at_ms: int
    symbol: str
    side: str
    features: tuple[float, ...]
    net_r: float
    source_digest: str
    cost_complete: bool

    def validate(self) -> None:
        if (not self.decision_id or not self.symbol or self.symbol != self.symbol.upper()
                or self.side not in ("LONG", "SHORT")
                or type(self.event_open_ms) is not int or self.event_open_ms < 0
                or type(self.matured_at_ms) is not int
                or self.matured_at_ms <= self.event_open_ms
                or len(self.features) != len(FEATURE_NAMES)
                or not _sha(self.source_digest)
                or type(self.cost_complete) is not bool or not self.cost_complete
                or isinstance(self.net_r, bool)
                or not isinstance(self.net_r, (int, float))
                or not math.isfinite(float(self.net_r))
                or any(isinstance(x, bool) or not isinstance(x, (int, float))
                       or not math.isfinite(float(x)) for x in self.features)):
            raise ValueError("V5_TRAINING_EXAMPLE_INVALID")


@dataclass(frozen=True)
class Dataset:
    examples: tuple[TrainingExample, ...]
    digest: str
    feature_version: str = FEATURE_VERSION

    @staticmethod
    def _content_digest(rows: tuple[TrainingExample, ...]) -> str:
        payload = {
            "version": VERSION, "feature_version": FEATURE_VERSION,
            "feature_names": FEATURE_NAMES, "examples": [asdict(x) for x in rows],
        }
        return _digest(payload)

    def validate(self) -> None:
        if self.feature_version != FEATURE_VERSION or not self.examples:
            raise ValueError("V5_DATASET_CONTRACT_INVALID")
        seen = set()
        for row in self.examples:
            row.validate()
            if row.decision_id in seen:
                raise ValueError("V5_DATASET_DUPLICATE_DECISION")
            seen.add(row.decision_id)
        expected = tuple(sorted(self.examples, key=lambda x: (x.event_open_ms, x.decision_id)))
        if expected != self.examples or self._content_digest(self.examples) != self.digest:
            raise ValueError("V5_DATASET_DIGEST_INVALID")

    @classmethod
    def build(cls, examples: Iterable[TrainingExample]) -> "Dataset":
        rows = tuple(sorted(examples, key=lambda x: (x.event_open_ms, x.decision_id)))
        if not rows:
            raise ValueError("V5_DATASET_EMPTY")
        for row in rows:
            row.validate()
        dataset = cls(rows, cls._content_digest(rows))
        dataset.validate()
        return dataset


@dataclass(frozen=True)
class CandidateArtifact:
    model_id: str
    model_digest: str
    training_digest: str
    feature_version: str
    code_revision: str
    trained_at_ms: int
    training_event_count: int
    training_row_count: int
    training_cutoff_event_ms: int
    purge_horizon_ms: int
    feature_names: tuple[str, ...]
    model_text: str
    factory_version: str = VERSION
    order_authority: str = ORDER_AUTHORITY


@dataclass(frozen=True)
class OfflineEvaluation:
    model_id: str
    model_digest: str
    dataset_digest: str
    training_digest: str
    trades: int
    independent_events: int
    net_r: float
    max_drawdown_r: float
    worst_trade_r: float
    positive_rate: float
    cost_coverage: float
    baseline_net_r: float
    baseline_id: str
    unseen_data: bool
    leakage_checks_passed: bool
    selected_decision_ids: tuple[str, ...]
    evaluation_digest: str


@dataclass(frozen=True)
class TrainingPolicy:
    min_training_events: int = 40
    min_training_rows: int = 500
    min_evaluation_events: int = 30
    min_evaluation_rows: int = 100
    max_training_rows: int = 100_000
    num_boost_round: int = 160
    early_stopping_rounds: int = 20
    min_data_in_leaf: int = 30

    def validate(self) -> None:
        if (self.min_training_events < 2 or self.min_training_rows < 2
                or self.min_evaluation_events < 2 or self.min_evaluation_rows < 2
                or self.max_training_rows < self.min_training_rows
                or not 20 <= self.num_boost_round <= 1000
                or not 2 <= self.early_stopping_rounds <= 100
                or not 2 <= self.min_data_in_leaf <= 5000):
            raise ValueError("V5_TRAINING_POLICY_INVALID")


def _imports():
    try:
        import lightgbm as lgb
        import numpy as np
    except Exception as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("V5_ML_DEPENDENCY_MISSING:install requirements-ml.txt") from exc
    return lgb, np


def _matrix(rows: tuple[TrainingExample, ...], np):
    x = np.asarray([row.features for row in rows], dtype="float32")
    y = np.asarray([max(-5.0, min(5.0, float(row.net_r))) for row in rows],
                   dtype="float32")
    return x, y


def train_candidate(
    dataset: Dataset, *, model_id: str, code_revision: str, now_ms: int,
    policy: TrainingPolicy = TrainingPolicy(),
) -> CandidateArtifact:
    """Fit one frozen candidate from training-only examples; no evaluation data accepted."""
    policy.validate()
    if (not isinstance(dataset, Dataset) or dataset.feature_version != FEATURE_VERSION
            or not model_id or not code_revision or type(now_ms) is not int or now_ms <= 0):
        raise ValueError("V5_CANDIDATE_IDENTITY_INVALID")
    dataset.validate()
    if len(dataset.examples) > policy.max_training_rows:
        raise ValueError("V5_TRAINING_ROW_LIMIT_EXCEEDED")
    events = sorted({row.event_open_ms for row in dataset.examples})
    if (len(events) < policy.min_training_events
            or len(dataset.examples) < policy.min_training_rows):
        raise ValueError("V5_WAIT_FOR_TRAINING_SAMPLE")
    if max(row.matured_at_ms for row in dataset.examples) > now_ms:
        raise ValueError("V5_TRAINING_LABEL_NOT_MATURE")
    lgb, np = _imports()
    x, y = _matrix(dataset.examples, np)
    if len(set(float(v) for v in y)) < 2:
        raise ValueError("V5_TRAINING_LABEL_VARIATION_INSUFFICIENT")
    weights = np.ones(len(y), dtype="float32")
    train = lgb.Dataset(x, label=y, weight=weights,
                        feature_name=list(FEATURE_NAMES), free_raw_data=False)
    params = {
        "objective": "regression_l1", "metric": "l1",
        "learning_rate": 0.04, "num_leaves": 15, "max_depth": 4,
        "min_data_in_leaf": policy.min_data_in_leaf,
        "feature_fraction": 0.85, "bagging_fraction": 0.80, "bagging_freq": 1,
        "lambda_l1": 0.1, "lambda_l2": 1.0, "verbosity": -1,
        "num_threads": 1, "seed": 541, "deterministic": True,
        "force_col_wise": True,
    }
    booster = lgb.train(params, train, num_boost_round=policy.num_boost_round)
    base = {
        "factory_version": VERSION, "model_id": model_id,
        "training_digest": dataset.digest, "feature_version": FEATURE_VERSION,
        "code_revision": code_revision, "trained_at_ms": now_ms,
        "training_event_count": len(events), "training_row_count": len(dataset.examples),
        "training_cutoff_event_ms": events[-1], "purge_horizon_ms": PURGE_HORIZON_MS,
        "feature_names": FEATURE_NAMES, "model_text": booster.model_to_string(),
        "order_authority": ORDER_AUTHORITY,
    }
    return CandidateArtifact(
        model_id, _digest(base), dataset.digest, FEATURE_VERSION, code_revision,
        now_ms, len(events), len(dataset.examples), events[-1], PURGE_HORIZON_MS,
        FEATURE_NAMES, base["model_text"],
    )


def evaluate_candidate(
    candidate: CandidateArtifact, training: Dataset, evaluation: Dataset, *,
    baseline_id: str, baseline_scores: dict[str, float], evaluation_as_of_ms: int,
    policy: TrainingPolicy = TrainingPolicy(),
) -> OfflineEvaluation:
    """Evaluate a frozen candidate on later, purged data; select one decision per event."""
    policy.validate()
    if (not isinstance(candidate, CandidateArtifact)
            or candidate.factory_version != VERSION
            or candidate.order_authority != "NONE"
            or candidate.feature_version != FEATURE_VERSION
            or candidate.feature_names != FEATURE_NAMES
            or candidate.training_digest != training.digest
            or evaluation.digest == training.digest
            or not baseline_id):
        raise ValueError("V5_EVALUATION_CANDIDATE_OR_DATASET_INVALID")
    training.validate()
    evaluation.validate()
    candidate_payload = asdict(candidate)
    candidate_base = {k: v for k, v in candidate_payload.items() if k != "model_digest"}
    if not _sha(candidate.model_digest) or _digest(candidate_base) != candidate.model_digest:
        raise ValueError("V5_EVALUATION_CANDIDATE_DIGEST_INVALID")
    expected_ids = {row.decision_id for row in evaluation.examples}
    if set(baseline_scores) != expected_ids or any(
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(float(value)) for value in baseline_scores.values()
    ):
        raise ValueError("V5_BASELINE_SCORE_COVERAGE_INVALID")
    if (not evaluation.examples or type(evaluation_as_of_ms) is not int
            or evaluation_as_of_ms <= 0):
        raise ValueError("V5_EVALUATION_DATASET_EMPTY_OR_CLOCK_INVALID")
    if (evaluation_as_of_ms < candidate.trained_at_ms
            or any(row.matured_at_ms > evaluation_as_of_ms for row in evaluation.examples)):
        raise ValueError("V5_EVALUATION_LABEL_NOT_MATURE_OR_MODEL_NOT_YET_FROZEN")
    train_events = {row.event_open_ms for row in training.examples}
    eval_events = sorted({row.event_open_ms for row in evaluation.examples})
    if (not eval_events or min(eval_events) <= max(train_events)
            or min(row.event_open_ms for row in evaluation.examples)
                < candidate.training_cutoff_event_ms + PURGE_HORIZON_MS):
        raise ValueError("V5_EVALUATION_CHRONOLOGY_OR_PURGE_FAILED")
    if (len(eval_events) < policy.min_evaluation_events
            or len(evaluation.examples) < policy.min_evaluation_rows):
        raise ValueError("V5_WAIT_FOR_EVALUATION_SAMPLE")
    lgb, np = _imports()
    booster = lgb.Booster(model_str=candidate.model_text)
    x, _ = _matrix(evaluation.examples, np)
    predictions = booster.predict(x)
    if len(predictions) != len(evaluation.examples) or not all(
        math.isfinite(float(v)) for v in predictions
    ):
        raise ValueError("V5_EVALUATION_PREDICTION_INVALID")
    by_event: dict[int, list[int]] = {}
    for index, row in enumerate(evaluation.examples):
        by_event.setdefault(row.event_open_ms, []).append(index)
    chosen: list[int] = []
    baseline: list[float] = []
    for event_ms in sorted(by_event):
        indexes = by_event[event_ms]
        winner = max(indexes, key=lambda i: (float(predictions[i]),
                                              evaluation.examples[i].decision_id))
        chosen.append(winner)
        baseline_index = max(indexes, key=lambda i: (
            float(baseline_scores.get(evaluation.examples[i].decision_id, -1e9)),
            evaluation.examples[i].decision_id,
        ))
        baseline.append(float(evaluation.examples[baseline_index].net_r))
    outcomes = [float(evaluation.examples[i].net_r) for i in chosen]
    if not all(math.isfinite(x) for x in outcomes + baseline):
        raise ValueError("V5_EVALUATION_METRIC_NONFINITE")
    equity = peak = 0.0
    max_drawdown = 0.0
    for value in outcomes:
        equity += value
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    payload = {
        "candidate_digest": candidate.model_digest, "training_digest": training.digest,
        "evaluation_digest": evaluation.digest, "baseline_id": baseline_id,
        "selected": [evaluation.examples[i].decision_id for i in chosen],
        "net_r": sum(outcomes), "baseline_net_r": sum(baseline),
        "max_drawdown_r": max_drawdown, "worst_trade_r": min(outcomes),
        "positive_rate": sum(x > 0 for x in outcomes) / len(outcomes),
        "cost_coverage": sum(row.cost_complete for row in evaluation.examples) / len(evaluation.examples),
    }
    result = OfflineEvaluation(
        candidate.model_id, candidate.model_digest, evaluation.digest, training.digest,
        len(outcomes), len(eval_events), sum(outcomes), max_drawdown,
        min(outcomes), payload["positive_rate"], payload["cost_coverage"], sum(baseline),
        baseline_id, True, True, tuple(payload["selected"]), _digest(payload),
    )
    return result


class V5CandidateStore:
    """Separate append-only candidate artifact registry; no champion assignment."""

    def __init__(self, path: str | Path = "data/observation/v5/candidates.db"):
        self.path = Path(path)
        if self.path.resolve().parent.name.lower() != "v5":
            raise ValueError("V5_CANDIDATE_STORE_MUST_LIVE_IN_V5_DIRECTORY")

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS candidate_meta(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candidate_artifacts(
                    model_id TEXT PRIMARY KEY, model_digest TEXT NOT NULL UNIQUE,
                    training_digest TEXT NOT NULL, created_at_ms INTEGER NOT NULL,
                    artifact_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candidate_evaluations(
                    evaluation_digest TEXT PRIMARY KEY, model_id TEXT NOT NULL,
                    model_digest TEXT NOT NULL, training_digest TEXT NOT NULL,
                    dataset_digest TEXT NOT NULL, recorded_at_ms INTEGER NOT NULL,
                    evaluation_json TEXT NOT NULL,
                    FOREIGN KEY(model_id) REFERENCES candidate_artifacts(model_id)
                );
                CREATE TRIGGER IF NOT EXISTS candidate_evaluations_no_update
                BEFORE UPDATE ON candidate_evaluations
                BEGIN SELECT RAISE(ABORT,'V5_CANDIDATE_EVALUATION_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS candidate_evaluations_no_delete
                BEFORE DELETE ON candidate_evaluations
                BEGIN SELECT RAISE(ABORT,'V5_CANDIDATE_EVALUATION_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS candidate_artifacts_no_update
                BEFORE UPDATE ON candidate_artifacts
                BEGIN SELECT RAISE(ABORT,'V5_CANDIDATE_ARTIFACT_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS candidate_artifacts_no_delete
                BEFORE DELETE ON candidate_artifacts
                BEGIN SELECT RAISE(ABORT,'V5_CANDIDATE_ARTIFACT_IMMUTABLE'); END;
            """)
            db.execute("INSERT OR IGNORE INTO candidate_meta VALUES('version',?)", (VERSION,))
            db.execute("INSERT OR IGNORE INTO candidate_meta VALUES('order_authority','NONE')")
            meta = dict(db.execute("SELECT key,value FROM candidate_meta"))
            if meta != {"version": VERSION, "order_authority": "NONE"}:
                raise ValueError("V5_CANDIDATE_STORE_CONTRACT_MISMATCH")

    def register(self, candidate: CandidateArtifact) -> str:
        if (not isinstance(candidate, CandidateArtifact)
                or candidate.factory_version != VERSION
                or candidate.order_authority != "NONE"
                or not _sha(candidate.training_digest)
                or not _sha(candidate.model_digest)):
            raise ValueError("V5_CANDIDATE_ARTIFACT_INVALID")
        payload = asdict(candidate)
        encoded = _canonical(payload)
        base = {k: v for k, v in payload.items() if k != "model_digest"}
        if (_digest(base) != candidate.model_digest
                or candidate.feature_version != FEATURE_VERSION
                or candidate.feature_names != FEATURE_NAMES
                or not candidate.model_text):
            raise ValueError("V5_CANDIDATE_ARTIFACT_DIGEST_INVALID")
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO candidate_artifacts VALUES(?,?,?,?,?)",
                       (candidate.model_id, candidate.model_digest,
                        candidate.training_digest, candidate.trained_at_ms, encoded))
            row = db.execute(
                "SELECT model_digest,artifact_json FROM candidate_artifacts WHERE model_id=?",
                (candidate.model_id,),
            ).fetchone()
            if row != (candidate.model_digest, encoded):
                raise ValueError("V5_CANDIDATE_ID_REUSED")
        return candidate.model_digest

    def record_evaluation(self, result: OfflineEvaluation, *, now_ms: int) -> str:
        if (not isinstance(result, OfflineEvaluation) or type(now_ms) is not int
                or now_ms <= 0 or not _sha(result.dataset_digest)
                or not _sha(result.training_digest) or not _sha(result.model_digest)
                or result.dataset_digest == result.training_digest):
            raise ValueError("V5_CANDIDATE_EVALUATION_INVALID")
        payload = _evaluation_payload(result)
        digest = _digest(payload)
        if digest != result.evaluation_digest:
            raise ValueError("V5_CANDIDATE_EVALUATION_DIGEST_INVALID")
        encoded = _canonical(asdict(result))
        with sqlite3.connect(self.path) as db:
            candidate = db.execute(
                "SELECT model_digest,training_digest FROM candidate_artifacts WHERE model_id=?",
                (result.model_id,),
            ).fetchone()
            if candidate != (result.model_digest, result.training_digest):
                raise ValueError("V5_CANDIDATE_EVALUATION_ARTIFACT_MISMATCH")
            db.execute("INSERT OR IGNORE INTO candidate_evaluations VALUES(?,?,?,?,?,?,?)",
                       (digest, result.model_id, result.model_digest, result.training_digest,
                        result.dataset_digest, now_ms, encoded))
            stored = db.execute(
                "SELECT evaluation_json FROM candidate_evaluations WHERE evaluation_digest=?",
                (digest,),
            ).fetchone()
            if stored is None or stored[0] != encoded:
                raise ValueError("V5_CANDIDATE_EVALUATION_ID_COLLISION")
        return digest

    def get(self, model_id: str) -> CandidateArtifact | None:
        if not self.path.is_file():
            return None
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT artifact_json FROM candidate_artifacts WHERE model_id=?",
                             (model_id,)).fetchone()
        if row is None:
            return None
        payload = json.loads(row[0])
        candidate = CandidateArtifact(
            **{**payload, "feature_names": tuple(payload["feature_names"])}
        )
        base = {k: v for k, v in asdict(candidate).items() if k != "model_digest"}
        if (_digest(base) != candidate.model_digest
                or candidate.feature_version != FEATURE_VERSION
                or candidate.feature_names != FEATURE_NAMES
                or candidate.order_authority != ORDER_AUTHORITY):
            raise ValueError("V5_CANDIDATE_ARTIFACT_CORRUPT")
        return candidate


def register_candidate_with_governance(ledger, candidate: CandidateArtifact, *, now_ms: int):
    """Register the exact frozen artifact in the separate lifecycle ledger."""
    from .v5_governance import GovernanceLedger
    if not isinstance(ledger, GovernanceLedger):
        raise ValueError("V5_GOVERNANCE_LEDGER_REQUIRED")
    if not isinstance(candidate, CandidateArtifact):
        raise ValueError("V5_CANDIDATE_ARTIFACT_REQUIRED")
    return ledger.register_candidate(
        candidate.model_id, candidate.model_digest, candidate.training_digest,
        candidate.feature_version, candidate.code_revision, now_ms,
    )


def record_governance_evaluation(ledger, result: OfflineEvaluation, *, now_ms: int):
    """Record evaluation evidence; this does not start paper probation."""
    from .v5_governance import Evaluation, GovernanceLedger
    if not isinstance(ledger, GovernanceLedger) or not isinstance(result, OfflineEvaluation):
        raise ValueError("V5_GOVERNANCE_EVALUATION_INPUT_INVALID")
    evidence = Evaluation(
        model_id=result.model_id, model_digest=result.model_digest,
        dataset_digest=result.dataset_digest, baseline_id=result.baseline_id,
        trades=result.trades, independent_events=result.independent_events,
        net_r=result.net_r, max_drawdown_r=result.max_drawdown_r,
        worst_trade_r=result.worst_trade_r, cost_coverage=result.cost_coverage,
        unseen_data=result.unseen_data,
        leakage_checks_passed=result.leakage_checks_passed,
    )
    return ledger.record_offline_evaluation(evidence, now_ms)


def submit_order(*_args, **_kwargs):
    raise RuntimeError("V5_CANDIDATE_FACTORY_HAS_NO_ORDER_AUTHORITY")
