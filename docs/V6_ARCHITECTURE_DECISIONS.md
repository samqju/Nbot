# NBOT V6 — Architecture Decisions and Build Guardrails

**Status:** Binding decisions for implementation  
**Scope:** Clean V6 working tree only

## Decision 1 — Build from a clean, minimal foundation

Create the runtime as a new, cohesive application. Do not copy an entire existing project tree, preserve obsolete command surfaces, or import unrelated deployment and operational files. Reuse an algorithm only after its behavior, tests, dependencies, and limitations have been inspected and its contract has been rewritten for this application.

## Decision 2 — One application, explicit internal boundaries

Start with one Python application and one canonical SQLite evidence store. Use internal modules with explicit data contracts. Keep market transport, decisions, evidence persistence, paper execution, dataset construction, model research, and governance as separate responsibilities inside the application. Split processes or databases only after a measured operational need.

## Decision 3 — Public observation has no trading authority

The observation layer accepts no exchange credentials and exposes no signed account or order endpoints. Its network allowlist contains only required public market-data endpoints. The research runtime has no live order client.

## Decision 4 — Coverage truth before intelligence

A scan cannot be called complete unless the eligible universe is known and the required data is valid for every included symbol. Every excluded or unavailable symbol has a reason. The selected shortlist is not a proxy for market coverage. Data-quality failure blocks scoring or marks the affected symbol unscorable.

## Decision 5 — Evidence is the central product

The canonical store is append-only for source observations, decisions, paper lifecycle events, and matured outcomes. Corrections are new linked records, not silent rewrites. Stable IDs, schema versions, source digests, and deterministic replay are required. Operational state must be reconstructable from verified records or held safely.

## Decision 6 — Keep actual and hypothetical populations separate

A paper trade is created only when the paper engine accepts a selected decision and records its simulated entry. Rejected opportunities may be studied counterfactually, but their hypothetical outcomes never enter the actual paper account, actual trade count, or actual realized PnL.

## Decision 7 — Execution realism is a prerequisite for learning

Do not train from mid-price-only fills. Use executable bid/ask sides, explicit fees and adverse slippage, and funding events when applicable. A missing quote, unresolved gap, ambiguous path, or incomplete cost is unscorable. Any bar-based approximation must be labeled as such and cannot be represented as exchange-native execution proof.

## Decision 8 — Simple baseline before machine learning

First prove the data and accounting path with deterministic rules and a transparent baseline. Add machine learning only after the dataset contract, maturity, purging, and repeatability tests pass. Complexity must earn its place through a measured improvement on unseen data.

## Decision 9 — No self-approval

Training, model registration, offline evaluation, and paper probation cannot authorize one another. Each stage emits evidence and a review result. Human approval is required for any future authority change. A replacement candidate repeats all gates and requires a new approval.

## Decision 10 — No automatic scope expansion

The maximum active shortlist is twenty unique symbols. It is acceptable to select fewer. No strategy quota, trade quota, model-generation quota, or schedule quota may force low-quality activity.

## Decision 11 — Recovery and failure are designed up front

All state transitions are atomic and replayable. Duplicate events are idempotent. Conflicting immutable records, broken hash chains, missing sequence ranges, or uncertain open-position state trigger a safe hold. Never silently reset or overwrite the evidence store to recover.

## Decision 12 — Tests prove behavior, not profitability

Unit and integration tests prove contracts, determinism, accounting, recovery, and authority boundaries. Historical backtests and paper runs provide empirical evidence, not guarantees. A passing CI workflow is not evidence of positive trading expectancy.

## Frozen configuration and simulation policy

The binding configuration groups, validation rules, units, and effective-configuration digest are specified in the build playbook. The M1 paper baseline is simulation-only: 10,000 USDT virtual equity, at most twenty concurrent positions, maximum 1,000 USDT notional and the lower of 10 USDT or 0.10% of equity in initial-stop risk per position, 1.00% aggregate open initial-stop risk, and gross notional capped at 1.0× virtual equity. No averaging down or martingale sizing is permitted. Side-correct bid/ask execution, adverse slippage, fees, funding treatment, mandatory stops, and fail-closed handling are required. These values do not define or authorize live trading.

## Package and verification contract

The build playbook defines the sole internal owner for each package boundary and the milestone test matrix. M1 starts with only the domain/configuration foundation and contract tests; transport, storage, decision, paper, and later research packages are added in milestone order. No runtime implementation is part of M0. The test strategy proves contracts, determinism, accounting, recovery, and absence of order authority; it does not claim profitability.

## Decision 13 — Controlled reuse from existing branches

Existing branches are reference libraries only. No file, module, feature, strategy, dependency, configuration, workflow, or architecture is copied into V6 merely because it exists or previously worked.

Before any reuse, the proposing change must record all of the following in the V6 progress ledger or a linked source-review note:

1. The exact V6 requirement and milestone that need the capability.
2. The exact source branch, path, and commit being considered.
3. The behavior and ownership of the source component, including its tests, dependencies, runtime assumptions, data contracts, and known limitations.
4. Why a smaller new implementation or an already accepted V6 component is not sufficient.
5. The minimum behavior to retain and every non-required source behavior/file/dependency to exclude.
6. The V6-native contract and focused tests that will prove the adapted implementation.
7. A final decision: ADAPT, REIMPLEMENT, or REJECT, with a short reason.

No source component is admitted until this review is complete. A reused algorithm must be isolated from unrelated source assumptions and implemented against V6 contracts. Do not retain source-specific names, interfaces, configuration, persistence schemas, or dependencies unless a specific V6 requirement independently justifies them and the decision is explicitly approved in the design record. No bulk directory copies or branch merges are permitted as a shortcut.

A review of representative patterns is not a claim that every file in every branch has been audited. Before a specific component is reused, its exact source must be reviewed. Unreviewed material remains excluded by default.

## Decision 14 — Change-control and no-deviation rule

The charter, architecture decisions, build playbook, and progress ledger are the controlling plan. Every implementation task must map to one named requirement, one current milestone, one owning package, and one observable acceptance test. If any mapping is missing, defer the task.

A scope or architecture change requires a written proposal stating the problem, evidence that the current design cannot satisfy the requirement, the smallest proposed change, affected contracts/tests, migration or rollback impact, and explicit user approval before implementation. Do not silently expand scope, skip milestone gates, reorder milestones, or add interesting but unneeded features. At each session start, verify the branch, commit, ledger, and one recorded next action; at session end, record actual changes, test evidence, blockers, and exactly one next action.

## Decision 13 — Structural evidence before model training

The initial 24-hour-change score exists only to prove the observation-to-paper plumbing. It is not the final opportunity scanner and must not define the candidate-model training population. Before model training, capture the required candle and market-structure data before each decision, evaluate the full eligible universe for structure, chart patterns, liquidity, volatility, and BTC/broad regime, and score LONG and SHORT independently. The shortlist remains a maximum of twenty unique symbols, never a quota.

## Initial implementation order

1. Freeze configuration, typed records, ID/time conventions, and error/status vocabulary.
2. Build the canonical store and verify append-only, atomic, replay, and corruption-hold behavior.
3. Build the public market adapter and full-universe completeness report.
4. Build the deterministic two-sided decision cycle and shortlist.
5. Build the conservative paper engine and accounting.
6. Connect the full vertical slice and its failure/restart tests.
7. Only then build mature outcome and dataset construction.
8. Only then add baseline and candidate model research.
9. Only after independent offline acceptance add forward paper probation.
10. Consider future live-authority design only after the preceding stages are complete.

## Required status vocabulary

Use explicit machine-readable statuses rather than ambiguous booleans:

- Data: COMPLETE, PARTIAL, STALE, GAP, INVALID, UNAVAILABLE
- Decision: SELECTED, REJECTED, UNSCORABLE
- Trade path: OPEN, CLOSED, UNRESOLVED, INVALID
- Outcome: IMMATURE, MATURE, EXCLUDED
- Evaluation: PASS, FAIL, WAIT
- Authority: NONE, REVIEW_REQUIRED, APPROVED, EXPIRED, REVOKED, SUSPENDED

## Anti-distraction rule

No task may be started solely because it is interesting, easy, or already exists in a branch. It must map to a stated requirement, a current milestone, an acceptance test, and a clear owner. If it does not, defer it.

## Session handoff rule

The final update of every session must name the current milestone, last verified commit, tests actually executed, blockers, and exactly one next action. At the start of the next session, verify the branch and commit before doing anything else.


## Decision 15 — Frozen M3 candidate and evaluation design

M3 is implemented in `src/nbot/m3.py` and is intentionally one small, deterministic research path rather than a strategy factory.

- Admissible input: the exact manifest-verified `decision-structure-v1` dataset and its `actual-paper-trades-only-v1` population. Every included sample ID and row-lineage digest must match the manifest.
- Research limitation: the M2 dataset contains actual trades selected by the existing scanner. The candidate may rerank or abstain on that selected population only. It cannot learn that rejected opportunities are losses, estimate performance over the entire unselected universe, or introduce new opportunity types.
- Baselines: (1) take every selected paper-trade sample from the existing fixed scanner policy, and (2) take no trades.
- Candidate family: one ridge regression model predicts after-cost net R. Feature allowlist, normalization, regularization, decision threshold (predicted R > 0), and feature schema are frozen and included in the artifact digest. No model search or holdout-driven tuning is allowed.
- Split: latest 20% by decision time is the holdout. Training rows must exit before the holdout boundary less a 24-hour purge. Minimums: 250 total mature rows, 150 purged training rows, 50 holdout rows, 30 candidate holdout trades, 15 per side, and 10 per populated broad-market regime.
- Evaluation: after-cost total/mean R, win rate, max drawdown, worst trade, CVaR 5%, selected-sample coverage, trades per 30 days, MAE/RMSE, side/regime stability, and deterministic five-trade block bootstrap with a 95% interval.
- Stress: apply an additional 5 bps cost shock to entry notional and recompute R. This is a sensitivity scenario layered on already net-of-cost outcomes; it is not presented as measured exchange cost.
- PASS: positive after-cost and stressed mean R; positive bootstrap lower bound; total and mean R better than the fixed baseline; drawdown no worse; minimum sample/coverage and side/regime stability gates met. Otherwise FAIL or WAIT with reason codes.
- Artifacts and reports are immutable, digest-bound, idempotently persisted, and integrity-checked. A PASS does not authorize M4 probation or live trading.

M3 implementation acceptance and empirical candidate qualification are separate. If live-collected mature structural data is insufficient, M3 is software-complete while the empirical candidate status correctly remains WAIT.