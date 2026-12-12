# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last verified plan commit:** `8dfe93157c2469e67d53ac29c7d27f6e82ceee8a`

## Current position

**M0 — PASS. Design and scope are frozen. Runtime implementation has not started.**

The branch is intentionally a documentation-only clean foundation. Its current scope is the three governing documents:
- `V6_CLEAN_ARCHITECTURE_EXECUTION_CHARTER.md`
- `V6_BUILD_PLAYBOOK.md`
- `V6_ARCHITECTURE_DECISIONS.md`

These define the product mission, architecture boundaries, canonical record contracts, safety invariants, model-science rules, milestone gates, regression discipline, and session handoff rules.

## Source-review disposition

A comparative review examined representative patterns in market-data adapters, stream reliability, decision/outcome ledgers, chronological replay, candidate generation, paper contests, execution safety/recovery, and model governance. This was a pattern-level review, not a complete file-by-file audit of every available branch.

**Binding source-selection decision:** implement V6 from its own contracts. Existing branches are reference libraries only. No component, feature, strategy, dependency, configuration, workflow, file, or architecture may be copied merely because it exists or previously worked. The default for unreviewed material is DO NOT COPY. Before any specific reuse, record its exact branch/path/commit, requirement and milestone, reviewed behavior/tests/dependencies/limitations, reason reuse is preferable to a clean implementation, minimum behavior retained, legacy material excluded, V6-native contract/tests, and an ADAPT / REIMPLEMENT / REJECT decision. No bulk branch merges, directory copies, legacy compatibility layers, or old naming are allowed without a separately justified V6 requirement and explicit approval.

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
| M0 — Design and scope freeze | PASS | Governing documents agree on architecture, package ownership, canonical contracts, typed configuration, simulation-only risk/fill policy, public-data-only boundary, M1 test matrix, mandatory source-reuse admission review, and explicit approval for any scope/architecture change. Unreviewed source code is excluded by default. |
| M1 — Observation-to-paper | NOT STARTED | Build the first complete public-data → coverage → two-sided decision → evidence → conservative paper path. |
| M2 — Evidence-to-dataset | NOT STARTED | Mature outcomes, point-in-time features, exclusions, immutable dataset manifests. |
| M3 — Candidate generation/evaluation | NOT STARTED | Baseline, reproducible candidates, purged chronological evaluation. |
| M4 — Forward paper probation | NOT STARTED | Prospective, separate paper books and explicit review. |
| M5 — Future authority design | NOT STARTED / DEFERRED | Separate future design only; no live order capability in research milestones. |

## Verification performed

- Confirmed the branch head and inspected the complete branch tree.
- Confirmed the tree contains only the V6 governing documents.
- Re-fetched all three governing documents after the M0 changes and checked their alignment.
- Confirmed package ownership, configuration, risk assumptions, record contracts, status vocabulary, and test strategy are explicit and consistent.
- Added a mandatory source-reuse admission checklist and explicit change-control/user-approval rule across the governing plan, architecture decisions, and build playbook.
- Confirmed the source review is representative rather than exhaustive; exact source components remain excluded until individually reviewed.
- Checked the governing documents for prohibited historical labels and compatibility wording; no matches.
- Confirmed the branch still contains only the four V6 governing documents; no historical runtime files or code were copied.
- M0 is a design gate: no application code or runtime tests are claimed or required for its PASS.

## Non-negotiable next action

**M1, step 1:** add only the minimal Python package foundation: typed configuration and validation, canonical record/status contracts, stable ID and UTC time helpers, and focused contract tests. Do not add a scanner, strategy, model, dashboard, deployment service, exchange credentials, or live-order client in this first change.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
