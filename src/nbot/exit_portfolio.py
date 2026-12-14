"""Portfolio-level, chronological evaluation for offline exit-policy candidates.

The candidate parameters are fixed inputs. This module does not tune them on
training folds, mutate paper state, or authorize runtime behavior.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from math import ceil
from typing import Iterable

from .exit_policy import ExitPolicyParameters
from .exit_replay import ExitReplayTradeEvidence
from .exit_simulator import (
    CandidateComparison,
    ExitSimulationError,
    SimulatedOutcome,
    compare_candidate_to_initial_stop,
)
from .quote_replay import WalkForwardFold, chronological_walk_forward_folds


D0 = Decimal("0")
D1 = Decimal("1")


@dataclass(frozen=True, slots=True)
class PortfolioMetrics:
    trade_count: int
    total_net_pnl_usdt: Decimal
    expectancy_usdt_per_trade: Decimal
    profit_factor: Decimal | None
    win_rate: Decimal
    max_realized_drawdown_usdt: Decimal
    max_realized_drawdown_fraction: Decimal
    fifth_percentile_trade_pnl_usdt: Decimal
    worst_five_percent_average_pnl_usdt: Decimal
    average_holding_seconds: Decimal


@dataclass(frozen=True, slots=True)
class FoldMetrics:
    train_start_ms: int
    train_end_ms: int
    test_start_ms: int
    test_end_ms: int
    test_trade_count: int
    baseline: PortfolioMetrics
    candidate: PortfolioMetrics
    improvement_usdt: Decimal
    improvement_usdt_per_trade: Decimal


@dataclass(frozen=True, slots=True)
class PortfolioEvaluationReport:
    input_trade_count: int
    eligible_trade_count: int
    excluded_trade_count: int
    coverage_fraction: Decimal
    excluded_reasons: dict[str, int]
    all_eligible_baseline: PortfolioMetrics | None
    all_eligible_candidate: PortfolioMetrics | None
    out_of_sample_baseline: PortfolioMetrics | None
    out_of_sample_candidate: PortfolioMetrics | None
    folds: tuple[FoldMetrics, ...]
    positive_fold_fraction: Decimal | None
    mean_fold_improvement_usdt_per_trade: Decimal | None
    bootstrap_improvement_ci95_usdt_per_trade: tuple[Decimal, Decimal] | None
    bootstrap_cluster_count: int
    bootstrap_samples: int
    bootstrap_seed: int


def _metrics(
    items: list[tuple[ExitReplayTradeEvidence, SimulatedOutcome]],
    *,
    starting_equity_usdt: Decimal,
) -> PortfolioMetrics:
    if not items:
        raise ValueError("portfolio metrics require at least one trade")
    outcomes = [outcome for _, outcome in items]
    pnls = sorted(item.net_pnl for item in outcomes)
    total = sum(pnls, D0)
    wins = sum((value for value in pnls if value > 0), D0)
    losses = sum((value for value in pnls if value < 0), D0)
    profit_factor = wins / abs(losses) if losses < 0 else None
    count = len(outcomes)
    tail_index = max(0, int((count - 1) * 0.05))
    tail_count = max(1, ceil(count * 0.05))
    worst_average = sum(pnls[:tail_count], D0) / Decimal(tail_count)

    by_exit_time: dict[int, Decimal] = defaultdict(lambda: D0)
    for _, outcome in items:
        by_exit_time[outcome.exit_time_ms] += outcome.net_pnl
    equity = starting_equity_usdt
    peak = starting_equity_usdt
    maximum_drawdown = D0
    maximum_drawdown_fraction = D0
    for timestamp in sorted(by_exit_time):
        equity += by_exit_time[timestamp]
        peak = max(peak, equity)
        drawdown = peak - equity
        maximum_drawdown = max(maximum_drawdown, drawdown)
        if peak > 0:
            maximum_drawdown_fraction = max(
                maximum_drawdown_fraction, drawdown / peak,
            )

    holding_seconds = [
        Decimal(outcome.exit_time_ms - evidence.opened.entry_time_ms) / Decimal("1000")
        for evidence, outcome in items
    ]
    return PortfolioMetrics(
        trade_count=count,
        total_net_pnl_usdt=total,
        expectancy_usdt_per_trade=total / Decimal(count),
        profit_factor=profit_factor,
        win_rate=Decimal(sum(1 for value in pnls if value > 0)) / Decimal(count),
        max_realized_drawdown_usdt=maximum_drawdown,
        max_realized_drawdown_fraction=maximum_drawdown_fraction,
        fifth_percentile_trade_pnl_usdt=pnls[tail_index],
        worst_five_percent_average_pnl_usdt=worst_average,
        average_holding_seconds=sum(holding_seconds, D0) / Decimal(count),
    )


def _bootstrap_daily_ci(
    items: list[tuple[ExitReplayTradeEvidence, CandidateComparison]],
    *,
    samples: int,
    seed: int,
) -> tuple[tuple[Decimal, Decimal] | None, int]:
    by_day: dict[str, list[Decimal]] = defaultdict(list)
    for evidence, comparison in items:
        day = datetime.fromtimestamp(
            evidence.opened.entry_time_ms / 1000, tz=timezone.utc,
        ).date().isoformat()
        by_day[day].append(comparison.improvement_usdt)
    days = sorted(by_day)
    if len(days) < 2:
        return None, len(days)
    rng = random.Random(seed)
    estimates: list[Decimal] = []
    for _ in range(samples):
        total = D0
        count = 0
        for _ in days:
            selected = rng.choice(days)
            cluster = by_day[selected]
            total += sum(cluster, D0)
            count += len(cluster)
        if count:
            estimates.append(total / Decimal(count))
    estimates.sort()
    lower = estimates[int(0.025 * (len(estimates) - 1))]
    upper = estimates[int(0.975 * (len(estimates) - 1))]
    return (lower, upper), len(days)


def evaluate_exit_policy_portfolio(
    evidence_items: Iterable[ExitReplayTradeEvidence],
    parameters: ExitPolicyParameters,
    *,
    starting_equity_usdt: Decimal,
    maximum_quote_age_ms: int,
    train_observations: int,
    test_observations: int,
    embargo_ms: int,
    bootstrap_samples: int,
    bootstrap_seed: int,
) -> PortfolioEvaluationReport:
    """Compare one fixed candidate to baseline and report chronological OOS metrics.

    Fold sizes count distinct entry-time groups, not individual trades. Trades
    sharing an entry timestamp stay together and cannot leak across train/test.
    The maximum observed holding horizon is purged from the training side.
    """
    if not isinstance(parameters, ExitPolicyParameters):
        raise TypeError("parameters must be explicit ExitPolicyParameters")
    if not isinstance(starting_equity_usdt, Decimal) or not starting_equity_usdt.is_finite() or starting_equity_usdt <= 0:
        raise ValueError("starting_equity_usdt must be a positive finite Decimal")
    if type(maximum_quote_age_ms) is not int or maximum_quote_age_ms <= 0:
        raise ValueError("maximum_quote_age_ms must be a positive integer")
    if (
        type(train_observations) is not int or train_observations <= 0
        or type(test_observations) is not int or test_observations <= 0
        or type(embargo_ms) is not int or embargo_ms < 0
        or type(bootstrap_samples) is not int or bootstrap_samples < 100
        or type(bootstrap_seed) is not int
    ):
        raise ValueError("invalid fold, embargo, or bootstrap configuration")

    source = tuple(evidence_items)
    identifiers = [item.opened.trade_id for item in source]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("trade evidence contains duplicate trade IDs")
    source = tuple(sorted(source, key=lambda item: (item.opened.entry_time_ms, item.opened.trade_id)))

    comparisons: list[tuple[ExitReplayTradeEvidence, CandidateComparison]] = []
    excluded = Counter()
    for item in source:
        try:
            comparison = compare_candidate_to_initial_stop(
                item, parameters, maximum_quote_age_ms=maximum_quote_age_ms,
            )
        except ExitSimulationError as exc:
            excluded[str(exc)] += 1
            continue
        comparisons.append((item, comparison))

    total_count = len(source)
    eligible_count = len(comparisons)
    coverage = Decimal(eligible_count) / Decimal(total_count) if total_count else D0
    if not comparisons:
        return PortfolioEvaluationReport(
            input_trade_count=total_count,
            eligible_trade_count=0,
            excluded_trade_count=sum(excluded.values()),
            coverage_fraction=coverage,
            excluded_reasons=dict(sorted(excluded.items())),
            all_eligible_baseline=None,
            all_eligible_candidate=None,
            out_of_sample_baseline=None,
            out_of_sample_candidate=None,
            folds=(),
            positive_fold_fraction=None,
            mean_fold_improvement_usdt_per_trade=None,
            bootstrap_improvement_ci95_usdt_per_trade=None,
            bootstrap_cluster_count=0,
            bootstrap_samples=bootstrap_samples,
            bootstrap_seed=bootstrap_seed,
        )

    all_baseline = [
        (evidence, comparison.baseline) for evidence, comparison in comparisons
    ]
    all_candidate = [
        (evidence, comparison.candidate) for evidence, comparison in comparisons
    ]
    unique_entry_times = sorted({item.opened.entry_time_ms for item, _ in comparisons})
    max_holding_horizon_ms = max(
        item.closed.exit_time_ms - item.opened.entry_time_ms
        for item, _ in comparisons
    )
    folds_raw: tuple[WalkForwardFold, ...] = chronological_walk_forward_folds(
        unique_entry_times,
        train_observations=train_observations,
        test_observations=test_observations,
        embargo_ms=embargo_ms,
        holding_horizon_ms=max_holding_horizon_ms,
    )

    folds: list[FoldMetrics] = []
    oos: list[tuple[ExitReplayTradeEvidence, CandidateComparison]] = []
    used_oos_ids: set[str] = set()
    for fold in folds_raw:
        test_items = [
            pair for pair in comparisons
            if fold.test_start_ms <= pair[0].opened.entry_time_ms <= fold.test_end_ms
        ]
        if not test_items:
            continue
        for evidence, _ in test_items:
            if evidence.opened.trade_id in used_oos_ids:
                raise ValueError("walk-forward test folds overlap")
            used_oos_ids.add(evidence.opened.trade_id)
        baseline_metrics = _metrics(
            [(evidence, comparison.baseline) for evidence, comparison in test_items],
            starting_equity_usdt=starting_equity_usdt,
        )
        candidate_metrics = _metrics(
            [(evidence, comparison.candidate) for evidence, comparison in test_items],
            starting_equity_usdt=starting_equity_usdt,
        )
        improvement = candidate_metrics.total_net_pnl_usdt - baseline_metrics.total_net_pnl_usdt
        folds.append(FoldMetrics(
            train_start_ms=fold.train_start_ms,
            train_end_ms=fold.train_end_ms,
            test_start_ms=fold.test_start_ms,
            test_end_ms=fold.test_end_ms,
            test_trade_count=len(test_items),
            baseline=baseline_metrics,
            candidate=candidate_metrics,
            improvement_usdt=improvement,
            improvement_usdt_per_trade=improvement / Decimal(len(test_items)),
        ))
        oos.extend(test_items)

    oos_baseline = (
        _metrics(
            [(evidence, comparison.baseline) for evidence, comparison in oos],
            starting_equity_usdt=starting_equity_usdt,
        )
        if oos else None
    )
    oos_candidate = (
        _metrics(
            [(evidence, comparison.candidate) for evidence, comparison in oos],
            starting_equity_usdt=starting_equity_usdt,
        )
        if oos else None
    )
    fold_improvements = [item.improvement_usdt_per_trade for item in folds]
    positive_fold_fraction = (
        Decimal(sum(1 for value in fold_improvements if value > 0)) / Decimal(len(fold_improvements))
        if fold_improvements else None
    )
    mean_fold_improvement = (
        sum(fold_improvements, D0) / Decimal(len(fold_improvements))
        if fold_improvements else None
    )
    ci, cluster_count = _bootstrap_daily_ci(
        oos,
        samples=bootstrap_samples,
        seed=bootstrap_seed,
    ) if oos else (None, 0)

    return PortfolioEvaluationReport(
        input_trade_count=total_count,
        eligible_trade_count=eligible_count,
        excluded_trade_count=sum(excluded.values()),
        coverage_fraction=coverage,
        excluded_reasons=dict(sorted(excluded.items())),
        all_eligible_baseline=_metrics(all_baseline, starting_equity_usdt=starting_equity_usdt),
        all_eligible_candidate=_metrics(all_candidate, starting_equity_usdt=starting_equity_usdt),
        out_of_sample_baseline=oos_baseline,
        out_of_sample_candidate=oos_candidate,
        folds=tuple(folds),
        positive_fold_fraction=positive_fold_fraction,
        mean_fold_improvement_usdt_per_trade=mean_fold_improvement,
        bootstrap_improvement_ci95_usdt_per_trade=ci,
        bootstrap_cluster_count=cluster_count,
        bootstrap_samples=bootstrap_samples,
        bootstrap_seed=bootstrap_seed,
    )
