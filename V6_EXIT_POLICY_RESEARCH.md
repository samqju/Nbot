# V6 Exit Policy Research

## Status

This is a **research/evaluation component only**. It is not wired into the live paper-position lifecycle and does not change existing stop-only execution. No new exit thresholds are enabled by default. Candidate parameters must be selected and compared using chronological, unseen data before any runtime activation.

## Candidate exit behaviours

1. **Protective stop:** the frozen initial stop remains the highest-priority hard exit.
2. **Data/liquidity guard:** stale quotes or insufficient executable book depth produce a data-hold assessment, never a fabricated fill. The existing paper execution safe-hold/reconciliation rules remain authoritative.
3. **Structure invalidation:** exit proposal when the evidence supporting the entry is invalidated.
4. **Strategy exit:** accept a model-generated exit signal, evaluated independently from its entry signal.
5. **Time horizon:** close proposal when the strategy's explicit maximum holding horizon is reached.
6. **Partial profit:** one-shot partial-close proposal at a configured net-of-costs R threshold.
7. **Break-even protection:** propose a zero-net-R stop only after the configured favourable excursion.
8. **Trailing protection:** propose a stop that can only move in the protective direction, based on the best favourable R excursion.

## Accounting and R units

R is measured against the initial planned stop risk and must be calculated net of estimated fees, slippage and funding. A zero-R break-even boundary therefore includes costs; it is not simply the entry price. Partial exits must eventually be accounted as separate immutable lifecycle events, with quantity, executable bid/ask, fees, slippage, funding allocation and realised net P&L. Remaining quantity retains its own stop and risk accounting.

## Priority and safety

The evaluator prioritises: confirmed hard stop, data/liquidity guard, structure invalidation, strategy exit, time horizon, partial profit, break-even update, trailing update, then hold. It never closes or modifies a position itself. When exit data is unsafe, it returns DATA_HOLD rather than pretending a market exit can be executed.

## Validation before activation

Evaluate each exit policy separately and in combination against the same frozen entry decisions. Use chronological walk-forward splits with purge/embargo where holding periods overlap. Include all trading costs and funding, partial-fill assumptions, quote freshness, spread/depth, gaps and adverse excursion. Report net expectancy, profit factor, drawdown, tail loss, holding time, stop/target frequency, unclosed positions and coverage. Compare against the existing initial-stop-only baseline. Do not select parameters on the final test period, and do not enable a policy unless the improvement is robust across regimes and unseen periods.

## Current limitation

This component emits deterministic assessments from supplied observations. It does not yet persist those assessments, execute partial closes, amend frozen stop state, or reconcile these additional lifecycle events after restart. Those changes require a versioned paper-trade event schema and recovery tests. Until that work is complete and validated, the production paper engine remains on its existing hard-stop exit path.
