from decimal import Decimal as D

from nbot.config import StorageConfig
from nbot.evidence import EvidenceStore
from nbot.exit_policy import ExitPolicyParameters
from nbot.exit_research import evaluate_exit_policy_store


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
