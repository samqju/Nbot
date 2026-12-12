# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last code/test verified commit:** `3c497bf7a77249d60d200cf7529dfa99d726dd21`  
**Latest verified CI result:** 124 passed, 0 failed; package/test compilation succeeded.

## Current position

**M0 — PASS. M1 — IN PROGRESS; final market-stream reliability and gate review remain.**

The branch began as a documentation-only clean foundation. It now contains the four governing V6 documents, the approved M1 runtime packages, focused tests, and the V6 contract-test workflow. The governing documents remain the sole scope authority.

## Source-review disposition

A comparative review examined representative patterns in market-data adapters, stream reliability, decision/outcome ledgers, chronological replay, candidate generation, paper contests, execution safety/recovery, and model governance. This was a pattern-level review, not a complete file-by-file audit of every available branch.

**Binding source-selection decision:** implement V6 from its own contracts. Existing branches are reference libraries only. No component, feature, strategy, dependency, configuration, workflow, file, or architecture may be copied merely because it exists or previously worked. The default for unreviewed material is DO NOT COPY. Before any specific reuse, record its exact branch/path/commit, requirement and milestone, reviewed behavior/tests/dependencies/limitations, reason reuse is preferable to a clean implementation, minimum behavior retained, non-required source material excluded, V6-native contract/tests, and an ADAPT / REIMPLEMENT / REJECT decision. No bulk branch merges or directory copies are permitted.

**Decision:** the current M1 implementation was authored from V6 contracts and official public API documentation. No code, package, dependency, feature, or architecture has been copied from another branch. This does not claim that every file in every available branch has been audited; any future reuse candidate must pass the individual admission review first.

## Milestone status

| Milestone | Status | Evidence / remaining work |
|---|---|---|
| M0 — Design and scope freeze | PASS | Architecture, package ownership, canonical contracts, typed configuration, simulation-only risk/fill rules, public-data-only boundary, test matrix, source admission, and change-control rules are documented and aligned. |
| M1 — Observation-to-paper | IN PROGRESS | Implemented typed foundation, SQLite evidence store, full eligible-universe REST snapshot and coverage, best bid/ask plus exchange precision, BTC/broad context, two-sided decisions, unique shortlist, paper lifecycle, explicit costs, funding history, evidence orchestration, and restart replay. Remaining: stream-event duplicate/out-of-order/gap handling, reconnect reconciliation, and final M1 acceptance review. |
| M2 — Evidence-to-dataset | NOT STARTED | Mature outcomes, point-in-time features, exclusions, immutable dataset manifests, deterministic rebuild. |
| M3 — Candidate generation/evaluation | NOT STARTED | Transparent baseline, reproducible candidates, purged chronological evaluation, cost stress and uncertainty reporting. |
| M4 — Forward paper probation | NOT STARTED | Prospective separate paper books, minimum duration/sample/coverage, risk gates, explicit review. |
| M5 — Future authority design | NOT STARTED / DEFERRED | Separate future design only. No live order capability in research milestones. |

## M1 implementation notes

- `nbot.config`, `nbot.domain`, `nbot.identity`, and `nbot.clock` provide strict settings, canonical statuses/records, stable IDs, and UTC handling.
- `nbot.evidence` provides append-only SQLite records, idempotent writes, integrity verification, replay, and safe hold.
- `nbot.market` captures the full eligible USDT perpetual universe, 24-hour tickers, all-symbol best bid/ask quotes, exchange price/lot filters, and public funding history. Coverage distinguishes COMPLETE, PARTIAL, and FAILED.
- `nbot.context` applies a versioned baseline: BTC directional threshold and broad-market breadth threshold. Insufficient coverage is UNSCORABLE, not neutral market evidence.
- `nbot.decision` records LONG and SHORT independently and returns at most 20 unique symbols. The initial baseline uses the sign of 24-hour percentage change; it is a transparent smoke-test baseline, not a claim of a profitable strategy or a substitute for later market-structure research.
- `nbot.app` persists the market snapshot, context, every side decision, and only then the shortlist.
- `nbot.paper` requires an explicit fee/slippage policy, executable-side quotes, a supplied valid stop, exchange market-lot rounding, visible top-of-book quantity, frozen risk/exposure caps, and complete funding coverage. Missing evidence fails closed. Test cost values are fixtures only; no production fee/slippage defaults have been invented.
- Paper events are persisted before in-memory state transitions and can be replayed after restart. No credentials, signed account endpoints, or live-order client are present.
- The paper entry path currently requires a structural stop price to be supplied by its caller; V6 has not yet built a market-structure stop generator.

## Verification performed

- Verified branch: `work/v6-clean-architecture`.
- Verified latest code/test commit: `3c497bf7a77249d60d200cf7529dfa99d726dd21`.
- GitHub Actions ran `python -m compileall -q src tests` successfully.
- GitHub Actions ran `python -m pytest -q`: **124 passed, 0 failed**.
- End-to-end tests cover snapshot → coverage → context → two-sided decisions → evidence → paper open/close → funding history → restart/replay.
- Tests cover incomplete data, stale/invalid quotes, side-correct fills, fees/slippage, funding sign/timing, risk and exposure caps, protective stops, idempotent evidence, and safe hold.
- The current test suite does not yet cover streaming duplicate/out-of-order/gap events or reconnect reconciliation; those remain an M1 requirement.
- Confirmed the current source tree contains only the planned V6 package modules, tests, CI workflow, and governing documents.
- Confirmed no source code was copied from another branch and no live-order or credential capability is present.
- M0 is a design gate; its PASS does not claim runtime tests or trading profitability.

## Non-negotiable next action

**M1 next action:** implement and test the market-stream reliability boundary for no more than the current 20-symbol shortlist: duplicate and out-of-order event handling, gap detection, stale-event rejection, reconnect safe hold, and REST-snapshot reconciliation before resuming. Keep the full-universe REST coverage independent from this shortlist stream. Do not add strategy frameworks, models, dashboards, deployment services, credentials, or live-order code in this step.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
