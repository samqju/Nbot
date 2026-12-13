# NBOT V6 — M3 Model Research Contract

**Status:** M3 software acceptance passed on GitHub Actions run #193 (244 tests passed); empirical candidate qualification remains WAIT until real mature data meets the frozen gates.  
**Owner:** `src/nbot/m3.py`.  
**Inputs:** A frozen M2 dataset manifest and rows.  
**Outputs:** Immutable `model.candidate` and `model.evaluation` evidence records.

## 1. Admissible population

M3 accepts only the `decision-structure-v1` feature schema and `actual-paper-trades-only-v1` source population. Before any fit, it verifies that row count equals manifest mature count and that included sample IDs and row-lineage digests match the manifest exactly. It rechecks evidence-store integrity before and after persistence.

The dataset is made from actual paper trades selected by the current scanner. This creates selection bias. Therefore this first model can only rerank or abstain on opportunities already selected by that scanner. It cannot claim performance on rejected or unselected opportunities. Rejected and unscorable decisions remain population accounting, never false losing labels.

## 2. Frozen candidate and baselines

- Fixed non-ML baseline: take every actual selected paper-trade sample.
- No-trade baseline: zero trades and zero return.
- Candidate: one ridge-regression model predicting realized after-cost net R.
- Candidate action: include a selected opportunity only when predicted net R is greater than zero; otherwise abstain.
- Feature schema: allowlisted numeric market, context, quote-quality and structural features; directional structure scores are mandatory. Side and BTC/broad regime indicators are explicit.
- Only numeric features with complete coverage across the training population are eligible; incomplete optional features are excluded from the frozen feature list. Missing values are never silently converted to zero. Feature normalization uses training rows only.
- Regularization, maximum feature count, feature-coverage threshold, feature order, model family, and prediction threshold are fixed in the policy and bound into the artifact digest.

No model-family search, hyperparameter sweep, or feature tuning against the final holdout is allowed.

## 3. Chronological split and purge

Frozen defaults:
- At least 250 mature structural rows.
- Latest 20% by decision timestamp reserved as unseen holdout.
- At least 150 training rows after purge.
- At least 50 holdout rows.
- Purge training rows unless their exit timestamp is strictly earlier than holdout start minus 24 hours.
- At least 30 candidate-selected holdout trades, at least 15 per side, and at least 10 in each populated broad-market regime.
- Candidate coverage of the selected-trade holdout must be at least 25%.

Insufficient total/training/holdout rows or unavailable fit inputs return WAIT without a model artifact. If a model can be fitted but its selected holdout subset lacks candidate/side/regime sample or coverage, the artifact is retained with a WAIT report and is not qualified. A mature outcome beyond the dataset cutoff, duplicate sample, non-mature row, feature leakage, or manifest mismatch fails closed.

## 4. Frozen model identity

The artifact binds:
- Model family and research scope.
- Feature schema and ordered feature names.
- Training-only means/scales and coefficients.
- Dataset ID and content digest.
- Exact sorted training sample IDs and training interval.
- Holdout boundary.
- Code revision, Python runtime version, application configuration digest, and M3 policy digest.

Identical inputs and policy produce identical artifact and evaluation identities. The model has no market transport, paper execution, or order authority.

## 5. Evaluation report

For the fixed baseline, no-trade baseline, and candidate, report:
- Trade count, selected-sample coverage, trades per 30 days, total net R, mean net R, win rate.
- Maximum drawdown in R, worst trade, and CVaR 5%.
- Prediction MAE/RMSE and positive-prediction precision.
- LONG/SHORT and broad-market-regime breakdowns.
- Deterministic moving-block bootstrap interval for candidate mean R.

Net R labels already include the verified M2 fees, slippage and funding accounting.

### Incremental cost stress

A separate sensitivity scenario subtracts an additional 5 basis points of entry notional from each trade, expressed in planned-stop-risk units. It is applied to both baseline and candidate holdout returns. It is explicitly an extra-cost shock layered on existing net results, not a measurement of actual exchange costs.

## 6. Qualification outcomes

- **PASS:** candidate after-cost and stressed mean R are positive; 95% block-bootstrap lower bound is positive; candidate total and mean R beat the fixed baseline; candidate drawdown is no worse; coverage and side/regime sample gates pass.
- **FAIL:** sufficient evidence exists but one or more performance or risk gates fail. Stable reason codes are retained.
- **WAIT:** data volume, candidate coverage, side/regime sample, or fit sufficiency is inadequate.

PASS is offline research evidence only. It is not M4 forward paper approval and never grants live authority. M4 must test a frozen candidate prospectively under a separate paper book and its own gates.

## 7. M3 acceptance tests

Tests cover insufficient-data WAIT, schema rejection, exact manifest population and lineage matching, chronological holdout, 24-hour label-overlap purge, deterministic artifact/report identities, after-cost baseline and no-trade comparisons, incremental cost stress, drawdown/tail metrics, side/regime gates, prediction metrics, duplicate/out-of-cutoff rejection, candidate schema enforcement, and idempotent evidence persistence/recovery.

The automated tests use deterministic synthetic rows to verify implementation behavior. They do not establish trading performance. Empirical qualification must use real, mature M2 evidence and can legitimately remain WAIT.
