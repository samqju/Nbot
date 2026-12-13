# V6 Linux VPS Operations

## Scope and safety

The installed service runs the public-market observation and evidence-capture loop. It does not automatically open paper positions, does not send exchange orders, and must not be given exchange API credentials. A VPS deployment is a runtime smoke/soak test, not evidence of profitability or model qualification.

## Requirements

Ubuntu Server 22.04/24.04 or another systemd Linux distribution, Python 3.11+, outbound HTTPS/WebSocket access to Binance public market-data endpoints, persistent disk and backup capacity.

## Install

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

Review the config. SQLite must remain on persistent local storage. No credentials are needed.

## Preflight

```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --once
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
```

Do not proceed if either command fails.

## Install service and health monitoring

```bash
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot.service /etc/systemd/system/nbot.service
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot-healthcheck.service /etc/systemd/system/nbot-healthcheck.service
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot-healthcheck.timer /etc/systemd/system/nbot-healthcheck.timer
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot-alert@.service /etc/systemd/system/nbot-alert@.service
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot-backup.service /etc/systemd/system/nbot-backup.service
sudo install -o root -g root -m 0644 /opt/nbot/deploy/nbot-backup.timer /etc/systemd/system/nbot-backup.timer
sudo systemctl daemon-reload
sudo systemctl enable --now nbot
sudo systemctl enable --now nbot-healthcheck.timer
sudo systemctl enable --now nbot-backup.timer
sudo systemctl status nbot --no-pager
sudo journalctl -u nbot -f
```

The service restarts after non-zero exit and reboot. Five consecutive observation failures cause a controlled exit. A two-minute timer checks the heartbeat; failures are recorded as systemd unit failures and in the system journal by the alert unit. Connect journal alerts to the VPS provider's monitoring/notification service for out-of-band notifications.

## Health and database checks

```bash
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --check --health-file /var/lib/nbot/health.json
sudo -u nbot /opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
systemctl list-timers nbot-healthcheck.timer
```

The heartbeat advances after each successful scan. The health file is not a substitute for external monitoring.

## Backups

The included systemd timer runs the verified backup daily. Keep copies off the VPS too. Enable it during service installation as shown above. Test restoration to a separate database and run `--verify-db`. The sample script retains 14 days locally; adjust as required.

## Stop and update

```bash
sudo systemctl stop nbot
sudo systemctl disable nbot
```

Before updates, stop service and create a verified backup. Deploy only a reviewed commit, reinstall package, run one-shot preflight, then start the service.

## VPS acceptance / soak checklist

1. Clean installation on target Linux image.
2. One-shot public-data capture and evidence persistence.
3. systemd start, process recovery and reboot recovery.
4. Heartbeat advances; stale heartbeat causes healthcheck failure and journal alert.
5. Backup restores and passes integrity verification.
6. 24–72 hour soak with no unexplained data gaps, crash loops, disk exhaustion or evidence integrity errors.

The service captures observations only. It does not yet run an unattended paper-trade open/close strategy loop.
