# V6 Linux VPS Operations

## Scope and safety

The service installed by this guide runs the public-market observation and evidence-capture loop. It does not automatically open paper positions, does not send exchange orders, and must not be given exchange API credentials. The paper-trading engine remains available as a tested application component, but unattended position management is not activated by this service. A VPS deployment is a runtime smoke/soak test, not evidence of profitability or model qualification.

## Requirements

- Ubuntu Server 22.04/24.04 or another systemd Linux distribution.
- Python 3.11 or newer.
- Outbound HTTPS and WebSocket access to Binance public market-data endpoints.
- A persistent disk with space and backup capacity.
- A dedicated unprivileged account named `nbot`.

## Install

Run as an administrator, adjusting the repository URL if the deployment source changes:

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip git
sudo useradd --system --home /var/lib/nbot --shell /usr/sbin/nologin nbot || true
sudo install -d -o nbot -g nbot -m 0750 /opt/nbot /var/lib/nbot
sudo git clone --branch work/v6-clean-architecture https://github.com/samqju/Nbot.git /opt/nbot
sudo chown -R nbot:nbot /opt/nbot
sudo -u nbot python3 -m venv /opt/nbot/.venv
sudo -u nbot /opt/nbot/.venv/bin/pip install --upgrade pip
sudo -u nbot /opt/nbot/.venv/bin/pip install /opt/nbot
sudo install -d -o root -g nbot -m 0750 /etc/nbot
sudo install -o root -g nbot -m 0640 /opt/nbot/config/nbot.example.toml /etc/nbot/config.toml
```

Review the configuration and ensure `sqlite_path` points to persistent storage. No credentials are required or accepted by this observation service.

## Preflight

```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --once
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
```

The first command makes one real public-data observation and writes evidence. Do not proceed if it fails or the database verification fails.

## Install and operate systemd service

```bash
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot.service /etc/systemd/system/nbot.service
sudo systemctl daemon-reload
sudo systemctl enable --now nbot
sudo systemctl status nbot --no-pager
sudo journalctl -u nbot -f
```

The service restarts after non-zero exit and after machine reboot. Five consecutive observation failures cause a controlled process exit so systemd can restart it. Startup refuses an evidence database already in safe-hold.

## Health and database checks

```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --check --health-file /var/lib/nbot/health.json
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
```

The heartbeat is updated after each successful observation cycle. Configure external monitoring to alert when the health command fails or the systemd unit is not active. The health file is not a substitute for external monitoring.

## Backups

Install a scheduled backup using the included `deploy/backup.sh` from a root-owned cron/systemd timer. Keep backups off the VPS as well; a local backup does not protect against disk or host loss. Test restoration into a separate database and run `--verify-db` before trusting a backup. Retention in the sample script is 14 days; adjust to the operator's needs.

## Stop and update

```bash
sudo systemctl stop nbot
sudo systemctl disable nbot
```

Before updating, stop the service and create a verified database backup. Deploy only a reviewed commit, reinstall the package in the existing virtual environment, run the one-shot preflight, then start the service. Do not update a running process in place.

## What the VPS test must prove

1. Clean installation succeeds on the target Linux image.
2. One-shot public-data capture succeeds and evidence is persisted.
3. systemd starts the service and recovers after reboot/process termination.
4. The heartbeat advances and external alerting detects a stale heartbeat.
5. SQLite backup restores successfully and passes integrity verification.
6. A 24–72 hour soak has no unexplained data gaps, repeated crash loops, disk exhaustion, or evidence integrity failures.

Until those tests pass on the actual VPS, deployment readiness remains unverified. The service currently captures observations; it does not run an unattended paper-trade open/close strategy loop.
