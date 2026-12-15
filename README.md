# Nbot V6

Nbot V6 is an evidence-first USDT-margined futures market research and paper-trading system. Its Linux service continuously scans the market, uses bounded in-memory WSS updates, automatically opens simulated paper positions from selected opportunities, and monitors protective stops. It never places exchange orders. Raw ticks are not permanently stored; completed candles and meaningful decision/trade evidence are.

## Requirements

- Python 3.11+
- Public outbound HTTPS access to Binance market-data endpoints
- Linux with systemd for unattended operation

## Local development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
python -m compileall -q src tests
python -m pytest -q
```

## Run one observation

Copy `config/nbot.example.toml` to a private config path, review it, then run:

```bash
python -m nbot --config ./config.toml --once
```

## One-command Linux VPS installation

For an unattended VPS (recommended), run this one command. It asks for administrator permission and installs Nbot as a restricted, unprivileged service:

```bash
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | sudo bash -s -- system
```

A no-sudo user installation is available with:

```bash
curl -fsSL https://raw.githubusercontent.com/samqju/Nbot/main/deploy/quick-install.sh | bash
```

The no-sudo mode uses systemd user services; continuous operation after logout/reboot requires systemd lingering to be enabled by the VPS administrator. Use system mode if you want the VPS to run Nbot continuously without depending on a logged-in user.

Both installers perform a real public-data preflight and database check. Existing configuration and paper-trading evidence are preserved on reinstallation. For a fresh deployment on a disposable VPS, stop the service and remove the configured SQLite database plus its `-wal` and `-shm` sidecars before running the installer; the system-mode default database path is `/var/lib/nbot/nbot.sqlite3`. The installer preserves the existing config. Review it before leaving the service running. See [V6 Linux VPS Operations](docs/V6_VPS_OPERATIONS.md) for the exact clean-install steps, service checks, logs, backups, and limitations.

After paper evidence has accumulated, the installed `nbot-exit-research` command can evaluate explicitly supplied exit-policy candidates against the initial-stop baseline. It verifies the evidence hash chain and reads SQLite in read-only mode; see [V6 Exit Research Runner](V6_EXIT_RESEARCH_RUNNER.md). No exchange credentials are required. Nbot does not place exchange orders. A passing test suite or successful installation does not establish profitability or production reliability.

### Updating an existing VPS without losing paper positions

The current candidate WSS quiet-market position-management release is pinned to `2bec736ef3b3b8e89331a4c86d4463f9c6c5a254`. An existing installation does not update when GitHub `main` changes. If the VPS already has paper positions, **do not delete its database or run a fresh reset**. Use the controlled, backup-first upgrade procedure in [V6 Linux VPS Operations](docs/V6_VPS_OPERATIONS.md#upgrade-an-existing-vps-to-the-position-management-release). It preserves the evidence ledger and leaves the service stopped until you explicitly approve startup, allowing the new supervisor to recover open positions.

## V6 roadmap and current rollout

The authoritative milestone status and deployment handoff are maintained in [the V6 Progress Ledger](docs/V6_PROGRESS_LEDGER.md). M0–M3 software acceptance is complete; M3 empirical candidate qualification remains WAIT until the real evidence dataset satisfies its frozen sample and performance gates. M4 forward paper probation has not started, and M5 live-authority design is deferred. The VPS has completed initial installation and its first observation cycle; operational acceptance/soak is still in progress. Nbot remains paper-only and does not place exchange orders.
