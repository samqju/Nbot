# NBOT V6 — Progress Ledger

**Last updated:** 2026-12-12  
**Working branch:** `work/v6-clean-architecture`  
**Last verified implementation commit:** `96f074ec8936b6cc5242dee7436b560254e6f149`  
**Latest verified branch commit:** `a646e017c90463848fc5020626db911d297e28b3`  
**Latest verified CI:** workflow run #140; compile succeeded; **219 tests passed, 0 failed**.

## Current position

- **M0 — PASS.**
- **M1 — PASS at the contract and automated-test gate.**
- **M2 — PASS for the initial decision-context dataset pipeline.**

The governing V6 documents remain the scope authority. The current branch is a clean V6 application with only its own package, tests, workflow, and governing documents.

## Source-selection rule

A comparative review examined representative patterns in market-data adapters, stream reliability, decision/outcome ledgers, chronological replay, candidate training, paper contests, execution safety/recovery, and model governance. This was a pattern-level review, not a complete file-by-file audit of every available branch.

**Binding decision:** build from V6 contracts. Existing repository material is reference-only. No code, package, dependency, feature, configuration, workflow, file, or architecture may be imported merely because it exists or previously worked. The default for unreviewed material is DO NOT COPY. Any future reuse requires a specific admission review of its exact source, behavior, tests, dependencies, limitations, and V6-native acceptance tests. No bulk merges or directory copies.

## Milestone status

| Milestone | Status | Evidence / remaining work |
|---|---|---|
| M0 — Design and scope freeze | PASS | Architecture boundaries, canonical records, configuration, safety rules, source admission, change control, and acceptance plan are documented. |
| M1 — Observation-to-paper | PASS | Full-universe REST coverage, market context, two-sided decisions, bounded shortlist, completed candles, public WebSocket feed and reconnect state, durable evidence, conservative paper lifecycle, funding, and restart replay are connected and tested. |
| M2 — Evidence-to-dataset | PASS | Typed outcome/row/manifest contracts, `OutcomeProjector`, and `DatasetBuilder` are implemented. Mature actual paper trades become point-in-time rows; rejected and unscorable decisions remain in population counts; exclusions have reason codes; rows and manifests are persisted idempotently with row/source digests. CI: 219 passed. |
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
- The initial decision score uses 24-hour price change as a transparent pipeline baseline. It is **not** the final structure/pattern-based market scanner and is not a validated trading strategy. M3 cannot begin until pre-decision structural, pattern, liquidity, volatility, and regime evidence is captured across the eligible universe.
- The public WebSocket client subscribes only to the bounded shortlist for book-ticker and aggregate-trade evidence. Duplicate, out-of-order, stale, gap, disconnect, and reconnect/reconciliation states are handled. Stream records preserve exchange event time separately from local receive time. Stream events are persisted before state mutation. Stopping the feed invalidates its quotes.
- Paper entries use a fresh stream quote when available, otherwise the REST quote only if it remains aligned and fresh. LONG/SHORT fills use the correct executable side, visible top-of-book quantity, fees, slippage, funding, risk limits, and durable lifecycle events.
- The paper entry path still requires a structural stop price from its caller. A market-structure stop generator has not yet been built.
- No exchange credentials, signed account endpoints, or live-order client are present.
- CI tests use controlled fake REST/WebSocket transports. A live exchange connection has **not** been smoke-tested in this work. Passing tests do not prove profitability.

## M2 implementation notes

- `V6_M2_OUTCOME_DATASET_CONTRACT.md` freezes the maturity, point-in-time, label, lineage, population, and deterministic-manifest rules.
- `nbot.dataset` provides typed immutable `OutcomeRecord`, `DatasetRow`, and `DatasetManifest` contracts with decimal-safe canonical serialization, stable identities, feature/label separation, row-content digests, and manifest count reconciliation.
- `nbot.outcomes.OutcomeProjector` reads verified paper lifecycle evidence and persists stable, source-digest-bound outcome records. Open trades remain IMMATURE; unresolved, incomplete, conflicting, unlinked, or unaccounted trades are EXCLUDED. Rejected decisions do not become losses.
- MATURE requires matching decision/snapshot/context, entry and exit quote-source records received before fills, complete funding coverage, conservative side-correct fills, and exact after-cost accounting reconciliation.
- `nbot.dataset_builder.DatasetBuilder` creates point-in-time rows, counts the complete decision/trade populations, persists immutable `dataset.row` and `dataset.manifest` records, and reproduces the same dataset identity from the same inputs.
- The initial `decision-context-v1` feature schema uses only decision-time snapshot/context data. Candle history is currently fetched after decisions and is prohibited from the corresponding feature set.

## Verification performed

- Verified branch: `work/v6-clean-architecture`.
- Verified latest branch commit: `a646e017c90463848fc5020626db911d297e28b3`.
- GitHub Actions workflow run #140 ran `python -m compileall -q src tests` successfully.
- GitHub Actions workflow run #140 ran `python -m pytest -q`: **219 passed, 0 failed**.
- The current working tree contains 35 text/source/test/workflow files. A scan of all of them found no prohibited historical labels or references to prior architecture names.
- `main` remains at `d497e961e2891c43669d64f2a16d210011d703a4`; it was not changed by this work. PR #52 remains closed and unmerged.
- Tests cover full-universe coverage, partial/stale data, BTC/broad context, two-sided decisions, shortlist uniqueness, completed-candle finality and continuity, stream state/reconnect/receive time, evidence persistence, conservative paper execution, quote-source lineage, funding, after-cost accounting, outcomes, dataset row/manifest persistence, and deterministic rebuild.
- This is an infrastructure and evidence-pipeline acceptance result. It is not evidence of a profitable strategy.

## Non-negotiable next action

**M2 is complete for the initial pipeline-validation feature schema.** The next task is to build the full-universe structural evidence scanner and move required candle/market-structure capture before each decision. It must evaluate structure, chart patterns, liquidity, volatility, BTC/broad regime, and LONG/SHORT independently; persist selected, rejected, and unscorable evidence; and keep the shortlist at no more than twenty unique symbols.

**M3 remains blocked** until this scanner and its point-in-time feature capture pass their own acceptance tests. The 24-hour-change score is only a pipeline baseline, not a model-training population.

Do not train models or tune for returns before this gate passes.

## Session handoff

At the start of every session:
1. Read this ledger, the build playbook, and the architecture decisions.
2. Verify the current branch and commit.
3. Check the tree for unplanned files.
4. Continue only the single next action recorded above.
5. Update this ledger with exact commit and tests actually executed before ending the session.
