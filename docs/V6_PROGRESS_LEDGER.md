# NBOT V6 — Progress Ledger

**Last reconciled:** 2026-12-15  
**Canonical branch:** `main`  
**Main code release baseline:** `e999f3e9ef0141ec51b680382709b56387013d6b`  
**Quick-installer source pin:** `e999f3e9ef0141ec51b680382709b56387013d6b`  
**Current documentation branch:** `main`.

## Current position at a glance

| Area | Status | What this means |
|---|---|---|
| M0 — Design and scope freeze | **PASS** | V6 architecture, contracts, safety boundary, risk policy and milestone gates are documented. |
| M1 — Observation-to-paper | **PASS (software)** | Public-market observation, two-sided structural decisions, evidence and safeguarded paper execution are implemented. |
| M2 — Evidence-to-dataset | **PASS (software)** | Outcome verification, maturity/exclusion rules, point-in-time structural datasets, manifests and deterministic rebuilds are implemented. Real production evidence is now being accumulated. |
| M3 — Candidate generation/evaluation | **PASS (software); empirical WAIT** | Reproducible candidate generation and independent chronological evaluation exist. No candidate has qualified on sufficient real collected data. |
| M4 — Forward paper probation | **NOT STARTED** | Requires a real-data M3 PASS and a frozen candidate; it is not the same as the current scanner's ordinary paper trades. |
| M5 — Future live-authority design | **DEFERRED** | Separate future design/review only. No live order capability or authorization exists. |
| VPS deployment Step 6 | **COMPLETED** | VPS selected/provisioned, fresh installation performed, service started and first observation cycle completed. |
| VPS operational acceptance Step 7 | **IN PROGRESS** | Consecutive-cycle, latency, recovery/backup, stream-health and 24–72-hour soak gates remain to be demonstrated. |

**Do not conflate the two tracks:** M0–M5 are product/research milestones. Deployment Steps 6–7 are operational rollout gates. Completing Step 7 does not qualify a model or start M4.

## What is implemented

### M0 — Design and scope freeze — PASS
- One Python application and one canonical SQLite evidence store, with explicit ownership boundaries.
- Typed configuration, UTC timestamps, stable identities, versioned records, append-only evidence, source digests and fail-closed recovery.
- Public-data-only market observation. No exchange credentials, signed account endpoints or live order transport.
- Frozen paper-only controls and milestone/acceptance strategy.

### M1 — Observation-to-paper — PASS (software acceptance)
- Discovers the eligible Binance USDⓈ-M USDT perpetual universe and records exclusions, coverage, timestamps and market context.
- Uses completed 1h/4h structural evidence and bounded lower-timeframe confirmation; evaluates LONG and SHORT independently.
- Records selected, rejected and unscorable decisions; shortlist is zero to twenty unique symbols, with no forced quota.
- Persists decision-linked candle/structure evidence and handles stream freshness, ordering, gaps, disconnects and recovery.
- Paper execution uses executable bid/ask sides, fees, slippage, funding, exchange precision, structural protective stops, bounded sizing, aggregate risk/exposure limits and durable lifecycle replay.
- The runtime has no exchange order capability.

### M2 — Evidence-to-dataset — PASS (software acceptance)
- Verifies closed paper lifecycle, originating decision, context/structure/candle lineage, quote evidence, funding, policy/config/source digests and after-cost accounting.
- OPEN trades remain IMMATURE. Missing, stale, conflicting or incomplete evidence is excluded with explicit reasons.
- REJECTED and UNSCORABLE decisions remain in population accounting and are never fabricated into losing labels.
- Structural features are reconstructed from decision-time evidence; labels remain separate from features.
- Dataset rows/manifests are immutable, source-bound, idempotent and deterministic. Archive verification/restore and archive-aware replay exist; ledger pruning remains disabled.
- **Operational reality:** software acceptance does not mean a useful production dataset already exists. The fresh VPS must accumulate closed, mature, fully verified trades before M3 can qualify a candidate.

### M3 — Candidate generation and independent evaluation — PASS (software); empirical qualification WAIT
- Accepts only manifest-verified `decision-structure-v1` rows from `actual-paper-trades-only-v1`.
- Includes a fixed scanner baseline, no-trade baseline and deterministic ridge candidate that may rerank or abstain only on scanner-selected opportunities.
- Uses chronological holdout, training-only normalization, 24-hour purge, reproducible model artifacts, after-cost/stressed metrics, side/regime stability and block-bootstrap uncertainty.
- Frozen minimum gates include 250 mature rows, at least 150 purged training rows and 50 holdout rows, plus candidate trade, side, regime and coverage requirements.
- **No candidate is currently qualified.** Synthetic tests prove the evaluation machinery; they are not evidence of real-world profitability. The correct result remains WAIT until the actual evidence population satisfies every gate.

### M4 — Forward paper probation — NOT STARTED
- Begins only after a real-data M3 PASS and explicit review.
- Uses a frozen candidate, separate paper book, fixed policy and prospective duration/sample/coverage/risk gates.
- A pass is not live permission.

### M5 — Future live-authority design — DEFERRED
- Only after prior gates pass: separately design human approval, expiry, monitoring, suspension, emergency handling and replacement.
- No live order transport is part of M0–M4. Any future live authorization requires a separate explicit decision.

## Current paper risk and runtime facts

The current paper configuration/policy is not the obsolete original five-slot/0.25%-per-position setting.

- Virtual starting equity: 20,000 USDT.
- Maximum concurrent positions: 20 (capacity ceiling, not a target).
- Maximum position notional: 20,000 USDT, subject to the 1.0× gross portfolio exposure ceiling.
- Starting risk budget per accepted position: 10 USDT, based on starting equity and including estimated fees and slippage. The sizing engine rejects entries that cannot support the full budget; it does not shrink positions to fit a partial aggregate-risk remainder. Exchange lot rounding may leave planned risk marginally below 10 USDT.
- Aggregate open initial-stop risk: at most 1.00% of current virtual equity (200 USDT at initialization).
- Gross notional: at most 1.0× current virtual equity.
- Adverse movement from decision-time executable quote above 0.25% rejects entry; fresh execution quote age is validated independently from decision-snapshot age.
- Reset threshold: 70% of starting virtual equity. A reset blocks new entries, waits for open positions to close, records an immutable reset and restores virtual equity; history is retained.
- Twenty slots do not imply twenty open positions: aggregate risk and gross exposure can constrain the number.

## VPS rollout status — 2026-12-14

The user reports that the VPS was freshly reinstalled and blank before deployment; the old database/services/positions were disposable. The fresh deployment preserves the existing config and starts a new evidence ledger.

**Observed installation facts (user-provided terminal output):**
- OS: Ubuntu 24.04.5 LTS.
- System-mode installer completed; `nbot.service` was enabled and active.
- Service runs from `/opt/nbot/.venv` under systemd.
- Configured scan interval: 600 seconds (10 minutes).
- First observation begins immediately after service startup; there is no separate ten-minute startup warm-up. The ten-minute interval governs subsequent scheduled cycles.
- First completed cycle: 520 eligible symbols, 1,040 LONG/SHORT decisions, shortlist of 20, 16 paper positions opened. Other candidates were skipped/rejected by existing-position, aggregate-risk or entry-deviation safeguards.
- This proves the first operational cycle ran. It does **not** prove the 20-cycle, latency, backup/restore or 24–72-hour soak gates.

**Step 6 — VPS selection, preparation and initial deployment: COMPLETED.**  
**Step 7 — deployment acceptance and operational soak: IN PROGRESS.**

Acceptance still requires:
1. At least 20 consecutive successful scan cycles.
2. At least 95% of the rolling 20 successful scan durations under 180 seconds (scheduled wait excluded).
3. No overlapping scans, unexplained duplicate decisions, sustained rate-limit failures or unexplained market-data gaps.
4. Verify service restart/reboot recovery and heartbeat/healthcheck behavior.
5. Verify an off-host backup can restore to a new database and pass SQLite plus evidence-chain checks.
6. Complete a 24–72-hour soak without unexplained crash loops, disk exhaustion, integrity errors or loss of open-position WSS supervision.
7. Preserve logs, health reports, backup verification output and incident notes as acceptance evidence.

A green service status or one successful cycle is not operational acceptance. Do not claim Step 7 complete until these checks are evidenced.

## Continuous quote monitoring and evidence retention

- The dedicated position supervisor restores the durable paper book and starts monitoring recovered open positions before the first observation scan after process startup.
- WSS is the primary position quote source; a five-second bulk REST bookTicker fallback runs independently and feeds the same serialized stop-management path.
- The position WSS connection subscribes only to bookTicker. Aggregate-trade history/backfill is research evidence and is not allowed to gate position quote connection, reconnect, or protective-stop supervision. Connection reconciliation and first live quote receipt are logged per symbol.
- A position-set change after a close restarts WSS with exactly the surviving symbols; a newly opened position triggers subscription refresh.
- REST quote failures retain open positions and retry. An unresolved stop close or quote/accounting reconciliation failure places the paper account on safe hold instead of falsely reporting a completed close.
- Compact one-minute `market.stream_quote_window` summaries are persisted as evidence.
- Raw WSS quote/trade ticks are held in bounded in-memory state and discarded when their window/trade is finalized; raw tick sequences are not persisted to SQLite.
- New entries use fresh symbol-specific REST book quotes; WSS is used for continuous open-position supervision.
- This is a deliberate bounded-evidence design, not a raw-tick archive.

## Separate offline exit-policy research

The exit simulator/research runner is an offline research tool. It compares explicitly parameterized candidate exits against the initial-stop-only baseline using persisted quote/funding evidence. It is not integrated into paper runtime, does not mutate live paper positions, and does not activate take-profit, break-even, trailing or strategy exits. It has documented coverage and history exclusions. Do not confuse this supplemental research tool with M4 candidate probation.

## Release and installer facts

- The current main code baseline recorded for this reconciliation is `e999f3e9ef0141ec51b680382709b56387013d6b`.
- `deploy/quick-install.sh` now pins immutable source `e999f3e9ef0141ec51b680382709b56387013d6b`; the installer does not deploy an arbitrary moving branch head.
- The existing VPS has not yet been upgraded to this release. It must use the documented controlled upgrade, which preserves and verifies the paper database backup and leaves the service stopped for explicit operator approval.
- The installed VPS release should be confirmed from the machine before any future update; do not assume the currently running code changes merely because main advances.
- The normal installer preserves configuration and evidence. A deliberate fresh reset is destructive and should only be used when the database is explicitly disposable.
- No exchange API keys or credentials are required or permitted for this paper-only service.

## Known limitations and deferred work

- Real-data empirical M3 qualification is WAIT until all frozen sample and performance gates are met.
- M4 has not begun; M5 is deferred.
- No live exchange connectivity/rate-limit smoke test or completed VPS soak is yet evidenced by the user output available at this reconciliation.
- Exit-policy replay uses compact OHLC quote windows, not raw tick replay; ambiguous intraminute ordering is handled conservatively. It is offline only.
- Portfolio drawdown in the exit-research report is realized close-to-close, not mark-to-market while positions are open.
- Historical partial-close/stop-amendment lifecycles and incomplete quote histories may be excluded by the offline simulator.
- Evidence ledger pruning remains disabled. Archive-aware replay still requires the complete live prefix.
- Do not add strategy families, model complexity, or unrelated infrastructure during the soak.

## One next action

**Finish Step 7 operational acceptance.** Leave the service running through the planned soak. On the next check, inspect health metrics and persisted evidence, not just journal messages. Once Step 7 passes, continue collecting mature evidence for M2/M3; do not start M4 until empirical M3 returns PASS.

## Session handoff protocol

At each session start, verify the actual `main` and deployed VPS commit, read this ledger and the build playbook, and inspect current health/evidence. At each session end, record exact changed commit, tests actually run, operational evidence, unresolved risks and one next action. Never report an inspection as a test run.


## 2026-12-15 — WSS quiet-market quote validity and scoped reconnect

The position-stream reliability fix was merged in PR #85 from branch `fix/wss-quiet-market-reconciliation`. The reconnect path now reconciles only open-position book quotes rather than requiring the broad full-market snapshot. Quote freshness is based on a recent exchange-time boundary from a valid WSS event or bounded REST verification; absence of trades or unchanged bid/ask values alone does not make a quote stale. The periodic REST verifier refreshes the stream book's reconciled quote state and rejects missing, malformed, future-dated, or aged quotes and explicitly expires quote state when verification deadlines pass. WSS remains primary; REST is an independent verification/fallback path.

PR #85 merged after the full GitHub Actions contract suite passed (390 tests), Python compilation, dependency consistency and deployment shell syntax checks. The evidence append benchmark also passed with a 10,000-record integrity audit. At that release, the one-command installer was pinned to the immutable WSS reliability code commit `c9d4fb473f70fd84bfc866dd6c8b3f0d84d48fb9`; the installer was later advanced to the complete PR #86 release. VPS validation and the 24–72 hour operational soak remain outstanding.


## 2026-12-15 — Position WSS isolation and paper-risk policy correction

PR #86 was merged to main as code release commit `e999f3e9ef0141ec51b680382709b56387013d6b`. The quick installer now pins this complete release.

- Position supervision uses a bookTicker-only WSS subscription. Reconnect readiness depends only on scoped REST book-quote reconciliation for open-position symbols; aggregate-trade history/backfill is not part of the safety-critical quote path.
- The runtime logs successful position quote reconciliation and the first live WSS quote received for each subscribed symbol. The independent five-second REST verification/fallback remains active.
- Fresh paper account baseline: 20,000 USDT.
- Per-position starting stop-risk budget: 10 USDT, anchored to starting equity.
- Aggregate open initial-stop-risk ceiling: 1% of starting equity, fixed at 200 USDT.
- Maximum concurrent positions: 20. Position notional cap: 20,000 USDT, still subject to the 1.0× gross exposure ceiling.
- Entries are rejected rather than silently resized below the full per-position risk budget when aggregate risk, gross exposure, notional or top-of-book liquidity is insufficient. Exchange lot rounding may leave planned risk marginally below 10 USDT.

**CI acceptance for PR #86:** 394 tests passed; dependency consistency, Python compilation and deployment shell syntax checks passed; the evidence append benchmark passed with a 10,000-record integrity audit.

**Operational status remains separate:** the fresh VPS must be installed from the new immutable pin and must confirm the journal's position-WSS reconciliation and first-live-quote messages, 20-cycle/latency gates, restart/backup checks and 24–72-hour soak. CI does not prove live exchange connectivity or VPS acceptance.


## 2026-12-15 — Position WSS buffered-event recovery

PR #87 merged to `main` as code release `e999f3e9ef0141ec51b680382709b56387013d6b`. It prevents buffered pre-snapshot and delayed stale `bookTicker` frames from forcing unnecessary position-stream reconnects, while retaining mandatory REST reconciliation, quote freshness expiry, and recovery on genuine sequence faults. Regression coverage includes pre-snapshot buffering, delayed stale frames, and a reconnect sequence from `RECONCILED` to `LIVE`. The PR-head GitHub Actions contract workflow completed successfully. This is a software fix only: the VPS has not yet been upgraded, and Step 7 remains IN PROGRESS pending live WSS quote confirmation, scan/latency gates, restart and backup restore checks, and the 24–72-hour soak. Paper-only controls remain unchanged; live orders remain unavailable.
