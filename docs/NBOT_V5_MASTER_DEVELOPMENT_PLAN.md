# NBOT V5 — Master Development Plan and Progress Ledger

> **Permanent handover document, updated in the same pull request as every V5 upgrade.**
> This is the single source of truth for scope, implementation status, rejected
> ideas, releases, validation gates, operational handovers, and pending work.
> No assistant chat history is needed to reconstruct the development plan.
>
> Repository: `samqju/Nbot`. Branch: `main`; new work goes through reviewed PRs.
> First PR: [#30](https://github.com/samqju/Nbot/pull/30).
> Last update: **2026-12-09**, paired-exit lab merged as PR #36; milestone progress recorded in PR #37.
>
> **Safety invariant: Research / Paper only. No order authority.**
> No change to Execution role, private Binance credentials or real-money order
> permissions is part of this roadmap. A future user-authorized live-execution
> project requires a separately approved, independently assessed plan.

## How to resume work after a new chat or context window

1. Read **this entire document**, then
   [the V5 accounting contract](V5_CLEAN_SLATE_FOUNDATION.md).
2. Check latest merged `main`, latest open PR, CI status, and recent PR changes.
3. Read **Current status** and **Milestone register** below.
4. Before changing code, identify exactly one target milestone, its contracts,
   tests, dependencies and roll-back procedure.
5. On EVERY PR that changes `nbot/observation/v5_*`,
   `tests/test_v5_*`, `deploy/observation/{run_v5_,v5_}*` or
   `docs/V5_*`, update **this file in the same PR** (a CI gate checks).
6. Change statuses and completion evidence only when truly verified. Never
   call a PR "complete" when its checks are running, or claim deployed code
   based merely on a GitHub merge.
7. Preserve older entries in the Decision log; add new entries, do not rewrite
   the rationale after the fact.
8. If a VPS has not verified a deployment, explicitly label it **not deployed**.
9. No environment may place an actual order without a separately approved
   execution design and explicit user authorization.

## Current status — 2026-12-09

| Item | Status | Evidence / outstanding action |
|---|---|---|
| Legacy V4 main | IN PRODUCTION (Observation only) | `b1a3c4a` installed on Observation VPS; services active at last reported preflight |
| V4 live collector | PRESERVE | 60-symbol configuration, do not interrupt |
| V4 research factory | RUNNING (legacy) | 100 concurrent virtual paths; restarts can make paths unscorable |
| V4 paper contest | RUNNING (legacy) | Gen-1 contest; no Champion; not promoted |
| V4 raw and research DB | PRESERVE | `data/observation/v4` ~26 MiB at last preflight; never overwrite/delete |
| V5 Milestone 1 | MERGED, NOT DEPLOYED | PR #30 merged as `2b6bc33acf31978459cbca105b3ea1979562df30`. 1,428 tests passed on PR head and merged main (run 38250307646) |
| V5 Milestone 2 | PROTOTYPE MERGED / NOT DEPLOYED | PR #32 merge `19eec7f9436f9cd1c3b2acae3dcc008d8d7f574d`; 1,436 tests passed on PR head; metadata/depth and prospective validation remain outstanding |
| V5 market-quality bridge | PROTOTYPE MERGED / NOT DEPLOYED | PR #34 merge `0ad04e711d79c46047fa952cf249f3f429976ada`; 1,441 tests passed on PR head; merged-main full regression succeeded ([run 38259054293](https://github.com/samqju/Nbot/actions/runs/38259054293)) |
| V5 Milestone 3 | PROTOTYPE MERGED / NOT DEPLOYED | PR #36 merge `bece0864648cc3bdce0d24dbf842bbb3ebd6552f`, 1,456 clean PR-head tests, no worker; requires joint WSS feed/checkpoints/funding coverage |
| V5 deployed | NO | Neither new services nor V5 data collection started |
| V5 champion | NONE | First generation must qualify, no baseline exception |
| V5 order authority | NONE | Permanently isolated in the V5 research/paper scope |

Last reported Observation VPS: about 954 MiB RAM total, 444 MiB
available, 1.9 GiB swap available, 90 GiB free disk. Resource numbers are
observations, not future availability guarantees. Do not run another full
100-position WSS factory in parallel indefinitely on a one-GB instance.

### Previous research evidence (legacy V4, not V5 training data)

- Initial 4,124 matured hypotheses: **-0.5224R average NET**,
  **-0.0663R average GROSS**, **0.4561R average modeled costs**, 22.9%
  positive net. 4,119 STOP and 5 HORIZON, where STOP also includes
  profitable trailing exits.
- Expensive low-ATR instruments can incur enormous fees expressed in R:
  PAXG worst -32.244R NET but +26.941R GROSS and 59.185R modeled costs.
  A cost-to-risk filter is worth studying but **not** sufficient: even the
  <=0.15R modeled-cost cohort has -0.195R mean NET and -0.102R mean GROSS.
- All seven setup families negative, matched technical setups historically
  weaker than unmatched in unadjusted aggregate; this does NOT establish
  causality or that every setup is unprofitable across future regimes.
- Both LONG and SHORT averages approximately -0.52R in legacy research.
- Gen-1 research validation -0.5582R / 25.0% positive / 8 validation events;
  Gen-2 -0.7124R / 13.6% / 22 events; Gen-3 -0.5813R / 20.6% / 34.
  Gen-1 was admitted to paper ONLY by a baseline exception; later models
  rejected. Early Gen-1 forward paper: 22 trades, -6.729R cumulative,
  -0.306R average, 18.2% positive. These metrics are snapshots, not live status.
- No guarantee of profitability; V5 must demonstrate new after-cost
  out-of-sample performance. V4 observations inform hypotheses and guardrails
  only. Do not silently pool V4 rows into V5 training sets.

## Design principles and non-negotiable invariants

1. **Entry quality before volume.** Each completed observation cycle scans the
   entire eligible USDT perpetual universe and selects at most 20 unique new
   symbol/side opportunities; 20 is a hard ceiling, never a quota. Open virtual
   positions continue to be tracked independently until resolution. Do not fill
   vacancies with invented "model only" trades. Separately marked, bounded
   exploratory samples may observe rejected ideas to learn about false positives/negatives.
2. **Causality.** Features computed using only market evidence captured at
   or before decision time, complete and provably point-in-time 5-minute
   events. Never train on future features, leaked labels or overlapping
   train/validation outcome horizons.
3. **Independent labeling.** Model learns from gross/net returns and
   structurally defined entry/exit policies. Retain measured losing examples.
   Rejected candidates must be recorded with reason and sampling eligibility.
4. **Truthful fills/costs.** LONG enters at ask / exits at bid; SHORT enters
   at bid / exits at ask. Charge fees on actual entry and exit notionals.
   Do not double-count spread or slippage. Funding is event-specific,
   direction-signed; unproven funding coverage marks scoring unavailable.
5. **Initial -1R stop.** Initial stop-loss price is frozen and risk amount
   defined at entry for every exit-policy experiment. Prices may overshoot
   stops and all-in net loss may exceed -1R.
6. **Paired exit studies.** Same entry receives independently tracked
   policies on one continuously proven WSS/aggTrade path, each scored after
   costs, with clear accounting for fees, funding and any missing evidence.
7. **No hidden hindsight.** Any threshold developed by inspecting current
   legacy results must be evaluated as a new hypothesis on *fresh, prospective*
   data, alongside a comparable baseline.
8. **No-trade is valid.** A ranking score is not itself a profitability
   forecast. Abstention requires validated expected-value/calibration logic
   on held-out chronological data.
9. **Immutable evidence.** Freeze selection reason, symbol, direction, event,
   causal feature digest, initial risk, entry quote, alternative policies,
   policy version, trade path quality, and settlement evidence.
10. **Fail closed.** WSS gaps, stale/ambiguous snapshots, mismatched symbol,
    missing funding coverage, restart path loss or decision-ID collision must
    never be converted to a fictitious result. No deleting/restarting state
    to manufacture better training counts.
11. **No automatic promotions.** Candidate generations must pass research
    qualification and separate forward paper testing. No first-generation
    research exception. Champion requires explicit review.
12. **No live orders.** V5 research and V5 paper components do not expose
    usable order APIs and never inherit execution secrets. Preserve role
    separation: Observation VPS vs Execution VPS.
13. **Small host first.** Streaming O(active hypotheses) replay state,
    bounded WSS shards, disk budgets, RAM/CPU ceilings, no huge in-memory
    dataframe on the one-GB Observation VPS.
14. **Reproducibility.** Every new policy version, trained artifact and
    decision carries stable IDs/digests; repeatable tests and independent
    audit queries, with full diagnostic errors and clean successful CI dots.

## Current branch work — PR #51 (not merged or deployed)

The isolated branch `work/v5-governance-lifecycle` adds an independent
governance ledger and whole-universe scan planner. PR #51 is still a draft.
The scanner planner is pure: it does not fetch exchange data or prove scan
coverage. The following capture increment is also in that PR:

- [x] Add a public, credential-free full exchange inventory capture using
      Binance USD-M exchangeInfo, 24-hour ticker, book ticker and premium index.
- [x] Retain every exchange contract row, including non-eligible contracts and
      explicit exclusion reasons; do not apply the V3 top-N universe truncation.
- [x] Keep eligible symbols with missing/invalid market context in the inventory
      and mark them incomplete. A scan is not complete if any eligible symbol
      lacks required snapshot context.
- [x] Add a dedicated append-only V5 SQLite universe ledger with per-contract
      records, source payload digests, idempotent exact retries and immutable
      update/delete guards.
- [x] Add fixture tests for completeness, exclusions, data gaps, duplicate
      contracts, timestamp alignment, ledger immutability and no order authority.
- [x] Add a bounded, shared-rate-limiter closed-candle acquisition adapter:
      request the 49 completed 5-minute bars needed by the frozen V5 selector
      for every eligible symbol; persist explicit per-symbol success/failure.
- [x] Add an append-only V5 experience ledger for candle batches, per-symbol
      coverage, individual candle rows and directional decisions.
- [x] Generate one LONG and one SHORT decision record for every eligible
      symbol. Incomplete candle histories are UNscorable; complete histories
      are evaluated by the existing frozen selector. Missing instrument rules
      and depth remain explicit rejection reasons, so no incomplete candidate
      can qualify. The decision builder can accept verified per-symbol
      instrument/depth evidence when a full-universe source is implemented.
- [x] Add an explicit one-cycle orchestrator that persists the universe
      snapshot, candle batch and decision batch in sequence. It is opt-in and
      does not schedule itself or connect to the deployed collector.
- [x] Bind decision IDs to the universe and candle evidence digests; exact
      retries are idempotent and changed evidence creates a distinct batch.
- [x] Capture instrument rules once for every eligible symbol from one
      point-in-time exchangeInfo payload; retain per-symbol missing/invalid
      rule reasons instead of silently dropping contracts.
- [x] Add a bounded fresh-depth capture for a configurable shortlist (hard cap
      20 per cycle), with explicit CAPTURED / FAILED / NOT_REQUESTED coverage.
      This avoids exhausting the shared Binance request-weight budget and
      prevents stale whole-market depth bursts from being treated as valid.
      Depth remains a second-stage quality check, not a whole-market scan input.
- [x] Persist quality batches and every symbol's rule/depth coverage in a
      separate append-only V5 ledger with exact-retry idempotency and immutable
      update/delete guards.
- [x] Add a versioned deterministic preliminary screen over every eligible
      symbol and both directions. It uses closed-candle BTC regime, the frozen
      setup families, relative volume, spread, 24h liquidity and modeled costs.
      It uses an explainable lexicographic priority tuple, not an uncalibrated
      weighted score or profitability claim; no candidate is forced into slots.
- [x] Record all considered, rejected and unscorable symbol/side rows plus the
      maximum-20 unique-symbol shortlist in a separate append-only ledger.
- [x] Add a fresh-depth follow-up that consumes the preliminary shortlist and
      reuses the already captured instrument rules instead of refetching them.
- [x] Refresh bid/ask, 24h quote volume and funding for each shortlisted
      symbol after screening, then capture that symbol's depth immediately.
      Each source has its own timestamp/digest; pre-screen or pre-context depth
      is rejected and every requested symbol retains explicit success/failure.
- [x] Connect the full opt-in sequence: universe -> candles -> full-universe
      instrument rules -> preliminary screen -> per-symbol market refresh/depth
      -> final LONG/SHORT decisions. Non-shortlisted and failed-refresh symbols
      remain explicit rejected records; incomplete candles remain unscorable.
      Only the direction that won the one-side-per-symbol shortlist can qualify.
      Refreshed context/depth is persisted in append-only V5 ledgers.
- [x] Add qualified-decision virtual-entry admission requiring a fresh
      externally supplied quote/trade anchor, instrument rules, explicit
      virtual risk budget, side-correct bid/ask and quantity-step sizing.
- [x] Persist immutable virtual-entry evidence bound to the experience decision,
      instrument rules, quote/trade anchor, market-refresh digest and admission
      policy. A symbol cannot hold duplicate active virtual entries.
- [x] Connect admitted entries to the existing three-policy paired exit lab;
      ingest caller-supplied chronological quote/trade ticks and require a
      typed funding-coverage proof before scoring. Missing coverage is
      UNSCORABLE, never zero funding.
- [x] Persist all three exit-policy outcomes atomically. On restart, any
      uncheckpointed entry is marked UNSCORABLE rather than silently resumed
      from incomplete in-memory state.
- [ ] Integrate the actual joint WSS quote/aggTrade feed and durable replay
      checkpoints so open virtual positions can continue safely across restarts.
      The current bridge consumes externally supplied events and is not a feed.
- [ ] Connect funding event/range records to a verified funding-coverage proof
      source; current typed proof is a fail-closed contract, not a collector bridge.
- [ ] Add scheduling, retry/recovery, operational health and measured Binance
      request-weight tests before any unattended capture.
- [x] Run the complete repository regression suite on earlier PR head: **1,470 tests passed** ([GitHub Actions run 48338638634](https://github.com/samqju/Nbot/actions/runs/48338638634)).
- [x] Full repository regression including integrated shortlist refresh,
      immediate depth capture, final decision linkage and append-only refresh
      persistence: **1,498 tests passed** on PR head
      `51c3739bf579f02bd0359ff4a4655b19f02d9e27`
      ([GitHub Actions run 48350557838](https://github.com/samqju/Nbot/actions/runs/48350557838)).
- [ ] Full regression including the new virtual-entry bridge, immutable entry
      ledger, atomic paired outcomes and restart fail-closed tests is running
      on the latest PR head; do not claim it passed until complete.

This is an **opt-in research capture and virtual-replay prototype**, not yet
an unattended experience-collection system. It consumes externally supplied
quote/trade events and funding proofs; the real WSS adapter, durable replay
checkpoints, verified funding bridge, scheduler and operational recovery remain
outstanding. It does not change the deployed collector or any V3/V4 database.

## Milestone register — start to finish

Status words: `PLANNED`, `IN PROGRESS`, `PR OPEN`,
`MERGED`, `DEPLOYED`, `VERIFIED`, `BLOCKED`. These are
not interchangeable.

### Milestone 0 — Legacy investigation and safety baseline

**Status: VERIFIED (analysis only, 2026-10-12).**

- [x] Identify V4 candidate selector behavior: recognized setups and count
      priority, 100/100 virtual hypothesis refill, LONG/SHORT independent.
- [x] Review first three generations and initial forward-paper report.
- [x] Audit research R gross/net, cost buckets, exit types, symbols, families.
- [x] Confirm V4 collector and three main services reported active.
- [x] Confirm GitHub main release and V4 databases not erased.
- [ ] Independently reconcile worst low-ATR observations against the exact
      raw candle, mark price, quote timestamp and min tick-size requirements.
- **Gate to progress:** do not assume old V4 metrics are a V5 backtest.

### Milestone 1 — Isolated V5 foundation, accounting and durable roadmap

**Status: MERGED — PR [#30](https://github.com/samqju/Nbot/pull/30), merge SHA `2b6bc33acf31978459cbca105b3ea1979562df30`.**
**Code not yet deployed to Observation VPS.**

- [x] New namespaced V5 research-only source module.
- [x] V5 database path restricted to dedicated V5 folder;
      import and construction cause no database writes.
- [x] New immutable decision and multiple exit-outcome records;
      exact retry idempotent; mismatched ID payload rejected.
- [x] Versioned fee: 0.05% open, 0.05% close; initial modeled slippage
      0.01% each side; price inputs include spread; no double charge.
- [x] Signed, symbol-checked, chronological funding settlements requiring
      explicit evidence that funding coverage is complete; boundary
      ambiguities fail closed.
- [x] Freeze initial -1R price stop for accounting, retain quantities,
      entry/exit prices/times, gross/net/cost/funding R and settlement records.
- [x] Order-authority stub raises; no exchange operations.
- [x] Tests for fee-vs-R, LONG/SHORT, funding signs, ambiguous
      boundaries, immutable ledger and path isolation.
- [x] Quiet unittest runner: clean progress on passing tests; reproduce
      captured stdout/stderr only when suite fails.
- [x] CI gate requires this roadmap to change with every V5-related PR.
- [x] Write this extensive operational/development handover.
- [x] Latest PR-head full CI was **green**: [1,428 tests, OK](https://github.com/samqju/Nbot/actions/runs/38249999802).
- [x] Merge PR #30; merge SHA above. No independent human peer review claimed.
- [x] Merged-main full CI [run 38250307646](https://github.com/samqju/Nbot/actions/runs/38250307646) is green (1,428 tests).
- [ ] Plan safe VPS code-only pull at an appropriate time; NO restart.
- **Acceptance:** green CI, immutable ledger tests, fee/funding tests,
  no order authority, V4 untouched. Merely merging does not deploy.

### Milestone 2 — Explainable qualified entry and separate exploration

**Status: PROTOTYPE MERGED — [#32](https://github.com/samqju/Nbot/pull/32), merge SHA `19eec7f9436f9cd1c3b2acae3dcc008d8d7f574d`; [#34](https://github.com/samqju/Nbot/pull/34) market-quality bridge merge SHA `0ad04e711d79c46047fa952cf249f3f429976ada`. NOT DEPLOYED.**

Verified PR-head CI: [1,436 tests, OK](https://github.com/samqju/Nbot/actions/runs/38256910103). This does **not** close Milestone 2: point-in-time instrument metadata/depth and prospective validation are still pending. Merge-main CI must separately pass.

- [x] Implement prototype strict directional entry families, independently of V4; exact setup thresholds frozen for future evaluation.
- [x] Build pure candidate evaluation and abstaining capacity planner (no model or order authority).
- [x] Add read-only SQLite event/history adapter with causal provenance checks.
- [x] Reject invalid/stale symbol metadata; instrument metadata source remains future work.
- [x] Add deterministic bounded exploration with no qualification of near misses.
- [x] Create deterministic tests for positive/negative sides, bad data, abstention, economics and active capacity.
- [x] Formalize initial **experimental** entry families: continuation/pullback in trend,
      level-breakout/retest, bounded mean-reversion/rejection.
      Avoid selecting solely by count of overlapping indicators.
- [ ] Define market prerequisites: complete observed 5m event, causal
      4h history, valid bid<ask, stable symbol metadata and permissible
      tick sizes, minimum volume/depth, spread/funding quality.
- [x] Define directional entry triggers that use no future candles.
      LONG and SHORT get separate rationale, not automatic mirrored entry.
- [ ] Define regime classification from closed candles (trend,
      range, volatility/dispersion and market-relative context), with
      explicit `UNKNOWN` class and no retrospective regime labels.
- [x] Candidate lifecycle model: `SCANNED`, `QUALIFIED`,
      `REJECTED` with reason, `EXPLORATORY`, `SELECTED`.
- [x] Implement **abstention**: no qualifying candidates => open none.
      100 is a cap, not an obligated target. Preserve same-symbol/side
      exclusivity within qualified research.
- [x] Explore separately and transparently with deterministic reproducible
      sampling and capped concurrent experiments; log sampling probability
      to understand selection bias.
- [ ] Test candidates for repeated signals, BTC/macro correlation, unfair
      symbol concentration and inadvertent setup leakage.
- [x] Backward-compatible read-only candle/snapshot access to existing collector.
      Never mutate the collector's raw evidence.
- [x] Version decision explanation/feature digest and candidate universe.
- [x] Implement **opt-in credential-free public market-quality capture** for Binance exchangeInfo and depth with time-bounded parser; no collector mutation. PR #34 merged; [1,441 passing tests](https://github.com/samqju/Nbot/actions/runs/38258716067).
- [ ] Persist independently proven provenance and capture exchange metadata contemporaneously with future V5 decision timestamps before considering Milestone 2 fully live-ready.
- [x] Reject candidates without timely, matching and sufficiently deep **prospective** order-book snapshot; use a separately quoted $100 hypothetical probe, not a claimed live fill. (PR #34)
- [ ] Develop and validate market correlation/exposure caps, stronger full-depth book checks, and independent end-to-end causal snapshot capture.
- [ ] Independently evaluate thresholds and selection bias on fresh, unseen V5 observations.
- **Acceptance:** deterministic fixture-based examples and negative cases,
  no raw data writes, no magic slot refill, complete reject reasons.

### Milestone 3 — Path-complete paired exit-policy lab

**Status: PROTOTYPE MERGED — [#36](https://github.com/samqju/Nbot/pull/36), merge SHA `bece0864648cc3bdce0d24dbf842bbb3ebd6552f`. NOT DEPLOYED.**

Verified PR-head [CI run 38264782962](https://github.com/samqju/Nbot/actions/runs/38264782962): **1,456 tests passed, clean dots/OK**. Merged-main [CI run 38265101835](https://github.com/samqju/Nbot/actions/runs/38265101835) also passed the full regression suite. This milestone is **not fully complete**: WSS quote-only stop evidence, durable checkpointing, funding-coverage verification and real-time forward study are not delivered.

- [x] Implement research-only three-armed incremental tick state on a single shared entry and future market path.
- [x] Require anchored consecutive aggregate IDs, monotonic timestamps, fresh executable quotes, closing horizon witness; errors make all three arms unscorable.
- [x] Account independently for per-arm exit prices and signed funding through shared V5 accounting contract.
- [x] Keep constant-memory per hypothesis and capacity 100; bound the pending persistence cache at 100 completed sets, rejecting overflow without discarding active state; append immutable three-arm outcomes with shared SHA-256 digest.
- [ ] Integrate real joint WSS quote/trade event bridge (including quote-only stop crossings between aggTrade ticks), restart checkpoint and funding coverage proof before any live V5 feed.

- [x] Retain starting stop at -1R for **all** policy arms (prototype).
- [x] Arm A: initial -1R stop, +2R target, fixed horizon (experimental).
- [x] Arm B: initial -1R stop, no target/trailing, fixed horizon.
- [x] Arm C: existing whole-R trailing, initial -1R stop, fixed horizon.
- [x] Use same entry, same quantity and same chronological verified
      trade feed for every arm; no path reconstruction from early
      stopped trade only.
- [ ] Parameterized horizons only from prespecified experimental grid,
      not tuned against the holdout.
- [x] Side-consistent fills at bid/ask; stop crosses on tick; handle
      gap/jump, simultaneous triggers and exchange timestamp ambiguity.
- [x] Each arm has its own outcome, exit timestamp/reason, max favorable
      and adverse excursion, initial risk, fees, slippage and funding.
- [x] Interface: disconnected WSS, unproven trade ID sequence or restart interrupt
      produce UNSCORABLE for affected arms.
- [ ] Design WAL-safe restart/checkpoint for evidence integrity; do not
      invent missed trade paths. Capacity for 100 entries with 3 exit arms.
- [ ] Add real-host memory/CPU pressure tests, durable pending-result queues and bounded WSS behavior. (Unit stream-memory and capacity tests in PR #36.)
- **Acceptance:** deterministic, paired comparisons on identical future
  market events and strict evidence-integrity tests.

### Milestone 4 — Funding coverage bridge, risk economics and data audit

**Status: PLANNED; base pure accounting contract exists in PR #30.**

- [ ] Map collector's `funding_events` and `funding_sync_ranges`
      to entry/exit time windows with symbol-specific completeness.
- [ ] Verify settlement rate, event timestamp and mark price provenance.
      Missing actual funding evidence is not zero funding.
- [ ] Clarify equality at entry/exit funding boundaries with event-order
      documentation and conservative fail-closed policy.
- [ ] Cross-check price levels and minimum tick size/quantity filters.
- [ ] Enforce prospective economic eligibility such as cost-to-risk ceiling,
      with thresholds selected before forward test (0.15R and 0.30R are
      examples, NOT approved optimal thresholds).
- [ ] Record rejected candidates and reasons and compare high- vs
      low-cost cohorts prospectively.
- [ ] Exclude all unscorable/gapped paths from scored target labels and
      separately report selection/evidence attrition.
- **Acceptance:** complete end-to-end reconciliation with independently
  computed fees and funding on deterministic multi-event cases.

### Milestone 5 — Entry learner, severity-sensitive objectives and abstention

**Status: PLANNED.**

- [ ] Candidate features: frozen causal price, trend, volume,
      spread, volatility, risk/cost and market-regime context.
- [ ] Label direction+setup outcomes after costs in actual R, preserving
      severe loss scale (do not collapse -0.6R and -32R into equivalent
      undifferentiated "bad" categories).
- [ ] Compare simple transparent baselines with regularized models;
      start with interpretable gate plus LightGBM only if data justifies it.
- [ ] Correct for setup overlap, multiple correlated simultaneous trades,
      outcome-driven selection, class imbalance and symbol dominance.
- [ ] Use group-by-market-event weighting and cluster sensitivity rather
      than assuming every hypothesis is independent.
- [ ] Train conditional forward policy for **select or abstain**; rank
      score cannot be treated as a probability or expected return without
      separate calibration.
- [ ] Define training cadence by sufficient independent market periods and
      complete outcomes, not a hard "always train after 1,000" rule.
- [ ] Log complete training dataset hashes, purges, feature sets, model
      hyperparameters, validation snapshots and random seeds.
- **Acceptance:** stable offline/repeated validation, no leakage, no
  optimistic in-sample profitability used to qualify.

### Milestone 6 — Learned exit-policy selection and robust validation

**Status: PLANNED.**

- [ ] Train a selector for one of the *tested* fixed policy arms.
- [ ] Distinguish entry quality from exit-policy quality; compare arm
      distribution and tail loss, not just mean R.
- [ ] Chronological, nested or walk-forward splits with four-hour
      (or chosen horizon) purging/embargo and proof labels matured
      before subsequent validation entries.
- [ ] Hold out entire calendar days and regimes; test for stale-quote
      and market-wide correlated-drawdown risk.
- [ ] Include fee/slippage stress (+ cost, delayed fill, wide spread)
      and adversarial sparse funding scenarios.
- [ ] Pre-register admission gate: positive **after-cost** mean
      and minimum positive-rate/coverage, enough validation events/days,
      no catastrophic tail, no reliance on one symbol or one time block.
      Final exact numerical thresholds to be approved before evaluation.
- [ ] A candidate that fails any research gate is RESEARCH_REJECTED,
      including Generation 1; no fallback BASELINE_READY bypass.
- **Acceptance:** truly out-of-sample testing and frozen generated artifacts;
  train/validation leakage and future availability tests.

### Milestone 7 — Forward-only paper examinations and Champion governance

**Status: PLANNED.**

- [ ] Paper executor remains observation-only and cannot submit orders.
- [ ] Freeze model artifact and all policy versions at paper start; rank
      and conditional exit policy run as actually available in real time.
- [ ] Paper decision may abstain; count opportunity windows and qualified
      selections separately from completed trades.
- [ ] Strict chronological independent paper data; enforce at least
      multiple UTC days/regimes, enough LONG and SHORT trades where relevant,
      profitable mean after costs, drawdown and severe-loss limits.
- [ ] Compare paired champion/challenger on same frozen opportunities and
      identical accounting.
- [ ] Interrupted/restarted WSS paths UNSCORABLE; never impute wins.
- [ ] Champion promotion **manual explicit approval** after full report;
      no automatic promotion and no implicit Execution authority.
- [ ] Review evidence against the pre-registered paper promotion criteria.
- **Acceptance:** paper-run ledger, reviewer-facing gates and complete tests.

### Milestone 8 — Operations, Telegram visibility and safety hardening

**Status: PLANNED.**

- [ ] Commands/status for V5 research candidates, rejection reasons,
      experiment counts, selected entry/exit policy, after-cost metrics,
      champion eligibility, data gaps and funding-coverage quality.
- [ ] Display V4 and V5 independently to avoid mixing incompatible
      versions; distinguish deployed SHA from GitHub HEAD.
- [ ] Service unit/cgroup resource limits for one-GB host, idempotent
      boot behavior, file ownership, file locks, full error reporting.
- [ ] No command should arm live orders; `/champion` requires explicit
      V5 review-gate configuration before enabling V5 status.
- [ ] Quiet success-test output; full failed-test traces and captured logs.
- [ ] Operational doctors, restart safety, cold start/mid-cycle faults,
      SQLite WAL consistency, WSS reconnect/evidence gaps.
- **Acceptance:** repeatable disaster recovery and monitored dry run.

### Milestone 9 — Safe Cutover, forward collection and controlled operation

**Status: PLANNED; do NOT initiate before previous gates.**

- [ ] Verify backup plan and stable GitHub release with green CI.
- [ ] Perform consistent **SQLite online backups** of V4 DBs including
      WAL content, never raw `cp` of busy database alone. Hash manifests.
- [ ] Inspect service state, active positions, WSS capture continuity,
      DB sizes, permissions, locks and free RAM/disk before cutover.
- [ ] Choose an explicit cutover window with user approval; stop/disable
      legacy V4 Research/Paper/Training only when prepared to lose any
      in-memory unscored paths; log unscorable outcomes, not fictitious trades.
- [ ] **Do not stop the existing market collector**; preserve raw
      point-in-time market truth and collector configuration.
- [ ] Install new V5 services with explicit role identity and unique
      paths, restart policies, startup cursor, resource limits, logs.
- [ ] Verify first 5m cycle, qualified/rejected reporting, simultaneous
      three-policy paths, funding event coverage and clean shutdown.
- [ ] Compare baseline V4 performance only as a historical benchmark;
      no reuse of V4 outcomes as V5 training without a new explicit
      decision and leakage analysis.
- [ ] Run prospective paper long enough to meet pre-registered evidence
      gates; retain a no-champion state if performance remains negative.
- [ ] Record actual deployed SHA, systemd unit hashes and backup locations.
- **Acceptance:** observed V5 evidence health, no Execution activation,
  no code/service/data ambiguity, no loss of raw collector coverage.

### Milestone 10 — Independent decision on any future Execution project

**Status: OUT OF SCOPE for V5.**

- V5 research success does not imply automatic real-money permission.
- Any future operational live-trading design requires explicit user
  authorization, venue-specific controls, independent safety verification
  and a separate architecture/PR/gate sequence. No assumptions today.

## Verification and release requirements for every milestone PR

Each PR must include all applicable items:

- [ ] Roadmap update with actual status, changed/unchanged components,
      new tests, dangers, pending dependencies and decision-log entry.
- [ ] Immutable/versioned behavior; do not silently rewrite old outcomes.
- [ ] Tests for normal flow, negative/invalid/future/missing evidence,
      no orders, restart or duplicate identity, and economic corner cases.
- [ ] Full CI green on **latest PR head**; merged-main CI also green.
- [ ] Positive evidence that V4 was not modified inadvertently.
- [ ] No deployed-worker restart unless approved at cutover.
- [ ] Explicit deployment status, release SHA and rollback plan.
- [ ] Changelog note for any changed fees, funding, eligibility or exits.
- [ ] At next completed stage update this table; do not tick future gates.

The pull-request workflow includes a `check_v5_roadmap.py` gate. It
compares PR base and head and refuses V5 code/test changes without an
accompanying edit to this document. The dedicated quiet test runner captures
all test stdout/stderr, including subprocess prints and FD writes, while
preserving actual unittest dot progress, error tracebacks and captured
diagnostics if tests fail. **No masking errors to achieve cosmetic silence.**

## Decision log (append-only)

| Date | Decision | Why / implication |
|---|---|---|
| 2026-10-12 | V5 is clean-slate, separate from V4 | Legacy candidate/exit economics poor; keep old data as evidence, not V5 training |
| 2026-10-12 | Retain LIVE observation collector | Working 60-symbol point-in-time collection; avoid WSS interruption |
| 2026-10-12 | 100 research entries is a cap, not a quota | Strong directional entry qualification and valid no-trade outcome |
| 2026-10-12 | Start every exit arm at -1R | Freeze risk economics; allow exit arm testing and eventual learning |
| 2026-10-12 | 0.05% fee per side | User corrected 0.10% mistaken rate; 1bp/slippage side only an assumption |
| 2026-10-12 | Fund from actual settlement evidence | Both direction and settlement chronology matter; no fabricated zero |
| 2026-10-12 | No first-generation baseline qualification exception | Gen-1 V4 paper had already failed research economics |
| 2026-10-12 | Keep V5 development changes in PRs and roadmap updated alongside each | Preserve continuity beyond chat context window |
| 2026-10-12 | Successful CI shows clean dots only; failure shows full logs | Test prints/noisy subprocess output should not create false impression; no hiding faults |
| 2026-10-12 | PR #30 adds foundation, accounting, roadmap and CI infrastructure | Open pending final head CI; V4 and VPS untouched |
| 2026-10-12 | Quiet runner must add repository root to sys.path | Direct invocation otherwise fails collection imports; corrected and green at 1,428 tests |
| 2026-10-12 | PR #30 merged V5 milestone 1 foundation | Merge `2b6bc33`; safe, no VPS update, no V5 service running; document completion in PR #31 |
| 2026-10-12 | Begin PR #32 V5 qualified-entry prototype | Clear directional setup, abstention, cost/liquidity gates and sampled near misses; no raw DB writes, no service installation, no claim of profitable thresholds |
| 2026-10-12 | Merge PR #32 selector prototype | Merge `19eec7f`, 1,436 green PR-head tests; separate verified metadata/depth gate and prospective evaluation required before any V5 runtime |
| 2026-10-12 | Record PR #32 merge in PR #33 | Handover document updated after milestone code change; V5 remains not deployed |
| 2026-10-12 | Start PR #34 point-in-time market quality bridge | Public exchangeInfo PRICE_FILTER/LOT_SIZE/MIN_NOTIONAL, depth freshness, order-book sweep, fail-closed missing/stale evidence; not deployed, thresholds unproven |
| 2026-10-12 | Merge PR #34 quality bridge; record in PR #35 | Merge `0ad04e7`; clean 1,441-test CI at PR head, merged-main 38259054293 verified green; deployment and historical depth inference prohibited |
| 2026-10-12 | Start PR #36 paired exit research lab | Same full 4h continuous path for three arms, no fake horizon fill, prospective funding proof contract, immutable outcome ledger; NO VPS changes |
| 2026-10-12 | Merge PR #36 paired-exit prototype; record status in PR #37 | Merge `bece0864`, 1,456 green clean tests on PR head; quote-only crossings, actual WSS integration, funding proofs and state continuity remain; no V5 deployment |

## Handover checklist for a fresh ChatGPT session

- PR #30 is merged at `2b6bc33`. Check its merge-main CI and whether V5
  code was deployed on Observation VPS; last verified VPS still at `b1a3c4a`.
- Confirm current services before suggesting any restart. A prior two-restart
  incident caused WSS path losses and 792 unresolved V4 outcomes.
- PR #32 prototype merged at `19eec7f`. PR #34 public quality prototype merged at `0ad04e7` (main CI must be separately verified). The opt-in functions are **not** running: capture persistence, matched real-time event/metadata/depth provenance, portfolio correlation caps and prospective validation remain before V5 activation.
- PR #36 experimental paired-exit prototype merged at `bece0864`. Next: integrate a **joint WSS quote+aggTrade causal feed**, including quote-only price crossings, durably preserve evidence through restarts, verify funding coverage and test on new data; do not activate current pure replay prototype.
- Identify next milestone by reading statuses, not by extrapolating chat.
- Never claim V5 is collecting or learning until services are actually
  installed, started and observed.
- Treat both RESEARCH and PAPER as no-order-authority, even if a Champion exists.
- If a PR changed a V5 contract, update this document **in the same PR**.


## PR #51 addendum — 2026-12-10: durable replay and WSS adapter (not CI-verified)

The draft branch now adds:
- [x] Append-only, hash-chained per-decision replay journal for tick and feed-gap events, immutable rows, exact retry handling, source digests and contiguous aggregate-trade IDs.
- [x] Bind first replay event to the entry's original aggregate-trade anchor; reject gaps, altered payloads, changed retries and post-gap ticks.
- [x] Optional virtual-engine recovery: rebuild the paired three-exit state by replaying verified events. Without an explicitly supplied/initialized journal, preserve the existing fail-closed unscorable restart behaviour.
- [x] Read-only Binance USD-M combined WSS adapter for bookTicker + aggTrade, limited to 20 symbols, fresh quote/trade pairing, SHA-256 source evidence, explicit stale/missing-quote and disconnect gaps, and bounded reconnect delay.
- [x] Explicit async feed-to-engine bridge; it starts only when a caller invokes it. No scheduler, private API or order authority.
- [ ] Latest-head full CI and independent code review. The prior 1,508-test run applies only to commit `58c4eddd5276891004e230e699e18cc0d080624f`; no status checks are currently reported for the newer replay/WSS commits.
- [ ] Live exchange connection smoke test in a controlled read-only environment, reconnect/aggregate-ID continuity tests, resource tests and operational handover.
- [ ] Funding settlement collector and coverage verification remain separate outstanding work.

This addendum is not evidence of a running feed or deployed V5 service. The adapter and journal remain opt-in prototypes; no VPS or legacy V3/V4 component was changed.

| Date | Decision | Why / implication |
|---|---|---|
| 2026-12-10 | Persist V5 virtual replay events before in-memory processing; recover only from a verified event chain | A restart can reconstruct the exact observed path without inventing missed events; sequence or feed gaps remain unscorable. |
| 2026-12-10 | Use a read-only combined Binance USD-M bookTicker/aggTrade stream, bounded to the current shortlist cap | Pair actual trades with a fresh preceding quote; explicit disconnects and quote gaps invalidate affected paths. |


## PR #51 addendum — funding capture integration

- [x] Read-only capture through the existing credential-free Binance USD-M public funding-history client.
- [x] Exact per-trade funding interval query with the public server clock checked before and after capture.
- [x] Preserve all returned symbol-matching settlement records; reject missing mark prices, duplicate timestamps, invalid events, API errors, and windows that have not closed.
- [x] Persist capture proof and settlement events in a separate append-only V5 SQLite ledger with digest-bound idempotency and immutable rows.
- [x] Add an explicit virtual-trade operation that persists funding capture before finalizing the three exit-policy outcomes. Incomplete capture remains UNSCORABLE.
- [ ] Latest-head full regression and code review; latest changes are not yet CI-verified.
- [ ] Controlled read-only live endpoint smoke test, funding pagination test against realistic API responses, and operational scheduling/recovery.
- [ ] Candidate generation/evaluation, forward paper probation, live approval/monitoring lifecycle remain outstanding.

The public history endpoint is treated as a successful source response, not as a cryptographic attestation. A successful empty response is recorded as zero returned settlement events for that interval; no events are fabricated. No scheduler, deployment, private endpoint, or order authority is added.


## PR #51 addendum — governance state-machine hardening

- [x] Offline evaluation must bind to the registered candidate digest and a distinct unseen dataset digest.
- [x] Paper probation requires the exact offline-pass event for that candidate.
- [x] Paper results require the matching candidate digest and a valid period beginning after probation starts and ending before result recording.
- [x] Live authorisation requires the exact paper-pass event, matching model digest, explicit confirmation, scope, risk-policy digest and expiry.
- [x] Live health events require an active, unexpired authorisation for the same model digest; WARNING is visible, HEALTHY clears warning, SUSPENDED revokes authority.
- [x] Governance event payload digests are verified on read; event timestamps must strictly increase; non-finite metrics are rejected.
- [ ] Latest-head full regression and adversarial transition tests are pending.
- [ ] Candidate generation/training, model artefact verification, leakage-safe dataset construction, forward paper execution, operational risk monitoring and live integration remain outstanding.

This is governance-ledger hardening only. It does not train a model, approve live trading, or grant any order authority.


Additional governance rule: once a candidate version is SUSPENDED, that same candidate ID cannot be reauthorised. A replacement or revised model must use a new candidate identity and repeat offline evaluation, forward paper probation and explicit approval.


## V5 candidate factory progress — 2026-12-10

- Added `nbot/observation/v5_candidate_factory.py`: frozen feature/label dataset contract, content-addressed datasets, deterministic LightGBM candidate training, exact model/training provenance, isolated immutable candidate registry, chronological unseen evaluation with a four-hour purge boundary, top-one-per-event candidate selection, and comparison against an explicitly supplied frozen baseline.
- Added explicit governance bridge functions to register the exact candidate digest and record offline evaluation evidence. These calls do not start paper probation or grant live permission.
- Added focused tests in `tests/test_v5_candidate_factory.py`.
- This is the model factory core only. The evidence-to-feature exporter that reconstructs training rows from V5's persisted candles, decisions, virtual entries, replay journals and confirmed funding is still required before real V5 experience can train a model. Rejected/non-entered decisions must not be silently labelled as losses or dropped from coverage reporting.
- Candidate training/evaluation has not yet passed full regression on this commit. No candidate has been generated from live collected V5 experience; no paper contest, scheduler, deployment or live trading is enabled.


## PR #51 addendum — evidence export audit — 2026-12-10

- [x] Add read-only decision-to-entry-to-outcome coverage audit with digest and cross-ledger lineage checks.
- [x] Persist an append-only per-decision link to the exact shortlist-refresh record or original universe-snapshot record; qualified decisions require a refresh link.
- [x] Preserve every experience decision in the manifest; rejected opportunities remain `COUNTERFACTUAL_PENDING`, and missing/invalid outcomes are never converted to losses.
- [x] Add selected-exit-policy filtering; source ledgers remain untouched.
- [ ] Add an explicit per-decision reference to the exact market-refresh context used for shortlisted decisions; candle rows already persist taker-buy volumes and scored accounting already contains exit timestamps.
- [x] Persist an immutable per-decision funding-capture digest and proof link; exporter verifies the funding ledger capture payload, proof equality, shared outcome digest and coverage window.
- [ ] Add counterfactual shadow replay for rejected/non-entered opportunities before claiming broad-universe unbiased training coverage.
- [x] Add focused tests for evidence coverage, digest rejection and market-context linkage.
- [x] Complete latest-head full regression and fix any failures (1,535 tests passed on commit `5e841d3`).
- [x] Add focused tests for counterfactual future-candle coverage and append-only persistence.

The audit deliberately emits zero training examples until all required features, outcome maturity and funding lineage can be verified. This is a fail-closed coverage milestone, not a completed production exporter or a model-training dataset.


## Counterfactual replay — first milestone

- [x] Add full-universe matured 4-hour future-candle capture, anchored strictly after an explicit common decision-time boundary.
- [x] Preserve complete/incomplete coverage for every decision-batch symbol in a separate append-only ledger.
- [x] Validate exact 48-bar horizon, candle identity/timestamps, clock agreement, and horizon maturity.
- [x] Add first conservative gross-only shadow path simulator: first future candle open, fixed 2R target, explicit stop/target ambiguity, and full decision manifest. It emits no training examples and is not a fill/cost/funding simulator.
- [ ] Bind shadow outcomes to the exact entry market context, selected exit policy, funding capture proof and maturity timestamp.
- [ ] Integrate coverage manifest so rejected/non-entered opportunities are retained and only fully proven outcomes can reach candidate datasets.

This first milestone captures future market evidence only. It is not a counterfactual outcome engine and creates no training labels.


The first simulator is intentionally gross-only and remains blocked from training. Exact persisted decision-context binding, marketable bid/ask execution evidence, cost/funding proof, durable outcome ledger and exporter integration remain required before this milestone can be considered complete.


## PR #51 addendum — durable counterfactual outcome lineage — 2026-12-10

- [x] Add a separate append-only SQLite ledger for counterfactual simulation batches and one outcome row per decision.
- [x] Require the exact decision batch and future-candle batch to exist in their source ledgers before outcome persistence.
- [x] Verify persisted decision payload digests and require a valid immutable decision-to-context link for every decision.
- [x] Verify exact shortlist-refresh source records and all persisted future-candle coverage/candle rows.
- [x] Bind every outcome to its decision digest, context-link digest, decision-batch digest and future-candle-batch digest.
- [x] Add immutable update/delete triggers, exact-retry idempotency, row/batch digest verification on reads, and focused tests.
- [ ] Extend the exporter to read the new counterfactual manifest while preserving all decision statuses and never treating no-entry/rejected rows as losses.
- [ ] Add independently verified marketable bid/ask execution costs, funding proof and outcome maturity before any net-R training label can be emitted.

The new ledger stores the current simulator's gross-only reference-price results. It does not convert them into fills, after-cost outcomes or training labels. It remains research-only and has no order authority.


## PR #51 addendum — counterfactual manifest integration — 2026-12-10

- [x] Add optional read-only counterfactual outcome-ledger input to the evidence export audit.
- [x] Verify outcome-batch digests, per-row digests, source decision-batch identity, decision digest and exact point-in-time context-link digest.
- [x] Extend each export coverage row with counterfactual batch/candle/outcome digests, status and reason while preserving the actual virtual-trade evidence fields.
- [x] Keep rejected `NOT_SELECTED_NO_ENTRY` records visible as `COUNTERFACTUAL_PENDING`, explicitly not losses.
- [x] Block gross-only counterfactual paths from training pending verified costs, funding and maturity evidence; training examples remain empty.
- [ ] Build a conservative, separately labelled counterfactual entry/exit policy for rejected and non-entered decisions; validate fill/cost/funding evidence and label maturity before any training export.

This integration audits and exposes the counterfactual evidence population; it does not claim unbiased counterfactual labels or enable model training from these gross-only paths.


## PR #51 addendum — uniform all-decision counterfactual plan builder — 2026-12-10

- [x] Add a separate versioned policy that plans the same hypothetical first-future-open entry for qualified and rejected directional decisions.
- [x] Derive a one-ATR stop from the last completed decision-time close using the selector's 14-period true-range calculation; set a fixed 2R target.
- [x] Require verified decision-candle and future-candle batch lineage; emit one PLANNED/NO_PLAN row per decision.
- [x] Fail closed on incomplete history, invalid ATR/prices, or a future open that has already gapped through the stop; never force an entry.
- [x] Add focused tests proving rejected decisions can receive the same hypothetical plan without changing their original decision status.
- [ ] Connect these plans to a separate all-decision gross-path simulator and durable outcome ledger without mixing them with actual virtual trades.
- [ ] Add verified bid/ask fill costs, funding proof and label maturity before any counterfactual result can reach training.

This is a plan-generation prototype, not a claim that rejected opportunities were actually tradable or profitable. No training examples or order authority are added.


## 2026-12-10 — uniform all-decision counterfactual replay milestone

- [x] Separate all-decision entry-plan policy: first future open, one ATR stop from the last completed decision candle close, fixed 2R target.
- [x] Separate gross-only OHLC simulator that revalidates the plan batch and emits one explicit result per qualified, rejected or unscorable decision.
- [x] Separate immutable outcome database with source-ledger and context-link lineage, digest verification, exact-retry idempotency and no order authority.
- [ ] Latest-head full CI and independent review.
- [ ] Bid/ask fill/cost reconstruction, verified funding, and outcome maturity are still absent. Gross-only results must not enter candidate training.


## PR #51 addendum — all-decision counterfactual exporter integration — 2026-12-10

- [x] Extend the read-only evidence exporter with a separate optional input for the uniform all-decision policy outcome ledger.
- [x] Verify batch/row digests, decision and plan identity, original decision status and exact immutable context-link digest.
- [x] Preserve qualified, rejected and unscorable statuses; gross-only rejected paths are no longer left as merely "pending" when a hypothetical path exists.
- [x] Keep the all-decision policy ledger separate from actual virtual-trade and selector-based counterfactual evidence.
- [x] Keep training examples empty until verified bid/ask costs, funding and label maturity are independently available.
- [ ] Add executable, point-in-time cost evidence and maturity proof; do not infer historical bid/ask fills from OHLC candles.


## PR #51 addendum — explicit label maturity proof — 2026-12-10

- [x] Add a separate maturity-proof builder that verifies the exact persisted funding capture and its immutable event rows.
- [x] Require gap-free funding proof covering the complete entry-to-exit interval for the same symbol.
- [x] Apply a versioned 24-hour finality delay after the later of trade exit and funding-capture time.
- [x] Persist proofs in a separate append-only V5 ledger with digest verification, exact retry and immutable update/delete guards.
- [x] Add focused tests for valid maturity, early rejection, incomplete coverage, symbol mismatch, tampered proof digest and immutable storage.
- [x] Integrate maturity proofs into the read-only evidence exporter and verify exact decision, symbol, entry/exit, accounting, funding capture/proof, and outcome-evidence linkage.
- [ ] Add verified prospective quote-based cost evidence and link it to counterfactual outcome paths.
- [ ] Build prospective quote-based cost evidence for counterfactual opportunities; historical OHLC paths without contemporaneous quotes remain ineligible for after-cost labels.

The 24-hour delay is a conservative research policy, not an exchange finality guarantee. No training examples or order authority are added by this milestone.


### Maturity proof exporter integration — 2026-12-10

- [x] Maturity proof includes exact decision ID and persisted outcome evidence digest.
- [x] Exporter validates proof digest, server-clock evidence, 24-hour delay, funding proof/capture, accounting digest, symbol, and trade window.
- [x] Reject duplicate, orphan, or mismatched maturity proofs.
- [x] Keep all rows blocked from training until point-in-time feature reconstruction and complete population coverage are implemented.


## PR #51 addendum — prospective rejected-opportunity sampling plan — 2026-12-10

- [x] Add a deterministic, versioned stratified sampling manifest for rejected symbol opportunities, capped at 20 unique symbols per cycle.
- [x] Allocate the bounded sample proportionally across regime strata with deterministic Hamilton rounding and hash-based within-stratum selection.
- [x] Record every decision row as SAMPLED, NOT_SAMPLED, or NOT_ELIGIBLE; record population, sample count and inclusion probability for each eligible stratum.
- [x] Exclude symbols already tracked by primary virtual capture and subtract those symbols from the shared 20-symbol stream budget.
- [x] Persist the manifest in an append-only ledger and bind it to the exact decision batch and context links before any capture begins.
- [x] Build a separate quote-anchored replay engine that anchors entry to the first valid post-decision paired quote/trade event, uses LONG ask/SHORT bid entries and LONG bid/SHORT ask exits, and enforces aggTrade continuity, quote freshness, timestamp order and explicit feed-gap invalidation.
- [x] Add an append-only shadow replay outcome ledger bound to the exact persisted sample batch, manifest and decision digests.
- [x] Require an exact, complete funding capture over the observed entry-to-exit interval before recording a gross-only diagnostic outcome; missing or mismatched funding remains unscorable.
- [x] Keep modeled costs, fee-adjusted R, maturity-qualified labels and training labels unset. The replay does not assert real fills or grant order authority.
- [x] Add a supervised combined feed coordinator that routes one read-only stream to primary and shadow paths under one shared 20-symbol subscription cap; it fails closed if active symbols exceed the fixed subscription set.
- [ ] Add durable shadow feed-event checkpoints and deterministic restart replay. Until then, a process restart must invalidate shadow paths rather than assume uninterrupted evidence.
- [ ] Add statistically justified sample weighting, point-in-time feature reconstruction, complete population coverage and maturity before any shadow evidence can enter candidate training.

The quote-shadow engine is an explicit caller-driven research component, not a running feed service. Its observed executable-side quote prices are diagnostic reference observations, not exchange fills. Inclusion probabilities do not establish that the sampled cohort represents the entire market without weighting and validation.


## Architecture consolidation review — 2026-12-11

The source review is recorded in [NBOT V5 Architecture Consolidation](NBOT_V5_ARCHITECTURE_CONSOLIDATION.md). Key findings:

- The application entry points remain the legacy V3 Observation runtime and V3.8 control plane; the latter still has an explicit V4 paper-selection path. The V5 modules are not imported by these entry points and are not deployed or scheduled.
- The explicit `run_v5_experience_cycle` is the canonical one-cycle V5 capture path: full eligible universe -> 49 completed 5m candles -> full-universe instrument rules -> preliminary screen (max 20 unique symbols) -> fresh shortlist market/depth refresh -> persisted LONG/SHORT decisions.
- The V5 scanner's 20-symbol limit is owned by `v5_preliminary_screen.py`; `v5_selection.py` provides setup evaluation, and `v5_universe_scan.py` is a separate pure planner not called by that orchestrator. Do not confuse its historical 100-capacity selector constant with the final 20-symbol shortlist.
- Parallel counterfactual implementations are retained but assigned different roles: the earlier selector-oriented gross OHLC simulator is a historical comparator; the later uniform all-decision policy simulator is the canonical retrospective diagnostic. Neither proves fills or net labels.
- No legacy file is deleted. V3/V4 runtime, stores and operator workflows remain protected until a separately approved, verified cutover. Current VPS process state has not been rechecked by this source-only review; older status rows below are historical last-reported state, not a current live check.

**Consolidation status: architecture boundary documented; runtime consolidation not complete.** Next: complete the dependency/reference map, persist the rejected-sample manifest, build quote-anchored rejected shadow replay, then connect primary V5 feed/replay/funding before building the evidence-to-feature exporter. No scheduling or V5 runtime cutover until those gates pass.


## Dependency-map audit — 2026-12-11

- [x] Inspect the V5 experience, screening, market-quality, shortlist, selection, virtual-trade, feed, replay, funding, evidence, candidate and governance import paths.
- [x] Confirm legacy `run_observation.py` and `run_observation_control.py` do not initialize the V5 experience or trading-research pipeline.
- [x] Classify `v5_selection.py` as shared core; retain `v5_market_quality.py` because the persisted capture path imports its depth parser; classify `v5_universe_scan.py` as an optional pure planner not used by the canonical experience orchestrator.
- [x] Record two delayed two-way dependency seams: experience/preliminary-screen contracts and virtual-trade/funding proof contracts. Extract shared contracts before runtime integration.
- [ ] Add import-order tests and end-to-end tests for the complete experience cycle.
- [ ] Persist the rejected-opportunity sample manifest and build isolated quote-anchored shadow replay.
- [ ] Connect primary feed, replay recovery, funding and virtual-trade processing under one bounded stream manager.
- [ ] Complete point-in-time feature reconstruction, verified after-cost labels, population coverage and justified sample weighting before candidate training.

The source dependency map is documented in [NBOT V5 Architecture Consolidation](NBOT_V5_ARCHITECTURE_CONSOLIDATION.md). This audit made documentation changes only: no modules were deleted, no legacy runtime or data was changed, and no V5 service was activated.


### Durable rejected-sample manifest milestone — 2026-12-11

- [x] Bind the sample manifest digest to the exact primary-tracked symbol set used during sampling.
- [x] Add a separate append-only SQLite ledger for manifests and every sampled/not-sampled/not-eligible decision row.
- [x] Require the exact decision batch and persisted decision/context-link rows in the experience ledger before append.
- [x] Recompute the deterministic manifest from the original batch and tracked-symbol set before persistence.
- [x] Add immutable update/delete guards, idempotent exact retries, source digests and row-level integrity checks.
- [x] Keep the ledger research-only with no feed, fills, training labels or order authority.
- [ ] Build the separate quote-anchored shadow-entry/replay path using fresh side-correct bid/ask and continuous aggTrade evidence; WSS gaps and stale quotes remain unscorable.
- [ ] Link shadow path entry/exit quotes, fees, funding, finality and maturity to the exact decision; sampled outcomes remain diagnostic until a statistically valid sample-weighted training policy is implemented.

The manifest can now be durably recorded against an already-persisted decision batch. This does not itself start capture or establish sample representativeness.


## PR #51 addendum — quote-anchored rejected-opportunity shadow replay — 2026-12-12

- [x] Add `v5_shadow_replay.py` as an isolated replay path over only persisted SAMPLED rejected decisions.
- [x] Anchor each hypothetical entry to the first valid paired quote/trade event at or after decision time; use side-correct entry/exit quote sides and a frozen decision-time stop with a 2R diagnostic target.
- [x] Require contiguous aggregate-trade IDs, monotonic event time, fresh quotes, valid source digests and explicit invalidation on disconnect/gap.
- [x] Require a digest-verified, complete funding capture exactly covering the observed entry-to-exit interval before any gross-only diagnostic R is recorded.
- [x] Persist outcomes in a separate append-only SQLite ledger; explicitly leave fee-adjusted R and training labels empty.
- [x] Correct the sampler so primary-tracked symbols consume capacity in the same total 20-symbol budget; shadow symbols use only remaining slots.
- [ ] Connect the primary and shadow engines to one supervised read-only feed manager, with durable replay/checkpoints and restart/resource tests.
- [ ] Build verified quote-cost and maturity linkage, then point-in-time features, population coverage and justified sample weighting before training.

This stage does not run the WebSocket feed, claim exchange fills, create after-cost labels, or change primary virtual trades. All replay inputs are explicit; missing evidence remains unscorable.


## Shared supervised feed coordinator — 2026-12-12

`v5_supervised_feed.py` adds one explicit coordinator around the existing read-only `v5_binance_wss.py` adapter. It verifies primary recovery has completed, verifies that the union of active primary and sampled-shadow symbols is covered by the one fixed subscription set, and routes each paired quote/trade event to both engines. Disconnect, quote-gap and feed-uncertain events are fanned out to both engines. A later active symbol not covered by the fixed subscription set invalidates affected paths and raises rather than silently opening another socket or exceeding 20 symbols.

The coordinator is caller-started and does not schedule itself. It does not yet rotate subscriptions as the active set changes, and it does not durably checkpoint shadow replay state. The primary virtual-trade path retains its existing per-decision replay journal. Shadow replay must be explicitly invalidated on process restart until its own durable event journal/replay is implemented. No exchange orders or live trading authority are introduced.
