# V6 Exit Portfolio Evaluation

## Purpose

This is the next research-only layer above the per-trade replay. It evaluates one fixed, explicitly supplied ExitPolicyParameters candidate against the initial-stop-only baseline over the same accepted trades. It does not search for optimal thresholds, tune on test data, mutate paper positions, or activate exits.

## Metrics

For both baseline and candidate, the report calculates:

- trade count, total net P&L and net expectancy per trade;
- profit factor and win rate;
- maximum realized close-to-close peak-to-trough drawdown in USDT and as a fraction of peak realized equity;
- fifth-percentile trade P&L and average of the worst 5% of trades;
- average holding time.

It also reports input/eligible/excluded trade counts, evidence coverage fraction, and exclusion reasons.

## Chronological out-of-sample evaluation

- Folds are built from distinct UTC entry timestamps, not raw trade count. Trades sharing an entry timestamp stay together and cannot be split between train and test.
- The maximum observed holding horizon across accepted trades is purged from the training side; the caller also supplies an explicit embargo.
- Only test blocks contribute to the out-of-sample aggregate metrics.
- Fold-level candidate-minus-baseline improvement and the fraction of positive folds describe stability.
- A deterministic daily-cluster bootstrap estimates a 95% interval for mean OOS improvement per trade. The caller must supply the sample count and seed. Fewer than two UTC date clusters yields no interval.

## Important interpretation limits

- Candidate parameters are fixed before evaluation. These folds test chronological performance/stability; they do not perform model fitting or parameter selection.
- Drawdown is realized close-to-close drawdown only. It is not mark-to-market portfolio drawdown while positions are open, and the paired per-trade comparison does not re-size later trades as candidate P&L changes equity.
- Daily-cluster bootstrap resamples UTC dates and assumes date clusters are suitable independent units. It is not a substitute for longer market-regime or symbol-cluster analysis.
- The report only includes trades accepted by the strict per-trade simulator. Coverage and exclusion reasons must be reviewed before interpreting performance.
- The underlying simulator now supports arbitrary entry/exit times using exact persisted boundary quotes and a trade-close-marked final partial minute. It still requires complete intervening minutes and rejects historical partial-close/stop-amendment lifecycles. Structure and strategy exit signals are not yet simulated.
- This is not an authorization gate. No pass/fail thresholds are invented; thresholds must be defined from the user's risk requirements before any future probation or live authorization process.

## Runtime safety

Offline and read-only. No exit action is executed, no paper-trade event is appended, and no live-trading path is enabled.