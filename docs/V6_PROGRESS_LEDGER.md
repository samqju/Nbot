# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-13  
**Working branch:** `work/v6-clean-architecture`  
**Verified implementation commit:** `100cfaba3efdad23cb0bc98a03f23a69de5ad29e`  
**Latest verified CI:** GitHub Actions run #200 — compile succeeded; **244 tests passed, 0 failed**.

## Current position

- **M0 — PASS.** The governing design, scope, ownership, contracts, safety rules, and milestone gates are frozen.
- **M1 — PASS.** The integrated public-observation-to-paper path and structural scanner are implemented and covered by contract/integration tests.
- **M2 — PASS.** Mature outcomes, point-in-time decision-context and structural feature schemas, exclusion accounting, immutable manifests, and deterministic rebuilds are implemented and tested end to end.
- **M3 — PASS (software acceptance).** A reproducible candidate-generation and chronological evaluation engine is implemented and regression-tested. **Empirical candidate qualification: WAIT** until real mature structural data meets the frozen sample gates; no candidate is currently qualified.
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

## M3 — Candidate generation and independent evaluation

- Accepts only manifest-verified `decision-structure-v1` rows from `actual-paper-trades-only-v1`; exact sample IDs and row-lineage digests must match the frozen manifest.
- Frozen baselines: take every selected paper trade under the existing scanner policy, and take no trades.
- One deterministic ridge-regression candidate predicts after-cost net R and may only rerank or abstain on opportunities already selected by the scanner. It cannot claim performance on rejected or unselected opportunities.
- Training-only feature normalization; only complete-coverage numeric features are admitted. Model artifact binds ordered features, means/scales, coefficients, dataset ID/digest, training sample IDs and interval, holdout boundary, code revision, Python runtime, config digest, and policy digest.
- Latest 20% of decision-time-ordered rows is the holdout. Training labels are purged unless their exit is strictly earlier than holdout start minus 24 hours.
- Frozen minimums: 250 total mature rows, 150 purged training rows, 50 holdout rows, 30 candidate-selected holdout trades, 15 per side, 10 per populated broad-market regime, and 25% selected-sample coverage.
- Reports after-cost total/mean R, win rate, drawdown, worst trade, CVaR 5%, prediction MAE/RMSE, positive-prediction precision, selected-sample coverage, side/regime stability, and deterministic moving-block bootstrap uncertainty.
- Incremental cost stress subtracts another 5 bps of entry notional from both baseline and candidate holdout results. This is a defined sensitivity scenario layered on verified net outcomes, not a claim about observed market costs.
- PASS requires positive after-cost and stressed mean R, positive bootstrap lower bound, better total and mean R than the fixed baseline, no worse drawdown, and all coverage/sample/stability gates. FAIL and WAIT retain explicit reason codes.
- Candidate and evaluation records persist idempotently; evidence integrity is checked before and after persistence.
- Automated synthetic tests exercise PASS, FAIL under a holdout relationship reversal, WAIT under insufficient sample, chronological purging, schema/manifest rejection, deterministic artifacts, stress metrics, and persistence.
- An application-to-dataset-to-M3 integration test creates one fully verified mature structural row, verifies the manifest lineage, then confirms M3 correctly returns WAIT without a candidate because the real sample is far below the 250-row gate.

**Empirical qualification remains WAIT.** CI uses controlled synthetic fixtures and a single small application fixture; no production-collected dataset with at least 250 mature structural rows has been evaluated. No candidate has been shown profitable on real unseen market data. M3 PASS means the research machinery is implemented and tested, not that a candidate is approved.

## Verification evidence

- Verified branch: `work/v6-clean-architecture`.
- Verified implementation commit: `100cfaba3efdad23cb0bc98a03f23a69de5ad29e`.
- GitHub Actions run #200: [V6 contract tests](https://github.com/samqju/Nbot/actions/runs/49064981958).
- `python -m compileall -q src tests`: passed.
- `python -m pytest -q`: **244 passed, 0 failed**.
- Tests include full-universe coverage handling, partial/stale/missing data, context quality, independent side decisions, bounded unique shortlist, candle finality/continuity, structural pattern and volatility calculations, pre-decision evidence ordering, direction-neutral deep-pool selection, source lineage, stream recovery, paper fills/costs/funding/risk/automatic structural stops, restart replay, outcome maturity/exclusion, structural feature admission, deterministic dataset persistence, and M3 PASS/FAIL/WAIT, purged holdout, stress, uncertainty, and persistence contracts.
- The automated environment uses controlled fake public transports. A live Binance connectivity/rate-limit smoke test has not been performed.
- Passing tests prove implementation contracts, not predictive value, trading expectancy, or profitability.
- `main` remains untouched; all work is on the V6 working branch.

## Next controlled step

M0–M3 are complete at their software acceptance gates. M3's empirical candidate status remains WAIT until controlled paper operation yields at least 250 mature structural rows and the frozen training/holdout/side/regime gates pass. Rebuild the frozen M2 dataset and rerun M3 only after those gates are met. Do not start M4 probation unless a candidate returns PASS on real unseen data and receives the separate required review. Do not enable live trading.

## Session handoff

At the start of each session:
1. Read this ledger, the build playbook, architecture decisions, scanner specification, and M2 dataset contract.
2. Verify the current branch and commit.
3. Inspect the tree for unplanned files and prohibited historical references.
4. Continue only the next milestone task.
5. Update this ledger with exact commit and test evidence before ending the session.
