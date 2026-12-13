# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-13  
**Latest governing-document commit:** `e6573cf140617b19ea9825e85c6293a7288507d7`  
**Working branch:** `work/v6-clean-architecture`  
**Verified implementation commit:** `eaa4b5c259fc87b6bb03346e94371678923886e3`  
**Latest verified CI:** GitHub Actions run #175 — compile succeeded; **233 tests passed, 0 failed**.

## Current position

- **M0 — PASS.** The governing design, scope, ownership, contracts, safety rules, and milestone gates are frozen.
- **M1 — PASS.** The integrated public-observation-to-paper path and structural scanner are implemented and covered by contract/integration tests.
- **M2 — PASS.** Mature outcomes, point-in-time decision-context and structural feature schemas, exclusion accounting, immutable manifests, and deterministic rebuilds are implemented and tested end to end.
- **M3 — NOT STARTED.** Candidate generation and independent evaluation have not begun.
- **M4 — NOT STARTED.** Forward paper probation has not begun.
- **M5 — DEFERRED.** Future live-authority design remains separate; no live order capability is present.

These PASS results mean the specified software contracts and automated acceptance tests pass. They do not mean the system has demonstrated profitable trading or been validated against a live exchange session.

## Source-selection rule

Existing repository branches are reference libraries only. No code, package, dependency, feature, configuration, workflow, file, or architecture is imported merely because it exists or previously worked. Any future reuse requires an admission review of the exact source, behavior, tests, dependencies, limitations, and V6-native acceptance tests. The default for unreviewed material is DO NOT COPY.

## M0 — Design and scope freeze

- One Python application and one canonical SQLite evidence store.
- Explicit owners for market observation, context/decision, evidence, paper execution, dataset construction, and later research/governance responsibilities.
- Typed configuration, UTC timestamps, stable identities, versioned records, append-only evidence, source digests, and fail-closed recovery.
- Public market observation has no exchange credentials, signed account endpoints, or order authority.
- Frozen simulation-only risk baseline: 10,000 USDT virtual equity, maximum five concurrent positions, 0.25% per-position initial-stop risk, 1.00% aggregate open initial-stop risk, and 1.0× gross-notional cap.
- Milestone order and acceptance strategy are documented in the charter and build playbook.

## M1 — Observation-to-paper

- Captures the eligible Binance USDⓈ-M USDT perpetual universe, exchange precision, 24-hour ticker data, top-of-book quotes, timestamps, exclusions, and exact coverage status.
- Captures BTC and broad-market context with explicit quality status.
- Captures required 1-hour/4-hour completed candles for every eligible symbol before decisions. A bounded deep pool receives 15-minute/5-minute confirmation based only on non-directional quote volume, spread, and book depth.
- Structural analysis includes multi-timeframe trend, confirmed swings, break-of-structure, range breakouts, double tops/bottoms, triangle candidates, engulfing candles, ATR/ATR percentage, relative volume, and support/resistance distances.
- LONG and SHORT evidence is computed separately. Every eligible symbol receives side-specific selected, rejected, or unscorable decision records. The shortlist is bounded at twenty unique symbols with no quota.
- Candle and structure records are persisted before decisions. Decision records bind the exact structure and candle source identities/digests.
- Public stream state handles stale/out-of-order/duplicate/gap/disconnect/reconnect conditions. Stream receive time is preserved separately from exchange event time.
- Paper execution uses executable bid/ask sides, conservative slippage, explicit fees, funding treatment, exchange precision, and automatic protective stops derived from confirmed 1-hour/4-hour swing levels with a 0.25 ATR buffer and outward tick rounding. Missing valid structure fails closed. Per-trade and aggregate risk limits, gross exposure limits, durable lifecycle events, and restart replay are enforced.
- No exchange credentials, signed account endpoints, or live-order client are present.

## M2 — Evidence-to-dataset

- Outcome projection verifies the actual paper lifecycle, originating selected decision, snapshot/context, structural evidence and candle lineage, quote source records, funding coverage, execution policy, source/config digests, and exact after-cost accounting.
- OPEN trades remain IMMATURE. Unresolved, conflicting, incomplete, stale, missing-source, or unaccounted trades are EXCLUDED with reason codes.
- REJECTED and UNSCORABLE decisions remain in manifest population accounting; neither becomes a losing label. Selected decisions without actual paper entries are not fabricated into trades.
- The context feature schema is retained for pipeline validation. The structural feature schema requires the exact pre-decision structure record and its source candle records; it verifies status, symbol, decision time, receive time, cutoff, source IDs, and lineage before admitting interval-qualified features.
- Labels remain separate from features. Mature labels include net PnL, net return, R multiple, and after-cost profitability.
- Dataset rows and manifests are immutable, source-bound, deterministic, idempotently persisted, and rebuilt from the same source population/cutoff/schema/rules with the same identity and digest.
- A new end-to-end test exercises a real application observation cycle, structural decision, paper open/close, outcome verification, and structural dataset row. This exposed and fixed a real schema mismatch in universe membership verification: persisted eligible symbols are objects containing a `symbol` field, not bare strings.

## Verification evidence

- Verified branch: `work/v6-clean-architecture`.
- Verified implementation commit: `eaa4b5c259fc87b6bb03346e94371678923886e3`.
- GitHub Actions run #175: [V6 contract tests](https://github.com/samqju/Nbot/actions/runs/49063086362).
- `python -m compileall -q src tests`: passed.
- `python -m pytest -q`: **232 passed, 0 failed**.
- Tests include full-universe coverage handling, partial/stale/missing data, context quality, independent side decisions, bounded unique shortlist, candle finality/continuity, structural pattern and volatility calculations, pre-decision evidence ordering, direction-neutral deep-pool selection, source lineage, stream recovery, paper fills/costs/funding/risk/automatic structural stops, restart replay, outcome maturity/exclusion, structural feature admission, and deterministic dataset persistence.
- The automated environment uses controlled fake public transports. A live Binance connectivity/rate-limit smoke test has not been performed.
- Passing tests prove implementation contracts, not predictive value, trading expectancy, or profitability.
- `main` remains untouched; all work is on the V6 working branch.

## Next controlled step

M0–M2 are complete at their software acceptance gates. M3 may now be designed and implemented as its own milestone: establish a transparent baseline, freeze dataset sufficiency and sample-quality gates, create reproducible candidates only from mature structural-schema rows, and evaluate chronologically on unseen data with purge gaps, after-cost metrics, cost stress, uncertainty, and explicit PASS/FAIL/WAIT outcomes. Do not start training merely because a dataset exists. Do not enable live trading.

## Session handoff

At the start of each session:
1. Read this ledger, the build playbook, architecture decisions, scanner specification, and M2 dataset contract.
2. Verify the current branch and commit.
3. Inspect the tree for unplanned files and prohibited historical references.
4. Continue only the next milestone task.
5. Update this ledger with exact commit and test evidence before ending the session.
