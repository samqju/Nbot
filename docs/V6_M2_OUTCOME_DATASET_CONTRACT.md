# NBOT V6 — M2 Outcome and Dataset Contract

**Status:** Governing contract for Milestone 2  
**Purpose:** Define which evidence may become a learning row, how its label becomes mature, and how every row can be reproduced from the immutable evidence store.

## 1. M2 objective and boundary

M2 turns verified paper-trading evidence into a point-in-time dataset. It does not train models, tune strategies, authorize trading, or claim profitability.

The dataset must answer two separate questions without mixing them:
1. What did the system observe and decide at each decision time?
2. What happened to an actual paper trade after that decision, after all modeled costs?

A dataset row is admitted only when its source lineage and complete after-cost outcome can be verified.

## 2. Population rules

Maintain separate populations:

| Population | Meaning | May be a supervised outcome row? |
|---|---|---|
| SELECTED decision with an actual paper entry | The paper engine accepted and opened a virtual position | Only after a complete, mature close |
| SELECTED decision without a paper entry | A decision existed but no actual paper position was opened | No |
| REJECTED decision | The decision policy did not select the opportunity | No; never label as a loss |
| UNSCORABLE decision | Required evidence was missing, stale, invalid, or ambiguous | No; never replace unknown with zero |
| OPEN paper trade | Actual virtual position has no verified close yet | No; classify as IMMATURE |
| CLOSED paper trade | Complete close event exists | Candidate for MATURE after lineage and accounting checks |
| UNRESOLVED paper trade | The path or costs could not be verified | EXCLUDED, with a reason |

A `paper.entry.skipped` event (including `MAX_CONCURRENT_POSITIONS`) is execution audit evidence only. It does not change the originating decision status, does not represent a strategy rejection or loss, and is never admitted as an actual paper-trade outcome. A SELECTED decision with a capacity skip remains in the selected-without-entry population.

Counterfactual analysis of rejected or non-entered opportunities is a separate future population with separate identifiers and accounting. It must never be merged into the actual paper-trade account or its realized outcomes.

## 3. Outcome maturity contract

An outcome's observed_at_ms is the timestamp of the latest source event used to classify it, not the wall-clock time of a later dataset build. A MATURE outcome uses the verified exit time as both its maturity time and source-observed time. IMMATURE and EXCLUDED outcomes use the latest relevant lifecycle/source event time.

An actual paper trade is MATURE only when every condition below is true:

- A unique, valid `paper.trade.opened` event exists.
- Exactly one valid terminal lifecycle event exists for that trade.
- The terminal event is `paper.trade.closed`, and its status is CLOSED.
- Entry and exit quotes are valid, correctly sided, fresh at their respective event times, and newer/ordered as required by the execution contract.
- Entry and exit quantities, fees, adverse slippage, and gross PnL are present and finite.
- Funding evidence covers the complete interval from entry through exit, belongs to the same symbol, and has a source digest.
- Net PnL is present and equals gross PnL less entry fee, exit fee, and funding cost under the frozen accounting rules.
- The linked decision, market snapshot, context, execution policy, funding evidence, and paper lifecycle records are present and their digests/identities agree.
- The evidence store passes integrity verification and is not on safe hold.
- The close timestamp is at or before the dataset build cutoff.

If any required condition fails, the outcome is not MATURE. An OPEN trade is IMMATURE. An UNRESOLVED trade, conflicting lifecycle, incomplete funding interval, invalid quote path, missing source, or failed integrity check is EXCLUDED with one or more stable reason codes. Do not estimate missing costs or silently repair a label.

For this initial dataset, maturity means the actual paper trade has a complete verified close. It does not mean a fixed future prediction horizon has elapsed. Fixed-horizon counterfactual labels require a separate, explicit contract before use.

## 4. Outcome values

For each MATURE paper trade, derive these targets using decimal-safe arithmetic:

- `net_pnl_usdt`: the realized after-cost net PnL from the closed paper trade.
- `net_return_fraction`: `net_pnl_usdt / entry_gross_notional`.
- `net_r_multiple`: `net_pnl_usdt / planned_stop_risk`.
- `profitable_after_costs`: true only when `net_pnl_usdt > 0`; false when it is zero or negative.

Keep the continuous targets. The binary target is supplementary and must not replace net PnL, drawdown, risk, or cost analysis. A zero result is a real measured outcome only when the full path is verified; it is not a substitute for missing evidence.

## 5. Point-in-time feature contract

Every feature must be reconstructable from information available no later than the originating decision timestamp.

Allowed sources include:
- The market snapshot linked to the decision's scan.
- The BTC and broad-market context linked to that same snapshot.
- Completed candle snapshots for the same symbol whose `as_of_ms` is no later than the decision time.
- Decision-time exchange metadata and symbol precision.
- Other explicitly versioned public evidence whose event time and receive time both satisfy the decision-time cutoff.

Rules:
- Join by stable IDs: decision_id, scan_id, context_id, symbol, and candle snapshot identity. Never join by nearest timestamp alone.
- Exclude candles whose close time is at or after their snapshot cutoff. A still-forming candle is never a feature.
- Exclude stream events, quotes, funding events, trade lifecycle fields, or any other source first available after the decision time from the feature vector.
- Do not use entry price, exit price, fees, funding cost, PnL, trade duration, or exit reason as input features. These are label or audit fields.
- Do not backfill unavailable values with zero, forward-fill across a gap, or infer a value from future data.
- Record missingness and feature coverage explicitly. A row that cannot meet the frozen feature schema is excluded or marked unscorable; it is not silently coerced.
- Preserve the original feature values and source digests used to create each row.

## 5.1 Execution quote source lineage

A paper fill is trainable only when its entry and exit quotes can be linked to persisted public market evidence:
- Match the trade symbol, quote event time, bid/ask prices, and bid/ask quantities exactly.
- The quote source must have been received no later than the corresponding fill time.
- REST snapshot quote evidence uses the snapshot's receive timestamp; stream quote evidence preserves exchange event time and local receive time separately.
- If a matching quote source is missing, received after the fill, or conflicts with the paper event, exclude the outcome. Do not rely only on a price copied into the paper-trade record.

The quote source is execution lineage, not a model feature if it was received after the originating decision.

## 5.2 Pre-decision candle and structural evidence

The integrated observation cycle now captures and persists completed candle history and per-symbol structural evidence before it creates either side's decision. The full-universe layer requires the configured 1-hour and 4-hour intervals. A bounded, non-directional quality pool may also receive 15-minute and 5-minute confirmation. Forming candles are counted for audit but excluded from all calculations.

Two explicit feature schemas are supported:

- `decision-context-v1`: the original pipeline-validation schema using the decision-time market snapshot and BTC/broad-market context.
- `decision-structure-v1`: the structural schema. It additionally requires the exact `market.structure` record referenced by the decision, verifies its source candle record IDs and source digest against the mature outcome lineage, and admits only COMPLETE evidence whose candle cutoff and receive time are no later than the decision timestamp.

The structural schema includes the scanner's interval-qualified trend, confirmed swing, break-of-structure, breakout, chart-pattern, ATR/volatility, volume-ratio, support/resistance-distance, deep-confirmation, and independent LONG/SHORT evidence fields. Missing or unscorable structural evidence cannot be converted into numeric zero or silently omitted from a structural-schema row.

The integrated application uses the structural decision path. The 24-hour-change ranking path remains a transparent baseline for isolated pipeline tests only; it is not a substitute for structural evidence and is not approval to train a candidate model.

## 6. Dataset row contract

Each included row must carry:

- Stable sample_id and schema version.
- trade_id, decision_id, scan_id, context_id, symbol, and side.
- decision_time_ms, entry_time_ms, exit_time_ms, and holding_duration_ms.
- Frozen feature_schema_id and a typed feature map.
- BTC and broad-market regime labels available at decision time.
- net_pnl_usdt, net_return_fraction, net_r_multiple, and profitable_after_costs.
- execution_policy_digest and application config digest.
- Ordered source_record_ids, source digests, and a row lineage digest.
- Outcome status MATURE.

The row must not include any post-decision field inside its feature map. Labels and audit metadata remain separate from features.

## 7. Dataset manifest contract

Every build persists each included row as an immutable `dataset.row` evidence record, then persists an immutable `dataset.manifest` record. Row record identity binds the sample ID and row lineage digest; the manifest pairs each included sample ID with its row digest. Rebuilding the same source population, cutoff, schema, and rules must be idempotent.

Every build produces an immutable manifest containing:

- dataset_id and manifest schema version.
- build_as_of_ms and the exact source population definition.
- feature_schema_id, label_rule_version, and outcome maturity rule version.
- application code revision, config digest, and execution policy population.
- first/last decision timestamps and first/last outcome timestamps.
- counts for all decisions by status, actual paper trades by lifecycle status, mature rows, immature trades, and excluded trades by reason.
- included sample IDs paired with row-content/lineage digests, plus source record IDs, ordered deterministically.
- excluded trade IDs and stable exclusion reason codes.
- row count, feature coverage summary, and source population digest.
- canonical dataset content digest.

The dataset identity is derived from canonical content and the frozen build parameters, not wall-clock build time. Rebuilding from the same verified evidence, cutoff, schema, and rules must produce the same dataset_id and content digest.

A manifest must disclose the population selection bias: actual paper trades arise from the decision policy's selected opportunities. Rejected and unscorable decisions remain visible in population counts but are not mislabeled as negative outcomes.

## 8. Deterministic build and exclusion behavior

- Read evidence in committed sequence order after verifying the full hash chain.
- Reconstruct paper lifecycle by trade_id and reject duplicate opens, conflicting terminal events, or a terminal event without an open.
- Verify the originating decision was SELECTED and that its scan/context/symbol/side identities match the paper trade.
- Use the close event's frozen cost policy and funding digest; do not substitute today's configuration.
- Sort rows and source identifiers by stable keys before hashing.
- The same source evidence and build parameters must yield byte-equivalent canonical rows and identical manifest digests.
- If evidence integrity fails, the builder must fail closed and emit no dataset.
- Preserve exclusions and their reason codes. Never drop them silently.

## 9. M2 acceptance tests

M2 cannot pass until tests prove:

1. An OPEN trade is IMMATURE and cannot enter the training dataset.
2. A CLOSED trade with complete funding and verified source lineage becomes MATURE.
3. An UNRESOLVED trade is EXCLUDED and never converted to a losing label.
4. Missing or incomplete funding, missing quotes, stale data, and conflicting lifecycle events block admission.
5. Rejected and UNSCORABLE decisions remain in population accounting and are not training losses.
6. Post-decision candles/events cannot enter the feature vector.
7. Forming candles and candles beyond the decision cutoff are excluded.
8. Net PnL, net return, and R multiple reconcile exactly with the closed paper event.
9. Evidence corruption or a broken source link prevents dataset creation.
10. Rebuilding from identical evidence and parameters produces identical rows, dataset_id, and digest.
11. A changed feature schema, label rule, execution policy, source population, or cutoff produces a distinct dataset identity.
12. Feature values and labels remain separate in the serialized dataset.
13. Every included row and its manifest are persisted idempotently in the evidence store, and the manifest binds the exact row digests.
14. The structural feature schema requires the exact decision-linked structure record and its source candle records, verifies their digest/identity/time lineage, and persists interval-qualified structure features in a mature row.

## 10. Explicit non-goals

M2 does not:
- Train or select a model.
- Change the market decision baseline.
- Reclassify rejected opportunities as losses.
- Optimize stop/target rules using the dataset being labeled.
- Split data for model evaluation; chronological purging and holdout design belong to M3.
- Enable live trading or grant any authority.

M2 ends when the evidence-to-dataset process is complete, reproducible, leakage-safe, and independently tested. The initial `decision-context-v1` schema is a pipeline-validation dataset, not permission to train a candidate model. M3 remains blocked until the scanner also captures structural, chart-pattern, liquidity, volatility, and regime evidence before each decision across the eligible universe, with LONG and SHORT evaluated independently. Only then may M3 begin.
