# NBOT V6 — Full-Universe Structural Scanner Specification

**Status:** Implemented and regression-tested on the V6 working branch  
**Purpose:** Replace the temporary 24-hour-change ranking baseline with point-in-time, explainable market-structure evidence.  
**Authority:** This specification is a hard prerequisite for candidate-model training.

## 1. Objective

For every eligible Binance USDⓈ-M USDT perpetual symbol, produce a truthful structural-analysis status and, where data is sufficient, independently evaluate LONG and SHORT evidence. Rank opportunities by a fixed, explainable policy and select zero to twenty unique symbols.

The system must not confuse broad market observation with deep chart analysis. It must report exactly which symbols received full structural analysis, which received additional lower-timeframe confirmation, and which could not be evaluated.

The 24-hour-change score remains only a plumbing baseline. It is not a final scanner and must not define the model-training population.

## 2. Universe coverage and candle plan

### Full-universe layer

For every eligible symbol:
- Capture completed 1-hour and 4-hour candles.
- Validate candle finality, continuity, ordering, duplicate timestamps, OHLCV validity, source event time, and local receive time.
- Calculate multi-timeframe trend, confirmed swing structure, break-of-structure, volatility, and support/resistance evidence.
- Record COMPLETE, PARTIAL, GAP, STALE, INVALID, or UNAVAILABLE status per symbol and interval.

A symbol missing either required full-universe interval is UNSCORABLE for structural selection. Missing evidence is never treated as a zero score.

### Deep-confirmation layer

Choose a configurable pool of up to 100 symbols for 15-minute and 5-minute confirmation. The pool is selected by non-directional market quality only:
- quote volume and available book depth;
- spread;
- 24-hour range/volatility proxy;
- completeness and freshness.

Do not use positive/negative 24-hour price change to decide which direction gets deeper analysis. This pool is a capacity allocation for extra confirmation, not a directional signal and not a trade quota.

Symbols outside the deep pool retain their valid 1-hour/4-hour structural evidence. Missing deep confirmation is explicitly marked as unavailable; it is not silently represented as a bearish or bullish value.

### Request and cache discipline

- Refresh a symbol/interval only when a newer completed candle is expected, or when the cached snapshot is incomplete, stale, or has a gap.
- Reuse a verified completed-candle snapshot while it remains the latest completed candle.
- Bound concurrency and request weight. Respect exchange-provided rate limits and retry-after responses; never flood the endpoint to complete a scan.
- On startup, report warm-up coverage and keep symbols without the required candle history unscorable until their data is complete.
- Do not claim full structural coverage if any eligible symbol lacks required full-universe intervals.

## 3. Point-in-time rules

The decision timestamp is set only after the market snapshot, context, required candles, and structural evidence have been captured and validated.

For every feature:
- candle close time must be strictly before the decision's exchange-time cutoff;
- the local receive time must be no later than the decision timestamp;
- only completed candles are allowed;
- no candle may be forward-filled across a gap;
- no data fetched after the decision may enter its feature vector.

The market snapshot's receive timestamp is not the decision timestamp. They are separate facts and must remain separate.

Persist each candle snapshot before using it. Persist each structure-evidence record before persisting decisions. A decision records the exact source record IDs, policy version, feature schema, and combined source digest.

## 4. Initial deterministic evidence set

Use simple, testable definitions. These are evidence features, not claims of predictive power.

### Price and market structure

- Confirmed swing highs and lows using a fixed left/right pivot window.
- Trend state from the last confirmed swing sequence:
  - bullish: higher highs and higher lows;
  - bearish: lower highs and lower lows;
  - otherwise range/neutral or insufficient evidence.
- Bullish and bearish break-of-structure when a completed candle closes beyond the relevant confirmed swing level.
- Distance to the nearest confirmed support and resistance, normalized by price or ATR.
- Multi-timeframe alignment across 4-hour and 1-hour structure.

### Chart-pattern and candle evidence

- Range breakout above/below a fixed prior completed-candle window.
- Double-top and double-bottom candidates from two confirmed pivots within a fixed tolerance, with neckline and confirmation status recorded separately.
- Ascending/descending triangle candidates from converging confirmed swing boundaries.
- Bullish/bearish engulfing candle on the last completed deep-timeframe candle.
- Every pattern has an explicit status: CONFIRMED, CANDIDATE, ABSENT, or UNRESOLVED. An absent pattern is not a failed trade.

### Volatility, volume, and liquidity

- ATR and ATR percentage from completed candles.
- Last completed candle volume relative to a fixed trailing average.
- 24-hour quote volume, bid/ask spread in basis points, and available top-of-book depth.
- Data quality and freshness for every input.

## 5. Independent directional assessment

For each symbol, calculate LONG and SHORT evidence independently. Store:
- each side's component scores;
- the fixed scoring-policy version;
- positive and negative evidence;
- reason codes;
- unresolved/missing inputs;
- multi-timeframe alignment;
- whether deep confirmation was available.

Scores are deterministic rankings, not probabilities or claims of profitability. No model training or weight tuning occurs in this stage.

A symbol may have at most one selected direction in a scan. If both sides have strong but conflicting evidence without a clear score margin, mark the symbol UNSCORABLE or reject both sides with an explicit conflict reason. Never duplicate a symbol to fill the shortlist.

The final shortlist:
- contains zero to twenty unique symbols;
- is sorted deterministically;
- never fills a quota;
- preserves the other side's independent decision record;
- preserves rejected and unscorable symbols with reason codes.

## 6. Evidence records and lineage

### Candle snapshot record

Must include:
- symbol and interval;
- snapshot ID and source digest;
- exchange as-of time and local receive time;
- requested and returned candle counts;
- first/last candle open and close times;
- completeness, gap, duplicate, and finality status;
- canonical candle rows.

### Structure evidence record

Must include:
- symbol and decision-cycle identity;
- full/deep interval coverage status;
- feature schema and scoring-policy versions;
- computed structural/pattern/volatility/liquidity features;
- LONG and SHORT score breakdowns and reason codes;
- exact candle and market-snapshot source record IDs;
- combined source digest.

### Decision record

Must include:
- decision timestamp;
- market snapshot and context identities;
- structure evidence identity;
- exact source record IDs;
- source digest over all evidence used;
- independent LONG and SHORT decisions;
- selected/rejected/unscorable status and reason codes.

A paper trade must retain the originating decision identity and source digest. Outcome projection must verify and include the decision's source record IDs. Dataset rows must use only feature sources available by the decision timestamp; later quote/funding/trade events are label lineage, never features.

## 7. M3 entry gate

Candidate-model training is prohibited until all of the following are true:
1. Full-universe 1-hour/4-hour coverage is measured and missing symbols are explicitly unscorable.
2. The deep-confirmation pool is non-directional, bounded, and transparently reported.
3. Candle data is captured before decisions and forming/future/stale/gapped data is excluded.
4. Structure, pattern, volatility, liquidity, and regime evidence is deterministic and tested against synthetic fixtures.
5. LONG and SHORT are independently evaluated and persisted.
6. The maximum shortlist is twenty unique symbols, with no quota.
7. Decision source IDs and combined digests are verified by outcome projection.
8. The dataset builder emits the exact structural feature schema and proves point-in-time cutoffs.
9. The complete regression and end-to-end suite passes.

The scanner and structural feature path now have implementation and automated acceptance evidence on the working branch. This is an infrastructure gate only: it does not establish predictive value or profitability. Candidate training remains a separate M3 activity and must still pass its own dataset sufficiency, reproducibility, chronological holdout, purge-gap, cost-stress, and uncertainty gates.

## 8. Implementation record

The required path is implemented in `src/nbot/market.py`, `src/nbot/structure.py`, `src/nbot/app.py`, `src/nbot/decision.py`, `src/nbot/outcomes.py`, and `src/nbot/dataset_builder.py`. Automated coverage includes deterministic two-sided structure, bearish SHORT evidence, missing/gapped/late candle handling, forming-candle exclusion, persisted pre-decision evidence ordering, bounded direction-neutral deep-pool selection, verified structure/candle source lineage, and an end-to-end mature structural dataset row. See `docs/V6_PROGRESS_LEDGER.md` for the exact verified commit and CI run.

## 9. Implementation sequence (historical design order)

1. Add missing 24-hour ticker range fields and explicit spread/depth calculations.
2. Implement pure structural calculations and synthetic fixture tests.
3. Add candle cache/refresh planning and bounded full-universe 1-hour/4-hour capture.
4. Add non-directional deep-pool selection and 15-minute/5-minute capture.
5. Set decision time after all required pre-decision evidence is received.
6. Persist candle and structure evidence; bind source IDs/digests into each decision.
7. Replace baseline-only directional ranking with independently explainable LONG/SHORT scoring.
8. Extend outcome verification and dataset features to consume the exact structure source records.
9. Run full regression and acceptance tests; update the progress ledger with the exact commit and test results.

No dashboard, live order client, new database, distributed service, strategy marketplace, or model training is part of this stage.
