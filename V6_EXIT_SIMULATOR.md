# V6 Offline Exit Simulator

## Scope

This is an offline, read-only replay. It compares two deterministic exit paths on the same closed paper-trade evidence:

1. **Baseline:** the immutable initial protective stop only; if it is never touched, close at the recorded terminal executable quote.
2. **Candidate:** the same initial stop plus explicitly supplied break-even, one-shot partial-profit, trailing-stop, and maximum-holding-time parameters.

The simulator never changes a paper position, writes evidence, submits an order, or enables runtime exit management.

## Evidence eligibility

- One unambiguous opening event and one terminal closed event.
- No partial-close or stop-amendment events in the historical paper lifecycle.
- Trade entry and exit may occur at arbitrary times within UTC minutes.
- The first quote window must start in the entry minute, contain no pre-entry updates, and receive its first WSS update within the caller-supplied freshness bound. The exact persisted entry bid/ask is spliced in as the opening observation.
- Every intervening minute must have one complete quote window from the same stream generation.
- The final minute may be incomplete only when its explicit reason is `TRADE_CLOSED`; its last WSS update must be fresh relative to the actual exit time. The exact persisted terminal executable quote is spliced in as the final observation.
- Missing, duplicate, discontinuous, stale, pre-entry, post-exit, or cross-generation quote evidence fails closed. Other incomplete reasons (disconnect, shortlist change, early flush) are not accepted.
- Matching funding evidence must cover the trade's actual entry-to-exit interval and match the terminal trade's exact source and digest.
- Initial stop risk, terminal executable quote, and exchange quantity/price precision must be valid.

The minute summary's `complete` flag alone does not prove that a trade-boundary minute spans the entire clock minute. The replay therefore validates actual first/last event times and uses the immutable entry/terminal quote snapshots at the boundaries. It does not fill gaps by interpolation or substitute candle closes.

## Price and cost assumptions

- LONG exits use bid-side evidence; SHORT exits use ask-side evidence.
- Stops and favorable barriers are evaluated with the appropriate side's OHLC.
- If a stop and a favorable barrier may both have been touched in one minute, the stop wins. If a break-even/trailing stop is activated and the same minute's adverse extreme could also touch it, the newly raised stop is treated as hit; unknown intraminute ordering is resolved against the candidate.
- A stop fill uses the adverse observed OHLC extreme for that minute, then applies the trade's stored adverse-slippage fraction and tick rounding. This is deliberately more pessimistic than assuming a fill exactly at the stop trigger.
- Simulated exits pay the trade's stored taker fee and adverse slippage. No arbitrary quote-freshness default is supplied: the caller must set a maximum quote age, and stale minute summaries or terminal quotes are rejected. Entry fee is allocated proportionally across partial and final quantities.
- Funding events are applied to the quantity held before actions in that minute. Positive funding costs are debited; funding credits are not assumed. This is conservative where event ordering inside a one-minute summary is unknown.
- Partial fills use the candidate's explicit fraction, exchange quantity step, and minimum quantity. A candidate partial exit is only considered when the threshold was reached on the favorable side and displayed minimum depth supports the remaining position.
- The candidate's current/best R values are measured after modeled execution costs and accrued conservative funding, against the immutable original planned stop risk.

## Known limitations (not yet suitable for model authorization)

- One-minute OHLC does not reveal tick ordering. Stop-first resolves barrier ambiguity, but cannot reconstruct exact tick-level fill paths.
- Structure invalidation and strategy-signal exits are not simulated because those point-in-time signals are not embedded in the quote-window evidence adapter yet.
- The simulator uses minute-resolution observations for policy decisions; time exits are therefore resolved at the end of the current observed minute (or actual trade-close boundary).
- The first version rejects trades with historical partial-close or stop-amendment events instead of pretending the intermediate lifecycle did not happen.
- The simulator is the per-trade component. Portfolio-level drawdown, tail loss, walk-forward folds, stability, and daily-cluster bootstrap metrics are implemented separately in V6_EXIT_PORTFOLIO_EVALUATION.md.

## Next validation stages

1. Replay real append-only evidence and quantify eligibility/exclusion rates by reason.
2. Add exact lifecycle replay for historical partial closes and protective-stop amendments.
3. Add structure/strategy-signal point-in-time evidence to the candidate simulator.
4. Evaluate symbol/regime concentration and longer block-bootstrap uncertainty, then inspect out-of-sample results before defining any probation thresholds.
5. Only after adequate evidence should candidate exit parameters be considered for paper-probation integration. No automatic exits or live trading are enabled by this work.