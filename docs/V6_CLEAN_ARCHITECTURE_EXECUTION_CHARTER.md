# NBOT V6 — Clean Architecture Execution Charter

**Status:** Active execution plan  
**Version:** V6 (new, independent architecture)  
**Repository:** `samqju/Nbot`  
**Working branch:** `work/v6-clean-architecture`  
**Base:** `main` at `d497e961e2891c43669d64f2a16d210011d703a4`  
**Purpose:** Build the Nbot described in the user's vision as one coherent system. V6 is not a continuation, compatibility layer, or upgrade path for V3/V4/V5.

## 1. Governing decision

V6 starts from `main` and carries forward **no V3, V4, or V5 runtime architecture by default**. Older implementations are reference material only. A component may be selectively re-used only after its code, dependencies, correctness, fit to the V6 design, and tests have been reviewed and the reuse is simpler and safer than a clean implementation.

There is no requirement to preserve old interfaces, schemas, databases, service layouts, file names, model formats, or operational behaviour. Do not add adapters or compatibility shims merely to keep old versions working.

The old V3/V4/V5 branches and deployed systems are not modified by this charter. This V6 branch is independent. No merge, deployment, production-data change, or live trading activation without separate explicit approval.

## 2. Product vision and non-negotiable behaviour

V6 must:

1. Observe the eligible Binance USD-M USDT futures universe, with explicit completeness and data-quality reporting.
2. Evaluate both LONG and SHORT possibilities using price structure, market structure, chart patterns, liquidity, volatility, BTC context, and broad market regime.
3. Select up to 20 **unique symbols** with the strongest evidence. Twenty is a hard maximum, never a quota. No duplicate pair may consume multiple slots.
4. Preserve the full decision context for selected and rejected opportunities, including why each was selected, rejected, or unscorable.
5. Conduct research through virtual/paper trades only. Record decision, entry, exit, stop, sizing, costs, funding, market conditions, and outcomes with verifiable timestamps and lineage.
6. Build datasets only from point-in-time, mature, verified evidence. Rejected/non-entered opportunities remain visible in population accounting and are never silently labelled as losses.
7. Generate candidate models, evaluate them independently on later unseen chronological data, and compare them with a simple baseline.
8. Require a separate forward paper probation after offline evaluation.
9. Keep live trading disabled by default. No model can obtain live authority automatically.
10. Require explicit human approval for the exact model version and risk policy before any future live activation.
11. Monitor an authorised model continuously. On deterioration or risk breach, alert and restrict/suspend it safely. A replacement must pass the same evaluation and paper probation and receive its own explicit human approval. Never auto-promote.

## 3. V6 compound architecture — one owner per responsibility

Build the smallest cohesive set of components that fulfils the vision. Avoid microservices and parallel pipelines unless a measured operational need requires them.

| Responsibility | Single canonical owner | Required output |
|---|---|---|
| Market data and universe | Market-data/universe service | Timestamped full-universe snapshot and explicit coverage |
| Screening and decisions | One scanner/decision engine | Two-sided ranked decisions; max 20 unique selected symbols; all rejects retained |
| Evidence store | One canonical append-only evidence store | Immutable decision, context, feed, trade, cost, funding and outcome lineage |
| Market event feed | One supervised feed coordinator | Fresh paired quotes/trades, gap/reconnect events, bounded subscriptions |
| Paper trading | One virtual execution engine | Deterministic entries/exits, risk sizing, costs/funding and restart-safe state |
| Dataset builder | One evidence-to-feature/export boundary | Point-in-time features, mature after-cost labels, coverage/exclusion audit |
| Model lifecycle | One candidate registry/trainer/evaluator | Immutable model provenance and independent chronological evaluation |
| Paper probation | One probation controller | Prospective performance and risk evidence |
| Authority and monitoring | One governance/health controller | Human approval records, expiry, alerts, suspension and rollback state |

A logical module boundary does not require a separate process, database, or service. Start as a cohesive application with clear interfaces. Split processes only when justified by reliability, security, scaling, or deployment evidence.

## 4. Data and safety invariants

- Full-universe coverage must be demonstrated, not inferred from a non-empty response. Incomplete cycles are marked incomplete and cannot masquerade as full scans.
- Evaluate LONG and SHORT independently. Preserve all eligible decisions, including rejects and unscorable rows.
- The combined active market-feed subscription budget is at most 20 unique symbols.
- Never use future information in decision-time features. Dataset construction must be point-in-time and deterministic.
- Missing/stale/gapped quotes, uncertain fills, incomplete fees/funding, or immature outcomes are unscorable—not zero cost, zero funding, or a loss.
- Separate actual paper trades from hypothetical rejected-opportunity research. Never combine their populations or claim hypothetical fills were real.
- Use append-only evidence and content digests where they materially support auditability; do not create a separate database for every stage without a concrete isolation requirement.
- Recovery must be deterministic from persisted evidence, or fail closed and invalidate unfinished paths.
- Learning, evaluation, probation, and live authority are distinct permissions. No stage grants the next stage's authority.
- No exchange order endpoint, private API credential, production scheduler, or live execution path is enabled during V6 research gates.

## 5. Execution gates

### Gate 0 — V6 design and repository selection
- Inventory the V6 clean branch and map only the source material needed to implement the architecture.
- Review old code selectively; do not bulk-port V5 modules.
- For every proposed reused component, record its exact source, dependencies, test evidence, changes required, and why reuse is better than replacement.
- Define the minimal package, data contracts, one canonical store, runtime entry point, and test strategy.
- Exclude compatibility layers and legacy services from the V6 design.

**Pass:** A reviewed V6 component map and dependency graph exists; every carried component is justified; no legacy dependency is implicit.

### Gate 1 — Integrated observation-to-paper vertical slice
- Capture a complete eligible universe with explicit coverage.
- Produce two-sided decisions and max-20 unique shortlist.
- Persist selected and rejected decisions with point-in-time context.
- Consume one supervised read-only feed.
- Run at least one complete virtual trade path with conservative execution-cost and funding accounting.
- Persist outcome evidence and produce a cycle audit summary.
- Prove deterministic restart recovery or explicit fail-closed invalidation.

**Pass:** One integration test runs the complete synthetic cycle across the actual V6 entry point and canonical store. No exchange orders are sent.

### Gate 2 — Evidence-to-dataset
- Reconstruct frozen point-in-time features from persisted evidence.
- Require verified after-cost labels, funding, accounting, and maturity.
- Account for the complete decision population and all exclusions.
- Keep rejected opportunities distinct from actual trades.
- Produce deterministic, content-addressed datasets and audit reports.

**Pass:** Reproducible dataset build with lineage, leakage, coverage, and exclusion tests.

### Gate 3 — Candidate generation and independent evaluation
- Train only from Gate 2 datasets.
- Use chronological train/validation/test separation and purge overlapping outcome horizons.
- Compare with a fixed baseline and report net after-cost return, drawdown, tail risk, trade count, regime/side coverage, stability, and uncertainty.
- Freeze model artifact, feature schema, code revision, data digest, and evaluation report.

**Pass:** Reproducible independent evaluation on a distinct later dataset. An offline pass grants no trading permission.

### Gate 4 — Forward paper probation
- Start only after a valid offline pass.
- Enforce minimum duration, sample size, evidence quality, cost coverage, and risk limits.
- Test failure, expiry, suspension, recovery, and rollback.

**Pass:** End-to-end prospective probation is tested. It still grants no live permission.

### Gate 5 — Human-authorised live lifecycle (future, separate approval)
- Require explicit approval of exact model version, scope, risk policy, and authorisation period.
- Keep execution disabled until separate deployment/activation approval.
- Monitor health and performance; suspend on defined deterioration or risk breaches.
- Require every replacement to repeat evaluation and probation and receive explicit approval.

**Pass:** Safety review plus separate explicit approval. Passing code tests is not approval.

## 6. Scope discipline

Before adding a file, answer in the PR description or this charter:
1. Which required behaviour is missing?
2. Why can no existing V6 component fulfil it?
3. Which canonical component owns and calls it?
4. Which integration test proves it?
5. Does it replace or consolidate another component?

If these answers are unclear, do not add the file. Prefer fewer, cohesive modules over a growing collection of standalone components. Do not repeatedly run unchanged tests; test the latest branch head after meaningful changes.

## 7. Explicit exclusions

- No V3/V4/V5 backward compatibility, adapters, or preservation requirements.
- No porting of modules merely because they already exist.
- No duplicate scanner, feed, scheduler, database, replay journal, evidence exporter, candidate registry, or governance lifecycle.
- No V3/V4 service or schema dependencies in the V6 runtime.
- No automatic live authorisation or automatic replacement promotion.
- No merge, deployment, production database migration, secrets access, or real exchange orders without separate approval.

## 8. Progress record

For each gate record: status, exact commit, observable behaviour, integration test command and result, full regression count/result, limitations, and next single task. Distinguish unit-tested, integration-tested, full-regression-tested, and connected-to-runtime. Documentation or isolated unit tests alone do not complete a gate.

## 9. Initial decision log

| Date | Decision | Reason |
|---|---|---|
| 2026-12-12 | Name the new clean execution V6. | User explicitly directed that the new execution be marked V6. |
| 2026-12-12 | Start V6 from `main` on an independent branch. | Prevent accumulated V5 implementation and legacy runtime assumptions from silently becoming V6 architecture. |
| 2026-12-12 | No backward compatibility with V3/V4/V5. | Only the architecture required to fulfil the product vision should be carried. |
| 2026-12-12 | Selectively reuse reviewed components only. | Reuse is justified by correctness and fit, not by age or sunk cost. |
| 2026-12-12 | Keep research-only gates separate from live authority. | Protect capital and require explicit human authorisation. |

**Execution rule:** Build V6 as one coherent system from its product requirements. Treat older versions as optional reference material, never as architectural constraints.
