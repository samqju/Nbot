# V5 Integration Execution Charter

**Status:** Active execution plan  
**Repository:** `samqju/Nbot`  
**Working branch:** `work/v5-governance-lifecycle`  
**Pull request:** [#51](https://github.com/samqju/Nbot/pull/51) (draft; never merge or deploy without separate approval)  
**Last reviewed baseline:** `f26141783d25b4128d446893d71c6caf796a1a3d`  
**Purpose:** Keep implementation focused on a working, testable Nbot system rather than accumulating disconnected modules.

---

## 1. Mission and definition of progress

The goal is not to maximize the number of V5 files, tests, or architectural documents. The goal is to deliver one understandable, integrated, research-only system that can:

1. Observe the eligible Binance USD-M USDT futures market.
2. Select up to 20 unique opportunities (20 is a hard maximum, never a quota).
3. Preserve decision-time context for selected and rejected opportunities.
4. Run controlled virtual trades and record their outcomes with costs and funding evidence.
5. Build leakage-safe datasets from verified evidence.
6. Generate and independently evaluate candidate models.
7. Run forward paper probation before any human-authorised live consideration.
8. Monitor any later-authorised model and suspend it safely if performance or risk deteriorates.

A component is not considered delivered merely because its class exists or its unit tests pass. It must be connected to the canonical workflow, have an explicit owner, and be covered by integration tests.

## 2. Immediate change in working method

### Freeze scope expansion

Until the first integrated vertical slice is working:

- Do not add new standalone modules, frameworks, services, abstractions, or strategy families unless the integration audit proves an essential gap that cannot reasonably be filled by existing code.
- Do not add another layer that duplicates an existing ledger, feed, scheduler, coordinator, or lifecycle owner.
- Prefer connecting, simplifying, or deleting genuinely redundant code over creating another parallel implementation.
- Every proposed new file must state: the concrete requirement it satisfies, why existing code cannot satisfy it, who calls it, how it is tested, and what it replaces (if anything).
- If those questions cannot be answered clearly, do not add the file.

This is a scope freeze, not a ban on necessary bug fixes or integration code.

### Work in small, verifiable milestones

For each milestone:

1. Inspect the existing implementation and its callers before editing.
2. State the exact end-to-end behaviour being completed.
3. Make the smallest safe change.
4. Add focused unit tests and at least one integration test across the real component boundary.
5. Run targeted tests, then the full regression suite.
6. Inspect failures and fix root causes; do not hide, skip, weaken, or delete valid tests to obtain a pass.
7. Record the commit, test command, test count, result, and remaining limitations here.
8. Move on only when the acceptance criteria pass on the exact branch head being reported.

Do not repeatedly rerun unchanged tests without a reason. Do not claim a milestone is complete from an earlier commit's green CI.

## 3. Canonical end-to-end workflow

The intended production architecture is one pipeline with clearly separated responsibilities:

```text
Exchange public market data
        |
        v
One canonical universe snapshot / eligibility check
        |
        v
One canonical screening and ranking decision
        |
        +----> Persist selected AND rejected decisions + point-in-time context
        |
        +----> Up to 20 unique symbols across the combined active feed budget
                         |
                         v
              One supervised read-only market feed
                         |
             +-----------+-----------+
             |                       |
             v                       v
       Primary virtual          Rejected-opportunity
       trade research           shadow research
             |                       |
             +-----------+-----------+
                         |
                         v
       Verified exits, costs, funding and evidence lineage
                         |
                         v
       Point-in-time features + mature, after-cost labels
                         |
                         v
       Candidate training -> independent unseen evaluation
                         |
                         v
       Separate forward paper probation
                         |
                         v
       Explicit human authorisation (never automatic)
                         |
                         v
       Live health/risk monitoring, suspension and human-approved replacement
```

This diagram describes the target flow, not a claim that all connections currently exist.

### Single-owner rules

- There must be one owner for the eligible universe snapshot and one owner for the maximum-20 combined subscription budget.
- There must be one canonical decision record for each symbol/side/cycle; selected and rejected dispositions must both be preserved.
- Actual virtual trades and rejected-opportunity counterfactual/shadow research are separate evidence types. Never mix them or treat an unentered opportunity as a loss.
- One supervised feed should fan out market events and feed gaps to the primary and shadow paths. Do not create a second independent feed for the same symbols.
- One canonical evidence-export boundary should decide whether an observation is eligible for training. Downstream model code must not bypass it.
- Learning, evaluation, paper probation, and live order authority remain separate. No earlier stage may grant a later stage's permission.

## 4. Execution order and acceptance gates

### Gate 0 — Repository and runtime inventory (do this before more feature work)

**Objective:** Determine what actually runs, what is merely a library, what is duplicated, and what is obsolete.

Required work:

- Trace application entry points, service/CLI commands, schedulers, feed startup, database paths, and runtime configuration.
- Trace callers and data flow for every V5 module already added.
- Identify legacy V3/V4 components still imported or invoked by running paths.
- Identify duplicate implementations and overlapping ledgers.
- Build a concise dependency map: entry point -> component -> store -> downstream consumer.
- Mark each component as: canonical candidate, supporting library, historical/legacy, duplicate, or unused/unverified.
- Do not delete a legacy file based only on its age, name, or apparent similarity. Prove it has no active callers and identify data/config migration implications first.
- Do not modify deployed services, existing databases, private configuration, credentials, or trade history.

**Pass condition:** A checked-in inventory names the actual runtime entry point(s), canonical components, active legacy dependencies, disconnected V5 modules, and safe consolidation candidates. Any uncertainty is explicitly marked.

### Gate 1 — One integrated observation-to-paper-trade vertical slice

**Objective:** Make the core research cycle work end to end using existing components wherever possible.

Required behaviour:

1. Obtain a complete eligible-universe snapshot or explicitly mark the cycle incomplete. Never silently call partial coverage a full-market scan.
2. Produce one two-sided decision set, with unique symbols and a maximum of 20 active symbols.
3. Persist selected and rejected decisions with their exact decision-time context and evidence digests.
4. Start the shared read-only feed only after required recovery checks and symbol-budget validation.
5. Route paired events and every gap/disconnect to the correct research paths.
6. Create primary virtual trades only from qualified decisions; shadow replay only from durably sampled rejected decisions.
7. Persist exits and funding evidence with exact lineage. Missing/stale/gapped evidence must remain unscorable.
8. Recover safely after restart. If exact recovery cannot be proven, invalidate unfinished paths rather than reconstructing guessed state.
9. Produce an auditable cycle summary: universe coverage, decisions, selected symbols, rejects, active paths, scored/unscorable outcomes, and reasons.

**Pass condition:** An integration test exercises a complete synthetic cycle from universe input through persisted decisions, feed events, virtual/shadow outcomes, and evidence export. A restart test proves either deterministic recovery or explicit fail-closed invalidation. No exchange orders are sent.

### Gate 2 — Evidence-to-dataset pipeline

**Objective:** Convert only verified, point-in-time evidence into model-ready data.

Required behaviour:

- Implement the missing production connection from persisted V5 evidence to the frozen feature schema.
- Reconstruct features using only information available at the decision timestamp; prevent future-data leakage.
- Require complete market, entry/exit, fee/slippage, funding, accounting, and maturity lineage for after-cost labels.
- Keep rejected/non-entered decisions visible in population accounting. They are not losses and must not silently disappear.
- Do not turn gross-only shadow/counterfactual observations into training labels.
- Report coverage and exclusion reasons, including symbol, side, regime, and time distributions.
- Make dataset builds deterministic and content-addressed.

**Pass condition:** A reproducible dataset build from persisted fixtures has verified lineage, no future leakage, explicit excluded-record accounting, and a machine-checkable audit report.

### Gate 3 — Candidate generation and independent evaluation

**Objective:** Prove a candidate is better on unseen evidence, not merely that training code runs.

Required behaviour:

- Train only from Gate 2 datasets.
- Keep training, validation, and test periods chronological and purge overlapping outcome horizons.
- Compare against a simple fixed baseline and relevant regime/side breakdowns.
- Report net after-cost return, drawdown, tail/worst trade, trade count, coverage, stability, and uncertainty; do not rely on win rate alone.
- Store model artifact, feature schema, code revision, training data digest, cutoff, and evaluation evidence immutably.
- An offline evaluation pass does not start forward probation and does not grant trading authority.

**Pass condition:** Reproducible candidate training and independent evaluation on a distinct later dataset, with leakage and lineage tests and an explicit pass/fail report.

### Gate 4 — Forward paper probation and operational safeguards

**Objective:** Validate candidates prospectively under the same controlled paper process.

Required behaviour:

- Start probation only after a valid offline pass.
- Enforce minimum duration, sample size, data quality, risk and cost coverage.
- Monitor drawdown, concentration, execution assumptions, regime changes and operational health.
- Fail closed on missing or corrupted evidence.
- A paper pass is still not live permission.

**Pass condition:** A complete forward paper lifecycle is testable, including failed probation, expiry, suspension and recovery behaviour.

### Gate 5 — Human-authorised live lifecycle (future phase only)

This gate is not part of the current research implementation unless separately approved.

- Require explicit user approval for the exact candidate version, risk policy, scope and authorisation period.
- Keep live order execution disabled until the user separately approves deployment and activation.
- Monitor continuously and suspend/restrict on defined deterioration or risk breaches.
- Never automatically promote a replacement model.
- A replacement must repeat evaluation and forward probation and receive its own explicit approval.
- Preserve rollback and an emergency halt path.

**Pass condition:** Safety and governance review plus separate explicit user approval. Passing tests alone is insufficient.

## 5. Immediate next task

After committing this charter, execute **Gate 0 — Repository and runtime inventory**. Do not proceed directly to another shadow-journal feature merely because it was the last discussed technical gap. First determine whether shadow restart recovery is required for the canonical runtime path, how it should reuse the existing replay journal, and whether the current design has overlapping persistence mechanisms.

The inventory must answer these questions before code changes:

1. What exact command/service currently starts Nbot?
2. Which observation, scanner, feed and paper-trade components does that runtime call?
3. Which V5 modules are disconnected from all runtime entry points?
4. Which existing journal/store can be extended safely rather than adding another?
5. Which V3/V4 files are still live dependencies, and which are safe retirement candidates?
6. What is the smallest end-to-end cycle that can be run and audited without private credentials or orders?

## 6. Scope and safety constraints

- The working branch remains `work/v5-governance-lifecycle`; PR #51 remains draft and unmerged.
- Do not merge, deploy, start production services, alter deployed databases, or activate live trading without separate explicit approval.
- Use public/read-only market data for research tests and smoke tests unless a later separately approved plan says otherwise.
- Do not access or expose secrets. Do not put credentials or private configuration in commits or logs.
- Do not change V3/V4 runtime behaviour or delete their files/data until dependency and migration safety is established.
- Leave V6/V7 branches untouched during this consolidation. Review them only at the later release-readiness stage, before any deployment decision.
- Never claim profitability, operational readiness, full-market coverage, deterministic recovery, or live safety without direct evidence.

## 7. Required progress reporting

Every progress update to the user must be short and factual:

- **Completed:** observable behaviour now working.
- **Evidence:** exact commit and full regression result (including test count).
- **Not completed:** the next real blocker or limitation.
- **Next:** one concrete milestone, not a list of speculative enhancements.

Do not call a task complete because documentation was added, a module was created, or isolated tests passed. State whether it is unit-tested, integration-tested, full-regression-tested, and connected to the runtime.

## 8. Decision log

| Date | Decision | Reason |
|---|---|---|
| 2026-12-12 | Freeze scope expansion and switch to integration-first execution. | Prevent disconnected modules, duplicated architecture, and endless component-by-component work. |
| 2026-12-12 | Gate 0 inventory precedes further feature work. | Establish the real runtime and reuse existing components before choosing the next implementation. |
| 2026-12-12 | Keep PR #51 draft; no merge or deployment. | Research and integration are not yet complete. |

---

**Execution rule:** When uncertain, inspect and connect existing code before adding anything. The measure of progress is a verified end-to-end Nbot workflow, not the size of the codebase.


## 9. Gate 0 — Runtime inventory findings (2026-12-12)

**Inventory status:** Initial source-level trace completed for the checked-in service templates, installers, main Python entry points, observation configuration, and V4 runner scripts. This is a repository source audit, not a live VPS inspection. It does not prove which units are currently enabled on any deployed machine.

### 9.1 Actual checked-in runtime entry points

| Role / function | Service or trigger | Command | What it starts |
|---|---|---|---|
| Observation collector (base) | `nbot-observation-live.service` | `run_observation.py --profile live-paper` | V3 `ObservationWorker`, public Binance client, `EvidenceDatabase`, runtime lock, and (when enabled by `NBOT_TWO_TIER_RESEARCH`, default `1`) `LiveTwoTierResearchSupervisor`. |
| V3 research epoch (base timer) | `nbot-research-epoch.timer` -> oneshot | `nbot_admin.py research-epoch-run --prune-raw` | Existing V3 epoch/research controller against the Observation database. |
| Execution (separate VPS role) | `nbot-execution-live-paper.service` | `run_execution.py --profile live-paper` | Existing V3.8 LIVE_PAPER execution worker and its paper/execution lifecycle. This is a separate runtime from Observation. |
| Observation control (optional) | testnet / live-paper / live-trade control services | `run_observation.py --control-api ...` or `run_observation_control.py ...` | Existing recommendation/control plane. The standalone control runner can select mechanical, learned or V4 recommendation sources; it does not start an ObservationWorker. |
| Challenger transition recovery (optional) | `nbot-challenger-cycle.service` | `nbot_admin.py challenger-cycle` | Existing V3.9 challenger transition/recovery. |
| V4 research (optional) | `nbot-v4-research.service` | `deploy/observation/run_v4_research.py` | `V4ResearchFactory` against the same profile-configured `EvidenceDatabase`. |
| V4 training (optional) | `nbot-v4-training.timer` -> oneshot | `deploy/observation/run_v4_training.py` | `V4GenerationTrainer`. |
| V4 paper contest (optional) | `nbot-v4-paper-contest.service` | `deploy/observation/run_v4_paper_contest.py` | `V4PaperContest` against the profile-configured `EvidenceDatabase`. |

The Observation installer declares four base units: collector, research epoch service, research epoch timer, and observer target. It declares the control/challenger/V4 units as optional. The Execution installer separately renders the LIVE_PAPER Execution service. The checked-in README describes the two-VPS Observation/Execution arrangement.

### 9.2 Existing storage and configuration

- Observation profile configuration pins LIVE to `data/observation/live/observer.db` and TESTNET to `data/observation/testnet/observer.db`.
- V3 collector, V3 research epoch and the inspected V4 research/paper runners construct the existing profile-configured `EvidenceDatabase`; V4 is therefore an extension over the existing Observation evidence database, not a separate V5 runtime.
- V5 modules introduce their own purpose-specific SQLite ledgers/stores. They are not currently wired into the V3 `EvidenceDatabase` lifecycle by the inspected runtime entry points.
- Do not point V5 stores at existing production paths, migrate data, or share a database file until transaction, locking, backup, retention and ownership contracts are explicitly reviewed.

### 9.3 V5 connection status

The branch tree contains 31 `nbot/observation/v5_*.py` modules and corresponding focused tests. The inspected operational entry points (`run_observation.py`, `run_execution.py`, `run_observation_control.py`, `nbot_admin.py`, the Observation installer and the V4 runner scripts) contain no V5 module imports or V5 lifecycle startup.

The V5 feed, universe capture, scanner, experience capture, quality capture, shortlist refresh, virtual trade, shadow sample/replay, funding capture, evidence export, candidate factory and governance components therefore remain opt-in library code at this point. Their individual tests do not establish that any deployed or normal application command invokes them.

**Important audit boundary:** This conclusion is proven for the inspected entry points and service templates. A complete repository-wide static/dynamic caller audit (including indirect imports, plugin/CLI dispatch, scripts and tests) remains to be completed before classifying individual V5 files as unused or safe to remove. No file is authorised for deletion by this preliminary inventory.

### 9.4 Initial dependency map

```text
Observation systemd target
  ├─ run_observation.py --profile live-paper
  │    ├─ ObservationWorker
  │    ├─ EvidenceDatabase (data/observation/live/observer.db)
  │    └─ LiveTwoTierResearchSupervisor (default enabled by env)
  ├─ nbot-research-epoch.timer
  │    └─ nbot_admin.py research-epoch-run --prune-raw
  │         └─ existing V3 research/epoch + EvidenceDatabase
  ├─ optional V3 control / challenger services
  └─ optional V4 services
       ├─ V4ResearchFactory + EvidenceDatabase
       ├─ V4GenerationTrainer
       └─ V4PaperContest + EvidenceDatabase

Execution systemd service (separate role)
  └─ run_execution.py --profile live-paper
       └─ existing V3.8 paper execution lifecycle

V5 library + V5-specific stores + V5 tests
  └─ no connection found in the inspected normal runtime entry points
```

### 9.5 Gate 0 answers and decisions

1. **What starts Nbot?** The checked-in deployment architecture has separate Observation and Execution roles. Observation starts through `run_observation.py`; research is also triggered by the 15-minute `nbot_admin.py research-epoch-run` timer. LIVE_PAPER Execution starts through `run_execution.py`. The actual enabled units on a live VPS are not visible from repository access and have not been queried.
2. **Which observation/scanner/feed/paper components run?** The inspected base collector runs V3 `ObservationWorker` and optionally V3 `LiveTwoTierResearchSupervisor`. The Execution service uses the existing V3.8 execution path. The V5 scanner, V5 WebSocket feed and V5 paper engines are not called by these entry points.
3. **Which V5 modules are disconnected?** The inspected runtime entry points do not import V5 modules. Treat the entire V5 module set as disconnected from normal runtime until a repository-wide caller audit proves otherwise.
4. **Which journal/store should be reused?** V5 currently has distinct replay, foundation, funding, shadow and governance stores. No safe single-store replacement decision can be made yet. First inspect the exact event schemas, transaction guarantees, recovery semantics and data ownership. In particular, do not assume the primary replay journal can safely represent shadow replay state without a schema/identity review.
5. **Which V3/V4 files can be retired?** None identified as safe to delete in this pass. V3 base services are explicitly part of the checked-in installation; V4 is optional but has service templates, installers, and runner dependencies. Optional does not mean unused or safe to remove.
6. **Smallest safe end-to-end cycle?** Build an isolated, synthetic, research-only vertical slice that invokes existing V5 pure planners and append-only stores explicitly in a test harness, using synthetic market snapshots/events and temporary test databases. It must not start systemd, touch production paths, read private credentials, or send orders. Before making that the production integration design, finish the caller/store audit and decide whether the existing V3 runtime is to be replaced, bridged, or left as a separate legacy service during the V5 transition.

### 9.6 Next Gate 0 work (still required)

- Complete a branch-wide import/caller audit for all `v5_*.py` files and all current service/CLI launchers. Separate real runtime callers from tests, docs and development scripts.
- Inspect the V5 store/journal schemas side by side and document which records overlap, which are authoritative, and which can be retired only after migration.
- Trace the exact V3-to-Execution communication/data contract before deciding whether V5 should replace Observation, coexist behind a controlled adapter, or remain a standalone research runner during transition.
- Add the verified inventory and dependency map to this charter before Gate 0 is declared passed.

**Gate 0 is not yet passed.** The runtime trace is a useful partial finding, but the full caller/store audit and transition decision remain outstanding. No implementation or deletion work should begin until those items are resolved.


## 10. Gate 0 — Final disposition and architecture decisions

**<GATE 0 COMPLETE — SOURCE-LEVEL REPOSITORY INVENTORY>**

Gate 0 is complete for the repository-controlled design decisions required before implementation. The checked-in systemd templates/installers, primary runtime launchers, V3 Observation/Execution boundary, V4 runner entry points, V3 database schema, V5 module dependency edges and V5 persistence boundaries have been inspected. This completion is deliberately limited to source-level repository evidence; it is not a claim about the currently enabled services or files on either VPS.

### 10.1 Confirmed runtime boundary

- Observation and Execution are separate machine roles and separate services.
- Observation's base collector is `run_observation.py --profile live-paper`; it constructs the V3 `ObservationWorker` and profile-specific `EvidenceDatabase`. Its V3 two-tier supervisor is enabled by default unless `NBOT_TWO_TIER_RESEARCH=0`.
- The base 15-minute research timer invokes `nbot_admin.py research-epoch-run --prune-raw`.
- Execution's LIVE_PAPER service invokes `run_execution.py --profile live-paper`.
- Observation-to-Execution proposals/outcomes cross the existing authenticated V3 control protocol (`ObservationControlServer` / `RemoteObservationClient`, `nbot/communication/*`). Execution remains the owner of exchange, risk, entry and position state. The V3.8 adapter captures Execution-owned quotes before entry; it does not make Observation a position-management dependency.
- V4 research, training and paper contest are optional Observation-side processes. They are not the V5 runtime.
- No V5 imports or startup calls were found in the inspected production launchers, service templates, V3 CLI and V4 runners. V5 is not a production runtime today.

### 10.2 V5 internal dependency and persistence map

The V5 implementation is a connected research library, not 31 independent runnable services. The inspected direct dependencies include:

- Universe and market capture -> selection/instrument rules -> experience capture and preliminary screening -> shortlist refresh.
- Experience decisions -> virtual trade engine -> foundation evidence store and primary replay journal; paired-exit policies produce the three paired outcomes.
- Funding capture -> funding coverage proof -> virtual trade accounting/outcome finalisation.
- Rejected-opportunity sampling -> durable shadow sample store -> quote-anchored shadow replay -> separate shadow replay outcome store.
- Counterfactual capture/simulation -> counterfactual outcome stores; the all-decision policy outcome path is separately persisted and audited.
- Evidence export reads the relevant experience, virtual trade, funding, counterfactual and maturity evidence. Candidate factory consumes a validated dataset and records artifacts/evaluations separately; governance records lifecycle transitions separately.
- Supervised feed routes the same paired market events to primary and shadow engines. It is a caller-started coordinator, not a systemd service or scheduler.

The V5 SQLite stores are intentionally separated by evidence ownership and append-only lifecycle. The audit found separate stores for universe, quality, experience, preliminary screening, foundation/trades, primary replay, funding, counterfactual outcomes, counterfactual policy outcomes, label maturity, shadow samples, shadow replay, candidate artifacts/evaluations and governance. They are not interchangeable journals.

### 10.3 Storage overlap and reuse decisions

The V3 `EvidenceDatabase` owns `market_events`, `candles_5m`, `market_snapshots`, `event_provenance`, `universe_membership`, `source_captures`, collection attempts and funding history. It is the existing V3 market-evidence database and is referenced by the V3 collector, research epoch and V4 processes.

V5 stores richer point-in-time capture and decision provenance in purpose-specific append-only tables. There is overlap in *subject matter* (market candles, universe membership, market/funding observations), but not a proven drop-in schema or equivalent completeness contract. V3's database has update/retention/epoch semantics that differ from V5's evidence ledgers. Therefore:

1. Keep V3 `EvidenceDatabase` and its databases untouched during V5 research integration.
2. Keep V5's dedicated append-only stores separate for the first integrated vertical slice; use isolated temporary paths in tests and a dedicated V5 data directory in any future explicitly approved deployment.
3. Do not consolidate stores merely to reduce file count. A store may be merged only after a written field-level mapping, transaction/atomicity review, immutability review, migration/rollback plan and regression coverage.
4. Reuse V5's existing `V5ReplayJournal` for primary virtual-trade restart recovery. Do not create a second primary journal.
5. Keep shadow replay outcomes separate from primary trade outcomes. The shadow replay store currently persists results but not a restartable event checkpoint/journal; the primary replay journal is not a safe substitute without a separately designed identity and recovery contract. Shadow restart recovery remains a later required integration task.
6. V3 `DecisionLedger` and `ExecutionDurableStore` serve existing V3 decision/execution responsibilities; they are not V5 trade evidence stores and must not be repurposed as such.
7. Existing V3 WSS transport/state and V5 Binance WSS feed are distinct consumers/contracts. The V5 supervised feed should own the V5 research stream; do not silently multiplex it into V3 runtime state.

### 10.4 Transition decision: coexist, isolate, then evaluate cutover

The chosen migration strategy is **coexistence with a separately isolated V5 research lane**:

- V3 Observation and Execution remain unchanged and continue to own the existing deployed workflow until a separate release decision.
- V5 is integrated first as an explicitly invoked, research-only vertical slice with its own stores and read-only market-data access. It has no connection to the V3 Execution proposal protocol and no route to order authority.
- The V5 research lane must demonstrate a complete, restart-auditable observation-to-virtual-trade-to-evidence path before any discussion of replacing V3 collection/research services.
- Candidate generation/evaluation and forward paper probation remain later gates. A candidate pass cannot activate the V3 proposal protocol or live trading.
- Any future V3-to-V5 data adapter must be read-only and explicit. Any future Execution integration requires a separate architecture/security review and explicit user approval; it is not part of Gate 1.

This decision avoids a risky big-bang replacement, avoids running two competing execution authorities, and avoids modifying V3 data or operational services while V5 is still being proven.

### 10.5 Retirement / deletion decisions

No V3 or V4 runtime file is approved for deletion by Gate 0. V3 base services are current deployment dependencies. V4 is optional but has its own service templates, installer declarations, runner scripts and data consumers; optional status is not proof of safe retirement. Any later removal must be a separately reviewed change with repository-wide references, installed-unit checks supplied by the operator, data ownership/retention checks and a rollback plan. V6/V7 branches remain out of scope.

### 10.6 Audit limitations and evidence boundary

- This is a source-code and deployment-template audit of the branch, not a remote VPS audit. The GitHub connection does not expose the actual systemd enabled/active state, installed checkout SHA, environment values, database paths or running processes. No claim is made about what is currently running on the user's machines.
- GitHub code-search results for the PR branch were unavailable because the search index covers the default branch, while V5 exists on this working branch. The audit therefore traced all known checked-in production launchers/service templates and inspected the V5 internal dependency/store boundaries directly. It does not claim a machine-verified proof that no out-of-repository script or manually invoked Python caller exists.
- Before deployment/cutover, a read-only VPS inventory of active/enabled systemd units, installed Git SHA, process command lines and configured data paths is mandatory. This requires separate access/approval and is not necessary to begin an isolated Gate 1 test harness.
- No source files, runtime services, production databases, secrets, V6/V7 branches or deployment configuration were changed during Gate 0.

### 10.7 Gate 0 exit checklist

- [x] Identify checked-in Observation and Execution launchers and base/optional services.
- [x] Trace the existing V3 Observation-to-Execution communication boundary.
- [x] Identify V3/V4 runtime consumers and their shared V3 evidence database.
- [x] Inspect V5 internal module dependencies and identify the distinct evidence stores.
- [x] Decide which existing journals/stores are reused versus kept separate.
- [x] Decide the safe V3-to-V5 transition approach.
- [x] Record deletion/retirement constraints.
- [x] Record what cannot be established without read-only access to the actual VPS.
- [x] Define Gate 1 boundary: isolated, research-only, synthetic-first vertical slice; no production database, systemd activation, Execution bridge or order authority.

**Gate 0 exit decision: PASS.** The repository-level inventory is sufficiently complete to make the next integration design decision without guessing. The unverified VPS state is an explicit pre-deployment check, not a blocker to isolated Gate 1 development.

## 11. Gate 1 entry contract — integration before expansion

The next task is to design and implement one thin, explicitly invoked V5 research cycle by wiring existing components only. It must demonstrate, in a temporary test environment, this sequence:

1. Capture/validate one complete synthetic eligible universe snapshot.
2. Produce a two-sided decision batch and record selected and rejected opportunities.
3. Persist the exact decision batch and point-in-time context links.
4. Feed a deterministic paired-event stream through the existing supervised feed to primary and (where applicable) shadow paths.
5. Finalise virtual outcomes only when quote, continuity and funding evidence requirements are satisfied.
6. Export an audit report that explains complete, blocked and unscorable records without emitting unsupported training labels.
7. Reopen the stores and verify persisted lineage/recovery; explicitly report the shadow restart limitation rather than masking it.

No new module is presumed necessary. Prefer an integration test/harness and a small caller over a new service framework. Any proposed new production entry point must have a named operator, explicit opt-in, safe shutdown, restart semantics, resource bounds, status reporting, and tests. Do not add candidate training to this first vertical slice. Do not touch V3 runtime or production data. Do not implement live trading.
