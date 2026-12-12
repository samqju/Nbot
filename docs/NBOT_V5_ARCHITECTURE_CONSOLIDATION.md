# Nbot architecture consolidation review — 2026-12-11

Status: **review completed; consolidation policy established; no runtime cutover performed**.
Branch: `work/v5-governance-lifecycle`, PR #51. This document is a source-architecture review, not proof of current VPS process state.

## Executive finding

Nbot currently contains multiple generations side by side. V5 has been added as a separate research namespace, but it has not replaced or been connected to the existing application runtime. This is a useful safety boundary, but it leaves the repository complex and makes it easy to confuse prototypes, legacy operational components and the intended V5 path.

The correct action is **controlled isolation and staged retirement**, not bulk deletion. V3/V4 runtime files, deployed services, databases, credentials, models and trade history must remain untouched until a separately reviewed cutover proves the replacement and a backup/rollback plan is accepted.

## What the repository proves

1. The current application entry points are still legacy:
   - `run_observation.py` builds the canonical `ObservationWorker`, describes itself as the V3 Observation worker, and starts the legacy collector/two-tier research path.
   - `run_observation_control.py` is the V3.8 control plane. It exposes a `v4` paper-selection option and instantiates `V4ChampionSource` / `V4PaperOperator`.
   - `nbot/observation/__init__.py` exports the legacy Observation database, worker and collector interfaces; it does not export or initialize the V5 pipeline.
2. The V5 modules are separate files under `nbot/observation/v5_*`. They declare research-only/no-order-authority boundaries and do not get imported by those application entry points.
3. The branch adds 21 V5 modules to the 70 files already in `nbot/observation`; it removes no legacy module. The PR changes no V3/V4 runtime source or deployment units.
4. The V5 experience path has an explicit one-cycle function, `run_v5_experience_cycle`, that sequences full-universe capture, closed candles, instrument-quality capture, preliminary screening, shortlist refresh/depth, and decision persistence. It is opt-in and does not schedule itself.
5. The experience cycle is not the whole Nbot lifecycle. Continuous quote/trade feed, durable replay across restarts, funding-backed virtual outcomes, evidence-to-feature export, candidate training/evaluation, and paper probation are not joined into one unattended V5 service. The exporter still deliberately emits no training examples.

These source findings do not establish which processes are running on either VPS today. The existing V4 status in the master plan is a historical last-reported state and must be checked on the machines before any operational change.

## Canonical ownership from this review

| Area | Canonical owner for the intended V5 path | Boundary |
|---|---|---|
| Exchange universe and eligibility | `v5_universe_capture.py` | Full eligible universe and explicit exclusions/coverage; no shortlist truncation |
| Closed-candle experience | `v5_experience.py` | One explicit cycle; records every eligible symbol and both directions |
| Instrument rules and depth | `v5_market_quality_capture.py` | Rules for all eligible symbols; depth only for bounded shortlist |
| Preliminary ranking | `v5_preliminary_screen.py` | Explainable lexicographic ranking; maximum 20 unique symbols, not a quota |
| Fresh shortlist context | `v5_shortlist_refresh.py` | Fresh quote/ticker/funding/depth evidence bound to final decisions |
| Decision planning | `v5_universe_scan.py` | Pure whole-universe planning utility only; not a second capture pipeline and not currently called by the experience-cycle orchestrator |
| Directional setup evaluation | `v5_selection.py` | Reusable frozen setup/stop evaluation; its legacy 100-position capacity constant is not the final V5 shortlist limit. The operational shortlist limit is enforced by the preliminary screen (20). |
| Primary virtual trade | `v5_virtual_trade.py` + `v5_paired_exits.py` | Separate from counterfactual rejected-opportunity research; externally supplied paired ticks only |
| Market feed and replay | `v5_binance_wss.py` + `v5_replay_journal.py` | Read-only feed adapter and immutable event journal; not yet connected to a durable, scheduled primary trade runtime |
| Funding and maturity | `v5_funding_capture.py` + `v5_label_maturity.py` | Exact capture/proof and maturity gates; never assume missing funding is zero |
| Rejected-opportunity sample and replay | `v5_shadow_sampling.py`, `v5_shadow_sample_store.py`, `v5_shadow_replay.py` | Persisted stratified sample plus isolated quote-anchored diagnostic replay; no fees-adjusted labels or order authority |
| Retrospective counterfactuals | `v5_counterfactual_policy.py`, `v5_counterfactual_policy_simulator.py`, `v5_counterfactual_policy_outcomes.py` | Uniform all-decision gross OHLC diagnostics; not fills, net labels or actual trade outcomes |
| Evidence export | `v5_evidence_export.py` | Read-only lineage audit; no training rows until point-in-time features, verified after-cost labels and population coverage exist |
| Candidate build/evaluation | `v5_candidate_factory.py` | Offline candidate artifact and unseen-data evaluation; no live/paper authority |
| Lifecycle permission record | `v5_governance.py` | Separate append-only governance state; records decisions but cannot grant exchange order capability |

## Overlap and retirement decisions

The following are parallel implementations or historical stages, not all parts of one production pipeline:

- `v5_selection.py` supplies setup evaluation. `v5_preliminary_screen.py` performs cross-market shortlist ranking. `v5_universe_scan.py` is a pure scan-plan utility. Keep these responsibilities distinct; do not let their different capacity constants become competing definitions of the 20-symbol limit.
- `v5_market_quality.py` and `v5_market_quality_capture.py` represent an earlier bridge and the newer persisted capture path. The experience-cycle orchestrator uses the latter. Treat the former as compatibility/research code until tests and import references prove it can be retired.
- `v5_counterfactual_simulator.py` / `v5_counterfactual_outcomes.py` are the earlier selector-oriented gross OHLC path. The later `v5_counterfactual_policy_*` family applies one uniform policy to all directional decisions. Keep the older path clearly marked as historical comparison; do not merge their outcomes or treat either as executable fills.
- `v5_foundation.py`, `v5_experience.py`, the counterfactual ledgers, funding ledger, maturity ledger, candidate registry and governance ledger are separate stores with different evidence responsibilities. Do not collapse databases or rewrite schemas as a cosmetic cleanup.

No module is deleted by this review. A future retirement requires: (a) a repository-wide import/entry-point and test reference audit, (b) proof the module is not used by an installed service or operator workflow, (c) a replacement/rollback plan, and (d) a separate reviewed change. Legacy V3/V4 operational components are protected until an approved cutover.

## Intended lifecycle (single direction of travel)

1. **Observe:** one V5 experience cycle records the full eligible universe, complete/incomplete candle coverage, both LONG/SHORT decisions, and explicit rejects.
2. **Primary paper evidence:** only qualified decisions may enter the separate virtual-trade path; it requires contemporaneous side-correct quotes, continuous trade evidence, funding coverage and durable replay. It is not yet an unattended service.
3. **Rejected-opportunity research:** persist the sample manifest against the exact decision batch, then run a separate quote-anchored shadow replay. A sample is diagnostic only until weighting and population coverage are justified.
4. **Evidence qualification:** reconcile exact decision, feature, entry, exit, fee, funding, maturity and clock lineage. Missing or ambiguous evidence remains unscorable.
5. **Learning:** only the verified point-in-time exporter may build the frozen dataset. Rejected/no-entry rows remain visible; they are not silently dropped or called losses.
6. **Evaluation:** candidate evaluation uses distinct, chronological, purged unseen data and fixed baselines.
7. **Paper probation:** forward paper is a separate stage and portfolio, after offline evaluation passes.
8. **Human decision:** only explicit human approval can authorise a specific model version and scope. Monitoring may warn/suspend; replacement repeats evaluation and probation and needs fresh approval.

## Next implementation order

1. Finish the architecture dependency/reference map and classify unused V5 prototypes. Do not delete legacy files.
2. [Completed in this branch] Persist the rejected-sample manifest in an append-only ledger, recomputed from and bound to the exact persisted decision batch and context links.
3. [Implemented as a caller-driven research engine] Replay sampled rejected opportunities using post-decision paired quotes/trades, exact funding proof and a separate immutable outcome ledger. The sampler now reserves capacity for primary-tracked symbols inside one shared 20-symbol maximum. The feed manager/checkpoint integration remains outstanding.
4. Connect primary and shadow V5 paths to one supervised read-only quote/trade feed, replay checkpoints and funding proof, with restart/gap/resource tests.
5. Build the point-in-time feature and after-cost label exporter, including population coverage and sampling rules.
6. Only then consider unattended scheduling and a V5 runtime entry point. Before that, run controlled read-only REST/WebSocket smoke tests and resource tests.
7. Before any cutover, inspect both VPSs, preserve databases and active positions, verify backups, review V6/V7 for safety interactions, and obtain separate approval. Do not merge or deploy as part of this work.

## Non-negotiable safety boundary

- No merge, deployment, service restart, database migration, database deletion, credential change, paper/live activation or exchange order is authorised by this review.
- V3/V4 remain operationally protected. V6/V7 remain untouched pending a later pre-release audit.
- No historical OHLC path is upgraded into a verified fill. No missing quote, funding, event or population coverage is imputed.
- V5 remains research-only with no order authority.


## Dependency and entry-point audit — 2026-12-11

This section records direct source imports inspected on the PR branch. It is a static Python dependency map, not a runtime trace or proof of deployment state.

### Main dependency paths

- **Observation cycle:** `v5_experience` uses `v5_universe_capture`, `v5_market_quality_capture`, and `v5_selection`; it imports `v5_preliminary_screen` and `v5_shortlist_refresh` locally when the cycle is invoked. The preliminary screen itself imports `CandleBatch` and `LOOKBACK` from `v5_experience`. This is a delayed two-way module dependency. It currently works under the tested import/call paths, but it is a refactoring seam: move shared data contracts to a small neutral contracts module before attempting to simplify either side.
- **Market quality:** `v5_market_quality_capture` calls the parser in `v5_market_quality`; the latter also contains the earlier public capture bridge. Do not retire `v5_market_quality.py` while the newer capture module imports its parser.
- **Decision primitives:** `v5_preliminary_screen`, `v5_universe_scan`, `v5_market_quality*`, `v5_shortlist_refresh`, and `v5_virtual_trade` all depend on `v5_selection` types or helpers. Treat `v5_selection.py` as a shared domain module, not a duplicate scanner.
- **Primary paper path:** `v5_virtual_trade` depends on `v5_experience.DecisionRecord`, `v5_foundation`, `v5_paired_exits`, `v5_selection.Instrument`, and `v5_replay_journal`. The WebSocket adapter `v5_binance_wss` emits the paired-tick/gap events consumed by the virtual-trade engine; it is not automatically started by the application entry points.
- **Replay:** `v5_replay_journal` persists `PairedTick` events from `v5_paired_exits`; `v5_binance_wss` also imports that event contract. This makes `v5_paired_exits` a shared event-contract dependency, not just an exit-policy implementation.
- **Funding:** `v5_funding_capture` imports `FundingCoverageProof` from `v5_virtual_trade`, while the virtual-trade funding operation loads funding-capture functions locally. This is another delayed two-way dependency. It should be untangled by moving the proof data contract to a neutral module before a runtime integration.
- **Evidence and learning:** `v5_evidence_export` and `v5_label_maturity` read and verify separate ledgers rather than forming a single runtime pipeline. `v5_candidate_factory` optionally connects to `v5_governance`; neither module is wired to the legacy application entry points. `v5_shadow_sampling` consumes the `DecisionBatch` contract from `v5_experience` and remains a planner only.
- **Retrospective research:** the older selector-oriented counterfactual path and the uniform all-decision policy path remain separate. Keep their output stores and semantics separate; no evidence from either path is a verified marketable fill.

### Retirement classification from inspected references

| Component | Current classification | Safe action now |
|---|---|---|
| `v5_selection.py` | Shared core contracts and setup logic | Retain |
| `v5_market_quality.py` | Parser dependency of persisted market-quality capture; older bridge also present | Retain; consider extracting parser before retirement |
| `v5_universe_scan.py` | Pure scan-plan helper; not used by the experience-cycle orchestrator found in this audit | Isolate as optional research utility; do not delete until repository-wide tests/imports are checked |
| `v5_counterfactual_simulator.py` and `v5_counterfactual_outcomes.py` | Earlier selector-oriented comparison path | Mark historical; retain data and tests |
| `v5_counterfactual_policy_*.py` | Uniform all-decision retrospective diagnostic path | Retain as the canonical OHLC diagnostic family, still gross-only |
| `v5_binance_wss.py`, `v5_replay_journal.py`, `v5_virtual_trade.py`, `v5_funding_capture.py` | Separate primary-paper building blocks, not yet an unattended service | Retain; integration is still required |
| `v5_shadow_sampling.py` | Rejected-opportunity sampling planner only | Retain; persistence/replay are pending |

### Integration blockers confirmed

1. `run_observation.py` and `run_observation_control.py` still construct legacy observation/control services. The inspected entry points do not import the V5 experience cycle, feed, replay, funding, evidence export or candidate lifecycle.
2. `nbot/observation/__init__.py` continues to export legacy interfaces and does not expose a V5 runtime service.
3. The experience cycle is callable as one explicit cycle, but no scheduler, restart supervisor, durable feed-to-engine orchestration or resource guard is wired around the complete lifecycle.
4. The primary paper path and rejected-opportunity shadow path are not one integrated stream manager. Any future manager must enforce a combined 20-unique-symbol subscription budget and keep the two evidence populations distinct.
5. The evidence exporter currently emits no training examples. Point-in-time feature reconstruction, verified after-cost counterfactual outcomes, population coverage and statistically justified sample weighting remain hard blockers to model training on real V5 experience.

### Next safe implementation

Before any retirement, extract the shared data contracts that currently create delayed two-way imports (experience/preliminary-screen and virtual-trade/funding), then add import-order tests and end-to-end cycle tests. Do not remove a module based only on a lack of direct imports: tests, dynamic imports, CLI use, persisted database formats and operator workflows also count as dependencies. No runtime file, service, database or legacy component was changed by this audit.


## Rejected-opportunity quote replay milestone — 2026-12-12

The branch now contains an isolated `v5_shadow_replay.py` engine and a separate append-only outcome ledger. It accepts only sampled rejected decision rows from the durable sample ledger. The first valid paired event at or after decision time anchors a hypothetical entry; LONG enters at ask and exits at bid, while SHORT enters at bid and exits at ask. A frozen decision stop and 2R target are used for diagnostic exit classification. Aggregate-trade continuity, timestamp order, quote freshness and source digests are checked; disconnects and gaps invalidate the path.

A gross-only R observation is emitted only when a digest-verified funding capture exactly covers the observed entry-to-exit interval. It is not a real exchange fill, does not include modeled fees/slippage, does not produce a training label, and does not qualify for model training. The sampler now treats primary-tracked symbols as already occupying slots in the combined 20-symbol stream budget.

This is not yet connected to a supervised shared feed manager or restart checkpoint service. The engine is explicitly caller-driven and no live service, scheduler, exchange order or primary virtual-trade path is activated by this change.


## Shared feed coordination — 2026-12-12

The new `v5_supervised_feed.py` coordinator uses the existing read-only `v5_binance_wss.py` adapter as the sole source for the combined primary/shadow active-symbol set. It fans each paired tick into both research engines and every gap/disconnect into both invalidation paths. It enforces coverage by a fixed subscription set and fails closed if active symbols change beyond that set. Primary recovery must be checked before coordinator construction.

This is a first integration step, not a complete production feed service: the coordinator is explicit/caller-run, does not yet dynamically rotate subscriptions, and does not yet persist shadow replay checkpoints. On restart, shadow paths must be invalidated until durable shadow event journaling and deterministic recovery are implemented. No feed scheduler, exchange orders, or live authority is enabled.
