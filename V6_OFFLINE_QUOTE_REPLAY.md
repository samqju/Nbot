# V6 Offline Quote-Window Replay Foundations

## Status

Research-only preparation. This change does not change paper positions, write lifecycle events, amend stops, or execute exits. The runtime remains on its existing protective-stop-only path.

## What is now enforced

- A replay interval must be UTC-minute aligned and contain every expected minute exactly once.
- Every window must be complete, belong to the requested symbol, and belong to one uninterrupted stream generation.
- Missing windows, incomplete flushes, duplicate minutes, symbol mismatches, and generation changes make the interval ineligible. No interpolation is permitted.
- Bid-side prices are used to assess LONG exits; ask-side prices are used for SHORT exits.
- When a one-minute OHLC window touches both the protective stop and a favorable barrier, the replay primitive resolves the ambiguity as STOP_FIRST. The summary does not preserve tick order, so claiming a favorable-first fill would be unsupported.
- Chronological walk-forward fold construction purges training observations whose configured maximum holding horizon or embargo overlaps the test start.

## Deliberate boundary

These are evidence-validation and conservative ambiguity primitives, not yet a complete trade simulator. They do not infer executable fills from OHLC, synthesize unavailable quotes, estimate funding, or claim net performance. The next implementation step must join verified opening/partial/closing lifecycle events, point-in-time funding evidence, explicit fee/slippage policy, and quote windows into a pure candidate-vs-stop-only simulator. Until that accounting is implemented and tested, no candidate performance result may be reported and no exit policy may be activated.

## VPS and database

The VPS and its SQLite database are disposable deployment/runtime artifacts. Research fixtures and reproducibility belong in version-controlled tests and code; deployment does not require preserving an old database. This does not permit treating missing runtime evidence as complete or bypassing the evidence integrity checks during a running session.
