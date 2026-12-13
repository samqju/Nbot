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

## Linux VPS deployment

See [V6 Linux VPS Operations](docs/V6_VPS_OPERATIONS.md). After checking out the reviewed branch to `/opt/nbot`, run:

```bash
sudo /opt/nbot/deploy/install.sh /opt/nbot
```

The installer creates the unprivileged service account and virtual environment, installs the package, preserves an existing config, installs systemd units, runs a one-cycle public-data/database preflight, and enables the observation, health-check and daily-backup services.

No exchange credentials are required. Do not configure live trading credentials. A passing test suite does not establish profitability or production reliability.
