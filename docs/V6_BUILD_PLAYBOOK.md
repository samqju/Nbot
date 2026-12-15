# NBOT V6 — Build Playbook

**Status:** Frozen implementation guide for the clean build  
**Branch:** `work/v6-clean-architecture`  
**Authority:** This document governs implementation order, scope, and completion evidence.

## 1. Mission

Build one coherent research and paper-trading application for Binance USDⓈ-M USDT perpetual futures. Its purpose is to discover whether repeatable, explainable, after-cost trading opportunities exist. It must be able to conclude that no opportunity is good enough.

The system observes the eligible market, evaluates LONG and SHORT independently, records every decision, simulates qualified trades conservatively, and learns only from verified mature evidence. It does not send exchange orders during the research build.

The system is not complete because modules exist or tests pass. It is complete only when the whole evidence lifecycle works end to end and each stage has independently passed its acceptance gate.

## 2. Product invariants

1. Observe the full eligible USDT perpetual universe on every scheduled scan. Record the exact universe snapshot, exclusions, timestamps, source, and per-symbol coverage.
2. A partial scan is PARTIAL. It must never be reported as complete. Missing, stale, conflicting, or ambiguous data is UNRESOLVED, never zero.
3. Evaluate LONG and SHORT separately. A symbol may have evidence on either side or both.
4. Select zero to twenty unique symbols. Twenty is a hard ceiling, not a target. Never pad the list.
5. Persist selected, rejected, and unscorable decisions with decision-time inputs, evidence, reason codes, and source digests.
6. Distinguish real paper entries from rejected-opportunity counterfactuals. Rejected opportunities are not losses and cannot be counted as actual paper trades.
7. Paper fills must be deterministic and conservative: LONG entry at ask and exit at bid; SHORT entry at bid and exit at ask, plus explicit slippage, fees, and funding when applicable. If executable-side evidence is unavailable, do not invent a fill.
8. A trade outcome is not trainable until its path is complete, costs are accounted for, the outcome horizon has matured, and source lineage verifies.
9. Training data is point-in-time. Every feature must have been available at the original decision time.
10. Candidate evaluation is chronological, purged, unseen, after-cost, and compared with a fixed baseline. Insufficient evidence means WAIT, not PASS.
11. Offline success does not grant paper promotion. Paper probation does not grant live authority.
12. Live capability is absent from the research runtime. Any future live capability is a separate design and implementation with explicit human approval bound to an exact model digest, risk policy, scope, and expiry.
13. Deterioration can trigger warnings, pause, or suspension. It can never automatically authorize a replacement.
14. Recovery must replay verified durable records deterministically or fail closed. Never guess missing state.
15. Keep one canonical owner for each responsibility and one canonical evidence store. Add no service, database, framework, scheduler, or abstraction without a demonstrated need.

## 3. Runtime boundaries

Use one deployable application with internal modules. Do not split into multiple services during the initial build.

| Boundary | Owns | Must not own |
|---|---|---|
| Universe and market data | Exchange metadata, eligible symbols, public REST/WebSocket capture, clocks, freshness, gaps, coverage | Decisions, trades, model authority |
| Context and decision | BTC/broad-market regime, structure features, two-sided opportunity scoring, deterministic ranking, shortlist | Market transport, persistence implementation, fills |
| Evidence store | Immutable scan, decision, event, paper-trade, and outcome records; lineage and recovery verification | Strategy logic, exchange calls |
| Paper engine | Virtual portfolio, sizing, entry/exit state, spread, slippage, fees, funding, stops, risk limits | Exchange order APIs, model training |
| Dataset builder | Point-in-time joins, maturity, exclusions, source verification, frozen dataset digest | Runtime decisions, paper authority |
| Model lab | Reproducible candidate training, artifact manifest, chronological evaluation, baseline comparison | Market transport, paper execution, live authority |
| Probation and governance | Forward paper tests, gate reports, explicit review records, health and suspension state | Self-approval, automatic live authorization |
| Application coordinator | Startup, scheduled cycle, orderly shutdown, health, wiring | Duplicated business rules |

A module may call the contract of another boundary, but it must not duplicate that boundary's state or decision rules.

## 4. Package, configuration, risk and verification contracts

### 4.1 Initial package boundaries

Use one installable Python package named `nbot`. These are internal ownership boundaries, not separate services:

| Package/module | Sole responsibility | Initial implementation scope |
|---|---|---|
| `nbot.config` | Typed configuration and validation | Immutable settings objects; explicit units; reject invalid or unknown values |
| `nbot.domain` | Canonical records, enums, IDs, UTC time, domain errors | Pure contracts; no I/O or exchange dependencies |
| `nbot.market` | Public market data and universe coverage | Public endpoints only; no credentials or order authority |
| `nbot.context` | BTC and broad-market context | Point-in-time context calculations |
| `nbot.decision` | Two-sided evaluation and shortlist | Deterministic LONG/SHORT decisions and ranking |
| `nbot.evidence` | Canonical SQLite persistence and replay | Append-only records, integrity, atomic writes, recovery |
| `nbot.paper` | Virtual positions and execution accounting | Simulated fills, costs, risk limits, lifecycle |
| `nbot.datasets` | Verified outcomes and point-in-time datasets | Maturity, exclusions, immutable manifests |
| `nbot.models` | Baselines, candidate training, evaluation | Reproducible artifacts and independent evaluation |
| `nbot.probation` | Forward paper validation | Frozen candidate and separate paper book |
| `nbot.governance` | Review records and future authority state | No live authority implementation in M0–M4 |
| `nbot.app` | Application composition and lifecycle | Startup, cycle orchestration, shutdown, health |

M1 creates only the minimum foundation modules needed for typed settings, domain contracts, IDs/time, and their tests. Later packages are introduced only when their milestone begins. No package may duplicate another package's ownership.

## 4.2 Configuration contract

Configuration is typed, validated at startup, immutable after validation, and grouped by purpose. Persist the effective configuration digest with every scan, decision, paper trade, dataset, and model artifact that depends on it. Never silently substitute defaults for malformed supplied values.

Required groups and explicit units:

- `market`: exchange/environment identifier, eligible contract type, quote asset, request limits, timeouts, retry/backoff limits, candle intervals, freshness limits, and maximum active stream symbols.
- `scan`: schedule interval, expected universe/data requirements, and coverage thresholds. A threshold failure produces PARTIAL/FAILED, never a complete scan.
- `decision`: maximum shortlist size (hard-clamped to 20), deterministic tie-break policy, minimum data/liquidity eligibility, and versioned scoring policy.
- `paper`: virtual starting equity, allowed symbols, maximum concurrent positions, per-trade risk, portfolio open-risk ceiling, leverage ceiling, fee schedule, slippage assumptions, funding source/fallback, and stop/exit rules.
- `storage`: SQLite path, schema version, transaction timeout, and integrity/recovery policy.
- `research`: dataset cutoffs, label horizon/maturity, chronological split boundaries, purge interval, and baseline/evaluation policy.
- `operations`: logging level, shutdown grace period, and health reporting interval.

All durations must name their unit; all rates must state whether they are fractions or percentages; monetary values use decimal-safe representations. Secrets are not part of research configuration. The observation runtime must reject exchange credentials and must not expose signed account/order endpoints.

## 4.3 Frozen M1 paper-risk baseline (simulation only)

These defaults define a conservative, reproducible research simulation; they are not a recommendation, a live-trading policy, or permission to trade. They remain configurable only through a versioned paper-policy change recorded in evidence:

- Virtual starting equity: 20,000 USDT.
- Maximum concurrent positions: 20 (a hard capacity ceiling, not a target).
- Maximum position notional: 20,000 USDT, subject to the tighter 1.0× gross portfolio exposure cap.
- Starting risk budget per accepted position: 10 USDT, including estimated entry/exit fees and slippage. The sizing engine rejects an entry if it cannot support the full per-position budget; it never scales a trade down to consume a smaller aggregate-risk remainder. Exchange lot rounding may leave planned risk marginally below 10 USDT.
- Portfolio aggregate open initial-stop risk remains capped at 1.00% of current virtual equity (200 USDT at initialization); gross notional remains capped at 1.0× equity. These portfolio ceilings can prevent all 20 slots from being filled.
- Maximum aggregate open initial-stop risk: 1.00% of current virtual equity.
- Maximum gross notional exposure: 1.0× virtual equity; no borrowing or leverage above 1× in the baseline.
- No averaging down, martingale sizing, or adding to a losing position.
- Every position requires a valid stop and executable-side entry evidence before acceptance.
- A fresh execution quote is validated independently from the age of the original decision snapshot. The entry is rejected if adverse movement from the decision-time executable side exceeds 0.25%, or if the original structural stop is no longer valid.
- Slot-capacity skips are immutable `paper.entry.skipped` audit events, never rewritten as REJECTED market decisions or counted as losses.
- If the stop, quote, cost schedule, funding treatment, or portfolio state is missing or ambiguous, reject or mark the opportunity UNRESOLVED/UNSCORABLE; never invent a fill.
- LONG entry/exit use ask/bid; SHORT entry/exit use bid/ask. Apply adverse slippage and fees on each fill. Apply funding only for eligible open-position funding events.
- Position size is the minimum of stop-risk size and remaining gross-exposure capacity. Any rounding is conservative and uses exchange precision metadata.
- No portfolio risk may be increased while state is uncertain, stale, or unreconciled. Recovery uncertainty places the paper engine on safe hold.

The values above are initial simulation controls only. They must be validated by deterministic tests and may be changed only with a documented reason, version increment, and regression evidence. They must never be reused as live settings by implication.

## 4.4 M0/M1 verification strategy

Tests are organized by observable contract, not by implementation convenience:

1. **Domain contract tests:** status vocabulary, required fields, schema versions, stable ID behavior, UTC normalization, decimal-safe boundaries, and invalid-value rejection.
2. **Configuration tests:** valid configuration loads; invalid units/ranges/unknown fields fail closed; effective configuration digest is stable; secrets/order permissions are rejected from research settings.
3. **Market-data tests (M1):** eligible-universe filtering, duplicate/out-of-order/gapped events, stale data, reconnect reconciliation, and exact COMPLETE/PARTIAL/FAILED coverage accounting.
4. **Decision tests (M1):** LONG and SHORT are evaluated independently; zero-to-twenty unique shortlist; deterministic tie-breaking; selected/rejected/unscorable population is fully persisted.
5. **Evidence tests (M1):** append-only behavior, atomic writes, idempotent duplicate handling, integrity verification, deterministic replay, and safe hold on corruption or uncertain state.
6. **Paper tests (M1):** side-correct bid/ask, adverse slippage, fees, funding timing/sign, risk sizing, exposure caps, stop/exit behavior, and ambiguous-path fail-closed handling.
7. **End-to-end regression (M1):** deterministic fixture from public-data snapshot through coverage, context, decisions, evidence, paper lifecycle, restart, and replay; assert identical outputs and no order-capable code path.

For each milestone change, run focused tests, the full relevant suite, and the milestone acceptance suite. Record exact command, commit, counts (passed/failed/skipped), and any environment limitation. Inspection is not a test run. M0 is a document/design gate and does not claim runtime tests; M1 must implement and execute these tests before its gate can pass.

## 5. Canonical record contracts

All timestamps are UTC Unix milliseconds. All prices, quantities, rates, and financial values use decimal-safe representations at persistence and execution boundaries. Floating-point values may be used internally for research calculations only when conversion and rounding rules are explicit.

Every persisted record has a schema version, stable identity, creation time, source identity, and integrity digest where relevant.

### Scan record
- scan_id, decision_time, exchange_time, local_receive_time
- universe_snapshot_id and eligible symbol set
- excluded symbols with exact reason
- expected/received/valid/stale/gapped counts
- per-symbol data status and source timestamps
- overall status: COMPLETE, PARTIAL, or FAILED

### Decision record
- decision_id, scan_id, decision_time, symbol, side
- context/regime snapshot and feature schema
- evidence facts, score components, rank, and policy version
- status: SELECTED, REJECTED, or UNSCORABLE
- stable reason codes and source digest

### Paper-trade record
- trade_id, originating decision_id, policy and model identity
- side, quantity, notional, risk amount, entry and exit evidence
- spread, slippage, fees, funding, realized net result
- stop/target/horizon and every lifecycle transition
- path quality and maturity status

### Outcome record
- originating decision or trade identity
- outcome availability and maturity timestamps
- gross and net results, costs, path quality
- source digest, completeness status, exclusion reason if unusable

### Model manifest
- immutable model identity and artifact digest
- feature schema and ordered feature names
- dataset digest and source population definition
- training interval, cutoff, code revision, configuration digest
- dependency/runtime versions and reproducibility metadata

## 6. Data and execution rules

### Market observation
- Evaluate the full eligible universe using broad public REST snapshots; do not limit universe discovery to a watchlist.
- After ranking, maintain a combined active WebSocket subscription for no more than the current shortlist of twenty unique symbols. Refresh that shortlist deterministically each scan cycle.
- Use public endpoints only. No API keys or signed account endpoints in the observation package.
- Build the eligible universe from exchange metadata and explicitly filter for active USDT-margined perpetual contracts.
- Preserve the raw source snapshot or a content-addressed equivalent.
- Collect completed candles and live quote/trade events with event time and receive time.
- Validate sequence, duplicates, out-of-order events, reconnects, clock skew, and candle finality.
- On reconnect, recover the missing interval from REST and reconcile before marking the symbol healthy.
- Report coverage across the entire eligible universe, not only the selected shortlist.
- Enforce exchange request weights, stream limits, bounded concurrency, retry budgets, and backoff.

### Decision cycle
- Freeze a single decision timestamp and input snapshot before scoring.
- Compute BTC and broad-market context from data available at that timestamp.
- Evaluate each eligible symbol on both sides independently.
- Apply hard data-quality and liquidity eligibility before ranking.
- Use deterministic tie-breaking.
- Store all decisions before publishing the shortlist.
- The shortlist contains at most twenty unique symbols; it may contain fewer or none.

### Paper execution
- Separate decision price, executable quote, modeled fill, and mark price.
- LONG: buy at ask; sell at bid. SHORT: sell at bid; buy back at ask.
- Apply explicit adverse slippage and fee schedules to each fill.
- Apply funding only when the position is open at the relevant funding event, using the correct side and notional basis.
- Define stop, target, time exit, gap handling, and ambiguous same-bar behavior before running experiments.
- Never choose the favorable outcome when stop and target ordering is unknown. Mark the path ambiguous or apply the prespecified conservative rule.
- Position sizing is based on a bounded risk budget and stop distance. Reject trades that violate symbol, portfolio, exposure, or data-quality limits.
- Actual paper fills and hypothetical counterfactual paths have separate identifiers and accounting.

## 7. Model science rules

- Begin with a transparent, fixed baseline before introducing a complex learner.
- Keep candidate generation separate from candidate evaluation.
- Freeze the dataset before fitting. Record its digest and exact cutoff.
- Split chronologically. Purge training samples whose label intervals overlap the evaluation interval; enforce label-maturity and prediction cutoffs.
- Do not repeatedly tune against the final holdout.
- Report net after-cost return, drawdown, tail loss, trade count, opportunity coverage, turnover, side/regime stability, calibration, and uncertainty.
- Include a no-trade baseline and a simple non-ML baseline.
- A model may abstain. Abstention is a valid decision and must be measured.
- A positive historical result is not proof of future profitability.
- Preserve rejected candidates and their evaluation reports; never silently relabel a failed candidate as successful.

## 8. Required milestones and exit gates

### M0 — Design freeze
Exit only when package boundaries, record contracts, configuration, risk policy, test strategy, and scope are documented and reviewed. No runtime implementation before this gate.

### M1 — Observation-to-paper vertical slice
Build the smallest end-to-end path: public market snapshot, completeness report, BTC/market context, independent two-sided decisions, up-to-twenty shortlist, immutable evidence, and a paper trade with conservative costs.

Exit only when deterministic replay, restart recovery, partial-data fail-closed behavior, and both-side execution tests pass.

### M2 — Trustworthy outcomes and dataset
Add complete lifecycle accounting, funding reconciliation, maturity, point-in-time feature reconstruction, exclusion audit, and immutable dataset manifests.

Exit only when replay produces identical dataset digests and every included label has verified lineage and complete after-cost accounting.

### M3 — Candidate generation and independent evaluation
Add a transparent non-ML baseline, a reproducible candidate family, immutable model artifacts, chronological holdout evaluation, purge controls, after-cost and incremental-cost stress, uncertainty, and explicit PASS/FAIL/WAIT reporting.

Exit only when:
- Only a frozen `decision-structure-v1` dataset manifest with a verified `actual-paper-trades-only-v1` population and exact row/lineage digest match is accepted.
- At least 250 mature rows exist; the chronological split reserves the latest 20% as holdout, with at least 150 purged training rows and 50 holdout rows. Training rows whose exit is not earlier than the holdout boundary minus the 24-hour purge are removed.
- One fixed ridge model family is trained with a frozen feature allowlist, training-only normalization, fixed regularization, feature coverage gate, source digest, feature schema, code revision, configuration, policy digest, and training sample identities.
- The model artifact is reproducible from identical inputs. No repeated tuning or feature selection against the holdout is permitted.
- The fixed non-ML baseline (take every selected paper-trade opportunity) and a no-trade baseline are reported alongside candidate results.
- Holdout reporting includes after-cost net R, total R, mean R, win rate, max drawdown, worst trade, CVaR 5%, selected-sample coverage, trades per 30 days, prediction error/calibration, side stability, broad-regime stability, and deterministic block-bootstrap uncertainty.
- Candidate results are tested with an additional 5 bps execution-cost shock applied to entry notional. This is a fixed sensitivity scenario, not a claim about observed market costs.
- PASS requires positive after-cost and stressed mean R, a positive 95% block-bootstrap lower bound, improvement over the fixed baseline in total and mean R, no worse drawdown, minimum side/regime samples, and minimum candidate coverage. Otherwise return FAIL or WAIT with explicit reasons.
- Model and evaluation records persist idempotently in the evidence store and integrity is rechecked.
- The model scope is restricted to reranking/abstaining on opportunities already selected by the current scanner. Rejected opportunities are not mislabeled as losses. PASS does not authorize deployment or paper promotion.

M3 software completion does not require a PASS candidate. If the actual mature dataset is below the stated sufficiency gates, the correct empirical result is WAIT and no candidate artifact is generated.

### M4 — Forward paper probation
Run frozen candidates prospectively with separate paper books, fixed policies, minimum duration/sample/coverage, and risk gates.

Exit only with a complete prospective report and explicit human review. Passing does not grant live permission.

### M5 — Future authority design
Only after earlier milestones are complete, design the separately isolated live-authority boundary, human approval, expiry, monitoring, suspension, emergency handling, and replacement procedure. No live order transport is part of M0–M4.

## 9. Regression and release discipline

For every change:
1. State the requirement and the failure it prevents.
2. Add or update a focused test.
3. Run the focused test.
4. Run the complete relevant suite.
5. Run the end-to-end acceptance suite for the affected milestone.
6. Inspect the diff for unrelated changes, duplicate logic, dead files, unsafe authority, and scope drift.
7. Record exact commands, commit, test count, pass/fail/skip counts, and unresolved risks.

A failed test must be fixed or explicitly block the milestone. Do not weaken, delete, skip, or rewrite a test merely to obtain a green result. Never report a test as run when it was only inspected.

## 10. Source reuse admission and deviation control

### Reuse from existing branches

Existing branches are reference material only; they are not implementation templates. No code, feature, strategy, dependency, configuration, workflow, file, or architecture is copied into V6 simply because it exists elsewhere.

Before adapting any source component, record in the progress ledger or a linked source-review note:

- Exact V6 requirement and current milestone served.
- Exact source branch, file path, and commit SHA.
- Source behavior, owner, tests, dependencies, runtime assumptions, contracts, and limitations reviewed.
- Why implementing the requirement cleanly inside V6 is not preferable.
- Minimum useful behavior retained and all non-required source material explicitly excluded.
- New V6-native contract and focused regression tests.
- Decision and rationale: ADAPT, REIMPLEMENT, or REJECT.

Until that record exists, the default decision is REJECT/DO NOT COPY. Review only the exact component proposed for reuse; a general review of patterns does not count as an audit of every file in every branch. Reuse only the audited behavior. Do not import unrelated scaffolding, merge branches, copy directories, or adopt source-specific naming without a separately documented V6 requirement and explicit approval.

### Preventing plan deviation

The charter, architecture decisions, playbook, and progress ledger are the controlling plan. Each task must identify one V6 requirement, one current milestone, one owning package, and one acceptance test. Otherwise defer it.

A proposed scope or architecture change must document the problem, supporting evidence, smallest viable change, affected contracts/tests, and rollback/migration impact. Obtain explicit user approval before implementing it. Do not silently add features, skip gates, reorder milestones, or work on future-milestone items early. Each session begins by verifying the actual branch/commit and reading the ledger; each session ends by recording exact work, tests, blockers, and one next action.

## 11. Scope and focus control

Every proposed task must answer all four questions:
- Which stated requirement does it implement?
- Which milestone owns it?
- What test proves it works?
- What existing responsibility would become duplicated or unnecessary?

If these cannot be answered, do not implement the task.

Do not add strategy families, indicators, dashboards, deployment automation, multiple databases, distributed services, or optimization projects ahead of the milestone that needs them. Do not tune for profitability using the final evaluation period. Do not copy a complete historical branch or import its runtime wholesale.

At the end of each work session, update the progress ledger with:
- Current milestone and exact exit criteria
- Completed work and commit
- Tests actually run and exact results
- Remaining blockers and risks
- One next task only

The next session starts by reading this playbook and the progress ledger, then checking the actual branch state. Never restart from memory or invent a new roadmap.

## 12. Definition of done

V6 is not done when it compiles, starts, scans, or produces a model. It is done only when M1–M4 are independently accepted, the complete lifecycle is reproducible and recoverable, all safety invariants hold, and the system can honestly abstain when evidence is insufficient. Future live authority remains a separate explicit decision.
