# Nbot V5 governance lifecycle (isolated development branch)

Status: design and isolated governance foundation. This is not deployed and grants no exchange order authority.

## Purpose

Keep market observation, experience collection, candidate training, candidate evaluation, paper probation, human live authorisation, and live monitoring as separate evidence stages. A model never approves itself.

## Lifecycle

1. Observe the complete eligible USDT perpetual universe. Record the universe snapshot and exclusions for every scan. Rank valid opportunities and select at most 20 unique symbol/side opportunities. Twenty is a capacity limit, never a quota.
2. Record selected and rejected decisions with frozen decision-time context. Do not mix observations, hypothetical outcomes, paper fills, testnet fills, and live fills.
3. Train a versioned candidate from a frozen training dataset. Record dataset digest, feature contract, code revision and model artifact digest.
4. Evaluate on chronological, purged, genuinely unseen data. Compare with a fixed baseline and the current champion. Include after-cost return, drawdown, tail loss, trade count, independent market events, regime coverage, calibration and data-quality checks. Insufficient evidence means WAIT, not PASS.
5. Run candidate paper probation on a separate forward period, with realistic fills, fees, spread, slippage and funding. Keep its paper portfolio separate from training and other candidates.
6. Produce an immutable approval packet. Human operator explicitly authorises an exact model digest, scope, risk limits and expiry. Paper promotion never implies live permission.
7. Monitor the authorised live model using actual execution outcomes. Trigger warning, entry pause or suspension on predefined degradation and safety thresholds.
8. Candidate replacement repeats the complete evaluation and paper probation. Human approval is required again. Preserve incumbent and rollback metadata. If incumbent is unsafe and no replacement is approved, halt new entries; do not silently substitute.

## Evidence boundaries

- TRAINING: frozen training data only.
- OFFLINE_EVALUATION: held-out chronological data, never fed back into training for that candidate.
- CANDIDATE_PAPER: forward simulated decisions and fills.
- LIVE: actual authorised execution outcomes.
- TESTNET: operational evidence only; never treat as live profitability evidence.

Every record carries model version, dataset/evidence digest, feature/schema version, policy version and timestamps. Any missing price/funding/cost coverage is explicitly unscorable; never impute zero.

## Safety invariants

- Default order authority is NONE.
- Candidate generation, evaluation and paper probation cannot call exchange order APIs.
- Live permission is explicit, time-bounded, model-digest-bound and scope-bound.
- Approval is revoked on expiry, digest mismatch, critical risk breach or operator revocation.
- Degradation monitoring may stop new entries automatically. It may not grant authority to a replacement.
- Position management and emergency exits remain under the independent execution risk system; model replacement must not orphan open positions.
- No migration deletes or rewrites V3/V4 evidence. V5 uses its own ledger until a separately reviewed cutover.

## Scanner cadence decision

Initial safe policy: rescan the entire eligible universe on each completed observation cycle; refresh the ranked top-20 set each cycle with deterministic tie-breaking and configurable hysteresis to avoid churn. Existing open virtual positions remain tracked to resolution; changing the selected set affects new entries only. Record every membership change and reason. This policy must be prospectively tested before activation.

## Implementation status

The existing V5 selector and immutable evidence store are research prototypes. This branch adds a read-only full exchange-contract inventory capture and append-only V5 universe ledger for exchangeInfo, 24-hour ticker, book ticker and premium-index context. It adds an opt-in closed-candle adapter that requests 49 completed 5-minute bars for every eligible symbol and stores per-symbol coverage and candle rows in a separate append-only V5 experience ledger. It creates LONG and SHORT decision records for every eligible symbol: incomplete histories are UNscorable; missing point-in-time instrument rules and depth prevent qualification. The next quality-capture increment obtains instrument rules for the complete eligible universe from one exchangeInfo payload, then captures fresh depth only for a bounded shortlist (maximum 20 requests per cycle), recording CAPTURED, FAILED or NOT_REQUESTED for every eligible symbol in a separate append-only quality ledger. This is deliberate: depth is expensive and freshness-sensitive, so a stale all-market burst must not be mistaken for verified depth. A new V5 preliminary screen now evaluates both directions for every eligible symbol using closed-candle BTC regime, existing frozen setup families, volume confirmation, spread, 24-hour liquidity and modeled costs. It records every considered/rejected/unscorable row and ranks up to 20 unique symbols using a deterministic, explainable lexicographic policy (not an opaque weighted score or expected-return forecast) in a separate append-only ledger. A follow-up helper captures fresh depth for that shortlist while reusing the already captured instrument rules. The full end-to-end cycle is intentionally not connected yet: a long whole-market scan can make original bid/ask, volume and funding context too old for the selector's strict depth freshness gate, so a point-in-time shortlist market-context refresh must precede depth and final decisions. Virtual trade replay, funding settlement, scheduling and recovery remain outstanding. Nothing is wired into the existing collector, trainer, paper engine or Execution process.

## Acceptance before any operational cutover

- Prove complete eligible-universe coverage and capture all exclusions.
- Verify time alignment, point-in-time instrument rules and depth data.
- Demonstrate immutable experience lineage and leakage-resistant labels.
- Validate model metrics and sample-size gates prospectively.
- Run forward candidate paper contests with independent portfolios.
- Test authorisation expiry, revocation, risk trips, replacement, rollback and restart recovery.
- Run full regression suite and operational parity tests.
- Back up databases consistently; deploy only after separate explicit review. Never enable real trading as part of this branch.
