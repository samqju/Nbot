# V6 Paper Position Lifecycle Events

## Status and scope

The paper engine now has durable, replayable primitives for one partial close and monotonic protective-stop amendments. This is a lifecycle foundation, not automatic strategy activation: the market loop does not yet invoke the research exit evaluator or choose candidate thresholds. Live trading remains unavailable.

## Event contract

Paper trade events use schema version 2. Existing schema-version-1 open/close/unresolved records remain readable. The new append-only event types are:

- `paper.trade.partially_closed`: a complete remaining-position snapshot plus the partial execution's quantity, executable quote, fees, gross P&L, funding allocation, and realised net P&L.
- `paper.trade.stop_amended`: a complete remaining-position snapshot plus previous/new stop, quote timestamp, and monotonically increasing stop version.

Each lifecycle event has a stable ID incorporating trade, event type, and event timestamp. The evidence store's append-only hash chain remains the durability boundary. The engine writes the event before mutating in-memory state; a failed write places the paper book on safe hold.

## Partial-close accounting

- Exactly one partial close is currently allowed per trade, matching the one-shot research policy.
- Close quantity must respect exchange quantity steps and leave at least the exchange minimum quantity open.
- Fill simulation uses bid for LONG exits and ask for SHORT exits, with configured adverse slippage and taker fees.
- Entry fee is allocated pro rata to the closed quantity; the remaining position retains only its unallocated entry fee.
- Funding accrued since the last funding-accounting boundary is booked once at the partial close. The event advances that boundary so the final close cannot count the same funding again.
- Remaining quantity, gross notional, and planned stop risk are reduced before subsequent sizing/risk calculations.
- The realised net P&L is applied to virtual equity only after the event is durably appended.

Insufficient quote depth, stale quotes, or incomplete funding coverage marks the trade unresolved and safe-holds the paper book rather than inventing a fill.

## Protective-stop amendments

- The original initial stop is immutable and remains recorded separately from the current effective stop.
- LONG stops may only move upward; SHORT stops may only move downward.
- The amended stop must remain beyond the currently executable quote on the protective side; a stop already crossed is not silently amended.
- Prices are rounded in the protective direction to the exchange tick.
- Planned stop risk is recalculated from the remaining quantity and cannot increase.
- Every amendment increments a stop version and records the prior/new stop and quote timestamp.

## Restart recovery

Replay validates event schema, trade identity, lifecycle sequence, partial quantity arithmetic, fee/P&L arithmetic, funding-accounting boundary, and monotonic stop versions/prices. Any invalid transition raises a recovery error; the application must not treat a partially replayed book as safe to trade.

## Remaining work before activation

1. Wire the exit evaluator into continuous paper-position monitoring with fresh WSS/executable quotes and funding coverage.
2. Persist/reconcile stop-trigger and exit-decision evidence without allowing stale observations to amend/close positions.
3. Evaluate each candidate exit policy against the initial-stop-only baseline using chronological out-of-sample data and all execution costs.
4. Add operational VPS regression tests for restart during each lifecycle boundary.

Until those gates pass, the production loop remains on its existing protective-stop-only path. No live trading is enabled.
