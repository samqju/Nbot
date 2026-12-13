from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from nbot.config import AppConfig, StorageConfig
from nbot.evidence import EvidenceStore
from nbot.runtime import backup_database, check_health, load_config, verify_database, write_health


def test_load_toml_config_converts_interval_arrays(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[market]\ncandle_intervals = ["1m", "1h"]\n'
        'full_structure_intervals = ["1h"]\n'
        'deep_structure_intervals = []\n'
        '[storage]\nsqlite_path = "state.sqlite3"\n',
        encoding="utf-8",
    )
    config = load_config(config_path)
    assert config.market.candle_intervals == ("1m", "1h")
    assert config.market.full_structure_intervals == ("1h",)
    assert config.market.deep_structure_intervals == ()
    assert config.storage.sqlite_path == "state.sqlite3"


def test_health_file_atomic_write_and_staleness(tmp_path: Path):
    health_path = tmp_path / "health.json"
    write_health(health_path, {
        "status": "ok",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "cycle_number": 1,
    })
    ok, message = check_health(health_path)
    assert ok
    assert "healthy" in message
    payload = json.loads(health_path.read_text(encoding="utf-8"))
    assert payload["cycle_number"] == 1


def test_database_verify_and_online_backup(tmp_path: Path):
    source = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup" / "copy.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(source)))
    store.close()
    ok, message = verify_database(source)
    assert ok
    assert "0 evidence records" in message
    backup_database(source, backup)
    ok, message = verify_database(backup)
    assert ok
    assert "integrity ok" in message


def test_invalid_health_file_fails_closed(tmp_path: Path):
    path = tmp_path / "missing.json"
    ok, message = check_health(path)
    assert not ok
    assert "unavailable" in message
