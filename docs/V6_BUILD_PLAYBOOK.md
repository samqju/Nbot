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

## 4. Canonical record contracts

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

## 5. Data and execution rules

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

## 6. Model science rules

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

## 7. Required milestones and exit gates

### M0 — Design freeze
Exit only when package boundaries, record contracts, configuration, risk policy, test strategy, and scope are documented and reviewed. No runtime implementation before this gate.

### M1 — Observation-to-paper vertical slice
Build the smallest end-to-end path: public market snapshot, completeness report, BTC/market context, independent two-sided decisions, up-to-twenty shortlist, immutable evidence, and a paper trade with conservative costs.

Exit only when deterministic replay, restart recovery, partial-data fail-closed behavior, and both-side execution tests pass.

### M2 — Trustworthy outcomes and dataset
Add complete lifecycle accounting, funding reconciliation, maturity, point-in-time feature reconstruction, exclusion audit, and immutable dataset manifests.

Exit only when replay produces identical dataset digests and every included label has verified lineage and complete after-cost accounting.

### M3 — Candidate generation and independent evaluation
Add a baseline and reproducible candidate training. Evaluate chronologically on unseen data with purging, stress tests, and uncertainty reporting.

Exit only when evaluation is repeatable from frozen inputs and the report can correctly return PASS, FAIL, or WAIT.

### M4 — Forward paper probation
Run frozen candidates prospectively with separate paper books, fixed policies, minimum duration/sample/coverage, and risk gates.

Exit only with a complete prospective report and explicit human review. Passing does not grant live permission.

### M5 — Future authority design
Only after earlier milestones are complete, design the separately isolated live-authority boundary, human approval, expiry, monitoring, suspension, emergency handling, and replacement procedure. No live order transport is part of M0–M4.

## 8. Regression and release discipline

For every change:
1. State the requirement and the failure it prevents.
2. Add or update a focused test.
3. Run the focused test.
4. Run the complete relevant suite.
5. Run the end-to-end acceptance suite for the affected milestone.
6. Inspect the diff for unrelated changes, duplicate logic, dead files, unsafe authority, and scope drift.
7. Record exact commands, commit, test count, pass/fail/skip counts, and unresolved risks.

A failed test must be fixed or explicitly block the milestone. Do not weaken, delete, skip, or rewrite a test merely to obtain a green result. Never report a test as run when it was only inspected.

## 9. Scope and focus control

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

## 10. Definition of done

V6 is not done when it compiles, starts, scans, or produces a model. It is done only when M1–M4 are independently accepted, the complete lifecycle is reproducible and recoverable, all safety invariants hold, and the system can honestly abstain when evidence is insufficient. Future live authority remains a separate explicit decision.
