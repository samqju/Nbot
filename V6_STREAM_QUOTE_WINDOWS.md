# V6 WSS Quote-Window Evidence

## Purpose

Keep continuous bookTicker monitoring useful for paper-exit research without writing every WebSocket tick to the append-only evidence database or allowing unbounded RAM growth.

## Collection and retention

- Only symbols subscribed for existing open paper positions are aggregated (maximum 20).
- Each symbol has one in-memory one-minute quote accumulator. Incoming WSS updates update OHLC bid/ask, spread range, maximum displayed bid/ask depth, event/update-ID bounds, count, and an ordered SHA-256 digest.
- Raw WSS tick objects are not retained after updating the accumulator.
- When the minute ends, the application drains all completed symbol windows together into one `market.stream_quote_window` evidence record. The in-memory accumulators are then discarded.
- If a trade closes before the minute ends, its current window is flushed as incomplete with `TRADE_CLOSED`; disconnect and shortlist changes also flush incomplete windows.
- A window is marked complete only when the stream remains live and its last update is within the configured freshness bound of the minute end. Missing or incomplete windows are not silently filled.

## Evidence fields

Each symbol window records:
- Exchange-time minute boundaries and first/last event times.
- First/last update IDs and number of accepted updates.
- Bid and ask open/high/low/close.
- Minimum/maximum quoted spread in basis points.
- Minimum and maximum observed bid/ask displayed depth.
- Ordered source digest, stream generation, complete flag, and reason code.

The batch record has a deterministic identity derived from the included symbol windows. It remains covered by the existing append-only evidence hash chain.

## Research limitations and safety

This is a compact quote-window summary, not a raw tick replay. It preserves intraminute extremes and liquidity/spread context but not the exact ordering of every tick. Historical exit-policy research must therefore use conservative assumptions when multiple thresholds could have been crossed inside one minute. It must not claim exact tick-level fill reconstruction.

A process crash can lose the currently unflushed in-memory minute. The next session must not infer that missing interval was complete. Any exit-policy evaluation requiring continuous quote coverage must exclude affected intervals/trades.

This feature does not select exit thresholds, amend stops automatically, or close positions. The existing hard protective stop remains the only automatic runtime exit until the exit-policy research gates pass.
