from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from nbot.config import StorageConfig
from nbot.context import Regime
from nbot.evidence import EvidenceStore
from nbot.dataset import DatasetRow
from nbot.domain import EvaluationStatus, OutcomeStatus, Side
from nbot.identity import stable_id
from nbot.m3 import M3Engine, M3Error, M3Policy


CONFIG = "c" * 64
SOURCE = "d" * 64
EXECUTION = "e" * 64
SCHEMA = "decision-structure-v1"


def make_row(index, *, signal=None, side=None, decision_time=None, net_r=None, regime=None, schema=SCHEMA):
    signal = (1 if index % 2 == 0 else -1) if signal is None else signal
    side = side or (Side.LONG if index % 4 in (0, 1) else Side.SHORT)
    regime = regime or tuple(Regime)[index % len(Regime)]
    decision_time = 1_700_000_000_000 + index * 86_400_000 if decision_time is None else decision_time
    net_r = (Decimal("1.5") if signal > 0 else Decimal("-1")) if net_r is None else Decimal(net_r)
    features = {
        "price_change_24h_pct": Decimal(signal),
        "quote_volume_usdt": Decimal(100000 + index * 100),
        "btc_change_percent": Decimal(signal) / Decimal("2"),
        "market_breadth_fraction": Decimal("0.6") if signal > 0 else Decimal("0.4"),
        "decision_spread_bps": Decimal("2") + Decimal(index % 3),
        "decision_book_imbalance": Decimal(signal) / Decimal("10"),
        "decision_quote_age_ms": Decimal("100"),
        "structure_long_score": Decimal("3") if signal > 0 and side == Side.LONG else Decimal("1"),
        "structure_short_score": Decimal("3") if signal > 0 and side == Side.SHORT else Decimal("1"),
        "atr_pct_1h": Decimal("1") + Decimal(index % 5) / Decimal("10"),
        "atr_pct_4h": Decimal("2") + Decimal(index % 7) / Decimal("10"),
        "volume_ratio_1h": Decimal("1.2") + Decimal(index % 4) / Decimal("10"),
        "volume_ratio_4h": Decimal("1.1") + Decimal(index % 3) / Decimal("10"),
        "support_distance_atr_1h": Decimal("1") + Decimal(index % 4),
        "resistance_distance_atr_1h": Decimal("2") + Decimal(index % 3),
        "support_distance_atr_4h": Decimal("1") + Decimal(index % 5),
        "resistance_distance_atr_4h": Decimal("2") + Decimal(index % 6),
        "structure_status": "COMPLETE",
    }
    outcome_id = stable_id("test-outcome", str(index))
    sample_id = stable_id("v6-dataset-row", outcome_id, schema)
    source_ids = (f"source-{index:04d}",)
    net_pnl = net_r * Decimal("10")
    entry_notional = Decimal("100")
    stop_risk = Decimal("10")
    labels = {
        "net_pnl_usdt": net_pnl,
        "net_return_fraction": net_pnl / entry_notional,
        "net_r_multiple": net_r,
        "profitable_after_costs": net_pnl > 0,
        "entry_gross_notional": entry_notional,
        "planned_stop_risk": stop_risk,
        "execution_policy_digest": EXECUTION,
        "config_digest": CONFIG,
        "btc_regime": regime.value,
        "broad_market_regime": regime.value,
    }
    lineage = DatasetRow.lineage_digest_for(
        sample_id, schema, decision_time, source_ids, SOURCE, features, labels
    )
    return DatasetRow(
        sample_id=sample_id, outcome_id=outcome_id, trade_id=f"trade-{index}",
        decision_id=f"decision-{index}", scan_id=f"scan-{index}", context_id=f"context-{index}",
        symbol="BTCUSDT", side=side, decision_time_ms=decision_time,
        entry_time_ms=decision_time + 1000, exit_time_ms=decision_time + 3_600_000,
        feature_as_of_ms=decision_time, feature_schema_id=schema, features=features,
        net_pnl_usdt=net_pnl, net_return_fraction=net_pnl / entry_notional,
        net_r_multiple=net_r, profitable_after_costs=net_pnl > 0,
        source_record_ids=source_ids, source_digest=SOURCE, schema_version=1,
        status=OutcomeStatus.MATURE, btc_regime=regime, broad_market_regime=regime,
        entry_gross_notional=entry_notional, planned_stop_risk=stop_risk,
        execution_policy_digest=EXECUTION, config_digest=CONFIG,
        row_lineage_digest=lineage,
    )


def dataset(rows):
    manifest = SimpleNamespace(
        feature_schema_id=SCHEMA, dataset_id="dataset-test",
        content_digest="a" * 64, code_revision="test-revision", config_digest=CONFIG,
        population_definition="actual-paper-trades-only-v1", mature_trade_count=len(rows),
        included_sample_ids=tuple(sorted(row.sample_id for row in rows)),
        included_row_digests=tuple(next(row.row_lineage_digest for row in rows if row.sample_id == sid)
                                   for sid in sorted(row.sample_id for row in rows)),
    )
    return SimpleNamespace(rows=tuple(rows), manifest=manifest)


def policy(**overrides):
    return M3Policy(
        minimum_total_rows=100, minimum_training_rows=60, minimum_holdout_rows=25, minimum_candidate_rows=10,
        minimum_side_holdout_rows=5, minimum_regime_holdout_rows=4,
        purge_gap_ms=1, bootstrap_samples=120, bootstrap_block_size=3,
        **overrides,
    )


def test_m3_waits_instead_of_training_on_insufficient_samples():
    result = M3Engine(policy()).run(dataset([make_row(i) for i in range(40)]), 1_900_000_000_000)
    assert result.model is None
    assert result.report.status == EvaluationStatus.WAIT
    assert "INSUFFICIENT_MATURE_STRUCTURAL_ROWS" in result.report.reasons


def test_m3_rejects_non_structural_dataset_schema():
    item = dataset([make_row(i) for i in range(120)])
    item.manifest.feature_schema_id = "decision-context-v1"
    with pytest.raises(M3Error, match="structural feature schema"):
        M3Engine(policy()).run(item, 1_900_000_000_000)


def test_m3_generates_reproducible_candidate_and_evaluates_later_holdout():
    rows = [make_row(i) for i in range(160)]
    engine = M3Engine(policy())
    first = engine.run(dataset(rows), 1_900_000_000_000)
    second = engine.run(dataset(rows), 1_900_000_000_000)
    assert first.model is not None, first.report.reasons
    assert first.model.model_id == second.model.model_id
    assert first.model.artifact_digest == second.model.artifact_digest
    assert first.report.report_digest == second.report.report_digest
    assert first.model.training_end_ms < first.report.holdout_start_ms
    assert set(first.model.training_sample_ids).isdisjoint(first.report.holdout_sample_ids)
    assert first.model.runtime_version
    assert first.model.research_scope == "rerank-existing-selected-paper-trades-only"
    assert first.report.population_definition == "actual-paper-trades-only-v1"
    assert first.report.training_row_count >= 60
    assert first.report.holdout_row_count >= 25
    assert first.report.purged_row_count >= 0
    assert first.report.candidate_metrics["trade_count"] >= 10
    assert first.report.candidate_metrics["mean_r"] > 0
    assert first.report.bootstrap_mean_r_lower_95 is not None


def test_m3_purges_training_trades_that_overlap_holdout_boundary():
    rows = [make_row(i) for i in range(160)]
    # Extend a pre-boundary trade beyond the holdout start; it must be purged.
    rows[125] = replace(rows[125], exit_time_ms=rows[130].decision_time_ms + 1000)
    result = M3Engine(policy()).run(dataset(rows), 1_900_000_000_000)
    assert result.report.purged_row_count >= 1
    assert result.model is None or result.model.training_end_ms < result.report.holdout_start_ms


def test_m3_rejects_duplicate_samples_and_post_cutoff_outcomes():
    rows = [make_row(i) for i in range(120)]
    with pytest.raises(M3Error, match="duplicate sample"):
        M3Engine(policy()).run(dataset(rows + [rows[0]]), 1_900_000_000_000)
    with pytest.raises(M3Error, match="beyond the evaluation cutoff"):
        M3Engine(policy()).run(dataset(rows), rows[-1].exit_time_ms - 1)


def test_m3_candidate_prediction_rejects_schema_mismatch():
    result = M3Engine(policy()).run(dataset([make_row(i) for i in range(160)]), 1_900_000_000_000)
    assert result.model is not None, result.report.reasons
    with pytest.raises(M3Error, match="different feature schema"):
        result.model.predict(make_row(999, schema="decision-context-v1"))


def test_m3_evaluation_artifact_records_after_cost_baseline_and_stability():
    result = M3Engine(policy()).run(dataset([make_row(i) for i in range(160)]), 1_900_000_000_000)
    report = result.report
    assert report.baseline_metrics["trade_count"] == report.holdout_row_count
    assert report.candidate_metrics["trade_count"] == report.candidate_trade_count
    assert report.candidate_coverage == Decimal(report.candidate_trade_count) / Decimal(report.holdout_row_count)
    assert report.no_trade_metrics["trade_count"] == 0
    assert report.holdout_duration_ms > 0
    assert report.baseline_trades_per_30d > 0
    assert report.candidate_trades_per_30d > 0
    assert report.candidate_stress_metrics["mean_r"] < report.candidate_metrics["mean_r"]
    assert report.baseline_stress_metrics["mean_r"] < report.baseline_metrics["mean_r"]
    assert report.prediction_metrics["mae_r"] >= 0
    assert set(report.side_metrics) == {"LONG", "SHORT"}
    assert set(report.regime_metrics) == {"BULLISH", "BEARISH", "SIDEWAYS", "NEUTRAL"}
    assert report.status == EvaluationStatus.PASS



def test_m3_persists_candidate_and_evaluation_idempotently(tmp_path):
    rows = [make_row(i) for i in range(160)]
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "m3.sqlite3"))) as store:
        engine = M3Engine(policy(), evidence_store=store)
        first = engine.run(dataset(rows), 1_900_000_000_000)
        second = engine.run(dataset(rows), 1_900_000_000_000)
        assert first.model is not None
        assert first.model.model_id == second.model.model_id
        records = tuple(store.iter_records())
        assert len([item for item in records if item.record_type == "model.candidate"]) == 1
        assert len([item for item in records if item.record_type == "model.evaluation"]) == 1
        assert store.verify_integrity().ok



def test_m3_returns_fail_when_later_holdout_reverses_training_relationship():
    rows = []
    for index in range(160):
        if index >= 128:
            realized = Decimal("-1") if index % 2 == 0 else Decimal("1.5")
            rows.append(make_row(index, net_r=realized))
        else:
            rows.append(make_row(index))
    result = M3Engine(policy()).run(dataset(rows), 1_900_000_000_000)
    assert result.model is not None
    assert result.report.status == EvaluationStatus.FAIL
    assert any("DID_NOT_BEAT_BASELINE" in reason or "NOT_POSITIVE" in reason
               for reason in result.report.reasons)


def test_m3_rejects_manifest_lineage_digest_mismatch():
    rows = [make_row(i) for i in range(120)]
    item = dataset(rows)
    item.manifest.included_row_digests = tuple("f" * 64 for _ in rows)
    with pytest.raises(M3Error, match="lineage digests"):
        M3Engine(policy()).run(item, 1_900_000_000_000)
