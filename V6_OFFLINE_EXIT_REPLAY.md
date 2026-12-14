# V6 Offline Exit-Policy Replay

## Current implementation boundary

This branch adds strict adapters from append-only V6 evidence into typed replay inputs:

- `market.stream_quote_window` batches are parsed into validated one-minute bid/ask OHLC and minimum-depth windows.
- The adapter preserves incomplete windows; it does not promote them to complete.
- `market.funding_history` records are reconstructed with their exact source, digest, coverage interval, and ordered funding events.
- A closed paper trade is joined only when its opening and terminal events are unique, consistent, and closed; unresolved or ambiguous lifecycles fail closed.
- Funding evidence must match the terminal trade's exact funding source and digest and cover the trade's unaccounted interval.

## Explicit exclusions

The first replay adapter rejects trades with partial-close or stop-amendment lifecycle events. Correctly simulating these requires replaying every quantity transition, allocated entry fee, funding checkpoint, and effective stop version in append order. Ignoring those events would create false results.

The adapter is not yet a candidate-vs-baseline simulator. It does not estimate fills, apply fee/slippage/funding to hypothetical exits, select exit thresholds, or report performance. The next step is the pure simulator and its accounting tests, using only these validated inputs.

## Evidence coverage and conservative treatment

One-minute WSS summaries preserve bid/ask OHLC and minimum displayed depth, but not tick order. If a stop and favorable barrier are both touched in one window, the replay primitive resolves the ambiguity as stop-first. Missing, duplicate, incomplete, or cross-generation windows remain ineligible for any evaluation that requires complete quote coverage.

The final minute is commonly flushed incomplete when a trade closes. The simulator must handle this as a bounded terminal boundary only when the exact closing quote and a defensible freshness bound are available; otherwise it must exclude the trade. It must never silently fill missing time with a candle close or interpolated price.

## Runtime safety

This code is offline and read-only. It does not mutate paper positions, amend stops, close trades, or enable any automatic exit policy. The live-trading authorization boundary is unchanged.