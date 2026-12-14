# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-14  
**Working branch:** `work/v6-clean-architecture`  
**Latest branch head:** `75fb07bcbff890a48ed903a6ae29f82431dcd3c1`  
**Latest verified CI:** GitHub Actions run #339 — compile succeeded; **291 tests passed, 0 failed**.  
**Installer code pin:** `7df2a3df8fac7940a52f03a9e7887d9e4279b3e6` (the immutable code commit containing scan-readiness metrics and tests; CI run #333 passed).

## Current position

- **M0 — PASS.** The governing design, scope, ownership, contracts, safety rules, and milestone gates are frozen.
- **M1 — PASS.** The integrated public-observation-to-paper path and structural scanner are implemented and covered by contract/integration tests.
- **M2 — PASS.** Mature outcomes, point-in-time decision-context and structural feature schemas, exclusion accounting, immutable manifests, and deterministic rebuilds are implemented and tested end to end. Archive creation, verification, new-database restore, and archive-backed dataset/outcome replay are also implemented. Replay reconciles the archived prefix against the complete live ledger; ledger pruning is explicitly deferred and remains disabled.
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

## Deployment and storage status (2026-12-14)

- The current branch head is `75fb07bcbff890a48ed903a6ae29f82431dcd3c1`; GitHub Actions run #339 completed successfully with 291 tests passing.
- The one-command system and non-root user installers, public Binance REST preflight, systemd service/healthcheck/backup units, verified backup/restore, and disk warning/new-entry block behavior are implemented and covered by automated tests.
- The installer intentionally pins the tested code commit `7df2a3df8fac7940a52f03a9e7887d9e4279b3e6`, not a moving branch head.
- No VPS has been selected or provisioned. No real Binance live-connectivity/rate-limit smoke test or 24–72 hour VPS soak has been performed. Deployment is therefore not yet operationally accepted.
- Runtime health now records scan-only latency (excluding the scheduled wait), a rolling 20-success latency window, the three-minute pass fraction, and consecutive successful scans. These are readiness metrics, not a substitute for a real VPS soak.
- The evidence ledger remains append-only and complete. Archive-backed replay still requires the full live prefix. Checkpointed-ledger migration, row pruning, and automatic historical-data cleanup are deferred; no evidence rows may be deleted.
- The paper runtime remains simulation-only and has no exchange order capability. No exchange API credentials are required or permitted.

## Verification evidence

- Verified branch: `work/v6-clean-architecture`.
- Latest branch head: `75fb07bcbff890a48ed903a6ae29f82431dcd3c1`.
- GitHub Actions run #339: [V6 contract tests](https://github.com/samqju/Nbot/actions/runs/49225336550) — compile passed; **291 tests passed, 0 failed**.
- Runtime/scan-readiness code pin: `7df2a3df8fac7940a52f03a9e7887d9e4279b3e6` (CI run #333: 291 passed).
- Tests include full-universe coverage handling, partial/stale/missing data, context quality, independent side decisions, bounded unique shortlist, candle finality/continuity, structural pattern and volatility calculations, pre-decision evidence ordering, direction-neutral deep-pool selection, source lineage, stream recovery, paper fills/costs/funding/risk/automatic structural stops, restart replay, outcome maturity/exclusion, structural feature admission, deterministic dataset persistence, and M3 PASS/FAIL/WAIT, purged holdout, stress, uncertainty, and persistence contracts.
- The automated environment uses controlled fake public transports. A live Binance connectivity/rate-limit smoke test has not been performed.
- Passing tests prove implementation contracts, not predictive value, trading expectancy, or profitability.
- `main` remains untouched; all work is on the V6 working branch.

## Next controlled step

Do not spend the next development cycle on ledger pruning. First complete a focused deployment-readiness review, select a modest VPS based on measured runtime needs, and perform the controlled public-data/paper-trading soak (including the 20-cycle and 24–72 hour operational checks). Only after stable operation should Nbot accumulate real mature structural outcomes. M3 empirical qualification remains WAIT until at least 250 mature rows and all frozen training/holdout/side/regime gates are met. Rebuild the frozen M2 dataset and rerun M3 only then. Start M4 forward paper probation only after a real-data M3 PASS and separate review. Do not enable live trading.

## Session handoff

At the start of each session:
1. Read this ledger, the build playbook, architecture decisions, scanner specification, and M2 dataset contract.
2. Verify the current branch and commit.
3. Inspect the tree for unplanned files and prohibited historical references.
4. Continue only the next milestone task.
5. Update this ledger with exact commit and test evidence before ending the session.


## Paper entry revalidation and capacity change (2026-12-14)

- User approved raising the paper-position slot ceiling from 5 to 20 and fixing the execution-quote/decision-snapshot age conflict.
- The binding risk limits remain unchanged: 0.25% initial-stop risk per position, 1.00% aggregate open initial-stop risk, and 1.0x gross notional exposure.
- Fresh execution quote age is now validated independently from the original decision snapshot age. The original decision-time executable quote and structure-derived stop remain the reference; adverse entry movement above 0.25% is rejected, and the stop must still be valid against the current executable side.
- Capacity-full candidates are recorded as immutable `paper.entry.skipped` events with reason `MAX_CONCURRENT_POSITIONS`; their original market decisions remain SELECTED and are not training losses.
- Branch: `fix/paper-entry-revalidation-20-slots`; pull request #63: https://github.com/samqju/Nbot/pull/63.
- GitHub Actions run #376 on tested head `d646d37ca098480cd1aa01d6b549283c5aabe23a` passed: dependency consistency, Python compilation, deployment shell validation, **307 tests passed / 0 failed**, and the 10,000-record evidence append/integrity benchmark (integrity audit passed). Earlier runs exposed one obsolete stale-quote assertion; it was corrected and the final run passed.
- VPS configuration and immutable installer pin are intentionally unchanged until this PR is merged and a new release pin is reviewed.

**Next action:** complete the release-pin and legacy-position recovery review in PR #64, then apply the tested release to the VPS with a backed-up configuration change.


## Paper entry release and legacy-position recovery (2026-12-14)

- PR #63 merged to main as `f2c4e54761f31604134a11f7d10be0b7776705cd`.
- PR #64 updates the immutable quick-installer source pin to `1c3b5960a195d0ede7a89e482fccba617b03d052`, which includes the paper entry fix and a narrow legacy-config recovery path.
- The legacy digest compatibility accepts only the prior five-slot config with the new entry-only deviation setting omitted. All other effective config values and the execution-cost policy must still match; otherwise recovery remains on safe hold.
- GitHub Actions run #383 on tested head `39f5767e95d1e788c52832f19eec3baed3807b49` passed: dependency consistency, compilation, shell validation, **309 tests passed / 0 failed**, and the 10,000-record evidence append/integrity benchmark.
- The 0.25% per-position stop-risk cap, 1.00% aggregate open-risk cap, and 1.0x gross-exposure cap remain unchanged.
- No VPS config, running service, or evidence database has been modified by these PRs. The running VPS remains on its previous release until the pinned upgrade and backed-up slot setting are applied.

**Next action:** merge PR #64 after confirming its passing check, then perform the controlled VPS upgrade and set the paper slot cap to 20.


## Per-position paper sizing policy (2026-12-14)

- User requested a 1,000 USDT maximum notional per trade and 10 USDT maximum planned stop loss (1% of the notional cap).
- Recommended and implemented policy on a separate feature branch: hard notional cap 1,000 USDT; planned initial-stop risk capped at the lower of 10 USDT or 0.10% of current account equity, including estimated entry/exit fees and slippage.
- Aggregate open initial-stop risk remains 1.00% of current equity and gross notional remains 1.0x equity. Thus 20 is a maximum slot count, not a promise to fill 20; on a 10,000 USDT account, ten positions at the full 10 USDT risk budget exhaust the portfolio risk ceiling.
- The existing automatic reset remains enabled at 70% of starting equity. It blocks new entries when pending, waits for all open positions to close, then records an immutable reset event and restores starting virtual equity. Historical evidence is retained.
- New configuration fields are included in the legacy-digest compatibility calculation so an upgrade from the pre-cap release can recover existing paper positions only when all other historical settings still match.
- Feature branch: `feat/paper-1000-notional-10-risk`; CI pending.
