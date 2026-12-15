# V6 Linux VPS Operations

## Scope and safety

The installed service scans the public market on its configured cadence. A separate position supervisor recovers persisted open positions immediately at service startup, before the first observation scan completes. It monitors every open-position symbol using WSS plus a five-second bulk REST quote fallback, shares one serialized stop-management path across both sources, and refreshes subscriptions whenever positions open or close. REST outages retain open positions and retry; an unreconciled stop close places the paper account on safe hold. New entries use fresh symbol-specific REST book quotes. The service automatically opens eligible simulated paper positions and monitors their protective stops. It never sends exchange orders and must not be given exchange API credentials. Only completed candle history, decision evidence, trade lifecycle events, funding evidence, reset events, and compact one-minute `market.stream_quote_window` summaries are persisted. Raw WSS bookTicker updates remain in bounded in-memory state and are discarded after quote-window aggregation; raw tick sequences are not written to SQLite. Position supervision does not subscribe to aggregate-trade streams. A VPS soak is a runtime reliability test, not evidence of profitability or model qualification.

## Requirements

Ubuntu Server 24.04 LTS (recommended) or another systemd Linux distribution with Python 3.11+ installed, outbound HTTPS/WebSocket access to Binance public market-data endpoints, persistent disk and backup capacity. Install `git`, `python3-venv`, and `python3-pip` before cloning.

## One-command installation

For a normal unattended VPS, use the system installation. It needs administrator permission because it creates a dedicated service account, writes protected system folders, and enables services at boot. Copy and run this single command:

```bash
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | sudo bash -s -- system
```

The bootstrap downloads the immutable CI-checked source commit pinned in `deploy/quick-install.sh`, installs the required Python virtual-environment packages on apt-based Linux, checks configuration and evidence integrity, performs a public Binance market-data connectivity preflight, and enables the service, heartbeat check, and daily backup. The Nbot process itself runs as the unprivileged `nbot` account. It preserves an existing `/etc/nbot/config.toml` and evidence database. Review that config before relying on the service.

## Fresh installation on a disposable VPS

The normal installer preserves the configured evidence database. For a deliberately fresh V6 deployment where the old paper database is disposable, stop the old service and remove only the configured SQLite database and its sidecars before running the installer. The existing configuration is preserved:

```bash
sudo systemctl stop nbot.service nbot-healthcheck.timer nbot-backup.timer nbot-backup.service 2>/dev/null || true
sudo rm -f /var/lib/nbot/nbot.sqlite3 /var/lib/nbot/nbot.sqlite3-wal /var/lib/nbot/nbot.sqlite3-shm
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | sudo bash -s -- system
```

The command above assumes the standard system database path. If `/etc/nbot/config.toml` specifies a different `storage.sqlite_path`, remove that database and its `-wal`/`-shm` sidecars instead. Do not remove `/etc/nbot/config.toml`; the installer keeps it. The service starts with a new empty evidence ledger and rebuilds its disposable working candle cache.

For a no-sudo user installation, stop the user service and remove the configured user database (the default is `~/.local/state/nbot/nbot.sqlite3`) and sidecars before running the user installer. Fresh deletion is intentional and irreversible; do it only when the previous paper evidence is no longer needed.
A no-sudo user installation is also available:

```bash
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | bash
```

This installs into your home directory and uses systemd user services. It does not modify system files or create a system account. Important: unattended operation after logout/reboot requires the VPS administrator to enable systemd lingering for your account. If you cannot confirm lingering is enabled, use the system installation above for a VPS that must run continuously.

The user installation keeps its config at `~/.config/nbot/config.toml`, database and health file under `~/.local/state/nbot/`, and backups under `~/.local/state/nbot/backups/`. Both installation modes verify public REST access before enabling the service; this preflight does not place orders or require credentials. The system installation keeps config at `/etc/nbot/config.toml`, database at `/var/lib/nbot/nbot.sqlite3`, and backups at `/var/backups/nbot/`.

Both modes require Python 3.11+ and outbound HTTPS/WebSocket access to Binance public market-data endpoints. The sample paper account starts at 20,000 USDT, permits up to 20 concurrent positions, and resets at 70% of starting equity (14,000 USDT); this is a configurable simulation setting, not a performance claim. Each accepted position has a 10 USDT starting stop-risk budget (the 0.10% starting-equity guard is also applied), including estimated fees and slippage. The aggregate open initial-stop-risk ceiling is 1.00% of current virtual equity (200 USDT at initialization), and gross notional remains capped at 1.0× current virtual equity. Position notional is capped at 20,000 USDT per position, subject to the tighter portfolio gross-exposure limit. A candidate is rejected rather than silently resized below its full per-position risk budget when aggregate risk, gross exposure, position notional, or available top-of-book liquidity cannot support it; exchange lot rounding can leave the realized planned risk marginally below 10 USDT. The 20-position ceiling is a maximum, not a promise that all 20 slots will be occupied. New entries are also rejected when adverse movement from the decision-time executable quote exceeds 0.25%. No exchange credentials are needed or accepted for live order execution.

## Service status and logs

```bash
sudo systemctl status nbot --no-pager
sudo systemctl status nbot-healthcheck.timer nbot-backup.timer --no-pager
sudo journalctl -u nbot -n 100 --no-pager
sudo journalctl -t nbot-alert -n 50 --no-pager
```

The service restarts after non-zero exit and reboot. Five consecutive observation failures cause a controlled exit. A two-minute timer checks the heartbeat; failures are recorded as systemd unit failures and in the system journal by the alert unit. Connect journal alerts to the VPS provider's monitoring/notification service for out-of-band notifications.

## Health and database checks

```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --check --health-file /var/lib/nbot/health.json
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
systemctl list-timers nbot-healthcheck.timer nbot-backup.timer
```

When no opportunities are shortlisted and no positions are open, the service still waits for the configured scan interval before starting another scan. The wait checks shutdown signals frequently. The position-stream supervisor runs on its own thread and SQLite connection while the main thread performs the next market scan. It refreshes subscriptions when the open-position set changes and retries failed streams with bounded backoff. WSS remains inactive when no paper positions are open. The heartbeat is refreshed independently every `operations.health_interval_seconds` (30 seconds by default), including while a scan or continuous WebSocket supervision is running. It also reports scan duration separately from the scheduled wait, a rolling window of the last 20 successful scan durations, the fraction completed within three minutes, and the current consecutive-success count. `scan_latency_gate_passed` and `twenty_cycle_gate_passed` are instrumentation signals only; they do not replace the separate 24–72 hour soak, stream-health, rate-limit, or no-overlap checks. It reports the current runtime stage and the last completed cycle's simulated equity, open positions, reset count, and safe-hold status. A stage lasting more than 30 minutes is treated as stalled even if the process heartbeat continues. Graceful service shutdown allows up to 30 minutes for an in-progress synchronous market observation to finish; a stop can therefore take longer than a typical scan. The health file is not a substitute for external monitoring.


## Offline exit-policy research

The installed research command is available without exchange credentials:

```bash
sudo -u nbot /opt/nbot/.venv/bin/nbot-exit-research --help
```

It reads the SQLite database in read-only mode, verifies SQLite integrity and the complete evidence hash chain, reconstructs eligible closed trades, and compares one explicitly parameterized exit candidate with the initial-stop-only baseline. It reports exclusions, evidence coverage, net expectancy, profit factor, realized close-to-close drawdown, tail losses, holding time, chronological out-of-sample folds, fold stability, and a daily-cluster bootstrap interval. All candidate exit thresholds must be supplied explicitly; no production defaults are implied. The current simulator still rejects unsupported partial-close/stop-amendment histories and missing/incomplete quote coverage. This report is research only: it does not activate exit policies or authorize live trading. See [V6 Exit Research Runner](../V6_EXIT_RESEARCH_RUNNER.md).
## Historical candle bootstrap and recovery

The application uses Binance USD-M completed candles as historical structure inputs. Its bounded lookback policy is 1m=4h (240 bars), 5m=12h (144 bars), 15m=24h (96 bars), 1h=72h (72 bars), and 4h=10 days (60 bars; extended because broader swing structure needs more than 18 bars). Only the intervals enabled and required by the configured full-universe/deep-structure stages are requested. These are initial engineering windows, not claims of strategy optimality; change them only with a versioned research-policy review.

A persistent SQLite working cache stores only the latest snapshot for each symbol/interval pair. It is separate from the append-only, hash-chained evidence ledger: the cache may be replaced as new candles arrive, while candle snapshots actually used by completed decisions remain immutable evidence records. On restart, the app reuses a cached snapshot only when it is complete and its latest candle is exactly the last candle closed at the current exchange-time cutoff. Otherwise it fetches a fresh bounded history window from Binance and replaces the working cache after the evidence record is committed. The cache therefore remains bounded by the number of active symbol/interval pairs rather than growing with every scan.

Only completed candles are accepted. Forming candles are excluded by the adapter. Missing, stale, invalid, or gap-containing snapshots are not placed in the reusable cache; structural scoring must rely on valid complete evidence. Missing candle windows are fetched with four workers and request starts paced at eight per second; writes to the evidence ledger remain serialized and deterministic. The heartbeat exposes completed/total candle-fetch progress during bootstrap. Disk usage at or above 70% is logged as a warning; at or above 85%, new paper entries are disabled. Historical evidence is never deleted automatically to make room. Maintain adequate disk capacity and off-host backups. After each successful verified daily backup, both installation modes also attempt this safe WAL checkpoint automatically. The operator may run `python -m nbot --config /etc/nbot/config.toml --checkpoint-db` (or use the user-install config path) to retry it manually. The operation verifies the complete evidence hash chain and safely truncates SQLite's reclaimable WAL. If SQLite is busy, the operation defers without interrupting the running service; retry later. This does not shrink the main database or remove historical records. Evidence archival is now available as an explicit operator action. First create an archive outside the live database directory (preferably on a separately mounted disk or off-host target):
```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --archive-evidence /mnt/nbot-archive/evidence
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --verify-archive /mnt/nbot-archive/evidence
```
For user installs, use the user virtual-environment and config paths. The archive is incremental: each run adds only newly committed records to a compressed JSONL segment. Its manifest records segment checksums and sequence/hash anchors; verification replays the full hash chain across every segment. Copy the complete archive directory, including its manifest, to independent off-host storage. A checksum stored beside a segment detects accidental damage but is not an authenticity signature; protect archive copies and retain an independently controlled copy of the manifest/digest.

To rebuild the evidence ledger into a new database, first verify the archive, then use:
```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --restore-archive /mnt/nbot-archive/evidence --restore-archive-to /var/lib/nbot/restore-check.sqlite3
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
```
The restore destination must not already exist. The restore reconstructs immutable evidence records and verifies the resulting SQLite database and hash chain; it does not restore the disposable candle working cache. Test restore to a separate path before relying on an archive.

**Important:** archive creation and restoration do not delete live evidence and do not shrink the live database. Automatic pruning remains disabled. A future pruning migration must add durable chain checkpoints/anchors to the live store, prove full archive-to-live continuity, handle concurrent writers and crash recovery, and pass restore/replay tests before any rows may be removed. The current adapter retrieves the latest bounded window, so after downtime it reconstructs the required recent analysis window rather than retaining every candle from an arbitrarily long outage. Historical decision evidence remains in the immutable ledger for reproducibility.

The working cache does not replace WSS. WSS book quotes continue to provide current executable bid/ask prices and supervise open simulated positions. Do not use historical candle closes as live paper-entry or protective-stop execution prices.

## Backups

The included systemd timer runs the verified backup daily. Keep copies off the VPS too. Test restoration to a separate database and run `--verify-db`. The sample script retains 14 days locally; adjust as required. A local backup does not protect against disk or host loss.

## Upgrade an existing VPS to the position-management release

The merged WSS quiet-market position-management release is pinned to commit `e999f3e9ef0141ec51b680382709b56387013d6b`. Updating GitHub `main` does not change an already installed VPS. For an existing system-mode installation, use the controlled upgrade script below. It tests the candidate in a staging directory, stops the service only after candidate tests and preflight pass, creates and verifies a database/evidence-chain backup, preserves the existing config and database, promotes the new source, and deliberately leaves the service stopped for operator review.

**Do not use the fresh-install/reset instructions for a VPS that contains paper positions.** The controlled upgrade preserves the open paper-trade ledger so the new supervisor can recover those positions on startup.

```bash
set -e
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
RELEASE="e999f3e9ef0141ec51b680382709b56387013d6b"
curl -fsSL "https://codeload.github.com/samqju/Nbot/tar.gz/$RELEASE" -o "$TMP/nbot.tar.gz"
mkdir "$TMP/source"
tar -xzf "$TMP/nbot.tar.gz" --strip-components=1 -C "$TMP/source"
if [[ $EUID -eq 0 ]]; then
  bash "$TMP/source/deploy/upgrade.sh" "$TMP/source"
else
  sudo bash "$TMP/source/deploy/upgrade.sh" "$TMP/source"
fi
```

The upgrade script intentionally leaves production stopped and disabled after promotion. Review its printed backup path and preflight result. Only then explicitly start the updated service and its timers. If you are already in a root shell, omit `sudo` from the following commands:

```bash
sudo systemctl enable --now nbot.service nbot-healthcheck.timer nbot-backup.timer
sudo systemctl status nbot.service --no-pager
sudo journalctl -u nbot.service -n 40 --no-pager
```

After startup, confirm the journal reports the position supervisor starting with the recovered open-position count and symbols, then confirm REST fallback success and WSS activity. Do not consider position management verified from a green service status alone. Retain the pre-upgrade database backup until restart recovery and the VPS soak checks have passed.

## Stop and update

```bash
sudo systemctl stop nbot
sudo systemctl disable nbot
```

For a safe in-place update of the existing system installation, first create and verify a database backup, then stop Nbot. The following commands update application files from the reviewed V6 branch, preserve `/etc/nbot/config.toml` and `/var/lib/nbot/`, reinstall the Python package, run the one-shot preflight and database integrity check, and start the service again:

```bash
sudo /opt/nbot/deploy/backup.sh
sudo ls -lh /var/backups/nbot/
sudo systemctl stop nbot
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | sudo bash -s -- system
sudo systemctl status nbot --no-pager
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --check --health-file /var/lib/nbot/health.json
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
```

Do not run the installer while the service is active. Do not delete `/var/lib/nbot/`, `/etc/nbot/`, or `/var/backups/nbot/`. Record the deployed Git commit. If preflight fails, leave the service stopped and restore only after investigating; do not reinstall from scratch.

## VPS acceptance / soak checklist

1. Clean installation on the selected Ubuntu Server 24.04 LTS image; record the immutable installed code commit.
2. One-shot public-data capture and evidence persistence; confirm Binance USD-M REST and public WSS connectivity without API credentials.
3. systemd start, process recovery and reboot recovery; verify the process runs as the unprivileged `nbot` account.
4. Heartbeat advances; stale heartbeat causes healthcheck failure and journal alert.
5. Backup restores into a new database and passes SQLite plus evidence-chain integrity verification.
6. Complete at least 20 consecutive successful scan cycles; the health report must show `twenty_cycle_gate_passed=true`.
7. The rolling 20-scan window must show at least 95% of scans completed within 180 seconds (`scan_latency_gate_passed=true`). Scan duration excludes the intentional wait until the next 10-minute boundary.
8. Confirm no overlapping scans, duplicate decisions, sustained Binance rate-limit errors, or unexplained market-data gaps. When positions are open, verify WSS supervision remains active across scans and reconnects.
9. Complete a 24–72 hour soak with no unexplained crash loops, disk exhaustion, evidence integrity errors, or loss of open-position supervision.

A successful automated CI run or a green health metric alone does not pass VPS acceptance. Record the logs, health reports, backup verification result, and any incidents for the full soak window.

The runtime automatically opens selected paper opportunities only when a fresh symbol-specific REST book quote is available and the existing structural stop/risk rules pass. It continuously monitors protective stops using WSS while positions remain open, including during market scans. If a stop cannot be safely reconciled—including unavailable funding evidence or stale quotes—the account enters safe hold rather than inventing an exit. The current automated exit policy is protective-stop based; no take-profit or time-based exit policy is enabled. Raw WSS ticks are not written to SQLite.


### Archive-aware dataset replay

Dataset and outcome construction can now consume a verified archive prefix plus the live database suffix. The dataset builder accepts an optional `archive_dir` argument; when supplied, it verifies the archive and reconciles every archived record against the corresponding immutable live record before replaying it. Records appended after the archive snapshot are then read from the live ledger in sequence order. For example:

```python
from nbot.dataset_builder import DatasetBuilder
from nbot.evidence import EvidenceStore

with EvidenceStore(config.storage) as store:
    result = DatasetBuilder(
        store,
        code_revision="the-reviewed-source-revision",
        config_digest=config.digest,
        archive_dir="/mnt/nbot-archive/evidence",
    ).build(build_as_of_ms)
```

The archive is therefore a checked replay source, not an untrusted replacement for the live ledger. If the live prefix is missing, has diverged, or has a sequence gap, replay stops with an error. This intentionally means that archive-backed replay does **not yet permit ledger pruning**: the live database must still contain the full prefix. A future checkpointed-ledger migration must define and verify the retained chain anchor before replay can support a pruned live database.

## Current V6 rollout record (2026-12-14)

The current rollout is tracked separately from M0–M5 in [the V6 Progress Ledger](V6_PROGRESS_LEDGER.md). The two tracks must not be conflated: M0–M3 software acceptance is complete, M3 empirical qualification is still WAIT, M4 has not started, and M5 is deferred.

**Step 6 — VPS selection, preparation and initial deployment: completed.**  
**Step 7 — deployment acceptance and operational soak: in progress.**

The first reported VPS installation used Ubuntu 24.04.5 LTS and system mode. The service was enabled and active. The first observation cycle completed with 520 eligible symbols, 1,040 independent LONG/SHORT decisions, a 20-symbol shortlist and 16 opened paper positions. Some selected candidates did not open because of duplicate-open-symbol, aggregate-risk or entry-deviation safeguards. These are not evidence that the 20-position ceiling must be filled.

The configured scan interval was 600 seconds. The first observation starts immediately after service startup; there is no additional ten-minute startup warm-up. Ten minutes is the cadence for subsequent scheduled scans. The first successful cycle is only an initial smoke check, not VPS acceptance.

To check the service and recent logs:

```bash
systemctl status nbot.service --no-pager
journalctl -u nbot.service --since yesterday -l --no-pager
```

For acceptance, also inspect the health file and verify the database and backup/restore path. Do not mark Step 7 complete until all of the following are evidenced: 20 consecutive successful cycles; at least 95% of the rolling 20 successful scan durations under 180 seconds (scheduled wait excluded); no overlapping scans or unexplained data/rate-limit failures; service/heartbeat/reboot recovery; a verified off-host backup restored to a new database with integrity checks; and a 24–72-hour soak without unexplained crashes, disk exhaustion, evidence-integrity failures or loss of WSS open-position supervision.

Keep the service running during the soak. A healthy systemd status, one successful scan, or passing CI is not a substitute for these operational checks. The soak is a reliability test, not a profitability or model-qualification test.


## WSS quote validity and quiet-market handling

The position stream uses Binance USD-M bookTicker events as its primary executable bid/ask feed. A lack of aggregate trades is not a quote-freshness failure: trade activity and best-bid/ask updates are independent. A best bid/ask can also remain unchanged without a new bookTicker event, so silence alone must not be treated as proof that the quote is either stale or current.

The supervisor periodically verifies the bounded set of open-position symbols through the public bulk bookTicker endpoint. The adapter obtains exchange server time before the quote snapshot; each quote is accepted only when its server-time boundary is not in the future and is within the configured freshness limit at local receipt. An unchanged price is valid when independently reverified. A missing, malformed, materially future-dated, or too-old quote is rejected and position supervision remains fail-safe. The supervisor also expires in-memory quote state once its verification deadline passes, including when REST verification repeatedly fails. REST verification is a safeguard, not a replacement for WSS event monitoring.

On WSS reconnect, position quote reconciliation uses only the open-position symbols. It does not run the full-universe exchange metadata/ticker snapshot, so unrelated market-snapshot failures cannot block restoration of position quotes. The position connection subscribes only to bookTicker; aggregate-trade history/backfill is not part of this safety-critical path and cannot prevent quote subscription or reconnection. A valid REST quote may leave a symbol in the reconciled state until its next WSS bookTicker event; both reconciled and live quotes are eligible only while their verified quote timestamp remains within the freshness limit.

Operational checks should confirm: (1) WSS reconnect succeeds when the full-market snapshot endpoint is unavailable but position quote endpoints work; (2) a symbol with no trades and unchanged bid/ask remains valid across repeated REST verification; (3) stale, missing, future-dated, or invalid quotes are rejected; (4) disconnect invalidates prior stream state; and (5) a failed verification does not close or discard an open paper position.


## 2026-12-15 — Position WSS buffered-event recovery

PR #87 was merged to `main` as immutable code release `e999f3e9ef0141ec51b680382709b56387013d6b`. It fixes reconnect churn when buffered or delayed individual `bookTicker` frames arrive around REST quote reconciliation. Pre-snapshot frames are ignored while retaining a fresh reconciled REST quote; delayed stale frames do not poison a fresh quote; the stream remains connected while a symbol awaits its first valid WSS update. REST reconciliation, quote expiry, and recovery for genuine sequence regressions, gaps, invalid data, and failed reconciliation remain in force. CI passed on the PR head. This does not replace the required VPS runtime verification: confirm first live quote events, no repeated reconciliation disconnects, and the full operational soak before accepting Step 7.
