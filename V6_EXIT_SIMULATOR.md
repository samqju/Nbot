# V6 Offline Exit Simulator

## Scope

This is an offline, read-only replay. It compares two deterministic exit paths on the same closed paper-trade evidence:

1. **Baseline:** the immutable initial protective stop only; if it is never touched, close at the recorded terminal executable quote.
2. **Candidate:** the same initial stop plus explicitly supplied break-even, one-shot partial-profit, trailing-stop, and maximum-holding-time parameters.

The simulator never changes a paper position, writes evidence, submits an order, or enables runtime exit management.

## Evidence eligibility

The first simulator version deliberately accepts a narrow, auditable subset:

- One unambiguous opening event and one terminal closed event.
- No partial-close or stop-amendment events in the historical paper lifecycle.
- Entry and terminal timestamps aligned to UTC minute boundaries.
- Every minute in the trade interval present exactly once, complete, and from one stream generation.
- Matching funding evidence whose declared coverage spans the trade.
- An explicit maximum quote-age bound supplied by the evaluation caller; every minute's last WSS update and the recorded terminal quote must satisfy it.
- Positive initial stop risk and valid exchange quantity/price precision.

Missing, incomplete, duplicate, discontinuous, or cross-generation quote windows fail closed. Real WSS windows flushed incomplete at trade close are therefore not eligible yet. We do not interpolate them or substitute candle closes. This limitation is intentional; a later version can safely admit an incomplete terminal minute only after joining its exact close quote and proving the accumulator's time boundary.

## Price and cost assumptions

- LONG exits use bid-side evidence; SHORT exits use ask-side evidence.
- Stops and favorable barriers are evaluated with the appropriate side's OHLC.
- If a stop and a favorable barrier may both have been touched in one minute, the stop wins. If a break-even/trailing stop is activated and the same minute's adverse extreme could also touch it, the newly raised stop is treated as hit; unknown intraminute ordering is resolved against the candidate.
- A stop fill uses the adverse observed OHLC extreme for that minute, then applies the trade's stored adverse-slippage fraction and tick rounding. This is deliberately more pessimistic than assuming a fill exactly at the stop trigger.
- Simulated exits pay the trade's stored taker fee and adverse slippage. No arbitrary quote-freshness default is supplied: the caller must set a maximum quote age, and stale minute summaries or terminal quotes are rejected. Entry fee is allocated proportionally across partial and final quantities.
- Funding events are applied to the quantity held before actions in that minute. Positive funding costs are debited; funding credits are not assumed. This avoids optimistic credits and is conservative where event ordering inside a one-minute summary is unknown.
- Partial fills use the candidate's explicit fraction, exchange quantity step, and minimum quantity. A candidate partial exit is only considered when the threshold was reached on the favorable side and displayed minimum depth supports the remaining position.
- The candidate's current/best R values are measured after modeled execution costs and accrued conservative funding, against the immutable original planned stop risk.

## Known limitations (not yet suitable for model authorization)

- One-minute OHLC does not reveal tick ordering. Stop-first resolves barrier ambiguity, but cannot reconstruct exact fill paths.
- Structure invalidation and strategy-signal exits are not simulated because those point-in-time signals are not embedded in the quote-window evidence adapter yet.
- The simulator uses minute-end observations for policy decisions; time exits are therefore resolved at a minute boundary.
- The first version rejects trades with historical partial-close or stop-amendment events instead of pretending the intermediate lifecycle did not happen.
- The first version requires minute-aligned trade boundaries and complete minute windows. This will exclude many real trades until exact terminal quote evidence is integrated.
- The simulator is a per-trade comparison primitive, not yet a portfolio evaluator. It does not yet aggregate equity curves, drawdown, tail loss, uncertainty intervals, or walk-forward model-selection results.

## Next validation stages

1. Test accounting and barrier behavior with deterministic fixtures.
2. Add portfolio-level aggregation and chronological out-of-sample folds.
3. Add a defensible terminal partial-window path using the exact close quote, and lifecycle replay for partial closes/stop amendments.
4. Run the full regression suite and inspect excluded-trade reasons and coverage.
5. Only after adequate out-of-sample evidence should candidate exit parameters be considered for paper-probation integration. No automatic exits or live trading are enabled by this work.
