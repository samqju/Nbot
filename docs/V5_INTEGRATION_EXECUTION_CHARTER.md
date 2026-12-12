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
