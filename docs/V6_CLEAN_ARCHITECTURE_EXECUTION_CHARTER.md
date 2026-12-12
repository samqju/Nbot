# NBOT V6 — Vision and Milestone Execution Plan

**Status:** Governing V6 product and delivery document  
**Repository:** `samqju/Nbot`  
**Working branch:** `work/v6-clean-architecture`  
**Purpose:** Define exactly what Nbot must become, what must be built, and when work is complete. This document is the scope authority for implementation.

## 1. Product vision

Build an autonomous research and paper-trading system for Binance USDⓈ-M USDT-margined futures. It observes the eligible market, evaluates opportunities independently on both sides, learns from complete and trustworthy evidence, and develops candidate models through objective testing.

The system must first demonstrate that it can consistently collect reliable evidence, make explainable decisions, simulate trades with realistic costs, and evaluate models without data leakage. Real trading is a separate future capability and remains disabled unless explicitly authorised by the user.

The system is not intended to be a collection of indicators, strategies, dashboards, or disconnected experimental modules. Every component must serve a defined stage of this lifecycle.

## 2. Required end state

Nbot is complete only when the following lifecycle works as one connected system:

1. **Observe the market:** Capture the eligible futures universe and required market data. Record timestamps, source, completeness, and quality. An incomplete scan must be visibly incomplete.
2. **Understand market context:** Classify BTC conditions and the broader market regime (bullish, bearish, sideways, or neutral where appropriate). Calculate only the contextual measures needed by the decision process.
3. **Find opportunities:** Evaluate LONG and SHORT independently using price structure, market structure, chart patterns, liquidity, volatility, and relevant context. Rank by evidence quality.
4. **Select a bounded shortlist:** Select up to 20 unique symbols. Twenty is a hard maximum, not a target or quota. Never duplicate a symbol to fill the shortlist.
5. **Explain every decision:** Persist selected, rejected, and unscorable opportunities, with the evidence and reasons available at decision time. Do not silently discard rejected candidates.
6. **Paper trade:** Simulate qualified opportunities without sending exchange orders. Model bid/ask execution, fees, slippage, funding, risk sizing, stops, exits, and operational failures conservatively.
7. **Preserve trustworthy outcomes:** Store trade lifecycle events and source evidence with durable lineage. Missing, stale, incomplete, or ambiguous evidence must remain unscorable; never replace unknown values with zero.
8. **Build learning datasets:** Reconstruct features using only information available at the original decision time. Require verified, mature, after-cost outcomes for supervised labels. Keep rejected/non-entered opportunities visible in population accounting; they are not losses.
9. **Create candidate models:** Train reproducibly from approved datasets. Freeze each model with its feature schema, source-data digest, training window, code revision, and configuration.
10. **Evaluate independently:** Test candidates on later unseen chronological data, with purge gaps to prevent overlapping outcome leakage. Compare against a simple baseline and report net after-cost performance, drawdown, tail risk, trade count, coverage, regime/side stability, and uncertainty.
11. **Run forward paper probation:** A candidate that passes offline evaluation must prove itself prospectively under the same controlled paper-trading process. Enforce minimum duration, sample size, data quality, and risk limits.
12. **Govern any future live use:** Live capability stays disabled by default. The user must explicitly approve the exact model version, risk policy, scope, and authorisation period. Monitor performance and risk continuously. Deterioration triggers alerting and restriction/suspension. A replacement must repeat evaluation and probation and receive separate explicit approval; never promote automatically.

## 3. Minimal compound architecture

Use one cohesive application with clear internal boundaries. Do not create separate services, databases, frameworks, or abstraction layers unless a demonstrated reliability, security, scaling, or operational requirement makes separation necessary.

| Required responsibility | Single owner | Required result |
|---|---|---|
| Market data and universe | Market observation | Timestamped eligible-universe snapshot and coverage report |
| Context and screening | Decision engine | BTC/market context and two-sided ranked decisions |
| Shortlist | Decision engine | Up to 20 unique symbols, with no forced quota |
| Evidence | Canonical evidence store | Append-only, auditable decision and event lineage |
| Market events | Supervised feed | Fresh paired market events and explicit gap/reconnect handling |
| Paper execution | Virtual-trade engine | Deterministic entries, exits, costs, funding, and recoverable state |
| Learning data | Evidence-to-dataset boundary | Point-in-time features, mature after-cost labels, exclusion audit |
| Model lifecycle | Candidate registry and evaluator | Reproducible artifacts and independent evaluation reports |
| Probation | Paper-probation controller | Prospective performance and risk evidence |
| Authority and health | Governance controller | Explicit approvals, expiry, monitoring, suspension, and rollback |

A responsibility has one canonical owner. Avoid duplicate scanners, feeds, schedulers, ledgers, exporters, registries, or governance state. A module is not justified merely because it is easy to add.

## 4. Non-negotiable correctness and safety rules

- Full-market coverage must be measured and reported. Partial data cannot be described as a complete scan.
- Evaluate both directions independently and preserve the complete decision population.
- The combined active market-data subscription is limited to 20 unique symbols.
- Decision-time features must not contain future information.
- Simulated execution must use conservative, side-correct bid/ask assumptions and account for fees, slippage, and funding where evidence permits.
- Missing or ambiguous evidence is unscorable, not a fabricated value or assumed fill.
- Actual paper trades and hypothetical rejected-opportunity analysis are separate populations.
- Dataset labels require verified source lineage, complete costs/funding/accounting, and maturity.
- Model evaluation must be chronological, independent, and leakage-safe.
- Passing a model gate never grants permission for the next stage.
- No exchange order may be sent during the research milestones.
- Recovery must either restore state deterministically from verified records or fail closed and invalidate unfinished work.
- All decisions and model transitions must be explainable and auditable.

## 5. Milestones and completion criteria

### Milestone 0 — Freeze the design and scope

**Work**
- Define the package boundaries, canonical data contracts, one evidence-store design, configuration model, runtime entry point, and test strategy.
- Map each required behaviour to one owning component.
- Decide the smallest viable end-to-end research cycle.
- List explicit non-goals so optional ideas do not enter implementation by drift.

**Complete when**
- Every required behaviour has one owner and a testable contract.
- Storage and runtime boundaries are documented.
- No duplicate owner or speculative feature remains in the proposed design.
- The first integration-test scenario is specified.

### Milestone 1 — Complete observation-to-paper vertical slice

**Work**
- Capture a complete eligible-universe snapshot and record coverage.
- Evaluate both directions and persist all decisions and context.
- Rank and select no more than 20 unique symbols.
- Start one supervised read-only market feed after recovery and subscription checks.
- Simulate qualified virtual trades with conservative risk and execution assumptions.
- Record costs, funding, exits, gaps, and unscorable reasons.
- Produce one cycle summary with coverage, decisions, trades, outcomes, and exclusions.

**Complete when**
- A single invocation through the actual V6 runtime entry point completes a synthetic end-to-end cycle.
- Integration tests cover observation, screening, persistence, feed events, paper trade, outcome, and summary.
- Restart behaviour is tested: deterministic recovery or explicit fail-closed invalidation.
- No exchange order endpoint is called.
- Full regression passes on the exact commit.

### Milestone 2 — Verified evidence-to-dataset pipeline

**Work**
- Build point-in-time features from the canonical evidence store.
- Verify exact decision, market context, virtual-trade, fee, slippage, funding, accounting, and maturity lineage.
- Preserve rejected and unscorable population counts and exclusion reasons.
- Produce deterministic content-addressed datasets and audit summaries.

**Complete when**
- A reproducible dataset is built from persisted fixtures.
- Tests prove no future-data leakage, correct costs/funding, exact lineage, and complete population accounting.
- No gross-only or immature outcome becomes a training label.
- Full regression passes on the exact commit.

### Milestone 3 — Candidate generation and independent evaluation

**Work**
- Train candidate models only from approved Milestone 2 datasets.
- Separate train, validation, and test chronologically and purge overlapping outcome horizons.
- Compare with a simple fixed baseline.
- Report net after-cost return, drawdown, worst/tail outcomes, sample size, coverage, regime/side performance, stability, and uncertainty.
- Store immutable model and evaluation provenance.

**Complete when**
- A reproducible candidate can be trained and independently evaluated on a distinct later dataset.
- Adversarial tests cover leakage, duplicate data, lineage mismatch, and invalid chronology.
- Evaluation produces explicit pass/fail reasons.
- Passing offline evaluation does not start probation or grant authority.
- Full regression passes on the exact commit.

### Milestone 4 — Forward paper probation

**Work**
- Start probation only for a candidate with a valid independent evaluation pass.
- Run prospectively through the same paper-trading and evidence pipeline.
- Enforce minimum duration, sample size, data quality, cost coverage, drawdown, concentration, and operational limits.
- Implement expiry, failure, suspension, and safe recovery.

**Complete when**
- Integration tests cover successful probation and failure paths.
- Evidence is prospective and independently auditable.
- A probation pass does not authorise live trading.
- Full regression passes on the exact commit.

### Milestone 5 — Human-controlled live authorisation design

**Work**
- Define the exact approval record for model identity, model digest, risk policy, market scope, limits, and expiry.
- Define health monitoring, alerts, restrictions, suspension, rollback, and emergency halt.
- Define replacement qualification: full independent evaluation, forward probation, and separate approval.

**Complete when**
- Governance and fail-safe behaviour are tested without enabling real orders.
- The user has reviewed and explicitly approved a separate live deployment proposal.
- No live activation occurs as part of ordinary development.

## 6. Strict change-control rules — prevent unnecessary features

Before any implementation change, write down:
1. Which numbered requirement or milestone needs it?
2. What observable failure or missing behaviour exists today?
3. Why can the current owning component not be fixed or extended simply?
4. Which single component owns and calls the change?
5. Which integration test will prove it works end to end?
6. What complexity or existing code does it remove or consolidate?

If there is no clear answer, do not make the change.

Additional rules:
- No new strategy family, indicator, dashboard, service, database, queue, framework, or standalone module unless a milestone requirement proves it necessary.
- No speculative optimisation before the end-to-end baseline works.
- No broad refactor during a milestone unless it is required to complete that milestone safely.
- Prefer deleting unnecessary code over adding another layer, but only after proving it is unused and safe to remove.
- Do not repeat unchanged tests without a reason. Run targeted tests for each change and the full regression suite at milestone boundaries.
- Do not weaken, skip, or delete valid tests to make a build pass.
- A file, class, unit test, or document is not a completed feature. The behaviour must be connected to the runtime and integration-tested.

## 7. Required progress report

At every milestone report only:
- **Completed:** observable end-to-end behaviour.
- **Evidence:** exact commit, integration-test result, full regression count and result.
- **Not complete:** concrete remaining acceptance criteria.
- **Next:** one immediate task tied to the next milestone.

Never claim a gate is complete based only on documentation, isolated unit tests, or an earlier commit's CI result.

## 8. Decision log

| Date | Decision | Reason |
|---|---|---|
| 2026-12-12 | V6 is governed by this single vision and milestone plan. | Prevent scope drift and unnecessary feature accumulation. |
| 2026-12-12 | Build one cohesive research system with one owner per responsibility. | Reduce duplication and make the complete lifecycle understandable and testable. |
| 2026-12-12 | Research and paper milestones precede any live-authority design or activation. | Require objective evidence and explicit human control. |

**Execution rule:** Every change must move a stated milestone toward an observable end-to-end result. If it does not, do not build it.
