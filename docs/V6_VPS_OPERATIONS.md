# V6 Linux VPS Operations

## Scope and safety

The installed service continuously scans the public market, runs a bounded WebSocket market-data stream between scans, automatically opens eligible simulated paper positions, and monitors their protective stops using fresh live book quotes. It never sends exchange orders and must not be given exchange API credentials. Only completed candle history, decision evidence, trade lifecycle events, funding evidence, and reset events are persisted. Raw WSS quote/trade updates remain in bounded in-memory state and are discarded as they are superseded. A VPS soak is a runtime reliability test, not evidence of profitability or model qualification.

## Requirements

Ubuntu Server 24.04 LTS (recommended) or another systemd Linux distribution with Python 3.11+ installed, outbound HTTPS/WebSocket access to Binance public market-data endpoints, persistent disk and backup capacity. Install `git`, `python3-venv`, and `python3-pip` before cloning.

## Checkout and install

Use the reviewed V6 branch and pin the exact commit used for the deployment record:

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip
sudo git clone --branch work/v6-clean-architecture https://github.com/samqju/Nbot.git /opt/nbot
cd /opt/nbot
git rev-parse HEAD
sudo ./deploy/install.sh /opt/nbot
```

The installer automatically selects an available Python 3.12 or 3.11 interpreter (or a `python3` that meets the minimum); it fails with a clear message if none is installed. Set `PYTHON_BIN=/path/to/python3.11` when a non-default interpreter must be selected. It creates the unprivileged `nbot` account and virtual environment, installs the package, preserves any existing `/etc/nbot/config.toml`, installs service/timer units, performs one real public-data observation and verifies the SQLite database before enabling services. It requires root and uses `runuser`; it does not require exchange credentials.

Review `/etc/nbot/config.toml` before the first run. The example starts the simulated paper account at 10,000 USDT and enables a drawdown reset at 70% of starting equity (7,000 USDT). When the threshold is reached, new entries stop; existing positions remain monitored until closed. The account then resets to 10,000 USDT. Every trade and reset remains permanently in the evidence history, and resets never erase losses from model evaluation. Fee and adverse-slippage assumptions are explicit configuration values. SQLite must remain on persistent local storage. Do not place the database on a network filesystem.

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

When no opportunities are shortlisted and no positions are open, the service still waits for the configured scan interval before starting another scan. The wait checks shutdown signals frequently. The WebSocket receiver also waits on incoming data and shutdown concurrently, so an idle connection cannot hold graceful shutdown open. The heartbeat advances after each successful scan/supervision window and reports simulated equity, open positions, reset count, and safe-hold status. The health file is not a substitute for external monitoring.

## Backups

The included systemd timer runs the verified backup daily. Keep copies off the VPS too. Test restoration to a separate database and run `--verify-db`. The sample script retains 14 days locally; adjust as required. A local backup does not protect against disk or host loss.

## Stop and update

```bash
sudo systemctl stop nbot
sudo systemctl disable nbot
```

Before updates, stop the service and create a verified backup. Deploy only a reviewed commit, reinstall package, run one-shot preflight, then start the service. Do not update a running process in place. Record the deployed Git commit.

## VPS acceptance / soak checklist

1. Clean installation on target Linux image.
2. One-shot public-data capture and evidence persistence.
3. systemd start, process recovery and reboot recovery.
4. Heartbeat advances; stale heartbeat causes healthcheck failure and journal alert.
5. Backup restores and passes integrity verification.
6. 24–72 hour soak with no unexplained data gaps, crash loops, disk exhaustion or evidence integrity errors.

The runtime automatically opens selected paper opportunities only when a fresh live WSS quote is available and the existing structural stop/risk rules pass. It continuously monitors protective stops while subscribed. If a stop cannot be safely reconciled—including unavailable funding evidence or stale quotes—the account enters safe hold rather than inventing an exit. The current automated exit policy is protective-stop based; no take-profit or time-based exit policy is enabled. Raw WSS ticks are not written to SQLite.
