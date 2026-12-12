# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last verified commit:** `e833d9378d8c5f91c1eee65281e63e995bea8d3f`

## Current position

**Design preparation is complete. Runtime implementation has not started.**

The branch is intentionally a documentation-only clean foundation. Its current scope is the three governing documents:
- `V6_CLEAN_ARCHITECTURE_EXECUTION_CHARTER.md`
- `V6_BUILD_PLAYBOOK.md`
- `V6_ARCHITECTURE_DECISIONS.md`

These define the product mission, architecture boundaries, canonical record contracts, safety invariants, model-science rules, milestone gates, regression discipline, and session handoff rules.

## Source-review disposition

A comparative review examined representative market-data adapters, stream reliability, decision/outcome ledgers, chronological replay, candidate generation, paper contests, execution safety/recovery, and model-governance patterns.

**Decision:** implement the V6 runtime from the documented contracts rather than copying a complete existing code tree or importing modules wholesale. The reviewed material contains useful patterns, but its coupling, naming, assumptions, and execution/data contracts are not a safe substitute for a clean integrated implementation. In particular:
- Broad market coverage must be measured independently from the selected streaming shortlist.
- Current exchange metadata is not proof of historical listing eligibility.
- Mid-price paper fills are not acceptable as executable-side evidence.
- Caller-supplied evaluation metrics are not sufficient authority for model promotion.
- Passing unit tests or CI does not establish positive trading expectancy.

This is an architectural decision, not a claim that every file in every branch has been fully audited or that any strategy is profitable.

## Milestone status

| Milestone | Status | Evidence / remaining work |
|---|---|---|
| M0 — Design and scope freeze | DOCUMENTED; ready for implementation gate review | Governing plan, build playbook, and architecture decisions are committed. Before coding, verify their contracts together and use them as the implementation checklist. |
| M1 — Observation-to-paper | NOT STARTED | Build the first complete public-data → coverage → two-sided decision → evidence → conservative paper path. |
| M2 — Evidence-to-dataset | NOT STARTED | Mature outcomes, point-in-time features, exclusions, immutable dataset manifests. |
| M3 — Candidate generation/evaluation | NOT STARTED | Baseline, reproducible candidates, purged chronological evaluation. |
| M4 — Forward paper probation | NOT STARTED | Prospective, separate paper books and explicit review. |
| M5 — Future authority design | NOT STARTED / DEFERRED | Separate future design only; no live order capability in research milestones. |

## Verification performed

- Confirmed the branch head and inspected the complete branch tree.
- Confirmed the tree contains only the V6 governing documents.
- Re-fetched all three documents from the branch.
- Checked the governing documents for prohibited historical labels and compatibility wording; no matches.
- No application code or runtime tests have been executed because no runtime code has been added.

## Non-negotiable next action

**Start M1 foundation step 1:** add the minimal Python package skeleton, typed configuration, canonical record/status contracts, stable ID and UTC time helpers, and contract tests. Do not add a scanner, strategy, model, dashboard, deployment service, or live-order client in this first change.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
