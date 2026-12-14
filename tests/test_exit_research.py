from datetime import datetime, timezone
from decimal import Decimal as D
import json

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import EvidenceStore, read_verified_evidence_records
from nbot.exit_policy import ExitPolicyParameters
from nbot.exit_research import evaluate_exit_policy_database, evaluate_exit_policy_store, main


def test_store_runner_verifies_and_reads_without_appending():
    store = EvidenceStore(StorageConfig(sqlite_path=":memory:"))
    try:
        policy = ExitPolicyParameters(
            breakeven_activation_r=D("1"),
            partial_take_profit_r=D("2"),
            partial_close_fraction=D("0.5"),
            trailing_activation_r=D("3"),
            trailing_distance_r=D("1"),
            max_holding_seconds=3600,
        )
        before = tuple(store.iter_records())
        run = evaluate_exit_policy_store(
            store,
            policy,
            starting_equity_usdt=D("10000"),
            maximum_quote_age_ms=30_000,
            train_observations=5,
            test_observations=2,
            embargo_ms=0,
            bootstrap_samples=200,
            bootstrap_seed=23,
        )
        after = tuple(store.iter_records())

        assert run.records_scanned == 0
        assert run.trade_ids_found == 0
        assert run.report.input_trade_count == 0
        assert before == after
        assert not store.safe_hold
    finally:
        store.close()



def test_database_runner_uses_verified_read_only_ledger(tmp_path):
    path = tmp_path / "research.sqlite3"
    record = RecordEnvelope(
        record_id="research-snapshot",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="c" * 64,
    )
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        store.append(record)

    run = evaluate_exit_policy_database(
        str(path),
        ExitPolicyParameters(
            breakeven_activation_r=D("1"),
            partial_take_profit_r=D("2"),
            partial_close_fraction=D("0.5"),
            trailing_activation_r=D("3"),
            trailing_distance_r=D("1"),
            max_holding_seconds=3600,
        ),
        schema_version=1,
        starting_equity_usdt=D("10000"),
        maximum_quote_age_ms=30_000,
        train_observations=5,
        test_observations=2,
        embargo_ms=0,
        bootstrap_samples=200,
        bootstrap_seed=23,
    )

    assert run.records_scanned == 1
    assert run.trade_ids_found == 0
    assert read_verified_evidence_records(path) == (record,)



def test_cli_requires_explicit_candidate_parameters_and_emits_read_only_report(tmp_path, capsys):
    path = tmp_path / "cli-research.sqlite3"
    record = RecordEnvelope(
        record_id="cli-snapshot",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="c" * 64,
    )
    with EvidenceStore(StorageConfig(sqlite_path=str(path))) as store:
        store.append(record)

    result = main([
        "--database", str(path),
        "--starting-equity-usdt", "10000",
        "--maximum-quote-age-ms", "30000",
        "--train-observations", "5",
        "--test-observations", "2",
        "--embargo-ms", "0",
        "--bootstrap-samples", "200",
        "--bootstrap-seed", "23",
        "--breakeven-activation-r", "1",
        "--partial-take-profit-r", "2",
        "--partial-close-fraction", "0.5",
        "--trailing-activation-r", "3",
        "--trailing-distance-r", "1",
        "--max-holding-seconds", "3600",
    ])

    output = json.loads(capsys.readouterr().out)
    assert result == 0
    assert output["records_scanned"] == 1
    assert output["trade_ids_found"] == 0
    assert output["runtime_changed"] is False
    assert output["live_trading_enabled"] is False
