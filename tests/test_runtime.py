from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import EvidenceStore
from nbot.runtime import HealthReporter, HEALTH_STAGE_MAX_SECONDS, backup_database, check_health, load_config, preflight, verify_database, write_health, _wait_without_stream, seconds_until_next_boundary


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
    store.append(RecordEnvelope(
        record_id="backup-test-record",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="a" * 64,
    ))
    store.close()
    ok, message = verify_database(source)
    assert ok
    assert "1 evidence records" in message
    backup_database(source, backup)
    ok, message = verify_database(backup)
    assert ok
    assert "integrity ok" in message


def test_preflight_validates_config_and_evidence_without_market_access(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    database_path = tmp_path / "state.sqlite3"
    config_path.write_text(
        f'[storage]\nsqlite_path = "{database_path}"\n',
        encoding="utf-8",
    )
    ok, message = preflight(config_path)
    assert ok
    assert "preflight ok" in message
    assert "evidence records=0" in message
    assert database_path.exists()


def test_invalid_health_file_fails_closed(tmp_path: Path):
    ok, message = check_health(tmp_path / "missing.json")
    assert not ok
    assert "unavailable" in message



def test_empty_scan_wait_is_bounded_and_checks_shutdown(monkeypatch):
    import nbot.runtime as runtime

    clock = {"now": 0.0}
    sleeps = []

    def monotonic():
        return clock["now"]

    def sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(runtime.time, "monotonic", monotonic)
    monkeypatch.setattr(runtime.time, "sleep", sleep)
    _wait_without_stream(1, lambda: False)
    assert sum(sleeps) == 1
    assert all(0 < item <= 0.25 for item in sleeps)

    calls = {"count": 0}

    def stop_after_one_sleep(seconds):
        calls["count"] += 1

    monkeypatch.setattr(runtime.time, "sleep", stop_after_one_sleep)
    _wait_without_stream(60, lambda: calls["count"] > 0)
    assert calls["count"] == 1



def test_health_reporter_refreshes_during_long_running_stage(tmp_path: Path):
    import time

    health_path = tmp_path / "health.json"
    reporter = HealthReporter(health_path, interval_seconds=1)
    try:
        reporter.set_stage("observation")
        first = json.loads(health_path.read_text(encoding="utf-8"))["updated_at"]
        time.sleep(1.2)
        second_payload = json.loads(health_path.read_text(encoding="utf-8"))
        assert second_payload["updated_at"] > first
        assert second_payload["stage"] == "observation"
        assert second_payload["status"] == "ok"
        ok, message = check_health(health_path)
        assert ok
        assert "stage=observation" in message
    finally:
        reporter.close()


def test_health_check_rejects_a_stuck_runtime_stage(tmp_path: Path):
    health_path = tmp_path / "health.json"
    old_stage = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - HEALTH_STAGE_MAX_SECONDS - 10,
        timezone.utc,
    ).isoformat()
    write_health(health_path, {
        "status": "ok",
        "stage": "observation",
        "stage_started_at": old_stage,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    ok, message = check_health(health_path)
    assert not ok
    assert "appears stalled" in message

def test_observation_schedule_uses_exchange_aligned_ten_minute_boundaries():
    # 12:03:00 exchange time -> 12:10:00, less time already spent scanning.
    exchange_time_ms = 12 * 60 * 60 * 1000 + 3 * 60 * 1000
    assert seconds_until_next_boundary(exchange_time_ms, 600, 120.0) == 300.0
    assert seconds_until_next_boundary(exchange_time_ms, 600, 420.0) == 0.0


def test_observation_schedule_rejects_invalid_intervals_and_exchange_times():
    import pytest

    with pytest.raises(ValueError):
        seconds_until_next_boundary(-1, 600)
    with pytest.raises(ValueError):
        seconds_until_next_boundary(1, 60)
    with pytest.raises(ValueError):
        seconds_until_next_boundary(1, 600, -1)



def test_backup_rejects_valid_sqlite_with_broken_evidence_chain(tmp_path: Path):
    import sqlite3
    import pytest

    source = tmp_path / "corrupt-source.sqlite3"
    backup = tmp_path / "backup" / "corrupt-copy.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(source)))
    store.append(RecordEnvelope(
        record_id="tamper-test-record",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="a" * 64,
    ))
    store.close()

    connection = sqlite3.connect(source)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}'")
    connection.commit()
    connection.close()

    with pytest.raises(RuntimeError, match="evidence-chain verification failed"):
        backup_database(source, backup)
