# V6 Exit Research Runner

## Purpose

`nbot-exit-research` is a research-only command that reads the append-only SQLite evidence ledger, verifies the SQLite file and complete SHA-256 record chain in read-only mode, reconstructs closed paper-trade evidence, and evaluates one explicitly supplied exit-policy candidate against the initial-stop-only baseline.

It does not open an exchange connection, append evidence, alter the paper book, modify configuration, or enable automatic/live exits.

## Install and invoke

After installing the package containing this release, run:

```bash
nbot-exit-research --help
```

The command requires:

- the existing database path and expected schema version;
- starting virtual equity and maximum permitted quote age;
- chronological train/test group sizes, embargo, bootstrap sample count and seed;
- all six explicit exit-policy parameters: break-even activation R, partial take-profit R, partial close fraction, trailing activation R, trailing distance R, and maximum holding seconds.

No exit thresholds are silently defaulted. The command prints a JSON report with scanned records, trade IDs found, evidence reconstruction count, evidence exclusions, eligibility coverage, all-eligible metrics, out-of-sample metrics, fold stability, and bootstrap interval.

## Evidence and exclusions

- The SQLite database is opened with `mode=ro`; the reader checks SQLite integrity, schema version, record sequence continuity, every previous-hash link, and every record hash before returning records.
- Lifecycle, quote-window and funding records are indexed once per ledger scan. Quote windows are parsed once per symbol and funding evidence once per exact source identity.
- Trades with unresolved/ambiguous lifecycle, unsupported partial-close/stop-amendment history, missing/stale quote windows, invalid funding source, or insufficient terminal quote evidence are counted under explicit exclusion reasons.
- Portfolio coverage is calculated against all trade IDs found in the ledger, including trades excluded before simulation.

## Interpretation

The runner evaluates one fixed candidate; it does not tune parameters. A lack of out-of-sample folds or low evidence coverage is reported as insufficient evidence, not as a pass. Candidate results must be reviewed alongside the exclusion distribution and portfolio metrics. This command is not a model or live-trading authorization gate.

## Example command structure

```bash
nbot-exit-research \
  --database /path/to/nbot.sqlite3 \
  --starting-equity-usdt <starting-equity> \
  --maximum-quote-age-ms <freshness-limit-ms> \
  --train-observations <distinct-entry-time-groups> \
  --test-observations <distinct-entry-time-groups> \
  --embargo-ms <embargo-ms> \
  --bootstrap-samples <at-least-100> \
  --bootstrap-seed <integer> \
  --breakeven-activation-r <explicit-r> \
  --partial-take-profit-r <explicit-r> \
  --partial-close-fraction <explicit-fraction> \
  --trailing-activation-r <explicit-r> \
  --trailing-distance-r <explicit-r> \
  --max-holding-seconds <explicit-seconds>
```

The placeholders above are deliberately not recommended parameter values. Supply values from a documented research candidate set; do not treat them as production defaults.