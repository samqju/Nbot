# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last verified implementation commit:** `a07cc1a0498536c51a4c111a5ec44d1c3e912e5b`  
**Latest design commit:** `2f7e5d190ecc21ea8b7dc60ad6a3a8b016e1edd0`  
**Latest verified CI:** workflow run #99; compile succeeded; **158 tests passed, 0 failed**.

## Current position

- **M0 — PASS.**
- **M1 — PASS at the contract and automated-test gate.**
- **M2 — NOT STARTED.**

The governing V6 documents remain the scope authority. The current branch is a clean V6 application with only its own package, tests, workflow, and governing documents.

## Source-selection rule

A comparative review examined representative patterns in market-data adapters, stream reliability, decision/outcome ledgers, chronological replay, candidate training, paper contests, execution safety/recovery, and model governance. This was a pattern-level review, not a complete file-by-file audit of every available branch.

**Binding decision:** build from V6 contracts. Existing repository material is reference-only. No code, package, dependency, feature, configuration, workflow, file, or architecture may be imported merely because it exists or previously worked. The default for unreviewed material is DO NOT COPY. Any future reuse requires a specific admission review of its exact source, behavior, tests, dependencies, limitations, and V6-native acceptance tests. No bulk merges or directory copies.

## Milestone status

| Milestone | Status | Evidence / remaining work |
|---|---|---|
| M0 — Design and scope freeze | PASS | Architecture boundaries, canonical records, configuration, safety rules, source admission, change control, and acceptance plan are documented. |
| M1 — Observation-to-paper | PASS | Full-universe REST coverage, market context, two-sided decisions, bounded shortlist, completed candles, public WebSocket feed and reconnect state, durable evidence, conservative paper lifecycle, funding, and restart replay are connected and tested. |
| M2 — Evidence-to-dataset | CONTRACT DOCUMENTED; implementation not started | `V6_M2_OUTCOME_DATASET_CONTRACT.md` defines mature after-cost outcomes, point-in-time features, population/exclusion accounting, immutable manifests, and deterministic rebuild acceptance tests. |
| M3 — Candidate generation/evaluation | NOT STARTED | Transparent baseline, reproducible candidates, purged chronological evaluation, cost stress, and uncertainty. |
| M4 — Forward paper probation | NOT STARTED | Prospective separate paper books, minimum duration/sample/coverage, risk gates, and explicit review. |
| M5 — Future authority design | DEFERRED | Separate future design only. No live-order capability in the research runtime. |

## M1 implementation notes

- `nbot.config`, `nbot.domain`, `nbot.identity`, and `nbot.clock` provide strict settings, canonical statuses/records, stable IDs, and UTC handling.
- `nbot.evidence` provides append-only SQLite records, idempotent writes, integrity verification, replay, and safe hold.
- `nbot.market` captures the full eligible USDT perpetual universe, 24-hour tickers, best bid/ask quotes, exchange precision, funding history, and completed candles for the current shortlist.
- Candle capture records source digests and point-in-time cutoffs; still-forming candles are excluded and continuity/invalidity are tested.
- `nbot.context` provides a versioned BTC and broad-market baseline. Insufficient coverage is UNSCORABLE, not neutral evidence.
- `nbot.decision` evaluates LONG and SHORT independently and selects at most 20 unique symbols.
- The initial decision score uses 24-hour price change as a transparent pipeline baseline. It is **not** the final structure/pattern-based market scanner and is not a validated trading strategy.
- The public WebSocket client subscribes only to the bounded shortlist. Duplicate, out-of-order, stale, gap, disconnect, and reconnect/reconciliation states are handled. Stream events are persisted before state mutation. Stopping the feed invalidates its quotes.
- Paper entries use a fresh stream quote when available, otherwise the REST quote only if it remains aligned and fresh. LONG/SHORT fills use the correct executable side, visible top-of-book quantity, fees, slippage, funding, risk limits, and durable lifecycle events.
- The paper entry path still requires a structural stop price from its caller. A market-structure stop generator has not yet been built.
- No exchange credentials, signed account endpoints, or live-order client are present.
- CI tests use a controlled fake WebSocket connector. A live exchange connection has **not** been smoke-tested in this work. Passing tests do not prove profitability.

## Verification performed

- Verified branch: `work/v6-clean-architecture`.
- Verified implementation commit: `a07cc1a0498536c51a4c111a5ec44d1c3e912e5b`.
- GitHub Actions workflow run #99 ran `python -m compileall -q src tests` successfully.
- GitHub Actions workflow run #99 ran `python -m pytest -q`: **158 passed, 0 failed**.
- Tests cover full-universe coverage, partial/stale data, BTC/broad context, two-sided decisions, shortlist uniqueness, completed-candle finality and continuity, stream state and reconnect, evidence persistence, paper execution costs, funding, and restart/replay.
- This is an infrastructure and evidence-pipeline acceptance result. It is not evidence of a profitable strategy.

## Non-negotiable next action

**M2 next action:** implement the typed `OutcomeRecord`, `DatasetRow`, and `DatasetManifest` contracts from `V6_M2_OUTCOME_DATASET_CONTRACT.md`, with unit tests for valid and invalid maturity states, label separation, feature cutoff, lineage, and deterministic identity. Do not build the dataset generator or start model training until these contracts pass.

Do not add strategy families or tune for returns during this step.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
