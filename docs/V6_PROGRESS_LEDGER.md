# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last verified commit:** `113462ad96dcca687b91b9e3a0297e140d93488d`

## Current position

**M0 — PASS. M1 — IN PROGRESS (foundation step 1).**

The branch started as a documentation-only clean foundation. It now contains the governing V6 documents plus only the runtime packages and tests admitted by the current M1 sequence. The governing documents remain the sole scope authority:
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
| M1 — Observation-to-paper | IN PROGRESS | Foundation step 1 has been added: minimal installable package, strict typed configuration, canonical status/record contracts, stable IDs, UTC helpers, and focused contract tests. The first public-data-to-paper vertical slice is not yet implemented. |
| M2 — Evidence-to-dataset | NOT STARTED | Mature outcomes, point-in-time features, exclusions, immutable dataset manifests. |
| M3 — Candidate generation/evaluation | NOT STARTED | Baseline, reproducible candidates, purged chronological evaluation. |
| M4 — Forward paper probation | NOT STARTED | Prospective, separate paper books and explicit review. |
| M5 — Future authority design | NOT STARTED / DEFERRED | Separate future design only; no live order capability in research milestones. |

## Verification performed

- Confirmed the branch head and inspected the complete branch tree.
- Confirmed the initial M0 tree contained only the V6 governing documents; subsequent M1 additions are limited to the approved foundation, evidence, public market, context, decision, test, and CI files.
- Re-fetched all three governing documents after the M0 changes and checked their alignment.
- Confirmed package ownership, configuration, risk assumptions, record contracts, status vocabulary, and test strategy are explicit and consistent.
- Added a mandatory source-reuse admission checklist and explicit change-control/user-approval rule across the governing plan, architecture decisions, and build playbook.
- Confirmed the source review is representative rather than exhaustive; exact source components remain excluded until individually reviewed.
- Checked the governing documents for prohibited historical labels and compatibility wording; no matches.
- Confirmed the current M1 tree contains no historical runtime files, compatibility layers, credentials, or order-capable code.
- M0 is a design gate: no application code or runtime tests are claimed or required for its PASS.
- M1 source audit: no code, feature, package, dependency, or architecture was copied from another branch. The foundation was authored from the frozen V6 contracts. The exact V6 source-reuse admission rule remains mandatory for any later candidate.
- Added `pyproject.toml`, the `src/nbot` foundation modules (`config`, `domain`, `identity`, `clock`), and focused tests under `tests/`.
- Inspected the resulting branch tree: only planned M1 modules and their tests were added; no standalone scanner, strategy framework, model, dashboard, deployment service, exchange credential handling, or order client is present.
- Tests are authored but have not yet been executed. No passing test count is claimed; this environment returned no GitHub Actions runs for the M1 commit.

## Non-negotiable next action

**M1, step 1 continuation:** execute the focused contract suite (`python -m pip install -e '.[test]'` then `python -m pytest -q`), fix any failures, and record the exact results. Do not begin market transport, scanning, strategies, models, dashboards, deployment services, exchange credentials, or live-order code until this foundation is verified.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
