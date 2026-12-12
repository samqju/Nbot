from decimal import Decimal

import pytest

from nbot.dataset import DatasetContractError, DatasetManifest, DatasetRow, OutcomeRecord
from nbot.context import Regime
from nbot.domain import OutcomeStatus, Side
from nbot.identity import stable_id


DIGEST = "a" * 64
SOURCE_IDS = ("decision-1", "paper-close-1", "paper-open-1", "snapshot-1")


def mature_outcome(**overrides):
    values = dict(
        outcome_id=OutcomeRecord.identity("trade-1", OutcomeStatus.MATURE, "realized-after-cost-v1", DIGEST),
        trade_id="trade-1",
        decision_id="decision-1",
        status=OutcomeStatus.MATURE,
        observed_at_ms=2000,
        matured_at_ms=1800,
        net_pnl_usdt=Decimal("12.5"),
        net_return_fraction=Decimal("0.0125"),
        net_r_multiple=Decimal("0.5"),
        profitable_after_costs=True,
        source_record_ids=SOURCE_IDS,
        source_digest=DIGEST,
        label_rule_version="realized-after-cost-v1",
        config_digest=DIGEST,
        entry_gross_notional=Decimal("1000"),
        planned_stop_risk=Decimal("25"),
        execution_policy_digest=DIGEST,
    )
    values.update(overrides)
    return OutcomeRecord(**values)


def test_mature_outcome_requires_complete_after_cost_labels_and_lineage():
    outcome = mature_outcome()
    record = outcome.to_record_envelope()
    assert record.record_type == "outcome.matured"
    assert record.payload["net_pnl_usdt"] == "12.5"
    assert record.payload["status"] == "MATURE"


@pytest.mark.parametrize("status,reason", [
    (OutcomeStatus.IMMATURE, "TRADE_STILL_OPEN"),
    (OutcomeStatus.EXCLUDED, "FUNDING_COVERAGE_INCOMPLETE"),
])
def test_non_mature_outcomes_cannot_carry_training_labels(status, reason):
    outcome = OutcomeRecord(
        outcome_id=OutcomeRecord.identity("trade-2", status, "realized-after-cost-v1", DIGEST),
        trade_id="trade-2", decision_id="decision-2", status=status,
        observed_at_ms=2000, matured_at_ms=None,
        net_pnl_usdt=None, net_return_fraction=None, net_r_multiple=None,
        profitable_after_costs=None, source_record_ids=SOURCE_IDS,
        source_digest=DIGEST, label_rule_version="realized-after-cost-v1",
        reason_codes=(reason,),
    )
    assert outcome.to_record_envelope().record_type == (
        "outcome.immature" if status == OutcomeStatus.IMMATURE else "outcome.excluded"
    )


def test_mature_outcome_rejects_inconsistent_binary_label():
    with pytest.raises(DatasetContractError, match="agree with net PnL"):
        mature_outcome(profitable_after_costs=False)


def test_mature_outcome_rejects_maturity_after_build_cutoff():
    with pytest.raises(DatasetContractError, match="after its observation cutoff"):
        mature_outcome(matured_at_ms=2500)


def test_non_mature_outcome_requires_reason_and_no_labels():
    with pytest.raises(DatasetContractError, match="require reason codes"):
        OutcomeRecord(
            outcome_id=OutcomeRecord.identity("trade-3", OutcomeStatus.EXCLUDED, "v1", DIGEST),
            trade_id="trade-3", decision_id="decision-3", status=OutcomeStatus.EXCLUDED,
            observed_at_ms=2000, matured_at_ms=None, net_pnl_usdt=None,
            net_return_fraction=None, net_r_multiple=None, profitable_after_costs=None,
            source_record_ids=SOURCE_IDS, source_digest=DIGEST,
            label_rule_version="v1",
        )


def dataset_row(**overrides):
    values = dict(
        sample_id=stable_id("v6-dataset-row", "outcome-1", "features-v1"),
        outcome_id="outcome-1", trade_id="trade-1", decision_id="decision-1",
        scan_id="scan-1", context_id="context-1", symbol="BTCUSDT",
        side=Side.LONG, decision_time_ms=1000, entry_time_ms=1000,
        exit_time_ms=1800, feature_as_of_ms=1000, feature_schema_id="features-v1",
        features={"btc_regime": "BULLISH", "price_change_24h": Decimal("1.2")},
        net_pnl_usdt=Decimal("12.5"), net_return_fraction=Decimal("0.0125"),
        net_r_multiple=Decimal("0.5"), profitable_after_costs=True,
        source_record_ids=SOURCE_IDS, source_digest=DIGEST,
        schema_version=1, status=OutcomeStatus.MATURE,
        btc_regime=Regime.BULLISH, broad_market_regime=Regime.SIDEWAYS,
        entry_gross_notional=Decimal("1000"), planned_stop_risk=Decimal("25"),
        execution_policy_digest=DIGEST, config_digest=DIGEST,
        row_lineage_digest=DatasetRow.lineage_digest_for(
            stable_id("v6-dataset-row", "outcome-1", "features-v1"),
            "features-v1", 1000, SOURCE_IDS, DIGEST,
            {"btc_regime": "BULLISH", "price_change_24h": Decimal("1.2")},
            {
                "net_pnl_usdt": Decimal("12.5"),
                "net_return_fraction": Decimal("0.0125"),
                "net_r_multiple": Decimal("0.5"),
                "profitable_after_costs": True,
                "entry_gross_notional": Decimal("1000"),
                "planned_stop_risk": Decimal("25"),
                "execution_policy_digest": DIGEST,
                "config_digest": DIGEST,
                "btc_regime": "BULLISH",
                "broad_market_regime": "SIDEWAYS",
            },
        ),
    )
    values.update(overrides)
    return DatasetRow(**values)


def test_dataset_row_separates_point_in_time_features_from_labels():
    row = dataset_row()
    assert row.holding_duration_ms == 800
    assert row.features["price_change_24h"] == Decimal("1.2")
    assert row.canonical_payload()["net_pnl_usdt"] == "12.5"


def test_dataset_row_rejects_features_after_decision_time():
    with pytest.raises(DatasetContractError, match="beyond the decision-time cutoff"):
        dataset_row(feature_as_of_ms=1001)


@pytest.mark.parametrize("leaked", [
    "net_pnl_usdt", "exit_price", "funding_cost", "exit_reason", "holding_duration_ms",
])
def test_dataset_row_rejects_post_decision_label_fields_as_features(leaked):
    with pytest.raises(DatasetContractError, match="cannot be features"):
        dataset_row(features={leaked: Decimal("1")})


def test_dataset_row_rejects_binary_float_feature_values():
    with pytest.raises(DatasetContractError, match="floating-point"):
        dataset_row(features={"unsafe": 1.25})


def test_dataset_row_requires_stable_sample_identity():
    with pytest.raises(DatasetContractError, match="stable outcome/schema identity"):
        dataset_row(sample_id="random-id")


def manifest_values(**overrides):
    values = dict(
        schema_version=1, build_as_of_ms=3000,
        population_definition="actual-paper-trades-only; rejected and unscorable decisions are counted but not labelled",
        feature_schema_id="features-v1", label_rule_version="realized-after-cost-v1",
        maturity_rule_version="closed-funded-trade-v1", code_revision="abc123",
        config_digest=DIGEST, execution_policy_digests=(DIGEST,),
        decision_count=5, selected_decision_count=2, rejected_decision_count=2,
        unscorable_decision_count=1, actual_trade_count=2,
        paper_trade_lifecycle_counts={"OPEN": 0, "CLOSED": 2, "UNRESOLVED": 0, "INVALID": 0},
        mature_trade_count=1,
        immature_trade_count=0, excluded_trade_count=1,
        included_sample_ids=("sample-1",), included_row_digests=(DIGEST,), immature_trade_ids=(),
        excluded_trade_ids=("trade-2",), exclusion_reason_counts={"FUNDING_COVERAGE_INCOMPLETE": 1},
        source_record_ids=SOURCE_IDS, first_decision_time_ms=1000,
        last_decision_time_ms=1500, first_outcome_time_ms=1800,
        last_outcome_time_ms=1800, feature_coverage={"price_change_24h": Decimal("1")},
        source_population_digest=DIGEST,
    )
    values.update(overrides)
    return values


def test_dataset_manifest_builds_deterministic_identity_and_envelope():
    first = DatasetManifest.build(**manifest_values())
    second = DatasetManifest.build(**manifest_values())
    assert first.dataset_id == second.dataset_id
    assert first.content_digest == second.content_digest
    assert first.to_record_envelope().record_type == "dataset.manifest"


def test_dataset_manifest_identity_changes_when_cutoff_or_schema_changes():
    first = DatasetManifest.build(**manifest_values())
    later = DatasetManifest.build(**manifest_values(build_as_of_ms=3001))
    other_schema = DatasetManifest.build(**manifest_values(feature_schema_id="features-v2"))
    assert first.dataset_id != later.dataset_id
    assert first.dataset_id != other_schema.dataset_id


def test_dataset_manifest_rejects_unreconciled_population_counts():
    with pytest.raises(DatasetContractError, match="decision population counts"):
        DatasetManifest.build(**manifest_values(decision_count=6))


def test_dataset_manifest_rejects_mature_count_not_equal_to_rows():
    with pytest.raises(DatasetContractError, match="included sample count"):
        DatasetManifest.build(**manifest_values(
            actual_trade_count=3, mature_trade_count=2,
            paper_trade_lifecycle_counts={"OPEN": 0, "CLOSED": 3, "UNRESOLVED": 0, "INVALID": 0},
        ))


def test_dataset_manifest_rejects_invalid_feature_coverage():
    with pytest.raises(DatasetContractError, match="coverage values"):
        DatasetManifest.build(**manifest_values(feature_coverage={"bad": Decimal("1.1")}))



def test_dataset_row_rejects_trade_execution_metadata_as_features():
    with pytest.raises(DatasetContractError, match="cannot be features"):
        dataset_row(features={"stop_price": Decimal("95")})


def test_dataset_manifest_requires_source_lineage_and_sorted_policy_digests():
    with pytest.raises(DatasetContractError, match="source_record_ids cannot be empty"):
        DatasetManifest.build(**manifest_values(source_record_ids=()))
    with pytest.raises(DatasetContractError, match="sorted and unique"):
        DatasetManifest.build(**manifest_values(execution_policy_digests=("b" * 64, DIGEST)))



def test_outcome_identity_changes_when_source_evidence_changes():
    first = OutcomeRecord.identity("trade-9", OutcomeStatus.MATURE, "label-v1", DIGEST)
    second = OutcomeRecord.identity("trade-9", OutcomeStatus.MATURE, "label-v1", "b" * 64)
    assert first != second
