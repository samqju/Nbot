from pathlib import Path
from decimal import Decimal
import re
import subprocess

from nbot.runtime import load_config


def test_shipped_vps_example_config_is_valid():
    repo_root = Path(__file__).resolve().parents[1]
    config = load_config(repo_root / "config" / "nbot.example.toml")
    assert config.market.exchange == "binance"
    assert config.market.quote_asset == "USDT"
    assert config.scan.interval_seconds == 600
    assert config.scan.minimum_coverage_fraction == 0.75
    assert config.decision.max_shortlist_symbols <= 20
    assert config.paper.max_gross_leverage <= 1
    assert config.paper.max_concurrent_positions == 20
    assert config.paper.max_entry_deviation_fraction == Decimal("0.0025")
    assert config.paper.starting_equity_usdt == Decimal("20000")
    assert config.paper.max_position_notional_usdt == Decimal("20000")
    assert config.paper.max_trade_risk_usdt == Decimal("10")
    assert config.paper.per_trade_risk_fraction == Decimal("0.001")
    assert config.storage.sqlite_path == "/var/lib/nbot/nbot.sqlite3"


def test_quick_installer_pin_targets_the_audited_v6_main_release():
    repo_root = Path(__file__).resolve().parents[1]
    bootstrap = (repo_root / "deploy" / "quick-install.sh").read_text(encoding="utf-8")
    match = re.search(r'^COMMIT_SHA="([0-9a-f]{40})"$', bootstrap, re.MULTILINE)
    assert match is not None
    assert match.group(1) == "e999f3e9ef0141ec51b680382709b56387013d6b"


def test_vps_units_have_restart_and_safety_boundaries():
    repo_root = Path(__file__).resolve().parents[1]
    service = (repo_root / "deploy" / "nbot.service").read_text(encoding="utf-8")
    assert "Restart=on-failure" in service
    assert "NoNewPrivileges=true" in service
    assert "ProtectSystem=strict" in service
    assert "User=nbot" in service
    assert "ExecStart=" in service
    timer = (repo_root / "deploy" / "nbot-backup.timer").read_text(encoding="utf-8")
    assert "OnCalendar=daily" in timer
    installer = (repo_root / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "--preflight" in installer
    assert "--once" not in installer
    assert "--verify-db" not in installer


def test_vps_shell_scripts_pass_syntax_check():
    repo_root = Path(__file__).resolve().parents[1]
    for script in ("install.sh", "install-user.sh", "quick-install.sh", "backup.sh"):
        result = subprocess.run(
            ["bash", "-n", str(repo_root / "deploy" / script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{script}: {result.stderr}"


def test_installer_selects_python_311_or_newer_and_fails_clearly():
    repo_root = Path(__file__).resolve().parents[1]
    installer = (repo_root / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "python3.12 python3.11 python3" in installer
    assert "Python 3.11+ is required" in installer
    assert 'PYTHON_BIN="$PYTHON_SELECTED"' in installer


def test_one_command_installers_cover_system_and_user_modes():
    repo_root = Path(__file__).resolve().parents[1]
    bootstrap = (repo_root / "deploy" / "quick-install.sh").read_text(encoding="utf-8")
    user_installer = (repo_root / "deploy" / "install-user.sh").read_text(encoding="utf-8")
    assert "codeload.github.com" in bootstrap
    assert "deploy/install.sh" in bootstrap
    assert "deploy/install-user.sh" in bootstrap
    assert "system|user" in bootstrap
    assert "systemctl --user enable --now" in user_installer
    assert "Keeping existing" in user_installer
    assert "/var/lib/nbot/nbot.sqlite3" in user_installer
    assert "$STATE/nbot.sqlite3" in user_installer


def test_one_command_bootstrap_is_non_destructive_and_fails_on_dependency_errors():
    repo_root = Path(__file__).resolve().parents[1]
    bootstrap = (repo_root / "deploy" / "quick-install.sh").read_text(encoding="utf-8")
    user_installer = (repo_root / "deploy" / "install-user.sh").read_text(encoding="utf-8")
    assert "apt-get update" in bootstrap
    assert "apt-get install -y" in bootstrap
    assert "|| true" not in bootstrap
    assert 'find "$ROOT" -mindepth 1 -maxdepth 1 -exec rm -rf' not in bootstrap
    assert 'trap \'rm -rf "$TMP"\' EXIT' in bootstrap
    assert "python3.12 python3.11 python3" in user_installer
    assert "Do not run user installation as root" in user_installer
    assert "Keeping existing" in user_installer



def test_offline_exit_research_command_is_registered_for_installation():
    repo_root = Path(__file__).resolve().parents[1]
    project = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'nbot-exit-research = "nbot.exit_research:main"' in project
