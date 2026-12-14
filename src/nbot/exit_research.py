"""End-to-end offline evaluation over a verified sequence of V6 ledger records."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import json
import sys
from typing import Iterable

from .domain import RecordEnvelope
from .evidence import EvidenceStore, read_verified_evidence_records
from .exit_policy import ExitPolicyParameters
from .exit_portfolio import PortfolioEvaluationReport, evaluate_exit_policy_portfolio
from .exit_replay_batch import build_trade_replay_evidence_batch


@dataclass(frozen=True, slots=True)
class ExitPolicyResearchRun:
    records_scanned: int
    trade_ids_found: int
    evidence_reconstructed_count: int
    evidence_excluded_reasons: dict[str, int]
    report: PortfolioEvaluationReport


def evaluate_exit_policy_records(
    records: Iterable[RecordEnvelope],
    parameters: ExitPolicyParameters,
    *,
    starting_equity_usdt: Decimal,
    maximum_quote_age_ms: int,
    train_observations: int,
    test_observations: int,
    embargo_ms: int,
    bootstrap_samples: int,
    bootstrap_seed: int,
) -> ExitPolicyResearchRun:
    """Build trade evidence and evaluate one fixed candidate against baseline."""
    ledger = tuple(records)
    batch = build_trade_replay_evidence_batch(ledger)
    report = evaluate_exit_policy_portfolio(
        batch.evidence_items,
        parameters,
        starting_equity_usdt=starting_equity_usdt,
        maximum_quote_age_ms=maximum_quote_age_ms,
        train_observations=train_observations,
        test_observations=test_observations,
        embargo_ms=embargo_ms,
        bootstrap_samples=bootstrap_samples,
        bootstrap_seed=bootstrap_seed,
    )
    reasons = Counter(report.excluded_reasons)
    reasons.update(batch.excluded_reasons)
    total_trades = len(batch.trade_ids)
    eligible_trades = report.eligible_trade_count
    report = replace(
        report,
        input_trade_count=total_trades,
        excluded_trade_count=total_trades - eligible_trades,
        coverage_fraction=(
            Decimal(eligible_trades) / Decimal(total_trades)
            if total_trades else Decimal("0")
        ),
        excluded_reasons=dict(sorted(reasons.items())),
    )
    return ExitPolicyResearchRun(
        records_scanned=len(ledger),
        trade_ids_found=total_trades,
        evidence_reconstructed_count=len(batch.evidence_items),
        evidence_excluded_reasons=batch.excluded_reasons,
        report=report,
    )



class ExitResearchIntegrityError(RuntimeError):
    """The source evidence ledger failed integrity verification."""


def evaluate_exit_policy_store(
    store: EvidenceStore,
    parameters: ExitPolicyParameters,
    *,
    starting_equity_usdt: Decimal,
    maximum_quote_age_ms: int,
    train_observations: int,
    test_observations: int,
    embargo_ms: int,
    bootstrap_samples: int,
    bootstrap_seed: int,
) -> ExitPolicyResearchRun:
    """Verify and read an already-open EvidenceStore, without appending records."""
    integrity = store.verify_integrity()
    if store.safe_hold or not integrity.ok:
        raise ExitResearchIntegrityError(
            integrity.error or "evidence store is on safe hold",
        )
    return evaluate_exit_policy_records(
        store.iter_records(),
        parameters,
        starting_equity_usdt=starting_equity_usdt,
        maximum_quote_age_ms=maximum_quote_age_ms,
        train_observations=train_observations,
        test_observations=test_observations,
        embargo_ms=embargo_ms,
        bootstrap_samples=bootstrap_samples,
        bootstrap_seed=bootstrap_seed,
    )



def evaluate_exit_policy_database(
    database_path: str,
    parameters: ExitPolicyParameters,
    *,
    schema_version: int,
    starting_equity_usdt: Decimal,
    maximum_quote_age_ms: int,
    train_observations: int,
    test_observations: int,
    embargo_ms: int,
    bootstrap_samples: int,
    bootstrap_seed: int,
) -> ExitPolicyResearchRun:
    """Evaluate a database through a read-only connection after full hash-chain verification."""
    records = read_verified_evidence_records(
        database_path, schema_version=schema_version,
    )
    return evaluate_exit_policy_records(
        records,
        parameters,
        starting_equity_usdt=starting_equity_usdt,
        maximum_quote_age_ms=maximum_quote_age_ms,
        train_observations=train_observations,
        test_observations=test_observations,
        embargo_ms=embargo_ms,
        bootstrap_samples=bootstrap_samples,
        bootstrap_seed=bootstrap_seed,
    )



def _json_safe(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def main(argv: list[str] | None = None) -> int:
    """CLI for read-only research against a verified SQLite evidence database."""
    parser = argparse.ArgumentParser(
        description="Compare an explicit offline exit-policy candidate with the initial-stop baseline."
    )
    parser.add_argument("--database", required=True)
    parser.add_argument("--schema-version", type=int, default=1)
    parser.add_argument("--starting-equity-usdt", type=Decimal, required=True)
    parser.add_argument("--maximum-quote-age-ms", type=int, required=True)
    parser.add_argument("--train-observations", type=int, required=True)
    parser.add_argument("--test-observations", type=int, required=True)
    parser.add_argument("--embargo-ms", type=int, required=True)
    parser.add_argument("--bootstrap-samples", type=int, required=True)
    parser.add_argument("--bootstrap-seed", type=int, required=True)
    parser.add_argument("--breakeven-activation-r", type=Decimal, required=True)
    parser.add_argument("--partial-take-profit-r", type=Decimal, required=True)
    parser.add_argument("--partial-close-fraction", type=Decimal, required=True)
    parser.add_argument("--trailing-activation-r", type=Decimal, required=True)
    parser.add_argument("--trailing-distance-r", type=Decimal, required=True)
    parser.add_argument("--max-holding-seconds", type=int, required=True)
    args = parser.parse_args(argv)

    try:
        parameters = ExitPolicyParameters(
            breakeven_activation_r=args.breakeven_activation_r,
            partial_take_profit_r=args.partial_take_profit_r,
            partial_close_fraction=args.partial_close_fraction,
            trailing_activation_r=args.trailing_activation_r,
            trailing_distance_r=args.trailing_distance_r,
            max_holding_seconds=args.max_holding_seconds,
        )
        run = evaluate_exit_policy_database(
            args.database,
            parameters,
            schema_version=args.schema_version,
            starting_equity_usdt=args.starting_equity_usdt,
            maximum_quote_age_ms=args.maximum_quote_age_ms,
            train_observations=args.train_observations,
            test_observations=args.test_observations,
            embargo_ms=args.embargo_ms,
            bootstrap_samples=args.bootstrap_samples,
            bootstrap_seed=args.bootstrap_seed,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"exit research failed safely: {exc}", file=sys.stderr)
        return 2

    output = {
        "candidate_parameters": asdict(parameters),
        "records_scanned": run.records_scanned,
        "trade_ids_found": run.trade_ids_found,
        "evidence_reconstructed_count": run.evidence_reconstructed_count,
        "evidence_excluded_reasons": run.evidence_excluded_reasons,
        "report": asdict(run.report),
        "runtime_changed": False,
        "live_trading_enabled": False,
    }
    print(json.dumps(_json_safe(output), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
