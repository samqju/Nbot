# Paper Entry Revalidation and Twenty-Slot Capacity

**Status:** User-approved change proposal and implementation under review  
**Date:** 2026-12-14  
**Scope:** Paper execution only; no live-trading authority

## Problem

The runtime obtains a fresh symbol-specific REST book quote before entry, but the paper engine also required that quote and the entry attempt remain within 30 seconds of the original market snapshot. Full-universe structure analysis can outlast that window. This rejected fresh quotes solely because the scan took time, even when the entry price and structural setup remained acceptable.

## Decision

1. Validate the execution quote against its own freshness limit and exchange-time sanity checks.
2. Preserve the original decision-time executable quote as the comparison reference.
3. Freeze the structural stop from the original decision-time structure and reference quote.
4. Recompute fill, fees, slippage, quantity, stop risk, aggregate risk, and gross exposure from the fresh execution quote.
5. Reject an entry if adverse movement from the decision-time executable side exceeds 0.25%, or if the original structural stop is no longer on the protective side of the current executable quote.
6. Raise the paper account's maximum concurrent-position setting from 5 to 20.
7. Cap each position at 1,000 USDT notional and the lower of 10 USDT or 0.10% of current equity in planned initial-stop risk, including estimated fees and slippage. Keep aggregate open stop risk at or below 1.00% and gross exposure at or below 1.0x equity.
8. When capacity is full, skip the candidate before requesting another execution quote and persist a `paper.entry.skipped` record with reason `MAX_CONCURRENT_POSITIONS`.

## Population and evidence semantics

A slot-full event is an execution-capacity outcome, not a market-decision outcome. The originating decision remains SELECTED. The skip event is immutable audit evidence and is not a paper trade, loss, or training label. Other paper-entry rejection reasons are also persisted as entry-skip evidence, while the underlying market decision remains unchanged.

## Acceptance tests

- A fresh execution quote remains eligible after a scan lasting more than 30 seconds when adverse price movement remains within the guard.
- Stale execution quotes remain rejected.
- LONG and SHORT adverse movement beyond 0.25% is rejected.
- A structural stop crossed or invalidated by the current executable side is rejected by the existing side-correct stop validation.
- Twenty positions can be open when risk and exposure constraints permit; a twenty-first is blocked by the position ceiling.
- The 1,000 USDT notional cap, $10/0.10%-of-equity per-position risk cap, 1.00% aggregate risk ceiling, and 1.0x gross-exposure ceiling remain enforced.
- Full-capacity recommendations are durably recorded as skipped with `MAX_CONCURRENT_POSITIONS`, without changing decision status or entering actual trade outcomes.
- No exchange order endpoint, credential, or live-trading capability is added.

## Rollout

This change is delivered on a separate branch and pull request. Merge only after the full CI suite passes. The installed VPS configuration is not changed by this repository PR; apply the approved configuration through the documented backup-and-restart procedure only after the change is merged and its immutable release pin is updated.


## Existing-position upgrade compatibility

The previous release binds active paper positions to the complete application configuration digest. Adding the entry-deviation control and increasing the slot limit changes that digest even though neither change alters the accounting of an already-open position.

The runtime therefore accepts one narrowly derived legacy digest: the current effective configuration with the historical five-slot value restored and the new entry-only deviation field omitted. This permits recovery only when every other effective configuration value and the execution-cost policy remain unchanged. Any other mismatch continues to trigger safe hold. Existing trade records retain their original config digest; newly opened positions use the new digest. A regression test verifies both the permitted migration and rejection of an unapproved digest mismatch.


## Per-position size and risk caps

Every new position is independently capped at 1,000 USDT gross notional. Its planned initial-stop loss, including estimated entry and exit fees and adverse slippage, is capped at the lower of 10 USDT or 0.10% of current virtual equity. Quantity is the minimum permitted by stop risk, per-position notional, aggregate open risk, gross exposure, and available executable quote depth. The 20-position setting is a ceiling, not a target: with 10 USDT risk per position and a 1.00% aggregate risk cap on a 10,000 USDT account, no more than ten fully risk-budgeted positions can be open simultaneously.

The automatic reset threshold remains 70% of starting equity. Reset is only committed after all open positions have closed; while reset is pending, new entries are blocked. The append-only evidence history retains the reset event and preceding trades, so reset does not erase the historical loss record.
