# Nbot V5 governance lifecycle (isolated development branch)

Status: design and isolated governance foundation. This is not deployed and grants no exchange order authority.

## Purpose

Keep market observation, experience collection, candidate training, candidate evaluation, paper probation, human live authorisation, and live monitoring as separate evidence stages. A model never approves itself.

## Lifecycle

1. Observe the complete eligible USDT perpetual universe. Record the universe snapshot and exclusions for every scan. Rank valid opportunities and select at most 20 unique symbol/side opportunities. Twenty is a capacity limit, never a quota.
2. Record selected and rejected decisions with frozen decision-time context. Do not mix observations, hypothetical outcomes, paper fills, testnet fills, and live fills.
3. Train a versioned candidate from a frozen training dataset. Record dataset digest, feature contract, code revision and model artifact digest.
4. Evaluate on chronological, purged, genuinely unseen data. Compare with a fixed baseline and the current champion. Include after-cost return, drawdown, tail loss, trade count, independent market events, regime coverage, calibration and data-quality checks. Insufficient evidence means WAIT, not PASS.
5. Run candidate paper probation on a separate forward period, with realistic fills, fees, spread, slippage and funding. Keep its paper portfolio separate from training and other candidates.
6. Produce an immutable approval packet. Human operator explicitly authorises an exact model digest, scope, risk limits and expiry. Paper promotion never implies live permission.
7. Monitor the authorised live model using actual execution outcomes. Trigger warning, entry pause or suspension on predefined degradation and safety thresholds.
8. Candidate replacement repeats the complete evaluation and paper probation. Human approval is required again. Preserve incumbent and rollback metadata. If incumbent is unsafe and no replacement is approved, halt new entries; do not silently substitute.

## Evidence boundaries

- TRAINING: frozen training data only.
- OFFLINE_EVALUATION: held-out chronological data, never fed back into training for that candidate.
- CANDIDATE_PAPER: forward simulated decisions and fills.
- LIVE: actual authorised execution outcomes.
- TESTNET: operational evidence only; never treat as live profitability evidence.

Every record carries model version, dataset/evidence digest, feature/schema version, policy version and timestamps. Any missing price/funding/cost coverage is explicitly unscorable; never impute zero.

## Safety invariants

- Default order authority is NONE.
- Candidate generation, evaluation and paper probation cannot call exchange order APIs.
- Live permission is explicit, time-bounded, model-digest-bound and scope-bound.
- Approval is revoked on expiry, digest mismatch, critical risk breach or operator revocation.
- Degradation monitoring may stop new entries automatically. It may not grant authority to a replacement.
- Position management and emergency exits remain under the independent execution risk system; model replacement must not orphan open positions.
- No migration deletes or rewrites V3/V4 evidence. V5 uses its own ledger until a separately reviewed cutover.

## Scanner cadence decision

Initial safe policy: rescan the entire eligible universe on each completed observation cycle; refresh the ranked top-20 set each cycle with deterministic tie-breaking and configurable hysteresis to avoid churn. Existing open virtual positions remain tracked to resolution; changing the selected set affects new entries only. Record every membership change and reason. This policy must be prospectively tested before activation.

## Implementation status

The existing V5 selector and immutable evidence store remain research prototypes. The opt-in capture cycle connects full eligible-universe inventory; 49 completed 5-minute candles per eligible symbol; full-universe instrument rules; deterministic two-sided preliminary screening; shortlist-only refresh of bid/ask, 24-hour quote volume and funding; immediate per-symbol depth capture; and final LONG/SHORT decision records. The shortlist is capped at 20 unique symbols and never filled to quota. Every eligible symbol retains both directional records: incomplete candle history is UNscorable; a non-shortlisted symbol is explicitly rejected; a shortlist refresh/depth failure is explicitly rejected; and only the side that won preliminary ranking can qualify. Refreshed quote/funding/depth evidence and source timestamps are digest-bound and persisted in append-only V5 ledgers.

A separate, explicit virtual-trade bridge accepts only a QUALIFIED decision plus a fresh quote/trade anchor, validated instrument rules and an explicit virtual risk budget. It sizes quantity downward to the exchange step, enforces quantity/notional/risk limits, and binds the decision, instrument, anchor and market-refresh digests into an immutable entry. A typed funding-coverage proof is required before scoring; missing/incomplete coverage produces UNSCORABLE outcomes rather than zero funding. All three exit-policy outcomes commit atomically. A new append-only V5 replay journal stores per-position bookTicker/aggTrade-derived ticks and feed-gap events in a SHA-256 hash chain, checks aggregate-trade continuity against the original entry anchor, and rejects altered/reordered evidence. The optional virtual-trade recovery path rebuilds the three-policy state by replaying verified journal events after restart; when no journal is configured, the previous fail-closed unscorable recovery remains. A read-only Binance USD-M combined WebSocket adapter subscribes to bookTicker and aggTrade for at most 20 symbols, pairs each trade with a fresh prior quote, emits explicit gaps on stale/missing quotes and reconnects, and can be run only through an explicit async call. It has no credentials or order authority. This remains prototype code: it has not yet passed latest-head CI, has not been run against the live exchange, has no operational scheduler, and is not deployed or connected to the existing collector, trainer, paper engine or Execution process.

## Acceptance before any operational cutover

- Prove complete eligible-universe coverage and capture all exclusions.
- Verify time alignment, point-in-time instrument rules and depth data.
- Demonstrate immutable experience lineage and leakage-resistant labels.
- Validate model metrics and sample-size gates prospectively.
- Run forward candidate paper contests with independent portfolios.
- Test authorisation expiry, revocation, risk trips, replacement, rollback and restart recovery.
- Run full regression suite and operational parity tests.
- Back up databases consistently; deploy only after separate explicit review. Never enable real trading as part of this branch.


## Funding settlement capture and scoring boundary

V5 now has a read-only funding-history adapter that uses the existing credential-free Binance USD-M public client and its paginated `/fapi/v1/fundingRate` history reader. It captures the exact virtual-entry-to-exit horizon, binds the returned symbol-specific settlements and public server-clock observations into a SHA-256 evidence digest, and writes a separate append-only V5 funding ledger. Funding rows without a mark price, duplicate settlement timestamps, API errors, invalid rows, unavailable server time, or a window that has not closed produce an incomplete proof. The virtual-trade engine has an explicit `capture_funding_and_finalize` operation: it persists the capture first, then finalizes; incomplete coverage is recorded as UNSCORABLE, never as zero funding.

A successful empty funding-history response is retained as an empty response (zero settlement events in the queried interval), not fabricated funding data. The proof relies on the existing public client's recursive page splitting when Binance returns its 1,000-row page limit; it is evidence of a successful source query, not a cryptographic exchange attestation. This capture path is opt-in, requires a caller-supplied initialized V5 funding ledger and the existing public client, and does not schedule itself or place orders. It has not yet passed latest-head CI or been exercised against a live endpoint.


## Candidate lifecycle transition enforcement

The governance ledger now verifies each transition against the exact preceding event chain for the same candidate: offline evaluation must reference a registered candidate's model digest and a dataset digest distinct from its training digest; paper probation must reference that candidate's exact offline-pass event; paper results must belong to the same model digest and cover a period beginning no earlier than probation start and ending no later than recording time; live authorisation must reference the exact paper-pass event and matching model digest; and live health updates require an unexpired matching authorisation. Event timestamps must strictly increase, stored event payload digests are rechecked on reads, and non-finite evaluation/health metrics are rejected. A HEALTHY event clears a prior warning; SUSPENDED revokes the active authorisation and blocks reauthorising that same candidate version. A replacement must be registered as a new candidate and pass the full evaluation and paper lifecycle.

These checks strengthen the prototype state machine but do not make it a live-trading system. It still has no order authority, does not implement candidate training, and has not been through latest-head CI or independent security review.


## Candidate factory — first isolated implementation

The first V5 candidate factory now provides a deterministic, versioned LightGBM regression artifact from frozen training examples. Each example binds a decision ID, event time, label-maturity time, LONG/SHORT direction, fixed-order feature vector, after-cost net-R outcome and SHA-256 source digest. Dataset identity is content-addressed. Candidate artifacts bind the training dataset digest, feature contract, source revision, training cutoff and purge horizon; the candidate registry is a separate append-only V5 SQLite store.

Offline evaluation is a separate operation over a different dataset. It rejects overlapping or insufficiently purged chronological windows, predicts one opportunity per independent event, compares that selection against a supplied frozen baseline, and records after-cost net-R, drawdown, worst outcome, positive rate and sample coverage. A small or immature dataset returns WAIT/fails closed; it is not promoted. Explicit bridge functions can register the exact artifact and evaluation evidence in the governance ledger. They do not start paper probation, grant live authority, or place orders.

Important limitation: this is the training/evaluation core and immutable artifact registry, not yet the production evidence-to-feature exporter. The exporter must reconstruct decision-time feature vectors and labels directly from V5 experience, virtual-entry, replay and funding evidence, and must preserve rejected/non-entered opportunities as explicit non-training records until counterfactual labels are independently simulated. No V5 model has been trained on real collected experience, no offline pass has been earned, and no paper/live authority is granted by this implementation.


## Evidence export coverage audit — 2026-12-10

Added `nbot/observation/v5_evidence_export.py`, a read-only audit that walks every persisted V5 experience decision and checks decision, entry and selected-exit outcome payload digests and their cross-ledger lineage. It emits one coverage row per decision and distinguishes `NO_ENTRY`, `NO_OUTCOME`, `UNSCORABLE`, `COUNTERFACTUAL_PENDING`, and scored-but-blocked evidence. It never silently drops rejected decisions and never treats a missing outcome as a loss. The audit emits no `TrainingExample` rows yet.

The audit intentionally blocks scored trades from training for now. The candle rows do persist taker-buy base/quote volume, and the scored accounting payload contains an exit timestamp. The remaining blocker is stronger: decision records do not persist a direct per-decision reference to the exact market-refresh record used for shortlisted decisions, and the outcome digest does not expose a queryable funding-capture foreign key/proof payload. In addition, rejected/non-entered decisions have no shadow-replay outcome. These are lineage and population-coverage gaps, not missing numeric values to fill with zero. A production exporter must add explicit decision-to-market-context linkage, persist or expose verifiable funding-proof linkage, and provide counterfactual outcomes before it may claim broad-universe unbiased training coverage. Rejected/non-entered decisions remain counterfactual-pending until shadow replay is available.

The new audit is read-only, uses only explicitly supplied V5 database paths, has no scheduler, no network access, and no order authority. Its focused tests and latest-head full regression are pending.


The decision ledger now also has an append-only `decision_context_links` side table. Each decision is bound to the exact shortlist-refresh record used for its symbol, or to its source universe-snapshot record when no refresh exists. A QUALIFIED decision cannot be persisted without a corresponding shortlist-refresh record. The exporter verifies these references against the stored refresh rows and the decision digest. This is a non-destructive additive schema extension; older decisions without links remain visible and are blocked from training.


## Funding-proof linkage — 2026-12-10

The V5 evidence ledger now has an append-only `v5_outcome_funding_links` table. When the virtual engine finalizes using the persisted funding-capture workflow, it records the exact funding capture digest, proof payload and shared three-policy outcome evidence digest. The exporter can receive the funding ledger path, verify the funding capture payload digest, compare the exact proof payload, and validate the funding coverage window against the actual virtual entry and scored exit. Missing links or missing funding-ledger access remain blocked; incomplete funding proofs remain unscorable. This link is written after the immutable outcome batch, so an interruption between writes leaves a detectable missing link and does not produce a training-eligible row.

This does not resolve rejected/non-entered counterfactual outcomes or independently verified label-maturity evidence. The exporter still emits no training examples.


## Counterfactual forward-candle capture — 2026-12-10

Added `nbot/observation/v5_counterfactual_capture.py` to acquire a matured 4-hour forward candle window for every symbol represented in a frozen decision batch. The window begins at the first 5-minute boundary strictly after a caller-supplied common decision-time boundary and contains 48 completed bars. The adapter uses the existing rate-limited public Binance client, validates server/local clock agreement and horizon maturity, and records per-symbol COMPLETE/INCOMPLETE coverage in a separate append-only V5 ledger. It does not calculate entries, stops, funding, outcomes, or labels. This avoids pretending OHLC bars provide an exact intrabar fill path. A later shadow simulator must define conservative entry/exit assumptions, identify stop/target ambiguity, link funding evidence, and keep uncertain paths unscorable.


## Counterfactual shadow simulator — first implementation — 2026-12-10

Added `nbot/observation/v5_counterfactual_simulator.py` with a frozen first-future-open / fixed-2R gross-path policy. It emits one result row for every decision in the frozen batch. Non-qualified decisions remain `NOT_SELECTED_NO_ENTRY` and are never counted as losses; missing future coverage and missing/invalid stop plans remain explicit non-results. If a single OHLC candle touches both stop and target, the path is `UNSCORABLE` because intrabar ordering cannot be established. A stop gap at the bar open is marked at the worse opening reference price; target gaps are capped at the target reference price.

All simulated outcomes are gross reference-price paths only. The simulator has no bid/ask fill proof, spread, fee, slippage or funding settlement proof, and therefore labels scored paths `GROSS_ONLY_PENDING_COST_AND_FUNDING`. It emits no `TrainingExample` records and has no order authority. The as-of timestamp is verified against the captured future-candle batch, but authoritative decision-context linkage must still be enforced by the orchestration/persistence layer before operational use. This is a first research milestone, not a production-grade counterfactual exporter or a claim of unbiased training coverage.


## Durable counterfactual outcome ledger — 2026-12-10

Added `nbot/observation/v5_counterfactual_outcomes.py` as a separate append-only outcome ledger. It accepts a simulation only after verifying that the exact decision batch and future-candle batch already exist in their source ledgers. It checks every persisted decision record digest, requires and verifies the immutable per-decision point-in-time context link, validates the exact refreshed market-context record when the link is a shortlist refresh, and verifies all persisted future-candle coverage and candle rows. Each result row stores the decision digest, context-link digest and source-batch digests; one row is required for every decision, including rejected, missing-coverage and unscorable cases. Batch and row digests are rechecked on reads, exact retries are idempotent, and SQLite triggers prevent update/delete. The store emits no training examples, does not infer fees, spread, slippage or funding, and has no order authority.

This strengthens persisted lineage but does not establish realistic fills or net-of-cost labels. Universe-snapshot context links are verified as immutable references in the experience ledger; a future exporter must still verify the referenced universe source ledger and reconstruct point-in-time features. Shortlist-refresh links are checked against their exact stored symbol record. Training remains blocked.


## Counterfactual outcome coverage in the evidence exporter — 2026-12-10

The read-only evidence export audit now accepts an optional counterfactual-outcome ledger path. When supplied, it verifies each outcome batch and row digest, joins the row to the exact experience decision batch and decision digest, and requires the same persisted decision-context link digest. The export manifest now carries the counterfactual batch, candle batch, outcome digest, status and reason beside the existing actual virtual-entry/outcome evidence. Rejected decisions with `NOT_SELECTED_NO_ENTRY` remain `COUNTERFACTUAL_PENDING` and explicitly state that they are not losses. Gross-only qualified paths remain blocked pending independently verified spread, fees, slippage, funding and label maturity. No training examples are emitted.

The optional ledger is never substituted for actual virtual-trade execution evidence. The exporter reports the two evidence populations separately and refuses ambiguous duplicate counterfactual batches for the same decision batch/decision pair. This is coverage integration only; the counterfactual policy still does not simulate rejected opportunities as if they had been entered.


## Uniform all-decision counterfactual entry policy — first plan builder — 2026-12-10

Added `nbot/observation/v5_counterfactual_policy.py` as a separate retrospective policy-plan stage. Unlike the original selector-only shadow simulator, this policy applies one identical hypothetical rule to every directional decision, including rejected/non-shortlisted decisions: enter at the first future 5-minute open, anchor a one-ATR stop to the last completed decision-time candle close, and set a fixed 2R target. ATR uses the same 14-period true-range calculation as the existing V5 selector. The rule is independent of whether the original decision qualified and does not reuse the selector's stop, which may be absent for rejected records.

A plan is emitted only when both the original 49-bar decision history and the future-candle coverage are complete, ATR and prices are valid, and the first future open has not gapped through the stop. Every decision still receives a PLANNED or NO_PLAN row with decision/candle provenance digests. This is a gross reference-price research policy only: it does not prove bid/ask fills, fees, spread, slippage or funding, and it emits no training labels or orders. The plan builder is not yet wired into the durable outcome simulator; that integration and independent cost/funding coverage remain subsequent gates.


## PR #51 addendum — all-decision counterfactual gross replay — 2026-12-10

- [x] Add a separate simulator consuming the uniform all-decision one-ATR/fixed-2R plan batch; it re-derives plans from frozen decision candles and future candles before replay.
- [x] Simulate every directional decision, including rejected/non-shortlisted rows; preserve NO_PLAN, NO_OUTCOME and ambiguous stop/target paths as explicit non-loss statuses.
- [x] Persist results in a separate append-only SQLite ledger, distinct from the selector-based counterfactual ledger and actual virtual-trade evidence.
- [x] Bind rows to exact decision, plan, future-candle and immutable decision-context-link digests; verify persisted decision and future-candle source ledgers before append.
- [x] Add exact-retry idempotency, immutable update/delete triggers, digest-checked reads and no-order-authority tests.
- [ ] Full latest-head regression and adversarial review.
- [ ] Independently verified bid/ask execution costs, funding proof and label maturity remain mandatory before any result can become a training label.

The new policy simulator is a gross OHLC research path only. It does not establish that rejected opportunities were executable, does not estimate net returns, and emits no training examples.


## PR #51 addendum — uniform counterfactual outcome export integration — 2026-12-10

The read-only evidence exporter now accepts the separate all-decision policy outcome ledger. It verifies batch and row digests, decision identity/status, plan digest, and the exact immutable decision-context link before joining the policy outcome to the original experience decision. The exporter exposes the plan batch, plan digest, outcome digest, status and reason without replacing or mixing actual virtual-trade evidence or the earlier selector-based counterfactual ledger.

Both qualified and rejected decisions with a gross-only path are explicitly marked blocked pending verified bid/ask execution costs, funding coverage and label maturity. NO_PLAN and other non-scored statuses remain visible as pending/unscorable and are never converted to losses. The exporter still emits no training examples.


## PR #51 addendum — explicit label maturity proof — 2026-12-10

Added `nbot/observation/v5_label_maturity.py` as a separate, append-only proof stage for actual virtual-trade evidence. It verifies the exact immutable funding-capture row, capture digest, proof payload, symbol, full entry-to-exit coverage, and equality between persisted settlement events and the capture payload. A proof is only issued after a versioned 24-hour delay following the later of exit time and funding-capture time. The proof binds the funding capture/proof digests, market-path digest, accounting digest, trade window and maturity timestamps.

The 24-hour delay is an explicit conservative research policy, not a guarantee that Binance will never revise historical data. This stage does not create training labels, does not make gross-only OHLC counterfactuals eligible, and has no order authority. The evidence exporter is not yet wired to consume these proofs; that integration and prospective quote-based counterfactual evidence remain required.


## PR #51 addendum — maturity proof to exporter lineage — 2026-12-10

The maturity proof now carries the exact decision ID and exact persisted virtual-outcome evidence digest, alongside the accounting digest, funding-capture digest, funding-proof digest, trade entry/exit times, and Binance server-clock samples. The separate maturity ledger records the decision ID and these source references.

The read-only evidence exporter can now accept `label_maturity_path`, validate the maturity ledger and join each proof to exactly one scored virtual outcome. It checks decision identity, symbol, entry/exit times, accounting digest, funding capture/proof, and outcome evidence digest. Orphan, duplicate, mismatched, or malformed proofs are rejected. A verified maturity proof still does not make an outcome training-eligible: point-in-time feature reconstruction and complete population coverage remain outstanding. Counterfactual OHLC-only paths remain blocked from after-cost labels.


## Rejected-opportunity prospective sampling boundary

A deterministic, versioned shadow-sampling planner now selects at most 20 unique rejected-decision symbols per observation cycle, separately from symbols already tracked by primary virtual capture. It stratifies by the rejected rows' recorded market-regime labels, uses deterministic hash ranking within each stratum, and records the stratum population, selected count and inclusion probability on every eligible decision row. Both directional rows for a selected symbol share one symbol slot. Every rejected row is explicitly SAMPLED or NOT_SAMPLED; qualified and unscorable rows remain NOT_ELIGIBLE. The planner is pure and has no feed, persistence, fill, funding, label or order authority. Its inclusion probabilities are design metadata, not permission to treat the sample as an unbiased full-population training set.

Next required work is durable manifest persistence and exact decision-batch binding, followed by a separately isolated prospective quote-anchored shadow replay. Only contemporaneous fresh bid/ask and continuous trade evidence can support executable reference costs. Historical OHLC paths without such quotes remain ineligible for after-cost labels. Missing or stale quotes, feed gaps, incomplete funding and immature outcomes must remain unscorable. Sampled rejected outcomes stay diagnostic until sample-weighted training and population-coverage rules are independently designed and tested.


## Architecture ownership and legacy boundary — 2026-12-11

The canonical module ownership, entry-point findings, duplicate-stage decisions, and safe retirement rules are documented in [NBOT V5 Architecture Consolidation](NBOT_V5_ARCHITECTURE_CONSOLIDATION.md). In brief: the current application entry points remain V3/V3.8 with a V4 selection path; V5 is an isolated, opt-in research namespace and is not wired into those entry points. The single V5 one-cycle experience orchestrator is `run_v5_experience_cycle` in `v5_experience.py`, with a maximum-20 unique-symbol shortlist owned by `v5_preliminary_screen.py`. Do not remove V3/V4 files, services, databases or operator paths as a cleanup shortcut. The V5 runtime integration and full evidence-to-learning lifecycle remain incomplete.
