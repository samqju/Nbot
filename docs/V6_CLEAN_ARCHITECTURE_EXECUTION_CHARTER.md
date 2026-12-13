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

A responsibility has one canonical owner. Avoid duplicate scanners, feeds, schedulers, ledgers, exporters, registries, or governance state.

## 4. Non-negotiable correctness and safety rules

- Full-market coverage must be measured and reported. Partial data cannot be described as a complete scan.
- Evaluate both directions independently and preserve the complete decision population.
- Evaluate the full eligible universe using broad public market snapshots. The combined active WebSocket subscription is limited to the current shortlist of at most 20 unique symbols.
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
- Define the single-app Python package boundaries and one owner per responsibility; define canonical record contracts, typed configuration groups, status vocabulary, stable IDs, UTC time, and error handling.
- Define the public-data-only observation boundary and confirm the research runtime has no credentials, signed account endpoints, or order authority.
- Freeze the simulation-only paper-risk baseline, side-correct fill assumptions, fees, slippage, funding treatment, and fail-closed rules before collecting labels.
- Define contract, configuration, market, decision, evidence, paper, and end-to-end regression acceptance tests.
- Establish the progress ledger and change-control process.

**Exit gate**
- The governing plan, build playbook, and architecture decisions agree.
- No unresolved ambiguity remains about the first vertical slice.
- Every first-slice responsibility has one owner and a testable contract.
- No runtime feature work begins until this gate is reviewed.

### Milestone 1 — Observation-to-paper vertical slice

Build the smallest complete path from public market observation through two-sided decisions and conservative paper execution. Include coverage, evidence, recovery, and regression tests.

**Exit gate**
- The eligible USDⓈ-M USDT perpetual universe, exclusions, timestamps, and COMPLETE/PARTIAL/FAILED coverage are persisted truthfully.
- BTC and broad-market context is point-in-time and quality-gated.
- Every eligible symbol receives pre-decision 1-hour/4-hour structure evidence or an explicit unscorable status. The bounded 15-minute/5-minute deep pool is selected only by non-directional market quality.
- Completed candles, trend/swing/breakout/pattern/volatility/volume/support-resistance features, and source lineage are validated before decisions. Forming, late, stale, invalid, or gapped evidence is not scored.
- LONG and SHORT are evaluated independently; selected, rejected, and unscorable records are persisted; the shortlist contains zero to twenty unique symbols.
- Public stream state, receive-time lineage, gaps, disconnect/reconnect, and REST reconciliation fail safely.
- Paper entries/exits use executable bid/ask sides, explicit fees/slippage/funding, automatically derived protective stops from confirmed 1-hour/4-hour swing levels with an ATR buffer and exchange-tick rounding, precision-aware sizing, risk/exposure limits, durable events, and deterministic restart recovery. If no valid structural stop exists, entry fails closed.
- Automated unit and end-to-end tests pass, and the research runtime contains no credentials, signed account endpoints, or live-order client.

### Milestone 2 — Evidence-to-dataset

Build mature outcome verification, point-in-time features, exclusion audit, immutable dataset manifests, and deterministic rebuilds.

**Exit gate**
- Only actual paper trades with a complete, verified, closed lifecycle and exact after-cost accounting can become MATURE.
- Quote-source records, funding coverage, decision/snapshot/context, structure/candle lineage, configuration, and execution-policy identities are verified.
- OPEN trades remain IMMATURE; unresolved, conflicting, missing, stale, or incomplete evidence is EXCLUDED with stable reason codes.
- REJECTED and UNSCORABLE decisions remain in population counts and never become losing labels; selected decisions without actual paper entries are not fabricated into trades.
- Context and structural feature schemas are explicit. Structural rows require the exact decision-linked structure and candle sources and enforce decision-time cutoffs; labels and audit fields remain outside the feature map.
- Rows and manifests include source identities/digests, population counts, exclusions, schema/rule versions, and deterministic content identities.
- Rebuilding from identical evidence and parameters is idempotent and produces identical rows and manifest digests.
- Automated tests cover maturity, exclusions, after-cost reconciliation, point-in-time leakage, structural lineage, population accounting, integrity failure, and deterministic rebuild.

### Milestone 3 — Candidate generation and evaluation

Do not start candidate training until the full-universe structural scanner and pre-decision feature capture have passed acceptance: price/market structure, chart patterns, liquidity, volatility, BTC/broad regime, and independent LONG/SHORT evidence. The 24-hour-change score is only a pipeline baseline.

M3 accepts only frozen, manifest-verified `decision-structure-v1` rows from the declared actual-paper-trades-only population. It uses a fixed non-ML baseline (take all selected paper trades), a no-trade baseline, and one reproducible ridge candidate family. The latest 20% of rows form a chronological holdout; overlapping or near-boundary training labels are purged by a 24-hour gap. Training-only normalization and fixed hyperparameters prevent holdout tuning.

Report after-cost returns, drawdown, tail loss, trade count, selected-sample coverage, prediction error, side/regime stability, and deterministic block-bootstrap uncertainty. Apply a separate +5 bps incremental execution-cost shock to entry notional as a sensitivity check. PASS requires all predefined performance, uncertainty, coverage, stability, and stress gates. Insufficient sample quality produces WAIT.

The first candidate's scope is limited to reranking or abstaining on opportunities already selected by the scanner. Rejected opportunities are not negative labels. M3 PASS is offline research evidence only and cannot authorize deployment, forward paper promotion, or live trading.

### Milestone 4 — Forward paper probation

Run frozen candidates prospectively under fixed paper rules, separate books, minimum duration/sample/coverage, and risk gates.

### Milestone 5 — Future live-authority design

Only after all research stages pass, design explicit human authorization, expiry, monitoring, suspension, emergency handling, and separately approved replacement. This milestone does not authorize real trading.

## 6. Scope-control rules

- One application first; no distributed architecture without measured need.
- One canonical evidence store.
- No duplicate responsibility or parallel source of truth.
- No strategy or indicator is accepted because it exists or has a successful historical backtest.
- No model is accepted without independent unseen evaluation and forward paper probation.
- No live order capability in research milestones.
- Every change must map to a requirement, milestone, acceptance test, and owner.
- Existing branches are reference material only. Reuse is forbidden until the exact source component passes the documented source-reuse admission review; unreviewed code and files are excluded by default.
- No scope or architecture deviation is allowed without a written evidence-based change proposal and explicit user approval. The progress ledger controls the single next task.
- Remove unused code only after dependency and runtime references are checked.
- Never weaken tests to make a milestone appear complete.

## 7. Progress reporting

Every work session ends with:
- Current milestone and exit criteria.
- Completed work and commit.
- Tests actually executed and exact results.
- Remaining blockers and risks.
- One next task.

The next session begins by checking the actual branch state and reading this plan and the build playbook. Do not restart the roadmap from memory.

## 8. Decision log

- V6 is built as a clean, minimal application, not a wholesale copy of an existing branch.
- Existing code is reference material only until its implementation, tests, dependencies, and limitations are reviewed.
- Research and paper milestones have no exchange order authority.
- Evidence quality and reproducibility take priority over model complexity or trade frequency.
- The maximum shortlist is twenty unique symbols; fewer is always acceptable.
- Profitability is unproven until independent prospective evidence supports it.
