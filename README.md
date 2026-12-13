# Nbot V6

Nbot V6 is an evidence-first USDT-margined futures market research and paper-trading foundation. Its current Linux service runs public-market observation and persists point-in-time evidence. It does not place exchange orders and does not automatically open paper positions.

## Requirements

- Python 3.11+
- Public outbound HTTPS and WebSocket access for Binance market data

## Local development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
python -m compileall -q src tests
python -m pytest -q
```

## Run one observation

Copy `config/nbot.example.toml` to a private local config path, review it, then run:

```bash
python -m nbot --config ./config.toml --once
```

## Linux VPS operations

See [V6 Linux VPS Operations](docs/V6_VPS_OPERATIONS.md) for installation, systemd, health checks, database verification, backup and soak-test instructions.

No exchange credentials are required. Do not configure live trading credentials. A passing test suite does not establish profitability or production reliability.
